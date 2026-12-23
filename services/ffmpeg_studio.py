import asyncio
import logging
import os
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from services.error_translator import BotUserError, translate_error
from services.queue_manager import QueueManager

logger = logging.getLogger(__name__)

MAX_VIDEO_STICKER_BYTES = 256 * 1024  # 256 KB Telegram limit


def build_crop_filter(crop_spec: str | None) -> str | None:
    if not crop_spec:
        return None
    spec = crop_spec.strip().lower()
    if spec in ("1:1", "square"):
        return "crop='min(iw,ih)':'min(iw,ih)'"
    if spec == "16:9":
        return "crop='min(iw,ih*16/9)':'min(ih,iw*9/16)'"
    if spec == "9:16":
        return "crop='min(iw,ih*9/16)':'min(ih,iw*16/9)'"
    if spec == "4:3":
        return "crop='min(iw,ih*4/3)':'min(ih,iw*3/4)'"
    if ":" in spec:
        return f"crop={spec}"
    return None


def build_scale_filter(
    resize_spec: str | None,
    max_side: int = 512,
    even: bool = True,
    exact_longest: bool = False,
) -> str:
    if resize_spec:
        spec = resize_spec.strip().lower()
        if "x" in spec:
            parts = spec.split("x", 1)
            if parts[0].isdigit() and parts[1].isdigit():
                w, h = int(parts[0]), int(parts[1])
                if even:
                    w = w - (w % 2)
                    h = h - (h % 2)
                return f"scale={w}:{h}:flags=lanczos,setsar=1"
        if spec.isdigit():
            max_side = min(int(spec), 1080)

    if exact_longest:
        if even:
            return (
                f"scale='if(gte(iw,ih),{max_side},-2)':"
                f"'if(gt(ih,iw),{max_side},-2)':flags=lanczos,setsar=1"
            )
        return (
            f"scale='if(gte(iw,ih),{max_side},-1)':"
            f"'if(gt(ih,iw),{max_side},-1)':flags=lanczos,setsar=1"
        )

    if even:
        return (
            f"scale='if(gte(iw,ih),min({max_side},iw),-2)':"
            f"'if(gt(ih,iw),min({max_side},ih),-2)':flags=lanczos,setsar=1"
        )
    return (
        f"scale='if(gte(iw,ih),min({max_side},iw),-1)':"
        f"'if(gt(ih,iw),min({max_side},ih),-1)':flags=lanczos,setsar=1"
    )


class FFmpegStudio:
    """Memory-safe FFmpeg & ImageMagick media processor."""

    def __init__(self, queue_manager: QueueManager) -> None:
        self.queue_manager = queue_manager

    async def _run_cmd(self, cmd: list[str], timeout: int = 90) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self.queue_manager.register_process(proc)
        try:
            _, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode or 0, stderr_b.decode("utf-8", errors="replace")
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise BotUserError(translate_error("FFmpeg timed out", context="Studio"))
        finally:
            self.queue_manager.unregister_process(proc)

    async def video_to_gif(
        self,
        input_path: Path,
        output_path: Path,
        start: float | None = None,
        end: float | None = None,
        crop: str | None = None,
        resize: str | None = None,
    ) -> Path:
        """Convert video to Telegram GIF (.mp4, no audio, auto-looping)."""
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
        if start is not None:
            cmd.extend(["-ss", f"{start:.2f}"])
        cmd.extend(["-i", str(input_path)])
        if end is not None:
            duration = max(0.5, end - (start or 0.0))
            cmd.extend(["-t", f"{duration:.2f}"])

        filters = ["fps=15"]
        crop_f = build_crop_filter(crop)
        if crop_f:
            filters.append(crop_f)
        filters.append(build_scale_filter(resize, max_side=512, even=True))

        cmd.extend([
            "-an",
            "-vf", ",".join(filters),
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "24",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(output_path),
        ])
        rc, err = await self._run_cmd(cmd, timeout=90)
        if rc != 0 or not output_path.exists():
            raise BotUserError(translate_error(err or "FFmpeg GIF conversion failed", context="Video → GIF"))
        return output_path

    async def video_to_video_sticker(
        self,
        input_path: Path,
        output_path: Path,
        start: float | None = None,
        end: float | None = None,
        crop: str | None = None,
        resize: str | None = None,
    ) -> Path:
        """Convert video/GIF to Telegram Video Sticker (.webm VP9, max 3s, <=256 KB, 512px max)."""
        duration = 3.0
        if end is not None:
            duration = min(3.0, max(0.5, end - (start or 0.0)))

        filters_base: list[str] = []
        crop_f = build_crop_filter(crop)
        if crop_f:
            filters_base.append(crop_f)
        # Always force exact 512px on longest side with even dimensions to prevent STICKER_VIDEO_DIMENSIONS
        filters_base.append(build_scale_filter(resize, max_side=512, even=True, exact_longest=True))

        # Adaptive quality attempts to stay strictly <= 256 KB on 512MB container
        attempts = [
            ("30", "380k", "32"),
            ("24", "220k", "38"),
            ("18", "140k", "44"),
        ]

        last_err = ""
        for fps, bitrate, crf in attempts:
            filters = filters_base + [f"fps={fps}"]
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
            if start is not None:
                cmd.extend(["-ss", f"{start:.2f}"])
            cmd.extend([
                "-i", str(input_path),
                "-t", f"{duration:.2f}",
                "-an",
                "-vf", ",".join(filters),
                "-c:v", "libvpx-vp9",
                "-b:v", bitrate,
                "-crf", crf,
                "-deadline", "realtime",
                "-cpu-used", "5",
                "-pix_fmt", "yuva420p",
                "-auto-alt-ref", "0",
                str(output_path),
            ])
            rc, err = await self._run_cmd(cmd, timeout=90)
            if rc != 0:
                last_err = err
                continue
            if output_path.exists() and os.path.getsize(output_path) <= MAX_VIDEO_STICKER_BYTES:
                return output_path

        if output_path.exists() and os.path.getsize(output_path) > MAX_VIDEO_STICKER_BYTES:
            raise BotUserError(
                "🎞️ <b>Video Sticker Exceeded 256 KB</b>\n"
                "Even at maximum compression the clip exceeded Telegram's 256 KB limit.\n"
                "💡 <i>Try trimming to 1.5–2 seconds with <code>/t 0:00 0:02</code>.</i>"
            )
        raise BotUserError(translate_error(last_err or "VP9 conversion failed", context="Video Sticker"))

    async def image_to_static_sticker(
        self,
        input_path: Path,
        output_path: Path,
        crop: str | None = None,
        resize: str | None = None,
    ) -> Path:
        """Convert image to static .webp sticker (512px on longest side, <512 KB)."""
        filters: list[str] = []
        crop_f = build_crop_filter(crop)
        if crop_f:
            filters.append(crop_f)
        filters.append(build_scale_filter(resize, max_side=512, even=False, exact_longest=True))

        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(input_path),
            "-vf", ",".join(filters),
            "-vcodec", "libwebp",
            "-lossless", "0",
            "-compression_level", "4",
            "-q:v", "85",
            str(output_path),
        ]
        rc, err = await self._run_cmd(cmd, timeout=45)
        if rc != 0 or not output_path.exists():
            raise BotUserError(translate_error(err or "Static sticker conversion failed", context="Image → Sticker"))
        return output_path

    async def sticker_to_gif(self, input_path: Path, output_path: Path, is_static: bool = False) -> Path:
        """Convert .webm video sticker or static .webp sticker into auto-looping .mp4 GIF."""
        if is_static:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-loop", "1",
                "-i", str(input_path),
                "-t", "2",
                "-vf", "scale='if(gte(iw,ih),min(512,iw),-2)':'if(gt(ih,iw),min(512,ih),-2)',fps=10",
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                str(output_path),
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(input_path),
                "-an",
                "-vf", "scale='if(gte(iw,ih),min(512,iw),-2)':'if(gt(ih,iw),min(512,ih),-2)',fps=24",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "22",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                str(output_path),
            ]
        rc, err = await self._run_cmd(cmd, timeout=60)
        if rc != 0 or not output_path.exists():
            raise BotUserError(translate_error(err or "Sticker → GIF failed", context="Sticker → GIF"))
        return output_path

    async def transform_video(
        self,
        input_path: Path,
        output_path: Path,
        start: float | None = None,
        end: float | None = None,
        crop: str | None = None,
        resize: str | None = None,
    ) -> Path:
        """Apply trim, crop, or resize to a video and output .mp4."""
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
        if start is not None:
            cmd.extend(["-ss", f"{start:.2f}"])
        cmd.extend(["-i", str(input_path)])
        if end is not None:
            duration = max(0.5, end - (start or 0.0))
            cmd.extend(["-t", f"{duration:.2f}"])

        filters: list[str] = []
        crop_f = build_crop_filter(crop)
        if crop_f:
            filters.append(crop_f)
        if resize:
            filters.append(build_scale_filter(resize, max_side=720, even=True))

        if filters:
            cmd.extend(["-vf", ",".join(filters)])

        cmd.extend([
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            str(output_path),
        ])
        rc, err = await self._run_cmd(cmd, timeout=90)
        if rc != 0 or not output_path.exists():
            raise BotUserError(translate_error(err or "Video transform failed", context="Transform"))
        return output_path

    @staticmethod
    def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        font_candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "C:\\Windows\\Fonts\\arialbd.ttf",
            "C:\\Windows\\Fonts\\segoeui.ttf",
        ]
        for path in font_candidates:
            if os.path.exists(path):
                try:
                    return ImageFont.truetype(path, size=size)
                except Exception:
                    pass
        return ImageFont.load_default()

    @classmethod
    def _render_text_image(cls, text: str, bg_rgba: tuple[int, int, int, int]) -> Image.Image:
        img = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Rounded dark glass card background
        draw.rounded_rectangle(
            [(20, 20), (492, 492)],
            radius=44,
            fill=bg_rgba,
            outline=(41, 121, 255, 220),
            width=4,
        )

        clean_text = " ".join(text.strip().split())
        if not clean_text:
            clean_text = "..."

        # Auto-fit font size & line wrapping inside 420x420 safe area
        chosen_font = cls._load_font(36)
        wrapped_lines: list[str] = [clean_text]
        for font_size in (64, 54, 46, 38, 32, 26, 22):
            font = cls._load_font(font_size)
            chars_per_line = max(8, int(410 / (font_size * 0.56)))
            lines = textwrap.wrap(clean_text, width=chars_per_line, break_long_words=True)
            total_h = 0
            max_w = 0
            for line in lines:
                bbox = draw.textbbox((0, 0), line, font=font, stroke_width=3)
                max_w = max(max_w, bbox[2] - bbox[0])
                total_h += (bbox[3] - bbox[1]) + 10
            if max_w <= 420 and total_h <= 420:
                chosen_font = font
                wrapped_lines = lines
                break
            chosen_font = font
            wrapped_lines = lines

        line_heights: list[int] = []
        for line in wrapped_lines:
            bbox = draw.textbbox((0, 0), line, font=chosen_font, stroke_width=3)
            line_heights.append((bbox[3] - bbox[1]) + 10)
        total_h = sum(line_heights) - 10
        y = (512 - total_h) / 2

        for idx, line in enumerate(wrapped_lines):
            bbox = draw.textbbox((0, 0), line, font=chosen_font, stroke_width=3)
            line_w = bbox[2] - bbox[0]
            x = (512 - line_w) / 2
            draw.text(
                (x, y),
                line,
                font=chosen_font,
                fill=(255, 255, 255, 255),
                stroke_width=3,
                stroke_fill=(5, 7, 13, 255),
            )
            y += line_heights[idx]

        return img

    async def text_to_sticker(self, text: str, output_path: Path) -> Path:
        """Render crisp auto-wrapped text onto a 512x512 .webp sticker."""
        def _build() -> None:
            img = self._render_text_image(text, bg_rgba=(17, 21, 34, 245))
            img.save(output_path, format="WEBP", quality=92)

        await asyncio.to_thread(_build)
        if not output_path.exists():
            raise BotUserError("❌ Failed to render text sticker.")
        return output_path

    async def text_to_gif(self, text: str, output_path: Path) -> Path:
        """Render a looping animated text .mp4 GIF."""
        png_path = output_path.with_suffix(".png")

        def _build_png() -> None:
            img = self._render_text_image(text, bg_rgba=(17, 21, 34, 255)).convert("RGB")
            img.save(png_path, format="PNG")

        await asyncio.to_thread(_build_png)

        # Gentle pulse zoom animation looping over 2.5s
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-loop", "1",
            "-i", str(png_path),
            "-t", "2.5",
            "-an",
            "-vf", "scale=512:512,zoompan=z='1+0.03*sin(2*PI*on/37)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=37:s=512x512:fps=15,format=yuv420p",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "23",
            "-movflags", "+faststart",
            str(output_path),
        ]
        rc, err = await self._run_cmd(cmd, timeout=60)
        if rc != 0 or not output_path.exists():
            raise BotUserError(translate_error(err or "Text → GIF failed", context="Text → GIF"))
        return output_path

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from config import Config
from services.error_translator import BotUserError, build_oversize_message, translate_error
from services.queue_manager import QueueManager
from utils.helpers import cleanup_dir

logger = logging.getLogger(__name__)


@dataclass
class DownloadResult:
    files: list[Path]
    job_dir: Path
    title: str


class MediaDownloader:
    """yt-dlp subprocess wrapper optimized for 512 MB RAM and Telegram 50 MB limit."""

    def __init__(self, config: Config, queue_manager: QueueManager) -> None:
        self.config = config
        self.queue_manager = queue_manager

    async def _run_ytdlp(self, args: list[str], timeout: int = 180) -> tuple[int, str, str]:
        cmd = ["yt-dlp", "--no-warnings", "--no-color"]
        if self.config.cookies_path and self.config.cookies_path.exists():
            cmd.extend(["--cookies", str(self.config.cookies_path)])
        cmd.extend(args)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self.queue_manager.register_process(proc)
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return (
                proc.returncode or 0,
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
            )
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise BotUserError(
                "⏳ <b>Download Timed Out</b>\n"
                "The download took too long and was aborted to protect server memory."
            )
        finally:
            self.queue_manager.unregister_process(proc)

    async def _get_direct_url(self, url: str) -> str | None:
        try:
            rc, out, _ = await self._run_ytdlp(
                ["-f", "best[height<=480]/best", "--get-url", url],
                timeout=30,
            )
            if rc == 0 and out.strip():
                return out.strip().splitlines()[0]
        except Exception:
            pass
        return None

    async def download(
        self,
        url: str,
        job_id: str,
        mode: Literal["video", "audio"] = "video",
    ) -> DownloadResult:
        job_dir = self.config.temp_dir / f"dl_{job_id}"
        job_dir.mkdir(parents=True, exist_ok=True)
        output_tpl = str(job_dir / "%(autonumber)s_%(id)s.%(ext)s")

        args: list[str] = [
            "--retries", "2",
            "--fragment-retries", "2",
            "--socket-timeout", "20",
            "--max-filesize", f"{self.config.ytdlp_target_mb + 4}M",
            "--restrict-filenames",
            "--print", "after_move:title",
            "-o", output_tpl,
        ]

        if mode == "audio":
            args.extend([
                "-f", "bestaudio[filesize<48M]/bestaudio/best",
                "-x",
                "--audio-format", "mp3",
                "--audio-quality", "192K",
            ])
        else:
            args.extend([
                "-f",
                f"bestvideo[height<=720][filesize<{self.config.ytdlp_target_mb}M]+bestaudio[filesize<10M]"
                f"/best[height<=720][filesize<{self.config.ytdlp_target_mb}M]"
                f"/best[height<=720]/best",
                "--merge-output-format", "mp4",
            ])

        args.append(url)

        try:
            rc, stdout, stderr = await self._run_ytdlp(args, timeout=240)
            if rc != 0:
                err_text = stderr.strip() or stdout.strip() or f"yt-dlp exited with code {rc}"
                if "max-filesize" in err_text.lower() or "file is larger than max-filesize" in err_text.lower():
                    direct = await self._get_direct_url(url)
                    raise BotUserError(
                        build_oversize_message(
                            self.config.max_telegram_bytes + 1,
                            self.config.max_telegram_bytes,
                            direct_url=direct,
                        )
                    )
                raise BotUserError(translate_error(err_text, context="Download"))

            files = sorted(
                [p for p in job_dir.iterdir() if p.is_file() and not p.name.endswith((".part", ".ytdl"))],
                key=lambda p: p.name,
            )
            if not files:
                raise BotUserError(
                    "❌ <b>No Media Produced</b>\n"
                    "yt-dlp finished but no output file was found (it may have exceeded the size limit)."
                )

            for fpath in files:
                size = os.path.getsize(fpath)
                if size > self.config.max_telegram_bytes:
                    direct = await self._get_direct_url(url)
                    raise BotUserError(
                        build_oversize_message(size, self.config.max_telegram_bytes, direct_url=direct)
                    )

            title_lines = [line.strip() for line in stdout.splitlines() if line.strip()]
            title = title_lines[0] if title_lines else "Downloaded Media"
            return DownloadResult(files=files, job_dir=job_dir, title=title)
        except Exception:
            cleanup_dir(job_dir)
            raise

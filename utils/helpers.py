import html
import os
import re
import shutil
from pathlib import Path
from typing import Iterable

URL_REGEX = re.compile(r"https?://[^\s<>\"'()]+", re.IGNORECASE)


def h(text: object) -> str:
    """Safely escape text for Telegram HTML parse mode."""
    return html.escape(str(text), quote=False)


def extract_urls(text: str | None) -> list[str]:
    if not text:
        return []
    return URL_REGEX.findall(text.strip())


def format_bytes(size_bytes: int | float) -> str:
    if size_bytes < 1024:
        return f"{int(size_bytes)} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


def parse_time_to_seconds(value: str) -> float | None:
    """Parse timestamps like '0:05', '1:23.5', or '5' into seconds."""
    value = value.strip()
    if not value:
        return None
    parts = value.split(":")
    try:
        if len(parts) == 1:
            sec = float(parts[0])
            return sec if sec >= 0 else None
        if len(parts) == 2:
            mins, secs = float(parts[0]), float(parts[1])
            return mins * 60 + secs if mins >= 0 and secs >= 0 else None
        if len(parts) == 3:
            hrs, mins, secs = float(parts[0]), float(parts[1]), float(parts[2])
            return hrs * 3600 + mins * 60 + secs if hrs >= 0 and mins >= 0 and secs >= 0 else None
    except ValueError:
        return None
    return None


def cleanup_files(paths: Iterable[Path | str]) -> None:
    """Unconditionally delete temporary files using os.remove()."""
    for p in paths:
        try:
            path_str = str(p)
            if os.path.isfile(path_str):
                os.remove(path_str)
        except OSError:
            pass


def cleanup_dir(path: Path | str) -> None:
    """Delete all files inside a job temp directory with os.remove(), then remove the dir."""
    target = Path(path)
    if not target.exists():
        return
    try:
        for root, _, files in os.walk(target):
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    os.remove(fpath)
                except OSError:
                    pass
        shutil.rmtree(target, ignore_errors=True)
    except OSError:
        pass

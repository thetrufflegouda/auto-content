"""Resolve media executables supplied by the portable launcher."""

import os
from pathlib import Path


def media_program(name: str) -> str:
    directory = os.environ.get("AUTO_CONTENT_MEDIA_BIN")
    if directory and name in {"ffmpeg", "ffprobe"}:
        suffix = ".exe" if os.name == "nt" else ""
        return str(Path(directory) / f"{name}{suffix}")
    return name

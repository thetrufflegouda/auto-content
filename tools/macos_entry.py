"""Entry point for the bundled macOS editor and its media workers."""

import multiprocessing
import os
import sys
from pathlib import Path

from auto_content.launcher import main
from auto_content.worker import main as worker_main


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if getattr(sys, "frozen", False):
        os.environ["AUTO_CONTENT_MEDIA_BIN"] = str(Path(sys._MEIPASS) / "media-bin")
        os.environ["AUTO_CONTENT_INSTALLED"] = "1"
    raise SystemExit(worker_main() if sys.argv[1:] == ["--worker"] else main())

"""Publish rendered video to the location confirmed in the desktop save dialog."""

import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


def _identity(info):
    return info.st_dev, info.st_ino


def _file_state(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Choose an MP4 file in a folder you can write to.")
    return (*_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True)
class ExportDestination:
    path: Path
    directory: tuple[int, int]
    existing: tuple[int, int, int, int, int] | None

    @classmethod
    def capture(cls, path):
        if not path.is_absolute() or path.suffix.lower() != ".mp4":
            raise ValueError("Choose a full file path ending in .mp4.")
        folder = path.parent.resolve(strict=True)
        info = folder.stat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Choose an existing folder for the MP4.")
        destination = folder / path.name
        return cls(destination, _identity(info), _file_state(destination))

    def protect_sources(self, paths):
        for path in paths:
            source = Path(path).resolve()
            if source == self.path:
                raise ValueError("Choose a different export path to keep the source media intact.")
            if self.existing is not None:
                try:
                    same_file = _identity(source.stat()) == self.existing[:2]
                except FileNotFoundError:
                    continue
                if same_file:
                    raise ValueError("Choose a different export path to keep the source media intact.")

    def _verify(self):
        folder = self.path.parent
        if _identity(folder.stat()) != self.directory or folder.resolve(strict=True) != folder:
            raise ValueError("The export folder changed. Choose the destination again.")
        if _file_state(self.path) != self.existing:
            raise ValueError("The export file changed. Choose the destination again.")

    @contextmanager
    def stage(self, source, check_cancelled):
        self._verify()
        with TemporaryDirectory(prefix=".auto-content-export-", dir=self.path.parent) as folder:
            staged = Path(folder) / "video.mp4"
            with source.open("rb") as rendered, staged.open("xb") as copy:
                while block := rendered.read(1024 * 1024):
                    check_cancelled()
                    copy.write(block)
                copy.flush()
                os.fsync(copy.fileno())
            yield staged

    def publish(self, staged):
        self._verify()
        if self.existing is not None:
            staged.replace(self.path)
        elif os.name == "nt":
            # Windows rename fails if another process creates the target before commit.
            staged.rename(self.path)
        else:
            os.link(staged, self.path)

"""Bounded storage for working media that can be recreated from local sources."""

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock


_MEDIA_NAMES = {"song": "audio.m4a", "clip": "clip.mp4", "thumbnail": "thumbnail.jpg", "original": None}
_ENTRY_NAME = re.compile(r"(song|clip|thumbnail|original)-[a-f0-9]{64}")


class MediaCache:
    def __init__(self, root, *, max_bytes=2 * 1024 ** 3, max_entries=2048, max_age=30 * 86400):
        self.root = Path(root)
        self.max_bytes, self.max_entries, self.max_age = max_bytes, max_entries, max_age
        self._lock = RLock()
        self._size = self._count = 0
        try:
            self.root.mkdir(exist_ok=True)
            self.enabled = self.root.resolve(strict=True) == self.root
        except OSError:
            self.enabled = False
        self.prune()

    @staticmethod
    def key(operation, identity):
        encoded = json.dumps(identity, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        return operation + "-" + hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _copy(source, destination):
        try:
            os.link(source, destination)
        except OSError:
            # Allows the cache to work on portable drives without hard links.
            with source.open("rb") as incoming, destination.open("xb") as outgoing:
                shutil.copyfileobj(incoming, outgoing)

    @staticmethod
    def _paths(entry):
        name = _MEDIA_NAMES[entry.name.split("-", 1)[0]]
        metadata = entry / "result.json"
        return metadata, entry / name if name is not None else None

    def restore(self, key, destination=None, *, accept=None):
        if not self.enabled:
            return None
        entry = self.root / key
        metadata, media = self._paths(entry)
        if (media is None) != (destination is None):
            return None
        with self._lock:
            created = False
            try:
                if metadata.resolve(strict=True) != metadata or (
                    media is not None and (media.resolve(strict=True) != media or not media.is_file() or not media.stat().st_size)
                ):
                    return None
                result = json.loads(metadata.read_text(encoding="utf-8"))
                if not isinstance(result, dict) or (accept is not None and not accept(result)):
                    return None
                if destination is not None:
                    destination.parent.mkdir()
                    created = True
                    self._copy(media, destination)
            except (OSError, ValueError, UnicodeError):
                if created:
                    self._remove(destination.parent, [destination])
                return None
            try:
                os.utime(entry, None)
            except OSError:
                pass
            return result

    def store(self, key, media, result):
        if not self.enabled:
            return
        entry = self.root / key
        metadata_path, media_path = self._paths(entry)
        if (media is None) != (media_path is None):
            return
        metadata = json.dumps(result, separators=(",", ":"), allow_nan=False).encode("utf-8")
        media_size = media.stat().st_size if media is not None else 0
        size = media_size + len(metadata)
        if (media is not None and not media_size) or size > self.max_bytes:
            return
        with self._lock:
            try:
                if self.root.resolve(strict=True) != self.root:
                    return
                if entry.exists():
                    files = tuple(path for path in (metadata_path, media_path) if path is not None)
                    if entry.resolve(strict=True) != entry or any(path.resolve() != path for path in files):
                        return
                    try:
                        found = json.loads(metadata_path.read_text(encoding="utf-8"))
                        if found == result and (media_path is None or media_path.stat().st_size == media_size):
                            return
                    except (OSError, ValueError, UnicodeError):
                        pass
                    if not self._remove(entry, files):
                        return
                    self._prune()
                with TemporaryDirectory(prefix=".incoming-", dir=self.root) as temporary:
                    staging = Path(temporary)
                    if media_path is not None:
                        self._copy(media, staging / media_path.name)
                    (staging / metadata_path.name).write_bytes(metadata)
                    staging.rename(entry)
            except OSError:
                return
            self._size += size
            self._count += 1
            if self._size > self.max_bytes or self._count > self.max_entries:
                self._prune(keep=entry)

    @staticmethod
    def _remove(entry, files):
        for path in files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                return False
        try:
            entry.rmdir()
        except OSError:
            return False
        return True

    def prune(self):
        if not self.enabled:
            return
        with self._lock:
            self._prune()

    def _prune(self, *, keep=None):
        try:
            entries = list(self.root.iterdir())
        except OSError:
            return
        now = time.time()
        valid = []
        for entry in entries:
            try:
                if entry.resolve(strict=True) != entry or not entry.is_dir():
                    continue
                age = now - entry.stat().st_mtime
                match = _ENTRY_NAME.fullmatch(entry.name)
                if match is None:
                    if re.fullmatch(r"\.incoming-[a-z0-9_]{8}", entry.name) and age > 86400:
                        self._remove(entry, [entry / name for name in (*_MEDIA_NAMES.values(), "result.json") if name is not None])
                    continue
                files = tuple(path for path in self._paths(entry) if path is not None)
                if any(path.resolve() != path for path in files):
                    continue
                size = sum(path.stat().st_size for path in files if path.is_file())
                if (age > self.max_age or not all(path.is_file() for path in files)) and self._remove(entry, files):
                    continue
                valid.append((age, size, entry, files))
            except OSError:
                continue
        self._size, self._count = sum(entry[1] for entry in valid), len(valid)
        # Leave room for the next group of shots or thumbnails after hitting a limit.
        byte_limit = self.max_bytes - (self.max_bytes // 8 if keep is not None else 0)
        entry_limit = self.max_entries - (self.max_entries // 8 if keep is not None else 0)
        for _, size, entry, files in sorted(valid, reverse=True):
            if self._size <= byte_limit and self._count <= entry_limit:
                break
            if entry != keep and self._remove(entry, files):
                self._size -= size
                self._count -= 1

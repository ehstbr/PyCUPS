from __future__ import annotations

import fcntl
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path


class PrivateTempStore:
    """Per-process storage for sensitive spool copies and previews."""

    def __init__(self) -> None:
        base = Path(tempfile.gettempdir()) / f"pycups-sessions-{os.getuid()}"
        base.mkdir(mode=0o700, exist_ok=True)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        base_fd = os.open(base, flags)
        try:
            info = os.fstat(base_fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PermissionError("PyCUPS session directory is not private.")
            # Serialize scanning with session creation so an unlocked new
            # directory cannot be mistaken for a crashed session.
            fcntl.flock(base_fd, fcntl.LOCK_EX)
            for name in os.listdir(base_fd):
                if re.fullmatch(r"session-[a-z0-9_]{8}", name):
                    self._remove_orphan(base / name, flags)
            self.root = Path(tempfile.mkdtemp(prefix="session-", dir=base))
            self._lock_fd = os.open(self.root, flags)
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(self._lock_fd)
                raise
        finally:
            os.close(base_fd)
        self._closed = False

    @staticmethod
    def _remove_orphan(path: Path, flags: int) -> None:
        try:
            descriptor = os.open(path, flags)
        except OSError:
            return
        try:
            info = os.fstat(descriptor)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                return
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(path)
        except OSError:
            # An active session, or a directory that could not be cleaned.
            pass
        finally:
            os.close(descriptor)

    def path(self, filename: str) -> Path:
        if self._closed:
            raise RuntimeError("Temporary store is closed.")
        safe_name = Path(filename).name or "document"
        return self.root / safe_name

    def cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            shutil.rmtree(self.root, ignore_errors=True)
        finally:
            os.close(self._lock_fd)

    def __enter__(self) -> "PrivateTempStore":
        return self

    def __exit__(self, *_args: object) -> None:
        self.cleanup()


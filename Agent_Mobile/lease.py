"""One host process per selected device. The OS releases the lock after a crash."""

from __future__ import annotations
import os
from pathlib import Path
import tempfile
import uuid

from .common import Halt


class Lease:
    def __init__(self, serial, root=None):
        # Keep the pre-rename OS lock namespace to exclude older clients too.
        directory = Path(root or tempfile.gettempdir()) / "agent-android-locks"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = uuid.uuid5(uuid.NAMESPACE_OID, "agent-android/" + serial).hex
        self.file = (directory / (name + ".lock")).open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise Halt(
                "Device already in use or lock unavailable. Close the other session."
            ) from exc

    def close(self):
        self.file.close()

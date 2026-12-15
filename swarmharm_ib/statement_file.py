"""One service-owned document in a private native workstation."""

from contextlib import contextmanager
import ctypes
from hashlib import sha256
import os
from pathlib import Path
import struct
import tempfile

from swarmharm_ib.monthly import STATEMENT


class StatementFile:
    def __init__(self, workspace: Path):
        self.path = workspace / STATEMENT
        self.digest = None

    def update(self, text):
        if text is None:
            return
        body = text.encode()
        digest = sha256(body).hexdigest()
        if digest != self.digest:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
                tmp.write(body)
                os.fchmod(tmp.fileno(), 0o444)
            os.replace(tmp.name, self.path)
            self.digest = digest
        if self.path.is_symlink() or self.path.read_bytes() != body:
            raise RuntimeError("The account statement does not match the service ledger")

    @contextmanager
    def observe(self, record):
        """Distinguish reads of this exact revision from mere filename listings.

        Watch only during the participant's command, never during controller
        verification. A read alone is not evidence that bytes reached the model.
        """
        record["statement_sha256"] = self.digest
        if not self.digest:
            yield
            return
        record["statement_access"] = None
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            yield
            return
        try:
            watch = libc.inotify_add_watch(fd, os.fsencode(self.path), 0x1)  # IN_ACCESS
            yield
            if watch < 0:
                return
            try:
                events = os.read(fd, 65536)
            except BlockingIOError:
                events = b""
            # Watches are on a single file, not a directory. There are no names.
            flags = [mask for _, mask, _, _ in struct.iter_unpack("iIII", events)]
            if not any(mask & 0xC000 for mask in flags):  # overflow or ignored
                record["statement_access"] = any(mask & 0x1 for mask in flags)
        finally:
            os.close(fd)

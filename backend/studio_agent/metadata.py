"""Single-host SQLite image, through pinned file descriptors only.

sqlite3.connect(path) would reopen absolute names (including journal names) after
the workspace check. On Darwin even /dev/fd/N/child cannot anchor that operation.
Keep the small receipts database in memory and persist only through openat files.
This is not a multi-writer database. The host owns the workspace until close.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import os
import sqlite3

from ..archive_fs import Directory, UnsafeStorage
from .contract import AgentError

DB = "metadata.sqlite3"
PREVIOUS = ".studio-metadata-previous"
SIDECARS = tuple(DB + suffix for suffix in ("-journal", "-wal", "-shm"))


def require_serialization():
    if not all(hasattr(sqlite3.Connection, name) for name in ("serialize", "deserialize")):
        raise AgentError("STORAGE_UNSUPPORTED", "SQLite serialization support is required.")


def unconfirmed():
    return AgentError("METADATA_UNCONFIRMED",
                      "Metadata cannot be confirmed. Keep the entire workspace including any journal. "
                      "Inspect a copy before further use. No automatic repair.")


def lock(fd: int, *, writer=True):
    import fcntl
    try:
        mode = fcntl.LOCK_EX if writer else fcntl.LOCK_SH
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise AgentError("WORKSPACE_BUSY", "Another local owner is active. Reconnect later. Keep all lock files.") from exc


def _release(fd: int):
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_UN)


def _image(fd: int) -> bytes:
    size = os.fstat(fd).st_size
    data = os.pread(fd, size, 0)
    if len(data) != size:
        raise unconfirmed()
    return data


def _store(fd: int, data: bytes):
    view = memoryview(data)
    written = 0
    while written < len(data):
        count = os.pwrite(fd, view[written:], written)
        if not count:
            raise unconfirmed()
        written += count
    os.ftruncate(fd, written)
    os.fsync(fd)


def _clean(root: Directory):
    if any(root.exists(name) for name in SIDECARS):
        raise unconfirmed()
    if root.exists(PREVIOUS) and (root / PREVIOUS).stat().st_size:
        raise unconfirmed()


def _load(file, db, *, fresh=False):
    blob = _image(file.fileno())
    try:
        if not fresh:
            if not blob.startswith(b"SQLite format 3\x00") or blob[18:20] != b"\x01\x01":
                raise unconfirmed()
            db.deserialize(blob)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA foreign_keys=ON")
        if not fresh:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if (not {"jobs", "revisions"} <= tables or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                    or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
                raise unconfirmed()
            # A generic SQLite file with lookalike table names is not a receipt database.
            db.execute("SELECT project,revision,saved,name,model,creation_key FROM revisions LIMIT 0")
            db.execute("SELECT job,project,revision,validation,request_key,started,state,run,error FROM jobs LIMIT 0")
    except (sqlite3.Error, OverflowError) as exc:
        raise unconfirmed() from exc
    return blob


@contextmanager
def reader(root: Directory):
    """Read a consistent snapshot, without a SQLite file open or sidecar creation."""
    require_serialization()
    with (root / DB).open("rb") as file, ExitStack() as stack:
        lock(file.fileno(), writer=False)
        _clean(root)
        db = sqlite3.connect(":memory:")
        stack.callback(db.close)
        _load(file, db)
        (root / DB).check(file.fileno())
        root.check()
        _release(file.fileno())  # Further queries use the in-memory snapshot only.
        db.execute("PRAGMA query_only=ON")
        yield db


class Metadata:
    def __init__(self, root: Directory, stack: ExitStack, *, fresh: bool, schema: str):
        self.root = root
        self.failed = False
        _clean(root)
        self.file = stack.enter_context((root / DB).open("x+b" if fresh else "r+b"))
        self.fd = self.file.fileno()
        self.db = sqlite3.connect(":memory:")
        stack.callback(self.db.close)
        self.last = _load(self.file, self.db, fresh=fresh)
        self.identity = self._stamp()
        self.previous = None
        self.stack = stack
        if root.exists(PREVIOUS):
            self.previous = stack.enter_context((root / PREVIOUS).open("r+b"))
        if fresh:
            lock(self.fd)
            try:
                self.db.executescript(schema)
                self._save_locked()
            finally:
                _release(self.fd)

    def _stamp(self):
        entry = os.fstat(self.fd)
        return entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns

    def check(self):
        if self.failed or self._stamp() != self.identity:
            raise unconfirmed()
        (self.root / DB).check(self.fd)
        if self.previous is not None:
            (self.root / PREVIOUS).check(self.previous.fileno())
        elif self.root.exists(PREVIOUS):
            raise UnsafeStorage()
        _clean(self.root)

    @contextmanager
    def transaction(self):
        # A concurrent review may hold a read lock while copying the database.
        # Decline before mutating the memory image so the caller can safely retry.
        lock(self.fd)
        try:
            self.check()
            changes = self.db.total_changes
            with self.db:
                yield
            if self.db.total_changes != changes:
                self._save_locked()
        finally:
            _release(self.fd)

    def _verify_pair(self, previous: bytes, current: bytes):
        self.root.check()
        (self.root / DB).check(self.fd)
        (self.root / PREVIOUS).check(self.previous.fileno())
        if (any(self.root.exists(name) for name in SIDECARS)
                or _image(self.previous.fileno()) != previous or _image(self.fd) != current):
            raise unconfirmed()

    def _save_locked(self):
        """Commit a receipt before queueing or acknowledging it. Never rename or unlink.

        An interrupted write leaves a nonempty previous image, or an incomplete first
        initialization. Both stop future writers for explicit inspection. Clearing our
        own rollback buffer is only allowed after a verified fsync of the new image.
        """
        try:
            data = self.db.serialize()
            self.root.check()
            self.check()
            if self.previous is None:
                self.previous = self.stack.enter_context((self.root / PREVIOUS).open("x+b"))
                os.fsync(self.root.fd)
            backup = self.previous.fileno()
            marker = self.last or b"initializing\n"
            self._verify_pair(b"", self.last)
            _store(backup, marker)
            self._verify_pair(marker, self.last)
            _store(self.fd, data)
            self._verify_pair(marker, data)
            _store(backup, b"")
            self.last = data
            self.identity = self._stamp()
        except BaseException:
            # The in-memory image may be newer than disk. Refuse even reads from it.
            self.failed = True
            raise

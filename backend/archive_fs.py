"""Small POSIX capability layer for local CSI storage. Display paths never perform I/O.

A handle pins each directory across checks, readers and publication. Every name passed to
the kernel is one component, relative to a held parent; no fallback to a replacing rename.
"""
from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import stat
import sys
from uuid import uuid4


_HAS_OPENAT = os.open in os.supports_dir_fd


class UnsafeStorage(OSError):
    def __init__(self, reason="Changed or indirect storage location"):
        super().__init__(errno.EPERM, reason)


def _component(name: str) -> str:
    if not isinstance(name, str) or name in ("", ".", "..") or any(c in name for c in ("/", "\\", "\0")):
        raise UnsafeStorage("Expected one local storage name")
    return name


def agent_root(path: Path) -> Path:
    """Accept only absolute paths, with the stock, root-owned Darwin aliases expanded once."""
    path = Path(path)
    if os.name != "posix" or path.anchor != "/" or ".." in path.parts or len(path.parts) < 2:
        raise UnsafeStorage("Expected a dedicated absolute local POSIX directory")
    if sys.platform == "darwin" and path.parts[1] in ("tmp", "var"):
        alias = Path("/") / path.parts[1]
        entry = alias.lstat()
        if stat.S_ISLNK(entry.st_mode):
            expected = Path("/private") / alias.name
            if entry.st_uid != 0 or os.readlink(alias) not in (str(expected), str(expected)[1:]):
                raise UnsafeStorage("Unexpected system link")
            path = expected.joinpath(*path.parts[2:])
    for name in path.parts[1:]:
        _component(name)
    return path


def _open_dir(name: str, parent: int | None = None) -> int:
    if os.name != "posix" or not _HAS_OPENAT:
        raise UnsafeStorage("Directory-relative storage unavailable")
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.ELOOP, errno.EMLINK):
            raise UnsafeStorage() from exc
        raise


def _next(parent: int, name: str, *, create=False, exclusive=False) -> int:
    _component(name)
    if create or exclusive:
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent)
        except FileExistsError:
            if exclusive:
                raise
    return _open_dir(name, parent)


def _walk(path: Path, create=False) -> int:
    if path.anchor != "/":
        raise UnsafeStorage()
    fd = _open_dir("/")
    try:
        for name in path.parts[1:]:
            child = _next(fd, name, create=create)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _regular(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise UnsafeStorage("Expected a private regular file, without links")


def same(first: int, second: int):
    if not os.path.samestat(os.fstat(first), os.fstat(second)):
        raise UnsafeStorage()


class Directory:
    """Owned descriptor with a display path. Children keep their parents alive."""
    def __init__(self, path: Path, fd: int, parent: Directory | None = None):
        self.path, self.fd, self.parent = path, fd, parent

    @classmethod
    def open(cls, path: Path, *, create=False):
        return cls(path, _walk(path, create=create))

    def close(self):
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            os.close(fd)

    def __del__(self):
        self.close()

    def check(self):
        if self.fd < 0:
            raise UnsafeStorage()
        check = _walk(self.path)
        try:
            same(self.fd, check)
        finally:
            os.close(check)

    def child(self, name: str, *, create=False, exclusive=False) -> Directory:
        if create or exclusive:
            self.check()
        fd = _next(self.fd, name, create=create, exclusive=exclusive)
        return Directory(self.path / name, fd, self)

    def names(self) -> list[str]:
        return os.listdir(self.fd)

    def entry(self, name: str):
        return os.stat(_component(name), dir_fd=self.fd, follow_symlinks=False)

    def exists(self, name: str) -> bool:
        try:
            self.entry(name)
            return True
        except FileNotFoundError:
            return False

    def __truediv__(self, name: str) -> BoundFile:
        return BoundFile(self, _component(name))

    def member(self, name: str) -> BoundFile:
        if not isinstance(name, str):
            raise UnsafeStorage()
        *components, leaf = name.split("/")
        parent = self
        for item in components:
            parent = parent.child(item)
        return parent / leaf


class BoundFile:
    """Only regular files. Writes exclusively create a new name and never truncate an existing file."""
    def __init__(self, parent: Directory, name: str):
        self.parent, self.name = parent, name

    def check(self, fd: int):
        st = os.fstat(fd)
        _regular(st)
        if not os.path.samestat(st, self.parent.entry(self.name)):
            raise UnsafeStorage()

    def open(self, mode: str):
        flags = {"rb": os.O_RDONLY, "r+b": os.O_RDWR,
                 "xb": os.O_WRONLY | os.O_EXCL | os.O_CREAT,
                 "x+b": os.O_RDWR | os.O_EXCL | os.O_CREAT}[mode]
        if mode != "rb":
            self.parent.check()
        if not mode.startswith("x"):
            _regular(self.parent.entry(self.name))
        fd = os.open(self.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.parent.fd)
        try:
            self.check(fd)
            return os.fdopen(fd, mode.replace("x", "w"))
        except BaseException:
            os.close(fd)
            raise

    def is_file(self):
        try:
            _regular(self.parent.entry(self.name))
            return True
        except FileNotFoundError:
            return False

    def read_bytes(self):
        with self.open("rb") as f:
            data = f.read()
            self.check(f.fileno())
            return data

    def write_bytes(self, data):
        with self.open("xb") as f:
            f.write(data)
            f.flush()
            self.check(f.fileno())

    def write_text(self, data, encoding="utf-8"):
        self.write_bytes(data.encode(encoding))

    def stat(self):
        info = self.parent.entry(self.name)
        _regular(info)
        return info


class Stage:
    """An unpublished archive has no path-based cleanup or implicit finalizer."""
    def __init__(self, parent: Directory):
        self.storage = parent.child(".stage-" + uuid4().hex, exclusive=True)
        self.name = str(self.storage.path)

    @classmethod
    def adopt(cls, storage):
        stage = cls.__new__(cls)
        stage.storage, stage.name = storage, str(storage.path)
        return stage

    def cleanup(self):
        # Never unlink a path on failure, cancellation, shutdown or destruction.
        self.storage.close()


def rename_exclusive(parent: Directory, source: Directory, destination: str) -> None:
    """Atomically move a stage iff *no* entry occupies the destination name."""
    if sys.platform == "darwin":
        # <sys/stdio.h> RENAME_EXCL | RENAME_NOFOLLOW_ANY
        symbol, flags = "renameatx_np", 0x00000004 | 0x00000010
    elif sys.platform.startswith("linux"):
        symbol, flags = "renameat2", 1  # <linux/fs.h> RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, "Exclusive archive publication unavailable")
    call = getattr(ctypes.CDLL(None, use_errno=True), symbol, None)
    if call is None:
        raise OSError(errno.ENOTSUP, "Exclusive archive publication unavailable")
    call.restype = ctypes.c_int
    call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    name = _component(source.path.name)
    target = os.fsencode(_component(destination))

    def move(old, new):
        if call(parent.fd, os.fsencode(old), parent.fd, new, flags):
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))

    parent.check()
    if not os.path.samestat(os.fstat(source.fd), parent.entry(name)):
        raise UnsafeStorage()
    if parent.exists(destination):
        raise FileExistsError(errno.EEXIST, "Archive name occupied")

    # Neither kernel API compares the source inode. Claim the exposed stage
    # under a fresh hidden name first. A last-instant swap of the original
    # name can only reach quarantine. Never move it back or delete it.
    source.check()
    claim = ".stage-" + uuid4().hex
    move(name, os.fsencode(claim))
    source.path = parent.path / claim
    source.check()
    parent.check()
    # The final name is exclusive too. A writer with access to the private
    # claim can still race this syscall. The caller rechecks the opened tree.
    move(claim, target)

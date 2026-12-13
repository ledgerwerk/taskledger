from __future__ import annotations

import os
from pathlib import Path

from ledgercore.atomic import (
    atomic_write_text as _atomic_write_text,
)
from ledgercore.errors import AtomicWriteError

from taskledger.errors import LaunchError

_FAST_TEST_IO_ENV = "TASKLEDGER_TEST_FAST_IO"


def atomic_write_text(path: Path, contents: str) -> None:
    """Atomically replace a text file and synchronize the write.

    Effects:
    filesystem-write
    """
    try:
        _atomic_write_text(
            path,
            contents,
            normalize=False,
            fsync=True,
            fast_io_env_var=_FAST_TEST_IO_ENV,
        )
    except AtomicWriteError as exc:
        raise LaunchError(f"Failed to atomically write {path}: {exc}") from exc


def atomic_create_text(path: Path, contents: str) -> None:
    """Create a file only if it does not already exist.

    Effects:
    filesystem-write

    post[]: path.exists()
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError as exc:
        raise LaunchError(f"Lock already exists: {path}") from exc
    except OSError as exc:
        raise LaunchError(f"Failed to create {path}: {exc}") from exc
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents.encode("utf-8"))
            if not os.environ.get(_FAST_TEST_IO_ENV):
                stream.flush()
                os.fsync(stream.fileno())
        if not os.environ.get(_FAST_TEST_IO_ENV):
            try:
                directory_fd = os.open(path.parent, os.O_RDONLY)
            except OSError:
                pass
            else:
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
    except OSError as exc:
        path.unlink(missing_ok=True)
        raise LaunchError(f"Failed to create {path}: {exc}") from exc

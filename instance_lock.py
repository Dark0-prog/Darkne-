"""Block duplicate pollers sharing the same Railway data volume (Linux)."""
from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


@contextmanager
def single_poller(db_path: str) -> Iterator[None]:
    """Keep an OS lock until shutdown; automatically release after a crash.

    This cannot lock another server that does not share the DB volume.
    """
    if db_path == ':memory:':
        raise ValueError('The Telegram poller requires a persistent DB path')
    folder = Path(db_path).resolve().parent
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(folder / '.localshop-poller.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                'یک نسخه دیگر ربات روی همین دیتابیس در حال اجراست؛ '
                'فقط یک Polling مجاز است.'
            ) from exc
        yield
    finally:
        os.close(fd)  # Closing the descriptor also releases its flock.

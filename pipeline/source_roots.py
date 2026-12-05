"""Resolve Macro raw, rent, and inbox directories.

``CH2_SOURCE_ROOT`` set:
    raw is ``<CH2_SOURCE_ROOT>/macro_raw``, rent is ``<CH2_SOURCE_ROOT>/rent``,
    and files created this month go to ``<CH2_SOURCE_ROOT>/inbox``.
Unset:
    raw and inbox are ``<repo>/raw``, rent is ``<repo>/임대시장``.

If raw or rent is not on disk, raise ``SourceRootError``. When the
environment variable is unset and the repository directory is missing too,
the message is ``CH2_SOURCE_ROOT를 설정하라``. Inbox is created when the
environment variable is set and the folder is missing.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_NAME = "CH2_SOURCE_ROOT"
MISSING_MESSAGE = "CH2_SOURCE_ROOT를 설정하라"


class SourceRootError(FileNotFoundError):
    """The source directory cannot be resolved."""


def _env_root() -> Path | None:
    value = os.environ.get(ENV_NAME, "").strip()
    if not value:
        return None
    return Path(value)


def _require(path: Path, *, from_env: bool) -> Path:
    if path.is_dir():
        return path
    if from_env:
        raise SourceRootError(f"{MISSING_MESSAGE} ({path} 없음)")
    raise SourceRootError(MISSING_MESSAGE)


def macro_raw_dir(repo: Path) -> Path:
    env = _env_root()
    if env is not None:
        return _require(env / "macro_raw", from_env=True)
    return _require(Path(repo) / "raw", from_env=False)


def rent_dir(repo: Path) -> Path:
    env = _env_root()
    if env is not None:
        return _require(env / "rent", from_env=True)
    return _require(Path(repo) / "임대시장", from_env=False)


def inbox_dir(repo: Path) -> Path:
    """Where monthly steps that create or replace files write.

    With ``CH2_SOURCE_ROOT``, this is ``<root>/inbox`` (created if missing).
    Without it, this is the repository ``raw`` directory, same as
    ``macro_raw_dir``.
    """
    env = _env_root()
    if env is not None:
        path = env / "inbox"
        path.mkdir(parents=True, exist_ok=True)
        return path
    return macro_raw_dir(repo)

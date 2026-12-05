"""Resolve Macro raw and rent directories.

``CH2_SOURCE_ROOT`` set:
    raw is ``<CH2_SOURCE_ROOT>/macro_raw``, rent is ``<CH2_SOURCE_ROOT>/rent``.
Unset:
    raw is ``<repo>/raw``, rent is ``<repo>/임대시장``.

If that directory is not on disk, raise ``SourceRootError``. When the
environment variable is unset and the repository directory is missing too,
the message is ``CH2_SOURCE_ROOT를 설정하라``.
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

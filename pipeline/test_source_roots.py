"""CH2_SOURCE_ROOT 있음 / 없음 / 둘 다 없음."""

from __future__ import annotations

import os
from pathlib import Path

import source_roots
from source_roots import MISSING_MESSAGE, SourceRootError, macro_raw_dir, rent_dir


def _without_env():
    saved = os.environ.pop(source_roots.ENV_NAME, None)
    return saved


def _restore(saved: str | None) -> None:
    if saved is None:
        os.environ.pop(source_roots.ENV_NAME, None)
    else:
        os.environ[source_roots.ENV_NAME] = saved


def test_env_set(tmp_path: Path) -> None:
    saved = _without_env()
    try:
        root = tmp_path / "src"
        (root / "macro_raw").mkdir(parents=True)
        (root / "rent").mkdir()
        repo = tmp_path / "repo"
        (repo / "raw").mkdir(parents=True)
        (repo / "임대시장").mkdir()
        os.environ[source_roots.ENV_NAME] = str(root)
        assert macro_raw_dir(repo) == root / "macro_raw"
        assert rent_dir(repo) == root / "rent"
    finally:
        _restore(saved)


def test_env_unset_uses_repo(tmp_path: Path) -> None:
    saved = _without_env()
    try:
        repo = tmp_path / "repo"
        (repo / "raw").mkdir(parents=True)
        (repo / "임대시장").mkdir()
        assert macro_raw_dir(repo) == repo / "raw"
        assert rent_dir(repo) == repo / "임대시장"
    finally:
        _restore(saved)


def test_both_missing(tmp_path: Path) -> None:
    saved = _without_env()
    try:
        repo = tmp_path / "empty"
        repo.mkdir(parents=True)
        try:
            macro_raw_dir(repo)
            raise AssertionError("raw should fail")
        except SourceRootError as exc:
            assert str(exc) == MISSING_MESSAGE
        try:
            rent_dir(repo)
            raise AssertionError("rent should fail")
        except SourceRootError as exc:
            assert str(exc) == MISSING_MESSAGE
    finally:
        _restore(saved)


def test_env_set_missing_does_not_fall_back(tmp_path: Path) -> None:
    saved = _without_env()
    try:
        root = tmp_path / "src"
        root.mkdir(parents=True)
        repo = tmp_path / "repo"
        (repo / "raw").mkdir(parents=True)
        os.environ[source_roots.ENV_NAME] = str(root)
        try:
            macro_raw_dir(repo)
            raise AssertionError("missing env path should fail")
        except SourceRootError as exc:
            assert MISSING_MESSAGE in str(exc)
            assert "macro_raw" in str(exc)
    finally:
        _restore(saved)


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        test_env_set(root / "a")
        test_env_unset_uses_repo(root / "b")
        test_both_missing(root / "c")
        test_env_set_missing_does_not_fall_back(root / "d")
    print("ok")

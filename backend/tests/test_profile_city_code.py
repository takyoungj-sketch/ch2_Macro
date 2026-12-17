"""IMP-028: 지역 프로필의 「시 전체」 번호는 이력으로 바꾸지 않는다."""
from __future__ import annotations

import pytest

from app.regional_profile import router


@pytest.fixture
def history(monkeypatch):
    """나뉜 옛 시군구 41590 이 한 구(41591)로 바뀌어 버리는 이력을 흉내낸다."""
    mapping = {"41590": "41591", "41590250": "41591250"}
    monkeypatch.setattr(
        router, "resolve_to_canonical", lambda db, codes: [mapping.get(c, c) for c in codes]
    )


@pytest.mark.parametrize(
    "level,code,expected",
    [
        ("city", "41590", "41590"),
        ("CITY", " 41590 ", "41590"),
        ("sigungu", "41590", "41591"),
        ("eupmyeondong", "4159025000", "41591250"),
    ],
)
def test_canonical_profile_code(history, level, code, expected):
    assert router._canonical_profile_code(None, region_level=level, region_code=code) == expected

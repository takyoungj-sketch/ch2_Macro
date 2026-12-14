import sys
from types import SimpleNamespace

import pytest

from pipeline.rent import import_sangkwon
from pipeline.rent.import_sangkwon import (
    ImportValidationError,
    RETAIL_ASSETS,
    _is_local_engine,
    align_office_codes,
    validate_facts,
)


def _fact(asset: str, year: int, quarter: int, name: str = "서울", code: str = "1234567") -> dict:
    return {
        "asset_kind": asset,
        "year": year,
        "quarter": quarter,
        "sec_nm": name,
        "reb_code": code,
    }


def _retail_facts(*quarters: tuple[int, int]) -> list[dict]:
    return [_fact(asset, year, quarter) for asset in RETAIL_ASSETS for year, quarter in quarters]


def test_validate_facts_joins_office_q3_and_keeps_retail_history() -> None:
    office_history = [_fact("office", 2026, 2)]
    office_latest = [_fact("office", 2026, 2), _fact("office", 2026, 3)]
    retail_history = _retail_facts((2026, 1), (2026, 2))
    retail_latest = _retail_facts((2026, 1), (2026, 2), (2026, 3))

    facts = validate_facts(office_history, office_latest, retail_history, retail_latest)

    assert [(row["year"], row["quarter"]) for row in facts if row["asset_kind"] == "office"] == [
        (2026, 2),
        (2026, 3),
    ]
    assert len(facts) == len(office_history) + len(retail_latest) + 1


def test_validate_facts_rejects_office_code_length_change() -> None:
    with pytest.raises(ImportValidationError, match="코드 자릿수"):
        validate_facts(
            [_fact("office", 2026, 2, code="1234567")],
            [_fact("office", 2026, 3, code="12345678")],
            _retail_facts((2026, 2)),
            _retail_facts((2026, 2), (2026, 3)),
        )


def test_align_office_codes_uses_q3_code_for_same_region() -> None:
    history = [_fact("office", 2026, 2, name="공덕역", code="1114024")]
    latest = [_fact("office", 2026, 3, name="공덕역", code="11114120")]

    aligned, remapped = align_office_codes(history, latest)

    assert remapped == 1
    assert aligned[0]["reb_code"] == "11114120"


def test_validate_facts_rejects_retail_history_shrink() -> None:
    with pytest.raises(ImportValidationError, match="과거 분기가 줄었습니다"):
        validate_facts(
            [_fact("office", 2026, 2)],
            [_fact("office", 2026, 3)],
            _retail_facts((2026, 1), (2026, 2)),
            _retail_facts((2026, 2), (2026, 3)),
        )


@pytest.mark.parametrize("host, expected", [("localhost", True), ("127.0.0.1", True), ("db.prod", False)])
def test_only_local_database_hosts_are_allowed(host: str, expected: bool) -> None:
    engine = SimpleNamespace(url=SimpleNamespace(host=host))
    assert _is_local_engine(engine) is expected


def _run_dry(monkeypatch, tmp_path, argv: list[str]) -> tuple[int, list]:
    """파일 읽기를 가짜로 바꾸고 main()을 --dry-run으로 돌려 연 경로를 돌려준다."""
    folder = tmp_path / "rent" / "B.상업용"
    (folder / "상권구획도(업로드용)").mkdir(parents=True)
    for name in (
        import_sangkwon.HISTORY_XLSX_NAME,
        import_sangkwon.OFFICE_XLSX_NAME,
        import_sangkwon.RETAIL_XLSX_NAME,
    ):
        (folder / name).write_bytes(b"")
    (folder / "상권구획도(업로드용)" / "상권구획도2024.shp").write_bytes(b"")
    monkeypatch.setenv("CH2_SOURCE_ROOT", str(tmp_path))

    opened: list = []

    def fake_parse(path, allowed_assets=None):
        opened.append(path)
        if path.name == import_sangkwon.OFFICE_XLSX_NAME:
            rows = [_fact("office", 2026, 3)]
        elif path.name == import_sangkwon.RETAIL_XLSX_NAME:
            rows = _retail_facts((2026, 2), (2026, 3))
        else:
            rows = [_fact("office", 2026, 2)] + _retail_facts((2026, 2))
        return [{**r, "sido": "서울", "metric": "rent", "floor_band": "all", "floor_label": ""} for r in rows]

    def fail_engine():
        raise AssertionError("dry-run must not open the database")

    def fake_polygons(path):
        opened.append(path)
        return [{}]

    monkeypatch.setattr(import_sangkwon, "parse_workbook", fake_parse)
    monkeypatch.setattr(import_sangkwon, "load_polygons", fake_polygons)
    monkeypatch.setattr(import_sangkwon, "get_rent_engine", fail_engine)
    monkeypatch.setattr(sys, "argv", ["import_sangkwon.py", "--dry-run", *argv])
    return import_sangkwon.main(), opened


def test_defaults_come_from_source_root_and_dry_run_skips_database(monkeypatch, tmp_path) -> None:
    code, opened = _run_dry(monkeypatch, tmp_path, [])

    folder = tmp_path / "rent" / "B.상업용"
    assert code == 0
    assert opened == [
        folder / "상권구획도(업로드용)" / "상권구획도2024.shp",
        folder / import_sangkwon.HISTORY_XLSX_NAME,
        folder / import_sangkwon.OFFICE_XLSX_NAME,
        folder / import_sangkwon.RETAIL_XLSX_NAME,
    ]


def test_dedupe_facts_keeps_the_last_row_of_the_same_key() -> None:
    base = {"sec_nm": "기타", "asset_kind": "office", "metric": "rent",
            "floor_band": "all", "floor_label": "", "year": 2026, "quarter": 3}

    rows = import_sangkwon.dedupe_facts([{**base, "value": 1}, {**base, "value": 2}])

    assert [r["value"] for r in rows] == [2]

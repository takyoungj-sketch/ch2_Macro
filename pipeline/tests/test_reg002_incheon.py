"""REG-002 인천 정리 스크립트 시험. DB 쓰기 없음(실 DB 시험은 ch2_ro READ ONLY, 접속 안 되면 skip)."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sys

import psycopg2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oneoff import reg002_incheon as reg  # noqa: E402
from transaction_hash import hash_from_series  # noqa: E402


@pytest.fixture(scope="module")
def master():
    return reg.parse_master(reg.DEFAULT_MASTER)


# ---------------------------------------------------------------- 대응표
def test_mapping_is_80_rows_one_to_one_and_matches_master(master):
    assert len(reg.MAPPING_ROWS) == 80
    assert len(set(reg.OLD_CODES)) == len(set(reg.NEW_CODES)) == 80
    reg.validate_mapping(master)
    for old, new, old_sgg, new_sgg, dong in reg.MAPPING_ROWS:
        assert master[old] == (old_sgg, dong, "존재")
        assert master[new] == (new_sgg, dong, "존재")
        assert new[:5] in reg.SIGUNGU_CANDIDATES[old[:5]]


def test_mapping_matches_survey_a1(master):
    """SURVEY A-1: 이름만으로 1:1 78개 + 동명이인 금곡동(옛 2·새 2)."""
    names = [row[4] for row in reg.MAPPING_ROWS]
    assert sum(names.count(n) == 1 for n in names) == 78
    assert {n for n in names if names.count(n) > 1} == {"금곡동"}


def test_geumgok_is_split_by_sigungu():
    assert reg.OLD_TO_NEW["2814010600"] == "2812510600"  # 동구 → 제물포구
    assert reg.OLD_TO_NEW["2826011800"] == "2829010700"  # 서구 → 검단구


def test_ambiguous_or_missing_name_stops(master):
    ambiguous = {**master, "2815519900": ("영종구", "만석동", "존재")}
    with pytest.raises(reg.Undecidable, match="판정 불가 1건"):
        reg.derive_mapping(ambiguous)
    missing = {k: v for k, v in master.items() if k != "2812510100"}
    with pytest.raises(reg.Undecidable, match="판정 불가 1건"):
        reg.derive_mapping(missing)


# ---------------------------------------------------------------- 토지·link 분류
def land_row(i, new_hash, old_hash=None):
    return reg.LandRow(i, old_hash or f"old{i}", "2811010100", "2812510800", new_hash)


def test_classify_land_three_cases():
    plan = reg.classify_land(
        [land_row(4, "same"), land_row(1, "dup"), land_row(2, "free"), land_row(3, "same")], {"dup"}
    )
    assert [(p.row.id, p.action) for p in plan] == [
        (1, "delete"), (2, "move"), (3, "move"), (4, "delete_internal"),
    ]


def test_classify_links_three_cases():
    plan = reg.classify_land(
        [land_row(1, "a"), land_row(2, "b"), land_row(3, "c"), land_row(4, "d")], {"a", "b"}
    )
    links = reg.classify_links(plan, {"old1", "old2", "old3"}, {"a"})
    assert {(x.old_hash, x.new_hash, x.action) for x in links} == {
        ("old1", "a", "delete"),  # 짝에 link 있음
        ("old2", "b", "relocate"),  # 짝에 link 없음
        ("old3", "c", "rekey"),  # 이동 행
    }


def test_classify_links_never_gives_two_links_to_one_hash():
    plan = reg.classify_land([land_row(1, "x"), land_row(2, "x")], set())
    links = reg.classify_links(plan, {"old1", "old2"}, set())
    assert [(x.old_hash, x.action) for x in links] == [("old1", "rekey"), ("old2", "delete")]


def test_moved_row_adopts_orphan_link_already_on_new_hash():
    plan = reg.classify_land([land_row(1, "x")], set())
    links = reg.classify_links(plan, {"old1"}, {"x"})
    assert [(x.old_hash, x.new_hash, x.action) for x in links] == [("old1", "x", "delete_adopt")]


def test_new_hash_uses_loader_function():
    import clean

    row = {
        "beopjungri_code": "2812510800", "contract_year": 2020, "contract_month": 3,
        "contract_date": date(2020, 3, 7), "lot_display": "1*", "area_sqm": 10.5,
        "total_price_10k": 2000, "is_cancelled": False,
    }
    assert reg.hash_from_series is hash_from_series
    assert reg.land_hash_for_row(row) == hash_from_series(row) == clean._make_hash(row)
    assert reg.land_hash_for_row({**row, "beopjungri_code": "2811010100"}) != reg.land_hash_for_row(row)


# ---------------------------------------------------------------- apply 가드
def write_guard_files(tmp_path, *, bad_sha=False, mapping=None):
    lines = ["db|bytes|sha256|pg_restore_list_items|path"]
    for db in reg.DB_NAMES:
        dump = tmp_path / f"{db}.dump"
        dump.write_bytes(db.encode())
        digest = "0" * 64 if bad_sha else hashlib.sha256(db.encode()).hexdigest()
        lines.append(f"{db}|{dump.stat().st_size}|{digest}|10|{dump}")
    manifest = tmp_path / "MANIFEST.txt"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps({
            "kind": reg.BASELINE_KIND, "with_checksums": True,
            "mapping_sha256": mapping or reg.mapping_sha(),
            "databases": {db: {} for db in reg.DB_NAMES},
        }),
        encoding="utf-8",
    )
    return manifest, baseline


@pytest.fixture
def no_connect(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("가드 전에 DB에 접속함")

    monkeypatch.setattr(reg, "connect", refuse)


def run_apply(manifest, baseline, *extra):
    return reg.main(["--apply", "--manifest", str(manifest), "--baseline", str(baseline), *extra])


def test_apply_refuses_without_manifest_or_baseline(tmp_path, no_connect):
    manifest, baseline = write_guard_files(tmp_path)
    for pair in ((tmp_path / "none.txt", baseline), (manifest, tmp_path / "none.json")):
        with pytest.raises(RuntimeError, match="requires existing MANIFEST"):
            run_apply(*pair)


def test_apply_refuses_sha_mismatch(tmp_path, no_connect):
    manifest, baseline = write_guard_files(tmp_path, bad_sha=True)
    with pytest.raises(RuntimeError, match="SHA mismatch"):
        run_apply(manifest, baseline, "--verify-sha")


def test_apply_refuses_bad_manifest_or_foreign_baseline(tmp_path, no_connect):
    manifest, baseline = write_guard_files(tmp_path, mapping="다른 대응표")
    with pytest.raises(RuntimeError, match="different mapping"):
        run_apply(manifest, baseline)
    manifest.write_text("manifest\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="MANIFEST header"):
        run_apply(manifest, baseline)


def test_guards_pass_with_valid_files(tmp_path):
    manifest, baseline = write_guard_files(tmp_path)
    assert reg.ensure_apply_guards(manifest, baseline, verify_sha=True)["kind"] == reg.BASELINE_KIND


def test_default_guard_paths_are_monthly_backup_folder():
    assert reg.DEFAULT_BACKUP_MANIFEST == Path(r"D:\ch2\_db_backup\monthly-202612\MANIFEST.txt")
    assert reg.DEFAULT_BASELINE.parent == reg.DEFAULT_BACKUP_MANIFEST.parent


def test_baseline_never_overwrites(tmp_path, no_connect):
    existing = tmp_path / "b.json"
    existing.write_text("keep", encoding="utf-8")
    with pytest.raises(SystemExit):
        reg.main(["--baseline", str(existing)])
    assert existing.read_text(encoding="utf-8") == "keep"


def test_remote_host_is_refused(monkeypatch):
    monkeypatch.setenv("CH2_REG002_DB_HOST", "13.0.0.1")
    with pytest.raises(RuntimeError, match="non-local"):
        reg.connect("land_stats", read_only=True, timeout_ms=1000)


# ---------------------------------------------------------------- baseline 대조
def test_plan_must_match_baseline_unless_already_applied():
    links = {"delete": 1, "relocate": 0, "rekey": 0, "delete_adopt": 0, "orphan_code_only": 0}
    base = {"old_rows": 2, "delete_duplicate": 1, "move": 1, "delete_internal_overlap": 0,
            "moved_by_new_code": {"2812510800": 1}, "orphan_links_adopted": 0, "links": links}
    reg.check_plan_against_baseline(base, base)
    with pytest.raises(RuntimeError, match="differs from baseline"):
        reg.check_plan_against_baseline({**base, "move": 2}, base)
    done = {**base, "old_rows": 0, "links": {**links, "delete": 0}}
    reg.check_plan_against_baseline(done, base)  # 2회차: 할 일 없음


def test_expected_code_counts():
    before = {"code_counts": {"2811010100": 5, "2812510800": 7, "2817710100": 3}}
    assert reg.expected_code_counts("built_transactions", before, None) == {
        "2812510800": 12, "2817710100": 3,
    }
    assert reg.expected_code_counts(
        "land_transactions", before, {"moved_by_new_code": {"2812510800": 1}}
    ) == {"2812510800": 8, "2817710100": 3}


# ---------------------------------------------------------------- READ ONLY
def test_dry_run_and_baseline_only_open_read_only(monkeypatch):
    opened = []

    class Conn:
        def rollback(self):
            opened.append("rollback")

        def commit(self):
            raise AssertionError("dry-run이 COMMIT함")

        def close(self):
            pass

    def fake_connect(dbname, *, read_only, timeout_ms):
        opened.append((dbname, read_only))
        return Conn()

    monkeypatch.setattr(reg, "connect", fake_connect)
    monkeypatch.setattr(reg, "begin", lambda _c, *, read_only: opened.append(("begin", read_only)))
    monkeypatch.setattr(reg, "collect", lambda *_a, **_k: {})
    reg.collect_snapshot(master_path=reg.DEFAULT_MASTER, timeout_ms=0, checksums=True)
    assert opened == [
        step for db in reg.DB_NAMES for step in ((db, True), ("begin", True), "rollback")
    ]


@pytest.fixture(params=reg.DB_NAMES)
def ro_conn(request):
    try:
        conn = reg.connect(request.param, read_only=True, timeout_ms=60_000)
    except psycopg2.OperationalError as exc:
        pytest.skip(f"로컬 DB(ch2_ro) 접속 불가: {type(exc).__name__}")
    reg.begin(conn, read_only=True)
    yield request.param, conn
    conn.rollback()
    conn.close()


def test_live_connection_rejects_writes(ro_conn):
    _db, conn = ro_conn
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        reg.execute(conn, "CREATE TEMP TABLE reg002_should_fail (x int)")


PLAN_STAND_IN = {
    "reg002_land_plan p": "(SELECT 1::bigint id, ''::text action, ''::text new_code, ''::text new_hash) p",
    "reg002_link_plan p": (
        "(SELECT ''::char(64) old_hash, ''::text action, ''::char(64) new_hash, ''::text new_code) p"
    ),
}


def test_apply_statements_parse_against_real_schema(ro_conn):
    """적용 SQL을 PREPARE로 구문·열·형만 검사한다(실행하지 않음). 임시표는 같은 모양의 부질의로 바꾼다."""
    db, conn = ro_conn
    statements = [
        reg.update_codes_statement(t, reg.table_columns(conn, t))
        for t in (*reg.LEDGER_TABLES[db], *reg.AUXILIARY_TABLES[db])
        if t not in reg.READ_ONLY_LEDGERS and t not in ("land_transactions", reg.LINK_TABLE)
    ]
    if db == "land_stats":
        statements += [s for _name, s in reg.land_statements()]
    if reg.table_exists(conn, "region_code_history"):
        statements.append(reg.history_statement())
    assert statements
    for i, statement in enumerate(statements):
        text = statement.as_string(conn)
        for name, stand_in in PLAN_STAND_IN.items():
            text = text.replace(name, stand_in)
        assert "reg002_l" not in text
        reg.execute(conn, f"PREPARE reg002_p{i} AS {text}")


def test_update_statement_cuts_every_column_from_same_code(ro_conn):
    db, conn = ro_conn
    if db != "collective_stats":
        pytest.skip("집합 표로 한 번만 본다")
    text = reg.update_codes_statement(
        "collective_transactions", reg.table_columns(conn, "collective_transactions")
    ).as_string(conn)
    assert dict(re.findall(r'"(\w+_code)" = left\(m\.new_code, (\d+)\)', text)) == {
        "sigungu_code": "5", "eupmyeondong_code": "8", "beopjungri_code": "10",
    }
    assert text.count("('28") == 80
    assert "mapping_notes" in text

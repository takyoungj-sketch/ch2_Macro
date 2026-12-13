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
    links = reg.classify_links(plan, dict.fromkeys(["old1", "old2", "old3"], False), {"a": False})
    assert {(x.old_hash, x.new_hash, x.action) for x in links} == {
        ("old1", "a", "delete"),  # 짝에 link 있음
        ("old2", "b", "relocate"),  # 짝에 link 없음
        ("old3", "c", "rekey"),  # 이동 행
    }


def test_classify_links_never_gives_two_links_to_one_hash():
    plan = reg.classify_land([land_row(1, "x"), land_row(2, "x")], set())
    links = reg.classify_links(plan, {"old1": False, "old2": False}, {})
    assert [(x.old_hash, x.action) for x in links] == [("old1", "rekey"), ("old2", "delete")]


def test_moved_row_adopts_orphan_link_already_on_new_hash():
    plan = reg.classify_land([land_row(1, "x")], set())
    links = reg.classify_links(plan, {"old1": False}, {"x": False})
    assert [(x.old_hash, x.new_hash, x.action) for x in links] == [("old1", "x", "delete_adopt")]


@pytest.mark.parametrize("old_priced, new_priced, action", [
    (True, False, "keep_old"), (True, True, "delete"), (False, True, "delete"), (False, False, "delete"),
])
def test_link_with_price_is_kept(old_priced, new_priced, action):
    plan = reg.classify_land([land_row(1, "a")], {"a"})
    old, new = {"old1": old_priced}, {"a": new_priced}
    links = reg.classify_links(plan, old, new)
    assert [(x.old_hash, x.new_hash, x.action) for x in links] == [("old1", "a", action)]
    assert reg.price_balance(links, old, new) == {
        "removed_priced": int(old_priced and new_priced), "pairs_losing_price": 0,
    }


def test_priced_link_wins_among_several_old_links():
    plan = reg.classify_land([land_row(1, "x"), land_row(2, "x")], set())
    old = {"old1": False, "old2": True}
    links = reg.classify_links(plan, old, {"x": False})
    assert [(x.old_hash, x.action) for x in links] == [("old2", "keep_old"), ("old1", "delete")]
    assert reg.price_balance(links, old, {"x": False})["pairs_losing_price"] == 0


def test_price_balance_detects_loss():
    links = [reg.LinkPlanRow("old1", "a", "delete")]
    assert reg.price_balance(links, {"old1": True}, {"a": False})["pairs_losing_price"] == 1


def cancel_row(i, category="도", cancelled_hash="gone"):
    return reg.LandRow(i, f"old{i}", "2826011900", "2829010800", f"n{i}", cancelled_hash, category, i)


def test_move_candidate_with_cancelled_new_row_is_deleted():
    plan = reg.classify_land(
        [
            cancel_row(1),  # 같은 거래의 새 행이 해제
            cancel_row(2, category="잡"),  # 지목이 달라 같은 거래가 아님
            cancel_row(3, cancelled_hash="other"),  # 금액 등이 달라 hash가 다름
            cancel_row(4, cancelled_hash=None),  # 옛 행도 해제
        ],
        set(), {"gone": "도"},
    )
    assert [p.action for p in plan] == ["delete_cancelled", "move", "move", "move"]
    assert plan[0].target_hash == "gone" and plan[1].target_hash == "n2"


def test_same_hash_in_ledger_comes_before_cancelled_match():
    assert reg.classify_land([cancel_row(1)], {"n1"}, {"gone": "도"})[0].action == "delete"


# ---------------------------------------------------------------- raw
def test_unlinked_raw_simulation():
    assert reg.unlinked_after_apply(set(), {1, 2}, set()) == {1, 2}  # raw를 남기면 되살아난다
    assert reg.unlinked_after_apply(set(), {1, 2}, {1, 2, 3}) == set()
    assert reg.unlinked_after_apply({9}, {1}, {1}) == {9}  # 전부터 미연결이던 raw는 남는다


def test_unlinked_reasons_three_ways(monkeypatch):
    """원천 raw를 loader와 같은 함수로 정제해, 원장의 옛·새 hash와 견준다."""
    import clean

    def raw(i, lot):
        return (i, 2020, 3, {
            "sigungu_name": "인천광역시 중구 운서동", "lot_number": lot, "land_category": "대",
            "zone_type": "자연녹지", "contract_year": "2020", "contract_month": "3", "contract_day": "7",
            "area_sqm": "10.5", "total_price_10k": "2,000",
        })

    raws = [raw(1, "1*"), raw(2, "2*"), raw(3, "3*"), raw(4, "3*")]
    frame = clean.clean_dataframe(clean.pd.DataFrame(
        {"_raw_id": i, "_source_year": y, "_source_month": m, **d} for i, y, m, d in raws
    )).to_dict("records")
    ledger = {
        reg.land_hash_for_row({**frame[0], "beopjungri_code": "2811014700"}),
        reg.land_hash_for_row({**frame[1], "beopjungri_code": "2815510300"}),
    }
    monkeypatch.setattr(reg, "fetch_hashes", lambda _c, _t, hashes: ledger & set(hashes))
    reasons, missing = reg.unlinked_reasons(None, raws)
    assert reasons == {
        1: "unlinked_dup", 2: "unlinked_dup_newcode", 3: "unlinked_missing", 4: "unlinked_missing",
    }
    assert [(m["raw_id"], m["contract"], m["land_category"], m["area_sqm"]) for m in missing] == [
        (3, "2020-03", "대", 10.5), (4, "2020-03", "대", 10.5),
    ]
    assert missing[0]["trade"] == missing[1]["trade"]
    assert "3*" not in json.dumps(missing)  # 지번은 싣지 않는다


def test_unlinked_reasons_nothing_to_do():
    assert reg.unlinked_reasons(None, []) == ({}, [])


def test_old_code_from_name():
    assert reg.old_code_from_name("인천광역시 동구 금곡동") == "2814010600"
    assert reg.old_code_from_name("인천광역시 서구 금곡동") == "2826011800"
    for bad in ("인천광역시 중구", "인천광역시 중구 없는동"):
        with pytest.raises(reg.Undecidable, match="대응표에 없는"):
            reg.old_code_from_name(bad)


def test_raw_plan_covers_linked_and_unlinked(monkeypatch):
    unlinked = [(7, 2020, 1, {}), (8, 2020, 1, {})]
    monkeypatch.setattr(reg, "rows_of", lambda *_a: [(1, True), (2, True)])
    monkeypatch.setattr(reg, "one", lambda *_a: (0,))
    monkeypatch.setattr(reg, "unlinked_old_name_raw", lambda _c: unlinked)
    monkeypatch.setattr(
        reg, "unlinked_reasons", lambda _c, _r: ({7: "unlinked_dup", 8: "unlinked_missing"}, [{"trade": "x"}])
    )
    plan, summary = reg.build_raw_plan(None, {1: "delete", 2: "delete_cancelled"})
    assert plan == {1: "delete", 2: "delete_cancelled", 7: "unlinked_dup", 8: "unlinked_missing"}
    assert summary["delete"] == 4 and summary["unlinked_old_name_if_raw_kept"] == 4
    assert summary["unlinked_old_name_after_apply"] == 0
    monkeypatch.setattr(reg, "one", lambda *_a: (1,))  # 새 코드 행도 쓰는 raw
    with pytest.raises(reg.Undecidable):
        reg.build_raw_plan(None, {1: "delete", 2: "delete"})


def test_kept_links_change_hash_only():
    text = dict(reg.land_statements())["links.rehash"]
    body = "".join(p.string for p in text.seq if isinstance(p, reg.sql.SQL))
    assert body.split("SET", 1)[1].split("FROM")[0].strip() == "transaction_hash = p.new_hash"
    assert set(reg.KEPT_LINK_ACTIONS) == {"keep_old", "relocate", "rekey"}


# ---------------------------------------------------------------- 보관 표 내보내기·DROP
class ArchiveConn:
    info = type("I", (), {"host": "localhost", "port": 5432, "user": "postgres", "dbname": "land_stats"})

    def __init__(self):
        self.log = []

    def commit(self):
        self.log.append("commit")

    def rollback(self):
        self.log.append("rollback")

    def close(self):
        pass


@pytest.fixture
def archive(monkeypatch):
    conn = ArchiveConn()
    conn.content = {"rows": 2, "checksum": "77"}
    conn.listing = f"1; 0 2 TABLE DATA public {reg.RAW_ARCHIVE} postgres"
    conn.exists = True

    def tool(name, *args):
        conn.log.append(name)
        if name == "pg_dump":
            assert args[args.index("-t") + 1] == f"public.{reg.RAW_ARCHIVE}"
            Path(args[args.index("-f") + 1]).write_bytes(b"dump")
        return conn.listing

    monkeypatch.setattr(reg, "pg_tool", tool)
    monkeypatch.setattr(reg, "connect", lambda *_a, **_k: conn)
    monkeypatch.setattr(reg, "begin", lambda _c, *, read_only: conn.log.append(("read_only", read_only)))
    monkeypatch.setattr(reg, "table_exists", lambda *_a: conn.exists)
    monkeypatch.setattr(reg, "checksum", lambda *_a, **_k: dict(conn.content))
    monkeypatch.setattr(reg, "execute", lambda _c, query, *_a: conn.log.append(query))
    return conn


def test_export_then_drop(tmp_path, archive):
    path = tmp_path / "a.dump"
    assert reg.main(["--export-archive", str(path)]) == 0
    record = json.loads(reg.archive_sidecar(path).read_text(encoding="utf-8"))
    assert record["sha256"] == hashlib.sha256(b"dump").hexdigest() and record["rows"] == 2
    assert ("read_only", True) in archive.log and "commit" not in archive.log
    with pytest.raises(RuntimeError, match="덮어쓰지 않음"):
        reg.main(["--export-archive", str(path)])
    archive.log.clear()
    assert reg.main(["--drop-archive", str(path)]) == 0
    assert archive.log[-2:] == [f"DROP TABLE {reg.RAW_ARCHIVE}", "commit"]


@pytest.mark.parametrize("damage, message", [
    ("no_file", "requires the exported file"), ("no_record", "requires the exported file"),
    ("changed_file", "SHA mismatch"), ("other_db", "another database"),
    ("other_table", "다른 표가 섞임"), ("changed_table", "내용이 내보낸 파일과 다름"),
    ("no_table", "보관 표가 없음"),
])
def test_drop_refuses(tmp_path, archive, damage, message):
    path = tmp_path / "a.dump"
    reg.main(["--export-archive", str(path)])
    archive.log.clear()
    args = ["--drop-archive", str(path)]
    if damage == "no_file":
        args = ["--drop-archive", str(tmp_path / "none.dump")]
    elif damage == "no_record":
        path = tmp_path / "b.dump"
        path.write_bytes(b"dump")
        args = ["--drop-archive", str(path)]
    elif damage == "changed_file":
        path.write_bytes(b"dumq")
    elif damage == "other_db":
        args.append("--rehearsal")
    elif damage == "other_table":
        archive.listing = "1; 0 2 TABLE DATA public land_transactions postgres"
    elif damage == "changed_table":
        archive.content = {"rows": 2, "checksum": "78"}
    else:
        archive.exists = False
    with pytest.raises(RuntimeError, match=message):
        reg.main(args)
    assert not any("DROP" in str(step) for step in archive.log) and "commit" not in archive.log


def test_export_refuses_without_table_and_modes_do_not_mix(tmp_path, archive):
    archive.exists = False
    with pytest.raises(RuntimeError, match="보관 표가 없음"):
        reg.main(["--export-archive", str(tmp_path / "a.dump")])
    assert not (tmp_path / "a.dump").exists()
    for extra in (["--apply"], ["--dry-run"], ["--drop-archive", "x"]):
        with pytest.raises(SystemExit):
            reg.main(["--export-archive", str(tmp_path / "a.dump"), *extra])


def test_apply_stops_while_old_name_raw_stays_unlinked():
    reg.check_unlinked_raw({"raw": {"unlinked_old_name_after_apply": 0}})
    with pytest.raises(RuntimeError, match="미연결"):
        reg.check_unlinked_raw({"raw": {"unlinked_old_name_after_apply": 1}})


@pytest.mark.parametrize("name, hit", [
    ("인천광역시 중구 운서동", True), ("인천광역시 서구", True), ("인천 동구 송림동", True),
    ("인천광역시 제물포구 사동", False), ("인천광역시 서해구 가정동", False),
    ("인천광역시 남동구 구월동", False), ("부산광역시 중구 중앙동1가", False),
])
def test_old_name_pattern(name, hit):
    assert bool(re.search(reg.OLD_NAME_RAW, name)) is hit


def test_archive_refuses_existing_table_and_skips_when_nothing_to_do(monkeypatch):
    monkeypatch.setattr(reg, "table_exists", lambda *_a: True)
    monkeypatch.setattr(reg, "execute", lambda *_a: pytest.fail("쓰기를 시도함"))
    assert reg.archive_raw(None, 0) == 0  # 2회차
    with pytest.raises(RuntimeError, match="이미 있음"):
        reg.archive_raw(None, 5)


def test_archive_copies_before_ledger_then_raw_delete(monkeypatch):
    """apply_land 순서: raw 복사 → 원장 삭제 → raw 삭제 → 이동."""
    names = [name for name, _sql in reg.land_statements()]
    assert names.index("land.delete") < names.index("raw.delete") < names.index("land.move")
    assert names.index("links.keep_old.delete_new") < names.index("links.rehash")
    steps = []
    summary = {
        "old_rows": 1, "delete_duplicate": 1, "delete_cancelled": 0, "delete_internal_overlap": 0,
        "move": 0, "links_keeping_old_code": 0, "raw": {"delete": 1, "unlinked_old_name_after_apply": 0},
        "links": dict.fromkeys(
            ("keep_old", "delete", "delete_adopt", "relocate", "rekey", "orphan_code_only"), 0),
    }
    monkeypatch.setattr(reg, "build_land_plan", lambda _c: ([], [], {}, summary))
    monkeypatch.setattr(reg, "check_plan_against_baseline", lambda *_a: None)
    monkeypatch.setattr(reg, "land_statements", lambda: [(n, n) for n in names])
    monkeypatch.setattr(reg, "archive_raw", lambda _c, n: steps.append("raw.archive") or n)

    def fake_execute(_conn, query, params=None):
        if query in names:
            steps.append(query)
        return int(query in ("land.delete", "raw.delete"))

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(reg, "execute", fake_execute)
    report, _plan = reg.apply_land(type("C", (), {"cursor": lambda _s: Cursor()})(), {})
    assert steps == ["raw.archive", *names]
    assert report["raw.archive"] == report["raw.delete"] == report["land.delete"] == 1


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
def write_guard_files(tmp_path, *, bad_sha=False, mapping=None, rehearsal=False):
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
            "kind": reg.BASELINE_KIND, "with_checksums": True, "rehearsal": rehearsal,
            "mapping_sha256": mapping or reg.mapping_sha(),
            "databases": {
                db: {"link_orphans": reg.orphan_record({})} if db == "land_stats" else {} for db in reg.DB_NAMES
            },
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


def test_rehearsal_targets_only_suffixed_local_databases(monkeypatch):
    opened = []
    monkeypatch.setattr(reg.psycopg2, "connect", lambda **kw: opened.append(kw["dbname"]))
    reg.connect("land_stats", read_only=False, timeout_ms=1, rehearsal=True)
    assert opened == ["land_stats_reg002r"]
    with pytest.raises(RuntimeError, match="unknown database"):
        reg.connect("postgres", read_only=False, timeout_ms=1, rehearsal=True)
    monkeypatch.setenv("CH2_REG002_DB_HOST", "13.0.0.1")
    with pytest.raises(RuntimeError, match="non-local"):
        reg.connect("land_stats", read_only=False, timeout_ms=1, rehearsal=True)
    assert len(opened) == 1


def test_rehearsal_baseline_cannot_drive_real_apply(tmp_path, no_connect):
    manifest, baseline = write_guard_files(tmp_path, rehearsal=True)
    with pytest.raises(RuntimeError, match="rehearsal"):
        run_apply(manifest, baseline)
    assert reg.ensure_apply_guards(manifest, baseline, rehearsal=True)


# ---------------------------------------------------------------- R4 고아 link
def test_orphans_pass_only_when_adopted_ones_disappear():
    reg.check_orphans({"a", "b"}, {"a", "b", "d"}, {"d"}, {"d", "x"})
    reg.check_orphans({"a"}, {"a"}, set(), set())


@pytest.mark.parametrize("after, message", [
    ({"a", "new"}, "새 고아 1"),  # b가 사라지고 new가 생겨 개수는 기대값과 같다
    ({"a"}, "까닭 없이 사라짐 1"),
    ({"a", "b", "d"}, "주인을 못 찾음 1"),
    ({"a", "b", "new"}, "새 고아 1"),
])
def test_orphans_fail_even_if_count_matches(after, message):
    with pytest.raises(RuntimeError, match=message):
        reg.check_orphans(after, {"a", "b", "d"}, {"d"}, {"d"})


def test_orphans_fail_on_bad_adoption_or_touched_link():
    with pytest.raises(RuntimeError, match="전에 고아가 아니던 입양 1"):
        reg.check_orphans({"a"}, {"a"}, {"z"}, set())
    with pytest.raises(RuntimeError, match="이 작업이 남기거나 옮긴"):
        reg.check_orphans({"a"}, {"a"}, set(), {"a"})


def test_orphan_record_and_damaged_baseline(tmp_path):
    record = reg.orphan_record({"b" * 64: "2826011900", "a" * 64: "1111010100"})
    assert record["keys"] == ["a" * 64, "b" * 64]
    assert (record["count"], record["in_target_codes"]) == (2, 1)
    manifest, baseline = write_guard_files(tmp_path)
    good = json.loads(baseline.read_text(encoding="utf-8"))
    for broken in (1368, {**record, "keys": record["keys"][:1]}, {**record, "sha256": "x"}):  # 1368: v3 형식
        good["databases"]["land_stats"]["link_orphans"] = broken if isinstance(broken, dict) else {"count": broken}
        baseline.write_text(json.dumps(good), encoding="utf-8")
        with pytest.raises(RuntimeError, match="orphan link keys"):
            reg.ensure_apply_guards(manifest, baseline)


# ---------------------------------------------------------------- baseline 대조
def test_plan_must_match_baseline_unless_already_applied():
    links = {"keep_old": 0, "delete": 1, "relocate": 0, "rekey": 0, "delete_adopt": 0, "orphan_code_only": 0}
    base = {"old_rows": 2, "delete_duplicate": 1, "move": 1, "delete_internal_overlap": 0,
            "delete_cancelled": 0, "raw": {"delete": 1}, "priced_links": {"before": 1},
            "moved_by_new_code": {"2812510800": 1}, "orphan_links_adopted": 0,
            "orphan_links_adopted_keys": [], "links": links,
            "links_keeping_old_code": 0}
    reg.check_plan_against_baseline(base, base)
    with pytest.raises(RuntimeError, match="differs from baseline"):
        reg.check_plan_against_baseline({**base, "move": 2}, base)
    done = {**base, "raw": {"delete": 0}, "old_rows": 0, "links": {**links, "delete": 0}}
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

    def fake_connect(dbname, *, read_only, timeout_ms, rehearsal):
        assert rehearsal is False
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
    "reg002_land_plan p": (
        "(SELECT 1::bigint id, ''::text action, ''::text new_code, ''::text new_hash) p"
    ),
    "reg002_raw_plan p": "(SELECT 1::bigint raw_id, ''::text reason) p",
    "reg002_link_plan p": (
        "(SELECT ''::char(64) old_hash, ''::text action, ''::char(64) new_hash) p"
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
        # 보관 표는 아직 없으므로 INSERT의 SELECT 부분만 본다.
        columns = sorted(reg.table_columns(conn, reg.RAW_TABLE))
        assert columns == ["id", "loaded_at", "raw_data", "source_month", "source_year"]
        insert = reg.archive_insert_statement(columns).as_string(conn)
        statements.append(reg.sql.SQL(insert[insert.index("SELECT"):]))
    if reg.table_exists(conn, "region_code_history"):
        statements.append(reg.history_statement())
    assert statements
    for i, statement in enumerate(statements):
        text = statement.as_string(conn)
        for name, stand_in in PLAN_STAND_IN.items():
            text = text.replace(name, stand_in)
        assert not re.search(r"reg002_(land|link|raw)_plan", text)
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

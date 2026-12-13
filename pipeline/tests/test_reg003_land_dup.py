"""REG-003 토지 옛·새 중복 정리 시험. DB 쓰기 없음(실 DB 시험은 ch2_ro READ ONLY, 접속 안 되면 skip)."""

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

from oneoff import reg003_land_dup as reg  # noqa: E402
from transaction_hash import hash_from_series  # noqa: E402

OLD, NEW = "4159025921", "4159125321"
PAIRS = {OLD: NEW}


def ledger_row(i, code=OLD, *, cancelled=False, lot="1*", **extra):
    row = {
        "id": i, "raw_id": 1000 + i, "beopjungri_code": code, "contract_year": 2024, "contract_month": 3,
        "contract_date": date(2024, 3, 7), "lot_display": lot, "area_sqm": 10.5, "total_price_10k": 2000,
        "is_cancelled": cancelled, "is_valid": not cancelled, "mapping_notes": None,
        "land_category": "대", "zone_type": "자연녹지", "partial_ownership_label": None, "deal_type": None,
        **extra,
    }
    return {**row, "transaction_hash": hash_from_series(row)}


def raw_record(i, code=NEW, *, old_name=False, **extra):
    return {**ledger_row(i, code, **extra), "raw_id": i, "old_name": old_name}


# ---------------------------------------------------------------- 대응
def history():
    """TARGETS 쌍 수를 채운 가짜 이력."""

    def code(prefix, i):
        return prefix + (f"{250 + i // 99}{i % 99 + 1:02d}" if len(prefix) == 5 else f"{i + 1:02d}")

    return [
        (code(t.old_prefix, i), code(t.new_prefixes[i % len(t.new_prefixes)], i))
        for t in reg.TARGETS for i in range(t.pairs)
    ]


def test_target_pairs_only_three_regions():
    extra = [("4159010100", "4159710100"), ("2811010100", "2812510800")]  # 화성 동, 인천
    pairs = reg.target_pairs([*history(), *extra])
    assert len(pairs) == 169 + 10 + 12
    assert not set(pairs) & {old for old, _ in extra}


@pytest.mark.parametrize("damage", ["split", "merge", "chain", "missing"])
def test_target_pairs_must_be_one_to_one(damage):
    rows = history()
    old, new = rows[0]
    if damage == "split":
        rows.append((old, "4159399999"))
    elif damage == "merge":
        rows.append(("4599999999", new))
    elif damage == "chain":
        rows.append((new, "4599999999"))
    else:
        rows.pop()
    with pytest.raises(reg.Undecidable):
        reg.target_pairs(rows)


# ---------------------------------------------------------------- 토지 판정
def plan_of(*rows):
    land, summary = reg.classify_ledger(list(rows), PAIRS)
    return {p.id: p for p in land}, summary


def test_same_hash_deletes_old_even_if_category_differs():
    plan, summary = plan_of(ledger_row(1), ledger_row(2, NEW, land_category="도", zone_type="계획관리"))
    assert {i: p.action for i, p in plan.items()} == {1: "delete_duplicate"}
    assert plan[1].target_hash == ledger_row(2, NEW)["transaction_hash"]
    assert summary["quality"]["same_hash.either_differs"] == 1


def test_rows_on_one_side_only_are_untouched():
    plan, _ = plan_of(
        ledger_row(1), ledger_row(2, cancelled=True), ledger_row(3, lot="2*"), ledger_row(4, NEW, lot="3*"),
        ledger_row(5, NEW, lot="1*", total_price_10k=2001),
    )
    assert plan == {}


def test_old_valid_new_cancelled_deletes_old():
    new = ledger_row(2, NEW, cancelled=True)
    plan, _ = plan_of(ledger_row(1), new)
    assert {i: p.action for i, p in plan.items()} == {1: "delete_old_valid"}
    assert plan[1].target_hash == new["transaction_hash"]


def test_old_cancelled_new_valid_swaps():
    old = ledger_row(1, cancelled=True)
    rows = [old, ledger_row(2, NEW)]
    plan, _ = plan_of(*rows)
    assert {i: p.action for i, p in plan.items()} == {1: "move_old_cancelled", 2: "delete_new_valid"}
    moved = hash_from_series({**old, "beopjungri_code": NEW})
    assert plan[1].target_hash == plan[2].target_hash == moved != old["transaction_hash"]
    after = reg.ledger_after(rows, plan.values())
    assert [(r["id"], r["beopjungri_code"], r["is_cancelled"]) for r in after] == [(1, NEW, True)]


def test_old_cancelled_new_valid_needs_same_category():
    """지목이 다르면 해제 짝이 아니다: 새 유효 행도 옛 해제 행도 그대로 둔다."""
    rows = [ledger_row(1, cancelled=True, land_category="장"), ledger_row(2, NEW, land_category="도")]
    plan, summary = plan_of(*rows)
    assert plan == {}
    assert [(h["old_id"], h["new_id"]) for h in summary["cancel_pairs_held"]] == [(1, 2)]
    assert not any(summary["actions"].values())
    assert reg.ledger_after(rows, plan.values()) == rows
    same = plan_of(*rows[:1], ledger_row(2, NEW, land_category="장"))[1]
    assert same["actions"]["delete_new_valid"] == 1 and same["cancel_pairs_held"] == []


def test_two_old_states_do_not_look_at_category():
    """옛 코드에 유효·해제가 둘 다 있는 거래는 지목과 상관없이 둘 다 남긴다(T 결정)."""
    plan, summary = plan_of(
        ledger_row(1), ledger_row(2, cancelled=True, land_category="장"), ledger_row(3, NEW)
    )
    assert {i: p.action for i, p in plan.items()} == {1: "delete_duplicate", 2: "move_old_missing"}
    assert summary["cancel_pairs_held"] == []


@pytest.mark.parametrize("rows, held, message", [
    ("held", "same", "R4 target rows reached"),
    ("held", "none", "held cancel pairs differ"),
    ("left", "same", "still in old and new codes"),
])
def test_r4_allows_only_the_held_pairs(monkeypatch, rows, held, message):
    ledger = [ledger_row(1, cancelled=True, land_category="장"), ledger_row(2, NEW, land_category="도")]
    pairs = plan_of(*ledger)[1]["cancel_pairs_held"]
    if rows == "left":
        ledger += [ledger_row(3, lot="2*"), ledger_row(4, NEW, lot="2*")]
    counts = {}
    for row in ledger:
        counts[row["beopjungri_code"]] = counts.get(row["beopjungri_code"], 0) + 1
    monkeypatch.setattr(reg, "fetch_land", lambda *_a: ledger)

    def next_check(*_a):
        raise RuntimeError("R4 target rows reached")

    monkeypatch.setattr(reg, "one", next_check)  # 그다음 검사까지 갔으면 이 부분은 통과한 것
    want = {
        "target_rows": len(ledger), "deleted_rows": 0, "expected_code_counts": counts,
        "cancel_pairs_held": pairs if held == "same" else [],
    }
    with pytest.raises(RuntimeError, match=message):
        reg.validate_after(None, PAIRS, {}, reg.Plan([], [], {}, {}), {"plan": want}, {}, {})


@pytest.mark.parametrize("new_cancelled, moved_id, deleted_id", [(False, 2, 1), (True, 1, 2)])
def test_two_old_states_both_survive_in_new_code(new_cancelled, moved_id, deleted_id):
    """원천에 유효·해제가 두 줄로 있는 거래: 새 코드에 없는 쪽만 옮기고 새 행은 지우지 않는다."""
    rows = [ledger_row(1), ledger_row(2, cancelled=True), ledger_row(3, NEW, cancelled=new_cancelled)]
    plan, summary = plan_of(*rows)
    assert {i: p.action for i, p in plan.items()} == {
        moved_id: "move_old_missing", deleted_id: "delete_duplicate",
    }
    assert plan[deleted_id].target_hash == rows[2]["transaction_hash"] != plan[moved_id].target_hash
    kind = "valid" if new_cancelled else "cancelled"
    assert summary["quality"][f"move_old_missing.{kind}_row_moved"] == 1
    after = reg.ledger_after(rows, plan.values())
    assert sorted((r["beopjungri_code"], r["is_cancelled"], r["is_valid"]) for r in after) == [
        (NEW, False, True), (NEW, True, False),
    ]
    assert plan_of(*after)[0] == {}


def test_both_states_on_both_sides_are_two_plain_duplicates():
    plan, _ = plan_of(
        ledger_row(1), ledger_row(2, cancelled=True), ledger_row(3, NEW), ledger_row(4, NEW, cancelled=True)
    )
    assert {i: p.action for i, p in plan.items()} == {1: "delete_duplicate", 2: "delete_duplicate"}


def test_second_run_has_nothing_to_do():
    rows = [
        ledger_row(1), ledger_row(2, NEW), ledger_row(3, lot="2*", cancelled=True), ledger_row(4, NEW, lot="2*"),
        ledger_row(5, lot="3*"), ledger_row(6, NEW, lot="3*", cancelled=True), ledger_row(7, lot="4*"),
    ]
    plan, _ = plan_of(*rows)
    after = reg.ledger_after(rows, plan.values())
    assert plan_of(*after)[0] == {}
    assert len(after) == len(rows) - sum(p.action not in reg.MOVE_ACTIONS for p in plan.values()) == 4


def test_unknown_hash_formula_stops():
    with pytest.raises(reg.Undecidable, match="현행 공식과 다른"):
        plan_of({**ledger_row(1), "transaction_hash": "0" * 64})


def test_hash_is_loader_hash():
    import clean

    row = ledger_row(1)
    assert reg.hash_from_series is hash_from_series
    assert reg.land_hash_for_row(row) == clean._make_hash(row)


# ---------------------------------------------------------------- link
def land(action, i, target, row_hash):
    return reg.LandPlanRow(action, i, i, NEW, row_hash, target)


@pytest.mark.parametrize("priced, expected", [
    ({"old": True, "new": False}, {"old": "keep_old", "new": "delete_new"}),
    ({"old": True, "new": True}, {"new": "keep_new", "old": "delete_old"}),
    ({"old": False, "new": True}, {"new": "keep_new", "old": "delete_old"}),
    ({"old": False, "new": False}, {"new": "keep_new", "old": "delete_old"}),
    ({"old": False}, {"old": "relocate_old"}),
    ({"new": True}, {"new": "keep_new"}),
    ({}, {}),
])
def test_links_of_plain_duplicate(priced, expected):
    links = reg.classify_links([land("delete_duplicate", 1, "new", "old")], priced)
    assert {p.hash: p.action for p in links} == expected
    assert all(p.target_hash == "new" for p in links)
    assert reg.price_balance(links, priced)["pairs_losing_price"] == 0


@pytest.mark.parametrize("priced, expected", [
    ({"new": True, "old_c": False}, {"new": "move_new", "old_c": "delete_old"}),
    ({"new": False, "old_c": True, "old_v": False},
     {"old_c": "keep_old", "new": "delete_new", "old_v": "delete_old"}),
    ({"new": False, "old_v": True}, {"old_v": "keep_old", "new": "delete_new"}),
    ({"old_c": False}, {"old_c": "relocate_old"}),
    ({"moved": False, "new": True}, {"new": "move_new", "moved": "delete_new"}),  # 새 hash에 고아 link
])
def test_links_of_swap_end_on_moved_hash(priced, expected):
    plan = [
        land("move_old_cancelled", 1, "moved", "old_c"), land("delete_new_valid", 2, "moved", "new"),
        land("delete_duplicate", 3, "moved", "old_v"),
    ]
    links = reg.classify_links(plan, priced)
    assert {p.hash: p.action for p in links} == expected
    assert reg.price_balance(links, priced)["pairs_losing_price"] == 0


def test_price_balance_detects_loss():
    links = [reg.LinkPlanRow("new", "new", "keep_new"), reg.LinkPlanRow("old", "new", "delete_old")]
    assert reg.price_balance(links, {"new": False, "old": True}) == {
        "removed_priced": 1, "pairs_losing_price": 1,
    }


def test_statement_order_and_link_update_touches_hash_only():
    names = [name for name, _ in reg.apply_statements()]
    assert names == ["links.delete", "links.rehash", "land.delete", "raw.delete", "land.move"]
    text = dict(reg.apply_statements())["links.rehash"]
    assert text.split("SET", 1)[1].split("FROM")[0].strip() == "transaction_hash = p.target_hash"
    for action in reg.REHASH_ACTIONS:
        assert f"'{action}'" in text
    for step in ("land.delete", "land.move"):
        assert all(f"'{action}'" in dict(reg.apply_statements())[step] for action in reg.MOVE_ACTIONS)
    for action in reg.DELETE_LINK_ACTIONS:
        assert f"'{action}'" in dict(reg.apply_statements())["links.delete"]


# ---------------------------------------------------------------- 미연결 raw
@pytest.mark.parametrize("name, region, old", [
    ("경기도 화성시 만세구 향남읍 평리", True, False), ("경기도 화성시 향남읍 평리", True, True),
    ("경기도 화성시 봉담읍", True, True), ("경기도 화성시 동탄구 여울동", True, False),
    ("경기도 용인시 처인구 양지면 양지리", True, True), ("경기도 용인시 처인구 양지읍 양지리", True, False),
    ("충청북도 음성군 대소면 오산리", True, True), ("충청북도 음성군 대소읍 오산리", True, False),
    ("경기도 용인시 처인구 남사읍", False, False), ("인천광역시 중구 운서동", False, False),
])
def test_region_and_old_names(name, region, old):
    assert bool(re.search(reg.REGION_RAW, name)) is region
    assert bool(re.search(reg.OLD_NAME_RAW, name)) is old


def test_unlinked_reasons_only_old_names():
    records = [
        raw_record(1, old_name=True, lot="1*"), raw_record(2, old_name=True, lot="2*"),
        raw_record(3, old_name=True, lot="3*"), raw_record(4, lot="1*"),
    ]
    ledger = {ledger_row(9, lot="1*")["transaction_hash"], ledger_row(8, NEW, lot="2*")["transaction_hash"]}
    assert reg.unlinked_reasons(records, ledger, {NEW: OLD}) == {
        1: "unlinked_dup", 2: "unlinked_dup_newcode", 3: "unlinked_missing",
    }


def test_clean_raws_uses_loader_functions(monkeypatch):
    import clean

    def raw(i, name, old):
        return (i, 2024, 3, {
            "sigungu_name": name, "lot_number": "1*", "land_category": "대", "zone_type": "자연녹지",
            "contract_year": "2024", "contract_month": "3", "contract_day": "7", "area_sqm": "10.5",
            "total_price_10k": "2,000",
        }, old)

    codes = {"화성시 만세구 향남읍 평리": NEW, "화성시 동탄구 여울동": "4159711500"}
    monkeypatch.setattr(clean, "map_beopjungri_codes", lambda frame, lookup: clean.pd.DataFrame(
        {"beopjungri_code": [lookup.get(n) for n in frame["sigungu_name"]]}))
    raws = [raw(1, "화성시 만세구 향남읍 평리", False), raw(2, "화성시 동탄구 여울동", False)]
    records = reg.clean_raws(raws, codes, {NEW})
    assert [r["raw_id"] for r in records] == [1]  # 대상 리가 아닌 동은 뺀다
    assert records[0]["transaction_hash"] == hash_from_series(records[0])
    for bad in (raw(3, "풀리지 않는 이름", False), raw(4, "화성시 동탄구 여울동", True)):
        with pytest.raises(reg.Undecidable):
            reg.clean_raws([bad], codes, {NEW})
    assert reg.clean_raws([], codes, {NEW}) == []


def test_raw_owner_check(monkeypatch):
    monkeypatch.setattr(reg, "one", lambda *_a: (2,))
    monkeypatch.setattr(reg, "rows_of", lambda *_a: [(1,), (2,)])
    reg.check_raw_owners(None, [11, 12], {1, 2})
    with pytest.raises(reg.Undecidable):  # 지우지 않는 원장 행도 쓰는 raw
        reg.check_raw_owners(None, [11, 12], {1})
    with pytest.raises(reg.Undecidable):  # 없는 raw
        reg.check_raw_owners(None, [11, 12, 13], {1, 2})


# ---------------------------------------------------------------- REG-002와의 관계
def test_reg002_overlap_and_order():
    clear = {"code_overlap": 0, "raw_overlap": 0, "incheon_old_ledger_rows": 0, "incheon_old_active_codes": 0}
    reg.check_reg002(clear)
    for key in ("code_overlap", "raw_overlap"):
        with pytest.raises(RuntimeError, match="겹침"):
            reg.check_reg002({**clear, key: 1})
    for key in ("incheon_old_ledger_rows", "incheon_old_active_codes"):
        with pytest.raises(RuntimeError, match="아직 적용되지 않음"):
            reg.check_reg002({**clear, key: 1})


# ---------------------------------------------------------------- apply 가드
@pytest.fixture
def no_connect(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("가드 전에 DB에 접속함")

    monkeypatch.setattr(reg, "connect", refuse)


def guard_files(tmp_path, *, bad_sha=False, **changes):
    lines = ["db|bytes|sha256|pg_restore_list_items|path"]
    for db in reg.DB_NAMES:
        dump = tmp_path / f"{db}.dump"
        dump.write_bytes(db.encode())
        digest = "0" * 64 if bad_sha else hashlib.sha256(db.encode()).hexdigest()
        lines.append(f"{db}|{dump.stat().st_size}|{digest}|10|{dump}")
    manifest = tmp_path / "MANIFEST.txt"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    data = {"kind": reg.BASELINE_KIND, "with_checksums": True, "rehearsal": False,
            "pairs_sha256": reg.PAIRS_SHA, "link_orphans": {"incheon": [], "rest": []}, **changes}
    baseline.write_text(json.dumps(data), encoding="utf-8")
    return manifest, baseline


def run_apply(manifest, baseline, *extra):
    return reg.main(
        ["--apply", "--verify-sha", "--manifest", str(manifest), "--baseline", str(baseline), *extra]
    )


def test_apply_requires_verify_sha(tmp_path, no_connect):
    manifest, baseline = guard_files(tmp_path)
    with pytest.raises(SystemExit):
        reg.main(["--apply", "--manifest", str(manifest), "--baseline", str(baseline)])


def test_apply_requires_both_files(tmp_path, no_connect):
    manifest, baseline = guard_files(tmp_path)
    for pair in ((tmp_path / "none.txt", baseline), (manifest, tmp_path / "none.json")):
        with pytest.raises(RuntimeError, match="requires existing MANIFEST"):
            run_apply(*pair)


@pytest.mark.parametrize("changes, message", [
    ({"bad_sha": True}, "SHA mismatch"), ({"kind": "reg002_incheon_baseline_v3"}, "not written by reg003"),
    ({"with_checksums": False}, "not written by reg003"), ({"pairs_sha256": "x"}, "different mapping"),
    ({"rehearsal": True}, "rehearsal database"), ({"link_orphans": {}}, "no orphan link keys"),
])
def test_apply_refuses_wrong_files(tmp_path, no_connect, changes, message):
    with pytest.raises(RuntimeError, match=message):
        run_apply(*guard_files(tmp_path, **changes))


def test_rehearsal_uses_reg002_copy_only(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(reg.psycopg2, "connect", lambda **kw: opened.append(kw["dbname"]))
    reg.connect(read_only=False, timeout_ms=1, rehearsal=True)
    reg.connect(read_only=True, timeout_ms=1)
    assert opened == ["land_stats_reg002r", "land_stats"]
    assert reg.ensure_apply_guards(*guard_files(tmp_path, rehearsal=True), rehearsal=True)
    monkeypatch.setenv("CH2_REG003_DB_HOST", "13.0.0.1")
    with pytest.raises(RuntimeError, match="non-local"):
        reg.connect(read_only=True, timeout_ms=1)
    assert len(opened) == 2


def test_plan_must_match_baseline_unless_already_applied():
    plan = {"actions": {"delete_duplicate": 1}, "raw": {"delete": 1}, "deleted_rows": 1}
    reg.check_plan_against_baseline(plan, dict(plan))
    with pytest.raises(RuntimeError, match="deleted_rows"):
        reg.check_plan_against_baseline({**plan, "deleted_rows": 2}, plan)
    done = {"actions": {"delete_duplicate": 0}, "raw": {"delete": 0}, "deleted_rows": 0}
    reg.check_plan_against_baseline(done, plan)


def test_baseline_never_overwrites_and_modes_do_not_mix(tmp_path, no_connect):
    existing = tmp_path / "b.json"
    existing.write_text("keep", encoding="utf-8")
    for args in (["--baseline", str(existing)], ["--dry-run", "--apply", "--verify-sha"],
                 ["--export-archive", "x", "--apply", "--verify-sha"],
                 ["--export-archive", "x", "--drop-archive", "y"]):
        with pytest.raises(SystemExit):
            reg.main(args)
    assert existing.read_text(encoding="utf-8") == "keep"


class FakeConn:
    info = type("I", (), {"host": "localhost", "port": 5432, "user": "postgres", "dbname": "land_stats"})
    closed = 0

    def __init__(self):
        self.log = []

    def commit(self):
        self.log.append("commit")

    def rollback(self):
        self.log.append("rollback")

    def close(self):
        self.log.append("close")


def test_dry_run_and_baseline_are_read_only(monkeypatch):
    conn = FakeConn()
    plan = reg.Plan([], [], {}, {})
    monkeypatch.setattr(reg, "connect", lambda *, read_only, **_k: conn.log.append(("connect", read_only)) or conn)
    monkeypatch.setattr(reg, "begin", lambda _c, *, read_only: conn.log.append(("begin", read_only)))
    for name, value in {
        "load_history": [], "load_pairs": {}, "region_lookup": {}, "build_plan": plan, "scan_history": {},
        "reg002_relation": {}, "outside_checksums": {}, "link_orphans": {},
    }.items():
        monkeypatch.setattr(reg, name, lambda *_a, _v=value, **_k: _v)
    reg.collect_snapshot(timeout_ms=0, checksums=True)
    assert conn.log == [("connect", True), ("begin", True), "rollback", "close"]


def test_apply_rolls_back_when_validation_fails(tmp_path, monkeypatch, capsys):
    conn = FakeConn()
    steps = []
    plan = reg.Plan([], [], {}, {})
    monkeypatch.setattr(reg, "connect", lambda **_k: conn)
    monkeypatch.setattr(reg, "begin", lambda *_a, **_k: None)
    monkeypatch.setattr(reg, "execute", lambda *_a: 0)
    for name, value in {
        "load_history": [], "load_pairs": {}, "region_lookup": {}, "build_plan": plan,
        "reg002_relation": {}, "check_reg002": None, "check_plan_against_baseline": None,
        "load_plan_tables": None, "untouched_state": {}, "link_orphans": {}, "apply_plan": {},
    }.items():
        monkeypatch.setattr(reg, name, lambda *_a, _n=name, _v=value, **_k: steps.append(_n) or _v)

    def fail(*_a):
        raise RuntimeError("R4 시험")

    monkeypatch.setattr(reg, "validate_after", fail)
    with pytest.raises(RuntimeError, match="R4 시험"):
        run_apply(*guard_files(tmp_path, plan={}))
    assert conn.log == ["rollback", "close"]
    assert "ROLLBACK land_stats" in capsys.readouterr().out
    assert steps.index("check_reg002") < steps.index("load_plan_tables") < steps.index("apply_plan")
    monkeypatch.setattr(reg, "validate_after", lambda *_a: None)
    conn.log.clear()
    assert run_apply(*guard_files(tmp_path, plan={})) == 0
    assert conn.log == ["commit", "close"]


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


def test_orphans_are_split_by_incheon(monkeypatch):
    monkeypatch.setattr(reg, "rows_of", lambda *_a: [("b", False), ("i", True), ("a", False)])
    assert reg.link_orphans(None) == {"incheon": ["i"], "rest": ["a", "b"]}


# ---------------------------------------------------------------- raw 보관
def test_archive_refuses_existing_table_and_skips_when_nothing_to_do(monkeypatch):
    monkeypatch.setattr(reg, "table_exists", lambda *_a: True)
    monkeypatch.setattr(reg, "execute", lambda *_a: pytest.fail("쓰기를 시도함"))
    assert reg.archive_raw(None, 0) == 0  # 2회차
    with pytest.raises(RuntimeError, match="이미 있음"):
        reg.archive_raw(None, 5)


def test_apply_plan_archives_first_and_checks_every_count(monkeypatch):
    steps = []
    summary = {
        "links": {**dict.fromkeys(("keep_new", *reg.REHASH_ACTIONS, *reg.DELETE_LINK_ACTIONS), 1)},
        "deleted_rows": 4, "raw": {"delete": 5}, "actions": {"move_old_cancelled": 2, "move_old_missing": 4},
    }
    counts = {"links.delete": 2, "links.rehash": 3, "land.delete": 4, "raw.delete": 5, "land.move": 6}
    names = [name for name, _ in reg.apply_statements()]
    monkeypatch.setattr(reg, "archive_raw", lambda _c, n: steps.append("raw.archive") or n)
    monkeypatch.setattr(reg, "apply_statements", lambda: [(n, n) for n in names])
    monkeypatch.setattr(reg, "execute", lambda _c, name: steps.append(name) or counts[name])
    assert reg.apply_plan(None, reg.Plan([], [], {}, summary)) == {"raw.archive": 5, **counts}
    assert steps == ["raw.archive", *names]
    counts["land.move"] = 7
    with pytest.raises(RuntimeError, match="land.move"):
        reg.apply_plan(None, reg.Plan([], [], {}, summary))


@pytest.fixture
def archive(monkeypatch):
    conn = FakeConn()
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
    monkeypatch.setattr(reg, "connect", lambda **_k: conn)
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
    assert reg.main(["--drop-archive", str(path)]) == 0
    assert archive.log[-3:] == [f"DROP TABLE {reg.RAW_ARCHIVE}", "commit", "close"]


@pytest.mark.parametrize("damage, message", [
    ("no_file", "requires the exported file"), ("changed_file", "SHA mismatch"),
    ("other_db", "another database"), ("other_table", "다른 표가 섞임"),
    ("changed_table", "내용이 내보낸 파일과 다름"), ("no_table", "보관 표가 없음"),
])
def test_drop_refuses(tmp_path, archive, damage, message):
    path = tmp_path / "a.dump"
    reg.main(["--export-archive", str(path)])
    archive.log.clear()
    args = ["--drop-archive", str(path)]
    if damage == "no_file":
        args = ["--drop-archive", str(tmp_path / "none.dump")]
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


# ---------------------------------------------------------------- 실 DB (READ ONLY)
@pytest.fixture
def ro_conn():
    try:
        conn = reg.connect(read_only=True, timeout_ms=60_000)
    except psycopg2.OperationalError as exc:
        pytest.skip(f"로컬 DB(ch2_ro) 접속 불가: {type(exc).__name__}")
    reg.begin(conn, read_only=True)
    yield conn
    conn.rollback()
    conn.close()


def test_live_connection_rejects_writes(ro_conn):
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        reg.execute(ro_conn, "CREATE TEMP TABLE reg003_should_fail (x int)")


def test_live_pairs_match_constants(ro_conn):
    pairs = reg.load_pairs(ro_conn, reg.load_history(ro_conn))
    assert len(pairs) == 191 and reg.pairs_sha(pairs) == reg.PAIRS_SHA


def test_simulation_runs_real_dedupe_sql(ro_conn):
    """원장은 메모리 값만 쓴다. 실제 dedupe SQL을 READ ONLY로 돌린다."""
    ledger = [ledger_row(1, NEW, lot="1*"), ledger_row(2, NEW, lot="5*", cancelled=True, area_sqm=7)]
    records = [
        raw_record(11, lot="1*"),  # 원장에 같은 hash → UPSERT라 늘지 않음
        raw_record(12, lot="2*"),  # 지번만 다름 → dedupe가 하나만 남김(원장 행을 밀어내도 순증 0)
        raw_record(13, lot="3*", area_sqm=99.0),  # 새 거래 → 남음
        raw_record(14, lot="3*", area_sqm=99.0),  # 같은 hash → 마지막 것만
        raw_record(15, lot="4*", area_sqm=99.0),  # 새 거래끼리 지번만 다름 → 하나만
        raw_record(16, lot="6*", area_sqm=7, cancelled=True),  # 해제(무효) 행은 dedupe 대상이 아님 → 남음
        raw_record(17, lot="7*", area_sqm=float("5"), total_price_10k=float("nan")),  # 금액 없음 → 빠짐
    ]
    result = reg.simulate_clean_dedupe(ro_conn, ledger, records)
    assert result["inserted"] == 4 and result["removed_by_dedupe"] == 2 and result["remaining"] == 2
    assert {r["is_cancelled"] for r in result["remaining_rows"]} == {True, False}
    assert "lot" not in json.dumps(result)
    assert reg.simulate_clean_dedupe(ro_conn, ledger, [])["remaining"] == 0


PLAN_STAND_IN = {
    "reg003_land_plan p": "(SELECT 1::bigint id, ''::text action, ''::text new_code, ''::char(64) target_hash) p",
    "reg003_link_plan p": "(SELECT ''::char(64) hash, ''::char(64) target_hash, ''::text action) p",
    "reg003_raw_plan p": "(SELECT 1::bigint raw_id, ''::text reason) p",
}


def test_apply_statements_parse_against_real_schema(ro_conn):
    """적용 SQL을 PREPARE로 구문·열·형만 본다(실행하지 않음). 임시표는 같은 모양의 부질의로 바꾼다."""
    columns = sorted(reg.table_columns(ro_conn, reg.RAW_TABLE))
    assert columns == ["id", "loaded_at", "raw_data", "source_month", "source_year"]
    insert = reg.archive_insert_statement(columns).as_string(ro_conn)
    statements = [text for _name, text in reg.apply_statements()]
    statements += [insert[insert.index("SELECT"):], reg.LINK_BEFORE_SQL.split(" AS ", 1)[1]]
    for i, text in enumerate(statements):
        for name, stand_in in PLAN_STAND_IN.items():
            text = text.replace(name, stand_in)
        assert "_plan" not in text
        reg.execute(ro_conn, f"PREPARE reg003_p{i} AS {text}")

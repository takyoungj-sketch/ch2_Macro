"""REG-004 빈 지역 코드 다시 붙이기. DB 없이 돈다."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from pathlib import Path
import sys

import pandas as pd
import pytest

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))
sys.path.insert(0, str(PIPELINE / "oneoff"))

import clean  # noqa: E402
import reg004_backfill_region_codes as reg  # noqa: E402

# (시도, 시군구, 읍면동, 리, 법정동, 시도코드, 시군구코드)
REGION = [
    ("경상북도", "경산시", "진량읍", "평사리(平沙)", "4729025332", "47", "47290"),
    ("경상북도", "경산시", "진량읍", "평사리(坪沙)", "4729025331", "47", "47290"),
    ("경상북도", "경산시", "진량읍", "신상리", "4729025321", "47", "47290"),
    ("경기도", "화성시 동탄구", "여울동", "여울동", "4159710100", "41", "41597"),
    ("경기도", "화성시 만세구", "우정읍", "조암리", "4159125021", "41", "41591"),
]


class FakeEngine:
    @contextmanager
    def connect(self):
        class Conn:
            def execute(self, _statement):
                class Result:
                    def fetchall(self):
                        return REGION

                return Result()

        yield Conn()


def region() -> reg.Region:
    keys = ("sido_name", "sigungu_name", "eupmyeondong_name", "beopjungri_name", "beopjungri_code",
            "sido_code", "sigungu_code")
    rows = [dict(zip(keys, r), eupmyeondong_code=r[4][:8]) for r in REGION]
    return reg.Region(clean.build_region_lookup(FakeEngine()), rows)


def land_row(row_id=1, code="", **over):
    row = {"id": row_id, "raw_id": row_id + 100, "beopjungri_code": "", "sido_code": None, "sigungu_code": None,
           "contract_year": 2024, "contract_month": 3, "contract_date": date(2024, 3, 5), "lot_display": "1*",
           "area_sqm": 100, "total_price_10k": 5000, "is_cancelled": False, "is_valid": False,
           "transaction_hash": f"old{row_id}"}
    row.update(over)
    if code:
        row["transaction_hash"] = reg.hash_from_series({**row, "beopjungri_code": code})
    return row


def codes(address: str) -> str:
    frame = pd.DataFrame({"sigungu_name": [address]})
    return clean.map_beopjungri_codes(frame, region().lookup)["beopjungri_code"].iloc[0]


@pytest.mark.parametrize("address", ["경상북도 경산시 진량읍 평사리(平沙)", "경상북도 경산시 진량읍 평사리 (平沙)",
                                     "경상북도 경산시 진량읍 평사리 （平沙）"])
def test_loader_matches_paren_name_with_space(address):
    assert codes(address) == "4729025332"


def test_upper_codes_fill_sigungu_and_eup_when_ri_missing():
    index = reg.upper_index(region().rows)
    assert reg.upper_codes("경상북도 경산시 진량읍", index) == {
        "sido_code": "47", "sigungu_code": "47290", "eupmyeondong_code": "47290253"}
    assert reg.upper_codes("경상북도 없는시 진량읍", index) == {}


def test_attach_duplicate_unresolved():
    new = "4729025321"
    rows = [land_row(1), land_row(2, area_sqm=200), land_row(3)]
    resolved = [("경상북도 경산시 진량읍 신상리", {"beopjungri_code": new, "sigungu_code": "47290"})] * 2 + [("", {})]
    existing = {reg.hash_from_series({**rows[0], "beopjungri_code": new})}
    items = reg.plan_land(rows, resolved, region(), existing, keep_duplicates=False)
    assert [x.action for x in items] == ["delete_duplicate", "attach", "unresolved"]
    assert items[1].is_valid is True and items[1].new_hash != items[1].old_hash
    kept = reg.plan_land(rows, resolved, region(), existing, keep_duplicates=True)
    assert kept[0].action == "keep_duplicate"


def test_two_empty_rows_becoming_same_hash_keep_only_one():
    rows = [land_row(1), land_row(2)]
    resolved = [("a", {"beopjungri_code": "4729025321"})] * 2
    items = reg.plan_land(rows, resolved, region(), set(), keep_duplicates=False)
    assert [x.action for x in items] == ["attach", "delete_duplicate"]


def test_partial_land_keeps_hash_and_validity_then_second_run_is_zero():
    partial = {"sido_code": "47", "sigungu_code": "47290"}
    resolved = [("경상북도 경산시 진량읍", partial)]
    first = reg.plan_land([land_row(1)], resolved, region(), set(), keep_duplicates=False)[0]
    assert (first.action, first.level, first.new_hash, first.is_valid) == ("attach", "sigungu", "old1", None)
    again = reg.plan_land([land_row(1, **partial)], resolved, region(), set(), keep_duplicates=False)[0]
    assert again.action == "unresolved"


def test_hwaseong_old_address_is_not_guessed():
    # 적재기에는 구 없는 옛 「화성시」를 새 구로 옮기는 규칙이 없다. 새 규칙을 만들지 않고 못 붙임으로 둔다.
    assert codes("경기도 화성시 우정읍 조암리") == ""
    assert reg.upper_codes("경기도 화성시 우정읍 조암리", reg.upper_index(region().rows)) == {}
    assert codes("경기도 화성시 동탄구 여울동") == "4159710100"


HERE_ADDR = {"addr1": "경기도", "addr2": "평택시", "addr3": "고덕면"}


def coded_row(row_id, code, price=10, notes=None, **addr):
    return {"id": row_id, "beopjungri_code": code, "price": price, "mapping_notes": notes, **HERE_ADDR, **addr}


def plan_prices(resolved_codes, coded, keep=False):
    rows = [{"id": i + 1, "price": 10, **HERE_ADDR} for i in range(len(resolved_codes))]
    resolved = [("x", c) for c in resolved_codes]
    return reg.plan_other(rows, resolved, region(), reg.twin_index(coded, ("price",), by_name=True), ("price",),
                          keep_duplicates=keep)


def test_other_ledger_matches_one_coded_row_per_empty_row():
    same = {"beopjungri_code": "4159710100"}
    items = plan_prices([same, same], [coded_row(9, "4159710100")])
    assert [x.action for x in items] == ["delete_duplicate", "attach"]


def test_same_trade_under_other_code_in_same_sido_is_duplicate():
    items = plan_prices([{"beopjungri_code": "4159710100"}], [coded_row(9, "4122025000")])
    assert (items[0].action, items[0].twin) == ("delete_duplicate", "9:4122025000")
    # 법정동을 못 붙이고 시군구만 채우는 행도 같은 판정
    partial = {"sido_code": "41", "sigungu_code": "41220"}
    assert plan_prices([partial], [coded_row(9, "4122025000")])[0].action == "delete_duplicate"
    assert plan_prices([partial], [coded_row(9, "4122025000")], keep=True)[0].action == "keep_duplicate"


def test_other_sido_or_other_field_is_not_duplicate():
    same = {"beopjungri_code": "4159710100"}
    assert plan_prices([same], [coded_row(9, "4729025321", addr1="경상북도")])[0].action == "attach"
    assert plan_prices([same], [coded_row(9, "4159710100", price=11)])[0].action == "attach"


def test_rows_attached_by_reg004_are_not_twins_so_second_run_is_zero():
    partial = {"sido_code": "41", "sigungu_code": "41220"}
    attached = coded_row(9, "4122025000", notes="x; reg004")
    items = reg.plan_other([{"id": 1, "price": 10, "sido_code": "41", "sigungu_code": "41220", **HERE_ADDR}],
                           [("x", partial)], region(), reg.twin_index([attached], ("price",), by_name=True),
                           ("price",), keep_duplicates=False)
    assert items[0].action == "unresolved"


def test_same_code_twin_is_used_before_other_code():
    items = plan_prices([{"beopjungri_code": "4122025000"}, {"beopjungri_code": "4159710100"}],
                        [coded_row(8, "4159710100"), coded_row(9, "4122025000")])
    assert [x.twin for x in items] == ["9:4122025000", "8:4159710100"]


def test_land_same_fields_under_unrelated_code_is_only_reported():
    new = "4729025321"
    rows = [land_row(1), land_row(2, area_sqm=200)]
    resolved = [("a", {"beopjungri_code": new, "sido_code": "47"})] * 2
    existing = {reg.hash_from_series({**rows[0], "beopjungri_code": new})}
    items = reg.plan_land(rows, resolved, region(), existing, keep_duplicates=False)
    coded = [dict(land_row(50), beopjungri_code=new), dict(land_row(51, area_sqm=200), beopjungri_code="4729025322")]
    reg.mark_land_broad(rows, items, reg.twin_index(coded, reg.LAND_FIELDS), set(), {}, keep_duplicates=False)
    assert [(x.action, x.twin) for x in items] == [("delete_duplicate", ""), ("attach", "51:4729025322")]


@pytest.mark.parametrize("keep,action", [(False, "delete_duplicate"), (True, "keep_duplicate")])
def test_land_same_fields_under_old_code_is_duplicate(keep, action):
    new, old = "4729025321", "4729035021"
    rows = [land_row(1), land_row(2)]
    resolved = [("a", {"beopjungri_code": new, "sido_code": "47"})] * 2
    items = reg.plan_land(rows, resolved, region(), set(), keep_duplicates=keep)
    items[1].action = "attach"  # 같은 실행의 hash 겹침 판정과 떼어 옛 코드 짝만 본다
    coded = [dict(land_row(50), beopjungri_code="4729025322"), dict(land_row(51), beopjungri_code=old)]
    reg.mark_land_broad(rows, items, reg.twin_index(coded, reg.LAND_FIELDS), {(old, new)},
                        {"50": "h50", "51": "h51"}, keep_duplicates=keep)
    first = items[0]
    assert (first.action, first.twin, first.new_hash) == (action, f"51:{old}", "h51")
    # link는 남는 옛 코드 행의 hash로 옮긴다
    if not keep:
        assert reg.classify_links([first], {first.old_hash: True}) == [(first.old_hash, "h51", "move")]


def test_links_follow_price():
    def item(old, new, action="attach"):
        return reg.Item(1, action, {}, "beopjungri", "", "", old, new)

    assert reg.classify_links([item("a", "b")], {"a": False}) == [("a", "b", "move")]
    assert reg.classify_links([item("a", "b", "delete_duplicate")], {"a": False, "b": True}) == [("a", "b", "delete")]
    assert reg.classify_links([item("a", "b", "delete_duplicate")], {"a": True, "b": False}) == [
        ("b", "b", "delete"), ("a", "b", "move")]
    assert reg.classify_links([item("a", "a")], {"a": True}) == []


class Conn:
    def __init__(self):
        self.calls = []

    def commit(self):
        self.calls.append("commit")

    def rollback(self):
        self.calls.append("rollback")

    def close(self):
        pass


def test_failed_recheck_rolls_back(monkeypatch, tmp_path):
    conn = Conn()
    ledger = reg.LEDGERS[0]
    plan = reg.Plan(ledger, 1, [reg.Item(1, "attach", {"beopjungri_code": "x"}, "beopjungri", "", "")])
    monkeypatch.setattr(reg, "connect", lambda *_a, **_k: conn)
    monkeypatch.setattr(reg, "build_plan", lambda *_a, **_k: plan)  # 2회차에도 같은 계획 → 재검사 실패
    monkeypatch.setattr(reg, "apply_plan", lambda *_a: None)
    with pytest.raises(RuntimeError, match="남은 빈 행"):
        reg.run_db("land_stats", [ledger], {"land_stats": region()}, apply=True, keep_duplicates=False,
                   expected=1, out_dir=tmp_path)
    assert "commit" not in conn.calls and "rollback" in conn.calls


def test_dry_run_never_commits_and_expect_mismatch_stops(monkeypatch, tmp_path):
    conn = Conn()
    ledger = reg.LEDGERS[0]
    monkeypatch.setattr(reg, "connect", lambda *_a, **_k: conn)
    monkeypatch.setattr(reg, "build_plan", lambda *_a, **_k: reg.Plan(ledger, 0))
    reg.run_db("land_stats", [ledger], {"land_stats": None}, apply=False, keep_duplicates=False,
               expected=None, out_dir=tmp_path)
    assert conn.calls == ["rollback"]
    with pytest.raises(RuntimeError, match="--expect"):
        reg.run_db("land_stats", [ledger], {"land_stats": None}, apply=True, keep_duplicates=False,
                   expected=3, out_dir=tmp_path)
    assert "commit" not in conn.calls


def test_apply_requires_expect_and_manifest():
    with pytest.raises(SystemExit):
        reg.main(["--apply"])


@pytest.mark.parametrize("mine,theirs,action", [
    ("202303~202502", "202301~202501", "attach"),
    ("202303~202502", "202303~202502", "delete_duplicate"),
    ("", "202301~202501", "delete_duplicate"),
    ("202303~202502", "", "delete_duplicate"),
])
def test_different_lease_terms_are_different_trades(mine, theirs, action):
    code = {"beopjungri_code": "4159710100"}
    rows = [{"id": 1, "price": 10, "lease_term_raw": mine, **HERE_ADDR}]
    twins = reg.twin_index([coded_row(9, "4122025000")], ("price",), by_name=True)
    items = reg.plan_other(rows, [("x", code)], region(), twins,
                           ("price",), keep_duplicates=False, veto="lease_term_raw", vetoes={"9": theirs})
    assert items[0].action == action


@pytest.mark.parametrize("addr,action", [
    ({"addr3": "고덕동"}, "delete_duplicate"),  # 같은 시군구, 다른 읍면동
    ({"addr2": "안성시"}, "attach"),  # 같은 시도, 다른 시군구
    ({"addr1": "강원특별자치도"}, "attach"),
])
def test_other_ledger_twin_needs_same_sido_and_sigungu_name(addr, action):
    items = plan_prices([{"beopjungri_code": "4159710100"}], [coded_row(9, "4122025000", **addr)])
    assert items[0].action == action


def test_gu_is_part_of_sigungu_name_and_blank_sigungu_never_matches():
    base = {"addr1": "경기도", "addr2": "용인시", "addr3": "처인구"}
    assert reg.place_of(base) != reg.place_of({**base, "addr3": "수지구"})
    assert reg.place_of({"addr1": "경기도", "addr2": "", "addr3": "고덕면"}) == ""


def test_cluster_code_is_most_frequent_then_smallest():
    def tx(cluster, code):
        return {"cluster_key": cluster, "beopjungri_code": code, "sido_code": code[:2]}

    rows = [tx("a", "4122025000"), tx("a", "4159710100"), tx("a", "4159710100"),
            tx("b", "4159710100"), tx("b", "4122025000"), tx("c", "")]
    at = 1 + list(reg.CODE_WIDTHS).index("beopjungri_code")
    for order in (rows, rows[::-1]):
        assert [(x[0], x[at]) for x in reg.pick_cluster_codes(order)] == [("a", "4159710100"), ("b", "4122025000")]


@pytest.mark.parametrize("address,changed", [
    ("경상북도 경산시 진량읍 평사리 (平沙)", True),
    ("경기도 평택시 고덕면 (가칭)", True),
    ("경기도 평택시 국제화계획지구 (고덕)", False),
])
def test_paren_space_is_removed_only_after_admin_name(address, changed):
    import re

    pattern = re.search(r'str\.replace\(r"(\(\?<=.*?)", "", regex=True\)',
                        Path(reg.clean.__file__).read_text(encoding="utf-8")).group(1)
    assert (re.sub(pattern, "", address) != address) is changed

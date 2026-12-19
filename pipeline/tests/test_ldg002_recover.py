"""LDG-002 누락 복구 스크립트. DB 없이 돈다(가짜 저장소 + 작은 SQLite)."""

from __future__ import annotations

import csv
import gzip
import json
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oneoff import ldg002_recover_unjudged_land as tool  # noqa: E402

ZONE = sorted(tool.SUPPORTED_ZONES)[0]


def key(n):
    return f"{n:064x}"


def row(n, day="2025-12-15", **extra):
    base = {"transaction_hash": key(n), "contract_date": day, "beopjungri_code": "4111110100",
            "sigungu_code": "41111", "land_category": "대", "zone_type": ZONE, "area_sqm": 100.0,
            "is_partial_ownership": False, "is_cancelled": False, "is_valid": True, "lot_display": "1*"}
    return {**base, **extra}


class FakeStore:
    def __init__(self, rows, linked=(), port=5432, tamper=False, sql_extra=0):
        self.rows, self.port, self.tamper, self.sql_extra = rows, port, tamper, sql_extra
        self.links = {h: "old" for h in linked}
        self.appends = []

    def server(self):
        return "land_stats", self.port

    def pairs(self):
        return {}

    def fetch(self, year, start, stop):
        return [dict(r) for r in self.rows
                if start <= r["contract_date"] < stop and r["transaction_hash"] not in self.links]

    def gate_count(self, year, start, stop, keys):
        return sum(1 for r in self.fetch(year, start, stop)
                   if not tool.exclusion_reason(r) and (keys is None or r["transaction_hash"] in keys)) + self.sql_extra

    def fingerprint(self, year, start, stop, exclude):
        inside = {r["transaction_hash"] for r in self.rows if start <= r["contract_date"] < stop}
        items = sorted((h, v) for h, v in self.links.items() if h in inside and h not in set(exclude))
        return len(items), repr(items)

    def append_month(self, records, window):
        self.appends.append((window, len(records)))
        for record in records:
            assert record["transaction_hash"] not in self.links
            self.links[record["transaction_hash"]] = record["link_status"]
        if self.tamper:
            for h, value in self.links.items():
                if value == "old":
                    self.links[h] = "touched"
        return len(records)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "ledger.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE parcel_observation (pnu, asof, price_year, price_month, jimok_label, area,"
                   " zone1_label, zone2_label, price)")
        db.execute("CREATE TABLE observation_conflict (pnu, asof, price_year, price_month, source_file, jimok_code,"
                   " jimok_label, area, zone1_code, zone1_label, zone2_code, zone2_label, use_code, use_label,"
                   " height_code, height_label, shape_code, shape_label, road_code, road_label, price, attr_hash)")
    monkeypatch.setattr(tool.judge, "ledger_generation_pairs", lambda pairs, db: (pairs, {}))
    return path


def args(tmp_path, *extra, mode="--dry-run", first="2025-12", last="2025-12", out="out"):
    argv = [mode, "--from", first, "--to", last, *extra]
    if out:
        argv += ["--out", str(tmp_path / out)]
    return tool.parse_args(argv)


def apply_args(tmp_path, expect, out="out", port="5432"):
    return args(tmp_path, "--expect", str(expect), "--expect-port", port, mode="--apply", out=out)


def summary(tmp_path, out="out"):
    return json.loads((tmp_path / out / "summary.json").read_text(encoding="utf-8"))


def flat(sql):
    return " ".join(sql.split())


def test_read_sql_is_fetch_plus_year():
    assert flat(tool.READ_SQL).replace("t.contract_year = :year AND ", "") == flat(tool.judge.FETCH.text)
    assert flat(tool.READ_SQL).count("t.contract_year = :year") == 1


def test_month_spans_cover_the_year_boundary():
    spans = tool.months(date(2025, 12, 1), date(2026, 1, 1))
    assert spans == [(2025, "2025-12-01", "2026-01-01"), (2026, "2026-01-01", "2026-02-01")]


def test_read_sql_skips_linked_and_keeps_boundary_days():
    engine = create_engine("sqlite://")
    days = ["2025-11-30", "2025-12-01", "2025-12-31", "2026-01-01", "2026-01-31", "2026-02-01"]
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE land_transactions (transaction_hash, contract_year, contract_date,"
                          " beopjungri_code, sigungu_code, land_category, zone_type, area_sqm,"
                          " is_partial_ownership, is_cancelled, is_valid, lot_display, created_at)"))
        conn.execute(text("CREATE TABLE land_transaction_trait_link (transaction_hash)"))
        for n, day in enumerate(days):
            conn.execute(text("INSERT INTO land_transactions (transaction_hash, contract_year, contract_date)"
                              " VALUES (:h, :y, :d)"), {"h": key(n), "y": int(day[:4]), "d": day})
        conn.execute(text("INSERT INTO land_transaction_trait_link VALUES (:h)"), {"h": key(2)})
        found = []
        for year, start, stop in tool.months(date(2025, 12, 1), date(2026, 1, 1)):
            found += [r[0] for r in conn.execute(text(tool.READ_SQL),
                                                 {"year": year, "start": start, "stop": stop, "since": None})]
    assert sorted(found) == [key(1), key(3), key(4)]


def test_excluded_rows_are_not_judged_and_unmatched_still_gets_a_row(tmp_path, ledger):
    rows = [row(1), row(2, is_partial_ownership=True), row(3, is_cancelled=True), row(4, is_valid=False),
            row(5, zone_type="기타"), row(6)]
    store = FakeStore(rows, linked=[key(6)])
    assert tool.run(args(tmp_path), store, ledger) == 0
    with gzip.open(tmp_path / "out" / "would_insert_keys.csv.gz", "rt", encoding="utf-8", newline="") as fh:
        written = list(csv.DictReader(fh))
    assert [r["transaction_hash"] for r in written] == [key(1)]
    assert written[0]["link_status"] not in ("exact", "label_normalized")  # 원장이 비어 있어도 행은 생긴다
    assert written[0]["price_status"] == "none"
    assert store.appends == []


def test_key_file_has_no_address_or_lot_columns(tmp_path, ledger):
    assert tool.run(args(tmp_path), FakeStore([row(1)]), ledger) == 0
    with gzip.open(tmp_path / "out" / "would_insert_keys.csv.gz", "rt", encoding="utf-8") as fh:
        header = fh.readline().strip().split(",")
    assert header == list(tool.KEY_COLUMNS)
    assert not any(word in name for name in header for word in ("lot", "address", "jibun", "beopjungri"))


def test_keys_file_limits_the_rows(tmp_path, ledger):
    listing = tmp_path / "keys.txt"
    listing.write_text(f"transaction_hash\n{key(2)}\n", encoding="utf-8")
    store = FakeStore([row(1), row(2)])
    assert tool.run(args(tmp_path, "--keys-file", str(listing)), store, ledger) == 0
    assert summary(tmp_path)["totals"]["judged"] == 1


def test_apply_then_second_run_inserts_nothing(tmp_path, ledger):
    store = FakeStore([row(1), row(2), row(9)], linked=[key(9)])
    assert tool.run(apply_args(tmp_path, 2), store, ledger) == 0
    first = summary(tmp_path)
    assert first["totals"]["inserted"] == 2
    assert first["fingerprint_before"] == first["fingerprint_after"]
    assert store.links[key(9)] == "old"
    assert store.appends == [(("2025-12-01", "2026-01-01"), 2)]
    assert tool.run(apply_args(tmp_path, 0, out="again"), store, ledger) == 0
    assert summary(tmp_path, "again")["totals"]["inserted"] == 0


def test_expect_mismatch_stops_before_any_insert(tmp_path, ledger):
    store = FakeStore([row(1), row(2)])
    assert tool.run(apply_args(tmp_path, 1), store, ledger) == 3
    assert store.appends == []


def test_changed_fingerprint_exits_2(tmp_path, ledger):
    store = FakeStore([row(1), row(9)], linked=[key(9)], tamper=True)
    assert tool.run(apply_args(tmp_path, 1), store, ledger) == 2


def test_wrong_port_is_refused(tmp_path, ledger):
    store = FakeStore([row(1)], port=5432)
    with pytest.raises(tool.Stop):
        tool.run(apply_args(tmp_path, 1, port="55444"), store, ledger)
    assert store.appends == []


def test_previous_output_is_not_overwritten(tmp_path, ledger):
    assert tool.run(args(tmp_path), FakeStore([row(1)]), ledger) == 0
    with pytest.raises(tool.Stop):
        tool.run(args(tmp_path), FakeStore([row(1)]), ledger)


@pytest.mark.parametrize("url", [
    "postgresql://u@db.example.com:5432/land_stats",
    "postgresql://u@localhost:5432/built_stats",
    "postgresql://u:not-a-real-pw@localhost:5432/land_stats",
    "postgresql://u@localhost:5432/land_stats?host=db.example.com",
    "",
])
def test_unsafe_url_is_refused(url, monkeypatch):
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    with pytest.raises(tool.Stop):
        tool.check_url(url)


def test_local_url_is_accepted(monkeypatch):
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    assert tool.check_url("postgresql://u@127.0.0.1:55444/land_stats").port == 55444


def test_from_before_2019_is_refused():
    with pytest.raises(tool.Stop):
        tool.months(date(2018, 12, 1), date(2019, 1, 1))
    assert tool.main(["--check", "--from", "2018-12", "--to", "2019-01"]) == 3


def test_argument_errors_do_not_use_the_fingerprint_code():
    assert tool.main(["--apply", "--from", "2025-12", "--to", "2025-12"]) == 3


def test_check_separates_normal_residual_from_missing(tmp_path, ledger):
    residual = [row(1, beopjungri_code=""), row(2, beopjungri_code=None), row(3, sigungu_code="")]
    store = FakeStore(residual)
    assert tool.run(args(tmp_path, mode="--check", out="a"), store, ledger) == 0
    assert summary(tmp_path, "a")["totals"]["normal_residual"] == 3
    store = FakeStore(residual + [row(4)], sql_extra=1)
    assert tool.run(args(tmp_path, mode="--check", out="b"), store, ledger) == 1
    totals = summary(tmp_path, "b")["totals"]
    assert (totals["true_missing"], totals["sql_minus_python"]) == (1, 1)
    assert store.appends == []


def test_residual_rows_get_no_record_from_the_real_judge(tmp_path, ledger):
    rows = [row(1, beopjungri_code=""), row(2, sigungu_code="")]
    assert tool.run(args(tmp_path), FakeStore(rows), ledger) == 0
    assert summary(tmp_path)["totals"]["judged"] == 0


def test_source_has_no_changing_statements():
    source = Path(tool.__file__).read_text(encoding="utf-8")
    assert not re.search(r"\b(update|delete|truncate|alter|drop)\b", source, re.IGNORECASE)
    assert "get_engine" not in source and ".env." not in source

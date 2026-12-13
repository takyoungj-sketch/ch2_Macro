#!/usr/bin/env python3
"""REG-003 토지 원장에 옛·새 법정동 코드로 두 번 들어 있는 같은 거래 정리(일회성).

대상은 TARGETS의 세 지역(화성 읍·면, 용인 양지읍, 음성 대소읍)과 land_stats뿐이다.
중복이 아닌 옛 코드 행은 옮기지 않는다(region_code_history로 마트에서 합쳐진다).

모드
  (기본) --dry-run    READ ONLY 트랜잭션에서 바꿀 대상과 건수만 출력하고 ROLLBACK.
  --baseline <파일>   READ ONLY. 적용 전 기준값(R4)을 JSON으로 저장. 있는 파일은 덮어쓰지 않는다.
  --apply             MANIFEST·baseline·--verify-sha가 모두 있고 REG-002가 먼저 적용돼 있어야 시작.
                      한 트랜잭션이며 검증이 실패하면 ROLLBACK. --baseline <파일>은 읽기만 한다.
  --rehearsal         위 모드를 로컬 임시 DB land_stats_reg002r(REG-002와 같은 것)에서 한다.

  --export-archive <파일>  보관 표를 pg_dump(-Fc)로 뜨고 옆에 <파일>.json(sha256·행 수)을 적는다.
  --drop-archive <파일>    그 파일·sha256·표 내용이 모두 맞을 때만 보관 표를 DROP한다.

하지 않는 것: 다른 DB, region_codes·region_code_history, 마트, 그 밖의 raw.
공통 함수는 pipeline/oneoff/reg002_incheon.py(7df9ba0f)에서 복사했다.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterable, Mapping

import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from transaction_hash import hash_from_series  # noqa: E402  (loader clean.py와 같은 함수)

DEFAULT_BACKUP_MANIFEST = Path(r"D:\ch2\_db_backup\monthly-202612\MANIFEST.txt")
DEFAULT_BASELINE = Path(r"D:\ch2\_db_backup\monthly-202612\reg003_baseline_pre.json")
BASELINE_KIND = "reg003_land_dup_baseline_v3"
DB_NAME = "land_stats"
# MANIFEST는 월간 M1이 만드는 네 DB 백업을 그대로 쓴다.
DB_NAMES = ("land_stats", "built_stats", "collective_stats", "rent_stats")
REHEARSAL_DB = "land_stats_reg002r"
MARKER = "reg003"


@dataclass(frozen=True)
class Target:
    label: str
    old_prefix: str
    new_prefixes: tuple[str, ...]
    pairs: int


# 적용 대상. 이력표의 다른 쌍에서 중복이 나와도 보고만 하고 적용하지 않는다.
TARGETS = (
    Target("화성 읍·면", "41590", ("41591", "41593"), 169),
    Target("용인 양지읍", "41461360", ("41461262",), 10),
    Target("음성 대소읍", "43770340", ("43770256",), 12),
)
# 위 191쌍(옛 코드, 새 코드)의 sha256. 이력표가 바뀌면 멈춘다.
PAIRS_SHA = "58415a738df87fab0a7c614397d1f69433b6b508af6d9feefa78476bcf2710b1"
REG002_OLD_SIGUNGU = ("28110", "28140", "28260")

LINK_TABLE = "land_transaction_trait_link"
RAW_TABLE = "land_transactions_raw"
RAW_ARCHIVE = "land_transactions_raw_reg003_removed"
ARCHIVE_KIND = "reg003_raw_archive_v1"
DEFAULT_PG_BIN = r"C:\Program Files\PostgreSQL\18\bin"
LAND_NOTES_MAX = 240  # land_transactions.mapping_notes varchar(240)
# 대상 지역의 raw 이름. 화성은 동도 걸리지만 정제한 코드로 다시 거른다.
REGION_RAW = r"화성시\s|처인구\s+양지(읍|면)|음성군\s+대소(읍|면)"
# 그중 옛 이름: 구가 없는 '화성시 ○○읍·면', 양지면, 대소면.
OLD_NAME_RAW = r"화성시\s+\S+(읍|면)(\s|$)|처인구\s+양지면|음성군\s+대소면"


class Undecidable(RuntimeError):
    """대응·분류를 하나로 정할 수 없음 — 멈추고 보고한다."""


def expect(actual: int, expected: int, what: str) -> int:
    if actual != expected:
        raise RuntimeError(f"{what}: expected={expected} actual={actual}")
    return actual


# ---------------------------------------------------------------- 접속·공용 조회
def target_dbname(*, rehearsal: bool) -> str:
    return REHEARSAL_DB if rehearsal else DB_NAME


def connect(*, read_only: bool, timeout_ms: int, rehearsal: bool = False) -> psycopg2.extensions.connection:
    if os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE"):
        raise RuntimeError("refusing PGHOSTADDR/PGSERVICE environment overrides")
    host = os.environ.get("CH2_REG003_DB_HOST", "localhost")
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(f"refusing non-local database host: {host}")
    user = (
        os.environ.get("CH2_REG003_READ_USER", "ch2_ro")
        if read_only
        else os.environ.get("CH2_REG003_APPLY_USER", "postgres")
    )
    return psycopg2.connect(
        host=host,
        port=int(os.environ.get("CH2_REG003_DB_PORT", "5432")),
        dbname=target_dbname(rehearsal=rehearsal),
        user=user,
        connect_timeout=10,
        application_name="reg003_ro" if read_only else "reg003_apply",
        options=(
            f"-c default_transaction_read_only={'on' if read_only else 'off'} "
            f"-c statement_timeout={timeout_ms} -c work_mem=256MB "
            "-c timezone=UTC -c datestyle=ISO -c extra_float_digits=1"
        ),
    )


def begin(conn: psycopg2.extensions.connection, *, read_only: bool) -> None:
    conn.set_session(readonly=read_only, autocommit=False)
    if one(conn, "SHOW transaction_read_only")[0] != ("on" if read_only else "off"):
        raise RuntimeError("transaction_read_only guard failed")


def rows_of(conn, query, params=None) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def one(conn, query, params=None) -> tuple:
    return rows_of(conn, query, params)[0]


def execute(conn, query, params=None) -> int:
    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.rowcount


def table_exists(conn, table: str) -> bool:
    return bool(one(conn, "SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",))[0])


def table_columns(conn, table: str) -> set[str]:
    return {
        r[0]
        for r in rows_of(
            conn,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=%s",
            (table,),
        )
    }


def checksum(conn, table: str, expr: str, where: str = "TRUE", params: tuple = ()) -> dict[str, Any]:
    """행 수와 순서 무관 체크섬."""
    n, total = one(
        conn,
        f"SELECT count(*), coalesce(sum(hashtextextended({expr}, 0)::numeric), 0)::text "
        f"FROM {table} t WHERE {where}",
        params,
    )
    return {"rows": int(n), "checksum": str(total)}


# ---------------------------------------------------------------- 옛→새 대응
def is_target(old: str, new: str) -> Target | None:
    """화성 동(코드 끝 00)은 REG-001이 끝냈으므로 리만 본다."""
    for target in TARGETS:
        if old.startswith(target.old_prefix) and new.startswith(target.new_prefixes) and old[8:] != "00":
            return target
    return None


def pairs_sha(pairs: Mapping[str, str]) -> str:
    return hashlib.sha256(repr(sorted(pairs.items())).encode("utf-8")).hexdigest()


def target_pairs(history: Iterable[tuple[str, str]]) -> dict[str, str]:
    """이력에서 대상 쌍만 고른다. 1:1이 아니거나 쌍 수가 TARGETS와 다르면 멈춘다."""
    history = list(history)
    pairs = {old: new for old, new in history if is_target(old, new)}
    codes = set(pairs) | set(pairs.values())
    # 대상 코드가 이력에 한 번씩만 나와야 한다(갈라짐·합쳐짐·연쇄가 없음).
    seen = sum((old in codes) + (new in codes) for old, new in history)
    if len(codes) != 2 * len(pairs) or seen != len(codes):
        raise Undecidable("대상 이력이 1:1이 아님")
    counts = Counter(is_target(old, new).label for old, new in pairs.items())
    if any(counts[t.label] != t.pairs for t in TARGETS):
        raise Undecidable(f"대상 쌍 수가 다름: {dict(counts)}")
    return pairs


def load_history(conn) -> list[tuple[str, str]]:
    return [
        (str(a), str(b))
        for a, b in rows_of(
            conn, "SELECT btrim(from_code::text), btrim(to_code::text) FROM region_code_history ORDER BY 1, 2"
        )
    ]


def load_pairs(conn, history: list[tuple[str, str]]) -> dict[str, str]:
    pairs = target_pairs(history)
    if pairs_sha(pairs) != PAIRS_SHA:
        raise Undecidable(f"대상 쌍이 만들 때와 다름: {pairs_sha(pairs)}")
    codes = {
        str(c).strip(): (str(name).strip(), bool(active))
        for c, name, active in rows_of(
            conn,
            "SELECT beopjungri_code, beopjungri_name, is_active "
            "FROM region_codes WHERE btrim(beopjungri_code::text) = ANY(%s)",
            ([*pairs, *pairs.values()],),
        )
    }
    bad = [
        old for old, new in pairs.items()
        if old not in codes or new not in codes or codes[old][1] or not codes[new][1]
        or codes[old][0] != codes[new][0]
    ]
    if bad:
        raise Undecidable(f"대장의 이름·활성 여부가 맞지 않는 쌍 {len(bad)}건: {bad[:5]}")
    return pairs


# ---------------------------------------------------------------- 토지 분류
LAND_COLUMNS = (
    "id", "transaction_hash", "beopjungri_code", "contract_year", "contract_month",
    "contract_date", "lot_display", "area_sqm", "total_price_10k", "is_cancelled",
    "raw_id", "mapping_notes", "land_category", "zone_type", "is_valid",
    "partial_ownership_label", "deal_type",
)


def land_hash_for_row(row: Mapping[str, Any]) -> str:
    return hash_from_series(row)


def fetch_land(conn, codes: Iterable[str]) -> list[dict[str, Any]]:
    """코드 목록의 원장 행. 시군구 인덱스로 읽고 코드로 거른다."""
    wanted = set(codes)
    query = f"SELECT {', '.join(LAND_COLUMNS)} FROM land_transactions WHERE sigungu_code = ANY(%s::char(5)[])"
    out = []
    for values in rows_of(conn, query, (sorted({c[:5] for c in wanted}),)):
        row = dict(zip(LAND_COLUMNS, values))
        row["beopjungri_code"] = str(row["beopjungri_code"] or "").strip()
        row["transaction_hash"] = str(row["transaction_hash"]).strip()
        row["is_cancelled"] = bool(row["is_cancelled"])
        if row["beopjungri_code"] in wanted:
            out.append(row)
    return out


@dataclass
class Trade:
    """해제 여부만 빼고 hash 재료가 같은 거래. old·new: 해제 여부 → 원장 행."""

    old: dict[bool, dict[str, Any]]
    new: dict[bool, dict[str, Any]]


def group_trades(rows: Iterable[Mapping[str, Any]], pairs: Mapping[str, str]) -> dict[str, Trade]:
    trades: dict[str, Trade] = defaultdict(lambda: Trade({}, {}))
    mismatch = 0
    for row in rows:
        code = row["beopjungri_code"]
        mismatch += land_hash_for_row(row) != row["transaction_hash"]
        key = land_hash_for_row({**row, "beopjungri_code": pairs.get(code, code), "is_cancelled": False})
        side = trades[key].old if code in pairs else trades[key].new
        if row["is_cancelled"] in side:
            raise Undecidable(f"같은 코드에 같은 거래가 둘: id={row['id']}")
        side[row["is_cancelled"]] = dict(row)
    if mismatch:
        raise Undecidable(f"저장 hash가 현행 공식과 다른 행 {mismatch}건 — 중복 판정 불가")
    return dict(trades)


MOVE_ACTIONS = ("move_old_cancelled", "move_old_missing")


@dataclass(frozen=True)
class LandPlanRow:
    # "delete_duplicate"     옛 행. 새 코드에 같은 hash가 있음
    # "delete_old_valid"     옛 유효 행. 새 코드에는 해제 행만 있음
    # "delete_new_valid"     새 유효 행. 옛 코드에는 지목이 같은 해제 행만 있고 새 코드에는 해제 행이 없음
    # "move_old_cancelled"   그 옛 해제 행. 새 코드로 옮김
    # "move_old_missing"     옛 코드에 유효·해제 행이 둘 다 있고 새 코드에는 하나뿐일 때, 새 코드에 없는 쪽.
    #                        원천에 두 줄로 신고된 거래라 새 코드에도 둘 다 남긴다(T 결정 2026-12-13)
    action: str
    id: int
    raw_id: int | None
    new_code: str
    hash: str
    target_hash: str  # 이 거래를 대신하는 행의 hash(이동이면 자기 새 hash)


def classify_trade(trade: Trade, new_code: str) -> list[LandPlanRow]:
    """옛·새 한쪽에만 있는 거래는 건드리지 않는다. 해제 여부만 어긋난 한 줄씩이면 해제 쪽을 남긴다.

    옛 해제·새 유효는 지목까지 같아야 짝이다(hash에 지목이 없다. REG-002와 같은 규칙). 다르면 둘 다 둔다.
    """
    old, new = trade.old, trade.new
    if not old or not new:
        return []

    def planned(action: str, row: Mapping[str, Any], target: str) -> LandPlanRow:
        raw_id = None if row["raw_id"] is None else int(row["raw_id"])
        return LandPlanRow(action, int(row["id"]), raw_id, new_code, row["transaction_hash"], target)

    def moved_hash(row: Mapping[str, Any]) -> str:
        return land_hash_for_row({**row, "beopjungri_code": new_code})

    out = [
        planned("delete_duplicate", old[c], new[c]["transaction_hash"]) for c in (False, True) if c in old and c in new
    ]
    missing = [c for c in old if c not in new]
    if not missing:
        return out
    row = old[missing[0]]  # 새 쪽에 하나는 있으므로 빠진 쪽은 많아야 하나다
    if len(old) == 2:
        return [*out, planned("move_old_missing", row, moved_hash(row))]
    if row["is_cancelled"]:
        if row["land_category"] != new[False]["land_category"]:
            return []
        return [
            planned("move_old_cancelled", row, moved_hash(row)),
            planned("delete_new_valid", new[False], moved_hash(row)),
        ]
    return [planned("delete_old_valid", row, new[True]["transaction_hash"])]


# ---------------------------------------------------------------- link 분류
@dataclass(frozen=True)
class LinkPlanRow:
    hash: str
    target_hash: str
    # "keep_new"     새 link가 이미 제 hash에 있음(바꾸지 않음)
    # "move_new"     지우는 새 유효 행의 link를 이동 행 hash로
    # "keep_old"     옛 link에만 공시가격 → 새 link를 지우고 옛 link의 hash만 바꿈
    # "relocate_old" 새 link가 없어 옛 link의 hash만 바꿈
    # "delete_old" | "delete_new"
    action: str


REHASH_ACTIONS = ("move_new", "keep_old", "relocate_old")
DELETE_LINK_ACTIONS = ("delete_old", "delete_new")


def classify_links(plan: Iterable[LandPlanRow], priced: Mapping[str, bool]) -> list[LinkPlanRow]:
    """priced: link가 달린 hash → 공시가격이 있는가. 거래(target_hash)마다 link 하나만 남긴다."""
    sides: dict[str, tuple[set[str], set[str]]] = {}
    for row in plan:
        new_side, old_side = sides.setdefault(row.target_hash, ({row.target_hash}, set()))
        (new_side if row.action == "delete_new_valid" else old_side).add(row.hash)
    out = []
    for target, (new_side, old_side) in sorted(sides.items()):
        # 같은 편이 둘이면 가격 있는 것, 그다음 제 hash에 있는 것을 먼저 본다.
        new = sorted((h for h in new_side if h in priced), key=lambda h: (not priced[h], h != target, h))
        old = sorted((h for h in old_side if h in priced), key=lambda h: (not priced[h], h))
        if not new and not old:
            continue
        use_old = bool(old) and (not new or (priced[old[0]] and not priced[new[0]]))
        keeper = old[0] if use_old else new[0]
        if use_old:
            kept = "keep_old" if new else "relocate_old"
        else:
            kept = "keep_new" if keeper == target else "move_new"
        out.append(LinkPlanRow(keeper, target, kept))
        out += [LinkPlanRow(h, target, "delete_new") for h in new if h != keeper]
        out += [LinkPlanRow(h, target, "delete_old") for h in old if h != keeper]
    return out


def price_balance(links: Iterable[LinkPlanRow], priced: Mapping[str, bool]) -> dict[str, int]:
    before: Counter[str] = Counter()
    after: Counter[str] = Counter()
    for item in links:
        before[item.target_hash] += priced[item.hash]
        if item.action not in DELETE_LINK_ACTIONS:
            after[item.target_hash] += priced[item.hash]
    return {
        "removed_priced": sum(before.values()) - sum(after.values()),
        "pairs_losing_price": sum(n > 0 and not after[h] for h, n in before.items()),
    }


def fetch_link_prices(conn, hashes: Iterable[str]) -> dict[str, bool]:
    """link가 있는 hash → 공시가격이 있는가."""
    found: dict[str, bool] = {}
    wanted = sorted(set(hashes))
    for start in range(0, len(wanted), 5000):
        found.update(
            (str(h).strip(), bool(p))
            for h, p in rows_of(
                conn,
                f"SELECT transaction_hash, official_price_won IS NOT NULL FROM {LINK_TABLE} "
                "WHERE transaction_hash = ANY(%s::char(64)[])",
                (wanted[start:start + 5000],),
            )
        )
    return found


# ---------------------------------------------------------------- 미연결 raw
def fetch_unlinked_raw(conn) -> list[tuple]:
    """clean.py fetch_unprocessed_raw(--since 없음)가 집는 raw 중 대상 지역 이름인 것."""
    return rows_of(
        conn,
        f"WITH u AS MATERIALIZED (SELECT r.id FROM {RAW_TABLE} r WHERE NOT EXISTS "
        "(SELECT 1 FROM land_transactions lt WHERE lt.raw_id = r.id)) "
        "SELECT r.id, r.source_year, r.source_month, r.raw_data, r.raw_data->>'sigungu_name' ~ %s "
        f"FROM u JOIN {RAW_TABLE} r USING (id) WHERE r.raw_data->>'sigungu_name' ~ %s ORDER BY r.id",
        (OLD_NAME_RAW, REGION_RAW),
    )


def region_lookup(*, timeout_ms: int, rehearsal: bool) -> dict:
    """clean.py가 쓰는 주소 → 코드 표. region_codes만 읽는 별도 READ ONLY 접속."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    import clean

    engine = create_engine(
        "postgresql+psycopg2://",
        creator=lambda: connect(read_only=True, timeout_ms=timeout_ms, rehearsal=rehearsal),
        poolclass=NullPool,
    )
    return clean.build_region_lookup(engine)


def clean_raws(raws: list[tuple], lookup: dict, new_codes: set[str]) -> list[dict[str, Any]]:
    """미연결 raw를 clean.py main()과 같은 함수로 정제하고 대상 리만 남긴다."""
    if not raws:
        return []
    import clean
    import pandas as pd

    frame = clean.clean_dataframe(
        pd.DataFrame(
            {"_raw_id": i, "_source_year": y, "_source_month": m, **data} for i, y, m, data, _old in raws
        )
    )
    expect(len(frame), len(raws), "정제한 미연결 raw")
    mapped = clean.map_beopjungri_codes(frame, lookup)["beopjungri_code"]
    frame["beopjungri_code"] = mapped.fillna("").astype(str).str.strip().values
    old_names = {int(i): bool(old) for i, _y, _m, _data, old in raws}
    out = []
    for rec in frame.to_dict("records"):
        rec["raw_id"] = int(rec["raw_id"])
        rec["old_name"] = old_names[rec["raw_id"]]
        if rec["beopjungri_code"] in new_codes:
            rec["transaction_hash"] = clean._make_hash(rec)
            out.append(rec)
        elif rec["old_name"] or not rec["beopjungri_code"]:
            raise Undecidable(f"대상 이름인데 대상 코드로 풀리지 않는 raw: {rec['raw_id']}")
    return out


def unlinked_reasons(
    records: Iterable[Mapping[str, Any]], ledger: set[str], new_to_old: Mapping[str, str]
) -> dict[int, str]:
    """지울 미연결 raw(옛 이름만) → 사유."""
    out = {}
    for rec in records:
        if not rec["old_name"]:
            continue
        old_hash = land_hash_for_row({**rec, "beopjungri_code": new_to_old[rec["beopjungri_code"]]})
        if old_hash in ledger:
            out[rec["raw_id"]] = "unlinked_dup"
        elif rec["transaction_hash"] in ledger:
            out[rec["raw_id"]] = "unlinked_dup_newcode"
        else:
            out[rec["raw_id"]] = "unlinked_missing"
    return out


SIM_COLUMNS = (
    ("id", "bigint"), ("beopjungri_code", "text"), ("contract_date", "date"), ("area_sqm", "numeric"),
    ("total_price_10k", "numeric"), ("land_category", "text"), ("zone_type", "text"),
    ("is_cancelled", "boolean"), ("is_valid", "boolean"), ("lot_display", "text"),
    ("partial_ownership_label", "text"), ("deal_type", "text"),
)


def dedupe_query() -> str:
    """월간 dedupe_land_transactions.py의 실제 SELECT. 원장 대신 같은 이름의 CTE를 읽게 한다."""
    from dedupe_land_transactions import CREATE_DUP_IDS_WORK

    select = CREATE_DUP_IDS_WORK.split(" AS\n", 1)[1]
    if not select.startswith("SELECT id FROM") or select.count("FROM land_transactions") != 1:
        raise RuntimeError("dedupe_land_transactions.py의 SQL 모양이 바뀜")
    names = ", ".join(name for name, _ in SIM_COLUMNS)
    types = ", ".join(f"%s::{kind}[]" for _, kind in SIM_COLUMNS)
    return f"WITH land_transactions AS (SELECT * FROM unnest({types}) AS s({names})) {select}"


def none_if_missing(value: Any) -> Any:
    return None if value is None or value != value else value  # NaN·NaT


def simulate_clean_dedupe(
    conn, ledger: list[Mapping[str, Any]], records: list[Mapping[str, Any]]
) -> dict[str, Any]:
    """남은 미연결 raw를 clean.py UPSERT → dedupe한 뒤 원장에 새로 늘어나는 행."""
    known = {row["transaction_hash"] for row in ledger}
    fresh: dict[str, Mapping[str, Any]] = {}
    for rec in records:  # upsert_transactions처럼 금액·계약월 없는 행은 빼고, 같은 hash는 마지막 것만
        needed = (rec["total_price_10k"], rec["contract_year"], rec["contract_month"])
        if rec["transaction_hash"] not in known and all(none_if_missing(v) is not None for v in needed):
            fresh[rec["transaction_hash"]] = rec
    inserted = {-(i + 1): rec for i, rec in enumerate(fresh.values())}

    def place(row: Mapping[str, Any]) -> tuple[str, str]:
        return row["beopjungri_code"], str(none_if_missing(row["contract_date"]))[:10]

    def values(row: Mapping[str, Any], row_id: int) -> tuple:
        return (row_id, *(none_if_missing(row[c]) for c, _ in SIM_COLUMNS[1:]))

    # dedupe 기준에 코드와 계약일이 들어가므로 그 둘이 같은 원장 행만 넘기면 결과가 같다.
    near = {place(r) for r in inserted.values()}
    beside = [r for r in ledger if place(r) in near]
    rows = [values(r, int(r["id"])) for r in beside] + [values(r, i) for i, r in inserted.items()]
    before: set[int] = set()
    gone: set[int] = set()
    if inserted:
        query = dedupe_query()
        if beside:
            before = {int(r[0]) for r in rows_of(conn, query, tuple(map(list, zip(*rows[:len(beside)]))))}
        gone = {int(r[0]) for r in rows_of(conn, query, tuple(map(list, zip(*rows))))}

    def listed(rec: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "raw_id": rec["raw_id"],
            "contract": f"{int(rec['contract_year'])}-{int(rec['contract_month']):02d}",
            "code": rec["beopjungri_code"],
            "land_category": str(rec["land_category"]),
            "is_cancelled": bool(rec["is_cancelled"]),
        }

    def same(row: Mapping[str, Any]) -> tuple:
        return (
            *place(row), f"{float(row['area_sqm'] or 0):.4f}", float(row["total_price_10k"]),
            none_if_missing(row["land_category"]) or "", none_if_missing(row["zone_type"]) or "",
            bool(row["is_cancelled"]),
        )

    # 원장에 dedupe 기준이 같은 유효 행이 있으면, 새 행이 그 행을 밀어내도 행 수는 늘지 않는다.
    existing = {same(r) for r in beside if r["is_valid"]}
    remaining = [
        listed(r) for i, r in inserted.items() if i not in gone and not (r["is_valid"] and same(r) in existing)
    ]
    expect(len(remaining), len(inserted) - (len(gone) - len(before)), "시뮬레이션 증감")
    return {
        "unlinked_raw": len(records),
        "inserted": len(inserted),
        "removed_by_dedupe": len(gone) - len(before),
        "ledger_already_duplicated": len(before),
        "remaining": len(remaining),
        "remaining_rows": sorted(remaining, key=lambda r: r["raw_id"]),
    }


# ---------------------------------------------------------------- 전체 계획
@dataclass
class Plan:
    land: list[LandPlanRow]
    links: list[LinkPlanRow]
    raws: dict[int, str]
    summary: dict[str, Any]


def ledger_after(rows: Iterable[Mapping[str, Any]], plan: Iterable[LandPlanRow]) -> list[dict[str, Any]]:
    by_id = {p.id: p for p in plan}
    out = []
    for row in rows:
        item = by_id.get(int(row["id"]))
        if item is None:
            out.append(dict(row))
        elif item.action in MOVE_ACTIONS:
            out.append({**row, "beopjungri_code": item.new_code, "transaction_hash": item.target_hash})
    return out


def check_raw_owners(conn, raw_ids: list[int], land_ids: set[int]) -> None:
    """지울 raw가 모두 있고, 지우지 않는 원장 행이 쓰는 raw는 없어야 한다."""
    found = 0
    others: set[int] = set()
    for start in range(0, len(raw_ids), 5000):
        chunk = raw_ids[start:start + 5000]
        found += int(one(conn, f"SELECT count(*) FROM {RAW_TABLE} WHERE id = ANY(%s)", (chunk,))[0])
        others |= {
            int(r[0]) for r in rows_of(conn, "SELECT id FROM land_transactions WHERE raw_id = ANY(%s)", (chunk,))
        } - land_ids
    if found != len(raw_ids) or others:
        raise Undecidable(f"지울 raw {len(raw_ids)} 중 존재 {found}, 남는 원장 행도 쓰는 것 {len(others)}")


def classify_ledger(
    rows: list[dict[str, Any]], pairs: Mapping[str, str]
) -> tuple[list[LandPlanRow], dict[str, Any]]:
    """원장 행 → 처리 계획과 보고용 건수."""
    land: list[LandPlanRow] = []
    regions: dict[str, Counter] = {t.label: Counter() for t in TARGETS}
    new_to_old = {new: old for old, new in pairs.items()}
    quality: Counter[str] = Counter()
    moves, held = [], []
    for trade in group_trades(rows, pairs).values():
        if not trade.old or not trade.new:
            continue
        new_code = next(iter(trade.new.values()))["beopjungri_code"]
        items = classify_trade(trade, new_code)
        land += items
        if True in trade.old and False in trade.new and (not items or items[0].action == "move_old_cancelled"):
            old, new = trade.old[True], trade.new[False]
            (moves if items else held).append({
                "old_id": int(old["id"]), "new_id": int(new["id"]),
                "contract": str(old["contract_date"])[:7], "new_code": new_code,
                "old_category": old["land_category"], "new_category": new["land_category"],
                "area_sqm": float(old["area_sqm"]),
            })
        if not items:
            continue
        stat = regions[is_target(new_to_old[new_code], new_code).label]
        stat["trades"] += 1
        stat.update(p.action for p in items)
        for cancelled in trade.old.keys() & trade.new.keys():
            old, new = trade.old[cancelled], trade.new[cancelled]
            category = old["land_category"] != new["land_category"]
            zone = old["zone_type"] != new["zone_type"]
            stat["same_hash_pairs"] += 1
            quality["same_hash.category_differs"] += category
            quality["same_hash.zone_differs"] += zone
            quality["same_hash.either_differs"] += category or zone
        actions = {p.action for p in items}
        for action, old_flag in (("move_old_cancelled", True), ("delete_old_valid", False)):
            if action in actions:
                old, new = trade.old[old_flag], trade.new[not old_flag]
                quality[f"{action}.category_differs"] += old["land_category"] != new["land_category"]
        if "move_old_missing" in actions:
            kind = "valid" if False not in trade.new else "cancelled"
            quality[f"move_old_missing.{kind}_row_moved"] += 1
    moves.sort(key=lambda m: m["old_id"])
    actions = Counter(p.action for p in land)
    return land, {
        "regions": {label: dict(sorted(stat.items())) for label, stat in regions.items()},
        "actions": {a: actions[a] for a in (
            "delete_duplicate", "delete_old_valid", "delete_new_valid", *MOVE_ACTIONS)},
        "quality": dict(sorted(quality.items())),
        # 지목이 달라 짝으로 보지 않은 옛 해제·새 유효. 둘 다 그대로 둔다.
        "cancel_pairs_held": sorted(held, key=lambda m: m["old_id"]),
        "move_sample": moves[:: max(1, len(moves) // 10)][:10],
    }


def build_plan(conn, pairs: Mapping[str, str], lookup: dict) -> Plan:
    """토지·link·raw 분류와 적용 뒤 시뮬레이션. 읽기만 한다."""
    new_to_old = {new: old for old, new in pairs.items()}
    rows = fetch_land(conn, [*pairs, *new_to_old])
    notes = {int(r["id"]): str(r["mapping_notes"] or "") for r in rows}
    land, land_summary = classify_ledger(rows, pairs)
    moved = [p for p in land if p.action in MOVE_ACTIONS]
    deleted = [p for p in land if p.action not in MOVE_ACTIONS]
    hashes_now = {r["transaction_hash"] for r in rows}
    if len({p.target_hash for p in moved}) != len(moved) or {p.target_hash for p in moved} & hashes_now:
        raise Undecidable("옮길 행의 새 hash가 이미 있음")
    if any(len(notes[p.id]) + len(f"; {MARKER}") > LAND_NOTES_MAX for p in moved):
        raise Undecidable("mapping_notes 길이 초과")
    if any(p.raw_id is None for p in deleted) or len({p.raw_id for p in deleted}) != len(deleted):
        raise Undecidable("지울 원장 행의 raw가 없거나 겹침")

    priced = fetch_link_prices(conn, {h for p in land for h in (p.hash, p.target_hash)})
    links = classify_links(land, priced)
    balance = price_balance(links, priced)
    if balance["pairs_losing_price"]:
        raise Undecidable(f"공시가격 link를 잃는 짝 {balance['pairs_losing_price']}건")
    link_actions = Counter(p.action for p in links)
    old_links = [h for h in {p.hash for p in land if p.action != "delete_new_valid"} if h in priced]

    records = clean_raws(fetch_unlinked_raw(conn), lookup, set(new_to_old))
    reasons = unlinked_reasons(records, hashes_now, new_to_old)
    raws = {p.raw_id: p.action for p in deleted} | reasons
    expect(len(raws), len(deleted) + len(reasons), "연결·미연결 raw가 겹침")
    check_raw_owners(conn, sorted(raws), {p.id for p in deleted})
    if raws and table_exists(conn, RAW_ARCHIVE):
        raise RuntimeError(f"보관 표가 이미 있는데 지울 raw가 {len(raws)}건 남음: {RAW_ARCHIVE}")
    after = ledger_after(rows, land)
    simulation = simulate_clean_dedupe(conn, after, [r for r in records if r["raw_id"] not in raws])
    code_counts = Counter(r["beopjungri_code"] for r in rows)
    summary = {
        "target_rows": len(rows),
        "old_code_rows": sum(code_counts[c] for c in pairs),
        "deleted_rows": len(deleted),
        **land_summary,
        "links": {
            **{a: link_actions[a] for a in ("keep_new", *REHASH_ACTIONS, *DELETE_LINK_ACTIONS)},
            "old_links_in_trades": len(old_links),
            "old_links_in_trades_priced": sum(priced[h] for h in old_links),
            "orphans_taken": sum(p.target_hash in priced for p in moved),
            "orphans_taken_keys": sorted(p.target_hash for p in moved if p.target_hash in priced),
            **balance,
        },
        "raw": {
            "delete": len(raws),
            "by_reason": dict(sorted(Counter(raws.values()).items())),
            "unlinked_old_name": len(reasons),
            "unlinked_new_name_kept": len(records) - len(reasons),
        },
        "after_clean_dedupe": simulation,
        "code_counts": dict(sorted(code_counts.items())),
        "expected_code_counts": dict(sorted(Counter(r["beopjungri_code"] for r in after).items())),
    }
    return Plan(land, links, raws, summary)


def scan_history(conn, history: list[tuple[str, str]]) -> dict[str, Any]:
    """이력표 전체 쌍에서 옛·새 같은 거래를 센다. 적용 대상이 아닌 지역은 여기서만 보고한다."""

    def label(old: str, new: str) -> str:
        target = is_target(old, new)
        return target.label if target else f"대상 아님 {old[:5]}→{new[:5]}"

    out: dict[str, Counter] = defaultdict(Counter)
    to_new = defaultdict(set)
    for old, new in history:
        to_new[old].add(new)
        out[label(old, new)]["pairs"] += 1
    old_rows = fetch_land(conn, to_new)
    news = {new for row in old_rows for new in to_new[row["beopjungri_code"]]}
    ledger = {r["transaction_hash"] for r in fetch_land(conn, news)}
    for row in old_rows:
        for new in to_new[row["beopjungri_code"]]:
            stat = out[label(row["beopjungri_code"], new)]
            stat["old_rows"] += 1
            stat["same_hash"] += land_hash_for_row({**row, "beopjungri_code": new}) in ledger
    return {k: {c: v[c] for c in ("pairs", "old_rows", "same_hash")} for k, v in sorted(out.items())}


def reg002_relation(conn, plan: Plan, pairs: Mapping[str, str]) -> dict[str, int]:
    """REG-002(인천)와 대상이 겹치는지, REG-002가 적용된 상태인지."""
    old = list(REG002_OLD_SIGUNGU)
    return {
        "code_overlap": sum(c.startswith("28") for pair in pairs.items() for c in pair),
        "raw_overlap": int(one(
            conn,
            f"SELECT count(*) FROM {RAW_TABLE} WHERE id = ANY(%s) AND raw_data->>'sigungu_name' ~ '^인천'",
            (sorted(plan.raws),),
        )[0]),
        "incheon_old_ledger_rows": int(one(
            conn, "SELECT count(*) FROM land_transactions WHERE sigungu_code = ANY(%s::char(5)[])", (old,)
        )[0]),
        "incheon_old_active_codes": int(one(
            conn,
            "SELECT count(*) FROM region_codes WHERE left(beopjungri_code::text, 5) = ANY(%s) AND is_active",
            (old,),
        )[0]),
    }


def check_reg002(relation: Mapping[str, int]) -> None:
    if relation["code_overlap"] or relation["raw_overlap"]:
        raise RuntimeError(f"REG-002와 대상이 겹침: {dict(relation)}")
    if relation["incheon_old_ledger_rows"] or relation["incheon_old_active_codes"]:
        # 대상은 겹치지 않지만, REG-003을 먼저 하면 REG-002의 '인천 밖 불변' 검증이 실패한다.
        raise RuntimeError(f"REG-002가 아직 적용되지 않음(순서: REG-002 → REG-003): {dict(relation)}")


LEDGER_EXPR = (
    "concat_ws('|', t.id, btrim(t.transaction_hash), btrim(t.beopjungri_code), btrim(t.sigungu_code), "
    "t.is_cancelled, t.is_valid, t.raw_id)"
)


def outside_checksums(conn, codes: list[str]) -> dict[str, Any]:
    """대상 코드 밖의 원장. 인천은 같은 밤 REG-002가 바꾸므로 따로 둔다."""
    out = {"incheon": {"rows": 0, "checksum": "0"}, "rest": {"rows": 0, "checksum": "0"}}
    for incheon, n, total in rows_of(
        conn,
        "SELECT coalesce(t.beopjungri_code >= '28' AND t.beopjungri_code < '29', FALSE), count(*), "
        f"sum(hashtextextended({LEDGER_EXPR}, 0)::numeric)::text FROM land_transactions t "
        "WHERE (t.beopjungri_code = ANY(%s::char(10)[])) IS NOT TRUE GROUP BY 1",
        (codes,),
    ):
        out["incheon" if incheon else "rest"] = {"rows": int(n), "checksum": str(total)}
    return out


def link_orphans(conn) -> dict[str, list[str]]:
    """원장에 주인이 없는 link의 기본키(hash). 인천은 같은 밤 REG-002가 바꾸므로 따로 둔다."""
    out: dict[str, list[str]] = {"incheon": [], "rest": []}
    for key, incheon in rows_of(
        conn,
        "SELECT l.transaction_hash, coalesce(left(l.ledger_beopjungri_code::text, 2) = '28', FALSE) "
        f"FROM {LINK_TABLE} l LEFT JOIN land_transactions t "
        "ON t.transaction_hash = l.transaction_hash WHERE t.id IS NULL",
    ):
        out["incheon" if incheon else "rest"].append(str(key).strip())
    return {side: sorted(keys) for side, keys in out.items()}


def check_orphans(
    after: Iterable[str], before: Iterable[str], adopted: Iterable[str], touched: Iterable[str]
) -> None:
    """R4. A == B − D. 개수가 같아도 새로 생기거나 엉뚱하게 사라진 고아가 있으면 멈춘다."""
    a, b, d = set(after), set(before), set(adopted)
    created, lost, unfounded = a - b, b - d - a, d - b
    if created or lost or unfounded or a & d:
        raise RuntimeError(
            f"R4 orphan links: 새 고아 {len(created)} {sorted(created)[:3]}, 까닭 없이 사라짐 {len(lost)} "
            f"{sorted(lost)[:3]}, 주인을 못 찾음 {len(a & d)}, 전에 고아가 아니던 입양 {len(unfounded)}"
        )
    still = a & set(touched)
    expect(len(still), 0, f"R4 이 작업이 남기거나 옮긴 link의 고아 {sorted(still)[:3]}")


def collect_snapshot(*, timeout_ms: int, checksums: bool, rehearsal: bool = False) -> dict[str, Any]:
    conn = connect(read_only=True, timeout_ms=timeout_ms, rehearsal=rehearsal)
    try:
        begin(conn, read_only=True)
        history = load_history(conn)
        pairs = load_pairs(conn, history)
        plan = build_plan(conn, pairs, region_lookup(timeout_ms=timeout_ms, rehearsal=rehearsal))
        snapshot = {
            "kind": BASELINE_KIND,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "database": target_dbname(rehearsal=rehearsal),
            "rehearsal": rehearsal,
            "pairs_sha256": pairs_sha(pairs),
            "with_checksums": checksums,
            "history_scan": scan_history(conn, history),
            "reg002": reg002_relation(conn, plan, pairs),
            "plan": plan.summary,
        }
        if checksums:
            snapshot["outside"] = outside_checksums(conn, [*pairs, *pairs.values()])
            snapshot["link_orphans"] = link_orphans(conn)
    finally:
        conn.rollback()
        conn.close()
    print("READ ONLY + ROLLBACK", file=sys.stderr, flush=True)
    return snapshot


def print_report(snapshot: Mapping[str, Any]) -> None:
    plan = {k: v for k, v in snapshot["plan"].items() if not k.endswith("code_counts")}
    print(json.dumps({**snapshot, "plan": plan}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- apply 가드
def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(manifest: Path, *, verify_sha: bool = False) -> None:
    """화성과 같은 형식: db|bytes|sha256|pg_restore_list_items|path, DB 4개 한 줄씩."""
    lines = manifest.read_text(encoding="utf-8-sig").splitlines()
    if not lines or lines[0].split("|") != ["db", "bytes", "sha256", "pg_restore_list_items", "path"]:
        raise RuntimeError("MANIFEST header is invalid")
    rows = [line.split("|") for line in lines[1:] if line.strip()]
    if any(len(r) != 5 for r in rows) or sorted(r[0] for r in rows) != sorted(DB_NAMES):
        raise RuntimeError(f"MANIFEST must contain exactly one row per database: {DB_NAMES}")
    for dbname, size_text, digest, items, dump_path in rows:
        path = Path(dump_path)
        if not path.is_file():
            raise RuntimeError(f"MANIFEST dump is missing: {path}")
        if path.stat().st_size != int(size_text):
            raise RuntimeError(f"MANIFEST size mismatch: {path}")
        if int(items) <= 0 or len(digest) != 64:
            raise RuntimeError(f"MANIFEST metadata is invalid: {dbname}")
        if verify_sha and file_sha256(path) != digest.lower():
            raise RuntimeError(f"MANIFEST SHA mismatch: {path}")


def ensure_apply_guards(manifest: Path, baseline: Path, *, rehearsal: bool = False) -> dict[str, Any]:
    missing = [str(p) for p in (manifest, baseline) if not p.is_file()]
    if missing:
        raise RuntimeError(f"--apply requires existing MANIFEST.txt and baseline: {missing}")
    validate_manifest(manifest, verify_sha=True)
    data = json.loads(baseline.read_text(encoding="utf-8"))
    if data.get("kind") != BASELINE_KIND or not data.get("with_checksums"):
        raise RuntimeError("baseline was not written by reg003 --baseline")
    # 원래 DB의 기준값은 그 백업을 복원한 리허설에 써도 되지만, 반대는 안 된다.
    if data.get("rehearsal") is not False and not rehearsal:
        raise RuntimeError("baseline was taken from a rehearsal database")
    if set(data.get("link_orphans", {})) != {"incheon", "rest"}:
        raise RuntimeError("baseline has no orphan link keys")
    if data.get("pairs_sha256") != PAIRS_SHA:
        raise RuntimeError("baseline was written with a different mapping")
    return data


def check_plan_against_baseline(summary: Mapping[str, Any], baseline_plan: Mapping[str, Any]) -> None:
    """다시 계산한 계획이 baseline과 같아야 한다. 이미 적용된 뒤(할 일 0)면 넘어간다."""
    if not any(summary["actions"].values()) and not summary["raw"]["delete"]:
        return
    now = json.loads(json.dumps(summary))
    changed = [k for k in now if now[k] != baseline_plan.get(k)]
    if changed:
        raise RuntimeError(f"plan differs from baseline: {changed}")


# ---------------------------------------------------------------- apply SQL
def apply_statements() -> list[tuple[str, str]]:
    """실행 순서대로. 고유키(hash)가 부딪치지 않도록 삭제를 먼저 한다."""
    return [
        ("links.delete", (
            f"DELETE FROM {LINK_TABLE} l USING reg003_link_plan p "
            "WHERE l.transaction_hash = p.hash AND p.action IN ('delete_old', 'delete_new')"
        )),
        # hash만 바꾼다. 대장 코드·가격·판정 열은 그 값을 찾은 대장의 기록이므로 그대로 둔다.
        ("links.rehash", (
            f"UPDATE {LINK_TABLE} l SET transaction_hash = p.target_hash FROM reg003_link_plan p "
            "WHERE l.transaction_hash = p.hash AND p.action IN ('move_new', 'keep_old', 'relocate_old')"
        )),
        ("land.delete", (
            "DELETE FROM land_transactions t USING reg003_land_plan p "
            "WHERE t.id = p.id AND p.action NOT IN ('move_old_cancelled', 'move_old_missing')"
        )),
        # 원장 행을 먼저 지워야 raw FK에 걸리지 않는다.
        ("raw.delete", f"DELETE FROM {RAW_TABLE} r USING reg003_raw_plan p WHERE r.id = p.raw_id"),
        ("land.move", (
            "UPDATE land_transactions t SET beopjungri_code = p.new_code, sigungu_code = left(p.new_code, 5), "
            "transaction_hash = p.target_hash, mapping_notes = CASE "
            f"WHEN btrim(coalesce(t.mapping_notes, '')) = '' THEN '{MARKER}' "
            f"WHEN position('{MARKER}' in t.mapping_notes) > 0 THEN t.mapping_notes "
            f"ELSE t.mapping_notes || '; {MARKER}' END "
            "FROM reg003_land_plan p WHERE t.id = p.id AND p.action IN ('move_old_cancelled', 'move_old_missing')"
        )),
    ]


ARCHIVE_CREATE_SQL = (
    f"CREATE TABLE {RAW_ARCHIVE} (LIKE {RAW_TABLE}, removed_at timestamptz NOT NULL DEFAULT now(), "
    "reg003_reason text NOT NULL, PRIMARY KEY (id))"
)


def archive_insert_statement(raw_columns: list[str]) -> sql.Composed:
    cols = sql.SQL(", ").join(map(sql.Identifier, raw_columns))
    picked = sql.SQL(", ").join(sql.SQL("r.{}").format(sql.Identifier(c)) for c in raw_columns)
    return sql.SQL(
        "INSERT INTO {a} ({cols}, reg003_reason) SELECT {picked}, p.reason "
        "FROM {r} r JOIN reg003_raw_plan p ON p.raw_id = r.id"
    ).format(a=sql.Identifier(RAW_ARCHIVE), cols=cols, picked=picked, r=sql.Identifier(RAW_TABLE))


def archive_raw(conn, expected: int) -> int:
    """지울 raw를 보관 표에 복사하고 내용이 같은지 본다. 지울 것이 없으면(2회차) 아무것도 만들지 않는다."""
    if not expected:
        return 0
    if table_exists(conn, RAW_ARCHIVE):
        raise RuntimeError(f"보관 표가 이미 있음: {RAW_ARCHIVE}")
    columns = sorted(table_columns(conn, RAW_TABLE))
    execute(conn, ARCHIVE_CREATE_SQL)
    copied = expect(execute(conn, archive_insert_statement(columns)), expected, "raw.archive")
    same = sql.SQL(" AND ").join(
        sql.SQL("a.{c} IS NOT DISTINCT FROM r.{c}").format(c=sql.Identifier(c)) for c in columns
    )
    matched = one(
        conn,
        sql.SQL("SELECT count(*) FROM {a} a JOIN {r} r ON r.id = a.id WHERE {same}").format(
            a=sql.Identifier(RAW_ARCHIVE), r=sql.Identifier(RAW_TABLE), same=same
        ),
    )[0]
    expect(int(matched), expected, "raw.archive content")
    return copied


PLAN_TABLES = (
    ("reg003_land_plan",
     "id bigint PRIMARY KEY, action text NOT NULL, new_code text NOT NULL, target_hash char(64) NOT NULL"),
    ("reg003_link_plan", "hash char(64) PRIMARY KEY, target_hash char(64) NOT NULL, action text NOT NULL"),
    ("reg003_raw_plan", "raw_id bigint PRIMARY KEY, reason text NOT NULL"),
)


def load_plan_tables(conn, plan: Plan) -> None:
    data = (
        [(p.id, p.action, p.new_code, p.target_hash) for p in plan.land],
        [(p.hash, p.target_hash, p.action) for p in plan.links],
        sorted(plan.raws.items()),
    )
    for (table, columns), rows in zip(PLAN_TABLES, data):
        execute(conn, f"CREATE TEMP TABLE {table} ({columns}) ON COMMIT DROP")
        if rows:
            with conn.cursor() as cur:
                execute_values(cur, f"INSERT INTO {table} VALUES %s", rows, page_size=5000)
        execute(conn, f"ANALYZE {table}")


# 남기는 link의 hash 말고 모든 열. 적용 뒤 그대로인지 본다.
LINK_BEFORE_SQL = (
    "CREATE TEMP TABLE reg003_link_before ON COMMIT DROP AS "
    "SELECT p.target_hash, to_jsonb(l) - 'transaction_hash' AS kept FROM reg003_link_plan p "
    f"JOIN {LINK_TABLE} l ON l.transaction_hash = p.hash WHERE p.action NOT IN ('delete_old', 'delete_new')"
)


def untouched_state(conn, codes: list[str]) -> dict[str, Any]:
    """이 작업이 건드리지 않아야 하는 것 전부. 적용 앞뒤로 같은 트랜잭션에서 잰다."""
    return {
        "outside": outside_checksums(conn, codes),
        "target_rows_not_in_plan": checksum(
            conn, "land_transactions", "t::text",
            "t.beopjungri_code = ANY(%s::char(10)[]) "
            "AND NOT EXISTS (SELECT 1 FROM reg003_land_plan p WHERE p.id = t.id)", (codes,),
        ),
        "links_not_in_plan": checksum(
            conn, LINK_TABLE, "t::text",
            "NOT EXISTS (SELECT 1 FROM reg003_link_plan p WHERE p.hash = t.transaction_hash) "
            "AND NOT EXISTS (SELECT 1 FROM reg003_link_plan p WHERE p.target_hash = t.transaction_hash)",
        ),
    }


def apply_plan(conn, plan: Plan) -> dict[str, int]:
    summary = plan.summary
    want = {
        "links.delete": sum(summary["links"][a] for a in DELETE_LINK_ACTIONS),
        "links.rehash": sum(summary["links"][a] for a in REHASH_ACTIONS),
        "land.delete": summary["deleted_rows"],
        "raw.delete": summary["raw"]["delete"],
        "land.move": sum(summary["actions"][a] for a in MOVE_ACTIONS),
    }
    report = {"raw.archive": archive_raw(conn, summary["raw"]["delete"])}
    for step, statement in apply_statements():
        report[step] = expect(execute(conn, statement), want[step], step)
    return report


def validate_after(
    conn, pairs: Mapping[str, str], lookup: dict, plan: Plan, baseline: Mapping[str, Any],
    before: Mapping[str, Any], orphans_before: Mapping[str, list[str]],
) -> None:
    """R4. 같은 트랜잭션 안에서 COMMIT 전에 검사한다."""
    want = baseline["plan"]
    codes = [*pairs, *pairs.values()]
    rows = fetch_land(conn, codes)
    expect(len(rows), want["target_rows"] - want["deleted_rows"], "R4 target rows")
    if dict(Counter(r["beopjungri_code"] for r in rows)) != want["expected_code_counts"]:
        raise RuntimeError("R4 code counts differ")
    # 저장 hash가 공식과 같은지도 group_trades가 본다.
    left, summary = classify_ledger(rows, pairs)
    if left:
        raise RuntimeError(f"R4 same trade still in old and new codes: {len(left)}")
    if summary["cancel_pairs_held"] != want["cancel_pairs_held"]:
        raise RuntimeError("R4 held cancel pairs differ from baseline")
    unique = one(
        conn,
        "SELECT count(*) FROM pg_index i "
        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] "
        "WHERE i.indrelid = 'public.land_transactions'::regclass AND i.indisunique AND i.indisvalid "
        "AND i.indnkeyatts = 1 AND i.indpred IS NULL AND a.attname = 'transaction_hash'",
    )[0]
    if not unique:
        duplicates = one(conn, "SELECT count(*) - count(DISTINCT transaction_hash) FROM land_transactions")[0]
        expect(int(duplicates), 0, "R4 land hash duplicates")
    after = untouched_state(conn, codes)
    if after != before:
        raise RuntimeError(f"R4 untouched rows changed: {before} -> {after}")
    if after["outside"]["rest"] != baseline["outside"]["rest"]:
        raise RuntimeError("R4 rows outside the targets differ from baseline")
    # 같은 트랜잭션의 적용 전과는 전부, baseline과는 인천 밖만 견준다(인천 고아는 REG-002가 줄인다).
    orphans = link_orphans(conn)
    touched = {p.target_hash for p in plan.links}
    check_orphans(
        orphans["incheon"] + orphans["rest"], orphans_before["incheon"] + orphans_before["rest"],
        plan.summary["links"]["orphans_taken_keys"], touched,
    )
    check_orphans(
        orphans["rest"], baseline["link_orphans"]["rest"], want["links"]["orphans_taken_keys"], touched
    )
    changed, lost = one(
        conn,
        "SELECT count(*) FILTER (WHERE (to_jsonb(l) - 'transaction_hash') IS DISTINCT FROM b.kept), "
        "count(*) FILTER (WHERE l.transaction_hash IS NULL OR t.id IS NULL) FROM reg003_link_before b "
        f"LEFT JOIN {LINK_TABLE} l ON l.transaction_hash = b.target_hash "
        "LEFT JOIN land_transactions t ON t.transaction_hash = b.target_hash",
    )
    expect(int(changed) + int(lost), 0, "R4 kept links changed or lost")
    archived = {}
    if table_exists(conn, RAW_ARCHIVE):
        archived = {
            str(k): int(n)
            for k, n in rows_of(conn, f"SELECT reg003_reason, count(*) FROM {RAW_ARCHIVE} GROUP BY 1")
        }
        left = one(
            conn,
            f"SELECT count(*) FROM {RAW_ARCHIVE} a WHERE EXISTS (SELECT 1 FROM {RAW_TABLE} r WHERE r.id = a.id) "
            "OR EXISTS (SELECT 1 FROM land_transactions t WHERE t.raw_id = a.id)",
        )[0]
        expect(int(left), 0, "R4 removed raw still present")
    if archived != want["raw"]["by_reason"]:
        raise RuntimeError(f"R4 archive reasons: {want['raw']['by_reason']} -> {archived}")
    records = clean_raws(fetch_unlinked_raw(conn), lookup, set(pairs.values()))
    expect(sum(r["old_name"] for r in records), 0, "R4 unlinked old-name raw")
    if simulate_clean_dedupe(conn, rows, records) != want["after_clean_dedupe"]:
        raise RuntimeError("R4 clean+dedupe simulation differs from baseline")


def apply_all(*, manifest: Path, baseline: Path, timeout_ms: int, rehearsal: bool = False) -> None:
    data = ensure_apply_guards(manifest, baseline, rehearsal=rehearsal)
    shown = target_dbname(rehearsal=rehearsal)
    conn = connect(read_only=False, timeout_ms=timeout_ms, rehearsal=rehearsal)
    try:
        begin(conn, read_only=False)
        lookup = region_lookup(timeout_ms=timeout_ms, rehearsal=rehearsal)
        # 분류와 변경 사이에 다른 쓰기가 끼어들지 못하게 한다(읽기는 허용).
        execute(conn, "SET LOCAL lock_timeout = '30s'")
        execute(conn, f"LOCK TABLE land_transactions, {RAW_TABLE}, {LINK_TABLE} IN SHARE ROW EXCLUSIVE MODE")
        pairs = load_pairs(conn, load_history(conn))
        plan = build_plan(conn, pairs, lookup)
        check_reg002(reg002_relation(conn, plan, pairs))
        check_plan_against_baseline(plan.summary, data["plan"])
        load_plan_tables(conn, plan)
        execute(conn, LINK_BEFORE_SQL)
        before = untouched_state(conn, [*pairs, *pairs.values()])
        orphans = link_orphans(conn)
        report = apply_plan(conn, plan)
        validate_after(conn, pairs, lookup, plan, data, before, orphans)
        conn.commit()
        print(f"COMMIT {shown} {json.dumps(report, sort_keys=True)}", flush=True)
    except Exception as exc:
        if not conn.closed:
            conn.rollback()
        print(f"ROLLBACK {shown} reason={type(exc).__name__}: {exc}", flush=True)
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------- 보관 표 내보내기·DROP
def pg_tool(name: str, *args: str) -> str:
    tool = Path(os.environ.get("CH2_REG003_PG_BIN", DEFAULT_PG_BIN)) / f"{name}.exe"
    done = subprocess.run([str(tool), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise RuntimeError(f"{name} exit={done.returncode}: {done.stderr.strip()[:500]}")
    return done.stdout


def archive_sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".json")


def archive_content(conn) -> dict[str, Any]:
    if not table_exists(conn, RAW_ARCHIVE):
        raise RuntimeError(f"보관 표가 없음: {RAW_ARCHIVE}")
    return checksum(conn, RAW_ARCHIVE, "t::text")


def check_archive_dump(path: Path) -> None:
    """덤프 목록에 보관 표의 정의와 데이터가 있고 다른 표의 데이터는 없는지."""
    data = [line for line in pg_tool("pg_restore", "--list", str(path)).splitlines() if " TABLE DATA " in line]
    if len(data) != 1 or f" {RAW_ARCHIVE} " not in data[0]:
        raise RuntimeError(f"덤프에 보관 표 데이터가 없거나 다른 표가 섞임: {data}")


def export_archive(path: Path, *, timeout_ms: int, rehearsal: bool) -> dict[str, Any]:
    """보관 표를 파일로 뜬다. DB는 읽기만 한다. 있는 파일은 덮어쓰지 않는다."""
    sidecar = archive_sidecar(path)
    for target in (path, sidecar):
        if target.exists():
            raise RuntimeError(f"이미 있는 파일은 덮어쓰지 않음: {target}")
    # 보관 표는 적용 계정이 만든 표라 읽기 계정에 권한이 없을 수 있다. 적용 계정으로 READ ONLY 접속한다.
    conn = connect(read_only=False, timeout_ms=timeout_ms, rehearsal=rehearsal)
    try:
        begin(conn, read_only=True)
        content = archive_content(conn)
        info = conn.info
        host, port, user, dbname = info.host, info.port, info.user, info.dbname
        path.parent.mkdir(parents=True, exist_ok=True)
        pg_tool(
            "pg_dump", "-h", host, "-p", str(port), "-U", user, "-d", dbname, "--no-password",
            "-Fc", "--no-owner", "--no-acl", "-t", f"public.{RAW_ARCHIVE}", "-f", str(path),
        )
        if archive_content(conn) != content:
            raise RuntimeError("내보내는 동안 보관 표가 바뀜")
    finally:
        conn.rollback()
        conn.close()
    check_archive_dump(path)
    record = {
        "kind": ARCHIVE_KIND, "database": dbname, "table": RAW_ARCHIVE, "file": path.name,
        "bytes": path.stat().st_size, "sha256": file_sha256(path), **content,
    }
    with sidecar.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    return record


def ensure_drop_guards(path: Path, *, rehearsal: bool) -> dict[str, Any]:
    sidecar = archive_sidecar(path)
    missing = [str(p) for p in (path, sidecar) if not p.is_file()]
    if missing:
        raise RuntimeError(f"--drop-archive requires the exported file and its record: {missing}")
    record = json.loads(sidecar.read_text(encoding="utf-8"))
    if record.get("kind") != ARCHIVE_KIND or record.get("table") != RAW_ARCHIVE:
        raise RuntimeError("archive record was not written by --export-archive")
    if record.get("database") != target_dbname(rehearsal=rehearsal):
        raise RuntimeError(f"archive was exported from another database: {record.get('database')}")
    if path.stat().st_size != record["bytes"] or file_sha256(path) != record["sha256"]:
        raise RuntimeError("archive file SHA mismatch")
    check_archive_dump(path)
    return record


def drop_archive(path: Path, *, timeout_ms: int, rehearsal: bool) -> None:
    record = ensure_drop_guards(path, rehearsal=rehearsal)
    conn = connect(read_only=False, timeout_ms=timeout_ms, rehearsal=rehearsal)
    try:
        begin(conn, read_only=False)
        if not table_exists(conn, RAW_ARCHIVE):
            raise RuntimeError(f"보관 표가 없음: {RAW_ARCHIVE}")
        execute(conn, "SET LOCAL lock_timeout = '30s'")
        execute(conn, f"LOCK TABLE {RAW_ARCHIVE} IN ACCESS EXCLUSIVE MODE")
        content = archive_content(conn)
        if content != {k: record[k] for k in content}:
            raise RuntimeError("보관 표 내용이 내보낸 파일과 다름")
        execute(conn, f"DROP TABLE {RAW_ARCHIVE}")  # CASCADE 없음: 딸린 것이 있으면 실패한다
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dry-run", action="store_true", help="read-only preview (default)")
    parser.add_argument("--baseline", type=Path, help="write the read-only R4 baseline; with --apply, read it")
    parser.add_argument("--apply", action="store_true", help="apply guarded DB changes")
    parser.add_argument("--export-archive", type=Path, help="pg_dump the raw archive table to this file")
    parser.add_argument("--drop-archive", type=Path, help="drop the archive table if this export still matches")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_BACKUP_MANIFEST)
    parser.add_argument("--verify-sha", action="store_true", help="required with --apply")
    parser.add_argument("--rehearsal", action="store_true", help=f"use local {REHEARSAL_DB} only")
    parser.add_argument("--timeout-ms", type=int, default=0)
    args = parser.parse_args(argv)
    if args.dry_run and (args.apply or args.baseline):
        parser.error("--dry-run cannot be combined with --apply or --baseline")
    if args.apply and not args.verify_sha:
        parser.error("--apply requires --verify-sha")
    archive_modes = [p for p in (args.export_archive, args.drop_archive) if p]
    if archive_modes:
        if len(archive_modes) > 1 or args.apply or args.baseline or args.dry_run:
            parser.error("--export-archive / --drop-archive must be used alone")
        if args.export_archive:
            record = export_archive(args.export_archive, timeout_ms=args.timeout_ms, rehearsal=args.rehearsal)
            print("EXPORTED " + json.dumps(record, ensure_ascii=False))
        else:
            drop_archive(args.drop_archive, timeout_ms=args.timeout_ms, rehearsal=args.rehearsal)
            print(f"DROPPED {RAW_ARCHIVE}")
        return 0
    if args.apply:
        apply_all(
            manifest=args.manifest,
            baseline=args.baseline or DEFAULT_BASELINE,
            timeout_ms=args.timeout_ms,
            rehearsal=args.rehearsal,
        )
        return 0
    if args.baseline and args.baseline.exists():
        parser.error(f"baseline already exists, refusing to overwrite: {args.baseline}")
    snapshot = collect_snapshot(
        timeout_ms=args.timeout_ms, checksums=bool(args.baseline), rehearsal=args.rehearsal
    )
    if args.baseline:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        with args.baseline.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    print_report(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

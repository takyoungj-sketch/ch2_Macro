#!/usr/bin/env python3
"""REG-004: 지역 코드(beopjungri_code)가 빈 거래에 코드를 다시 붙인다(매달 재실행 가능).

코드 찾기는 각 원장의 적재기와 같은 함수를 쓴다(토지 clean.py, 그 밖 region_mapping).
법정동·리를 못 찾으면 이름이 하나로 정해지는 시군구(·읍면동) 코드까지만 채운다.
붙였을 때 같은 거래가 이미 있으면 붙이지 않고 보관 표에 복사한 뒤 지운다.
「같은 거래」: 토지는 새 코드의 hash가 있는 행. 그 밖의 원장은 붙일 법정동이 달라도 같은 시도·시군구 이름(place_of) 안에
거래 칸(Ledger.dup_fields)이 모두 같은 코드 행(REG-004가 붙인 행 제외)이 있는 것.
토지는 여기에 더해, 거래 칸이 모두 같은 코드 행의 법정동이 region_code_history에서 붙일 법정동의
옛 코드이면 「이미 있음」이다.
임대는 두 행 모두 계약기간이 있고 서로 다르면 같은 거래로 보지 않는다(Ledger.veto). 그 밖에 거래 칸만 같은 행은 요약(broad_only)과 CSV(twin)에만 적고 붙인다.

모드
  (기본) --dry-run    READ ONLY + ROLLBACK. 요약과 행별 CSV만 만든다.
  --apply             --expect N(바꾸거나 지우는 원장 행 수)과 --manifest <MANIFEST>가 있어야 시작.
                      DB별 한 트랜잭션, 재검사가 실패하면 그 DB는 ROLLBACK.
  --keep-duplicates   「이미 있음」 행을 지우지 않고 그대로 둔다.
  --export-archive <폴더>  보관 표를 pg_dump(-Fc)로 뜨고 옆에 .json(sha256·행 수)을 적는다.
  --drop-archive <폴더>    그 파일·sha256·행 수가 맞을 때만 보관 표를 DROP한다.

접속은 비밀번호 없이 pgpass. 로컬 DB만 받는다. .env는 쓰지 않는다.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterable, Iterator, Mapping, Sequence

import pandas as pd
import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import clean  # noqa: E402  (토지 적재기와 같은 함수)
from region_mapping import attach_beopjungri_codes, build_sigungu_name_row, normalize_addr_fields  # noqa: E402
from transaction_hash import hash_from_series  # noqa: E402

MARKER = "reg004"
LINK_TABLE = "land_transaction_trait_link"
RAW_TABLE = "land_transactions_raw"
ARCHIVE_SUFFIX = "_reg004_removed"
ARCHIVE_KIND = "reg004_archive_v1"
DEFAULT_PG_BIN = r"C:\Program Files\PostgreSQL\18\bin"
CODE_WIDTHS = {"sido_code": 2, "sigungu_code": 5, "eupmyeondong_code": 8, "beopjungri_code": 10}
ADDR = ("addr1", "addr2", "addr3", "addr4", "addr5")


@dataclass(frozen=True)
class Ledger:
    name: str
    db: str
    table: str
    region_db: str  # 적재기가 코드를 찾는 region_codes가 있는 DB
    dup_fields: tuple[str, ...] = ()  # 토지는 transaction_hash를 다시 계산하므로 비움
    money: str = "price"  # 코드 있는 행을 좁혀 읽는 금액 칸
    veto: str = ""  # 두 행 모두 값이 있고 서로 다르면 다른 거래로 보는 칸


# 토지의 거래 칸(hash 재료에서 지역만 뺀 것). 옛 코드 짝을 찾고 나머지 차이를 센다.
LAND_FIELDS = ("contract_year", "contract_month", "contract_date", "lot_display", "area_sqm",
               "total_price_10k", "is_cancelled")


LEDGERS = (
    Ledger("land", "land_stats", "land_transactions", "land_stats"),
    Ledger("built", "built_stats", "built_transactions", "built_stats",
           ("asset_type", "contract_date", "lot_number", "price", "gross_area", "land_area",
            "building_use", "floor", "road_name")),
    Ledger("collective", "collective_stats", "collective_transactions", "collective_stats",
           ("asset_type", "contract_date", "lot_number", "price", "exclusive_area", "floor", "dong",
            "building_name")),
    Ledger("commercial", "collective_stats", "collective_commercial_transactions", "collective_stats",
           ("asset_type", "contract_date", "lot_number", "price", "gross_area", "land_area", "floor",
            "road_name", "building_use")),
    # 임대 적재기는 land_stats의 region_codes를 쓴다(rent/import_molit.py).
    Ledger("rent", "rent_stats", "rent_transactions", "land_stats",
           ("asset_type", "molit_lease_kind", "contract_date", "lot_number", "lot_bun", "lot_ji",
            "building_name", "exclusive_area", "contract_area", "floor", "deposit_manwon",
            "monthly_rent_manwon"), "deposit_manwon", veto="lease_term_raw"),
)
DB_CHOICES = {"land": ("land",), "built": ("built",), "collective": ("collective", "commercial"),
              "rent": ("rent",), "all": tuple(x.name for x in LEDGERS)}
DB_NAMES = ("land_stats", "built_stats", "collective_stats", "rent_stats")


def text_of(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    s = str(value).strip()
    return "" if s.lower() in ("nan", "none", "<na>") else s


# ---------------------------------------------------------------- 접속
FETCH_SIZE = 10000


def connect(dbname: str, *, read_only: bool) -> psycopg2.extensions.connection:
    if os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE"):
        raise RuntimeError("refusing PGHOSTADDR/PGSERVICE environment overrides")
    host = os.environ.get("CH2_REG004_DB_HOST", "localhost")
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(f"refusing non-local database host: {host}")
    user = os.environ.get("CH2_REG004_READ_USER", "ch2_ro") if read_only else \
        os.environ.get("CH2_REG004_APPLY_USER", "postgres")
    conn = psycopg2.connect(
        host=host, port=int(os.environ.get("CH2_REG004_DB_PORT", "5432")), dbname=dbname, user=user,
        connect_timeout=10, application_name="reg004_ro" if read_only else "reg004_apply",
        options=f"-c default_transaction_read_only={'on' if read_only else 'off'} "
                "-c statement_timeout=900000 -c work_mem=64MB -c client_encoding=UTF8 "
                "-c max_parallel_workers_per_gather=0 -c cursor_tuple_fraction=1",
    )
    conn.set_session(readonly=read_only, autocommit=False)
    return conn


def query(conn, statement, params=None) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(statement, params)
        names = [c.name for c in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]


def stream(conn, statement, params=None) -> Iterator[dict[str, Any]]:
    """많은 행을 받는 SELECT. 서버 커서로 FETCH_SIZE행씩 가져온다."""
    with conn.cursor(name="reg004_stream") as cur:
        cur.itersize = FETCH_SIZE
        cur.execute(statement, params)
        names = None
        for row in cur:
            names = names or [c.name for c in cur.description]
            yield dict(zip(names, row))


def execute(conn, statement, params=None) -> int:
    with conn.cursor() as cur:
        cur.execute(statement, params)
        return cur.rowcount


def expect(actual: int, expected: int, what: str) -> int:
    if actual != expected:
        raise RuntimeError(f"{what}: expected={expected} actual={actual}")
    return actual


# ---------------------------------------------------------------- 코드 찾기
@dataclass
class Region:
    lookup: dict
    rows: list[dict[str, Any]]  # is_active 행
    engine: Any = None

    @classmethod
    def load(cls, dbname: str) -> "Region":
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        engine = create_engine("postgresql+psycopg2://",
                               creator=lambda: connect(dbname, read_only=True), poolclass=NullPool)
        conn = connect(dbname, read_only=True)
        try:
            rows = query(conn, "SELECT sido_code, sido_name, sigungu_code, sigungu_name, eupmyeondong_code, "
                               "eupmyeondong_name, beopjungri_code, beopjungri_name FROM region_codes "
                               "WHERE is_active")
        finally:
            conn.rollback()
            conn.close()
        return cls(clean.build_region_lookup(engine), rows, engine)


def upper_index(rows: Iterable[Mapping[str, Any]]) -> tuple[dict, dict]:
    """(시도, 시군구) → {(sido, sigungu)} 와 (시도, 시군구, 읍면동) → {(sido, sigungu, eup)}."""
    sgg: dict[tuple, set] = {}
    eup: dict[tuple, set] = {}
    for r in rows:
        sido, sg = text_of(r["sido_name"]), text_of(r["sigungu_name"])
        codes = (text_of(r["sido_code"])[:2], text_of(r["sigungu_code"])[:5])
        sgg.setdefault((sido, sg), set()).add(codes)
        name = clean._normalize_admin_label(r["eupmyeondong_name"])
        code = text_of(r.get("eupmyeondong_code"))
        if code:
            eup.setdefault((sido, sg, name), set()).add((*codes, code[:8]))
    return sgg, eup


def upper_codes(address: str, index: tuple[dict, dict]) -> dict[str, str]:
    """법정동·리를 못 찾은 주소의 시군구(·읍면동) 코드. 하나로 정해질 때만."""
    sgg, eup = index
    sido, sigungu, eupname, _ = clean._parse_address_structured(address)
    eupname = clean._normalize_admin_label(eupname)
    if not sido or not sigungu:
        return {}
    for s in clean._sido_lookup_variants(sido):
        for g in clean._sigungu_lookup_variants(s, sigungu):
            found = sgg.get((s, g))
            if not found:
                continue
            if len(found) != 1:
                return {}
            sido_code, sigungu_code = next(iter(found))
            out = {"sido_code": sido_code, "sigungu_code": sigungu_code}
            for name in clean._eup_myeon_name_variants(eupname):
                hit = eup.get((s, g, name))
                if hit and len(hit) == 1:
                    out["eupmyeondong_code"] = next(iter(hit))[2]
                    break
            return out
    return {}


def level_of(codes: Mapping[str, str]) -> str:
    for key, label in (("beopjungri_code", "beopjungri"), ("eupmyeondong_code", "eupmyeondong"),
                       ("sigungu_code", "sigungu")):
        if codes.get(key):
            return label
    return "none"


def resolve_land(rows: Sequence[Mapping[str, Any]], region: Region) -> list[tuple[str, dict[str, str]]]:
    """raw를 clean.py main()과 같은 함수로 정제해 (주소, 코드)를 돌려준다."""
    out: list[tuple[str, dict[str, str]]] = [("", {}) for _ in rows]
    index = upper_index(region.rows)
    have = [i for i, r in enumerate(rows) if r.get("_raw")]
    if not have:
        return out
    frame = clean.clean_dataframe(pd.DataFrame(
        {"_raw_id": rows[i]["raw_id"], "_source_year": None, "_source_month": None, **rows[i]["_raw"]}
        for i in have))
    codes = clean.map_beopjungri_codes(frame, region.lookup)["beopjungri_code"].tolist()
    addresses = frame["sigungu_name"].tolist() if "sigungu_name" in frame.columns else [""] * len(have)
    by_code = {text_of(r["beopjungri_code"]): r for r in region.rows}
    for i, address, code in zip(have, addresses, codes):
        address, code = text_of(address), text_of(code)
        if code:
            found = {"beopjungri_code": code, "sido_code": code[:2], "sigungu_code": code[:5]}
            if code in by_code:
                found["eupmyeondong_code"] = text_of(by_code[code].get("eupmyeondong_code"))
        else:
            found = upper_codes(address, index)
            found.pop("eupmyeondong_code", None)  # 토지 원장에는 읍면동 코드 칸이 없다
        out[i] = (address, found)
    return out


def resolve_addr(rows: Sequence[Mapping[str, Any]], region: Region) -> list[tuple[str, dict[str, str]]]:
    if not rows:
        return []
    frame = pd.DataFrame([{c: r.get(c) for c in ADDR} for r in rows])
    mapped = attach_beopjungri_codes(frame, region.engine, region_maps=region.lookup)
    index = upper_index(region.rows)
    addresses = normalize_addr_fields(frame).apply(build_sigungu_name_row, axis=1).tolist()
    out = []
    for address, rec in zip(addresses, mapped.to_dict("records")):
        if text_of(rec.get("beopjungri_code")):
            found = {k: text_of(rec.get(k))[:w] for k, w in CODE_WIDTHS.items() if text_of(rec.get(k))}
        else:
            found = upper_codes(address, index)
        out.append((address, found))
    return out


def reason_of(address: str, codes: Mapping[str, str], region: Region) -> str:
    """법정동·리까지 못 채운 까닭."""
    if codes.get("beopjungri_code"):
        return ""
    if not address:
        return "no_address"
    if any(f" {mark}" in address for mark in ("(", "（")):
        return "paren_space"
    _, _, _, leaf = clean._parse_address_structured(address)
    if not leaf.endswith(("리", "동", "가")):
        return "no_ri_in_source"
    names = {clean._normalize_admin_label(r["beopjungri_name"]) for r in region.rows
             if text_of(r["sigungu_code"])[:5] == codes.get("sigungu_code")}
    return "other" if leaf in names else "ri_not_in_region_codes"


# ---------------------------------------------------------------- 계획
@dataclass
class Item:
    id: int
    action: str  # attach | delete_duplicate | keep_duplicate | unresolved
    codes: dict[str, str]
    level: str
    reason: str
    address: str
    old_hash: str = ""
    new_hash: str = ""
    raw_id: int | None = None
    is_valid: bool | None = None
    twin: str = ""  # 같은 거래 칸을 가진 코드 행 "id:법정동"


@dataclass
class Plan:
    ledger: Ledger
    empty_before: int
    items: list[Item] = field(default_factory=list)
    links: list[tuple[str, str, str]] = field(default_factory=list)  # (old, new, action)

    def of(self, *actions: str) -> list[Item]:
        return [x for x in self.items if x.action in actions]

    @property
    def changes(self) -> int:
        return len(self.of("attach", "delete_duplicate"))

    @property
    def empty_after(self) -> int:
        """적용 뒤 beopjungri_code가 빈 채 남는 행."""
        return self.empty_before - sum(
            x.action == "delete_duplicate" or (x.action == "attach" and bool(x.codes.get("beopjungri_code")))
            for x in self.items)


def already_applied(row: Mapping[str, Any], codes: Mapping[str, str]) -> bool:
    """시군구(·읍면동)까지만 채운 행은 다음 실행에도 빈 행이다. 바꿀 칸이 없으면 다시 건드리지 않는다."""
    return all(text_of(row.get(k)) == v for k, v in codes.items() if k in row)


def valid_after(row: Mapping[str, Any]) -> bool:
    """clean.clean_dataframe의 is_valid 조건(코드가 비면 적재기가 False로 둔 것을 되살린다)."""
    area, price = row.get("area_sqm"), row.get("total_price_10k")
    return bool(area is not None and price is not None and area > 0 and price > 0
                and not row.get("is_cancelled") and row.get("contract_year") and row.get("contract_month"))


def plan_land(rows: Sequence[dict], resolved: Sequence[tuple[str, dict]], region: Region,
              existing_hashes: set[str], *, keep_duplicates: bool) -> list[Item]:
    items: list[Item] = []
    taken: set[str] = set()
    for row, (address, codes) in zip(rows, resolved):
        old = text_of(row["transaction_hash"])
        item = Item(int(row["id"]), "unresolved", codes, level_of(codes), reason_of(address, codes, region),
                    address, old, old, row.get("raw_id"))
        items.append(item)
        if not codes or (not codes.get("beopjungri_code") and already_applied(row, codes)):
            continue
        item.action = "attach"
        if not codes.get("beopjungri_code"):
            # 적재기는 법정동 코드가 없으면 주소 문자열로 hash를 만들고 is_valid=False로 둔다.
            # 시군구 코드만 채울 때는 둘 다 그대로 둔다(다음 월간 적재와 hash가 맞아야 한다).
            continue
        item.is_valid = valid_after(row)
        item.new_hash = hash_from_series({**row, "beopjungri_code": codes["beopjungri_code"]})
        if item.new_hash != old and (item.new_hash in existing_hashes or item.new_hash in taken):
            item.action = "keep_duplicate" if keep_duplicates else "delete_duplicate"
        else:
            taken.add(item.new_hash)
    return items


def dup_key(row: Mapping[str, Any], fields: Sequence[str], area: str) -> tuple:
    return (area, *(text_of(row.get(f)) for f in fields))


def place_of(row: Mapping[str, Any]) -> str:
    """비토지 짝의 경계: 시도·시군구 이름. 구가 있는 시는 구까지. 시도나 시군구가 비면 ""(짝 없음)."""
    parts = [clean._normalize_admin_label(text_of(row.get(c))).replace(" ", "") for c in ADDR[:3]]
    if not (parts[0] and parts[1]):
        return ""
    return " ".join(parts if parts[2].endswith("구") else parts[:2])


def sido_of(codes: Mapping[str, str]) -> str:
    return (codes.get("sido_code") or codes.get("beopjungri_code") or "")[:2]


def twin_index(coded: Iterable[Mapping[str, Any]], fields: Sequence[str],
               *, by_name: bool = False) -> dict[tuple, list[str]]:
    """(지역, 거래 칸). 지역은 by_name이면 시도·시군구 이름(비토지), 아니면 시도 코드(토지) → 코드 행 "id:법정동" 목록. REG-004가 붙인 행은 뺀다.

    빼지 않으면 같은 실행에서 붙인 행이 2회차에 남은 빈 행의 짝이 되어 재검사가 실패한다.
    """
    out: dict[tuple, list[str]] = {}
    for r in coded:
        code = text_of(r["beopjungri_code"])
        area = place_of(r) if by_name else code[:2]
        if code and area and MARKER not in text_of(r.get("mapping_notes")):
            out.setdefault(dup_key(r, fields, area), []).append(f"{r['id']}:{code}")
    return out


def plan_other(rows: Sequence[dict], resolved: Sequence[tuple[str, dict]], region: Region,
               twins: Mapping[tuple, Sequence[str]], fields: Sequence[str], *, keep_duplicates: bool,
               veto: str = "", vetoes: Mapping[str, str] | None = None) -> list[Item]:
    """코드 행 한 줄에 빈 행 한 줄만 짝짓는다. 붙일 법정동이 같은 짝을 먼저 쓴다."""
    items = [Item(int(row["id"]), "unresolved", codes, level_of(codes), reason_of(address, codes, region), address)
             for row, (address, codes) in zip(rows, resolved)]
    left = {k: list(v) for k, v in twins.items()}
    for same_code_only in (True, False):
        for row, item in zip(rows, items):
            if item.twin or not item.codes:
                continue
            found = left.get(dup_key(row, fields, place_of(row)), [])
            code = item.codes.get("beopjungri_code")
            for i, twin in enumerate(found):
                twin_id, twin_code = twin.split(":")
                mine, theirs = text_of(row.get(veto)), (vetoes or {}).get(twin_id, "")
                if mine and theirs and mine != theirs:
                    continue
                if not same_code_only or (code and twin_code == code):
                    item.twin = found.pop(i)
                    break
    for row, item in zip(rows, items):
        if item.twin:
            item.action = "keep_duplicate" if keep_duplicates else "delete_duplicate"
        elif item.codes and (item.codes.get("beopjungri_code") or not already_applied(row, item.codes)):
            item.action = "attach"
    return items


def mark_land_broad(rows: Sequence[dict], items: Sequence[Item], twins: Mapping[tuple, Sequence[str]],
                    history: set[tuple[str, str]], hashes: Mapping[str, str], *, keep_duplicates: bool) -> None:
    """hash로는 안 걸리고 거래 칸으로 걸리는 토지 행. 짝이 옛 코드(history)면 「이미 있음」, 아니면 적기만 한다.

    history: (옛 법정동, 새 법정동). hashes: 코드 행 id → hash(link를 남는 행으로 옮기는 데 쓴다).
    """
    left = {k: list(v) for k, v in twins.items()}
    pairs = list(zip(rows, items))
    # hash로 이미 짝지어진 행이 쓴 코드 행은 다시 쓰지 않는다.
    for row, item in pairs:
        if item.action in ("delete_duplicate", "keep_duplicate"):
            found = left.get(dup_key(row, LAND_FIELDS, sido_of(item.codes)))
            if found:
                found.pop(0)
    # 옛 코드 짝을 먼저 모두 배정한 뒤 남은 코드 행을 나머지에 적는다.
    for old_code_only in (True, False):
        for row, item in pairs:
            if item.action != "attach" or item.twin:
                continue
            found = left.get(dup_key(row, LAND_FIELDS, sido_of(item.codes)), [])
            for i, twin in enumerate(found):
                twin_id, code = twin.split(":")
                linked = (code, item.codes.get("beopjungri_code")) in history
                if linked or not old_code_only:
                    item.twin = found.pop(i)
                    if linked:
                        item.action = "keep_duplicate" if keep_duplicates else "delete_duplicate"
                        previous, item.new_hash = item.new_hash, hashes[twin_id]
                        # 이 행의 새 hash에 기대어 지우기로 한 행도 남는 행으로 돌린다.
                        for other in items:
                            if other is not item and other.new_hash == previous \
                                    and other.action in ("delete_duplicate", "keep_duplicate"):
                                other.new_hash = item.new_hash
                    break


def classify_links(items: Iterable[Item], priced: Mapping[str, bool]) -> list[tuple[str, str, str]]:
    """토지 link는 hash만 옮긴다. 거래(new_hash)마다 하나. 겹치면 공시가격이 있는 쪽을 남긴다(REG-002)."""
    out: list[tuple[str, str, str]] = []
    claimed: dict[str, bool] = {}
    for item in items:
        if item.action not in ("attach", "delete_duplicate") or item.old_hash == item.new_hash:
            continue
        old, new = item.old_hash, item.new_hash
        if old not in priced:
            continue
        if new not in priced and new not in claimed:
            out.append((old, new, "move"))
        elif priced[old] and not claimed.get(new, priced.get(new, False)):
            out.append((new, new, "delete"))
            out.append((old, new, "move"))
        else:
            out.append((old, new, "delete"))
            continue
        claimed[new] = priced[old]
    return out


# ---------------------------------------------------------------- DB 읽기
def fetch_empty(conn, ledger: Ledger) -> list[dict]:
    rows = list(stream(conn, f"SELECT * FROM {ledger.table} WHERE beopjungri_code IS NULL OR beopjungri_code = '' "
                             "ORDER BY id"))
    if ledger.name == "land":
        ids = [r["raw_id"] for r in rows if r["raw_id"] is not None]
        raw = {r["id"]: r["raw_data"]
               for r in stream(conn, f"SELECT id, raw_data FROM {RAW_TABLE} WHERE id = ANY(%s)", (ids,))}
        for r in rows:
            r["_raw"] = raw.get(r["raw_id"])
    return rows


def fetch_twins(conn, ledger: Ledger, rows: Sequence[dict], resolved: Sequence[tuple[str, dict]],
                fields: Sequence[str], money: str, *, column: str = "",
                values_by_id: dict[str, str] | None = None) -> dict[tuple, list[str]]:
    """column을 주면 코드 행 id → 그 칸 값을 values_by_id에 채운다."""
    # 빈 행에 실제로 있는 (계약일, 금액, 시도) 조합만 DB 안에서 맞춰 받는다.
    keys = sorted({(r["contract_date"], r[money], sido_of(c)) for r, (_, c) in zip(rows, resolved)
                   if c and r.get("contract_date") is not None and r.get(money) is not None})
    if not keys:
        return {}
    # fields가 원장의 거래 칸(비토지)이면 시도·시군구 이름으로 짝을 짓는다.
    by_name = bool(ledger.dup_fields)
    extra = "".join(f", {c}" for c in ((*ADDR[:3], column) if by_name else (column,)) if c)
    found = stream(
        conn, f"SELECT id, beopjungri_code, mapping_notes, {', '.join(fields)}{extra} FROM {ledger.table} "
              f"WHERE (contract_date, {money}, left(beopjungri_code, 2)) IN "
              "(SELECT * FROM unnest(%s::date[], %s::numeric[], %s::text[])) "
              "ORDER BY id", tuple(list(c) for c in zip(*keys)))

    def collect():
        for r in found:
            if column:
                values_by_id[str(r["id"])] = text_of(r[column])
            yield r

    return twin_index(collect(), fields, by_name=by_name)


def build_plan(conn, ledger: Ledger, region: Region, *, keep_duplicates: bool) -> Plan:
    rows = fetch_empty(conn, ledger)
    plan = Plan(ledger, len(rows))
    if ledger.name == "land":
        resolved = resolve_land(rows, region)
        wanted = sorted({hash_from_series({**r, "beopjungri_code": c["beopjungri_code"]})
                         for r, (_, c) in zip(rows, resolved) if c.get("beopjungri_code")})
        existing = {text_of(r["h"]) for r in query(
            conn, "SELECT transaction_hash AS h FROM land_transactions "
                  "WHERE transaction_hash = ANY(%s::char(64)[])", (wanted,))}
        plan.items = plan_land(rows, resolved, region, existing, keep_duplicates=keep_duplicates)
        twin_hashes: dict[str, str] = {}
        twins = fetch_twins(conn, ledger, rows, resolved, LAND_FIELDS, "total_price_10k",
                            column="transaction_hash", values_by_id=twin_hashes)
        history = {(text_of(r["f"]), text_of(r["t"])) for r in query(
            conn, "SELECT btrim(from_code::text) AS f, btrim(to_code::text) AS t FROM region_code_history")}
        mark_land_broad(rows, plan.items, twins, history, twin_hashes, keep_duplicates=keep_duplicates)
        hashes = sorted({h for x in plan.items for h in (x.old_hash, x.new_hash)})
        priced = {text_of(r["h"]): r["p"] for r in query(
            conn, f"SELECT transaction_hash AS h, official_price_won IS NOT NULL AS p FROM {LINK_TABLE} "
                  "WHERE transaction_hash = ANY(%s::char(64)[])", (hashes,))}
        plan.links = classify_links(plan.items, priced)
        return plan
    resolved = resolve_addr(rows, region)
    vetoes: dict[str, str] = {}
    twins = fetch_twins(conn, ledger, rows, resolved, ledger.dup_fields, ledger.money,
                        column=ledger.veto, values_by_id=vetoes)
    plan.items = plan_other(rows, resolved, region, twins, ledger.dup_fields, keep_duplicates=keep_duplicates,
                            veto=ledger.veto, vetoes=vetoes)
    return plan


def summarize(plan: Plan) -> dict[str, Any]:
    actions = Counter(x.action for x in plan.items)
    attach = plan.of("attach")
    out = {
        "ledger": plan.ledger.name, "empty_before": plan.empty_before,
        "attach": actions["attach"], "duplicate": actions["delete_duplicate"] + actions["keep_duplicate"],
        "unresolved": actions["unresolved"], "changes": plan.changes, "empty_after": plan.empty_after,
        "attach_level": dict(sorted(Counter(x.level for x in attach).items())),
        "not_beopjungri_reason": dict(sorted(Counter(x.reason for x in plan.items if x.reason).items())),
        # 옛 화성 주소(구 없는 '화성시 …')
        "hwaseong_old_level": dict(sorted(Counter(
            x.level for x in attach if " 화성시 " in f" {x.address} " and "구 " not in x.address).items())),
    }
    others = [x for x in plan.of("delete_duplicate", "keep_duplicate") if x.twin
              and x.twin.split(":")[1] != x.codes.get("beopjungri_code")]
    out["duplicate_other_code"] = dict(sorted(Counter(" ".join(x.address.split()[:3]) for x in others).items()))
    if plan.ledger.name == "land":
        out["broad_only"] = dict(sorted(Counter(
            " ".join(x.address.split()[:3]) for x in attach if x.twin).items()))
        out["attach_becomes_valid"] = sum(bool(x.is_valid) for x in attach)
        out["links"] = dict(sorted(Counter(a for *_, a in plan.links).items()))
    return out


def write_csv(plan: Plan, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"reg004_{plan.ledger.name}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["id", "action", "level", "reason", *CODE_WIDTHS, "twin", "address"])
        for x in plan.items:
            writer.writerow([x.id, x.action, x.level, x.reason, *(x.codes.get(k, "") for k in CODE_WIDTHS), x.twin, x.address])
    return path


# ---------------------------------------------------------------- 적용
def columns_of(conn, table: str) -> list[str]:
    return [r["c"] for r in query(
        conn, "SELECT column_name AS c FROM information_schema.columns "
              "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position", (table,))]


def archive(conn, table: str, ids: list[int]) -> int:
    """지울 행을 보관 표에 복사한다. 보관 표가 남아 있으면 멈춘다(먼저 export·drop)."""
    if not ids:
        return 0
    name = table + ARCHIVE_SUFFIX
    if query(conn, "SELECT to_regclass(%s) IS NOT NULL AS x", (f"public.{name}",))[0]["x"]:
        raise RuntimeError(f"보관 표가 이미 있음: {name}")
    execute(conn, sql.SQL("CREATE TABLE {} (LIKE {})").format(sql.Identifier(name), sql.Identifier(table)))
    return expect(execute(conn, sql.SQL("INSERT INTO {} SELECT * FROM {} WHERE id = ANY(%s)").format(
        sql.Identifier(name), sql.Identifier(table)), (ids,)), len(ids), f"{name} 복사")


def apply_plan(conn, plan: Plan) -> None:
    ledger = plan.ledger
    columns = set(columns_of(conn, ledger.table))
    deleted = plan.of("delete_duplicate")
    ids = [x.id for x in deleted]
    archive(conn, ledger.table, ids)
    if ledger.name == "land":
        raw_ids = [x.raw_id for x in deleted if x.raw_id is not None]
        archive(conn, RAW_TABLE, raw_ids)
        for old, _new, action in plan.links:
            if action == "delete":
                expect(execute(conn, f"DELETE FROM {LINK_TABLE} WHERE transaction_hash = %s", (old,)), 1, "link 삭제")
    if ids:
        expect(execute(conn, f"DELETE FROM {ledger.table} WHERE id = ANY(%s)", (ids,)), len(ids), "원장 삭제")
    if ledger.name == "land":
        if raw_ids:
            expect(execute(conn, f"DELETE FROM {RAW_TABLE} WHERE id = ANY(%s)", (raw_ids,)), len(raw_ids), "raw 삭제")
        for old, new, action in plan.links:
            if action == "move":
                expect(execute(conn, f"UPDATE {LINK_TABLE} SET transaction_hash = %s WHERE transaction_hash = %s",
                               (new, old)), 1, "link 이동")
    attach = plan.of("attach")
    if not attach:
        return
    targets = [c for c in CODE_WIDTHS if c in columns]
    extra = [c for c in ("transaction_hash", "is_valid") if ledger.name == "land"]
    execute(conn, "CREATE TEMP TABLE reg004_plan (id bigint PRIMARY KEY, "
                  + ", ".join(f"{c} text" for c in CODE_WIDTHS) + ", transaction_hash text, is_valid boolean) "
                  "ON COMMIT DROP")
    with conn.cursor() as cur:
        execute_values(cur, "INSERT INTO reg004_plan VALUES %s", [
            (x.id, *(x.codes.get(c) or None for c in CODE_WIDTHS), x.new_hash or None, x.is_valid)
            for x in attach], page_size=5000)
    sets = [f"{c} = coalesce(p.{c}, t.{c})" for c in targets] + [f"{c} = coalesce(p.{c}, t.{c})" for c in extra]
    if "needs_review" in columns:
        sets.append("needs_review = (p.beopjungri_code IS NULL)")
    if "mapping_notes" in columns:
        sets.append(f"mapping_notes = CASE WHEN position('{MARKER}' in coalesce(t.mapping_notes, '')) > 0 "
                    f"THEN t.mapping_notes ELSE left(concat_ws('; ', nullif(t.mapping_notes, ''), '{MARKER}'), 240) END")
    expect(execute(conn, f"UPDATE {ledger.table} t SET {', '.join(sets)} FROM reg004_plan p WHERE t.id = p.id"),
           len(attach), "코드 붙이기")
    if ledger.name == "commercial":
        # collective_commercial/backfill_region_codes.py와 같이 cluster에도 붙인다(빈 cluster만).
        fill_clusters(conn, ledger.table)


def pick_cluster_codes(rows: Iterable[Mapping[str, Any]]) -> list[tuple]:
    """cluster마다 거래가 가장 많은 법정동, 같으면 작은 코드. (cluster_key, *CODE_WIDTHS) 목록."""
    count: Counter = Counter()
    for r in rows:
        if text_of(r.get("beopjungri_code")):
            count[(r["cluster_key"], *(text_of(r.get(k)) for k in CODE_WIDTHS))] += 1
    at = 1 + list(CODE_WIDTHS).index("beopjungri_code")
    best: dict[Any, tuple] = {}
    for key, n in count.items():
        rank = (-n, key[at], key[1:])
        if key[0] not in best or rank < best[key[0]][0]:
            best[key[0]] = (rank, key)
    return [tuple(v or None for v in key) for _, (_, key) in sorted(best.items())]


def fill_clusters(conn, table: str) -> None:
    """이번에 붙인 거래가 있는 cluster 중 코드가 빈 것만, 그 cluster의 모든 거래를 세어 채운다."""
    values = pick_cluster_codes(stream(
        conn, f"SELECT cluster_key, {', '.join(CODE_WIDTHS)} FROM {table} WHERE cluster_key IN "
              f"(SELECT t.cluster_key FROM {table} t JOIN reg004_plan p ON p.id = t.id)"))
    if not values:
        return
    with conn.cursor() as cur:
        execute_values(cur, f"UPDATE commercial_clusters c SET {', '.join(f'{k} = s.{k}' for k in CODE_WIDTHS)} "
                            f"FROM (VALUES %s) AS s(cluster_key, {', '.join(CODE_WIDTHS)}) "
                            "WHERE c.cluster_key = s.cluster_key "
                            "AND coalesce(btrim(c.beopjungri_code::text), '') = ''", values, page_size=5000)


def verify(conn, plan: Plan, region: Region, *, keep_duplicates: bool) -> None:
    """남은 빈 행 = 예상값, 2회차 0행, 토지는 hash 중복 0. 실패하면 호출자가 ROLLBACK."""
    again = build_plan(conn, plan.ledger, region, keep_duplicates=keep_duplicates)
    expect(again.empty_before, plan.empty_after, f"{plan.ledger.name} 남은 빈 행")
    expect(again.changes, 0, f"{plan.ledger.name} 2회차 변경 행")
    if plan.ledger.name == "land":
        n = query(conn, "SELECT count(*) AS n FROM (SELECT 1 FROM land_transactions "
                        "GROUP BY transaction_hash HAVING count(*) > 1) d")[0]["n"]
        expect(n, 0, "land 중복 hash")


def run_db(dbname: str, ledgers: Sequence[Ledger], regions: Mapping[str, Region], *,
           apply: bool, keep_duplicates: bool, expected: int | None, out_dir: Path) -> list[Plan]:
    """DB 하나 = 트랜잭션 하나. dry-run은 언제나 ROLLBACK."""
    conn = connect(dbname, read_only=not apply)
    try:
        plans = [build_plan(conn, x, regions[x.region_db], keep_duplicates=keep_duplicates) for x in ledgers]
        for plan in plans:
            write_csv(plan, out_dir)
        if apply:
            if expected is not None:
                expect(sum(p.changes for p in plans), expected, f"{dbname} --expect")
            for plan in plans:
                apply_plan(conn, plan)
                verify(conn, plan, regions[plan.ledger.region_db], keep_duplicates=keep_duplicates)
                execute(conn, "DROP TABLE IF EXISTS reg004_plan")
            conn.commit()
        else:
            conn.rollback()
        return plans
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------- 가드·보관 표
def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(manifest: Path) -> None:
    """월간 M1 형식: db|bytes|sha256|pg_restore_list_items|path, DB 4개 한 줄씩."""
    if not manifest.is_file():
        raise RuntimeError(f"--apply requires an existing MANIFEST: {manifest}")
    lines = manifest.read_text(encoding="utf-8-sig").splitlines()
    if not lines or lines[0].split("|") != ["db", "bytes", "sha256", "pg_restore_list_items", "path"]:
        raise RuntimeError("MANIFEST header is invalid")
    rows = [line.split("|") for line in lines[1:] if line.strip()]
    if any(len(r) != 5 for r in rows) or sorted(r[0] for r in rows) != sorted(DB_NAMES):
        raise RuntimeError(f"MANIFEST must contain exactly one row per database: {DB_NAMES}")
    for dbname, size, digest, _items, dump in rows:
        path = Path(dump)
        if not path.is_file() or path.stat().st_size != int(size) or file_sha256(path) != digest.lower():
            raise RuntimeError(f"MANIFEST dump mismatch: {dbname}")


def archive_tables(ledger: Ledger) -> list[str]:
    tables = [ledger.table + ARCHIVE_SUFFIX]
    return tables + [RAW_TABLE + ARCHIVE_SUFFIX] if ledger.name == "land" else tables


def table_count(conn, table: str) -> int | None:
    if not query(conn, "SELECT to_regclass(%s) IS NOT NULL AS x", (f"public.{table}",))[0]["x"]:
        return None
    return query(conn, sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(table)))[0]["n"]


def export_or_drop(ledgers: Sequence[Ledger], folder: Path, *, drop: bool) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for ledger in ledgers:
        for table in archive_tables(ledger):
            conn = connect(ledger.db, read_only=not drop)
            try:
                rows = table_count(conn, table)
                if rows is None:
                    continue
                dump = folder / f"{ledger.db}.{table}.dump"
                meta = Path(f"{dump}.json")
                if drop:
                    info = json.loads(meta.read_text(encoding="utf-8"))
                    if (info.get("kind"), info.get("table"), info.get("rows")) != (ARCHIVE_KIND, table, rows) \
                            or info.get("sha256") != file_sha256(dump):
                        raise RuntimeError(f"보관 파일이 표와 맞지 않음: {dump}")
                    execute(conn, sql.SQL("DROP TABLE {}").format(sql.Identifier(table)))
                    conn.commit()
                else:
                    if dump.exists() or meta.exists():
                        raise RuntimeError(f"이미 있는 파일은 덮어쓰지 않음: {dump}")
                    dsn = conn.get_dsn_parameters()
                    subprocess.run([str(Path(os.environ.get("CH2_PG_BIN", DEFAULT_PG_BIN)) / "pg_dump"), "-w", "-Fc",
                                    "-h", dsn["host"], "-p", dsn["port"], "-U", dsn["user"], "-d", ledger.db,
                                    "-t", f"public.{table}", "-f", str(dump)], check=True)
                    meta.write_text(json.dumps({"kind": ARCHIVE_KIND, "table": table, "rows": rows,
                                                "sha256": file_sha256(dump)}), encoding="utf-8")
                print(f"{'DROP' if drop else 'EXPORT'} {ledger.db}.{table} rows={rows}")
            finally:
                conn.rollback()
                conn.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="REG-004 빈 지역 코드 다시 붙이기")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--export-archive", type=Path)
    mode.add_argument("--drop-archive", type=Path)
    parser.add_argument("--db", choices=sorted(DB_CHOICES), default="all")
    parser.add_argument("--expect", type=int)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--keep-duplicates", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(r"D:\ch2\_agent_tmp\reg004"))
    args = parser.parse_args(argv)
    ledgers = [x for x in LEDGERS if x.name in DB_CHOICES[args.db]]

    if args.export_archive or args.drop_archive:
        export_or_drop(ledgers, args.export_archive or args.drop_archive, drop=bool(args.drop_archive))
        return 0
    if args.apply:
        if args.expect is None or args.manifest is None:
            parser.error("--apply requires --expect and --manifest")
        validate_manifest(args.manifest)

    regions = {name: Region.load(name) for name in sorted({x.region_db for x in ledgers})}
    by_db: dict[str, list[Ledger]] = {}
    for ledger in ledgers:
        by_db.setdefault(ledger.db, []).append(ledger)
    expected = None
    if args.apply:
        # DB가 여러 개면 --expect는 전체 합. 어느 DB도 쓰기 전에 먼저 맞춰 본다.
        preview = [p for db, group in by_db.items() for p in run_db(
            db, group, regions, apply=False, keep_duplicates=args.keep_duplicates, expected=None, out_dir=args.out)]
        expect(sum(p.changes for p in preview), args.expect, "--expect")
        expected = {db: sum(p.changes for p in preview if p.ledger.db == db) for db in by_db}
    for db, group in by_db.items():
        plans = run_db(db, group, regions, apply=args.apply, keep_duplicates=args.keep_duplicates,
                       expected=expected[db] if expected else None, out_dir=args.out)
        for plan in plans:
            print(json.dumps(summarize(plan), ensure_ascii=False), flush=True)
    print("APPLY COMMIT" if args.apply else "DRY-RUN READ ONLY + ROLLBACK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

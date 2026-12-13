#!/usr/bin/env python3
"""REG-002 인천 대장·원장 정리 일회성 스크립트 (옛 중·동·서구 → 제물포·영종·서해·검단구).

모드
  (기본) --dry-run    READ ONLY 트랜잭션에서 바꿀 대상과 건수만 출력하고 ROLLBACK.
  --baseline <파일>   READ ONLY. 적용 전 기준값(R4)을 JSON으로 저장. 있는 파일은 덮어쓰지 않는다.
  --apply             MANIFEST와 baseline이 둘 다 있어야 시작. DB마다 한 트랜잭션, 검증 실패 시 ROLLBACK.
                      --baseline <파일>을 함께 주면 그 파일을 기준값으로 읽는다(쓰지 않는다).
  --rehearsal         위 모드를 로컬 임시 DB <이름>_reg002r 에서 한다(원래 DB에는 접속하지 않는다).

  --export-archive <파일>  보관 표를 pg_dump(-Fc)로 뜨고 옆에 <파일>.json(sha256·행 수)을 적는다.
  --drop-archive <파일>    그 파일·sha256·표 내용이 모두 맞을 때만 보관 표를 DROP한다.

토지에서 지우는 행의 raw와, 원장에 연결되지 않은 옛 인천 이름 raw는 보관 표에 복사한 뒤
같은 트랜잭션에서 지운다. 보관 표는 운영에 올리지 않는다(Promote 덤프 전에 export → drop).
하지 않는 것: 그 밖의 raw, 마트, region_neighbors, 임대 원장, 전체 재시드.
구조는 화성 선례(origin/cursor/reg-001 ca45f99b, pipeline/oneoff/reg001_hwaseong.py)를 따른다.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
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
REPO_ROOT = PIPELINE_DIR.parent
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from transaction_hash import hash_from_series  # noqa: E402  (loader clean.py와 같은 함수)

DEFAULT_MASTER = REPO_ROOT / "data" / "region_codes" / "법정동코드 전체자료(260701).txt"
DEFAULT_BACKUP_MANIFEST = Path(r"D:\ch2\_db_backup\monthly-202612\MANIFEST.txt")
DEFAULT_BASELINE = Path(r"D:\ch2\_db_backup\monthly-202612\reg002_baseline_pre.json")
BASELINE_KIND = "reg002_incheon_baseline_v4"
DB_NAMES = ("land_stats", "built_stats", "collective_stats", "rent_stats")
REHEARSAL_SUFFIX = "_reg002r"
MARKER = "reg002"
# 화성·phase1b와 같은 관례: resolver가 전 기간에 적용하도록 시작일을 2000-01-01로 둔다.
HISTORY_EFFECTIVE_FROM = date(2000, 1, 1)
HISTORY_NOTE = "REG-002 2026-07 master 260701; Claude Code oneoff"

OLD_SIGUNGU = ("28110", "28140", "28260")
NEW_SIGUNGU = ("28125", "28155", "28275", "28290")
# 동 이름만으로 맞추지 않는다. 옛 시군구마다 갈 수 있는 새 시군구 안에서만 찾는다.
# (금곡동은 옛 동구·서구, 새 제물포구·검단구에 각각 있다.)
SIGUNGU_CANDIDATES: dict[str, tuple[str, ...]] = {
    "28110": ("28125", "28155"),  # 중구 → 제물포구·영종구
    "28140": ("28125", "28155"),  # 동구 → 제물포구·영종구(결과는 모두 제물포구)
    "28260": ("28275", "28290"),  # 서구 → 서해구·검단구
}

# (옛 코드, 새 코드, 옛 시군구, 새 시군구, 동 이름) 80행.
# 출처: data/region_codes/법정동코드 전체자료(260701).txt. 실행할 때마다 derive_mapping()과 대조한다.
# 폐지된 2826011600 불노동은 대장·원장에 없어 넣지 않는다.
MAPPING_ROWS: tuple[tuple[str, str, str, str, str], ...] = (
    ("2811010100", "2812510800", "중구", "제물포구", "중앙동1가"),
    ("2811010200", "2812510900", "중구", "제물포구", "중앙동2가"),
    ("2811010300", "2812511000", "중구", "제물포구", "중앙동3가"),
    ("2811010400", "2812511100", "중구", "제물포구", "중앙동4가"),
    ("2811010500", "2812511200", "중구", "제물포구", "해안동1가"),
    ("2811010600", "2812511300", "중구", "제물포구", "해안동2가"),
    ("2811010700", "2812511400", "중구", "제물포구", "해안동3가"),
    ("2811010800", "2812511500", "중구", "제물포구", "해안동4가"),
    ("2811010900", "2812511600", "중구", "제물포구", "관동1가"),
    ("2811011000", "2812511700", "중구", "제물포구", "관동2가"),
    ("2811011100", "2812511800", "중구", "제물포구", "관동3가"),
    ("2811011200", "2812511900", "중구", "제물포구", "항동1가"),
    ("2811011300", "2812512000", "중구", "제물포구", "항동2가"),
    ("2811011400", "2812512100", "중구", "제물포구", "항동3가"),
    ("2811011500", "2812512200", "중구", "제물포구", "항동4가"),
    ("2811011600", "2812512300", "중구", "제물포구", "항동5가"),
    ("2811011700", "2812512400", "중구", "제물포구", "항동6가"),
    ("2811011800", "2812512500", "중구", "제물포구", "항동7가"),
    ("2811011900", "2812512600", "중구", "제물포구", "송학동1가"),
    ("2811012000", "2812512700", "중구", "제물포구", "송학동2가"),
    ("2811012100", "2812512800", "중구", "제물포구", "송학동3가"),
    ("2811012200", "2812512900", "중구", "제물포구", "사동"),
    ("2811012300", "2812513000", "중구", "제물포구", "신생동"),
    ("2811012400", "2812513100", "중구", "제물포구", "신포동"),
    ("2811012500", "2812513200", "중구", "제물포구", "답동"),
    ("2811012600", "2812513300", "중구", "제물포구", "신흥동1가"),
    ("2811012700", "2812513400", "중구", "제물포구", "신흥동2가"),
    ("2811012800", "2812513500", "중구", "제물포구", "신흥동3가"),
    ("2811012900", "2812513600", "중구", "제물포구", "선화동"),
    ("2811013000", "2812513700", "중구", "제물포구", "유동"),
    ("2811013100", "2812513800", "중구", "제물포구", "율목동"),
    ("2811013200", "2812513900", "중구", "제물포구", "도원동"),
    ("2811013300", "2812514000", "중구", "제물포구", "내동"),
    ("2811013400", "2812514100", "중구", "제물포구", "경동"),
    ("2811013500", "2812514200", "중구", "제물포구", "용동"),
    ("2811013600", "2812514300", "중구", "제물포구", "인현동"),
    ("2811013700", "2812514400", "중구", "제물포구", "전동"),
    ("2811013800", "2812514500", "중구", "제물포구", "북성동1가"),
    ("2811013900", "2812514600", "중구", "제물포구", "북성동2가"),
    ("2811014000", "2812514700", "중구", "제물포구", "북성동3가"),
    ("2811014100", "2812514800", "중구", "제물포구", "선린동"),
    ("2811014200", "2812514900", "중구", "제물포구", "송월동1가"),
    ("2811014300", "2812515000", "중구", "제물포구", "송월동2가"),
    ("2811014400", "2812515100", "중구", "제물포구", "송월동3가"),
    ("2811014500", "2815510100", "중구", "영종구", "중산동"),
    ("2811014600", "2815510200", "중구", "영종구", "운남동"),
    ("2811014700", "2815510300", "중구", "영종구", "운서동"),
    ("2811014800", "2815510400", "중구", "영종구", "운북동"),
    ("2811014900", "2815510500", "중구", "영종구", "을왕동"),
    ("2811015000", "2815510600", "중구", "영종구", "남북동"),
    ("2811015100", "2815510700", "중구", "영종구", "덕교동"),
    ("2811015200", "2815510800", "중구", "영종구", "무의동"),
    ("2814010100", "2812510100", "동구", "제물포구", "만석동"),
    ("2814010200", "2812510200", "동구", "제물포구", "화수동"),
    ("2814010300", "2812510300", "동구", "제물포구", "송현동"),
    ("2814010400", "2812510400", "동구", "제물포구", "화평동"),
    ("2814010500", "2812510500", "동구", "제물포구", "창영동"),
    ("2814010600", "2812510600", "동구", "제물포구", "금곡동"),
    ("2814010700", "2812510700", "동구", "제물포구", "송림동"),
    ("2826010100", "2829010100", "서구", "검단구", "백석동"),
    ("2826010200", "2829010200", "서구", "검단구", "시천동"),
    ("2826010300", "2827510100", "서구", "서해구", "검암동"),
    ("2826010400", "2827510200", "서구", "서해구", "경서동"),
    ("2826010500", "2827510300", "서구", "서해구", "공촌동"),
    ("2826010600", "2827510400", "서구", "서해구", "연희동"),
    ("2826010700", "2827510500", "서구", "서해구", "심곡동"),
    ("2826010800", "2827510600", "서구", "서해구", "가정동"),
    ("2826010900", "2827510700", "서구", "서해구", "신현동"),
    ("2826011000", "2827510800", "서구", "서해구", "석남동"),
    ("2826011100", "2827510900", "서구", "서해구", "원창동"),
    ("2826011200", "2827511000", "서구", "서해구", "가좌동"),
    ("2826011300", "2829010300", "서구", "검단구", "마전동"),
    ("2826011400", "2829010400", "서구", "검단구", "당하동"),
    ("2826011500", "2829010500", "서구", "검단구", "원당동"),
    ("2826011700", "2829010600", "서구", "검단구", "대곡동"),
    ("2826011800", "2829010700", "서구", "검단구", "금곡동"),
    ("2826011900", "2829010800", "서구", "검단구", "오류동"),
    ("2826012000", "2829010900", "서구", "검단구", "왕길동"),
    ("2826012100", "2829011000", "서구", "검단구", "불로동"),
    ("2826012200", "2827511100", "서구", "서해구", "청라동"),
)
OLD_TO_NEW: dict[str, str] = {row[0]: row[1] for row in MAPPING_ROWS}
OLD_CODES = tuple(sorted(OLD_TO_NEW))
NEW_CODES = tuple(sorted(OLD_TO_NEW.values()))

LEDGER_TABLES: dict[str, tuple[str, ...]] = {
    "land_stats": ("land_transactions",),
    "built_stats": ("built_transactions",),
    "collective_stats": (
        "collective_transactions",
        "collective_commercial_transactions",
    ),
    "rent_stats": ("rent_transactions",),
}
# 임대 원장은 옛 코드가 0건이라 확인만 하고 UPDATE하지 않는다.
READ_ONLY_LEDGERS = {"rent_transactions"}
AUXILIARY_TABLES: dict[str, tuple[str, ...]] = {
    "land_stats": ("land_transaction_trait_link",),
    "built_stats": (),
    "collective_stats": (
        "commercial_clusters",
        "collective_presale_lifetime_stats",
        "collective_building_key_c2_units",
        "builder_master",
    ),
    "rent_stats": ("rent_building_key_c2_units",),
}
CODE_WIDTH = {"sigungu_code": 5, "eupmyeondong_code": 8, "beopjungri_code": 10}
LINK_TABLE = "land_transaction_trait_link"
LINK_CODE = "ledger_beopjungri_code"
RAW_TABLE = "land_transactions_raw"
RAW_ARCHIVE = "land_transactions_raw_reg002_removed"
ARCHIVE_KIND = "reg002_raw_archive_v1"
DEFAULT_PG_BIN = r"C:\Program Files\PostgreSQL\18\bin"
# 옛 link를 새 hash로 옮겨 남기는 처리. hash 말고는 아무 열도 바꾸지 않는다.
KEPT_LINK_ACTIONS = ("keep_old", "relocate", "rekey")
# raw의 시군구 이름이 옛 인천 중·동·서구인가. 새 이름(제물포구 등)과 연수구 등은 맞지 않는다.
OLD_NAME_RAW = r"^인천(광역시)?\s+(중구|동구|서구)(\s|$)"
LAND_NOTES_MAX = 240  # land_transactions.mapping_notes varchar(240)


class Undecidable(RuntimeError):
    """대응·분류를 하나로 정할 수 없음 — 멈추고 보고한다."""


# ---------------------------------------------------------------- R1 대응표
def parse_master(path: Path) -> dict[str, tuple[str, str, str]]:
    """코드 → (시군구 이름, 동 이름, 상태). 인천 동 단위 행만."""
    out: dict[str, tuple[str, str, str]] = {}
    for raw in path.read_bytes().decode("cp949").splitlines():
        parts = [p.strip() for p in raw.split("\t")]
        if len(parts) < 3 or len(parts[0]) != 10 or not parts[0].isdigit():
            continue
        code, name, status = parts[:3]
        tokens = name.split()
        if not code.startswith("28") or code.endswith("00000") or len(tokens) < 3:
            continue
        out[code] = (tokens[1], " ".join(tokens[2:]), status)
    return out


def derive_mapping(
    master: Mapping[str, tuple[str, str, str]],
) -> list[tuple[str, str, str, str, str]]:
    """(옛 시군구 → 후보 시군구) + 동 이름으로 대응을 만든다. 0개나 2개 이상 맞으면 멈춘다."""
    alive = {c: v for c, v in master.items() if v[2] == "존재"}
    rows = []
    problems = []
    for old in sorted(c for c in alive if c[:5] in OLD_SIGUNGU):
        old_sgg, dong, _ = alive[old]
        hits = sorted(
            c for c, v in alive.items()
            if c[:5] in SIGUNGU_CANDIDATES[old[:5]] and v[1] == dong
        )
        if len(hits) != 1:
            problems.append(f"{old} {old_sgg} {dong}: {hits}")
            continue
        rows.append((old, hits[0], old_sgg, alive[hits[0]][0], dong))
    if problems:
        raise Undecidable(f"판정 불가 {len(problems)}건: {problems}")
    used = {row[1] for row in rows}
    unused = sorted(c for c in alive if c[:5] in NEW_SIGUNGU and c not in used)
    if unused or len(used) != len(rows):
        raise Undecidable(f"새 코드가 1:1로 쓰이지 않음: unused={unused}")
    return rows


def validate_mapping(master: Mapping[str, tuple[str, str, str]]) -> None:
    if tuple(derive_mapping(master)) != MAPPING_ROWS:
        raise Undecidable("MAPPING_ROWS가 마스터 260701에서 만든 대응과 다름")


def mapping_sha() -> str:
    return hashlib.sha256(repr(MAPPING_ROWS).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 토지·link 분류(순수 함수)
@dataclass(frozen=True)
class LandRow:
    id: int
    old_hash: str
    old_code: str
    new_code: str
    new_hash: str
    # 유효한 옛 행만: 해제 여부만 다른 새 hash와 지목. 해제된 옛 행은 None.
    cancelled_hash: str | None = None
    land_category: str = ""
    raw_id: int | None = None


@dataclass(frozen=True)
class LandPlanRow:
    row: LandRow
    # "delete"(새 hash가 이미 있음) | "delete_cancelled"(같은 거래의 새 행이 이미 해제)
    # | "delete_internal"(이동끼리 겹침) | "move"
    action: str

    @property
    def target_hash(self) -> str:
        """이 행의 거래를 대신하는 행의 hash(이동이면 자기 새 hash)."""
        return self.row.cancelled_hash if self.action == "delete_cancelled" else self.row.new_hash


@dataclass(frozen=True)
class LinkPlanRow:
    old_hash: str
    new_hash: str
    # "delete"(짝에 link 있음) | "relocate"(삭제 행의 link를 짝에게) | "rekey"(이동 행의 link)
    # | "keep_old"(옛 link에만 공시가격 → 새 link를 지우고 옛 link의 hash만 바꿈)
    # | "delete_adopt"(이동 행의 새 hash에 고아 link가 이미 있음 → 그 link를 쓰고 옛 link 삭제)
    action: str


def land_hash_for_row(row: Mapping[str, Any]) -> str:
    return hash_from_series(row)


def classify_land(
    rows: Iterable[LandRow],
    existing_hashes: set[str],
    cancelled_categories: Mapping[str, str] | None = None,
) -> list[LandPlanRow]:
    """existing_hashes: 원장에 이미 있는 새 hash. 이동끼리 겹치면 id가 가장 작은 행만 옮긴다.

    cancelled_categories: 원장에 이미 있는 '해제' 새 행의 hash → 지목. hash에 지목이 없어 따로 맞춘다.
    """
    cancelled = cancelled_categories or {}
    plan = []
    claimed: set[str] = set()
    for row in sorted(rows, key=lambda r: r.id):
        if row.new_hash in existing_hashes:
            action = "delete"
        elif (
            row.cancelled_hash is not None
            and cancelled.get(row.cancelled_hash) == row.land_category
        ):
            action = "delete_cancelled"
        elif row.new_hash in claimed:
            action = "delete_internal"
        else:
            action = "move"
            claimed.add(row.new_hash)
        plan.append(LandPlanRow(row, action))
    return plan


def classify_links(
    plan: Iterable[LandPlanRow],
    linked_old: Mapping[str, bool],
    linked_new: Mapping[str, bool],
) -> list[LinkPlanRow]:
    """linked_old / linked_new: link가 달린 옛 hash / 새 hash → 공시가격이 있는가.

    새 hash 하나에 link 하나만 남긴다. 옛 link에만 가격이 있으면 옛 link를, 아니면 새 link를 남긴다.
    """
    taken = dict(linked_new)
    from_old: set[str] = set()  # 이미 옛 link가 차지한 새 hash
    out = []
    items = [p for p in plan if p.row.old_hash in linked_old]
    # 한 새 hash에 옛 link가 여럿이면 가격 있는 것이 먼저 자리를 차지한다.
    for item in sorted(items, key=lambda p: (not linked_old[p.row.old_hash], p.action != "move", p.row.id)):
        row, target = item.row, item.target_hash
        priced = linked_old[row.old_hash]
        if target not in taken:
            action = "rekey" if item.action == "move" else "relocate"
        elif priced and not taken[target]:
            action = "keep_old"
        elif item.action == "move" and target not in from_old:
            action = "delete_adopt"
        else:
            action = "delete"
        if action in KEPT_LINK_ACTIONS:
            taken[target] = priced
            from_old.add(target)
        out.append(LinkPlanRow(row.old_hash, target, action))
    return out


def price_balance(
    links: Iterable[LinkPlanRow], old_priced: Mapping[str, bool], new_priced: Mapping[str, bool]
) -> dict[str, int]:
    """가격 있는 link 수가 얼마나 줄고, 짝에서 가격이 사라지는 일이 있는지."""
    before: Counter[str] = Counter({h: int(v) for h, v in new_priced.items()})
    survivor = dict(new_priced)
    for item in links:
        before[item.new_hash] += old_priced[item.old_hash]
        if item.action in KEPT_LINK_ACTIONS:
            survivor[item.new_hash] = old_priced[item.old_hash]
    targets = {item.new_hash for item in links}
    return {
        "removed_priced": sum(before[h] - survivor[h] for h in targets),
        "pairs_losing_price": sum(before[h] > 0 and not survivor[h] for h in targets),
    }


OLD_CODE_BY_NAME = {(row[2], row[4]): row[0] for row in MAPPING_ROWS}


def old_code_from_name(address: str) -> str:
    """'인천광역시 중구 운서동' → 옛 코드. 대응표에 없는 이름이면 멈춘다."""
    tokens = str(address).split()
    code = OLD_CODE_BY_NAME.get((tokens[1], " ".join(tokens[2:]))) if len(tokens) > 2 else None
    if code is None:
        raise Undecidable(f"대응표에 없는 옛 이름 raw: {address}")
    return code


def classify_unlinked(old_hash: str, new_hash: str, old_ledger: set[str], new_ledger: set[str]) -> str:
    """원장에 연결되지 않은 raw를 지우는 사유."""
    if old_hash in old_ledger:
        return "unlinked_dup"
    if new_hash in new_ledger:
        return "unlinked_dup_newcode"
    return "unlinked_missing"


def unlinked_after_apply(
    unlinked_now: set[int], deleted_raw_old_name: set[int], raw_removed: set[int]
) -> set[int]:
    """원장 행을 지우면 그 raw가 미연결이 된다. 거기서 함께 지우는 raw를 뺀다."""
    return (unlinked_now | deleted_raw_old_name) - raw_removed


# ---------------------------------------------------------------- 접속·공용 조회
def target_dbname(dbname: str, *, rehearsal: bool) -> str:
    if dbname not in DB_NAMES:
        raise RuntimeError(f"refusing unknown database: {dbname}")
    return dbname + REHEARSAL_SUFFIX if rehearsal else dbname


def connect(
    dbname: str, *, read_only: bool, timeout_ms: int, rehearsal: bool = False
) -> psycopg2.extensions.connection:
    dbname = target_dbname(dbname, rehearsal=rehearsal)
    if os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE"):
        raise RuntimeError("refusing PGHOSTADDR/PGSERVICE environment overrides")
    host = os.environ.get("CH2_REG002_DB_HOST", "localhost")
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(f"refusing non-local database host: {host}")
    user = (
        os.environ.get("CH2_REG002_READ_USER", "ch2_ro")
        if read_only
        else os.environ.get("CH2_REG002_APPLY_USER", "postgres")
    )
    return psycopg2.connect(
        host=host,
        port=int(os.environ.get("CH2_REG002_DB_PORT", "5432")),
        dbname=dbname,
        user=user,
        connect_timeout=10,
        application_name="reg002_ro" if read_only else "reg002_apply",
        # timezone·datestyle은 행 전체 체크섬이 접속 계정 설정에 흔들리지 않게 고정한다.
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


def code_columns(columns: set[str]) -> list[str]:
    return [c for c in CODE_WIDTH if c in columns]


def main_code_column(table: str) -> str:
    return LINK_CODE if table == LINK_TABLE else "beopjungri_code"


def mapping_values() -> sql.Composed:
    return sql.SQL("(VALUES {}) AS m(old_code, new_code)").format(
        sql.SQL(", ").join(
            sql.SQL("({}, {})").format(sql.Literal(o), sql.Literal(n)) for o, n in OLD_TO_NEW.items()
        )
    )


# ---------------------------------------------------------------- 조사
def code_counts(conn, table: str) -> dict[str, int]:
    """인천(28) 코드별 행 수. btrim 조건은 임대 원장의 부분 인덱스를 쓰기 위한 것이다."""
    return {
        str(c): int(n)
        for c, n in rows_of(
            conn,
            sql.SQL(
                "SELECT btrim({c}::text), count(*) FROM {t} "
                "WHERE {c} >= '28' AND {c} < '29' AND btrim({c}::text) <> '' GROUP BY 1 ORDER BY 1"
            ).format(c=sql.Identifier(main_code_column(table)), t=sql.Identifier(table)),
        )
    }


def stray_old_rows(conn, table: str, columns: set[str]) -> int:
    """옛 시군구 접두가 어느 코드 열에든 있는데 대응표로 풀리지 않거나 열끼리 어긋난 행."""
    code = main_code_column(table)
    others = [c for c in code_columns(columns) if c != code]
    any_old = sql.SQL(" OR ").join(
        sql.SQL("left({}::text, 5) = ANY({})").format(sql.Identifier(c), sql.Literal(list(OLD_SIGUNGU)))
        for c in [code, *others]
    )
    consistent = sql.SQL(" AND ").join(
        [sql.SQL("btrim({}::text) = ANY({})").format(sql.Identifier(code), sql.Literal(list(OLD_CODES)))]
        + [
            sql.SQL("btrim({}::text) = left({}::text, {})").format(
                sql.Identifier(o), sql.Identifier(code), sql.Literal(CODE_WIDTH[o])
            )
            for o in others
        ]
    )
    return int(
        one(
            conn,
            sql.SQL("SELECT count(*) FROM {} WHERE ({}) AND ({}) IS NOT TRUE").format(
                sql.Identifier(table), any_old, consistent
            ),
        )[0]
    )


def unique_indexes_with_code(conn, table: str) -> list[list[str]]:
    """코드 열이 들어간 고유 인덱스의 열 목록(키에 코드가 들어가는지 DB에서 직접 확인)."""
    found = rows_of(
        conn,
        """
        SELECT array_agg(a.attname::text ORDER BY k.ord)
          FROM pg_index i
          CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(attnum, ord)
          JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
         WHERE i.indrelid = %s::regclass AND i.indisunique
         GROUP BY i.indexrelid
        """,
        (f"public.{table}",),
    )
    return [list(r[0]) for r in found if set(CODE_WIDTH) & set(r[0])]


def key_collisions(conn, table: str) -> dict[str, int]:
    """코드를 바꾸면 이미 있는 행과 고유키가 부딪치는 행 수. 키에 코드가 없으면 빈 dict."""
    out = {}
    for cols in unique_indexes_with_code(conn, table):
        same = [
            sql.SQL("btrim(n.{c}::text) = left(m.new_code, {w})").format(
                c=sql.Identifier(c), w=sql.Literal(CODE_WIDTH[c])
            )
            if c in CODE_WIDTH
            else sql.SQL("n.{c} IS NOT DISTINCT FROM o.{c}").format(c=sql.Identifier(c))
            for c in cols
        ]
        out["+".join(cols)] = int(
            one(
                conn,
                sql.SQL(
                    "SELECT count(*) FROM {t} o JOIN {m} ON btrim(o.beopjungri_code::text) = m.old_code "
                    "WHERE EXISTS (SELECT 1 FROM {t} n WHERE {same})"
                ).format(
                    t=sql.Identifier(table), m=mapping_values(), same=sql.SQL(" AND ").join(same)
                ),
            )[0]
        )
    return out


def checksum(
    conn, table: str, columns: set[str], where: sql.Composable, *, full_row: bool
) -> dict[str, Any]:
    """행 수와 순서 무관 체크섬. full_row면 행 전체, 아니면 id + 모든 코드 열."""
    if full_row:
        expr: sql.Composable = sql.SQL("t::text")
    else:
        expr = sql.SQL("concat_ws('|', {})").format(
            sql.SQL(", ").join(
                sql.SQL("coalesce(btrim(t.{}::text), '~')").format(sql.Identifier(c))
                for c in ("id", "sido_code", *CODE_WIDTH)
                if c in columns
            )
        )
    n, total = one(
        conn,
        sql.SQL(
            "SELECT count(*), coalesce(sum(hashtextextended({}, 0)::numeric), 0)::text FROM {} t WHERE {}"
        ).format(expr, sql.Identifier(table), where),
    )
    return {"rows": int(n), "checksum": str(total)}


def outside_where(table: str) -> sql.Composed:
    return sql.SQL("(t.{c} IS NULL OR t.{c} < '28' OR t.{c} >= '29')").format(
        c=sql.Identifier(main_code_column(table))
    )


def untouched_incheon_where(table: str) -> sql.Composed:
    """인천 안에서 이 작업이 건드리지 않는 행(옛 코드도 아니고 reg002 표식도 없음)."""
    return sql.SQL(
        "t.{c} >= '28' AND t.{c} < '29' AND left(t.{c}::text, 5) <> ALL({old}) "
        "AND position({mark} in coalesce(t.mapping_notes, '')) = 0"
    ).format(
        c=sql.Identifier(main_code_column(table)),
        old=sql.Literal(list(OLD_SIGUNGU)),
        mark=sql.Literal(MARKER),
    )


def region_code_state(conn) -> dict[str, int]:
    old_active, old_total, new_active = one(
        conn,
        """
        SELECT count(*) FILTER (WHERE btrim(beopjungri_code::text) = ANY(%s) AND is_active),
               count(*) FILTER (WHERE left(beopjungri_code::text, 5) = ANY(%s)),
               count(*) FILTER (WHERE btrim(beopjungri_code::text) = ANY(%s) AND is_active)
          FROM region_codes
        """,
        (list(OLD_CODES), list(OLD_SIGUNGU), list(NEW_CODES)),
    )
    names = {
        str(c).strip(): (str(s).strip(), str(e).strip())
        for c, s, e in rows_of(
            conn,
            "SELECT beopjungri_code, sigungu_name, eupmyeondong_name FROM region_codes "
            "WHERE btrim(beopjungri_code::text) = ANY(%s)",
            ([*OLD_CODES, *NEW_CODES],),
        )
    }
    mismatch = sum(
        (names.get(old) != (old_sgg, dong)) + (names.get(new) != (new_sgg, dong))
        for old, new, old_sgg, new_sgg, dong in MAPPING_ROWS
    )
    history = -1  # 표 없음(rent_stats)
    if table_exists(conn, "region_code_history"):
        found = {
            (str(a).strip(), str(b).strip())
            for a, b in rows_of(
                conn,
                "SELECT from_code, to_code FROM region_code_history WHERE left(from_code::text, 5) = ANY(%s)",
                (list(OLD_SIGUNGU),),
            )
        }
        extra = sorted(found - set(OLD_TO_NEW.items()))
        if extra:
            raise Undecidable(f"대응표와 다른 인천 이력이 이미 있음: {extra}")
        history = len(found)
    return {
        "old_active": int(old_active),
        "old_total": int(old_total),
        "new_active": int(new_active),
        "name_mismatch": int(mismatch),
        "history_present": history,
    }


def check_region_codes(state: Mapping[str, int]) -> None:
    if (
        state["old_total"] != len(OLD_CODES)
        or state["new_active"] != len(NEW_CODES)
        or state["name_mismatch"]
    ):
        raise Undecidable(f"region_codes가 대응표와 다름: {dict(state)}")


LAND_COLUMNS = (
    "id", "transaction_hash", "beopjungri_code", "contract_year", "contract_month",
    "contract_date", "lot_display", "area_sqm", "total_price_10k", "is_cancelled",
    "raw_id", "mapping_notes", "land_category",
)


def fetch_land(conn, where: str, params: tuple) -> list[dict[str, Any]]:
    query = sql.SQL("SELECT {} FROM land_transactions WHERE " + where).format(
        sql.SQL(", ").join(map(sql.Identifier, LAND_COLUMNS))
    )
    return [dict(zip(LAND_COLUMNS, r)) for r in rows_of(conn, query, params)]


def fetch_hashes(conn, table: str, hashes: list[str]) -> set[str]:
    query = sql.SQL(
        "SELECT transaction_hash FROM {} WHERE transaction_hash = ANY(%s::char(64)[])"
    ).format(sql.Identifier(table))
    found: set[str] = set()
    for start in range(0, len(hashes), 5000):
        found.update(str(r[0]).strip() for r in rows_of(conn, query, (hashes[start:start + 5000],)))
    return found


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


def fetch_cancelled_categories(conn, hashes: Iterable[str]) -> dict[str, str]:
    wanted = sorted(set(hashes))
    found: dict[str, str] = {}
    for start in range(0, len(wanted), 5000):
        found.update(
            (str(h).strip(), str(c or "").strip())
            for h, c in rows_of(
                conn,
                "SELECT transaction_hash, land_category FROM land_transactions "
                "WHERE is_cancelled AND transaction_hash = ANY(%s::char(64)[])",
                (wanted[start:start + 5000],),
            )
        )
    return found


def priced_incheon_links(conn) -> int:
    return int(
        one(
            conn,
            f"SELECT count(*) FROM {LINK_TABLE} WHERE {LINK_CODE} >= '28' AND {LINK_CODE} < '29' "
            "AND official_price_won IS NOT NULL",
        )[0]
    )


def unlinked_old_name_raw(conn) -> list[tuple]:
    """clean.py fetch_unprocessed_raw(--since 없음)가 집는 raw 중 옛 인천 이름인 것.

    미연결 id를 먼저 추린 뒤 raw_data를 읽는다(전체 raw_data를 읽으면 10분이 넘는다).
    """
    return rows_of(
        conn,
        f"WITH u AS MATERIALIZED (SELECT r.id FROM {RAW_TABLE} r WHERE NOT EXISTS "
        "(SELECT 1 FROM land_transactions lt WHERE lt.raw_id = r.id)) "
        f"SELECT r.id, r.source_year, r.source_month, r.raw_data FROM u JOIN {RAW_TABLE} r USING (id) "
        "WHERE r.raw_data->>'sigungu_name' ~ %s ORDER BY r.id",
        (OLD_NAME_RAW,),
    )


def unlinked_reasons(conn, raws: list[tuple]) -> tuple[dict[int, str], list[dict[str, Any]]]:
    """미연결 raw를 loader(clean.py)와 같은 방법으로 정제해 사유를 나눈다. 빠진 거래는 목록도 준다."""
    if not raws:
        return {}, []
    import pandas as pd

    import clean  # 무거운 모듈이라 필요할 때만 읽는다

    frame = clean.clean_dataframe(
        pd.DataFrame(
            {"_raw_id": i, "_source_year": y, "_source_month": m, **data} for i, y, m, data in raws
        )
    )
    expect(len(frame), len(raws), "정제한 미연결 raw")
    records = frame.to_dict("records")
    hashed = []
    for rec in records:
        old_code = old_code_from_name(rec["sigungu_name"])
        old_hash = land_hash_for_row({**rec, "beopjungri_code": old_code})
        new_hash = land_hash_for_row({**rec, "beopjungri_code": OLD_TO_NEW[old_code]})
        hashed.append((rec, old_hash, new_hash))
    old_ledger = fetch_hashes(conn, "land_transactions", sorted({h[1] for h in hashed}))
    new_ledger = fetch_hashes(conn, "land_transactions", sorted({h[2] for h in hashed}))
    reasons: dict[int, str] = {}
    missing = []
    for rec, old_hash, new_hash in hashed:
        reason = classify_unlinked(old_hash, new_hash, old_ledger, new_ledger)
        reasons[int(rec["raw_id"])] = reason
        if reason == "unlinked_missing":
            missing.append({
                "raw_id": int(rec["raw_id"]),
                "contract": f"{int(rec['contract_year'])}-{int(rec['contract_month']):02d}",
                "land_category": str(rec["land_category"]),
                "area_sqm": float(rec["area_sqm"]),
                "trade": old_hash[:8],  # 같은 거래끼리 묶어 보는 표시
            })
    return reasons, missing


def build_raw_plan(conn, deleted: Mapping[int, str]) -> tuple[dict[int, str], dict[str, Any]]:
    """지울 raw id → 사유, 그리고 건수 요약. deleted: 지우는 원장 행의 raw id → 토지 처리."""
    raw_ids = sorted(deleted)
    found = other_owner = 0
    old_name: set[int] = set()
    for start in range(0, len(raw_ids), 5000):
        chunk = raw_ids[start:start + 5000]
        for raw_id, is_old in rows_of(
            conn,
            f"SELECT id, coalesce(raw_data->>'sigungu_name' ~ %s, FALSE) FROM {RAW_TABLE} WHERE id = ANY(%s)",
            (OLD_NAME_RAW, chunk),
        ):
            found += 1
            if is_old:
                old_name.add(int(raw_id))
        other_owner += int(
            one(
                conn,
                "SELECT count(*) FROM land_transactions WHERE raw_id = ANY(%s) AND sigungu_code <> ALL(%s)",
                (chunk, list(OLD_SIGUNGU)),
            )[0]
        )
    if found != len(raw_ids) or other_owner:
        raise Undecidable(f"지울 raw {len(raw_ids)} 중 존재 {found}, 다른 원장 행도 쓰는 것 {other_owner}")
    unlinked = unlinked_old_name_raw(conn)
    reasons, missing = unlinked_reasons(conn, unlinked)
    plan = {**deleted, **reasons}
    expect(len(plan), len(deleted) + len(reasons), "연결·미연결 raw가 겹침")
    now = {int(row[0]) for row in unlinked}
    return plan, {
        "delete": len(plan),
        "by_reason": dict(sorted(Counter(plan.values()).items())),
        "unlinked_old_name_now": len(now),
        "unlinked_old_name_if_raw_kept": len(unlinked_after_apply(now, old_name, set())),
        "unlinked_old_name_after_apply": len(unlinked_after_apply(now, old_name, set(plan))),
        "missing_trades": len({m["trade"] for m in missing}),
        "unlinked_missing": missing,
    }


def build_land_plan(
    conn,
) -> tuple[list[LandPlanRow], list[LinkPlanRow], dict[int, str], dict[str, Any]]:
    """토지 원장·raw·link 분류. 읽기만 한다."""
    records = fetch_land(conn, "sigungu_code = ANY(%s::char(5)[])", (list(OLD_SIGUNGU),))
    rows = []
    formula_mismatch = 0
    for rec in records:
        old_code = str(rec["beopjungri_code"]).strip()
        new_code = OLD_TO_NEW.get(old_code)
        if new_code is None:
            raise Undecidable(f"토지 판정 불가: id={rec['id']} code={old_code}")
        old_hash = str(rec["transaction_hash"]).strip()
        formula_mismatch += land_hash_for_row(rec) != old_hash
        moved = {**rec, "beopjungri_code": new_code}
        rows.append(
            LandRow(
                id=int(rec["id"]),
                old_hash=old_hash,
                old_code=old_code,
                new_code=new_code,
                new_hash=land_hash_for_row(moved),
                cancelled_hash=(
                    None if rec["is_cancelled"] else land_hash_for_row({**moved, "is_cancelled": True})
                ),
                land_category=str(rec["land_category"] or "").strip(),
                raw_id=None if rec["raw_id"] is None else int(rec["raw_id"]),
            )
        )
    if formula_mismatch:
        raise Undecidable(f"저장 hash가 현행 공식과 다른 옛 행 {formula_mismatch}건 — 중복 판정 불가")
    plan = classify_land(
        rows,
        fetch_hashes(conn, "land_transactions", sorted({r.new_hash for r in rows})),
        fetch_cancelled_categories(conn, (r.cancelled_hash for r in rows if r.cancelled_hash)),
    )
    old_priced = fetch_link_prices(conn, (r.old_hash for r in rows))
    new_priced = fetch_link_prices(conn, (p.target_hash for p in plan))
    links = classify_links(plan, old_priced, new_priced)
    balance = price_balance(links, old_priced, new_priced)
    if balance["pairs_losing_price"]:
        raise Undecidable(f"공시가격 link를 잃는 짝 {balance['pairs_losing_price']}건")
    # 남긴 옛 link는 옛 대장 코드를 그대로 가지므로, 원장 행이 없는 것만 고아로 센다.
    orphan_old_links = int(
        one(
            conn,
            f"SELECT count(*) FROM {LINK_TABLE} l WHERE left(l.{LINK_CODE}::text, 5) = ANY(%s) "
            "AND NOT EXISTS (SELECT 1 FROM land_transactions t WHERE t.transaction_hash = l.transaction_hash)",
            (list(OLD_SIGUNGU),),
        )[0]
    )
    adopted = sorted(p.row.new_hash for p in plan if p.action == "move" and p.row.new_hash in new_priced)
    by_id = {int(r["id"]): r for r in records}
    actions = Counter(p.action for p in plan)
    link_actions = Counter(p.action for p in links)
    overflow = sum(
        len(str(by_id[p.row.id]["mapping_notes"] or "")) + len(f"; {MARKER}") > LAND_NOTES_MAX
        for p in plan
        if p.action == "move"
    )
    if overflow:
        raise Undecidable(f"mapping_notes 길이 초과 {overflow}건")
    raws, raw_summary = build_raw_plan(
        conn, {p.row.raw_id: p.action for p in plan if p.action != "move" and p.row.raw_id is not None}
    )
    if raws and table_exists(conn, RAW_ARCHIVE):
        raise RuntimeError(f"보관 표가 이미 있는데 지울 raw가 {len(raws)}건 남음: {RAW_ARCHIVE}")
    # 옛 대장 코드를 그대로 가진 채 남는 link 수(R4 기대값).
    kept_old_code = int(
        one(
            conn,
            f"SELECT count(*) FROM {LINK_TABLE} WHERE transaction_hash = ANY(%s::char(64)[]) "
            f"AND left({LINK_CODE}::text, 5) = ANY(%s)",
            ([p.old_hash for p in links if p.action in KEPT_LINK_ACTIONS], list(OLD_SIGUNGU)),
        )[0]
    )
    priced_before = priced_incheon_links(conn)
    summary = {
        "old_rows": len(rows),
        "delete_duplicate": actions["delete"],
        "delete_cancelled": actions["delete_cancelled"],
        "delete_internal_overlap": actions["delete_internal"],
        "move": actions["move"],
        "moved_by_new_code": dict(
            sorted(Counter(p.row.new_code for p in plan if p.action == "move").items())
        ),
        "raw": raw_summary,
        "orphan_links_adopted": len(adopted),
        "orphan_links_adopted_keys": adopted,
        "links": {
            **{k: link_actions[k] for k in ("keep_old", "delete", "delete_adopt", "relocate", "rekey")},
            "orphan_code_only": orphan_old_links,
        },
        "links_keeping_old_code": kept_old_code,
        "priced_links": {
            "before": priced_before,
            "expected_after": priced_before - balance["removed_priced"],
            **balance,
        },
    }
    return plan, links, raws, summary


def link_pair_quality(conn, links: Iterable[LinkPlanRow]) -> dict[str, int]:
    """짝에 link가 둘 다 있는 경우의 판정 비교(보고용)."""
    pairs = [
        (p.old_hash, p.new_hash, p.action)
        for p in links
        if p.action in ("delete", "delete_adopt", "keep_old")
    ]
    out: Counter[str] = Counter()
    query = (
        "SELECT p.action, o.link_status, o.price_status, n.link_status, n.price_status, count(*) "
        "FROM unnest(%s::char(64)[], %s::char(64)[], %s::text[]) p(old_hash, new_hash, action) "
        f"JOIN {LINK_TABLE} o ON o.transaction_hash = p.old_hash "
        f"JOIN {LINK_TABLE} n ON n.transaction_hash = p.new_hash GROUP BY 1, 2, 3, 4, 5"
    )
    for start in range(0, len(pairs), 5000):
        chunk = pairs[start:start + 5000]
        for action, o_link, o_price, n_link, n_price, n in rows_of(
            conn, query, tuple([p[i] for p in chunk] for i in range(3))
        ):
            out[f"{action}: {o_link}/{o_price} | {n_link}/{n_price}"] += int(n)
    return dict(out.most_common())


def link_orphans(conn) -> dict[str, str]:
    """원장에 주인이 없는 link: 기본키(hash) → 대장 코드."""
    return {
        str(h).strip(): str(c or "").strip()
        for h, c in rows_of(
            conn,
            f"SELECT l.transaction_hash, l.{LINK_CODE} FROM {LINK_TABLE} l LEFT JOIN land_transactions t "
            "ON t.transaction_hash = l.transaction_hash WHERE t.id IS NULL",
        )
    }


def orphan_record(orphans: Mapping[str, str]) -> dict[str, Any]:
    """baseline에 남기는 고아 link 기준값 B. 인천 대상 코드의 것은 보고용으로 따로 센다."""
    keys = sorted(orphans)
    return {
        "count": len(keys),
        "in_target_codes": sum(c[:5] in OLD_SIGUNGU + NEW_SIGUNGU for c in orphans.values()),
        "sha256": hashlib.sha256("\n".join(keys).encode("ascii")).hexdigest(),
        "keys": keys,
    }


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


def collect(conn, dbname: str, *, checksums: bool) -> dict[str, Any]:
    """한 DB의 조사 결과. checksums=True면 R4 기준값까지."""
    state = region_code_state(conn)
    check_region_codes(state)
    result: dict[str, Any] = {"region_codes": state, "tables": {}}
    for table in (*LEDGER_TABLES[dbname], *AUXILIARY_TABLES[dbname]):
        name = f"{dbname}.{table}"
        columns = table_columns(conn, table)
        ledger = table in LEDGER_TABLES[dbname]
        counts = code_counts(conn, table)
        entry: dict[str, Any] = {
            "kind": "ledger" if ledger else "auxiliary",
            "code_columns": [LINK_CODE] if table == LINK_TABLE else code_columns(columns),
            "mapping_notes": "mapping_notes" in columns,
            "incheon_total": sum(counts.values()),
            "old_rows": sum(n for c, n in counts.items() if c[:5] in OLD_SIGUNGU),
            "new_rows": sum(n for c, n in counts.items() if c[:5] in NEW_SIGUNGU),
            "code_counts": counts,
        }
        if table in READ_ONLY_LEDGERS:
            if entry["old_rows"]:
                raise Undecidable(f"{name}: 옛 코드가 0이어야 하는데 {entry['old_rows']}")
        else:
            entry["stray_old_rows"] = stray_old_rows(conn, table, columns)
            if entry["stray_old_rows"]:
                raise Undecidable(f"{name}: 대응표로 풀리지 않는 옛 코드 행 {entry['stray_old_rows']}")
        if table != LINK_TABLE:
            entry["unique_keys_with_code"] = key_collisions(conn, table)
            if any(entry["unique_keys_with_code"].values()):
                raise Undecidable(f"{name}: 새 코드 충돌 {entry['unique_keys_with_code']}")
        if checksums:
            entry["outside"] = checksum(
                conn, table, columns, outside_where(table), full_row=not ledger
            )
            if ledger and entry["mapping_notes"]:
                entry["untouched_incheon"] = checksum(
                    conn, table, columns, untouched_incheon_where(table), full_row=False
                )
        result["tables"][table] = entry
    if dbname == "land_stats":
        relkind = one(
            conn,
            "SELECT relkind::text FROM pg_class WHERE oid = 'public.land_transactions_resolved'::regclass",
        )[0]
        if relkind != "v":
            raise Undecidable(f"land_transactions_resolved가 뷰가 아님(relkind={relkind})")
        _plan, links, _raws, summary = build_land_plan(conn)
        result["land_plan"] = summary
        result["link_pair_quality"] = link_pair_quality(conn, links)
        if checksums:
            result["link_orphans"] = orphan_record(link_orphans(conn))
    return result


def collect_snapshot(
    *, master_path: Path, timeout_ms: int, checksums: bool, rehearsal: bool = False
) -> dict[str, Any]:
    validate_mapping(parse_master(master_path))
    snapshot: dict[str, Any] = {
        "kind": BASELINE_KIND,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mapping_rows": len(MAPPING_ROWS),
        "mapping_sha256": mapping_sha(),
        "with_checksums": checksums,
        "rehearsal": rehearsal,
        "databases": {},
    }
    for dbname in DB_NAMES:
        conn = connect(dbname, read_only=True, timeout_ms=timeout_ms, rehearsal=rehearsal)
        try:
            begin(conn, read_only=True)
            snapshot["databases"][dbname] = collect(conn, dbname, checksums=checksums)
        finally:
            conn.rollback()
            conn.close()
        print(f"READ ONLY + ROLLBACK: {dbname}", file=sys.stderr, flush=True)
    return snapshot


def print_report(snapshot: Mapping[str, Any]) -> None:
    print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    print("\nDRY-RUN TABLE (READ ONLY, ROLLBACK)")
    print("db|table|kind|code_columns|old_rows|new_rows|unique_key_collisions")
    for dbname, db in snapshot["databases"].items():
        for table, e in db["tables"].items():
            keys = e.get("unique_keys_with_code")
            shown = "-" if keys is None else keys or "code_not_in_key"
            print(
                f"{dbname}|{table}|{e['kind']}|{','.join(e['code_columns'])}|"
                f"{e['old_rows']}|{e['new_rows']}|{shown}"
            )
    land = snapshot["databases"]["land_stats"]["land_plan"]
    shown_land = {k: v for k, v in land.items() if k != "moved_by_new_code"}
    shown_land["raw"] = {k: v for k, v in land["raw"].items() if k != "unlinked_missing"}
    print("\nLAND " + json.dumps(shown_land))
    print("REGION_CODES " + json.dumps({d: e["region_codes"] for d, e in snapshot["databases"].items()}))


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


def ensure_apply_guards(
    manifest: Path, baseline: Path, *, verify_sha: bool = False, rehearsal: bool = False
) -> dict[str, Any]:
    missing = [str(p) for p in (manifest, baseline) if not p.is_file()]
    if missing:
        raise RuntimeError(f"--apply requires existing MANIFEST.txt and baseline: {missing}")
    validate_manifest(manifest, verify_sha=verify_sha)
    data = json.loads(baseline.read_text(encoding="utf-8"))
    if data.get("kind") != BASELINE_KIND or not data.get("with_checksums"):
        raise RuntimeError("baseline was not written by reg002 --baseline")
    # 원래 DB의 기준값은 그 백업을 복원한 리허설에 써도 되지만, 반대는 안 된다.
    if data.get("rehearsal") is not False and not rehearsal:
        raise RuntimeError("baseline was taken from a rehearsal database")
    if data.get("mapping_sha256") != mapping_sha():
        raise RuntimeError("baseline was written with a different mapping table")
    if set(data.get("databases", {})) != set(DB_NAMES):
        raise RuntimeError("baseline must contain all four databases")
    orphans = data["databases"]["land_stats"].get("link_orphans", {})
    keys = orphans.get("keys", [])
    if orphans.get("count") != len(set(keys)) or orphans.get("sha256") != hashlib.sha256(
        "\n".join(keys).encode("ascii")
    ).hexdigest():
        raise RuntimeError("baseline orphan link keys are missing or damaged")
    return data


# ---------------------------------------------------------------- apply SQL
def notes_assignment() -> sql.Composed:
    return sql.SQL(
        "mapping_notes = CASE WHEN btrim(coalesce(t.mapping_notes, '')) = '' THEN {m} "
        "WHEN position({m} in t.mapping_notes) > 0 THEN t.mapping_notes "
        "ELSE t.mapping_notes || '; ' || {m} END"
    ).format(m=sql.Literal(MARKER))


def update_codes_statement(table: str, columns: set[str]) -> sql.Composed:
    """모든 코드 열을 같은 새 코드에서 잘라 넣는다(열마다 값이 어긋날 수 없게)."""
    assignments = [
        sql.SQL("{} = left(m.new_code, {})").format(sql.Identifier(c), sql.Literal(CODE_WIDTH[c]))
        for c in code_columns(columns)
    ]
    if "mapping_notes" in columns:
        assignments.append(notes_assignment())
    return sql.SQL(
        "UPDATE {} AS t SET {} FROM {} WHERE btrim(t.beopjungri_code::text) = m.old_code"
    ).format(sql.Identifier(table), sql.SQL(", ").join(assignments), mapping_values())


def land_statements() -> list[tuple[str, sql.Composable]]:
    """실행 순서대로. 고유키(hash)가 부딪치지 않도록 삭제를 먼저 한다."""
    link = sql.Identifier(LINK_TABLE)
    code = sql.Identifier(LINK_CODE)
    return [
        ("links.keep_old.delete_new", sql.SQL(
            "DELETE FROM {l} l USING reg002_link_plan p "
            "WHERE l.transaction_hash = p.new_hash AND p.action = 'keep_old'"
        ).format(l=link)),
        ("links.delete", sql.SQL(
            "DELETE FROM {l} l USING reg002_link_plan p "
            "WHERE l.transaction_hash = p.old_hash AND p.action = 'delete'"
        ).format(l=link)),
        ("links.delete_adopt", sql.SQL(
            "DELETE FROM {l} l USING reg002_link_plan p "
            "WHERE l.transaction_hash = p.old_hash AND p.action = 'delete_adopt'"
        ).format(l=link)),
        # hash만 바꾼다. 대장 코드·가격·판정 열은 그 값을 찾은 대장의 기록이므로 그대로 둔다.
        ("links.rehash", sql.SQL(
            "UPDATE {l} l SET transaction_hash = p.new_hash FROM reg002_link_plan p "
            "WHERE l.transaction_hash = p.old_hash AND p.action = ANY({kept})"
        ).format(l=link, kept=sql.Literal(list(KEPT_LINK_ACTIONS)))),
        # 원장 행이 원래 없던 link는 hash를 다시 만들 수 없어 코드만 바꾼다(화성과 같음).
        ("links.orphan_code_only", sql.SQL(
            "UPDATE {l} l SET {c} = m.new_code FROM {m} WHERE btrim(l.{c}::text) = m.old_code "
            "AND NOT EXISTS (SELECT 1 FROM reg002_link_plan p WHERE p.new_hash = l.transaction_hash) "
            "AND NOT EXISTS (SELECT 1 FROM land_transactions t WHERE t.transaction_hash = l.transaction_hash)"
        ).format(l=link, c=code, m=mapping_values())),
        ("land.delete", sql.SQL(
            "DELETE FROM land_transactions t USING reg002_land_plan p "
            "WHERE t.id = p.id AND p.action <> 'move'"
        )),
        # purge_land_contract_window.py와 같은 순서: 원장 행을 먼저 지워야 raw FK에 걸리지 않는다.
        ("raw.delete", sql.SQL(
            "DELETE FROM {r} r USING reg002_raw_plan p WHERE r.id = p.raw_id"
        ).format(r=sql.Identifier(RAW_TABLE))),
        ("land.move", sql.SQL(
            "UPDATE land_transactions t SET beopjungri_code = p.new_code, "
            "sigungu_code = left(p.new_code, 5), transaction_hash = p.new_hash, {n} "
            "FROM reg002_land_plan p WHERE t.id = p.id AND p.action = 'move'"
        ).format(n=notes_assignment())),
    ]


ARCHIVE_CREATE_SQL = (
    f"CREATE TABLE {RAW_ARCHIVE} (LIKE {RAW_TABLE}, removed_at timestamptz NOT NULL DEFAULT now(), "
    "reg002_reason text NOT NULL, PRIMARY KEY (id))"
)


def archive_insert_statement(raw_columns: list[str]) -> sql.Composed:
    cols = sql.SQL(", ").join(map(sql.Identifier, raw_columns))
    picked = sql.SQL(", ").join(sql.SQL("r.{}").format(sql.Identifier(c)) for c in raw_columns)
    return sql.SQL(
        "INSERT INTO {a} ({cols}, reg002_reason) SELECT {picked}, p.reason "
        "FROM {r} r JOIN reg002_raw_plan p ON p.raw_id = r.id"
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


DEACTIVATE_SQL = (
    "UPDATE region_codes SET is_active = FALSE, updated_at = NOW() "
    "WHERE btrim(beopjungri_code::text) = ANY(%s) AND is_active IS DISTINCT FROM FALSE"
)


def history_statement() -> sql.Composed:
    return sql.SQL(
        "INSERT INTO region_code_history (from_code, to_code, change_type, effective_from, source_note) "
        "SELECT m.old_code, m.new_code, 'code_reissue', {d}::date, {note} FROM {m} "
        "WHERE NOT EXISTS (SELECT 1 FROM region_code_history h WHERE btrim(h.from_code::text) = m.old_code "
        "AND btrim(h.to_code::text) = m.new_code AND h.change_type = 'code_reissue')"
    ).format(
        d=sql.Literal(HISTORY_EFFECTIVE_FROM.isoformat()), note=sql.Literal(HISTORY_NOTE), m=mapping_values()
    )


# ---------------------------------------------------------------- apply
def expect(actual: int, expected: int, what: str) -> int:
    if actual != expected:
        raise RuntimeError(f"{what}: expected={expected} actual={actual}")
    return actual


PLAN_KEYS = (
    "old_rows", "delete_duplicate", "delete_cancelled", "delete_internal_overlap", "move",
    "moved_by_new_code", "raw", "orphan_links_adopted",
    "orphan_links_adopted_keys", "links", "links_keeping_old_code", "priced_links",
)


def check_plan_against_baseline(summary: Mapping[str, Any], baseline_plan: Mapping[str, Any]) -> None:
    """다시 계산한 분류가 baseline과 같아야 한다. 이미 적용된 뒤(옛 행·옛 link 0)면 할 일이 없다."""
    if not (summary["old_rows"] or summary["links"]["orphan_code_only"] or summary["raw"]["delete"]):
        return
    for key in PLAN_KEYS:
        if summary[key] != baseline_plan[key]:
            raise RuntimeError(
                f"land plan differs from baseline: {key} {baseline_plan[key]} -> {summary[key]}"
            )


def deleted_land_rows(land_plan: Mapping[str, Any]) -> int:
    return sum(land_plan[k] for k in ("delete_duplicate", "delete_cancelled", "delete_internal_overlap"))


def removed_links(land_plan: Mapping[str, Any]) -> int:
    return sum(land_plan["links"][k] for k in ("keep_old", "delete", "delete_adopt"))


def check_unlinked_raw(land_plan: Mapping[str, Any]) -> None:
    """옛 이름 raw가 미연결로 남으면 M4의 clean.py가 빈 코드 행으로 되살린다. 바꾸기 전에 멈춘다."""
    left = land_plan["raw"]["unlinked_old_name_after_apply"]
    if left:
        raise RuntimeError(f"apply 뒤에도 미연결인 옛 이름 raw {left}건 — 처리 방법을 정해야 함")


LINK_BEFORE_SQL = (
    "CREATE TEMP TABLE reg002_link_before ON COMMIT DROP AS "
    "SELECT p.new_hash, to_jsonb(l) - 'transaction_hash' AS kept "
    f"FROM reg002_link_plan p JOIN {LINK_TABLE} l ON l.transaction_hash = p.old_hash WHERE p.action = ANY(%s)"
)


def apply_land(conn, baseline_plan: Mapping[str, Any]) -> tuple[dict[str, int], list[LandPlanRow]]:
    # 분류와 변경 사이에 다른 쓰기가 끼어들지 못하게 한다(읽기는 허용).
    execute(conn, "SET LOCAL lock_timeout = '30s'")
    execute(conn, f"LOCK TABLE land_transactions, {RAW_TABLE}, {LINK_TABLE} IN SHARE ROW EXCLUSIVE MODE")
    plan, links, raws, summary = build_land_plan(conn)
    check_plan_against_baseline(summary, baseline_plan)
    check_unlinked_raw(summary)
    execute(
        conn,
        "CREATE TEMP TABLE reg002_land_plan (id bigint PRIMARY KEY, action text NOT NULL, "
        "new_code text NOT NULL, new_hash text NOT NULL) ON COMMIT DROP",
    )
    execute(
        conn,
        "CREATE TEMP TABLE reg002_link_plan (old_hash char(64) PRIMARY KEY, action text NOT NULL, "
        "new_hash char(64) NOT NULL) ON COMMIT DROP",
    )
    execute(
        conn,
        "CREATE TEMP TABLE reg002_raw_plan (raw_id bigint PRIMARY KEY, reason text NOT NULL) ON COMMIT DROP",
    )
    with conn.cursor() as cur:
        if raws:
            execute_values(
                cur, "INSERT INTO reg002_raw_plan (raw_id, reason) VALUES %s", sorted(raws.items()),
                page_size=5000,
            )
        if plan:
            execute_values(
                cur,
                "INSERT INTO reg002_land_plan (id, action, new_code, new_hash) VALUES %s",
                [(p.row.id, p.action, p.row.new_code, p.row.new_hash) for p in plan],
                page_size=5000,
            )
        if links:
            execute_values(
                cur,
                "INSERT INTO reg002_link_plan (old_hash, action, new_hash) VALUES %s",
                [(p.old_hash, p.action, p.new_hash) for p in links],
                page_size=5000,
            )
    execute(conn, "ANALYZE reg002_land_plan")
    execute(conn, "ANALYZE reg002_link_plan")
    execute(conn, "ANALYZE reg002_raw_plan")
    # 남기는 옛 link의 hash 말고 모든 열. R4에서 그대로인지 본다.
    execute(conn, LINK_BEFORE_SQL, (list(KEPT_LINK_ACTIONS),))
    want = {f"links.{k}": v for k, v in summary["links"].items()}
    want["links.keep_old.delete_new"] = summary["links"]["keep_old"]
    want["links.rehash"] = sum(summary["links"][k] for k in KEPT_LINK_ACTIONS)
    want["land.delete"] = deleted_land_rows(summary)
    want["raw.delete"] = summary["raw"]["delete"]
    want["land.move"] = summary["move"]
    report = {"raw.archive": archive_raw(conn, summary["raw"]["delete"])}
    for step, statement in land_statements():
        report[step] = expect(execute(conn, statement), want[step], step)
    return report, plan


def expected_code_counts(
    table: str, before: Mapping[str, Any], land_plan: Mapping[str, Any] | None
) -> dict[str, int]:
    """적용 뒤 있어야 할 코드별 건수 = 전 새 코드 + 이동분."""
    counts = dict(before["code_counts"])
    moved: Counter[str] = Counter()
    for old in [c for c in counts if c in OLD_TO_NEW]:
        moved[OLD_TO_NEW[old]] += counts.pop(old)
    if table == "land_transactions":
        if land_plan is None:
            raise RuntimeError("land plan missing in baseline")
        moved = Counter(land_plan["moved_by_new_code"])
    for code, n in moved.items():
        counts[code] = counts.get(code, 0) + n
    return counts


def validate_after(
    conn, dbname: str, baseline_db: Mapping[str, Any], plan: list[LandPlanRow] | None
) -> None:
    """R4. 같은 트랜잭션 안에서 COMMIT 전에 검사한다."""
    state = region_code_state(conn)
    check_region_codes(state)
    if state["old_active"] or state["history_present"] not in (-1, len(OLD_CODES)):
        raise RuntimeError(f"R4 region_codes: {state}")
    land_plan = baseline_db.get("land_plan")
    for table, before in baseline_db["tables"].items():
        name = f"{dbname}.{table}"
        columns = table_columns(conn, table)
        ledger = before["kind"] == "ledger"
        now = code_counts(conn, table)
        # hash만 바꿔 남긴 옛 link만 옛 대장 코드를 가진다.
        allowed = land_plan["links_keeping_old_code"] if table == LINK_TABLE else 0
        expect(sum(n for c, n in now.items() if c[:5] in OLD_SIGUNGU), allowed, f"R4 old codes remain: {name}")
        if table not in READ_ONLY_LEDGERS and table != LINK_TABLE and stray_old_rows(conn, table, columns):
            raise RuntimeError(f"R4 old codes remain in a code column: {name}")
        want = before["incheon_total"]
        if table == "land_transactions":
            want -= deleted_land_rows(land_plan)
        elif table == LINK_TABLE:
            want -= removed_links(land_plan)
        expect(sum(now.values()), want, f"R4 Incheon total {name}")
        if table != LINK_TABLE and now != expected_code_counts(table, before, land_plan):
            raise RuntimeError(f"R4 code counts differ: {name}")
        outside = checksum(conn, table, columns, outside_where(table), full_row=not ledger)
        if outside != before["outside"]:
            raise RuntimeError(f"R4 outside Incheon changed: {name} {before['outside']} -> {outside}")
        if "untouched_incheon" in before:
            kept = checksum(conn, table, columns, untouched_incheon_where(table), full_row=False)
            if kept != before["untouched_incheon"]:
                raise RuntimeError(f"R4 untouched Incheon rows changed: {name}")
    if dbname == "land_stats":
        validate_land_hashes(conn, plan or [])
        validate_raw(conn, land_plan)
        expect(priced_incheon_links(conn), land_plan["priced_links"]["expected_after"], "R4 priced Incheon links")
        # 이 작업과 무관한 기존 고아가 있으므로 0이 아니라, 키 집합이 '전 − 주인을 찾은 link'인지 본다.
        # 새 hash의 고아 link는 옛 link가 없는 이동 행에도 주인이 생길 수 있어 둘을 함께 센다.
        check_orphans(
            link_orphans(conn), baseline_db["link_orphans"]["keys"], land_plan["orphan_links_adopted_keys"],
            (str(h[0]).strip() for h in rows_of(conn, "SELECT new_hash FROM reg002_link_plan")),
        )
        changed = one(
            conn,
            f"SELECT count(*) FROM reg002_link_before b LEFT JOIN {LINK_TABLE} l "
            "ON l.transaction_hash = b.new_hash "
            "WHERE (to_jsonb(l) - 'transaction_hash') IS DISTINCT FROM b.kept",
        )[0]
        expect(int(changed), 0, "R4 kept link columns changed")
        lost = one(
            conn,
            f"SELECT count(*) FROM reg002_link_plan p LEFT JOIN {LINK_TABLE} l "
            "ON l.transaction_hash = p.new_hash LEFT JOIN land_transactions t "
            "ON t.transaction_hash = p.new_hash WHERE l.transaction_hash IS NULL OR t.id IS NULL "
            "OR (p.action = 'keep_old' AND l.official_price_won IS NULL)",
        )[0]
        expect(int(lost), 0, "R4 pairs without their link or price")


def validate_raw(conn, land_plan: Mapping[str, Any]) -> None:
    """R4. 지운 raw가 보관 표에만 있고, clean.py가 다시 집을 옛 이름 raw가 없다."""
    archived = raw_left = ledger_left = 0
    if table_exists(conn, RAW_ARCHIVE):
        archived, raw_left, ledger_left = one(
            conn,
            f"SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {RAW_TABLE} r WHERE r.id = a.id)), "
            "count(*) FILTER (WHERE EXISTS (SELECT 1 FROM land_transactions t WHERE t.raw_id = a.id)) "
            f"FROM {RAW_ARCHIVE} a",
        )
        reasons = {
            str(k): int(n)
            for k, n in rows_of(conn, f"SELECT reg002_reason, count(*) FROM {RAW_ARCHIVE} GROUP BY 1")
        }
        if reasons != land_plan["raw"]["by_reason"]:
            raise RuntimeError(f"R4 archive reasons: {land_plan['raw']['by_reason']} -> {reasons}")
    expect(int(archived), land_plan["raw"]["delete"], "R4 archived raw rows")
    expect(int(raw_left) + int(ledger_left), 0, "R4 removed raw still present")
    expect(len(unlinked_old_name_raw(conn)), 0, "R4 unlinked old-name raw")


def validate_land_hashes(conn, plan: list[LandPlanRow]) -> None:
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
    moved = sorted(p.row.id for p in plan if p.action == "move")
    records = fetch_land(conn, "id = ANY(%s::bigint[])", (moved,))
    expect(len(records), len(moved), "R4 moved land rows")
    bad = sum(land_hash_for_row(r) != str(r["transaction_hash"]).strip() for r in records)
    expect(bad, 0, "R4 stored hash differs from loader hash")


def apply_all(
    *, master_path: Path, manifest: Path, baseline: Path, timeout_ms: int, verify_sha: bool,
    rehearsal: bool = False,
) -> None:
    baseline_data = ensure_apply_guards(manifest, baseline, verify_sha=verify_sha, rehearsal=rehearsal)
    validate_mapping(parse_master(master_path))
    for dbname in DB_NAMES:
        conn = None
        shown = target_dbname(dbname, rehearsal=rehearsal)
        try:
            conn = connect(dbname, read_only=False, timeout_ms=timeout_ms, rehearsal=rehearsal)
            begin(conn, read_only=False)
            check_region_codes(region_code_state(conn))
            before = baseline_data["databases"][dbname]
            report: dict[str, int] = {}
            plan = None
            if dbname == "land_stats":
                report, plan = apply_land(conn, before["land_plan"])
            for table in (*LEDGER_TABLES[dbname], *AUXILIARY_TABLES[dbname]):
                if table in READ_ONLY_LEDGERS or table in ("land_transactions", LINK_TABLE):
                    continue
                collisions = key_collisions(conn, table)
                if any(collisions.values()):
                    raise Undecidable(f"{dbname}.{table}: 새 코드 충돌 {collisions}")
                report[table] = execute(conn, update_codes_statement(table, table_columns(conn, table)))
            report["region_codes.deactivated"] = execute(conn, DEACTIVATE_SQL, (list(OLD_CODES),))
            if table_exists(conn, "region_code_history"):
                report["region_code_history.inserted"] = execute(conn, history_statement())
            validate_after(conn, dbname, before, plan)
            conn.commit()
            print(f"COMMIT {shown} {json.dumps(report, sort_keys=True)}", flush=True)
        except Exception as exc:
            if conn is not None and not conn.closed:
                conn.rollback()
            print(f"ROLLBACK {shown} reason={type(exc).__name__}: {exc}", flush=True)
            raise
        finally:
            if conn is not None:
                conn.close()


# ---------------------------------------------------------------- 보관 표 내보내기·DROP
def pg_tool(name: str, *args: str) -> str:
    tool = Path(os.environ.get("CH2_REG002_PG_BIN", DEFAULT_PG_BIN)) / f"{name}.exe"
    done = subprocess.run([str(tool), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise RuntimeError(f"{name} exit={done.returncode}: {done.stderr.strip()[:500]}")
    return done.stdout


def archive_sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".json")


def archive_content(conn) -> dict[str, Any]:
    if not table_exists(conn, RAW_ARCHIVE):
        raise RuntimeError(f"보관 표가 없음: {RAW_ARCHIVE}")
    return checksum(conn, RAW_ARCHIVE, set(), sql.SQL("TRUE"), full_row=True)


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
    conn = connect("land_stats", read_only=False, timeout_ms=timeout_ms, rehearsal=rehearsal)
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
    if record.get("database") != target_dbname("land_stats", rehearsal=rehearsal):
        raise RuntimeError(f"archive was exported from another database: {record.get('database')}")
    if path.stat().st_size != record["bytes"] or file_sha256(path) != record["sha256"]:
        raise RuntimeError("archive file SHA mismatch")
    check_archive_dump(path)
    return record


def drop_archive(path: Path, *, timeout_ms: int, rehearsal: bool) -> None:
    record = ensure_drop_guards(path, rehearsal=rehearsal)
    conn = connect("land_stats", read_only=False, timeout_ms=timeout_ms, rehearsal=rehearsal)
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
    parser.add_argument("--verify-sha", action="store_true", help="compare dump files with MANIFEST sha256")
    parser.add_argument(
        "--rehearsal", action="store_true", help=f"use local <db>{REHEARSAL_SUFFIX} copies only"
    )
    parser.add_argument("--master", type=Path, default=DEFAULT_MASTER)
    parser.add_argument("--timeout-ms", type=int, default=0)
    args = parser.parse_args(argv)
    if args.dry_run and (args.apply or args.baseline):
        parser.error("--dry-run cannot be combined with --apply or --baseline")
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
            master_path=args.master,
            manifest=args.manifest,
            baseline=args.baseline or DEFAULT_BASELINE,
            timeout_ms=args.timeout_ms,
            verify_sha=args.verify_sha,
            rehearsal=args.rehearsal,
        )
        return 0
    if args.baseline and args.baseline.exists():
        parser.error(f"baseline already exists, refusing to overwrite: {args.baseline}")
    snapshot = collect_snapshot(
        master_path=args.master,
        timeout_ms=args.timeout_ms,
        checksums=bool(args.baseline),
        rehearsal=args.rehearsal,
    )
    if args.baseline:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        with args.baseline.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    print_report(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

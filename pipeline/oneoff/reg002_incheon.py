#!/usr/bin/env python3
"""REG-002 인천 대장·원장 정리 일회성 스크립트 (옛 중·동·서구 → 제물포·영종·서해·검단구).

모드
  (기본) --dry-run    READ ONLY 트랜잭션에서 바꿀 대상과 건수만 출력하고 ROLLBACK.
  --baseline <파일>   READ ONLY. 적용 전 기준값(R4)을 JSON으로 저장. 있는 파일은 덮어쓰지 않는다.
  --apply             MANIFEST와 baseline이 둘 다 있어야 시작. DB마다 한 트랜잭션, 검증 실패 시 ROLLBACK.
                      --baseline <파일>을 함께 주면 그 파일을 기준값으로 읽는다(쓰지 않는다).

하지 않는 것: land_transactions_raw, 마트, region_neighbors, 임대 원장, 전체 재시드.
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
BASELINE_KIND = "reg002_incheon_baseline_v1"
DB_NAMES = ("land_stats", "built_stats", "collective_stats", "rent_stats")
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


@dataclass(frozen=True)
class LandPlanRow:
    row: LandRow
    action: str  # "delete"(새 hash가 이미 있음) | "move" | "delete_internal"(이동끼리 겹침)


@dataclass(frozen=True)
class LinkPlanRow:
    old_hash: str
    new_hash: str
    new_code: str
    # "delete"(짝에 link 있음) | "relocate"(삭제 행의 link를 짝에게) | "rekey"(이동 행의 link)
    # | "delete_adopt"(이동 행의 새 hash에 고아 link가 이미 있음 → 그 link를 쓰고 옛 link 삭제)
    action: str


def land_hash_for_row(row: Mapping[str, Any]) -> str:
    return hash_from_series(row)


def classify_land(rows: Iterable[LandRow], existing_hashes: set[str]) -> list[LandPlanRow]:
    """existing_hashes: 원장에 이미 있는 새 hash. 이동끼리 겹치면 id가 가장 작은 행만 옮긴다."""
    plan = []
    claimed: set[str] = set()
    for row in sorted(rows, key=lambda r: r.id):
        if row.new_hash in existing_hashes:
            action = "delete"
        elif row.new_hash in claimed:
            action = "delete_internal"
        else:
            action = "move"
            claimed.add(row.new_hash)
        plan.append(LandPlanRow(row, action))
    return plan


def classify_links(
    plan: Iterable[LandPlanRow],
    linked_old: set[str],
    linked_new: set[str],
) -> list[LinkPlanRow]:
    """linked_old: link가 달린 옛 hash, linked_new: link가 이미 달린 새 hash."""
    taken = set(linked_new)
    out = []
    for item in sorted(plan, key=lambda p: (p.action != "move", p.row.id)):
        row = item.row
        if row.old_hash not in linked_old:
            continue
        if item.action == "move":
            action = "delete_adopt" if row.new_hash in taken else "rekey"
        else:
            action = "delete" if row.new_hash in taken else "relocate"
        taken.add(row.new_hash)
        out.append(LinkPlanRow(row.old_hash, row.new_hash, row.new_code, action))
    return out


# ---------------------------------------------------------------- 접속·공용 조회
def connect(dbname: str, *, read_only: bool, timeout_ms: int) -> psycopg2.extensions.connection:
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
    "raw_id", "mapping_notes",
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


def build_land_plan(conn) -> tuple[list[LandPlanRow], list[LinkPlanRow], dict[str, Any]]:
    """토지 원장과 link 분류. 읽기만 한다."""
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
        new_hash = land_hash_for_row({**rec, "beopjungri_code": new_code})
        rows.append(LandRow(int(rec["id"]), old_hash, old_code, new_code, new_hash))
    if formula_mismatch:
        raise Undecidable(f"저장 hash가 현행 공식과 다른 옛 행 {formula_mismatch}건 — 중복 판정 불가")
    new_hashes = sorted({r.new_hash for r in rows})
    plan = classify_land(rows, fetch_hashes(conn, "land_transactions", new_hashes))
    links = classify_links(
        plan,
        fetch_hashes(conn, LINK_TABLE, [r.old_hash for r in rows]),
        fetch_hashes(conn, LINK_TABLE, new_hashes),
    )
    orphan_old_links = int(
        one(
            conn,
            f"SELECT count(*) FROM {LINK_TABLE} l WHERE left(l.{LINK_CODE}::text, 5) = ANY(%s) "
            "AND NOT EXISTS (SELECT 1 FROM land_transactions t WHERE t.transaction_hash = l.transaction_hash)",
            (list(OLD_SIGUNGU),),
        )[0]
    )
    adopted = fetch_hashes(conn, LINK_TABLE, [p.row.new_hash for p in plan if p.action == "move"])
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
    summary = {
        "old_rows": len(rows),
        "delete_duplicate": actions["delete"],
        "move": actions["move"],
        "delete_internal_overlap": actions["delete_internal"],
        "moved_by_new_code": dict(
            sorted(Counter(p.row.new_code for p in plan if p.action == "move").items())
        ),
        # 지운 행의 raw는 남는다. clean.py는 원장에 연결되지 않은 raw를 다시 정제하므로 건수를 남긴다.
        "deleted_rows_leaving_raw": sum(
            by_id[p.row.id]["raw_id"] is not None for p in plan if p.action != "move"
        ),
        "orphan_links_adopted": len(adopted),
        "links": {
            "delete": link_actions["delete"],
            "relocate": link_actions["relocate"],
            "rekey": link_actions["rekey"],
            "delete_adopt": link_actions["delete_adopt"],
            "orphan_code_only": orphan_old_links,
        },
    }
    return plan, links, summary


def deleted_link_quality(conn, links: Iterable[LinkPlanRow]) -> dict[str, int]:
    """지워질 옛 link와 남는 새 link의 판정 비교(보고용)."""
    pairs = [(p.old_hash, p.new_hash) for p in links if p.action in ("delete", "delete_adopt")]
    out: Counter[str] = Counter()
    query = (
        "SELECT o.link_status, o.price_status, n.link_status, n.price_status, count(*) "
        "FROM unnest(%s::char(64)[], %s::char(64)[]) p(old_hash, new_hash) "
        f"JOIN {LINK_TABLE} o ON o.transaction_hash = p.old_hash "
        f"JOIN {LINK_TABLE} n ON n.transaction_hash = p.new_hash GROUP BY 1, 2, 3, 4"
    )
    for start in range(0, len(pairs), 5000):
        chunk = pairs[start:start + 5000]
        for o_link, o_price, n_link, n_price, n in rows_of(
            conn, query, ([p[0] for p in chunk], [p[1] for p in chunk])
        ):
            out[f"{o_link}/{o_price} -> {n_link}/{n_price}"] += int(n)
    return dict(out.most_common())


def link_orphans(conn) -> int:
    return int(
        one(
            conn,
            f"SELECT count(*) FROM {LINK_TABLE} l LEFT JOIN land_transactions t "
            "ON t.transaction_hash = l.transaction_hash WHERE t.id IS NULL",
        )[0]
    )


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
        _plan, links, summary = build_land_plan(conn)
        result["land_plan"] = summary
        result["deleted_link_quality"] = deleted_link_quality(conn, links)
        if checksums:
            result["link_orphans"] = link_orphans(conn)
    return result


def collect_snapshot(*, master_path: Path, timeout_ms: int, checksums: bool) -> dict[str, Any]:
    validate_mapping(parse_master(master_path))
    snapshot: dict[str, Any] = {
        "kind": BASELINE_KIND,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mapping_rows": len(MAPPING_ROWS),
        "mapping_sha256": mapping_sha(),
        "with_checksums": checksums,
        "databases": {},
    }
    for dbname in DB_NAMES:
        conn = connect(dbname, read_only=True, timeout_ms=timeout_ms)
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
    print("\nLAND " + json.dumps({k: v for k, v in land.items() if k != "moved_by_new_code"}))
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


def ensure_apply_guards(manifest: Path, baseline: Path, *, verify_sha: bool = False) -> dict[str, Any]:
    missing = [str(p) for p in (manifest, baseline) if not p.is_file()]
    if missing:
        raise RuntimeError(f"--apply requires existing MANIFEST.txt and baseline: {missing}")
    validate_manifest(manifest, verify_sha=verify_sha)
    data = json.loads(baseline.read_text(encoding="utf-8"))
    if data.get("kind") != BASELINE_KIND or not data.get("with_checksums"):
        raise RuntimeError("baseline was not written by reg002 --baseline")
    if data.get("mapping_sha256") != mapping_sha():
        raise RuntimeError("baseline was written with a different mapping table")
    if set(data.get("databases", {})) != set(DB_NAMES):
        raise RuntimeError("baseline must contain all four databases")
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
    link_update = (
        "UPDATE {l} l SET transaction_hash = p.new_hash, {c} = p.new_code "
        "FROM reg002_link_plan p WHERE l.transaction_hash = p.old_hash AND p.action = "
    )
    return [
        ("links.delete", sql.SQL(
            "DELETE FROM {l} l USING reg002_link_plan p "
            "WHERE l.transaction_hash = p.old_hash AND p.action = 'delete'"
        ).format(l=link)),
        ("links.delete_adopt", sql.SQL(
            "DELETE FROM {l} l USING reg002_link_plan p "
            "WHERE l.transaction_hash = p.old_hash AND p.action = 'delete_adopt'"
        ).format(l=link)),
        ("links.relocate", sql.SQL(link_update + "'relocate'").format(l=link, c=code)),
        ("links.rekey", sql.SQL(link_update + "'rekey'").format(l=link, c=code)),
        # 원장 행이 원래 없던 link는 hash를 다시 만들 수 없어 코드만 바꾼다(화성과 같음).
        ("links.orphan_code_only", sql.SQL(
            "UPDATE {l} l SET {c} = m.new_code FROM {m} WHERE btrim(l.{c}::text) = m.old_code"
        ).format(l=link, c=code, m=mapping_values())),
        ("land.delete", sql.SQL(
            "DELETE FROM land_transactions t USING reg002_land_plan p "
            "WHERE t.id = p.id AND p.action <> 'move'"
        )),
        ("land.move", sql.SQL(
            "UPDATE land_transactions t SET beopjungri_code = p.new_code, "
            "sigungu_code = left(p.new_code, 5), transaction_hash = p.new_hash, {n} "
            "FROM reg002_land_plan p WHERE t.id = p.id AND p.action = 'move'"
        ).format(n=notes_assignment())),
    ]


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
    "old_rows", "delete_duplicate", "move", "delete_internal_overlap", "moved_by_new_code",
    "orphan_links_adopted", "links",
)


def check_plan_against_baseline(summary: Mapping[str, Any], baseline_plan: Mapping[str, Any]) -> None:
    """다시 계산한 분류가 baseline과 같아야 한다. 이미 적용된 뒤(옛 행·옛 link 0)면 할 일이 없다."""
    if not summary["old_rows"] and not summary["links"]["orphan_code_only"]:
        return
    for key in PLAN_KEYS:
        if summary[key] != baseline_plan[key]:
            raise RuntimeError(
                f"land plan differs from baseline: {key} {baseline_plan[key]} -> {summary[key]}"
            )


def apply_land(conn, baseline_plan: Mapping[str, Any]) -> tuple[dict[str, int], list[LandPlanRow]]:
    # 분류와 변경 사이에 다른 쓰기가 끼어들지 못하게 한다(읽기는 허용).
    execute(conn, "SET LOCAL lock_timeout = '30s'")
    execute(conn, f"LOCK TABLE land_transactions, {LINK_TABLE} IN SHARE ROW EXCLUSIVE MODE")
    plan, links, summary = build_land_plan(conn)
    check_plan_against_baseline(summary, baseline_plan)
    execute(
        conn,
        "CREATE TEMP TABLE reg002_land_plan (id bigint PRIMARY KEY, action text NOT NULL, "
        "new_code text NOT NULL, new_hash text NOT NULL) ON COMMIT DROP",
    )
    execute(
        conn,
        "CREATE TEMP TABLE reg002_link_plan (old_hash char(64) PRIMARY KEY, action text NOT NULL, "
        "new_hash char(64) NOT NULL, new_code text NOT NULL) ON COMMIT DROP",
    )
    with conn.cursor() as cur:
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
                "INSERT INTO reg002_link_plan (old_hash, action, new_hash, new_code) VALUES %s",
                [(p.old_hash, p.action, p.new_hash, p.new_code) for p in links],
                page_size=5000,
            )
    execute(conn, "ANALYZE reg002_land_plan")
    execute(conn, "ANALYZE reg002_link_plan")
    want = {f"links.{k}": v for k, v in summary["links"].items()}
    want["land.delete"] = summary["delete_duplicate"] + summary["delete_internal_overlap"]
    want["land.move"] = summary["move"]
    report = {
        step: expect(execute(conn, statement), want[step], step) for step, statement in land_statements()
    }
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
        if any(c[:5] in OLD_SIGUNGU for c in now):
            raise RuntimeError(f"R4 old codes remain: {name}")
        if table not in READ_ONLY_LEDGERS and stray_old_rows(conn, table, columns):
            raise RuntimeError(f"R4 old codes remain in a code column: {name}")
        want = before["incheon_total"]
        if table == "land_transactions":
            want -= land_plan["delete_duplicate"] + land_plan["delete_internal_overlap"]
        elif table == LINK_TABLE:
            want -= land_plan["links"]["delete"] + land_plan["links"]["delete_adopt"]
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
        # 이 작업과 무관한 기존 고아 link가 있으므로 0이 아니라 '전 − 주인을 찾은 link'와 같은지 본다.
        # 새 hash의 고아 link는 옛 link가 없는 이동 행에도 주인이 생길 수 있어 둘을 함께 센다.
        expect(
            link_orphans(conn),
            baseline_db["link_orphans"] - land_plan["orphan_links_adopted"],
            "R4 orphan links",
        )
        mismatch = one(
            conn,
            f"SELECT count(*) FROM reg002_link_plan p JOIN {LINK_TABLE} l ON l.transaction_hash = p.new_hash "
            "LEFT JOIN land_transactions t ON t.transaction_hash = l.transaction_hash "
            f"WHERE p.action <> 'delete' AND l.{LINK_CODE} IS DISTINCT FROM t.beopjungri_code",
        )[0]
        expect(int(mismatch), 0, "R4 link code differs from ledger")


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
    *, master_path: Path, manifest: Path, baseline: Path, timeout_ms: int, verify_sha: bool
) -> None:
    baseline_data = ensure_apply_guards(manifest, baseline, verify_sha=verify_sha)
    validate_mapping(parse_master(master_path))
    for dbname in DB_NAMES:
        conn = None
        try:
            conn = connect(dbname, read_only=False, timeout_ms=timeout_ms)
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
            print(f"COMMIT {dbname} {json.dumps(report, sort_keys=True)}", flush=True)
        except Exception as exc:
            if conn is not None and not conn.closed:
                conn.rollback()
            print(f"ROLLBACK {dbname} reason={type(exc).__name__}: {exc}", flush=True)
            raise
        finally:
            if conn is not None:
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
    parser.add_argument("--manifest", type=Path, default=DEFAULT_BACKUP_MANIFEST)
    parser.add_argument("--verify-sha", action="store_true", help="compare dump files with MANIFEST sha256")
    parser.add_argument("--master", type=Path, default=DEFAULT_MASTER)
    parser.add_argument("--timeout-ms", type=int, default=0)
    args = parser.parse_args(argv)
    if args.dry_run and (args.apply or args.baseline):
        parser.error("--dry-run cannot be combined with --apply or --baseline")
    if args.apply:
        apply_all(
            master_path=args.master,
            manifest=args.manifest,
            baseline=args.baseline or DEFAULT_BASELINE,
            timeout_ms=args.timeout_ms,
            verify_sha=args.verify_sha,
        )
        return 0
    if args.baseline and args.baseline.exists():
        parser.error(f"baseline already exists, refusing to overwrite: {args.baseline}")
    snapshot = collect_snapshot(
        master_path=args.master, timeout_ms=args.timeout_ms, checksums=bool(args.baseline)
    )
    if args.baseline:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        with args.baseline.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    print_report(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

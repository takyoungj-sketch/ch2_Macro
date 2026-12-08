#!/usr/bin/env python3
"""REG-001 화성 대장 정리용 안전한 조사/적용 스크립트.

기본 모드는 읽기 전용 dry-run이다. ``--baseline``도 읽기 전용이며
R3 기준값만 파일로 저장한다. ``--apply``는 이번 단계에서 실행하지 않는다.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
import sys
from typing import Any, Iterable

import psycopg2
from psycopg2 import sql

PIPELINE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PIPELINE_DIR.parent
DEFAULT_MASTER = REPO_ROOT / "data" / "region_codes" / "법정동코드 전체자료(260701).txt"
DEFAULT_BACKUP_MANIFEST = Path(r"D:\ch2\_db_backup\reg-001\MANIFEST.txt")
DEFAULT_BASELINE = Path(r"D:\ch2\_db_backup\reg-001\baseline_pre.json")
DB_NAMES = ("land_stats", "built_stats", "collective_stats", "rent_stats")
EFFECTIVE_FROM = date(2026, 7, 1)
REG001_MARKER = "reg001"

# SURVEY_2a §2. 능동은 아래 표에 포함하되 apply 시 주소로 두 코드 중 하나를
# 선택한다. 오산동의 새 코드는 조사 문서의 추정 대응을 그대로 보존한다.
OLD_DONGS: dict[str, tuple[str, str]] = {
    "4159011600": ("진안동", "4159510100"),
    "4159011700": ("병점동", "4159510200"),
    "4159011800": ("능동", "SPLIT"),
    "4159011900": ("기산동", "4159510400"),
    "4159012000": ("반월동", "4159510500"),
    "4159012100": ("반정동", "4159510600"),
    "4159012200": ("황계동", "4159510700"),
    "4159012300": ("배양동", "4159310100"),
    "4159012400": ("기안동", "4159310200"),
    "4159012500": ("송산동", "4159510800"),
    "4159012600": ("안녕동", "4159510900"),
    "4159012700": ("반송동", "4159710200"),
    "4159012800": ("석우동", "4159710300"),
    "4159012900": ("오산동", "4159711500"),
    "4159013000": ("청계동", "4159710500"),
    "4159013100": ("영천동", "4159710600"),
    "4159013200": ("중동", "4159710700"),
    "4159013300": ("신동", "4159710800"),
    "4159013400": ("목동", "4159710900"),
    "4159013500": ("산척동", "4159711000"),
    "4159013600": ("장지동", "4159711100"),
    "4159013700": ("송동", "4159711200"),
    "4159013800": ("방교동", "4159711300"),
    "4159013900": ("금곡동", "4159711400"),
    "4159014000": ("새솔동", "4159110100"),
}
NEW_CODES = {
    "4159110100",
    "4159510100", "4159510200", "4159510300", "4159510400",
    "4159510500", "4159510600", "4159510700", "4159510800",
    "4159510900",
    "4159710100", "4159710200", "4159710300",
    "4159710500", "4159710600", "4159710700", "4159710800",
    "4159710900", "4159711000", "4159711100", "4159711200",
    "4159711300", "4159711400", "4159711500",
    "4159310100", "4159310200",
}
ONE_TO_ONE = {
    old: new for old, (_, new) in OLD_DONGS.items() if new != "SPLIT"
}
LEDGER_TABLES: dict[str, tuple[str, ...]] = {
    "land_stats": ("land_transactions",),
    "built_stats": ("built_transactions",),
    "collective_stats": (
        "collective_transactions",
        "collective_commercial_transactions",
    ),
    "rent_stats": ("rent_transactions",),
}
CODE_COLUMNS = (
    "sido_code",
    "sigungu_code",
    "eupmyeondong_code",
    "beopjungri_code",
)


@dataclass(frozen=True)
class MasterCode:
    code: str
    sido_code: str
    sido_name: str
    sigungu_code: str
    sigungu_name: str
    eupmyeondong_code: str
    eupmyeondong_name: str
    beopjungri_name: str
    status: str


def parse_master(path: Path) -> dict[str, MasterCode]:
    records: dict[str, MasterCode] = {}
    for raw in path.read_bytes().decode("cp949", errors="replace").splitlines():
        parts = raw.split("\t")
        if len(parts) < 3:
            continue
        code, name, status = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if len(code) != 10:
            continue
        tokens = name.split()
        sido_name = tokens[0] if tokens else ""
        sigungu_name = ""
        rest: list[str] = []
        if len(tokens) >= 3 and (
            tokens[2].endswith("구")
            or (tokens[2].endswith("군") and not tokens[2].endswith("면"))
        ):
            sigungu_name = f"{tokens[1]} {tokens[2]}"
            rest = tokens[3:]
        elif len(tokens) >= 2:
            sigungu_name = tokens[1]
            rest = tokens[2:]
        eup_name = rest[0] if rest else ""
        leaf_name = rest[1] if len(rest) >= 2 else eup_name
        records[code] = MasterCode(
            code=code,
            sido_code=code[:2],
            sido_name=sido_name,
            sigungu_code=code[:5],
            sigungu_name=sigungu_name,
            eupmyeondong_code=code[:8],
            eupmyeondong_name=eup_name,
            beopjungri_name=leaf_name,
            status=status,
        )
    return records


def validate_mapping(master: dict[str, MasterCode]) -> None:
    missing = sorted(code for code in NEW_CODES if code not in master)
    not_existing = sorted(
        code for code in NEW_CODES if code in master and master[code].status != "존재"
    )
    if missing or not_existing:
        raise RuntimeError(
            f"master target validation failed: missing={missing}, not_existing={not_existing}"
        )
    name_mismatches = [
        f"{old}:{name}!={master[new].beopjungri_name}"
        for old, (name, new) in OLD_DONGS.items()
        if (
            new != "SPLIT"
            and old != "4159012900"
            and master[new].beopjungri_name != name
        )
    ]
    if name_mismatches:
        raise RuntimeError(f"master name validation failed: {name_mismatches}")


def connect(
    dbname: str,
    *,
    read_only: bool,
    timeout_ms: int,
    user: str | None = None,
) -> psycopg2.extensions.connection:
    selected_user = user or (
        os.environ.get("CH2_REG001_APPLY_USER", "postgres")
        if not read_only
        else os.environ.get("CH2_REG001_READ_USER", "ch2_ro")
    )
    options = (
        f"-c default_transaction_read_only={'on' if read_only else 'off'} "
        f"-c statement_timeout={timeout_ms}"
    )
    kwargs: dict[str, Any] = {
        "host": os.environ.get("CH2_REG001_DB_HOST", "localhost"),
        "port": int(os.environ.get("CH2_REG001_DB_PORT", "5432")),
        "dbname": dbname,
        "user": selected_user,
        "connect_timeout": 10,
        "options": options,
    }
    password = os.environ.get("CH2_REG001_DB_PASSWORD")
    if password:
        kwargs["password"] = password
    return psycopg2.connect(**kwargs)


def begin(conn: psycopg2.extensions.connection, read_only: bool) -> None:
    with conn.cursor() as cur:
        cur.execute("BEGIN READ ONLY" if read_only else "BEGIN")
        cur.execute("SHOW transaction_read_only")
        if cur.fetchone()[0] != ("on" if read_only else "off"):
            raise RuntimeError("transaction_read_only guard failed")


def table_columns(conn: psycopg2.extensions.connection, table: str) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            """,
            (table,),
        )
        return {row[0] for row in cur.fetchall()}


def present_code_columns(columns: set[str]) -> list[str]:
    return [column for column in CODE_COLUMNS if column in columns]


def address_sql(columns: set[str]) -> sql.Composed | None:
    address_columns = [sql.Identifier(f"addr{i}") for i in range(1, 6) if f"addr{i}" in columns]
    if not address_columns:
        return None
    return sql.SQL("concat_ws(' ', ") + sql.SQL(", ").join(address_columns) + sql.SQL(")")


def split_label_condition(
    table_alias: str,
    table: str,
    columns: set[str],
    label: str,
) -> sql.Composed | None:
    if table == "land_transactions" and "raw_id" in columns:
        return sql.SQL(
            "EXISTS (SELECT 1 FROM land_transactions_raw raw "
            "WHERE raw.id = {alias}.raw_id "
            "AND coalesce(raw.raw_data->>'sigungu_name', '') ILIKE {label})"
        ).format(alias=sql.Identifier(table_alias), label=sql.Literal(f"%{label}%"))
    addr = address_sql(columns)
    if addr is None:
        return None
    return sql.SQL("{addr} ILIKE {label}").format(
        addr=addr, label=sql.Literal(f"%{label}%")
    )


def code_filter(alias: str = "t") -> sql.Composed:
    return sql.SQL("btrim({alias}.beopjungri_code::text) LIKE '4159%'").format(
        alias=sql.Identifier(alias)
    )


def target_code_for_label(code: str, label: str | None) -> str | None:
    if code != "4159011800":
        return ONE_TO_ONE.get(code)
    if label == "병점":
        return "4159510300"
    if label == "동탄":
        return "4159710100"
    return None


def fetch_land_hash_collisions(
    conn: psycopg2.extensions.connection,
    *,
    timeout_ms: int,
) -> dict[str, int]:
    """새 지역 코드 hash를 transaction_hash.py로 재계산하고 충돌을 센다."""
    with conn.cursor() as cur:
        cur.execute("SELECT transaction_hash FROM land_transactions")
        existing = Counter(str(row[0]).strip() for row in cur.fetchall())
        cur.execute(
            """
            SELECT t.id, t.transaction_hash, btrim(t.beopjungri_code::text),
                   t.contract_year, t.contract_month, t.contract_date,
                   t.lot_display, t.area_sqm, t.total_price_10k, t.is_cancelled,
                   coalesce(raw.raw_data->>'sigungu_name', '')
            FROM land_transactions t
            LEFT JOIN land_transactions_raw raw ON raw.id = t.raw_id
            WHERE btrim(t.beopjungri_code::text) LIKE '415901%'
            """
        )
        affected = cur.fetchall()

    new_hashes: Counter[str] = Counter()
    changed = 0
    for (
        _id,
        _old_hash,
        old_code,
        year,
        month,
        contract_date,
        lot_display,
        area_sqm,
        total_price,
        is_cancelled,
        sigungu_name,
    ) in affected:
        label = "병점" if "병점" in sigungu_name else "동탄" if "동탄" in sigungu_name else None
        new_code = target_code_for_label(old_code, label)
        if not new_code:
            continue
        changed += 1
        new_hashes[
            land_hash_for_row(
                {
                    "beopjungri_code": new_code,
                    "contract_year": year,
                    "contract_month": month,
                    "contract_date": contract_date,
                    "lot_display": lot_display,
                    "area_sqm": area_sqm,
                    "total_price_10k": total_price,
                    "is_cancelled": is_cancelled,
                }
            )
        ] += 1

    excess_existing = sum(
        max(existing[digest] - count, 0)
        for digest, count in new_hashes.items()
    )
    internal_excess = sum(max(count - 1, 0) for count in new_hashes.values())
    return {
        "land_rows_with_new_hash": changed,
        "land_new_hash_external_collision_rows": excess_existing,
        "land_new_hash_internal_duplicate_excess": internal_excess,
    }


def land_hash_for_row(row: dict[str, Any]) -> str:
    """Use the exact shared loader/rehash function, never a second formula."""
    sys.path.insert(0, str(PIPELINE_DIR))
    from transaction_hash import hash_from_series

    return hash_from_series(row)


def ledger_metrics(
    conn: psycopg2.extensions.connection,
    table: str,
    columns: set[str],
) -> dict[str, Any]:
    if "beopjungri_code" not in columns:
        raise RuntimeError(f"{table} has no beopjungri_code")
    ident = sql.Identifier(table)
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL(
                """
                SELECT count(*) FILTER (WHERE btrim(beopjungri_code::text) LIKE '4159%'),
                       count(*) FILTER (WHERE btrim(beopjungri_code::text) LIKE '415901%'),
                       count(*) FILTER (
                         WHERE btrim(beopjungri_code::text) NOT LIKE '4159%'
                            OR beopjungri_code IS NULL
                       ),
                       coalesce(sum(hashtext(id::text || '|' ||
                         coalesce(btrim(beopjungri_code::text), ''))::bigint)
                         FILTER (WHERE btrim(beopjungri_code::text) NOT LIKE '4159%'
                            OR beopjungri_code IS NULL), 0)
                FROM {table}
                """
            ).format(table=ident)
        )
        total_hwaseong, old_dong, outside_count, outside_sum = cur.fetchone()
        cur.execute(
            sql.SQL(
                """
                SELECT btrim(beopjungri_code::text), count(*)
                FROM {table}
                WHERE btrim(beopjungri_code::text) LIKE '4159%'
                GROUP BY 1
                ORDER BY 1
                """
            ).format(table=ident)
        )
        code_counts = {code: count for code, count in cur.fetchall()}
        result: dict[str, Any] = {
            "table": table,
            "hwaseong_total": int(total_hwaseong),
            "old_41590_dong": int(old_dong),
            "outside_count": int(outside_count),
            "outside_checksum_sum_hashtext": int(outside_sum),
            "code_counts": code_counts,
        }
        if table == "land_transactions" and "transaction_hash" in columns:
            cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_indexes
                    WHERE schemaname='public'
                      AND tablename='land_transactions'
                      AND indexdef ILIKE '%CREATE UNIQUE INDEX%'
                      AND indexdef ILIKE '%transaction_hash%'
                )
                """
            )
            unique_hash_index = bool(cur.fetchone()[0])
            if unique_hash_index:
                result["hash_duplicate_excess"] = 0
                result["hash_duplicate_proof"] = "uix_land_tx_hash"
            else:
                cur.execute(
                    sql.SQL(
                        "SELECT count(*) - count(DISTINCT transaction_hash) FROM {table}"
                    ).format(table=ident)
                )
                result["hash_duplicate_excess"] = int(cur.fetchone()[0])
        return result


def change_counts(
    conn: psycopg2.extensions.connection,
    table: str,
    columns: set[str],
) -> dict[str, Any]:
    ident = sql.Identifier(table)
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL(
                "SELECT count(*) FROM {table} WHERE btrim(beopjungri_code::text) = ANY(%s)"
            ).format(table=ident),
            (list(ONE_TO_ONE),),
        )
        one_to_one = int(cur.fetchone()[0])
        split: dict[str, int | None] = {"byeongjeom": None, "dongtan": None, "unlabelled": None}
        conditions = {
            "byeongjeom": split_label_condition("t", table, columns, "병점"),
            "dongtan": split_label_condition("t", table, columns, "동탄"),
        }
        if all(condition is not None for condition in conditions.values()):
            for label, condition in conditions.items():
                cur.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {table} t "
                        "WHERE btrim(t.beopjungri_code::text) = '4159011800' "
                        "AND {condition}"
                    ).format(table=ident, condition=condition),
                )
                split[label] = int(cur.fetchone()[0])
            cur.execute(
                sql.SQL(
                    "SELECT count(*) FROM {table} t "
                    "WHERE btrim(t.beopjungri_code::text) = '4159011800' "
                    "AND NOT ({byeongjeom}) AND NOT ({dongtan})"
                ).format(
                    table=ident,
                    byeongjeom=conditions["byeongjeom"],
                    dongtan=conditions["dongtan"],
                )
            )
            split["unlabelled"] = int(cur.fetchone()[0])
        return {
            "table": table,
            "code_columns": present_code_columns(columns),
            "one_to_one_rows": one_to_one,
            "active_4159011800_split": split,
            "mapping_notes_column": "mapping_notes" in columns,
            "raw_source_code_column": (
                "land_transactions_raw.raw_data->sigungu_name"
                if table == "land_transactions"
                else None
            ),
        }


def collect_snapshot(
    *,
    master_path: Path,
    timeout_ms: int,
    read_user: str | None = None,
) -> dict[str, Any]:
    master = parse_master(master_path)
    validate_mapping(master)
    snapshot: dict[str, Any] = {
        "master": str(master_path),
        "new_codes": sorted(NEW_CODES),
        "old_dongs": OLD_DONGS,
        "databases": {},
    }
    for dbname in DB_NAMES:
        conn = connect(dbname, read_only=True, timeout_ms=timeout_ms, user=read_user)
        try:
            begin(conn, read_only=True)
            db_result: dict[str, Any] = {"tables": {}, "region_code_columns": {}}
            for table in LEDGER_TABLES[dbname]:
                columns = table_columns(conn, table)
                db_result["region_code_columns"][table] = present_code_columns(columns)
                db_result["tables"][table] = {
                    "metrics": ledger_metrics(conn, table, columns),
                    "changes": change_counts(conn, table, columns),
                }
            if dbname == "land_stats":
                db_result["land_hash_check"] = fetch_land_hash_collisions(
                    conn, timeout_ms=timeout_ms
                )
            snapshot["databases"][dbname] = db_result
            conn.rollback()
        finally:
            conn.close()
    return snapshot


def table_list(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for dbname, db in snapshot["databases"].items():
        for table, entry in db["tables"].items():
            metrics = entry["metrics"]
            changes = entry["changes"]
            split = changes["active_4159011800_split"]
            rows.append(
                {
                    "db": dbname,
                    "table": table,
                    "old_41590_dong": metrics["old_41590_dong"],
                    "one_to_one": changes["one_to_one_rows"],
                    "byeongjeom": split["byeongjeom"],
                    "dongtan": split["dongtan"],
                    "unlabelled": split["unlabelled"],
                }
            )
    return rows


def print_report(snapshot: dict[str, Any]) -> None:
    print(json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True))
    print("\nDRY-RUN TABLE")
    print("db|table|old_41590_dong|one_to_one|byeongjeom|dongtan|unlabelled")
    for row in table_list(snapshot):
        print(
            "{db}|{table}|{old_41590_dong}|{one_to_one}|{byeongjeom}|{dongtan}|{unlabelled}".format(
                **row
            )
        )


def ensure_apply_guards(manifest: Path, baseline: Path) -> None:
    missing = [str(path) for path in (manifest, baseline) if not path.is_file()]
    if missing:
        raise RuntimeError(f"--apply requires existing MANIFEST.txt and baseline: {missing}")


def apply_region_codes(
    conn: psycopg2.extensions.connection,
    master: dict[str, MasterCode],
) -> None:
    with conn.cursor() as cur:
        for code in sorted(NEW_CODES):
            rec = master[code]
            cur.execute(
                """
                INSERT INTO region_codes (
                    sido_code, sido_name, sigungu_code, sigungu_name,
                    eupmyeondong_code, eupmyeondong_name,
                    beopjungri_code, beopjungri_name, is_active, updated_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,TRUE,NOW())
                ON CONFLICT (beopjungri_code) DO UPDATE SET
                    sido_name=EXCLUDED.sido_name,
                    sigungu_name=EXCLUDED.sigungu_name,
                    eupmyeondong_code=EXCLUDED.eupmyeondong_code,
                    eupmyeondong_name=EXCLUDED.eupmyeondong_name,
                    beopjungri_name=EXCLUDED.beopjungri_name,
                    is_active=TRUE,
                    updated_at=NOW()
                """,
                (
                    rec.sido_code,
                    rec.sido_name,
                    rec.sigungu_code,
                    rec.sigungu_name,
                    rec.eupmyeondong_code,
                    rec.eupmyeondong_name,
                    rec.code,
                    rec.beopjungri_name,
                ),
            )
        cur.execute(
            """
            UPDATE region_codes
            SET is_active=FALSE, updated_at=NOW()
            WHERE beopjungri_code = ANY(%s)
            """,
            (list(OLD_DONGS),),
        )
        if "region_code_history" in existing_tables(conn):
            for old, new in sorted(ONE_TO_ONE.items()):
                cur.execute(
                    """
                    INSERT INTO region_code_history (
                        from_code, to_code, change_type, effective_from, source_note
                    )
                    SELECT %s, %s, 'code_reissue', %s, %s
                    WHERE NOT EXISTS (
                        SELECT 1 FROM region_code_history
                        WHERE from_code=%s AND to_code=%s
                          AND change_type='code_reissue'
                    )
                    """,
                    (
                        old,
                        new,
                        EFFECTIVE_FROM,
                        "REG-001 2026-07 master; Cursor oneoff",
                        old,
                        new,
                    ),
                )


def existing_tables(conn: psycopg2.extensions.connection) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema='public'
            """
        )
        return {row[0] for row in cur.fetchall()}


def update_ledger(
    conn: psycopg2.extensions.connection,
    table: str,
    columns: set[str],
) -> None:
    code_col = sql.Identifier("beopjungri_code")
    case_parts: dict[str, list[sql.Composed]] = {column: [] for column in present_code_columns(columns)}
    params: list[Any] = []
    for old, new in sorted(ONE_TO_ONE.items()):
        targets = {
            "beopjungri_code": new,
            "eupmyeondong_code": new[:8],
            "sigungu_code": new[:5],
            "sido_code": new[:2],
        }
        for column, target in targets.items():
            if column in case_parts:
                case_parts[column].append(
                    sql.SQL("WHEN btrim({code_col}::text) = %s THEN %s").format(
                        code_col=code_col
                    )
                )
                params.extend([old, target])

    split_conditions = {
        "byeongjeom": split_label_condition("t", table, columns, "병점"),
        "dongtan": split_label_condition("t", table, columns, "동탄"),
    }
    for column, target_b, target_d in (
        ("beopjungri_code", "4159510300", "4159710100"),
        ("eupmyeondong_code", "41595103", "41597101"),
        ("sigungu_code", "41595", "41597"),
        ("sido_code", "41", "41"),
    ):
        if column not in case_parts or any(value is None for value in split_conditions.values()):
            continue
        case_parts[column].append(
            sql.SQL(
                "WHEN btrim({code_col}::text)='4159011800' AND {byeongjeom} THEN %s"
            ).format(code_col=code_col, byeongjeom=split_conditions["byeongjeom"])
        )
        params.append(target_b)
        case_parts[column].append(
            sql.SQL(
                "WHEN btrim({code_col}::text)='4159011800' AND {dongtan} THEN %s"
            ).format(code_col=code_col, dongtan=split_conditions["dongtan"])
        )
        params.append(target_d)

    if not case_parts or not any(case_parts.values()):
        return
    assignments = []
    for column, cases in case_parts.items():
        if not cases:
            continue
        assignments.append(
            sql.SQL("{column}=CASE {cases} ELSE {column} END").format(
                column=sql.Identifier(column),
                cases=sql.SQL(" ").join(cases),
            )
        )
    if "mapping_notes" in columns:
        assignments.append(
            sql.SQL(
                "mapping_notes=CASE "
                "WHEN mapping_notes IS NULL OR btrim(mapping_notes)='' THEN %s "
                "WHEN position(%s in mapping_notes)>0 THEN mapping_notes "
                "ELSE mapping_notes || '; ' || %s END"
            )
        )
        params.extend([REG001_MARKER, REG001_MARKER, REG001_MARKER])
    where = sql.SQL(
        "btrim(t.beopjungri_code::text) = ANY(%s) "
        "OR (btrim(t.beopjungri_code::text)='4159011800' "
        "AND ({byeongjeom} OR {dongtan}))"
    ).format(
        byeongjeom=split_conditions["byeongjeom"] or sql.SQL("FALSE"),
        dongtan=split_conditions["dongtan"] or sql.SQL("FALSE"),
    )
    params.append(list(ONE_TO_ONE))
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("UPDATE {table} AS t SET {assignments} WHERE {where}").format(
                table=sql.Identifier(table),
                assignments=sql.SQL(", ").join(assignments),
                where=where,
            ),
            params,
        )


def apply_all(
    *,
    master_path: Path,
    manifest: Path,
    baseline: Path,
    timeout_ms: int,
) -> None:
    ensure_apply_guards(manifest, baseline)
    master = parse_master(master_path)
    validate_mapping(master)
    baseline_data = json.loads(baseline.read_text(encoding="utf-8"))
    for dbname in DB_NAMES:
        conn = connect(dbname, read_only=False, timeout_ms=timeout_ms)
        try:
            begin(conn, read_only=False)
            apply_region_codes(conn, master)
            for table in LEDGER_TABLES[dbname]:
                update_ledger(conn, table, table_columns(conn, table))
            validate_after_apply(conn, dbname, baseline_data)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def validate_after_apply(
    conn: psycopg2.extensions.connection,
    dbname: str,
    baseline: dict[str, Any],
) -> None:
    """Validate R3 inside the same transaction before allowing COMMIT."""
    for table in LEDGER_TABLES[dbname]:
        columns = table_columns(conn, table)
        current = ledger_metrics(conn, table, columns)
        before = baseline["databases"][dbname]["tables"][table]["metrics"]
        for key in ("hwaseong_total", "outside_count", "outside_checksum_sum_hashtext"):
            if current[key] != before[key]:
                raise RuntimeError(
                    f"R3 invariant changed: {dbname}.{table}.{key} "
                    f"{before[key]} -> {current[key]}"
                )
        if current["old_41590_dong"] != 0:
            raise RuntimeError(
                f"R3 old 41590 dong rows remain: {dbname}.{table}="
                f"{current['old_41590_dong']}"
            )
        if "hash_duplicate_excess" in current and current["hash_duplicate_excess"] != 0:
            raise RuntimeError(
                f"R3 transaction hash duplicates remain: {dbname}.{table}="
                f"{current['hash_duplicate_excess']}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="read-only preview (default)")
    parser.add_argument("--baseline", type=Path, help="write a read-only R3 baseline JSON")
    parser.add_argument("--apply", action="store_true", help="apply guarded DB changes")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_BACKUP_MANIFEST)
    parser.add_argument("--master", type=Path, default=DEFAULT_MASTER)
    parser.add_argument("--timeout-ms", type=int, default=30000)
    parser.add_argument("--read-user", default=None)
    args = parser.parse_args(argv)
    if args.apply and (args.dry_run or args.baseline):
        parser.error("--apply cannot be combined with --dry-run or --baseline")
    if not args.master.is_file():
        raise SystemExit(f"master not found: {args.master}")
    if args.apply:
        apply_all(
            master_path=args.master,
            manifest=args.manifest,
            baseline=DEFAULT_BASELINE if args.baseline is None else args.baseline,
            timeout_ms=args.timeout_ms,
        )
        return 0

    snapshot = collect_snapshot(
        master_path=args.master,
        timeout_ms=args.timeout_ms,
        read_user=args.read_user,
    )
    if args.baseline:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    print_report(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""ZONE-001 토지 원장에 '기타'로 저장된 자연환경보전 거래를 '자보'로 정정(일회성).

적재 변환표에 "자연환경보전" 키가 없어 '기타'가 된 행만 고친다. 원천과 원장이 raw_id로 정확히
1:1이고, 원천 zone_type이 '자연환경보전'이며, 원장 zone_type이 '기타'인 행이 대상이다.
zone_type은 transaction_hash 재료가 아니므로 PK·hash·trait link는 그대로다.

모드
  (기본) dry-run      READ ONLY 트랜잭션(ch2_ro)에서 대상 수와 분포만 출력하고 ROLLBACK.
  --apply             --expect N(dry-run 대상 수) 필수, M4b MANIFEST 필요. 한 트랜잭션이며
                      보관 CSV를 먼저 쓰고, 검증이 하나라도 틀리면 ROLLBACK.
  --revert <CSV>      --sha256 <apply가 출력한 값> 필수. CSV의 행만 이전 값으로 되돌린다.

하지 않는 것: 원장에 연결되지 않은 원천, 원천 값이 다른 행, raw, 보정 규칙, 마트 재빌드.
접속·가드 관례는 pipeline/oneoff/reg003_land_dup.py(d4ff5564)를 따른다.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import csv
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterable
from urllib.parse import urlsplit

import psycopg2
from psycopg2.extras import execute_values

RAW_LABEL = "자연환경보전"
OLD_ZONE = "기타"
NEW_ZONE = "자보"
# 2026-12-12 ZONE-001 검수 때의 대상 수. 변환표를 고친 뒤로는 늘어날 수 없다.
MAX_TARGETS = 131_070

DEFAULT_DB_URL = "postgresql://localhost:5432/land_stats"
ALLOWED_HOSTS = {"localhost", "127.0.0.1"}
ALLOWED_PORT = 5432
DB_NAME = "land_stats"
READ_USER = "ch2_ro"
APPLY_USER = "postgres"

DEFAULT_MANIFEST = Path(r"D:\ch2\_db_backup\monthly-202612-m4b\MANIFEST.txt")
MANIFEST_HEADER = ["db", "bytes", "sha256", "pg_restore_list_items", "path"]
MANIFEST_DBS = ("land_stats", "built_stats", "collective_stats", "rent_stats")
DEFAULT_OUT_DIR = Path(r"D:\ch2\_agent_tmp\claude\monthly-202612\m5")
CSV_COLUMNS = ["id", "raw_id", "transaction_hash", "sigungu_code", "zone_type_before"]

LEDGER = "land_transactions"
RAW_TABLE = "land_transactions_raw"
LINK_TABLE = "land_transaction_trait_link"
RESOLVED_VIEW = "land_transactions_resolved"


class StopCondition(RuntimeError):
    """지시서의 멈춤 조건. 고치지 말고 보고한다."""


def expect(actual: int, expected: int, what: str) -> int:
    if actual != expected:
        raise RuntimeError(f"{what}: expected={expected} actual={actual}")
    return actual


# ---------------------------------------------------------------- 대상 선정(dry-run·apply 공용)
# raw에서 출발해 무대응을 남긴다. 표기 흔들림을 셀 수 있게 넓게 읽고, 대상 여부는 select_targets만 정한다.
CANDIDATE_SQL = f"""
WITH src AS MATERIALIZED (
    SELECT r.id, r.source_year, r.source_month, r.raw_data->>'zone_type' AS raw_zone
    FROM {RAW_TABLE} r
    WHERE r.raw_data->>'zone_type' LIKE '%자연%환경%보전%'
)
SELECT s.id, s.raw_zone, s.source_year, s.source_month,
       lt.id, lt.transaction_hash, lt.sigungu_code, lt.zone_type, lt.contract_year, lt.contract_month
FROM src s LEFT JOIN {LEDGER} lt ON lt.raw_id = s.id
ORDER BY s.id, lt.id
"""


@dataclass(frozen=True)
class Candidate:
    """원천 한 행과 그 원장 행 하나. 무대응 원천은 id가 None이다."""

    raw_id: int
    raw_zone: str | None
    source_year: int | None
    source_month: int | None
    id: int | None
    transaction_hash: str | None
    sigungu_code: str | None
    zone_type: str | None
    contract_year: int | None
    contract_month: int | None


@dataclass(frozen=True)
class Selection:
    targets: list[Candidate]
    raw_total: int  # 원천 값이 '자연환경보전'인 raw 수
    unmatched: int
    multiple: int
    one_to_one_by_zone: dict[str, int]  # 1:1 대응 원장의 현재 zone_type
    spelling_variants: dict[str, int]  # 공백을 없애면 같은데 trim만으로는 다른 표기(대상에서 빠짐)


def is_raw_label(value: str | None) -> bool:
    """clean.py와 같은 앞뒤 공백 처리(str.strip) 뒤 완전 일치."""
    return value is not None and value.strip() == RAW_LABEL


def select_targets(rows: Iterable[Candidate]) -> Selection:
    by_raw: dict[int, list[Candidate]] = {}
    variants: Counter[str] = Counter()
    for row in rows:
        if is_raw_label(row.raw_zone):
            by_raw.setdefault(row.raw_id, []).append(row)
        elif row.raw_zone is not None and re.sub(r"\s", "", row.raw_zone) == RAW_LABEL:
            variants[row.raw_zone] += 1
    targets, zones, unmatched, multiple = [], Counter(), 0, 0
    for matches in by_raw.values():
        if len(matches) > 1:
            multiple += 1
        elif matches[0].id is None:
            unmatched += 1
        else:
            row = matches[0]
            zones[row.zone_type or "(NULL)"] += 1
            if row.zone_type == OLD_ZONE:
                targets.append(row)
    return Selection(targets, len(by_raw), unmatched, multiple, dict(zones), dict(variants))


def check_targets(targets: list[Candidate]) -> None:
    """선정 결과를 따로 한 번 더 본다. 하나라도 어긋나면 멈춘다."""
    if any(not is_raw_label(t.raw_zone) for t in targets):
        raise StopCondition(f"원천 값이 {RAW_LABEL!r}이 아닌 행이 대상에 있음")
    if any(t.id is None or t.zone_type != OLD_ZONE for t in targets):
        raise StopCondition(f"원장 값이 {OLD_ZONE!r}가 아닌 행이 대상에 있음")
    if len({t.raw_id for t in targets}) != len(targets) or len({t.id for t in targets}) != len(targets):
        raise StopCondition("대상의 raw와 원장이 1:1이 아님")


def count_problem(n: int) -> str | None:
    if n == 0:
        return "대상이 0건(적용을 마친 뒤라면 정상)"
    if n > MAX_TARGETS:
        return f"대상 {n}건이 12-12 기준 {MAX_TARGETS}건보다 많음"
    return None


# ---------------------------------------------------------------- 가드
def parse_db_url(url: str) -> tuple[str, int]:
    """허용 주소만 받는다. 비밀번호가 새지 않게 URL 자체는 오류에 싣지 않는다."""
    parts = urlsplit(url)
    if parts.password is not None or re.search(r"password", parts.query, re.IGNORECASE):
        raise RuntimeError("refusing a database URL with a password; use pgpass")
    if parts.username is not None or parts.query or parts.fragment:
        raise RuntimeError("database URL may contain only host, port and database name")
    if parts.scheme not in {"postgresql", "postgres"}:
        raise RuntimeError("database URL must start with postgresql://")
    if parts.hostname not in ALLOWED_HOSTS:
        raise RuntimeError(f"refusing non-local database host: {parts.hostname}")
    port = parts.port or 5432
    if port != ALLOWED_PORT:
        raise RuntimeError(f"refusing database port: {port}")
    if parts.path != f"/{DB_NAME}":
        raise RuntimeError(f"refusing database other than {DB_NAME}")
    return parts.hostname, port


def check_environment() -> None:
    for name in ("PGPASSWORD", "PGHOSTADDR", "PGSERVICE"):
        if os.environ.get(name):
            raise RuntimeError(f"refusing {name} environment override")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(manifest: Path) -> None:
    """M1·M4b 형식: db|bytes|sha256|pg_restore_list_items|path, DB 4개 한 줄씩. 덤프 크기까지 본다."""
    if not manifest.is_file():
        raise RuntimeError(f"--apply requires an existing MANIFEST: {manifest}")
    lines = manifest.read_text(encoding="utf-8-sig").splitlines()
    if not lines or lines[0].split("|") != MANIFEST_HEADER:
        raise RuntimeError("MANIFEST header is invalid")
    rows = [line.split("|") for line in lines[1:] if line.strip()]
    if any(len(r) != 5 for r in rows) or sorted(r[0] for r in rows) != sorted(MANIFEST_DBS):
        raise RuntimeError(f"MANIFEST must contain exactly one row per database: {MANIFEST_DBS}")
    for dbname, size_text, digest, items, dump_path in rows:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise RuntimeError(f"MANIFEST sha256 is invalid: {dbname}")
        if not size_text.isdigit() or not items.isdigit() or int(items) == 0:
            raise RuntimeError(f"MANIFEST metadata is invalid: {dbname}")
        path = Path(dump_path)
        if not path.is_file():
            raise RuntimeError(f"MANIFEST dump is missing: {path}")
        if path.stat().st_size != int(size_text):
            raise RuntimeError(f"MANIFEST size mismatch: {path}")


# ---------------------------------------------------------------- 보관 CSV
def write_archive(path: Path, targets: list[Candidate]) -> str:
    """되돌리기용 목록을 새 파일로만 쓰고, 다시 읽어 같은지 본 뒤 sha256을 돌려준다."""
    rows = [(t.id, t.raw_id, t.transaction_hash, t.sigungu_code, t.zone_type) for t in targets]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        writer.writerows(rows)
        stream.flush()
        os.fsync(stream.fileno())
    digest = file_sha256(path)
    if read_archive(path, digest) != rows:
        raise RuntimeError("archive CSV differs from the target list")
    return digest


def read_archive(path: Path, sha256: str) -> list[tuple[int, int, str, str, str]]:
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != sha256.strip().lower():
        raise RuntimeError("archive CSV sha256 mismatch")
    lines = list(csv.reader(io.StringIO(content.decode("utf-8"), newline="")))
    if not lines or lines[0] != CSV_COLUMNS or any(len(r) != len(CSV_COLUMNS) for r in lines):
        raise RuntimeError("archive CSV format is invalid")
    rows = [(int(r[0]), int(r[1]), r[2], r[3], r[4]) for r in lines[1:]]
    if not rows or len({r[0] for r in rows}) != len(rows):
        raise RuntimeError("archive CSV is empty or has duplicate ids")
    if any(r[4] != OLD_ZONE for r in rows):
        raise RuntimeError(f"archive CSV has a previous value other than {OLD_ZONE!r}")
    return rows


# ---------------------------------------------------------------- 접속·공용 조회
def connect(url: str, *, read_only: bool, timeout_ms: int):
    check_environment()
    host, port = parse_db_url(url)
    conn = psycopg2.connect(
        host=host,
        port=port,
        dbname=DB_NAME,
        user=READ_USER if read_only else APPLY_USER,
        connect_timeout=10,
        application_name="zone001_ro" if read_only else "zone001_apply",
        options=(
            f"-c default_transaction_read_only={'on' if read_only else 'off'} "
            f"-c statement_timeout={timeout_ms} -c work_mem=256MB -c timezone=UTC"
        ),
    )
    conn.set_client_encoding("UTF8")
    return conn


def begin(conn, *, read_only: bool) -> None:
    # 읽기는 여러 조회가 같은 시점을 보게, 쓰기는 잠금 뒤 최신 상태를 보게 한다.
    conn.set_session(
        isolation_level="REPEATABLE READ" if read_only else "READ COMMITTED",
        readonly=read_only,
        autocommit=False,
    )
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


def fetch_selection(conn) -> Selection:
    selection = select_targets(Candidate(*row) for row in rows_of(conn, CANDIDATE_SQL))
    check_targets(selection.targets)
    return selection


def ledger_state(conn) -> dict[str, Any]:
    """행 수가 바뀌면 안 되는 것과 zone_type 분포."""
    zones = {
        "(NULL)" if z is None else str(z): int(n)
        for z, n in rows_of(conn, f"SELECT zone_type, count(*) FROM {LEDGER} GROUP BY 1")
    }
    links = int(one(conn, f"SELECT count(*) FROM {LINK_TABLE}")[0])
    return {"rows": sum(zones.values()), "links": links, "zones": zones}


# ---------------------------------------------------------------- dry-run
def ym(year: int | None, month: int | None) -> str:
    return f"{year or 0:04d}-{month or 0:02d}"


def collect_report(conn) -> dict[str, Any]:
    selection = fetch_selection(conn)
    targets = selection.targets
    state = ledger_state(conn)
    # 뷰가 실제로 규칙을 적용한 행만 센다. 규칙 조건을 여기서 다시 쓰지 않는다.
    rules = rows_of(
        conn,
        f"SELECT zone_correction_rule_id, zone_type_resolved, count(*) FROM {RESOLVED_VIEW} "
        "WHERE id = ANY(%s::bigint[]) AND zone_correction_rule_id IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2",
        ([t.id for t in targets],),
    )
    triggers = rows_of(
        conn,
        "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal ORDER BY 1",
        (f"public.{LEDGER}",),
    )
    return {
        "targets": len(targets),
        "problem": count_problem(len(targets)),
        "diff_from_20261212": len(targets) - MAX_TARGETS,
        "raw_total": selection.raw_total,
        "raw_unmatched": selection.unmatched,
        "raw_multiple": selection.multiple,
        "one_to_one_by_ledger_zone": selection.one_to_one_by_zone,
        "spelling_variants_not_selected": selection.spelling_variants,
        "ledger_rows": state["rows"],
        "trait_links": state["links"],
        "ledger_old_zone": state["zones"].get(OLD_ZONE, 0),
        "ledger_new_zone": state["zones"].get(NEW_ZONE, 0),
        "active_rule_overlap": sum(int(n) for _rule, _zone, n in rules),
        "active_rule_overlap_by_rule": [[int(r), str(z), int(n)] for r, z, n in rules],
        "ledger_triggers": [r[0] for r in triggers],
        "sigungu_top20": Counter(str(t.sigungu_code) for t in targets).most_common(20),
        "source_months": sorted(Counter(ym(t.source_year, t.source_month) for t in targets).items()),
        "sample": [[t.id, t.raw_id, t.sigungu_code, ym(t.contract_year, t.contract_month)] for t in targets[:5]],
    }


def print_report(report: dict[str, Any]) -> None:
    print("DRY-RUN land_stats (READ ONLY)")
    for key, value in report.items():
        print(f"  {key}: {json.dumps(value, ensure_ascii=False)}")


def dry_run(url: str, *, timeout_ms: int) -> int:
    conn = connect(url, read_only=True, timeout_ms=timeout_ms)
    try:
        begin(conn, read_only=True)
        report = collect_report(conn)
        conn.rollback()
    finally:
        conn.close()
    print_report(report)
    if report["problem"]:
        print(f"STOP {report['problem']}")
        return 2
    return 0


# ---------------------------------------------------------------- apply·revert 공용
PLAN_SQL = (
    "CREATE TEMP TABLE zone001_plan (id bigint PRIMARY KEY, raw_id bigint NOT NULL, "
    "transaction_hash char(64) NOT NULL) ON COMMIT DROP"
)
# 대상 행의 zone_type 말고 모든 열. 적용 뒤 그대로인지 본다(hash·지역 코드·raw_id 포함).
KEPT_SQL = (
    "CREATE TEMP TABLE zone001_kept ON COMMIT DROP AS "
    f"SELECT t.id, md5((to_jsonb(t) - 'zone_type')::text) AS kept FROM {LEDGER} t JOIN zone001_plan p USING (id)"
)
UPDATE_SQL = (
    f"UPDATE {LEDGER} t SET zone_type = %s FROM zone001_plan p "
    "WHERE t.id = p.id AND t.raw_id = p.raw_id AND t.transaction_hash = p.transaction_hash AND t.zone_type = %s"
)


def change_zone(conn, plan: list[tuple[int, int, str]], *, before: str, after: str) -> dict[str, Any]:
    """plan의 (id, raw_id, hash) 행만 before → after. 다른 것이 하나라도 바뀌면 예외."""
    n = len(plan)
    execute(conn, PLAN_SQL)
    with conn.cursor() as cur:
        execute_values(cur, "INSERT INTO zone001_plan VALUES %s", plan, page_size=5000)
    execute(conn, "ANALYZE zone001_plan")
    expect(execute(conn, KEPT_SQL), n, "대상 행")
    old = ledger_state(conn)
    expect(execute(conn, UPDATE_SQL, (after, before)), n, "바뀐 행")
    new = ledger_state(conn)

    expect(new["rows"], old["rows"], "원장 전체 행")
    expect(new["links"], old["links"], "trait link 행")
    want = Counter(old["zones"])
    want[before] -= n
    want[after] += n
    if +want != Counter(new["zones"]):
        raise RuntimeError(f"zone_type 분포가 예상과 다름: {old['zones']} -> {new['zones']}")
    same = one(
        conn,
        f"SELECT count(*) FROM zone001_kept k JOIN {LEDGER} t USING (id) "
        "WHERE t.zone_type = %s AND md5((to_jsonb(t) - 'zone_type')::text) = k.kept",
        (after,),
    )[0]
    expect(int(same), n, "zone_type 말고 그대로인 대상 행")
    return {
        "updated": n, "ledger_rows": new["rows"], "trait_links": new["links"],
        before: [old["zones"].get(before, 0), new["zones"].get(before, 0)],
        after: [old["zones"].get(after, 0), new["zones"].get(after, 0)],
    }


def lock_tables(conn) -> None:
    """선정과 변경 사이에 다른 쓰기가 끼어들지 못하게 한다(읽기는 허용)."""
    execute(conn, "SET LOCAL lock_timeout = '30s'")
    execute(conn, f"LOCK TABLE {LEDGER}, {RAW_TABLE}, {LINK_TABLE} IN SHARE ROW EXCLUSIVE MODE")


def apply_fix(url: str, *, expected: int, manifest: Path, out_dir: Path, timeout_ms: int) -> int:
    validate_manifest(manifest)
    print(f"MANIFEST {manifest}", flush=True)
    archive = out_dir / f"zone001_before_{datetime.now():%Y%m%d_%H%M%S}.csv"
    conn = connect(url, read_only=False, timeout_ms=timeout_ms)
    try:
        try:
            begin(conn, read_only=False)
            lock_tables(conn)
            targets = fetch_selection(conn).targets
            expect(len(targets), expected, "대상 수(--expect)")
            if problem := count_problem(len(targets)):
                raise StopCondition(problem)
            digest = write_archive(archive, targets)
            print(f"ARCHIVE {archive} rows={len(targets)} sha256={digest}", flush=True)
            plan = [(t.id, t.raw_id, t.transaction_hash) for t in targets]
            report = change_zone(conn, plan, before=OLD_ZONE, after=NEW_ZONE)
            conn.commit()
        except Exception as exc:
            if not conn.closed:
                conn.rollback()
            print(f"ROLLBACK {DB_NAME} reason={type(exc).__name__}: {exc}", flush=True)
            raise
        print(f"COMMIT {DB_NAME} {json.dumps(report, ensure_ascii=False)}", flush=True)
        begin(conn, read_only=True)
        left = len(fetch_selection(conn).targets)
        conn.rollback()
    finally:
        conn.close()
    print(f"RECHECK remaining={left} (0이어야 함)", flush=True)
    return 0 if left == 0 else 2


def revert_fix(url: str, *, archive: Path, sha256: str, timeout_ms: int) -> int:
    rows = read_archive(archive, sha256)
    conn = connect(url, read_only=False, timeout_ms=timeout_ms)
    try:
        begin(conn, read_only=False)
        lock_tables(conn)
        plan = [(r[0], r[1], r[2]) for r in rows]
        report = change_zone(conn, plan, before=NEW_ZONE, after=OLD_ZONE)
        conn.commit()
    except Exception as exc:
        if not conn.closed:
            conn.rollback()
        print(f"ROLLBACK {DB_NAME} reason={type(exc).__name__}: {exc}", flush=True)
        raise
    finally:
        conn.close()
    print(f"REVERTED {DB_NAME} {json.dumps(report, ensure_ascii=False)}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="apply guarded DB changes")
    mode.add_argument("--revert", type=Path, metavar="CSV", help="restore the rows in this archive CSV")
    parser.add_argument("--expect", type=int, help="target count from the dry-run; required with --apply")
    parser.add_argument("--sha256", help="archive CSV sha256; required with --revert")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="folder for the archive CSV")
    parser.add_argument("--db-url", default=DEFAULT_DB_URL, help="local land_stats only, without user or password")
    parser.add_argument("--timeout-ms", type=int, default=0)
    args = parser.parse_args(argv)
    if args.apply != (args.expect is not None):
        parser.error("--apply and --expect N must be used together")
    if bool(args.revert) != bool(args.sha256):
        parser.error("--revert and --sha256 must be used together")
    if args.apply:
        return apply_fix(
            args.db_url, expected=args.expect, manifest=args.manifest,
            out_dir=args.out_dir, timeout_ms=args.timeout_ms,
        )
    if args.revert:
        return revert_fix(args.db_url, archive=args.revert, sha256=args.sha256, timeout_ms=args.timeout_ms)
    return dry_run(args.db_url, timeout_ms=args.timeout_ms)


if __name__ == "__main__":
    raise SystemExit(main())

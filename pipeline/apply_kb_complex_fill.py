# -*- coding: utf-8 -*-
"""검토된 완료만 집합 아파트 속성 표(202607 판)의 빈칸에 넣는다. 로컬 collective_stats 전용.

주차는 총대수와 세대당 주차가 둘 다 비어 있을 때만.
시공사는 builder_raw가 비어 있을 때만. 기업집단과 정규화는 쓰지 않는다.
보류·대기·속성 행이 없는 단지는 건너뛴다.

모드(하나를 꼭 골라야 한다)
  --dry-run         READ ONLY 트랜잭션(ch2_ro)에서 같은 판정만 하고 수를 출력한다.
  --apply           --expect-rows N(dry-run의 changed_rows)과 --out-dir 필수. 이전 값과 넣은 값을
                    보관 CSV로 먼저 쓰고, 실제로 바뀐 행이 N이 아니면 ROLLBACK.
  --revert <CSV>    --sha256 <apply가 출력한 값> 필수. 지금 값이 그때 넣은 값과 하나라도 다르면
                    전부 ROLLBACK, 모두 같으면 이전 값으로 되돌린다.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import re
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import urlsplit

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
FILL = ROOT / "docs" / "lab" / "naver_complex_fill"
FILES = [
    FILL / "1단계_명단.csv",
    FILL / "2단계_명단.csv",
    FILL / "3단계_명단.csv",
    FILL / "4단계_명단.csv",
]
Q = Decimal("0.001")
BUILDER_MAX = 200
# 바뀔 행의 상한. 12-12 미리보기 7,082에, 12-14 집합 적재로 속성 행이 새로 생긴 완료 키 10을 더했다(T 승인).
PREVIEW_ROWS = 7092

DEFAULT_DB_URL = "postgresql://localhost:5432/collective_stats"
ALLOWED_HOSTS = {"localhost", "127.0.0.1"}
ALLOWED_PORT = 5432
DB_NAME = "collective_stats"
READ_USER = "ch2_ro"
APPLY_USER = "postgres"

TABLE = "collective_building_attributes"
SCOPE = "asset_type = 'apartment' AND snapshot_ym = '202607'"
# 되돌릴 때 보는 네 칸. 순서는 State 튜플과 같다.
STATE_COLUMNS = ("parking_total", "parking_per_household", "builder_raw", "attr_quality_flags")
CSV_COLUMNS = ["building_key", *STATE_COLUMNS, *(f"{c}_after" for c in STATE_COLUMNS)]
CSV_NULL = r"\N"


def expect(actual, expected, what):
    if actual != expected:
        raise RuntimeError(f"{what}: expected={expected} actual={actual}")
    return actual


def num(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return Decimal(str(raw))
    s = str(raw).strip().replace(",", "")
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def load_done():
    """완료 행. 같은 키가 두 번 나오면 어느 값을 쓸지 정할 수 없으므로 멈춘다."""
    out = {}
    overlap = []
    for path in FILES:
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("상태") != "완료":
                    continue
                key = (row.get("building_key") or "").strip()
                if not key:
                    continue
                if key in out:
                    overlap.append((key, out[key]["file"], path.name))
                    continue
                park = num(row.get("KB_주차대수"))
                if park is not None and park == park.to_integral_value() and park >= 0:
                    park_i = int(park)
                else:
                    park_i = None
                builder = (row.get("KB_시공사") or "").strip()
                if len(builder) > BUILDER_MAX:
                    builder = ""
                out[key] = {
                    "file": path.name,
                    "park": park_i,
                    "per": num(row.get("KB_세대당주차")),
                    "hh": num(row.get("세대수")),
                    "kbhh": num(row.get("KB_세대수")),
                    "builder": builder,
                }
    if overlap:
        raise RuntimeError(f"완료 키가 겹침 {len(overlap)}건: {overlap[:3]}")
    return out


def ratio(park, *households):
    for hh in households:
        if hh is not None and hh > 0:
            return (Decimal(park) / hh).quantize(Q, rounding=ROUND_HALF_UP)
    return None


def with_flag(raw, *codes):
    parts = [p.strip() for p in str(raw or "").split(",") if p.strip()]
    for code in codes:
        if code and code not in parts:
            parts.append(code)
    return ",".join(parts)


def build_plan(done, found):
    """무엇을 채울지 정한다. dry-run과 apply가 같이 쓴다. (바꿀 행, 건너뛴 수)"""
    parking_rows = []
    builder_rows = []
    skip = {"no_row": 0, "builder_kept": 0, "builder_blank": 0, "park_kept": 0, "no_ratio": 0}
    for key, item in done.items():
        rec = found.get(key)
        if rec is None:
            skip["no_row"] += 1
            continue
        flags = rec["attr_quality_flags"]
        if item["park"] is not None and rec["parking_total"] is None and rec["parking_per_household"] is None:
            per = item["per"]
            if per is not None and per > 0:
                per = per.quantize(Q, rounding=ROUND_HALF_UP)
            elif item["park"] > 0:
                per = ratio(item["park"], num(rec["households"]), item["hh"], item["kbhh"])
            elif item["park"] == 0:
                per = Decimal("0.000")
            else:
                per = None
            if per is None:
                skip["no_ratio"] += 1
            else:
                extra = ["kb_internet_parking"]
                if per > 5:
                    extra.append("parking_implausible")
                flags = with_flag(flags, *extra)
                parking_rows.append({"bk": key, "pt": item["park"], "pp": per, "flags": flags})
        elif item["park"] is not None:
            skip["park_kept"] += 1

        raw = (rec["builder_raw"] or "").strip()
        if item["builder"] and not raw:
            flags = with_flag(flags, "kb_internet_builder")
            builder_rows.append({"bk": key, "builder": item["builder"], "flags": flags})
        elif raw:
            skip["builder_kept"] += 1
        else:
            skip["builder_blank"] += 1

    # 같은 행을 주차와 시공사가 같이 고치면 플래그가 마지막 쓰기로 남게 합친다.
    by_key = {}
    for row in parking_rows:
        by_key[row["bk"]] = {"bk": row["bk"], "pt": row["pt"], "pp": row["pp"], "flags": row["flags"], "builder": None}
    for row in builder_rows:
        slot = by_key.get(row["bk"])
        if slot is None:
            by_key[row["bk"]] = {
                "bk": row["bk"],
                "pt": None,
                "pp": None,
                "flags": row["flags"],
                "builder": row["builder"],
            }
        else:
            slot["builder"] = row["builder"]
            slot["flags"] = with_flag(row["flags"], "kb_internet_parking", "parking_implausible" if "parking_implausible" in slot["flags"] else "")
    return by_key, skip


def kind_of(row):
    if row["pt"] is not None and row["builder"]:
        return "both"
    return "parking_only" if row["pt"] is not None else "builder_only"


def state_of(rec):
    return tuple(rec[c] for c in STATE_COLUMNS)


def after_state(before, row):
    """이 행을 채운 뒤의 네 칸."""
    park = (row["pt"], row["pp"]) if row["pt"] is not None else before[:2]
    return (*park, row["builder"] or before[2], row["flags"])


# ---------------------------------------------------------------- 가드·접속
def parse_db_url(url):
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


def connect(url, *, read_only, timeout_ms):
    for name in ("PGPASSWORD", "PGHOSTADDR", "PGSERVICE"):
        if os.environ.get(name):
            raise RuntimeError(f"refusing {name} environment override")
    host, port = parse_db_url(url)
    conn = psycopg2.connect(
        host=host,
        port=port,
        dbname=DB_NAME,
        user=READ_USER if read_only else APPLY_USER,
        connect_timeout=10,
        application_name="kb_fill_ro" if read_only else "kb_fill_apply",
        options=(
            f"-c default_transaction_read_only={'on' if read_only else 'off'} "
            f"-c statement_timeout={timeout_ms}"
        ),
    )
    conn.set_client_encoding("UTF8")
    conn.set_session(
        isolation_level="REPEATABLE READ" if read_only else "READ COMMITTED",
        readonly=read_only,
        autocommit=False,
    )
    if fetch(conn, "SHOW transaction_read_only")[0][0] != ("on" if read_only else "off"):
        conn.close()
        raise RuntimeError("transaction_read_only guard failed")
    return conn


def fetch(conn, query, params=None):
    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def execute(conn, query, params=None):
    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.rowcount


def load_rows(conn, keys):
    """키 → 속성 행. other는 네 칸을 뺀 모든 열의 지문이다."""
    drop = " ".join(f"- '{c}'" for c in STATE_COLUMNS)
    names = ("building_key", *STATE_COLUMNS, "households", "other")
    rows = fetch(
        conn,
        f"SELECT building_key, {', '.join(STATE_COLUMNS)}, households, md5((to_jsonb(t) {drop})::text) "
        f"FROM {TABLE} t WHERE {SCOPE} AND building_key = ANY(%s::char(64)[])",
        (list(keys),),
    )
    return {r[0]: dict(zip(names, r)) for r in rows}


def flag_counts(conn):
    return tuple(
        int(n) for n in fetch(
            conn,
            "SELECT count(*) FILTER (WHERE attr_quality_flags LIKE '%kb_internet_builder%'), "
            "count(*) FILTER (WHERE attr_quality_flags LIKE '%kb_internet_parking%') "
            f"FROM {TABLE} WHERE {SCOPE}",
        )[0]
    )


def lock_table(conn):
    """판정과 변경 사이에 다른 쓰기가 끼어들지 못하게 한다(읽기는 허용)."""
    execute(conn, "SET LOCAL lock_timeout = '30s'")
    execute(conn, f"LOCK TABLE {TABLE} IN SHARE ROW EXCLUSIVE MODE")


# ---------------------------------------------------------------- 보관 CSV
def csv_text(value):
    return CSV_NULL if value is None else str(value)


def parse_state(cells):
    pt, pp, builder, flags = (None if c == CSV_NULL else c for c in cells)
    return (None if pt is None else int(pt), None if pp is None else Decimal(pp), builder, flags)


def write_archive(path, rows):
    """rows: (키, 이전 네 칸, 넣을 네 칸). 새 파일로만 쓰고 다시 읽어 같은지 본다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        writer.writerows([key, *map(csv_text, before), *map(csv_text, after)] for key, before, after in rows)
        stream.flush()
        os.fsync(stream.fileno())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if read_archive(path, digest) != rows:
        raise RuntimeError("archive CSV differs from the plan")
    return digest


def read_archive(path, sha256):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != sha256.strip().lower():
        raise RuntimeError("archive CSV sha256 mismatch")
    lines = list(csv.reader(io.StringIO(content.decode("utf-8"), newline="")))
    if not lines or lines[0] != CSV_COLUMNS or any(len(r) != len(CSV_COLUMNS) for r in lines):
        raise RuntimeError("archive CSV format is invalid")
    n = len(STATE_COLUMNS)
    rows = [(r[0], parse_state(r[1:1 + n]), parse_state(r[1 + n:])) for r in lines[1:]]
    if not rows or len({r[0] for r in rows}) != len(rows):
        raise RuntimeError("archive CSV is empty or has duplicate keys")
    return rows


# ---------------------------------------------------------------- 모드
def print_plan(done, by_key, skip):
    kinds = Counter(kind_of(row) for row in by_key.values())
    files = Counter(item["file"] for item in done.values())
    changed_files = Counter(done[key]["file"] for key in by_key)
    print(f"done_keys {len(done)} file_overlap 0")
    for path in FILES:
        print(f"  {path.name}: done {files[path.name]} changed {changed_files[path.name]}")
    print(
        f"changed_rows {len(by_key)} parking_only {kinds['parking_only']} "
        f"builder_only {kinds['builder_only']} both {kinds['both']}"
    )
    print(" ".join(f"{name} {n}" for name, n in skip.items()))
    implausible = sum(row["pt"] is not None and row["pp"] > 5 for row in by_key.values())
    print(f"parking_implausible {implausible}")


def dry_run(url, *, timeout_ms):
    done = load_done()
    conn = connect(url, read_only=True, timeout_ms=timeout_ms)
    try:
        by_key, skip = build_plan(done, load_rows(conn, done))
        flags = flag_counts(conn)
        conn.rollback()
    finally:
        conn.close()
    print(f"DRY-RUN {DB_NAME} (READ ONLY)")
    print_plan(done, by_key, skip)
    print(f"now flag_builder {flags[0]} flag_parking {flags[1]}")
    if len(by_key) > PREVIEW_ROWS:
        print(f"STOP 바뀔 행 {len(by_key)}이 승인된 상한 {PREVIEW_ROWS}보다 많음")
        return 2
    return 0


PARK_EMPTY = "parking_total IS NULL AND parking_per_household IS NULL"
BUILDER_EMPTY = "(builder_raw IS NULL OR btrim(builder_raw) = '')"
UPDATE_SQL = {
    "parking_only": (
        f"UPDATE {TABLE} SET parking_total = %(pt)s, parking_per_household = %(pp)s, "
        f"attr_quality_flags = %(flags)s WHERE {SCOPE} AND building_key = %(bk)s AND {PARK_EMPTY}"
    ),
    "both": (
        f"UPDATE {TABLE} SET parking_total = %(pt)s, parking_per_household = %(pp)s, builder_raw = %(builder)s, "
        f"attr_quality_flags = %(flags)s WHERE {SCOPE} AND building_key = %(bk)s AND {PARK_EMPTY} AND {BUILDER_EMPTY}"
    ),
    "builder_only": (
        f"UPDATE {TABLE} SET builder_raw = %(builder)s, attr_quality_flags = %(flags)s "
        f"WHERE {SCOPE} AND building_key = %(bk)s AND {BUILDER_EMPTY}"
    ),
}


def check_written(conn, old, wanted):
    """네 칸은 바라던 값이고 나머지 열은 그대로인지. COMMIT 전에 본다."""
    new = load_rows(conn, wanted)
    bad = [k for k, want in wanted.items()
           if k not in new or state_of(new[k]) != want or new[k]["other"] != old[k]["other"]]
    if bad:
        raise RuntimeError(f"쓴 값이 예상과 다른 행 {len(bad)}건: {bad[:3]}")


def apply_fill(url, *, expect_rows, out_dir, timeout_ms):
    done = load_done()
    archive = out_dir / f"kb_fill_before_{datetime.now():%Y%m%d_%H%M%S}.csv"
    conn = connect(url, read_only=False, timeout_ms=timeout_ms)
    try:
        lock_table(conn)
        found = load_rows(conn, done)
        by_key, skip = build_plan(done, found)
        expect(len(by_key), expect_rows, "바뀔 행(--expect-rows)")
        rows = [(key, state_of(found[key]), after_state(state_of(found[key]), row)) for key, row in by_key.items()]
        digest = write_archive(archive, rows)
        print(f"ARCHIVE {archive} rows={len(rows)} sha256={digest}", flush=True)
        changed = Counter()
        for row in by_key.values():
            kind = kind_of(row)
            changed[kind] += execute(conn, UPDATE_SQL[kind], row)
        expect(sum(changed.values()), expect_rows, "바뀐 행")
        check_written(conn, found, {key: after for key, _before, after in rows})
        flags = flag_counts(conn)
        conn.commit()
    except Exception as exc:
        if not conn.closed:
            conn.rollback()
        print(f"ROLLBACK {DB_NAME} reason={type(exc).__name__}: {exc}", flush=True)
        raise
    finally:
        conn.close()
    print(
        f"COMMIT {DB_NAME} done_keys {len(done)} no_row {skip['no_row']} "
        f"parking_only {changed['parking_only']} builder_only {changed['builder_only']} both {changed['both']} "
        f"builder_kept {skip['builder_kept']} builder_blank {skip['builder_blank']} "
        f"flag_builder {flags[0]} flag_parking {flags[1]}",
        flush=True,
    )
    return 0


def revert_fill(url, *, archive, sha256, timeout_ms):
    rows = read_archive(archive, sha256)
    conn = connect(url, read_only=False, timeout_ms=timeout_ms)
    try:
        lock_table(conn)
        now = load_rows(conn, [key for key, _before, _after in rows])
        moved = [key for key, _before, after in rows if key not in now or state_of(now[key]) != after]
        if moved:
            raise RuntimeError(f"적용 뒤 값이 또 바뀐 행 {len(moved)}건: {moved[:3]}")
        sets = ", ".join(f"{c} = %s" for c in STATE_COLUMNS)
        changed = sum(
            execute(conn, f"UPDATE {TABLE} SET {sets} WHERE {SCOPE} AND building_key = %s", (*before, key))
            for key, before, _after in rows
        )
        expect(changed, len(rows), "되돌린 행")
        check_written(conn, now, {key: before for key, before, _after in rows})
        conn.commit()
    except Exception as exc:
        if not conn.closed:
            conn.rollback()
        print(f"ROLLBACK {DB_NAME} reason={type(exc).__name__}: {exc}", flush=True)
        raise
    finally:
        conn.close()
    print(f"REVERTED {DB_NAME} rows={len(rows)}", flush=True)
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="read-only preview")
    mode.add_argument("--apply", action="store_true", help="apply guarded DB changes")
    mode.add_argument("--revert", type=Path, metavar="CSV", help="restore the rows in this archive CSV")
    parser.add_argument("--expect-rows", type=int, help="changed_rows from --dry-run; required with --apply")
    parser.add_argument("--out-dir", type=Path, help="folder for the archive CSV; required with --apply")
    parser.add_argument("--sha256", help="archive CSV sha256; required with --revert")
    parser.add_argument("--db-url", default=DEFAULT_DB_URL, help="local collective_stats only, without user or password")
    parser.add_argument("--timeout-ms", type=int, default=0)
    args = parser.parse_args(argv)
    if args.apply != (args.expect_rows is not None) or args.apply != (args.out_dir is not None):
        parser.error("--apply, --expect-rows N and --out-dir must be used together")
    if args.apply and not 0 < args.expect_rows <= PREVIEW_ROWS:
        parser.error(f"--expect-rows must be between 1 and {PREVIEW_ROWS}")
    if bool(args.revert) != bool(args.sha256):
        parser.error("--revert and --sha256 must be used together")
    if args.apply:
        return apply_fill(
            args.db_url, expect_rows=args.expect_rows, out_dir=args.out_dir, timeout_ms=args.timeout_ms
        )
    if args.revert:
        return revert_fill(args.db_url, archive=args.revert, sha256=args.sha256, timeout_ms=args.timeout_ms)
    return dry_run(args.db_url, timeout_ms=args.timeout_ms)


if __name__ == "__main__":
    raise SystemExit(main())

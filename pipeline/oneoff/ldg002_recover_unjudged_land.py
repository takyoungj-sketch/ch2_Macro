"""LDG-002: 「대상인데 연결 표에 행이 없는」 토지 거래를 월간과 같은 판정으로 빈 곳에만 채운다.

    python oneoff/ldg002_recover_unjudged_land.py --check   --from 2025-12 --to 2026-11
    python oneoff/ldg002_recover_unjudged_land.py --dry-run --from ... --to ... --out DIR
    python oneoff/ldg002_recover_unjudged_land.py --apply   --from ... --to ... --out DIR \\
        --plan DRY_DIR/summary.json --expect-port P

접속 주소는 환경 변수 DATABASE_URL(비밀번호 없는 URL, pgpass 사용) 하나다. .env 파일은 읽지 않는다.
apply 는 dry-run 의 summary.json 과 달마다 건수가 같을 때만 그 달을 넣는다. 넣은 뒤 확인은 --check 다.
종료 코드: 0 정상 / 1 --check 에서 진짜 누락 있음 / 2 기존 연결 행 지문이 달라짐 / 3 거절·중단.
"""

from __future__ import annotations

import os

# 라이브러리 import 전의 환경. import 뒤에 달라졌으면 실행하지 않는다.
_ENV_BEFORE = dict(os.environ)

import argparse  # noqa: E402
import csv  # noqa: E402
import gc  # noqa: E402
import gzip  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import sqlite3  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from collections import Counter  # noqa: E402
from contextlib import closing  # noqa: E402
from datetime import date, datetime  # noqa: E402
from itertools import groupby  # noqa: E402
from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dotenv  # noqa: E402
import dotenv.main  # noqa: E402


def _no_dotenv(*args, **kwargs):
    return False


# db_utils 는 import 할 때 load_dotenv 로 backend/.env 와 기본 .env 를 읽는다. 판정 모듈을 가져오는 동안만 막는다.
_LOADERS = (dotenv.load_dotenv, dotenv.main.load_dotenv)
dotenv.load_dotenv = dotenv.main.load_dotenv = _no_dotenv

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from ledger_supply_store import append  # noqa: E402
from parcel_master import land_trait_link_missing as judge  # noqa: E402
from parcel_master.cheongju_land_link_probe import SUPPORTED_ZONES, exclusion_reason  # noqa: E402

dotenv.load_dotenv, dotenv.main.load_dotenv = _LOADERS


def env_changes(before, after):
    """값은 돌려주지 않는다. 달라진 키 이름만."""
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


_ENV_CHANGED = env_changes(_ENV_BEFORE, dict(os.environ))
LIBPQ_VARIABLES = ("PGPASSWORD", "PGUSER", "PGDATABASE", "PGHOST", "PGPORT", "PGHOSTADDR", "PGSERVICE")

FIRST_MONTH = date(2019, 1, 1)  # 연결 표는 2019년 계약부터다.
RULE_VERSION = judge.RULE_VERSION_V2

# land_trait_link_missing.FETCH 와 같은 열·같은 조건에 contract_year 만 더한다(색인용).
READ_SQL = """
    SELECT t.transaction_hash, t.contract_date, t.beopjungri_code, t.sigungu_code,
           t.land_category, t.zone_type, t.area_sqm, t.is_partial_ownership,
           t.is_cancelled, t.is_valid, t.lot_display
    FROM land_transactions t
    WHERE t.contract_year = :year AND t.contract_date >= :start AND t.contract_date < :stop
      AND NOT EXISTS (SELECT 1 FROM land_transaction_trait_link l
                      WHERE l.transaction_hash = t.transaction_hash)
      AND (:since IS NULL OR t.created_at >= CAST(:since AS timestamptz))
    ORDER BY t.sigungu_code
"""

# exclusion_reason 을 SQL 로 옮긴 것. 건수가 어긋나면 파이썬 판정이 기준이다.
GATE_SQL = """
    SELECT count(*) FROM land_transactions t
    WHERE t.contract_year >= 2019 AND t.contract_year = :year
      AND t.contract_date >= :start AND t.contract_date < :stop
      AND t.is_cancelled IS NOT TRUE AND t.is_valid IS NOT FALSE AND t.is_partial_ownership IS NOT TRUE
      AND t.zone_type = ANY(:zones)
      AND btrim(regexp_replace(coalesce(t.lot_display, ''), '^산', '')) ~ '^[0-9*]+$'
      AND coalesce(round(t.area_sqm, 1), 0) > 0
      AND (CAST(:keys AS bpchar[]) IS NULL OR t.transaction_hash = ANY(CAST(:keys AS bpchar[])))
      AND NOT EXISTS (SELECT 1 FROM land_transaction_trait_link l
                      WHERE l.transaction_hash = t.transaction_hash)
"""

# 범위 안 연결 행 전체(모든 열)의 지문. exclude 는 이번 실행이 넣은 해시다.
FINGERPRINT_SQL = """
    SELECT count(*),
           encode(sha256(convert_to(coalesce(
               string_agg(CAST(l AS text), E'\\n' ORDER BY l.transaction_hash), ''), 'UTF8')), 'hex')
    FROM land_transaction_trait_link l
    JOIN land_transactions t ON t.transaction_hash = l.transaction_hash
    WHERE t.contract_year = :year AND t.contract_date >= :start AND t.contract_date < :stop
      AND NOT (l.transaction_hash = ANY(CAST(:exclude AS bpchar[])))
"""

KEY_COLUMNS = ("transaction_hash", "contract_month", "sigungu_code", "zone_type",
               "link_status", "price_status", "trait_asof", "price_year")


class Stop(Exception):
    """거절·중단. 종료 코드 3."""


class Store:
    """DB 접근 전부. 시험은 같은 메서드를 가진 가짜를 쓴다."""

    def __init__(self, engine):
        self.engine = engine

    def _read(self, sql, params):
        with self.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            return [dict(row) for row in conn.execute(text(sql), params).mappings()]

    def server(self):
        row = self._read("SELECT current_database() AS db, inet_server_port() AS port", {})[0]
        return row["db"], row["port"]

    def pairs(self):
        with self.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            return judge.v1.load_pairs(conn)

    def fetch(self, year, start, stop):
        return self._read(READ_SQL, {"year": year, "start": start, "stop": stop, "since": None})

    def gate_count(self, year, start, stop, keys):
        params = {"year": year, "start": start, "stop": stop, "zones": sorted(SUPPORTED_ZONES),
                  "keys": None if keys is None else sorted(keys)}
        return self._read(GATE_SQL, params)[0]["count"]

    def fingerprint(self, year, start, stop, exclude):
        row = self._read(FINGERPRINT_SQL, {"year": year, "start": start, "stop": stop, "exclude": sorted(exclude)})[0]
        return row["count"], row["encode"]

    def append_month(self, records, window):
        """한 달 = 한 트랜잭션. 월간 publish 와 같은 append 를 쓴다."""
        with self.engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout='5s'"))
            conn.execute(text("SET LOCAL statement_timeout='480s'"))
            return append(conn, "land", records, window=window)


def parse_month(value):
    try:
        return datetime.strptime(value, "%Y-%m").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"YYYY-MM 형식이 아니다: {value}") from exc


def months(first, last):
    """(연도, 시작일, 다음 달 1일) 목록. 끝 달 포함."""
    if first < FIRST_MONTH:
        raise Stop("--from 은 2019-01 이후여야 한다")
    if last < first:
        raise Stop("--to 가 --from 보다 앞이다")
    out, current = [], first
    while current <= last:
        following = date(current.year + current.month // 12, current.month % 12 + 1, 1)
        out.append((current.year, current.isoformat(), following.isoformat()))
        current = following
    return out


def check_url(raw):
    if not raw:
        raise Stop("환경 변수 DATABASE_URL 이 없다")
    present = [name for name in LIBPQ_VARIABLES if name in os.environ]
    if present:
        raise Stop(f"접속 정보는 DATABASE_URL 과 pgpass 에서만 받는다. 환경에서 지운다: {', '.join(present)}")
    url = make_url(raw)
    if not url.drivername.startswith("postgresql"):
        raise Stop("PostgreSQL 주소가 아니다")
    if url.password:
        raise Stop("비밀번호 없는 URL 만 받는다(pgpass 사용)")
    if url.query:
        raise Stop("URL 뒤의 추가 인자는 받지 않는다")
    if url.host not in ("localhost", "127.0.0.1", "::1"):
        raise Stop("로컬 호스트만 허용한다")
    if url.database != "land_stats":
        raise Stop("DB 이름이 land_stats 가 아니다")
    return url.set(drivername="postgresql+psycopg2")


def make_engine(url, mode):
    options = "-c max_parallel_workers_per_gather=0 -c lock_timeout=5s -c statement_timeout=480s"
    if mode != "apply":
        options += " -c default_transaction_read_only=on"
    return create_engine(url, connect_args={"options": options})


def read_keys(path):
    keys = set()
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        value = line.split(",")[0].strip()
        if not value or value == "transaction_hash":
            continue
        if len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value):
            raise Stop("--keys-file 에 해시가 아닌 줄이 있다")
        keys.add(value)
    if not keys:
        raise Stop("--keys-file 이 비어 있다")
    return keys


def residual_reason(row):
    """대상인데 판정 기록이 생기지 않는 경우(정상 잔여).

    land_trait_link_materialize._classify 는 법정동 코드 길이가 10이 아니거나 해시 길이가 64가 아니면 건너뛰고,
    land_trait_link_missing.missing_records 는 시군구 코드가 5자리 숫자인 묶음만 판정한다.
    """
    if len(str(row["beopjungri_code"]).strip()) != 10:
        return "bjd_code_not_10"
    if len(str(row["transaction_hash"] or "").strip()) != 64:
        return "hash_not_64"
    code = str(row["sigungu_code"] or "").strip()
    if not (len(code) == 5 and code.isdigit()):
        return "sigungu_code_not_5_digits"
    return ""


def judge_rows(rows, pairs, db):
    """missing_records 와 같은 묶음 순서."""
    records = []
    for code, group in groupby(rows, lambda row: str(row["sigungu_code"] or "").strip()):
        batch = list(group)
        if len(code) == 5 and code.isdigit():
            records.extend(judge.classify(code, batch, pairs, db))
    return records


def open_ledger(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    return db


def peak_memory_gb():
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in
            ("peak_ws", "ws", "q1", "q2", "q3", "q4", "pagefile", "peak_pagefile")]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    current = ctypes.windll.kernel32.GetCurrentProcess
    current.restype = wintypes.HANDLE
    ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(current()), ctypes.byref(counters), counters.cb)
    return round(max(counters.peak_ws, counters.peak_pagefile) / 2**30, 3)


def code_commit():
    try:
        return subprocess.run(["git", "-C", str(Path(__file__).parent), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def ledger_info(path):
    path = Path(path)
    if not path.exists():
        return {"path": str(path), "size": None, "modified": None}
    stat = path.stat()
    return {"path": str(path), "size": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")}


def fingerprints(store, spans, exclude):
    """달별 (행 수, sha256)을 순서대로 이어 하나로 만든다."""
    parts, total = [], 0
    for year, start, stop in spans:
        count, digest = store.fingerprint(year, start, stop, exclude.get(start, ()))
        total += count
        parts.append(f"{start}:{count}:{digest}")
    return {"rows": total, "sha256": hashlib.sha256("\n".join(parts).encode()).hexdigest()}


def scan_month(store, span, mode, keys, pairs, db):
    """한 달을 읽고 (요약, 판정 기록, 해시별 원장 값)을 돌려준다."""
    year, start, stop = span
    began = time.time()
    sql_count = store.gate_count(year, start, stop, keys)
    rows = store.fetch(year, start, stop)
    if keys is not None:
        rows = [row for row in rows if str(row["transaction_hash"]).strip() in keys]
    target = [row for row in rows if not exclusion_reason(row)]
    residual = Counter(filter(None, map(residual_reason, target)))
    stats = {"month": start[:7], "target_without_link": len(target), "sql_count": sql_count,
             "sql_minus_python": sql_count - len(target), "normal_residual": dict(residual),
             "true_missing": len(target) - sum(residual.values())}
    records, meta = [], {}
    if mode != "check":
        records = judge_rows(rows, pairs, db)
        got = {record["transaction_hash"] for record in records}
        unexplained = [row for row in target
                       if str(row["transaction_hash"]).strip() not in got and not residual_reason(row)]
        if unexplained:
            raise Stop(f"{start[:7]}: 판정 기록이 없는 대상 {len(unexplained)}건이 정상 잔여로 설명되지 않는다")
        meta = {str(row["transaction_hash"]).strip():
                (start[:7], str(row["sigungu_code"] or "").strip(), row["zone_type"])
                for row in target if str(row["transaction_hash"]).strip() in got}
        stats["judged"] = len(records)
        stats["link_status"] = dict(Counter(r["link_status"] for r in records))
        stats["price_status"] = dict(Counter(r["price_status"] for r in records))
    stats["seconds"] = round(time.time() - began, 1)
    stats["peak_memory_gb"] = peak_memory_gb()
    return stats, records, meta


def write_keys(writer, records, meta):
    """주소·지번(recovered_lot 등)은 쓰지 않는다."""
    for record in records:
        key = record["transaction_hash"]
        month, sigungu, zone = meta[key]
        writer.writerow([key, month, sigungu, zone, record["link_status"], record["price_status"],
                         record["trait_asof"], record["price_year"]])


def file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if path else None


def load_plan(path, header, spans):
    """dry-run 의 summary.json 이 지금 실행과 같은 조건인지 보고 {달: 값}을 돌려준다."""
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
        if plan["mode"] != "dry-run" or plan["exit_code"] != 0 or "error" in plan:
            raise Stop("--plan 은 정상으로 끝난 dry-run 의 summary.json 이어야 한다")
        different = [name for name in
                     ("from", "to", "keys_file_count", "keys_file_sha256", "code_commit", "rule_version", "ledger")
                     if plan[name] != header[name]]
        if different or not header["code_commit"]:
            raise Stop(f"--plan 과 지금 실행이 다르다: {', '.join(different) or 'code_commit 모름'}")
        months_by_name = {m["month"]: m for m in plan["months"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Stop(f"--plan 을 읽을 수 없다: {type(exc).__name__}") from exc
    if sorted(months_by_name) != [start[:7] for _, start, _ in spans]:
        raise Stop("--plan 의 달 목록이 범위와 다르다")
    return months_by_name


def do_month(store, span, mode, keys, pairs, db, planned, writer, handle, summary, inserted):
    """한 달을 읽고 판정해 (apply 면) 넣는다. 판정 기록은 이 함수가 끝나면 버려진다."""
    _, start, stop = span
    stats, records, meta = scan_month(store, span, mode, keys, pairs, db)
    summary["months"].append(stats)
    print(json.dumps(stats, ensure_ascii=False), flush=True)
    if mode == "dry-run":
        write_keys(writer, records, meta)
    elif mode == "apply":
        expected = planned[start[:7]]
        if not records:
            stats["inserted"] = 0  # 넣을 것이 없는 달(이미 들어간 달 포함). 다시 실행할 때 지나간다.
        else:
            different = [name for name in ("judged", "link_status", "price_status") if stats[name] != expected[name]]
            if different:
                reason = f"판정 결과가 --plan 과 다르다: {', '.join(different)}"
                summary["stopped"] = {"month": start[:7], "reason": reason}
                raise Stop(f"{start[:7]}: {reason}. 이 달과 뒤 달은 넣지 않았다")
            stats["inserted"] = store.append_month(records, (start, stop))
            inserted[start] = [record["transaction_hash"] for record in records]
            write_keys(writer, records, meta)
            handle.flush()
            print(f"{start[:7]} inserted {stats['inserted']}", flush=True)
    stats["peak_memory_gb"] = peak_memory_gb()


def run(args, store, ledger_path):
    spans = months(args.from_month, args.to_month)
    mode = args.mode
    keys = read_keys(args.keys_file) if args.keys_file else None
    out = Path(args.out) if args.out else None
    key_name = "inserted_keys.csv.gz" if mode == "apply" else "would_insert_keys.csv.gz"
    if mode == "apply":
        database, port = store.server()
        if database != "land_stats" or port != args.expect_port:
            raise Stop(f"접속한 곳이 {database}:{port} 이다. --expect-port {args.expect_port} 와 다르면 시작하지 않는다")

    summary = {"started": datetime.now().isoformat(timespec="seconds"), "mode": mode,
               "from": args.from_month.strftime("%Y-%m"), "to": args.to_month.strftime("%Y-%m"),
               "keys_file_count": None if keys is None else len(keys),
               "keys_file_sha256": file_sha256(args.keys_file), "code_commit": code_commit(),
               "rule_version": RULE_VERSION, "ledger": ledger_info(ledger_path), "months": []}
    planned = load_plan(args.plan, summary, spans) if mode == "apply" else None
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        if (out / "summary.json").exists() or (out / key_name).exists():
            raise Stop("--out 폴더에 이전 실행 결과가 있다. 새 폴더를 준다")
    handle = writer = db = None
    code = 0
    try:
        if out is not None and mode != "check":
            handle = gzip.open(out / key_name, "wt", encoding="utf-8", newline="")
            writer = csv.writer(handle)
            writer.writerow(KEY_COLUMNS)
        pairs = None
        if mode != "check":
            db = open_ledger(ledger_path)
            pairs, _ = judge.ledger_generation_pairs(store.pairs(), db)
        inserted = {}
        if mode == "apply":
            summary["fingerprint_before"] = fingerprints(store, spans, {})
        try:
            for span in spans:
                do_month(store, span, mode, keys, pairs, db, planned, writer, handle, summary, inserted)
                gc.collect()
        finally:
            # 중간에 멈춰도 기존 행이 그대로인지 반드시 본다.
            if mode == "apply":
                summary["fingerprint_after"] = fingerprints(store, spans, inserted)
                if summary["fingerprint_after"] != summary["fingerprint_before"]:
                    code = 2
                    print("!!!! 기존 연결 행의 지문이 달라졌다. 결과를 쓰지 말고 바로 알린다 !!!!", flush=True)
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        print(f"중단: {summary['error']}", flush=True)
        code = code or 3
    finally:
        if handle is not None:
            handle.close()
        if db is not None:
            db.close()

    totals = {name: sum(m.get(name, 0) for m in summary["months"]) for name in
              ("target_without_link", "sql_count", "sql_minus_python", "true_missing", "judged", "inserted")}
    totals["normal_residual"] = sum(sum(m["normal_residual"].values()) for m in summary["months"])
    summary["totals"] = totals
    if mode == "check" and code == 0 and totals["true_missing"]:
        code = 1
    summary["exit_code"] = code
    if out is not None:
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("합계", json.dumps(totals, ensure_ascii=False), "종료 코드", code, flush=True)
    return code


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for name in ("check", "dry-run", "apply"):
        group.add_argument(f"--{name}", dest="mode", action="store_const", const=name)
    parser.add_argument("--from", dest="from_month", type=parse_month, required=True)
    parser.add_argument("--to", dest="to_month", type=parse_month, required=True)
    parser.add_argument("--keys-file")
    parser.add_argument("--out")
    parser.add_argument("--plan")
    parser.add_argument("--expect-port", type=int)
    args = parser.parse_args(argv)
    if args.mode != "check" and not args.out:
        parser.error("--dry-run·--apply 는 --out 이 필요하다")
    if args.mode == "apply" and (args.plan is None or args.expect_port is None):
        parser.error("--apply 는 --plan 과 --expect-port 가 필요하다")
    return args


def main(argv=None):
    try:
        args = parse_args(argv)
    except SystemExit as exc:  # argparse 의 2 는 지문 불일치 코드와 겹친다.
        return 0 if exc.code in (0, None) else 3
    try:
        if _ENV_CHANGED:
            raise Stop(f"라이브러리 import 가 환경 변수를 바꿨다: {', '.join(_ENV_CHANGED)}")
        months(args.from_month, args.to_month)
        url = check_url(_ENV_BEFORE.get("DATABASE_URL"))
        if args.mode == "apply" and (url.port or 5432) != args.expect_port:
            raise Stop("DATABASE_URL 의 포트가 --expect-port 와 다르다")
        engine = make_engine(url, args.mode)
        try:
            return run(args, Store(engine), judge.LEDGER)
        finally:
            engine.dispose()
    except Stop as exc:
        print(f"거절: {exc}", flush=True)
        return 3
    except Exception as exc:
        print(f"중단: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
        return 3


if __name__ == "__main__":
    sys.exit(main())

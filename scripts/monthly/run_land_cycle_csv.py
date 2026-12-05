#!/usr/bin/env python3
"""
토지 월간 cycle — Molit CSV(12개월) 갱신, 중복 적재 방지, V2 사전통계.

기본 raw: raw/2607업데이트/토지_{from}_{to}/ 또는 raw/토지/{cycle_id}/

  py scripts/monthly/run_land_cycle_csv.py --cycle-id 202607
  py scripts/monthly/run_land_cycle_csv.py --cycle-id 202607 --dry-run
  py scripts/monthly/run_land_cycle_csv.py --cycle-id 202607 --skip-purge --skip-stats

순서:
  1) (선택) DDL 037·038
  2) 계약연월 구간 purge + 배치 raw 태그 purge
  3) collect (CSV) → clean → dedupe
  4) build_stats_v2 + build_upper_stats_v2 (category)
  5) build_stats_v2 + build_upper_stats_v2 (group, §7.1)
  6) build_annual_stats (당해 연도, both) + verify_jimok_group_integrity
  7) analysis_cache / analysis_base_cache TRUNCATE (Facts First · H2)
  8) 스냅샷 JSON + 완료 집계월 기록
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from ledger_supply_step import ledger_step  # noqa: E402

from cycle_utils import (  # noqa: E402
    collection_yyyymm_range_from_cycle_id,
    resolve_land_csv_raw_dir,
    stats_as_of_iso_from_cycle_id,
)
from source_paths import macro_raw_dir  # noqa: E402

REPO = _SCRIPT_DIR.parents[1]
PIPELINE = REPO / "pipeline"
PY = sys.executable

log = logging.getLogger(__name__)


def _run(phase: str, cmd: list[str], *, cwd: Path | None = None) -> None:
    log.info("[%s] %s", phase, " ".join(cmd))
    t0 = time.perf_counter()
    kwargs: dict = {}
    if cwd:
        kwargs["cwd"] = str(cwd)
    subprocess.run(cmd, check=True, **kwargs)
    sec = time.perf_counter() - t0
    log.info("[%s] %.1fs (%.2f분)", phase, sec, sec / 60)


def _default_raw_dir(cycle_id: str, y_from: str, y_to: str) -> Path:
    found = resolve_land_csv_raw_dir(REPO, cycle_id, y_from, y_to)
    if found is not None:
        return found
    suffix = f"{y_from}_{y_to}"
    return macro_raw_dir(REPO) / f"토지_{suffix}"


def _annual_year_from_as_of(v2_as: str) -> int:
    return int(v2_as[:4])


def _run_jimok_group_pipeline(v2_as: str) -> None:
    """§7.1 — group V2 + upper + annual(both) + integrity."""
    year = _annual_year_from_as_of(v2_as)
    _run(
        "build_stats_v2_group",
        [PY, "build_stats_v2.py", "--as-of", v2_as, "--windows", "3,5,7", "--col-axis", "group"],
        cwd=PIPELINE,
    )
    _run(
        "build_upper_stats_v2_group",
        [PY, "build_upper_stats_v2.py", "--as-of", v2_as, "--windows", "3,5,7", "--col-axis", "group"],
        cwd=PIPELINE,
    )
    _run(
        "build_annual_stats",
        [
            PY,
            "build_annual_stats.py",
            "--years",
            str(year),
            "--full",
            "--col-axis",
            "both",
            "--with-upper",
        ],
        cwd=PIPELINE,
    )
    _run(
        "verify_jimok_group_integrity",
        [PY, "verify_jimok_group_integrity.py", "--as-of-month", v2_as],
        cwd=PIPELINE,
    )


def _truncate_paid_caches() -> None:
    """Facts First — mart 갱신 후 stale paid 분석 캐시 제거 (run_pipeline 과 동일)."""
    if str(PIPELINE) not in sys.path:
        sys.path.insert(0, str(PIPELINE))
    from run_pipeline import _truncate_paid_caches as truncate_fn  # noqa: WPS433

    truncate_fn()


def _publish_completed_stats(as_of_month: str) -> None:
    from sqlalchemy import text

    if str(PIPELINE) not in sys.path:
        sys.path.insert(0, str(PIPELINE))
    from db_utils import get_engine

    ddl = REPO / "db" / "083_land_stats_v2_publications.sql"
    with get_engine().begin() as conn:
        missing = conn.execute(text("""
            SELECT w, axis
            FROM (VALUES (3), (5), (7)) AS windows(w)
            CROSS JOIN (VALUES ('category'), ('group')) AS axes(axis)
            WHERE NOT EXISTS (
                SELECT 1 FROM land_basic_stats_v2
                WHERE as_of_month = :as_of AND window_years = w AND col_axis = axis
                  AND zone_type = 'ALL' AND land_category = 'ALL'
            ) OR NOT EXISTS (
                SELECT 1 FROM land_upper_stats_v2
                WHERE as_of_month = :as_of AND window_years = w AND col_axis = axis
                  AND zone_type = 'ALL' AND land_category = 'ALL'
            )
        """), {"as_of": as_of_month}).all()
        if missing:
            raise RuntimeError(f"토지 V2 {as_of_month} 완료 기록 불가. 미적재 창·축: {missing}")
        conn.execute(text(ddl.read_text(encoding="utf-8")))
        conn.execute(text("""
            INSERT INTO land_stats_v2_publications (as_of_month)
            VALUES (:as_of)
            ON CONFLICT (as_of_month) DO UPDATE SET published_at = EXCLUDED.published_at
        """), {"as_of": as_of_month})
    log.info("토지 V2 완료 기준월 기록: %s", as_of_month)


def _apply_ddl(*, dry_run: bool) -> None:
    names = ("037_land_jimok_group_map.sql", "038_land_transactions_resolved_jimok_group.sql")
    for name in names:
        ddl = REPO / "db" / name
        if not ddl.is_file():
            log.warning("DDL 없음: %s", ddl)
            continue
        if dry_run:
            log.info("[ddl-skip] %s", ddl.name)
            continue
        if str(PIPELINE) not in sys.path:
            sys.path.insert(0, str(PIPELINE))
        from db_utils import get_engine  # noqa: WPS433
        from sqlalchemy import text  # noqa: WPS433

        sql = ddl.read_text(encoding="utf-8")
        log.info("DDL 적용: %s", name)
        with get_engine().begin() as conn:
            conn.execute(text(sql))


def _write_manifest(cycle_id: str, raw_dir: Path) -> Path:
    out_dir = REPO / "clean_snapshots" / cycle_id
    out_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(raw_dir.glob("*.csv"), key=lambda p: p.name.lower())
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "cycle_id": cycle_id,
        "raw_root": str(raw_dir),
        "csv_count": len(files),
        "csv_files": [f.name for f in files],
    }
    path = out_dir / "raw_manifest.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(description="토지 월간 CSV cycle (purge → ingest → V2)")
    p.add_argument("--cycle-id", required=True, help="YYYYMM (예: 202607)")
    p.add_argument("--raw-dir", type=Path, help="Molit CSV 폴더")
    p.add_argument("--dry-run", action="store_true", help="purge·DDL만 확인")
    p.add_argument("--skip-purge", action="store_true")
    p.add_argument("--skip-ddl", action="store_true")
    p.add_argument("--skip-dedupe", action="store_true")
    p.add_argument("--skip-stats", action="store_true")
    p.add_argument("--skip-enrich", action="store_true", help="신규 토지 대장 연결 생략")
    p.add_argument(
        "--skip-cache-clear",
        action="store_true",
        help="analysis_cache / analysis_base_cache TRUNCATE 생략 (비권장)",
    )
    p.add_argument(
        "--skip-jimok-group",
        action="store_true",
        help="§7.1 group V2·upper·annual·integrity 생략 (비권장)",
    )
    p.add_argument("--v2-as-of", help="build_stats_v2 --as-of (기본: cycle 매핑)")
    p.add_argument(
        "--source-year",
        type=int,
        default=0,
        help="collect raw 태그 연도 (기본: cycle 달력 연도)",
    )
    p.add_argument(
        "--source-month",
        type=int,
        default=0,
        help="collect raw 태그 월 (기본: cycle 월)",
    )
    args = p.parse_args()

    cycle = args.cycle_id.strip()
    y_from, y_to = collection_yyyymm_range_from_cycle_id(cycle)
    v2_as = (args.v2_as_of or "").strip() or stats_as_of_iso_from_cycle_id(cycle)
    raw_dir = (args.raw_dir or _default_raw_dir(cycle, y_from, y_to)).expanduser().resolve()

    cy = int(cycle[:4])
    cm = int(cycle[4:6])
    source_year = args.source_year if args.source_year > 0 else cy
    source_month = args.source_month if args.source_month > 0 else cm

    log.info(
        "cycle=%s contract=%s~%s v2-as-of=%s raw=%s",
        cycle,
        y_from,
        y_to,
        v2_as,
        raw_dir,
    )
    if not raw_dir.is_dir():
        raise SystemExit(f"raw 폴더 없음: {raw_dir}")
    csvs = list(raw_dir.glob("*.csv"))
    if len(csvs) < 1:
        raise SystemExit(f"CSV 없음: {raw_dir}")

    man = _write_manifest(cycle, raw_dir)
    log.info("manifest: %s (%d csv)", man, len(csvs))

    if args.dry_run:
        if not args.skip_ddl:
            _apply_ddl(dry_run=True)
        if not args.skip_purge:
            _run(
                "purge-dry-run",
                [
                    PY,
                    str(PIPELINE / "purge_land_contract_window.py"),
                    "--cycle-id",
                    cycle,
                    "--dry-run",
                    "--purge-batch-raw",
                    "--source-year",
                    str(source_year),
                    "--source-month",
                    str(source_month),
                ],
                cwd=PIPELINE,
            )
        log.info("dry-run 완료 (jimok group: build_stats_v2/upper group + annual + verify 예정)")
        return

    supply_ready = not args.skip_enrich and ledger_step(REPO, PY, log, "land", "capture", cycle, y_from, y_to)
    if not args.skip_ddl:
        _apply_ddl(dry_run=False)

    if not args.skip_purge:
        _run(
            "purge",
            [
                PY,
                "purge_land_contract_window.py",
                "--cycle-id",
                cycle,
                "--purge-batch-raw",
                "--source-year",
                str(source_year),
                "--source-month",
                str(source_month),
            ],
            cwd=PIPELINE,
        )

    _run(
        "collect",
        [
            PY,
            "collect.py",
            "--mode",
            "excel",
            "--directory",
            str(raw_dir),
            "--format",
            "csv",
            "--source-year",
            str(source_year),
            "--source-month",
            str(source_month),
        ],
        cwd=PIPELINE,
    )

    _run("clean", [PY, "clean.py"], cwd=PIPELINE)

    if not args.skip_dedupe:
        _run(
            "dedupe",
            [PY, "dedupe_land_transactions.py", "--execute", "--rehash"],
            cwd=PIPELINE,
        )

    if not args.skip_stats:
        _run(
            "build_stats_v2",
            [PY, "build_stats_v2.py", "--as-of", v2_as, "--windows", "3,5,7"],
            cwd=PIPELINE,
        )
        _run(
            "build_upper_stats_v2",
            [PY, "build_upper_stats_v2.py", "--as-of", v2_as, "--windows", "3,5,7"],
            cwd=PIPELINE,
        )
        if not args.skip_jimok_group:
            _run_jimok_group_pipeline(v2_as)

    if supply_ready:
        ledger_step(REPO, PY, log, "land", "apply", cycle, y_from, y_to)

    # dedupe 안에도 truncate가 있으나, stats 재구축 중 API가 캐시를 다시 채울 수 있음.
    # cycle 종료 직전 한 번 더 비워 Facts First(H2)를 보장한다.
    if not args.skip_cache_clear:
        log.info("[cache-clear] analysis_cache / analysis_base_cache")
        _truncate_paid_caches()

    snap_script = _SCRIPT_DIR / "snapshot_land_tx_counts.py"
    snap_out = REPO / "clean_snapshots" / cycle / "land_tx_counts_after.json"
    _run("snapshot_tx", [PY, str(snap_script), "--output", str(snap_out)])

    v2_snap = _SCRIPT_DIR / "snapshot_v2_stats.py"
    v2_out = REPO / "stats_snapshots" / cycle / "land_basic_stats_v2_summary.json"
    v2_out.parent.mkdir(parents=True, exist_ok=True)
    _run(
        "snapshot_v2",
        [PY, str(v2_snap), "--as-of", v2_as, "--output", str(v2_out)],
    )
    if not args.skip_stats and not args.skip_jimok_group:
        _publish_completed_stats(v2_as)

    log.info("완료 — 다음: verify_monthly_integrity.py --as-of-month %s", v2_as[:8] + "01")


if __name__ == "__main__":
    main()

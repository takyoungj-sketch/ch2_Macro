"""
MOLIT raw base CSV → built_transactions 적재 (Phase A).

  raw/raw base/상업업무_2021_2026  (유형=일반)
  raw/raw base/공장창고_2021_2026  (유형=일반)
  raw/raw base/단독다가구_2021_2026
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clean import build_region_lookup
from region_mapping import attach_beopjungri_codes, clean_code_columns, log_mapping_coverage

from built.db_utils import get_built_engine, get_land_engine_for_region_copy
from built.import_refined import (
    _clean_code,
    _null_if_nan,
    _tx_hash,
    copy_region_codes_if_empty,
    sync_region_codes_from_land,
)
from built.molit_schemas import FILE_LABEL, RAW_BASE_DIRS, BuiltAssetType
from built.refine_built import read_molit_csv, refine_molit_dataframe
from source_roots import macro_raw_dir

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[2]
# 분석 스크립트가 이 상수를 가져 간다. 월간 기본 경로는 raw_base_dir().
RAW_BASE = REPO / "raw" / "raw base"


def raw_base_dir() -> Path:
    return macro_raw_dir(REPO) / "raw base"
DDL_015 = REPO / "db" / "015_built_transactions.sql"
DDL_028 = REPO / "db" / "028_built_ledger_rebuild.sql"
DDL_029 = REPO / "db" / "029_built_scope_stats.sql"
DDL_067 = REPO / "db" / "067_built_partial_ownership.sql"
DDL_068 = REPO / "db" / "068_built_transaction_enrichment.sql"

DDL_069 = REPO / "db" / "069_built_enrichment_orphan.sql"

BUILT_PATCH_SQL = """
ALTER TABLE built_transactions
    ADD COLUMN IF NOT EXISTS needs_review BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE built_transactions
    ADD COLUMN IF NOT EXISTS mapping_notes TEXT;
CREATE INDEX IF NOT EXISTS ix_built_tx_beopjungri
    ON built_transactions (beopjungri_code)
    WHERE beopjungri_code IS NOT NULL AND btrim(beopjungri_code::text) <> '';
"""

INSERT_STMT = text(
    """
    INSERT INTO built_transactions (
        transaction_hash, asset_type, deal_form,
        addr1, addr2, addr3, addr4, addr5, lot_number,
        road_name, display_address,
        beopjungri_code, sido_code, sigungu_code, eupmyeondong_code,
        trade_year_label, contract_year, contract_month, contract_date,
        zone_type, building_use, building_scale, land_scale, age_bucket,
        price, gross_area, land_area, building_age,
        road_code, road_width_label, floor, deal_type,
        is_partial_ownership, partial_ownership_label,
        is_valid, needs_review, mapping_notes
    ) VALUES (
        :transaction_hash, :asset_type, :deal_form,
        :addr1, :addr2, :addr3, :addr4, :addr5, :lot_number,
        :road_name, :display_address,
        :beopjungri_code, :sido_code, :sigungu_code, :eupmyeondong_code,
        :trade_year_label, :contract_year, :contract_month, :contract_date,
        :zone_type, :building_use, :building_scale, :land_scale, :age_bucket,
        :price, :gross_area, :land_area, :building_age,
        :road_code, :road_width_label, :floor, :deal_type,
        :is_partial_ownership, :partial_ownership_label,
        :is_valid, :needs_review, :mapping_notes
    )
    ON CONFLICT (transaction_hash) DO UPDATE SET
        asset_type = EXCLUDED.asset_type,
        deal_form = EXCLUDED.deal_form,
        addr1 = EXCLUDED.addr1,
        addr2 = EXCLUDED.addr2,
        addr3 = EXCLUDED.addr3,
        addr4 = EXCLUDED.addr4,
        addr5 = EXCLUDED.addr5,
        lot_number = EXCLUDED.lot_number,
        road_name = EXCLUDED.road_name,
        display_address = EXCLUDED.display_address,
        beopjungri_code = EXCLUDED.beopjungri_code,
        sido_code = EXCLUDED.sido_code,
        sigungu_code = EXCLUDED.sigungu_code,
        eupmyeondong_code = EXCLUDED.eupmyeondong_code,
        trade_year_label = EXCLUDED.trade_year_label,
        contract_year = EXCLUDED.contract_year,
        contract_month = EXCLUDED.contract_month,
        contract_date = EXCLUDED.contract_date,
        zone_type = EXCLUDED.zone_type,
        building_use = EXCLUDED.building_use,
        building_scale = EXCLUDED.building_scale,
        land_scale = EXCLUDED.land_scale,
        age_bucket = EXCLUDED.age_bucket,
        price = EXCLUDED.price,
        gross_area = EXCLUDED.gross_area,
        land_area = EXCLUDED.land_area,
        building_age = EXCLUDED.building_age,
        road_code = EXCLUDED.road_code,
        road_width_label = EXCLUDED.road_width_label,
        floor = EXCLUDED.floor,
        deal_type = EXCLUDED.deal_type,
        is_partial_ownership = EXCLUDED.is_partial_ownership,
        partial_ownership_label = EXCLUDED.partial_ownership_label,
        is_valid = EXCLUDED.is_valid,
        needs_review = EXCLUDED.needs_review,
        mapping_notes = EXCLUDED.mapping_notes
    """
)


def ensure_schema(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(DDL_015.read_text(encoding="utf-8")))
        conn.execute(text(BUILT_PATCH_SQL))
        if DDL_028.is_file():
            conn.execute(text(DDL_028.read_text(encoding="utf-8")))
        if DDL_029.is_file():
            conn.execute(text(DDL_029.read_text(encoding="utf-8")))
        if DDL_067.is_file():
            conn.execute(text(DDL_067.read_text(encoding="utf-8")))
        if DDL_068.is_file():
            for stmt in DDL_068.read_text(encoding="utf-8").split(";"):
                s = stmt.strip()
                if s:
                    conn.execute(text(s))
        if DDL_069.is_file():
            for stmt in DDL_069.read_text(encoding="utf-8").split(";"):
                s = stmt.strip()
                if s:
                    conn.execute(text(s))
    parts = ["015 + built patch"]
    if DDL_028.is_file():
        parts.append(DDL_028.name)
    if DDL_029.is_file():
        parts.append(DDL_029.name)
    if DDL_067.is_file():
        parts.append(DDL_067.name)
    if DDL_068.is_file():
        parts.append(DDL_068.name)
    if DDL_069.is_file():
        parts.append(DDL_069.name)
    log.info("schema ready (%s)", " + ".join(parts))


def _json_safe(val):
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    if isinstance(val, float) and pd.isna(val):
        return None
    if hasattr(val, "item"):
        try:
            return val.item()
        except Exception:
            pass
    return val


def _row_to_record(row: pd.Series) -> dict:
    rec = {
        "asset_type": row.get("asset_type"),
        "deal_form": "general",
        "addr1": _null_if_nan(row.get("addr1")),
        "addr2": _null_if_nan(row.get("addr2")),
        "addr3": _null_if_nan(row.get("addr3")),
        "addr4": _null_if_nan(row.get("addr4")),
        "addr5": _null_if_nan(row.get("addr5")),
        "lot_number": _null_if_nan(row.get("lot_number")),
        "road_name": _null_if_nan(row.get("road_name")),
        "display_address": _null_if_nan(row.get("display_address")),
        "trade_year_label": _null_if_nan(row.get("trade_year_label")),
        "contract_year": _null_if_nan(row.get("contract_year")),
        "contract_month": _null_if_nan(row.get("contract_month")),
        "contract_date": _null_if_nan(row.get("contract_date")),
        "zone_type": _null_if_nan(row.get("zone_type")),
        "building_use": _null_if_nan(row.get("building_use")),
        "building_scale": _null_if_nan(row.get("building_scale")),
        "land_scale": _null_if_nan(row.get("land_scale")),
        "age_bucket": _null_if_nan(row.get("age_bucket")),
        "price": _null_if_nan(row.get("price")),
        "gross_area": _null_if_nan(row.get("gross_area")),
        "land_area": _null_if_nan(row.get("land_area")),
        "building_age": _null_if_nan(row.get("building_age")),
        "road_code": None,
        "road_width_label": _null_if_nan(row.get("road_width_label")),
        "floor": _null_if_nan(row.get("floor")),
        "deal_type": _null_if_nan(row.get("deal_type")),
        "is_partial_ownership": bool(row.get("is_partial_ownership"))
        if pd.notna(row.get("is_partial_ownership"))
        else False,
        "partial_ownership_label": _null_if_nan(row.get("partial_ownership_label")),
        "is_valid": True,
        "beopjungri_code": _null_if_nan(row.get("beopjungri_code")),
        "sido_code": _null_if_nan(row.get("sido_code")),
        "sigungu_code": _null_if_nan(row.get("sigungu_code")),
        "eupmyeondong_code": _null_if_nan(row.get("eupmyeondong_code")),
        "needs_review": bool(row.get("needs_review")),
        "mapping_notes": _null_if_nan(row.get("mapping_notes")),
    }
    for ck in ("beopjungri_code", "sido_code", "sigungu_code", "eupmyeondong_code"):
        w = {"sido_code": 2, "sigungu_code": 5, "eupmyeondong_code": 8, "beopjungri_code": 10}.get(ck)
        rec[ck] = _clean_code(rec.get(ck), w)
    rec["transaction_hash"] = _tx_hash(rec)
    return rec


def _append_seen_hashes(path: Path | None, recs: list[dict]) -> None:
    if path is None or not recs:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for rec in recs:
            h = str(rec.get("transaction_hash") or "").strip()
            if h:
                fh.write(h + "\n")


def insert_dataframe(
    df: pd.DataFrame,
    engine,
    *,
    seen_hashes_file: Path | None = None,
) -> tuple[int, int]:
    """Returns (attempted, skipped_by_conflict estimate via batch)."""
    if df.empty:
        return 0, 0
    attempted = 0
    batch: list[dict] = []
    for _, row in df.iterrows():
        batch.append(_row_to_record(row))
        if len(batch) >= 2000:
            with engine.begin() as conn:
                for rec in batch:
                    conn.execute(INSERT_STMT, rec)
            _append_seen_hashes(seen_hashes_file, batch)
            attempted += len(batch)
            batch.clear()
    if batch:
        with engine.begin() as conn:
            for rec in batch:
                conn.execute(INSERT_STMT, rec)
        _append_seen_hashes(seen_hashes_file, batch)
        attempted += len(batch)
    return attempted, 0


def list_csv_files(
    asset_type: BuiltAssetType,
    *,
    year_from: int = 2021,
    year_to: int = 2026,
    sido_prefix: str | None = None,
    raw_dir: Path | None = None,
) -> list[Path]:
    folder = (raw_dir or raw_base_dir()) / RAW_BASE_DIRS[asset_type]
    if not folder.is_dir():
        raise FileNotFoundError(f"raw base folder missing: {folder}")
    paths: list[Path] = []
    for path in sorted(folder.glob("*.csv")):
        if sido_prefix and not path.name.startswith(sido_prefix):
            continue
        from reform_paths_202607 import year_from_csv_name

        year = year_from_csv_name(path.name)
        if year is not None and year_from <= year <= year_to:
            paths.append(path)
    return paths


def purge_sido_transactions(engine, sido_codes: list[str]) -> int:
    codes = [c.strip().zfill(2)[-2:] for c in sido_codes if c.strip()]
    if not codes:
        return 0
    with engine.begin() as conn:
        res = conn.execute(
            text(
                """
                DELETE FROM built_transactions
                WHERE btrim(sido_code::text) = ANY(:sidos)
                """
            ),
            {"sidos": codes},
        )
        n = res.rowcount or 0
    log.info("purged built_transactions sido %s: %d rows", ", ".join(codes), n)
    return n


def ingest_paths(
    paths: list[Path],
    asset_type: BuiltAssetType,
    engine,
    region_maps: dict,
    *,
    seen_hashes_file: Path | None = None,
) -> dict:
    frames: list[pd.DataFrame] = []
    raw_rows = 0
    for path in paths:
        log.info("Reading %s", path.name)
        raw = read_molit_csv(path)
        raw_rows += len(raw)
        part = refine_molit_dataframe(raw, asset_type)
        if not part.empty:
            frames.append(part)
    if not frames:
        return {"files": len(paths), "raw_rows": raw_rows, "refined_rows": 0, "insert_attempted": 0}

    df = pd.concat(frames, ignore_index=True)
    refined_rows = len(df)
    df = attach_beopjungri_codes(df, engine, region_maps=region_maps)
    df = clean_code_columns(df)
    attempted, _ = insert_dataframe(df, engine, seen_hashes_file=seen_hashes_file)
    return {
        "files": len(paths),
        "raw_rows": raw_rows,
        "refined_rows": refined_rows,
        "insert_attempted": attempted,
    }


def truncate_built_transactions(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE built_transactions RESTART IDENTITY"))
    log.info("TRUNCATE built_transactions")


def write_manifest(engine, path: Path, extra: dict) -> None:
    stats: dict = {"generated_at": datetime.now(timezone.utc).isoformat(), **extra}
    with engine.connect() as conn:
        for asset_type in ("commercial", "factory", "detached"):
            row = conn.execute(
                text(
                    """
                    SELECT COUNT(*)::int AS n,
                           COUNT(*) FILTER (WHERE contract_date IS NOT NULL)::int AS with_date,
                           COUNT(*) FILTER (WHERE road_width_label IS NOT NULL)::int AS with_road,
                           COUNT(*) FILTER (WHERE display_address IS NOT NULL)::int AS with_addr,
                           COUNT(*) FILTER (
                               WHERE beopjungri_code IS NOT NULL AND btrim(beopjungri_code::text) <> ''
                           )::int AS mapped
                    FROM built_transactions WHERE asset_type = :t
                    """
                ),
                {"t": asset_type},
            ).one()
            stats[asset_type] = {
                "count": row.n,
                "contract_date": row.with_date,
                "road_width_label": row.with_road,
                "display_address": row.with_addr,
                "beopjungri_mapped": row.mapped,
            }
        stats["total"] = conn.execute(text("SELECT COUNT(*)::int FROM built_transactions")).scalar()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("manifest written: %s", path)


def main() -> None:
    p = argparse.ArgumentParser(description="MOLIT raw base → built_transactions (Phase A)")
    p.add_argument("--commercial-only", action="store_true")
    p.add_argument("--factory-only", action="store_true")
    p.add_argument("--detached-only", action="store_true")
    p.add_argument("--truncate", action="store_true", help="TRUNCATE built_transactions before ingest")
    p.add_argument("--refresh-region-codes", action="store_true")
    p.add_argument("--smoke", action="store_true", help="서울 2021 CSV만")
    p.add_argument("--year-from", type=int, default=2021)
    p.add_argument("--year-to", type=int, default=2026)
    p.add_argument(
        "--sido-prefix",
        action="append",
        default=[],
        help="파일명 시도 접두 (반복 가능). 미지정 시 전국",
    )
    p.add_argument(
        "--purge-sido",
        default="",
        help="쉼표 구분 시도 2자리 — 해당 거래 DELETE 후 ingest",
    )
    p.add_argument(
        "--paths-file",
        type=Path,
        default=None,
        help="ingest 할 CSV 경로 목록 (한 줄에 하나). 지정 시 raw base 탐색 생략",
    )
    p.add_argument(
        "--manifest",
        type=Path,
        default=REPO / "logs" / "built_rebuild_manifest.json",
    )
    p.add_argument(
        "--seen-hashes-file",
        type=Path,
        default=None,
        help="이번 ingest hash 목록 (한 줄에 하나). 월간 stale purge 용",
    )
    args = p.parse_args()

    only_flags = sum([args.commercial_only, args.factory_only, args.detached_only])
    if only_flags > 1:
        raise SystemExit("--*-only flags are mutually exclusive")

    built = get_built_engine()
    land = get_land_engine_for_region_copy()
    ensure_schema(built)
    if args.refresh_region_codes:
        sync_region_codes_from_land(built, land, force=True)
    else:
        copy_region_codes_if_empty(built, land)

    if args.truncate:
        truncate_built_transactions(built)

    if args.purge_sido.strip():
        purge_sido_transactions(
            built,
            [c.strip() for c in args.purge_sido.split(",") if c.strip()],
        )

    region_maps = build_region_lookup(built)
    sido_prefixes = args.sido_prefix or []
    year_from = 2021 if args.smoke else args.year_from
    year_to = 2021 if args.smoke else args.year_to

    explicit_paths: list[Path] | None = None
    if args.paths_file and args.paths_file.is_file():
        explicit_paths = [
            Path(line.strip())
            for line in args.paths_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    run_all = only_flags == 0
    ingest_log: dict = {"smoke": args.smoke, "ingest": {}}
    hashes_file = args.seen_hashes_file
    if hashes_file is not None:
        hashes_file.parent.mkdir(parents=True, exist_ok=True)
        hashes_file.write_text("", encoding="utf-8")

    for asset_type in ("commercial", "factory", "detached"):
        if not run_all and not getattr(args, f"{asset_type}_only"):
            continue
        if explicit_paths is not None:
            label = FILE_LABEL[asset_type]  # noqa: F841 — filter by label in filename
            paths = [p for p in explicit_paths if f"_{FILE_LABEL[asset_type]}_" in p.name]
        elif sido_prefixes:
            paths = []
            for pref in sido_prefixes:
                paths.extend(
                    list_csv_files(
                        asset_type,  # type: ignore[arg-type]
                        year_from=year_from,
                        year_to=year_to,
                        sido_prefix=pref,
                    )
                )
        else:
            paths = list_csv_files(
                asset_type,  # type: ignore[arg-type]
                year_from=year_from,
                year_to=year_to,
                sido_prefix="서울특별시" if args.smoke else None,
            )
        if not paths:
            log.warning("no CSV files for %s", asset_type)
            continue
        stats = ingest_paths(
            paths, asset_type, built, region_maps, seen_hashes_file=hashes_file
        )  # type: ignore[arg-type]
        ingest_log["ingest"][asset_type] = stats
        log_mapping_coverage(built, "built_transactions", asset_type=asset_type)

    write_manifest(built, args.manifest, ingest_log)

    with built.connect() as conn:
        for t in ("commercial", "factory", "detached"):
            n = conn.execute(
                text("SELECT COUNT(*) FROM built_transactions WHERE asset_type=:t"),
                {"t": t},
            ).scalar()
            log.info("built_transactions.%s = %s", t, n)


if __name__ == "__main__":
    main()

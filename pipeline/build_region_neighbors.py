"""
행정구역 위상 인접 그래프 빌드 → land_stats.region_neighbors

예시 (repo root):
  python pipeline/build_region_neighbors.py --sigungu 43113
  python pipeline/build_region_neighbors.py --sido 43
  python pipeline/build_region_neighbors.py --all
  python pipeline/build_region_neighbors.py --all --skip-existing

파일 출력 모드 (리 + 법정동 혼합, DB에 쓰지 않음):
  python pipeline/build_region_neighbors.py --sigungu 43111,43113 --output <폴더>
  python pipeline/build_region_neighbors.py --all --output <폴더> [--max-calls N]
  시군구별 원자료를 <폴더>/raw 에 두고, 다시 실행하면 저장된 시군구는 건너뛴다.
  coverage.json status: complete / complete_with_exclusions 는 종료 코드 0(교체 가능),
  incomplete 는 2 — 그 결과로 DB를 교체하지 않는다.
  알려진 폐지 시군구(KNOWN_RETIRED_SIGUNGU, --retired-sigungu 코드=사유)는 VWorld 리·동이
  모두 0건일 때만 excluded_known 이고, 1건이라도 오면 incomplete 다.

필요: VWORLD_API_KEY, DATABASE_URL (backend/.env), shapely
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_BACKEND = _ROOT / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))
if str(_ROOT / "pipeline") not in sys.path:
    sys.path.insert(0, str(_ROOT / "pipeline"))

from dotenv import load_dotenv
from sqlalchemy import bindparam, create_engine, text

load_dotenv(_BACKEND / ".env")

_LOG_DIR = _ROOT / "pipeline" / "logs"
_LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(_LOG_DIR / "region_neighbors_build.log", encoding="utf-8"),
    ],
)
_LOG = logging.getLogger("build_region_neighbors")

try:
    from shapely import STRtree
    from shapely.geometry import shape
    from shapely.ops import unary_union
except ImportError as exc:  # pragma: no cover
    raise SystemExit("shapely 필요: pip install shapely") from exc

from app.map.selectability import load_beopjungri_code_info  # noqa: E402
from app.map.vworld_client import (  # noqa: E402
    _stamp_ch2_codes,
    bbox_from_features,
    box_geom_filter,
    expand_bbox,
    fetch_features_soft,
    fetch_layer_page,
)

_BUFFER_DEG = 0.00005


def _database_url() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        url = "postgresql+psycopg2://postgres:password@localhost:5432/land_stats"
    return url


def _vworld_creds() -> tuple[str, str]:
    key = (os.environ.get("VWORLD_API_KEY") or "").strip()
    domain = (os.environ.get("VWORLD_API_DOMAIN") or "localhost").strip()
    if not key:
        raise SystemExit("VWORLD_API_KEY 없음")
    return key, domain


def _code_of(feat: dict, *, level: str = "eupmyeondong") -> str | None:
    props = feat.get("properties") or {}
    if level == "beopjungri":
        code = props.get("ch2_code") or props.get("li_cd")
        if code is None:
            return None
        s = str(code).strip()
        # 리: 10자리. …00(법정동)은 리 그래프에서 제외
        if len(s) >= 10 and not s.endswith("00"):
            return s[:10]
        return None
    code = props.get("ch2_code") or props.get("emd_cd")
    if code is None:
        return None
    s = str(code).strip()
    if len(s) >= 10 and s.endswith("00"):
        s = s[:8]
    elif len(s) > 8:
        s = s[:8]
    return s or None


def fetch_emd_for_sigungu(api_key: str, domain: str, sig5: str) -> list[dict]:
    attr = f"emd_cd:like:{sig5}%"
    fc = fetch_features_soft(
        api_key=api_key,
        domain=domain,
        level="eupmyeondong",
        attr_filter=attr,
        size=1000,
    )
    _stamp_ch2_codes(
        fc.get("features") or [],
        request_level="eupmyeondong",
        effective_level="eupmyeondong",
    )
    return list(fc.get("features") or [])


def fetch_ri_for_sigungu(api_key: str, domain: str, sig5: str) -> list[dict]:
    attr = f"li_cd:like:{sig5}%"
    fc = fetch_features_soft(
        api_key=api_key,
        domain=domain,
        level="beopjungri_ri",
        attr_filter=attr,
        size=1000,
    )
    feats = list(fc.get("features") or [])
    _stamp_ch2_codes(
        feats,
        request_level="beopjungri",
        effective_level="beopjungri_ri",
    )
    if len(feats) >= 1000:
        _LOG.warning("sigungu=%s RI fetch hit size=1000 — may be truncated", sig5)
    return feats


def fetch_emd_near_bbox(
    api_key: str,
    domain: str,
    bbox: tuple[float, float, float, float],
    *,
    pad_deg: float = 0.04,
) -> list[dict]:
    padded = expand_bbox(bbox, pad_deg)
    geom = box_geom_filter(padded)
    fc = fetch_features_soft(
        api_key=api_key,
        domain=domain,
        level="eupmyeondong",
        geom_filter=geom,
        size=1000,
    )
    _stamp_ch2_codes(
        fc.get("features") or [],
        request_level="eupmyeondong",
        effective_level="eupmyeondong",
    )
    return list(fc.get("features") or [])


def fetch_ri_near_bbox(
    api_key: str,
    domain: str,
    bbox: tuple[float, float, float, float],
    *,
    pad_deg: float = 0.04,
) -> list[dict]:
    padded = expand_bbox(bbox, pad_deg)
    geom = box_geom_filter(padded)
    fc = fetch_features_soft(
        api_key=api_key,
        domain=domain,
        level="beopjungri_ri",
        geom_filter=geom,
        size=1000,
    )
    feats = list(fc.get("features") or [])
    _stamp_ch2_codes(
        feats,
        request_level="beopjungri",
        effective_level="beopjungri_ri",
    )
    return feats


def merge_features_by_code(*groups: list[dict], level: str = "eupmyeondong") -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for group in groups:
        for feat in group:
            code = _code_of(feat, level=level)
            if not code or code in seen:
                continue
            seen.add(code)
            out.append(feat)
    return out


def list_sigungu_codes(api_key: str, domain: str, sido2: str | None = None) -> list[str]:
    attr = f"sig_cd:like:{sido2}%" if sido2 else None
    fc = fetch_features_soft(
        api_key=api_key,
        domain=domain,
        level="sigungu",
        attr_filter=attr,
        size=1000,
    )
    out: list[str] = []
    seen: set[str] = set()
    for feat in fc.get("features") or []:
        props = feat.get("properties") or {}
        sig = str(props.get("sig_cd") or "").strip()
        if len(sig) < 5:
            continue
        sig5 = sig[:5]
        if sig5 in seen:
            continue
        seen.add(sig5)
        out.append(sig5)
    return sorted(out)


# 시도 코드 (행정개편 포함). VWorld 시도 레이어 JSON 오류 시 폴백.
_SIDO_CODES_FALLBACK = [
    "11",  # 서울
    "26",  # 부산
    "27",  # 대구
    "28",  # 인천
    "29",  # 광주
    "30",  # 대전
    "31",  # 울산
    "36",  # 세종
    "41",  # 경기
    "42",  # 강원(구)
    "43",  # 충북
    "44",  # 충남
    "45",  # 전북(구)
    "46",  # 전남
    "47",  # 경북
    "48",  # 경남
    "50",  # 제주
    "51",  # 강원(신)
    "52",  # 전북(신)
]


def list_sigungu_from_db(engine, *, level: str = "eupmyeondong") -> list[str]:
    """land_stats.region_codes 에서 시군구 5자리 목록."""
    if level == "beopjungri":
        # 리가 실제로 있는 시군구만 (법정동 …00 제외)
        sql = """
            SELECT DISTINCT LEFT(beopjungri_code, 5) AS sig
            FROM region_codes
            WHERE beopjungri_code IS NOT NULL
              AND LENGTH(TRIM(beopjungri_code)) >= 10
              AND RIGHT(TRIM(beopjungri_code), 2) <> '00'
            ORDER BY 1
        """
    else:
        sql = """
            SELECT DISTINCT LEFT(eupmyeondong_code, 5) AS sig
            FROM region_codes
            WHERE eupmyeondong_code IS NOT NULL
              AND LENGTH(TRIM(eupmyeondong_code)) >= 5
            ORDER BY 1
        """
    with engine.connect() as conn:
        rows = conn.execute(text(sql)).fetchall()
    out = [str(r[0]).strip() for r in rows if r[0] and str(r[0]).strip()]
    return sorted({s[:5] for s in out if len(s) >= 5})


def list_all_sido_codes(api_key: str, domain: str) -> list[str]:
    try:
        fc = fetch_features_soft(
            api_key=api_key,
            domain=domain,
            level="sido",
            size=100,
        )
    except Exception as exc:
        _LOG.warning("VWorld sido list failed (%s) — using fallback codes", exc)
        return list(_SIDO_CODES_FALLBACK)

    out: list[str] = []
    seen: set[str] = set()
    for feat in fc.get("features") or []:
        props = feat.get("properties") or {}
        code = str(props.get("ctprvn_cd") or props.get("ch2_code") or "").strip()
        if len(code) < 2:
            continue
        s2 = code[:2]
        if s2 in seen:
            continue
        seen.add(s2)
        out.append(s2)
    if len(out) < 10:
        _LOG.warning("sido list short (%d) — using fallback", len(out))
        return list(_SIDO_CODES_FALLBACK)
    # 신코드 보강
    for s2 in _SIDO_CODES_FALLBACK:
        if s2 not in seen:
            out.append(s2)
    return sorted(set(out))


def _prepare_geometry(code: str, geom: dict):
    """인접 판정용 형상. 빈 형상·실패는 None."""
    try:
        g = shape(geom)
        if g.is_empty:
            return None
        if not g.is_valid:
            g = g.buffer(0)
        return g
    except Exception as exc:
        _LOG.warning("skip geom %s: %s", code, exc)
        return None


def _is_adjacent(gi, gi_buf, gj) -> bool:
    return gi_buf.intersects(gj) or gi.touches(gj) or gi.intersects(gj)


def build_edges(
    features: list[dict],
    *,
    level: str = "eupmyeondong",
    buffer_m_deg: float = _BUFFER_DEG,
) -> set[tuple[str, str]]:
    items: list[tuple[str, object]] = []
    for feat in features:
        code = _code_of(feat, level=level)
        geom = feat.get("geometry")
        if not code or not geom:
            continue
        g = _prepare_geometry(code, geom)
        if g is not None:
            items.append((code, g))

    edges: set[tuple[str, str]] = set()
    n = len(items)
    for i in range(n):
        ci, gi = items[i]
        gi_buf = gi.buffer(buffer_m_deg)
        for j in range(i + 1, n):
            cj, gj = items[j]
            if ci == cj:
                continue
            try:
                if _is_adjacent(gi, gi_buf, gj):
                    a, b = (ci, cj) if ci < cj else (cj, ci)
                    edges.add((a, b))
            except Exception:
                continue
    return edges


def upsert_edges(engine, *, level: str, edges: set[tuple[str, str]], replace_codes: set[str] | None):
    pairs: list[dict] = []
    for a, b in edges:
        pairs.append({"level": level, "code": a, "neighbor": b})
        pairs.append({"level": level, "code": b, "neighbor": a})

    with engine.begin() as conn:
        if replace_codes:
            codes_list = sorted(replace_codes)
            # expanding IN 은 대량일 때 청크
            chunk = 500
            for i in range(0, len(codes_list), chunk):
                part = codes_list[i : i + chunk]
                conn.execute(
                    text(
                        """
                        DELETE FROM region_neighbors
                        WHERE level = :level
                          AND (code IN :codes OR neighbor_code IN :codes)
                        """
                    ).bindparams(bindparam("codes", expanding=True)),
                    {"level": level, "codes": part},
                )
        if pairs:
            conn.execute(
                text(
                    """
                    INSERT INTO region_neighbors (level, code, neighbor_code)
                    VALUES (:level, :code, :neighbor)
                    ON CONFLICT DO NOTHING
                    """
                ),
                pairs,
            )
    _LOG.info("upserted directed edges~%d (undirected=%d)", len(pairs), len(edges))


def ensure_region_neighbors_table(engine) -> None:
    ddl = """
    CREATE TABLE IF NOT EXISTS region_neighbors (
        level TEXT NOT NULL,
        code TEXT NOT NULL,
        neighbor_code TEXT NOT NULL,
        PRIMARY KEY (level, code, neighbor_code),
        CONSTRAINT region_neighbors_level_chk
            CHECK (level IN ('eupmyeondong', 'beopjungri')),
        CONSTRAINT region_neighbors_neq_chk
            CHECK (code <> neighbor_code)
    );
    """
    idx1 = "CREATE INDEX IF NOT EXISTS idx_region_neighbors_code ON region_neighbors (level, code);"
    idx2 = (
        "CREATE INDEX IF NOT EXISTS idx_region_neighbors_neighbor "
        "ON region_neighbors (level, neighbor_code);"
    )
    with engine.begin() as conn:
        conn.execute(text(ddl))
        conn.execute(text(idx1))
        conn.execute(text(idx2))


def sigungu_already_built(engine, *, level: str, sig5: str) -> bool:
    """시군구 그래프가 카탈로그 대비 충분히 채워졌으면 skip.

    링 빌드만 타고 코드 몇 개만 있는 경우(세종 36110 등)는 재빌드한다.
    """
    pref = f"{sig5}%"
    with engine.connect() as conn:
        n_graph = conn.execute(
            text(
                """
                SELECT COUNT(DISTINCT code) FROM region_neighbors
                WHERE level = :level
                  AND code LIKE :pref
                """
            ),
            {"level": level, "pref": pref},
        ).scalar()
        if level == "beopjungri":
            n_cat = conn.execute(
                text(
                    """
                    SELECT COUNT(DISTINCT TRIM(beopjungri_code))
                    FROM region_codes
                    WHERE beopjungri_code IS NOT NULL
                      AND LENGTH(TRIM(beopjungri_code)) >= 10
                      AND RIGHT(TRIM(beopjungri_code), 2) <> '00'
                      AND LEFT(TRIM(beopjungri_code), 5) = :sig5
                    """
                ),
                {"sig5": sig5},
            ).scalar()
        else:
            n_cat = conn.execute(
                text(
                    """
                    SELECT COUNT(DISTINCT TRIM(eupmyeondong_code))
                    FROM region_codes
                    WHERE eupmyeondong_code IS NOT NULL
                      AND LENGTH(TRIM(eupmyeondong_code)) >= 8
                      AND LEFT(TRIM(eupmyeondong_code), 5) = :sig5
                    """
                ),
                {"sig5": sig5},
            ).scalar()
    graph_n = int(n_graph or 0)
    cat_n = int(n_cat or 0)
    if cat_n <= 0:
        return graph_n > 0
    return graph_n >= max(1, int(0.8 * cat_n))


def build_one_sigungu(
    engine,
    *,
    api_key: str,
    domain: str,
    level: str,
    sig5: str,
) -> tuple[int, int]:
    """Returns (feature_count, undirected_edge_count)."""
    if level == "beopjungri":
        core = fetch_ri_for_sigungu(api_key, domain, sig5)
        code_level = "beopjungri"
    else:
        core = fetch_emd_for_sigungu(api_key, domain, sig5)
        code_level = "eupmyeondong"

    primary_codes = {c for c in (_code_of(f, level=code_level) for f in core) if c}
    if not primary_codes:
        _LOG.warning("sigungu=%s level=%s no features", sig5, level)
        return 0, 0
    bbox = bbox_from_features(core)
    ring: list[dict] = []
    if bbox:
        if level == "beopjungri":
            ring = fetch_ri_near_bbox(api_key, domain, bbox, pad_deg=0.04)
        else:
            ring = fetch_emd_near_bbox(api_key, domain, bbox, pad_deg=0.04)
    features = merge_features_by_code(core, ring, level=code_level)
    edges = build_edges(features, level=code_level)
    edges = {(a, b) for a, b in edges if a in primary_codes or b in primary_codes}
    upsert_edges(engine, level=level, edges=edges, replace_codes=primary_codes)
    return len(features), len(edges)


# ---------------------------------------------------------------------------
# 파일 출력 모드 (IMP-014 2a): 리 + 법정동, 시군구 core 수집 → 한 번에 edge 계산.
# DB는 region_codes 읽기만 한다.
# ---------------------------------------------------------------------------

# kind → (VWorld 레이어, 코드 속성)
_FILE_LAYERS = {
    "ri": ("LT_C_ADRI_INFO", "li_cd"),
    "dong": ("LT_C_ADEMD_INFO", "emd_cd"),
}
_MAX_RETRIES = 3
_OVERLAP_MIN_M2 = 1000.0
_RAW_VERSION = 1
# 폐지됐지만 대장에 활성 코드가 남은 시군구. 대장이 정리되면 항목을 지운다.
KNOWN_RETIRED_SIGUNGU = {
    "41590": "화성 일반구 분리(2026), 대장 정리 대기 — DECISION_화성대장_v3",
}
_OK_STATUSES = ("complete", "complete_with_exclusions")


class CallLimitReached(Exception):
    """--max-calls 에 도달."""


class FetchFailed(Exception):
    """재시도까지 모두 실패."""


class CallCounter:
    def __init__(self, max_calls: int | None = None):
        self.max_calls = max_calls
        self.calls = 0
        self.retries = 0
        self.by_layer: dict[str, int] = {}

    def take(self, layer: str) -> None:
        if self.max_calls is not None and self.calls >= self.max_calls:
            raise CallLimitReached(f"VWorld 호출 상한 {self.max_calls} 도달")
        self.calls += 1
        self.by_layer[layer] = self.by_layer.get(layer, 0) + 1


def fetch_layer_all(
    *,
    api_key: str,
    domain: str,
    kind: str,
    sig5: str,
    counter: CallCounter,
    fetch_page=fetch_layer_page,
    sleep=time.sleep,
) -> dict:
    """한 시군구·한 레이어를 전체 건수만큼 받는다. complete=False 면 모자란 것."""
    layer, field = _FILE_LAYERS[kind]
    features: list[dict] = []
    seen: set[str] = set()
    raw_count = 0
    retries = 0
    page = 0
    total = None
    while True:
        page += 1
        for attempt in range(_MAX_RETRIES + 1):
            counter.take(layer)
            try:
                result = fetch_page(
                    api_key=api_key,
                    domain=domain,
                    data=layer,
                    attr_filter=f"{field}:like:{sig5}%",
                    page=page,
                )
                break
            except Exception as exc:
                if attempt == _MAX_RETRIES:
                    raise FetchFailed(f"{layer} page={page}: {type(exc).__name__}") from None
                retries += 1
                counter.retries += 1
                sleep(2**attempt)
        total = result["total"]
        raw_count += result["raw_count"]
        codes = {str((f.get("properties") or {}).get(field) or "") for f in result["features"]}
        new_codes = codes - seen
        seen |= codes
        features.extend(result["features"])
        if total is None or raw_count >= total:
            break
        page_total = result.get("page_total")
        if not result["raw_count"] or not new_codes or (page_total and page >= page_total):
            break
    return {
        "features": features,
        "total": total,
        "raw_count": raw_count,
        "pages": page,
        "retries": retries,
        "complete": total is not None and raw_count >= total,
    }


def load_catalog(conn) -> dict[str, str]:
    """활성 법정코드 → ri | dong. 판정 표·조건은 IMP-013 selectability 와 같다."""
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT btrim(beopjungri_code::text) AS code
            FROM region_codes
            WHERE beopjungri_code IS NOT NULL AND COALESCE(is_active, TRUE)
            """
        )
    ).fetchall()
    codes = [str(r[0]) for r in rows if r[0] and len(str(r[0])) == 10 and str(r[0]).isdigit()]
    return {c: k for c, k in classify_legal_codes(conn, codes).items() if k in ("ri", "dong")}


def classify_legal_codes(conn, codes: list[str]) -> dict[str, str]:
    """10자리 코드 → ri | dong | eupmyeon | unknown.

    selectability 의 활성 코드·리 자식 조회를 쓴다. 같은 8자리에 활성 리 자식이
    있는 부모는 활성 행이 있어도 읍·면이다.
    """
    info = load_beopjungri_code_info(conn, codes)
    out: dict[str, str] = {}
    for code in codes:
        if not code.endswith("00"):
            out[code] = "ri" if code in info.active_codes else "unknown"
        elif code[:8] in info.active_ri_parent_prefixes:
            out[code] = "eupmyeon"
        elif code in info.active_codes:
            out[code] = "dong"
        else:
            out[code] = "unknown"
    return out


def _write_json(path: Path, payload) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _write_csv(path: Path, header: list[str], rows) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def collect_sigungu(
    *,
    raw_dir: Path,
    sig5: str,
    expected: dict[str, int],
    api_key: str,
    domain: str,
    counter: CallCounter,
    fetch_page=fetch_layer_page,
    sleep=time.sleep,
    save: bool = True,
) -> tuple[dict, bool]:
    """(원자료, 재개 여부). 모자란 수집은 저장하지 않아 다시 실행하면 새로 받는다."""
    raw_path = raw_dir / f"{sig5}.json"
    if raw_path.is_file():
        saved = json.loads(raw_path.read_text(encoding="utf-8"))
        if saved.get("version") == _RAW_VERSION and saved.get("sigungu") == sig5:
            return saved, True
    record: dict = {"version": _RAW_VERSION, "sigungu": sig5, "layers": {}, "errors": []}
    for kind in _FILE_LAYERS:
        got = fetch_layer_all(
            api_key=api_key,
            domain=domain,
            kind=kind,
            sig5=sig5,
            counter=counter,
            fetch_page=fetch_page,
            sleep=sleep,
        )
        record["layers"][kind] = got
        if got["total"] is None:
            record["errors"].append(f"total_missing:{kind}")
        elif not got["complete"]:
            record["errors"].append(f"page_short:{kind}")
        elif expected.get(kind, 0) > 0 and not got["features"]:
            record["errors"].append(f"empty:{kind}")
    if save and not record["errors"]:
        _write_json(raw_path, record)
    return record, False


def _returned_nothing(record: dict) -> bool:
    """리·동 두 레이어 모두 정상 응답이 0건. total 이 없으면 0건으로 보지 않는다."""
    return all(
        got["total"] == 0 and not got["raw_count"] and not got["features"]
        for got in (record["layers"][kind] for kind in _FILE_LAYERS)
    )


def _has_any_result(record: dict) -> bool:
    return any(
        got["total"] or got["raw_count"] or got["features"]
        for got in (record["layers"][kind] for kind in _FILE_LAYERS)
    )


def _excluded_row(record: dict, expected: dict[str, int], reason: str) -> dict:
    layers = record["layers"]
    return {
        "status": "excluded_known",
        "reasons": [reason],
        "catalog_ri": expected["ri"],
        "catalog_dong": expected["dong"],
        "catalog_codes": expected["ri"] + expected["dong"],
        "collected_ri": 0,
        "collected_dong": 0,
        "pages": {k: layers[k]["pages"] for k in _FILE_LAYERS},
        "retries": {k: layers[k]["retries"] for k in _FILE_LAYERS},
    }


def sigungu_nodes(conn, record: dict, catalog: dict[str, str]) -> tuple[dict, dict]:
    """원자료 → (nodes{code: {kind,name,geometry}}, coverage 행)."""
    sig5 = record["sigungu"]
    parts: dict[str, list] = {}
    meta: dict[str, tuple[str, str]] = {}
    reasons = list(record.get("errors") or [])
    layers = record["layers"]

    ri_features = [dict(f, properties=dict(f.get("properties") or {})) for f in layers["ri"]["features"]]
    _stamp_ch2_codes(ri_features, request_level="beopjungri", effective_level="beopjungri_ri")
    dong_features = [dict(f, properties=dict(f.get("properties") or {})) for f in layers["dong"]["features"]]
    _stamp_ch2_codes(dong_features, request_level="beopjungri", effective_level="eupmyeondong")
    emd_codes = sorted(
        {c for c in (str(f["properties"].get("ch2_code") or "") for f in dong_features) if len(c) == 10}
    )
    emd_kind = classify_legal_codes(conn, emd_codes)

    skipped_geometry: list[str] = []

    def add(code: str, kind: str, name, feature: dict) -> None:
        geom = _prepare_geometry(code, feature["geometry"]) if feature.get("geometry") else None
        if geom is None:
            skipped_geometry.append(code)
            return
        parts.setdefault(code, []).append(geom)
        meta[code] = (kind, str(name or "").strip())

    for feature in ri_features:
        code = _code_of(feature, level="beopjungri")
        if code:
            add(code, "ri", feature["properties"].get("li_kor_nm"), feature)
    for feature in dong_features:
        code = str(feature["properties"].get("ch2_code") or "")
        if emd_kind.get(code) == "dong":
            add(code, "dong", feature["properties"].get("emd_kor_nm"), feature)

    nodes = {}
    for code, geoms in parts.items():
        kind, name = meta[code]
        geometry = geoms[0] if len(geoms) == 1 else unary_union(geoms)
        nodes[code] = {"kind": kind, "name": name, "sigungu5": sig5, "geometry": geometry}

    catalog_codes = {k: {c for c, v in catalog.items() if v == k and c[:5] == sig5} for k in _FILE_LAYERS}
    got_codes = {k: {c for c, n in nodes.items() if n["kind"] == k} for k in _FILE_LAYERS}
    unknown_emd = sorted(c for c, k in emd_kind.items() if k == "unknown")
    for kind in _FILE_LAYERS:
        if catalog_codes[kind] and not got_codes[kind] and f"empty:{kind}" not in reasons:
            reasons.append(f"empty:{kind}")
        received = layers[kind]
        if received["raw_count"] > len(received["features"]):
            reasons.append(f"geometry_missing:{kind}")
    if skipped_geometry:
        reasons.append("geometry_unusable")
    if not catalog_codes["ri"] and not catalog_codes["dong"]:
        reasons.append("not_in_catalog")

    row = {
        "status": "incomplete" if reasons else "complete",
        "reasons": reasons,
        "catalog_ri": len(catalog_codes["ri"]),
        "catalog_dong": len(catalog_codes["dong"]),
        "collected_ri": len(got_codes["ri"]),
        "collected_dong": len(got_codes["dong"]),
        "excluded_eupmyeon": sum(1 for k in emd_kind.values() if k == "eupmyeon"),
        "catalog_only": sorted(
            (catalog_codes["ri"] - got_codes["ri"]) | (catalog_codes["dong"] - got_codes["dong"])
        ),
        "vworld_only": sorted(
            (got_codes["ri"] - catalog_codes["ri"]) | set(unknown_emd)
        ),
        "skipped_geometry": sorted(skipped_geometry),
        "duplicate_features": sum(len(g) - 1 for g in parts.values()),
        "pages": {k: layers[k]["pages"] for k in _FILE_LAYERS},
        "retries": {k: layers[k]["retries"] for k in _FILE_LAYERS},
    }
    return nodes, row


def compute_edges_indexed(
    geometries: dict[str, object],
    *,
    buffer_m_deg: float = _BUFFER_DEG,
) -> tuple[set[tuple[str, str]], list[tuple[str, str]]]:
    """전체 노드를 한 번에 판정. 공간 색인은 후보만 줄이고 판정은 build_edges 와 같다.

    (무방향 edge, 판정 중 오류가 난 쌍)
    """
    codes = sorted(geometries)
    geoms = [geometries[c] for c in codes]
    edges: set[tuple[str, str]] = set()
    errors: list[tuple[str, str]] = []
    if not geoms:
        return edges, errors
    tree = STRtree(geoms)
    for i, gi in enumerate(geoms):
        gi_buf = gi.buffer(buffer_m_deg)
        for j in sorted(int(x) for x in tree.query(gi_buf)):
            if j <= i:
                continue
            try:
                if _is_adjacent(gi, gi_buf, geoms[j]):
                    edges.add((codes[i], codes[j]))
            except Exception:
                errors.append((codes[i], codes[j]))
    return edges, errors


def overlap_area_m2(a, b) -> float:
    """교집합 면적 근사(㎡): 경위도 면적 × 교집합 중심 위도의 도당 길이."""
    inter = a.intersection(b)
    if inter.is_empty or inter.area <= 0:
        return 0.0
    lat = math.radians(inter.centroid.y)
    return inter.area * (111_320.0 * math.cos(lat)) * 110_574.0


def find_overlaps(geometries: dict, edges: set) -> list[tuple[str, str, float]]:
    out = []
    for a, b in sorted(edges):
        try:
            area = overlap_area_m2(geometries[a], geometries[b])
        except Exception as exc:
            _LOG.warning("overlap failed %s-%s: %s", a, b, type(exc).__name__)
            continue
        if area > _OVERLAP_MIN_M2:
            out.append((a, b, round(area, 1)))
    return out


def _peak_memory_mb() -> float | None:
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t)
                    for name in (
                        "PeakWorkingSetSize",
                        "WorkingSetSize",
                        "QuotaPeakPagedPoolUsage",
                        "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage",
                        "QuotaNonPagedPoolUsage",
                        "PagefileUsage",
                        "PeakPagefileUsage",
                    )
                ]

            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel = ctypes.WinDLL("kernel32")
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            if not kernel.K32GetProcessMemoryInfo(
                kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
            ):
                return None
            return round(counters.PeakWorkingSetSize / 1024 / 1024, 1)
        import resource

        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    except Exception:
        return None


def _head_commit() -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10
        )
        return result.stdout.strip() or None
    except Exception:
        return None


def _checked_output_dir(raw: str) -> Path:
    if not str(raw).strip():
        raise SystemExit("--output 폴더가 비었음")
    out = Path(raw).resolve()
    if out.parent == out or out in (Path.home().resolve(), _ROOT):
        raise SystemExit("--output 에 드라이브 루트·사용자 폴더·저장소 루트는 쓸 수 없음")
    return out


def build_to_files(
    conn,
    *,
    out_dir: Path,
    targets: list[str] | None,
    sido: str | None,
    api_key: str,
    domain: str,
    max_calls: int | None = None,
    sleep_between: float = 0.0,
    fetch_page=fetch_layer_page,
    sleep=time.sleep,
    retired: dict[str, str] | None = None,
) -> dict:
    """수집 → 노드 → edge → 파일. targets/sido 가 모두 없으면 전국.

    retired 는 KNOWN_RETIRED_SIGUNGU 에 더할 항목.
    """
    retired = {**KNOWN_RETIRED_SIGUNGU, **(retired or {})}
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    t0 = time.time()
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    catalog = load_catalog(conn)
    catalog_sigs = sorted({c[:5] for c in catalog})
    if targets:
        sig_list = sorted(set(targets))
        scope = "partial"
    elif sido:
        sig_list = [s for s in catalog_sigs if s.startswith(sido)]
        scope = "partial"
    else:
        sig_list = catalog_sigs
        scope = "all"
    _LOG.info("file mode target sigungu=%d scope=%s", len(sig_list), scope)

    run = {
        "base_commit": _head_commit(),
        "started_at": started,
        "status": "running",
        "scope": scope,
        "target_sigungu": sig_list,
    }
    _write_json(out_dir / "run.json", run)

    counter = CallCounter(max_calls)
    nodes: dict[str, dict] = {}
    rows: dict[str, dict] = {}
    resumed = 0
    stopped: str | None = None
    for index, sig5 in enumerate(sig_list, start=1):
        if stopped and not (raw_dir / f"{sig5}.json").is_file():
            rows[sig5] = {"status": "incomplete", "reasons": [stopped]}
            continue
        expected = {k: sum(1 for c, v in catalog.items() if v == k and c[:5] == sig5) for k in _FILE_LAYERS}
        try:
            record, was_saved = collect_sigungu(
                raw_dir=raw_dir,
                sig5=sig5,
                expected=expected,
                api_key=api_key,
                domain=domain,
                counter=counter,
                fetch_page=fetch_page,
                sleep=sleep,
                save=sig5 not in retired,
            )
            if sig5 in retired and _returned_nothing(record):
                sig_nodes, row = {}, _excluded_row(record, expected, retired[sig5])
            else:
                sig_nodes, row = sigungu_nodes(conn, record, catalog)
                if sig5 in retired and _has_any_result(record):
                    # 예외 조건이 깨졌다 — 목록을 다시 봐야 한다
                    row["status"] = "incomplete"
                    row["reasons"].append("known_retired_has_data")
        except CallLimitReached as exc:
            _LOG.warning("%s", exc)
            stopped = "call_limit"
            rows[sig5] = {"status": "incomplete", "reasons": [stopped]}
            continue
        except FetchFailed as exc:
            _LOG.warning("sigungu=%s fetch failed: %s", sig5, exc)
            rows[sig5] = {"status": "incomplete", "reasons": [f"fetch_failed: {exc}"]}
            continue
        resumed += int(was_saved)
        nodes.update(sig_nodes)
        rows[sig5] = row
        _LOG.info(
            "[%d/%d] sigungu=%s %s ri=%s dong=%s%s",
            index,
            len(sig_list),
            sig5,
            row["status"],
            row["collected_ri"],
            row["collected_dong"],
            " (saved)" if was_saved else "",
        )
        if not was_saved and sleep_between > 0:
            sleep(sleep_between)

    t_collect = time.time()
    geometries = {code: node["geometry"] for code, node in nodes.items()}
    edges, edge_errors = compute_edges_indexed(geometries)
    overlaps = find_overlaps(geometries, edges)
    t_edges = time.time()

    excluded = {
        s: {"reason": r["reasons"][0], "catalog_codes": r["catalog_codes"]}
        for s, r in sorted(rows.items())
        if r["status"] == "excluded_known"
    }
    incomplete = sorted(s for s, r in rows.items() if r["status"] not in ("complete", "excluded_known"))
    if not rows or incomplete or edge_errors:
        status = "incomplete"
    else:
        status = "complete_with_exclusions" if excluded else "complete"

    _write_csv(
        out_dir / "nodes.csv",
        ["code", "kind", "sigungu5", "name"],
        [[c, n["kind"], n["sigungu5"], n["name"]] for c, n in sorted(nodes.items())],
    )
    directed = sorted(edges | {(b, a) for a, b in edges})
    _write_csv(out_dir / "edges.csv", ["code", "neighbor_code"], directed)
    _write_csv(out_dir / "overlaps.csv", ["code", "neighbor_code", "area_m2"], overlaps)
    _write_json(
        out_dir / "coverage.json",
        {
            "status": status,
            "scope": scope,
            "incomplete_sigungu": incomplete,
            "excluded_known": excluded,
            "edge_errors": edge_errors,
            "catalog_only_total": sum(len(r.get("catalog_only", [])) for r in rows.values()),
            "vworld_only_total": sum(len(r.get("vworld_only", [])) for r in rows.values()),
            "sigungu": rows,
        },
    )
    run.update(
        {
            "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": "finished",
            "coverage_status": status,
            "excluded_known": excluded,
            "vworld": {
                "calls": counter.calls,
                "by_layer": counter.by_layer,
                "retries": counter.retries,
                "max_calls": max_calls,
            },
            "pages_total": sum(sum(r.get("pages", {}).values()) for r in rows.values()),
            "resumed_sigungu": resumed,
            "nodes": len(nodes),
            "edges_undirected": len(edges),
            "overlaps": len(overlaps),
            "seconds": {
                "collect": round(t_collect - t0, 1),
                "edges": round(t_edges - t_collect, 1),
                "total": round(time.time() - t0, 1),
            },
            "peak_memory_mb": _peak_memory_mb(),
        }
    )
    _write_json(out_dir / "run.json", run)
    _LOG.info(
        "FILE FINISHED coverage=%s nodes=%d undirected=%d calls=%d",
        status,
        len(nodes),
        len(edges),
        counter.calls,
    )
    return run


def run_file_mode(args) -> int:
    out_dir = _checked_output_dir(args.output)
    targets = None
    sido = None
    if args.sigungu:
        targets = [s.strip() for s in args.sigungu.split(",") if s.strip()]
        if not targets or any(len(s) != 5 or not s.isdigit() for s in targets):
            raise SystemExit("--sigungu 는 5자리 코드(쉼표로 여러 개)")
    elif args.sido:
        sido = args.sido.strip()[:2]
    retired = {}
    for item in args.retired_sigungu or []:
        code, _, reason = item.partition("=")
        code, reason = code.strip(), reason.strip()
        if len(code) != 5 or not code.isdigit() or not reason:
            raise SystemExit("--retired-sigungu 는 5자리코드=사유")
        retired[code] = reason
    api_key, domain = _vworld_creds()
    engine = create_engine(_database_url())
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        run = build_to_files(
            conn,
            out_dir=out_dir,
            targets=targets,
            sido=sido,
            api_key=api_key,
            domain=domain,
            max_calls=args.max_calls,
            sleep_between=args.sleep,
            retired=retired,
        )
    return 0 if run["coverage_status"] in _OK_STATUSES else 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Build region_neighbors from VWorld")
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--sigungu", help="5자리 시군구 코드 (예: 43113)")
    g.add_argument("--sido", help="2자리 시도 코드 (예: 43)")
    g.add_argument("--all", action="store_true", help="전국 시군구 순회 빌드")
    parser.add_argument(
        "--level",
        default=None,
        choices=["eupmyeondong", "beopjungri"],
        help="eupmyeondong=읍면동(DB 모드 기본), beopjungri=리. --output 은 리+법정동",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="이미 edge가 있는 시군구는 건너뜀 (재개용)",
    )
    parser.add_argument(
        "--sleep",
        type=float,
        default=0.15,
        help="시군구 사이 VWorld 부하 완화 대기(초)",
    )
    parser.add_argument(
        "--output",
        help="파일 출력 폴더. 리+법정동 혼합 그래프를 파일로만 만들고 DB에 쓰지 않는다",
    )
    parser.add_argument(
        "--max-calls",
        type=int,
        help="--output 전용: VWorld 호출 상한(재시도 포함)",
    )
    parser.add_argument(
        "--retired-sigungu",
        action="append",
        metavar="코드=사유",
        help="--output 전용: 알려진 폐지 시군구를 더한다(여러 번 가능)",
    )
    args = parser.parse_args()

    if args.output is not None:
        if args.level == "eupmyeondong":
            parser.error("--output 은 리+법정동(beopjungri) 전용이다")
        raise SystemExit(run_file_mode(args))
    if args.max_calls is not None:
        parser.error("--max-calls 는 --output 과 함께 쓴다")
    if args.retired_sigungu:
        parser.error("--retired-sigungu 는 --output 과 함께 쓴다")
    args.level = args.level or "eupmyeondong"

    api_key, domain = _vworld_creds()
    engine = create_engine(_database_url())
    ensure_region_neighbors_table(engine)

    if args.sigungu:
        sig_list = [args.sigungu.strip()[:5]]
    elif args.sido:
        sido = args.sido.strip()[:2]
        _LOG.info("listing sigungu for sido=%s", sido)
        sig_list = list_sigungu_codes(api_key, domain, sido)
    else:
        _LOG.info("listing all sigungu for national build level=%s", args.level)
        sig_list = list_sigungu_from_db(engine, level=args.level)
        if len(sig_list) < 20:
            _LOG.warning(
                "DB sigungu list short (%d) — falling back to VWorld by sido",
                len(sig_list),
            )
            sidos = list_all_sido_codes(api_key, domain)
            _LOG.info("sido codes=%s", ",".join(sidos))
            sig_list = []
            for s2 in sidos:
                try:
                    part = list_sigungu_codes(api_key, domain, s2)
                    _LOG.info("sido=%s sigungu=%d", s2, len(part))
                    sig_list.extend(part)
                except Exception as exc:
                    _LOG.warning("sido=%s list failed: %s", s2, exc)
                time.sleep(args.sleep)
            sig_list = sorted(set(sig_list))
        else:
            _LOG.info("sigungu from region_codes=%d", len(sig_list))

    _LOG.info("target sigungu count=%d level=%s", len(sig_list), args.level)
    ok = 0
    skipped = 0
    failed = 0
    total_edges = 0
    t0 = time.time()

    for i, sig5 in enumerate(sig_list, start=1):
        try:
            if args.skip_existing and sigungu_already_built(engine, level=args.level, sig5=sig5):
                skipped += 1
                _LOG.info("[%d/%d] skip existing sigungu=%s", i, len(sig_list), sig5)
                continue
            _LOG.info("[%d/%d] building sigungu=%s", i, len(sig_list), sig5)
            _nfeat, nedge = build_one_sigungu(
                engine,
                api_key=api_key,
                domain=domain,
                level=args.level,
                sig5=sig5,
            )
            ok += 1
            total_edges += nedge
            _LOG.info(
                "[%d/%d] done sigungu=%s features~%d edges=%d",
                i,
                len(sig_list),
                sig5,
                _nfeat,
                nedge,
            )
        except Exception as exc:
            failed += 1
            _LOG.exception("[%d/%d] FAILED sigungu=%s: %s", i, len(sig_list), sig5, exc)
        if args.sleep > 0:
            time.sleep(args.sleep)

    elapsed = time.time() - t0
    with engine.connect() as conn:
        db_n = conn.execute(text("SELECT COUNT(*) FROM region_neighbors")).scalar()
    _LOG.info(
        "FINISHED ok=%d skipped=%d failed=%d pass_edges~%d db_directed=%s elapsed=%.1fs",
        ok,
        skipped,
        failed,
        total_edges,
        db_n,
        elapsed,
    )


if __name__ == "__main__":
    main()

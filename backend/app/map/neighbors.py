"""region_neighbors 조회 (Selection SSOT)."""

from __future__ import annotations

import logging
from typing import Iterable

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.map.selectability import annotate_beopjungri_features

_LOG = logging.getLogger(__name__)

_VALID_LEVELS = frozenset({"eupmyeondong", "beopjungri"})


def normalize_neighbor_level(level: str) -> str:
    lv = (level or "").strip().lower()
    if lv == "beopjungri":
        return "beopjungri"
    if lv in ("eupmyeondong", "emd"):
        return "eupmyeondong"
    raise ValueError(f"unsupported neighbor level: {level}")


def canonicalize_code_for_level(level: str, code: str) -> str:
    """읍면동 그래프는 8자리 emd 기준 (…00 → 8자)."""
    c = (code or "").strip()
    lv = normalize_neighbor_level(level)
    if lv == "eupmyeondong":
        if len(c) >= 10 and c.endswith("00"):
            return c[:8]
        if len(c) >= 8:
            return c[:8]
    return c


def fetch_neighbor_codes(
    db: Session,
    *,
    level: str,
    codes: Iterable[str],
) -> dict[str, list[str]]:
    """
    각 코드 → neighbor 목록.
    테이블이 없거나 비어 있으면 빈 dict에 가깝게 반환.
    """
    lv = normalize_neighbor_level(level)
    canon = []
    seen: set[str] = set()
    for raw in codes:
        c = canonicalize_code_for_level(lv, str(raw))
        if c and c not in seen:
            seen.add(c)
            canon.append(c)
    if not canon:
        return {}

    try:
        stmt = text(
            """
            SELECT code, neighbor_code
            FROM region_neighbors
            WHERE level = :level
              AND code IN :codes
            ORDER BY code, neighbor_code
            """
        ).bindparams(bindparam("codes", expanding=True))
        rows = db.execute(stmt, {"level": lv, "codes": canon}).mappings().all()
    except Exception as exc:
        _LOG.warning("region_neighbors query failed: %s", exc)
        return {c: [] for c in canon}

    out: dict[str, list[str]] = {c: [] for c in canon}
    for row in rows:
        code = str(row["code"])
        nb = str(row["neighbor_code"])
        out.setdefault(code, []).append(nb)
    return out


def selection_graph_usable(by_code: dict[str, list[str]]) -> bool:
    """위상 게이트를 쓸 수 있는지 — 선택 코드마다 **같은 시군구** 이웃이 있어야 한다.

    시군구 링 빌드만 타고 남은 불완전 그래프를 완성본으로 취급하면
    같은 구 안 이웃이 막힌다.
    예: 세종 연동면 → 충북만 / 강동 천호동 → 광진 구의동만.
    """
    if not by_code:
        return False
    for code, nbs in by_code.items():
        if not nbs:
            return False
        c = (code or "").strip()
        if len(c) < 5:
            continue
        prefix = c[:5]
        if not any(str(nb).startswith(prefix) for nb in nbs):
            return False
    return True


def ri_only_neighbor_selection(
    db: Session,
    codes: Iterable[str],
) -> tuple[dict[str, list[str]], list[str], bool]:
    """
    `mix` 없는 beopjungri 이웃. (by_code, 이웃 합집합, graph_ready)

    그래프가 리+법정동 혼합이어도 이 경로를 쓰는 허브는 리만 받는다.
    selectability 가 `ri` 로 판정한 이웃만 남긴 뒤 기존 규칙을 그대로 적용한다.
    """
    selected = list(codes)
    by_code = fetch_neighbor_codes(db, level="beopjungri", codes=selected)
    found = sorted({nb for nbs in by_code.values() for nb in nbs})
    features = [{"properties": {"ch2_code": c}} for c in found]
    if features:
        annotate_beopjungri_features(db, {"features": features})
    ri = {f["properties"]["ch2_code"] for f in features if f["properties"]["ch2_kind"] == "ri"}
    by_code = {code: [nb for nb in nbs if nb in ri] for code, nbs in by_code.items()}
    union = sorted({nb for nbs in by_code.values() for nb in nbs} - set(selected))
    return by_code, union, selection_graph_usable(by_code)


def mixed_neighbor_selection(
    db: Session,
    codes: Iterable[str],
) -> tuple[dict[str, list[str]], list[str], bool]:
    """
    토지 beopjungri(리+법정동) 이웃과 구축 범위. (by_code, 이웃 합집합, graph_ready)

    선택 코드마다 (a) 그래프 노드이거나 (b) 같은 시군구 5자리에 같은 종류(리/동)
    노드가 있으면 구축 범위이고, 모두 구축 범위면 ready. 이웃 0이어도 ready.
    DB 오류는 삼키지 않는다 — 화면이 「조회 실패」와 「범위 밖」을 구분해야 한다.
    쿼리는 선택 수와 무관하게 3회(이웃, 시군구 노드, 종류 판정).
    """
    selected = list(dict.fromkeys(str(c).strip() for c in codes if str(c).strip()))
    if not selected:
        return {}, [], False

    by_code: dict[str, list[str]] = {c: [] for c in selected}
    stmt = text(
        """
        SELECT code, neighbor_code
        FROM region_neighbors
        WHERE level = 'beopjungri'
          AND code IN :codes
        ORDER BY code, neighbor_code
        """
    ).bindparams(bindparam("codes", expanding=True))
    for row in db.execute(stmt, {"codes": selected}).mappings():
        by_code[str(row["code"])].append(str(row["neighbor_code"]))
    union = sorted({nb for nbs in by_code.values() for nb in nbs} - set(selected))

    # 10자리 코드의 시군구 범위. 같은 길이의 숫자열 비교라 index 를 그대로 쓴다.
    sigungu = sorted({c[:5] for c in selected})
    ranges = " OR ".join(f"(code >= :lo{i} AND code <= :hi{i})" for i in range(len(sigungu)))
    params: dict[str, str] = {}
    for i, sig5 in enumerate(sigungu):
        params[f"lo{i}"] = sig5 + "00000"
        params[f"hi{i}"] = sig5 + "99999"
    nodes = [
        str(row[0])
        for row in db.execute(
            text(f"SELECT DISTINCT code FROM region_neighbors WHERE level = 'beopjungri' AND ({ranges})"),
            params,
        )
    ]

    # 리/동 판정은 IMP-013 selectability 만 쓴다.
    features = [{"properties": {"ch2_code": c}} for c in dict.fromkeys([*selected, *nodes])]
    annotate_beopjungri_features(db, {"features": features})
    kind = {f["properties"]["ch2_code"]: f["properties"]["ch2_kind"] for f in features}
    built = {(c[:5], kind[c]) for c in nodes if kind[c] in ("ri", "dong")}
    graph_ready = all(by_code[c] or (c[:5], kind[c]) in built for c in selected)
    return by_code, union, graph_ready


def union_neighbor_codes(
    db: Session,
    *,
    level: str,
    codes: Iterable[str],
) -> list[str]:
    """선택 집합의 이웃 합집합 (선택 자신 제외)."""
    by_code = fetch_neighbor_codes(db, level=level, codes=codes)
    selected = {canonicalize_code_for_level(level, str(c)) for c in codes if str(c).strip()}
    union: set[str] = set()
    for nbs in by_code.values():
        union.update(nbs)
    union -= selected
    return sorted(union)


def neighbor_edge_count(db: Session, *, level: str | None = None) -> int:
    try:
        if level:
            lv = normalize_neighbor_level(level)
            row = db.execute(
                text("SELECT COUNT(*) AS n FROM region_neighbors WHERE level = :level"),
                {"level": lv},
            ).mappings().first()
        else:
            row = db.execute(text("SELECT COUNT(*) AS n FROM region_neighbors")).mappings().first()
        return int(row["n"]) if row else 0
    except Exception:
        return 0

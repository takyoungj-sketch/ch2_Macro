"""
새 인접 그래프 파일(build_region_neighbors.py --output)과 기존 beopjungri 그래프 비교.

예시 (repo root):
  python pipeline/compare_region_neighbors.py --new <폴더>
  python pipeline/compare_region_neighbors.py --new <폴더> --old-csv prod_beopjungri.csv
  python pipeline/compare_region_neighbors.py --new <폴더> --scope-sigungu 43111,43113

기존 그래프는 --old-csv(code,neighbor_code) 가 없으면 DATABASE_URL 에서 읽는다.
카탈로그(region_codes)도 DATABASE_URL 에서 읽는다. DB에는 쓰지 않는다.
--scope-sigungu 를 주면 양 끝이 그 시군구 안인 edge만 비교한다.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter
from pathlib import Path

_PIPELINE = Path(__file__).resolve().parent
if str(_PIPELINE) not in sys.path:
    sys.path.insert(0, str(_PIPELINE))

from sqlalchemy import create_engine, text  # noqa: E402

# 대표 사례 (IMP-014 2a 4.2)
_WOLGOK = "4311331034"
_WOLGOK_EXPECTED = (
    "4311312200",  # 동막동
    "4311312300",  # 수의동
    "4311313900",  # 석소동
    "4311331031",  # 탑연리
    "4311331032",  # 석화리
    "4311331033",  # 사인리
)
_GUAM_SEOKGOK = ("4311231032", "4311311800")
_CROSS_GU = ("43112", "43113")
_DONGMAK = "4311312200"
_SAIN_SEOKSO = ("4311313900", "4311331033")
_HWASEONG = ("41591", "41593")


def read_edges_csv(path: Path) -> list[tuple[str, str]]:
    """code,neighbor_code. 머리행은 있어도 없어도 된다."""
    rows: list[tuple[str, str]] = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream):
            if len(row) >= 2 and row[0].strip().isdigit():
                rows.append((row[0].strip(), row[1].strip()))
    return rows


def read_nodes_csv(path: Path) -> dict[str, str]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row["code"]: row["kind"] for row in csv.DictReader(stream)}


def _pairs(rows) -> set[tuple[str, str]]:
    return {(a, b) if a < b else (b, a) for a, b in rows if a != b}


def _in_scope(code: str, scope: set[str] | None) -> bool:
    return scope is None or code[:5] in scope


def _integrity(rows: list[tuple[str, str]]) -> dict:
    unique = set(rows)
    return {
        "directed_rows": len(rows),
        "duplicates": len(rows) - len(unique),
        "self_edges": sum(1 for a, b in unique if a == b),
        "asymmetric": sum(1 for a, b in unique if (b, a) not in unique),
    }


def _cross(pairs) -> dict:
    return {
        "pairs": len(pairs),
        "cross_sigungu": sum(1 for a, b in pairs if a[:5] != b[:5]),
        "cross_sido": sum(1 for a, b in pairs if a[:2] != b[:2]),
    }


def _by_sigungu(codes) -> dict[str, int]:
    return dict(sorted(Counter(c[:5] for c in codes).items()))


def compare_graphs(
    *,
    new_nodes: dict[str, str],
    new_rows: list[tuple[str, str]],
    old_rows: list[tuple[str, str]],
    catalog: dict[str, str],
    scope: set[str] | None = None,
) -> dict:
    """catalog: 활성 법정코드 → ri | dong."""
    nodes = {c: k for c, k in new_nodes.items() if _in_scope(c, scope)}
    new_scoped = [(a, b) for a, b in new_rows if _in_scope(a, scope) and _in_scope(b, scope)]
    old_scoped = [(a, b) for a, b in old_rows if _in_scope(a, scope) and _in_scope(b, scope)]
    new_pairs = _pairs(new_scoped)
    old_pairs = _pairs(old_scoped)

    def kind(code: str) -> str:
        return nodes.get(code) or catalog.get(code) or ("ri" if not code.endswith("00") else "other")

    def pair_type(pair) -> str:
        kinds = sorted((kind(pair[0]), kind(pair[1])))
        return "-".join(kinds)

    old_ri = {p for p in old_pairs if p[0][-2:] != "00" and p[1][-2:] != "00"}
    new_ri = {p for p in new_pairs if pair_type(p) == "ri-ri"}

    lost_reasons: dict[str, list] = {
        "inactive_in_catalog": [],
        "node_not_collected": [],
        "judgement_changed": [],
        "other": [],
    }
    for pair in sorted(old_ri - new_pairs):
        if any(c not in catalog for c in pair):
            lost_reasons["inactive_in_catalog"].append(pair)
        elif any(c not in nodes for c in pair):
            lost_reasons["node_not_collected"].append(pair)
        elif all(nodes[c] == "ri" for c in pair):
            lost_reasons["judgement_changed"].append(pair)
        else:
            lost_reasons["other"].append(pair)

    endpoints = {c for row in new_scoped for c in row}
    fake = sorted(
        c for c in endpoints | set(nodes) if c.endswith("00") and catalog.get(c) != "dong"
    )

    new_connected = endpoints
    old_connected = {c for row in old_scoped for c in row}
    old_connected_any = {c for row in old_rows for c in row}
    active_ri = {c for c, k in catalog.items() if k == "ri" and _in_scope(c, scope)}

    return {
        "scope": sorted(scope) if scope else "all",
        "ri_ri": {
            "old": len(old_ri),
            "new": len(new_ri),
            "kept": len(old_ri & new_pairs),
            "lost": len(old_ri - new_pairs),
            "added": len(new_ri - old_pairs),
            "lost_by_reason": {k: len(v) for k, v in lost_reasons.items()},
            "lost_pairs": lost_reasons,
            "added_pairs": sorted(new_ri - old_pairs),
        },
        "added_by_type": dict(sorted(Counter(pair_type(p) for p in new_pairs - old_pairs).items())),
        "new_by_type": dict(sorted(Counter(pair_type(p) for p in new_pairs).items())),
        "cross": {"old": _cross(old_pairs), "new": _cross(new_pairs)},
        "fake_eupmyeon_codes": fake,
        "edge_codes_not_in_nodes": sorted(endpoints - set(nodes)),
        "integrity": {"old": _integrity(old_scoped), "new": _integrity(new_scoped)},
        "zero_neighbor": {
            "new_nodes": _by_sigungu(set(nodes) - new_connected),
            "new_node_codes": sorted(set(nodes) - new_connected),
            "old_active_ri_in_scope_edges": _by_sigungu(active_ri - old_connected),
            "old_active_ri_all_edges": _by_sigungu(active_ri - old_connected_any),
            "new_active_ri": _by_sigungu(active_ri - new_connected),
        },
    }


def representative_cases(
    *,
    new_nodes: dict[str, str],
    new_rows: list[tuple[str, str]],
    old_rows: list[tuple[str, str]],
    overlaps: dict[tuple[str, str], float],
    catalog: dict[str, str],
) -> list[dict]:
    """표본에 해당 지역이 없으면 result=out_of_scope."""
    neighbors: dict[str, set[str]] = {}
    for a, b in new_rows:
        neighbors.setdefault(a, set()).add(b)
    out: list[dict] = []

    def add(name: str, applies: bool, ok: bool, detail) -> None:
        result = "out_of_scope" if not applies else ("pass" if ok else "fail")
        out.append({"case": name, "result": result, "detail": detail if applies else None})

    got = sorted(neighbors.get(_WOLGOK, ()))
    add(
        "월곡리 이웃 6곳",
        _WOLGOK in new_nodes,
        got == sorted(_WOLGOK_EXPECTED),
        {
            "neighbors": got,
            "missing": sorted(set(_WOLGOK_EXPECTED) - set(got)),
            "extra": sorted(set(got) - set(_WOLGOK_EXPECTED)),
        },
    )
    a, b = _GUAM_SEOKGOK
    cross = sorted(
        (x, y)
        for x, y in _pairs(new_rows)
        if {x[:5], y[:5]} == set(_CROSS_GU) and {new_nodes.get(x), new_nodes.get(y)} == {"ri", "dong"}
    )
    add(
        "구암리–석곡동 구 횡단",
        a in new_nodes and b in new_nodes,
        b in neighbors.get(a, ()),
        {"43112-43113_ri_dong_pairs": len(cross)},
    )
    dongmak = sorted(neighbors.get(_DONGMAK, ()))
    bad = [c for c in dongmak if c.endswith("00") and catalog.get(c) != "dong"]
    add(
        "동막동 이웃에 읍·면 코드 없음",
        _DONGMAK in new_nodes,
        bool(dongmak) and not bad,
        {"neighbors": dongmak, "eupmyeon": bad},
    )
    add(
        "사인리–석소동 겹침 기록",
        all(c in new_nodes for c in _SAIN_SEOKSO),
        _SAIN_SEOKSO in overlaps,
        {"area_m2": overlaps.get(_SAIN_SEOKSO)},
    )
    old_codes = {x for row in old_rows for x in row}
    for sig in _HWASEONG:
        ri = {c for c, k in catalog.items() if k == "ri" and c[:5] == sig}
        collected = {c for c in ri if new_nodes.get(c) == "ri"}
        old_zero = len(ri - old_codes)
        new_zero = len(ri - set(neighbors))
        add(
            f"화성 {sig} 리 노드·이웃 0",
            bool(collected),
            collected == ri and new_zero < old_zero,
            {"active_ri": len(ri), "collected": len(collected), "zero_old": old_zero, "zero_new": new_zero},
        )
    return out


def _excluded_line(excluded: dict) -> str:
    items = ", ".join(f"{sig}(대장 코드 {v['catalog_codes']})" for sig, v in sorted(excluded.items()))
    return f"알려진 폐지 시군구 제외(excluded_known): {items or '없음'}"


def to_markdown(report: dict) -> str:
    ri = report["ri_ri"]
    lines = [
        f"비교 범위: {report['scope']}",
        _excluded_line(report.get("excluded_known") or {}),
        "",
        "| 리–리 (무방향) | 값 |",
        "|---|---:|",
        f"| 기존 | {ri['old']} |",
        f"| 신규 그래프 | {ri['new']} |",
        f"| 보존 | {ri['kept']} |",
        f"| 소실 | {ri['lost']} |",
        f"| 새로 생김 | {ri['added']} |",
    ]
    lines += [f"| 소실: {k} | {v} |" for k, v in ri["lost_by_reason"].items()]
    lines += ["", "| 새 그래프 유형 | 전체 | 신규 |", "|---|---:|---:|"]
    for key, value in report["new_by_type"].items():
        lines.append(f"| {key} | {value} | {report['added_by_type'].get(key, 0)} |")
    lines += ["", "| 범위 | 기존 | 새 |", "|---|---:|---:|"]
    for key in ("pairs", "cross_sigungu", "cross_sido"):
        lines.append(f"| {key} | {report['cross']['old'][key]} | {report['cross']['new'][key]} |")
    for key in ("duplicates", "self_edges", "asymmetric"):
        lines.append(f"| {key} | {report['integrity']['old'][key]} | {report['integrity']['new'][key]} |")
    zero = report["zero_neighbor"]
    lines += [
        "",
        f"가짜 읍·면 코드: {len(report['fake_eupmyeon_codes'])}",
        f"nodes.csv 에 없는 edge 코드: {len(report['edge_codes_not_in_nodes'])}",
        f"이웃 0 새 노드(시군구별): {zero['new_nodes']}",
        f"이웃 0 활성 리 — 기존(범위 안 edge): {zero['old_active_ri_in_scope_edges']}",
        f"이웃 0 활성 리 — 기존(전체 edge): {zero['old_active_ri_all_edges']}",
        f"이웃 0 활성 리 — 새: {zero['new_active_ri']}",
    ]
    if report.get("cases"):
        lines += ["", "| 대표 사례 | 결과 | 내용 |", "|---|---|---|"]
        for case in report["cases"]:
            detail = json.dumps(case["detail"], ensure_ascii=False) if case["detail"] else ""
            lines.append(f"| {case['case']} | {case['result']} | {detail} |")
    return "\n".join(lines)


def _load_from_db(need_edges: bool) -> tuple[dict[str, str], list[tuple[str, str]]]:
    from build_region_neighbors import _database_url, load_catalog

    engine = create_engine(_database_url())
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        catalog = load_catalog(conn)
        rows: list[tuple[str, str]] = []
        if need_edges:
            rows = [
                (str(r[0]), str(r[1]))
                for r in conn.execute(
                    text("SELECT code, neighbor_code FROM region_neighbors WHERE level = 'beopjungri'")
                )
            ]
    return catalog, rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare region_neighbors graphs")
    parser.add_argument("--new", required=True, help="빌더 --output 폴더")
    parser.add_argument("--old-csv", help="기존 그래프 CSV(code,neighbor_code). 없으면 DB")
    parser.add_argument("--scope-sigungu", help="쉼표로 구분한 시군구 5자리: 양 끝이 안에 있는 edge만")
    parser.add_argument("--report", help="전체 결과 JSON 저장 경로 (기본 <new>/compare.json)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    new_dir = Path(args.new)
    new_nodes = read_nodes_csv(new_dir / "nodes.csv")
    new_rows = read_edges_csv(new_dir / "edges.csv")
    coverage = json.loads((new_dir / "coverage.json").read_text(encoding="utf-8"))
    catalog, old_rows = _load_from_db(need_edges=not args.old_csv)
    if args.old_csv:
        old_rows = read_edges_csv(Path(args.old_csv))
    if not old_rows:
        raise SystemExit("기존 그래프가 비어 있음")
    scope = None
    if args.scope_sigungu:
        scope = {s.strip() for s in args.scope_sigungu.split(",") if s.strip()}

    overlaps: dict[tuple[str, str], float] = {}
    with (new_dir / "overlaps.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            overlaps[(row["code"], row["neighbor_code"])] = float(row["area_m2"])

    report = compare_graphs(
        new_nodes=new_nodes, new_rows=new_rows, old_rows=old_rows, catalog=catalog, scope=scope
    )
    report["old_source"] = "csv" if args.old_csv else "database"
    report["new_coverage_status"] = coverage["status"]
    report["new_coverage_scope"] = coverage["scope"]
    report["excluded_known"] = coverage.get("excluded_known", {})
    report["cases"] = representative_cases(
        new_nodes=new_nodes,
        new_rows=new_rows,
        old_rows=old_rows,
        overlaps=overlaps,
        catalog=catalog,
    )

    target = Path(args.report) if args.report else new_dir / "compare.json"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, target)
    print(f"수집 상태: {coverage['status']} (scope={coverage['scope']})")
    print(to_markdown(report))


if __name__ == "__main__":
    main()

"""
build_region_neighbors.py --output 산출 폴더로 DB 그래프를 교체해도 되는지 판정한다.

예시 (repo root):
  python pipeline/check_region_neighbors_ready.py --new <폴더> --old-csv ops_beopjungri.csv
  python pipeline/check_region_neighbors_ready.py --new <폴더> --old-csv old.csv \
      --max-lost-ri-ri 12 --max-code-diff 3

READY 는 종료 코드 0, NOT_READY 는 2(이유 목록 출력). 허용 상한의 기본값은 0이다.
대장(region_codes)은 DATABASE_URL 에서 읽는다. DB에는 쓰지 않는다.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

_PIPELINE = Path(__file__).resolve().parent
if str(_PIPELINE) not in sys.path:
    sys.path.insert(0, str(_PIPELINE))

from build_region_neighbors import file_sha256  # noqa: E402
from compare_region_neighbors import (  # noqa: E402
    _load_from_db,
    compare_graphs,
    read_edges_csv,
    read_nodes_csv,
)

# 전체 판정에서 빼도 된다고 결정한 시군구 (DECISION_화성대장_v3). 산출의 제외 목록이 정확히 같아야 한다.
ALLOWED_EXCLUSIONS = frozenset({"41590"})
_CSV_FILES = ("nodes.csv", "edges.csv", "overlaps.csv")


def _generation_reasons(folder: Path, run: dict, coverage: dict) -> list[str]:
    reasons = []
    run_id = run.get("run_id")
    if run.get("status") != "finished":
        reasons.append(f"run: status={run.get('status')} (finished 아님)")
    if not run_id:
        reasons.append("run: run_id 없음")
        return reasons
    if coverage.get("run_id") != run_id:
        reasons.append("run: coverage.json 의 run_id 가 다름")
    manifest = run.get("files") or {}
    for name in (*_CSV_FILES, "coverage.json"):
        path = folder / name
        if not path.is_file():
            reasons.append(f"run: {name} 없음")
            continue
        if manifest.get(name) != file_sha256(path):
            reasons.append(f"run: {name} 내용이 run.json 기록과 다름")
        if name in _CSV_FILES:
            with path.open(encoding="utf-8", newline="") as stream:
                if any(row.get("run_id") != run_id for row in csv.DictReader(stream)):
                    reasons.append(f"run: {name} 의 run_id 가 다름")
    return reasons


def evaluate(
    folder: Path,
    *,
    catalog: dict[str, str],
    old_rows: list[tuple[str, str]],
    max_lost_ri_ri: int = 0,
    max_code_diff: int = 0,
) -> dict:
    """{"ready": bool, "reasons": [...], "counts": {...}}. 읽을 수 없는 파일은 NOT_READY."""
    counts: dict = {}
    try:
        run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        coverage = json.loads((folder / "coverage.json").read_text(encoding="utf-8"))
        reasons = _generation_reasons(folder, run, coverage)

        if coverage.get("scope") != "all":
            reasons.append(f"scope: {coverage.get('scope')} (all 아님)")
        expected = {code[:5] for code in catalog}
        covered = set(coverage.get("sigungu") or {})
        missing = sorted(expected - (covered & set(run.get("target_sigungu") or [])))
        counts["target_sigungu"] = len(expected)
        counts["missing_sigungu"] = len(missing)
        if not expected:
            reasons.append("scope: 대장 대상 시군구가 비어 있음")
        if missing:
            reasons.append(f"scope: 빠진 시군구 {len(missing)}곳 {missing[:10]}")

        status = coverage.get("status")
        if status not in ("complete", "complete_with_exclusions"):
            reasons.append(f"status: {status}")
        not_done = sorted(
            s
            for s, row in (coverage.get("sigungu") or {}).items()
            if row.get("status") not in ("complete", "excluded_known")
        )
        if not_done:
            reasons.append(f"status: incomplete 시군구 {len(not_done)}곳 {not_done[:10]}")
        if coverage.get("edge_errors"):
            reasons.append(f"status: edge 판정 오류 {len(coverage['edge_errors'])}쌍")
        excluded = set(coverage.get("excluded_known") or {})
        if excluded != ALLOWED_EXCLUSIONS:
            reasons.append(
                f"exclusions: {sorted(excluded)} ≠ 허용 목록 {sorted(ALLOWED_EXCLUSIONS)}"
            )

        unusable = coverage.get("geometry_unusable")
        unresolved = coverage.get("resume_invalid_unresolved")
        if unusable is None or unresolved is None:
            reasons.append("coverage: geometry_unusable·resume_invalid 항목이 없음(이전 형식)")
        if unusable:
            reasons.append(f"geometry_unusable: {len(unusable)}건 {unusable[:10]}")
        if unresolved:
            reasons.append(f"resume_invalid: 미해결 {len(unresolved)}곳 {unresolved[:10]}")

        if not old_rows:
            reasons.append("old: 기존 그래프가 비어 있음")
        report = compare_graphs(
            new_nodes=read_nodes_csv(folder / "nodes.csv"),
            new_rows=read_edges_csv(folder / "edges.csv"),
            old_rows=old_rows,
            catalog=catalog,
        )
        counts["old_ri_ri"] = report["ri_ri"]["old"]
        counts["lost_ri_ri"] = report["ri_ri"]["lost"]
        counts["lost_by_reason"] = report["ri_ri"]["lost_by_reason"]
        counts["catalog_only"] = coverage["catalog_only_total"]
        counts["vworld_only"] = coverage["vworld_only_total"]
        code_diff = counts["catalog_only"] + counts["vworld_only"]
        if counts["lost_ri_ri"] > max_lost_ri_ri:
            reasons.append(f"lost_ri_ri: {counts['lost_ri_ri']} > 상한 {max_lost_ri_ri}")
        if code_diff > max_code_diff:
            reasons.append(f"code_diff: {code_diff} > 상한 {max_code_diff}")
    except Exception as exc:
        reasons = [f"unreadable: {type(exc).__name__}: {exc}"]
    return {"ready": not reasons, "reasons": reasons, "counts": counts}


def main() -> None:
    parser = argparse.ArgumentParser(description="Check region_neighbors output before replacement")
    parser.add_argument("--new", required=True, help="빌더 --output 폴더")
    parser.add_argument("--old-csv", required=True, help="기존(운영) 그래프 CSV(code,neighbor_code)")
    parser.add_argument("--max-lost-ri-ri", type=int, default=0, help="허용하는 리–리 소실 쌍 수")
    parser.add_argument("--max-code-diff", type=int, default=0, help="허용하는 대장–VWorld 코드 차이 수")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    old_path = Path(args.old_csv)
    old_rows = read_edges_csv(old_path) if old_path.is_file() else []
    catalog, _ = _load_from_db(need_edges=False)
    result = evaluate(
        Path(args.new),
        catalog=catalog,
        old_rows=old_rows,
        max_lost_ri_ri=args.max_lost_ri_ri,
        max_code_diff=args.max_code_diff,
    )
    print("READY" if result["ready"] else "NOT_READY")
    for reason in result["reasons"]:
        print(f"- {reason}")
    print(json.dumps(result["counts"], ensure_ascii=False))
    raise SystemExit(0 if result["ready"] else 2)


if __name__ == "__main__":
    main()

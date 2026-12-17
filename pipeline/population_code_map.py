#!/usr/bin/env python3
"""
인구 CSV의 옛 법정동코드를 지금 활성 코드로 바꾼다 (IMP-031).

순서:
  1. 이미 활성 코드면 그대로 둔다.
  2. region_code_history 로 따라가 활성 코드에 닿으면 그 코드.
  3. fixtures/population_code_map*.csv 의 짝 (근거 있는 것만).
  4. 못 바꾸면 원래 코드로 두고 목록에 남긴다. 행은 버리지 않는다.

DB를 읽기만 한다. region_canonical 은 불러 쓰기만 한다.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from region_canonical import RegionCodeHistorySnapshot, resolve_to_canonical_pure

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
FIXTURE_GLOB = "population_code_map*.csv"

_MAX_HOPS = 5


def load_fixture_map(fixture_dir: Path = FIXTURE_DIR) -> dict[str, str]:
    """fixtures 의 old_code → new_code. 같은 옛 코드에 새 코드가 둘이면 멈춘다."""
    out: dict[str, str] = {}
    for path in sorted(fixture_dir.glob(FIXTURE_GLOB)):
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                old = (row.get("old_code") or "").strip()
                new = (row.get("new_code") or "").strip()
                if len(old) != 10 or len(new) != 10 or not (old + new).isdigit():
                    raise ValueError(f"{path.name}: 코드 형식 오류 old={old!r} new={new!r}")
                if out.get(old, new) != new:
                    raise ValueError(f"{path.name}: {old} 의 새 코드가 둘 ({out[old]}, {new})")
                out[old] = new
    return out


def map_code(
    code: str,
    *,
    active: set[str],
    snapshot: RegionCodeHistorySnapshot,
    fixture: dict[str, str],
) -> tuple[str, str]:
    """(새 코드, 방법). 방법: keep | history | fixture | unresolved."""
    if code in active:
        return code, "keep"

    seen = {code}
    current = code
    for _ in range(_MAX_HOPS):
        resolved = resolve_to_canonical_pure(snapshot, [current])
        if not resolved or resolved[0] in seen:
            break
        current = resolved[0]
        seen.add(current)
        if current in active:
            return current, "history"

    target = fixture.get(code)
    if target and target in active:
        return target, "fixture"
    return code, "unresolved"


@dataclass
class RemapReport:
    total_rows: int = 0
    total_population: int = 0
    mapped_rows: int = 0
    mapped_by_method: dict[str, int] = field(default_factory=dict)
    unresolved: list[tuple[str, int]] = field(default_factory=list)
    output_rows: int = 0
    output_population: int = 0

    @property
    def population_preserved(self) -> bool:
        return self.total_population == self.output_population


def remap_rows(
    rows: list[dict],
    *,
    active: set[str],
    snapshot: RegionCodeHistorySnapshot,
    fixture: dict[str, str],
) -> tuple[list[dict], RemapReport]:
    """load_population_rows 결과의 admin_code 를 바꾼다. 한 코드로 모이면 인구를 더한다."""
    report = RemapReport(total_rows=len(rows))
    merged: dict[str, dict] = {}
    for row in rows:
        old = str(row["admin_code"])
        pop = int(row["total_population"])
        new, method = map_code(old, active=active, snapshot=snapshot, fixture=fixture)
        report.total_population += pop
        if method == "unresolved":
            report.unresolved.append((old, pop))
        elif method != "keep":
            report.mapped_rows += 1
            report.mapped_by_method[method] = report.mapped_by_method.get(method, 0) + 1
        if new in merged:
            merged[new]["total_population"] += pop
        else:
            merged[new] = {**row, "admin_code": new, "total_population": pop}
    out = [merged[k] for k in sorted(merged)]
    report.output_rows = len(out)
    report.output_population = sum(int(r["total_population"]) for r in out)
    return out, report


def sigungu_without_population(
    rows: list[dict],
    active_sigungu_by_beop: dict[str, str],
    *,
    prefix: str = "",
) -> list[str]:
    """활성 시군구 중 인구 합이 0 인 곳. prefix 는 --codes-prefix."""
    totals: dict[str, int] = {}
    for beop, sigungu in active_sigungu_by_beop.items():
        if prefix and not beop.startswith(prefix):
            continue
        totals.setdefault(sigungu, 0)
    for row in rows:
        sigungu = active_sigungu_by_beop.get(str(row["admin_code"]))
        if sigungu in totals:
            totals[sigungu] += int(row["total_population"])
    return sorted(sg for sg, total in totals.items() if total <= 0)

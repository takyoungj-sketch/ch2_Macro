"""Regional Profile-native Twin Candidate Provider.

이 Provider는 Twin API/DB를 직접 호출하지 않는다.
Profile 계층이 조회·버전 고정한 이웃 결과를 받아 후보만 만든다.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping

from app.built.regression.candidates.base import CandidateContext, CandidateSpec


def distinct_twin_regions(
    neighbors: Iterable[Mapping[str, object]], anchor_codes: tuple[str, ...]
) -> Iterator[tuple[int, Mapping[str, object], str, str | None]]:
    """Return original rank, row, code and duplicate reason for each coded neighbor."""
    anchors = set(anchor_codes)
    seen = set()
    for rank, row in enumerate(neighbors, start=1):
        code = str(row.get("region_code") or row.get("twin_region_code") or "").strip()
        if not code:
            continue
        reason = None
        if code in anchors:
            reason = "duplicate_of_anchor"
        elif code in seen:
            reason = "duplicate_neighbor"
        seen.add(code)
        yield rank, row, code, reason


class ProfileTwinCandidateProvider:
    provider_id = "profile_twin"

    def __init__(
        self,
        neighbors: Iterable[Mapping[str, object]],
        variables: list[str] | tuple[str, ...] = (),
        *,
        algorithm_version: int = 21,
    ):
        self._neighbors = list(neighbors)
        self._variables = tuple(variables)
        self._algorithm_version = algorithm_version

    def generate(self, context: CandidateContext) -> list[CandidateSpec]:
        if not context.profile_version:
            return []
        anchors = tuple(dict.fromkeys(context.anchor_region_codes))
        return [
            CandidateSpec(
                candidate_id=f"profile-twin-{rank}",
                provider_id=self.provider_id,
                region_codes=(*anchors, code),
                variables=self._variables,
                metadata={
                    "admin_level": context.admin_level,
                    "algorithm_version": self._algorithm_version,
                    "profile_version": context.profile_version,
                    "profile_as_of_month": context.profile_as_of_month,
                    "profile_window_years": context.profile_window_years,
                    "similarity_score": row.get("similarity_score"),
                    "twin_region_code": code,
                    "pooling": False,
                    "validated": False,
                },
            )
            for rank, row, code, reason in distinct_twin_regions(self._neighbors, anchors)
            if reason is None
        ]

"""거래 목록의 후보 행을 받아 유사도 순위를 반환한다."""

import logging
from time import perf_counter

from fastapi import APIRouter

from app.built.similarity.engine import rank_similarity
from app.built.similarity.schemas import SimilarityRequest, SimilarityResponse

router = APIRouter(prefix="/similarity")
_LOG = logging.getLogger(__name__)


@router.post("/rank", response_model=SimilarityResponse)
def rank(request: SimilarityRequest) -> SimilarityResponse:
    started = perf_counter()
    result = rank_similarity(request)
    _LOG.info("similarity rows=%d elapsed_ms=%.1f", len(request.rows), (perf_counter() - started) * 1000)
    return result

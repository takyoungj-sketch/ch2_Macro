"""pool_refit 지역 수 상한. 조회와 서명 검증 전에 거절한다."""

from app.built.regression.engine import MAX_POOL_REFIT_REGION_CODES, pool_refit_region_codes


TWIN1_CODES = [
    "30140101", "30140102", "30140105", "30140106",
    "30110120", "30110101", "30110102",
    "44131101", "43111109", "43111103",
]


def test_known_twin1_pool_is_under_the_cap():
    assert len(TWIN1_CODES) == 10
    assert pool_refit_region_codes(TWIN1_CODES) == tuple(TWIN1_CODES)


def test_duplicate_codes_do_not_count_twice():
    assert pool_refit_region_codes(TWIN1_CODES + TWIN1_CODES) == tuple(TWIN1_CODES)


def test_too_many_regions_are_rejected_before_lookup():
    codes = [f"{index:08d}" for index in range(MAX_POOL_REFIT_REGION_CODES + 1)]
    try:
        pool_refit_region_codes(codes)
    except ValueError as exc:
        assert "30곳" in str(exc)
        return
    raise AssertionError("상한을 넘긴 지역 목록이 통과했습니다.")

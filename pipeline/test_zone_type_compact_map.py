import pandas as pd

from constants import ZONE_TYPE_COMPACT_MAP
from clean import _compact_values


def test_natural_conservation_zone_variants_use_same_compact_code() -> None:
    assert ZONE_TYPE_COMPACT_MAP["자연환경보전"] == "자보"
    assert ZONE_TYPE_COMPACT_MAP["자연환경보전지역"] == "자보"
    assert _compact_values(
        pd.Series(["표에 없는 용도지역"]),
        ZONE_TYPE_COMPACT_MAP,
        fallback="기타",
    ).iloc[0] == "기타"

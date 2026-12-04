import numpy as np
import pandas as pd
import pytest

from app.built.regression.sample_flow import SampleMissing, SampleVariable, build_sample_flow


AREA = SampleVariable("gross_area", "연면적", "gross_area")
ZONE = SampleVariable("zone_type_dummy", "용도지역", "zone_type", "zone_")


def sample_flow(frame, fitted, *, after_iqr=None, drop=False):
    missing = SampleMissing.collect(frame, [ZONE] if "zone_type" in frame else [], [AREA], set(), False)
    return build_sample_flow(
        frame, after_iqr=frame.index if after_iqr is None else after_iqr,
        fitted=pd.Index(fitted), partial_excluded=2, age_backfilled=0,
        missing_table=missing, drop_categories=drop,
        formula_columns=["gross_area"], formula_notes={},
    )


@pytest.mark.parametrize(("n","missing","warns"), [(1000,99,False),(1000,100,True),(10,1,True)])
def test_loss_notice_inclusive_threshold_without_minimum(n, missing, warns):
    df = pd.DataFrame({"price":1.0,"gross_area":[np.nan]*missing+[1.0]*(n-missing)})
    result = sample_flow(df, df.index[missing:])
    assert {notice.kind for notice in result.notices} == ({"total_loss","variable_loss"} if warns else set())


def test_joint_missing_and_iqr_use_the_actual_stage_order():
    df = pd.DataFrame({"price":[1,2,3,4,5],"gross_area":[None,None,2,3,4],
                       "zone_type":[None,"상업",None,"상업","상업"]})
    result = sample_flow(df, [4], after_iqr=pd.Index([0,1,2,4]), drop=True)
    assert (result.scope_n, result.base_n, result.final_n, result.iqr_removed) == (7,5,1,1)
    assert result.missing_excluded_total == 3
    assert [(r.key,r.missing,r.recover_if_dropped,r.sequential_excluded) for r in result.variables] == [
        ("zone_type_dummy",2,1,2), ("gross_area",2,1,1),
    ]


def test_all_unknown_stays_in_sample_without_a_dummy_column():
    df = pd.DataFrame({"price":[1,2],"gross_area":[2,3],"zone_type":[None,"미상"]})
    result = sample_flow(df, df.index)
    assert result.variables[0].unknown_kept == 2
    assert result.dropped_from_formula[0].key == "zone_type_dummy"
    assert "모두 미상" in result.dropped_from_formula[0].reason


def test_iqr_removal_before_design_is_not_counted_twice():
    df = pd.DataFrame({"price":[1,2,3],"gross_area":[None,2,3]})
    result = sample_flow(df, [2], after_iqr=pd.Index([2]))
    assert result.missing_excluded_total == 1
    assert result.iqr_removed == 1
    assert result.variables[0].sequential_excluded == 0
    assert result.variables[0].recover_if_dropped == 0

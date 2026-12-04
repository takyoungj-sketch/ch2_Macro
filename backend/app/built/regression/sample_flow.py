"""Describe the primary regression's actual sample without refitting it."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.built.schemas import SampleFlow, SampleFlowFormulaDrop, SampleFlowNotice, SampleFlowVariable
from app.regression_missing import UNKNOWN, normalize_categories


@dataclass(frozen=True)
class SampleVariable:
    key: str
    label: str
    column: str
    prefix: str = ""


def numeric_missing(values: pd.Series, *, positive: bool = False) -> pd.Series:
    return ~values.gt(0).fillna(False) if positive else values.isna()


@dataclass
class SampleMissing:
    categories: list[SampleVariable]
    numbers: list[SampleVariable]
    category_masks: pd.DataFrame
    numeric_masks: pd.DataFrame
    target: pd.Series

    @classmethod
    def collect(cls, rows, categories, numbers, positive_columns, positive_price):
        return cls(
            categories=categories,
            numbers=numbers,
            category_masks=pd.DataFrame({
                item.key: normalize_categories(rows[item.column]).eq(UNKNOWN)
                for item in categories
            }, index=rows.index),
            numeric_masks=pd.DataFrame({
                item.key: numeric_missing(
                    pd.to_numeric(rows[item.column], errors="coerce"),
                    positive=item.column in positive_columns,
                )
                for item in numbers
            }, index=rows.index),
            target=numeric_missing(
                pd.to_numeric(rows.get("price", pd.Series(index=rows.index, dtype=float)), errors="coerce"),
                positive=positive_price,
            ),
        )


def build_sample_flow(
    base: pd.DataFrame,
    *,
    after_iqr: pd.Index,
    fitted: pd.Index,
    partial_excluded: int,
    age_backfilled: int,
    missing_table: SampleMissing,
    drop_categories: bool,
    formula_columns: list[str],
    formula_notes: dict[str, str],
) -> SampleFlow:
    active = np.ones(len(base), dtype=bool)
    passes_iqr = base.index.isin(after_iqr)
    fitted_mask = base.index.isin(fitted)
    categories, numbers = missing_table.categories, missing_table.numbers
    target_missing = missing_table.target.to_numpy(dtype=bool)
    masks = missing_table.numeric_masks
    category_masks = missing_table.category_masks
    failures = masks.sum(axis=1).to_numpy(dtype=np.int32)
    if drop_categories:
        failures += category_masks.sum(axis=1).to_numpy(dtype=np.int32)
    eligible = (failures == 0) & ~target_missing
    if not np.array_equal(eligible & passes_iqr, fitted_mask):
        raise ValueError("sample flow eligibility differs from regression")

    variables = []
    drops = []
    notices = []
    for variable in [*categories, *numbers]:
        categorical = variable.key in category_masks
        if not categorical and variable is numbers[0]:
            active &= ~target_missing
        missing = (category_masks if categorical else masks)[variable.key].to_numpy(dtype=bool)
        excluded = not categorical or drop_categories
        sequential = int((active & missing).sum()) if excluded else 0
        gain = int((missing & (failures == 1) & passes_iqr & ~target_missing).sum()) if excluded else 0
        if excluded:
            active &= ~missing
        if missing.any():
            variables.append(SampleFlowVariable(
                key=variable.key, label=variable.label,
                kind="categorical" if categorical else "continuous",
                handling="excluded" if excluded else "unknown_kept",
                missing=int(missing.sum()), recover_if_dropped=gain,
                sequential_excluded=sequential,
                unknown_kept=int((fitted_mask & missing).sum()) if not excluded else 0,
            ))
        if gain and gain * 10 >= len(base):
            notices.append(SampleFlowNotice(
                kind="variable_loss", key=variable.key, count=gain,
                pct=100 * gain / len(base), recover_if_dropped=gain,
            ))
        if categorical and len(base) and not any(col.startswith(variable.prefix) for col in formula_columns):
            reason = next((detail for col, detail in formula_notes.items() if col.startswith(variable.prefix)), None)
            if reason is None and (missing.all() or (fitted_mask.any() and missing[fitted_mask].all())):
                reason = "모두 미상이라 회귀식에서 제외했습니다."
            elif reason is None and fitted_mask.any():
                distinct = normalize_categories(base.loc[fitted_mask, variable.column]).nunique()
                if distinct <= 1:
                    reason = "범주가 하나여서 회귀식에서 제외했습니다."
                elif variable.key == "region_leaf_dummy":
                    reason = "확인된 지역이 두 개 미만이라 회귀식에서 제외했습니다."
            if reason:
                drops.append(SampleFlowFormulaDrop(key=variable.key, label=variable.label, reason=reason))
        elif categorical:
            for col, detail in formula_notes.items():
                if col.startswith(variable.prefix):
                    drops.append(SampleFlowFormulaDrop(key=col, label=variable.label, reason=detail))

    missing_total = int((~eligible).sum())
    if missing_total and missing_total * 10 >= len(base):
        notices.append(SampleFlowNotice(kind="total_loss", pct=100 * missing_total / len(base), count=missing_total))
    return SampleFlow(
        scope_n=len(base) + partial_excluded, partial_excluded=partial_excluded,
        base_n=len(base), age_backfilled=age_backfilled, variables=variables,
        missing_excluded_total=missing_total, iqr_removed=int((eligible & ~passes_iqr).sum()),
        final_n=len(fitted), dropped_from_formula=drops, notices=notices,
    )

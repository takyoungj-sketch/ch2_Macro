"""Pure original-scale regression error summaries."""
from __future__ import annotations

import math
import numpy as np


def error_distribution(actual, fitted) -> dict[str, float | int | None]:
    actual_arr = np.asarray(actual, dtype=float)
    fitted_arr = np.asarray(fitted, dtype=float)
    valid = np.isfinite(actual_arr) & np.isfinite(fitted_arr) & (actual_arr != 0)
    ape = np.abs(actual_arr[valid] - fitted_arr[valid]) / np.abs(actual_arr[valid])
    n = int(ape.size)
    if not n:
        return dict(n=0, mape=None, median_ape=None, p90_ape=None, max_ape=None, top5pct_share=None, top5pct_n=0)
    top_n = max(1, math.ceil(n * 0.05))
    ordered = np.sort(ape)
    total = float(ape.sum())
    return dict(
        n=n,
        mape=round(float(ape.mean()) * 100, 2),
        median_ape=round(float(np.median(ape)) * 100, 2),
        p90_ape=round(float(np.percentile(ape, 90)) * 100, 2),
        max_ape=round(float(ape.max()) * 100, 2),
        top5pct_share=round(float(ordered[-top_n:].sum() / total) * 100, 2) if total else 0.0,
        top5pct_n=top_n,
    )

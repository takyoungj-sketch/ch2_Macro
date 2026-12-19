"""IMP-032 — 도로명 없는 거래·지분 표시 적재. DB·원천 파일 없이 작은 표로 확인."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO / "pipeline", REPO / "pipeline" / "collective", REPO / "pipeline" / "collective_commercial"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import ingest_collective_commercial_long_term_annual as long_term  # noqa: E402
from built.molit_schemas import COMMERCIAL_FACTORY  # noqa: E402
from cluster_keys import make_road_cluster_key  # noqa: E402
from molit_raw import refine_collective_molit_dataframe  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# collective/import_refined.py 와 이름이 같아 경로로 불러온다
imp = _load("imp032_commercial_import", REPO / "pipeline" / "collective_commercial" / "import_refined.py")

# 기준 커밋 6787e407 의 make_road_cluster_key 값 — 도로명이 있으면 그대로여야 한다
_KEY_ARGS = dict(asset_type="collective_shop", addr1="서울특별시", addr2="강남구", addr3="역삼동", addr4="")
_OLD_KEY = hashlib.sha256("collective_shop|서울특별시|강남구|역삼동||테헤란로".encode("utf-8")).hexdigest()


def _raw(rows: list[tuple[object, str]], *, width: int = 21) -> pd.DataFrame:
    cols = COMMERCIAL_FACTORY.columns
    out = []
    for road, share in rows:
        r: list[object] = [""] * width
        values = {
            "sigungu": "서울특별시 강남구 역삼동", "road_name": road, "gross_area": "50",
            "price": "10,000", "contract_ym": "202105", "contract_day": "3", "share_raw": share,
        }
        r[COMMERCIAL_FACTORY.type_filter_col] = "집합"
        for name, v in values.items():
            if cols[name] < width:
                r[cols[name]] = v
        out.append(r)
    return pd.DataFrame(out)


def _refined(rows):
    return refine_collective_molit_dataframe(_raw(rows), asset_type="collective_shop")


def test_rows_without_road_name_stay_and_are_none():
    df = _refined([("", ""), ("nan", ""), ("   ", ""), (float("nan"), ""), ("테헤란로", "")])
    assert len(df) == 5
    assert df["road_name"].tolist() == [None, None, None, None, "테헤란로"]


def test_partial_ownership_columns():
    df = _refined([("테헤란로", "지분"), ("테헤란로", ""), ("테헤란로", float("nan"))])
    assert df["is_partial_ownership"].tolist() == [True, False, False]
    assert df["partial_ownership_label"].tolist() == ["지분", None, None]
    assert df["unit_price"].tolist() == [200.0, 200.0, 200.0]  # 지분 단가도 계산해 둔다


def test_partial_ownership_without_source_column(monkeypatch):
    import molit_raw

    cols = {k: v for k, v in COMMERCIAL_FACTORY.columns.items() if k != "share_raw"}
    schema = type(COMMERCIAL_FACTORY)(**{**COMMERCIAL_FACTORY.__dict__, "columns": cols})
    monkeypatch.setattr(molit_raw, "COMMERCIAL_FACTORY", schema)
    df = _refined([("테헤란로", "지분")])
    assert df["is_partial_ownership"].tolist() == [False]
    assert df["partial_ownership_label"].tolist() == [None]


def test_cluster_key_none_without_road_name():
    for road in (None, "", "  ", "nan", float("nan")):
        assert make_road_cluster_key(**_KEY_ARGS, road_name=road) is None
    assert make_road_cluster_key(**_KEY_ARGS, road_name="테헤란로") == _OLD_KEY


def _enriched():
    return imp.enrich_commercial_road(_refined([("", "지분"), ("테헤란로", ""), ("", "")]))


def test_enrich_modes_and_cluster_agg_drops_none():
    df = _enriched()
    assert df["resolution_mode"].tolist() == ["no_road", "road", "no_road"]
    assert df["cluster_key"].isna().tolist() == [True, False, True]
    agg = imp._cluster_agg(df)
    assert agg["cluster_key"].tolist() == [df["cluster_key"].iloc[1]]
    assert agg["n_total"].tolist() == [1]


class _Conn:
    def __init__(self):
        self.records: list[dict] = []

    def execute(self, _sql, batch):
        self.records.extend(batch)


class _Engine:
    def __init__(self):
        self.conn = _Conn()

    @contextlib.contextmanager
    def begin(self):
        yield self.conn


def test_insert_transactions_null_cluster_and_partial_columns():
    df = _enriched()
    key = df["cluster_key"].iloc[1]
    engine = _Engine()
    assert imp.insert_transactions(engine, df, {key: 7}, source="molit_shop_raw") == 3
    recs = engine.conn.records
    assert [r["cluster_id"] for r in recs] == [None, 7, None]
    assert [r["cluster_key"] for r in recs] == [None, key, None]
    assert [r["is_partial_ownership"] for r in recs] == [True, False, False]
    assert [r["partial_ownership_label"] for r in recs] == ["지분", None, None]
    for i, (r, row) in enumerate(zip(recs, df.itertuples(index=False))):
        seed = f"collective_shop|molit_shop_raw|{i}|{row.price}|{row.gross_area}|{row.contract_year}"
        assert r["transaction_hash"] == hashlib.sha256(seed.encode("utf-8")).hexdigest()


def test_summary_line_format():
    df = _enriched()
    df["beopjungri_code"] = ["1168010100", None, "1168010100"]
    assert imp._summary_line("molit_shop_raw", df) == (
        "IMP032_SUMMARY asset=collective_shop rows=3 partial=1(33.3%) no_road=2(66.7%) code_missing=1"
    )


def test_annual_group_excludes_partial_and_none_key():
    df = long_term._enrich_cluster_keys(
        _refined([("", ""), ("테헤란로", ""), ("테헤란로", "지분"), ("올림픽로", "지분")])
    )
    records = long_term._group_annual(df, "batch")
    assert [(r["road_name"], r["count"]) for r in records] == [("테헤란로", 1)]
    assert all(r["cluster_key"] for r in records)


@pytest.mark.parametrize("flags", [["--commercial"], [], ["--presale", "--commercial"]])
def test_fix_p2_commercial_plan_is_blocked(flags, capsys):
    from collective import fix_p2_deal_types as fdt

    assert fdt.main(["--collective-db", "collective_stats_p2r", *flags]) == 2
    assert "IMP-032" in capsys.readouterr().out

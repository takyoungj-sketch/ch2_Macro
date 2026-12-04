import pandas as pd

from app.collective.regression import engine
from app.collective.schemas import CollectiveRegressionRequest, CollectiveRegressionSpec


def _request(*, iqr: bool = False) -> CollectiveRegressionRequest:
    return CollectiveRegressionRequest(
        asset_type="apartment",
        model_type="linear",
        exclude_outliers_iqr=iqr,
        variables=CollectiveRegressionSpec(
            exclusive_area=True,
            building_age=False,
            floor=False,
            dong=False,
            contract_period=False,
        ),
    )


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            dict(transaction_id=1, price=1000, unit_price=10, exclusive_area=59.6866, contract_year=2022, contract_month=1,
                 contract_date="2022-01-02", dong=None, deal_type="중개거래", floor=1),
            dict(transaction_id=2, price=1100, unit_price=11, exclusive_area=59.9942, contract_year=2022, contract_month=2,
                 contract_date="2022-02-02", dong="", deal_type="직거래", floor=2),
            dict(transaction_id=3, price=1200, unit_price=12, exclusive_area=59.6866, contract_year=2022, contract_month=7,
                 contract_date="2022-07-02", dong="101동", deal_type="중개거래", floor=3),
            dict(transaction_id=4, price=1300, unit_price=12, exclusive_area=59.9942, contract_year=2022, contract_month=8,
                 contract_date="2022-08-02", dong="101동", deal_type="직거래", floor=4),
            dict(transaction_id=5, price=1400, unit_price=13, exclusive_area=59.6866, contract_year=2023, contract_month=1,
                 contract_date="2023-01-02", dong="102동", deal_type="직거래", floor=5),
        ]
    )


def test_data_diagnostics_uses_final_fit_rows_and_deal_period_matching():
    frame = _frame()
    req = _request()
    model, _, _, response = engine._run_regression_core(frame, req)
    prepared = engine._prepare_work(frame, req)
    fit_rows = prepared.loc[model.model.data.row_labels]

    diagnostics = engine._data_diagnostics(frame, fit_rows, model, req, response.model_type)

    assert diagnostics["n_fit"] == response.n == 5
    assert diagnostics["exclusive_area"] == {"distinct": 2, "min": 59.6866, "max": 59.9942}
    assert diagnostics["dong_unknown"] == {"count": 2, "by_period": {"2022H1": 2}}
    assert diagnostics["deal_type"]["brokered"] == 2
    assert diagnostics["deal_type"]["direct"] == 3
    assert diagnostics["deal_type"]["compared_n"] == 2
    assert diagnostics["deal_type"]["direct_price_ratio_median"] == 1.092
    assert diagnostics["error_distribution"]["mape"] == response.in_sample_mape
    assert len(diagnostics["top_residuals"]) == 5


def test_data_diagnostics_reports_iqr_removed_by_period():
    frame = pd.concat([_frame()] * 4, ignore_index=True)
    frame["transaction_id"] = range(len(frame))
    frame.loc[4, "unit_price"] = 100
    req = _request(iqr=True)
    model, _, _, response = engine._run_regression_core(frame, req)
    prepared = engine._prepare_work(frame, req)
    fit_rows = prepared.loc[model.model.data.row_labels]

    diagnostics = engine._data_diagnostics(frame, fit_rows, model, req, response.model_type)

    assert diagnostics["iqr"]["applied"] is True
    assert diagnostics["iqr"]["removed"] == 1
    assert diagnostics["iqr"]["removed_by_period"] == {"2023H1": 1}

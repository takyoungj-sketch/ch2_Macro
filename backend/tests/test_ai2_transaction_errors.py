"""AI2-014 거래별 예측·오차: 화면 적합과 같은 값인지, 없는 값을 만들지 않는지, 답 검증이 그 행을 보는지."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import app.ai2_screen.fit as fit_module
import app.ai2_screen.rows as rows_module
from app.ai2_screen import built_regression
from app.ai2_screen.claims import claims_in
from app.ai2_screen.final_check import identifier_rules
from app.ai2_screen.prompt import _csv_rows, build_text_parts
from app.ai2_screen.rows import model_row_lookup, sanitize_row
from app.ai2_screen.schemas import Ai2ContextEnvelope, AnswerEvidence, ScreenData
from app.ai2_screen.screen_facts import sanitize_context_for_model
from app.ai2_screen.verify import built_answer_evidence, verify_answer
from app.built.regression import engine

VARIABLES = {
    "gross_area": True, "land_area": True, "building_age": True, "road_width_dummy": False,
    "zone_type_dummy": True, "building_use_dummy": False, "structure_dummy": False, "asset_type_dummy": False,
}


def _frame(n=60):
    rng = np.random.default_rng(14)
    zones = ["일반상업", "준주거", "제2종일반주거"]
    frame = pd.DataFrame({
        "transaction_id": range(7001, 7001 + n),
        "gross_area": rng.uniform(80, 900, n).round(2),
        "land_area": rng.uniform(50, 500, n).round(2),
        "building_age": rng.integers(0, 40, n).astype(float),
        "zone_type": [zones[i % 3] for i in range(n)],
        "asset_type": "commercial",
        "contract_year": [2022 + i % 5 for i in range(n)],
        "diag_contract_date": [f"{2022 + i % 5}-{1 + i % 12:02d}-{1 + i % 28:02d}" for i in range(n)],
        "diag_deal_type": "중개거래",
        "addr1": "가상도", "addr2": "가상군", "addr3": "비밀면", "addr4": None, "addr5": "비밀리",
    })
    frame["price"] = (
        90 * frame.gross_area + 40 * frame.land_area - 300 * frame.building_age + rng.normal(0, 18_000, n) + 30_000
    ).clip(lower=900).round(0)
    return frame


@pytest.fixture
def screen(monkeypatch):
    """회귀 표본 조회만 가짜로 바꾼다. 설계행렬·적합은 실제 엔진이다."""
    state = {"frame": _frame(), "before": None, "year_index": None}

    def prepare(conn, req, *, count_partial=True, before_iqr=None, **_):
        if req.exclude_outliers_iqr and before_iqr is not None:
            before_iqr.append(state["before"])
        return state["frame"], req, False, "two_way", 0

    monkeypatch.setattr(engine, "_prepare_regression_scope", prepare)
    monkeypatch.setattr(engine, "_window_year_index", lambda wide, req: state["year_index"])
    return state


def _request(**kw):
    return {"asset_type": "commercial", "addr1": "가상도", "addr2": "가상군", "variables": VARIABLES, **kw}


def _screen_fit(frame, scale, level="sigungu"):
    request = engine.RegressionRunRequest.model_validate(_request(response_scale=scale))
    return engine._fit_ols(frame, request.variables, level, response_scale=scale, with_residuals=True)


class _Db:
    """추가 조회(지번 등)만 받는 가짜 연결."""

    def execute(self, statement, params=None):
        ids = (params or {}).get("ids", [])
        rows = [{"id": i, "lot_number": f"{i}-9"} for i in ids]
        return SimpleNamespace(mappings=lambda: rows)


def _load(frame_request, facts=None, notes=None):
    return rows_module.fetch_built_rows_with_ids(
        _Db(), query_scope={"regression": frame_request}, seed_text="s", notes=notes
    )


@pytest.mark.parametrize("scale", ["linear", "log", "loglog"])
def test_rows_carry_the_screen_fit(screen, scale):
    frame = screen["frame"]
    frame.loc[3, "building_age"] = np.nan
    primary = _screen_fit(frame, scale)
    notes = {}
    rows = {row["transaction_id"]: row for row in fit_module.regression_rows(None, _request(response_scale=scale), notes)}

    assert len(primary.residuals.influential) == 5
    for trade in primary.residuals.influential:
        row = rows[trade.transaction_id]
        assert (row["predicted"], row["error_pct"]) == (trade.predicted, trade.error_pct)
    assert round(notes["mape"], 2) == primary.mape
    assert notes["prediction"] is None

    fitted = [row for row in rows.values() if row["fit"] == "포함"]
    assert len(fitted) == primary.n == len(frame) - 1
    for row in fitted:
        assert row["error_pct"] == pytest.approx((row["price"] - row["predicted"]) / row["price"] * 100, abs=0.06 + 5 / row["price"])


def test_pool_refit_uses_the_pool_fit(screen, monkeypatch):
    pool = SimpleNamespace(df=screen["frame"])
    monkeypatch.setattr(engine, "_prepare_pool_refit", lambda conn, req, refit: (pool, None))
    request = _request(pool_refit={"admin_level": "eupmyeondong", "region_column": None, "model_signature": "s"})
    notes = {}
    rows = fit_module.regression_rows(None, request, notes)
    parsed = engine.RegressionRunRequest.model_validate(request)
    primary = engine._fit_ols(
        pool.df, parsed.variables, "eupmyeondong", response_scale="linear", pool_refit=parsed.pool_refit
    )
    assert round(notes["mape"], 2) == primary.mape
    assert all(row["predicted"] is not None for row in rows)
    assert "iqr" not in notes


def test_excluded_row_is_blank_and_header_explains_columns(screen):
    screen["frame"].loc[3, "building_age"] = np.nan
    rows, _, _, ids = _load(_request())
    lines = _csv_rows(rows).splitlines()
    header = lines[0].split("|")
    at = header.index("fit")
    assert header[at + 1:at + 4] == [
        "predicted(만원, 회귀 예측)", "error_pct(%, (실제-예측)/실제, 양수=과소평가)", "transaction_type",
    ]
    cells = lines[ids[7004]].split("|")
    assert cells[at].startswith("제외:") and cells[at + 1:at + 3] == ["", ""]
    fitted = lines[ids[7001]].split("|")
    assert fitted[at] == "포함" and all(fitted[at + 1:at + 3]) and "." not in fitted[at + 1]
    assert all(len(line.split("|")) == len(header) for line in lines)


def _tables(text):
    """근거 글의 오차 표 -> {제목: [칸 목록, ...]}. 거래 CSV보다 앞에 있어야 한다."""
    block = text.split("거래별 오차 표(", 1)[1].split("\n\n같은 조회 조건의 거래 목록", 1)[0]
    parts = [part.splitlines() for part in block.split("\n[")[1:]]
    return {lines[0].rstrip("]"): [line.split("|") for line in lines[1:] if "|" in line and not line.startswith("순위|")] for lines in parts}


def _expected(frame, limit, key):
    primary = _screen_fit(frame, "linear")
    request = engine.RegressionRunRequest.model_validate(_request())
    y, X, _ = engine._build_design_matrix(frame, request.variables, unified=False, response_scale="linear")
    design = np.column_stack([np.ones(len(X)), X.to_numpy()])
    predicted = design @ np.linalg.lstsq(design, y.to_numpy(), rcond=None)[0]
    assert primary.n == len(y)
    error = pd.Series((y.to_numpy() - predicted) / y.to_numpy() * 100, index=y.index)
    size = key(error)
    return [round(value, 1) for value in error[size.sort_values(ascending=False).index[:limit]]]


def test_error_tables_are_sorted_over_the_whole_fit_before_sampling(screen, monkeypatch):
    monkeypatch.setattr(rows_module, "REGRESSION_TRANSACTION_LIMIT", 20)
    frame = screen["frame"]
    frame["building_use"] = "업무|시설"
    frame["transaction_id"] += 9_100_000_000
    text, data, _ = _text(monkeypatch, _request())
    assert (len(data.rows), data.total_rows) == (20, 60)
    assert "거래별 오차 표(기본 회귀 적합 표본 60건 전체에서 정렬). 오차율(%) = (거래금액 - 예측금액) / 거래금액 × 100. " in text
    assert "순위|row_no|계약일|거래금액|예측금액|오차율(%)|연면적(㎡)|건축물용도" in text
    tables = _tables(text)
    assert list(tables) == [
        "절대오차 큰 순, 20건까지", "과소평가(오차율 양수) 큰 순, 10건까지",
        "과대평가(오차율 음수) 큰 순, 10건까지", "절대오차 작은 순, 10건까지",
    ]
    smallest = [abs(float(row[5])) for row in tables["절대오차 작은 순, 10건까지"]]
    assert smallest == sorted(smallest) and smallest[-1] <= min(abs(float(row[5])) for row in tables["절대오차 큰 순, 20건까지"])
    for title, limit, key in (
        ("절대오차 큰 순, 20건까지", 20, lambda e: e.abs()),
        ("과소평가(오차율 양수) 큰 순, 10건까지", 10, lambda e: e[e > 0]),
        ("과대평가(오차율 음수) 큰 순, 10건까지", 10, lambda e: -e[e < 0]),
        ("절대오차 작은 순, 10건까지", 10, lambda e: -e.abs()),
    ):
        assert [float(row[5]) for row in tables[title]] == _expected(frame, limit, key)
        assert [row[0] for row in tables[title]] == [str(i) for i in range(1, limit + 1)]
    rows = {str(row["row_no"]): row for row in data.rows}
    cells = [row for table in tables.values() for row in table]
    assert {len(row) for row in cells} == {8} and {row[7] for row in cells} == {"업무 시설"}
    inside = [row for row in cells if row[1] != "추출 밖"]
    assert inside and len(inside) < len(cells)
    for row in inside:
        real = rows[row[1]]
        assert (row[2], row[3], float(row[5]), float(row[6])) == (real["period"], real["price_text"], real["error_pct"], real["area_sqm"])
        assert row[4] == rows_module._price_text(round(real["predicted"]))
    assert not any(str(identifier) in text for identifier in frame.transaction_id)
    assert identifier_rules(text) == []


def test_tied_errors_share_a_rank_in_list_order(screen, monkeypatch):
    frame = screen["frame"]
    worst = int(_screen_fit(frame, "linear").residuals.influential[0].transaction_id)
    twin = frame[frame.transaction_id == worst].assign(transaction_id=9999)
    screen["frame"] = pd.concat([frame, twin], ignore_index=True)
    text, _, _ = _text(monkeypatch, _request())
    table = _tables(text)["절대오차 큰 순, 20건까지"]
    ranks = [int(row[0]) for row in table]
    tied = [rank for rank in ranks if ranks.count(rank) == 2]
    assert len(tied) == 2 and tied[0] + 1 not in ranks
    first, second = [int(row[1]) for row in table if int(row[0]) == tied[0]]
    assert first < second


def test_empty_side_of_the_table_says_none():
    fitted = pd.DataFrame({
        "transaction_id": [1], "price": [100.0], "predicted": [150.0], "error_pct": [-50.0], "error_raw": [-50.0],
        "gross_area": [10.0], "diag_contract_date": ["2026-01-02"], "contract_year": [2026], "building_use": [None],
    })
    text, outside, numbers = rows_module.error_tables(fitted, {1: 1})
    assert numbers == [] and "레버리지" not in text  # 레버리지 칸이 없으면 줄도 없다
    assert "[과소평가(오차율 양수) 큰 순, 10건까지]\n없음\n" in text and outside == {}
    assert text.endswith("1|1|2026-01-02|100만원|150만원|-50.0|10.0|")


def test_only_regression_requests_use_the_lower_row_limit(screen, monkeypatch):
    assert (rows_module.REGRESSION_TRANSACTION_LIMIT, rows_module.TRANSACTION_LIMIT) == (1_800, 2_000)
    rows = [{"price": i} for i in range(2_100)]
    assert len(rows_module._sample(rows, "s", rows_module.TRANSACTION_LIMIT)[0]) == 2_000
    limits = []
    monkeypatch.setattr(rows_module, "_sample", lambda rows, seed, limit: (limits.append(limit), (rows, len(rows)))[1])
    _load(_request())
    assert limits == [1_800]
    monkeypatch.setattr(rows_module, "build_transaction_where", lambda **_: ("TRUE", {}))
    db = SimpleNamespace(execute=lambda *a: SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [])))
    rows_module.fetch_built_rows_with_ids(db, query_scope={"asset_type": "commercial"}, seed_text="s")
    assert limits == [1_800, 2_000]


def test_trade_only_in_the_table_is_checked_against_itself(screen, monkeypatch):
    frame = screen["frame"]
    frame["diag_contract_date"] = [f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(len(frame))]
    monkeypatch.setattr(rows_module, "REGRESSION_TRANSACTION_LIMIT", 20)
    _, data, _ = _text(monkeypatch, _request())
    assert data.outside_rows and all(number < 0 for number in data.outside_rows)
    lookup = built_regression.verification_rows(data)
    first, second = list(data.outside_rows.values())[:2]

    def check(row, error, predicted):
        answer = f"{row['contract_date']} 거래의 오차율은 {error}%, 예측금액은 {predicted:,}만원입니다"
        verification, numbers = verify_answer(answer, built_regression.answer_evidence(data), rows=lookup)
        assert numbers == set()  # 거래 행에 없는 번호를 화면으로 내보내지 않는다.
        return [span.kind for span in verification.number_spans], verification

    assert check(first, first["error_pct"], round(first["predicted"]))[0] == ["row_match", "row_match"]
    kinds, verification = check(first, second["error_pct"], round(second["predicted"]))
    assert "row_match" not in kinds and "evidence_match" not in kinds
    for item in verification.items:
        assert not item.row_numbers and "-" not in item.message.split("값이 다릅니다.")[-1].split(" ")[1]


@pytest.mark.parametrize("facts, request_extra, shown", [
    ({"partial_tx_count": 3}, {}, True), ({"analysis_scope": {"partial_tx_count": 3}}, {}, True),
    ({"partial_tx_count": 0}, {}, False), ({}, {}, False),
    ({"partial_tx_count": 3}, {"include_partial": True}, False),
])
def test_partial_ownership_line(screen, monkeypatch, facts, request_extra, shown):
    facts = {**facts, "regression_partial_excluded": 77}
    text, data, _ = _text(monkeypatch, _request(**request_extra), facts)
    line = ("\n지분 거래 제외: 같은 지역·기간·필터에서 지분 거래를 포함하면 63건(화면 거래목록 건수는 지분 거래를 포함해 셈), "
            "지분 거래 3건을 뺀 회귀 지역 표본은 60건(아래 거래 행이 이 표본)\n")
    assert (line in text) is shown
    assert "77건" not in text
    if shown:
        assert data.total_rows == 60
        # 합계도 근거라서 답의 「63건」은 근거 일치다.
        kinds = {raw: kind for raw, kind in _spans("거래목록은 지분 포함 63건, 회귀 표본은 60건입니다", data)}
        assert kinds == {"63건": "evidence_match", "60건": "evidence_match"}


def test_partial_total_counts_before_iqr(screen, monkeypatch):
    frame = screen["frame"]
    screen["before"] = frame
    screen["frame"] = frame.drop(index=[5, 6])
    text, data, _ = _text(monkeypatch, _request(exclude_outliers_iqr=True), {"partial_tx_count": 3})
    assert data.total_rows == 58
    assert (
        "\n지분 거래 제외: 같은 지역·기간·필터에서 지분 거래를 포함하면 63건(화면 거래목록 건수는 지분 거래를 포함해 셈), "
        "지분 거래 3건을 뺀 회귀 지역 표본은 IQR 제외 전 60건(아래 거래 행은 이 표본에서 IQR 이상치를 뺀 것)"
        "\nIQR 이상치 제외(회귀 지역 표본): 제외 전 60건, IQR로 빠진 거래 2건\n"
    ) in text


@pytest.mark.parametrize("request_extra", [
    {"exclude_direct_trades": True}, {"building_age_min": 0}, {"building_age_max": 60},
    {"pool_refit": {"admin_level": "eupmyeondong", "region_column": None, "model_signature": "s"}},
])
def test_partial_total_is_left_out_when_it_cannot_be_counted(screen, monkeypatch, request_extra):
    monkeypatch.setattr(engine, "_prepare_pool_refit", lambda conn, req, refit: (SimpleNamespace(df=screen["frame"]), None))
    text, _, _ = _text(monkeypatch, _request(**request_extra), {"partial_tx_count": 3})
    assert "\n지분 거래 제외: 회귀 지역 표본은 지분 거래 3건을 뺀 수이며, 거래목록 건수에는 들어 있음\n" in text
    assert "포함하면" not in text


@pytest.mark.parametrize("regression, notes, total, expected", [
    ({}, {}, 95, {"excluded": 1, "with_partial": 96, "sample": 95}),
    ({"exclude_outliers_iqr": True}, {"iqr": {"before_n": 95, "excluded_n": 3}}, 92,
     {"excluded": 1, "with_partial": 96, "sample": 95}),
    ({"exclude_outliers_iqr": True}, {}, 92, 1),  # IQR 제외 전 건수가 없다
    ({}, {}, None, 1), ({}, {}, 0, 1),
    ({"exclude_direct_trades": True}, {}, 95, 1),
    # 연식 필터: 회귀는 대장 연식으로 채운 뒤 거르고 거래목록은 원장 연식으로 거른다.
    ({"building_age_min": 0}, {}, 95, 1), ({"building_age_max": 30}, {}, 95, 1),
    ({"building_age_min": 5, "building_age_max": 30, "exclude_outliers_iqr": True},
     {"iqr": {"before_n": 95, "excluded_n": 3}}, 92, 1),
    ({"building_age_min": None, "building_age_max": None}, {}, 95, {"excluded": 1, "with_partial": 96, "sample": 95}),
])
def test_partial_counts(regression, notes, total, expected):
    assert built_regression._partial_counts(1, regression, notes, total) == expected


def _spans(answer, data):
    verification, _ = verify_answer(
        answer, built_regression.answer_evidence(data), rows=built_regression.verification_rows(data)
    )
    raw = answer.encode("utf-16-le")
    return [(raw[s.start * 2:s.end * 2].decode("utf-16-le"), s.kind) for s in verification.number_spans]


def test_rows_without_regression_have_no_prediction_columns():
    row = sanitize_row({"price": 100, "gross_area": 10}, 1)
    assert not {"predicted", "error_pct"} & set(row)
    assert "predicted" not in _csv_rows([row])
    assert "predicted" not in model_row_lookup([row])[1]


def _text(monkeypatch, request, facts=None, view=None):
    envelope = Ai2ContextEnvelope(
        context={"app": "built", "panel": "RegressionCard", "scope": {"region_label": "가상군"}, "facts": facts or {}},
        query_scope={"regression": request},
    )
    data = built_regression.load(_Db(), envelope)
    text, _, _ = built_regression.evidence_text(sanitize_context_for_model(data.evidence_context), data)
    return text, data, envelope


def test_time_adjusted_regression_says_so_instead_of_predicting(screen, monkeypatch):
    screen["year_index"] = SimpleNamespace(available=True, factor=lambda year: 1.1)
    text, data, _ = _text(monkeypatch, _request())
    assert "\n거래별 예측: 미제공(시점 보정 회귀)\n" in text
    assert "error_pct(" not in text and "거래별 오차 표(" not in text and data.transaction_mape is None


@pytest.mark.parametrize("case", ["raises", "too_few", "blocked"])
def test_failed_fit_keeps_the_question_alive(screen, monkeypatch, case):
    if case == "raises":
        monkeypatch.setattr(fit_module, "_fit_errors", lambda *a, **k: (_ for _ in ()).throw(np.linalg.LinAlgError()))
    elif case == "too_few":
        screen["frame"] = screen["frame"].iloc[:9]
    else:
        monkeypatch.setattr(fit_module, "judge_exog", lambda exog: SimpleNamespace(tier="blocked"))
    text, data, _ = _text(monkeypatch, _request())
    assert "\n거래별 예측: 미제공\n" in text
    assert "error_pct(" not in text and "거래별 오차 표(" not in text and data.rows and data.transaction_mape is None


def _influential_facts(frame):
    residuals = _screen_fit(frame, "linear").residuals
    keys = ("rank", "contract_year", "price", "predicted", "error_pct", "gross_area", "land_area", "cooks_d", "leverage")
    return residuals.influential, {"screen_residuals": {
        "n": residuals.n, "influential": [{**{k: getattr(t, k) for k in keys}, "row_no": 999} for t in residuals.influential],
    }}


def test_influential_trade_points_to_its_own_row(screen, monkeypatch):
    trades, facts = _influential_facts(screen["frame"])
    text, data, _ = _text(monkeypatch, _request(), facts)
    sent = sanitize_context_for_model(data.evidence_context)["facts"]["screen_residuals"]
    assert sent["influential_basis"] == "Cook 거리가 큰 순(회귀식에 미친 영향), 오차 크기 순이 아님"
    by_row = {row["row_no"]: row for row in data.rows}
    for trade, shown in zip(trades, sent["influential"]):
        row = by_row[shown["row_no"]]
        assert (row["price"], row["predicted"], row["error_pct"]) == (trade.price, trade.predicted, trade.error_pct)
    assert not any(str(trade.transaction_id) in text for trade in trades)
    assert all(value not in text for value in ("비밀면", "비밀리", "-9|"))
    assert identifier_rules(text) == []


def test_ambiguous_influential_trade_gets_no_row_number(screen, monkeypatch):
    frame = screen["frame"]
    target = _screen_fit(frame, "linear").residuals.influential[0].transaction_id
    twin = frame[frame.transaction_id == target].assign(transaction_id=9999)
    screen["frame"] = pd.concat([frame, twin], ignore_index=True)
    trades, facts = _influential_facts(screen["frame"])
    _, data, _ = _text(monkeypatch, _request(), facts)
    shown = data.evidence_context["facts"]["screen_residuals"]["influential"]
    twins = [i for i, trade in enumerate(trades) if trade.transaction_id in (target, 9999)]
    assert twins and all("row_no" not in shown[i] for i in twins)
    assert any("row_no" in item for item in shown)

    # 같은 거래 둘 중 하나만 추출돼도 행 번호를 붙이지 않는다.
    monkeypatch.setattr(rows_module, "_sample", lambda rows, seed, limit: ([r for r in rows if r["transaction_id"] != 9999], len(rows)))
    _, data, _ = _text(monkeypatch, _request(), facts)
    shown = data.evidence_context["facts"]["screen_residuals"]["influential"]
    assert all("row_no" not in shown[i] for i in twins)


def test_iqr_line_counts_the_regression_region(screen, monkeypatch):
    frame = screen["frame"]
    screen["before"] = frame
    screen["frame"] = frame.drop(index=[5, 6])
    text, data, _ = _text(monkeypatch, _request(exclude_outliers_iqr=True), {"regression_iqr": {"before_n": 1, "excluded_n": 1}})
    assert "\nIQR 이상치 제외(회귀 지역 표본): 제외 전 60건, IQR로 빠진 거래 2건\n" in text
    assert data.total_rows == 58
    assert {60.0, 2.0} <= set(built_regression.answer_evidence(data).numbers)
    # 꺼져 있으면 줄이 없고, 화면이 보낸 같은 이름의 값은 쓰지 않는다.
    text, _, _ = _text(monkeypatch, _request(), {"regression_iqr": {"before_n": 1, "excluded_n": 1}, "transaction_prediction": "거짓"})
    assert "IQR 이상치 제외(" not in text and "거짓" not in text


def test_screen_mape_difference_is_reported_without_changing_the_input(screen, monkeypatch):
    mape = _screen_fit(screen["frame"], "linear").mape
    kinds = []
    for value in (mape, round(mape + 0.01, 2), round(mape + 0.02, 2)):
        _, data, envelope = _text(monkeypatch, _request(), {"primary": {"n": 60, "mape": value}})
        kinds.append([item.kind for item in built_regression.screen_checks(envelope, data)])
    assert kinds == [[], [], ["transaction_mape"]]
    assert "transaction_mape" not in build_text_parts(context={}, rows=data.rows, total_rows=data.total_rows)[0]


ROWS = {
    1: {"contract_date": "2026-06-19", "price": 137300, "gross_area": 416.84, "predicted": 101234.5, "error_pct": 26.3},
    2: {"contract_date": "2025-03-05", "price": 105000, "gross_area": 1091.0, "predicted": 132195.0, "error_pct": -25.9},
    3: {"contract_date": "2024-01-02", "price": 8000, "gross_area": 90.0, "predicted": None, "error_pct": None},
}
CONTEXT = {"scope": {"period": {"contract_year_from": 2021, "contract_year_to": 2026}}, "facts": {
    "primary": {"n": 89, "mape": 72.16},
    "screen_residuals": {"n": 89, "influential": [
        {"rank": 1, "row_no": 2, "contract_year": 2025, "price": 105000, "predicted": 132195.0, "error_pct": -25.9, "cooks_d": 0.3481},
    ]},
}}


def _kinds(answer, rows=ROWS, context=CONTEXT):
    raw = answer.encode("utf-16-le")
    spans = verify_answer(answer, context, rows=rows)[0].number_spans
    return {raw[s.start * 2:s.end * 2].decode("utf-16-le"): s.kind for s in spans}


@pytest.mark.parametrize("answer, value, kind", [
    ("1번 거래의 오차율은 26.3%입니다", "26.3%", "row_match"),
    ("2번 거래의 오차율은 -25.9%입니다", "-25.9%", "row_match"),
    ("2번 거래의 절대 오차율은 25.9%입니다", "25.9%", "row_match"),
    ("2026-06-19 거래의 오차율은 26.3%입니다", "26.3%", "row_match"),
    # 다른 행의 오차율. 화면 근거(영향 거래)에 있는 값이어도 그 행의 값이 아니면 일치가 아니다.
    ("1번 거래의 오차율은 -25.9%입니다", "-25.9%", "unsupported"),
    ("2026-06-19 거래의 오차율은 -25.9%입니다", "-25.9%", "unsupported"),
    ("| 2026-06-19 | 13억 7,300만원 | 416.84㎡ | -25.9 |", "-25.9", "unsupported"),
    ("| 2026-06-19 | 13억 7,300만원 | 416.84㎡ | 26.3 |", "26.3", "row_match"),
    ("1번 거래의 오차율은 -26.3%입니다", "-26.3%", "unsupported"),
    ("3번 거래의 오차율은 26.3%입니다", "26.3%", "unsupported"),
    # 예측금액
    ("1번 거래의 예측금액은 10억 1,235만원입니다", "10억 1,235만원", "row_match"),
    ("1번 거래는 13억 7,300만원, 예측 10억 1,235만원", "10억 1,235만원", "row_match"),
    ("| 1번 | 13억 7,300만원 | 10억 1,235만원 |", "10억 1,235만원", "row_match"),
    ("1번 거래의 예측금액은 13억 2,195만원입니다", "13억 2,195만원", "row_mismatch"),
    ("1번 거래의 예측금액은 13억 7,300만원입니다", "13억 7,300만원", "row_mismatch"),
    ("3번 거래의 예측금액은 8,000만원입니다", "8,000만원", "unsupported"),
    # 거래금액 오류는 계속 잡는다.
    ("1번 거래금액은 10억 5,000만원입니다", "10억 5,000만원", "row_mismatch"),
    ("1번 거래의 거래금액은 10억 1,235만원입니다", "10억 1,235만원", "row_mismatch"),
    # 행을 밝히지 않은 문장
    ("가장 큰 오차율은 26.3%입니다", "26.3%", "row_match"),
    ("평균 절대 오차율은 26.3%입니다", "26.3%", "unsupported"),
    ("MAPE는 26.3%입니다", "26.3%", "unsupported"),
    ("상위 26.3%입니다", "26.3%", "unsupported"),
    ("금액은 10억 1,235만원입니다", "10억 1,235만원", "unsupported"),
    ("1번 거래와 달리 학습 MAPE는 72.16%입니다", "72.16%", "evidence_match"),
])
def test_answer_is_checked_against_its_own_row(answer, value, kind):
    assert _kinds(answer)[value] == kind


def test_rows_without_predictions_are_checked_as_before():
    rows = {number: {k: v for k, v in row.items() if k not in ("predicted", "error_pct")} for number, row in ROWS.items()}
    assert _kinds("1번 거래의 오차율은 -25.9%입니다", rows)["-25.9%"] == "evidence_match"
    assert _kinds("1번 거래의 예측금액은 10억 1,235만원입니다", rows)["10억 1,235만원"] == "row_mismatch"
    assert _kinds("가장 큰 오차율은 26.3%입니다", rows)["26.3%"] == "unsupported"


def test_row_number_is_not_numeric_evidence():
    context = {"facts": {"screen_residuals": {"n": 89, "influential": [{"rank": 1, "row_no": 57, "price": 100}]}}}
    assert 57.0 not in built_answer_evidence(context).numbers


@pytest.mark.parametrize("answer, kind", [
    ("계약연도 2021", "evidence_match"), ("2021은 적습니다", "evidence_match"), ("| 2021 | 3 |", "evidence_match"),
    ("2021에는 적습니다", "evidence_match"), ("1999에는 적습니다", "unsupported"), ("2022에는 적습니다", "unsupported"),
    ("2,021건", "unsupported"), ("2021건", "unsupported"), ("2021만원", "unsupported"), ("2021%", "unsupported"),
    ("2021 세대", "unsupported"), ("2021개", "unsupported"), ("2021원", "unsupported"), ("2,021 정도", "unsupported"),
])
@pytest.mark.parametrize("has_transactions", [True, False])
def test_bare_year(answer, kind, has_transactions):
    evidence = AnswerEvidence(numbers=[3.0], years=[2021.0, 2026.0], has_transactions=has_transactions)
    assert verify_answer(answer, evidence)[0].number_spans[0].kind == kind


@pytest.mark.parametrize("form", ["2024년", "2024"])
def test_bare_year_is_read_like_a_year_with_its_unit(form):
    context = {"facts": {"primary": {"n": 3}}}
    assert _kinds(f"계약연도 {form}", context=context)[form] == "row_match"
    assert _kinds(f"3번 거래는 {form} 계약", context=context)[form] == "row_match"
    assert _kinds(f"1번 거래는 {form} 계약", context=context)[form] == "unsupported"


def test_labels_do_not_change_claim_values():
    claims = claims_in("예측금액은 약 3억원, 평균 오차율 12.5%, 오차율: 7.5%")
    assert [(claim.value, claim.label) for claim in claims] == [(30000, "predicted"), (12.5, ""), (7.5, "error_pct")]


def test_screen_data_default_has_no_mape():
    assert ScreenData([], 0, {}, (), {}, None).transaction_mape is None


TABLE = """오차가 큰 {count}건을 순서대로 정리했습니다.

| 순위 | {row_header} | 계약일 | 거래금액 | 예측금액 | 오차율(%) |
|---:|---|---|---|---|---|
| 7 | {first} | 2026-06-19 | 13억 7,300만원 | 10억 1,235만원 | 26.3 |
| 9 | 2 | 2025-03-05 | 10억 5,000만원 | 13억 2,195만원 | -25.9 |"""


def _table_kinds(**kw):
    answer = TABLE.format(**{"count": "2건", "row_header": "행 번호", "first": "1", **kw})
    raw = answer.encode("utf-16-le")
    spans = verify_answer(answer, CONTEXT, rows=ROWS)[0].number_spans
    return [(raw[s.start * 2:s.end * 2].decode("utf-16-le"), s.kind) for s in spans]


@pytest.mark.parametrize("row_header", ["행 번호", "행번호", "row_no", "**행 번호**"])
def test_correct_table_answer_passes(row_header):
    kinds = _table_kinds(row_header=row_header)
    assert kinds[0] == ("2건", "evidence_match")
    assert {kind for _, kind in kinds[1:]} == {"row_match"}
    assert not any(raw in ("7", "9", "1", "2") for raw, _ in kinds)  # 순위·행 번호는 숫자로 대조하지 않는다


def test_wrong_table_answers_are_still_caught():
    # 표의 본문 행 수와 다른 건수
    assert ("3건", "unsupported") in _table_kinds(count="3건")
    # 행 번호 칸과 다른 거래의 값: 2번 행에 1번 거래의 금액·예측·오차율
    wrong = _table_kinds(first="2")
    assert ("13억 7,300만원", "row_mismatch") in wrong and ("26.3", "unsupported") in wrong
    # 없는 행 번호는 숫자로 남아 주황
    assert ("99", "unsupported") in _table_kinds(first="99")
    # 순위가 아닌 칸의 엉뚱한 정수
    assert ("2", "unsupported") in _table_kinds(row_header="구분")


def test_count_only_applies_to_the_paragraph_right_above_the_table():
    answer = TABLE.format(count="2건", row_header="행 번호", first="1").replace(
        "정리했습니다.\n\n", "정리했습니다.\n\n표는 아래와 같습니다.\n\n"
    )
    spans = verify_answer(answer, CONTEXT, rows=ROWS)[0].number_spans
    assert spans[0].kind == "unsupported"


@pytest.mark.parametrize("reference", ["row 1", "row_no 1", "행 번호 1", "행번호 1", "ROW 1", "row_no: 1", "1번"])
def test_row_words_point_to_the_row(reference):
    answer = f"{reference} 거래의 예측금액은 10억 1,235만원, 오차율은 26.3%입니다"
    assert _kinds(answer) == {"10억 1,235만원": "row_match", "26.3%": "row_match"}
    assert _kinds(answer.replace("26.3%", "-25.9%"))["-25.9%"] == "unsupported"
    _, numbers = verify_answer(answer, CONTEXT, rows=ROWS)
    assert numbers == {1}


def test_missing_row_word_stays_a_number():
    assert _kinds("row 99 거래의 오차율은 26.3%입니다")["99"] == "unsupported"


# --- 보완 3: 칸이 어긋난 줄, 순위 범위, 레버리지 1 줄 ---

def _table(rows, header="| 순위 | 행 번호 | 계약일 | 거래금액 | 예측금액 | 오차율(%) |", count=None):
    body = "\n".join(rows)
    count = count or f"{len(rows)}건"
    return f"오차가 큰 {count}입니다.\n\n{header}\n|---|---|---|---|---|---|\n{body}"


GOOD1 = "| 1 | 1 | 2026-06-19 | 13억 7,300만원 | 10억 1,235만원 | 26.3 |"
GOOD2 = "| 2 | 2 | 2025-03-05 | 10억 5,000만원 | 13억 2,195만원 | -25.9 |"


def _status(answer):
    return verify_answer(answer, CONTEXT, rows=ROWS)[0].status


def test_shifted_line_keeps_its_numbers():
    assert _status(_table([GOOD1, GOOD2])) == "pass"
    # 순위 칸이 빠져 행 번호가 「순위」 열로 밀린 줄: 다른 거래의 번호, 없는 번호 모두 경고
    other = "| 2 | 2026-06-19 | 13억 7,300만원 | 10억 1,235만원 | 26.3 |"
    missing = "| 999 | 2026-06-19 | 13억 7,300만원 | 10억 1,235만원 | 26.3 |"
    assert _status(_table([other, GOOD2])) == "warning"
    assert _status(_table([missing, GOOD2])) == "warning"
    # 칸이 하나 더 있는 줄도 같다
    extra = "| 1 | 2 | 비고 | 2026-06-19 | 13억 7,300만원 | 10억 1,235만원 | 26.3 |"
    extra_missing = "| 1 | 999 | 비고 | 2026-06-19 | 13억 7,300만원 | 10억 1,235만원 | 26.3 |"
    assert _status(_table([extra, GOOD2])) == "warning"
    assert _status(_table([extra_missing, GOOD2])) == "warning"


@pytest.mark.parametrize("rank, status", [
    ("4823", "warning"), ("0", "warning"), ("1", "pass"), ("20", "pass"), ("7위", "pass"), ("21", "warning"),
])
def test_rank_cell_is_only_an_order_within_range(rank, status):
    # 근거에 0 근처 값이 없는 화면. 범위 밖 순위는 숫자로 남아 원래 규칙대로 대조된다.
    context = {**CONTEXT, "facts": {**CONTEXT["facts"], "screen_residuals": {"n": 89, "influential": []}}}
    answer = _table([GOOD1.replace("| 1 |", f"| {rank} |", 1), GOOD2])
    assert verify_answer(answer, context, rows=ROWS)[0].status == status


def test_out_of_range_rank_is_judged_by_the_usual_rule():
    # 순위 칸의 0은 지우지 않는다. 근거에 Cook 거리 0.3481이 있으면 정수 ±0.5 규칙으로 근거 일치다(원래 규칙).
    kinds = _table_kinds_of(_table([GOOD1.replace("| 1 |", "| 0 |", 1), GOOD2]))
    assert ("0", "evidence_match") in kinds


def _table_kinds_of(answer):
    raw = answer.encode("utf-16-le")
    return [(raw[s.start * 2:s.end * 2].decode("utf-16-le"), s.kind)
            for s in verify_answer(answer, CONTEXT, rows=ROWS)[0].number_spans]


def test_tied_ranks_and_long_tables_pass():
    assert _status(_table([GOOD1, GOOD2.replace("| 2 |", "| 1 |", 1)])) == "pass"
    # 표 본문이 20행을 넘으면 그 행 수까지 순위로 본다.
    rows = [GOOD1] * 23 + [GOOD1.replace("| 1 |", "| 24 |", 1)]
    assert _status(_table(rows)) == "pass"
    assert _status(_table([GOOD1] * 23 + [GOOD1.replace("| 1 |", "| 25 |", 1)])) == "warning"


def test_two_tables_are_each_checked():
    first = _table([GOOD1, GOOD2])
    assert _status(first + "\n\n" + first) == "pass"
    for wrong in (
        GOOD1.replace("13억 7,300만원", "12억"),           # 금액
        GOOD1.replace("10억 1,235만원", "13억 2,195만원"),  # 예측
        GOOD1.replace("| 26.3 |", "| 31.4 |"),             # 오차율
        GOOD1.replace("| 1 | 1 |", "| 1 | 2 |"),           # 행 번호
    ):
        assert _status(first + "\n\n" + _table([wrong, GOOD2])) == "warning", wrong


def _lonely(screen, zone="외딴지역"):
    """용도지역 범주에 한 거래뿐이면 그 더미가 그 거래를 그대로 맞춘다(레버리지 1)."""
    frame = screen["frame"]
    frame.loc[[4, 9], "zone_type"] = [zone, zone + "2"]
    return [int(frame.loc[i, "transaction_id"]) for i in (4, 9)]


def test_exact_leverage_line_under_the_best_fit_table(screen, monkeypatch):
    lonely = _lonely(screen)
    text, data, _ = _text(monkeypatch, _request())
    block = text.split("[절대오차 작은 순, 10건까지]\n", 1)[1].split("\n\n", 1)[0].splitlines()
    numbers = [int(row["row_no"]) for row in data.rows if row["error_pct"] in (0.0, -0.0) and row["fit"] == "포함"]
    expected = sorted(numbers)
    note = block[-1]
    assert note.startswith("이 표에서 레버리지 1(0.999 이상)인 거래 2건(row_no ")
    assert sorted(int(n) for n in note.split("row_no ")[1].split(")")[0].split(", ")) == expected
    assert note.endswith("그 거래를 빼면 추정할 수 없는 계수가 있어 회귀식이 그 거래에 맞춰짐")
    # 표의 행은 바뀌지 않는다: 머리글 + 10행 + 이 줄
    assert len(block) == 12 and all(line.count("|") == 7 for line in block[:-1])
    assert len(lonely) == 2 and not any(str(i) in text for i in lonely)
    # 다른 표에는 줄이 없다
    assert text.count("레버리지 1(") == 1
    # 「2건」은 근거 일치
    assert ("2건", "evidence_match") in _spans("레버리지가 높은 거래는 2건입니다", data)
    without = ScreenData(data.rows, data.total_rows, {}, (), data.evidence_context, None, outside_rows=data.outside_rows)
    assert ("2건", "unsupported") in _spans("레버리지가 높은 거래는 2건입니다", without)
    # 거래 행 CSV에는 레버리지가 없다
    assert "leverage" not in text and all("leverage" not in row for row in data.rows)


def test_outside_trade_is_counted_as_outside(screen, monkeypatch):
    lonely = _lonely(screen)
    monkeypatch.setattr(rows_module, "_sample", lambda rows, seed, limit: (
        [row for row in rows if row["transaction_id"] != lonely[0]], len(rows)))
    text, _, _ = _text(monkeypatch, _request())
    note = next(line for line in text.splitlines() if line.startswith("이 표에서 레버리지"))
    assert "2건(row_no " in note and note.count("추출 밖") == 1


def test_no_leverage_line_without_exact_trades(screen, monkeypatch):
    text, data, _ = _text(monkeypatch, _request())
    assert "레버리지" not in text and data.table_numbers == []


def test_leverage_matches_the_screen_formula(screen):
    _lonely(screen)
    notes = {}
    fit_module.regression_rows(None, _request(), notes)
    request = engine.RegressionRunRequest.model_validate(_request())
    y, X, _ = engine._build_design_matrix(screen["frame"], request.variables, unified=False, response_scale="linear")
    import statsmodels.api as sm
    hat = sm.OLS(y, sm.add_constant(X)).fit().get_influence().hat_matrix_diag
    assert np.allclose(notes["fitted"]["leverage"].reindex(y.index).to_numpy(), hat, atol=1e-9)

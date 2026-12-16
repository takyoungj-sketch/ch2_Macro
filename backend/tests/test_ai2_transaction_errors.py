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
    assert sorted(row["abs_error_rank"] for row in fitted) == list(range(1, len(fitted) + 1))
    by_rank = sorted(fitted, key=lambda row: row["abs_error_rank"])
    sizes = [abs(row["error_pct"]) for row in by_rank]
    assert sizes == sorted(sizes, reverse=True)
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
        "predicted(만원, 회귀 예측)", "error_pct(%, (실제-예측)/실제, 양수=과소평가)",
        "abs_error_rank(적합 표본 중 절대오차 큰 순)",
    ]
    cells = lines[ids[7004]].split("|")
    assert cells[at].startswith("제외:") and cells[at + 1:at + 4] == ["", "", ""]
    fitted = lines[ids[7001]].split("|")
    assert fitted[at] == "포함" and all(fitted[at + 1:at + 4]) and "." not in fitted[at + 3]
    assert all(len(line.split("|")) == len(header) for line in lines)


def test_rank_is_given_before_sampling(screen, monkeypatch):
    full = {row["row_no"]: row for row in _load(_request())[0]}
    monkeypatch.setattr(rows_module, "TRANSACTION_LIMIT", 20)
    sampled, total, _, _ = _load(_request())
    assert (len(sampled), total) == (20, 60)
    ranks = {(row["period"], row["price"]): row["abs_error_rank"] for row in full.values()}
    assert all(ranks[row["period"], row["price"]] == row["abs_error_rank"] for row in sampled)
    assert max(row["abs_error_rank"] for row in sampled) > 20


def test_rows_without_regression_have_no_prediction_columns():
    row = sanitize_row({"price": 100, "gross_area": 10}, 1)
    assert not {"predicted", "error_pct", "abs_error_rank"} & set(row)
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
    assert "error_pct(" not in text and data.transaction_mape is None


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
    assert "error_pct(" not in text and data.rows and data.transaction_mape is None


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
    monkeypatch.setattr(rows_module, "_sample", lambda rows, seed: ([r for r in rows if r["transaction_id"] != 9999], len(rows)))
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


def test_labels_do_not_change_claim_values():
    claims = claims_in("예측금액은 약 3억원, 평균 오차율 12.5%, 오차율: 7.5%")
    assert [(claim.value, claim.label) for claim in claims] == [(30000, "predicted"), (12.5, ""), (7.5, "error_pct")]


def test_screen_data_default_has_no_mape():
    assert ScreenData([], 0, {}, (), {}, None).transaction_mape is None

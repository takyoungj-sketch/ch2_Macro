"""PAY-S3C 신청 흐름: 체험 중 신청 거절 · 자동결제 동의 · 신청 화면 문구.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 DB 시험은 건너뛴다).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import settings
from app.platform import billing_router as billing
from app.platform import web_subscription as ws
from app.platform.billing_period import KST
from app.platform.db import get_platform_db
from app.platform.deps import CurrentUser, require_user
from app.platform.toss_client import TossApiError
from test_access_v2 import END, START
from test_fn006_billing import _not_found, _sub, _user
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_pay_s3b_renewal_gate import Toss, _decline_charge
from test_payment_ledger import _approved, _ledger

TERMS = ws.AUTOPAY_TERMS_VERSION
TICK = timedelta(microseconds=1)
PREPARE = "/api/billing/toss/billing/prepare"
ACTIVATE = "/api/billing/toss/billing/activate"
CUSTOMER = "customer-key-test-value"
HUB = Path(__file__).resolve().parents[2] / "deploy" / "hub" / "subscribe"


# ---------------------------------------------------------------- 공통

def _member(db):  # noqa: F811
    user_id = _user(db)
    db.commit()
    return user_id


def _pending(db, user_id, *, terms=TERMS, now=END):  # noqa: F811
    return ws.create_billing_pending(
        db, user_id=user_id, plan_id="ch2_monthly", product="bundle", terms_version=terms, now=now
    )


def _activate(db, user_id, external_id, now=END):  # noqa: F811
    return ws.activate_with_billing_key(
        db, user_id=user_id, pending_external_id=external_id, auth_key="auth-key-test",
        customer_key=CUSTOMER, amount=10000, order_name=ws.ORDER_NAME, user_email=None, now=now,
    )


def _subs(db):  # noqa: F811
    rows = db.execute(text("SELECT * FROM subscriptions ORDER BY id")).mappings().all()
    db.rollback()
    return [dict(row) for row in rows]


def _customer_key(db, user_id):  # noqa: F811
    value = db.execute(text("SELECT toss_customer_key FROM users WHERE id = :u"), {"u": user_id}).scalar()
    db.rollback()
    return value


@pytest.fixture
def web(db, monkeypatch):  # noqa: F811
    """라우터는 실제 시각을 쓴다. 기본은 체험이 끝난 회원(정책 시행일이 오래전)."""
    monkeypatch.setattr(settings, "ch2_billing_paused", False)
    monkeypatch.setattr(settings, "ch2_policy_start", START - timedelta(days=300))
    monkeypatch.setattr(billing, "toss_configured", lambda: True)
    user_id = _user(db, created=datetime.now(timezone.utc) - timedelta(days=200))
    db.commit()
    app = FastAPI()
    app.include_router(billing.router, prefix="/api")
    app.dependency_overrides[get_platform_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: CurrentUser(user_id, "member@example.invalid", "fn006", "member")
    client = TestClient(app)
    client.user_id = user_id
    return client


def _prepare(client, **body):
    values = {"plan_id": "ch2_monthly", "autopay_consent": True, "terms_version": TERMS}
    values.update(body)
    response = client.post(PREPARE, json=values)
    return response.status_code, response.json()


def _post_activate(client, external_id):
    response = client.post(ACTIVATE, json={
        "auth_key": "auth-key-test", "customer_key": CUSTOMER, "pending_id": external_id})
    return response.status_code, response.json()


def _start_trial(monkeypatch):
    monkeypatch.setattr(settings, "ch2_policy_start", datetime.now(timezone.utc) - timedelta(days=1))


# ---------------------------------------------------------------- 1. 체험

def test_in_trial_boundary(db):  # noqa: F811
    user_id = _member(db)
    assert ws.in_trial(db, user_id, END - TICK) is True
    assert ws.in_trial(db, user_id, END) is False
    # 정책 시행 전(체험 시작 전)도 신청을 받지 않는다.
    assert ws.in_trial(db, user_id, START - timedelta(days=10)) is True


def test_in_trial_needs_the_policy_start(db, monkeypatch):  # noqa: F811
    user_id = _member(db)
    monkeypatch.setattr(settings, "ch2_policy_start", None)
    with pytest.raises(ValueError, match="^policy_start_missing$"):
        ws.in_trial(db, user_id, END)


@pytest.mark.parametrize("starts_in", [timedelta(days=-1), timedelta(days=5)])
def test_prepare_in_trial_creates_nothing(db, web, monkeypatch, starts_in):  # noqa: F811
    monkeypatch.setattr(settings, "ch2_policy_start", datetime.now(timezone.utc) + starts_in)
    db.execute(text("UPDATE users SET toss_customer_key = NULL"))
    db.commit()
    assert _prepare(web) == (409, {"detail": "trial_active"})
    assert _subs(db) == []
    assert _customer_key(db, web.user_id) is None


def test_activate_in_trial_never_issues_a_key(db, monkeypatch):  # noqa: F811
    user_id = _member(db)
    toss = Toss(monkeypatch)
    _, external_id = _pending(db, user_id, now=END - TICK)
    before = _subs(db)
    with pytest.raises(ValueError, match="^trial_active$"):
        _activate(db, user_id, external_id, END - TICK)
    assert toss.calls == [] and _subs(db) == before
    # 체험 끝 시각과 같으면 통과한다.
    assert _activate(db, user_id, external_id, END)["outcome"] == "approved"
    assert toss.calls.count("issue") == 1


@pytest.mark.parametrize("trial", [True, False])
def test_closed_gate_wins_over_trial(db, web, monkeypatch, trial):  # noqa: F811
    if trial:
        _start_trial(monkeypatch)
    toss = Toss(monkeypatch)
    _, external_id = _pending(db, web.user_id, now=datetime.now(timezone.utc))
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    assert _prepare(web) == (503, {"detail": "billing_paused"})
    assert _post_activate(web, external_id) == (503, {"detail": "billing_paused"})
    assert toss.calls == []


# ---------------------------------------------------------------- 2. 동의

@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"autopay_consent": False}, (400, "autopay_consent_required")),
        ({"autopay_consent": False, "terms_version": ""}, (400, "autopay_consent_required")),
        ({"terms_version": ""}, (409, "terms_version_mismatch")),
        ({"terms_version": "2026-11-old"}, (409, "terms_version_mismatch")),
    ],
)
def test_prepare_without_valid_consent_creates_nothing(db, web, body, expected):  # noqa: F811
    db.execute(text("UPDATE users SET toss_customer_key = NULL"))
    db.commit()
    status, data = _prepare(web, **body)
    assert (status, data["detail"]) == expected
    assert _subs(db) == []
    assert _customer_key(db, web.user_id) is None


def test_old_client_without_consent_fields_is_rejected(db, web):  # noqa: F811
    response = web.post(PREPARE, json={"plan_id": "ch2_monthly"})
    assert (response.status_code, response.json()["detail"]) == (400, "autopay_consent_required")
    assert _subs(db) == []


def test_prepare_stores_consent_and_keeps_the_response_shape(db, web):  # noqa: F811
    before = datetime.now(timezone.utc)
    status, data = _prepare(web)
    assert status == 200
    assert set(data) == {"clientKey", "customerKey", "pendingId", "planId", "amount", "orderName"}
    (row,) = _subs(db)
    assert before <= row["autopay_consent_at"] <= datetime.now(timezone.utc)
    assert row["autopay_terms_version"] == TERMS and row["external_id"] == data["pendingId"]
    # 1시간 안에 다시 신청하면 같은 행에 동의 시각을 새로 쓴다.
    status, again = _prepare(web)
    (renewed,) = _subs(db)
    assert status == 200 and again["pendingId"] == data["pendingId"]
    assert renewed["autopay_consent_at"] > row["autopay_consent_at"]


def test_reuse_rewrites_old_consent_only_when_terms_are_given(db):  # noqa: F811
    user_id = _member(db)
    first_id, _ = _pending(db, user_id, terms="old-terms", now=END)
    second_id, _ = _pending(db, user_id, now=END + timedelta(minutes=10))
    (row,) = _subs(db)
    assert first_id == second_id
    assert (row["autopay_consent_at"], row["autopay_terms_version"]) == (END + timedelta(minutes=10), TERMS)
    # terms_version 없이 부르면 두 열을 건드리지 않는다.
    _pending(db, user_id, terms=None, now=END + timedelta(minutes=20))
    assert _subs(db) == [row]


def test_pending_without_terms_has_no_consent(db):  # noqa: F811
    _pending(db, _member(db), terms=None)
    (row,) = _subs(db)
    assert (row["autopay_consent_at"], row["autopay_terms_version"]) == (None, None)


@pytest.mark.parametrize("terms", [None, "2026-11-old"])
def test_activate_without_current_consent_never_issues(db, monkeypatch, terms):  # noqa: F811
    user_id = _member(db)
    toss = Toss(monkeypatch)
    _, external_id = _pending(db, user_id, terms=terms)
    before = _subs(db)
    with pytest.raises(ValueError, match="^autopay_consent_required$"):
        _activate(db, user_id, external_id)
    assert toss.calls == [] and _subs(db) == before


def test_consent_expires_after_one_hour(db, monkeypatch):  # noqa: F811
    user_id = _member(db)
    toss = Toss(monkeypatch)
    _, external_id = _pending(db, user_id, now=END)
    with pytest.raises(ValueError, match="^pending_expired$"):
        _activate(db, user_id, external_id, END + timedelta(hours=1, seconds=1))
    assert toss.calls == []
    # 정확히 1시간은 통과한다.
    assert _activate(db, user_id, external_id, END + timedelta(hours=1))["outcome"] == "approved"


def test_future_consent_passes(db, monkeypatch):  # noqa: F811
    user_id = _member(db)
    Toss(monkeypatch)
    _, external_id = _pending(db, user_id, now=END + timedelta(minutes=5))
    assert _activate(db, user_id, external_id, END)["outcome"] == "approved"


# ---------------------------------------------------------------- 3. 체험 뒤 신청

def test_approved_signup_copies_consent_to_the_ledger(db, monkeypatch):  # noqa: F811
    user_id = _member(db)
    toss = Toss(monkeypatch, lookup=_not_found, charge=_approved)
    paid_at = datetime(2027, 1, 15, 14, 30, tzinfo=KST)
    consent_at = paid_at - timedelta(minutes=3)
    sub_id, external_id = _pending(db, user_id, now=consent_at)
    # 실제로는 준비 행이 결제 직전에 생긴다. 시험의 결제 시각에 맞춘다.
    db.execute(text("UPDATE subscriptions SET created_at = :at"), {"at": paid_at})
    db.commit()
    assert _activate(db, user_id, external_id, paid_at) == {"id": sub_id, "outcome": "approved"}
    assert toss.calls == ["issue", "lookup", "charge"]
    (sub,) = _subs(db)
    (row,) = _ledger(db)
    next_month = datetime(2027, 2, 15, 14, 30, tzinfo=KST)
    assert sub["status"] == "active"
    assert sub["current_period_end"] == sub["next_billing_at"] == next_month
    assert (row["status"], row["period_start"], row["period_end"]) == ("approved", paid_at, next_month)
    assert (row["consent_at"], row["terms_version"]) == (consent_at, TERMS)
    assert (row["consent_at"], row["terms_version"]) == (sub["autopay_consent_at"], sub["autopay_terms_version"])


def test_declined_signup_is_past_due_and_drops_the_key(db, monkeypatch):  # noqa: F811
    user_id = _member(db)
    toss = Toss(monkeypatch, charge=_decline_charge)
    _, external_id = _pending(db, user_id)
    assert _activate(db, user_id, external_id)["outcome"] == "declined"
    (sub,) = _subs(db)
    assert sub["status"] == "past_due" and sub["toss_billing_key"] is None
    assert toss.calls == ["issue", "lookup", "charge", "delete"]


def test_unknown_signup_keeps_the_key_and_blocks_another(db, web, monkeypatch):  # noqa: F811
    def unavailable(order_id):
        raise TossApiError(500, '{"code":"FAILED_INTERNAL_SYSTEM_PROCESSING"}')

    toss = Toss(monkeypatch, lookup=unavailable)
    _, prepared = _prepare(web)
    status, data = _post_activate(web, prepared["pendingId"])
    assert (status, data["outcome"]) == (200, "unknown")
    (sub,) = _subs(db)
    assert sub["status"] == "pending" and sub["toss_billing_key"] == "issued-key-s3b"
    assert toss.deleted == [] and "charge" not in toss.calls
    assert _prepare(web) == (409, {"detail": "already_subscribed"})


def test_activation_source_has_no_scheduled_path():
    source = Path(ws.__file__).read_text(encoding="utf-8")
    assert '"scheduled"' not in source


# ---------------------------------------------------------------- 4. 라우터

def test_activate_maps_new_rejections(db, web, monkeypatch):  # noqa: F811
    toss = Toss(monkeypatch)
    now = datetime.now(timezone.utc)
    _, external_id = _pending(db, web.user_id, terms=None)
    assert _post_activate(web, external_id) == (400, {"detail": "autopay_consent_required"})
    db.execute(text("UPDATE subscriptions SET autopay_consent_at = :at, autopay_terms_version = :v"),
               {"at": now - timedelta(hours=1, seconds=1), "v": TERMS})
    db.commit()
    assert _post_activate(web, external_id) == (409, {"detail": "pending_expired"})
    # 체험 판정이 동의 판정보다 먼저다.
    _start_trial(monkeypatch)
    assert _post_activate(web, external_id) == (409, {"detail": "trial_active"})
    assert toss.calls == []


def test_prepare_decision_order(db, web, monkeypatch):  # noqa: F811
    """결제 문 → 상품 → 정책 시행일 → 토스 설정 → 체험 → 동의 → 기존 구독."""
    _sub(db, web.user_id, ext="s3c-open")  # 기존 구독이 막는 상태
    db.commit()
    bad = {"plan_id": "nope", "autopay_consent": False, "terms_version": "old"}
    good_start = settings.ch2_policy_start
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    monkeypatch.setattr(settings, "ch2_policy_start", None)
    monkeypatch.setattr(billing, "toss_configured", lambda: False)
    assert _prepare(web, **bad)[1]["detail"] == "billing_paused"
    monkeypatch.setattr(settings, "ch2_billing_paused", False)
    assert _prepare(web, **bad)[1]["detail"] == "unknown_plan"
    bad["plan_id"] = "ch2_monthly"
    assert _prepare(web, **bad)[1]["detail"] == "policy_start_missing"
    _start_trial(monkeypatch)
    assert _prepare(web, **bad)[0] == 503  # 토스 설정 없음
    monkeypatch.setattr(billing, "toss_configured", lambda: True)
    assert _prepare(web, **bad) == (409, {"detail": "trial_active"})
    monkeypatch.setattr(settings, "ch2_policy_start", good_start)
    assert _prepare(web, **bad) == (400, {"detail": "autopay_consent_required"})
    bad["autopay_consent"] = True
    assert _prepare(web, **bad) == (409, {"detail": "terms_version_mismatch"})
    bad["terms_version"] = TERMS
    assert _prepare(web, **bad) == (409, {"detail": "already_subscribed"})


# ---------------------------------------------------------------- 5. 화면 파일(문자열)

INDEX = (HUB / "index.html").read_text(encoding="utf-8")
SUCCESS = (HUB / "billing-success.html").read_text(encoding="utf-8")


def test_page_terms_version_matches_the_server():
    assert re.findall(r'const AUTOPAY_TERMS_VERSION = "([^"]+)";', INDEX) == [ws.AUTOPAY_TERMS_VERSION]
    assert ws.AUTOPAY_TERMS_VERSION.isascii()


@pytest.mark.parametrize("page", [INDEX, SUCCESS], ids=["index", "billing-success"])
@pytest.mark.parametrize("old", [
    "체험이 끝나는 날", "토스 가맹계약팀", 'scheduled") msg', "체험 예약됨", "카드만 등록되었습니다",
    "첫 결제 전에 해지", "res.text()", "err.message",
    "pauseFieldPresent",
])
def test_old_wording_is_gone(page, old):
    assert old not in page


def test_page_sends_consent_to_prepare():
    (body,) = re.findall(r"toss/billing/prepare`.*?JSON\.stringify\(\{(.*?)\}\)", INDEX, re.S)
    assert "plan_id: plan.id" in body
    assert "autopay_consent: true" in body
    assert "terms_version: AUTOPAY_TERMS_VERSION" in body


@pytest.mark.parametrize("phrase", [
    "신청하면 카드를 등록하고 바로 첫 결제됩니다.",
    "일에 자동 결제됩니다. (그 날짜가 없는 달은 말일)",
    "언제든 이 페이지에서 해지할 수 있습니다. 해지하면 다음 결제부터 멈추고, 이미 결제한 기간은 끝까지 이용합니다.",
    "이미 결제한 이용기간은 환불되지 않습니다. 다만 관계 법령이 정한 경우에는 그에 따릅니다.",
    "위 내용을 확인했고, 매월 10,000원이 등록한 카드로 자동 결제되는 것에 동의합니다.",
    "체험이 끝난 뒤 신청할 수 있습니다. 체험이 끝나도 자동으로 결제되지 않습니다.",
])
def test_signup_wording(phrase):
    assert phrase in INDEX


@pytest.mark.parametrize("code", [
    "billing_paused", "trial_active", "autopay_consent_required", "terms_version_mismatch",
    "already_subscribed", "payment_in_progress", "review_pending", "billing_key_missing",
])
def test_index_handles_rejection_codes(code):
    assert re.search(rf"^\s+{code}: \"", INDEX, re.M)


@pytest.mark.parametrize("code", [
    "approved", "declined", "expired", "blocked",
    "billing_paused", "trial_active", "pending_expired", "autopay_consent_required",
    "pending_not_found", "not_pending", "already_subscribed", "payment_in_progress",
])
def test_result_page_handles_codes(code):
    assert re.search(rf"^\s+{code}: ", SUCCESS, re.M)


def test_signup_closes_only_when_status_is_unknown_or_paused():
    (body,) = re.findall(r"function newSubscriptionClosed\(\) \{\n(.*?)\n      \}", INDEX, re.S)
    assert [line.strip() for line in body.splitlines()] == [
        "if (!statusLoaded) return true;", "return subInfo.billing_paused === true;",
    ]
    assert 'hasOwnProperty.call(data, "billing_paused")' not in INDEX


def test_signup_card_is_hidden_for_every_open_or_canceled_state():
    (line,) = re.findall(r"const hidePlans = .*", INDEX)
    assert set(re.findall(r'"(\w+)"', line)) == {"scheduled", "active", "scheduled_canceled", "active_canceled"}


def _rejection_wording(code):
    """거절 표의 문구. 상수 이름이면 그 상수의 문구까지 따라간다."""
    (value,) = re.findall(rf"^\s+{code}: (.+),$", SUCCESS, re.M)
    return value if value.startswith('"') else re.search(rf'const {value} = (".*?");', SUCCESS).group(1)


def test_result_page_does_not_push_reapply_when_the_result_is_unknown():
    assert "pick(REJECTIONS, error && error.detail, res.status >= 500 ? UNKNOWN : REJECTED)" in SUCCESS
    (blocked,) = re.findall(r"^\s+blocked: (.+),$", SUCCESS, re.M)
    assert "진행하지 못했습니다" not in blocked and "다시 신청하지 말고" in blocked


def test_only_pending_expired_says_time_is_over():
    assert "신청 시간이 지났습니다" in _rejection_wording("pending_expired")
    for code in ("pending_not_found", "not_pending", "autopay_consent_required"):
        wording = _rejection_wording(code)
        assert "신청 시간이 지났습니다" not in wording and "상태를 먼저 확인해 주세요" in wording


def test_bad_server_values_do_not_reach_the_signup_page():
    assert not re.search(r"innerHTML\s*=[^;]*plan\.", INDEX)
    assert "if (plan && Number.isFinite(plan.price))" in INDEX
    assert re.search(r'Number\.isNaN\(day\)\s+\? "그 뒤 매월 같은 날에 자동 결제됩니다\. \(그 날짜가 없는 달은 말일\)"', INDEX)

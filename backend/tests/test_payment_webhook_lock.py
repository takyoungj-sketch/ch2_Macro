"""PAY-P5A 웹훅 교체 · 확인 필요 잠금 · 종결 주문 보호 · 갱신 격리.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 DB를 쓴다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import settings
from app.platform import billing_router as billing
from app.platform import payment_ledger as pl
from app.platform import toss_webhook
from app.platform import web_subscription as ws
from app.platform.db import get_platform_db
from app.platform.deps import CurrentUser, require_user
from app.platform.toss_client import TossApiError
from test_fn006_billing import NOW, _done, _not_found, _patch, _renewal_module, _row, _sub, _user  # noqa: F401
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_payment_ledger import END, FIRST_END, START, _approved, _due_sub, _entitlements, _ledger

SECRET = "synthetic-webhook-secret"


# ---------------------------------------------------------------- helpers

def _no_charge(*args, **kwargs):
    pytest.fail("unexpected approval request")


def _lost_charge(*args, **kwargs):
    raise httpx.ReadTimeout("synthetic transport failure")


def _approved_lookup(order_id):
    return _approved(None, order_id=order_id)


def _canceled_lookup(order_id):
    return {"status": "CANCELED", "totalAmount": 10000, "orderId": order_id}


def _order(sub_id):
    return ws.order_id_for(sub_id, END, START)


def _member(user_id):
    return CurrentUser(user_id, "member@example.invalid", "fn006", "member")


def _signed(body: bytes, *, secret: str = SECRET, sent_at: datetime | None = None) -> dict:
    stamp = (sent_at or datetime.now(timezone.utc)).isoformat()
    digest = hmac.new(secret.encode(), body + b":" + stamp.encode(), hashlib.sha256).digest()
    return {
        "tosspayments-webhook-signature": "v1:" + base64.b64encode(digest).decode(),
        "tosspayments-webhook-transmission-time": stamp,
        "content-type": "application/json",
    }


@pytest.fixture
def hook(db, monkeypatch):
    monkeypatch.setattr(settings, "toss_webhook_secret", SECRET)
    app = FastAPI()
    app.include_router(billing.router, prefix="/api")
    app.dependency_overrides[get_platform_db] = lambda: db
    client = TestClient(app)

    def send(payload: dict, *, headers: dict | None = None, secret: str = SECRET, sent_at=None):
        body = json.dumps(payload).encode()
        return client.post(
            "/api/billing/toss/webhook",
            content=body,
            headers=headers if headers is not None else _signed(body, secret=secret, sent_at=sent_at),
        )

    return send


def _payment_event(order_id):
    return {"eventType": "PAYMENT_STATUS_CHANGED", "createdAt": "2026-12-09T00:00:00.000000",
            "data": {"orderId": order_id, "status": "DONE", "totalAmount": 10000}}


def _billing_deleted_event(key):
    return {"eventType": "BILLING_DELETED", "createdAt": "2026-12-09T00:00:00.000000",
            "data": {"billingKey": key, "reason": None}}


def _seed_ledger(db, user_id, sub_id, order_id, *, status="attempted", review=False):
    pl.record_attempt(
        db, order_id=order_id, user_id=user_id, subscription_id=sub_id, plan_id="ch2_monthly",
        amount_krw=10000, kind="renewal", at=NOW, reason="seed", basis="lookup",
    )
    db.execute(
        text("UPDATE payment_ledger SET status = :s, review_needed = :r WHERE order_id = :oid"),
        {"s": status, "r": review, "oid": order_id},
    )
    db.commit()


def _snapshot(db):
    subs = db.execute(text(
        "SELECT id, status, cancel_at_period_end, toss_billing_key, current_period_end, next_billing_at "
        "FROM subscriptions ORDER BY id"
    )).mappings().all()
    ents = db.execute(text("SELECT user_id, product, active, expires_at FROM entitlements ORDER BY id")).mappings().all()
    db.rollback()
    return [dict(r) for r in subs], [dict(r) for r in ents], _ledger(db)


def _approved_member(db, monkeypatch):
    """승인된 첫 주문이 있는 활성 구독."""
    user_id, sub_id = _due_sub(db)
    _patch(monkeypatch, _not_found, _approved)
    assert ws._process_due(db, sub_id, NOW) == "approved"
    return user_id, sub_id, _order(sub_id)


# ---------------------------------------------------------------- 1. 웹훅

def test_missing_secret_is_503_for_a_valid_json_body(hook, monkeypatch):
    monkeypatch.setattr(settings, "toss_webhook_secret", "")
    response = hook(_payment_event("ch2-any"), headers={"content-type": "application/json"})
    assert response.status_code == 503 and response.json()["detail"] == "toss_webhook_not_configured"


@pytest.mark.parametrize("event", ["payment", "billing"])
@pytest.mark.parametrize("case", ["wrong_key", "no_header", "old", "future", "header_string"])
def test_bad_signature_is_401_and_changes_nothing(db, hook, monkeypatch, event, case):
    user_id, sub_id, order_id = _approved_member(db, monkeypatch)
    _patch(monkeypatch, _canceled_lookup, _no_charge)
    before = _snapshot(db)
    payload = _payment_event(order_id) if event == "payment" else _billing_deleted_event("billing-key-test")
    body = json.dumps(payload).encode()
    if case == "wrong_key":
        response = hook(payload, secret="other-secret")
    elif case == "no_header":
        response = hook(payload, headers={"content-type": "application/json"})
    elif case == "old":
        response = hook(payload, sent_at=datetime.now(timezone.utc) - timedelta(minutes=6))
    elif case == "future":
        response = hook(payload, sent_at=datetime.now(timezone.utc) + timedelta(minutes=6))
    else:  # 옛 방식: 헤더에 설정값 문자열을 그대로 넣는다
        response = hook(payload, headers={"X-Toss-Webhook-Secret": SECRET,
                                          "tosspayments-webhook-signature": SECRET,
                                          "content-type": "application/json"})
    assert response.status_code == 401
    assert _snapshot(db) == before
    assert body  # 본문은 유효한 JSON이다


def test_signature_accepts_one_of_several_values():
    body = b'{"eventType":"BILLING_DELETED"}'
    now = datetime.now(timezone.utc)
    headers = _signed(body, sent_at=now)
    header = "v1:" + base64.b64encode(b"x" * 32).decode() + "," + headers["tosspayments-webhook-signature"]
    stamp = headers["tosspayments-webhook-transmission-time"]
    assert toss_webhook.signature_ok(body, header, stamp, SECRET, now=now)
    assert not toss_webhook.signature_ok(body + b" ", header, stamp, SECRET, now=now)


def test_unknown_event_is_200_and_changes_nothing(db, hook, monkeypatch):
    _approved_member(db, monkeypatch)
    _patch(monkeypatch, lambda oid: pytest.fail("lookup"), _no_charge)
    before = _snapshot(db)
    response = hook({"eventType": "DEPOSIT_CALLBACK", "data": {"orderId": "x"}})
    assert response.status_code == 200 and response.json()["result"] == "ignored_event"
    assert _snapshot(db) == before


def test_order_outside_the_ledger_is_200_without_lookup(db, hook, monkeypatch):
    _approved_member(db, monkeypatch)
    _patch(monkeypatch, lambda oid: pytest.fail("lookup"), _no_charge)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lambda oid: pytest.fail("lookup"))
    before = _snapshot(db)
    response = hook(_payment_event("ch2-not-ours-123456"))
    assert response.status_code == 200 and response.json()["result"] == "unknown_order"
    assert _snapshot(db) == before


@pytest.mark.parametrize("failure", ["transport", "server", "other_order"])
def test_lookup_failure_is_503_and_changes_nothing(db, hook, monkeypatch, failure):
    _, _, order_id = _approved_member(db, monkeypatch)

    def lookup(oid):
        if failure == "transport":
            raise httpx.ConnectTimeout("timeout")
        if failure == "server":
            raise TossApiError(500, '{"code":"FAILED_INTERNAL_SYSTEM_PROCESSING"}')
        return {"status": "CANCELED", "orderId": "ch2-someone-else"}

    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lookup)
    before = _snapshot(db)
    assert hook(_payment_event(order_id)).status_code == 503
    assert _snapshot(db) == before


@pytest.mark.parametrize("cancel_status", ["CANCELED", "PARTIAL_CANCELED"])
def test_cancel_lookup_flags_review_and_reserves_cancel_once(db, hook, monkeypatch, cancel_status):
    user_id, sub_id, order_id = _approved_member(db, monkeypatch)
    monkeypatch.setattr(
        toss_webhook, "get_payment_by_order",
        lambda oid: {"status": cancel_status, "totalAmount": 10000, "orderId": oid},
    )
    subs_before, ents_before, (ledger_before,) = _snapshot(db)
    for _ in range(3):
        response = hook(_payment_event(order_id))
        assert response.status_code == 200
    subs, ents, (row,) = _snapshot(db)
    assert ents == ents_before
    assert subs[0]["status"] == subs_before[0]["status"] == "active"
    assert subs[0]["cancel_at_period_end"] is subs_before[0]["cancel_at_period_end"] is False
    assert subs[0]["current_period_end"] == subs_before[0]["current_period_end"]
    assert (row["status"], row["review_needed"]) == ("approved", True)
    assert row["period_end"] == ledger_before["period_end"]
    added = row["history"][len(ledger_before["history"]):]
    assert added == [{**added[0], "from": "approved", "to": "approved", "reason": "cancel_signal",
                      "basis": "webhook_lookup", "actor": "webhook"}]


def test_normal_approval_notification_changes_nothing(db, hook, monkeypatch):
    _, _, order_id = _approved_member(db, monkeypatch)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _approved_lookup)
    before = _snapshot(db)
    response = hook(_payment_event(order_id))
    assert response.status_code == 200 and response.json()["result"] == "no_change"
    assert _snapshot(db) == before


@pytest.mark.parametrize("sub_status", ["pending", "expired"])
@pytest.mark.parametrize("lookup_kind", ["done", "canceled", "not_found"])
def test_no_notification_makes_a_subscription_active(db, hook, monkeypatch, sub_status, lookup_kind):
    user_id, sub_id = _due_sub(db, status=sub_status)
    order_id = _order(sub_id)
    _seed_ledger(db, user_id, sub_id, order_id, status="unknown")
    lookups = {"done": _approved_lookup, "canceled": _canceled_lookup, "not_found": _not_found}
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lookups[lookup_kind])
    for payload in (_payment_event(order_id), _billing_deleted_event("billing-key-test"),
                    {"eventType": "PAYMENT_STATUS_CHANGED", "orderId": order_id, "data": None},
                    {"orderId": order_id}):
        response = hook(payload)
        assert response.status_code == 200
        assert _row(db, sub_id)["status"] == sub_status
        db.rollback()
    assert _entitlements(db) == 0
    assert [row["status"] for row in _ledger(db)] == ["unknown"]


def test_billing_key_deleted_clears_key_and_reserves_cancel(db, hook, monkeypatch):
    user_id, sub_id, _ = _approved_member(db, monkeypatch)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lambda oid: pytest.fail("lookup"))
    _, ents_before, ledger_before = _snapshot(db)
    for _ in range(2):
        assert hook(_billing_deleted_event("billing-key-test")).status_code == 200
    subs, ents, ledger = _snapshot(db)
    assert (subs[0]["status"], subs[0]["toss_billing_key"], subs[0]["cancel_at_period_end"]) == ("active", None, True)
    assert ents == ents_before and ledger == ledger_before


def test_unknown_billing_key_is_200(db, hook, monkeypatch):
    _approved_member(db, monkeypatch)
    before = _snapshot(db)
    response = hook(_billing_deleted_event("no-such-key"))
    assert response.status_code == 200 and response.json()["result"] == "unknown_key"
    assert _snapshot(db) == before


def test_pause_does_not_stop_cancel_and_delete_signals(db, hook, monkeypatch):
    _, sub_id, order_id = _approved_member(db, monkeypatch)
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    assert hook(_payment_event(order_id)).status_code == 200
    assert hook(_billing_deleted_event("billing-key-test")).status_code == 200
    _, _, (row,) = _snapshot(db)
    assert row["review_needed"] is True
    sub = db.execute(text("SELECT toss_billing_key, cancel_at_period_end FROM subscriptions WHERE id = :s"),
                     {"s": sub_id}).one()
    assert tuple(sub) == (None, True)


@pytest.mark.parametrize("event", ["payment", "billing"])
def test_held_subscription_lock_is_503_and_changes_nothing(db, platform, hook, monkeypatch, event):
    _, sub_id, order_id = _approved_member(db, monkeypatch)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    before = _snapshot(db)
    held = ws._acquire_billing_lock(platform["engine"], sub_id)
    try:
        payload = _payment_event(order_id) if event == "payment" else _billing_deleted_event("billing-key-test")
        response = hook(payload)
    finally:
        ws._release_billing_lock(held, sub_id)
    assert response.status_code == 503
    assert _snapshot(db) == before


# ---------------------------------------------------------------- 재검수 재현 2갈래 (새 기대값)

def _delete_key_fails(billing_key):
    raise TossApiError(500, '{"code":"SYNTHETIC_DELETE_FAILURE"}')


def _void_after_renewal(db, monkeypatch):
    user_id, sub_id, previous = _approved_member(db, monkeypatch)
    next_run = FIRST_END + timedelta(seconds=1)
    _patch(monkeypatch, _not_found, _lost_charge)
    assert ws._process_due(db, sub_id, next_run) == "unknown"
    assert ws.set_cancel_at_period_end(db, user_id, True)
    _patch(monkeypatch, _not_found, _no_charge)
    # PAY-S3B 준비: 가짜 토스의 빌링키 삭제가 실패해 키가 DB에 남는다(되살리기 시험이 그 키를 쓴다).
    monkeypatch.setattr(ws, "delete_billing_key", _delete_key_fails)
    assert ws._process_due(db, sub_id, next_run) == "expired"
    void = _ledger(db)[1]
    assert void["status"] == "void"
    return user_id, sub_id, previous, void, next_run


def test_webhook_cannot_revive_the_subscription_of_a_void_order(db, hook, monkeypatch):
    user_id, sub_id, previous, void, _ = _void_after_renewal(db, monkeypatch)
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    before = _snapshot(db)
    for lookup in (_approved_lookup, _canceled_lookup, _not_found):
        monkeypatch.setattr(toss_webhook, "get_payment_by_order", lookup)
        for order_id in (previous, void["order_id"]):
            assert hook(_payment_event(order_id)).status_code == 200
            assert hook({"orderId": order_id}).status_code == 200
    assert _row(db, sub_id)["status"] == "expired"
    subs, ents, ledger = _snapshot(db)
    assert ents == before[1]
    assert [row["status"] for row in ledger] == ["approved", "void"]


@pytest.mark.parametrize("after_revive", ["late_approval", "confirmed_absence"])
def test_revived_subscription_never_charges_or_grants_with_a_void_order(db, monkeypatch, after_revive):
    user_id, sub_id, _, void, next_run = _void_after_renewal(db, monkeypatch)
    # 웹훅이 아닌 다른 길(운영자 수정 등)로 되살아났다고 둔다.
    db.execute(text("UPDATE subscriptions SET status = 'active', cancel_at_period_end = FALSE WHERE id = :s"),
               {"s": sub_id})
    db.commit()
    _, ents_before, _ = _snapshot(db)
    period_before = _row(db, sub_id)["current_period_end"]
    db.rollback()
    calls = []

    def charge(key, **params):
        calls.append(params["order_id"])
        return _approved(key, **params)

    lookup = _approved_lookup if after_revive == "late_approval" else _not_found
    _patch(monkeypatch, lookup, charge)
    for _ in range(2):
        assert ws._process_due(db, sub_id, next_run) == "blocked"
        assert ws.renew_due_subscriptions(db, now=next_run) == 0
    assert calls == []
    after = _ledger(db)[1]
    assert (after["status"], after["approved_at"], after["period_end"]) == ("void", None, None)
    assert after["review_needed"] is (after_revive == "late_approval")
    assert [i["reason"] for i in after["history"]].count("approved_after_void") == (after_revive == "late_approval")
    _, ents, _ = _snapshot(db)
    assert ents == ents_before and _row(db, sub_id)["current_period_end"] == period_before


# ---------------------------------------------------------------- 2. 확인 필요 잠금

@pytest.fixture
def toss_ready(monkeypatch):
    # 라우터는 실제 시각을 쓴다. 정책 시행일을 앞당겨 시험 회원을 체험이 끝난 상태로 둔다.
    monkeypatch.setattr(settings, "ch2_policy_start", START - timedelta(days=60))
    monkeypatch.setattr(settings, "ch2_billing_paused", False)
    monkeypatch.setattr(billing, "toss_configured", lambda: True)
    monkeypatch.setattr(ws, "issue_billing_key", lambda *a, **k: pytest.fail("billing key issued"))


def _consented():
    return billing.TossBillingPrepareRequest(
        plan_id="ch2_monthly", autopay_consent=True, terms_version=ws.AUTOPAY_TERMS_VERSION
    )


def _locked_member(db, *, status="unknown", review=False):
    user_id = _user(db)
    other = _sub(db, user_id, status="expired", ext="older", key=None)
    db.commit()
    _seed_ledger(db, user_id, other, "ch2-locked-order-000001", status=status, review=review)
    return user_id


@pytest.mark.parametrize(("status", "review"), [("attempted", False), ("unknown", False), ("approved", True),
                                                ("void", True), ("declined", True)])
def test_locked_member_cannot_prepare_or_activate(db, toss_ready, status, review):
    user_id = _locked_member(db, status=status, review=review)
    db.execute(text("UPDATE users SET toss_customer_key = NULL WHERE id = :u"), {"u": user_id})
    db.commit()
    with pytest.raises(HTTPException) as prepared:
        billing.toss_billing_prepare(_consented(), _member(user_id), db)
    assert (prepared.value.status_code, prepared.value.detail) == (409, "payment_in_progress")
    assert db.execute(text("SELECT toss_customer_key FROM users WHERE id = :u"), {"u": user_id}).scalar() is None
    assert db.execute(text("SELECT count(*) FROM subscriptions WHERE status = 'pending'")).scalar() == 0
    db.rollback()

    db.execute(text("UPDATE users SET toss_customer_key = 'customer-key-test-value' WHERE id = :u"), {"u": user_id})
    pending = _sub(db, user_id, ext="prep-locked", key=None, due=None)
    db.execute(text("UPDATE subscriptions SET autopay_consent_at = now(), autopay_terms_version = :v WHERE id = :s"),
               {"v": ws.AUTOPAY_TERMS_VERSION, "s": pending})
    db.commit()
    with pytest.raises(HTTPException) as activated:
        billing.toss_billing_activate(
            billing.TossBillingActivateRequest(auth_key="auth-key-test", customer_key="customer-key-test-value",
                                               pending_id="prep-locked"),
            _member(user_id), db,
        )
    assert (activated.value.status_code, activated.value.detail) == (409, "payment_in_progress")
    assert _row(db, pending)["status"] == "pending"


@pytest.mark.parametrize(("status", "review"), [("void", False), ("declined", False), ("approved", False)])
def test_closed_rows_do_not_lock(db, toss_ready, status, review):
    user_id = _locked_member(db, status=status, review=review)
    assert pl.has_open_review(db, user_id) is False
    db.rollback()
    result = billing.toss_billing_prepare(_consented(), _member(user_id), db)
    assert result["pendingId"].startswith("ch2-bill-prep-")


def test_lock_appearing_after_key_issue_discards_the_key(db, monkeypatch):
    user_id = _user(db)
    db.commit()
    _, external_id = ws.create_billing_pending(
        db, user_id=user_id, plan_id="ch2_monthly", product="bundle",
        terms_version=ws.AUTOPAY_TERMS_VERSION, now=END,
    )
    deleted = []

    def issue(*_a, **_k):
        other = _sub(db, user_id, status="expired", ext="appeared", key=None)
        db.commit()
        _seed_ledger(db, user_id, other, "ch2-appeared-000002", status="unknown")
        return {"billingKey": "issued-then-locked"}

    monkeypatch.setattr(ws, "issue_billing_key", issue)
    monkeypatch.setattr(ws, "delete_billing_key", deleted.append)
    with pytest.raises(ValueError, match="payment_in_progress"):
        ws.activate_with_billing_key(
            db, user_id=user_id, pending_external_id=external_id, auth_key="auth-key-test",
            customer_key="customer-key-test-value", amount=10000, order_name="CH2 월 구독",
            user_email=None, now=END,
        )
    assert deleted == ["issued-then-locked"]
    assert db.execute(text("SELECT toss_billing_key FROM subscriptions WHERE external_id = :e"),
                      {"e": external_id}).scalar() is None


def test_renewal_of_a_locked_member_makes_no_charge_and_no_row(db, monkeypatch):
    user_id, sub_id = _due_sub(db)
    other = _sub(db, user_id, status="expired", ext="older", key=None)
    db.commit()
    _seed_ledger(db, user_id, other, "ch2-locked-order-000003", status="approved", review=True)
    _patch(monkeypatch, _not_found, _no_charge)
    before = _snapshot(db)
    assert ws._process_due(db, sub_id, NOW) == "blocked"
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert _snapshot(db) == before


def test_same_order_approval_is_applied_while_locked(db, monkeypatch):
    user_id, sub_id = _due_sub(db)
    other = _sub(db, user_id, status="expired", ext="older", key=None)
    db.commit()
    _seed_ledger(db, user_id, other, "ch2-locked-order-000004", status="unknown")
    _patch(monkeypatch, _approved_lookup, _no_charge)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    assert _row(db, sub_id)["status"] == "active" and _entitlements(db) == 2


@pytest.mark.parametrize("status", ["attempted", "unknown"])
def test_own_open_row_does_not_block_its_own_retry(db, monkeypatch, status):
    user_id, sub_id = _due_sub(db)
    _seed_ledger(db, user_id, sub_id, _order(sub_id), status=status)
    charged = []
    _patch(monkeypatch, _not_found, lambda key, **k: charged.append(k["order_id"]) or _approved(key, **k))
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    assert charged == [_order(sub_id)]


def test_own_review_flag_blocks_its_own_new_charge(db, monkeypatch):
    user_id, sub_id = _due_sub(db)
    _seed_ledger(db, user_id, sub_id, _order(sub_id), status="attempted", review=True)
    assert pl.has_open_review(db, user_id, current_order_id=_order(sub_id)) is True
    db.rollback()
    _patch(monkeypatch, _not_found, _no_charge)
    assert ws._process_due(db, sub_id, NOW) == "blocked"


def test_changed_schedule_does_not_charge_a_second_order(db, platform, monkeypatch):
    _, sub_id = _due_sub(db)
    first = _order(sub_id)
    charges = []

    def charge(key, **kw):
        charges.append(kw["order_id"])
        with platform["engine"].begin() as conn:
            conn.execute(text("UPDATE subscriptions SET next_billing_at = next_billing_at + interval '1 day' "
                              "WHERE id = :sid"), {"sid": sub_id})
        return _approved(key, **kw)

    _patch(monkeypatch, _not_found, charge)
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    (old,) = _ledger(db)
    assert old["status"] == "approved" and old["review_needed"] is True
    assert ws._process_due(db, sub_id, NOW + timedelta(days=2)) == "blocked"
    assert charges == [first]
    assert len(_ledger(db)) == 1


def test_cancel_request_always_works_but_undo_is_refused_when_locked(db, monkeypatch):
    user_id, sub_id, order_id = _approved_member(db, monkeypatch)
    db.execute(text("UPDATE payment_ledger SET review_needed = TRUE WHERE order_id = :o"), {"o": order_id})
    db.commit()
    member = _member(user_id)
    assert billing.subscription_cancel(billing.SubscriptionCancelRequest(cancel_at_period_end=True), member, db)["ok"]
    with pytest.raises(HTTPException) as undo:
        billing.subscription_cancel(billing.SubscriptionCancelRequest(cancel_at_period_end=False), member, db)
    assert (undo.value.status_code, undo.value.detail) == (409, "review_pending")
    assert _row(db, sub_id)["cancel_at_period_end"] is True


def test_cancel_undo_without_billing_key_is_refused(db, monkeypatch):
    user_id, sub_id, _ = _approved_member(db, monkeypatch)
    db.execute(text("UPDATE subscriptions SET toss_billing_key = NULL, cancel_at_period_end = TRUE WHERE id = :s"),
               {"s": sub_id})
    db.commit()
    with pytest.raises(HTTPException) as undo:
        billing.subscription_cancel(billing.SubscriptionCancelRequest(cancel_at_period_end=False), _member(user_id), db)
    assert (undo.value.status_code, undo.value.detail) == (409, "billing_key_missing")
    assert _row(db, sub_id)["cancel_at_period_end"] is True


def test_cancel_undo_works_without_lock(db, monkeypatch):
    user_id, sub_id, _ = _approved_member(db, monkeypatch)
    assert ws.set_cancel_at_period_end(db, user_id, True)
    assert ws.set_cancel_at_period_end(db, user_id, False)
    assert _row(db, sub_id)["cancel_at_period_end"] is False


# ---------------------------------------------------------------- 4. 갱신 격리

def _second_member(db):
    user_id = db.execute(text(
        "INSERT INTO users(email, provider_sub, nickname, created_at, toss_customer_key) "
        "VALUES ('second@example.invalid','second','second',:created,'second-fake-key') RETURNING id"
    ), {"created": START - timedelta(days=100)}).scalar_one()
    sub_id = _sub(db, user_id, ext="second-prep", key="second-billing-key")
    db.commit()
    return user_id, sub_id


def test_one_failing_subscription_does_not_stop_the_next(db, monkeypatch, caplog):
    _, first = _due_sub(db)
    _, second = _second_member(db)

    def lookup(order_id):
        if order_id == _order(first):
            raise RuntimeError("synthetic failure with secret-response-text")
        return _not_found(order_id)

    _patch(monkeypatch, lookup, _approved)
    with caplog.at_level("ERROR"):
        with pytest.raises(RuntimeError) as raised:
            ws.renew_due_subscriptions(db, now=NOW)
    assert (raised.value.renewal_granted, raised.value.renewal_errors) == (1, 1)
    assert _row(db, second)["status"] == "active"
    assert _row(db, first)["status"] == "pending"
    assert f"sub_id={first} type=RuntimeError" in caplog.text
    assert "secret-response-text" not in caplog.text


def test_runner_reports_errors_and_exits_1(monkeypatch, capsys):
    renewal = _renewal_module()

    class Session:
        def close(self):
            pass

    def renew(db):
        exc = RuntimeError("synthetic")
        exc.renewal_granted, exc.renewal_errors = 3, 2
        raise exc

    monkeypatch.setattr(settings, "ch2_billing_paused", False)
    monkeypatch.setattr(renewal, "get_platform_session_factory", lambda: lambda: Session())
    monkeypatch.setattr(renewal, "renew_due_subscriptions", renew)
    assert renewal.main() == 1
    out = capsys.readouterr().out
    assert "OK: renewed 3" in out and "ERRORS: 2" in out


def test_approval_keep_commit_failure_isolated_and_recovered_by_lookup(db, platform, monkeypatch):
    _, first = _due_sub(db)
    _, second = _second_member(db)
    with platform["engine"].begin() as conn:
        conn.execute(text("""
            CREATE OR REPLACE FUNCTION p5a_reject_approval_commit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'injected deferred write failure' USING ERRCODE = '40001';
            END;
            $$;
            DROP TRIGGER IF EXISTS p5a_reject_approval_commit ON payment_ledger;
            CREATE CONSTRAINT TRIGGER p5a_reject_approval_commit
              AFTER UPDATE ON payment_ledger DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
              WHEN (NEW.status = 'approved' AND NEW.review_needed)
              EXECUTE FUNCTION p5a_reject_approval_commit();
        """))

    def charge(key, **kw):
        if kw["order_id"] == _order(first):
            # 첫 구독만 반영 실패(일정이 바뀜) → 승인 보존 커밋이 트리거에 막힌다.
            with platform["engine"].begin() as conn:
                conn.execute(text("UPDATE subscriptions SET next_billing_at = next_billing_at + interval '1 day' "
                                  "WHERE id = :sid"), {"sid": first})
        return _approved(key, **kw)

    _patch(monkeypatch, _not_found, charge)
    try:
        with pytest.raises(OperationalError) as raised:
            ws.renew_due_subscriptions(db, now=NOW)
        assert (raised.value.renewal_granted, raised.value.renewal_errors) == (1, 1)
        with Session(platform["engine"]) as check:
            rows = {row["subscription_id"]: row for row in _ledger(check)}
            assert (rows[first]["status"], rows[first]["review_needed"]) == ("attempted", False)
            assert (rows[second]["status"], rows[second]["review_needed"]) == ("approved", False)
            assert _row(check, second)["status"] == "active"
    finally:
        db.rollback()
        with platform["engine"].begin() as conn:
            conn.execute(text("DROP TRIGGER IF EXISTS p5a_reject_approval_commit ON payment_ledger"))
    with platform["engine"].begin() as conn:
        conn.execute(text("UPDATE subscriptions SET next_billing_at = next_billing_at - interval '1 day' "
                          "WHERE id = :sid"), {"sid": first})
    _patch(monkeypatch, _approved_lookup, _no_charge)
    assert ws._process_due(db, first, NOW) == "approved"
    rows = {row["subscription_id"]: row for row in _ledger(db)}
    assert (rows[first]["status"], rows[first]["review_needed"], rows[first]["period_end"]) == ("approved", False, FIRST_END)


# ---------------------------------------------------------------- 5. 표시 끄기

def _grant_failed(db, monkeypatch):
    _, sub_id = _due_sub(db)
    normal = ws.trial_end_for
    monkeypatch.setattr(ws, "trial_end_for", lambda _: None)
    _patch(monkeypatch, _not_found, _approved)
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    monkeypatch.setattr(ws, "trial_end_for", normal)
    return sub_id


def test_recovery_clears_a_grant_failure_only_flag(db, monkeypatch):
    sub_id = _grant_failed(db, monkeypatch)
    _patch(monkeypatch, _approved_lookup, _no_charge)
    assert ws._process_due(db, sub_id, NOW) == "approved"
    (row,) = _ledger(db)
    assert (row["review_needed"], row["period_end"]) == (False, FIRST_END)


def test_recovery_keeps_the_flag_when_a_cancel_signal_exists(db, hook, monkeypatch):
    sub_id = _grant_failed(db, monkeypatch)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    assert hook(_payment_event(_order(sub_id))).status_code == 200
    _patch(monkeypatch, _approved_lookup, _no_charge)
    assert ws._process_due(db, sub_id, NOW) == "approved"
    (row,) = _ledger(db)
    assert (row["status"], row["review_needed"], row["period_end"]) == ("approved", True, FIRST_END)
    reasons = [item["reason"] for item in row["history"]]
    assert reasons[-2:] == ["cancel_signal", "grant_recovered"]


# ---------------------------------------------------------------- 6. 준비 행 재사용

def test_prepare_twice_reuses_one_row(db, toss_ready):
    user_id = _user(db)
    db.commit()
    request = _consented()
    first = billing.toss_billing_prepare(request, _member(user_id), db)
    second = billing.toss_billing_prepare(request, _member(user_id), db)
    assert first["pendingId"] == second["pendingId"]
    assert db.execute(text("SELECT count(*) FROM subscriptions")).scalar() == 1


def test_prepare_after_an_hour_makes_a_new_row(db, toss_ready):
    user_id = _user(db)
    db.commit()
    request = _consented()
    first = billing.toss_billing_prepare(request, _member(user_id), db)
    db.execute(text("UPDATE subscriptions SET created_at = now() - interval '61 minutes'"))
    db.commit()
    second = billing.toss_billing_prepare(request, _member(user_id), db)
    assert first["pendingId"] != second["pendingId"]
    assert db.execute(text("SELECT count(*) FROM subscriptions WHERE status = 'pending'")).scalar() == 2


def test_prepare_does_not_reuse_an_old_plan_row(db, toss_ready):
    user_id = _user(db)
    _sub(db, user_id, plan="bundle_monthly", ext="old-plan-prep", key=None, due=None, created=datetime.now(timezone.utc))
    db.commit()
    result = billing.toss_billing_prepare(_consented(), _member(user_id), db)
    assert result["pendingId"] != "old-plan-prep"


# ================================================================ PAY-P5A FIX1

import logging  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

from app.platform import toss_client  # noqa: E402
from app.platform.db import get_platform_engine  # noqa: E402

MARK = "fix1-synthetic-billing-marker"
LEAKS = (MARK, "[parameters:", "Failing row", "DETAIL")


def _keyed_member(db, *, cancel=False):
    """빌링키 MARK를 가진 active 구독과 그 승인 주문."""
    user_id, sub_id = _due_sub(db, status="active", end=FIRST_END, key=MARK, cancel=cancel)
    order_id = _order(sub_id)
    _seed_ledger(db, user_id, sub_id, order_id, status="approved")
    return user_id, sub_id, order_id


def _session(platform):
    return Session(platform["engine"])


# ---------------------------------------------------------------- 1. 로그

def test_platform_engine_hides_parameters(platform, monkeypatch):
    monkeypatch.setattr(settings, "platform_database_url", platform["dsn"])
    get_platform_engine.cache_clear()
    try:
        engine = get_platform_engine()
        assert engine.hide_parameters is True
        engine.dispose()
    finally:
        get_platform_engine.cache_clear()


@pytest.mark.parametrize("event", ["payment", "billing"])
def test_webhook_db_error_is_503_without_key_in_logs(db, platform, hook, monkeypatch, caplog, event):
    _, sub_id, order_id = _keyed_member(db)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    before = _snapshot(db)
    table, column = ("payment_ledger", "review_needed") if event == "payment" else ("subscriptions", "cancel_at_period_end")
    db.execute(text(f"ALTER TABLE {table} ADD CONSTRAINT fix1_reject CHECK (NOT {column})"))
    db.commit()
    try:
        with caplog.at_level(logging.DEBUG):
            payload = _payment_event(order_id) if event == "payment" else _billing_deleted_event(MARK)
            response = hook(payload)
        assert response.status_code == 503 and response.json()["detail"] == "db_error"
        assert "type=IntegrityError" in caplog.text
        for leak in LEAKS:
            assert leak not in caplog.text
        lock = ws._acquire_billing_lock(platform["engine"], sub_id)
        assert lock is not None
        ws._release_billing_lock(lock, sub_id)
    finally:
        db.rollback()
        db.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT fix1_reject"))
        db.commit()
    assert _snapshot(db) == before


def test_activation_db_error_is_500_without_key_in_logs(db, toss_ready, monkeypatch, caplog):
    user_id = _user(db)
    db.commit()
    _, external_id = ws.create_billing_pending(
        db, user_id=user_id, plan_id="ch2_monthly", product="bundle",
        terms_version=ws.AUTOPAY_TERMS_VERSION,
    )
    monkeypatch.setattr(ws, "issue_billing_key", lambda *a, **k: {"billingKey": MARK})
    db.execute(text(f"ALTER TABLE subscriptions ADD CONSTRAINT fix1_reject_key CHECK (toss_billing_key IS DISTINCT FROM '{MARK}')"))
    db.commit()
    try:
        with caplog.at_level(logging.DEBUG), pytest.raises(HTTPException) as exc:
            billing.toss_billing_activate(
                billing.TossBillingActivateRequest(auth_key="auth-key-test", customer_key="customer-key-test-value",
                                                   pending_id=external_id),
                _member(user_id), db,
            )
        assert (exc.value.status_code, exc.value.detail) == (500, "billing_internal_error")
        assert exc.value.__cause__ is None and exc.value.__suppress_context__
        assert "route=billing_activate type=IntegrityError" in caplog.text
        for leak in LEAKS:
            assert leak not in caplog.text
    finally:
        db.rollback()
        db.execute(text("ALTER TABLE subscriptions DROP CONSTRAINT fix1_reject_key"))
        db.commit()


@pytest.mark.parametrize("code", ["member@example.invalid", "lower_case", "A" * 65, ""])
def test_unsafe_toss_codes_are_logged_as_other(db, hook, monkeypatch, caplog, code):
    _, _, order_id = _keyed_member(db)

    def lookup(oid):
        raise TossApiError(500, json.dumps({"code": code}))

    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lookup)
    with caplog.at_level(logging.DEBUG):
        assert hook(_payment_event(order_id)).status_code == 503
    assert "code=OTHER" in caplog.text
    if code:
        assert code not in caplog.text


def test_safe_toss_codes_are_logged_as_is():
    assert toss_client.log_code("FAILED_INTERNAL_SYSTEM_PROCESSING") == "FAILED_INTERNAL_SYSTEM_PROCESSING"
    assert toss_client.log_code(None) == "OTHER"


def test_activation_toss_failure_logs_only_a_safe_code(db, toss_ready, monkeypatch, caplog):
    user_id = _user(db)
    db.commit()
    _, external_id = ws.create_billing_pending(
        db, user_id=user_id, plan_id="ch2_monthly", product="bundle",
        terms_version=ws.AUTOPAY_TERMS_VERSION,
    )

    def issue(*a, **k):
        raise TossApiError(400, '{"code":"member@example.invalid"}')

    monkeypatch.setattr(ws, "issue_billing_key", issue)
    with caplog.at_level(logging.DEBUG), pytest.raises(HTTPException):
        billing.toss_billing_activate(
            billing.TossBillingActivateRequest(auth_key="auth-key-test", customer_key="customer-key-test-value",
                                               pending_id=external_id),
            _member(user_id), db,
        )
    assert "code=OTHER" in caplog.text and "member@example.invalid" not in caplog.text


def test_httpx_request_log_hides_billing_key_only(monkeypatch, caplog):
    real = httpx.Client

    def local(request):
        return httpx.Response(400, json={"code": "SYNTHETIC_DECLINE"})

    monkeypatch.setattr(toss_client.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(local), **kw))
    with caplog.at_level(logging.INFO, logger="httpx"):
        with pytest.raises(TossApiError):
            toss_client.charge_billing(MARK, customer_key="c", amount=10000, order_id="fix1-order-visible",
                                       order_name="n")
        with pytest.raises(TossApiError):
            toss_client.get_payment_by_order("fix1-order-visible")
    assert MARK not in caplog.text
    assert "/v1/billing/***" in caplog.text
    assert "/v1/payments/orders/fix1-order-visible" in caplog.text


# ---------------------------------------------------------------- 2. 회원 단위 경계

def _old_and_current(db):
    """이전(만료) 구독의 승인 주문과, 같은 회원의 지금 갱신할 active 구독."""
    user_id, old = _due_sub(db, status="expired", key=None)
    old_order = _order(old)
    _seed_ledger(db, user_id, old, old_order, status="approved")
    current = _sub(db, user_id, status="active", key="current-key", ext="current-sub", end=END, due=END)
    db.commit()
    return user_id, old_order, current


def _webhook_in(platform, order_id):
    with _session(platform) as other:
        return toss_webhook.process_event(other, _payment_event(order_id), now=NOW)


def test_signal_committed_first_blocks_the_other_subscription_charge(db, platform, monkeypatch):
    user_id, old_order, current = _old_and_current(db)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    applied = []

    def lookup(order_id):
        if not applied:
            applied.append(_webhook_in(platform, old_order))
        return _not_found(order_id)

    _patch(monkeypatch, lookup, _no_charge)
    assert ws._process_due(db, current, NOW) == "blocked"
    assert applied == [(200, "cancel_signal")]
    assert [row["order_id"] for row in _ledger(db)] == [old_order]


def test_signal_waits_for_the_attempt_commit_and_blocks_the_next_order(db, platform, monkeypatch):
    user_id, old_order, current = _old_and_current(db)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    normal = pl.has_open_review
    worker = {}

    def interleave(session, uid, **kwargs):
        result = normal(session, uid, **kwargs)
        if "thread" not in worker:
            thread = threading.Thread(target=lambda: worker.setdefault("result", _webhook_in(platform, old_order)))
            worker["thread"] = thread
            thread.start()
            time.sleep(0.5)
            worker["waited"] = thread.is_alive()
        return result

    approvals = []
    monkeypatch.setattr(pl, "has_open_review", interleave)
    _patch(monkeypatch, _not_found, lambda key, **k: approvals.append(k["order_id"]) or _approved(key, **k))
    assert ws._process_due(db, current, NOW) == "approved"
    worker["thread"].join(10)
    # 웹훅은 회원 행에서 기다렸다. 시도 커밋이 먼저였으므로 이 주문의 승인은 나갔다(받아들인 순서).
    assert worker["waited"] is True and worker["result"] == (200, "cancel_signal")
    assert approvals == [_order(current)]
    monkeypatch.setattr(pl, "has_open_review", normal)
    _patch(monkeypatch, _not_found, _no_charge)
    later = _row(db, current)["next_billing_at"]
    db.rollback()
    db.execute(text("UPDATE subscriptions SET cancel_at_period_end = FALSE WHERE id = :s"), {"s": current})
    db.commit()
    assert ws._process_due(db, current, later) == "blocked"


def test_undo_and_cancel_signal_race_never_charges(db, platform, monkeypatch):
    user_id, old_order, current = _old_and_current(db)
    db.execute(text("UPDATE subscriptions SET cancel_at_period_end = TRUE WHERE id = :s"), {"s": current})
    db.commit()
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    normal = pl.has_open_review
    worker = {}

    def interleave(session, uid, **kwargs):
        result = normal(session, uid, **kwargs)
        if "thread" not in worker:
            thread = threading.Thread(target=lambda: worker.setdefault("result", _webhook_in(platform, old_order)))
            worker["thread"] = thread
            thread.start()
            time.sleep(0.5)
            worker["waited"] = thread.is_alive()
        return result

    monkeypatch.setattr(pl, "has_open_review", interleave)
    assert ws.set_cancel_at_period_end(db, user_id, False)
    worker["thread"].join(10)
    assert worker["waited"] is True and worker["result"] == (200, "cancel_signal")
    monkeypatch.setattr(pl, "has_open_review", normal)
    _patch(monkeypatch, _not_found, _no_charge)
    assert ws._process_due(db, current, NOW) == "blocked"
    assert [row["order_id"] for row in _ledger(db)] == [old_order]


def test_cancel_request_does_not_wait_for_a_locked_member_row(db, platform, monkeypatch):
    user_id, sub_id, _ = _approved_member(db, monkeypatch)
    with _session(platform) as holder:
        holder.execute(text("SELECT 1 FROM users WHERE id = :u FOR UPDATE"), {"u": user_id})
        started = time.perf_counter()
        assert ws.set_cancel_at_period_end(db, user_id, True)
        assert time.perf_counter() - started < 0.5
        holder.rollback()
    assert _row(db, sub_id)["cancel_at_period_end"] is True


# ---------------------------------------------------------------- 3. 조회 응답 검증

def _raise_json(oid):
    raise json.JSONDecodeError("synthetic", "x", 0)


@pytest.mark.parametrize("lookup", [
    lambda oid: None,
    lambda oid: [],
    lambda oid: {},
    lambda oid: {"status": "CANCELED", "totalAmount": 10000},
    lambda oid: {"orderId": "ch2-other", "status": "CANCELED", "totalAmount": 10000},
    _raise_json,
    lambda oid: {"orderId": oid, "status": "CANCELED"},
    lambda oid: {"orderId": oid, "status": "CANCELED", "totalAmount": 9000},
    lambda oid: {"orderId": oid, "status": "PARTIAL_CANCELED", "totalAmount": "10000"},
    lambda oid: {"orderId": oid, "status": "CANCELED", "totalAmount": True},
    lambda oid: {"orderId": oid, "status": "UNRECOGNIZED", "totalAmount": 10000},
    lambda oid: {"orderId": oid, "status": "", "totalAmount": 10000},
    lambda oid: {"orderId": oid, "totalAmount": 10000},
], ids=["none", "list", "empty", "no_order", "other_order", "json_error", "no_amount", "wrong_amount",
        "string_amount", "bool_amount", "unknown_status", "blank_status", "no_status"])
def test_unconfirmed_lookup_is_503_and_changes_nothing(db, hook, monkeypatch, lookup):
    _, _, order_id = _keyed_member(db)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lookup)
    before = _snapshot(db)
    assert hook(_payment_event(order_id)).status_code == 503
    assert _snapshot(db) == before


@pytest.mark.parametrize("status", ["READY", "IN_PROGRESS", "WAITING_FOR_DEPOSIT", "DONE", "ABORTED", "EXPIRED"])
def test_known_non_cancel_status_is_200_and_changes_nothing(db, hook, monkeypatch, status):
    _, _, order_id = _keyed_member(db)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order",
                        lambda oid: {"orderId": oid, "status": status, "totalAmount": 10000})
    before = _snapshot(db)
    response = hook(_payment_event(order_id))
    assert response.status_code == 200 and response.json()["result"] == "no_change"
    assert _snapshot(db) == before


def test_not_found_payment_is_still_200(db, hook, monkeypatch):
    _, _, order_id = _keyed_member(db)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _not_found)
    before = _snapshot(db)
    response = hook(_payment_event(order_id))
    assert response.status_code == 200 and response.json()["result"] == "no_payment"
    assert _snapshot(db) == before


# ---------------------------------------------------------------- 4. 예약 취소 UPDATE의 키 확인

def test_undo_racing_billing_key_delete_is_409_and_leaves_no_keyless_open_row(db, platform, hook, monkeypatch):
    user_id, sub_id, _ = _keyed_member(db, cancel=True)
    normal = pl.has_open_review
    deliveries = []

    def interleave(session, uid, **kwargs):
        result = normal(session, uid, **kwargs)
        if not deliveries:
            with _session(platform) as other:
                deliveries.append(toss_webhook.process_event(other, _billing_deleted_event(MARK), now=NOW))
        return result

    monkeypatch.setattr(pl, "has_open_review", interleave)
    with pytest.raises(HTTPException) as undo:
        billing.subscription_cancel(billing.SubscriptionCancelRequest(cancel_at_period_end=False), _member(user_id), db)
    assert (undo.value.status_code, undo.value.detail) == (409, "billing_key_missing")
    assert deliveries == [(200, "billing_key_deleted")]
    row = db.execute(text("SELECT status, toss_billing_key, cancel_at_period_end FROM subscriptions WHERE id = :s"),
                     {"s": sub_id}).one()
    assert tuple(row) == ("active", None, True)


# ---------------------------------------------------------------- 5. void 주문의 늦은 승인 이력

def test_void_order_with_cancel_signal_records_late_approval_once(db, hook, monkeypatch):
    user_id, sub_id, _, void, next_run = _void_after_renewal(db, monkeypatch)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", _canceled_lookup)
    assert hook(_payment_event(void["order_id"])).status_code == 200
    db.execute(text("UPDATE subscriptions SET status = 'active', cancel_at_period_end = FALSE WHERE id = :s"),
               {"s": sub_id})
    db.commit()
    _patch(monkeypatch, _approved_lookup, _no_charge)
    for _ in range(2):
        assert ws._process_due(db, sub_id, next_run) == "blocked"
    row = _ledger(db)[1]
    reasons = [item["reason"] for item in row["history"]]
    assert (row["status"], row["review_needed"]) == ("void", True)
    assert reasons.count("cancel_signal") == 1 and reasons.count("approved_after_void") == 1


# ---------------------------------------------------------------- 6. 고객키 경합

def test_concurrent_customer_key_creation_returns_one_value(db, platform, monkeypatch):
    user_id = _user(db)
    db.execute(text("UPDATE users SET toss_customer_key = NULL WHERE id = :u"), {"u": user_id})
    db.commit()
    gate = threading.Barrier(2)
    token = ws.secrets.token_urlsafe

    def both_generate(n):
        gate.wait(timeout=5)
        return token(n)

    monkeypatch.setattr(ws.secrets, "token_urlsafe", both_generate)
    results = []

    def run():
        with _session(platform) as other:
            results.append(ws.ensure_toss_customer_key(other, user_id))

    workers = [threading.Thread(target=run) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(10)
    stored = db.execute(text("SELECT toss_customer_key FROM users WHERE id = :u"), {"u": user_id}).scalar()
    assert len(results) == 2 and results[0] == results[1] == stored


# ---------------------------------------------------------------- 7. 전송 시각 해석

@pytest.mark.parametrize("stamp", ["١٧٦٥٢٣٨٤٠٠", "²", "", "   ", "9" * 400, "1" * 64, "2026-13-45T99:99", "\x00", "+-"])
def test_bad_transmission_time_is_401_without_exception(hook, stamp):
    assert toss_webhook.parse_transmission_time(stamp) is None or stamp == "1" * 64
    assert toss_webhook.signature_ok(b"{}", "v1:AAAA", stamp, SECRET, now=datetime.now(timezone.utc)) is False
    body = json.dumps({"eventType": "BILLING_DELETED", "data": {"billingKey": "x"}}).encode()
    headers = {"tosspayments-webhook-signature": "v1:AAAA", "content-type": "application/json"}
    if stamp.isascii() and stamp.isprintable():
        headers["tosspayments-webhook-transmission-time"] = stamp
    assert hook(json.loads(body), headers=headers).status_code == 401

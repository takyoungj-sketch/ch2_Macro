"""PAY-S3A 작은 보완 7개.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 DB 시험은 건너뛴다).
"""

from __future__ import annotations

import base64
import json
import logging
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform import auth_router
from app.platform import billing_router as billing
from app.platform import toss_client
from app.platform import toss_webhook
from app.platform import web_subscription as ws
from app.platform.db import get_platform_db
from app.platform.toss_client import TossApiError
from test_fn006_billing import NOW, _not_found, _patch, _sub, _user  # noqa: F401
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_payment_ledger import END, START, _approved, _due_sub, _ledger
from test_payment_webhook_lock import (  # noqa: F401 - hook fixture
    _approved_member,
    _no_charge,
    _payment_event,
    _seed_ledger,
    _snapshot,
    hook,
)

NOT_FOUND_BODY = '{"code":"NOT_FOUND_PAYMENT","message":"synthetic"}'


def _micros(order_id: str) -> str:
    return order_id.split("-")[2]


# ---------------------------------------------------------------- 1. 거래 없음은 404일 때만

def test_renewal_404_not_found_still_charges(db, monkeypatch):
    charged = []
    _, sub_id = _due_sub(db)
    _patch(monkeypatch, _not_found, lambda billing_key, **k: charged.append(k["order_id"]) or _approved(None, **k))
    assert ws._process_due(db, sub_id, NOW) == "approved"
    assert charged == [ws.order_id_for(sub_id, END, START)]


@pytest.mark.parametrize("status", [503, 500, 400])
def test_renewal_non_404_not_found_is_unknown_without_charge(db, monkeypatch, status):
    def lookup(order_id):
        raise TossApiError(status, NOT_FOUND_BODY)

    _, sub_id = _due_sub(db)
    _patch(monkeypatch, lookup, _no_charge)
    assert ws._lookup(ws.order_id_for(sub_id, END, START)) == ("unknown", None)
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    assert _ledger(db) == []


def test_webhook_404_not_found_is_no_payment(db, hook, monkeypatch):
    _, _, order_id = _approved_member(db, monkeypatch)

    def lookup(oid):
        raise TossApiError(404, NOT_FOUND_BODY)

    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lookup)
    before = _snapshot(db)
    response = hook(_payment_event(order_id))
    assert response.status_code == 200 and response.json()["result"] == "no_payment"
    assert _snapshot(db) == before


@pytest.mark.parametrize("status", [503, 500, 400])
def test_webhook_non_404_not_found_is_lookup_unavailable(db, hook, monkeypatch, caplog, status):
    _, _, order_id = _approved_member(db, monkeypatch)

    def lookup(oid):
        raise TossApiError(status, NOT_FOUND_BODY)

    monkeypatch.setattr(toss_webhook, "get_payment_by_order", lookup)
    before = _snapshot(db)
    with caplog.at_level(logging.WARNING, logger="app.platform.toss_webhook"):
        response = hook(_payment_event(order_id))
    assert response.status_code == 503 and response.json()["detail"] == "lookup_unavailable"
    assert _snapshot(db) == before
    assert f"toss webhook lookup failed status={status} code=NOT_FOUND_PAYMENT" in caplog.text


# ---------------------------------------------------------------- 2. 잠금 해제 실패 시 연결을 버린다

class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _FakeConn:
    def __init__(self, *, fail=False, value=True):
        self.fail = fail
        self.value = value
        self.invalidated = 0
        self.closed = 0

    def execute(self, *args, **kwargs):
        if self.fail:
            raise RuntimeError("SECRET-MARKER-unlock-detail")
        return _FakeResult(self.value)

    def invalidate(self):
        self.invalidated += 1

    def close(self):
        self.closed += 1


def test_release_failure_invalidates_and_swallows(caplog):
    conn = _FakeConn(fail=True)
    with caplog.at_level(logging.WARNING, logger="app.platform.web_subscription"):
        ws._release_billing_lock(conn, 77)
    assert conn.invalidated == 1 and conn.closed == 1
    assert "billing lock release failed sub_id=77 type=RuntimeError" in caplog.text
    assert "SECRET-MARKER" not in caplog.text


def test_release_failure_swallows_invalidate_and_close_errors(caplog):
    class Broken(_FakeConn):
        def invalidate(self):
            self.invalidated += 1
            raise OSError("SECRET-MARKER-invalidate")

        def close(self):
            self.closed += 1
            raise OSError("SECRET-MARKER-close")

    conn = Broken(fail=True)
    with caplog.at_level(logging.WARNING, logger="app.platform.web_subscription"):
        ws._release_billing_lock(conn, 78)
    assert conn.invalidated == 1 and conn.closed == 1
    assert "SECRET-MARKER" not in caplog.text


def test_release_not_held_warns_and_returns_connection(caplog):
    conn = _FakeConn(value=False)
    with caplog.at_level(logging.WARNING, logger="app.platform.web_subscription"):
        ws._release_billing_lock(conn, 79)
    assert conn.invalidated == 0 and conn.closed == 1
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "billing lock not held at release sub_id=79" in caplog.text


def test_release_success_is_quiet():
    conn = _FakeConn(value=True)
    ws._release_billing_lock(conn, 80)
    assert conn.invalidated == 0 and conn.closed == 1


class _UnlockFails:
    """실제 연결을 감싸고 해제 SQL만 실패시킨다."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, statement, *args, **kwargs):
        if "pg_advisory_unlock" in str(statement):
            raise RuntimeError("synthetic unlock failure")
        return self._conn.execute(statement, *args, **kwargs)

    def invalidate(self):
        self._conn.invalidate()

    def close(self):
        self._conn.close()


def _can_lock_elsewhere(engine, sub_id) -> bool:
    deadline = time.monotonic() + 5
    while True:
        other = ws._acquire_billing_lock(engine, sub_id)
        if other is not None:
            ws._release_billing_lock(other, sub_id)
            return True
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)


def test_real_pg_release_failure_frees_the_lock(platform):
    engine = platform["engine"]
    held = ws._acquire_billing_lock(engine, 900077)
    assert held is not None
    assert ws._acquire_billing_lock(engine, 900077) is None
    ws._release_billing_lock(_UnlockFails(held), 900077)
    assert _can_lock_elsewhere(engine, 900077)


def test_renewal_result_stays_approved_when_release_fails(db, platform, monkeypatch, caplog):
    _, sub_id = _due_sub(db)
    _patch(monkeypatch, _not_found, _approved)
    real_acquire = ws._acquire_billing_lock

    def acquire(engine, sid):
        conn = real_acquire(engine, sid)
        return None if conn is None else _UnlockFails(conn)

    monkeypatch.setattr(ws, "_acquire_billing_lock", acquire)
    with caplog.at_level(logging.ERROR, logger="app.platform.web_subscription"):
        assert ws._process_due(db, sub_id, NOW) == "approved"
    (row,) = _ledger(db)
    assert row["status"] == "approved"
    assert f"billing lock release failed sub_id={sub_id} type=RuntimeError" in caplog.text
    monkeypatch.setattr(ws, "_acquire_billing_lock", real_acquire)
    assert _can_lock_elsewhere(platform["engine"], sub_id)


# ---------------------------------------------------------------- 3. 금액 확인은 변경 전 그대로(FIX1)

def test_amount_accepts_only_exact_int_after_revert():
    """소수 표기 허용을 뺐다. JSON 해석 결과 float이면 같은 값처럼 보여도 거부한다."""
    parsed = json.loads('{"a": 10000.0, "b": 9999.9999999999999, "c": 1e4, "d": 10000}')
    assert parsed["b"] == 10000.0  # 해석에서 반올림되는 값
    assert toss_webhook._is_amount(parsed["d"], 10000) is True
    for key in ("a", "b", "c"):
        assert toss_webhook._is_amount(parsed[key], 10000) is False, key


# ---------------------------------------------------------------- 4. 로그 코드 전체 일치

@pytest.mark.parametrize("code", ["ABC\n", "abc", "A" * 65, "", None, "A B"])
def test_log_code_rejects_non_matching(code):
    assert toss_client.log_code(code) == "OTHER"


@pytest.mark.parametrize("code", ["NOT_FOUND_PAYMENT", "REJECT_CARD_PAYMENT", "A" * 64, "E1"])
def test_log_code_keeps_valid(code):
    assert toss_client.log_code(code) == code


# ---------------------------------------------------------------- 5. 주문 표기

def test_order_label_masks_micros():
    assert toss_client.order_label("ch2-12-1765432100123456-20261231") == "ch2-12-...-20261231"


@pytest.mark.parametrize(
    "value",
    ["", None, 12, "ch2-１２-1-20261231", "x-ch2-1-2-20261231", "ch2-1-2-20261231\n", "ch2-1-2-2026123", "foo"],
)
def test_order_label_foreign(value):
    assert toss_client.order_label(value) == "foreign-order"


def test_void_order_log_has_no_micros(db, monkeypatch, caplog):
    user_id, sub_id = _due_sub(db)
    order_id = ws.order_id_for(sub_id, END, START)
    _seed_ledger(db, user_id, sub_id, order_id, status="void")
    _patch(monkeypatch, _not_found, _no_charge)
    with caplog.at_level(logging.WARNING, logger="app.platform.web_subscription"):
        assert ws._process_due(db, sub_id, NOW) == "blocked"
    assert f"BILLING_REVIEW void_order sub_id={sub_id} order=ch2-{sub_id}-...-" in caplog.text
    assert _micros(order_id) not in caplog.text


def test_blocked_log_has_no_micros(db, monkeypatch, caplog):
    user_id, sub_id = _due_sub(db)
    order_id = ws.order_id_for(sub_id, END, START)
    _seed_ledger(db, user_id, sub_id, f"ch2-{sub_id}-1-20261101", status="attempted")
    _patch(monkeypatch, _not_found, _no_charge)
    with caplog.at_level(logging.WARNING, logger="app.platform.web_subscription"):
        assert ws._process_due(db, sub_id, NOW) == "blocked"
    assert f"BILLING_REVIEW blocked sub_id={sub_id} order=ch2-{sub_id}-...-" in caplog.text
    assert _micros(order_id) not in caplog.text


def test_webhook_cancel_log_has_no_micros(db, hook, monkeypatch, caplog):
    _, sub_id, order_id = _approved_member(db, monkeypatch)
    monkeypatch.setattr(
        toss_webhook, "get_payment_by_order",
        lambda oid: {"status": "CANCELED", "totalAmount": 10000, "orderId": oid},
    )
    with caplog.at_level(logging.INFO, logger="app.platform.toss_webhook"):
        assert hook(_payment_event(order_id)).status_code == 200
    assert f"BILLING_REVIEW cancel_signal order=ch2-{sub_id}-...-" in caplog.text
    assert _micros(order_id) not in caplog.text


def test_same_day_orders_of_two_subscriptions_log_differently(db, caplog):
    first = ws.order_id_for(101, END, START)
    second = ws.order_id_for(202, END, START)
    assert first[-6:] == second[-6:]
    with caplog.at_level(logging.INFO, logger="app.platform.toss_webhook"):
        for order_id in (first, second):
            assert toss_webhook.process_event(db, {"eventType": "PAYMENT_STATUS_CHANGED", "data": {"orderId": order_id}},
                                              now=NOW) == (200, "unknown_order")
    lines = [r.getMessage() for r in caplog.records if "order not in ledger" in r.getMessage()]
    assert len(lines) == 2 and lines[0] != lines[1]
    assert _micros(first) not in caplog.text


# ---------------------------------------------------------------- 6. 로그인 로그에서 사용자 정보 본문 제외

USERINFO_MARKERS = ("marker-email@example.invalid", "MARKER-NAME", "https://img.example.invalid/MARKER-PIC.png")


@pytest.mark.parametrize("label", ["userinfo", "kakao-userinfo"])
@pytest.mark.parametrize("status", [200, 401])
def test_userinfo_body_is_not_logged(caplog, label, status):
    body = json.dumps({"email": USERINFO_MARKERS[0], "name": USERINFO_MARKERS[1], "picture": USERINFO_MARKERS[2]})
    response = httpx.Response(status, text=body)
    with caplog.at_level(logging.DEBUG):
        auth_router._log_google_http_response(label, response)
    for marker in USERINFO_MARKERS:
        assert marker not in caplog.text
    assert f"Google OAuth {label} endpoint | status={status} body_len={len(body)}" in caplog.text


@pytest.mark.parametrize("label", ["token", "kakao-token"])
def test_token_log_unchanged(caplog, label):
    body = json.dumps({"access_token": "MARKER-ACCESS", "id_token": "MARKER-ID", "expires_in": 3600})
    with caplog.at_level(logging.INFO, logger="app.platform.auth_router"):
        auth_router._log_google_http_response(label, httpx.Response(200, text=body))
    expected = f"Google OAuth {label} endpoint | status=200 body={auth_router._redact_oauth_body(body)}"
    assert [r.getMessage() for r in caplog.records] == [expected]
    assert "MARKER-ACCESS" not in caplog.text and "MARKER-ID" not in caplog.text


@pytest.mark.parametrize("label", ["token", "kakao-token", "userinfo", "kakao-userinfo", "new-token", "other"])
def test_only_two_named_token_labels_use_redacted_body(caplog, label):
    body = json.dumps({"access_token": "MARKER-ACCESS", "email": USERINFO_MARKERS[0], "expires_in": 3600})
    with caplog.at_level(logging.INFO, logger="app.platform.auth_router"):
        auth_router._log_google_http_response(label, httpx.Response(200, text=body))
    if label in ("token", "kakao-token"):
        expected = f"Google OAuth {label} endpoint | status=200 body={auth_router._redact_oauth_body(body)}"
    else:
        expected = f"Google OAuth {label} endpoint | status=200 body_len={len(body)}"
        assert USERINFO_MARKERS[0] not in caplog.text
    assert [r.getMessage() for r in caplog.records] == [expected]
    assert "MARKER-ACCESS" not in caplog.text


# ---------------------------------------------------------------- 7. Play RTDN 본문을 로그에 쓰지 않는다

@pytest.fixture
def rtdn():
    app = FastAPI()
    app.include_router(billing.router, prefix="/api")
    app.dependency_overrides[get_platform_db] = lambda: None
    client = TestClient(app)
    return lambda body: client.post("/api/billing/play/rtdn", content=body)


def test_rtdn_does_not_log_purchase_token(rtdn, caplog):
    inner = {"subscriptionNotification": {"purchaseToken": "MARKER-PURCHASE-TOKEN", "subscriptionId": "fieldnote_monthly"}}
    envelope = {"message": {"data": base64.b64encode(json.dumps(inner).encode()).decode(), "messageId": "1"}}
    body = json.dumps(envelope).encode()
    with caplog.at_level(logging.DEBUG):
        response = rtdn(body)
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert "MARKER-PURCHASE-TOKEN" not in caplog.text
    assert f"Play RTDN received bytes={len(body)}" in caplog.text


@pytest.mark.parametrize("body", [b"", b"{not json", b'{"message": {"data": "!!!not-base64"}}'])
def test_rtdn_broken_or_empty_body_is_ok(rtdn, caplog, body):
    with caplog.at_level(logging.DEBUG, logger="app.platform.billing_router"):
        response = rtdn(body)
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert [r.levelname for r in caplog.records] == ["INFO"]
    assert all(r.exc_info is None for r in caplog.records)

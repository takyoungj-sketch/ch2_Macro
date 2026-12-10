"""토스페이먼츠 REST — 빌링키·자동결제 승인·주문 조회."""

from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from app.config import settings

TOSS_CONFIRM_URL = "https://api.tosspayments.com/v1/payments/confirm"
TOSS_ISSUE_BILLING_URL = "https://api.tosspayments.com/v1/billing/authorizations/issue"
TOSS_ORDER_URL = "https://api.tosspayments.com/v1/payments/orders/{order_id}"
TOSS_DELETE_BILLING_URL = "https://api.tosspayments.com/v1/billing/{billing_key}"
_READ_TIMEOUT = 30.0
_CHARGE_TIMEOUT = 60.0
_LOG_CODE = re.compile(r"^[A-Z0-9_]{1,64}$")
_BILLING_PATH = re.compile(r"(api\.tosspayments\.com/v1/billing/)[^\s\"']+")
_ORDER_LABEL = re.compile(r"ch2-([0-9]{1,18})-([0-9]{1,20})-([0-9]{8})")


def log_code(code: object) -> str:
    """로그에 찍을 토스 오류 코드. 형식에 맞지 않으면 OTHER. 원장에 넣는 값에는 쓰지 않는다."""
    value = str(code) if code is not None else ""
    return value if _LOG_CODE.fullmatch(value) else "OTHER"


def order_label(order_id: object) -> str:
    """로그용 주문 표기 ch2-<구독ID>-...-<YYYYMMDD>. 가운데 마이크로초를 가린다.

    판정은 billing_report.mask_order와 같다(전체 일치, ASCII 숫자). 아니면 foreign-order.
    """
    match = _ORDER_LABEL.fullmatch(order_id) if isinstance(order_id, str) else None
    if not match:
        return "foreign-order"
    return f"ch2-{match.group(1)}-...-{match.group(3)}"


class _BillingUrlFilter(logging.Filter):
    """httpx 요청 로그에서 토스 /v1/billing/ 주소의 경로(빌링키)만 가린다. 다른 주소는 그대로."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - 로그 형식 오류는 원래 처리에 맡긴다
            return True
        if "api.tosspayments.com/v1/billing/" in message:
            record.msg = _BILLING_PATH.sub(lambda match: match.group(1) + "***", message)
            record.args = ()
        return True


_httpx_logger = logging.getLogger("httpx")
if not any(isinstance(item, _BillingUrlFilter) for item in _httpx_logger.filters):
    _httpx_logger.addFilter(_BillingUrlFilter())


def _basic_auth() -> str:
    raw = f"{settings.toss_secret_key}:"
    return "Basic " + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _headers(idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": _basic_auth(), "Content-Type": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def toss_configured() -> bool:
    return bool((settings.toss_client_key or "").strip() and (settings.toss_secret_key or "").strip())


def issue_billing_key(auth_key: str, customer_key: str) -> dict[str, Any]:
    with httpx.Client(timeout=30.0) as client:
        res = client.post(
            TOSS_ISSUE_BILLING_URL,
            headers=_headers(),
            json={"authKey": auth_key, "customerKey": customer_key},
        )
    if res.status_code >= 400:
        raise TossApiError(res.status_code, res.text)
    return res.json()


def delete_billing_key(billing_key: str) -> None:
    url = TOSS_DELETE_BILLING_URL.format(billing_key=quote(billing_key, safe=""))
    with httpx.Client(timeout=_READ_TIMEOUT) as client:
        res = client.delete(url, headers=_headers())
    if res.status_code >= 400:
        raise TossApiError(res.status_code, res.text)


def confirm_payment(payment_key: str, order_id: str, amount: int) -> dict[str, Any]:
    with httpx.Client(timeout=30.0) as client:
        res = client.post(
            TOSS_CONFIRM_URL,
            headers=_headers(),
            json={"paymentKey": payment_key, "orderId": order_id, "amount": amount},
        )
    if res.status_code >= 400:
        raise TossApiError(res.status_code, res.text)
    return res.json()


def get_payment_by_order(order_id: str) -> dict[str, Any]:
    url = TOSS_ORDER_URL.format(order_id=quote(order_id, safe=""))
    with httpx.Client(timeout=_READ_TIMEOUT) as client:
        res = client.get(url, headers=_headers())
    if res.status_code >= 400:
        raise TossApiError(res.status_code, res.text)
    return res.json()


def charge_billing(
    billing_key: str,
    *,
    customer_key: str,
    amount: int,
    order_id: str,
    order_name: str,
    customer_email: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    url = f"https://api.tosspayments.com/v1/billing/{quote(billing_key, safe='')}"
    body: dict[str, Any] = {
        "customerKey": customer_key,
        "amount": amount,
        "orderId": order_id,
        "orderName": order_name,
    }
    if customer_email:
        body["customerEmail"] = customer_email
    with httpx.Client(timeout=_CHARGE_TIMEOUT) as client:
        res = client.post(url, headers=_headers(idempotency_key), json=body)
    if res.status_code >= 400:
        raise TossApiError(res.status_code, res.text)
    return res.json()


class TossApiError(Exception):
    def __init__(self, status_code: int, body: str) -> None:
        self.status_code = status_code
        self.body = body
        self.code = _error_code(body)
        super().__init__(f"toss_api_{status_code}")


def _error_code(body: str) -> str | None:
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        return None
    code = data.get("code") if isinstance(data, dict) else None
    return str(code) if code else None

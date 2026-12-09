"""결제 현황 조회(읽기 전용). 설계 PAY-P1 §5 첫 줄·§5.3, PAY-P5B 지시서.

DB에도 토스에도 쓰지 않는다. 접속은 settings.platform_ro_database_url(읽기 전용 역할)만 쓴다.
접속 직후 역할이 읽기 전용·좁은 권한인지 확인하고, 모든 DB 조회는 BEGIN READ ONLY 안에서 하고 ROLLBACK한다.
회원 표와 구독의 빌링키·외부 식별자 열은 읽지 않는다. 출력에는 건수·시각·금액·상태·
내부 구독 번호·가린 주문 표기만 넣는다.

출력은 ASCII만(--json도 ensure_ascii). 상태·상품·사유는 아는 값만 그대로, 그 밖은 other/OTHER.
토스는 주문 조회(get_payment_by_order)만 부른다. 거래 목록 조회는 문서로 확정되지 않아(PAY-P5B 0번)
--since는 원장 목록만 찍는 대체 동작이다.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from app.config import settings
from app.platform.billing_period import KST, aware
from app.platform.db import _normalize_url
from app.platform.toss_client import TossApiError, get_payment_by_order, toss_configured
from app.platform.toss_webhook import _CANCEL_STATUSES, _is_amount
from app.platform.web_subscription import PLAN_ID, interpret_lookup

EXIT_OK = 0
EXIT_REFUSED = 2

LEDGER_STATUSES = ("approved", "declined", "unknown", "attempted", "void", "canceled", "partial_canceled")
SUB_STATUSES = ("pending", "active", "past_due", "expired")
# 출력에 그대로 내보내는 값(FIX1 C4). 그 밖은 other로 뭉친다.
KNOWN_SUB_STATUSES = frozenset(SUB_STATUSES + ("canceled",))
KNOWN_LEDGER_STATUSES = frozenset(LEDGER_STATUSES)
KNOWN_PRODUCTS = frozenset({"fieldnote", "macro", "bundle"})
# 원장 history에 쓰는 고정 사유(FIX1 B3). payment_ledger.py·web_subscription.py·toss_webhook.py에서 찾았다.
# grant_failed_* 는 grant_failed로 뭉친다. 토스 오류 코드 등 그 밖의 값은 OTHER.
KNOWN_REASONS = frozenset({
    "approved", "grant_recovered", "cancel_signal", "approved_after_void",
    "lookup_absent", "lookup_approved", "lookup_declined", "lookup_unknown",
    "transport_error", "unconfirmed_response", "absent_confirmed_cancel",
})
OPEN_STATUSES = ("attempted", "unknown")
SETTLED_STATUSES = ("approved", "canceled", "partial_canceled")
LIST_LIMIT_OVERDUE = 20
LIST_LIMIT_LEDGER = 50
LIST_LIMIT_SINCE = 1000
DEFAULT_DAYS = 35
DEFAULT_INTERVAL = 0.2

_DESTINATION_FLAGS = ("--database-url", "--database")
_ORDER = re.compile(r"ch2-([0-9]{1,18})-([0-9]{1,20})-([0-9]{8})")
_STAMP = re.compile(r"[0-9T:+\-. Z]{1,40}")


class Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------- 표기


def mask_order(order_id: object) -> str:
    """ch2-<구독ID>-...-<YYYYMMDD>. 가운데 마이크로초를 가린다. 우리 형식(ASCII 숫자)이 아니면 foreign-order."""
    match = _ORDER.fullmatch(order_id) if isinstance(order_id, str) else None
    if not match:
        return "foreign-order"
    return f"ch2-{match.group(1)}-...-{match.group(3)}"


def _reason(value: object) -> str:
    """아는 사유만 그대로. grant_failed_* 는 grant_failed. 그 밖은 OTHER."""
    if not isinstance(value, str):
        return "OTHER"
    if value in KNOWN_REASONS:
        return value
    if re.fullmatch(r"grant_failed_[a-z_]{1,60}", value):
        return "grant_failed"
    return "OTHER"


def _known(value: object, known: frozenset[str]) -> str:
    return value if isinstance(value, str) and value in known else "other"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return aware(value).astimezone(KST).isoformat()


def _resumed_at() -> str:
    """CH2_BILLING_RESUMED_AT은 아직 설정 항목이 아니다(3단계). 환경변수 → backend/.env 순으로 값만 읽는다."""
    raw = os.environ.get("CH2_BILLING_RESUMED_AT")
    if raw is None:
        try:
            from dotenv import dotenv_values

            from app.config import _ENV_FILE

            raw = dotenv_values(_ENV_FILE).get("CH2_BILLING_RESUMED_AT") if _ENV_FILE.is_file() else None
        except Exception:  # noqa: BLE001 - 읽지 못하면 unset으로 본다
            raw = None
    raw = (raw or "").strip()
    if not raw:
        return "unset"
    if not _STAMP.fullmatch(raw):
        return "invalid"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return "invalid"
    if parsed.tzinfo is None:  # 날짜만·시간대 없는 값은 뜻이 모호하다(FIX2 I2-F)
        return "invalid"
    return raw


# ---------------------------------------------------------------- 접속


def ro_engine() -> Engine | None:
    """읽기 전용 주소만 쓴다. 비어 있으면 None(앱 계정 주소로 대신 가지 않는다)."""
    url = (settings.platform_ro_database_url or "").strip()
    if not url:
        return None
    return create_engine(_normalize_url(url), poolclass=NullPool, hide_parameters=True)


def check_role(conn: Connection) -> None:
    """읽기 전용·좁은 권한 역할이 아니면 Refused. 조회 전에 부른다."""
    read_only = str(conn.execute(text("SHOW default_transaction_read_only")).scalar() or "")
    if read_only.lower() != "on":
        raise Refused("not_read_only")
    users = conn.execute(
        text("SELECT has_table_privilege(current_user, 'public.users', 'SELECT')")
    ).scalar()
    if users is not False:
        raise Refused("role_too_wide")
    users_column = conn.execute(
        text("SELECT has_any_column_privilege(current_user, 'public.users', 'SELECT')")
    ).scalar()
    if users_column is not False:
        raise Refused("role_too_wide")
    key = conn.execute(
        text("SELECT has_column_privilege(current_user, 'public.subscriptions', 'toss_billing_key', 'SELECT')")
    ).scalar()
    if key is not False:
        raise Refused("role_too_wide")


def _read_only(conn: Connection, reader: Callable[[Connection], Any]) -> Any:
    conn.execute(text("BEGIN READ ONLY"))
    try:
        return reader(conn)
    finally:
        conn.execute(text("ROLLBACK"))


def _run_db(reader: Callable[[Connection], Any]) -> Any:
    engine = ro_engine()
    if engine is None:
        raise Refused("ro_database_unconfigured")
    try:
        with engine.connect() as conn:
            conn = conn.execution_options(isolation_level="AUTOCOMMIT")
            try:
                check_role(conn)
            except SQLAlchemyError as exc:
                raise Refused("role_check_failed") from exc
            return _read_only(conn, reader)
    finally:
        engine.dispose()


# ---------------------------------------------------------------- 현황


def _counts(rows, keys, known: frozenset[str] | None = None) -> dict[str, int]:
    """keys는 0으로 채운다. known 밖의 값은 other로 합친다."""
    allowed = known if known is not None else frozenset(keys)
    out = {key: 0 for key in keys}
    for value, count in rows:
        name = _known(value, allowed)
        out[name] = out.get(name, 0) + int(count)
    return out


def collect_status(conn: Connection, now: datetime) -> dict[str, Any]:
    now = aware(now)
    today = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    q = lambda sql, **p: conn.execute(text(sql), p)  # noqa: E731

    subs_by_status = _counts(
        q("SELECT status, count(*) FROM subscriptions WHERE source = 'web_toss' GROUP BY status ORDER BY status"),
        SUB_STATUSES,
        KNOWN_SUB_STATUSES,
    )
    active_with_key = q(
        """
        SELECT count(*) FROM subscriptions
        WHERE source = 'web_toss' AND status = 'active' AND next_billing_at IS NOT NULL
        """
    ).scalar()
    cancel_scheduled = q(
        """
        SELECT count(*) FROM subscriptions
        WHERE source = 'web_toss' AND status IN ('pending', 'active') AND cancel_at_period_end = TRUE
        """
    ).scalar()
    due_7d = q(
        """
        SELECT count(*) FROM subscriptions
        WHERE source = 'web_toss' AND status IN ('pending', 'active')
          AND next_billing_at >= :now AND next_billing_at < :until
        """,
        now=now, until=now + timedelta(days=7),
    ).scalar()
    overdue_count = q(
        """
        SELECT count(*) FROM subscriptions
        WHERE source = 'web_toss' AND status IN ('pending', 'active') AND next_billing_at < :now
        """,
        now=now,
    ).scalar()
    overdue_ids = q(
        """
        SELECT id FROM subscriptions
        WHERE source = 'web_toss' AND status IN ('pending', 'active') AND next_billing_at < :now
        ORDER BY next_billing_at, id LIMIT :lim
        """,
        now=now, lim=LIST_LIMIT_OVERDUE,
    ).scalars().all()
    old_plan = q(
        """
        SELECT count(*) FROM subscriptions
        WHERE source = 'web_toss' AND plan_id IS DISTINCT FROM :plan
        """,
        plan=PLAN_ID,
    ).scalar()
    pending_no_key = q(
        """
        SELECT count(*) FROM subscriptions
        WHERE source = 'web_toss' AND status = 'pending' AND next_billing_at IS NULL
        """
    ).scalar()
    pending_no_key_members = q(
        """
        SELECT count(*) FROM (
            SELECT user_id FROM subscriptions
            WHERE source = 'web_toss' AND status = 'pending' AND next_billing_at IS NULL
            GROUP BY user_id HAVING count(*) >= 2
        ) AS many
        """
    ).scalar()
    entitlements_active = _counts(
        q(
            """
            SELECT product, count(*) FROM entitlements
            WHERE active AND (expires_at IS NULL OR expires_at > :now)
            GROUP BY product ORDER BY product
            """,
            now=now,
        ),
        (),
        KNOWN_PRODUCTS,
    )
    ledger_today = _counts(
        q(
            "SELECT status, count(*) FROM payment_ledger WHERE attempted_at >= :today GROUP BY status",
            today=today,
        ),
        LEDGER_STATUSES,
    )
    ledger_total = _counts(q("SELECT status, count(*) FROM payment_ledger GROUP BY status"), LEDGER_STATUSES)
    open_count = q(
        "SELECT count(*) FROM payment_ledger WHERE status IN ('attempted', 'unknown')"
    ).scalar()
    open_rows = q(
        """
        SELECT order_id, status, attempted_at, last_checked_at FROM payment_ledger
        WHERE status IN ('attempted', 'unknown')
        ORDER BY attempted_at, id LIMIT :lim
        """,
        lim=LIST_LIMIT_LEDGER,
    ).mappings().all()
    open_over_24h = q(
        """
        SELECT count(*) FROM payment_ledger
        WHERE status IN ('attempted', 'unknown') AND attempted_at < :cut
        """,
        cut=now - timedelta(hours=24),
    ).scalar()
    review_count = q("SELECT count(*) FROM payment_ledger WHERE review_needed").scalar()
    review_rows = q(
        """
        SELECT order_id, status,
               (SELECT coalesce(jsonb_agg(item->>'reason'), '[]'::jsonb)
                FROM jsonb_array_elements(history) AS item) AS reasons
        FROM payment_ledger WHERE review_needed
        ORDER BY attempted_at, id LIMIT :lim
        """,
        lim=LIST_LIMIT_LEDGER,
    ).mappings().all()

    report: dict[str, Any] = {
        "generated_at": _iso(now),
        "billing_paused": bool(settings.ch2_billing_paused),
        "billing_resumed_at": _resumed_at(),
        "entitlement_mode": str(settings.ch2_entitlement_mode),
        "policy_start": _iso(settings.ch2_policy_start) or "unset",
        "toss_configured": toss_configured(),
        "webhook_configured": bool((settings.toss_webhook_secret or "").strip()),
        "subs_by_status": subs_by_status,
        "subs_active_with_key": int(active_with_key),
        "subs_cancel_scheduled": int(cancel_scheduled),
        "subs_due_7d": int(due_7d),
        "subs_overdue": {"count": int(overdue_count), "sub_ids": [int(i) for i in overdue_ids]},
        "subs_old_plan": int(old_plan),
        "subs_pending_no_key": {"rows": int(pending_no_key), "members_with_2plus": int(pending_no_key_members)},
        "entitlements_active": entitlements_active,
        "ledger_today": ledger_today,
        "ledger_total": ledger_total,
        "ledger_open": {
            "count": int(open_count),
            "rows": [
                {
                    "order": mask_order(row["order_id"]),
                    "status": _known(row["status"], KNOWN_LEDGER_STATUSES),
                    "attempted_at": _iso(row["attempted_at"]),
                    "last_checked_at": _iso(row["last_checked_at"]),
                }
                for row in open_rows
            ],
        },
        "ledger_review": {
            "count": int(review_count),
            "rows": [
                {
                    "order": mask_order(row["order_id"]),
                    "status": _known(row["status"], KNOWN_LEDGER_STATUSES),
                    "reasons": [_reason(reason) for reason in (row["reasons"] or [])],
                }
                for row in review_rows
            ],
        },
        "ledger_open_over_24h": int(open_over_24h),
    }
    report["ATTENTION"] = int(open_count) + int(review_count) + int(overdue_count)
    return report


# ---------------------------------------------------------------- 대조


def reconcile_targets(conn: Connection, now: datetime, days: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            """
            SELECT order_id, status, amount_krw, cancel_total_krw, review_needed
            FROM payment_ledger
            WHERE status IN ('attempted', 'unknown')
               OR review_needed
               OR (status IN ('approved', 'canceled', 'partial_canceled') AND attempted_at >= :since)
            ORDER BY attempted_at, id
            """
        ),
        {"since": aware(now) - timedelta(days=days)},
    ).mappings().all()
    return [dict(row) for row in rows]


def _strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


_CONSISTENT_STATUSES = frozenset({"DONE", "CANCELED", "PARTIAL_CANCELED"})


def _consistent_cancel_total(payment: dict, status: str) -> int | None:
    """DONE·CANCELED·PARTIAL_CANCELED 응답이 스스로 앞뒤가 맞을 때만 취소 합(FIX2 B1-F). 아니면 None."""
    total_amount = payment.get("totalAmount")
    if not _strict_int(total_amount) or total_amount <= 0:
        return None
    if "balanceAmount" not in payment:
        return None
    balance = payment.get("balanceAmount")
    if not _strict_int(balance) or not 0 <= balance <= total_amount:
        return None
    cancels = payment.get("cancels")
    if cancels is None:
        cancels = []
    if not isinstance(cancels, list):
        return None
    cancel_sum = 0
    for item in cancels:
        if not isinstance(item, dict):
            return None
        amount = item.get("cancelAmount")
        if not _strict_int(amount) or amount <= 0:
            return None
        cancel_state = item.get("cancelStatus")
        if not isinstance(cancel_state, str) or cancel_state != "DONE":
            return None
        cancel_sum += amount
    if total_amount - cancel_sum != balance:
        return None
    if status == "DONE" and cancel_sum != 0:
        return None
    if status == "CANCELED" and balance != 0:
        return None
    if status == "PARTIAL_CANCELED" and not 0 < cancel_sum < total_amount:
        return None
    return cancel_sum


def _toss_cancel_total(payment: dict) -> int | None:
    """토스 응답의 취소 누계. 읽을 수 없으면 None(FIX1 B1, FIX2 B1-F).

    DONE·CANCELED·PARTIAL_CANCELED: 총액·잔액·취소 항목이 서로 맞을 때만 값(_consistent_cancel_total).
    그 밖의 상태: cancels가 null·빈 배열이면 0, 정수 항목이면 그 합(FIX1 동작 그대로).
    """
    status = str(payment.get("status") or "")
    if status in _CONSISTENT_STATUSES:
        return _consistent_cancel_total(payment, status)
    cancels = payment.get("cancels")
    cancel_status = status in _CANCEL_STATUSES
    if cancels is None:
        return None if cancel_status else 0
    if not isinstance(cancels, list):
        return None
    total = 0
    for item in cancels:
        amount = item.get("cancelAmount") if isinstance(item, dict) else None
        if not isinstance(amount, int) or isinstance(amount, bool):
            return None
        total += amount
    if cancel_status and total <= 0:
        return None
    return total


def toss_state(order_id: str) -> tuple[str, dict | None]:
    """토스 판정. 조회 실패·불명은 lookup_failed. 판정은 interpret_lookup과 PAY-P5A 취소 판정을 그대로 쓴다."""
    try:
        payment = get_payment_by_order(order_id)
    except TossApiError as exc:
        # 거래 없음은 HTTP 404 + NOT_FOUND_PAYMENT일 때만(FIX1 B2). 503 등에 같은 코드가 와도 불명.
        status_code = getattr(exc, "status_code", None)
        if (
            isinstance(status_code, int) and not isinstance(status_code, bool) and status_code == 404
            and interpret_lookup(error_code=exc.code) == "absent"
        ):
            return "absent", None
        return "lookup_failed", None
    except Exception:  # noqa: BLE001 - 전송 오류·JSON 해석 실패는 모두 불명
        return "lookup_failed", None
    if not isinstance(payment, dict):
        return "lookup_failed", None
    echoed = payment.get("orderId")
    # 응답 주문번호가 비어 있지 않고 요청과 같을 때만 판정한다(FIX1 B1).
    if not isinstance(echoed, str) or not echoed or echoed != order_id:
        return "lookup_failed", None
    status = str(payment.get("status") or "")
    if status in _CANCEL_STATUSES:
        return status.lower(), payment
    kind = interpret_lookup(payment=payment)
    if kind in ("approved", "declined"):
        return kind, payment
    return "other", payment


# 원장 상태별로 "맞다"고 보는 토스 판정.
_EXPECTED = {
    "approved": ("approved",),
    "canceled": ("canceled",),
    "partial_canceled": ("partial_canceled",),
    "attempted": ("absent",),
    "unknown": ("absent",),
    "declined": ("absent", "declined"),
    "void": ("absent", "declined"),
}


def judge(row: dict[str, Any], toss: str, payment: dict | None) -> dict[str, Any]:
    ledger_status = _known(row["status"], KNOWN_LEDGER_STATUSES)
    amount_match: bool | None = None
    cancel_match: bool | None = None
    if payment is not None:
        amount_match = _is_amount(payment.get("totalAmount"), int(row["amount_krw"]))
        toss_cancel = _toss_cancel_total(payment)
        cancel_match = None if toss_cancel is None else toss_cancel == int(row["cancel_total_krw"] or 0)
    if toss in ("lookup_failed", "other"):
        verdict = "MISMATCH" if amount_match is False else "UNCHECKED"
    elif amount_match is False:
        verdict = "MISMATCH"
    elif toss not in _EXPECTED.get(ledger_status, ()):
        verdict = "MISMATCH"
    elif payment is not None and cancel_match is None:
        # 취소 누계를 읽지 못한 응답은 match가 될 수 없다(FIX1 B1).
        verdict = "UNCHECKED"
    elif cancel_match is False:
        verdict = "MISMATCH"
    else:
        verdict = "match"
    return {
        "order": mask_order(row["order_id"]),
        "ledger": ledger_status,
        "review_needed": bool(row["review_needed"]),
        "toss": toss,
        "amount_match": amount_match,
        "cancel_match": cancel_match,
        "verdict": verdict,
    }


def reconcile(targets: list[dict[str, Any]], *, interval: float, sleep: Callable[[float], None]) -> dict[str, Any]:
    lines = []
    for index, row in enumerate(targets):
        if index and interval > 0:
            sleep(interval)
        toss, payment = toss_state(str(row["order_id"]))
        lines.append(judge(row, toss, payment))
    mismatch = sum(1 for line in lines if line["verdict"] == "MISMATCH")
    unchecked = sum(1 for line in lines if line["verdict"] == "UNCHECKED")
    review = sum(1 for line in lines if line["review_needed"])
    report: dict[str, Any] = {
        "rows": lines,
        "reconcile_checked": len(lines),
        "reconcile_mismatch": mismatch,
        "reconcile_unchecked": unchecked,
        "reconcile_review_needed": review,
        "ATTENTION": mismatch + unchecked + review,
    }
    if lines and unchecked == len(lines):
        # 한 건도 확인하지 못했다(FIX1 C5). 보고서를 찍은 뒤 종료 2.
        report["INCOMPLETE"] = "all_unchecked"
    return report


# ---------------------------------------------------------------- --since (대체 동작)


def parse_since(raw: str, now: datetime) -> datetime:
    try:
        value = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise Refused("since_invalid") from exc
    if value.tzinfo is None:
        raise Refused("since_needs_timezone")
    if value > aware(now):
        raise Refused("since_in_future")
    return value


def since_ledger(conn: Connection, since: datetime) -> dict[str, Any]:
    total = conn.execute(
        text("SELECT count(*) FROM payment_ledger WHERE attempted_at >= :since OR approved_at >= :since"),
        {"since": since},
    ).scalar()
    rows = conn.execute(
        text(
            """
            SELECT order_id, status, amount_krw, approved_at FROM payment_ledger
            WHERE attempted_at >= :since OR approved_at >= :since
            ORDER BY attempted_at, id LIMIT :lim
            """
        ),
        {"since": since, "lim": LIST_LIMIT_SINCE},
    ).mappings().all()
    return {
        "MANUAL": "toss_transaction_list_unavailable",
        "since": _iso(since),
        "since_ledger_total": int(total),
        "rows": [
            {
                "order": mask_order(row["order_id"]),
                "status": _known(row["status"], KNOWN_LEDGER_STATUSES),
                "amount_krw": int(row["amount_krw"]),
                "approved_at": _iso(row["approved_at"]),
            }
            for row in rows
        ],
    }


# ---------------------------------------------------------------- 출력


def _flat(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "-"
    if isinstance(value, dict):
        return " ".join(f"{k}={_flat(v)}" for k, v in value.items()) or "-"
    if isinstance(value, list):
        return ",".join(_flat(v) for v in value) or "-"
    return str(value)


def render_text(report: dict[str, Any]) -> list[str]:
    """영문 키 + 값. rows 목록은 들여쓴 줄로, ATTENTION은 마지막 줄."""
    lines: list[str] = []
    for key, value in report.items():
        if key in ("ATTENTION", "INCOMPLETE"):
            continue
        if isinstance(value, dict) and isinstance(value.get("rows"), list):
            head = {k: v for k, v in value.items() if k != "rows"}
            lines.append(f"{key}: {_flat(head)}")
            lines.extend(f"  {_flat(row)}" for row in value["rows"])
        elif key == "rows":
            lines.extend(f"  {_flat(row)}" for row in value)
        else:
            lines.append(f"{key}: {_flat(value)}")
    if "ATTENTION" in report:
        lines.append(f"ATTENTION: {report['ATTENTION']}")
    if "INCOMPLETE" in report:
        lines.append(f"INCOMPLETE: {report['INCOMPLETE']}")
    return lines


def _emit(report: dict[str, Any], as_json: bool, out) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=True), file=out)
    else:
        for line in render_text(report):
            print(line, file=out)


def _refuse(reason: str, as_json: bool, out) -> int:
    if as_json:
        print(json.dumps({"REFUSED": reason}), file=out)
    else:
        print(f"REFUSED: {reason}", file=out)
    return EXIT_REFUSED


class _ArgumentError(Exception):
    pass


class _QuietParser(argparse.ArgumentParser):
    """인자 오류를 stderr에 찍지 않고 bad_arguments로만 끝낸다(FIX1 C2)."""

    def error(self, message: str):  # noqa: ARG002 - 원문(인자 값)을 내보내지 않는다
        raise _ArgumentError()

    def exit(self, status: int = 0, message: str | None = None):  # noqa: ARG002
        raise _ArgumentError()


def quiet_http_logs() -> None:
    """주문 조회 주소가 INFO 로그로 나가지 않게 한다(FIX1 C3). toss_client의 필터는 그대로 둔다."""
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        if logger.getEffectiveLevel() < logging.WARNING:
            logger.setLevel(logging.WARNING)


def _parser() -> argparse.ArgumentParser:
    parser = _QuietParser(description="CH2 billing report (read only)", add_help=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reconcile", action="store_true")
    mode.add_argument("--since", default=None)
    parser.add_argument("--days", type=int, default=None)
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    parser.add_argument("--json", action="store_true")
    return parser


def main(
    argv: list[str] | None = None,
    *,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
    out=None,
) -> int:
    guarded = _GuardedOut(out or sys.stdout)
    raw = [str(arg) for arg in (sys.argv[1:] if argv is None else argv)]
    as_json = "--json" in raw
    try:
        return _main(raw, as_json=as_json, now=now, sleep=sleep, out=guarded)
    except Exception as exc:  # noqa: BLE001 - 트레이스백·메시지·인자 원문을 찍지 않는다(FIX1 C2)
        if guarded.started:
            # 이미 쓰기 시작했거나 쓰기가 실패했으면 두 번째 문서를 덧붙이지 않는다(FIX2 C2-F).
            return EXIT_REFUSED
        try:
            return _refuse(f"internal_error type={type(exc).__name__}", as_json, guarded)
        except Exception:  # noqa: BLE001 - 거절문 쓰기 실패도 밖으로 내보내지 않는다
            return EXIT_REFUSED


class _GuardedOut:
    """출력 스트림 감싸개. 한 바이트라도 쓰려 했으면 started(쓰기 실패 포함)."""

    def __init__(self, stream) -> None:
        self._stream = stream
        self.started = False

    def write(self, text: str) -> int:
        self.started = True
        written = self._stream.write(text)
        # 쓴 글자 수를 정수로 돌려줬는데 모자라면 쓰기 실패다(FIX3 C2-1). None은 성공으로 본다.
        if isinstance(written, int) and not isinstance(written, bool) and written < len(text):
            raise OSError("short write")
        return written

    def flush(self) -> None:
        self._stream.flush()


def _main(raw: list[str], *, as_json: bool, now: datetime | None, sleep: Callable[[float], None], out) -> int:
    quiet_http_logs()
    if any(arg.split("=", 1)[0] in _DESTINATION_FLAGS for arg in raw):
        return _refuse("destination_argument", as_json, out)
    try:
        args = _parser().parse_args(raw)
    except _ArgumentError:
        return _refuse("bad_arguments", as_json, out)
    if args.days is not None and (not args.reconcile or not 1 <= args.days <= 3660):
        return _refuse("bad_days", as_json, out)
    if not math.isfinite(args.interval) or args.interval < 0 or args.interval > 10:
        return _refuse("bad_interval", as_json, out)
    current = aware(now) if now is not None else datetime.now(timezone.utc)
    try:
        if args.reconcile:
            if not toss_configured():
                raise Refused("toss_unconfigured")
            days = args.days or DEFAULT_DAYS
            targets = _run_db(lambda conn: reconcile_targets(conn, current, days))
            report = {
                "generated_at": _iso(current), "mode": "reconcile", "days": days,
                **reconcile(targets, interval=args.interval, sleep=sleep),
            }
        elif args.since is not None:
            since = parse_since(args.since, current)
            report = {
                "generated_at": _iso(current), "mode": "since",
                **_run_db(lambda conn: since_ledger(conn, since)),
            }
        else:
            report = _run_db(lambda conn: collect_status(conn, current))
    except Refused as exc:
        return _refuse(exc.reason, as_json, out)
    except SQLAlchemyError as exc:
        # 메시지에는 접속 정보가 실릴 수 있어 종류만 찍는다.
        return _refuse(f"db_error type={type(exc).__name__}", as_json, out)
    _emit(report, as_json, out)
    return EXIT_REFUSED if "INCOMPLETE" in report else EXIT_OK

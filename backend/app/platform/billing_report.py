"""결제 현황 조회(읽기 전용). 설계 PAY-P1 §5 첫 줄·§5.3, PAY-P5B 지시서.

DB에도 토스에도 쓰지 않는다. 접속은 settings.platform_ro_database_url(읽기 전용 역할)만 쓴다.
접속 직후 역할이 읽기 전용·좁은 권한인지 확인하고, 모든 DB 조회는 BEGIN READ ONLY 안에서 하고 ROLLBACK한다.
회원 표와 구독의 빌링키·외부 식별자 열은 읽지 않는다. 출력에는 건수·시각·금액·상태·
내부 구독 번호·가린 주문 표기만 넣는다.

토스는 주문 조회(get_payment_by_order)만 부른다. 거래 목록 조회는 문서로 확정되지 않아(PAY-P5B 0번)
--since는 원장 목록만 찍는 대체 동작이다.
"""

from __future__ import annotations

import argparse
import json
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
OPEN_STATUSES = ("attempted", "unknown")
SETTLED_STATUSES = ("approved", "canceled", "partial_canceled")
LIST_LIMIT_OVERDUE = 20
LIST_LIMIT_LEDGER = 50
LIST_LIMIT_SINCE = 1000
DEFAULT_DAYS = 35
DEFAULT_INTERVAL = 0.2

_DESTINATION_FLAGS = ("--database-url", "--database")
_ORDER = re.compile(r"^ch2-(\d{1,18})-(\d{1,20})-(\d{8})$")
_CODE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_STAMP = re.compile(r"^[0-9T:+\-. Z]{1,40}$")


class Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------- 표기


def mask_order(order_id: object) -> str:
    """ch2-<구독ID>-…-<YYYYMMDD>. 가운데 마이크로초를 가린다. 우리 형식이 아니면 foreign-order."""
    match = _ORDER.match(str(order_id or ""))
    if not match:
        return "foreign-order"
    return f"ch2-{match.group(1)}-…-{match.group(3)}"


def _safe_code(value: object) -> str:
    raw = "" if value is None else str(value)
    return raw if _CODE.match(raw) else "OTHER"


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
    return raw if _STAMP.match(raw) else "invalid"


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


def _counts(rows, keys) -> dict[str, int]:
    out = {key: 0 for key in keys}
    for status, count in rows:
        out[str(status)] = int(count)
    return out


def collect_status(conn: Connection, now: datetime) -> dict[str, Any]:
    now = aware(now)
    today = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    q = lambda sql, **p: conn.execute(text(sql), p)  # noqa: E731

    subs_by_status = _counts(
        q("SELECT status, count(*) FROM subscriptions WHERE source = 'web_toss' GROUP BY status ORDER BY status"),
        SUB_STATUSES,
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
    entitlements_active = {
        str(product): int(count)
        for product, count in q(
            """
            SELECT product, count(*) FROM entitlements
            WHERE active AND (expires_at IS NULL OR expires_at > :now)
            GROUP BY product ORDER BY product
            """,
            now=now,
        )
    }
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
                    "status": str(row["status"]),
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
                    "status": str(row["status"]),
                    "reasons": [_safe_code(reason) for reason in (row["reasons"] or [])],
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


def _toss_cancel_total(payment: dict) -> int | None:
    cancels = payment.get("cancels")
    if cancels is None:
        return 0 if str(payment.get("status") or "") not in _CANCEL_STATUSES else None
    if not isinstance(cancels, list):
        return None
    total = 0
    for item in cancels:
        amount = item.get("cancelAmount") if isinstance(item, dict) else None
        if not isinstance(amount, int) or isinstance(amount, bool):
            return None
        total += amount
    return total


def toss_state(order_id: str) -> tuple[str, dict | None]:
    """토스 판정. 조회 실패·불명은 lookup_failed. 판정은 interpret_lookup과 PAY-P5A 취소 판정을 그대로 쓴다."""
    try:
        payment = get_payment_by_order(order_id)
    except TossApiError as exc:
        return ("absent", None) if interpret_lookup(error_code=exc.code) == "absent" else ("lookup_failed", None)
    except Exception:  # noqa: BLE001 - 전송 오류·JSON 해석 실패는 모두 불명
        return "lookup_failed", None
    if not isinstance(payment, dict):
        return "lookup_failed", None
    echoed = payment.get("orderId")
    if echoed not in (None, "") and str(echoed) != order_id:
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
    ledger_status = str(row["status"])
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
    elif toss in ("canceled", "partial_canceled") and cancel_match is None:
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
    return {
        "rows": lines,
        "reconcile_checked": len(lines),
        "reconcile_mismatch": mismatch,
        "reconcile_unchecked": unchecked,
        "ATTENTION": mismatch + unchecked,
    }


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
                "status": str(row["status"]),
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
        if key == "ATTENTION":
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
    return lines


def _emit(report: dict[str, Any], as_json: bool, out) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False), file=out)
    else:
        for line in render_text(report):
            print(line, file=out)


def _refuse(reason: str, as_json: bool, out) -> int:
    if as_json:
        print(json.dumps({"REFUSED": reason}), file=out)
    else:
        print(f"REFUSED: {reason}", file=out)
    return EXIT_REFUSED


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CH2 billing report (read only)")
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
    out = out or sys.stdout
    raw = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in raw
    if any(arg.split("=", 1)[0] in _DESTINATION_FLAGS for arg in raw):
        return _refuse("destination_argument", as_json, out)
    try:
        args = _parser().parse_args(raw)
    except SystemExit:
        return _refuse("bad_arguments", as_json, out)
    if args.days is not None and (not args.reconcile or not 1 <= args.days <= 3660):
        return _refuse("bad_days", as_json, out)
    if args.interval < 0 or args.interval > 10:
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
    return EXIT_OK

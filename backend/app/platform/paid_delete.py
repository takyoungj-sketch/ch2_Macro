"""결제 개시 뒤의 계정 삭제(PAY-P6A): 청구 끊기(stop)와 삭제(delete).

지시서 reports/20261217_PAY-P6A_구현지시서_v1.md. 설계 tasks/PAY-P6/DESIGN_v1.md.

- 결제가 열려 있어도, 일시정지여도 돈다(일시정지 조건은 --reapply에만 있다).
- 잠금 순서는 갱신·웹훅·환불 명령과 같다: 구독 잠금(advisory, 번호 오름차순) → 회원 행.
- 무료 삭제(U5)의 도우미(free_delete)를 그대로 가져다 쓴다. U5의 판정·삭제 함수(_block_reason·_commit_delete)는
  결제 일시정지와 결제 흔적을 거절 조건으로 품고 있어 그대로 부를 수 없다. 그 두 조건만 빼고 같은 순서로 짠다.
- payment_ledger는 읽기만 한다.
- 결과에 이메일·이름·빌링키·고객키·전체 주문번호·게시판 본문을 넣지 않는다.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

from app.config import settings
from app.platform import free_delete as fd
from app.platform import web_subscription as ws
from app.platform.billing_period import KST, aware
from app.platform.db import _normalize_url
from app.platform.toss_client import TossApiError, log_code, order_label, toss_configured

COMMANDS = ("stop", "delete", "release-stuck")
LIVE = ("active", "pending")
OPEN_STATUSES = ("attempted", "unknown")
PAID_STATUSES = ("approved", "partial_canceled")
_HAS_KEY = "(toss_billing_key IS NOT NULL AND toss_billing_key <> '')"
_LOCK_TIMEOUT = "3s"
# --leave-open-ledger가 거절하는 "방금 시도한 결제"의 폭. 승인 호출 60초·조회 30초 제한보다 넉넉히.
OPEN_RECENT = timedelta(minutes=10)
_BUSY_CODES = frozenset({"55P03", "40P01"})
# 키 지문의 HMAC 비밀값. 서버에 이미 있는 세션 토큰 서명값(SECRET_KEY)을 쓴다. 새 설정값은 만들지 않는다.
FP_SECRET_NAME = "SECRET_KEY"
_FP_DEFAULTS = frozenset({"", "change_me"})


class Refused(Exception):
    def __init__(self, reason: str, **extra: Any) -> None:
        self.reason = reason
        self.extra = extra
        super().__init__(reason)


# ---------------------------------------------------------------- 공통

def _step(name: str) -> None:
    """반영 도중의 단계 표시. 시험이 실패를 넣는 자리다. 운영에서는 아무 일도 하지 않는다."""


def _destination() -> tuple[str, str]:
    """접속 주소와 확인 문구 머리말. 시험 주소는 서버 트리에서 거절한다(billing_refund와 같다)."""
    test_url = os.environ.get("U5_TEST_DATABASE_URL", "").strip()
    if test_url:
        if fd.on_server():
            raise Refused("test_url_on_server")
        return test_url, "TEST "
    url = (settings.platform_database_url or "").strip()
    if not url:
        raise Refused("database_unconfigured")
    return url, ""


def _fp_secret() -> bytes | None:
    value = str(getattr(settings, "secret_key", "") or "")
    if value.strip() in _FP_DEFAULTS:
        return None
    return value.encode("utf-8")


def key_fp(billing_key: str, secret: bytes | None = None) -> str:
    """빌링키 지문: 서버 비밀값으로 만든 HMAC-SHA256의 앞 12자. 키 원문은 어디에도 내지 않는다."""
    secret = secret if secret is not None else _fp_secret()
    if secret is None:
        raise Refused("fp_secret_unset")
    return hmac.new(secret, billing_key.encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def _sha12(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:12]


def _iso(value) -> str | None:
    return None if value is None else aware(value).astimezone(KST).isoformat()


def _check_phrase(confirm: str, current: str, marker: str) -> None:
    """확인 문구 대조. 회원·접수·라벨·DB·선택이 다르면 confirm_mismatch, 지문만 다르면 state_changed."""
    if confirm == current:
        return
    head, _, tail = current.partition(marker)
    suffix = tail[12:]
    got_head, found, got_tail = confirm.partition(marker)
    if not found or got_head != head or got_tail[12:] != suffix or len(got_tail) != len(tail):
        raise Refused("confirm_mismatch")
    raise Refused("state_changed")


def _busy(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "pgcode", None) in _BUSY_CODES


def _acquire(engine: Engine, ids: list[int]) -> list[tuple[int, Any]] | None:
    """구독 잠금을 번호 오름차순으로 잡는다. 하나라도 못 잡으면 잡은 것을 풀고 None."""
    held: list[tuple[int, Any]] = []
    for sid in sorted(set(ids)):
        lock = ws._acquire_billing_lock(engine, sid)
        if lock is None:
            _release(held)
            return None
        held.append((sid, lock))
    return held


def _release(held: list[tuple[int, Any]]) -> None:
    for sid, lock in reversed(held):
        ws._release_billing_lock(lock, sid)


# ---------------------------------------------------------------- 읽기

def _subs(conn: Connection, user_id: int, *, lock: bool = False) -> list[dict[str, Any]]:
    """그 회원의 구독 전부. 키 값은 꺼내지 않는다."""
    rows = conn.execute(
        text(
            f"""
            SELECT id, source, status, cancel_at_period_end, {_HAS_KEY} AS has_key
            FROM subscriptions WHERE user_id = :uid ORDER BY id
            {"FOR UPDATE" if lock else ""}
            """
        ),
        {"uid": user_id},
    ).mappings().all()
    return [dict(row) for row in rows]


def _stop_targets(subs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """ⓐ 살아 있는 web_toss 구독, ⓑ 상태와 상관없이 키가 든 web_toss 구독."""
    return [s for s in subs if s["source"] == "web_toss" and (s["status"] in LIVE or s["has_key"])]


def _sub_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "sub": int(row["id"]), "status": row["status"],
        "cancel_at_period_end": bool(row["cancel_at_period_end"]), "has_key": bool(row["has_key"]),
    }


def _sub_line(row: dict[str, Any]) -> str:
    return "|".join([
        "sub", str(row["id"]), str(row["source"]), str(row["status"]),
        str(bool(row["cancel_at_period_end"])), str(bool(row["has_key"])),
    ])


def _keys(conn: Connection, ids: list[int]) -> dict[int, str]:
    """구독 번호 → 빌링키. 이 모듈 안에서만 쓴다."""
    if not ids:
        return {}
    rows = conn.execute(
        text(f"SELECT id, toss_billing_key FROM subscriptions WHERE id IN :ids AND {_HAS_KEY}")
        .bindparams(bindparam("ids", expanding=True)),
        {"ids": ids},
    ).all()
    return {int(row[0]): str(row[1]) for row in rows}


def _shared_key(conn: Connection, user_id: int) -> bool:
    """그 회원의 키를 다른 회원의 구독이 쓰는가. 키 값은 SQL 밖으로 꺼내지 않는다."""
    return bool(conn.execute(
        text(
            """
            SELECT EXISTS (
                SELECT 1 FROM subscriptions s
                JOIN subscriptions o ON o.toss_billing_key = s.toss_billing_key AND o.user_id <> s.user_id
                WHERE s.user_id = :uid AND s.toss_billing_key IS NOT NULL AND s.toss_billing_key <> ''
            )
            """
        ),
        {"uid": user_id},
    ).scalar())


def _ledger(conn: Connection, user_id: int) -> list[dict[str, Any]]:
    """그 회원의 원장 행. 읽기만 한다."""
    rows = conn.execute(
        text(
            """
            SELECT order_id, status, review_needed, amount_krw, cancel_total_krw, period_start, period_end,
                   GREATEST(attempted_at, updated_at, last_checked_at) AS last_touched
            FROM payment_ledger WHERE user_id = :uid ORDER BY id
            """
        ),
        {"uid": user_id},
    ).mappings().all()
    return [dict(row) for row in rows]


def _ledger_snapshot(conn: Connection, user_id: int) -> str:
    """원장 행 전체(모든 열)의 지문. 반영 전후가 같아야 한다."""
    rows = conn.execute(
        text("SELECT to_jsonb(l)::text FROM payment_ledger l WHERE user_id = :uid ORDER BY id"), {"uid": user_id}
    ).scalars().all()
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def _is_open(row: dict[str, Any]) -> bool:
    return row["status"] in OPEN_STATUSES or bool(row["review_needed"])


def _ledger_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    for row in rows:
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
    return {
        "rows": len(rows),
        "by_status": dict(sorted(by_status.items())),
        "cancel_total_krw": sum(int(row["cancel_total_krw"] or 0) for row in rows),
        "open": sum(1 for row in rows if _is_open(row)),
    }


def _pay_fp(subs: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    """결제 지문: 구독(번호·출처·상태·해지 예약·키 유무)과 원장 요약(행 수·상태별 건수·취소 누계·열린 건수)."""
    lines = ["pay-fp-v1"] + [_sub_line(s) for s in subs]
    lines.append(f"ledger|{summary['rows']}|{summary['cancel_total_krw']}|{summary['open']}")
    lines += [f"status|{k}|{v}" for k, v in summary["by_status"].items()]
    return _sha12(lines)


# ---------------------------------------------------------------- 일할 참고값

def _kst_date(value) -> date:
    return aware(value).astimezone(KST).date()


def this_period(rows: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """지금 시각이 이용기간 안에 있는 approved·partial_canceled 행."""
    now = aware(now)
    found = []
    for row in rows:
        start, end = row["period_start"], row["period_end"]
        if row["status"] not in PAID_STATUSES or start is None or end is None:
            continue
        if aware(start) <= now < aware(end):
            found.append(row)
    return found


def refund_hint(row: dict[str, Any] | None, refund_from: date) -> dict[str, Any] | None:
    """min(결제액 − 취소액, ceil(결제액 × 남은 일수 ÷ 전체 일수)). 날짜는 KST. 참고값이다."""
    if row is None:
        return None
    start, end = _kst_date(row["period_start"]), _kst_date(row["period_end"])
    days_total = (end - start).days
    if days_total <= 0:
        return None
    if refund_from < start or refund_from > end:
        return None  # 기준일이 이용기간 밖이면 참고값을 내지 않는다(환불액은 T가 정한다)
    days_left = (end - refund_from).days
    paid = int(row["amount_krw"])
    canceled = int(row["cancel_total_krw"] or 0)
    prorated = -(-paid * days_left // days_total)
    return {
        "order": order_label(row["order_id"]),
        "refund_from": refund_from.isoformat(),
        "days_total": days_total,
        "days_left": days_left,
        "hint_krw": max(0, min(paid - canceled, prorated)),
    }


def _period_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "order": order_label(row["order_id"]),
        "paid_krw": int(row["amount_krw"]),
        "canceled_krw": int(row["cancel_total_krw"] or 0),
        "period_start": _iso(row["period_start"]),
        "period_end": _iso(row["period_end"]),
    }


# ---------------------------------------------------------------- 진입

def run(
    command: str, *, user: int, receipt: str, label: str, machine_id_file: str, apply: bool = False,
    confirm: str | None = None, post_fp: str = "", comment_fp: str = "", leave_open: bool = False,
    reapply: bool = False, expect: dict[int, str] | None = None, refund_from: date | None = None,
    now: datetime | None = None, release: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """명령 하나. 예외를 밖으로 올리지 않는다.

    release는 release-stuck에만: {"started_at": 서비스 시작 시각(못 읽었으면 None), "operator", "reason"}.
    """
    state = {"committed": False}
    try:
        return _run(command, user, receipt, label, machine_id_file, apply, confirm, post_fp, comment_fp,
                    leave_open, reapply, expect, refund_from, now, state, release)
    except Refused as exc:
        return {"ok": False, "command": command, "committed": state["committed"], "reason": exc.reason, **exc.extra}
    except Exception as exc:  # noqa: BLE001 - 메시지에 접속 정보·값이 실릴 수 있어 종류만 남긴다
        body = {"ok": False, "command": command, "reason": f"internal_error type={type(exc).__name__}"}
        if state["committed"] is not None:
            body["committed"] = state["committed"]
        return body


def _run(command, user, receipt, label, machine_id_file, apply, confirm, post_fp, comment_fp, leave_open,
         reapply, expect, refund_from, now, state, release=None) -> dict[str, Any]:
    if command not in COMMANDS:
        raise Refused("bad_arguments")
    if command != "delete" and (leave_open or reapply or expect or post_fp or comment_fp or refund_from):
        raise Refused("bad_arguments")
    if (command == "release-stuck") != (release is not None):
        raise Refused("bad_arguments")
    if expect and not reapply:
        raise Refused("bad_arguments")
    if confirm is not None and not apply:
        raise Refused("bad_arguments")
    if apply and not confirm:
        raise Refused("confirm_required")
    url, prefix = _destination()
    if apply and not confirm.startswith(prefix):
        raise Refused("test_phrase_required")
    server_id = fd.machine_hash12(machine_id_file)
    if server_id is None:
        raise Refused("machine_id_unreadable")
    if release is not None and release.get("started_at") is None:
        raise Refused("service_start_unreadable")
    now = aware(now or datetime.now(timezone.utc))
    # 오류 메시지에 바인드값(빌링키)이 실리지 않게 한다.
    engine = create_engine(_normalize_url(url), hide_parameters=True)
    try:
        with engine.connect() as conn:
            database = str(conn.execute(text("SELECT current_database()")).scalar())
        base = {
            "ok": True, "command": command, "committed": False, "reason": "ready",
            "user_id": user, "receipt": receipt, "label": label, "database": database, "server_id": server_id,
        }
        if command == "stop":
            return _stop(engine, base, prefix, apply, confirm, state)
        if command == "release-stuck":
            return _release_stuck(engine, base, prefix, apply, confirm, release, now, state)
        options = {
            "post_fp": post_fp, "comment_fp": comment_fp, "leave_open": leave_open, "reapply": reapply,
            "expect": dict(expect or {}), "refund_from": refund_from or now.astimezone(KST).date(), "now": now,
        }
        return _delete(engine, base, prefix, apply, confirm, options, state)
    finally:
        engine.dispose()


# ---------------------------------------------------------------- stop

def _stop_phrase(prefix: str, base: dict[str, Any], targets: list[dict[str, Any]]) -> str:
    fp = _sha12(["stop-fp-v1"] + [_sub_line(s) for s in targets])
    return f"{prefix}청구중단 {base['receipt']} {base['user_id']} {base['label']} {base['database']} 구독{fp}"


def _distinct_keys(conn: Connection, ids: list[int]) -> int:
    if not ids:
        return 0
    return int(conn.execute(
        text(f"SELECT count(DISTINCT toss_billing_key) FROM subscriptions WHERE id IN :ids AND {_HAS_KEY}")
        .bindparams(bindparam("ids", expanding=True)),
        {"ids": ids},
    ).scalar() or 0)


def _stop(engine: Engine, base: dict[str, Any], prefix: str, apply: bool, confirm: str | None,
          state: dict) -> dict[str, Any]:
    uid = int(base["user_id"])
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        targets = _stop_targets(_subs(conn, uid))
        calls = _distinct_keys(conn, [int(t["id"]) for t in targets if t["has_key"]])
        shared = _shared_key(conn, uid)
    body = {
        **base, "targets": [_sub_view(t) for t in targets], "toss_calls": calls,
        "confirm": _stop_phrase(prefix, base, targets),
    }
    if shared:
        raise Refused("key_shared", targets=body["targets"])
    if not targets:
        return {**body, "reason": "nothing_to_stop", "confirm": None}
    if not apply:
        return body
    if calls and not toss_configured():
        raise Refused("toss_unconfigured")
    secret = _fp_secret()
    if calls and secret is None:
        raise Refused("fp_secret_unset")
    held = _acquire(engine, [int(t["id"]) for t in targets])
    if held is None:
        raise Refused("busy")
    try:
        return _stop_locked(engine, base, prefix, confirm, held, secret, state)
    finally:
        _release(held)


def _stop_locked(engine, base, prefix, confirm, held, secret, state) -> dict[str, Any]:
    uid = int(base["user_id"])
    locked_ids = {sid for sid, _ in held}
    with engine.connect() as conn:
        try:
            conn.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
            conn.execute(text("SELECT id FROM users WHERE id = :uid FOR UPDATE"), {"uid": uid})
            targets = _stop_targets(_subs(conn, uid, lock=True))
            _check_phrase(confirm, _stop_phrase(prefix, base, targets), " 구독")
            if {int(t["id"]) for t in targets} != locked_ids:
                raise Refused("state_changed")
            if _shared_key(conn, uid):
                raise Refused("key_shared")
            to_cancel = [int(t["id"]) for t in targets if t["status"] in LIVE and not t["cancel_at_period_end"]]
            if to_cancel:
                done = conn.execute(
                    text(
                        """
                        UPDATE subscriptions SET cancel_at_period_end = TRUE, updated_at = now()
                        WHERE id IN :ids AND user_id = :uid AND source = 'web_toss'
                          AND status IN ('active', 'pending') AND cancel_at_period_end = FALSE
                        """
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": to_cancel, "uid": uid},
                )
                if done.rowcount != len(to_cancel):
                    raise Refused("state_changed")
            keys = _keys(conn, [int(t["id"]) for t in targets if t["has_key"]])
        except DBAPIError as exc:
            if _busy(exc):
                raise Refused("busy") from None
            raise
        # 해지 예약은 토스 호출 전에 커밋한다.
        state["committed"] = None
        conn.commit()
        state["committed"] = bool(to_cancel)
    _step("stop_committed")
    results = {int(t["id"]): {"sub": int(t["id"]), "result": "none"} for t in targets}
    by_key: dict[str, list[int]] = {}
    for sid, key in sorted(keys.items()):
        by_key.setdefault(key, []).append(sid)
    for key, sids in by_key.items():
        outcome = _call_delete(key)
        if outcome["result"] != "removed":
            for sid in sids:
                results[sid] = {"sub": sid, **outcome}
            continue
        fp = key_fp(key, secret)
        for sid in sids:
            if _clear_key(engine, sid, key):
                state["committed"] = True
                results[sid] = {"sub": sid, "result": "removed", "key_fp": fp}
            else:
                results[sid] = {"sub": sid, "result": "clear_failed"}
    rows = [results[sid] for sid in sorted(results)]
    bad = [r for r in rows if r["result"] in ("failed", "unknown", "clear_failed")]
    return {
        **base, "ok": not bad, "committed": bool(state["committed"]),
        "reason": "key_not_removed" if bad else "stopped",
        "canceled": len(to_cancel), "toss_calls": len(by_key), "results": rows,
    }


def _call_delete(key: str) -> dict[str, Any]:
    """토스 키 삭제 한 번. 다시 부르지 않는다. 키 값은 결과에 넣지 않는다."""
    try:
        ws.delete_billing_key(key)
    except TossApiError as exc:
        return {"result": "failed", "status": int(exc.status_code), "code": log_code(exc.code)}
    except Exception as exc:  # noqa: BLE001 - 시간 초과·연결 끊김 등 답을 못 받은 것은 모두 불명
        return {"result": "unknown", "type": type(exc).__name__}
    return {"result": "removed"}


def _clear_key(engine: Engine, sid: int, key: str) -> bool:
    """토스가 지운 키만 DB에서 비운다. 실패하면 False(키는 DB에 남는다)."""
    try:
        with engine.begin() as conn:
            _step("clear_key")
            done = conn.execute(
                text(
                    """
                    UPDATE subscriptions SET toss_billing_key = NULL, updated_at = now()
                    WHERE id = :sid AND toss_billing_key = :bk
                    """
                ),
                {"sid": sid, "bk": key},
            )
            if done.rowcount != 1:
                raise Refused("clear_mismatch")
        return True
    except Exception:  # noqa: BLE001 - 결과는 clear_failed로 알린다
        return False


# ---------------------------------------------------------------- delete

def _delete_phrase(prefix: str, base: dict[str, Any], pay_fp: str, options: dict[str, Any]) -> str:
    phrase = f"{prefix}삭제 {base['receipt']} {base['user_id']} {base['label']} {base['database']} 결제{pay_fp}"
    if options["leave_open"]:
        phrase += " 원장남김"
    if options["reapply"]:
        phrase += " 재적용"
    return phrase


def _read_delete(conn: Connection, uid: int, options: dict[str, Any]) -> dict[str, Any]:
    info = fd.preview(conn, uid, now=options["now"])
    subs = _subs(conn, uid)
    ledger = _ledger(conn, uid)
    summary = _ledger_summary(ledger)
    keys = _keys(conn, [int(s["id"]) for s in subs if s["has_key"]]) if options["reapply"] else {}
    return {"info": info, "subs": subs, "ledger": ledger, "summary": summary, "keys": keys,
            "pay_fp": _pay_fp(subs, summary), "shared": _shared_key(conn, uid),
            "foreign_ent": _foreign_entitlements(conn, uid)}


def _foreign_entitlements(conn: Connection, uid: int) -> int:
    """그 회원의 구독을 source_sub로 가리키는 다른 회원의 이용권 수(구독을 지우면 ON DELETE SET NULL로 바뀐다)."""
    return int(conn.execute(
        text(
            """
            SELECT count(*) FROM entitlements e
            JOIN subscriptions s ON s.id = e.source_sub
            WHERE s.user_id = :uid AND e.user_id <> :uid
            """
        ),
        {"uid": uid},
    ).scalar() or 0)


def _open_too_recent(rows: list[dict[str, Any]], now: datetime) -> bool:
    """열린 attempted·unknown 행 가운데 마지막 손댄 시각(시도·갱신·조회)이 10분 안인 것이 있는가."""
    cutoff = aware(now) - OPEN_RECENT
    return any(
        row["status"] in OPEN_STATUSES and row["last_touched"] is not None and aware(row["last_touched"]) > cutoff
        for row in rows
    )


def _blocks(conn: Connection, uid: int, seen: dict[str, Any], options: dict[str, Any], *,
            check_board: bool) -> list[str]:
    """거절 사유 전부(앞에서부터 U5의 순서). U5의 billing_not_paused·payment_trace 자리에 결제 사유가 온다."""
    info = seen["info"]
    user = info["user"]
    if user is None:
        return ["absent"]
    if int(user["id"]) == 0 or user["role"] == "admin" or user["provider"] == "email":
        return ["refused_account"]
    if user["provider"] == "deleted":
        return ["substitute_account"]
    found: list[str] = []
    if options["reapply"] and ws.billing_gate(options["now"]) != "paused":
        found.append("billing_not_paused")
    if any(s["source"] != "web_toss" for s in seen["subs"]):
        found.append("foreign_subscription")
    if seen["foreign_ent"]:
        found.append("foreign_entitlement")
    if seen["shared"]:
        found.append("key_shared")
    if options["reapply"]:
        if _reapply_mismatch(seen, options):
            found.append("reapply_mismatch")
    else:
        if any(s["has_key"] for s in seen["subs"]):
            found.append("key_left")
        if any(s["status"] in LIVE and not s["cancel_at_period_end"] for s in seen["subs"]):
            found.append("subscription_live")
    if seen["summary"]["open"] and not options["leave_open"]:
        found.append("payment_open")
    elif options["leave_open"] and _open_too_recent(seen["ledger"], options["now"]):
        found.append("open_too_recent")
    if info["in_progress"]:
        found.append("in_progress")
    if info["today"]:
        found.append("used_today")
    board = info["board"]
    if check_board and (options["post_fp"] != board["post_fp"] or options["comment_fp"] != board["comment_fp"]):
        found.append("board_mismatch")
    if board["post_ids"] or board["comment_ids"]:
        substitute = conn.execute(text(
            "SELECT id FROM users WHERE provider='deleted' AND provider_sub='ch2-deleted-user'"
        )).first()
        if substitute is None:
            found.append("substitute_missing")
    if not fd._ops_events_set_null(conn):
        found.append("ops_events_fk")
    return found


def _reapply_mismatch(seen: dict[str, Any], options: dict[str, Any]) -> bool:
    """키가 든 구독 전부가 --expect에 있고 지금 키의 지문이 같아야 한다. --expect가 없으면 키가 없어야 한다."""
    expect = options["expect"]
    keys = seen["keys"]
    if keys and _fp_secret() is None:
        return True
    for sid, key in keys.items():
        want = expect.get(sid)
        if want is None or not hmac.compare_digest(want, key_fp(key)):
            return True
    return False


def _delete_body(base, seen, options, blocks, phrase) -> dict[str, Any]:
    info = seen["info"]
    current = this_period(seen["ledger"], options["now"])
    latest = max(current, key=lambda r: aware(r["period_start"])) if current else None
    body = {
        **base,
        "ok": not blocks, "reason": blocks[0] if blocks else "ready", "blocks": blocks,
        "subscriptions": [_sub_view(s) for s in seen["subs"]],
        "ledger": seen["summary"],
        "this_period": [_period_view(r) for r in current],
        "refund_hint": refund_hint(latest, options["refund_from"]),
        "counts": {
            "subscriptions": len(seen["subs"]),
            "in_progress": info["in_progress"], "today": info["today"],
            "posts": len(info["board"]["post_ids"]), "comments": len(info["board"]["comment_ids"]),
            "entitlements": info["entitlements"], "requests": info["requests"],
        },
        "post_fp": info["board"]["post_fp"], "comment_fp": info["board"]["comment_fp"],
        "confirm": phrase,
    }
    if options["leave_open"]:
        body["open_ledger_left"] = seen["summary"]["open"]
    return body


def _delete(engine: Engine, base: dict[str, Any], prefix: str, apply: bool, confirm: str | None,
            options: dict[str, Any], state: dict) -> dict[str, Any]:
    uid = int(base["user_id"])
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        seen = _read_delete(conn, uid, options)
        # 미리보기에서는 게시판 지문을 넘겼을 때만 대조한다(지문은 이 미리보기가 준다). 반영은 언제나 대조한다.
        check_board = apply or bool(options["post_fp"] or options["comment_fp"])
        blocks = _blocks(conn, uid, seen, options, check_board=check_board)
    phrase = _delete_phrase(prefix, base, seen["pay_fp"], options)
    if not apply:
        return _delete_body(base, seen, options, blocks, phrase)
    # 반영: 문구 대조와 거절 판정은 잠금을 잡은 뒤 다시 읽어서 한다.
    held = _acquire(engine, [int(s["id"]) for s in seen["subs"]])
    if held is None:
        raise Refused("busy")
    try:
        return _delete_locked(engine, base, prefix, confirm, options, held, state)
    finally:
        _release(held)


def _delete_locked(engine, base, prefix, confirm, options, held, state) -> dict[str, Any]:
    uid = int(base["user_id"])
    with engine.connect() as conn:
        try:
            conn.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
            conn.execute(text("SELECT id FROM users WHERE id=:id FOR UPDATE"), {"id": uid})
            conn.execute(text("SELECT user_id FROM ai_allowance_accounts WHERE user_id=:id FOR UPDATE"), {"id": uid})
            locked = _subs(conn, uid, lock=True)
            ledger_before = _ledger_snapshot(conn, uid)
            seen = _read_delete(conn, uid, options)
            _check_phrase(confirm, _delete_phrase(prefix, base, seen["pay_fp"], options), " 결제")
            if {int(s["id"]) for s in locked} != {sid for sid, _ in held}:
                raise Refused("state_changed")
            blocks = _blocks(conn, uid, seen, options, check_board=True)
            if blocks:
                raise Refused(blocks[0])
            removed = _remove(conn, uid, seen, options)
            if _ledger_snapshot(conn, uid) != ledger_before:
                raise fd.DeleteAbort("ledger_changed")
        except fd.DeleteAbort as exc:
            raise Refused(exc.reason) from None
        except DBAPIError as exc:
            if _busy(exc):
                raise Refused("busy") from None
            raise
        state["committed"] = None
        conn.commit()
        state["committed"] = True
    body = _delete_body(base, seen, options, [], None)
    body.update(reason="deleted", committed=True, removed=removed["removed"], counts=removed["left"])
    if options["leave_open"]:
        body["open_ledger_left"] = seen["summary"]["open"]
    return body


def _remove(conn: Connection, uid: int, seen: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    """U5와 같은 삭제(AI 기록 → 게시판 옮기기 → 이용권) → 구독 전부 → 회원. 표마다 잠근 뒤 대상 수 = 삭제 수."""
    info = seen["info"]
    parents = [row[0] for row in conn.execute(
        text("SELECT id FROM ai_allowance_requests WHERE user_id=:id"), {"id": uid}
    ).all()]
    child_ids = []
    for parent in parents:
        child_ids += [row[0] for row in conn.execute(
            text("SELECT id FROM ai_allowance_requests WHERE key = :key AND user_id = 0"),
            {"key": f"fn-daily:{parent}"},
        ).all()]
    request_ids = parents + child_ids
    if child_ids:
        conn.execute(text("SELECT user_id FROM ai_allowance_accounts WHERE user_id=0 FOR UPDATE"))
    fd._delete_in(conn, "ai_allowance_results", "request_id", request_ids)
    fd._delete_in(conn, "ai_provider_calls", "request_id", request_ids)
    fd._delete_in(conn, "ai_allowance_adjustments", "request_id", request_ids)
    fd._delete_in(conn, "ai_allowance_requests", "id", request_ids)
    fd._delete_eq(conn, "ai_allowances", uid)
    fd._delete_eq(conn, "ai_allowance_accounts", uid)
    board = info["board"]
    if board["post_ids"] or board["comment_ids"]:
        substitute = conn.execute(text(
            "SELECT id FROM users WHERE provider='deleted' AND provider_sub='ch2-deleted-user'"
        )).scalar()
        for table, ids in (("posts", board["post_ids"]), ("comments", board["comment_ids"])):
            moved = conn.execute(
                text(f"UPDATE {table} SET user_id=:sub WHERE user_id=:id"), {"sub": substitute, "id": uid}
            )
            if moved.rowcount != len(ids):
                raise fd.DeleteAbort("count_mismatch")
    fd._delete_eq(conn, "entitlements", uid)
    _step("entitlements_deleted")
    if _foreign_entitlements(conn, uid):
        # 다른 회원의 이용권이 이 회원의 구독을 가리킨다. 지우면 남의 행이 조용히 바뀐다.
        raise fd.DeleteAbort("count_mismatch")
    if options["reapply"] and seen["subs"]:
        # 복원 재적용: 토스 호출 없이 키를 비우고 해지 예약을 켠 뒤 지운다(지문은 위에서 확인했다).
        cleared = conn.execute(
            text(
                """
                UPDATE subscriptions SET toss_billing_key = NULL, cancel_at_period_end = TRUE, updated_at = now()
                WHERE user_id = :id
                """
            ),
            {"id": uid},
        )
        if cleared.rowcount != len(seen["subs"]):
            raise fd.DeleteAbort("count_mismatch")
    fd._delete_eq(conn, "subscriptions", uid)
    _step("subscriptions_deleted")
    gone = conn.execute(text("DELETE FROM users WHERE id=:id"), {"id": uid})
    if gone.rowcount != 1:
        raise fd.DeleteAbort("count_mismatch")
    _step("user_deleted")
    left = {
        "users": fd._count(conn, "SELECT count(*) FROM users WHERE id=:id", {"id": uid}),
        "posts": fd._count(conn, "SELECT count(*) FROM posts WHERE user_id=:id", {"id": uid}),
        "comments": fd._count(conn, "SELECT count(*) FROM comments WHERE user_id=:id", {"id": uid}),
        "entitlements": fd._count(conn, "SELECT count(*) FROM entitlements WHERE user_id=:id", {"id": uid}),
        "subscriptions": fd._count(conn, "SELECT count(*) FROM subscriptions WHERE user_id=:id", {"id": uid}),
        "requests": fd._count(conn, "SELECT count(*) FROM ai_allowance_requests WHERE user_id=:id", {"id": uid}),
        "accounts": fd._count(conn, "SELECT count(*) FROM ai_allowance_accounts WHERE user_id=:id", {"id": uid}),
    }
    if any(left.values()):
        raise fd.DeleteAbort("residual")
    return {
        "removed": {
            "requests": len(request_ids), "posts": len(board["post_ids"]), "comments": len(board["comment_ids"]),
            "entitlements": info["entitlements"], "subscriptions": len(seen["subs"]),
        },
        "left": left,
    }


# ---------------------------------------------------------------- release-stuck

def _release_phrase(prefix: str, base: dict[str, Any], ids: list[str]) -> str:
    fp = _sha12(["release-fp-v1"] + sorted(ids))
    return f"{prefix}예약풀기 {base['receipt']} {base['user_id']} {base['label']} {base['database']} 요청{fp}"


def _release_stuck(engine: Engine, base: dict[str, Any], prefix: str, apply: bool, confirm: str | None,
                   release: dict[str, Any], now: datetime, state: dict) -> dict[str, Any]:
    """멈춘 AI 예약 풀기. 결제 쪽(구독·원장·토스)은 읽지도 쓰지도 않는다. 일시정지 조건 없음.

    대상은 free_delete.stuck_requests 그대로(서비스 시작 전에 만들어졌고 30분이 지난 reserved),
    푸는 것은 app.ai.allowances.release_abandoned 그대로다. 출력은 건수만.
    """
    uid = int(base["user_id"])
    started = release["started_at"]
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        ids = fd.stuck_requests(conn, uid, started, now=now)
    body = {**base, "count": len(ids), "confirm": _release_phrase(prefix, base, ids)}
    if not ids:
        return {**body, "reason": "nothing_to_release", "confirm": None}
    if not apply:
        return body
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        again = fd.stuck_requests(conn, uid, started, now=now)
    _check_phrase(confirm, _release_phrase(prefix, base, again), " 요청")
    from app.ai.allowances import release_abandoned  # AI 쪽 함수. 부를 때 가져온다

    released = 0
    for request_id in again:
        try:
            release_abandoned(engine, request_id, release["operator"], release["reason"])
        except ValueError:
            # 그사이 끝났거나 30분이 안 된 것으로 바뀌었다. 앞의 것은 이미 풀렸다.
            state["committed"] = released > 0
            raise Refused("state_changed", released=released) from None
        released += 1
        state["committed"] = True
    return {**body, "reason": "released", "committed": True, "released": released, "confirm": None}

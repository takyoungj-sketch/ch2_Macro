"""운영자용 구독 쓰기 도구(PAY-S3D1): 해지 예약 걸기와 남은 빌링키 지우기.

미리보기가 준 확인 문구를 그대로 받아야 반영한다. 읽고 쓰는 표는 subscriptions 하나다.
주문 하나를 다루는 환불 명령(ORDER)의 본체는 billing_refund_orders에 있고 여기서는 넘겨주기만 한다.
이메일·고객키·빌링키·회원 ID는 결과에 넣지 않는다.
"""

from __future__ import annotations

import hashlib
import os
from typing import Any

from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import settings
from app.platform import free_delete
from app.platform import web_subscription as ws
from app.platform.billing_period import KST
from app.platform.db import _normalize_url
from app.platform.toss_client import toss_configured

COMMANDS = ("block", "block-all", "leftover-keys", "drop-key", "refund-hold", "refund-apply", "review-off",
            "attempt-settle")
SINGLE = frozenset({"block", "drop-key"})
ORDER = frozenset({"refund-hold", "refund-apply", "review-off", "attempt-settle"})
WHYS = ("no-refund", "late-signal")  # review-off의 이유
_LOCK_TIMEOUT = "3s"  # block·block-all이 행 잠금·표 잠금을 기다리는 상한
_BUSY_CODES = frozenset({"55P03", "40P01"})  # 잠금 상한을 넘김, 교착으로 끊김. 둘 다 전부 되돌아간다

_HAS_KEY = "(toss_billing_key IS NOT NULL AND toss_billing_key <> '')"
# 명령별 대상 조건. 반영 UPDATE의 WHERE에도 같은 조건을 다시 넣는다.
_WHERE = {
    "block": f"source = 'web_toss' AND (status = 'active' OR (status = 'pending' AND {_HAS_KEY}))",
    "block-all": (
        f"source = 'web_toss' AND status IN ('active', 'pending') AND {_HAS_KEY}"
        " AND cancel_at_period_end = FALSE"
    ),
    "leftover-keys": f"source = 'web_toss' AND status IN ('expired', 'past_due') AND {_HAS_KEY}",
}
_WHERE["drop-key"] = _WHERE["leftover-keys"]
_NOT_ELIGIBLE = {"block": "not_blockable", "drop-key": "not_droppable"}


class Refused(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class _State:
    """예외가 났을 때 DB 반영 여부를 말할 수 있는가. None은 알 수 없음(커밋 도중)."""

    committed: bool | None = False


def run(
    command: str, *, sub: int | None = None, apply: bool = False, confirm: str | None = None,
    order: str | None = None, access: str | None = None, why: str | None = None,
) -> dict[str, Any]:
    """명령 하나를 처리하고 출력할 값을 돌려준다. 예외를 밖으로 올리지 않는다."""
    state = _State()
    try:
        body = _run(command, sub, apply, confirm, state, order, access, why)
    except Refused as exc:
        return {"ok": False, "command": command, "committed": False, "reason": exc.reason}
    except Exception as exc:  # noqa: BLE001 - 메시지에는 접속 정보나 값이 들어 있을 수 있어 종류만 남긴다
        body = {"ok": False, "command": command, "reason": f"internal_error type={type(exc).__name__}"}
        if state.committed is not None:
            body["committed"] = state.committed
    return body


def _run(
    command: str, sub: int | None, apply: bool, confirm: str | None, state: _State,
    order: str | None = None, access: str | None = None, why: str | None = None,
) -> dict[str, Any]:
    if command not in COMMANDS or (command in SINGLE) != (sub is not None):
        raise Refused("bad_arguments")
    if (command in ORDER) != (order is not None) or (access is not None and command != "refund-apply"):
        raise Refused("bad_arguments")
    if (why not in WHYS) if command == "review-off" else (why is not None):
        raise Refused("bad_arguments")
    if command == "leftover-keys" and apply:
        raise Refused("read_only_command")
    if confirm is not None and not apply:
        raise Refused("bad_arguments")
    if apply and not confirm:
        raise Refused("confirm_required")
    if command == "block-all" and ws.billing_gate() != "paused":
        raise Refused("billing_not_paused")
    if command in ("drop-key", "refund-apply", "review-off", "attempt-settle") and not toss_configured():
        raise Refused("toss_unconfigured")
    url, prefix = _destination()
    if apply and not confirm.startswith(prefix):
        raise Refused("test_phrase_required")
    # 오류 메시지에 바인드값(빌링키)이 실리지 않게 한다.
    engine = create_engine(_normalize_url(url), hide_parameters=True)
    try:
        if command in ORDER:
            from app.platform import billing_refund_orders  # 그쪽이 이 모듈을 쓰므로 부를 때 가져온다

            return billing_refund_orders.run(engine, command, order, access, why, prefix, confirm, state)
        if not apply:
            return _preview(engine, command, sub, prefix)
        if command == "drop-key":
            return _apply_drop(engine, sub, prefix, confirm, state)
        return _apply_block(engine, command, sub, prefix, confirm, state)
    finally:
        engine.dispose()


def _destination() -> tuple[str, str]:
    """접속 주소와 확인 문구 머리말. 시험 주소는 서버 트리에서 거절한다."""
    test_url = os.environ.get("U5_TEST_DATABASE_URL", "").strip()
    if test_url:
        if free_delete.on_server():
            raise Refused("test_url_on_server")
        return test_url, "TEST "
    url = (settings.platform_database_url or "").strip()
    if not url:
        raise Refused("database_unconfigured")
    return url, ""


def _read(db, command: str, sub: int | None, *, lock: bool = False) -> list[dict[str, Any]]:
    only = " AND id = :sid" if sub is not None else ""
    for_update = "FOR UPDATE" if lock else ""
    rows = db.execute(
        text(
            f"""
            SELECT id, status, cancel_at_period_end, {_HAS_KEY} AS has_key, next_billing_at, updated_at
            FROM subscriptions
            WHERE {_WHERE[command]}{only}
            ORDER BY id
            {for_update}
            """
        ),
        {"sid": sub} if sub is not None else {},
    ).mappings().all()
    return [dict(row) for row in rows]


def _refuse_shared_key(db, sub: int) -> None:
    """살아 있는 다른 구독이 같은 빌링키를 쓰면 거절한다. 키 값은 SQL 밖으로 꺼내지 않는다."""
    shared = db.execute(
        text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM subscriptions o
                JOIN subscriptions s ON s.toss_billing_key = o.toss_billing_key
                WHERE s.id = :sid AND o.id <> s.id AND o.status IN ('pending', 'active')
            )
            """
        ),
        {"sid": sub},
    ).scalar()
    if shared:
        raise Refused("key_in_use")


def _to_change(rows: list[dict[str, Any]], command: str) -> list[int]:
    """반영하면 바뀔 구독 ID. block은 이미 해지 예약된 행을 뺀다."""
    return [int(row["id"]) for row in rows if command == "drop-key" or not row["cancel_at_period_end"]]


def _phrase(prefix: str, command: str, sub: int | None, rows: list[dict[str, Any]]) -> str:
    lines = [
        "|".join([
            str(row["id"]), row["status"], str(row["cancel_at_period_end"]), str(row["has_key"]),
            _iso(row["next_billing_at"]) or "", _iso(row["updated_at"]) or "",
        ])
        for row in rows
    ]
    fp = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:12]
    target = "ALL" if sub is None else sub
    return f"{prefix}{command.upper()} sub={target} n={len(_to_change(rows, command))} fp={fp}"


def _iso(value) -> str | None:
    return None if value is None else value.astimezone(KST).isoformat()


def _targets(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "sub": int(row["id"]),
            "status": row["status"],
            "cancel_at_period_end": row["cancel_at_period_end"],
            "has_key": row["has_key"],
            "next_billing_at": _iso(row["next_billing_at"]),
        }
        for row in rows
    ]


def _preview(engine: Engine, command: str, sub: int | None, prefix: str) -> dict[str, Any]:
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        rows = _read(conn, command, sub)
        if sub is not None and not rows:
            raise Refused(_NOT_ELIGIBLE[command])
        if command == "drop-key":
            _refuse_shared_key(conn, sub)
    body = {"ok": True, "command": command, "committed": False, "targets": _targets(rows)}
    if command == "leftover-keys":
        return {**body, "count": len(rows)}
    return {
        **body,
        "will_change": len(_to_change(rows, command)),
        "confirm": _phrase(prefix, command, sub, rows),
    }


def _reread(
    db, command: str, sub: int | None, prefix: str, confirm: str, *, lock: bool = False
) -> list[dict[str, Any]]:
    """반영 직전에 다시 읽는다. 대상에서 빠졌거나 문구가 한 글자라도 다르면 거절."""
    rows = _read(db, command, sub, lock=lock)
    if (sub is not None and not rows) or _phrase(prefix, command, sub, rows) != confirm:
        raise Refused("state_changed")
    return rows


def _apply_block(
    engine: Engine, command: str, sub: int | None, prefix: str, confirm: str, state: _State
) -> dict[str, Any]:
    """대상 행을 잠그고 확인한 뒤 반영한다. 거절하면 커밋 전이라 연결을 닫을 때 전부 되돌아간다.

    block-all은 표 쓰기를 막은 채 읽고 바꾼다. 커밋하는 순간의 대상과 바꾼 행이 같다(다른 연결의 읽기는 막지 않는다).
    구독 잠금(advisory)과 회원 행 잠금은 잡지도 기다리지도 않는다.
    """
    with engine.connect() as conn:
        conn.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
        try:
            if command == "block-all":
                conn.execute(text("LOCK TABLE subscriptions IN SHARE ROW EXCLUSIVE MODE"))
            rows = _reread(conn, command, sub, prefix, confirm, lock=True)
            ids = _to_change(rows, command)
            if ids:
                updated = conn.execute(
                    text(
                        f"""
                        UPDATE subscriptions
                        SET cancel_at_period_end = TRUE, updated_at = now()
                        WHERE id IN :ids AND cancel_at_period_end = FALSE AND {_WHERE[command]}
                        """
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": ids},
                )
                if updated.rowcount != len(ids):
                    raise Refused("state_changed")
        except DBAPIError as exc:
            if getattr(exc.orig, "pgcode", None) in _BUSY_CODES:
                raise Refused("busy") from None
            raise
        if ids:
            # 커밋 도중의 오류는 반영 여부를 알 수 없어 busy로 바꾸지 않는다.
            state.committed = None
            conn.commit()
            state.committed = True
    body = _applied(command, rows, len(ids), state)
    if command == "block-all":
        body["remaining"] = _count_remaining(engine)
        if body["remaining"]:
            body.update(ok=False, reason="targets_remain")
    return body


def _count_remaining(engine: Engine) -> int:
    """반영이 끝난 뒤 새로 생긴 block-all 대상 수. 잠금이 풀린 뒤라 새 연결로 센다."""
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        return len(_read(conn, "block-all", None))


def _apply_drop(engine: Engine, sub: int, prefix: str, confirm: str, state: _State) -> dict[str, Any]:
    """구독 잠금을 쥔 채 다시 확인하고 기존 _drop_billing_key를 한 번 부른다."""
    lock = ws._acquire_billing_lock(engine, sub)
    if lock is None:
        raise Refused("busy")
    try:
        with Session(engine) as db:
            rows = _reread(db, "drop-key", sub, prefix, confirm)
            _refuse_shared_key(db, sub)
            key = db.execute(
                text("SELECT toss_billing_key FROM subscriptions WHERE id = :sid"), {"sid": sub}
            ).scalar()
            db.rollback()  # 토스 호출은 트랜잭션 밖에서 한다
            if not key:
                raise Refused("state_changed")
            state.committed = None
            ws._drop_billing_key(db, sub, key)
            left = db.execute(
                text(f"SELECT {_HAS_KEY} FROM subscriptions WHERE id = :sid"), {"sid": sub}
            ).scalar()
            state.committed = not left
    finally:
        ws._release_billing_lock(lock, sub)
    if left:
        raise Refused("delete_failed")
    return {**_applied("drop-key", rows, 1, state), "reason": "dropped"}


def _applied(command: str, rows: list[dict[str, Any]], changed: int, state: _State) -> dict[str, Any]:
    """targets는 반영 직전의 상태다."""
    return {
        "ok": True, "command": command, "committed": bool(state.committed),
        "targets": _targets(rows), "changed": changed,
    }

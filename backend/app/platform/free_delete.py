"""무료 계정 삭제. 결제 코드는 바꾸지 않는다. 대체 계정은 만들지 않는다."""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection, Engine

KST = timezone(timedelta(hours=9))
ABANDON_AFTER = timedelta(minutes=30)


def refuse(reason: str) -> dict:
    return {"ok": False, "reason": reason, "committed": False}


def on_server() -> bool:
    path = Path(__file__).resolve().as_posix()
    return path == "/opt/ch2_Macro" or path.startswith("/opt/ch2_Macro/")


def test_url_block(phrase: str) -> str | None:
    """시험 URL은 서버 트리에서 거부하고, 확인 문구에 TEST가 있어야 한다."""
    if not os.environ.get("U5_TEST_DATABASE_URL", "").strip():
        return None
    if on_server():
        return "test_url_on_server"
    if "TEST" not in (phrase or ""):
        return "test_phrase_required"
    return None


def billing_gate(settings) -> str | None:
    try:
        paused = settings.ch2_billing_paused
    except Exception:
        return "billing_unreadable"
    if paused is not True:
        return "billing_not_paused"
    return None


def machine_hash12(path: str | Path) -> str | None:
    file = Path(path)
    try:
        raw = file.read_bytes()
    except OSError:
        return None
    if not raw.strip():
        return None
    return hashlib.sha256(raw).hexdigest()[:12]


def _sha(parts: list[str]) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def fingerprints(conn: Connection, user_id: int) -> dict:
    posts = conn.execute(text(
        """
        SELECT id, title, body, is_secret
        FROM posts WHERE user_id=:uid ORDER BY id
        """
    ), {"uid": user_id}).mappings().all()
    comments = conn.execute(text(
        """
        SELECT c.id, c.post_id, c.body, p.is_secret
        FROM comments c
        JOIN posts p ON p.id = c.post_id
        WHERE c.user_id=:uid
        ORDER BY c.id
        """
    ), {"uid": user_id}).mappings().all()
    post_lines = ["board-fp-v1"]
    for row in posts:
        title = str(row["title"])
        body = str(row["body"])
        post_lines += [
            "post", str(row["id"]), str(len(title.encode())), title,
            str(len(body.encode())), body, f"secret={1 if row['is_secret'] else 0}",
        ]
    comment_lines = ["board-fp-v1"]
    for row in comments:
        body = str(row["body"])
        comment_lines += [
            "comment", str(row["id"]), f"post={row['post_id']}",
            f"secret={1 if row['is_secret'] else 0}", str(len(body.encode())), body,
        ]
    return {
        "post_ids": [int(row["id"]) for row in posts],
        "comment_ids": [int(row["id"]) for row in comments],
        "post_fp": _sha(post_lines),
        "comment_fp": _sha(comment_lines),
    }


def _kst_bounds(now: datetime) -> tuple[datetime, datetime]:
    local = now.astimezone(KST)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def _count(conn: Connection, sql: str, params: dict) -> int:
    return int(conn.execute(text(sql), params).scalar() or 0)


def _ops_events_set_null(conn: Connection) -> bool:
    if conn.dialect.name != "postgresql":
        return False
    kind = conn.execute(text(
        """
        SELECT c.confdeltype
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = 'public.ops_events'::regclass
          AND a.attname = 'user_id' AND c.contype = 'f'
        """
    )).scalar()
    return kind == "n"


def preview(conn: Connection, user_id: int, *, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    start, end = _kst_bounds(now)
    user = conn.execute(text(
        "SELECT id, role, provider, toss_customer_key FROM users WHERE id=:id"
    ), {"id": user_id}).mappings().first()
    board = fingerprints(conn, user_id)
    return {
        "user": None if user is None else {
            "id": int(user["id"]),
            "role": user["role"],
            "provider": user["provider"],
            "customer_key": bool(str(user["toss_customer_key"] or "").strip()),
        },
        "subscriptions": _count(conn, "SELECT count(*) FROM subscriptions WHERE user_id=:id", {"id": user_id}),
        "in_progress": _count(conn, """
            SELECT count(*) FROM ai_allowance_requests
            WHERE user_id=:id AND status IN ('reserved', 'unknown')
        """, {"id": user_id}),
        "today": _count(conn, """
            SELECT count(*) FROM ai_allowance_requests r
            WHERE r.user_id=:id AND (
                (r.created_at >= :start AND r.created_at < :end)
                OR EXISTS (
                    SELECT 1 FROM ai_provider_calls c
                    WHERE c.request_id = r.id AND c.created_at >= :start AND c.created_at < :end
                )
            )
        """, {"id": user_id, "start": start, "end": end}),
        "board": board,
        "entitlements": _count(conn, "SELECT count(*) FROM entitlements WHERE user_id=:id", {"id": user_id}),
        "requests": _count(conn, "SELECT count(*) FROM ai_allowance_requests WHERE user_id=:id", {"id": user_id}),
    }


def _block_reason(conn, user_id: int, info: dict, *, phrase: str, receipt: str, label: str,
                  database_name: str, post_fp: str, comment_fp: str, machine_id_file: str) -> str | None:
    blocked = test_url_block(phrase)
    if blocked:
        return blocked
    from app.config import settings
    paused = billing_gate(settings)
    if paused:
        return paused
    if machine_hash12(machine_id_file) is None:
        return "machine_id_unreadable"
    expected = f"삭제 {receipt} {user_id} {label} {database_name}"
    current_db = conn.execute(text("SELECT current_database()")).scalar()
    if phrase != expected or str(current_db) != database_name:
        return "confirm_mismatch"
    user = info["user"]
    if user is None:
        return "absent"
    if int(user["id"]) == 0 or user["role"] == "admin" or user["provider"] == "email":
        return "refused_account"
    if user["provider"] == "deleted":
        return "substitute_account"
    if info["subscriptions"] or user["customer_key"]:
        return "payment_trace"
    if info["in_progress"]:
        return "in_progress"
    if info["today"]:
        return "used_today"
    board = info["board"]
    if post_fp != board["post_fp"] or comment_fp != board["comment_fp"]:
        return "board_mismatch"
    if (board["post_ids"] or board["comment_ids"]):
        substitute = conn.execute(text(
            """
            SELECT id FROM users
            WHERE provider='deleted' AND provider_sub='ch2-deleted-user'
            """
        )).first()
        if substitute is None:
            return "substitute_missing"
    if not _ops_events_set_null(conn):
        return "ops_events_fk"
    return None


def delete_account(engine: Engine, *, user_id: int, receipt: str, label: str, database_name: str,
                   phrase: str, execute: bool, post_fp: str, comment_fp: str,
                   machine_id_file: str, now: datetime | None = None) -> dict:
    with engine.connect() as conn:
        info = preview(conn, user_id, now=now)
        reason = _block_reason(
            conn, user_id, info, phrase=phrase, receipt=receipt, label=label,
            database_name=database_name, post_fp=post_fp, comment_fp=comment_fp,
            machine_id_file=machine_id_file,
        )
        server_id = machine_hash12(machine_id_file)
        base = {
            "ok": reason is None,
            "reason": reason or "ready",
            "committed": False,
            "user_id": user_id,
            "receipt": receipt,
            "database": database_name,
            "label": label,
            "server_id": server_id,
            "counts": {
                "subscriptions": info["subscriptions"],
                "in_progress": info["in_progress"],
                "today": info["today"],
                "posts": len(info["board"]["post_ids"]),
                "comments": len(info["board"]["comment_ids"]),
                "entitlements": info["entitlements"],
                "requests": info["requests"],
            },
            "post_fp": info["board"]["post_fp"],
            "comment_fp": info["board"]["comment_fp"],
        }
        if reason or not execute:
            return base
    try:
        return _commit_delete(engine, base, user_id=user_id, receipt=receipt, label=label,
                              database_name=database_name, phrase=phrase, post_fp=post_fp,
                              comment_fp=comment_fp, machine_id_file=machine_id_file, now=now)
    except DeleteAbort as exc:
        base["ok"] = False
        base["reason"] = exc.reason
        base["committed"] = False
        return base


def _commit_delete(engine, base, *, user_id, receipt, label, database_name, phrase, post_fp,
                   comment_fp, machine_id_file, now):
    with engine.begin() as conn:
        conn.execute(text("SELECT id FROM users WHERE id=:id FOR UPDATE"), {"id": user_id})
        conn.execute(text(
            "SELECT user_id FROM ai_allowance_accounts WHERE user_id=:id FOR UPDATE"
        ), {"id": user_id})
        info = preview(conn, user_id, now=now)
        reason = _block_reason(
            conn, user_id, info, phrase=phrase, receipt=receipt, label=label,
            database_name=database_name, post_fp=post_fp, comment_fp=comment_fp,
            machine_id_file=machine_id_file,
        )
        if reason:
            raise DeleteAbort(reason)
        parents = [row[0] for row in conn.execute(text(
            "SELECT id FROM ai_allowance_requests WHERE user_id=:id"
        ), {"id": user_id}).all()]
        child_ids = []
        for parent in parents:
            child_ids += [row[0] for row in conn.execute(text(
                "SELECT id FROM ai_allowance_requests WHERE key = :key AND user_id = 0"
            ), {"key": f"fn-daily:{parent}"}).all()]
        request_ids = parents + child_ids
        if child_ids:
            conn.execute(text(
                "SELECT user_id FROM ai_allowance_accounts WHERE user_id=0 FOR UPDATE"
            ))
        _delete_in(conn, "ai_allowance_results", "request_id", request_ids)
        _delete_in(conn, "ai_provider_calls", "request_id", request_ids)
        _delete_in(conn, "ai_allowance_adjustments", "request_id", request_ids)
        _delete_in(conn, "ai_allowance_requests", "id", request_ids)
        _delete_eq(conn, "ai_allowances", user_id)
        _delete_eq(conn, "ai_allowance_accounts", user_id)
        substitute = conn.execute(text(
            "SELECT id FROM users WHERE provider='deleted' AND provider_sub='ch2-deleted-user'"
        )).scalar()
        if info["board"]["post_ids"] or info["board"]["comment_ids"]:
            conn.execute(text("UPDATE posts SET user_id=:sub WHERE user_id=:id"), {"sub": substitute, "id": user_id})
            conn.execute(text("UPDATE comments SET user_id=:sub WHERE user_id=:id"), {"sub": substitute, "id": user_id})
        conn.execute(text("DELETE FROM entitlements WHERE user_id=:id"), {"id": user_id})
        conn.execute(text("DELETE FROM users WHERE id=:id"), {"id": user_id})
        left = {
            "users": _count(conn, "SELECT count(*) FROM users WHERE id=:id", {"id": user_id}),
            "posts": _count(conn, "SELECT count(*) FROM posts WHERE user_id=:id", {"id": user_id}),
            "comments": _count(conn, "SELECT count(*) FROM comments WHERE user_id=:id", {"id": user_id}),
            "entitlements": _count(conn, "SELECT count(*) FROM entitlements WHERE user_id=:id", {"id": user_id}),
            "subscriptions": _count(conn, "SELECT count(*) FROM subscriptions WHERE user_id=:id", {"id": user_id}),
            "requests": _count(conn, "SELECT count(*) FROM ai_allowance_requests WHERE user_id=:id", {"id": user_id}),
            "accounts": _count(conn, "SELECT count(*) FROM ai_allowance_accounts WHERE user_id=:id", {"id": user_id}),
        }
        if any(left.values()):
            raise DeleteAbort("residual")
        base["ok"] = True
        base["reason"] = "deleted"
        base["committed"] = True
        base["removed"] = {
            "requests": len(request_ids),
            "posts": len(info["board"]["post_ids"]),
            "comments": len(info["board"]["comment_ids"]),
            "entitlements": info["entitlements"],
        }
        base["counts"] = left
        return base


def _delete_in(conn, table: str, column: str, ids: list) -> None:
    if not ids:
        return
    count_sql = text(
        f"SELECT count(*) FROM {table} WHERE {column} IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    delete_sql = text(
        f"DELETE FROM {table} WHERE {column} IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    expected = int(conn.execute(count_sql, {"ids": ids}).scalar() or 0)
    result = conn.execute(delete_sql, {"ids": ids})
    if result.rowcount != expected:
        raise DeleteAbort("count_mismatch")


def _delete_eq(conn, table: str, user_id: int) -> None:
    expected = int(conn.execute(
        text(f"SELECT count(*) FROM {table} WHERE user_id=:id"), {"id": user_id}
    ).scalar() or 0)
    result = conn.execute(text(f"DELETE FROM {table} WHERE user_id=:id"), {"id": user_id})
    if result.rowcount != expected:
        raise DeleteAbort("count_mismatch")


class DeleteAbort(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def stuck_requests(conn: Connection, user_id: int, started_at: datetime, *, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(timezone.utc)
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    cutoff = now - ABANDON_AFTER
    rows = conn.execute(text(
        """
        SELECT id FROM ai_allowance_requests
        WHERE user_id=:id AND status='reserved'
          AND created_at < :started AND created_at <= :cutoff
        ORDER BY created_at
        """
    ), {"id": user_id, "started": started_at, "cutoff": cutoff}).all()
    return [str(row[0]) for row in rows]


def release_stuck(engine: Engine, user_id: int, started_at: datetime | None, *, execute: bool,
                  operator: str, reason: str, phrase: str, receipt: str, label: str,
                  database_name: str, machine_id_file: str) -> dict:
    blocked = test_url_block(phrase)
    if blocked:
        return refuse(blocked)
    if started_at is None:
        return refuse("service_start_unreadable")
    from app.config import settings
    paused = billing_gate(settings)
    if paused:
        return refuse(paused)
    server_id = machine_hash12(machine_id_file)
    if server_id is None:
        return refuse("machine_id_unreadable")
    from app.ai.allowances import release_abandoned
    with engine.connect() as conn:
        current_db = str(conn.execute(text("SELECT current_database()")).scalar())
        expected = f"삭제 {receipt} {user_id} {label} {database_name}"
        if phrase != expected or current_db != database_name:
            return refuse("confirm_mismatch")
        ids = stuck_requests(conn, user_id, started_at)
    body = {
        "ok": True, "reason": "dry_run", "committed": False, "count": len(ids),
        "user_id": user_id, "receipt": receipt, "database": current_db, "label": label,
        "server_id": server_id,
    }
    if not execute:
        return body
    for request_id in ids:
        release_abandoned(engine, request_id, operator, reason)
    body["reason"] = "released"
    body["committed"] = True
    return body

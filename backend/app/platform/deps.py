"""플랫폼 FastAPI 의존성."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.platform.db import get_platform_db
from app.platform.jwt_util import COOKIE_NAME, decode_access_token


@dataclass
class CurrentUser:
    id: int
    email: str
    nickname: str
    role: str
    provider: str = "google"


def get_optional_user(
    request: Request,
    ch2_session: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
    db: Session = Depends(get_platform_db),
) -> CurrentUser | None:
    token = ch2_session
    if not token:
        auth = request.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload or not payload.get("sub"):
        return None
    user_id = int(payload["sub"])
    row = db.execute(
        text("SELECT id, email, nickname, role, provider FROM users WHERE id = :id"),
        {"id": user_id},
    ).mappings().first()
    if not row:
        return None
    return CurrentUser(
        id=int(row["id"]),
        email=str(row["email"]),
        nickname=str(row["nickname"]),
        role=str(row["role"]),
        provider=str(row["provider"] or "google"),
    )


def presented_token(request: Request) -> str | None:
    cookie = request.cookies.get(COOKIE_NAME) or ""
    auth = request.headers.get("authorization") or ""
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if cookie and bearer:
        left = decode_access_token(cookie) or {}
        right = decode_access_token(bearer) or {}
        if left.get("sub") and right.get("sub") and str(left["sub"]) != str(right["sub"]):
            raise HTTPException(401, "계정을 확인할 수 없습니다.")
    return cookie or bearer or None


def get_user_if_presented(
    request: Request,
    db: Session = Depends(get_platform_db),
) -> CurrentUser | None:
    """토큰이 없으면 비로그인이다. 토큰이 있는데 행이 없거나 서명이 깨지면 401, 회원 DB 장애면 503이다."""
    token = presented_token(request)
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload or not str(payload.get("sub", "")).isdigit():
        raise HTTPException(401, "계정을 확인할 수 없습니다.")
    try:
        row = db.execute(
            text("SELECT id, email, nickname, role, provider FROM users WHERE id = :id"),
            {"id": int(payload["sub"])},
        ).mappings().first()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "회원 정보를 확인하지 못했습니다.")
    if not row:
        raise HTTPException(401, "계정을 확인할 수 없습니다.")
    return CurrentUser(
        id=int(row["id"]),
        email=str(row["email"]),
        nickname=str(row["nickname"]),
        role=str(row["role"]),
        provider=str(row["provider"] or "google"),
    )


def require_user(user: CurrentUser | None = Depends(get_optional_user)) -> CurrentUser:
    if user is None:
        raise HTTPException(401, "로그인이 필요합니다.")
    return user


def require_admin(user: CurrentUser = Depends(require_user)) -> CurrentUser:
    if user.role != "admin":
        raise HTTPException(403, "관리자만 이용할 수 있습니다.")
    return user

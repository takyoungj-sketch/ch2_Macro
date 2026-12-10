"""Google OAuth + 세션."""

from __future__ import annotations

import html
import json
import logging
import re
import secrets
import urllib.parse
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.platform.db import get_platform_db
from app.platform.deps import CurrentUser, get_optional_user, require_user
from app.platform.entitlements import apply_staff_entitlements, list_entitlements
from app.platform.access import resolve_access
from app.platform.jwt_util import COOKIE_NAME, create_access_token
from app.platform.oauth_next import DEFAULT_NEXT, safe_oauth_next
from app.platform.review_login import (
    clear_failures,
    record_failure,
    review_credentials_match,
    review_login_configured,
    too_many_attempts,
)
from app.platform.staff_login import (
    STAFF_SESSION_MINUTES,
    client_ip,
    passwords_match,
    staff_password_configured,
)
from app.platform.ops_events import VID_COOKIE, insert_event, new_visitor_id, normalize_visitor_id

router = APIRouter(prefix="/auth", tags=["platform-auth"])
_log = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

_REDACT_TOKEN_KEYS = frozenset({"access_token", "refresh_token", "id_token"})


def _redact_oauth_body(raw: str) -> str:
    """토큰 응답 로그 — access/refresh/id_token 값만 마스킹."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw[:2000]
    if isinstance(data, dict):
        sanitized = {
            k: ("[REDACTED]" if k in _REDACT_TOKEN_KEYS else v)
            for k, v in data.items()
        }
        return json.dumps(sanitized, ensure_ascii=False)
    return raw[:2000]


def _redact_authorize_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    parts: list[str] = []
    for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        if key == "state":
            parts.append("state=<redacted>")
        else:
            parts.append(urllib.parse.urlencode([(key, value)]))
    return urllib.parse.urlunsplit(parsed._replace(query="&".join(parts)))


def _log_google_authorize_url(url: str, params: dict[str, str]) -> None:
    _log.info(
        "Google OAuth authorize redirect | client_id=%s redirect_uri=%s response_type=%s scope=%s | full_url=%s",
        params.get("client_id"),
        params.get("redirect_uri"),
        params.get("response_type"),
        params.get("scope"),
        _redact_authorize_url(url),
    )


def _log_google_http_response(label: str, response: httpx.Response) -> None:
    body = response.text or ""
    if label in {"token", "kakao-token"}:
        _log.info(
            "Google OAuth %s endpoint | status=%s body=%s",
            label,
            response.status_code,
            _redact_oauth_body(body),
        )
        return
    # 사용자 정보 응답(이메일·이름·사진 주소)은 성공·실패 모두 본문을 남기지 않는다(FN-017 F-08).
    _log.info(
        "Google OAuth %s endpoint | status=%s body_len=%s",
        label,
        response.status_code,
        len(body),
    )


class NicknameUpdate(BaseModel):
    nickname: str = Field(min_length=2, max_length=80)


class StaffLoginBody(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class ReviewLoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=200)


def _cookie_domain() -> str | None:
    d = (settings.platform_cookie_domain or "").strip()
    return d or None


def _set_session_cookie(response: Response, token: str, *, max_age: int | None = None) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=settings.platform_cookie_secure,
        samesite="lax",
        domain=_cookie_domain(),
        max_age=settings.access_token_expire_minutes * 60 if max_age is None else max_age,
        path="/",
    )


def _nickname_from_seed(seed: str) -> str:
    local = "".join(ch for ch in (seed or "user") if ch.isalnum() or ch in "._-")[:40] or "user"
    return f"{local}{secrets.randbelow(9000) + 1000}"


def _nickname_from_email(email: str) -> str:
    local = email.split("@")[0][:40] or "user"
    return _nickname_from_seed(local)


def _oauth_providers() -> dict[str, bool]:
    kakao_id = (settings.kakao_client_id or settings.kakao_rest_api_key or "").strip()
    return {
        "google": bool(settings.google_client_id),
        "kakao": bool(kakao_id and (settings.kakao_client_secret or "").strip()),
        "staff": staff_password_configured(settings.platform_staff_password),
        "review": review_login_configured(
            settings.platform_review_email,
            settings.platform_review_password,
        ),
    }


def _kakao_client_id() -> str:
    return (settings.kakao_client_id or settings.kakao_rest_api_key or "").strip()


_APP_MARK = "app:"
_APP_CALLBACK = "ch2fieldnote://oauth-callback"
_APP_PACKAGE = "com.ch2data.fieldnote"
_BRIDGE_ERROR = "로그인을 완료하지 못했습니다."
_APP_NONCE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def _js_string(value: str) -> str:
    encoded = json.dumps(value, ensure_ascii=False)
    return (
        encoded.replace("&", r"\u0026")
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("\u2028", r"\u2028")
        .replace("\u2029", r"\u2029")
    )


def _is_app_state(value: str | None) -> bool:
    return (value or "").strip().lower().startswith(_APP_MARK)


def _normalized_app_state(value: str) -> str:
    text = value.strip()
    return _APP_MARK + text[len(_APP_MARK):]


def _app_callback_parts(state: str) -> str | None:
    """허용된 복귀 주소의 n. 그 외는 None."""
    if not _is_app_state(state):
        return None
    rest = _normalized_app_state(state)[len(_APP_MARK):]
    if "#" in rest:
        return None
    base, _, query = rest.partition("?")
    if base != _APP_CALLBACK:
        return None
    n_values = [
        value
        for key, value in urllib.parse.parse_qsl(query, keep_blank_values=True)
        if key == "n"
    ]
    if len(n_values) != 1 or _APP_NONCE.fullmatch(n_values[0]) is None:
        return None
    return n_values[0]


def _reject_bad_app_state(value: str | None) -> Response | None:
    """app: 로 시작하면 웹으로 보내지 않는다. 허용 규칙이 아니면 400."""
    if not _is_app_state(value):
        return None
    if _app_callback_parts(value or "") is None:
        return _bridge_response(
            _bridge_error_page(),
            status_code=400,
            nonce=secrets.token_urlsafe(16),
        )
    return None


def _oauth_dest(value: str | None) -> str | Response:
    rejected = _reject_bad_app_state(value)
    if rejected is not None:
        return rejected
    if _is_app_state(value):
        return safe_oauth_next(_normalized_app_state(value or ""))
    return safe_oauth_next(value)


def _return_query(n_value: str, token: str) -> str:
    return (
        "n=" + urllib.parse.quote(n_value, safe="")
        + "&token=" + urllib.parse.quote(token, safe="")
    )


def _bridge_headers(nonce: str) -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": (
            "default-src 'none'; "
            f"script-src 'nonce-{nonce}'; "
            "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
    }


def _bridge_response(body: str, *, status_code: int, nonce: str) -> Response:
    return Response(
        content=body,
        status_code=status_code,
        media_type="text/html",
        headers=_bridge_headers(nonce),
    )


def _bridge_error_page() -> str:
    return (
        "<!DOCTYPE html>"
        '<html lang="ko"><head><meta charset="utf-8"><title>로그인</title></head><body>'
        f"<p>{html.escape(_BRIDGE_ERROR, quote=True)}</p>"
        "</body></html>"
    )


def _bridge_page(*, primary: str, secondary: str | None, nonce: str) -> str:
    secondary_html = ""
    if secondary is not None:
        secondary_html = (
            f'<p><a href="{html.escape(secondary, quote=True)}">버튼이 안 되면</a></p>'
        )
    return (
        "<!DOCTYPE html>"
        '<html lang="ko"><head><meta charset="utf-8"><title>로그인</title></head><body>'
        f'<p><a href="{html.escape(primary, quote=True)}">앱으로 돌아가기</a></p>'
        f"{secondary_html}"
        "<p>앱이 없으면 설치한 뒤 다시 로그인해 주세요.</p>"
        f'<script nonce="{html.escape(nonce, quote=True)}">location.href={_js_string(primary)};</script>'
        "</body></html>"
    )


def _finish_app_bridge(
    *,
    user_id: int,
    email: str,
    nickname: str,
    role: str,
    state: str,
    user_agent: str,
) -> Response:
    # role is returned from the users row by _get_or_create_oauth_user at callback time.
    # Never accept a role or lifetime requested through OAuth state/query/profile.
    nonce = secrets.token_urlsafe(16)
    n_value = _app_callback_parts(state)
    if n_value is None:
        return _bridge_response(_bridge_error_page(), status_code=400, nonce=nonce)
    expire_minutes = None
    if role != "admin":
        expire_minutes = settings.fieldnote_app_token_expire_days * 24 * 60
    jwt_token = create_access_token(
        user_id=user_id, email=email, nickname=nickname, role=role,
        expire_minutes=expire_minutes,
    )
    query = _return_query(n_value, jwt_token)
    custom = f"{_APP_CALLBACK}?{query}"
    if "Android" in user_agent:
        primary = (
            f"intent://oauth-callback?{query}"
            f"#Intent;scheme=ch2fieldnote;package={_APP_PACKAGE};end"
        )
        secondary: str | None = custom
    else:
        primary = custom
        secondary = None
    return _bridge_response(
        _bridge_page(primary=primary, secondary=secondary, nonce=nonce),
        status_code=200,
        nonce=nonce,
    )


def _finish_web_or_app_login(
    *,
    user_id: int,
    email: str,
    nickname: str,
    role: str,
    state: str,
    user_agent: str = "",
) -> Response:
    if _is_app_state(state):
        rejected = _reject_bad_app_state(state)
        if rejected is not None:
            return rejected
        return _finish_app_bridge(
            user_id=user_id,
            email=email,
            nickname=nickname,
            role=role,
            state=_normalized_app_state(state),
            user_agent=user_agent,
        )
    expire_minutes = None
    jwt_token = create_access_token(
        user_id=user_id, email=email, nickname=nickname, role=role,
        expire_minutes=expire_minutes,
    )
    response = Response(status_code=307, headers={"Location": state or DEFAULT_NEXT})
    _set_session_cookie(response, jwt_token)
    return response


def _get_or_create_oauth_user(
    db: Session,
    *,
    provider: str,
    sub: str,
    email: str,
    nickname_seed: str,
) -> tuple[int, str, str]:
    row = db.execute(
        text("SELECT id, nickname, role FROM users WHERE provider=:p AND provider_sub=:sub"),
        {"p": provider, "sub": sub},
    ).mappings().first()
    if row:
        return int(row["id"]), str(row["nickname"]), str(row["role"])
    nickname = _nickname_from_seed(nickname_seed)
    for _ in range(5):
        try:
            ins = db.execute(
                text(
                    """
                    INSERT INTO users (email, provider, provider_sub, nickname, role)
                    VALUES (:email, :p, :sub, :nick, 'member')
                    RETURNING id, nickname, role
                    """
                ),
                {"email": email, "p": provider, "sub": sub, "nick": nickname},
            ).mappings().first()
            db.commit()
            return int(ins["id"]), str(ins["nickname"]), str(ins["role"])
        except Exception:
            db.rollback()
            nickname = _nickname_from_seed(nickname_seed)
    raise HTTPException(500, "회원 생성 실패")


@router.get("/google/login")
def google_login(_request: Request, next: str | None = None, state: str | None = None):
    if not settings.google_client_id:
        raise HTTPException(503, "Google OAuth 미설정")
    dest = _oauth_dest(next or state)
    if isinstance(dest, Response):
        return dest
    redirect_uri = settings.google_oauth_redirect_uri
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "access_type": "online",
        "prompt": "select_account",
        "state": dest,
    }
    url = f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"
    _log_google_authorize_url(url, params)
    return Response(status_code=307, headers={"Location": url})


@router.get("/google/callback")
def google_callback(
    code: str,
    state: str = DEFAULT_NEXT,
    db: Session = Depends(get_platform_db),
    user_agent: Annotated[str, Header()] = "",
):
    dest = _oauth_dest(state)
    if isinstance(dest, Response):
        return dest
    state = dest
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(503, "Google OAuth 미설정")
    redirect_uri = settings.google_oauth_redirect_uri
    with httpx.Client(timeout=30.0) as client:
        token_res = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        _log_google_http_response("token", token_res)
        if token_res.status_code >= 400:
            raise HTTPException(400, "Google 토큰 교환 실패")
        tokens = token_res.json()
        access = tokens.get("access_token")
        if not access:
            raise HTTPException(400, "Google access_token 없음")
        user_res = client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access}"},
        )
        _log_google_http_response("userinfo", user_res)
        if user_res.status_code >= 400:
            raise HTTPException(400, "Google 사용자 정보 조회 실패")
        profile = user_res.json()

    sub = str(profile.get("sub") or "")
    email = str(profile.get("email") or "").strip().lower()
    if not sub or not email:
        raise HTTPException(400, "Google 프로필 불완전")

    user_id, nickname, role = _get_or_create_oauth_user(
        db, provider="google", sub=sub, email=email, nickname_seed=email.split("@")[0]
    )
    return _finish_web_or_app_login(
        user_id=user_id, email=email, nickname=nickname, role=role, state=state,
        user_agent=user_agent,
    )


KAKAO_AUTH_URL = "https://kauth.kakao.com/oauth/authorize"
KAKAO_TOKEN_URL = "https://kauth.kakao.com/oauth/token"
KAKAO_USERINFO_URL = "https://kapi.kakao.com/v2/user/me"


@router.get("/kakao/login")
def kakao_login(_request: Request, next: str | None = None, state: str | None = None):
    client_id = _kakao_client_id()
    if not client_id or not (settings.kakao_client_secret or "").strip():
        raise HTTPException(503, "카카오 로그인을 준비 중입니다.")
    dest = _oauth_dest(next or state)
    if isinstance(dest, Response):
        return dest
    params = {
        "client_id": client_id,
        "redirect_uri": settings.kakao_oauth_redirect_uri,
        "response_type": "code",
        "state": dest,
    }
    url = f"{KAKAO_AUTH_URL}?{urllib.parse.urlencode(params)}"
    _log.info(
        "Kakao OAuth authorize redirect | client_id_suffix=%s redirect_uri=%s",
        client_id[-6:] if len(client_id) >= 6 else "short",
        settings.kakao_oauth_redirect_uri,
    )
    return Response(status_code=307, headers={"Location": url})


@router.get("/kakao/callback")
def kakao_callback(
    code: str | None = None,
    state: str = DEFAULT_NEXT,
    error: str | None = None,
    db: Session = Depends(get_platform_db),
    user_agent: Annotated[str, Header()] = "",
):
    dest = _oauth_dest(state)
    if isinstance(dest, Response):
        return dest
    if error or not code:
        raise HTTPException(400, "카카오 로그인이 취소되었거나 실패했습니다.")
    state = dest
    client_id = _kakao_client_id()
    secret = (settings.kakao_client_secret or "").strip()
    if not client_id or not secret:
        raise HTTPException(503, "카카오 로그인을 준비 중입니다.")
    with httpx.Client(timeout=30.0) as client:
        token_res = client.post(
            KAKAO_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "client_secret": secret,
                "redirect_uri": settings.kakao_oauth_redirect_uri,
                "code": code,
            },
        )
        _log_google_http_response("kakao-token", token_res)
        if token_res.status_code >= 400:
            raise HTTPException(400, "카카오 토큰 교환 실패")
        tokens = token_res.json()
        access = tokens.get("access_token")
        if not access:
            raise HTTPException(400, "카카오 access_token 없음")
        user_res = client.get(
            KAKAO_USERINFO_URL,
            headers={"Authorization": f"Bearer {access}"},
        )
        _log_google_http_response("kakao-userinfo", user_res)
        if user_res.status_code >= 400:
            raise HTTPException(400, "카카오 사용자 정보 조회 실패")
        profile = user_res.json()

    sub = str(profile.get("id") or "")
    account = profile.get("kakao_account") or {}
    props = profile.get("properties") or {}
    kakao_email = str(account.get("email") or "").strip().lower()
    nick_profile = (account.get("profile") or {}).get("nickname") or props.get("nickname") or ""
    if not sub:
        raise HTTPException(400, "카카오 프로필 불완전")
    email = kakao_email or f"kakao-{sub}@noreply.ch2data.com"
    seed = str(nick_profile or f"kakao{sub}")
    user_id, nickname, role = _get_or_create_oauth_user(
        db, provider="kakao", sub=sub, email=email, nickname_seed=seed
    )
    return _finish_web_or_app_login(
        user_id=user_id, email=email, nickname=nickname, role=role, state=state,
        user_agent=user_agent,
    )


@router.get("/me")
def auth_me(user: CurrentUser = Depends(require_user)):
    return {
        "id": user.id,
        "nickname": user.nickname,
        "role": user.role,
    }


@router.get("/entitlements")
def auth_entitlements(
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    ent = resolve_access(db, user).products
    return {
        "user_id": user.id,
        "products": ent,
        "fieldnote": ent.get("fieldnote", False),
        "macro": ent.get("macro", False),
    }


@router.patch("/me")
def update_me(
    body: NicknameUpdate,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    nick = body.nickname.strip()
    try:
        db.execute(
            text("UPDATE users SET nickname=:nick, updated_at=now() WHERE id=:id"),
            {"nick": nick, "id": user.id},
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(409, "닉네임이 이미 사용 중입니다.") from exc
    return {"nickname": nick}


@router.post("/review-login")
def review_login(
    body: ReviewLoginBody,
    request: Request,
    db: Session = Depends(get_platform_db),
):
    expected_email = (settings.platform_review_email or "").strip()
    expected_password = (settings.platform_review_password or "").strip()
    if not review_login_configured(expected_email, expected_password):
        raise HTTPException(404, "찾을 수 없습니다.")
    ip = client_ip(request)
    if too_many_attempts(ip):
        raise HTTPException(429, "잠시 후 다시 시도해 주세요.")
    if not review_credentials_match(
        expected_email,
        expected_password,
        body.email.strip(),
        body.password.strip(),
    ):
        record_failure(ip)
        raise HTTPException(401, "이메일 또는 비밀번호가 올바르지 않습니다.")
    email = expected_email.lower()
    user_id, nickname, role = _get_or_create_oauth_user(
        db,
        provider="email",
        sub=email,
        email=email,
        nickname_seed="review",
    )
    clear_failures(ip)
    jwt_token = create_access_token(
        user_id=user_id,
        email=email,
        nickname=nickname,
        role=role,
    )
    payload = {
        "ok": True,
        "id": user_id,
        "nickname": nickname,
        "role": role,
    }
    response = JSONResponse(payload)
    _set_session_cookie(response, jwt_token)
    _log.info("review-login ok user_id=%s ip=%s", user_id, ip)
    return response


@router.post("/staff-login")
def staff_login(
    body: StaffLoginBody,
    request: Request,
    db: Session = Depends(get_platform_db),
):
    expected = (settings.platform_staff_password or "").strip()
    if not staff_password_configured(expected):
        raise HTTPException(404, "찾을 수 없습니다.")
    ip = client_ip(request)
    if too_many_attempts(ip):
        raise HTTPException(429, "잠시 후 다시 시도해 주세요.")
    if not passwords_match(expected, body.password.strip()):
        record_failure(ip)
        raise HTTPException(401, "비밀번호가 올바르지 않습니다.")
    row = db.execute(
        text("SELECT id, email, nickname, role FROM users WHERE role = 'admin' ORDER BY id LIMIT 1"),
    ).mappings().first()
    if not row:
        raise HTTPException(503, "관리자 계정이 없습니다.")
    clear_failures(ip)
    jwt_token = create_access_token(
        user_id=int(row["id"]),
        email=str(row["email"]),
        nickname=str(row["nickname"]),
        role=str(row["role"]),
        expire_minutes=STAFF_SESSION_MINUTES,
    )
    payload = {
        "ok": True,
        "id": int(row["id"]),
        "nickname": str(row["nickname"]),
        "role": str(row["role"]),
    }
    response = JSONResponse(payload)
    _set_session_cookie(response, jwt_token, max_age=STAFF_SESSION_MINUTES * 60)
    vid = normalize_visitor_id(request.cookies.get(VID_COOKIE)) or new_visitor_id()
    insert_event(
        db,
        product="admin",
        event_name="login",
        visitor_id=vid,
        user_id=int(row["id"]),
        path="/admin/",
    )
    _log.info("staff-login ok user_id=%s ip=%s", row["id"], ip)
    return response


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(key=COOKIE_NAME, path="/", domain=_cookie_domain())
    return {"ok": True}


@router.get("/status")
def auth_status(request: Request, user: Annotated[CurrentUser | None, Depends(get_optional_user)]):
    from app.local_dev_access import local_dev_access_enabled

    status = {"logged_in": user is not None}
    if user is not None:
        status.update(id=user.id, nickname=user.nickname, role=user.role)
    status["providers"] = _oauth_providers()
    if local_dev_access_enabled(request):
        status["local_dev_access"] = True
    return status

import pytest
from starlette.requests import Request

from app.config import settings
from app.local_dev_access import local_dev_access_enabled


def request(host="localhost:8000", client="127.0.0.1", scheme="http", extra=()):
    return Request({"type": "http", "method": "GET", "path": "/api/built/regions/addr2", "scheme": scheme,
                    "server": ("127.0.0.1", 8000), "client": (client, 1234), "query_string": b"",
                    "headers": [(b"host", host.encode()), *extra]})


@pytest.mark.parametrize(
    "enabled,deploy_env,token,allowed",
    [
        (False, "local", "", False),
        (True, "production", "", False),
        (True, "local", "", True),
        (True, "local", "production-token", False),
    ],
)
def test_local_access_requires_opt_in_local_env_and_no_production_token(
    monkeypatch, enabled, deploy_env, token, allowed
):
    monkeypatch.setattr(settings, "local_dev_access", enabled)
    monkeypatch.setattr(settings, "deploy_env", deploy_env)
    monkeypatch.setattr(settings, "api_token", token)
    assert local_dev_access_enabled(request()) is allowed


@pytest.mark.parametrize("kwargs", [
    {"host": "macro.example.com"}, {"client": "192.168.0.2"}, {"scheme": "https"},
    {"extra": [(b"x-forwarded-for", b"127.0.0.1")]},
    {"extra": [(b"origin", b"https://macro.example.com")]},
    {"extra": [(b"origin", b"null")]},
])
def test_nonlocal_and_proxied_requests_remain_restricted(monkeypatch, kwargs):
    monkeypatch.setattr(settings, "local_dev_access", True)
    monkeypatch.setattr(settings, "deploy_env", "local")
    monkeypatch.setattr(settings, "api_token", "")
    assert not local_dev_access_enabled(request(**kwargs))


def test_local_access_is_admin_for_feature_and_admin_gates(monkeypatch):
    from app import admin_auth, feature_gates

    monkeypatch.setattr(settings, "local_dev_access", True)
    monkeypatch.setattr(settings, "deploy_env", "local")
    monkeypatch.setattr(settings, "api_token", "")
    req = request()

    assert admin_auth.admin_access_status(req) is None
    assert feature_gates.is_admin(req) is True


def test_production_and_external_requests_remain_unauthorized(monkeypatch):
    from app import admin_auth

    monkeypatch.setattr(settings, "local_dev_access", True)
    monkeypatch.setattr(settings, "deploy_env", "production")
    monkeypatch.setattr(settings, "api_token", "")
    monkeypatch.setattr(admin_auth, "caller_role", lambda _request: None)

    assert admin_auth.admin_access_status(request()) == 401
    monkeypatch.setattr(settings, "deploy_env", "local")
    assert admin_auth.admin_access_status(request(client="192.168.0.2")) == 401


def test_local_access_opens_product_gate_without_platform_db(monkeypatch):
    from app.product_gate import caller_access

    monkeypatch.setattr(settings, "local_dev_access", True)
    monkeypatch.setattr(settings, "deploy_env", "local")
    monkeypatch.setattr(settings, "api_token", "")

    assert caller_access(request()) == "macro"

"""A browser must keep the session after two-step login on either a shared or an alternate host."""

from dataclasses import replace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from trackerai_accounts import Accounts, connect, session
from test_accounts import PASSWORD, config, enable_totp, make_app, register


def test_two_step_login_on_alternate_host_opens_the_account(tmp_path):
    cfg = config(tmp_path, cookie_domain="example.test", cookie_secure=True)
    accounts = Accounts(connect(cfg.database_url), cfg)
    api = make_app(accounts, "health")
    setup = TestClient(api, base_url="https://health.example.test")
    assert register(setup).status_code == 200
    _, backups = enable_totp(setup, accounts)
    client = TestClient(api, base_url="https://health-default.up.railway.app")
    assert client.post("/api/auth/login", json={"username": "anna", "password": PASSWORD, "totp": backups[0]}).status_code == 200
    # Before the fix, login answers 200 but the browser rejects its cookie: this GET then answers 401.
    assert client.get("/api/auth/account").status_code == 200


@pytest.mark.parametrize("app", ["health", "wealth", None])
@pytest.mark.parametrize("proxied", [False, True])
def test_alternate_host_keeps_two_step_login_and_remembered_device(tmp_path, app, proxied):
    cfg = config(tmp_path, cookie_domain="example.test", cookie_secure=True)
    accounts = Accounts(connect(cfg.database_url), cfg)
    api = make_app(accounts, app)
    url = "https://health-default.up.railway.app"
    headers = {"host": "api.railway.internal:8000", "x-forwarded-host": "health-default.up.railway.app"} if proxied else {}
    setup = TestClient(api, base_url=url, headers=headers)
    signup = register(setup, apps=["health", "wealth"])
    assert signup.status_code == 200
    assert "domain=" not in signup.headers["set-cookie"].lower()
    assert setup.get("/api/auth/account").status_code == 200
    _, backups = enable_totp(setup, accounts)

    client = TestClient(api, base_url=url, headers=headers)
    assert client.post("/api/auth/login", json={"username": "anna", "password": PASSWORD}).json()["code"] == "totp_required"
    login = client.post("/api/auth/login", json={"username": "anna", "password": PASSWORD, "totp": backups[0]})
    assert login.status_code == 200
    assert len(login.headers.get_list("set-cookie")) == 2
    for header in login.headers.get_list("set-cookie"):
        assert "domain=" not in header.lower()
        assert all(flag in header.lower() for flag in ("secure", "httponly", "samesite=lax"))
    assert client.get("/api/data").json()["account"] == "anna"
    # The cookie jar does not send either cookie to another service's Railway address.
    assert client.get("https://wealth-default.up.railway.app/api/auth/account").status_code == 401

    logout = client.post("/api/auth/logout")
    assert logout.status_code == 200 and "domain=" not in logout.headers["set-cookie"].lower()
    assert client.get("/api/auth/account").status_code == 401
    assert client.cookies.get(session.DEVICE_COOKIE)
    assert client.post("/api/auth/login", json={"username": "anna", "password": PASSWORD}).status_code == 200
    assert client.get("/api/data").status_code == 200

    # Force renewal without waiting: the next response must still set a host-only session.
    accounts.config = replace(cfg, renew_after_s=-1)
    renewed = client.get("/api/auth/account")
    assert renewed.status_code == 200 and "domain=" not in renewed.headers["set-cookie"].lower()
    assert client.get("/api/data").status_code == 200
    accounts.config = cfg

    changed = client.post("/api/account/password", json={"current": PASSWORD, "new": "another long passphrase"})
    assert changed.status_code == 200 and "domain=" not in changed.headers["set-cookie"].lower()
    assert client.get("/api/auth/account").status_code == 200
    deleted = client.request("DELETE", "/api/account", json={"password": "another long passphrase", "code": backups[1]})
    assert deleted.status_code == 200
    assert len(deleted.headers.get_list("set-cookie")) == 2
    assert all("domain=" not in h.lower() for h in deleted.headers.get_list("set-cookie"))
    assert not client.cookies.get(session.COOKIE) and not client.cookies.get(session.DEVICE_COOKIE)


@pytest.mark.parametrize("proxied", [False, True])
def test_shared_domain_still_signs_in_across_trackers(tmp_path, proxied):
    cfg = config(tmp_path, cookie_domain="example.test", cookie_secure=True)
    accounts = Accounts(connect(cfg.database_url), cfg)
    headers = {"host": "api.railway.internal:8000", "x-forwarded-host": "health.example.test"} if proxied else {}
    health = TestClient(make_app(accounts, "health"), base_url="https://health.example.test", headers=headers)
    assert register(health).status_code == 200
    _, backups = enable_totp(health, accounts)
    health.cookies.clear()
    login = health.post("/api/auth/login", json={"username": "anna", "password": PASSWORD, "totp": backups[0]})
    assert login.status_code == 200
    assert all("domain=example.test" in h.lower() for h in login.headers.get_list("set-cookie"))
    wealth = TestClient(make_app(accounts, "wealth"), base_url="https://wealth.example.test")
    wealth.cookies.update(health.cookies)
    assert wealth.get("/api/auth/account").json()["username"] == "anna"
    assert "domain=example.test" in wealth.post("/api/auth/logout").headers["set-cookie"].lower()
    assert wealth.get("/api/auth/account").status_code == 401


@pytest.mark.parametrize("host,expected", [
    ("example.test", "example.test"),
    ("HEALTH.EXAMPLE.TEST:443", "example.test"),
    ("healthexample.test", None),
    ("example.test.attacker.test", None),
    ("health-default.up.railway.app", None),
    ("[invalid", None),
])
def test_cookie_scope_has_a_domain_boundary_and_ignores_origin(tmp_path, host, expected):
    cfg = config(tmp_path, cookie_domain="example.test")
    request = Request({"type": "http", "headers": [(b"host", host.encode()), (b"origin", b"https://example.test")]})
    assert session.cookie_domain(cfg, request) == expected
    assert cfg.cookie_domain == "example.test"

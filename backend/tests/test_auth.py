import pyotp
from fastapi.testclient import TestClient


def test_login_me_logout(client):
    r = client.get("/api/auth/me")
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_bad_password_and_unknown_user(client):
    c = TestClient(client.app)
    assert c.post("/api/auth/login", json={"email": "admin@example.com", "password": "wrong-password"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"}).status_code == 401


def test_csrf_required_for_cookie_sessions(client):
    del client.headers["x-csrf-token"]
    r = client.post("/api/users", json={"email": "x@example.com", "password": "abcdefghijk", "role": "viewer"})
    assert r.status_code == 403 and "CSRF" in r.text


def test_rbac_viewer_cannot_admin(client):
    r = client.post("/api/users", json={"email": "v@example.com", "password": "viewer-password", "role": "viewer"})
    assert r.status_code == 201
    v = TestClient(client.app)
    assert v.post("/api/auth/login", json={"email": "v@example.com", "password": "viewer-password"}).status_code == 200
    v.headers["x-csrf-token"] = v.cookies.get("qf_csrf")
    assert v.get("/api/jobs").status_code == 200
    assert v.get("/api/users").status_code == 403
    assert v.post("/api/jobs/diagnostic", json={}).status_code == 403


def test_api_key_lifecycle(client):
    r = client.post("/api/api-keys", json={"name": "ci", "role": "operator", "scopes": ["*"]})
    assert r.status_code == 201
    key = r.json()["key"]
    assert key.startswith("qf_")
    k = TestClient(client.app)
    k.headers["authorization"] = f"Bearer {key}"
    assert k.get("/api/jobs").status_code == 200
    assert k.post("/api/jobs/diagnostic", json={}).status_code == 201  # no CSRF for API keys
    assert k.get("/api/users").status_code == 403  # operator role
    listed = client.get("/api/api-keys").json()
    assert "key" not in listed[0] and "key_hash" not in listed[0]
    client.post(f"/api/api-keys/{r.json()['id']}/revoke")
    assert k.get("/api/jobs").status_code == 401


def test_mfa_flow(client):
    setup = client.post("/api/auth/mfa/setup").json()
    code = pyotp.TOTP(setup["secret"]).now()
    assert client.post("/api/auth/mfa/enable", json={"code": "000000"}).status_code == 400
    assert client.post("/api/auth/mfa/enable", json={"code": code}).status_code == 200
    c = TestClient(client.app)
    r = c.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct-horse-battery"})
    assert r.status_code == 401 and r.json()["detail"]["code"] == "mfa_required"
    r = c.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct-horse-battery",
                                        "totp": pyotp.TOTP(setup["secret"]).now()})
    assert r.status_code == 200
    assert c.get("/api/auth/me").json()["mfa_session"] is True


def test_audit_log_records_actions(client):
    client.post("/api/users", json={"email": "a2@example.com", "password": "another-password", "role": "editor"})
    actions = [a["action"] for a in client.get("/api/audit").json()]
    assert "user.created" in actions and "auth.login" in actions


def test_login_rate_limit(client):
    c = TestClient(client.app)
    codes = [c.post("/api/auth/login", json={"email": "admin@example.com", "password": "nope-nope-nope"}).status_code
             for _ in range(12)]
    assert 429 in codes


def test_health(client):
    assert client.get("/health/live").json() == {"status": "ok"}
    r = client.get("/health/ready")
    assert r.status_code == 200 and r.json()["checks"] == {"database": "ok", "redis": "ok"}

"""Security promises of user-product sign-in: expiry, single use, cookies, CSRF,
CORS, rate-limit recovery and no account discovery.

Runs the real application on SQLite. Time is moved by patching the clocks the
code reads; nothing here sleeps, sends email or uses the network.
"""

from datetime import timedelta
from http.cookies import SimpleCookie
from types import SimpleNamespace

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api import ratelimit
from api.app import create_app
from api.routers import user_auth
from api.user_product import auth
from api.user_product.accounts import create_account_workspace
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database
from api.user_product.models import AccountToken, Base, utc_now
from api.user_product.security import USER_CSRF_COOKIE, USER_SESSION_COOKIE

AUTH = "/api/user/v1/auth"
ME = f"{AUTH}/me"
PASSWORD = "correct-horse-battery"
NEW_PASSWORD = "replacement-horse-battery"
PASSWORD_HASH = auth.hash_password(PASSWORD)
MINUTE = timedelta(minutes=1)

# State-changing routes that work without a session, so there is no CSRF token
# yet. Adding a route here is a security decision.
NO_SESSION_YET = {
    # The link in a match email: its own secret token is the permission.
    ("POST", "/api/user/v1/match-digest/stop"),
    ("POST", f"{AUTH}/signup"),
    ("POST", f"{AUTH}/verify-email"),
    ("POST", f"{AUTH}/login"),
    ("POST", f"{AUTH}/password-reset"),
    ("POST", f"{AUTH}/password-reset/confirm"),
}


class World:
    """The application, its database, its captured email and its clocks."""

    def __init__(self, client, app, database, events):
        self.client, self.app, self.database, self.events = client, app, database, events
        self.elapsed = timedelta(0)  # added to the clock behind links and sessions
        self.ticks = 1000.0  # the rate limiter's clock
        self.links = {}

    async def send_verification(self, *, email, raw_token):
        self.events.append("email")
        self.links[email] = raw_token

    send_password_reset = send_verification

    def request(self, method, path, *, cookies=None, headers=None, **kwargs):
        """Send exactly these cookies: the client's own jar is always empty."""
        self.client.cookies.clear()
        sent = dict(headers or {})
        if cookies:
            sent["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
        return self.client.request(method, path, headers=sent, **kwargs)

    def post(self, path, **body):
        return self.request("POST", f"{AUTH}/{path}", json=body)

    def add_account(self, email, *, verified=True):
        async def add():
            async with self.database.transaction() as session:
                account, _ = await create_account_workspace(
                    session, email=email, password_hash=PASSWORD_HASH)
                account.is_email_verified = verified

        self.client.portal.call(add)
        return email

    def login(self, email, password=PASSWORD):
        return self.post("login", email=email, password=password)

    def sign_in(self, email, password=PASSWORD):
        response = self.login(email, password)
        assert response.status_code == 200, response.text
        return dict(response.cookies)

    def status(self, cookies):
        return self.request("GET", ME, cookies=cookies).status_code

    def reset_link(self, email):
        assert self.post("password-reset", email=email).status_code == 202
        return self.links.pop(email)

    def row_counts(self):
        async def count():
            async with self.database.transaction() as session:
                return {table.name: await session.scalar(select(func.count()).select_from(table))
                        for table in Base.metadata.sorted_tables}

        return self.client.portal.call(count)


@pytest.fixture
def make_world(tmp_path, monkeypatch):
    opened = []

    def make(base_url="https://testserver"):
        database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'auth-security.db'}")
        app, events = create_app(), []

        async def recorded(scope, receive, send):
            async def note(message):
                if message["type"] == "http.response.body" and message.get("body"):
                    events.append("answer")
                await send(message)

            await app(scope, receive, note)

        client = TestClient(recorded, base_url=base_url)
        client.__enter__()
        opened.append((client, database))

        async def create_schema():
            async with database.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

        client.portal.call(create_schema)
        world = World(client, app, database, events)
        # Set after start-up, which fills these in from the environment.
        app.state.user_product_database = database
        app.state.user_product_email_sender = world
        app.state.user_product_secret_custody = None
        monkeypatch.setattr(auth, "utc_now", lambda: utc_now() + world.elapsed)
        # Replace the module's name only: asyncio reads time.monotonic itself.
        monkeypatch.setattr(ratelimit, "time", SimpleNamespace(monotonic=lambda: world.ticks))
        return world

    for name in ("API_CORS_ORIGINS", "TRUST_PROXY_HEADERS", "USER_SESSION_COOKIE_SECURE",
                 "USER_SESSION_TTL_HOURS"):
        monkeypatch.delenv(name, raising=False)
    limiters = (user_auth._login_limiter, user_auth._signup_limiter)
    for limiter in limiters:
        limiter.reset()
    yield make
    for client, database in opened:
        client.portal.call(database.dispose)
        client.__exit__(None, None, None)
    for limiter in limiters:
        limiter.reset()


@pytest.fixture
def world(make_world):
    return make_world()


# ==== Links in email =========================================================


def test_verification_link_works_once_and_expires_after_a_day(world):
    for email in ("early@example.test", "late@example.test"):
        assert world.post("signup", email=email, password=PASSWORD).status_code == 202

    world.elapsed = timedelta(hours=24) - MINUTE
    assert world.post("verify-email", token=world.links["early@example.test"]).status_code == 200
    assert world.post("verify-email", token=world.links["early@example.test"]).status_code == 400

    world.elapsed = timedelta(hours=24) + MINUTE
    assert world.post("verify-email", token=world.links["late@example.test"]).status_code == 400
    assert world.login("late@example.test").status_code == 403  # still unverified
    assert world.login("early@example.test").status_code == 200


def test_reset_link_works_once_and_expires_after_an_hour(world):
    email = world.add_account("person@example.test")
    link = world.reset_link(email)
    world.elapsed = timedelta(hours=1) + MINUTE
    assert world.post("password-reset/confirm", token=link, password=NEW_PASSWORD).status_code == 400
    assert world.login(email).status_code == 200  # the password did not change

    link = world.reset_link(email)
    world.elapsed += timedelta(hours=1) - MINUTE
    assert world.post("password-reset/confirm", token=link, password=NEW_PASSWORD).status_code == 200
    again = world.post("password-reset/confirm", token=link, password="third-horse-battery")
    assert again.status_code == 400
    assert world.login(email, NEW_PASSWORD).status_code == 200


def test_a_link_for_one_purpose_is_refused_for_the_other(world):
    email = world.add_account("person@example.test", verified=False)
    assert world.post("verify-email", token=world.reset_link(email)).status_code == 400
    assert world.login(email).status_code == 403


def test_two_requests_at_the_same_moment_cannot_both_use_a_link(world, monkeypatch):
    """The second request runs entirely between the first one's read and write."""
    email = world.add_account("person@example.test")
    link = world.reset_link(email)
    read, overtaken = AsyncSession.scalar, []

    async def read_then_be_overtaken(self, *args, **kwargs):
        row = await read(self, *args, **kwargs)
        if isinstance(row, AccountToken) and not overtaken:
            overtaken.append(True)
            async with world.database.transaction() as session:
                await auth.reset_password(session, raw_token=link, new_password=NEW_PASSWORD)
        return row

    monkeypatch.setattr(AsyncSession, "scalar", read_then_be_overtaken)
    late = world.post("password-reset/confirm", token=link, password="third-horse-battery")
    assert overtaken
    assert late.status_code == 400
    assert world.login(email, NEW_PASSWORD).status_code == 200


# ==== Sessions and cookies ===================================================


def test_session_expires_on_the_server(world):
    cookies = world.sign_in(world.add_account("person@example.test"))
    world.elapsed = timedelta(hours=168) - MINUTE
    assert world.status(cookies) == 200
    world.elapsed = timedelta(hours=168) + MINUTE
    assert world.status(cookies) == 401
    assert world.request("GET", "/api/user/v1/profile", cookies=cookies).status_code == 401


@pytest.mark.parametrize(("base_url", "configured"), [
    ("https://testserver", None),
    ("http://testserver", "true"),  # TLS ends at a proxy the server does not know about
])
def test_cookie_flags(make_world, monkeypatch, base_url, configured):
    world = make_world(base_url)
    if configured:
        monkeypatch.setenv("USER_SESSION_COOKIE_SECURE", configured)
    response = world.login(world.add_account("person@example.test"))
    cookies = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        cookies.load(header)
    assert set(cookies) == {USER_SESSION_COOKIE, USER_CSRF_COOKIE}
    for cookie in cookies.values():
        assert cookie["secure"] is True
        assert cookie["samesite"].lower() == "lax"
        assert cookie["domain"] == ""  # this host only
        assert int(cookie["max-age"]) == 168 * 3600
    assert cookies[USER_SESSION_COOKIE]["httponly"] is True
    assert not cookies[USER_CSRF_COOKIE]["httponly"]  # the page must read this one


def test_password_reset_ends_every_session_of_that_account_only(world):
    email = world.add_account("person@example.test")
    devices = [world.sign_in(email), world.sign_in(email)]
    stranger = world.sign_in(world.add_account("stranger@example.test"))

    link = world.reset_link(email)
    # Anyone can ask for a reset, so asking must not sign the owner out.
    assert [world.status(device) for device in devices] == [200, 200]

    assert world.post("password-reset/confirm", token=link, password=NEW_PASSWORD).status_code == 200
    assert [world.status(device) for device in devices] == [401, 401]
    assert world.status(stranger) == 200


def test_a_sign_in_overtaken_by_a_password_reset_gets_no_session(world, monkeypatch):
    email = world.add_account("person@example.test")
    link = world.reset_link(email)
    check = user_auth.authenticate_account

    async def check_then_be_overtaken(session, **credentials):
        found = await check(session, **credentials)
        async with world.database.transaction() as other:
            await auth.reset_password(other, raw_token=link, new_password=NEW_PASSWORD)
        return found

    monkeypatch.setattr(user_auth, "authenticate_account", check_then_be_overtaken)
    late = world.login(email)
    assert late.status_code == 401 and "set-cookie" not in late.headers
    monkeypatch.setattr(user_auth, "authenticate_account", check)
    assert world.login(email, NEW_PASSWORD).status_code == 200


# ==== Rate limit =============================================================


def test_sign_in_limit_blocks_then_recovers(world):
    email = world.add_account("person@example.test")
    other = world.add_account("other@example.test")
    for _ in range(8):
        assert world.login(email, "wrong-horse-battery").status_code == 401

    blocked = world.login(f"  {email.upper()} ")  # right password, same address
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "600"
    assert "set-cookie" not in blocked.headers
    assert world.login(other).status_code == 200

    world.ticks += 599
    assert world.login(email).status_code == 429
    world.ticks += 2
    assert world.login(email).status_code == 200


# ==== Requests from other sites ==============================================


@pytest.mark.parametrize("origin", [
    "https://evil.example", "http://localhost.evil.example", "https://testserver.evil.example", "null",
])
def test_another_origin_gets_no_cors_permission(world, origin):
    cookies = world.sign_in(world.add_account("person@example.test"))
    read = world.request("GET", ME, cookies=cookies, headers={"Origin": origin})
    assert read.status_code == 200  # really signed in; the browser withholds the answer
    preflight = world.request("OPTIONS", "/api/user/v1/profile", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "content-type,x-csrf-token",
    })
    assert preflight.status_code == 400
    # Without this header a browser ignores Access-Control-Allow-Credentials.
    for response in (read, preflight):
        assert "access-control-allow-origin" not in response.headers


def _uses_user_database(dependant):
    return dependant.call is get_user_database or any(
        _uses_user_database(child) for child in dependant.dependencies)


def _state_changing_user_routes(app):
    """Read from the running application, so a new route is included by itself."""
    found = set()
    for route in iter_route_contexts(app.routes):
        path = route.path or ""
        dependant = getattr(route, "dependant", None)
        if path.startswith("/api/user/") or (dependant and _uses_user_database(dependant)):
            found |= {(method, path) for method in set(route.methods or ()) - {"GET", "HEAD", "OPTIONS"}}
    return found


def test_every_state_changing_route_refuses_missing_or_wrong_csrf(world):
    routes = _state_changing_user_routes(world.app)
    assert NO_SESSION_YET < routes, "an exempt route is gone, or the route list is empty"
    protected = sorted(routes - NO_SESSION_YET)
    # One known route from each end, so a broken walk cannot pass unnoticed.
    assert {("POST", f"{AUTH}/logout"), ("POST", "/api/user/v1/account/delete")} < set(protected)

    signed_in = world.sign_in(world.add_account("person@example.test"))
    token = signed_in[USER_CSRF_COOKIE]
    session_only = {USER_SESSION_COOKIE: signed_in[USER_SESSION_COOKIE]}
    attempts = {
        "no header": (signed_in, None),
        "empty header": (signed_in, ""),
        "wrong header": (signed_in, "x" * len(token)),
        "header that is not ASCII": (signed_in, b"\xe9" * len(token)),
        "no cookie": (session_only, token),
        "empty cookie and header": ({**session_only, USER_CSRF_COOKIE: ""}, ""),
    }
    before = world.row_counts()
    accepted = []
    for method, path in protected:
        for name, (cookies, header) in attempts.items():
            headers = {} if header is None else {"X-CSRF-Token": header}
            response = world.request(method, path, cookies=cookies, headers=headers, json={})
            if (response.status_code, response.text) != (403, '{"detail":"CSRF validation failed"}'):
                accepted.append((method, path, name, response.status_code))
    assert accepted == []
    assert world.row_counts() == before
    assert world.status(signed_in) == 200


# ==== Account discovery ======================================================


def _answer(response):
    return response.status_code, response.text, sorted(response.headers.items())


def test_sign_in_and_reset_answers_do_not_reveal_an_account(world):
    verified = world.add_account("verified@example.test")
    unverified = world.add_account("unverified@example.test", verified=False)
    emails = (verified, unverified, "nobody@example.test")

    # Up to and past the limit, because the limit must not tell them apart.
    sign_ins = [[_answer(world.login(email, "wrong-horse-battery")) for _ in range(9)]
                for email in emails]
    assert [answer[0] for answer in sign_ins[0]] == [401] * 8 + [429]
    assert sign_ins[1] == sign_ins[0] and sign_ins[2] == sign_ins[0]

    resets = [[_answer(world.post("password-reset", email=email)) for _ in range(5)]
              for email in emails]
    assert [answer[0] for answer in resets[0]] == [202] * 4 + [429]
    assert resets[1] == resets[0] and resets[2] == resets[0]
    assert set(world.links) == {verified, unverified}


def test_sign_in_does_the_same_password_work_for_an_unknown_account(world, monkeypatch):
    email = world.add_account("person@example.test")
    checked, check = [], auth.password_matches

    def counted(password_hash, password):
        checked.append(password_hash.split("$")[:4])  # algorithm, version and cost
        return check(password_hash, password)

    monkeypatch.setattr(auth, "password_matches", counted)
    world.login(email, "wrong-horse-battery")
    world.login("nobody@example.test", "wrong-horse-battery")
    assert len(checked) == 2 and checked[0] == checked[1]


def test_reset_answers_before_it_sends_the_email(world):
    """Mail takes seconds; waiting for it would show that the account exists."""
    email = world.add_account("person@example.test")
    world.events.clear()
    assert world.post("password-reset", email=email).status_code == 202
    assert world.events == ["answer", "email"]


def test_sign_up_does_the_same_work_for_a_known_email(world, monkeypatch):
    known = world.add_account("person@example.test")
    hashed, make_hash = [], auth.hash_password

    def counted(password):
        hashed.append(password)
        return make_hash(password)

    monkeypatch.setattr(user_auth, "hash_password", counted)
    world.events.clear()
    assert _answer(world.post("signup", email=known, password=NEW_PASSWORD)) == _answer(
        world.post("signup", email="new@example.test", password=NEW_PASSWORD))
    assert len(hashed) == 2
    assert world.events == ["answer", "answer", "email"]

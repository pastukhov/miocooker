# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Account linking over loopback, with no Xiaomi credentials or physical cooker."""

import asyncio
import base64
import hashlib
import html
import logging
import re
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from miocooker.alice import auth


REDIRECT = "https://social.yandex.net/broker/redirect"
PASSWORD = "a separate owner password"
ALREADY_SUBMITTED = "This form was already submitted; return to the app or start the linking again"


@pytest.fixture(scope="module")
def password_hash():
  return auth.hash_password(PASSWORD)


@pytest.fixture
async def oauth(tmp_path, password_hash):
  config = SimpleNamespace(
    client_id="private-cooker", client_secret="client-secret-" + "x" * 32,
    username="artem", password_hash=password_hash, public_url="https://alice.example.test",
    user_id="owner", database=tmp_path / "private" / "alice.sqlite3",
  )
  store = auth.OAuthStore(config.database, config.user_id)
  app = web.Application(client_max_size=16 * 1024)
  auth.install_oauth(app, config, store)
  client = TestClient(TestServer(app))
  await client.start_server()
  yield SimpleNamespace(config=config, store=store, client=client)
  await client.close()
  store.close()


def authorize_params(**extra):
  return {"client_id": "private-cooker", "response_type": "code", "redirect_uri": REDIRECT,
          "state": "binding + state / кириллица", "scope": "miocooker", **extra}


async def login_form(oauth, **extra):
  response = await oauth.client.get("/oauth/authorize", params=authorize_params(**extra))
  assert response.status == 200
  page = await response.text()
  nonce = html.unescape(re.search(r'name="nonce" value="([^"]+)"', page).group(1))
  cookie = response.cookies[auth.COOKIE_NAME]
  assert cookie["secure"] and cookie["httponly"]
  assert cookie["samesite"] == "Lax" and cookie["path"] == "/"
  return nonce, {"Cookie": f"{auth.COOKIE_NAME}={cookie.value}",
                 "Origin": oauth.config.public_url}


async def get_code(oauth, **extra):
  nonce, headers = await login_form(oauth, **extra)
  response = await oauth.client.post(
    "/oauth/authorize", data={"nonce": nonce, "username": "artem", "password": PASSWORD},
    headers=headers, allow_redirects=False,
  )
  assert response.status == 302, await response.text()
  parsed = urlsplit(response.headers["Location"])
  assert parsed.scheme + "://" + parsed.netloc + parsed.path == REDIRECT
  query = parse_qs(parsed.query)
  assert query["state"] == [authorize_params()["state"]]
  assert query["client_id"] == [oauth.config.client_id]
  assert query["scope"] == [extra.get("scope", "miocooker")]
  return query["code"][0]


async def exchange(oauth, code, **extra):
  return await oauth.client.post("/oauth/token", data={
    "grant_type": "authorization_code", "client_id": oauth.config.client_id,
    "client_secret": oauth.config.client_secret, "code": code, "redirect_uri": REDIRECT, **extra,
  })


async def refresh(oauth, value, **extra):
  return await oauth.client.post("/oauth/token", data={
    "grant_type": "refresh_token", "client_id": oauth.config.client_id,
    "client_secret": oauth.config.client_secret, "refresh_token": value, **extra,
  })


def test_password_hash_is_salted_and_checks_unicode(password_hash):
  assert password_hash != auth.hash_password(PASSWORD)
  assert auth.verify_password(PASSWORD, password_hash)
  assert not auth.verify_password("wrong password", password_hash)
  encoded = auth.hash_password("пароль для мультиварки 🔐")
  assert auth.verify_password("пароль для мультиварки 🔐", encoded)
  assert not auth.verify_password("anything", "broken:hash")


async def test_authorization_code_access_and_refresh_survive_restart(oauth):
  code = await get_code(oauth)
  response = await exchange(oauth, code)
  assert response.status == 200
  assert response.headers["Cache-Control"] == "no-store"
  tokens = await response.json()
  assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 3600
  assert tokens["scope"] == "miocooker"
  assert oauth.store.authorize_access(tokens["access_token"])
  assert oauth.store.is_linked()
  assert not oauth.store.authorize_access(tokens["refresh_token"])
  assert not oauth.store.authorize_access("wrong token")
  reopened = auth.OAuthStore(oauth.config.database, "owner")
  try:
    assert reopened.authorize_access(tokens["access_token"])
    assert reopened.is_linked()
  finally:
    reopened.close()
  data = oauth.config.database.read_bytes()
  assert all(value.encode() not in data for value in (code, tokens["access_token"], tokens["refresh_token"], PASSWORD))
  assert oauth.config.database.stat().st_mode & 0o777 == 0o600
  assert oauth.config.database.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("scope", ["read:state", "miocooker read:state", "*"])
async def test_authorization_rejects_unknown_scopes(oauth, scope):
  response = await oauth.client.get("/oauth/authorize", params=authorize_params(scope=scope))
  assert response.status == 400
  assert (await response.json())["error"] == "invalid_scope"
  assert "Location" not in response.headers


@pytest.mark.parametrize("scope", [None, ""])
async def test_missing_or_empty_scope_defaults_to_miocooker(oauth, scope):
  params = authorize_params()
  if scope is None:
    del params["scope"]
  else:
    params["scope"] = scope
  response = await oauth.client.get("/oauth/authorize", params=params)
  assert response.status == 200
  cookie = response.cookies[auth.COOKIE_NAME].value
  response = await oauth.client.post("/oauth/authorize", data={
    "nonce": cookie, "username": "artem", "password": PASSWORD,
  }, headers={"Cookie": f"{auth.COOKIE_NAME}={cookie}", "Origin": oauth.config.public_url},
    allow_redirects=False)
  assert response.status == 302
  redirect = parse_qs(urlsplit(response.headers["Location"]).query)
  assert redirect["scope"] == ["miocooker"]
  tokens = await (await exchange(oauth, redirect["code"][0])).json()
  assert tokens["scope"] == "miocooker"


@pytest.mark.parametrize("scope", ["", "miocooker"])
async def test_code_and_refresh_accept_only_the_supported_scope(oauth, scope):
  code = await get_code(oauth)
  invalid = await exchange(oauth, code, scope="read:state")
  assert invalid.status == 400
  assert (await invalid.json())["error"] == "invalid_scope"
  response = await exchange(oauth, code, scope=scope)
  assert response.status == 200
  tokens = await response.json()
  assert tokens["scope"] == "miocooker"
  invalid = await refresh(oauth, tokens["refresh_token"], scope="read:state")
  assert invalid.status == 400
  assert (await invalid.json())["error"] == "invalid_scope"
  assert oauth.store.authorize_access(tokens["access_token"])
  response = await refresh(oauth, tokens["refresh_token"], scope=scope)
  assert response.status == 200
  assert (await response.json())["scope"] == "miocooker"


async def test_code_is_single_use_and_bound_to_redirect_and_client(oauth):
  code = await get_code(oauth)
  wrong = await exchange(oauth, code, redirect_uri="https://attacker.example/")
  assert wrong.status == 400
  assert (await wrong.json())["error"] == "invalid_grant"
  wrong_client = await exchange(oauth, code, client_secret="wrong")
  assert wrong_client.status == 401
  assert (await wrong_client.json())["error"] == "invalid_client"
  assert (await exchange(oauth, code)).status == 200
  replay = await exchange(oauth, code)
  assert replay.status == 400 and (await replay.json())["error"] == "invalid_grant"


async def test_refresh_rotates_and_retires_access_tokens(oauth):
  first = await (await exchange(oauth, await get_code(oauth))).json()
  response = await refresh(oauth, first["refresh_token"])
  assert response.status == 200
  second = await response.json()
  assert second["refresh_token"] != first["refresh_token"]
  assert second["access_token"] != first["access_token"]
  assert not oauth.store.authorize_access(first["access_token"])
  assert oauth.store.authorize_access(second["access_token"])
  assert (await refresh(oauth, first["refresh_token"])).status == 400
  oauth.store.revoke_all()
  assert not oauth.store.is_linked()
  assert not oauth.store.authorize_access(second["access_token"])
  assert (await refresh(oauth, second["refresh_token"])).status == 400


async def test_expired_code_access_and_refresh_are_rejected(oauth, monkeypatch):
  clock = [1_800_000_000.0]
  monkeypatch.setattr(auth.time, "time", lambda: clock[0])
  code = await get_code(oauth)
  clock[0] += 301
  assert (await exchange(oauth, code)).status == 400
  tokens = await (await exchange(oauth, await get_code(oauth))).json()
  clock[0] += 3601
  assert not oauth.store.authorize_access(tokens["access_token"])
  assert oauth.store.is_linked()
  clock[0] += 31 * 86400
  assert not oauth.store.is_linked()
  assert (await refresh(oauth, tokens["refresh_token"])).status == 400


@pytest.mark.parametrize("extra", [
  {"redirect_uri": "https://social.yandex.net/broker/redirect?next=https://attacker.example"},
  {"redirect_uri": "https://social.yandex.net.attacker.example/broker/redirect"},
  {"redirect_uri": "http://social.yandex.net/broker/redirect"},
  {"client_id": "another-client"}, {"response_type": "token"},
  {"code_challenge": "x" * 43, "code_challenge_method": "plain"},
])
async def test_authorize_rejects_bad_client_redirect_or_flow_without_redirect(oauth, extra):
  response = await oauth.client.get("/oauth/authorize", params=authorize_params(**extra), allow_redirects=False)
  assert response.status == 400
  assert "Location" not in response.headers


@pytest.mark.parametrize("change", ["missing-cookie", "wrong-cookie", "cross-origin", "extra-redirect"])
async def test_login_rejects_csrf_and_client_controlled_redirect(oauth, change):
  nonce, headers = await login_form(oauth)
  values = {"nonce": nonce, "username": "artem", "password": PASSWORD}
  if change == "missing-cookie":
    headers.pop("Cookie")
  elif change == "wrong-cookie":
    headers["Cookie"] = f"{auth.COOKIE_NAME}=wrong"
  elif change == "cross-origin":
    headers["Origin"] = "https://attacker.example"
  else:
    values["redirect_uri"] = "https://attacker.example"
  response = await oauth.client.post("/oauth/authorize", data=values, headers=headers, allow_redirects=False)
  assert response.status in (400, 403)
  assert "Location" not in response.headers
  assert not oauth.store.is_linked()


@pytest.mark.parametrize("change,reason", [
  ("missing-cookie", "no session cookie"),
  ("wrong-cookie", "session cookie does not match the form"),
  ("cross-origin", "Origin header https://attacker.example is not the public URL"),
])
async def test_refused_login_names_the_reason_in_the_log_but_no_secret(oauth, caplog, change, reason):
  """The visitor sees a generic refusal; the log says which check failed."""
  nonce, headers = await login_form(oauth)
  values = {"nonce": nonce, "username": "artem", "password": PASSWORD}
  if change == "missing-cookie":
    headers.pop("Cookie")
  elif change == "wrong-cookie":
    headers["Cookie"] = f"{auth.COOKIE_NAME}=wrong"
  else:
    headers["Origin"] = "https://attacker.example"
  with caplog.at_level(logging.WARNING, logger="miocooker.alice.auth"):
    response = await oauth.client.post("/oauth/authorize", data=values, headers=headers, allow_redirects=False)
  assert response.status == 403 and await response.text() == "Invalid login session"
  assert reason in caplog.text and nonce not in caplog.text and PASSWORD not in caplog.text


async def test_login_log_shows_the_whole_attempt_but_no_secret(oauth, caplog):
  """A form that was shown, a password that was wrong and a login that was
  accepted each leave a line: a refusal alone does not say whether the form
  reached the browser at all or was already submitted once."""
  oauth.client.session.headers["User-Agent"] = "test-agent/1"
  with caplog.at_level(logging.INFO, logger="miocooker.alice.auth"):
    nonce, headers = await login_form(oauth)
    response = await oauth.client.post("/oauth/authorize", headers=headers, data={
      "nonce": nonce, "username": "artem", "password": "not " + PASSWORD,
    }, allow_redirects=False)
    assert response.status == 401
    nonce, headers = await login_form(oauth)
    response = await oauth.client.post(
      "/oauth/authorize", headers=headers, data={"nonce": nonce, "username": "artem", "password": PASSWORD},
      allow_redirects=False,
    )
    assert response.status == 302
  assert [record.getMessage() for record in caplog.records] == [
    "Login form shown (User-Agent: test-agent/1)", "Login refused: wrong username or password",
    "Login form shown (User-Agent: test-agent/1)", "Login accepted: the redirect to Yandex is issued"]
  assert PASSWORD not in caplog.text and nonce not in caplog.text


async def test_state_goes_back_to_yandex_as_it_came(oauth):
  """Decoding a state and encoding it again can spell it differently: a raw ":"
  becomes "%3A". The client must get its own bytes back."""
  query = urlencode({name: value for name, value in authorize_params().items() if name != "state"})
  response = await oauth.client.get(f"/oauth/authorize?{query}&state=a%2Bb:c/d=e")
  assert response.status == 200
  cookie = response.cookies[auth.COOKIE_NAME]
  nonce = html.unescape(re.search(r'name="nonce" value="([^"]+)"', await response.text()).group(1))
  response = await oauth.client.post(
    "/oauth/authorize", data={"nonce": nonce, "username": "artem", "password": PASSWORD},
    headers={"Cookie": f"{auth.COOKIE_NAME}={cookie.value}", "Origin": oauth.config.public_url},
    allow_redirects=False,
  )
  assert response.status == 302
  assert "state=a%2Bb:c/d=e&client_id=private-cooker&scope=miocooker" in response.headers["Location"]


async def test_a_state_stored_decoded_by_an_earlier_adapter_still_goes_back_encoded(oauth):
  state = "decoded state / кириллица"
  nonce = oauth.store.begin_login(oauth.config.client_id, REDIRECT, state, None, "miocooker")
  response = await oauth.client.post(
    "/oauth/authorize", data={"nonce": nonce, "username": "artem", "password": PASSWORD},
    headers={"Cookie": f"{auth.COOKIE_NAME}={nonce}", "Origin": oauth.config.public_url},
    allow_redirects=False,
  )
  assert response.status == 302
  assert parse_qs(urlsplit(response.headers["Location"]).query)["state"] == [state]


async def test_form_sent_again_after_a_login_is_told_so(oauth, monkeypatch):
  """After a login the app brings the browser back to the form, which sends
  itself again without its deleted cookie. The repeat is not an invalid session;
  it is forgotten with the form's lifetime and by a revocation."""
  clock = [auth.time.time()]
  monkeypatch.setattr(auth.time, "time", lambda: clock[0])

  async def sign_in():
    nonce, headers = await login_form(oauth)
    response = await oauth.client.post(
      "/oauth/authorize", headers=headers, data={"nonce": nonce, "username": "artem", "password": PASSWORD},
      allow_redirects=False,
    )
    assert response.status == 302
    # The browser that comes back to the form no longer holds the cookie of the login.
    return {"nonce": nonce, "username": "artem", "password": PASSWORD}

  values = await sign_in()
  repeated = await oauth.client.post("/oauth/authorize", data=values, allow_redirects=False)
  assert repeated.status == 403 and await repeated.text() == ALREADY_SUBMITTED
  oauth.store.revoke_all()
  repeated = await oauth.client.post("/oauth/authorize", data=values, allow_redirects=False)
  assert repeated.status == 403 and await repeated.text() == "Invalid login session"
  values = await sign_in()
  clock[0] += 301
  repeated = await oauth.client.post("/oauth/authorize", data=values, allow_redirects=False)
  assert repeated.status == 403 and await repeated.text() == "Invalid login session"
  values = await sign_in()
  repeated = await oauth.client.post("/oauth/authorize", data=values, allow_redirects=False)
  assert repeated.status == 403 and await repeated.text() == ALREADY_SUBMITTED


async def test_token_log_names_what_came_and_what_refused_it_but_no_secret(oauth, caplog):
  """The owner never sees the step where Yandex redeems the code: the log says
  which parameters came and which check refused them."""
  code = await get_code(oauth)
  wrong_secret = "not " + oauth.config.client_secret
  with caplog.at_level(logging.INFO, logger="miocooker.alice.auth"):
    response = await oauth.client.post("/oauth/token", data={
      "grant_type": "authorization_code", "client_id": oauth.config.client_id,
      "client_secret": wrong_secret, "code": code, "redirect_uri": REDIRECT,
    })
    assert response.status == 401
    response = await exchange(oauth, code)
    assert response.status == 200
    response = await refresh(oauth, (await response.json())["refresh_token"])
    assert response.status == 200
  assert [record.getMessage() for record in caplog.records] == [
    "Token request: grant_type authorization_code; parameters client_id client_secret code grant_type redirect_uri;"
    " credentials in body",
    "Token request refused: invalid_client",
    "Token request: grant_type authorization_code; parameters client_id client_secret code grant_type redirect_uri;"
    " credentials in body",
    "Token issued: authorization_code",
    "Token request: grant_type refresh_token; parameters client_id client_secret grant_type refresh_token;"
    " credentials in body",
    "Token issued: refresh_token",
  ]
  assert code not in caplog.text and oauth.config.client_secret not in caplog.text


async def test_requests_sent_to_the_wrong_oauth_endpoint_are_named_in_the_log(oauth, caplog):
  """A token URL typed as the authorization URL in the console sends the code
  exchange to the form endpoint: the log shows the parameter names, never values."""
  with caplog.at_level(logging.WARNING, logger="miocooker.alice.auth"):
    response = await oauth.client.post("/oauth/authorize", data={
      "grant_type": "authorization_code", "code": "c" * 43, "client_id": oauth.config.client_id,
      "client_secret": oauth.config.client_secret, "redirect_uri": REDIRECT,
    })
    assert response.status == 400
    response = await oauth.client.get("/oauth/authorize", params=authorize_params(client_id="another-app"))
    assert response.status == 400
  assert [record.getMessage() for record in caplog.records] == [
    "Login refused: unexpected fields client_id client_secret code grant_type redirect_uri",
    "Authorization request refused: invalid_request; parameters client_id redirect_uri response_type scope state",
  ]
  assert oauth.config.client_secret not in caplog.text


async def test_login_form_keeps_the_origin_a_browser_sends(oauth):
  """A page served with `Referrer-Policy: no-referrer` has its form posted by a
  browser with `Origin: null`: Fetch ties the header to the policy. The login
  would then refuse every real browser. check_alice_browser.py covers the real
  browser; this pins the header it depends on."""
  response = await oauth.client.get("/oauth/authorize", params=authorize_params())
  assert response.status == 200
  assert response.headers["Referrer-Policy"] == "strict-origin"
  assert response.headers["X-Frame-Options"] == "DENY"  # the other hardening stays
  nonce, headers = await login_form(oauth)
  response = await oauth.client.post(
    "/oauth/authorize", data={"nonce": nonce, "username": "artem", "password": PASSWORD},
    headers=headers, allow_redirects=False,
  )
  assert response.status == 302
  assert response.headers["Referrer-Policy"] == "no-referrer"  # Yandex gets no referrer
  response = await oauth.client.post("/oauth/token", data={"grant_type": "refresh_token"})
  assert response.headers["Referrer-Policy"] == "no-referrer"


async def test_nonce_is_one_use_and_bad_password_does_not_issue_code(oauth):
  nonce, headers = await login_form(oauth)
  response = await oauth.client.post("/oauth/authorize", headers=headers, data={
    "nonce": nonce, "username": "artem", "password": "wrong",
  }, allow_redirects=False)
  assert response.status == 401 and "Location" not in response.headers
  response = await oauth.client.post("/oauth/authorize", headers=headers, data={
    "nonce": nonce, "username": "artem", "password": PASSWORD,
  }, allow_redirects=False)
  assert response.status == 403 and "Location" not in response.headers


async def test_expired_login_form_cannot_issue_code(oauth, monkeypatch):
  clock = [1_800_000_000.0]
  monkeypatch.setattr(auth.time, "time", lambda: clock[0])
  nonce, headers = await login_form(oauth)
  clock[0] += 301
  response = await oauth.client.post("/oauth/authorize", headers=headers, data={
    "nonce": nonce, "username": "artem", "password": PASSWORD,
  }, allow_redirects=False)
  assert response.status == 403 and "Location" not in response.headers


async def test_login_bruteforce_is_rate_limited(oauth):
  for _ in range(10):
    nonce, headers = await login_form(oauth)
    response = await oauth.client.post("/oauth/authorize", headers=headers, data={
      "nonce": nonce, "username": "wrong-owner", "password": "wrong password",
    }, allow_redirects=False)
    assert response.status == 401
  nonce, headers = await login_form(oauth)
  blocked = await oauth.client.post("/oauth/authorize", headers=headers, data={
    "nonce": nonce, "username": "artem", "password": PASSWORD,
  }, allow_redirects=False)
  assert blocked.status == 429 and int(blocked.headers["Retry-After"]) > 0


async def test_client_auth_accepts_basic_without_mixed_credentials(oauth):
  code = await get_code(oauth)
  basic = base64.b64encode(f"{oauth.config.client_id}:{oauth.config.client_secret}".encode()).decode()
  values = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT}
  headers = {"Authorization": f"Basic {basic}"}
  mixed = await oauth.client.post("/oauth/token", data={**values, "client_id": oauth.config.client_id}, headers=headers)
  assert mixed.status == 401
  response = await oauth.client.post("/oauth/token", data=values, headers=headers)
  assert response.status == 200


async def test_pkce_s256_verifier_is_checked(oauth):
  verifier = "a" * 64
  challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
  code = await get_code(oauth, code_challenge=challenge, code_challenge_method="S256")
  assert (await exchange(oauth, code, code_verifier="b" * 64)).status == 400
  assert (await exchange(oauth, code, code_verifier=verifier)).status == 200


async def test_duplicate_parameters_and_oversized_forms_are_refused(oauth):
  response = await oauth.client.get("/oauth/authorize", params=[
    *authorize_params().items(), ("redirect_uri", "https://attacker.example"),
  ])
  assert response.status == 400
  response = await oauth.client.post("/oauth/token", data="client_id=one&client_id=two",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
  assert response.status == 400
  response = await oauth.client.post("/oauth/token", data="x=" + "a" * 9000,
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
  assert response.status == 413
  response = await oauth.client.post("/oauth/token", json={"grant_type": "refresh_token"})
  assert response.status == 415


async def test_auth_error_responses_never_cache_or_reflect_credentials(oauth):
  secret = "private-secret-marker"
  response = await oauth.client.post("/oauth/token", data={
    "grant_type": "authorization_code", "client_id": "bad", "client_secret": secret,
    "code": secret, "redirect_uri": REDIRECT,
  })
  assert response.status == 401
  assert response.headers["Cache-Control"] == "no-store"
  assert response.headers["Referrer-Policy"] == "no-referrer"
  assert secret not in await response.text()


async def test_different_owner_cannot_use_existing_tokens(oauth):
  tokens = await (await exchange(oauth, await get_code(oauth))).json()
  other = auth.OAuthStore(oauth.config.database, "another-owner")
  try:
    assert not other.authorize_access(tokens["access_token"])
    assert not other.is_linked()
  finally:
    other.close()


async def test_unlink_during_password_check_cannot_resurrect_login(oauth, monkeypatch):
  nonce, headers = await login_form(oauth)
  entered, release = threading.Event(), threading.Event()
  verify = auth.verify_password

  def delayed_verify(password, encoded):
    entered.set()
    if not release.wait(5):
      raise RuntimeError("Password verifier was not released")
    return verify(password, encoded)

  monkeypatch.setattr(auth, "verify_password", delayed_verify)
  request = asyncio.create_task(oauth.client.post("/oauth/authorize", data={
    "nonce": nonce, "username": "artem", "password": PASSWORD,
  }, headers=headers, allow_redirects=False))
  try:
    assert await asyncio.to_thread(entered.wait, 2)
    oauth.store.revoke_all()
    release.set()
    response = await asyncio.wait_for(request, 2)
    assert response.status == 403
    assert "Location" not in response.headers
    assert not oauth.store.is_linked()
  finally:
    release.set()
    if not request.done():
      await asyncio.wait_for(request, 2)


async def test_consumed_login_cannot_issue_code_after_revocation(oauth):
  nonce = oauth.store.begin_login(oauth.config.client_id, REDIRECT, "state", None, "miocooker")
  pending = oauth.store.consume_login(nonce)
  oauth.store.revoke_all()
  assert oauth.store.issue_code(pending) is None
  assert not oauth.store.is_linked()


async def test_callback_generation_changes_on_link_and_unlink_but_not_refresh(oauth):
  initial = oauth.store.generation
  code = await get_code(oauth)
  assert oauth.store.generation == initial
  tokens = await (await exchange(oauth, code)).json()
  assert oauth.store.generation == initial + 1
  assert (await refresh(oauth, tokens["refresh_token"])).status == 200
  assert oauth.store.generation == initial + 1
  oauth.store.revoke_all()
  assert oauth.store.generation == initial + 2

# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""A single-owner OAuth provider for Yandex account linking.

Codes, access tokens and refresh tokens are random opaque secrets. Only their
SHA-256 digests are retained, and exchanges/rotation happen in SQLite
transactions so an HTTP retry cannot redeem a credential twice.
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import html
import logging
import math
import os
import re
import secrets
import sqlite3
import stat
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qsl, unquote_plus, urlencode

from aiohttp import web

REDIRECT_URI = "https://social.yandex.net/broker/redirect"
SCOPE = "miocooker"
COOKIE_NAME = "__Host-miocooker_oauth"
ACCESS_SECONDS = 3600
REFRESH_SECONDS = 30 * 86400
LOGIN_SECONDS = CODE_SECONDS = 300
PASSWORD_ROUNDS = 600_000
MAX_FORM_BYTES = 8192
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}\Z")
NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
HEADERS = {
  "Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
  # The fixed OAuth callback can redirect again to the Yandex linking broker.
  # Chromium enforces form-action on that second hop too.
  "Content-Security-Policy": f"default-src 'none'; form-action 'self' {REDIRECT_URI} https://social.yandex.ru; base-uri 'none'; frame-ancestors 'none'",
}
# A page sent with `Referrer-Policy: no-referrer` makes a browser submit its form
# with `Origin: null`, which the login has to refuse. The form keeps the origin;
# it still sends no path or query, and the redirect to Yandex stays without one.
FORM_REFERRER_POLICY = "strict-origin"
LOG = logging.getLogger(__name__)


def _b64(value: bytes) -> str:
  return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _same(left: str, right: str) -> bool:
  return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _names(values):
  """Parameter names for the log, never their values."""
  return " ".join(sorted(name for name in values if NAME.fullmatch(name))) or "-"


def printable(value: str, limit: int) -> str:
  """Text for the log: printable ASCII only, cut to length."""
  return "".join(char if 33 <= ord(char) < 127 else "?" for char in value)[:limit]


def _on_the_wire(value: str) -> bool:
  return value.isascii() and all(33 <= ord(char) < 127 for char in value)


def _state_as_received(request) -> str | None:
  """The state exactly as it came in the query, when it is plain ASCII. RFC 6749
  asks for the client's own value back, and decoding it and encoding it again can
  spell it differently: a raw ":" comes out as "%3A"."""
  for piece in request.rel_url.raw_query_string.split("&"):
    name, separator, value = piece.partition("=")
    if separator and name == "state" and _on_the_wire(value):
      return value
  return None


def _spelled_for_wire(state: str) -> str:
  """A state goes back as it came; one that an earlier adapter stored decoded goes back encoded."""
  return state if _on_the_wire(state) else urlencode({"state": state})[len("state="):]


def hash_password(password: str) -> str:
  """Produce a salted owner-password hash, suitable for the adapter config."""
  if not isinstance(password, str) or len(password) < 12 or len(password.encode("utf-8")) > 1024:
    raise ValueError("Use a password of at least 12 characters and at most 1024 UTF-8 bytes")
  salt = secrets.token_bytes(16)
  digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ROUNDS)
  return f"pbkdf2_sha256${PASSWORD_ROUNDS}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
  """Malformed hashes and overlong passwords are refused without excessive work."""
  if not isinstance(password, str) or len(password.encode("utf-8")) > 1024:
    return False
  try:
    algorithm, rounds, salt, expected = encoded.split("$")
    if algorithm != "pbkdf2_sha256" or rounds != str(PASSWORD_ROUNDS):
      return False
    salt_bytes = base64.b64decode(salt + "==", altchars=b"-_", validate=True)
    expected_bytes = base64.b64decode(expected + "=", altchars=b"-_", validate=True)
    if len(salt_bytes) != 16 or len(expected_bytes) != 32:
      return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, PASSWORD_ROUNDS)
    return hmac.compare_digest(actual, expected_bytes)
  except (ValueError, TypeError, AttributeError, binascii.Error):
    return False


def _digest(value: str) -> str:
  return hashlib.sha256(value.encode("utf-8")).hexdigest()


class OAuthStore:
  """Durable credentials for one owner, isolated from the command journal."""

  def __init__(self, path: Path, user_id: str):
    self.user_id = user_id
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Do not silently follow a database symlink or leave a world-readable file.
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
      if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise ValueError("The OAuth database must be a regular file")
      os.fchmod(fd, 0o600)
    finally:
      os.close(fd)
    self._db = sqlite3.connect(path, isolation_level=None, timeout=1)
    self._db.row_factory = sqlite3.Row
    self._db.executescript("""
      CREATE TABLE IF NOT EXISTS oauth_login (
        digest TEXT PRIMARY KEY, client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL,
        state TEXT NOT NULL, challenge TEXT, expires REAL NOT NULL, scope TEXT NOT NULL DEFAULT ''
      );
      CREATE TABLE IF NOT EXISTS oauth_code (
        digest TEXT PRIMARY KEY, client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL,
        user_id TEXT NOT NULL, challenge TEXT, expires REAL NOT NULL
      );
      CREATE TABLE IF NOT EXISTS oauth_used_login (digest TEXT PRIMARY KEY, expires REAL NOT NULL);
      CREATE TABLE IF NOT EXISTS oauth_token (
        digest TEXT PRIMARY KEY, family TEXT NOT NULL, kind TEXT NOT NULL,
        user_id TEXT NOT NULL, client_id TEXT NOT NULL, expires REAL NOT NULL
      );
      CREATE INDEX IF NOT EXISTS oauth_token_family ON oauth_token(family);
      CREATE TABLE IF NOT EXISTS oauth_meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
      INSERT OR IGNORE INTO oauth_meta VALUES ('generation', 0);
    """)
    # Keep pending sign-ins readable if an earlier adapter database is reused.
    if "scope" not in {row[1] for row in self._db.execute("PRAGMA table_info(oauth_login)")}:
      self._db.execute("ALTER TABLE oauth_login ADD COLUMN scope TEXT NOT NULL DEFAULT ''")

  def close(self) -> None:
    self._db.close()

  @property
  def generation(self) -> int:
    """Changes on a new account link or revocation; refresh is the same link."""
    return self._db.execute("SELECT value FROM oauth_meta WHERE key='generation'").fetchone()[0]

  @contextmanager
  def _transaction(self):
    self._db.execute("BEGIN IMMEDIATE")
    try:
      yield
      self._db.execute("COMMIT")
    except BaseException:
      self._db.execute("ROLLBACK")
      raise

  def _prune(self):
    for table in ("oauth_login", "oauth_used_login", "oauth_code", "oauth_token"):
      self._db.execute(f"DELETE FROM {table} WHERE expires <= ?", (time.time(),))

  def begin_login(self, client_id: str, redirect_uri: str, state: str, challenge: str | None, scope: str = "") -> str:
    if scope not in ("", SCOPE):
      raise ValueError("Unsupported OAuth scope")
    scope = scope or SCOPE
    nonce = secrets.token_urlsafe(32)
    with self._transaction():
      self._prune()
      if self._db.execute("SELECT COUNT(*) FROM oauth_login").fetchone()[0] >= 128:
        raise web.HTTPTooManyRequests(headers={"Retry-After": str(LOGIN_SECONDS)})
      self._db.execute("INSERT INTO oauth_login VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (_digest(nonce), client_id, redirect_uri, state, challenge, time.time() + LOGIN_SECONDS, scope))
    return nonce

  def consume_login(self, nonce: str) -> dict | None:
    if not TOKEN.fullmatch(nonce):
      return None
    with self._transaction():
      row = self._db.execute("SELECT * FROM oauth_login WHERE digest=? AND expires>?",
                             (_digest(nonce), time.time())).fetchone()
      pending = dict(row) if row is not None else None
      if pending is not None:
        # Capture revocation state atomically with consuming the login. Password
        # verification yields to other HTTP requests after this transaction.
        pending["generation"] = self.generation
        # Remembered for as long as the form was valid, so that a browser which
        # sends the same form again is told so instead of "invalid session".
        self._db.execute("INSERT OR REPLACE INTO oauth_used_login VALUES (?, ?)",
                         (_digest(nonce), time.time() + LOGIN_SECONDS))
      self._db.execute("DELETE FROM oauth_login WHERE digest=?", (_digest(nonce),))
    return pending

  def was_submitted(self, nonce: str) -> bool:
    """A form that was sent back once, whatever came of it; forgotten with its lifetime."""
    if not TOKEN.fullmatch(nonce):
      return False
    return self._db.execute("SELECT 1 FROM oauth_used_login WHERE digest=? AND expires>?",
                            (_digest(nonce), time.time())).fetchone() is not None

  def issue_code(self, login: dict) -> str | None:
    code = secrets.token_urlsafe(32)
    with self._transaction():
      generation = self.generation
      # HTTP logins always carry the epoch from consume_login(). Trusted
      # internal callers may create a code for the current epoch directly.
      if login.get("generation", generation) != generation:
        return None
      self._prune()
      self._db.execute("INSERT INTO oauth_code VALUES (?, ?, ?, ?, ?, ?)", (
        _digest(code), login["client_id"], login["redirect_uri"], self.user_id,
        login["challenge"], time.time() + CODE_SECONDS,
      ))
    return code

  def _tokens(self, client_id: str, family: str | None = None) -> dict:
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    family = family or secrets.token_hex(16)
    for secret, kind, expires in ((access, "access", ACCESS_SECONDS), (refresh, "refresh", REFRESH_SECONDS)):
      self._db.execute("INSERT INTO oauth_token VALUES (?, ?, ?, ?, ?, ?)",
                       (_digest(secret), family, kind, self.user_id, client_id, time.time() + expires))
    return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS,
            "refresh_token": refresh, "scope": SCOPE}

  def exchange_code(self, code: str, client_id: str, redirect_uri: str, verifier: str) -> dict | None:
    if not TOKEN.fullmatch(code):
      return None
    with self._transaction():
      self._prune()
      row = self._db.execute("SELECT * FROM oauth_code WHERE digest=? AND client_id=? AND redirect_uri=? AND user_id=?",
                             (_digest(code), client_id, redirect_uri, self.user_id)).fetchone()
      if row is None:
        return None
      if row["challenge"] is not None and (
        not VERIFIER.fullmatch(verifier) or not _same(_b64(hashlib.sha256(verifier.encode()).digest()), row["challenge"])
      ):
        return None
      self._db.execute("DELETE FROM oauth_code WHERE digest=?", (_digest(code),))
      result = self._tokens(client_id)
      self._db.execute("UPDATE oauth_meta SET value=value+1 WHERE key='generation'")
      return result

  def exchange_refresh(self, token: str, client_id: str) -> dict | None:
    if not TOKEN.fullmatch(token):
      return None
    with self._transaction():
      self._prune()
      row = self._db.execute("SELECT family FROM oauth_token WHERE digest=? AND kind='refresh' AND client_id=? AND user_id=?",
                             (_digest(token), client_id, self.user_id)).fetchone()
      if row is None:
        return None
      self._db.execute("DELETE FROM oauth_token WHERE family=?", (row["family"],))
      return self._tokens(client_id, row["family"])

  def authorize_access(self, token: str) -> bool:
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
      return False
    return self._db.execute("SELECT 1 FROM oauth_token WHERE digest=? AND kind='access' AND user_id=? AND expires>?",
                            (_digest(token), self.user_id, time.time())).fetchone() is not None

  def is_linked(self) -> bool:
    return self._db.execute("SELECT 1 FROM oauth_token WHERE kind='refresh' AND user_id=? AND expires>? LIMIT 1",
                            (self.user_id, time.time())).fetchone() is not None

  def revoke_all(self) -> None:
    with self._transaction():
      self._db.execute("DELETE FROM oauth_token WHERE user_id=?", (self.user_id,))
      self._db.execute("DELETE FROM oauth_code WHERE user_id=?", (self.user_id,))
      self._db.execute("DELETE FROM oauth_login")
      self._db.execute("DELETE FROM oauth_used_login")
      self._db.execute("UPDATE oauth_meta SET value=value+1 WHERE key='generation'")


class _RateLimit:
  """Bound the work of the single-owner login, including requests through a proxy."""

  def __init__(self, limit: int, seconds: int):
    self.limit, self.seconds = limit, seconds
    self.attempts = deque()

  def check(self):
    now = time.time()
    while self.attempts and self.attempts[0] <= now - self.seconds:
      self.attempts.popleft()
    if len(self.attempts) >= self.limit:
      raise web.HTTPTooManyRequests(headers={"Retry-After": str(max(1, math.ceil(self.seconds - now + self.attempts[0])))})

  def record(self):
    self.attempts.append(time.time())


async def _form(request) -> dict[str, str]:
  if request.content_type != "application/x-www-form-urlencoded":
    raise web.HTTPUnsupportedMediaType()
  if request.content_length is not None and request.content_length > MAX_FORM_BYTES:
    raise web.HTTPRequestEntityTooLarge(max_size=MAX_FORM_BYTES, actual_size=request.content_length)
  raw = await request.read()
  if len(raw) > MAX_FORM_BYTES:
    raise web.HTTPRequestEntityTooLarge(max_size=MAX_FORM_BYTES, actual_size=len(raw))
  try:
    pairs = parse_qsl(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True,
                      encoding="utf-8", errors="strict", max_num_fields=16)
  except (ValueError, UnicodeError):
    raise web.HTTPBadRequest(text="Invalid form") from None
  result = dict(pairs)
  if len(result) != len(pairs):
    raise web.HTTPBadRequest(text="Repeated parameter")
  return result


def _error(name: str, status: int = 400) -> web.Response:
  headers = {"WWW-Authenticate": 'Basic realm="miocooker"'} if status == 401 else None
  return web.json_response({"error": name}, status=status, headers=headers)


def install_oauth(app: web.Application, config, store: OAuthStore, metrics=None) -> None:
  """Register the login and token endpoints. The server owns store cleanup.

  `metrics`, if given, counts the logins and the tokens by how they ended.
  """
  failures = _RateLimit(10, 300)
  bad_clients = _RateLimit(30, 300)
  forms = _RateLimit(60, 60)

  @web.middleware
  async def secure_headers(request, handler):
    if not request.path.startswith("/oauth/"):
      return await handler(request)
    try:
      response = await handler(request)
    except web.HTTPException as error:
      error.headers.update(HEADERS)
      raise
    # A header the handler chose is kept: the login form has its own Referrer-Policy.
    response.headers.update({name: value for name, value in HEADERS.items() if name not in response.headers})
    return response

  app.middlewares.append(secure_headers)

  def login_result(outcome):
    """Count a sign-in by how it ended, the accepted ones too."""
    if metrics is not None:
      metrics.logins.add(result=outcome)

  def refused_authorization(name, values):
    # A request sent to the wrong endpoint is otherwise invisible: for example
    # the developer console's token URL pointing at the authorization endpoint.
    LOG.warning("Authorization request refused: %s; parameters %s", name, _names(values))
    return _error(name)

  async def authorize(request):
    if len(request.query_string) > MAX_FORM_BYTES:
      raise web.HTTPBadRequest(text="Invalid authorization request")
    if len(request.query) != len(set(request.query)):
      raise web.HTTPBadRequest(text="Repeated parameter")
    values = dict(request.query)
    allowed = {"response_type", "client_id", "redirect_uri", "state", "scope", "code_challenge", "code_challenge_method"}
    challenge = values.get("code_challenge")
    if (set(values) - allowed or values.get("response_type") != "code"
        or not _same(values.get("client_id", ""), config.client_id)
        or values.get("redirect_uri") != REDIRECT_URI
        or not values.get("state") or len(values["state"]) > 2048
        or (challenge is None and "code_challenge_method" in values)
        or (challenge is not None and (not TOKEN.fullmatch(challenge) or values.get("code_challenge_method") != "S256"))):
      return refused_authorization("invalid_request", values)
    scope = values.get("scope", "") or SCOPE
    if scope != SCOPE:
      return refused_authorization("invalid_scope", values)
    forms.check()
    forms.record()
    received = _state_as_received(request)
    nonce = store.begin_login(config.client_id, REDIRECT_URI, received if received is not None else values["state"],
                              challenge, scope)
    page = f'''<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>miocooker — подключение Алисы</title>
<h1>Подключить мультиварку к Алисе</h1>
<p>Введите отдельные имя и пароль владельца, заданные в конфигурации адаптера miocooker.</p>
<form method="post" action="/oauth/authorize">
<input type="hidden" name="nonce" value="{html.escape(nonce, quote=True)}">
<p><label>Имя <input name="username" autocomplete="username" maxlength="128" required></label></p>
<p><label>Пароль <input type="password" name="password" autocomplete="current-password" maxlength="1024" required></label></p>
<button type="submit">Подключить</button>
</form></html>'''
    response = web.Response(text=page, content_type="text/html",
                            headers={"Referrer-Policy": FORM_REFERRER_POLICY})
    response.set_cookie(COOKIE_NAME, nonce, max_age=LOGIN_SECONDS, path="/", secure=True, httponly=True, samesite="Lax")
    LOG.info("Login form shown (User-Agent: %s)", printable(request.headers.get("User-Agent", ""), 100) or "-")
    return response

  async def login(request):
    values = await _form(request)
    if set(values) != {"nonce", "username", "password"}:
      LOG.warning("Login refused: unexpected fields %s", _names(values))
      login_result("invalid_request")
      return _error("invalid_request")
    nonce = values["nonce"]
    cookie = request.cookies.get(COOKIE_NAME, "")
    origin = request.headers.get("Origin")
    if (not TOKEN.fullmatch(nonce) or not _same(cookie, nonce)
        or (origin is not None and origin != config.public_url)):
      # After a login the app brings the browser back to this form, which sends
      # itself again without the cookie that was deleted. The owner is told so.
      if store.was_submitted(nonce):
        LOG.warning("Login form sent again after its first submission")
        login_result("repeated")
        raise web.HTTPForbidden(text="This form was already submitted; return to the app or start the linking again")
      # Which check failed and nothing else: this page is on the public internet,
      # and the owner only sees a generic refusal.
      LOG.warning("Login refused: %s", (
        "malformed nonce" if not TOKEN.fullmatch(nonce) else
        "no session cookie" if not cookie else
        "session cookie does not match the form" if not _same(cookie, nonce) else
        "Origin header %s is not the public URL" % "".join(
          char if char.isprintable() else "?" for char in origin[:200])))
      login_result("invalid_session")
      raise web.HTTPForbidden(text="Invalid login session")
    failures.check()
    pending = store.consume_login(nonce)
    if pending is None:
      LOG.warning("Login refused: form expired or already used")
      login_result("expired")
      raise web.HTTPForbidden(text="Expired or used login session; open the linking page again")
    # Reserve the rate-limit slot before the password hash yields to another request.
    failures.record()
    valid_password = await asyncio.to_thread(verify_password, values["password"], config.password_hash)
    if not valid_password or not _same(values["username"], config.username):
      LOG.warning("Login refused: wrong username or password")
      login_result("wrong_credentials")
      raise web.HTTPUnauthorized(text="Invalid credentials; open the linking page again")
    code = store.issue_code(pending)
    if code is None:
      LOG.warning("Login refused: login session was revoked")
      login_result("revoked")
      raise web.HTTPForbidden(text="Login session was revoked; open the linking page again")
    LOG.info("Login accepted: the redirect to Yandex is issued")
    login_result("accepted")
    location = (REDIRECT_URI + "?" + urlencode({"code": code}) + "&state=" + _spelled_for_wire(pending["state"])
                + "&" + urlencode({"client_id": pending["client_id"], "scope": pending["scope"]}))
    response = web.Response(status=302, headers={"Location": location})
    response.del_cookie(COOKIE_NAME, path="/", secure=True, httponly=True, samesite="Lax")
    return response

  def client_credentials(request, values):
    authorization = request.headers.get("Authorization")
    if authorization is None:
      return values.get("client_id", ""), values.get("client_secret", "")
    if "client_id" in values or "client_secret" in values:
      return "", ""
    try:
      kind, credentials = authorization.split(" ", 1)
      if kind.lower() != "basic":
        return "", ""
      client_id, secret = base64.b64decode(credentials, validate=True).decode("utf-8").split(":", 1)
      return unquote_plus(client_id), unquote_plus(secret)
    except (ValueError, UnicodeError, binascii.Error):
      return "", ""

  async def exchange_tokens(request):
    values = await _form(request)
    # What came and how it was answered: the owner never sees this step, where
    # Yandex redeems the code. Only the names of the parameters, never a value.
    grant = values.get("grant_type", "")
    credentials = [place for place, present in (
      ("body", "client_id" in values or "client_secret" in values),
      ("Authorization header", "Authorization" in request.headers)) if present]
    LOG.info("Token request: grant_type %s; parameters %s; credentials in %s", grant if NAME.fullmatch(grant) else "<other>",
             _names(values), " and ".join(credentials) or "nothing")

    def refused(name, status=400):
      LOG.warning("Token request refused: %s", name)
      if metrics is not None:
        metrics.tokens.add(grant=grant if grant in ("authorization_code", "refresh_token") else "other", result=name)
      return _error(name, status)

    bad_clients.check()
    client_id, client_secret = client_credentials(request, values)
    if not (_same(client_id, config.client_id) & _same(client_secret, config.client_secret)):
      bad_clients.record()
      return refused("invalid_client", 401)
    if values.get("scope", "") not in ("", SCOPE):
      return refused("invalid_scope")
    grant = values.get("grant_type")
    if grant == "authorization_code":
      if set(values) - {"grant_type", "client_id", "client_secret", "code", "redirect_uri", "code_verifier", "scope"}:
        return refused("invalid_request")
      result = store.exchange_code(values.get("code", ""), client_id, values.get("redirect_uri", ""), values.get("code_verifier", ""))
    elif grant == "refresh_token":
      if set(values) - {"grant_type", "client_id", "client_secret", "refresh_token", "scope"}:
        return refused("invalid_request")
      result = store.exchange_refresh(values.get("refresh_token", ""), client_id)
    else:
      return refused("unsupported_grant_type")
    if result is None:
      return refused("invalid_grant")
    LOG.info("Token issued: %s", grant)
    if metrics is not None:
      metrics.tokens.add(grant=grant, result="issued")
    return web.json_response(result)

  async def token(request):
    # An unreadable body or the rate limit stops the request before the exchange.
    try:
      return await exchange_tokens(request)
    except web.HTTPException as error:
      LOG.warning("Token request not served: HTTP %d", error.status)
      raise

  app.add_routes([web.get("/oauth/authorize", authorize), web.post("/oauth/authorize", login), web.post("/oauth/token", token)])

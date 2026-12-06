# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""TLS ends at a local proxy; the adapter receives ordinary HTTP.

This verifies the adapter's contract, not any particular Keenetic firmware.
All sockets use loopback and no redirect to Yandex is followed.
"""

import base64
import html
import ipaddress
import re
import ssl
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from multidict import CIMultiDict

from miocooker.alice.auth import COOKIE_NAME, REDIRECT_URI, hash_password
from miocooker.alice.config import AliceConfig
from miocooker.alice.server import AUTH, create_app

PASSWORD = "reverse proxy owner password"
HOP_HEADERS = ("Host", "Connection", "Content-Length", "Transfer-Encoding")


@pytest.fixture(scope="module")
def tls_contexts(tmp_path_factory):
  folder = tmp_path_factory.mktemp("alice-proxy-tls")
  key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
  subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Alice proxy test")])
  now = datetime.now(timezone.utc)
  certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
    .public_key(key.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
    .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
    .sign(key, hashes.SHA256()))
  cert_path, key_path = folder / "cert.pem", folder / "key.pem"
  cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
  key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
  server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  server.load_cert_chain(cert_path, key_path)
  # Verify the test certificate and its IP SAN; do not disable TLS validation.
  client = ssl.create_default_context(cafile=str(cert_path))
  return server, client, hash_password(PASSWORD)


@pytest.fixture
async def proxied(tmp_path, tls_contexts):
  server_tls, client_tls, password_hash = tls_contexts
  received = []

  @web.middleware
  async def observe_http(request, handler):
    received.append({"scheme": request.scheme, "host": request.host,
                     "origin": request.headers.get("Origin"), "cookies": dict(request.cookies)})
    return await handler(request)

  async with AsyncExitStack() as stack:
    upstream = await stack.enter_async_context(aiohttp.ClientSession(
      cookie_jar=aiohttp.DummyCookieJar(), trust_env=False))
    destination = None
    bridge_requests = []

    async def unavailable_bridge(request):
      bridge_requests.append((request.method, request.path))
      return web.Response(status=503)

    fake_bridge = web.Application()
    fake_bridge.router.add_route("*", "/{path:.*}", unavailable_bridge)
    bridge = await stack.enter_async_context(TestServer(fake_bridge))

    async def proxy(request):
      headers = CIMultiDict(request.headers)
      for name in HOP_HEADERS:
        headers.popall(name, None)
      # Use the internal Host and HTTP scheme, just as a terminating proxy can.
      async with upstream.request(request.method, destination.make_url(request.rel_url),
                                  data=await request.read(), headers=headers,
                                  allow_redirects=False) as response:
        headers = CIMultiDict(response.headers)
        for name in HOP_HEADERS:
          headers.popall(name, None)
        return web.Response(status=response.status, headers=headers, body=await response.read())

    frontend = web.Application()
    frontend.router.add_route("*", "/{path:.*}", proxy)
    tls_proxy = TestServer(frontend)
    await tls_proxy.start_server(ssl=server_tls)
    stack.push_async_callback(tls_proxy.close)
    config = AliceConfig(
      public_url=str(tls_proxy.make_url("")).rstrip("/"), client_id="private-cooker",
      client_secret="test-client-secret-which-is-never-real", username="owner",
      password_hash=password_hash, skill_id="11111111-2222-4333-8444-555555555555",
      callback_token="unused", database=tmp_path / "alice.sqlite3",
      bridge_url=str(bridge.make_url("")).rstrip("/"),
    )
    app = create_app(config, background=False)
    app.middlewares.insert(0, observe_http)
    destination = await stack.enter_async_context(TestServer(app))
    client = await stack.enter_async_context(TestClient(
      tls_proxy, cookie_jar=aiohttp.CookieJar(unsafe=True),
      connector=aiohttp.TCPConnector(ssl=client_tls), trust_env=False))
    yield SimpleNamespace(client=client, backend=destination, config=config, received=received)
    assert bridge_requests == []


async def form(proxied, headers=None):
  response = await proxied.client.get("/oauth/authorize", params={
    "client_id": proxied.config.client_id, "response_type": "code", "redirect_uri": REDIRECT_URI,
    "state": "proxy + state / кириллица", "scope": "miocooker",
  }, headers=headers)
  assert response.status == 200
  # The whole adapter is behind this proxy. A browser posts the form with
  # `Origin: null` when its page says `no-referrer`, and the outer middleware
  # used to turn the form's policy back into that.
  assert response.headers["Referrer-Policy"] == "strict-origin"
  page = await response.text()
  assert 'action="/oauth/authorize"' in page
  nonce = html.unescape(re.search(r'name="nonce" value="([^"]+)"', page).group(1))
  cookie = response.cookies[COOKIE_NAME]
  assert cookie["secure"] and cookie["httponly"]
  assert cookie["samesite"] == "Lax" and cookie["path"] == "/" and not cookie["domain"]
  return nonce


async def test_https_cookie_login_and_tokens_work_through_plain_http_upstream(proxied):
  nonce = await form(proxied)
  jar = proxied.client.session.cookie_jar
  assert jar.filter_cookies(proxied.client.make_url("/"))[COOKIE_NAME].value == nonce
  assert COOKIE_NAME not in jar.filter_cookies(proxied.backend.make_url("/"))
  response = await proxied.client.post("/oauth/authorize", data={
    "nonce": nonce, "username": "owner", "password": PASSWORD,
  }, headers={"Origin": proxied.config.public_url}, allow_redirects=False)
  assert response.status == 302, await response.text()
  assert response.headers["Referrer-Policy"] == "no-referrer"  # Yandex gets no referrer
  location = urlsplit(response.headers["Location"])
  assert location.scheme + "://" + location.netloc + location.path == REDIRECT_URI
  query = parse_qs(location.query)
  assert query["state"] == ["proxy + state / кириллица"]
  assert proxied.received[-1]["cookies"][COOKIE_NAME] == nonce
  assert proxied.received[-1]["origin"] == proxied.config.public_url
  assert all(request["scheme"] == "http" for request in proxied.received)
  assert all(request["host"] == proxied.backend.make_url("").authority for request in proxied.received)
  credentials = base64.b64encode(
    (proxied.config.client_id + ":" + proxied.config.client_secret).encode()).decode("ascii")
  response = await proxied.client.post("/oauth/token", data={
    "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": REDIRECT_URI,
  }, headers={"Authorization": "Basic " + credentials})
  assert response.status == 200
  tokens = await response.json()
  assert proxied.backend.app[AUTH].authorize_access(tokens["access_token"])
  # A protected route that does not read or command the cooker.
  response = await proxied.client.post("/v1.0/user/unlink", headers={
    "Authorization": "Bearer " + tokens["access_token"], "X-Request-Id": "proxy-unlink",
  })
  assert response.status == 200
  assert not proxied.backend.app[AUTH].authorize_access(tokens["access_token"])


async def test_forwarded_headers_do_not_replace_the_configured_public_origin(proxied):
  forwarded = {"Forwarded": 'proto=http;host="attacker.example"',
               "X-Forwarded-Host": "attacker.example", "X-Forwarded-Proto": "http"}
  nonce = await form(proxied, forwarded)
  data = {"nonce": nonce, "username": "owner", "password": PASSWORD}
  for origin in ("http://attacker.example", str(proxied.backend.make_url("")).rstrip("/")):
    response = await proxied.client.post("/oauth/authorize", data=data,
      headers={**forwarded, "Origin": origin}, allow_redirects=False)
    assert response.status == 403
    assert "Location" not in response.headers
  response = await proxied.client.post("/oauth/authorize", data=data,
    headers={**forwarded, "Origin": proxied.config.public_url}, allow_redirects=False)
  assert response.status == 302
  assert response.headers["Location"].startswith(REDIRECT_URI + "?")


async def test_proxy_health_auth_and_private_gateway_routes(proxied):
  for path in ("/v1.0", "/v1.0/"):
    response = await proxied.client.head(path)
    assert response.status == 200 and await response.read() == b""
  assert (await proxied.client.get("/v1.0/user/devices")).status == 401
  assert (await proxied.client.get("/api/state")).status == 404
  assert (await proxied.client.post("/api/command", json={"action": "start"})).status == 404

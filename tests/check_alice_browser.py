# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Real Chromium smoke test of the OAuth form, cookies, CSP and redirect.

Run with an interpreter that has the optional development tools aiohttp and
Playwright installed, plus an existing Chromium executable (no downloads):

    python tests/check_alice_browser.py --chromium /usr/bin/chromium

Requires openssl for a temporary test certificate. The adapter and both
Yandex broker hosts are backed by loopback servers. Other requests are
aborted. This script never contacts Yandex, Xiaomi or a physical cooker.
"""

import argparse
import asyncio
import ssl
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from miocooker.alice.auth import COOKIE_NAME, REDIRECT_URI, hash_password
from miocooker.alice.config import AliceConfig
from miocooker.alice.server import AUTH, create_app

ORIGIN = "https://adapter.test"
PASSWORD = "a browser-only owner password"
STATE = "browser + state / кириллица"


async def check(chromium):
  observed = {"csp_blocked": False, "callback": None, "post_origin": None}
  phase = "setup"
  received = asyncio.Event()
  with TemporaryDirectory(prefix="miocooker-browser-") as temporary:
    config = AliceConfig(
      public_url=ORIGIN, client_id="browser-client", client_secret="browser-secret-" + "x" * 32,
      username="owner", password_hash=hash_password(PASSWORD), skill_id="11111111-2222-3333-4444-555555555555",
      callback_token="unused", database=Path(temporary) / "alice.sqlite3", user_id="browser-owner",
    )
    # The complete app, as `serve` runs it, so that every middleware stands between
    # the browser and the login: the outer one once turned the form's Referrer-Policy
    # back into `no-referrer`, and a real browser posted `Origin: null`.
    # Without the notifier nothing is reported to Yandex.
    app = create_app(config, background=False)
    store = app[AUTH]
    try:
      # Chromium follows later redirects at the network layer. Serve both broker
      # hosts on loopback so every hop exercises actual browser navigation.
      cert, key = (Path(temporary) / name for name in ("cert.pem", "key.pem"))
      subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                      "-subj", "/CN=social.yandex.net", "-keyout", str(key), "-out", str(cert)],
                     check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
      tls.load_cert_chain(cert, key)
      broker = web.Application()

      async def callback(request):
        observed["callback"] = parse_qs(request.rel_url.raw_query_string)
        raise web.HTTPFound("https://social.yandex.ru/broker2/complete")

      async def complete(request):
        received.set()
        return web.Response(text="Linked")

      broker.add_routes([web.get("/broker/redirect", callback), web.get("/broker2/complete", complete)])
      remote = TestServer(broker, scheme="https")
      await remote.start_server(ssl=tls)
      async with remote, TestServer(app) as local, aiohttp.ClientSession(trust_env=False) as http, async_playwright() as pw:
        phase = "launch"
        browser = await pw.chromium.launch(executable_path=chromium, headless=True, args=[
          "--disable-background-networking", "--disable-component-update", "--disable-sync",
          "--no-default-browser-check", "--no-proxy-server",
          f"--host-resolver-rules=MAP social.yandex.net 127.0.0.1:{remote.port}, "
          f"MAP social.yandex.ru 127.0.0.1:{remote.port}, MAP * ~NOTFOUND, EXCLUDE localhost",
        ])
        try:
          phase = "form"
          context = await browser.new_context(service_workers="block", ignore_https_errors=True)

          async def intercept(route):
            request, parsed = route.request, urlsplit(route.request.url)
            if parsed.scheme == "https" and parsed.netloc == "adapter.test":
              headers = await request.all_headers()
              headers.pop("host", None)
              if request.method == "POST":
                observed["post_origin"] = headers.get("origin")
              path = parsed.path + ("?" + parsed.query if parsed.query else "")
              async with http.request(request.method, local.make_url(path), headers=headers,
                                      data=request.post_data_buffer, allow_redirects=False) as response:
                await route.fulfill(status=response.status, headers=dict(response.headers), body=await response.read())
            elif parsed.hostname in {"social.yandex.net", "social.yandex.ru"}:
              await route.continue_()
            else:
              await route.abort()

          await context.route("**/*", intercept)
          page = await context.new_page()
          page.set_default_timeout(3000)

          def console(message):
            if "form-action" in message.text:
              observed["csp_blocked"] = True

          page.on("console", console)
          await page.goto(ORIGIN + "/oauth/authorize?" + urlencode({
            "response_type": "code", "client_id": config.client_id, "redirect_uri": REDIRECT_URI,
            "state": STATE, "scope": "miocooker",
          }), wait_until="domcontentloaded")
          cookies = {cookie["name"]: cookie for cookie in await context.cookies(ORIGIN)}
          cookie = cookies[COOKIE_NAME]
          assert cookie["secure"] and cookie["httpOnly"] and cookie["sameSite"] == "Lax"
          await page.locator('input[name="username"]').fill(config.username)
          await page.locator('input[name="password"]').fill(PASSWORD)
          await page.locator('button[type="submit"]').click(no_wait_after=True)
          await asyncio.wait_for(received.wait(), 3)
          callback = observed["callback"]
          assert callback["state"] == [STATE] and callback["client_id"] == [config.client_id]
          assert callback["scope"] == ["miocooker"] and observed["post_origin"] == ORIGIN
          async with http.post(local.make_url("/oauth/token"), data={
            "grant_type": "authorization_code", "client_id": config.client_id,
            "client_secret": config.client_secret, "redirect_uri": REDIRECT_URI,
            "code": callback["code"][0],
          }, allow_redirects=False) as response:
            assert response.status == 200
            tokens = await response.json()
          assert tokens["scope"] == "miocooker" and store.authorize_access(tokens["access_token"])
          assert store.user_id == "browser-owner" and store.is_linked()
          print("PASS: Chromium OAuth form, Secure cookie, Origin, Yandex redirect and code exchange; network intercepted.")
          return 0
        finally:
          await browser.close()
    except Exception as error:
      if phase == "launch":
        print("ERROR: Chromium could not start; --chromium must name a working installed browser. No browser was downloaded.")
        return 2
      print(f"FAIL: Chromium OAuth roundtrip ({type(error).__name__}); "
            f"CSP blocked redirect={observed['csp_blocked']}; callback reached={observed['callback'] is not None}; final page reached={received.is_set()}.")
      return 1
    finally:
      store.close()


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--chromium", default="/usr/bin/chromium", help="Existing Chromium executable")
  raise SystemExit(asyncio.run(check(parser.parse_args().chromium)))

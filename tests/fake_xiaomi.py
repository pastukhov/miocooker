# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""A fake Xiaomi account, QR service and cloud API on a loopback port.

Requests are checked the way the cloud checks them: every ENCRYPT-RC4 form
field is RC4-encrypted with the signed nonce, `rc4_hash__` must be the
signature of the decrypted parameters and `signature` the signature of the
encrypted fields. RC4 here is a plain reference implementation, independent
of the package.
"""

import base64
import hashlib
import json

from aiohttp import web

COOKER_TOKEN = "b" * 32
USER_ID = "1000000123"
PASS_TOKEN = "pass-token-value"
SERVICE_TOKEN = "service-token-value"
SECURITY = base64.b64encode(b"0123456789abcdef").decode()
PNG = b"\x89PNG\r\n\x1a\n" + b"not-a-real-image"


def rc4(key: bytes, data: bytes, drop: int = 1024) -> bytes:
  """RC4 in plain Python; the first `drop` keystream bytes are discarded."""
  state = list(range(256))
  j = 0
  for i in range(256):
    j = (j + state[i] + key[i % len(key)]) % 256
    state[i], state[j] = state[j], state[i]
  out = bytearray()
  i = j = 0
  for n in range(drop + len(data)):
    i = (i + 1) % 256
    j = (j + state[i]) % 256
    state[i], state[j] = state[j], state[i]
    if n >= drop:
      out.append(data[n - drop] ^ state[(state[i] + state[j]) % 256])
  return bytes(out)


def signature(method: str, path: str, fields: dict[str, str], signed_nonce: bytes) -> str:
  """Base64 SHA-1 over method, path, `data`, `rc4_hash__` and the signed nonce."""
  parts = [method, path] + [f"{key}={fields[key]}" for key in ("data", "rc4_hash__") if key in fields]
  parts.append(base64.b64encode(signed_nonce).decode())
  return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()


def device(did, model, *, name="Xiaomi device", ip="192.0.2.10", mac="", token=""):
  return {"did": did, "name": name, "model": model, "localip": ip, "mac": mac,
          "token": token, "isOnline": True}


DEVICES = [
  device("1", "chuangmi.camera.038a2", name="Камера", ip="192.0.2.30", token="a" * 32),
  device("2", "chunmi.cooker.normal2", name="Рисоварка", mac="AA-BB-CC-12-34-56", token=COOKER_TOKEN),
  device("3", "yunmi.kettle.v1", name="Чайник", ip="192.0.2.40"),
]
COOKER_MAC = bytes.fromhex("aabbcc123456")


class FakeXiaomi:
  """Configure the behaviour, then `start()`; `base` is the origin to point the client at.

  `requests` records (method, path, parameters) and `logins` the cookies of
  every pass-token login; `checks` collects failed verifications so tests can
  report them, because a handler only answers 400 to the client.
  """

  def __init__(self):
    self.base = ""
    self.devices = [dict(device) for device in DEVICES]
    self.users = {USER_ID: PASS_TOKEN}
    self.qr = True            # False: the QR service is down
    self.scan = {"code": 0, "userId": USER_ID, "passToken": PASS_TOKEN}
    self.scans = []           # answers of the first long polls, one per poll, before `scan`
    self.qr_links = None      # replaces the qr and lp links of the QR service
    self.location = None      # replaces the redirect that follows the login
    self.paged = False        # the plain device list returns nothing
    self.codes = []           # cloud codes answered before success
    self.reject = False       # answer device lists with HTTP 401
    self.on_poll = None       # coroutine run when the QR long poll arrives
    self.requests = []
    self.logins = []
    self.checks = []

  async def start(self):
    app = web.Application()
    app.router.add_get("/longPolling/loginUrl", self.login_url)
    app.router.add_get("/qr.png", self.qr_image)
    app.router.add_get("/lp", self.long_poll)
    app.router.add_get("/pass/serviceLogin", self.service_login)
    app.router.add_get("/sts/first", self.sts_first)
    app.router.add_get("/sts/second", self.sts_second)
    app.router.add_post("/home/device_list", self.device_list)
    app.router.add_post("/v2/home/device_list_page", self.device_list_page)
    self.runner = web.AppRunner(app)
    await self.runner.setup()
    await web.TCPSite(self.runner, "127.0.0.1", 0).start()
    host, port = self.runner.addresses[0]
    self.base = f"http://{host}:{port}"
    return self

  async def stop(self):
    await self.runner.cleanup()

  @staticmethod
  def _json(payload: dict) -> web.Response:
    return web.Response(text="&&&START&&&" + json.dumps(payload), content_type="text/plain")

  def _answer(self, signed: bytes, payload: dict) -> web.Response:
    body = base64.b64encode(rc4(signed, json.dumps(payload).encode()))
    return web.Response(body=body, content_type="text/plain")

  async def login_url(self, request):
    self.requests.append(("GET", request.path, dict(request.query)))
    if not self.qr:
      return web.Response(status=500)
    links = self.qr_links or {"qr": f"{self.base}/qr.png", "lp": f"{self.base}/lp"}
    return self._json({"code": 0, **links})

  async def qr_image(self, request):
    return web.Response(body=PNG, content_type="image/png")

  async def long_poll(self, request):
    if self.on_poll is not None:
      await self.on_poll()
    answer = self.scans.pop(0) if self.scans else self.scan
    return self._json(answer or {"code": 70016, "desc": "login failed"})

  async def service_login(self, request):
    self.logins.append(dict(request.cookies))
    if self.users.get(request.cookies.get("userId")) != request.cookies.get("passToken"):
      return self._json({"code": 70016, "desc": "password error"})
    return self._json({
      "code": 0, "userId": USER_ID, "cUserId": "c-user", "passToken": PASS_TOKEN,
      "ssecurity": SECURITY, "location": self.location or f"{self.base}/sts/first?ticket=t",
    })

  async def sts_first(self, request):
    redirect = web.HTTPFound(f"{self.base}/sts/second")
    redirect.set_cookie("userId", USER_ID)
    redirect.set_cookie("cUserId", "c-user")
    redirect.set_cookie("serviceToken", SERVICE_TOKEN)
    raise redirect

  async def sts_second(self, request):
    return web.Response(text="ok", headers={"Extension-Pragma": json.dumps({"cUserId": "c-user"})})

  async def _open(self, request):
    """Verify a signed request like the cloud does and return its key and parameters."""
    form = await request.post()
    try:
      assert request.headers.get("MIOT-ENCRYPT-ALGORITHM") == "ENCRYPT-RC4", "encryption header"
      assert set(form) == {"data", "rc4_hash__", "signature", "_nonce"}, "form fields"
      assert request.cookies.get("userId") == USER_ID, "userId cookie"
      assert request.cookies.get("serviceToken") == SERVICE_TOKEN, "serviceToken cookie"
      nonce = base64.b64decode(form["_nonce"], validate=True)
      assert len(nonce) == 12, "nonce length"
      signed = hashlib.sha256(base64.b64decode(SECURITY) + nonce).digest()
      decrypt = lambda value: rc4(signed, base64.b64decode(value, validate=True))
      plain = decrypt(form["data"]).decode()
      # rc4_hash__ signs the decrypted data and travels encrypted like data.
      expected = signature("POST", request.path, {"data": plain}, signed)
      assert decrypt(form["rc4_hash__"]).decode() == expected, "rc4_hash__"
      # signature covers the fields as they travel.
      fields = {"data": form["data"], "rc4_hash__": form["rc4_hash__"]}
      assert form["signature"] == signature("POST", request.path, fields, signed), "signature"
    except AssertionError as error:
      self.checks.append(f"{request.path}: {error}")
      raise web.HTTPBadRequest
    params = json.loads(plain)
    self.requests.append(("POST", request.path, params))
    return signed, params

  async def device_list(self, request):
    signed, params = await self._open(request)
    if self.reject:
      return web.Response(status=401)
    if self.codes:
      return self._answer(signed, {"code": self.codes.pop(0)})
    return self._answer(signed, {"code": 0, "result": None if self.paged else {"list": self.devices}})

  async def device_list_page(self, request):
    signed, params = await self._open(request)
    later = [item for item in self.devices if str(item["did"]) > params.get("start_did", "")]
    page, more = later[:1], len(later) > 1
    return self._answer(signed, {"code": 0, "result": {
      "list": page, "has_more": more, "next_start_did": page[0]["did"] if more else "",
    }})

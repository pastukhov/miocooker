# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The Xiaomi cloud client and the QR sign-in against the fake services."""

import asyncio
import base64
import hashlib
import json
import stat
import time

import aiohttp
import pytest
from fake_xiaomi import DEVICES, PASS_TOKEN, PNG, SECURITY, SERVICE_TOKEN, USER_ID, rc4, signature

from miocooker.xiaomi import cloud, crypto, qr
from miocooker.xiaomi.errors import AuthenticationError, CloudError, XiaomiError

PATH = "/home/device_list"


def qr_options(server):
  return {"account": server.base, "hosts": frozenset({"127.0.0.1"}), "scheme": "http"}


def test_rc4_reference_vectors():
  # The published RC4 check values, without dropped bytes.
  assert rc4(b"Key", b"Plaintext", drop=0).hex().upper() == "BBF316E8D940AF0AD3"
  assert rc4(b"Wiki", b"pedia", drop=0).hex().upper() == "1021BF0420"
  assert rc4(b"Secret", b"Attack at dawn", drop=0).hex().upper() == "45A01F645FC35B383552544B9BF5"


def test_rc4_drops_1024_keystream_bytes():
  key, data = bytes(range(16)), bytes(range(256)) * 8
  dropped = crypto.rc4_drop1024(key, data)
  assert dropped == rc4(key, data)
  # Dropping keystream bytes equals encrypting a kilobyte of zeros in front of the data.
  assert dropped == rc4(key, bytes(1024) + data, drop=0)[1024:]
  assert dropped != rc4(key, data, drop=0)


def test_signed_request_vector():
  security = bytes.fromhex("0123456789abcdef")
  nonce = bytes.fromhex("0011223344556677") + (1_700_000_000 // 60).to_bytes(4, "big")
  values, signed = crypto.encrypt_cloud_request(security, PATH, '{"a":1}', nonce)
  assert signed == hashlib.sha256(security + nonce).digest()
  assert base64.b64decode(values["_nonce"]) == nonce
  assert set(values) == {"data", "rc4_hash__", "signature", "_nonce"}
  plain = rc4(signed, base64.b64decode(values["data"])).decode()
  assert plain == '{"a":1}'
  # Every field travels encrypted with the signed nonce.
  rc4_hash = rc4(signed, base64.b64decode(values["rc4_hash__"])).decode()
  nonce_b64 = base64.b64encode(signed).decode()
  assert rc4_hash == base64.b64encode(hashlib.sha1(
    f'POST&{PATH}&data={{"a":1}}&{nonce_b64}'.encode()
  ).digest()).decode()
  assert rc4_hash == signature("POST", PATH, {"data": plain}, signed)
  # The signature covers the fields as they travel.
  assert values["signature"] == signature(
    "POST", PATH, {"data": values["data"], "rc4_hash__": values["rc4_hash__"]}, signed,
  )


def test_nonce_shape():
  nonce = crypto.make_nonce()
  assert len(nonce) == 12
  assert int.from_bytes(nonce[8:], "big") in (int(time.time()) // 60 - 1, int(time.time()) // 60)
  assert crypto.make_nonce() != nonce


def test_api_region_and_urls():
  assert cloud.api_region("api.io.mi.com") == "cn"
  assert cloud.api_region("de.api.io.mi.com") == "de"
  assert cloud.api_region("i2.api.io.mi.com") == "i2"
  assert cloud.api_region("ru.api.io.mi.com") == "ru"
  for host in ("xx.api.io.mi.com", "api.io.mi.com.evil.example", "account.xiaomi.com", "", None):
    assert cloud.api_region(host) is None
  assert cloud.api_url("cn") == "https://api.io.mi.com/app"
  assert cloud.api_url("sg") == "https://sg.api.io.mi.com/app"


async def test_real_endpoints():
  async with aiohttp.ClientSession() as session:
    client = cloud.XiaomiCloud(session)
    assert client.account == "https://account.xiaomi.com"
    assert client.api == "https://api.io.mi.com/app"
    assert cloud.XiaomiCloud(session, "us").api == "https://us.api.io.mi.com/app"
    with pytest.raises(ValueError):
      cloud.XiaomiCloud(session, "eu")
    # Redirects are followed over TLS within Xiaomi's domains only.
    assert client._known("https://account.xiaomi.com/pass/serviceLogin")
    assert client._known("https://api.io.mi.com/app/home/login_for_ota")
    assert client._known("https://sts.api.io.mi.com/sts")
    assert not client._known("http://api.io.mi.com/app")
    assert not client._known("https://api.io.mi.com.evil.example/app")
    assert not client._known("https://evil.example/?u=https://api.io.mi.com")
    # The region is taken from the redirect that leads to the API.
    client._follow("https://de.api.io.mi.com/app/home/login_for_ota?ticket=1")
    assert (client.region, client.api) == ("de", "https://de.api.io.mi.com/app")
    client._follow("https://account.xiaomi.com/pass/serviceLogin")
    assert client.region == "de"


async def test_login_with_token_and_devices(fake_xiaomi, session):
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  with pytest.raises(AuthenticationError, match="not authenticated"):
    await client.request(PATH, {})
  await client.login_with_token(USER_ID, PASS_TOKEN)
  assert fake_xiaomi.logins == [{"userId": USER_ID, "passToken": PASS_TOKEN}]
  credentials = client.credentials
  assert (credentials.user_id, credentials.c_user_id) == (USER_ID, "c-user")
  assert credentials.service_token == SERVICE_TOKEN
  assert credentials.pass_token == PASS_TOKEN
  assert base64.b64encode(credentials.security).decode() == SECURITY
  assert PASS_TOKEN not in repr(credentials) and SERVICE_TOKEN not in repr(credentials)
  devices = await client.devices()
  assert [device.model for device in devices] == [item["model"] for item in DEVICES]
  cooker = devices[1]
  assert (cooker.did, cooker.name, cooker.host, cooker.mac) == ("2", "Рисоварка", "192.0.2.10", "AA-BB-CC-12-34-56")
  assert cooker.token == "b" * 32 and "b" * 32 not in repr(cooker)
  assert fake_xiaomi.requests == [("POST", PATH, {"getVirtualModel": False, "getHuamiDevices": 0})]
  assert client.region == "cn"


async def test_rejected_pass_token(fake_xiaomi, session):
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  with pytest.raises(AuthenticationError, match="expired; sign in again") as error:
    await client.login_with_token(USER_ID, "wrong" + PASS_TOKEN)
  assert "wrong" not in str(error.value)
  assert client.credentials.service_token == ""


async def test_login_redirect_must_stay_on_known_hosts(fake_xiaomi, session):
  fake_xiaomi.location = "http://localhost:1/collect"
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  with pytest.raises(AuthenticationError, match="Unexpected Xiaomi login redirect"):
    await client.login_with_token(USER_ID, PASS_TOKEN)


async def test_incomplete_login_credentials(fake_xiaomi, session, monkeypatch):
  class Empty:
    """A final page of the redirect chain that sets nothing."""
    status = 200
    cookies = {}
    headers = {}

    async def __aenter__(self):
      return self

    async def __aexit__(self, *exc):
      return False

  monkeypatch.setattr(session, "get", lambda *args, **kwargs: Empty())
  # A chain that never sets the service token is refused.
  with pytest.raises(AuthenticationError, match="missing: serviceToken"):
    await cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base).login_with_token(
      USER_ID, PASS_TOKEN,
    )


async def test_expired_service_token_is_renewed(fake_xiaomi, session):
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  await client.login_with_token(USER_ID, PASS_TOKEN)
  assert len(fake_xiaomi.requests) == 0
  fake_xiaomi.codes = [-10001]
  devices = await client.devices()
  assert len(devices) == 3
  # One sign-in again with the pass token, then the request once more.
  assert len(fake_xiaomi.logins) == 2
  assert fake_xiaomi.codes == []
  assert [entry[1] for entry in fake_xiaomi.requests] == [PATH, PATH]
  # HTTP 401 means the same and is handled the same way.
  fake_xiaomi.reject = True
  with pytest.raises(AuthenticationError, match="authenticated again"):
    await client.devices()


async def test_renewal_needs_a_pass_token(fake_xiaomi, session):
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  await client.login_with_token(USER_ID, PASS_TOKEN)
  client.credentials.pass_token = ""
  fake_xiaomi.codes = [-10001]
  with pytest.raises(AuthenticationError, match="authenticated again"):
    await client.devices()
  assert len(fake_xiaomi.logins) == 1


async def test_cloud_error_codes(fake_xiaomi, session):
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  await client.login_with_token(USER_ID, PASS_TOKEN)
  fake_xiaomi.codes = [7, "odd"]
  with pytest.raises(CloudError, match="code 7") as error:
    await client.request(PATH, {})
  assert error.value.code == 7
  with pytest.raises(CloudError, match="code unknown") as error:
    await client.request(PATH, {})
  assert error.value.code is None
  assert isinstance(error.value, XiaomiError)


async def test_unreachable_cloud(session):
  client = cloud.XiaomiCloud(
    session, account="http://127.0.0.1:9", api="http://127.0.0.1:9",
  )
  with pytest.raises(CloudError, match="Cannot connect to Xiaomi login service"):
    await client.login_with_token(USER_ID, PASS_TOKEN)


async def test_paged_device_list(fake_xiaomi, session):
  fake_xiaomi.paged = True
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  await client.login_with_token(USER_ID, PASS_TOKEN)
  devices = await client.devices()
  assert [device.did for device in devices] == ["1", "2", "3"]
  starts = [params["start_did"] for _, path, params in fake_xiaomi.requests if path.endswith("_page")]
  assert starts == ["", "1", "2"]
  assert devices[0].token == "a" * 32


async def test_qr_sign_in(fake_xiaomi, session, tmp_path):
  seen = {}

  async def on_poll():
    seen["image"] = (tmp_path / "login-qr.png").read_bytes()

  fake_xiaomi.on_poll = on_poll
  announced = []
  credentials, image = tmp_path / "login.json", tmp_path / "login-qr.png"
  saved = await qr.login(
    session, credentials, image, announce=announced.append, **qr_options(fake_xiaomi),
  )
  assert saved == {"userId": USER_ID, "passToken": PASS_TOKEN}
  # The image is in place while the sign-in waits and is removed afterwards.
  assert seen["image"] == PNG and not image.exists()
  assert announced == [f"Open {image.resolve()} and scan the QR code in Xiaomi Home."]
  assert json.loads(credentials.read_text()) == saved
  assert stat.S_IMODE(credentials.stat().st_mode) == 0o600
  assert fake_xiaomi.requests[0] == ("GET", "/longPolling/loginUrl", {
    "sid": "xiaomiio", "_qrsize": "300", "callback": "https://sts.api.io.mi.com/sts", "_json": "true",
  })
  # The saved pair opens the cloud session.
  client = cloud.XiaomiCloud(session, account=fake_xiaomi.base, api=fake_xiaomi.base)
  await client.login_with_token(saved["userId"], saved["passToken"])
  assert len(await client.devices()) == 3


async def test_qr_sign_in_expired_or_unavailable(fake_xiaomi, session, tmp_path):
  credentials, image = tmp_path / "login.json", tmp_path / "login-qr.png"
  fake_xiaomi.scan = None
  with pytest.raises(AuthenticationError, match="not confirmed"):
    # No time for a second code: the one that expired is the whole attempt.
    await qr.login(session, credentials, image, announce=lambda message: None, wait=0, **qr_options(fake_xiaomi))
  assert not image.exists() and not credentials.exists()
  assert [entry[1] for entry in fake_xiaomi.requests] == ["/longPolling/loginUrl"]
  fake_xiaomi.qr = False
  with pytest.raises(AuthenticationError, match="HTTP 500"):
    await qr.login(session, credentials, image, announce=lambda message: None, **qr_options(fake_xiaomi))
  with pytest.raises(ValueError, match="different files"):
    await qr.login(session, image, image, announce=lambda message: None, **qr_options(fake_xiaomi))


async def test_expired_qr_code_is_replaced_until_scanned(fake_xiaomi, session, tmp_path):
  credentials, image = tmp_path / "login.json", tmp_path / "login-qr.png"
  fake_xiaomi.scans = [None, None]  # the first two codes end unscanned, as after about a hundred seconds
  announced, images = [], []

  async def on_poll():
    images.append(image.read_bytes())

  fake_xiaomi.on_poll = on_poll
  saved = await qr.login(session, credentials, image, announce=announced.append, **qr_options(fake_xiaomi))
  assert saved == {"userId": USER_ID, "passToken": PASS_TOKEN}
  assert json.loads(credentials.read_text()) == saved
  # Three codes were asked for, each one in place while its poll waited.
  assert [entry[1] for entry in fake_xiaomi.requests] == ["/longPolling/loginUrl"] * 3
  assert images == [PNG, PNG, PNG] and not image.exists()
  expired = f"The QR code has expired; open {image.resolve()} again for a new one."
  assert announced == [f"Open {image.resolve()} and scan the QR code in Xiaomi Home.", expired, expired]


async def test_qr_sign_in_gives_up_after_the_wait(fake_xiaomi, session, tmp_path):
  credentials, image = tmp_path / "login.json", tmp_path / "login-qr.png"
  fake_xiaomi.scan = None  # nobody scans

  async def on_poll():
    await asyncio.sleep(0.05)  # a code lasts a moment

  fake_xiaomi.on_poll = on_poll
  announced = []
  with pytest.raises(AuthenticationError, match="not confirmed"):
    await qr.login(session, credentials, image, announce=announced.append, wait=0.5, **qr_options(fake_xiaomi))
  codes = [entry for entry in fake_xiaomi.requests if entry[1] == "/longPolling/loginUrl"]
  assert 3 <= len(codes) <= 12
  assert announced[0].startswith("Open ") and len(announced) == len(codes)
  assert all("has expired" in line for line in announced[1:])
  assert not image.exists() and not credentials.exists()


async def test_qr_service_may_not_send_the_client_elsewhere(fake_xiaomi, session, tmp_path):
  credentials = tmp_path / "login.json"
  options = qr_options(fake_xiaomi)
  port = fake_xiaomi.base.rsplit(":", 1)[1]
  elsewhere = [
    ({"qr": f"http://localhost:{port}/qr.png", "lp": fake_xiaomi.base + "/lp"}, "unexpected location"),
    ({"qr": fake_xiaomi.base + "/qr.png", "lp": f"http://localhost:{port}/lp"}, "unexpected location"),
    ({"qr": "https://127.0.0.1/qr.png", "lp": fake_xiaomi.base + "/lp"}, "unexpected location"),
    ({"qr": "http://user@127.0.0.1/qr.png", "lp": fake_xiaomi.base + "/lp"}, "unexpected location"),
    ({"lp": fake_xiaomi.base + "/lp"}, "failed or expired"),
  ]
  for links, message in elsewhere:
    fake_xiaomi.qr_links = links
    with pytest.raises(AuthenticationError, match=message):
      await qr.login(session, credentials, tmp_path / "login-qr.png", announce=lambda message: None, **options)
    assert not credentials.exists()
    assert not (tmp_path / "login-qr.png").exists()
  assert fake_xiaomi.requests == [("GET", "/longPolling/loginUrl", fake_xiaomi.requests[0][2])] * len(elsewhere)


def test_qr_hosts_of_the_real_service():
  trusted = frozenset()
  for url in (
    "https://account.xiaomi.com/longPolling/qr?u=1", "https://lp.account.xiaomi.com/longPolling/lp",
    "https://eu.lp.account.xiaomi.com/longPolling/lp?_t=1",
  ):
    assert qr.check_url(url, "https", trusted) == url
  for url in (
    "http://account.xiaomi.com/longPolling/qr", "https://account.xiaomi.com.evil.example/qr",
    "https://lp.account.xiaomi.com.evil.example/lp", "https://evil.example/qr",
    "https://user@account.xiaomi.com/qr", "https://user:pass@account.xiaomi.com/qr", "not a url",
  ):
    with pytest.raises(AuthenticationError, match="unexpected location"):
      qr.check_url(url, "https", trusted)
  with pytest.raises(AuthenticationError):
    qr.check_url("https://account.xiaomi.com/qr", "http", trusted)
  assert qr.check_url("http://127.0.0.1:8080/qr", "http", frozenset({"127.0.0.1"}))


def test_errors_are_sanitized():
  assert str(AuthenticationError("x")) == "x"
  error = CloudError("Xiaomi cloud rejected the request (code 5)", code=5)
  assert (error.code, str(error)) == (5, "Xiaomi cloud rejected the request (code 5)")
  assert CloudError("x").code is None
  assert "code" not in str(CloudError("x"))

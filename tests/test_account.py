# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The sign-in flow: QR or saved credentials, the device store and the LAN check."""

import json
import stat
from functools import partial
from pathlib import Path

from conftest import DEVICE_ID, Offline
from fake_xiaomi import COOKER_MAC, COOKER_TOKEN, PASS_TOKEN, USER_ID

from miocooker.account import Endpoints, mask, read_credentials, report, sign_in
from miocooker.config import Config
from miocooker.cooker import Cooker

TOKEN = COOKER_TOKEN


def make_config(tmp_path, **options) -> Config:
  values = dict(
    cooker_ip=None, cooker_token=None, cooker_model=None, cooker_mac=None,
    name="Мультиварка", language="ru",
    xiaomi_credentials=tmp_path / "login.json", xiaomi_devices=tmp_path / "devices.json",
  )
  values.update(options)
  return Config(**values)


def endpoints(server) -> Endpoints:
  return Endpoints(account=server.base, api=server.base, hosts=frozenset({"127.0.0.1"}), scheme="http")


def mode(path: Path) -> int:
  return stat.S_IMODE(path.stat().st_mode)


async def test_sign_in_by_qr(tmp_path, fake_xiaomi, rice_cooker, lan, session):
  cooker = rice_cooker
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  config = make_config(tmp_path)
  announced = []

  records = await sign_in(
    session, config, tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi), announce=announced.append,
  )

  assert records == [{
    "did": "2", "name": "Рисоварка", "model": "chunmi.cooker.normal2", "region": "cn",
    "ip": "127.0.0.1", "mac": "aa:bb:cc:12:34:56", "token": TOKEN,
    "supported": True, "lan_verified": True,
  }]
  # Only the status was read from the cooker.
  assert cooker.requests == [{"id": 1, "method": "get_prop", "params": ["all"]}]
  # Credentials and device store hold tokens and are private; the QR code is gone.
  store = tmp_path / "devices.json"
  saved = json.loads(store.read_text())
  assert saved["cookers"] == records and saved["updated_at"]
  assert mode(store) == 0o600
  credentials = tmp_path / "login.json"
  assert json.loads(credentials.read_text()) == {"userId": USER_ID, "passToken": PASS_TOKEN}
  assert mode(credentials) == 0o600
  assert not (tmp_path / "login-qr.png").exists()
  assert announced == [f"Open {tmp_path / 'login-qr.png'} and scan the QR code in Xiaomi Home."]


async def test_saved_credentials_skip_the_qr(tmp_path, fake_xiaomi, lan, session):
  (tmp_path / "login.json").write_text(json.dumps({"user_id": USER_ID, "pass_token": PASS_TOKEN}))
  fake_xiaomi.qr = False  # the QR service is down and must not be needed
  lan.arp = {"192.0.2.10": bytes.fromhex("001122334455")}  # another device holds the address

  records = await sign_in(session, make_config(tmp_path), tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi))

  assert [(record["ip"], record["lan_verified"]) for record in records] == [("192.0.2.10", False)]
  # The address was left alone because it belongs to someone else.
  assert Offline.asked == []
  assert [entry[:2] for entry in fake_xiaomi.requests] == [("POST", "/home/device_list")]
  assert len(fake_xiaomi.logins) == 1


async def test_expired_credentials_lead_to_a_new_qr(tmp_path, fake_xiaomi, lan, session):
  (tmp_path / "login.json").write_text(json.dumps({"userId": USER_ID, "passToken": "old-token"}))
  fake_xiaomi.users[USER_ID] = "new-token"
  fake_xiaomi.scan = {"code": 0, "userId": USER_ID, "passToken": "new-token"}

  records = await sign_in(session, make_config(tmp_path), tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi))

  assert fake_xiaomi.logins == [
    {"userId": USER_ID, "passToken": "old-token"}, {"userId": USER_ID, "passToken": "new-token"},
  ]
  assert [entry[1] for entry in fake_xiaomi.requests][0] == "/longPolling/loginUrl"
  assert json.loads((tmp_path / "login.json").read_text()) == {"userId": USER_ID, "passToken": "new-token"}
  assert len(records) == 1 and "old-token" not in json.dumps(records)


async def test_cooker_found_by_mac_after_an_address_change(tmp_path, fake_xiaomi, rice_cooker, lan, session):
  cooker = rice_cooker
  # The address the cloud reports is stale; discovery finds the cooker elsewhere.
  lan.found = {"127.0.0.1": (DEVICE_ID, COOKER_MAC), "127.0.0.2": (b"\x01", bytes(6))}
  lan.arp = {"192.0.2.10": bytes.fromhex("001122334455"), "127.0.0.1": COOKER_MAC}

  records = await sign_in(session, make_config(tmp_path), tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi))

  assert (records[0]["ip"], records[0]["lan_verified"]) == ("127.0.0.1", True)
  assert [request["method"] for request in cooker.requests] == ["get_prop"]
  assert lan.discoveries == 1


async def test_discovery_runs_only_while_the_cloud_address_is_silent(tmp_path, fake_xiaomi, rice_cooker, lan, session):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  lan.found = {"127.0.0.9": (DEVICE_ID, COOKER_MAC)}

  records = await sign_in(session, make_config(tmp_path), tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi))

  assert (records[0]["ip"], records[0]["lan_verified"]) == ("127.0.0.1", True)
  assert lan.discoveries == 0


async def test_wrong_token_is_not_verified(tmp_path, fake_xiaomi, make_cooker, rice_cooker, lan, session):
  # Another token: the cooker answers, but its replies do not verify.
  cooker = await make_cooker(token="c" * 32)
  lan.factory = partial(Cooker, port=cooker.port)
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"

  records = await sign_in(session, make_config(tmp_path), tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi))

  assert (records[0]["ip"], records[0]["lan_verified"]) == ("127.0.0.1", False)
  assert len(cooker.requests) == 0  # its replies do not verify, so nothing counts as a request


async def test_unsupported_cooker_is_saved_but_not_contacted(tmp_path, fake_xiaomi, lan, session):
  fake_xiaomi.devices.append({
    "did": "4", "name": "Старая", "model": "chunmi.cooker.eh1", "localip": "192.0.2.50",
    "mac": "AA-BB-CC-00-00-01", "token": "d" * 32, "isOnline": False,
  })

  records = await sign_in(session, make_config(tmp_path), tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi))

  assert [(record["did"], record["supported"], record["lan_verified"]) for record in records] == [
    ("2", True, False), ("4", False, False),
  ]
  assert Offline.asked == ["192.0.2.10"]


async def test_account_without_a_cooker(tmp_path, fake_xiaomi, lan, session):
  fake_xiaomi.devices = [dict(device, model="chuangmi.plug.v1") for device in fake_xiaomi.devices]

  records = await sign_in(session, make_config(tmp_path), tmp_path / "login-qr.png", endpoints=endpoints(fake_xiaomi))

  assert records == []
  assert json.loads((tmp_path / "devices.json").read_text())["cookers"] == []
  assert Offline.asked == []


def test_report_masks_tokens():
  records = [{
    "did": "2", "name": "Рисоварка", "model": "chunmi.cooker.normal2", "region": "cn",
    "ip": "192.0.2.10", "mac": "aa:bb:cc:12:34:56", "token": TOKEN, "supported": True, "lan_verified": True,
  }, {
    "did": "4", "name": "Старая", "model": "chunmi.cooker.eh1", "region": "cn",
    "ip": None, "mac": None, "token": "", "supported": False, "lan_verified": False,
  }]
  lines = report(records, Path("devices.json"))
  assert lines == [
    "Рисоварка\tchunmi.cooker.normal2\tdid 2\tcn\t192.0.2.10\taa:bb:cc:12:34:56\tbbbb…bbbb\ttoken verified on the LAN",
    "Старая\tchunmi.cooker.eh1\tdid 4\tcn\t-\t-\tunknown\tunsupported model",
    "2 cooker(s) saved to devices.json",
  ]
  shown = report(records, Path("devices.json"), show_token=True)
  assert TOKEN in shown[0] and "unknown" in shown[1]
  assert "not found on the LAN" in report([dict(records[0], lan_verified=False)], Path("x"))[0]


def test_mask():
  assert mask(TOKEN) == "bbbb…bbbb"
  assert mask("1234567890abcdef4321") == "1234…4321"
  assert mask("short") == "unknown"
  assert mask("") == "unknown"
  assert mask(None) == "unknown"


def test_read_credentials(tmp_path):
  path = tmp_path / "login.json"
  assert read_credentials(path) is None
  for content in ("not json", "[]", '{"userId": "1"}', '{"userId": "", "passToken": "t"}',
                  '{"userId": "1", "passToken": 5}', '{"userId": "1", "passToken": ""}'):
    path.write_text(content)
    assert read_credentials(path) is None, content
  path.write_text('{"userId": 1000000123, "passToken": "camel"}')
  assert read_credentials(path) == {"user_id": "1000000123", "pass_token": "camel"}
  path.write_text('{"user_id": "1", "pass_token": "snake"}')
  assert read_credentials(path) == {"user_id": "1", "pass_token": "snake"}
  path.chmod(0)
  assert read_credentials(path) is None  # unreadable, like a missing file
  path.chmod(0o600)

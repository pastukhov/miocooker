# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The sign-in from the page while no cooker is configured."""

import asyncio
import json
import os
import stat

import pytest
from fake_xiaomi import COOKER_TOKEN, PASS_TOKEN, PNG, USER_ID, device

from miocooker import account, service
from conftest import Offline, make_bridge

SIGNED_IN = {"code": 0, "userId": USER_ID, "passToken": PASS_TOKEN}


def bridge_for(tmp_path, **options):
  """A bridge without a cooker whose sign-in files live in the test directory."""
  values = {
    "cooker_ip": None, "cooker_token": None,
    "xiaomi_credentials": tmp_path / "login.json", "xiaomi_devices": tmp_path / "devices.json",
  }
  values.update(options)
  return make_bridge(setup=True, **values)[0]


async def until(condition):
  for _ in range(500):
    if condition():
      return
    await asyncio.sleep(0.01)
  raise AssertionError("the state was not reached in time")


def saved(tmp_path) -> list[dict]:
  return json.loads((tmp_path / "devices.json").read_text())["cookers"]


def mode(path) -> int:
  return stat.S_IMODE(path.stat().st_mode)


async def test_codes_until_one_is_scanned(tmp_path, fake_endpoints, fake_xiaomi, rice_cooker, monkeypatch):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"  # the cooker is this one, on a loopback port
  setup = bridge_for(tmp_path).setup
  fake_xiaomi.scans = [None, None]  # the first two codes are not scanned
  offered, phases = [], []
  confirming = account.confirm_on_lan

  async def on_poll():
    offered.append((setup.view(), setup.code))  # what the page reads while a code is on offer

  async def look_for_cookers(record):
    phases.append((setup.phase, setup.code))  # signed in: the cookers are looked for
    return await confirming(record)

  fake_xiaomi.on_poll = on_poll
  monkeypatch.setattr(account, "confirm_on_lan", look_for_cookers)
  record = await setup.round()

  assert (record["did"], record["name"], record["lan_verified"]) == ("2", "Рисоварка", True)
  assert [(view["phase"], view["code"]) for view, _ in offered] == [("waiting", 1), ("waiting", 2), ("waiting", 3)]
  assert all(code == PNG for _, code in offered)
  assert phases == [("checking", None)]
  # One cooker to serve: the store keeps it alone, and nothing is on offer any more.
  assert (setup.phase, setup.code, setup.view()["code"]) == ("saved", None, 0)
  assert saved(tmp_path) == [record]
  assert mode(tmp_path / "devices.json") == 0o600 and mode(tmp_path / "login.json") == 0o600
  # The page learns what the account holds, and no credential.
  shown = json.dumps(setup.view())
  assert setup.cookers == [
    {"name": "Рисоварка", "model": "chunmi.cooker.normal2", "did": "2", "supported": True, "found": True},
  ]
  assert COOKER_TOKEN not in shown and PASS_TOKEN not in shown and USER_ID not in shown


async def test_another_round_when_the_page_asks(tmp_path, fake_endpoints, fake_xiaomi, rice_cooker, lan):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  answering = lan.factory  # the cooker, when it is on
  setup = bridge_for(tmp_path).setup
  setup.wait = 0  # a round ends with the first code nobody scans
  fake_xiaomi.scan = None
  rounds = asyncio.create_task(setup.rounds())
  await until(lambda: setup.phase == "expired")
  assert (setup.code, setup.view()["code"]) == (None, 0)
  assert setup.error == "Xiaomi QR sign-in was not confirmed"
  assert not (tmp_path / "login.json").exists() and not rounds.done()
  # The page asks for another round: the code is scanned now, but the cooker is silent.
  assert setup.retry() is True
  fake_xiaomi.scan = SIGNED_IN
  lan.factory = Offline
  await until(lambda: setup.phase == "off-line")
  assert [(cooker["did"], cooker["supported"], cooker["found"]) for cooker in setup.cookers] == [("2", True, False)]
  # Once it is switched on the next round finds it, without another code: the credentials are saved.
  assert setup.retry() is True
  lan.factory = answering
  record = await asyncio.wait_for(rounds, 10)
  assert (record["did"], record["lan_verified"], setup.phase) == ("2", True, "saved")
  codes = sum(1 for _, path, _ in fake_xiaomi.requests if path == "/longPolling/loginUrl")
  assert codes == 2
  assert saved(tmp_path) == [record]


async def test_several_cookers_stay_for_the_configuration(tmp_path, fake_endpoints, fake_xiaomi, rice_cooker):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  fake_xiaomi.devices.append(
    device("4", "chunmi.cooker.normal2", name="Вторая", ip="127.0.0.1", mac="AA-BB-CC-65-43-21", token=COOKER_TOKEN),
  )
  setup = bridge_for(tmp_path).setup
  assert await setup.round() is None
  # The page names them; which one to serve is set with cooker.did, so both stay in the store.
  assert setup.phase == "several"
  assert [cooker["did"] for cooker in setup.cookers if cooker["found"]] == ["2", "4"]
  assert sorted(record["did"] for record in saved(tmp_path)) == ["2", "4"]


async def test_the_cooker_named_in_the_configuration(tmp_path, fake_endpoints, fake_xiaomi, rice_cooker, lan):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  fake_xiaomi.devices.append(
    device("4", "chunmi.cooker.normal2", name="Вторая", ip="192.0.2.14", mac="AA-BB-CC-65-43-21", token=COOKER_TOKEN),
  )
  answering = lan.factory

  def by_address(address, token, **options):
    return Offline(address, token) if address != "127.0.0.1" else answering(address, token, **options)

  lan.factory = by_address
  setup = bridge_for(tmp_path, cooker_did="4").setup  # named in the configuration, but switched off
  assert await setup.round() is None
  # The other cooker is on and answers, yet it is not taken for the one named.
  assert (setup.phase, setup.error) == ("off-line", "")
  assert [(cooker["did"], cooker["found"]) for cooker in setup.cookers] == [("2", True), ("4", False)]
  assert Offline.asked == ["192.0.2.14"]
  assert sorted(record["did"] for record in saved(tmp_path)) == ["2", "4"]


async def test_failures_the_page_can_retry(tmp_path, fake_endpoints, fake_xiaomi, lan):
  setup = bridge_for(tmp_path).setup
  fake_xiaomi.qr = False  # the QR service is down
  assert await setup.round() is None
  assert (setup.phase, setup.error, setup.retry()) == ("failed", "Xiaomi QR service HTTP 500", True)
  # An account with nothing the gateway can serve.
  fake_xiaomi.qr = True
  fake_xiaomi.devices = [dict(item, model="chuangmi.plug.v1") for item in fake_xiaomi.devices]
  assert await setup.round() is None
  assert (setup.phase, setup.cookers, setup.error) == ("off-line", [], "")


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into any directory")
async def test_a_store_that_cannot_be_written(tmp_path, fake_endpoints, fake_xiaomi, rice_cooker):
  sealed = tmp_path / "sealed"
  sealed.mkdir()
  sealed.chmod(0o500)
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  setup = bridge_for(tmp_path, xiaomi_devices=sealed / "devices.json").setup
  assert await setup.round() is None
  # Said as it is, so that the read-only directory is found from the page.
  assert setup.phase == "failed" and "Permission denied" in setup.error and str(sealed) in setup.error


async def test_the_bridge_starts_again_with_the_cooker_found(
  tmp_path, fake_endpoints, fake_xiaomi, rice_cooker, monkeypatch,
):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  served = []

  async def serve(bridge, broker, config):
    served.append(broker)  # nothing is published while no cooker is served
    await asyncio.Future()

  monkeypatch.setattr(service, "serve", serve)
  monkeypatch.setattr(service, "SETUP_GRACE", 0)
  bridge = bridge_for(tmp_path)
  assert (bridge.setup.phase, bridge.cooker, bridge.state) == ("idle", None, None)
  # Ends once the page has been told, so that the gateway starts again with the cooker.
  assert await bridge.run() is True
  assert served == [None] and bridge.setup.phase == "saved"
  assert saved(tmp_path)[0]["did"] == "2"

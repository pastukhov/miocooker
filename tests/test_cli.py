# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The command line: the sign-in command and the messages without a cooker."""

import json

import pytest
from fake_xiaomi import COOKER_TOKEN

from miocooker import cli, service
from miocooker.config import load_config

CONFIG = '[xiaomi]\ncredentials = "login.json"\ndevices = "devices.json"\n[mqtt]\nhost = "192.0.2.2"\n'
COOKER = "Рисоварка\tchunmi.cooker.normal2\tdid 2\tcn\t127.0.0.1\taa:bb:cc:12:34:56"


def write(tmp_path, body=CONFIG):
  path = tmp_path / "config.toml"
  path.write_text(body, encoding="utf-8")
  return path


async def login(config, capsys, *arguments):
  args = cli.arguments(("-c", str(config), "login", *arguments))
  assert await cli.run(args, load_config(config)) is True
  return capsys.readouterr().out


async def test_login_command(tmp_path, capsys, fake_endpoints, fake_xiaomi, rice_cooker):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  seen = {}

  async def on_poll():
    seen["image"] = (tmp_path / "login-qr.png").read_bytes()

  fake_xiaomi.on_poll = on_poll
  config = write(tmp_path)

  out = await login(config, capsys)

  # The QR code is in place while the command waits and named on the terminal.
  assert seen["image"].startswith(b"\x89PNG\r\n\x1a\n")
  assert f"Open {tmp_path / 'login-qr.png'} and scan the QR code in Xiaomi Home." in out
  assert f"{COOKER}\tbbbb…bbbb\ttoken verified on the LAN" in out
  assert f"1 cooker(s) saved to {tmp_path / 'devices.json'}" in out
  assert COOKER_TOKEN not in out and "pass-token-value" not in out
  assert not (tmp_path / "login-qr.png").exists()
  assert json.loads((tmp_path / "devices.json").read_text())["cookers"][0]["token"] == COOKER_TOKEN
  # The next sign-in needs no QR code: the saved credentials are used.
  # (The store is removed first: a loopback address is fine for the fake
  # cooker here but not for a configuration.)
  (tmp_path / "devices.json").unlink()
  fake_xiaomi.qr = False
  out = await login(config, capsys, "--show-token")
  assert f"{COOKER}\t{COOKER_TOKEN}\ttoken verified on the LAN" in out
  assert "Open" not in out
  assert [entry[1] for entry in fake_xiaomi.requests] == [
    "/longPolling/loginUrl", "/home/device_list", "/home/device_list",
  ]


async def test_login_writes_the_qr_code_where_asked(tmp_path, capsys, fake_endpoints, fake_xiaomi, rice_cooker):
  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  image = tmp_path / "shared" / "code.png"
  image.parent.mkdir()
  seen = {}

  async def on_poll():
    seen["image"] = image.read_bytes()

  fake_xiaomi.on_poll = on_poll
  out = await login(write(tmp_path), capsys, "--qr-image", str(image))
  assert seen["image"].startswith(b"\x89PNG") and not image.exists()
  assert f"Open {image} and scan the QR code" in out


async def test_login_without_any_cooker(tmp_path, fake_endpoints, fake_xiaomi):
  fake_xiaomi.devices = []
  config = write(tmp_path)
  with pytest.raises(ValueError, match="No chunmi.cooker device in this Xiaomi account"):
    await login(config, None)
  # The account credentials are kept all the same.
  assert (tmp_path / "login.json").exists()
  assert json.loads((tmp_path / "devices.json").read_text())["cookers"] == []


async def test_qr_code_nobody_scanned(tmp_path, fake_endpoints, fake_xiaomi, lan):
  from miocooker.xiaomi.errors import AuthenticationError

  fake_xiaomi.scan = None
  with pytest.raises(AuthenticationError, match="Xiaomi QR sign-in was not confirmed"):
    await login(write(tmp_path), None, "--qr-wait", "0")
  assert not (tmp_path / "login.json").exists() and not (tmp_path / "devices.json").exists()


async def test_expired_qr_code_is_replaced(tmp_path, capsys, fake_endpoints, fake_xiaomi, rice_cooker):
  from miocooker.xiaomi import qr

  fake_xiaomi.devices[1]["localip"] = "127.0.0.1"
  fake_xiaomi.scans = [None, None]
  out = await login(write(tmp_path), capsys)
  # Every new code is named on the terminal, so the reader knows to open the file again.
  assert f"Open {tmp_path / 'login-qr.png'} and scan the QR code in Xiaomi Home." in out
  assert out.count(f"The QR code has expired; open {tmp_path / 'login-qr.png'} again for a new one.") == 2
  assert f"{COOKER}\tbbbb…bbbb\ttoken verified on the LAN" in out
  assert cli.arguments(("login",)).qr_wait == qr.QR_WAIT


def test_messages_without_a_cooker(tmp_path, caplog, monkeypatch):
  config = write(tmp_path, '[mqtt]\nhost = "192.0.2.2"\n')
  assert cli.main(["-c", str(config), "status"]) == 1
  assert "No cooker token: run `miocooker login`, open the web page or set cooker.token" in caplog.text
  # With the page on, the bridge starts without a cooker: the page signs in to find one.
  started = []

  class Gateway:
    def __init__(self, config, cooker):
      started.append(cooker)

    async def run(self):
      return True

  monkeypatch.setattr(service, "Bridge", Gateway)
  assert cli.main(["-c", str(config), "mqtt"]) == 0 and started == [None]
  # Without the page there is nowhere to sign in from.
  write(tmp_path, '[mqtt]\nhost = "192.0.2.2"\n[web]\nenabled = false\n')
  assert cli.main(["-c", str(config), "mqtt"]) == 1 and started == [None]
  write(tmp_path)
  assert cli.main(["-c", str(tmp_path / "missing.toml"), "login"]) == 1
  assert "FileNotFoundError opening the configuration" in caplog.text
  assert cli.main(["-c", str(config), "start", "kuaizhu"]) == 1
  assert not (tmp_path / "devices.json").exists()


def test_usage():
  with pytest.raises(SystemExit) as done:
    cli.main(["--version"])
  assert done.value.code == 0
  for arguments in (["nonsense"], ["start"], [], ["hold"], ["hold", "--temperature", "60"]):
    with pytest.raises(SystemExit) as done:
      cli.main(arguments)
    assert done.value.code == 2


def test_start_command(tmp_path, caplog, monkeypatch):
  import logging

  calls = []
  caplog.set_level(logging.INFO)

  class Cooker:
    model = None

    async def start(self, program, minutes=None, *, delay=None, now=None, auto_keep_warm=None):
      calls.append((program, minutes, delay, auto_keep_warm))
      return program

    def close(self):
      pass

  monkeypatch.setattr(cli, "cooker_from_config", lambda config: Cooker())
  config = write(tmp_path)
  assert cli.main(["-c", str(config), "start", "zhuzhou", "--minutes", "120"]) == 0
  assert cli.main(["-c", str(config), "start", "kuaizhu", "--delay", "60"]) == 0
  # On by default: what the page of the gateway saves is what the command line goes by too.
  assert calls == [("zhuzhou", 120, None, True), ("kuaizhu", None, 60, True)]
  assert "Started zhuzhou for 120 minutes, keeping warm afterwards" in caplog.text
  assert "Started kuaizhu in 60 minutes, keeping warm afterwards" in caplog.text
  # A flag counts for that start alone.
  assert cli.main(["-c", str(config), "start", "kuaizhu", "--no-auto-keep-warm"]) == 0
  assert cli.main(["-c", str(config), "start", "cooking", "--delay", "30", "--auto-keep-warm"]) == 0
  assert calls[2:] == [("kuaizhu", None, None, False), ("cooking", None, 30, True)]
  # A program that cannot keep warm is started as it is, and is refused the choice.
  assert cli.main(["-c", str(config), "start", "cake"]) == 0
  assert cli.main(["-c", str(config), "start", "cake", "--no-auto-keep-warm"]) == 1
  assert calls[4:] == [("cake", None, None, None)]
  assert "cannot keep the dish warm" in caplog.text
  # What the page switched off stays off here: the setting is read at every start.
  (tmp_path / "settings.json").write_text('{"auto_keep_warm": false}', encoding="utf-8")
  caplog.clear()
  assert cli.main(["-c", str(config), "start", "kuaizhu"]) == 0
  assert cli.main(["-c", str(config), "start", "kuaizhu", "--auto-keep-warm"]) == 0
  assert calls[5:] == [("kuaizhu", None, None, False), ("kuaizhu", None, None, True)]
  assert "Started kuaizhu, without keeping warm afterwards" in caplog.text


def test_hold_command(tmp_path, caplog, monkeypatch):
  import logging

  calls = []
  caplog.set_level(logging.INFO)

  class Cooker:
    async def hold(self, target, minutes):
      calls.append((target, minutes))

    def close(self):
      pass

  monkeypatch.setattr(cli, "cooker_from_config", lambda config: Cooker())
  config = write(tmp_path)
  assert cli.main(["-c", str(config), "hold", "--temperature", "60", "--minutes", "90"]) == 0
  # The water is what is asked for; the sensor is held below it, at the band of the configured line.
  assert calls == [(54, 90)]
  assert "Keeping the water at 60 °C for 90 minutes (bottom sensor 54 °C)" in caplog.text
  config = write(tmp_path, CONFIG.replace("[mqtt]", "[cooker]\nsensor_slope = 1\nsensor_intercept = 0\n[mqtt]"))
  assert cli.main(["-c", str(config), "hold", "--temperature", "60", "--minutes", "90"]) == 0
  assert calls == [(54, 90), (60, 90)]
  # Outside the water's range nothing reaches the cooker.
  assert cli.main(["-c", str(config), "hold", "--temperature", "20", "--minutes", "90"]) == 1
  assert "The water temperature must be from 30 to 85 °C" in caplog.text
  assert calls == [(54, 90), (60, 90)]


def test_raw_parameters_are_checked_as_json(tmp_path):
  config = write(tmp_path, CONFIG.replace('[mqtt]', 'allow_raw = true\n[mqtt]'))
  assert cli.main(["-c", str(config), "raw", "miio.info", "{"]) == 1
  assert cli.main(["-c", str(config), "raw", "miio.info", '{"a": 1}']) == 1


def test_discover_names_the_way_out_of_a_container_when_nothing_answers(monkeypatch, capsys):
  async def nothing(*args, **options):
    return {}

  monkeypatch.setattr(cli, "discover", nothing)
  assert cli.main(["discover"]) == 0
  # The table stays clean for whatever reads it; the hint is on the error stream.
  assert "tools discover" in capsys.readouterr().err


def test_discover_says_nothing_more_when_a_device_answers(monkeypatch, capsys):
  async def found(*args, **options):
    return {"192.0.2.10": (bytes.fromhex("01279404"), None)}

  monkeypatch.setattr(cli, "discover", found)
  assert cli.main(["discover"]) == 0
  out = capsys.readouterr()
  assert (out.out, out.err) == ("192.0.2.10\t01279404\t-\n", "")

# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Fake devices for the tests: a cooker speaking miIO, the Xiaomi cloud and a stub bridge."""

import asyncio
import socket
import tempfile
from datetime import datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from fake_xiaomi import COOKER_TOKEN, FakeXiaomi

from miocooker import account, profiles
from miocooker.config import Config
from miocooker.cooker import Cooker, CookerStatus
from miocooker.protocol import (
  HELLO, HEADER, HEADER_SIZE, Crypto, MiioDeviceError, MiioError, build_request, parse_reply,
)
from miocooker.service import Bridge

TOKEN = "0123456789abcdef0123456789abcdef"
# Hello reply of a chunmi.cooker.normal2: its clock counts seconds since boot.
DEVICE_ID = bytes.fromhex("07279404")
DEVICE_TS = 0x0006A7AA

# Read from a chunmi.cooker.normal2 with Wi-Fi firmware 2.1.3 while keeping warm.
KEEP_WARM = ["autokeepwarm", "0001", "1000004200", "0c1c0a290c03", "114", "695", "60",
             "000f", "050415", "0003001a", "0104", "ffffffffffff011effff010a0001404b"]
# From the python-miio CookerStatus docstring.
WAITING = ["waiting", "0001", "null", "22", "60", "-1", "60", "1407", "05060f",
           "00030017", "0100", "13281323ffff011effff010000001617"]
RUNNING = ["running", "0001", "03000000ff", "031e0b23", "39", "-1", "60", "0607", "05040f",
           "00030017", "0100", "ffffffffffff011effff010003055332"]
# From the same cooker while holding water for 90 minutes: the last two bytes of
# `custom` are two sensor readings, the bottom one first (60 °C here).
HOLD_RUNNING = ["running", "0101", "020c0000ff", "0c03123b", "89", "-1", "90", "0007", "050415",
                "0003001a", "0104", "ffffffffffff011effff013002013c32"]
# From the same cooker on 2026-12-03 at 22:29:45, waiting for a start due at 22:32: a program of
# 30 minutes sent to be ready at 23:02. `t_func` is then the minute of the day the schedule was
# set and `t_precook` the minute of the day the dish is to be ready; `temp` is the cold pot.
SCHEDULED = ["precook", "0103", "00010000ff", "48", "1350", "1382", "30", "0007", "050415",
             "00030017", "0100", "ffffffffffff011effff001e0000302c"]


def hello_reply(device_id: bytes, ts: int) -> bytes:
  return HEADER.pack(0x2131, HEADER_SIZE, 0, device_id, ts) + b"\xff" * 16


class FakeCooker(asyncio.DatagramProtocol):
  """Answers hellos and encrypted requests.

  `outcomes` maps a method to outcomes served in order; the last one repeats.
  An outcome is a result or a MiioDeviceError to raise as a device error.
  """

  def __init__(self, token: str = TOKEN, *, silent: int = 0):
    self.crypto = Crypto(bytes.fromhex(token))
    self.device_id = DEVICE_ID
    self.ts = DEVICE_TS
    self.silent = silent
    self.requests: list[dict] = []
    self.frames: list[bytes] = []
    self.bursts = 0
    self._last_hello = 0.0
    self.outcomes: dict[str, list] = {}

  @property
  def port(self) -> int:
    return self.transport.get_extra_info("sockname")[1]

  def connection_made(self, transport):
    self.transport = transport

  def datagram_received(self, data, addr):
    if data == HELLO:
      now = asyncio.get_running_loop().time()
      if now - self._last_hello > 0.2:
        self.bursts += 1
      self._last_hello = now
      self.transport.sendto(hello_reply(self.device_id, self.ts), addr)
      return
    self.frames.append(data)
    try:
      _, _, payload = parse_reply(self.crypto, data)
    except Exception:
      # Like a device faced with a request checksummed with another token.
      self.transport.sendto(
        build_request(self.crypto, self.device_id, self.ts + 1, {"id": 0, "error": {"code": -301}}), addr,
      )
      return
    self.requests.append(payload)
    if len(self.requests) <= self.silent:
      return
    outcomes = self.outcomes.get(payload["method"], [["ok"]])
    outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
    if isinstance(outcome, MiioDeviceError):
      reply = {"id": payload["id"], "error": {"code": outcome.code, "message": outcome.message}}
    else:
      reply = {"id": payload["id"], "result": outcome}
    self.ts += 1
    self.transport.sendto(build_request(self.crypto, self.device_id, self.ts, reply), addr)


@pytest.fixture
async def make_cooker():
  servers = []

  async def start(**options) -> FakeCooker:
    loop = asyncio.get_running_loop()
    _, protocol = await loop.create_datagram_endpoint(
      lambda: FakeCooker(**options), local_addr=("127.0.0.1", 0), family=socket.AF_INET,
    )
    servers.append(protocol)
    return protocol

  yield start
  for server in servers:
    server.transport.close()


@pytest.fixture
async def fake_cooker(make_cooker) -> FakeCooker:
  return await make_cooker()


@pytest.fixture
async def fake_xiaomi():
  """The account, QR and API services of Xiaomi on a loopback port.

  Request verifications that failed are reported when the test is over.
  """
  server = FakeXiaomi()
  await server.start()
  yield server
  await server.stop()
  assert not server.checks, server.checks


@pytest.fixture
async def session():
  """An HTTP client session for the code under test."""
  async with aiohttp.ClientSession() as client:
    yield client


class Offline:
  """Stands in for a cooker that never answers and records the addresses asked."""

  asked = []

  def __init__(self, address, token, **options):
    Offline.asked.append(address)

  async def status(self):
    raise MiioError("no answer")

  def close(self):
    pass


@pytest.fixture
def lan(monkeypatch):
  """Control what a search on the LAN finds: discovery, ARP and the cooker client."""
  state = SimpleNamespace(found={}, arp={}, factory=Offline, discoveries=0)
  Offline.asked = []

  async def discover(timeout=3.0):
    state.discoveries += 1
    return dict(state.found)

  monkeypatch.setattr(account, "discover", discover)
  monkeypatch.setattr(account, "arp_mac", lambda ip: state.arp.get(ip))
  monkeypatch.setattr(account, "LAN_TIMEOUT", 0.3)
  monkeypatch.setattr(account, "Cooker", lambda *args, **options: state.factory(*args, **options))
  return state


@pytest.fixture
async def rice_cooker(make_cooker, lan):
  """A cooker on a loopback port that answers status requests like the real one."""
  cooker = await make_cooker(token=COOKER_TOKEN)
  cooker.outcomes["get_prop"] = [KEEP_WARM]
  lan.factory = partial(Cooker, port=cooker.port)
  return cooker


LOOPBACK = ("", "localhost", "0.0.0.0", "127.0.0.1", "::1", b"", b"localhost", b"127.0.0.1")


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
  """Tests never resolve a name or send a datagram beyond the loopback interface."""
  real_lookup, real_sendto = socket.getaddrinfo, socket.socket.sendto

  def local(host, *args, **options):
    if host not in (None, *LOOPBACK):
      raise socket.gaierror(f"Tests do not resolve {host!r}")
    return real_lookup(host, *args, **options)

  def loopback(sock, data, *args):
    target = args[-1] if args and isinstance(args[-1], tuple) else None
    if target and target[0] not in LOOPBACK:
      raise OSError(f"Tests send no datagrams to {target[0]}")
    return real_sendto(sock, data, *args)

  monkeypatch.setattr(socket, "getaddrinfo", local)
  monkeypatch.setattr(socket.socket, "sendto", loopback)


@pytest.fixture
def fake_endpoints(monkeypatch, fake_xiaomi):
  """Point the default Xiaomi services at the fake ones for code without an endpoints argument."""
  endpoints = account.Endpoints(
    account=fake_xiaomi.base, api=fake_xiaomi.base, hosts=frozenset({"127.0.0.1"}), scheme="http",
  )
  monkeypatch.setattr(account, "Endpoints", lambda: endpoints)
  return endpoints


class StubCooker:
  """Answers like a cooker without a network: every call is recorded."""

  def __init__(self):
    self.calls = []
    self.value = CookerStatus.from_values(KEEP_WARM)
    self.fail = False
    self.info_available = False
    self.model = None
    self.clock = datetime(2026, 12, 3, 12, 0)  # noon, so that a test does not depend on the hour it runs at
    self.client = SimpleNamespace(retried=None)  # as the bridge finds the real client's

  async def info(self, *, timeout=None):
    self.calls.append(("info", timeout))
    if not self.info_available:
      raise MiioError("user ack timeout (code -9999)")
    self.model = "chunmi.cooker.normal2"
    return {"model": "chunmi.cooker.normal2", "mac": "40:31:3C:12:34:56",
            "firmware_version": "2.1.3", "hardware_version": "V3"}

  async def status(self):
    self.calls.append(("status",))
    if self.fail:
      raise MiioError("192.0.2.10 did not answer get_prop")
    return self.value

  async def temperature_history(self):
    self.calls.append(("history",))
    return (61, 62)

  async def start(self, program, minutes=None, *, delay=None, now=None, auto_keep_warm=None):
    if not profiles.valid_profile_hex(program):
      program = profiles.profile_hex(profiles.DEFAULT_GROUP, program)
    call = ("start", program, minutes)
    if delay is not None or auto_keep_warm is not None:
      call += (delay,)
    if auto_keep_warm is not None:
      call += (auto_keep_warm,)
    self.calls.append(call)
    if auto_keep_warm is not None and profiles.can_keep_warm(program):
      program = profiles.with_keep_warm(program, auto_keep_warm)  # as the client sets it
    if delay is not None:
      moment = now or self.clock
      program = profiles.with_delay(program, delay, moment)
      if not self.fail:
        self.value = self.waiting_for(program, moment)
    if self.fail:
      raise MiioError("192.0.2.10 did not answer set_start")
    return profiles.sealed(program)

  @staticmethod
  def waiting_for(profile: str, now: datetime) -> CookerStatus:
    """What the cooker reports while it waits for the start scheduled in `profile`."""
    hour, minute = profiles.ready_time(profile)
    duration = profiles.profile_times(profile).minutes
    set_at = now.hour * 60 + now.minute + (now.second > 0)
    return CookerStatus.from_values([
      "precook", profile[:4], "00010000ff", "22", str(set_at), str(hour * 60 + minute), str(duration), "0007",
      "050415", "00030017", "0104", f"ffffffffffff011effff{duration:04x}0000302c",
    ])

  async def hold(self, target, minutes):
    profile = profiles.hold_profile(profiles.DEFAULT_GROUP, target, minutes)  # checks the range, as the client does
    self.calls.append(("hold", target, minutes))
    if self.fail:
      raise MiioError("192.0.2.10 did not answer set_start")
    return profile

  async def stop(self):
    self.calls.append(("stop",))
    return "end02"

  async def raw(self, method, params=None):
    self.calls.append(("raw", method, params))
    return ["ok"]

  def close(self):
    pass


class StubBroker:
  """Collects what the bridge publishes instead of talking to a broker."""

  def __init__(self):
    self.published = []
    self.commands = asyncio.Queue(maxsize=16)
    self.client = SimpleNamespace(is_connected=lambda: True)

  async def start(self):
    pass

  async def wait_ready(self, timeout=10):
    pass

  async def stop(self):
    pass

  async def publish(self, topic, payload, *, retain=False):
    self.published.append((topic, payload, retain))

  def to(self, topic):
    return [payload for name, payload, _ in self.published if name == topic]


BRIDGE_TOKEN = "0123456789abcdef0123456789abcdef"


def make_bridge(*, setup: bool = False, **options):
  """A bridge over the stub cooker and broker; options override configuration values.

  `setup` builds the bridge without a cooker, as it starts when none is configured.
  The settings file lies in a directory of its own, so that no test writes one into the tree.
  """
  values = {
    "cooker_ip": "192.0.2.10", "cooker_token": BRIDGE_TOKEN, "cooker_model": None,
    "cooker_mac": None, "name": "Мультиварка", "language": "ru", "poll_interval": 10.0,
    "idle_poll_interval": 30.0, "settings_path": Path(tempfile.mkdtemp()) / "settings.json",
  }
  values.update(options)
  bridge = Bridge(Config(**values), None if setup else StubCooker())
  return bridge, bridge.cooker, StubBroker()

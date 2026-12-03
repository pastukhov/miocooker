# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import asyncio
import datetime
import socket

import pytest

from miocooker.protocol import (
  HEADER_SIZE, Crypto, MiioClient, MiioDeviceError, MiioTokenError, build_request, discover,
  parse_reply,
)
from conftest import DEVICE_ID, DEVICE_TS, TOKEN


def test_crypto_roundtrip():
  crypto = Crypto(bytes.fromhex(TOKEN))
  for size in (1, 15, 16, 17, 64):
    plaintext = bytes(range(size)) * 2
    ciphertext = crypto.encrypt(plaintext)
    assert len(ciphertext) % 16 == 0
    assert crypto.decrypt(ciphertext) == plaintext


def test_token_length():
  with pytest.raises(ValueError):
    Crypto(b"short")


def test_hello_reply_from_a_cooker():
  packet = bytes.fromhex("2131002000000000072794040006a7aaffffffffffffffffffffffffffffffff")
  device_id, ts, payload = parse_reply(Crypto(b"\x00" * 16), packet)
  assert (device_id, ts, payload) == (DEVICE_ID, DEVICE_TS, {})


def test_malformed_frames():
  crypto = Crypto(b"\x00" * 16)
  with pytest.raises(Exception, match="Truncated"):
    parse_reply(crypto, b"\x21\x31")
  with pytest.raises(Exception, match="Malformed"):
    parse_reply(crypto, b"\x00" * 40)


def test_checksum_mismatch_reports_token_problem():
  crypto = Crypto(bytes.fromhex(TOKEN))
  packet = build_request(crypto, DEVICE_ID, DEVICE_TS, {"id": 1, "result": ["ok"]})
  packet = packet[:16] + bytes(16) + packet[HEADER_SIZE:]
  with pytest.raises(MiioTokenError):
    parse_reply(crypto, packet)


def test_request_matches_python_miio():
  miio = pytest.importorskip("miio.protocol")
  token = bytes.fromhex(TOKEN)
  request = {"id": 7, "method": "get_prop", "params": ["all"]}
  ours = build_request(Crypto(token), DEVICE_ID, DEVICE_TS, request)
  header = {
    "length": 0, "unknown": 0, "device_id": DEVICE_ID,
    "ts": datetime.datetime.fromtimestamp(DEVICE_TS, datetime.UTC).replace(tzinfo=None),
  }
  theirs = miio.Message.build(
    {"data": {"value": request}, "header": {"value": header}, "checksum": 0}, token=token,
  )
  assert ours == theirs
  assert miio.Message.parse(ours, token=token).data.value == request


def client_for(fake, **options) -> MiioClient:
  return MiioClient("127.0.0.1", TOKEN, port=fake.port, **options)


async def test_send_uses_the_device_clock(fake_cooker):
  fake_cooker.outcomes["get_prop"] = [["waiting", "0001"]]
  client = client_for(fake_cooker, timeout=1, retries=0)
  try:
    assert await client.send("get_prop", ["all"]) == ["waiting", "0001"]
  finally:
    client.close()
  request = fake_cooker.requests[0]
  assert (request["method"], request["params"]) == ("get_prop", ["all"])
  # The request frame carries the handshake time plus one second.
  _, request_ts, _ = parse_reply(fake_cooker.crypto, fake_cooker.frames[0])
  assert request_ts == DEVICE_TS + 1
  assert fake_cooker.bursts == 1
  assert client.device_id == DEVICE_ID.hex()


async def test_second_request_follows_the_replied_clock(fake_cooker):
  client = client_for(fake_cooker, timeout=1, retries=0)
  try:
    await client.send("get_prop", ["all"])
    await client.send("get_temp_history")
  finally:
    client.close()
  _, first, _ = parse_reply(fake_cooker.crypto, fake_cooker.frames[0])
  _, second, _ = parse_reply(fake_cooker.crypto, fake_cooker.frames[1])
  assert (first, second) == (DEVICE_TS + 1, DEVICE_TS + 2)
  assert fake_cooker.bursts == 1


async def test_requests_are_serialized(fake_cooker):
  client = client_for(fake_cooker, timeout=1, retries=0)
  try:
    await asyncio.gather(client.send("get_prop", ["all"]), client.send("get_temp_history"))
  finally:
    client.close()
  assert [request["method"] for request in fake_cooker.requests] == ["get_prop", "get_temp_history"]
  assert [parse_reply(fake_cooker.crypto, frame)[1] for frame in fake_cooker.frames] == [
    DEVICE_TS + 1, DEVICE_TS + 2,
  ]


async def test_recoverable_error_is_retried(fake_cooker):
  fake_cooker.outcomes["miio.info"] = [
    MiioDeviceError(-9999, "user ack timeout"), {"model": "chunmi.cooker.normal2"},
  ]
  client = client_for(fake_cooker, timeout=1, retries=1)
  try:
    assert await client.send("miio.info") == {"model": "chunmi.cooker.normal2"}
  finally:
    client.close()
  assert len(fake_cooker.requests) == 2


async def test_device_error_is_raised(fake_cooker):
  fake_cooker.outcomes["set_func"] = [MiioDeviceError(-5000, "Invalid json.")]
  client = client_for(fake_cooker, timeout=0.5, retries=2)
  try:
    with pytest.raises(MiioDeviceError) as info:
      await client.send("set_func", ["end02"])
  finally:
    client.close()
  assert info.value.code == -5000
  assert len(fake_cooker.requests) == 1


async def test_timeout_repeats_the_handshake(make_cooker):
  silent = await make_cooker(silent=1)
  client = client_for(silent, timeout=0.3, retries=1)
  try:
    assert await client.send("get_prop", ["all"]) == ["ok"]
  finally:
    client.close()
  assert len(silent.requests) == 2
  assert silent.bursts == 2


async def test_timeout_without_retries(make_cooker):
  silent = await make_cooker(silent=99)
  client = client_for(silent, timeout=0.2, retries=0)
  try:
    with pytest.raises(Exception, match="did not answer"):
      await client.send("get_prop", ["all"])
  finally:
    client.close()


async def test_wrong_token_is_reported(fake_cooker):
  client = MiioClient("127.0.0.1", "00" * 16, port=fake_cooker.port, timeout=0.5, retries=0)
  try:
    with pytest.raises(MiioTokenError):
      await client.send("get_prop", ["all"])
  finally:
    client.close()


async def test_the_lan_is_never_contacted():
  # The suite's guard in conftest.py: nothing resolves beyond the loopback
  # interface and a broadcast is dropped inside the transport.
  with pytest.raises(socket.gaierror, match="do not resolve"):
    socket.getaddrinfo("account.xiaomi.com", 443)
  assert await discover(0.2) == {}

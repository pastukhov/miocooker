# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Minimal miIO UDP transport: hello handshake, encrypted requests and replies.

Frame layout, encryption and timestamps follow the miIO protocol as documented
by python-miio and other open implementations; see NOTICE.
"""

import asyncio
import hashlib
import json
import logging
import re
import socket
import struct
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

LOG = logging.getLogger(__name__)

PORT = 54321
MAGIC = 0x2131
HEADER = struct.Struct(">HHI4sI")
CHECKSUM_SIZE = 16
HEADER_SIZE = HEADER.size + CHECKSUM_SIZE
HELLO = bytes.fromhex("21310020") + b"\xff" * 28
RECOVERABLE_ERRORS = {-30001, -9999}
# Colons as in the ARP table, dashes as the Xiaomi cloud writes them, or bare hex.
MAC = re.compile(r"[0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5}|[0-9a-fA-F]{12}")


def normalize_mac(mac: object) -> str | None:
  """Return a MAC address as lowercase hex without separators, or None."""
  if isinstance(mac, str) and MAC.fullmatch(value := mac.strip()):
    return value.replace(":", "").replace("-", "").lower()
  return None


def format_mac(mac: str | None) -> str | None:
  """Return a hex MAC in the common AA:BB:CC:DD:EE:FF form."""
  value = normalize_mac(mac)
  return ":".join(value[i:i + 2] for i in range(0, 12, 2)) if value else None


class MiioError(Exception):
  """The device could not be reached or rejected a request."""


class MiioTokenError(MiioError):
  """Replies do not verify against the configured token."""


class MiioDeviceError(MiioError):
  """The device answered with an error code."""

  def __init__(self, code: int, message: str):
    super().__init__(f"{message} (code {code})")
    self.code = code
    self.message = message


def md5(data: bytes) -> bytes:
  return hashlib.md5(data).digest()


class Crypto:
  def __init__(self, token: bytes):
    if len(token) != 16:
      raise ValueError("Token must be 16 bytes")
    self.token = token
    key = md5(token)
    self._cipher = lambda: Cipher(algorithms.AES(key), modes.CBC(md5(key + token)))

  def encrypt(self, plaintext: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = self._cipher().encryptor()
    return encryptor.update(padded) + encryptor.finalize()

  def decrypt(self, ciphertext: bytes) -> bytes:
    decryptor = self._cipher().decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def build_request(crypto: Crypto, device_id: bytes, ts: int, request: dict) -> bytes:
  """Serialize an encrypted request frame."""
  data = crypto.encrypt(json.dumps(request).encode("utf-8") + b"\x00")
  header = HEADER.pack(MAGIC, HEADER_SIZE + len(data), 0, device_id, ts)
  return header + md5(header + crypto.token + data) + data


def parse_reply(crypto: Crypto, packet: bytes) -> tuple[bytes, int, dict]:
  """Return the device id, device time and JSON payload of a reply frame.

  Hello replies are 32 bytes long and carry no payload.
  """
  if len(packet) < HEADER_SIZE:
    raise MiioError("Truncated miIO packet")
  magic, length, _, device_id, ts = HEADER.unpack_from(packet)
  if magic != MAGIC or length != len(packet):
    raise MiioError("Malformed miIO packet")
  data = packet[HEADER_SIZE:]
  if length == HEADER_SIZE:
    return device_id, ts, {}
  checksum = packet[HEADER.size:HEADER_SIZE]
  if md5(packet[:HEADER.size] + crypto.token + data) != checksum:
    raise MiioTokenError("Reply checksum mismatch; check the device token")
  try:
    payload = json.loads(crypto.decrypt(data).rstrip(b"\x00").decode("utf-8"))
  except (ValueError, UnicodeDecodeError) as error:
    raise MiioTokenError("Undecodable reply; check the device token") from error
  if not isinstance(payload, dict):
    raise MiioError("Unexpected miIO payload")
  return device_id, ts, payload


class _Receiver(asyncio.DatagramProtocol):
  def __init__(self):
    self.queue: asyncio.Queue = asyncio.Queue()
    self.transport = None

  def connection_made(self, transport):
    self.transport = transport

  def datagram_received(self, data, addr):
    self.queue.put_nowait((data, addr))

  def error_received(self, exc):
    self.queue.put_nowait(exc)


class MiioClient:
  """Sequential miIO client for one device address.

  Requests are stamped with the device's own clock, read during the hello
  handshake, because devices reject timestamps that lag behind their time.
  """

  def __init__(self, host: str, token: bytes | str, *, port: int = PORT,
               timeout: float = 5.0, retries: int = 2):
    self.host = host
    self.port = port
    self.crypto = Crypto(bytes.fromhex(token) if isinstance(token, str) else token)
    self.timeout = timeout
    self.retries = retries
    self._device_id = b""
    self._device_ts = 0
    self._discovered = False
    self._id = 0
    self._lock = asyncio.Lock()
    self._receiver = None
    self._transport = None
    self.retried = None  # called, if set, whenever a request is sent again

  @property
  def device_id(self) -> str:
    return self._device_id.hex()

  async def _endpoint(self) -> _Receiver:
    if self._transport is None or self._transport.is_closing():
      self._receiver = _Receiver()
      loop = asyncio.get_running_loop()
      self._transport, _ = await loop.create_datagram_endpoint(
        lambda: self._receiver, family=socket.AF_INET, local_addr=("0.0.0.0", 0),
      )
    return self._receiver

  async def _exchange(self, packets: list[bytes], request_id: int | None) -> bytes:
    """Send packets and wait for the matching reply from the device."""
    receiver = await self._endpoint()
    queue = receiver.queue
    while not queue.empty():
      queue.get_nowait()
    for packet in packets:
      self._transport.sendto(packet, (self.host, self.port))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + self.timeout
    while True:
      remaining = deadline - loop.time()
      if remaining <= 0:
        raise TimeoutError(f"{self.host} did not answer in time")
      item = await asyncio.wait_for(queue.get(), remaining)
      if isinstance(item, Exception):
        raise OSError(str(item))
      data, addr = item
      if addr[0] != self.host:
        LOG.debug("Ignoring miIO packet from %s", addr[0])
        continue
      try:
        _, _, payload = parse_reply(self.crypto, data)
      except MiioTokenError:
        raise
      except MiioError as error:
        LOG.debug("Dropping malformed miIO packet: %s", error)
        continue
      if request_id is None:
        if not payload:
          return data
        continue
      if payload.get("id") == request_id:
        return data
      LOG.debug("Ignoring reply for request %s while waiting for %s", payload.get("id"), request_id)

  async def handshake(self) -> tuple[bytes, int]:
    """Discover the device id and clock; three hellos cover lost packets."""
    data = await self._exchange([HELLO, HELLO, HELLO], None)
    device_id, ts, _ = parse_reply(self.crypto, data)
    self._device_id, self._device_ts, self._discovered = device_id, ts, True
    return device_id, ts

  async def send(self, method: str, params: list | None = None, *, retries: int | None = None) -> Any:
    """Send a command; callers can disable retries for physical side effects.

    The override is local to this call so concurrent status polls retain their
    normal retry policy.
    """
    attempts = self.retries if retries is None else retries
    if type(attempts) is not int or attempts < 0:
      raise ValueError("retries must be a non-negative integer")
    async with self._lock:
      for attempt in range(attempts + 1):
        last = attempt == attempts
        try:
          if not self._discovered:
            await self.handshake()
          self._id = self._id % 9999 + 1
          request = {"id": self._id, "method": method, "params": [] if params is None else params}
          packet = build_request(self.crypto, self._device_id, self._device_ts + 1, request)
          data = await self._exchange([packet], self._id)
          _, ts, payload = parse_reply(self.crypto, data)
          self._device_ts = ts
          if "error" in payload:
            error = payload["error"]
            raise MiioDeviceError(int(error.get("code", 0)), str(error.get("message", "")))
          return payload.get("result")
        except (TimeoutError, OSError) as error:
          self._discovered = False
          if last:
            raise MiioError(f"{self.host} did not answer {method}") from error
          LOG.warning("%s: %s (%s), retrying", self.host, method, type(error).__name__)
          if self.retried is not None:
            self.retried()
        except MiioDeviceError as error:
          if error.code not in RECOVERABLE_ERRORS or last:
            raise
          LOG.warning("%s: %s", self.host, error)
          if self.retried is not None:
            self.retried()
      raise MiioError("unreachable")

  def close(self):
    if self._transport is not None:
      try:
        self._transport.close()
      except RuntimeError:
        pass  # the event loop that owns the socket is already closed
      self._transport = None
      self._receiver = None


def arp_mac(ip: str) -> bytes | None:
  """Look up the hardware address of a neighbour in the Linux ARP table."""
  try:
    with open("/proc/net/arp", encoding="ascii") as stream:
      for line in stream.read().splitlines()[1:]:
        columns = line.split()
        if len(columns) >= 4 and columns[0] == ip and columns[3] != "00:00:00:00:00:00":
          return bytes.fromhex(columns[3].replace(":", ""))
  except (OSError, ValueError):
    return None
  return None


async def discover(timeout: float = 3.0) -> dict[str, tuple[bytes, bytes | None]]:
  """Send hellos to the broadcast address and collect device id and MAC per IP.

  The limited broadcast leaves through the default route; with many virtual
  interfaces it has to be an explicit IPv4 socket.
  """
  loop = asyncio.get_running_loop()
  receiver = _Receiver()
  transport, _ = await loop.create_datagram_endpoint(lambda: receiver, family=socket.AF_INET)
  transport.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
  found = {}
  try:
    for _ in range(3):
      transport.sendto(HELLO, ("255.255.255.255", PORT))
    deadline = loop.time() + timeout
    while True:
      remaining = deadline - loop.time()
      if remaining <= 0:
        break
      try:
        item = await asyncio.wait_for(receiver.queue.get(), remaining)
      except TimeoutError:
        break
      if isinstance(item, Exception):
        break
      data, addr = item
      try:
        device_id, ts, payload = parse_reply(Crypto(b"\x00" * 16), data)
      except MiioError:
        continue
      if payload or addr[0] in found:
        continue
      found[addr[0]] = (device_id, ts)
  finally:
    transport.close()
  return {address: (device_id, arp_mac(address)) for address, (device_id, _) in found.items()}

# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Sign in to Xiaomi Home and save the cookers of the account with their tokens."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import aiohttp

from . import profiles
from .cooker import Cooker
from .protocol import MiioError, arp_mac, discover, format_mac, normalize_mac
from .xiaomi import cloud, qr
from .xiaomi.errors import AuthenticationError
from .xiaomi.files import atomic_write

LOG = logging.getLogger(__name__)
COOKER_MODELS = ("chunmi.cooker.", "chunmi.pre_cooker.")
LAN_TIMEOUT = 3.0


@dataclass(frozen=True)
class Endpoints:
  """The Xiaomi services; tests replace them with local ones."""
  account: str | None = None
  api: str | None = None
  hosts: frozenset[str] = frozenset()
  scheme: str = "https"


def mask(token: str | None) -> str:
  """A token with only its first and last four characters."""
  if isinstance(token, str) and len(token) >= 12:
    return f"{token[:4]}…{token[-4:]}"
  return "unknown"


def read_credentials(path: Path) -> dict[str, str] | None:
  """The userId and passToken saved by the QR sign-in, or None when unusable."""
  try:
    saved = json.loads(path.read_text(encoding="utf-8"))
    user = str(saved.get("userId") or saved.get("user_id") or "")
    token = saved.get("passToken") or saved.get("pass_token")
    if not user or not isinstance(token, str) or not token:
      return None
    return {"user_id": user, "pass_token": token}
  except (OSError, ValueError, AttributeError):
    return None


def save_devices(path: Path, cookers: list[dict]) -> None:
  """Write the device store; it holds tokens, so it stays private."""
  document = {
    "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    "cookers": cookers,
  }
  atomic_write(path, json.dumps(document, indent=2, ensure_ascii=False).encode("utf-8"))


def cooker_records(devices: list[cloud.CloudDevice], region: str) -> list[dict]:
  """The cookers among the devices of the account, in the shape of the device store."""
  records, seen = [], set()
  for device in devices:
    if not device.model.startswith(COOKER_MODELS) or device.did in seen:
      continue
    seen.add(device.did)
    records.append({
      "did": device.did, "name": device.name, "model": device.model, "region": region,
      "ip": device.host or None, "mac": format_mac(device.mac), "token": device.token,
      "supported": device.model in profiles.SUPPORTED_MODELS, "lan_verified": False,
    })
  return records


async def lan_addresses(record: dict):
  """Yield the address reported by the cloud, then the one the cooker answers hellos from."""
  if record.get("ip"):
    yield [record["ip"]]
  mac = normalize_mac(record.get("mac"))
  if mac:
    wanted, known = bytes.fromhex(mac), record.get("ip")
    yield [
      address for address, (_, found) in sorted((await discover()).items())
      if found == wanted and address != known
    ]


async def confirm_on_lan(record: dict) -> bool:
  """Ask the cooker for its status on the LAN; True when it accepts the token.

  The address that answered replaces the address reported by the cloud.
  Nothing but a status request is sent.
  """
  mac = bytes.fromhex(normalize_mac(record.get("mac")) or "")
  async for addresses in lan_addresses(record):
    for address in addresses:
      neighbour = arp_mac(address)
      if mac and neighbour and neighbour != mac:
        LOG.info("%s: %s belongs to another device now", record["name"], address)
        continue
      cooker = Cooker(address, record["token"], model=record["model"],
                      timeout=LAN_TIMEOUT, retries=0)
      try:
        await cooker.status()
      except MiioError as error:
        LOG.info("%s: no answer at %s (%s)", record["name"], address, type(error).__name__)
        continue
      except ValueError:
        # The reply verified against the token; only its content is unexpected.
        LOG.warning("%s: unexpected status from %s", record["name"], address)
      finally:
        cooker.close()
      record["ip"] = address
      return True
  return False


async def sign_in(session: aiohttp.ClientSession, config, qr_image: Path | None = None, *,
                  endpoints: Endpoints | None = None, announce=qr.announce,
                  qr_wait: float = qr.QR_WAIT, show=None, ready=None) -> list[dict]:
  """Sign in to Xiaomi Home and save the cookers of the account to the device store.

  Saved credentials are reused while Xiaomi accepts them; otherwise the QR code
  written to `qr_image`, or handed to `show(png)`, has to be scanned in Xiaomi
  Home while this runs; an expired code is replaced until `qr_wait` seconds
  have passed. `ready()` is called once the account is signed in. Every
  supported cooker is then asked for its status on the LAN, which proves its
  token and finds its address.
  """
  endpoints = endpoints or Endpoints()
  client = cloud.XiaomiCloud(session, account=endpoints.account, api=endpoints.api)
  credentials = read_credentials(config.xiaomi_credentials)
  if credentials is not None:
    try:
      await client.login_with_token(**credentials)
      LOG.info("Using the saved Xiaomi credentials")
    except AuthenticationError:
      LOG.info("The saved Xiaomi credentials are not accepted; sign in with the QR code again")
      credentials = None
  if credentials is None:
    await qr.login(
      session, config.xiaomi_credentials, qr_image, account=client.account,
      hosts=endpoints.hosts, scheme=endpoints.scheme, announce=announce, wait=qr_wait, show=show,
    )
    credentials = read_credentials(config.xiaomi_credentials)
    await client.login_with_token(**credentials)
    LOG.info("Xiaomi credentials saved to %s", config.xiaomi_credentials)
  if ready is not None:
    ready()
  devices = await client.devices()
  records = cooker_records(devices, client.region)
  LOG.info("Region %s: %d device(s), %d cooker(s)", client.region, len(devices), len(records))
  for record in records:
    if record["supported"]:
      record["lan_verified"] = await confirm_on_lan(record)
  save_devices(config.xiaomi_devices, records)
  return records


def report(records: list[dict], store: Path, *, show_token: bool = False) -> list[str]:
  """One line per saved cooker and a last line naming the device store."""
  lines = []
  for record in records:
    if record["lan_verified"]:
      note = "token verified on the LAN"
    elif record["supported"]:
      note = "not found on the LAN"
    else:
      note = "unsupported model"
    token = record["token"] or "unknown"
    lines.append("\t".join((
      record["name"], record["model"], f"did {record['did']}", record["region"],
      record["ip"] or "-", record["mac"] or "-",
      token if show_token else mask(token), note,
    )))
  lines.append(f"{len(records)} cooker(s) saved to {store}")
  return lines

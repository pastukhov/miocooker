# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""The sign-in from the page while no cooker is configured: QR codes until one is scanned."""

import asyncio
import logging

import aiohttp

from . import account
from .xiaomi import qr
from .xiaomi.errors import XiaomiError

LOG = logging.getLogger(__name__)


class Setup:
  """Sign in to Xiaomi Home from the page and find the cooker on the LAN.

  The page reads `view()`: its phase says what to show and whether a code is on
  offer. Nothing reaches MQTT from here; the gateway starts again with the
  cooker that was found.
  """

  def __init__(self, config, wait: float = qr.QR_WAIT):
    self.config = config
    self.wait = wait  # seconds to offer codes in a round before the page may ask for another
    self.phase = "idle"  # idle, waiting, checking, saved, off-line, several, expired or failed
    self.cookers: list[dict] = []  # what the account holds, without tokens
    self.error = ""  # the message of a failure
    self.generation = 0  # counts the codes shown, so the page loads each one once
    self._code: bytes | None = None
    self._running = False
    self.again = asyncio.Event()  # set by the page to ask for another round

  def view(self) -> dict:
    """The state of the sign-in for the page."""
    return {
      "phase": self.phase, "cookers": self.cookers, "error": self.error,
      "code": self.generation if self._code is not None else 0,
    }

  @property
  def code(self) -> bytes | None:
    """The PNG of the code on offer."""
    return self._code

  def retry(self) -> bool:
    """Ask for another round; refused while one runs."""
    if self._running:
      return False
    self.again.set()
    return True

  async def rounds(self) -> dict:
    """Round after round until a cooker is found, and return its record.

    The first round starts at once; the others when the page asks.
    """
    while True:
      record = await self.round()
      if record is not None:
        return record
      self.again.clear()
      await self.again.wait()

  async def round(self) -> dict | None:
    """One attempt: a code until it is scanned, then the cookers of the account on the LAN.

    Returns the cooker to serve, or None when the page has to say why not and
    offer another round.
    """
    self._running = True
    self.phase, self.cookers, self.error, self._code = "waiting", [], "", None
    try:
      try:
        async with aiohttp.ClientSession() as session:
          records = await account.sign_in(
            session, self.config, show=self._show, ready=self._entered, qr_wait=self.wait,
          )
      except qr.CodeExpired as error:
        self._end("expired", error)
        return None
      except (XiaomiError, aiohttp.ClientError, OSError, ValueError) as error:
        LOG.warning("Sign-in from the page failed (%s): %s", type(error).__name__, error)
        self._end("failed", error)
        return None
      self._code = None
      self.cookers = [
        {"name": record.get("name"), "model": record.get("model"), "did": record.get("did"),
         "supported": bool(record.get("supported")), "found": bool(record.get("lan_verified"))}
        for record in records
      ]
      chosen = self.config.cooker_did  # the cooker named in the configuration, if there is one
      found = [
        record for record in records
        if record.get("supported") and record.get("lan_verified")
        and (chosen is None or record.get("did") == chosen)
      ]
      if len(found) == 1:
        # The store keeps the cooker to serve: with another supported one in it, saved or not,
        # the start would ask which of them to take.
        account.save_devices(self.config.xiaomi_devices, found)
        self.phase = "saved"
        return found[0]
      self.phase = "several" if len(found) > 1 else "off-line"
      LOG.info("No single cooker to serve yet: %s", self.phase)
      return None
    finally:
      self._running = False

  def _show(self, png: bytes) -> None:
    self._code = png
    self.generation += 1
    self.phase = "waiting"

  def _entered(self) -> None:
    self._code = None
    self.phase = "checking"

  def _end(self, phase: str, error: Exception) -> None:
    self._code = None
    self.phase = phase
    self.error = str(error)

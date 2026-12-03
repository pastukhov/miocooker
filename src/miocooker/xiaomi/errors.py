# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Sanitized errors: never include cloud bodies, URLs or credentials."""


class XiaomiError(Exception):
  """Base error with a safe, fixed message."""


class AuthenticationError(XiaomiError):
  """The account needs to be authenticated again."""


class CodeExpired(AuthenticationError):
  """The QR code was not scanned while it was offered."""


class CloudError(XiaomiError):
  """A cloud request failed; the numeric cloud code is safe to show."""

  def __init__(self, message: str, *, code: int | None = None):
    super().__init__(message)
    self.code = code

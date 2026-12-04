# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""What the gateway remembers between starts and restarts, changed from the page."""

import json
import logging
from pathlib import Path

from .xiaomi.files import atomic_write

LOG = logging.getLogger(__name__)

DEFAULTS = {"auto_keep_warm": True}


def load(path: Path) -> dict:
  """The stored settings; whatever is missing or unreadable counts as default."""
  try:
    stored = json.loads(path.read_text(encoding="utf-8"))
  except FileNotFoundError:
    return dict(DEFAULTS)
  except (OSError, ValueError) as error:
    LOG.warning("%s is unreadable (%s); the settings are default", path.name, type(error).__name__)
    return dict(DEFAULTS)
  settings = dict(DEFAULTS)
  if isinstance(stored, dict):
    for key, default in DEFAULTS.items():
      if type(stored.get(key)) is type(default):
        settings[key] = stored[key]
  return settings


def save(path: Path, settings: dict) -> None:
  """Write the settings through a private temporary file, as the device store is written."""
  atomic_write(path, json.dumps(settings, indent=2).encode("utf-8"))

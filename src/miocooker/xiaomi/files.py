# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Write a file through a private temporary file so readers never see a partial one."""

import os
import tempfile
from pathlib import Path


def atomic_write(path: Path, data: bytes) -> None:
  with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as part:
    try:
      part.write(data)
      part.close()
      os.replace(part.name, path)
    finally:
      Path(part.name).unlink(missing_ok=True)

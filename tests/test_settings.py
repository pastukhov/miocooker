# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""What the gateway remembers between starts: whether to keep the dish warm after a program."""

import pytest

from miocooker import settings


def test_nothing_saved_is_the_default(tmp_path):
  assert settings.load(tmp_path / "settings.json") == {"auto_keep_warm": True}
  # On by default, as the switch of the app is.
  assert settings.DEFAULTS["auto_keep_warm"] is True


def test_saved_and_read_again(tmp_path):
  path = tmp_path / "local" / "settings.json"
  path.parent.mkdir()
  settings.save(path, {"auto_keep_warm": False})
  assert path.read_text(encoding="utf-8") == '{\n  "auto_keep_warm": false\n}'
  assert settings.load(path) == {"auto_keep_warm": False}
  # Nothing is left behind but the file itself: no temporary file of the write.
  assert [entry.name for entry in path.parent.iterdir()] == ["settings.json"]
  settings.save(path, {"auto_keep_warm": True})
  assert settings.load(path) == {"auto_keep_warm": True}
  # A directory that is not there is not made: the failure is named to the one who asked.
  with pytest.raises(FileNotFoundError):
    settings.save(tmp_path / "missing" / "settings.json", {"auto_keep_warm": True})


def test_an_unreadable_file_is_the_default(tmp_path, caplog):
  path = tmp_path / "settings.json"
  for body in ("", "{", "[]", '{"auto_keep_warm": "false"}', '{"auto_keep_warm": 1}', '{"auto_keep_warm": null}'):
    path.write_text(body, encoding="utf-8")
    assert settings.load(path) == {"auto_keep_warm": True}, body
  assert "settings.json is unreadable" in caplog.text
  # What is saved is of another kind than asked for; another key of the file does not stand in the way.
  path.write_text('{"auto_keep_warm": false, "other": 1}', encoding="utf-8")
  assert settings.load(path) == {"auto_keep_warm": False}

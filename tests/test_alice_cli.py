# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import pytest

from miocooker.alice.__main__ import instance_lock, main
from miocooker.alice.auth import verify_password
from test_alice_config import settings


def test_only_one_service_can_own_a_database(tmp_path):
  database = tmp_path / 'state' / 'alice.sqlite3'
  with instance_lock(database):
    with pytest.raises(ValueError, match='already running'):
      with instance_lock(database):
        pytest.fail('A second service acquired the same database')
  with instance_lock(database):
    pass
  assert not database.exists()


def test_check_config_has_no_network_or_database_side_effects(settings, monkeypatch, capsys):
  path, env = settings
  for key, value in env.items():
    monkeypatch.setenv(key, value)
  assert main(['-c', str(path), 'check-config']) == 0
  assert not (path.parent / 'alice.sqlite3').exists()
  assert not (path.parent / 'alice.sqlite3.lock').exists()
  assert env['MIOCOOKER_ALICE_CLIENT_SECRET'] not in capsys.readouterr().out


def test_password_command_hashes_hidden_prompt_without_password_in_output(monkeypatch, capsys):
  monkeypatch.setattr('getpass.getpass', lambda prompt: 'owner-password-for-tests')
  assert main(['hash-password']) == 0
  output = capsys.readouterr().out.strip()
  assert 'owner-password-for-tests' not in output
  assert verify_password('owner-password-for-tests', output)

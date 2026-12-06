# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
import pytest

from miocooker.alice.config import load_config


@pytest.fixture
def settings(tmp_path):
  path = tmp_path / 'alice.toml'
  path.write_text('''public_url = "https://cooker.example.com"
[oauth]
client_id = "private-cooker"
username = "owner"
[callbacks]
skill_id = "11111111-2222-3333-4444-555555555555"
''')
  env = {
    'MIOCOOKER_ALICE_CLIENT_SECRET': 's' * 40,
    'MIOCOOKER_ALICE_PASSWORD_HASH': 'pbkdf2_sha256$600000$' + 'A' * 22 + '$' + 'A' * 43,
    'MIOCOOKER_ALICE_CALLBACK_TOKEN': 'owner-token-for-testing',
  }
  return path, env


def test_safe_defaults_and_relative_database(settings):
  path, env = settings
  config = load_config(path, environ=env)
  assert config.allow_start is False
  assert config.bridge_url == 'http://127.0.0.1:8098'
  assert config.host == '127.0.0.1'
  assert config.database == path.parent / 'alice.sqlite3'
  assert config.programs['baking'] == 'cake'
  assert env['MIOCOOKER_ALICE_CLIENT_SECRET'] not in repr(config)
  assert env['MIOCOOKER_ALICE_CALLBACK_TOKEN'] not in repr(config)


@pytest.mark.parametrize('key', [
  'MIOCOOKER_ALICE_CLIENT_SECRET', 'MIOCOOKER_ALICE_PASSWORD_HASH', 'MIOCOOKER_ALICE_CALLBACK_TOKEN',
])
def test_missing_secret_fails_closed(settings, key):
  path, env = settings
  del env[key]
  with pytest.raises(ValueError):
    load_config(path, environ=env)


@pytest.mark.parametrize('section', [
  '\n[bridge]\nurl="http://example.org:8098"\n',
  '\n[bridge]\nurl="http://user:password@127.0.0.1:8098"\n',
  '\n[bridge]\nurl="http://127.0.0.1:8098/api"\n',
  '\n[bridge]\ntimeout=10\n',
  '\n[bridge]\nstate_max_age=nan\n',
  '\n[programs]\nbaking="deadbeef"\n',
  '\n[programs]\nrice="jingzhu"\n',
  '\n[programs]\none="cake"\ntwo="cake"\n',
  '\n[listen]\nhost="0.0.0.0"\n',
])
def test_unsafe_configuration_is_rejected(settings, section):
  path, env = settings
  path.write_text(path.read_text() + section)
  with pytest.raises(ValueError):
    load_config(path, environ=env)


@pytest.mark.parametrize('url', ['http://cooker.example.com', 'https://cooker.example.com/path',
                                 'https://user:secret@cooker.example.com', 'https://cooker.example.com?key=1'])
def test_public_endpoint_must_be_https_origin(settings, url):
  path, env = settings
  path.write_text(path.read_text().replace('https://cooker.example.com', url))
  with pytest.raises(ValueError):
    load_config(path, environ=env)


def test_truncated_password_hash_is_not_accepted_by_config_check(settings):
  path, env = settings
  env['MIOCOOKER_ALICE_PASSWORD_HASH'] = 'pbkdf2_sha256$600000$test$test'
  with pytest.raises(ValueError):
    load_config(path, environ=env)


def test_callback_skill_id_must_be_a_real_uuid(settings):
  path, env = settings
  path.write_text(path.read_text().replace('11111111-2222-3333-4444-555555555555', '-' * 36))
  with pytest.raises(ValueError):
    load_config(path, environ=env)


@pytest.mark.parametrize('host', [
  '127.0.0.1', '::1', '10.20.30.40', '172.16.0.10', '172.31.255.10',
  '192.168.203.10', 'fd12:3456:789a::10',
])
def test_listener_accepts_loopback_and_explicit_private_interface(settings, host):
  path, env = settings
  path.write_text(path.read_text() + f'\n[listen]\nhost="{host}"\n')
  config = load_config(path, environ=env)
  assert config.host == host
  assert config.public_url == 'https://cooker.example.com'
  assert config.bridge_url == 'http://127.0.0.1:8098'


@pytest.mark.parametrize('host', [
  '0.0.0.0', '::', '8.8.8.8', '2001:4860:4860::8888', '224.0.0.1', 'ff02::1',
  '169.254.1.10', 'fe80::1', '192.0.2.10', '100.64.0.10', '172.32.0.10',
  'alice.local', '::ffff:192.168.1.10', 'fd12::10%eth0',
])
def test_listener_rejects_wildcard_public_or_ambiguous_addresses(settings, host):
  path, env = settings
  path.write_text(path.read_text() + f'\n[listen]\nhost="{host}"\n')
  with pytest.raises(ValueError):
    load_config(path, environ=env)


def test_listener_requires_a_string_ip_even_for_private_numeric_address(settings):
  path, env = settings
  path.write_text(path.read_text() + '\n[listen]\nhost=3232235786\n')
  with pytest.raises(ValueError):
    load_config(path, environ=env)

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
  assert config.host == '0.0.0.0'
  assert config.database == path.parent / 'alice.sqlite3'
  assert config.programs['baking'] == 'cake'
  assert env['MIOCOOKER_ALICE_CLIENT_SECRET'] not in repr(config)
  assert env['MIOCOOKER_ALICE_CALLBACK_TOKEN'] not in repr(config)


def test_the_numbers_are_served_to_whoever_knows_a_token_and_to_nobody_by_default(settings):
  path, env = settings
  assert load_config(path, environ=env).metrics_token == ''  # no route at all
  env['MIOCOOKER_ALICE_METRICS_TOKEN'] = 'metrics-token-for-tests-0123456789'
  config = load_config(path, environ=env)
  assert config.metrics_token == 'metrics-token-for-tests-0123456789'
  assert config.metrics_token not in repr(config)
  path.write_text(path.read_text() + '\n[metrics]\ntoken_env = "MY_OWN_TOKEN"\n')
  named = load_config(path, environ={**env, 'MY_OWN_TOKEN': 'another-token-0123456789'})
  assert named.metrics_token == 'another-token-0123456789'


def test_a_metrics_token_that_could_be_guessed_is_refused(settings):
  path, env = settings
  for token in ('short', 'has a space in it 0123456789', 'x' * 257, 'токен-для-метрик-0123456789'):
    env['MIOCOOKER_ALICE_METRICS_TOKEN'] = token
    with pytest.raises(ValueError, match='metrics token'):
      load_config(path, environ=env)
  env['MIOCOOKER_ALICE_METRICS_TOKEN'] = '   '  # set to nothing: no route
  assert load_config(path, environ=env).metrics_token == ''


@pytest.mark.parametrize('key', [
  'MIOCOOKER_ALICE_CLIENT_SECRET', 'MIOCOOKER_ALICE_PASSWORD_HASH', 'MIOCOOKER_ALICE_CALLBACK_TOKEN',
])
def test_missing_secret_fails_closed(settings, key):
  path, env = settings
  del env[key]
  with pytest.raises(ValueError):
    load_config(path, environ=env)


@pytest.mark.parametrize('section', [
  '\n[bridge]\nurl="http://8.8.8.8:8098"\n',
  '\n[bridge]\nurl="http://0.0.0.0:8098"\n',
  '\n[bridge]\nurl="http://[::ffff:8.8.8.8]:8098"\n',
  '\n[bridge]\nurl="http://user:password@127.0.0.1:8098"\n',
  '\n[bridge]\nurl="http://127.0.0.1:8098/api"\n',
  '\n[bridge]\ntimeout=10\n',
  '\n[bridge]\nstate_max_age=nan\n',
  '\n[programs]\nbaking="deadbeef"\n',
  '\n[programs]\nrice="jingzhu"\n',
  '\n[programs]\none="cake"\ntwo="cake"\n',
  '\n[listen]\nhost="8.8.8.8"\n',
  '\n[listen]\nhost="alice.local"\n',
  '\n[listen]\nport="8099"\n',
  '\n[metrics]\ntoken_env=""\n',
  '\n[metrics]\ntoken_env=8096\n',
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
  '0.0.0.0', '::',  # what a container with a published port listens on
])
def test_listener_accepts_loopback_all_addresses_and_explicit_private_interface(settings, host):
  path, env = settings
  path.write_text(path.read_text() + f'\n[listen]\nhost="{host}"\n')
  config = load_config(path, environ=env)
  assert config.host == host
  assert config.public_url == 'https://cooker.example.com'
  assert config.bridge_url == 'http://127.0.0.1:8098'


@pytest.mark.parametrize('host', [
  '8.8.8.8', '2001:4860:4860::8888', '224.0.0.1', 'ff02::1',
  '169.254.1.10', 'fe80::1', '192.0.2.10', '100.64.0.10', '172.32.0.10',
  'alice.local', '::ffff:192.168.1.10', 'fd12::10%eth0',
])
def test_listener_rejects_public_or_ambiguous_addresses(settings, host):
  path, env = settings
  path.write_text(path.read_text() + f'\n[listen]\nhost="{host}"\n')
  with pytest.raises(ValueError):
    load_config(path, environ=env)


@pytest.mark.parametrize('url', [
  'http://miocooker:8098', 'http://miocooker', 'http://gateway.local', 'http://miocooker-1:8098',
])
def test_the_gateway_may_be_named_and_is_asked_by_an_address_then(settings, url):
  # A name, such as the Compose service of the gateway, is accepted here; the
  # gateway client resolves it and goes only to a loopback or private address.
  path, env = settings
  path.write_text(path.read_text() + f'\n[bridge]\nurl="{url}"\n')
  assert load_config(path, environ=env).bridge_url == url


def test_listener_requires_a_string_ip_even_for_private_numeric_address(settings):
  path, env = settings
  path.write_text(path.read_text() + '\n[listen]\nhost=3232235786\n')
  with pytest.raises(ValueError):
    load_config(path, environ=env)

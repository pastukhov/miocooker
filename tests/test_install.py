# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""Exercise the installer only in tmp directories with inert system commands."""

import json
import os
from pathlib import Path
import shlex
import stat
import subprocess

import pytest


INSTALLER = Path(__file__).parents[1] / "deploy" / "install.sh"


def installation(tmp_path, *, inplace=False, symlink_target=False):
  source = tmp_path / "source"
  target = source if inplace else tmp_path / "installed"
  source.mkdir()
  configured_target = target
  if symlink_target:
    configured_target = tmp_path / "target-alias"
    configured_target.symlink_to(target, target_is_directory=True)
  for name in ("Dockerfile", ".dockerignore", "pyproject.toml", "LICENSE", "NOTICE", "docker-compose.yml"):
    (source / name).write_text("new source\n")
  for name in ("src", "deploy", "local", "local-alice", "local-alice/state"):
    (source / name).mkdir()
  (source / "src/module.py").write_text("source remains intact\n")
  (source / "deploy/miocooker-compose.service").write_text("test unit\n")
  for name in ("local/config.toml", "local/endpoints.env", "local-alice/alice.toml", "local-alice/alice.env"):
    (source / name).write_text(f"new {name}\n")
  unit = tmp_path / "unit.service"
  script = INSTALLER.read_text().replace("target=/opt/miocooker", f"target={shlex.quote(str(configured_target))}")
  script = script.replace("/etc/systemd/system/miocooker.service", shlex.quote(str(unit)))
  path = source / "deploy/install.sh"
  path.write_text(script)

  binary = tmp_path / "bin"
  binary.mkdir()
  calls = tmp_path / "calls.jsonl"
  stub = '''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['INSTALL_TEST_CALLS'], 'a') as f:
    f.write(json.dumps([name, *args]) + '\\n')
if name == 'id':
    print('0' if args == ['-u'] else '1000' if args[0] in ('-u', '-g') else 'test-owner')
elif name == 'install':
    mode = 0o755
    while args and args[0].startswith('-'):
        flag, value = args[:2]
        args = args[2:]
        if flag == '-m': mode = int(value, 8)
    source, target = map(pathlib.Path, args)
    assert str(target).startswith(os.environ['INSTALL_TEST_ROOT'] + '/')
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(mode)
'''
  for name in ("docker", "systemctl", "sleep", "chown", "install", "id"):
    command = binary / name
    command.write_text(stub)
    command.chmod(0o755)
  env = os.environ | {
    "PATH": str(binary) + os.pathsep + os.environ["PATH"],
    "SUDO_USER": "test-owner", "INSTALL_TEST_ROOT": str(tmp_path),
    "INSTALL_TEST_CALLS": str(calls),
  }

  def run():
    result = subprocess.run(["sh", str(path)], cwd=source, env=env, text=True, capture_output=True)
    recorded = [json.loads(line) for line in calls.read_text().splitlines()]
    return result, recorded

  return source, target, run


def test_fresh_install_prepares_both_services_before_start(tmp_path):
  source, target, run = installation(tmp_path)
  result, calls = run()
  assert result.returncode == 0, result.stderr
  for name in ("local/config.toml", "local/endpoints.env", "local-alice/alice.toml", "local-alice/alice.env"):
    assert (target / name).read_bytes() == (source / name).read_bytes()
    assert stat.S_IMODE((target / name).stat().st_mode) == 0o600
  assert stat.S_IMODE((target / "local-alice/state").stat().st_mode) == 0o700
  assert (target / ".env").read_text() == "MIOCOOKER_UID=1000\nMIOCOOKER_GID=1000\n"
  check = ["docker", "compose", "run", "--rm", "--no-deps", "alice", "check-config"]
  assert calls.index(["docker", "compose", "config", "--quiet"]) < calls.index(check)
  assert calls.index(check) < calls.index(["systemctl", "restart", "miocooker.service"])


def test_upgrade_preserves_configuration_environment_and_sqlite(tmp_path):
  source, target, run = installation(tmp_path)
  for name in ("local", "local-alice/state"):
    (target / name).mkdir(parents=True)
  kept = (".env", "local/config.toml", "local/endpoints.env", "local-alice/alice.toml",
          "local-alice/alice.env", "local-alice/state/alice.sqlite3")
  for name in kept:
    (target / name).write_text(f"keep {name}\n")
  (source / "local-alice/state/alice.sqlite3").write_text("different source state\n")
  result, _ = run()
  assert result.returncode == 0, result.stderr
  for name in kept:
    assert (target / name).read_text() == f"keep {name}\n"


def test_migration_with_source_state_fails_before_target_changes(tmp_path):
  source, target, run = installation(tmp_path)
  target.mkdir()
  (target / "Dockerfile").write_text("old source\n")
  (source / "local-alice/state/alice.sqlite3").write_text("OAuth and command state\n")
  result, calls = run()
  assert result.returncode != 0
  assert "state" in result.stderr
  assert (target / "Dockerfile").read_text() == "old source\n"
  assert not (target / "local-alice").exists()
  assert not any(call[0] in ("systemctl", "chown", "install") for call in calls)


@pytest.mark.parametrize("symlink_target", [False, True])
def test_install_from_target_does_not_remove_its_own_sources(tmp_path, symlink_target):
  source, target, run = installation(tmp_path, inplace=True, symlink_target=symlink_target)
  original = (source / "deploy/install.sh").read_bytes()
  result, _ = run()
  assert result.returncode == 0, result.stderr
  assert (target / "deploy/install.sh").read_bytes() == original
  assert (target / "src/module.py").read_text() == "source remains intact\n"

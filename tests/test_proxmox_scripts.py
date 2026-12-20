"""Static checks on the Proxmox LXC helper scripts in ``proxmox/``.

The scripts only run on a Proxmox host, so these tests check what can be
checked offline: bash syntax, shellcheck when installed, and the
community-scripts conventions the engine (``build.func``) relies on.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CT = ROOT / "proxmox" / "ct" / "viofosync.sh"
INSTALL = ROOT / "proxmox" / "install" / "viofosync-install.sh"
STORAGE = ROOT / "proxmox" / "viofosync-storage.sh"
SCRIPTS = [CT, INSTALL, STORAGE]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_bash_syntax(script: Path) -> None:
    subprocess.run(["bash", "-n", str(script)], check=True)


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_shellcheck(script: Path) -> None:
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed")
    # The community-scripts helpers (msg_info, $STD, color vars, …) are
    # defined by the engine at runtime, so "not assigned" / "can't follow"
    # warnings are expected; everything else must be clean.
    subprocess.run(
        ["shellcheck", "-s", "bash", "-e", "SC1090,SC1091,SC2154", str(script)],
        check=True,
    )


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_executable(script: Path) -> None:
    assert script.stat().st_mode & 0o111


def test_app_name_matches_install_script() -> None:
    # build.func fetches install/${NSAPP}-install.sh, NSAPP = lowercase APP.
    m = re.search(r'^APP="([^"]+)"', CT.read_text(), re.M)
    assert m
    assert f"{m.group(1).lower().replace(' ', '')}-install.sh" == INSTALL.name


def test_var_defaults_keep_user_overrides() -> None:
    # A plain var_x=value would discard the user's own var_x=... override.
    lines = [ln for ln in CT.read_text().splitlines() if ln.startswith("var_")]
    assert lines
    for ln in lines:
        name = ln.split("=", 1)[0]
        assert re.fullmatch(rf'{name}="\${{{name}:-[^}}]*}}"', ln), ln


def test_ct_points_engine_at_this_repo() -> None:
    text = CT.read_text()
    assert re.search(
        r'COMMUNITY_SCRIPTS_URL="\$\{COMMUNITY_SCRIPTS_URL:-'
        r'https://raw\.githubusercontent\.com/RobXYZ/viofosync/main/proxmox\}"',
        text,
    )
    assert "community-scripts/core/main}/core/build.func" in text


def test_update_script_ends_with_exit() -> None:
    # start() calls update_script inside the container; anything after it
    # (build_container …) must never run there.
    body = re.search(r"function update_script\(\) \{\n(.*?)\n\}\n", CT.read_text(), re.S)
    assert body
    assert body.group(1).rstrip().splitlines()[-1].strip() == "exit"


def test_install_bootstrap_and_teardown_order() -> None:
    text = INSTALL.read_text()
    order = [
        'source /dev/stdin <<<"$FUNCTIONS_FILE_PATH"',
        "\ncolor\n", "\nverb_ip6\n", "\ncatch_errors\n",
        "\nsetting_up_container\n", "\nnetwork_check\n", "\nupdate_os\n",
        "\nmotd_ssh\n", "\ncustomize\n", "\ncleanup_lxc",
    ]
    positions = [text.index(token) for token in order]
    assert positions == sorted(positions)


def test_unit_runs_launcher_from_venv() -> None:
    text = INSTALL.read_text()
    assert "ExecStart=/opt/viofosync/.venv/bin/python -m web.launcher" in text
    assert "EnvironmentFile=/etc/default/viofosync" in text
    assert "User=viofosync" in text

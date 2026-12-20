"""proxmox/viofosync-storage.sh against stub pct/pvesm/mountpoint commands.

The script is sourced (so ``main`` doesn't run), ``require_root`` is
replaced, and ``main -y`` runs with the stubs first on PATH. The stub
``pct`` logs every call so the tests can check the ``pct set`` it issues.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "proxmox" / "viofosync-storage.sh"

PCT = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case $1 in
  list) printf 'VMID       Status     Lock         Name\\n101        running                 viofosync\\n' ;;
  config) [[ $2 == 101 ]] || exit 2; cat "$STUB_DIR/ct.conf" ;;
  status) echo "status: ${CT_STATUS:-running}" ;;
  exec)
    if [[ " $* " == *" find "* ]]; then printf '%s' "${FIND_OUT:-}";
    elif [[ " $* " == *" runuser "* ]]; then exit "${WRITE_RC:-0}"; fi ;;
esac
"""

PVESM = """#!/usr/bin/env bash
cat <<'EOF'
Name             Type     Status           Total            Used       Available        %
local             dir     active        98497780        12345678        81234567   12.53%
nas               nfs     active      1000000000       100000000       900000000   10.00%
offline           nfs   inactive               0               0               0    0.00%
smb              cifs     active      1000000000       100000000       900000000   10.00%
EOF
"""


@pytest.fixture
def stubs(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in {"pct": PCT, "pvesm": PVESM, "mountpoint": "#!/bin/sh\nexit 0\n"}.items():
        p = bindir / name
        p.write_text(body)
        p.chmod(0o755)
    mnt = tmp_path / "mnt" / "nas"
    mnt.mkdir(parents=True)
    (tmp_path / "storage.cfg").write_text(
        "dir: local\n\tpath /var/lib/vz\n\n"
        f"nfs: nas\n\texport /volume1/dashcam\n\tpath {mnt}\n\tserver 10.0.0.2\n"
    )
    (tmp_path / "ct.conf").write_text("arch: amd64\nhostname: viofosync\nrootfs: local-lvm:vm-101-disk-0,size=8G\n")
    return {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_DIR": str(tmp_path),
        "STUB_LOG": str(tmp_path / "pct.log"),
        "STORAGE_CFG": str(tmp_path / "storage.cfg"),
    }


def run(env: dict[str, str], code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f'source "{SCRIPT}"; require_root() {{ :; }}; {code}'],
        env=env, capture_output=True, text=True,
    )


def pct_calls(env: dict[str, str]) -> list[str]:
    log = Path(env["STUB_LOG"])
    return log.read_text().splitlines() if log.exists() else []


def test_only_active_nfs_storages_are_offered(stubs: dict[str, str]) -> None:
    assert run(stubs, "nfs_storages").stdout.split() == ["nas"]


def test_storage_path_from_cfg_with_default(stubs: dict[str, str]) -> None:
    out = run(stubs, "storage_path nas; storage_path other").stdout.split()
    assert out == [f"{stubs['STUB_DIR']}/mnt/nas", "/mnt/pve/other"]


def test_mounts_share_folder_and_reboots(stubs: dict[str, str]) -> None:
    r = run(stubs, "main -y -c 101 -s nas")
    assert r.returncode == 0, r.stderr
    host_dir = Path(stubs["STUB_DIR"]) / "mnt" / "nas" / "viofosync"
    assert host_dir.is_dir()
    calls = pct_calls(stubs)
    assert f"set 101 -mp0 {host_dir},mp=/var/lib/viofosync/recordings" in calls
    assert "reboot 101" in calls
    assert "can write" in r.stdout


def test_reuses_existing_recordings_mount_key(stubs: dict[str, str]) -> None:
    conf = Path(stubs["STUB_DIR"]) / "ct.conf"
    conf.write_text(
        conf.read_text()
        + "mp0: /srv/other,mp=/srv/other\n"
        + "mp1: /mnt/pve/old/viofosync,mp=/var/lib/viofosync/recordings\n"
    )
    r = run(stubs, "main -y -c 101 -s nas -d cam/front")
    assert r.returncode == 0, r.stderr
    assert any(c.startswith("set 101 -mp1 ") and "/cam/front," in c for c in pct_calls(stubs))
    assert "replaces the existing mount (mp1)" in r.stdout


def test_picks_first_free_key(stubs: dict[str, str]) -> None:
    conf = Path(stubs["STUB_DIR"]) / "ct.conf"
    conf.write_text(conf.read_text() + "mp0: /srv/a,mp=/srv/a\nmp2: /srv/b,mp=/srv/b\n")
    assert run(stubs, "free_mp_key 101").stdout.strip() == "mp1"


def test_warns_about_recordings_already_in_container(stubs: dict[str, str]) -> None:
    r = run({**stubs, "FIND_OUT": "/var/lib/viofosync/recordings/2026"}, "main -y -c 101 -s nas")
    assert r.returncode == 0, r.stderr
    assert "hidden" in r.stdout


def test_stopped_container_is_not_rebooted(stubs: dict[str, str]) -> None:
    r = run({**stubs, "CT_STATUS": "stopped"}, "main -y -c 101 -s nas")
    assert r.returncode == 0, r.stderr
    calls = pct_calls(stubs)
    assert any(c.startswith("set 101 -mp0 ") for c in calls)
    assert not any(c.startswith(("reboot", "exec")) for c in calls)


def test_failed_write_explains_squash(stubs: dict[str, str]) -> None:
    r = run({**stubs, "WRITE_RC": "1"}, "main -y -c 101 -s nas")
    assert r.returncode == 1
    assert "Map all users to admin" in r.stderr


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ("-y -s nas", "-y needs -c CTID"),
        ("-y -c 101", "-y needs -s STORAGE"),
        ("-y -c 999 -s nas", "no container 999"),
        ("-y -c 101 -s smb", "isn't an active NFS storage"),
        ("-y -c 101 -s offline", "isn't an active NFS storage"),
        ("-y -c 101 -s nas -d ../etc", "folder must be"),
        ("-y -c 101 -s nas -d /abs", "folder must be"),
    ],
)
def test_rejects_bad_input_without_changing_anything(
    stubs: dict[str, str], args: str, message: str
) -> None:
    r = run(stubs, f"main {args}")
    assert r.returncode == 1
    assert message in r.stderr
    assert not any(c.startswith("set ") for c in pct_calls(stubs))

#!/usr/bin/env bash

# Copyright (c) 2024-2026 Rob Smith
# Author: RobXYZ
# License: MIT | https://github.com/RobXYZ/viofosync/raw/main/LICENSE
# Source: https://github.com/RobXYZ/viofosync

source /dev/stdin <<<"$FUNCTIONS_FILE_PATH"
color
verb_ip6
catch_errors
setting_up_container
network_check
update_os

msg_info "Installing Dependencies"
$STD apt install -y python3 python3-venv ca-certificates curl gnupg tzdata
msg_ok "Installed Dependencies"

# jellyfin-ffmpeg7 rather than Debian's ffmpeg: it bundles the legacy Intel
# Media SDK runtime that Gen-9.5 iGPUs need for QuickSync, plus the iHD VAAPI
# driver. The app probes every encoder at startup and falls back to software,
# so a CT without a passed-through GPU still exports.
msg_info "Installing jellyfin-ffmpeg7"
install -d /etc/apt/keyrings
curl -fsSL https://repo.jellyfin.org/jellyfin_team.gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/jellyfin.gpg
codename="$(. /etc/os-release && echo "$VERSION_CODENAME")"
cat <<EOF >/etc/apt/sources.list.d/jellyfin.sources
Types: deb
URIs: https://repo.jellyfin.org/debian
Suites: ${codename}
Components: main
Signed-By: /etc/apt/keyrings/jellyfin.gpg
EOF
$STD apt update
$STD apt install -y jellyfin-ffmpeg7
if [[ "$(dpkg --print-architecture)" == "amd64" ]]; then
  $STD apt install -y vainfo
fi
ln -sf /usr/lib/jellyfin-ffmpeg/ffmpeg /usr/local/bin/ffmpeg
ln -sf /usr/lib/jellyfin-ffmpeg/ffprobe /usr/local/bin/ffprobe
msg_ok "Installed jellyfin-ffmpeg7"

msg_info "Creating viofosync user"
useradd --system --user-group --home-dir /var/lib/viofosync --shell /usr/sbin/nologin viofosync
# GPU device nodes passed into the CT are owned by render/video.
for grp in render video; do
  if getent group "$grp" >/dev/null; then
    usermod -aG "$grp" viofosync
  fi
done
install -d -o viofosync -g viofosync -m 0775 \
  /var/lib/viofosync /var/lib/viofosync/config /var/lib/viofosync/recordings
msg_ok "Created viofosync user"

fetch_and_deploy_gh_release "viofosync" "RobXYZ/viofosync" "tarball" "latest" "/opt/viofosync"

msg_info "Setting up Python environment"
$STD python3 -m venv /opt/viofosync/.venv
$STD /opt/viofosync/.venv/bin/pip install --no-cache-dir -r /opt/viofosync/requirements.txt
msg_ok "Set up Python environment"

msg_info "Creating Service"
version="$(cat ~/.viofosync 2>/dev/null || echo dev)"
cat <<EOF >/etc/default/viofosync
# Environment for viofosync.service. Updates rewrite VIOFOSYNC_VERSION only.
CONFIG_DIR=/var/lib/viofosync/config
RECORDINGS=/var/lib/viofosync/recordings
VIOFOSYNC_VERSION=${version#v}
EOF
cat <<EOF >/etc/systemd/system/viofosync.service
[Unit]
Description=viofosync dashcam sync
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=viofosync
Group=viofosync
EnvironmentFile=/etc/default/viofosync
WorkingDirectory=/opt/viofosync
# web.launcher reads WEB_HOST/WEB_PORT from config.json (default
# 0.0.0.0:8080) and execs uvicorn from this venv.
ExecStart=/opt/viofosync/.venv/bin/python -m web.launcher
Restart=on-failure
RestartSec=5
UMask=0002

[Install]
WantedBy=multi-user.target
EOF
systemctl enable -q --now viofosync
msg_ok "Created Service"

motd_ssh
customize
cleanup_lxc

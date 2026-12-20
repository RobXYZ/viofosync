#!/usr/bin/env bash
# The community-scripts engine fetches install/viofosync-install.sh from
# COMMUNITY_SCRIPTS_URL; point it at this repo's proxmox/ folder.
export COMMUNITY_SCRIPTS_URL="${COMMUNITY_SCRIPTS_URL:-https://raw.githubusercontent.com/RobXYZ/viofosync/main/proxmox}"
_cs_boot="${COMMUNITY_SCRIPTS_CORE_DIR:-$(dirname "${BASH_SOURCE[0]}")/../../core}/core/build.func"
source "$_cs_boot" 2>/dev/null || source <(curl -fsSL "${COMMUNITY_SCRIPTS_CORE_URL:-https://raw.githubusercontent.com/community-scripts/core/main}/core/build.func")
# Copyright (c) 2024-2026 Rob Smith
# Author: RobXYZ
# License: MIT | https://github.com/RobXYZ/viofosync/raw/main/LICENSE
# Source: https://github.com/RobXYZ/viofosync

APP="viofosync"
var_tags="${var_tags:-dashcam;media}"
var_cpu="${var_cpu:-2}"
var_ram="${var_ram:-2048}"
var_disk="${var_disk:-8}"
var_os="${var_os:-debian}"
var_version="${var_version:-13}"
var_arm64="${var_arm64:-yes}"
var_unprivileged="${var_unprivileged:-1}"
var_gpu="${var_gpu:-yes}"

header_info "$APP"
variables
color
catch_errors

function update_script() {
  header_info
  check_container_storage
  check_container_resources
  if [[ ! -d /opt/viofosync ]]; then
    msg_error "No ${APP} Installation Found!"
    exit
  fi
  if check_for_gh_release "viofosync" "RobXYZ/viofosync"; then
    msg_info "Stopping Service"
    systemctl stop viofosync
    msg_ok "Stopped Service"

    # Config and recordings live in /var/lib/viofosync, outside the
    # source tree, so a clean redeploy never touches them.
    CLEAN_INSTALL=1 fetch_and_deploy_gh_release "viofosync" "RobXYZ/viofosync" "tarball" "latest" "/opt/viofosync"

    msg_info "Rebuilding Python environment"
    rm -rf /opt/viofosync/.venv
    $STD python3 -m venv /opt/viofosync/.venv
    $STD /opt/viofosync/.venv/bin/pip install --no-cache-dir -r /opt/viofosync/requirements.txt
    msg_ok "Rebuilt Python environment"

    version="$(cat ~/.viofosync 2>/dev/null || echo dev)"
    sed -i "s/^VIOFOSYNC_VERSION=.*/VIOFOSYNC_VERSION=${version#v}/" /etc/default/viofosync

    msg_info "Starting Service"
    systemctl start viofosync
    msg_ok "Started Service"
    msg_ok "Updated successfully!"
  fi
  exit
}

start
build_container
description

msg_ok "Completed successfully!\n"
echo -e "${CREATING}${GN}${APP} setup has been successfully initialized!${CL}"
echo -e "${INFO}${YW} Access it using the following URL:${CL}"
echo -e "${TAB}${GATEWAY}${BGN}http://${IP}:8080${CL}"

#!/usr/bin/env bash
# PIVOT Tactical — Linux installer (spec §3.7, §9.1).
#
# Installs the bundle as /opt/pivot-tactical/versions/app-<ver>, runs it as a
# dedicated `pivot` system user via systemd, and stores data under
# /var/lib/pivot-tactical. This is the Linux counterpart to the Windows
# installer + tray: the server runs headless in the background and self-updates
# on restart (the service applies any staged update before starting; see
# --apply-staged). Re-running it upgrades in place.
#
# Usage (from inside the extracted tarball):
#   sudo ./install.sh
set -euo pipefail

APP_NAME="pivot-tactical"
INSTALL_DIR="/opt/${APP_NAME}"
DATA_DIR="/var/lib/${APP_NAME}"
SERVICE_NAME="${APP_NAME}.service"
RUN_USER="pivot"

# Resolve the directory this script lives in (the extracted bundle root).
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ $EUID -ne 0 ]]; then
  echo "This installer needs root (it creates a system user and a service)." >&2
  echo "Re-run with: sudo ./install.sh" >&2
  exit 1
fi

if [[ ! -x "${SRC_DIR}/PIVOT-Tactical" ]]; then
  echo "PIVOT-Tactical binary not found next to install.sh — run this from the" >&2
  echo "extracted tarball directory." >&2
  exit 1
fi

echo "==> Creating service user '${RUN_USER}' (if missing)"
if ! id -u "${RUN_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${DATA_DIR}" --shell /usr/sbin/nologin "${RUN_USER}"
fi

# Builds before v1.1.4 ignored PIVOT_DATA_DIR and kept their data in
# ${INSTALL_DIR}/data. Move it to ${DATA_DIR} once, before the old install is
# cleared below. Never overwrite data already in ${DATA_DIR}.
LEGACY_DATA="${INSTALL_DIR}/data"
if [[ -f "${LEGACY_DATA}/pivot.db" && ! -e "${DATA_DIR}/pivot.db" ]]; then
  echo "==> Moving existing data from ${LEGACY_DATA} to ${DATA_DIR}"
  systemctl stop "${SERVICE_NAME}" 2>/dev/null || true
  mkdir -p "${DATA_DIR}"
  cp -a "${LEGACY_DATA}/." "${DATA_DIR}/"
  rm -rf "${LEGACY_DATA}"
elif [[ -d "${LEGACY_DATA}" ]]; then
  echo "WARNING: ${LEGACY_DATA} exists but ${DATA_DIR} already has data;" >&2
  echo "         leaving both alone. Merge them by hand if needed." >&2
fi

# Side-by-side layout, the same as the Windows installer (see
# server/pivot/updates/layout.py): each version lives in versions/app-<ver>/ and
# the service runs versions/current/PIVOT-Tactical. The in-app updater adds new
# app-<ver> folders and re-points `current`, so updates take effect on restart.
VERSION="$("${SRC_DIR}/PIVOT-Tactical" --version | awk '/^PIVOT [0-9]/ {print $2; exit}')"
if [[ ! "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$ ]]; then
  echo "Could not read the version from ${SRC_DIR}/PIVOT-Tactical (got '${VERSION}')." >&2
  exit 1
fi
VERSIONS_DIR="${INSTALL_DIR}/versions"
APP_DIR="${VERSIONS_DIR}/app-${VERSION}"

echo "==> Installing PIVOT ${VERSION} to ${APP_DIR}"
systemctl stop "${SERVICE_NAME}" 2>/dev/null || true
mkdir -p "${VERSIONS_DIR}"

# Older installs put the bundle straight into ${INSTALL_DIR}. Clear those files
# out; keep versions/ (retained versions for rollback).
if [[ -f "${INSTALL_DIR}/PIVOT-Tactical" ]]; then
  echo "==> Removing the old flat install from ${INSTALL_DIR}"
  find "${INSTALL_DIR}" -mindepth 1 -maxdepth 1 ! -name versions -exec rm -rf {} +
fi
# Builds that honoured PIVOT_VERSIONS_DIR kept versions under ${DATA_DIR}. They
# are app bundles, not user data, and nothing uses them any more.
if [[ -d "${DATA_DIR}/versions" ]]; then
  rm -rf "${DATA_DIR}/versions"
fi

mkdir -p "${APP_DIR}"
if command -v rsync >/dev/null 2>&1; then
  rsync -a --delete --exclude 'install.sh' --exclude 'uninstall.sh' \
    --exclude "${SERVICE_NAME}" "${SRC_DIR}/" "${APP_DIR}/"
else
  cp -a "${SRC_DIR}/." "${APP_DIR}/"
  rm -f "${APP_DIR}/install.sh" "${APP_DIR}/uninstall.sh" "${APP_DIR}/${SERVICE_NAME}"
fi
# The version installed here wins over anything the updater had staged.
rm -f "${VERSIONS_DIR}/pending_update.json"
ln -sfn "${APP_DIR}" "${VERSIONS_DIR}/current"

echo "==> Preparing data directory ${DATA_DIR}"
mkdir -p "${DATA_DIR}"
chown -R "${RUN_USER}:${RUN_USER}" "${DATA_DIR}"
# The service user owns the install dir so in-app updates need no root.
chown -R "${RUN_USER}:${RUN_USER}" "${INSTALL_DIR}"

echo "==> Installing systemd unit ${SERVICE_NAME}"
install -m 0644 "${SRC_DIR}/${SERVICE_NAME}" "/etc/systemd/system/${SERVICE_NAME}"
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

# Best-effort LAN IP for the operator.
IP="$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}')"
PORT="${PIVOT_PORT:-8080}"
echo
echo "PIVOT is installed and running."
echo "  Open  http://${IP:-<server-ip>}:${PORT}  in a browser on the LAN."
echo "  Logs: journalctl -u ${SERVICE_NAME} -f"
echo "  Stop: sudo systemctl stop ${SERVICE_NAME}"

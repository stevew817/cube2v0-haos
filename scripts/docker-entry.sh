#!/bin/bash
# Wrapper around HAOS scripts/entry.sh that preserves cube2v0-haos env vars.
# HAOS entry.sh runs the build command via sudo, which drops the environment
# by default — without this, build.sh re-enters "host" mode and nests Docker.
set -e

USER="root"
HOST_CA_MOUNT="${HOST_CA_MOUNT:-/host-certs/ca-bundle.crt}"

loop_devices_usable() {
  local capeff

  : 2> /dev/null < /dev/loop-control || return 1

  capeff="$(awk '/^CapEff:/ {print $2}' /proc/self/status)"
  (( 0x${capeff} >> 21 & 1 ))
}

# Install the host CA bundle (exported by build.sh) into the Debian trust store
# so wget/curl/git inside the builder trust the host's corporate MITM CA.
install_host_ca_bundle() {
  if [ ! -s "${HOST_CA_MOUNT}" ]; then
    return 0
  fi

  echo "Installing host CA bundle from ${HOST_CA_MOUNT} into container trust store"
  mkdir -p /usr/local/share/ca-certificates
  # update-ca-certificates accepts a multi-PEM .crt in this directory
  cp "${HOST_CA_MOUNT}" /usr/local/share/ca-certificates/cube2v0-host-ca-bundle.crt
  update-ca-certificates >/dev/null

  # Point common TLS clients at the refreshed system bundle
  export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
  export SSL_CERT_DIR=/etc/ssl/certs
  export CURL_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
  export REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
  export GIT_SSL_CAINFO=/etc/ssl/certs/ca-certificates.crt
  export NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt
}

if ! loop_devices_usable; then
  echo "WARNING: Loop devices are not usable, building the data partition will fail."
  echo "Make sure the container runs with --privileged in rootful Docker and the loop module is loaded."
fi

install_host_ca_bundle

dockerd -s vfs &> /dev/null &

if [ "${BUILDER_GID:-0}" -ne 0 ] && ! getent group "${BUILDER_GID:-0}"; then
  groupadd -g "${BUILDER_GID}" builder
fi

if [ "${BUILDER_UID:-0}" -ne 0 ]; then
  useradd -m -u "${BUILDER_UID}" -g "${BUILDER_GID}" -G docker,sudo builder
  echo "builder ALL=(ALL:ALL) NOPASSWD: ALL" >> /etc/sudoers
  chown "${BUILDER_UID}:${BUILDER_GID}" /cache
  chown "${BUILDER_UID}:${BUILDER_GID}" /build/output || true
  if [ -d /br-output ]; then
    chown "${BUILDER_UID}:${BUILDER_GID}" /br-output
  fi
  USER="builder"
fi

# Ensure in-container mode, cache path, and TLS trust survive sudo
export CUBE2V0_IN_CONTAINER="${CUBE2V0_IN_CONTAINER:-1}"
export CACHE_DIR="${CACHE_DIR:-/cache}"
export BR_OUTPUT_MOUNT="${BR_OUTPUT_MOUNT:-/br-output}"

PRESERVE_ENV="CUBE2V0_IN_CONTAINER,CACHE_DIR,BR_OUTPUT_MOUNT,BUILDER_UID,BUILDER_GID"
PRESERVE_ENV="${PRESERVE_ENV},SSL_CERT_FILE,SSL_CERT_DIR,CURL_CA_BUNDLE,REQUESTS_CA_BUNDLE,GIT_SSL_CAINFO,NODE_EXTRA_CA_CERTS"

if CMD="$(command -v "$1")"; then
  shift
  sudo -H -u "${USER}" --preserve-env="${PRESERVE_ENV}" \
    "$CMD" "$@"
else
  echo "Command not found: $1"
  exit 1
fi

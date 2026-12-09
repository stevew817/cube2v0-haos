#!/usr/bin/env bash
# Build Home Assistant OS for Cube-2v0-EU without permanently
# modifying the operating-system submodule.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${ROOT_DIR}"

IMAGE_NAME="${CUBE2V0_IMAGE:-cube2v0-haos:local}"
# Prefer the /cache volume inside the builder; on the host use ~/hassos-cache.
if [[ -z "${CACHE_DIR:-}" ]]; then
  if [[ -d /cache ]]; then
    CACHE_DIR=/cache
  else
    CACHE_DIR="${HOME}/hassos-cache"
  fi
fi
OS_DIR="${ROOT_DIR}/operating-system"
OVERLAY_DIR="${ROOT_DIR}/haos-overlay/buildroot-external"
PATCH_DIR="${ROOT_DIR}/patches/operating-system"
OUTPUT_DIR="${ROOT_DIR}/output"
BOARD_TARGET="cube2v0_eu"
# Radio firmware in the image, as CHIP/PROJECT/NAME=FILE: the project under
# tools/radio/firmware, and the file in /usr/lib/cube2v0-eu/radio. Each CHIP.gbl
# there is written to its chip on the first boot after a full flash, so firmware
# that is only for cube-radio (see the catalog there) goes in switch/.
RADIO_FIRMWARE=(
  efr32bg22/hci-rcp/cube-hci-rcp=efr32bg22.gbl
  efr32mg12/ezsp-ncp/cube-ezsp-ncp=efr32mg12.gbl
  efr32mg12/ezsp-ncp/cube-ezsp-ncp-keep-nvm3=switch/efr32mg12-zigbee-update.gbl
  efr32mg12/ot-rcp/cube-ot-rcp=switch/efr32mg12-thread.gbl
  efr32mg12/nvm-reader/cube-nvm-reader=nvm-reader/efr32mg12.gbl
)

# True when running inside our builder image. Prefer the env var; also detect
# /.dockerenv because some entrypoints drop the environment via sudo.
in_builder_container() {
  [[ "${CUBE2V0_IN_CONTAINER:-0}" == "1" ]] && return 0
  [[ -f /.dockerenv ]] && return 0
  return 1
}

FORCE=0
NO_RESTORE=0
CLEAN_BUILD=0
CLEAN_DOCKER=0
SKIP_BUILD=0
NATIVE=0
# 1 when --version-suffix was passed, including an empty value (ship MAJOR.MINOR).
VERSION_SUFFIX_SET=0
VERSION_SUFFIX_OVERRIDE=""
HOST_SSH_KEY=""
MAKE_ARGS=()

usage() {
  cat <<'EOF'
Usage: ./build.sh [options] [-- make-args...]

Options:
  --force         Allow a dirty operating-system submodule
  --no-restore    Leave overlay/patches applied after the build (debug)
  --clean-build   Wipe /br-output (named volume) before building
  --clean-docker  Remove the builder container and Buildroot output volume,
                  then exit. Does not delete the image or ~/hassos-cache
  --skip-build    Only apply overlay/patches (implies --no-restore)
  --native        On the host, call operating-system/scripts/enter.sh instead
                  of this project's Docker image
  --version-suffix VALUE
                  Rewrite VERSION_SUFFIX in the submodule meta for this build
                  only. An empty value ships MAJOR.MINOR (for example 19.0)
                  instead of the meta default (19.0.dev0). Restored afterward
  --host-ssh-key PATH
                  Embed this OpenSSH public key for root and start Dropbear
                  on port 22222. The image contains a host SSH key only when
                  this flag is passed. PATH is a public key file (.pub)
  -h, --help      Show this help

Environment:
  CACHE_DIR       Buildroot download/ccache directory (default: ~/hassos-cache)
  CUBE2V0_IMAGE   Docker image tag (default: cube2v0-haos:local)
  BUILDER_UID/GID Passed into the container (default: current user)
  HOST_CA_BUNDLE  Optional path to a PEM CA bundle (default: export host trust store)

Signing:
  keys/rauc.cert.pem is the product RAUC certificate. When it is present,
  ./key.pem must be the matching private key. The build will not generate a
  different key. key.pem stays gitignored.
EOF
}

is_wsl() {
  [[ -n "${WSL_DISTRO_NAME:-}${WSL_INTEROP:-}" ]] && return 0
  grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null
}

is_windows_shell() {
  case "$(uname -s 2>/dev/null)" in
    MINGW*|MSYS*|CYGWIN*) return 0 ;;
  esac
  [[ "${OS:-}" == "Windows_NT" ]]
}

# Resolve powershell.exe from Git Bash, MSYS, or WSL.
find_windows_powershell() {
  if command -v powershell.exe >/dev/null 2>&1; then
    command -v powershell.exe
    return 0
  fi
  local candidate
  for candidate in \
      /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe \
      /c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe \
      "/cygdrive/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"; do
    if [[ -x "${candidate}" ]]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  done
  return 1
}

# Append PEM certs from the Windows certificate stores (MITM roots live here).
append_windows_cert_store_pem() {
  local out="${1:?}"
  local ps
  if ! ps="$(find_windows_powershell)"; then
    return 1
  fi

  # Export LocalMachine + CurrentUser Root/CA stores as PEM on stdout.
  # shellcheck disable=SC2016
  if ! "${ps}" -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command '
    $ErrorActionPreference = "SilentlyContinue"
    $stores = @(
      "Cert:\LocalMachine\Root",
      "Cert:\LocalMachine\CA",
      "Cert:\CurrentUser\Root",
      "Cert:\CurrentUser\CA"
    )
    foreach ($store in $stores) {
      Get-ChildItem $store | ForEach-Object {
        if ($null -eq $_.RawData) { return }
        $b64 = [Convert]::ToBase64String(
          $_.RawData,
          [System.Base64FormattingOptions]::InsertLineBreaks
        )
        Write-Output "-----BEGIN CERTIFICATE-----"
        Write-Output $b64
        Write-Output "-----END CERTIFICATE-----"
      }
    }
  ' >>"${out}" 2>/dev/null; then
    return 1
  fi
  return 0
}

# Append common Windows PEM bundles (Git for Windows, curl, etc.).
append_windows_pem_files() {
  local out="${1:?}"
  local path
  local candidates=()

  local programfiles programfiles_x86 userprofile
  programfiles="${PROGRAMFILES:-}"
  # Bash cannot expand ${PROGRAMFILES(X86)} directly
  programfiles_x86="$(printenv 'PROGRAMFILES(X86)' 2>/dev/null || true)"
  userprofile="${USERPROFILE:-}"

  # Git Bash / MSYS style
  if [[ -n "${programfiles}" ]]; then
    candidates+=(
      "${programfiles}/Git/mingw64/ssl/certs/ca-bundle.crt"
      "${programfiles}/Git/usr/ssl/certs/ca-bundle.crt"
    )
  fi
  if [[ -n "${programfiles_x86}" ]]; then
    candidates+=("${programfiles_x86}/Git/mingw64/ssl/certs/ca-bundle.crt")
  fi
  # Literal Unix paths used by Git Bash / WSL
  candidates+=(
    "/c/Program Files/Git/mingw64/ssl/certs/ca-bundle.crt"
    "/c/Program Files/Git/usr/ssl/certs/ca-bundle.crt"
    "/mnt/c/Program Files/Git/mingw64/ssl/certs/ca-bundle.crt"
    "/mnt/c/Program Files/Git/usr/ssl/certs/ca-bundle.crt"
    "/cygdrive/c/Program Files/Git/mingw64/ssl/certs/ca-bundle.crt"
  )
  if [[ -n "${userprofile}" ]]; then
    candidates+=(
      "${userprofile}/AppData/Local/Programs/Git/mingw64/ssl/certs/ca-bundle.crt"
    )
  fi
  if [[ -n "${HOME:-}" ]]; then
    candidates+=(
      "${HOME}/AppData/Local/Programs/Git/mingw64/ssl/certs/ca-bundle.crt"
    )
  fi
  if [[ -n "${USER:-}" ]]; then
    candidates+=(
      "/mnt/c/Users/${USER}/AppData/Local/Programs/Git/mingw64/ssl/certs/ca-bundle.crt"
    )
  fi

  for path in "${candidates[@]}"; do
    if [[ -s "${path}" ]]; then
      cat "${path}" >>"${out}"
    fi
  done
}

# Export the host certificate trust store to a PEM bundle for the builder.
# scripts/docker-entry.sh installs that bundle with update-ca-certificates so
# Buildroot's wget/curl/git trust the same corporate MITM CA as the host.
#
# Sources, unless HOST_CA_BUNDLE (or SSL_CERT_FILE) points at a PEM file:
#   macOS                  Keychain + /etc/ssl/cert.pem
#   Linux                  ca-certificates (+ /usr/local/share/ca-certificates)
#   Windows (Git Bash/MSYS) Windows cert stores via powershell.exe + Git ca-bundle.crt
#   WSL                    Linux trust store and Windows cert stores via powershell.exe
#
# Default destination is ~/hassos-cache/cube2v0-host-ca-bundle.crt. Compose mounts
# that file (or HOST_CA_BUNDLE) read-only; run ./build.sh once so the file exists
# before `docker compose run --rm builder`.
#
#   HOST_CA_BUNDLE=/path/to/corp-root.pem ./build.sh
prepare_host_ca_bundle() {
  local dest="${1:?}"
  local tmp
  local uname_s
  tmp="$(mktemp)"
  uname_s="$(uname -s 2>/dev/null || true)"

  cleanup_tmp() { rm -f "${tmp}"; }

  if [[ -n "${HOST_CA_BUNDLE:-}" ]]; then
    [[ -s "${HOST_CA_BUNDLE}" ]] || { cleanup_tmp; die "HOST_CA_BUNDLE is set but missing/empty: ${HOST_CA_BUNDLE}"; }
    mkdir -p "$(dirname "${dest}")"
    cp "${HOST_CA_BUNDLE}" "${dest}"
    cleanup_tmp
    log "Using HOST_CA_BUNDLE=${HOST_CA_BUNDLE}"
    return 0
  fi

  if [[ -n "${SSL_CERT_FILE:-}" && -s "${SSL_CERT_FILE}" ]]; then
    mkdir -p "$(dirname "${dest}")"
    cp "${SSL_CERT_FILE}" "${dest}"
    cleanup_tmp
    log "Using SSL_CERT_FILE=${SSL_CERT_FILE}"
    return 0
  fi

  case "${uname_s}" in
    Darwin)
      # System roots + admin-added certs (corporate MITM usually lands in System.keychain)
      security find-certificate -a -p \
        /System/Library/Keychains/SystemRootCertificates.keychain >>"${tmp}" 2>/dev/null || true
      security find-certificate -a -p \
        /Library/Keychains/System.keychain >>"${tmp}" 2>/dev/null || true
      if [[ -f "${HOME}/Library/Keychains/login.keychain-db" ]]; then
        security find-certificate -a -p \
          "${HOME}/Library/Keychains/login.keychain-db" >>"${tmp}" 2>/dev/null || true
      elif [[ -f "${HOME}/Library/Keychains/login.keychain" ]]; then
        security find-certificate -a -p \
          "${HOME}/Library/Keychains/login.keychain" >>"${tmp}" 2>/dev/null || true
      fi
      if [[ -s /etc/ssl/cert.pem ]]; then
        cat /etc/ssl/cert.pem >>"${tmp}"
      fi
      ;;
    Linux)
      if [[ -s /etc/ssl/certs/ca-certificates.crt ]]; then
        cat /etc/ssl/certs/ca-certificates.crt >>"${tmp}"
      elif [[ -s /etc/pki/tls/certs/ca-bundle.crt ]]; then
        cat /etc/pki/tls/certs/ca-bundle.crt >>"${tmp}"
      elif [[ -s /etc/ssl/cert.pem ]]; then
        cat /etc/ssl/cert.pem >>"${tmp}"
      fi
      if [[ -d /usr/local/share/ca-certificates ]]; then
        find /usr/local/share/ca-certificates -type f \( -name '*.crt' -o -name '*.pem' \) \
          -exec cat {} + >>"${tmp}" 2>/dev/null || true
      fi
      # WSL: also pull Windows cert stores (corporate MITM is often only there)
      if is_wsl; then
        append_windows_cert_store_pem "${tmp}" || true
        append_windows_pem_files "${tmp}" || true
      fi
      ;;
    MINGW*|MSYS*|CYGWIN*)
      append_windows_cert_store_pem "${tmp}" || true
      append_windows_pem_files "${tmp}" || true
      ;;
    *)
      if is_windows_shell; then
        append_windows_cert_store_pem "${tmp}" || true
        append_windows_pem_files "${tmp}" || true
      fi
      ;;
  esac

  if [[ ! -s "${tmp}" ]]; then
    log "WARNING: could not export a host CA bundle; container will use image defaults"
    cleanup_tmp
    rm -f "${dest}"
    return 0
  fi

  mkdir -p "$(dirname "${dest}")"
  mv "${tmp}" "${dest}"
  log "Exported host CA bundle ($(grep -c 'BEGIN CERTIFICATE' "${dest}" || true) certs) → ${dest}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force) FORCE=1; shift ;;
    --no-restore) NO_RESTORE=1; shift ;;
    --clean-build) CLEAN_BUILD=1; shift ;;
    --clean-docker) CLEAN_DOCKER=1; shift ;;
    --skip-build) SKIP_BUILD=1; NO_RESTORE=1; shift ;;
    --native) NATIVE=1; shift ;;
    --version-suffix)
      if [[ $# -lt 2 ]]; then
        printf 'ERROR: --version-suffix requires a value (use "" to ship MAJOR.MINOR)\n' >&2
        exit 1
      fi
      VERSION_SUFFIX_OVERRIDE="$2"
      VERSION_SUFFIX_SET=1
      shift 2
      ;;
    --version-suffix=*)
      VERSION_SUFFIX_OVERRIDE="${1#--version-suffix=}"
      VERSION_SUFFIX_SET=1
      shift
      ;;
    --host-ssh-key)
      if [[ $# -lt 2 || -z "${2}" ]]; then
        printf 'ERROR: --host-ssh-key requires a path to an OpenSSH public key\n' >&2
        exit 1
      fi
      HOST_SSH_KEY="$2"
      shift 2
      ;;
    --host-ssh-key=*)
      HOST_SSH_KEY="${1#--host-ssh-key=}"
      if [[ -z "${HOST_SSH_KEY}" ]]; then
        printf 'ERROR: --host-ssh-key requires a path to an OpenSSH public key\n' >&2
        exit 1
      fi
      shift
      ;;
    -h|--help) usage; exit 0 ;;
    --) shift; MAKE_ARGS+=("$@"); break ;;
    *) MAKE_ARGS+=("$1"); shift ;;
  esac
done

log() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# Product images must keep trusting keys/rauc.cert.pem. rauc.sh generates
# /build/key.pem when it is missing, which would ship a different key.
prepare_product_rauc_key() {
  local product="${ROOT_DIR}/keys/rauc.cert.pem"
  local cert="${ROOT_DIR}/cert.pem"
  local key="${ROOT_DIR}/key.pem"
  [[ -f "${product}" ]] || return 0
  [[ -f "${key}" ]] || die "keys/rauc.cert.pem is present but key.pem is missing. Install the matching private key as ./key.pem (CI secret RAUC_SIGNING_KEY). Refusing to generate a different key."
  command -v openssl >/dev/null 2>&1 || die "openssl is required to check the RAUC signing key"
  cp -f "${product}" "${cert}"
  local cert_pub key_pub
  cert_pub="$(openssl x509 -in "${cert}" -pubkey -noout)" \
    || die "Could not read ${cert}"
  key_pub="$(openssl pkey -in "${key}" -pubout)" \
    || die "Could not read key.pem"
  [[ "${cert_pub}" == "${key_pub}" ]] \
    || die "key.pem does not match keys/rauc.cert.pem"
  log "Using product RAUC certificate keys/rauc.cert.pem"
}

apply_version_suffix() {
  [[ "${VERSION_SUFFIX_SET}" -eq 1 ]] || return 0
  local meta="${OS_DIR}/buildroot-external/meta"
  [[ -f "${meta}" ]] || die "Missing ${meta}"
  local shown="${VERSION_SUFFIX_OVERRIDE}"
  [[ -n "${shown}" ]] || shown="<empty>"
  log "Setting VERSION_SUFFIX=${shown} in operating-system meta for this build"
  local tmp
  tmp="$(mktemp)"
  if ! awk -v suffix="${VERSION_SUFFIX_OVERRIDE}" '
    BEGIN { found = 0 }
    /^VERSION_SUFFIX=/ {
      print "VERSION_SUFFIX=\"" suffix "\""
      found = 1
      next
    }
    { print }
    END { if (!found) exit 2 }
  ' "${meta}" > "${tmp}"; then
    rm -f "${tmp}"
    die "VERSION_SUFFIX line not found in ${meta}"
  fi
  mv "${tmp}" "${meta}"
}

# Supervisor must be able to order the resulting version, or the OTA crashes.
# Keep in step with scripts/merge-update-channel.sh.
validate_version_suffix() {
  [[ "${VERSION_SUFFIX_SET}" -eq 1 ]] || return 0
  [[ -n "${VERSION_SUFFIX_OVERRIDE}" ]] || return 0
  local num='(0|[1-9][0-9]*)'
  [[ "${VERSION_SUFFIX_OVERRIDE}" =~ ^${num}(-(alpha|beta|rc)\.${num})?$ ]] \
    || die "VERSION_SUFFIX must be empty, N, or N-alpha.N / N-beta.N / N-rc.N, for example 1 or 0-alpha.4 (got ${VERSION_SUFFIX_OVERRIDE})"
}

require_os_submodule() {
  [[ -d "${OS_DIR}/.git" || -f "${OS_DIR}/.git" ]] || die "operating-system submodule missing; run: git submodule update --init --recursive"
  [[ -f "${OS_DIR}/Makefile" ]] || die "operating-system checkout incomplete"
  if [[ ! -f "${OS_DIR}/buildroot/Makefile" ]]; then
    log "Initializing operating-system/buildroot submodule"
    git -C "${OS_DIR}" submodule update --init --recursive
  fi
}

os_is_dirty() {
  # Untracked Cube board files count as dirty for our purposes.
  # Git errors (exit 128) must not be treated as "dirty" — that previously
  # fired inside Docker when a nested volume broke the submodule gitdir.
  local st
  git -C "${OS_DIR}" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 1
  git -C "${OS_DIR}" diff --quiet 2>/dev/null
  st=$?
  [[ "${st}" -eq 1 ]] && return 0
  [[ "${st}" -ne 0 ]] && return 1
  git -C "${OS_DIR}" diff --cached --quiet 2>/dev/null
  st=$?
  [[ "${st}" -eq 1 ]] && return 0
  [[ "${st}" -ne 0 ]] && return 1
  [[ -n "$(git -C "${OS_DIR}" ls-files --others --exclude-standard 2>/dev/null)" ]]
}

restore_os() {
  if [[ "${NO_RESTORE}" -eq 1 ]]; then
    log "Skipping submodule restore (--no-restore)"
    return 0
  fi
  log "Restoring operating-system submodule to a clean state"
  git -C "${OS_DIR}" reset --hard HEAD
  git -C "${OS_DIR}" clean -fd
}

apply_os_patches() {
  local patch
  shopt -s nullglob
  local patches=("${PATCH_DIR}"/*.patch)
  shopt -u nullglob
  if [[ ${#patches[@]} -eq 0 ]]; then
    log "No submodule patches in patches/operating-system/"
    return 0
  fi
  for patch in "${patches[@]}"; do
    log "Applying $(basename "${patch}")"
    git -C "${OS_DIR}" apply --whitespace=nowarn "${patch}" \
      || die "Failed to apply ${patch}"
  done
}

copy_overlay() {
  [[ -d "${OVERLAY_DIR}" ]] || die "Missing overlay at ${OVERLAY_DIR}"
  log "Copying haos-overlay into operating-system"
  mkdir -p "${OS_DIR}/buildroot-external"
  # Prefer rsync; fall back to cp -a
  if command -v rsync >/dev/null 2>&1; then
    rsync -a "${OVERLAY_DIR}/" "${OS_DIR}/buildroot-external/"
  else
    cp -a "${OVERLAY_DIR}/." "${OS_DIR}/buildroot-external/"
  fi
  [[ -f "${OS_DIR}/buildroot-external/configs/${BOARD_TARGET}_defconfig" ]] \
    || die "Overlay did not install ${BOARD_TARGET}_defconfig"
}

# OpenSSH public key line, optional trailing comment. Reject private keys.
host_ssh_key_line_ok() {
  [[ "$1" =~ ^(ssh-(ed25519|rsa)|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)[[:space:]]+[A-Za-z0-9+/=]+([[:space:]]+.*)?$ ]]
}

validate_host_ssh_key() {
  [[ -n "${HOST_SSH_KEY}" ]] || return 0
  [[ -f "${HOST_SSH_KEY}" ]] || die "SSH public key not found: ${HOST_SSH_KEY}"
  if grep -q 'PRIVATE KEY' "${HOST_SSH_KEY}"; then
    die "Refusing to embed ${HOST_SSH_KEY}: it contains a private key. Pass an OpenSSH public key file"
  fi
  local size line found=0
  size="$(wc -c < "${HOST_SSH_KEY}" | tr -d ' ')"
  [[ "${size}" -gt 0 && "${size}" -lt 16384 ]] \
    || die "SSH public key file is empty or unexpectedly large: ${HOST_SSH_KEY}"
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    [[ -z "${line}" || "${line}" == \#* ]] && continue
    host_ssh_key_line_ok "${line}" \
      || die "Not an OpenSSH public key line in ${HOST_SSH_KEY}: ${line%% *}"
    found=1
  done < "${HOST_SSH_KEY}"
  [[ "${found}" -eq 1 ]] || die "No OpenSSH public key in ${HOST_SSH_KEY}"
}

# Copy the caller-supplied public key into this build's rootfs overlay.
# The unit and key stay out of haos-overlay/rootfs-overlay, so a normal
# image never contains them. --no-restore leaves the copy in the submodule.
install_host_ssh_key() {
  [[ -n "${HOST_SSH_KEY}" ]] || return 0
  validate_host_ssh_key
  local src="${ROOT_DIR}/haos-overlay/buildroot-external/board/cube-2v0-eu/host-ssh"
  local rootfs="${OS_DIR}/buildroot-external/board/cube-2v0-eu/rootfs-overlay"
  [[ -f "${src}/cube2v0-eu-host-ssh" && -f "${src}/cube2v0-eu-host-ssh.service" ]] \
    || die "Missing host SSH installer under ${src}"
  [[ -d "${rootfs}" ]] || die "Missing board rootfs overlay at ${rootfs}"

  log "Embedding host SSH public key from ${HOST_SSH_KEY} (Dropbear on port 22222)"
  mkdir -p "${rootfs}/usr/sbin" \
           "${rootfs}/usr/lib/cube2v0-eu" \
           "${rootfs}/etc/systemd/system/sysinit.target.wants"
  cp -f "${src}/cube2v0-eu-host-ssh" "${rootfs}/usr/sbin/cube2v0-eu-host-ssh"
  chmod 755 "${rootfs}/usr/sbin/cube2v0-eu-host-ssh"
  cp -f "${src}/cube2v0-eu-host-ssh.service" \
    "${rootfs}/etc/systemd/system/cube2v0-eu-host-ssh.service"
  ln -sfn ../cube2v0-eu-host-ssh.service \
    "${rootfs}/etc/systemd/system/sysinit.target.wants/cube2v0-eu-host-ssh.service"
  cp -f "${HOST_SSH_KEY}" "${rootfs}/usr/lib/cube2v0-eu/host-ssh.pub"
  chmod 644 "${rootfs}/usr/lib/cube2v0-eu/host-ssh.pub"
}

# Compile the radio firmware. Runs on the host, since it uses its own Docker
# image.
build_radio_firmware() {
  [[ "${SKIP_BUILD}" -eq 0 ]] || return 0
  local entry project built=" "
  for entry in "${RADIO_FIRMWARE[@]}"; do
    project="${entry%%=*}"
    project="${project%/*}"
    # One build can supply several files.
    [[ "${built}" != *" ${project} "* ]] || continue
    built+="${project} "
    log "Building radio firmware ${project}"
    "${ROOT_DIR}/tools/radio/firmware/build.sh" "${project}"
  done
}

# Copy the radio firmware and flashing tool into this build's rootfs overlay,
# for /usr/libexec/cube2v0-eu-radio-firstboot and /usr/sbin/cube-radio.
install_radio_firmware() {
  local dest="${OS_DIR}/buildroot-external/board/cube-2v0-eu/rootfs-overlay/usr/lib/cube2v0-eu/radio"
  local entry path gbl
  mkdir -p "${dest}"
  install -m 644 "${ROOT_DIR}/tools/radio/cube_radio.py" "${dest}/cube_radio.py"
  for entry in "${RADIO_FIRMWARE[@]}"; do
    path="${entry%%=*}"
    gbl="${ROOT_DIR}/tools/radio/firmware/out/${path}.gbl"
    if [[ ! -f "${gbl}" ]]; then
      [[ "${SKIP_BUILD}" -eq 0 ]] \
        || { log "${path%/*} not built; leaving it out (--skip-build)"; continue; }
      die "Missing ${gbl}; on the host, run tools/radio/firmware/build.sh ${path%/*}"
    fi
    mkdir -p "$(dirname "${dest}/${entry#*=}")"
    install -m 644 "${gbl}" "${dest}/${entry#*=}"
  done
}

# Copy the radio app's store listing into this build's rootfs overlay, for
# /usr/libexec/cube2v0-eu-apps. Its container comes from GHCR.
install_radio_app() {
  local dest="${OS_DIR}/buildroot-external/board/cube-2v0-eu/rootfs-overlay/usr/lib/cube2v0-eu/apps/cube_radio"
  mkdir -p "${dest}"
  install -m 644 "${ROOT_DIR}/radio-app/config.yaml" "${ROOT_DIR}/radio-app/DOCS.md" "${dest}/"
}

# HAOS Makefile forces O=$(BUILDDIR)/$(O) when O is on the command line, so pass
# a path relative to operating-system/. Target must be a Docker *named* volume
# (not a host bind mount): virtiofs/shared folders have sub-second clock skew
# that breaks CMake try_compile (false "no std::unique_ptr").
BR_OUTPUT_MOUNT="${BR_OUTPUT_MOUNT:-/br-output}"

br_output_relpath() {
  # /build/operating-system/../../br-output → /br-output
  printf '%s\n' "../../br-output"
}

br_output_abspath() {
  printf '%s\n' "${BR_OUTPUT_MOUNT}"
}

collect_artifacts() {
  local src
  src="$(br_output_abspath)/images"
  mkdir -p "${OUTPUT_DIR}"
  if [[ ! -d "${src}" ]]; then
    # Fallback for native builds that still use operating-system/output
    src="${OS_DIR}/output/images"
  fi
  if [[ ! -d "${src}" ]]; then
    log "No images directory yet at ${src}"
    return 0
  fi
  log "Collecting artifacts into output/"
  find "${src}" -maxdepth 1 -type f \( \
      -name '*cube2v0*' -o -name '*cube-2v0*' -o -name 'haos_*' \
    \) -print -exec cp -a {} "${OUTPUT_DIR}/" \;
  find "${src}" -maxdepth 1 -type f \( -name '*.img' -o -name '*.img.xz' -o -name '*.raucb' \) \
    -exec cp -a {} "${OUTPUT_DIR}/" \; 2>/dev/null || true
  log "Artifacts in ${OUTPUT_DIR}:"
  ls -lh "${OUTPUT_DIR}" || true
}

run_inside_container() {
  require_os_submodule

  if os_is_dirty && [[ "${FORCE}" -eq 0 ]]; then
    die "operating-system submodule is dirty; commit/stash upstream changes or pass --force"
  fi

  # Always restore on exit unless --no-restore (including failures)
  if [[ "${NO_RESTORE}" -eq 0 ]]; then
    trap restore_os EXIT
  fi

  apply_os_patches
  copy_overlay
  install_host_ssh_key
  install_radio_firmware
  install_radio_app
  apply_version_suffix

  mkdir -p "${CACHE_DIR}"
  local br_out_abs br_out_rel
  br_out_abs="$(br_output_abspath)"
  br_out_rel="$(br_output_relpath)"
  mkdir -p "${br_out_abs}"

  if [[ "${CLEAN_BUILD}" -eq 1 ]]; then
    log "Clearing Buildroot output at ${br_out_abs}"
    # Mount point itself must stay; wipe contents only (named volume)
    find "${br_out_abs}" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    # Also clear any leftover in-tree output from earlier runs
    rm -rf "${OS_DIR}/output"
  fi

  if [[ "${SKIP_BUILD}" -eq 1 ]]; then
    log "Skipping build (--skip-build); overlay applied"
    return 0
  fi

  # Mark the bind-mounted repo safe for Git running as the builder user
  git config --global --add safe.directory "${OS_DIR}" 2>/dev/null || true
  git config --global --add safe.directory "${ROOT_DIR}" 2>/dev/null || true

  # Download every source first and retry, so that a short outage at one
  # upstream (a 502 from gopkg.in during Go vendoring, a timeout at
  # ftp.denx.de) does not fail the build hours in. Buildroot falls back to
  # sources.buildroot.net only after the upstream fails, and that mirror
  # lacks HAOS-only packages such as tempio, so its 404 is not the cause.
  log "Downloading sources for ${BOARD_TARGET}"
  (
    cd "${OS_DIR}"
    make "${BOARD_TARGET}-config" "O=${br_out_rel}"
    local attempt
    for attempt in 1 2 3; do
      if make source "O=${br_out_rel}"; then
        exit 0
      fi
      [[ "${attempt}" -lt 3 ]] || exit 1
      log "Source download failed (attempt ${attempt} of 3); retrying in 60 s"
      sleep 60
    done
  ) || die "Source download failed after 3 attempts"

  log "Building ${BOARD_TARGET} (O=${br_out_rel} → ${br_out_abs})"
  (
    cd "${OS_DIR}"
    make "${BOARD_TARGET}" "O=${br_out_rel}" ${MAKE_ARGS[@]+"${MAKE_ARGS[@]}"}
  )

  collect_artifacts
  log "Build finished"
}

# Drop Docker objects this script creates, to free disk after a build.
# The container is normally removed by `docker run --rm`; a killed run can
# leave it. The Buildroot tree lives in the named volume (tens of GB).
# The image and the host download cache (~/hassos-cache) stay.
clean_docker_resources() {
  command -v docker >/dev/null 2>&1 || die "Docker is required"

  local vol id seen from_image from_volume
  local -a ids=()
  vol="${CUBE2V0_OUTPUT_VOLUME:-cube2v0-haos-br-output}"
  seen=""

  from_image="$(docker ps -aq --filter "ancestor=${IMAGE_NAME}")" \
    || die "docker ps failed"
  from_volume="$(docker ps -aq --filter "volume=${vol}")" \
    || die "docker ps failed"

  while IFS= read -r id; do
    [[ -n "${id}" ]] || continue
    case " ${seen} " in
      *" ${id} "*) continue ;;
    esac
    seen+=" ${id}"
    ids+=("${id}")
  done <<< "${from_image}"$'\n'"${from_volume}"

  if [[ ${#ids[@]} -eq 0 ]]; then
    log "No builder containers for ${IMAGE_NAME}"
  else
    log "Removing builder container(s): ${ids[*]}"
    docker rm -f "${ids[@]}"
  fi

  if docker volume inspect "${vol}" >/dev/null 2>&1; then
    log "Removing volume ${vol}"
    docker volume rm "${vol}"
  else
    log "No volume ${vol}"
  fi
}

run_on_host_docker() {
  command -v docker >/dev/null 2>&1 || die "Docker is required (or use --native on Linux)"

  local uid gid
  uid="$(id -u)"
  gid="$(id -g)"
  [[ "${uid}" -ne 0 ]] || die "Run as a non-root user (Docker will map your UID into the container)"

  mkdir -p "${CACHE_DIR}" "${OUTPUT_DIR}"
  build_radio_firmware

  local host_ca_bundle="${CACHE_DIR}/cube2v0-host-ca-bundle.crt"
  prepare_host_ca_bundle "${host_ca_bundle}"

  log "Building Docker image ${IMAGE_NAME}"
  docker build -t "${IMAGE_NAME}" "${ROOT_DIR}"

  # Re-exec this script inside the builder with the same flags (except --native)
  local inner_args=()
  [[ "${FORCE}" -eq 1 ]] && inner_args+=(--force)
  [[ "${NO_RESTORE}" -eq 1 ]] && inner_args+=(--no-restore)
  [[ "${CLEAN_BUILD}" -eq 1 ]] && inner_args+=(--clean-build)
  [[ "${SKIP_BUILD}" -eq 1 ]] && inner_args+=(--skip-build)
  if [[ "${VERSION_SUFFIX_SET}" -eq 1 ]]; then
    inner_args+=(--version-suffix "${VERSION_SUFFIX_OVERRIDE}")
  fi
  # The host path is not visible in the container. Mount the public key
  # and pass the in-container path.
  if [[ -n "${HOST_SSH_KEY}" ]]; then
    inner_args+=(--host-ssh-key /tmp/cube2v0-host-ssh.pub)
  fi
  if [[ ${#MAKE_ARGS[@]} -gt 0 ]]; then
    inner_args+=(-- "${MAKE_ARGS[@]}")
  fi

  log "Starting privileged builder container"
  local tty_opts=()
  if [[ -t 0 ]]; then
    tty_opts+=(-it)
  fi

  # Named volume for Buildroot output (Linux fs inside the VM — not virtiofs).
  local br_output_vol="${CUBE2V0_OUTPUT_VOLUME:-cube2v0-haos-br-output}"
  docker volume create "${br_output_vol}" >/dev/null

  local docker_vols=(
    -v "${ROOT_DIR}:/build"
    -v "${CACHE_DIR}:/cache"
    -v "${br_output_vol}:/br-output"
  )
  local docker_env=(
    -e BUILDER_UID="${uid}"
    -e BUILDER_GID="${gid}"
    -e CUBE2V0_IN_CONTAINER=1
    -e CACHE_DIR=/cache
    -e BR_OUTPUT_MOUNT=/br-output
  )
  if [[ -s "${host_ca_bundle}" ]]; then
    docker_vols+=(-v "${host_ca_bundle}:/host-certs/ca-bundle.crt:ro")
    docker_env+=(-e HOST_CA_MOUNT=/host-certs/ca-bundle.crt)
  fi
  if [[ -n "${HOST_SSH_KEY}" ]]; then
    docker_vols+=(-v "${HOST_SSH_KEY}:/tmp/cube2v0-host-ssh.pub:ro")
  fi

  docker run --rm --privileged \
    "${tty_opts[@]}" \
    "${docker_env[@]}" \
    "${docker_vols[@]}" \
    -w /build \
    "${IMAGE_NAME}" \
    ./build.sh "${inner_args[@]}"
}

run_native_enter() {
  require_os_submodule
  if os_is_dirty && [[ "${FORCE}" -eq 0 ]]; then
    die "operating-system submodule is dirty; pass --force or clean it"
  fi
  build_radio_firmware
  if [[ "${NO_RESTORE}" -eq 0 ]]; then
    trap restore_os EXIT
  fi
  apply_os_patches
  copy_overlay
  install_host_ssh_key
  install_radio_firmware
  install_radio_app
  apply_version_suffix
  if [[ "${CLEAN_BUILD}" -eq 1 ]]; then
    rm -rf "${OS_DIR}/output"
  fi
  if [[ "${SKIP_BUILD}" -eq 1 ]]; then
    log "Skipping build (--skip-build)"
    return 0
  fi
  log "Invoking HAOS scripts/enter.sh make ${BOARD_TARGET}"
  (
    cd "${OS_DIR}"
    ./scripts/enter.sh make "${BOARD_TARGET}" ${MAKE_ARGS[@]+"${MAKE_ARGS[@]}"}
  )
  collect_artifacts
}

# --- main ---
if [[ "${CLEAN_DOCKER}" -eq 1 ]]; then
  if in_builder_container; then
    die "--clean-docker must be run on the host"
  fi
  if [[ "${FORCE}" -eq 1 || "${NO_RESTORE}" -eq 1 || "${CLEAN_BUILD}" -eq 1 \
      || "${SKIP_BUILD}" -eq 1 || "${NATIVE}" -eq 1 || "${VERSION_SUFFIX_SET}" -eq 1 \
      || -n "${HOST_SSH_KEY}" || ${#MAKE_ARGS[@]} -gt 0 ]]; then
    die "--clean-docker only removes Docker resources; do not combine it with a build"
  fi
  clean_docker_resources
  exit 0
fi

prepare_product_rauc_key
validate_version_suffix
if [[ -n "${HOST_SSH_KEY}" ]]; then
  if [[ "${HOST_SSH_KEY}" != /* ]]; then
    HOST_SSH_KEY="$(cd "$(dirname "${HOST_SSH_KEY}")" && pwd)/$(basename "${HOST_SSH_KEY}")"
  fi
  validate_host_ssh_key
fi

if in_builder_container; then
  run_inside_container
elif [[ "${NATIVE}" -eq 1 ]]; then
  run_native_enter
else
  run_on_host_docker
fi

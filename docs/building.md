# Building

Build [Home Assistant OS](https://github.com/home-assistant/operating-system) for the
**Futurehome Cube-2v0-EU** smarthub (Rockchip RK3328 / Dusun DSOM-010R).

This repository keeps the upstream `operating-system` submodule **pristine**.
Board support lives in `haos-overlay/` and is applied only for the duration of a
build by `./build.sh`.

To write a finished image to a hub, use the [repository README](../README.md).
What `flash.sh` does is [Flashing](flashing.md). `./flash.sh flash` with no
`--image` picks the newest `output/*.img.xz` from a local build.

## Prerequisites

- Docker (Linux or macOS Docker Desktop)
- Enough disk for a Buildroot build (tens of GB) and a download cache
- About 6 GB more for the radio firmware toolchain image. `build.sh` compiles the
  [radio firmware](../tools/radio/firmware/README.md) the image ships before it
  starts the HAOS build
- On Linux: load the `loop` module (`sudo modprobe loop`) so image assembly works
- For flashing: a working install of `rkdeveloptool` on PATH

Privileged containers are required (loop devices + Docker-in-Docker for
Supervisor image fetch), matching upstream HAOS `scripts/enter.sh`.

## Quick start

```bash
git submodule update --init --recursive
./build.sh
./flash.sh backup -o cube-backup
./flash.sh flash
```

Artifacts are copied to `output/` (images also remain in the named volume under
`/br-output/images` until the next clean). The submodule is restored afterward.

### Options

```bash
./build.sh [options] [-- make-args...]
```

| Flag | Meaning |
|------|---------|
| `--force` | Allow a dirty `operating-system` tree |
| `--no-restore` | Leave overlay and patches in the submodule after the build (debug) |
| `--clean-build` | Wipe `/br-output` (named volume) and any leftover `operating-system/output` before building |
| `--clean-docker` | Remove the builder container and the Buildroot output volume, then exit. The Docker image and the download cache stay. Run this on the host, and on its own |
| `--skip-build` | Apply the overlay and patches, then stop. Implies `--no-restore` |
| `--native` | On the host, call `operating-system/scripts/enter.sh` instead of this repository's Docker image |
| `--version-suffix VALUE` | Rewrite `VERSION_SUFFIX` in the submodule meta for this build. `VALUE` may also be written `--version-suffix=VALUE`. An empty value ships `MAJOR.MINOR` (for example `19.0`) in place of the meta default (`19.0.dev0`). The submodule restore at the end puts the original line back |
| `--host-ssh-key PATH` | Embed this OpenSSH public key (`.pub`) for root and start Dropbear on port 22222. `PATH` may also be written `--host-ssh-key=PATH`. The image contains a host SSH key only when this flag is passed |
| `-h`, `--help` | Show the help printed by `build.sh` |

Arguments that are not flags, and everything after `--`, are appended to
`make cube2v0_eu`.

### Environment

| Variable | Meaning |
|----------|---------|
| `CACHE_DIR` | Buildroot download and ccache directory. Default: `~/hassos-cache` on the host, `/cache` inside the builder |
| `CUBE2V0_IMAGE` | Docker image tag. Default: `cube2v0-haos:local` |
| `CUBE2V0_OUTPUT_VOLUME` | Docker named volume for the Buildroot tree. Default: `cube2v0-haos-br-output`, mounted at `/br-output` |
| `BUILDER_UID`, `BUILDER_GID` | User and group the container build runs as. The host invocation sets both from the current user |
| `HOST_CA_BUNDLE` | PEM CA bundle for the container. When unset, `build.sh` exports the host trust store |

Buildroot’s compile tree uses that named volume (`make O=../../br-output`). Host
bind mounts (virtiofs) cause sub-second clock skew that falsely fails CMake’s
`std::unique_ptr` check — do not put `O=` on a shared Mac/Windows folder.

## Layout

| Path | Role |
|------|------|
| `haos-overlay/` | Cube board defconfig, DTS/U-Boot patches, boot script, rootfs extras |
| `patches/operating-system/` | Optional patches to **existing** HAOS files (prefer empty) |
| `futurehome-cube2v0eu-boardsupport/` | Hardware docs, maskrom loaders, original BSP sources |
| `operating-system/` | Upstream Home Assistant OS (never commit local edits) |
| `build.sh` / `Dockerfile` | Reproducible build entrypoint |

## Supervisor machine

Unofficial board; uses `qemuarm-64` / OS Agent `GenericAarch64` so official
Supervisor containers work without a custom machine type.

Publishing a built image is described in [Releasing](releasing.md).

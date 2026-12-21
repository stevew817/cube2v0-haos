# Releasing

The official HAOS repo will not release builds for this hardware. Devices follow
this repo's GitHub releases instead. Supervisor still updates Core, Supervisor,
and add-ons from the upstream version pointed at by our manifest; only the OS
version and the RAUC URL are replaced in the images released from this repo.

End users install the first image with the steps in the
[repository README](../README.md). After that, Home Assistant installs OS
updates from the channel file on the latest release.

## Signing key

`keys/rauc.cert.pem` is the public certificate baked into the image. The
matching private key stays out of git:

- Local builds read it from `./key.pem` (gitignored).
- GitHub Actions reads it from the `RAUC_SIGNING_KEY` secret.

`./build.sh` refuses to generate a new key while the product certificate is
present. An image signed by a different key cannot install these releases
until it is flashed again.

## Build and release

Image builds are meant to run after this repo is public, on the free
`ubuntu-latest` runner (4 cores, 16 GB RAM, about 90 GB free). The same label
on a private repo is a much smaller machine.

The [radio app](../radio-app/README.md)'s container must be on GHCR and public
before an image lists it. **Publish radio app** runs when a change to
`radio-app/` reaches `main`, and **Build image** stops if the container is
missing.

1. Actions → **Build image**. Leave `version_suffix` empty to ship `MAJOR.MINOR`
   (for example `19.0`). A later rebuild of that same minor uses a suffix such
   as `1`, which ships `19.0.1`. A prerelease uses `0-alpha.1` (also `beta` or
   `rc`), which ships `19.0.0-alpha.1`. Other forms are rejected, because
   Supervisor cannot compare them and the update fails. Prereleases sort below
   `19.0`, so a device already on `19.0` is not offered them.
2. Actions → **Release OS**. Pass the build run id. The workflow downloads
   upstream `stable.json`, `beta.json`, and `dev.json`, sets
   `hassos.cube2v0-eu` and the OTA URL, and publishes a full release (not a
   prerelease) tagged with the bundle version.

The release assets are `haos_cube2v0-eu-<version>.raucb`, the matching
`.img.xz`, and the three channel files. Devices download the channel file from
the latest release:

```text
https://github.com/stevew817/cube2v0-haos/releases/latest/download/{channel}.json
```

Everything in the channel files apart from `hassos.cube2v0-eu` and `ota` comes
from upstream, including the Core, Supervisor, and plugin versions devices are
offered. **Sync update channel** runs every hour (and on demand), rebuilds the
three files from upstream for the latest release's tag, and replaces the
release assets that changed. The run summary shows the diff. Without it,
devices stay on the Core and Supervisor versions that were current when the
release was made.

The channel files also keep upstream's `hassos-upgrade` map. A gate such as
`"19": "19.2"` makes Supervisor install 19.2 before it lets a device move past
major 19, and it downloads that version from this repo. Both **Sync update
channel** and **Release OS** run `scripts/check-upgrade-gates.sh`, which warns
on the run when a gate above 18.5 has no published release here. When you see
that warning, build and release that exact version, or devices sent through
the gate fail to download their OS update.

**Sync update channel** also runs `scripts/check-upstream-os.sh`, which warns
when upstream stable or beta lists a HAOS minor or major (such as 18.6 or 19.0)
newer than our latest release. Patch releases and dev nightlies are not
reported. That warning means a port is due: see
[Bumping the upstream tree](#bumping-the-upstream-tree).

The bundle URL is versioned, so an older bundle stays downloadable after a
newer release becomes latest. Installing the OS update still needs a reboot.
The data partition is not rewritten.

## Bumping the upstream tree

1. Bump the `operating-system` submodule to the desired tip (clean tree).
2. Rebuild the Docker image if `operating-system/Dockerfile` / `entry.sh` changed.
3. Run **Build image**, then **Release OS**. Fix `haos-overlay/` (and any
   `patches/operating-system/`) for kernel / U-Boot / path drift. The overlaid
   `haos-supervisor` replaces Supervisor's version URL; if that string moves,
   the device refuses to start Supervisor until the script is updated.
   The board's `images-os.cfg` is a copy of the upstream genimage file plus one
   `exec-post` line. Carry over any upstream change to it.

The local build itself is [Building](building.md).

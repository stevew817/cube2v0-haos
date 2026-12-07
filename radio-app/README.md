# Cube Radios app

A Home Assistant app for switching the radios' firmware. What it does for users
is in [DOCS.md](DOCS.md).

| Part | Where it ends up |
|---|---|
| `config.yaml`, `DOCS.md` | In the OS image. `cube2v0-eu-apps.service` copies them to the Supervisor's local apps on every boot. |
| `Dockerfile`, `server.py`, `index.html` | The container, on GHCR. The **Publish radio app** workflow builds it. |
| `/usr/sbin/cube-radio` and the firmware | In the OS image. The app only starts them, over D-Bus. |

The Supervisor always pulls an app's container when it installs or updates it,
so a container in the OS image would go unused.

## Changing the app

Raise `version` in `config.yaml` with every change to the container. The
workflow never replaces a published version. Merge to `main` before building an
OS image: **Build image** stops if the container isn't publicly available.

A GHCR package starts out private. After the first publish, make it public once:
GitHub profile → Packages → `cube2v0-eu-radio-app` → Package settings → Change
visibility.

AI-assisted: written with Claude Code.

# Patches against the `operating-system` submodule

Prefer additive files under `haos-overlay/` so this directory stays empty.

Only add numbered patches here when an **existing** Home Assistant OS file must
change (for example a shared script or package). Apply them with:

```bash
git -C operating-system apply ../patches/operating-system/0001-*.patch
```

Patches must apply cleanly to the pinned submodule revision. When bumping
`operating-system`, rebase or regenerate these patches.

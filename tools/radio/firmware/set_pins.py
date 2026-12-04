"""Fill in the pin-tool block of a generated slc config header.

slc leaves the pin block of a board-less project commented out behind a
#warning. This replaces the block between `// $[TAG]` and `// [TAG]$` with
the given defines.

Usage: set_pins.py CONFIG_HEADER TAG NAME=VALUE...
"""
import re
import sys


def set_pins(path: str, tag: str, defines: dict[str, str]) -> None:
    text = open(path).read()
    start, end = f"// $[{tag}]", f"// [{tag}]$"
    i, j = text.find(start), text.find(end)
    if i < 0 or j < i:
        raise SystemExit(f"{path}: pin block {tag} not found")
    body = "".join(f"#define {k:<40} {v}\n" for k, v in defines.items())
    text = text[: i + len(start)] + "\n" + body + text[j:]
    if re.search(r"#warning .*not configured", text):
        raise SystemExit(f"{path}: a pin block is still unconfigured")
    open(path, "w").write(text)


if __name__ == "__main__":
    path, tag, *pairs = sys.argv[1:]
    set_pins(path, tag, dict(p.split("=", 1) for p in pairs))

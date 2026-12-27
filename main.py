#!/usr/bin/env python3
"""Sandbox entrypoint: copy the bind receipt to the output directory."""
import os
import shutil
import sys


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "PREDICTED.json")
    if not os.path.exists(source):
        source = "/bot/PREDICTED.json"
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    os.makedirs(out_dir, exist_ok=True)
    dest = os.path.join(out_dir, "PREDICTED.json")
    shutil.copyfile(source, dest)
    # Byte-identical output across runs is required; verify before exit.
    with open(source, "rb") as fh:
        original = fh.read()
    with open(dest, "rb") as fh:
        if fh.read() != original:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

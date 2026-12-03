# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) the arcane-patcher contributors
"""The app's build (BuildService): `python runner.py PRODUCT APK CONTENT OUT`. The standard build, then `verify` of
the APK it wrote, both as the command line runs them; the window shows this output."""

import sys
from pathlib import Path

from arcane_patcher import cli, published

VERIFY_MARK = "== verify"  # MainActivity: the lines after it are the APK's sha256 and verify's answer

product, apk, content, out = sys.argv[1:]
code = cli.main(["build", product, "--apk", apk, "--content", content, "--out", out])
if code == 0:
    print(VERIFY_MARK, flush=True)
    print(f"sha256 {published.file_sha256(Path(out))}", flush=True)
    cli.main(["verify", out])
sys.exit(code)

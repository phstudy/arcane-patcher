"""GitHub workflow files stay valid YAML: a plain scalar must not contain ": " (GitHub rejects the whole file, and the
error only shows on the next push). Checked without a YAML dependency: every `key: value` line whose unquoted value
holds ": " fails."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
PLAIN_VALUE = re.compile(r"^\s*(?:- )?[\w-]+: (?![\"'|>\[{])(.*)$")


def test_no_plain_value_holds_a_colon_space():
    files = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    assert files, f"no workflow files in {WORKFLOWS}"
    bad = []
    for f in files:
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            m = PLAIN_VALUE.match(line)
            if m and ": " in m.group(1).split(" #")[0]:
                bad.append(f"{f.name}:{n}: {line.strip()}")
    assert not bad, "quote these values:\n" + "\n".join(bad)


def test_uv_uses_the_python_set_up_in_each_job():
    """A job that sets up CPython (python.org's builds: the window's Tk, the release's interpreter) points UV_PYTHON
    at it before its first uv command: `uv run` otherwise follows .python-version and swaps the environment for
    another Python (on Windows it then tested on 3.12 instead of the 3.14 the release ships)."""
    for f in sorted(WORKFLOWS.glob("*.yml")):
        jobs = re.split(r"^  [\w-]+:\n", f.read_text(encoding="utf-8").split("\njobs:\n", 1)[1], flags=re.MULTILINE)
        for job in jobs:
            if "actions/setup-python@" not in job:
                continue
            lines = [line for line in job.splitlines() if not line.strip().startswith("#")]
            set_at = [i for i, line in enumerate(lines) if "UV_PYTHON=$(python -c 'import sys; print(sys.executable)')" in line]
            uv_at = [i for i, line in enumerate(lines) if re.search(r"\buv (?:sync|run)\b", line)]
            assert set_at, f"{f.name}: set UV_PYTHON from the job's setup-python"
            assert not uv_at or set_at[0] < uv_at[0], f"{f.name}: set UV_PYTHON before the first uv command"


def test_the_tests_report_text_files_without_an_encoding():
    """With PYTHONWARNDEFAULTENCODING=1, pyproject's filterwarnings turns each read or write in the platform's default
    encoding into a failure (on Windows that is the ANSI code page, not UTF-8)."""
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert 'PYTHONWARNDEFAULTENCODING: "1"' in release.split('name: "Tests', 1)[1].split("- run", 1)[0]


def test_one_version():
    """The program's version (arcane_patcher.__version__: what a build records, what verify compares) is the
    package's (pyproject.toml); a release changes both."""
    import tomllib

    from arcane_patcher import __version__

    project = tomllib.loads((WORKFLOWS.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == __version__


def test_no_step_pipes_into_a_reader_that_stops_early():
    """`cmd | grep -q` / `cmd | head`: the reader closes the pipe at its first match while cmd still writes, and
    pipefail fails the step on timing alone (it did on one platform). Save the output first, or use a here-string."""
    import re

    bad = [f"{f.name}: {line.strip()}" for f in sorted(WORKFLOWS.glob("*.y*ml"))
           for line in f.read_text(encoding="utf-8").splitlines()
           if re.search(r"\|\s*(grep\s+-\w*q|head\b)", line)]
    assert not bad, bad


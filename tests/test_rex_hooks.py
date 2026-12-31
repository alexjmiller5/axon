"""The shell hooks' own test scripts, run under pytest."""

import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("script", ["rex-session-start.sh", "rex-title-stop.sh"])
def test_hook(script):
    subprocess.run(["/bin/sh", str(Path(__file__).with_name(script))], check=True, timeout=60)

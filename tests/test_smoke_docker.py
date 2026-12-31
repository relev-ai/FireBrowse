"""Build and boot the api image, then assert /health responds. Mirrors the CI smoke job.

Skipped unless Docker is available. Run with: python -m pytest -m integration
"""
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

import pytest

pytestmark = pytest.mark.integration

IMAGE = "firebrowse-api:pytest"
NAME = "fbapi-pytest"
PORT = "8090"
TEST_TOKEN = "pytest-0123456789abcdef0123456789abcdef"


def _docker_ready():
    if shutil.which("docker") is None:
        return False
    try:
        subprocess.run(["docker", "info"], capture_output=True, timeout=20, check=True)
    except Exception:
        return False
    return True


@pytest.fixture(scope="module")
def api_container():
    if not _docker_ready():
        pytest.skip("docker is not available")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    subprocess.run(["docker", "build", "--target", "api", "-t", IMAGE, "."], cwd=root, check=True, timeout=2400)
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    subprocess.run(["docker", "run", "-d", "--name", NAME, "-e", f"FB_SUPERADMIN_TOKEN={TEST_TOKEN}", "-p", f"{PORT}:8000", IMAGE], check=True, capture_output=True)
    try:
        yield f"http://127.0.0.1:{PORT}"
    finally:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)


def test_health_ok(api_container):
    deadline = time.monotonic() + 90
    last = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(api_container + "/health", timeout=5) as resp:
                last = resp.status
                if last == 200:
                    return
        except (urllib.error.HTTPError, urllib.error.URLError):
            pass
        time.sleep(2)
    pytest.fail(f"/health never returned 200 (last status {last})")

"""Repository-hygiene guards: never track a real .env, keep the example clean."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET_WORDS = ("token", "secret", "password", "passwd", "credential", "private_key")
PLACEHOLDER = ("example", "changeme", "change_me", "your", "replace", "xxxx", "todo", "<", ">")


def _tracked_files():
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return out.stdout.splitlines()


def test_dotenv_is_not_tracked():
    tracked = {Path(p).name for p in _tracked_files()}
    assert ".env" not in tracked, "a real .env must never be tracked; only .env.example"


def test_env_example_has_no_real_secret_values():
    lines = (ROOT / ".env.example").read_text().splitlines()
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        value = value.strip().strip('"').strip("'")
        if not value:
            continue
        if any(word in key for word in SECRET_WORDS):
            placeholder = len(value) < 8 or any(p in value.lower() for p in PLACEHOLDER)
            assert placeholder, f"{key} looks like a real secret in .env.example"

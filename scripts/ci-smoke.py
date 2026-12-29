"""Standalone HTTP smoke test of a running FireBrowse API.

Mirrors the CI build-smoke job: poll /health until the API is ready, then assert
/openapi.json exposes the /v1 routes, an unauthenticated /v1/browser is rejected,
and /docs serves. Usage: python scripts/ci-smoke.py [BASE_URL]
(default http://127.0.0.1:8080). Dependency-free (stdlib urllib only).
"""
import json
import sys
import time
import urllib.error
import urllib.request

ATTEMPTS = 40
PAUSE = 0.5


def get(base, path):
    req = urllib.request.Request(base + path)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
        return 0, b""


def wait_ready(base):
    status = 0
    body = b""
    for _ in range(1, ATTEMPTS + 1):
        status, body = get(base, "/health")
        if status == 200:
            return body
        time.sleep(PAUSE)
    raise SystemExit(
        f"ERROR: /health never returned 200 after {ATTEMPTS} attempts "
        f"(~{int(ATTEMPTS * PAUSE)}s); last status {status}. Ensure the API "
        f"binds 0.0.0.0:8000 and the port mapping is reachable at {base}."
    )


def main():
    default = "http://127.0.0.1:8080"
    base = (sys.argv[1] if len(sys.argv) > 1 else default).rstrip("/")
    body = wait_ready(base)
    health = json.loads(body)
    assert health.get("ok") is True and health.get("version"), f"bad health payload: {health}"

    status, body = get(base, "/openapi.json")
    assert status == 200, f"/openapi.json -> {status}"
    spec = json.loads(body)
    assert any(p.startswith("/v1/") for p in spec.get("paths", {})), "no /v1 routes in OpenAPI"

    status, _ = get(base, "/v1/browser")
    assert status == 401, f"unauthenticated /v1/browser -> {status}, expected 401"

    status, _ = get(base, "/docs")
    assert status == 200, f"/docs -> {status}"

    print(f"smoke OK: FireBrowse {health['version']} healthy at {base}")


if __name__ == "__main__":
    main()

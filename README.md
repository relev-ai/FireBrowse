<img src="src/ui/firebrowse-wordmark.svg" alt="FireBrowse" width="340">

**FireBrowse** is a self-hosted browser-automation service built for security.
It exposes a REST API and a web console for managing Chromium browsers on your
own infrastructure. Every browser runs isolated in its own Firecracker microVM.

![CI](https://github.com/relev-ai/FireBrowse/actions/workflows/ci.yml/badge.svg?branch=main)
![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)

## What it does

- **Full API control of a real browser.** Manage tabs, navigate, move the
pointer, click, drag, scroll, type, send keyboard shortcuts, fill forms, take
screenshots and retrieve files downloaded during a session.
- **Multi-user with hard isolation.** One Firecracker microVM per user. Each
user receives an API token; egress is confined by a per-user firewall policy
where DENY_CIDRS always overrides ALLOW_PRIVATE_CIDRS.
- **Admin and live viewer.** With an admin token you create users and set CPU,
memory and network budgets. The admin console and viewer share the same
credentials, so a human can watch or take over an agent's session.

## Quickstart (Docker Compose)

Requirements: x86-64 Linux, /dev/kvm, /dev/net/tun and Docker Engine with Compose.

```sh
cp .env.example .env          # then set SUPERADMIN_TOKEN (openssl rand -hex 32)
docker compose up -d
```

Sign in to the admin console at <http://localhost:8080/admin> with that token
and create a user to obtain a browser token.

- API reference: <http://localhost:8080/docs>
- OpenAPI: <http://localhost:8080/openapi.json>
- Agent (browser-only) schema: <http://localhost:8080/openapi-agent.json>

## Images

Published to GitHub Container Registry on release:

- `ghcr.io/relev-ai/firebrowse-api` - unprivileged API and web console
- `ghcr.io/relev-ai/firebrowse-runner` - privileged Firecracker VM runner

## Development

```sh
pip install -e .[dev]
ruff check .
python -m pytest                            # unit and contract tests (no KVM)
python -m pytest -m 'kvm or integration'    # requires Docker/KVM
```

## Project status

Pre-1.0. The public API may change between minor versions; see
[CHANGELOG.md](CHANGELOG.md).

## Documentation and policy

- [CONTRIBUTING.md](CONTRIBUTING.md) - workflow and coding style
- [SECURITY.md](SECURITY.md) - reporting and the isolation model
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- [CHANGELOG.md](CHANGELOG.md)

## License

Released under the Apache License 2.0. See [LICENSE](LICENSE).

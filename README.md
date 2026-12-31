<div align="center">

<img src="src/ui/firebrowse-wordmark.svg" alt="FireBrowse" width="380" />

[![GitHub release](https://img.shields.io/github/v/release/relev-ai/FireBrowse?color=FF6B4A&label=release&style=flat-square)](https://github.com/relev-ai/FireBrowse/releases)
[![CI](https://github.com/relev-ai/FireBrowse/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/relev-ai/FireBrowse/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/ghcr.io-relev--ai%2Ffirebrowse--api-2496ED?style=flat-square&logo=docker&logoColor=white)](https://ghcr.io/relev-ai/firebrowse-api)
[![License](https://img.shields.io/badge/license-Apache%202.0-FF6B4A?style=flat-square)](LICENSE)

</div>

---

## Table of contents

- [Introduction](#introduction)
- [See it in action](#see-it-in-action)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Migrating from 0.1.0](#migrating-from-010)
- [Development](#development)
- [License](#license)

## Introduction

FireBrowse is a self-hosted browser-automation service built for security. It
exposes a REST API and a web console to run real Chromium browsers on your own
infrastructure, and every browser runs isolated in its own Firecracker microVM.

Through the API you drive a real browser end to end - tabs, navigation, clicks,
typing, screenshots and file downloads. With an admin token you create users,
give each one a browser token plus CPU, memory and network budgets, and watch or
take over any session live.

## See it in action

Drive a real browser through the API or the live viewer and watch every action:

<p align="center">
  <img src="src/ui/screenshots/viewer.gif" alt="FireBrowse live viewer driving a real Chromium browser" width="820" />
</p>
<p align="center"><em>Every session runs isolated in its own Firecracker microVM.</em></p>

<table align="center">
  <tr>
    <td align="center" width="50%">
      <img src="src/ui/screenshots/admin.png" alt="FireBrowse admin console" width="430" /><br />
      <b>Admin console</b> - users, tokens, live sessions and resource budgets.
    </td>
    <td align="center" width="50%">
      <img src="src/ui/screenshots/openapi.png" alt="FireBrowse OpenAPI reference" width="300" /><br />
      <b>OpenAPI</b> - every action is a documented REST endpoint.
    </td>
  </tr>
</table>

## Architecture

FireBrowse splits into two least-privilege domains and ships as two container
images. The unprivileged `api` (REST API, web console, auth) never touches KVM;
it forwards browser-lifecycle work to the privileged `runner` over a private unix
socket, and the runner launches one Firecracker microVM per browser and enforces
per-VM network policy.

| Image | Runs as | Responsibility |
|---|---|---|
| `ghcr.io/relev-ai/firebrowse-api` | unprivileged | Public control plane: REST API and web console, admin and per-user bearer-token auth, user store and OpenAPI docs. No KVM. |
| `ghcr.io/relev-ai/firebrowse-runner` | privileged (`/dev/kvm`, `/dev/net/tun`) | Host-side engine: launches and reaps one Firecracker microVM per browser and manages per-VM iptables policy. Reachable only on a unix socket; never published. |

```mermaid
graph LR
    U["Client / agent"] -->|"HTTPS :8080"| API["api - REST + console + auth"]
    API -->|"unix socket"| R["runner - /dev/kvm + /dev/net/tun"]
    R --> V1["microVM 1 - Playwright"]
    R --> V2["microVM 2 - Playwright"]
    V1 -->|"per-VM firewall"| N(("Internet"))
    V2 -->|"per-VM firewall"| N
```

Run both together with `docker compose`; the `api` waits until the `runner` is
healthy.

## Quick start

Requirements: an x86-64 Linux host with `/dev/kvm` and `/dev/net/tun` (nested
virtualization works) and Docker with the Compose plugin.

1. Clone the repo and create your environment file, then set the admin token:

   ```sh
   git clone https://github.com/relev-ai/FireBrowse.git
   cd FireBrowse
   cp .env.example .env        # set FB_SUPERADMIN_TOKEN (openssl rand -hex 32)
   ```

2. Start the two published images (this pulls them from GitHub Container Registry):

   ```sh
   docker compose up -d
   ```

3. Sign in to the admin console at <http://localhost:8080/admin> with your token
   and create a user to obtain a browser token. Interactive API docs are at
   <http://localhost:8080/docs>.

## Configuration

FireBrowse is configured through environment variables (read from `.env`).

| Env | Required | Default | Purpose |
|---|---|---|---|
| `FB_SUPERADMIN_TOKEN` | yes | - | Admin login and master credential (`openssl rand -hex 32`) |
| `FB_BIND_ADDRESS` | no | `0.0.0.0` | Host interface to bind (`127.0.0.1` = local only) |
| `FB_API_PORT` | no | `8080` | Host port for the console and API |
| `FB_FIREBROWSE_VERSION` | no | `latest` | Published image tag to run (pin a release, e.g. `0.1.0`) |
| `FB_MAX_BROWSERS` | no | `4` | Browsers (microVMs) that may run at once |
| `FB_VM_MEMORY_MIB` | no | `1536` | Memory per browser microVM |
| `FB_VM_VCPUS` | no | `2` | vCPUs per browser microVM |
| `FB_DEFAULT_MAX_TABS` | no | `12` | Tabs allowed per browser |
| `FB_IDLE_TIMEOUT_SECONDS` | no | `1800` | Reclaim a browser after it has been idle |
| `FB_MAX_SESSION_SECONDS` | no | `14400` | Hard limit on a single browser session |
| `FB_ALLOW_PRIVATE_CIDRS` | no | - | CIDRs a browser may reach (comma-separated) |
| `FB_DENY_CIDRS` | no | - | CIDRs a browser may not reach; overrides allow |

## Migrating from 0.1.0

In 0.2.0 every application and deployment environment variable was renamed with
an `FB_` prefix. Update your `.env` by prefixing each existing key with `FB_`
(for example `SUPERADMIN_TOKEN` -> `FB_SUPERADMIN_TOKEN`). Guest-internal
`GUEST_*` variables and the Dockerfile build ARGs (`FC_*`, `PLAYWRIGHT_VERSION`)
are unchanged. See [.env.example](.env.example) for the current list and
[CHANGELOG.md](CHANGELOG.md) for full release notes.

## Development

FireBrowse is maintained by [Relev AI](https://relev.ai). Issues and pull
requests are welcome - see [CONTRIBUTING.md](CONTRIBUTING.md). For security
reports see [SECURITY.md](SECURITY.md); this project follows the Contributor
Covenant ([CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)). The public API is pre-1.0
and may change between minor versions - see [CHANGELOG.md](CHANGELOG.md).

```sh
git clone https://github.com/relev-ai/FireBrowse.git
cd FireBrowse
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
pytest                                    # unit + contract tests (no KVM)
pytest -m 'kvm or integration'            # requires Docker / KVM

# build the images from source instead of pulling them
docker compose -f compose.yaml -f compose.build.yaml up --build
```

### Uploading files (forms)

To automate a web form that requires a file upload, first store the file in the
session's ephemeral upload area, then attach it to a file input.

1. `POST /v1/browser/uploads` as `multipart/form-data` with the file in the
   `file` field. The response returns an upload descriptor containing an `id`.
2. `POST /v1/browser/tabs/{tab_id}/upload` with a JSON body such as
   `{"selector": "input[type=file]", "uploads": ["<id>"]}`. FireBrowse calls
   Playwright `set_input_files` on the matched `<input type=file>`.

Uploads live only inside the microVM and are removed when the session stops.
Host limits: `FB_UPLOADS` enables or disables uploads (default `1`),
`FB_UPLOAD_MAX_FILE_MIB` sets the per-file cap in MiB (default `32`) and
`FB_UPLOAD_QUOTA_MIB` sets the total per-session quota in MiB (default `96`).

## License

Released under the Apache License 2.0. See [LICENSE](LICENSE).

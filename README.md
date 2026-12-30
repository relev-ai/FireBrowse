<div align="center">

<img src="src/ui/firebrowse-wordmark.svg" alt="FireBrowse" width="340">

![CI](https://github.com/relev-ai/FireBrowse/actions/workflows/ci.yml/badge.svg?branch=main)
![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)

</div>

**FireBrowse** is a self-hosted browser-automation service built for security.
It exposes a REST API and a web console for managing Chromium browsers on your
own infrastructure. Every browser runs isolated in its own Firecracker microVM.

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

## See it in action

FireBrowse gives you a live, frame-accurate view of every browser session plus
a fully documented REST API. The animated capture below drives a real browser
(tabs, navigation and screenshots); the two panels after it are the admin
console and the OpenAPI reference.

<p align="center">
  <img src="src/ui/screenshots/viewer.gif" width="820" alt="FireBrowse live viewer driving a real Chromium browser">
</p>
<p align="center"><em>Open a browser, drive it and watch every action live - each session runs isolated in its own Firecracker microVM.</em></p>

<table align="center">
  <tr>
    <td align="center" width="50%">
      <img src="src/ui/screenshots/admin.png" width="430" alt="FireBrowse admin console"><br>
      <b>Admin console</b> - manage users, tokens, live sessions and CPU/memory budgets.
    </td>
    <td align="center" width="50%">
      <img src="src/ui/screenshots/openapi.png" width="300" alt="FireBrowse OpenAPI reference"><br>
      <b>OpenAPI</b> - every action (tabs, navigation, input, downloads) is a documented endpoint.
    </td>
  </tr>
</table>

## Architecture: two images

FireBrowse ships **two** container images because it splits into two security
domains with the principle of least privilege:

| Image | Runs as | Responsibility |
|---|---|---|
| `ghcr.io/relev-ai/firebrowse-api` | unprivileged | The public control plane: the REST API and web console, admin and per-user bearer-token auth, the user store and OpenAPI docs. It never touches KVM; it forwards browser-lifecycle work to the runner over a private unix socket. |
| `ghcr.io/relev-ai/firebrowse-runner` | privileged (`/dev/kvm`, `/dev/net/tun`) | The host-side engine: it launches and reaps one Firecracker microVM per browser and manages per-VM network policy (iptables). It is reachable only on a unix socket and is never published. |

Each browser runs isolated in its **own Firecracker microVM** (a guest Playwright
worker), so tenants share no memory, filesystem or network. Separating the
unprivileged `api` from the privileged `runner` keeps the internet-facing surface
sandboxed (read-only rootfs, no capabilities) and confines all KVM and networking
to the runner. **Run both** with `docker compose`; the `api` waits for the runner
to be healthy.

## Quickstart (Docker Compose)

FireBrowse runs as two containers: **api** (web console + REST API) and
**runner** (a privileged helper that starts one isolated microVM per browser).
The `compose.yaml` in this repo pulls the official images, so you do not build
anything.

**You need:** an x86-64 Linux host with `/dev/kvm` and `/dev/net/tun` (a normal
server or desktop; nested virtualization works) and Docker with the Compose
plugin (`docker compose version`).

### 1. Configure

```sh
git clone https://github.com/relev-ai/FireBrowse.git
cd FireBrowse
cp .env.example .env
```

Set the admin token in `.env` (`SUPERADMIN_TOKEN=`) - generate one with:

```sh
openssl rand -hex 32
```

Every other setting already has a working default. The ones you are most
likely to change:

| Variable | Default | Meaning |
|---|---|---|
| `SUPERADMIN_TOKEN` | (none) | Required. Admin login and master credential |
| `API_PORT` | `8080` | Host port for the console and API |
| `BIND_ADDRESS` | `0.0.0.0` | Host interface to bind (`127.0.0.1` = local only) |
| `FIREBROWSE_VERSION` | `latest` | Which published image tag to run |
| `MAX_BROWSERS` | `4` | Browsers (microVMs) that may run at once |

### 2. Start

```sh
docker compose pull      # fetch the official images
docker compose up -d     # start both; api waits until runner is healthy
docker compose ps        # both should report healthy
```

### 3. Use it

Open the admin console at <http://localhost:8080/admin>, sign in with the
`SUPERADMIN_TOKEN`, and create a user to get a browser token.

- API reference: <http://localhost:8080/docs>
- OpenAPI: <http://localhost:8080/openapi.json>
- Agent (browser-only) schema: <http://localhost:8080/openapi-agent.json>

### Stop, upgrade, or build from source

```sh
docker compose stop                              # stop, keep data
docker compose down                              # stop and remove containers
docker compose pull && docker compose up -d      # upgrade to latest images
```

To run a fixed release, set `FIREBROWSE_VERSION=0.1.0` in `.env`. To build the
images from this checkout instead of pulling them:

```sh
docker compose -f compose.yaml -f compose.build.yaml up --build
```

## Images

Published to GitHub Container Registry on release:

- `ghcr.io/relev-ai/firebrowse-api` - unprivileged API and web console
- `ghcr.io/relev-ai/firebrowse-runner` - privileged Firecracker VM runner

Each image is tagged with the release version (for example `0.1.0`) and with
`latest`. Set `FIREBROWSE_VERSION` in `.env` to run a fixed release.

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

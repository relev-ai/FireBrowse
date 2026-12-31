# Changelog

All notable changes to this project are documented here. The format follows
Keep a Changelog (https://keepachangelog.com/en/1.1.0/) and this project
adheres to Semantic Versioning (https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-31

### Added

- File uploads for automating web forms. `POST /v1/browser/uploads` stores a file (multipart `file` field) in the session upload area and returns a descriptor with an `id`; `GET /v1/browser/uploads` lists stored uploads, `DELETE /v1/browser/uploads/{id}` removes one and `DELETE /v1/browser/uploads` clears them all.
- `POST /v1/browser/tabs/{tab_id}/upload` attaches stored uploads to a matched `<input type=file>` via Playwright `set_input_files`; the JSON body carries `selector` and the list `uploads`.
- New environment variables `FB_UPLOADS`, `FB_UPLOAD_MAX_FILE_MIB` and `FB_UPLOAD_QUOTA_MIB` toggle the per-session upload area and set its per-file cap and total quota in MiB.

### Changed

- All application and deployment environment variables are now prefixed with FB_ (breaking change for .env files).

### Migration from 0.1.0

This release contains a BREAKING configuration change: every application and
deployment environment variable now carries an FB_ prefix. Rename each key in
your existing `.env` by prefixing the previous name with `FB_`. Examples:

- `SUPERADMIN_TOKEN` -> `FB_SUPERADMIN_TOKEN`
- `VM_VCPUS` -> `FB_VM_VCPUS`
- `FIREBROWSE_VERSION` -> `FB_FIREBROWSE_VERSION`

See `.env.example` for the full current list. Guest-internal `GUEST_*` variables
and the Dockerfile build ARGs (`FC_*`, `PLAYWRIGHT_VERSION`) are unchanged.

## [0.1.0] - 2026-12-29

Initial public pre-release.

### Added

- REST API and web console for one isolated Chromium (Firecracker microVM) per user.
- Independent superadmin and per-user bearer tokens; per-user CPU, memory and
network budgets.
- Per-user egress firewall with DENY_CIDRS precedence over ALLOW_PRIVATE_CIDRS.
- Download capture with a bounded, header-sanitising streaming relay.
- OpenAPI plus a browser-only agent schema at /openapi-agent.json.
- Packaging (pyproject.toml), Apache-2.0 licensing, CI, and GHCR image publishing.

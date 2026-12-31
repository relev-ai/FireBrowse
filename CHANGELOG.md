# Changelog

All notable changes to this project are documented here. The format follows
Keep a Changelog (https://keepachangelog.com/en/1.1.0/) and this project
adheres to Semantic Versioning (https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- All application and deployment environment variables are now prefixed with FB_ (breaking change for .env files).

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

# Security Policy

## Reporting a vulnerability

Please report security issues by email to **security@relev.ai** rather than a
public GitHub issue. Include a description, steps to reproduce and, if
possible, a minimal proof of concept. We acknowledge reports within five
business days and aim to ship a fix or mitigation within thirty days for
confirmed issues. Coordinated disclosure timelines are negotiable.

## What FireBrowse is

FireBrowse runs one Chromium browser per user inside its own Firecracker
microVM. It is a multi-tenant control plane: a shared, unprivileged API process
schedules per-user VMs on a privileged runner. Threat modelling assumes the
visited web content is hostile.

## Isolation and privilege model

- **Per-user VM.** Each session runs in a dedicated microVM; one user's tabs,
files and memory are not reachable by another user.
- **Process split.** The API is unprivileged, read-only and runs as a non-root
user with no host devices; it reaches the runner only over a private Unix
socket. The runner is the only privileged component and owns /dev/kvm, TAP
networking and iptables.
- **Network egress.** Guest egress is denied by default. A per-user policy
allows only explicit destinations; FB_DENY_CIDRS always takes precedence over
FB_ALLOW_PRIVATE_CIDRS, and link-local and metadata ranges are always blocked.
- **Downloads.** Files are streamed through a bounded relay that never follows
redirects or decompresses upstream bytes and rewrites Content-Disposition to an
ASCII-safe attachment.

## Hardening the deployment

- Set FB_SUPERADMIN_TOKEN to a long random secret (openssl rand -hex 32).
- Pin FC_RELEASE_SHA256, FC_KERNEL_URL and FC_KERNEL_SHA256 for a reproducible,
supply-chain-verified build.
- Keep the API on loopback or behind TLS; never publish the runner socket.
- Run the API container read_only and drop capabilities as in compose.yaml.

## Supported versions

| Version | Supported |
| ------- | --------- |
| 0.1.x   | Yes       |
| < 0.1   | No        |

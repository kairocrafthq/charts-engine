# Security policy

The User Engine runs on your machine with your market data, so we treat its security problems first.

## Reporting a vulnerability

Report it **privately** through GitHub:
**[Report a vulnerability](https://github.com/kairocrafthq/charts-engine/security/advisories/new)** (this
repository → *Security* → *Report a vulnerability*). Only the maintainers see the report.

Please do not open a public issue, pull request or discussion for a vulnerability before it is fixed.
If you cannot use GitHub's private report, open an issue titled **"Security contact"** with **no details** of the
problem; we will reach out to you and continue privately.

Include what you can: the version (`GET /api/version`, or the image digest), how to reproduce it, what an attacker
gains, and whether it needs the engine's setup token, a signed-in account or access to the machine.

## What happens next

| | Within |
|---|---|
| We confirm we received the report | 3 business days |
| A first assessment (accepted or not, its severity) | 7 days |
| A fix released, critical and high severity | 30 days |
| A fix released, medium and low severity | 90 days, or with the next release |

We keep you informed until it is fixed, publish a GitHub security advisory with the release that fixes it (with a
CVE where one applies) and credit you, unless you prefer not to be named. If a fix takes longer than the times
above, we tell you why and agree on a date with you.

## Supported versions

Only the **latest release** gets security fixes. Update by running the newer release's `install.sh`
([README.md](README.md#install)); the app tells you when a release is out.

## In scope

- this repository's code: the engine, the jsworker, the backtester, `deploy/` (the installer and the compose files)
- the published images (`ghcr.io/kairocrafthq/charts-*`) and the release files
- the build and release workflows (`.github/workflows/`)

Out of scope here: the cloud service (charts.kairocraft.io) — report its problems the same way, they reach the same
people — and the third-party software the engine runs (ClickHouse, Caddy, Tailscale, cloudflared): report those to
their projects, and tell us if the engine's use of them is affected.

## How the engine is checked

See [README.md](README.md#security-and-transparency): the daily scans (Trivy, OSV-Scanner, GuardDog, ClamAV,
CodeQL, Bandit, OpenSSF Scorecard), signed releases with build provenance, reproducible images, and what the
engine connects to.

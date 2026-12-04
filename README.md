<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="resources/logo/maglane-logo-on-dark.svg">
    <img src="resources/logo/maglane-logo-on-light.svg" alt="Maglane logo" width="120">
  </picture>
  <h3>Self-hosted proxy management for you and your team</h3>
</div>

<div align="center">
  <img src="https://img.shields.io/github/license/maglane-io/maglane.svg" alt="license">
  <img src="https://img.shields.io/github/issues/maglane-io/maglane.svg" alt="issues">
  <a href="https://discord.gg/7FWAGXzhkC">
    <img src="https://img.shields.io/badge/Discord-%235865F2.svg?&logo=discord&logoColor=white" alt="discord">
  </a>
  <br>
  <a href="https://maglane.io">
    <img src="https://img.shields.io/badge/Website-maglane.io-0f766e?style=flat-square&logoColor=white" alt="website">
  </a>
  <a href="https://maglane.io/docs/">
    <img src="https://img.shields.io/badge/Docs-maglane.io%2Fdocs-1f2937?style=flat-square&logo=gitbook&logoColor=white" alt="docs">
  </a>
  <br>
  <a href="https://hub.docker.com/r/maglane/backend">
    <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fmaglane-io%2Fmaglane%2Fbadges%2Fdocker-pulls.json&style=flat-square&logo=docker" alt="docker pulls" title="Backend image pulls, including kuuchen/magpie-backend from before the rename">
  </a>
</div>

---

Maglane collects proxies, checks which ones work, and serves them through stable
rotating endpoints. Keep a usable proxy pool for your applications without
manually sorting through stale lists and replacing dead proxies.

Run it on your own infrastructure with Docker Compose, manage it in the web
dashboard, and connect your applications through the API or a rotating proxy.

## Features

- Collects proxies automatically from web sources and supports imports of proxy lists and provider endpoints.
- Can find new proxy sources through a self-hosted SearXNG instance, included as an optional Compose service.
- Continuously checks HTTP, HTTPS, SOCKS4, and/or SOCKS5 proxies, with checker rules for different tags.
- Provides rotating proxy endpoints that select healthy upstream proxies.
- Tracks proxy health, latency, uptime, and reputation.
- Supports tags, search, filters, and exports for provider hostnames, IPv4, and IPv6 proxies.
- Supports shared workspaces with roles and invitations.
- Sends workspace and pool-health alerts by email, Slack, Discord, or webhook.

<img src="resources/screenshots/dashboard.png" alt="Maglane dashboard">

<details>
  <summary>More screenshots</summary>
  <img src="resources/screenshots/proxyList.png" alt="Proxy list">
  <img src="resources/screenshots/proxyDetails.png" alt="Proxy details">
  <img src="resources/screenshots/workspace.png" alt="Workspace allowances">
  <img src="resources/screenshots/alerts.png" alt="Alert destinations">
</details>

## Install

Maglane requires either [Docker Desktop](https://www.docker.com/) or the Docker Engine with
Docker Compose.

### One-command install

macOS/Linux:

```bash
curl -fsSL https://maglane.io/install.sh | bash
```

Windows PowerShell:

```powershell
irm https://maglane.io/install.ps1 | iex
```

The installer asks for a proxy encryption key, creates a `maglane/` deployment
directory, generates the remaining credentials, and starts the stack.

### Clone and run

```bash
git clone https://github.com/maglane-io/maglane.git
cd maglane
cp .env.example .env
```

Edit `.env` and replace the example `PROXY_ENCRYPTION_KEY` and database password.
Then migrate and start:

```bash
docker compose run --rm backend --migrate-only && docker compose up -d
```

To also run the optional SearXNG instance for source discovery, add
`COMPOSE_PROFILES=searxng` to `.env` before starting. See the
[SearXNG plugin guide](https://maglane.io/docs/user-guide/searxng).

Open [http://localhost:5050](http://localhost:5050) and register your first
account. The first registered account becomes the administrator in the default
local configuration.

Keep `PROXY_ENCRYPTION_KEY` unchanged across restarts and upgrades. Existing
encrypted credentials depend on it. Redis queue credentials are plaintext by
default, so keep Redis private. See the [installation guide](https://maglane.io/docs/getting-started/installation)
for configuration and the [deployment guide](https://maglane.io/docs/operations/deployment)
before exposing Maglane on a public server.

## Upgrade

Take a [coordinated backup](https://maglane.io/docs/operations/backup-and-recovery)
of PostgreSQL, Redis, configuration, and keys before upgrading. Keep
`PROXY_ENCRYPTION_KEY` unchanged and update the frontend and backend together.

For an installer-created deployment, run the update command from the parent
directory. It looks for `maglane/` first and then `magpie/`. To select a
specific deployment, set `MAGLANE_INSTALL_DIR`.

macOS/Linux:

```bash
curl -fsSL https://maglane.io/update.sh | bash
```

Windows PowerShell:

```powershell
irm https://maglane.io/update.ps1 | iex
```

For a cloned repository, run this from its root:

```bash
./scripts/update-stack.sh
```

Or in Windows Command Prompt:

```bat
scripts\update-stack.bat
```

The helpers pull updated images, stop the backend, run database migrations, and
restart after the migration succeeds. An existing `magpie/` deployment keeps
its directory, Compose project, and volumes. The updater writes the old
database defaults to `.env` where the corresponding keys are absent. It also
keeps the previous master name for Redis Sentinel if you relied on its old
default. If you pinned a previous image in `.env`, the updater prints how to
switch to the Maglane image.

Stop any additional backend replicas before running the helper and upgrade all
backend instances together. The new backend migrates its Redis key prefix on
startup.

See the [upgrade guide](https://maglane.io/docs/getting-started/updating) for
image versions, production deployments, migration notes, and rollback.

## Documentation

Start with [your first proxy](https://maglane.io/docs/learn/first-proxy), then
use the guides for [rotating proxies](https://maglane.io/docs/user-guide/rotating-proxies),
[checker settings and tag rules](https://maglane.io/docs/user-guide/checker-and-judges),
and [alerts](https://maglane.io/docs/user-guide/alerts). The
[full documentation](https://maglane.io/docs/) also covers the API,
configuration, security, and troubleshooting.

## Repository map

| Repository | Content |
| --- | --- |
| [maglane](https://github.com/maglane-io/maglane) | Docker Compose, installation, updates, and release validation |
| [maglane-backend](https://github.com/maglane-io/maglane-backend) | Go API, checker, scraper, background jobs, and rotating proxy listeners |
| [maglane-frontend](https://github.com/maglane-io/maglane-frontend) | Angular web application |
| [maglane-docs](https://github.com/maglane-io/maglane-docs) | User guides, API reference, and operations documentation |
| [maglane-website](https://github.com/maglane-io/maglane-website) | Public website at maglane.io |

## Community and contributing

Join [Discord](https://discord.gg/7FWAGXzhkC) for discussion or
[open an issue](https://github.com/maglane-io/maglane/issues) to report a bug.

See the [contributing guide](https://maglane.io/docs/contributing/contributing)
for local development and validation.

## License

Maglane is licensed under the GNU Affero General Public License v3.0.
See [LICENSE](LICENSE).

The [AbuseIPDB](https://www.abuseipdb.com/) logo is used with permission.

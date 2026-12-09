#!/bin/sh
# Installs the Premium plan's User Engine with Docker.
#
#   curl -fsSL https://charts.kairocraft.io/install-engine.sh | sh
#
# A VPS with its own name (HTTPS by Let's Encrypt; the name's DNS must point at this machine, ports 80 / 443 open):
#   curl -fsSL https://charts.kairocraft.io/install-engine.sh | ENGINE_DOMAIN=engine.example.com ACME_EMAIL=you@example.com sh
#
# Settings (environment): ENGINE_DIR (default ~/kairocraft-engine), VERSION (latest), ENGINE_DOMAIN, ACME_EMAIL,
# ENGINE_BIND (127.0.0.1; 0.0.0.0 for the local network), ENGINE_PORT (8090), CH_URL / CH_USER / CH_PASSWORD (your own
# ClickHouse instead of the bundled one), INSTALL_DOCKER=1 (install Docker when missing, Linux, as root).
# Running it again keeps .env (and the pairing, the data) and updates the files and the images.
set -eu

BASE="${ENGINE_BASE_URL:-https://charts.kairocraft.io}"
DIR="${ENGINE_DIR:-$HOME/kairocraft-engine}"
VERSION_GIVEN="${VERSION:-}"
VERSION="${VERSION:-latest}"

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# ---- Docker
if ! command -v docker >/dev/null 2>&1; then
  if [ "${INSTALL_DOCKER:-0}" = "1" ] && [ "$(uname -s)" = "Linux" ] && [ "$(id -u)" = "0" ]; then
    say "Installing Docker (get.docker.com)…"
    curl -fsSL https://get.docker.com | sh
  else
    die "Docker is not installed. Install Docker Desktop (Windows, macOS) or Docker Engine (Linux), or run this as root with INSTALL_DOCKER=1."
  fi
fi
docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing (docker compose …)."
docker info >/dev/null 2>&1 || die "Docker is not running, or this user may not use it (add it to the docker group, or use sudo)."

# ---- the files
mkdir -p "$DIR"
cd "$DIR"
for f in docker-compose.yml Caddyfile tailscale-serve.json .env.example; do
  curl -fsSL "$BASE/engine/$f" -o "$f.new" || die "could not download $BASE/engine/$f"
  mv "$f.new" "$f"
done

# ---- .env: made once, kept on updates
rand() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom 2>/dev/null | head -c 32; }
if [ ! -f .env ]; then
  profiles=""
  [ -z "${CH_URL:-}" ] && profiles="clickhouse"
  if [ -n "${ENGINE_DOMAIN:-}" ]; then
    profiles="${profiles:+$profiles,}caddy"
  fi
  {
    echo "# written by install.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ); see .env.example"
    echo "VERSION=$VERSION"
    echo "COMPOSE_PROFILES=$profiles"
    echo "CLOUD_URL=${CLOUD_URL:-https://api.charts.kairocraft.io}"
    echo "ALLOWED_ORIGINS=${ALLOWED_ORIGINS:-https://charts.kairocraft.io}"
    echo "CLOUD_PUBLIC_URL=${CLOUD_PUBLIC_URL:-https://charts.kairocraft.io}"
    echo "CH_URL=${CH_URL:-http://clickhouse:8123}"
    echo "CH_USER=${CH_USER:-engine}"
    echo "CH_PASSWORD=${CH_PASSWORD:-$(rand)}"
    echo "SETUP_TOKEN=$(rand)"
    echo "ENGINE_BIND=${ENGINE_BIND:-127.0.0.1}"
    echo "ENGINE_PORT=${ENGINE_PORT:-8090}"
    [ -n "${ENGINE_DOMAIN:-}" ] && echo "ENGINE_DOMAIN=$ENGINE_DOMAIN"
    [ -n "${ACME_EMAIL:-}" ] && echo "ACME_EMAIL=$ACME_EMAIL"
    [ -n "${IMAGE_PREFIX:-}" ] && echo "IMAGE_PREFIX=$IMAGE_PREFIX"
  } > .env
  chmod 600 .env
  say "Wrote $DIR/.env"
else
  # an update: the requested version only
  if [ -n "$VERSION_GIVEN" ]; then
    sed -i.bak "s/^VERSION=.*/VERSION=$VERSION/" .env && rm -f .env.bak
  fi
  say "Kept $DIR/.env"
fi

# ---- start
say "Starting the User Engine (version $VERSION)…"
if [ "${ENGINE_NO_PULL:-0}" = "1" ]; then UP_PULL="--pull missing"; else docker compose pull -q; UP_PULL=""; fi
# the engine runs as user 10001 since 0.9: an older installation's data volume (made as root) is handed over once
docker compose run --rm --no-deps --user 0 --entrypoint chown engine -R 10001:10001 /data >/dev/null 2>&1 || true
# shellcheck disable=SC2086
docker compose up -d $UP_PULL

port=$(sed -n 's/^ENGINE_PORT=//p' .env); port=${port:-8090}
i=0
until curl -fsS "http://127.0.0.1:$port/api/version" >/dev/null 2>&1; do
  i=$((i + 1)); [ $i -gt 60 ] && die "the engine did not start; see: cd $DIR && docker compose logs engine"
  sleep 2
done

domain=$(sed -n 's/^ENGINE_DOMAIN=//p' .env)
token=$(sed -n 's/^SETUP_TOKEN=//p' .env)
say ""
say "The User Engine is running."
if [ -n "$domain" ]; then
  say "  Setup:    https://$domain/setup?token=$token  (pair it with a code from the app: user menu → User Engine… → Pairing code)"
  say "  Address:  https://$domain  (enter it in the app's User Engine… dialog)"
else
  say "  Setup:    http://localhost:$port/setup?token=$token  (pair it with a code from the app: user menu → User Engine… → Pairing code)"
  say "  Address:  http://localhost:$port  (enter it in the app's User Engine… dialog)"
fi
say "  Update:   cd $DIR && docker compose pull && docker compose up -d   (or run this installer again)"

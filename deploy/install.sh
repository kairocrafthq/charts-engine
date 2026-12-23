#!/bin/sh
# Installs or updates the Premium plan's User Engine with Docker, from its GitHub release.
#
# Recommended: download, check its signature, then run it (README.md "Install"):
#   curl -fsSLO https://github.com/kairocrafthq/charts-engine/releases/latest/download/install.sh
#   gh attestation verify install.sh --repo kairocrafthq/charts-engine
#   sh install.sh
#
# What it does: downloads the files of ITS release (docker-compose.yml with every image pinned by its sha256 digest,
# Caddyfile, …) from the same GitHub release, checks them against the sha256 written into this script when the
# release was made (and their signature when cosign is installed), writes .env once (random passwords, the key of
# stored secrets), starts the engine and prints the setup link. Running it again keeps .env, the pairing and the data.
#
# Settings (environment): ENGINE_DIR (default ~/kairocraft-engine), ENGINE_DOMAIN + ACME_EMAIL (a server with its own
# name: HTTPS by Let's Encrypt), ENGINE_BIND (127.0.0.1; 0.0.0.0 for the local network), ENGINE_PORT (8090),
# CH_URL / CH_USER / CH_PASSWORD (your own ClickHouse instead of the bundled one), ENGINE_LAN_IP (+ ENGINE_LAN_PORT,
# 8443): HTTPS on your local network for the app on your other devices (profile lan-https; asked when a terminal is
# there, off by default). ENGINE_ML=1: the machine learning service (profile ml, its own image with PyTorch's CPU
# build: about 450 MB to download, 1.4 GB on disk); ENGINE_ML=0: off again, its container and image removed.
# ENGINE_ASK=0: never ask.
#
# Everything runs inside main(), called on the last line: a download cut short runs nothing.
set -eu

# written by .github/workflows/images.yml into the release's copy of this file
REPO="@REPO@"
RELEASE="@VERSION@"
BUNDLE_SHA256="@BUNDLE_SHA256@"

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

rand() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom 2>/dev/null | head -c "${1:-32}"; }

# KEY VALUE: the line of .env replaced, or appended
set_env() {
  if grep -q "^$1=" .env; then sed "s|^$1=.*|$1=$2|" .env > .env.new && cat .env.new > .env && rm -f .env.new
  else echo "$1=$2" >> .env; fi
}

# this computer's address on the local network (the route to the internet), empty if not found
lan_ip() {
  ip route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1
  if command -v ipconfig >/dev/null 2>&1; then ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true; fi
}

ipv4() {
  case "$1" in ""|*[!0-9.]*) return 1 ;; esac
  printf '%s\n' "$1" | awk -F. 'NF == 4 && $1 <= 255 && $2 <= 255 && $3 <= 255 && $4 <= 255 && $1 != "" && $4 != "" { ok = 1 } END { exit !ok }'
}

# a question on the terminal (also under curl | sh, whose stdin is this script); no terminal: the default
ask() {
  ( : </dev/tty ) 2>/dev/null || { printf '%s' "$2"; return; }
  printf '%s' "$1" >/dev/tty
  read -r a </dev/tty || a=""
  printf '%s' "${a:-$2}"
}

main() {
  command -v curl >/dev/null 2>&1 || die "curl is missing"
  case "$REPO" in
    @*)   # the repository's copy (not a release's): the release named by VERSION (or the latest), checked against
          # that release's SHA256SUMS only. The release's own install.sh carries the sha256 itself.
      REPO="kairocrafthq/charts-engine"
      RELEASE="${VERSION:-$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" | sed -n 's/.*"tag_name": *"v\{0,1\}\([^"]*\)".*/\1/p' | head -n 1)}"
      RELEASE="${RELEASE#v}"
      [ -n "$RELEASE" ] || die "no release of $REPO found"
      BUNDLE_SHA256=""
      say "Note: this is the repository's copy of the installer; the release's install.sh is pinned and signed."
      ;;
    *)
      if [ -n "${VERSION:-}" ] && [ "${VERSION#v}" != "$RELEASE" ]; then
        die "this installer installs version $RELEASE; for $VERSION download that release's install.sh"
      fi
      ;;
  esac
  DIR="${ENGINE_DIR:-$HOME/kairocraft-engine}"
  URL="https://github.com/$REPO/releases/download/v$RELEASE"
  if [ -n "${ENGINE_RELEASE_URL:-}" ]; then   # a copy of the release's files elsewhere (tests): the sha256 still applies
    URL="$ENGINE_RELEASE_URL"
    say "Note: the release's files from $URL, not GitHub."
  fi
  BUNDLE="kairocraft-engine-$RELEASE.tar.gz"

  # ---- Docker
  command -v docker >/dev/null 2>&1 || die "Docker is not installed. Install Docker Desktop (Windows, macOS) or Docker Engine (Linux: docs.docker.com/engine/install), then run this again."
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing (docker compose …)."
  docker info >/dev/null 2>&1 || die "Docker is not running, or this user may not use it (add it to the docker group, or use sudo)."

  # ---- an engine installed already (the compose project kairocraft-engine): updated where it is. Another folder
  # would get a new .env (new SECRET_KEY, new ClickHouse password) and restart the same project on the same volumes
  # with it: the database would refuse the engine and its stored secrets (the pairing) could not be read.
  here=$(docker ps -a --filter label=com.docker.compose.project=kairocraft-engine \
    --format '{{.Label "com.docker.compose.project.working_dir"}}' 2>/dev/null | sort -u | head -n 1)
  if [ -n "$here" ] && [ "$here" != "$DIR" ]; then
    if [ -n "${ENGINE_DIR:-}" ]; then
      die "the engine is installed in $here, not $DIR: run this again with ENGINE_DIR=$here (or without ENGINE_DIR)"
    elif [ -f "$here/.env" ]; then
      say "The engine is installed in $here: updating it there."
      DIR="$here"
    else
      die "an engine runs from $here, but $here/.env is missing (its passwords and keys): put it back, then run this again"
    fi
  elif [ -z "$here" ] && [ ! -f "$DIR/.env" ] && \
      docker volume ls -q --filter label=com.docker.compose.project=kairocraft-engine 2>/dev/null | grep -q .; then
    die "the data of an earlier engine is here (Docker volumes kairocraft-engine_*), but not its .env in $DIR: run this with ENGINE_DIR set to the folder you installed it in (its .env goes with the data)"
  fi

  [ -n "${ENGINE_DOMAIN:-}" ] && [ -z "${ACME_EMAIL:-}" ] && die "ENGINE_DOMAIN needs ACME_EMAIL (Let's Encrypt's notices about the certificate)"
  command -v tar >/dev/null 2>&1 || die "tar is missing"
  command -v sha256sum >/dev/null 2>&1 || command -v shasum >/dev/null 2>&1 || die "sha256sum (or shasum) is missing"
  umask 077   # .env holds the secrets: never readable by others, also while it is written

  # ---- the release's files, checked
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  trap 'rm -rf "$tmp"; exit 130' INT TERM
  say "Downloading the User Engine $RELEASE from github.com/$REPO …"
  curl -fsSL "$URL/$BUNDLE" -o "$tmp/$BUNDLE" || die "could not download $URL/$BUNDLE"
  if [ -z "$BUNDLE_SHA256" ]; then
    curl -fsSL "$URL/SHA256SUMS" -o "$tmp/SHA256SUMS" || die "could not download $URL/SHA256SUMS"
    BUNDLE_SHA256=$(grep " $BUNDLE\$" "$tmp/SHA256SUMS" | cut -d' ' -f1)
  fi
  got=$(sha256 "$tmp/$BUNDLE")
  [ -n "$BUNDLE_SHA256" ] && [ "$got" = "$BUNDLE_SHA256" ] || die "$BUNDLE: sha256 $got is not the release's ($BUNDLE_SHA256): not installing"
  say "  sha256 checked: $got"
  if command -v cosign >/dev/null 2>&1; then   # the signature of GitHub's build of this release (Sigstore)
    curl -fsSL "$URL/$BUNDLE.sigstore.json" -o "$tmp/sig.json" || die "could not download the signature"
    cosign verify-blob --bundle "$tmp/sig.json" \
      --certificate-identity "https://github.com/$REPO/.github/workflows/images.yml@refs/tags/v$RELEASE" \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com "$tmp/$BUNDLE" >/dev/null 2>&1 \
      || die "$BUNDLE: the signature does not match the release build: not installing"
    say "  signature checked (cosign): built by github.com/$REPO for v$RELEASE"
  fi
  mkdir -p "$DIR"
  tar -xzf "$tmp/$BUNDLE" -C "$tmp"
  for f in docker-compose.yml Caddyfile Caddyfile.lan tailscale-serve.json .env.example LICENSE THIRD-PARTY-NOTICES.md; do
    cp "$tmp/kairocraft-engine/$f" "$DIR/$f"
  done
  cd "$DIR"

  # ---- HTTPS on the local network (optional): ENGINE_LAN_IP, or the answer to a question (default no)
  lan="${ENGINE_LAN_IP:-}"
  had=$( [ -f .env ] && sed -n 's/^ENGINE_LAN_IP=//p' .env | head -n 1 || true)
  if [ -z "$lan" ] && [ -z "$had" ] && [ -z "${ENGINE_DOMAIN:-}" ] && [ "${ENGINE_ASK:-1}" != "0" ]; then
    case $(ask "Will you open the app on another device of your network (not this computer)? [y/N] " n) in
      y|Y|yes|YES|Yes)
        found=$(lan_ip | head -n 1)
        lan=$(ask "This computer's address on your network [${found:-none found}]: " "$found")
        [ -n "$lan" ] || die "no address: run again with ENGINE_LAN_IP=<this computer's address>"
        ;;
    esac
  fi
  [ -z "$lan" ] || ipv4 "$lan" || die "ENGINE_LAN_IP: $lan is not an IPv4 address (e.g. 192.168.1.50)"

  # ---- .env: made once, kept on updates
  if [ ! -f .env ]; then
    profiles=""
    [ -z "${CH_URL:-}" ] && profiles="clickhouse"
    [ -n "${ENGINE_DOMAIN:-}" ] && profiles="${profiles:+$profiles,}caddy"
    {
      echo "# written by install.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ); see .env.example"
      echo "VERSION=$RELEASE"
      echo "COMPOSE_PROFILES=$profiles"
      echo "CLOUD_URL=${CLOUD_URL:-https://charts.kairocraft.io}"
      echo "ALLOWED_ORIGINS=${ALLOWED_ORIGINS:-https://charts.kairocraft.io}"
      echo "CLOUD_PUBLIC_URL=${CLOUD_PUBLIC_URL:-https://charts.kairocraft.io}"
      echo "CH_URL=${CH_URL:-http://clickhouse:8123}"
      echo "CH_USER=${CH_USER:-engine}"
      echo "CH_PASSWORD=${CH_PASSWORD:-$(rand)}"
      echo "SETUP_TOKEN=$(rand)"
      echo "# encrypts the stored passwords and API keys; kept here, outside the engine's data volume"
      echo "SECRET_KEY=$(rand 64)"
      echo "ENGINE_BIND=${ENGINE_BIND:-127.0.0.1}"
      echo "ENGINE_PORT=${ENGINE_PORT:-8090}"
      [ -n "${ENGINE_DOMAIN:-}" ] && echo "ENGINE_DOMAIN=$ENGINE_DOMAIN" && echo "TRUST_PROXY=1"
      [ -n "${ACME_EMAIL:-}" ] && echo "ACME_EMAIL=$ACME_EMAIL"
      true
    } > .env
    chmod 600 .env
    say "Wrote $DIR/.env"
  else
    sed "s/^VERSION=.*/VERSION=$RELEASE/" .env > .env.new && cat .env.new > .env && rm -f .env.new
    grep -q '^SETUP_TOKEN=.' .env || echo "SETUP_TOKEN=$(rand)" >> .env   # pairing always needs one now
    if ! grep -q '^SECRET_KEY=.' .env; then
      # an older engine kept the key in its data volume: it moves here (the engine re-encrypts and deletes the old)
      old=$(docker compose run --rm --no-deps --user 0 --entrypoint cat engine /data/secret.key 2>/dev/null | tr -d '\r\n' || true)
      { echo "# encrypts the stored passwords and API keys; kept here, outside the engine's data volume"
        echo "SECRET_KEY=${old:-$(rand 64)}"; } >> .env
      say "Added SECRET_KEY to $DIR/.env${old:+ (moved from the data volume)}"
    fi
    say "Kept $DIR/.env"
  fi
  if [ -n "$lan" ]; then   # on: the profile, the address, the client's address from Caddy's X-Forwarded-For
    set_env ENGINE_LAN_IP "$lan"
    [ -n "${ENGINE_LAN_PORT:-}" ] && set_env ENGINE_LAN_PORT "$ENGINE_LAN_PORT"
    set_env TRUST_PROXY 1
    cur=$(sed -n 's/^COMPOSE_PROFILES=//p' .env)
    case ",$cur," in *,lan-https,*) ;; *) set_env COMPOSE_PROFILES "${cur:+$cur,}lan-https" ;; esac
    say "HTTPS on your network: on, at $lan"
  fi

  # ---- machine learning (optional): ENGINE_ML=1 on, ENGINE_ML=0 off (unset: as it was)
  cur=$(sed -n 's/^COMPOSE_PROFILES=//p' .env)
  case "${ENGINE_ML:-}" in
    1|y|yes)
      case ",$cur," in *,ml,*) ;; *) set_env COMPOSE_PROFILES "${cur:+$cur,}ml" ;; esac
      say "Machine learning: on (its image is about 450 MB to download, 1.4 GB on disk)"
      ;;
    0|n|no)
      img=$(docker compose images -q ml 2>/dev/null || true)   # while the profile is still on
      docker compose rm -sf ml >/dev/null 2>&1 || true
      for i in $img; do docker image rm "$i" >/dev/null 2>&1 || true; done
      set_env COMPOSE_PROFILES "$(printf '%s' ",$cur," | sed 's/,ml,/,/g; s/^,//; s/,$//')"
      say "Machine learning: off (its container and image removed; your trained models stay in the volume)"
      ;;
  esac

  # ---- start
  say "Starting the User Engine $RELEASE…"
  if [ "${ENGINE_NO_PULL:-0}" != "1" ]; then docker compose pull -q; fi   # ENGINE_NO_PULL=1: images already here (tests)
  # the engine runs as user 10001 since 2026-12: an older installation's data volume (made as root) is handed over once
  docker compose run --rm --no-deps --user 0 --entrypoint chown engine -R 10001:10001 /data >/dev/null 2>&1 || true
  docker compose up -d   # pulls only what is missing

  port=$(sed -n 's/^ENGINE_PORT=//p' .env); port=${port:-8090}
  i=0
  until curl -fsS "http://127.0.0.1:$port/api/version" >/dev/null 2>&1; do
    i=$((i + 1)); [ $i -gt 60 ] && die "the engine did not start; see: cd $DIR && docker compose logs engine"
    sleep 2
  done

  domain=$(sed -n 's/^ENGINE_DOMAIN=//p' .env)
  token=$(sed -n 's/^SETUP_TOKEN=//p' .env)
  lan=""
  case ",$(sed -n 's/^COMPOSE_PROFILES=//p' .env)," in *,lan-https,*) lan=$(sed -n 's/^ENGINE_LAN_IP=//p' .env) ;; esac
  lport=$(sed -n 's/^ENGINE_LAN_PORT=//p' .env); lport=${lport:-8443}
  if [ -n "$lan" ]; then   # the root certificate of its authority, for the other devices
    i=0
    until docker compose cp caddy-lan:/data/caddy/pki/authorities/local/root.crt ./kairocraft-engine-root.crt >/dev/null 2>&1; do
      i=$((i + 1)); [ $i -gt 30 ] && die "HTTPS on your network did not start; see: cd $DIR && docker compose logs caddy-lan"
      sleep 2
    done
    chmod 644 kairocraft-engine-root.crt
    curl -fsS --cacert kairocraft-engine-root.crt "https://$lan:$lport/api/version" >/dev/null 2>&1 \
      || say "Note: https://$lan:$lport does not answer from this computer yet; see: docker compose logs caddy-lan"
  fi
  say ""
  say "The User Engine $RELEASE is running."
  if [ -n "$lan" ]; then
    say "  Setup:    https://$lan:$lport/setup?token=$token  (pair it with a code from the app: user menu → User Engine… → Pairing code)"
    say "  Address:  https://$lan:$lport  (enter it in the app's User Engine… dialog, on any device of your network)"
    say "  Root certificate: $DIR/kairocraft-engine-root.crt  install it on every device that opens the app"
    say "            (README.md \"An engine on another computer of your network\"); without it the app cannot reach the engine"
    say "            The engine's page has the steps for each device: https://$lan:$lport/setup#devices"
    if command -v openssl >/dev/null 2>&1; then   # to compare with the one the engine's page shows
      say "            $(openssl x509 -noout -fingerprint -sha256 -in kairocraft-engine-root.crt 2>/dev/null)"
    fi
    say "  On this computer also: http://localhost:$port"
  elif [ -n "$domain" ]; then
    say "  Setup:    https://$domain/setup?token=$token  (pair it with a code from the app: user menu → User Engine… → Pairing code)"
    say "  Address:  https://$domain  (enter it in the app's User Engine… dialog)"
  else
    say "  Setup:    http://localhost:$port/setup?token=$token  (pair it with a code from the app: user menu → User Engine… → Pairing code)"
    say "  Address:  http://localhost:$port  (enter it in the app's User Engine… dialog)"
  fi
  say "  Update:   download and run the newer release's install.sh (README.md)"
  case ",$(sed -n 's/^COMPOSE_PROFILES=//p' .env)," in
    *,ml,*) say "  Machine learning: on (ENGINE_ML=0 sh install.sh turns it off)" ;;
    *) say "  Machine learning (optional, Premium): ENGINE_ML=1 sh install.sh  (about 450 MB to download, 1.4 GB on disk)" ;;
  esac
}

main "$@"

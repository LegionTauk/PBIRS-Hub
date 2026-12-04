#!/usr/bin/env bash
# Install / upgrade PBIRS Hub.  Run: bash install.sh
#
# Images are built here from build/: base images (ubuntu, nginx), apt and pip packages
# are downloaded from the internet or through a proxy.
#   Proxy:               HTTPS_PROXY=http://proxy:3128 bash install.sh
#   TLS-intercepting proxy: put its CA into certs/ and run APT_HTTPS=1 bash install.sh
#   Extra build options: DOCKER_BUILD_OPTS="--network host" bash install.sh
set -euo pipefail
cd "$(dirname "$0")"
VERSION=0.8.0

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n\033[31mError: %s\033[0m\n' "$*" >&2; exit 1; }

command -v docker >/dev/null || die "docker not found"
docker compose version >/dev/null 2>&1 || die "Docker Compose v2 (docker compose) is required"

say "1/4 Checking settings"
gen() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "${1:-32}"; }
setenv() {  # add a key to .env if it is missing or empty
  local key=$1 value=$2
  if grep -Eq "^${key}=.+" .env; then return 1; fi
  if grep -Eq "^${key}=" .env; then sed -i "s|^${key}=.*|${key}=${value}|" .env; else printf '%s=%s\n' "$key" "$value" >> .env; fi
}
if [ ! -f .env ]; then
  cp .env.example .env
  echo "  created .env"
fi
chmod 600 .env
setenv POSTGRES_PASSWORD "$(gen 32)" && echo "  generated POSTGRES_PASSWORD" || true
setenv HUB_SECRET_KEY "$(gen 48)" && echo "  generated HUB_SECRET_KEY (keep .env somewhere safe)" || true
ls certs/*.crt certs/*.pem >/dev/null 2>&1 || echo "  ! No corporate CA in certs/. If LDAPS/Keycloak/PBIRS use internal certificates, put it there (takes effect after docker compose restart)."

say "2/4 Building images pbirs-hub-api and pbirs-hub-web $VERSION"
read -r -a OPTS <<< "${DOCKER_BUILD_OPTS:-}"
for v in HTTPS_PROXY https_proxy HTTP_PROXY http_proxy NO_PROXY no_proxy; do
  [ -n "${!v:-}" ] && OPTS+=(--build-arg "$v=${!v}")
done
# CA for the build: host system roots + corporate ones from certs/ (not copied into the image)
BUILD_CA=$(mktemp)
trap 'rm -f "$BUILD_CA"' EXIT
[ -f /etc/ssl/certs/ca-certificates.crt ] && cat /etc/ssl/certs/ca-certificates.crt >> "$BUILD_CA"
for f in certs/*.crt certs/*.pem; do [ -f "$f" ] && { cat "$f"; echo; } >> "$BUILD_CA"; done
SECRET=()
[ -s "$BUILD_CA" ] && SECRET=(--secret "id=buildca,src=$BUILD_CA")
DOCKER_BUILDKIT=1 docker build "${OPTS[@]}" "${SECRET[@]}" --build-arg APT_HTTPS="${APT_HTTPS:-0}" \
  -t pbirs-hub-api:$VERSION build/api
DOCKER_BUILDKIT=1 docker build "${OPTS[@]}" -t pbirs-hub-web:$VERSION build/web

say "3/4 Pulling postgres and redis, starting"
docker compose pull db redis || echo "  ! Could not pull postgres/redis, trying to start with local images"
docker compose up -d

say "4/4 Waiting for the API"
state=starting
for i in $(seq 1 60); do
  state=$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q api)" 2>/dev/null || echo starting)
  [ "$state" = healthy ] && break
  sleep 2
done
[ "$state" = healthy ] || { docker compose logs --tail 50 api; die "API did not start, see the log above"; }

docker compose ps
# First administrator: created only if the database has none. The password is printed once
# and not stored anywhere (not in .env, not in logs).
ADMIN_INFO=$(docker compose exec -T api python -m app.manage bootstrap-admin 2>/dev/null || true)
URL=http://${HUB_BIND:-127.0.0.1}:${HUB_PORT:-8080}
cat <<TXT

Done. Web UI: $URL (publish it to users through a TLS proxy, see README.md).

First sign-in as the local administrator ($URL/login?local=1):
$ADMIN_INFO

Everything else is configured in the web UI, under Settings: Active Directory, Keycloak, Power BI Report Server,
SQL ReportServer, alerts, LLM. Each section has a button that checks the connection.

Useful commands:
  forgot the password:  docker compose exec api python -m app.manage set-password admin
  broke sign-in settings: docker compose exec api python -m app.manage identity-reset
  PBIRS agent token:    docker compose exec api python -m app.manage agent-token <server name>
  collector logs:       docker compose logs -f worker
TXT
if grep -Eq '^COOKIE_SECURE=true' .env; then
  echo "Note: COOKIE_SECURE=true, sign-in works only over https:// (or http://localhost)."
  echo "If you open http://server:port without a TLS proxy, set COOKIE_SECURE=false in .env and run docker compose up -d."
fi

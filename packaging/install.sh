#!/usr/bin/env bash
# Установка / обновление PBIRS Hub.  Запуск: bash install.sh
#
# Образы собираются здесь же из build/: базовые образы (ubuntu, nginx), пакеты apt и pip
# скачиваются из интернета или через прокси.
#   Прокси:              HTTPS_PROXY=http://proxy:3128 bash install.sh
#   Прокси с подменой TLS: положите его CA в certs/ и APT_HTTPS=1 bash install.sh
#   Свои опции сборки:   DOCKER_BUILD_OPTS="--network host" bash install.sh
set -euo pipefail
cd "$(dirname "$0")"
VERSION=0.8.0

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n\033[31mОшибка: %s\033[0m\n' "$*" >&2; exit 1; }

command -v docker >/dev/null || die "не найден docker"
docker compose version >/dev/null 2>&1 || die "нужен Docker Compose v2 (docker compose)"

say "1/4 Проверяю настройки"
gen() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "${1:-32}"; }
setenv() {  # добавить ключ в .env, если его там нет или он пустой
  local key=$1 value=$2
  if grep -Eq "^${key}=.+" .env; then return 1; fi
  if grep -Eq "^${key}=" .env; then sed -i "s|^${key}=.*|${key}=${value}|" .env; else printf '%s=%s\n' "$key" "$value" >> .env; fi
}
if [ ! -f .env ]; then
  cp .env.example .env
  echo "  создан .env"
fi
chmod 600 .env
setenv POSTGRES_PASSWORD "$(gen 32)" && echo "  сгенерирован POSTGRES_PASSWORD" || true
setenv HUB_SECRET_KEY "$(gen 48)" && echo "  сгенерирован HUB_SECRET_KEY (сохраните .env в надёжном месте)" || true
ls certs/*.crt certs/*.pem >/dev/null 2>&1 || echo "  ! В certs/ нет корпоративного CA. Если LDAPS/Keycloak/PBIRS на внутренних сертификатах — положите его туда (действует после docker compose restart)."

say "2/4 Собираю образы pbirs-hub-api и pbirs-hub-web $VERSION"
read -r -a OPTS <<< "${DOCKER_BUILD_OPTS:-}"
for v in HTTPS_PROXY https_proxy HTTP_PROXY http_proxy NO_PROXY no_proxy; do
  [ -n "${!v:-}" ] && OPTS+=(--build-arg "$v=${!v}")
done
# CA для сборки: системные корни хоста + корпоративные из certs/ (в образ не попадает)
BUILD_CA=$(mktemp)
trap 'rm -f "$BUILD_CA"' EXIT
[ -f /etc/ssl/certs/ca-certificates.crt ] && cat /etc/ssl/certs/ca-certificates.crt >> "$BUILD_CA"
for f in certs/*.crt certs/*.pem; do [ -f "$f" ] && { cat "$f"; echo; } >> "$BUILD_CA"; done
SECRET=()
[ -s "$BUILD_CA" ] && SECRET=(--secret "id=buildca,src=$BUILD_CA")
DOCKER_BUILDKIT=1 docker build "${OPTS[@]}" "${SECRET[@]}" --build-arg APT_HTTPS="${APT_HTTPS:-0}" \
  -t pbirs-hub-api:$VERSION build/api
DOCKER_BUILDKIT=1 docker build "${OPTS[@]}" -t pbirs-hub-web:$VERSION build/web

say "3/4 Скачиваю postgres и redis, запускаю"
docker compose pull db redis || echo "  ! Не удалось скачать postgres/redis — пробую запуск с локальными образами"
docker compose up -d

say "4/4 Жду готовности API"
state=starting
for i in $(seq 1 60); do
  state=$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q api)" 2>/dev/null || echo starting)
  [ "$state" = healthy ] && break
  sleep 2
done
[ "$state" = healthy ] || { docker compose logs --tail 50 api; die "API не поднялся, см. журнал выше"; }

docker compose ps
# Первый администратор: создаётся, только если в базе нет ни одного. Пароль печатается один раз
# и нигде не сохраняется (ни в .env, ни в журналах).
ADMIN_INFO=$(docker compose exec -T api python -m app.manage bootstrap-admin 2>/dev/null || true)
URL=http://${HUB_BIND:-127.0.0.1}:${HUB_PORT:-8080}
cat <<TXT

Готово. Веб-интерфейс: $URL (для пользователей опубликуйте через TLS-прокси, см. README.md).

Первый вход — локальный администратор ($URL/login?local=1):
$ADMIN_INFO

Дальше всё настраивается в веб-интерфейсе, раздел «Настройки»: Active Directory, Keycloak, Power BI Report Server,
SQL ReportServer, оповещения, LLM. У каждого раздела есть кнопка проверки подключения.

Полезное:
  забыли пароль:        docker compose exec api python -m app.manage set-password admin
  сломали настройки входа: docker compose exec api python -m app.manage identity-reset
  токен агента PBIRS:   docker compose exec api python -m app.manage agent-token <имя сервера>
  журнал сборщиков:     docker compose logs -f worker
TXT
if grep -Eq '^COOKIE_SECURE=true' .env; then
  echo "Внимание: COOKIE_SECURE=true — вход работает только по https:// (или http://localhost)."
  echo "Если открываете по http://сервер:порт без TLS-прокси, поставьте COOKIE_SECURE=false в .env и выполните docker compose up -d."
fi

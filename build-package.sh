#!/usr/bin/env bash
# Builds the lightweight deployment package (no images, under 1 MB):
#   API sources + the built frontend + compose + install.sh.
# Images are built on the server from downloaded base images; postgres and redis are pulled there too.
set -euo pipefail
cd "$(dirname "$0")"
VERSION=${VERSION:-0.8.0}
OUT=dist/pbirs-hub-deploy

(cd frontend && npm ci --no-audit --no-fund && npm run build)

rm -rf dist && mkdir -p $OUT/{certs,secrets,build/api,build/web}
cp packaging/docker-compose.yml packaging/install.sh packaging/README.md $OUT/
cp .env.example $OUT/.env.example
cp deploy/env.full.example $OUT/env.full.example
cp docs/AUTH.md $OUT/AUTH.md
cp docs/AUTH.ru.md $OUT/AUTH.ru.md
cp packaging/README.ru.md $OUT/README.ru.md
cp docs/SQL_SERVER.md $OUT/SQL_SERVER.md
cp docs/SQL_SERVER.en.md $OUT/SQL_SERVER.en.md
cp deploy/krb5.conf $OUT/krb5.conf
cp deploy/Caddyfile $OUT/Caddyfile.example
cp deploy/certs/README.txt $OUT/certs/
cp deploy/secrets/README.txt $OUT/secrets/
sed -i "s/^VERSION=.*/VERSION=$VERSION/" $OUT/install.sh
chmod +x $OUT/install.sh

cp backend/Dockerfile backend/docker-entrypoint.sh backend/requirements.txt $OUT/build/api/
cp -r backend/app $OUT/build/api/app
find $OUT/build/api -name __pycache__ -prune -exec rm -rf {} +
cp packaging/web/Dockerfile frontend/nginx.conf $OUT/build/web/
cp -r frontend/dist $OUT/build/web/html

tar -C dist -czf dist/pbirs-hub-deploy-$VERSION.tar.gz pbirs-hub-deploy
ls -la dist/pbirs-hub-deploy-$VERSION.tar.gz

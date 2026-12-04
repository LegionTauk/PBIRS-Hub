#!/bin/sh
# Adds corporate CAs from /certs (*.crt, *.pem) to the system ones and runs the command.
set -e
BUNDLE=/tmp/ca-bundle.pem
cat /etc/ssl/certs/ca-certificates.crt > "$BUNDLE"
for f in /certs/*.crt /certs/*.pem; do
  [ -f "$f" ] && { cat "$f"; echo; } >> "$BUNDLE"
done
export SSL_CERT_FILE="$BUNDLE" REQUESTS_CA_BUNDLE="$BUNDLE"
exec "$@"

#!/bin/sh
# Pick the certificate: Let's Encrypt if issued, otherwise a self-signed one so nginx can
# start and answer the ACME challenge. Re-checked every 6 h (picks up renewals), then reload.
set -eu
: "${PUBLIC_HOST:?PUBLIC_HOST is not set}"
LE="/etc/letsencrypt/live/${PUBLIC_HOST}"
SELF=/etc/nginx/selfsigned
mkdir -p /etc/nginx/certs "$SELF" /var/www/certbot

pick_cert() {
  if [ -s "$LE/fullchain.pem" ] && [ -s "$LE/privkey.pem" ]; then
    ln -sf "$LE/fullchain.pem" /etc/nginx/certs/fullchain.pem
    ln -sf "$LE/privkey.pem" /etc/nginx/certs/privkey.pem
  else
    if [ ! -s "$SELF/fullchain.pem" ]; then
      openssl req -x509 -nodes -newkey rsa:2048 -days 30 -subj "/CN=${PUBLIC_HOST}" \
        -keyout "$SELF/privkey.pem" -out "$SELF/fullchain.pem" >/dev/null 2>&1
    fi
    ln -sf "$SELF/fullchain.pem" /etc/nginx/certs/fullchain.pem
    ln -sf "$SELF/privkey.pem" /etc/nginx/certs/privkey.pem
  fi
}

pick_cert
# the stock entrypoint renders /etc/nginx/templates/*.template with envsubst
(
  while :; do
    sleep 6h
    pick_cert
    nginx -s reload || true
  done
) &
exec /docker-entrypoint.sh nginx -g 'daemon off;'

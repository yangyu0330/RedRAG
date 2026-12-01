#!/bin/sh
# One dedicated approved public IPv4, free ACME HTTP-01, pinned Certbot >=5.4.
set -eu
test "$(id -u)" = 0
ROOT=/opt/redrag-m5
IP="$1"
python3 -c 'import ipaddress,sys; v=ipaddress.ip_address(sys.argv[1]); assert v.version==4 and v.is_global' "$IP"
mkdir -m 700 "$ROOT/letsencrypt"
docker run -d --rm --name redrag-m5-acme --network host \
  -v "$ROOT/bootstrap.Caddyfile:/etc/caddy/Caddyfile:ro" -v "$ROOT/acme:/acme:ro" \
  caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
trap 'docker stop redrag-m5-acme >/dev/null 2>&1 || true' EXIT
docker run --rm --network host \
  -v "$ROOT/acme:/acme" -v "$ROOT/letsencrypt:/etc/letsencrypt" \
  certbot/certbot@sha256:c5698da859429ccee0fcc299a8000368198222d1f9e789ab6e388b491e8ce06d \
  certonly --webroot --webroot-path /acme --ip-address "$IP" --preferred-profile shortlived \
  --cert-name redrag-m5 --key-type ecdsa --register-unsafely-without-email --agree-tos --non-interactive
cp -L "$ROOT/letsencrypt/live/redrag-m5/fullchain.pem" "$ROOT/certificates/fullchain.pem"
cp -L "$ROOT/letsencrypt/live/redrag-m5/privkey.pem" "$ROOT/certificates/privkey.pem"
chmod 400 "$ROOT/certificates/privkey.pem"
printf '%s\n' 'IP certificate installed; validate from an ordinary public trust store before acceptance.'

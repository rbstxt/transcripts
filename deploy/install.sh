#!/bin/sh
# Run on the server as root, from the directory containing the uploaded repo (./app) and index (./data).
# Idempotent. Secrets live in /etc/transcripts/{env,tunnel-token} and are never part of the repo.
set -eu
SRC=${1:-/srv/transcripts}
id transcripts >/dev/null 2>&1 || useradd --system --home-dir /srv/transcripts --shell /usr/sbin/nologin transcripts
install -d -o root -g root -m 0755 /srv/transcripts /srv/transcripts/app /srv/transcripts/data
install -d -o root -g transcripts -m 0750 /etc/transcripts
chown -R root:root /srv/transcripts/app && chmod -R a+rX,go-w /srv/transcripts/app
chown root:transcripts /srv/transcripts/data/transcripts.db && chmod 0640 /srv/transcripts/data/transcripts.db

if [ ! -f /etc/transcripts/env ]; then
  umask 077
  cat > /etc/transcripts/env <<EOF
TURNSTILE_SITEKEY=
TURNSTILE_SECRET=
TV_SESSION_KEY=$(openssl rand -hex 32)
EOF
  chown root:transcripts /etc/transcripts/env && chmod 0640 /etc/transcripts/env
  echo "edit /etc/transcripts/env (Turnstile keys) and put the tunnel token in /etc/transcripts/tunnel-token"
fi

install -m 0644 "$SRC/app/deploy/transcripts.service" /etc/systemd/system/transcripts.service
install -m 0644 "$SRC/app/deploy/transcripts-tunnel.service" /etc/systemd/system/transcripts-tunnel.service
install -m 0644 "$SRC/app/deploy/nginx-transcripts.conf" /etc/nginx/sites-available/transcripts.conf
ln -sf /etc/nginx/sites-available/transcripts.conf /etc/nginx/sites-enabled/transcripts.conf
nginx -t
systemctl daemon-reload
systemctl reload nginx
systemctl enable --now transcripts.service
[ -s /etc/transcripts/tunnel-token ] && systemctl enable --now transcripts-tunnel.service || echo "tunnel token missing; tunnel not started"
systemctl --no-pager --lines=5 status transcripts.service || true

#!/usr/bin/env bash
# Sauvegarde nocturne : copie de la base (à chaud, sans arrêt) puis restic vers
#  1) le disque USB de sauvegarde s'il est branché,
#  2) Cloudflare R2 (hors de la maison) si internet répond.
# Réglages dans /etc/sauvegarde-atelier.env :
#   RESTIC_PASSWORD=...                    (à garder aussi hors du Pi !)
#   DISQUE_USB=/media/sauvegarde           (point de montage du disque)
#   R2_REPO=s3:https://<compte>.r2.cloudflarestorage.com/atelier-sauvegarde
#   AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=...   (jeton R2 limité à ce bucket)
#   PING_URL=https://hc-ping.com/<uuid>    (alerte si la sauvegarde n'a pas tourné)
set -uo pipefail
set -a; . /etc/sauvegarde-atelier.env; set +a
DATA=/srv/atelier
ok=1

sqlite3 "$DATA/catalogue.sqlite" ".backup '$DATA/catalogue-sauvegarde.sqlite'" || ok=0
CIBLES=("$DATA/archives" "$DATA/web" "$DATA/catalogue-sauvegarde.sqlite")
[ -d /srv/sauvegarde-site/bases ] && CIBLES+=("/srv/sauvegarde-site")   # sauvegarde du site (sauvegarde-site.py)

if [ -n "${DISQUE_USB:-}" ] && mountpoint -q "$DISQUE_USB"; then
  restic -r "$DISQUE_USB/restic" snapshots >/dev/null 2>&1 || restic -r "$DISQUE_USB/restic" init
  restic -r "$DISQUE_USB/restic" backup "${CIBLES[@]}" --tag nuit || ok=0
  restic -r "$DISQUE_USB/restic" forget --keep-daily 14 --keep-monthly 24 --prune || true
else
  echo "Disque USB absent"; ok=0
fi

if [ -n "${R2_REPO:-}" ] && curl -s --max-time 10 https://1.1.1.1 >/dev/null; then
  restic -r "$R2_REPO" snapshots >/dev/null 2>&1 || restic -r "$R2_REPO" init
  restic -r "$R2_REPO" backup "${CIBLES[@]}" --tag nuit || ok=0
  restic -r "$R2_REPO" forget --keep-daily 7 --keep-monthly 24 --prune || true
fi

[ -n "${PING_URL:-}" ] && curl -fsS --max-time 10 "$PING_URL$([ $ok = 1 ] || echo /fail)" >/dev/null || true

#!/usr/bin/env bash
# Copie les œuvres validées vers le Drive commun, toutes les 10 minutes (cron).
# Chaque œuvre arrive dans son dossier : original, parties, versions web et fiche.json.
# Rien n'est jamais effacé côté Drive (rclone copy, pas sync).
# Réglage dans /etc/sauvegarde-atelier.env :  DRIVE_DEST="drive:Atelier Cécile/Scans"
# (remote « drive » créé une fois avec : sudo -u atelier rclone config)
set -uo pipefail
set -a; . /etc/sauvegarde-atelier.env; set +a
[ -n "${DRIVE_DEST:-}" ] || exit 0
exec 9>/tmp/envoi-drive.lock
flock -n 9 || exit 0   # un envoi déjà en cours
curl -s --max-time 10 https://www.google.com >/dev/null || exit 0   # pas d'internet : on réessaiera
rclone copy /srv/atelier/archives "$DRIVE_DEST" --exclude "*.tmp*" --transfers 2 --log-level NOTICE

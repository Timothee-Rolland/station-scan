#!/usr/bin/env bash
# Copie les œuvres validées vers le Drive commun, toutes les 10 minutes (cron).
# Chaque œuvre arrive dans son dossier « Série/Titre (code) » : original, parties, versions web, fiche.json.
# Rien n'est jamais effacé côté Drive (rclone copy, pas sync). Quand une fiche corrigée change la série
# ou le titre, le Pi déplace le dossier et le note dans drive-deplacements.tsv : on refait le même
# déplacement sur le Drive avant la copie, pour ne pas y laisser l'œuvre en double.
# Réglage dans /etc/sauvegarde-atelier.env :  DRIVE_DEST="drive:Atelier Cécile/Scans"
# (remote « drive » créé une fois avec : sudo -u atelier rclone config)
set -uo pipefail
set -a; . /etc/sauvegarde-atelier.env; set +a
[ -n "${DRIVE_DEST:-}" ] || exit 0
DATA=/srv/atelier
exec 9>/tmp/envoi-drive.lock
flock -n 9 || exit 0   # un envoi déjà en cours
curl -s --max-time 10 https://www.google.com >/dev/null || exit 0   # pas d'internet : on réessaiera

DEPL="$DATA/drive-deplacements.tsv"
if [ -s "$DEPL" ]; then
  mv "$DEPL" "$DEPL.encours"
  while IFS=$'\t' read -r ancien nouveau; do
    [ -n "$ancien" ] && [ -n "$nouveau" ] || continue
    if rclone lsf "$DRIVE_DEST/$ancien" --max-depth 1 >/dev/null 2>&1; then
      rclone move "$DRIVE_DEST/$ancien" "$DRIVE_DEST/$nouveau" --delete-empty-src-dirs --log-level NOTICE \
        || printf '%s\t%s\n' "$ancien" "$nouveau" >> "$DEPL"   # échec : on réessaiera
      rclone rmdir "$DRIVE_DEST/$ancien" 2>/dev/null || true
    fi
  done < "$DEPL.encours"
  rm -f "$DEPL.encours"
fi

rclone copy "$DATA/archives" "$DRIVE_DEST" --exclude "*.tmp*" --exclude ".en-cours-*/**" --transfers 2 --log-level NOTICE

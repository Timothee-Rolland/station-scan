#!/usr/bin/env bash
# Mise à jour à distance (via Tailscale) : ssh atelier 'sudo /opt/station-scan/depot/deploy/mettre-a-jour.sh'
# Attend la fin d'un scan, sauvegarde la base, met à jour, vérifie, revient en arrière si besoin.
set -euo pipefail
DEPOT=/opt/station-scan/depot
DB=/srv/atelier/catalogue.sqlite

for i in $(seq 60); do
  n=$(sqlite3 "$DB" "SELECT COUNT(*) FROM parties WHERE etat='scan'")
  [ "$n" = 0 ] && break; echo "Scan en cours, j'attends…"; sleep 10
done

sqlite3 "$DB" ".backup '/srv/atelier/catalogue-avant-maj.sqlite'"
cd "$DEPOT"
G="sudo -u atelier git"
ancien=$($G rev-parse HEAD)
$G pull --ff-only
sudo -u atelier /opt/station-scan/venv/bin/pip install -q -r requirements.txt
systemctl restart station-scan

for i in $(seq 20); do
  if curl -fs http://localhost/api/sante >/dev/null; then echo "Mise à jour OK ($($G rev-parse --short HEAD))"; exit 0; fi
  sleep 1
done

echo "L'application ne répond pas : retour à la version précédente"
$G checkout -q "$ancien"
systemctl restart station-scan
exit 1

#!/usr/bin/env bash
# « Je suis vivant » toutes les 5 minutes vers healthchecks.io (gratuit), qui envoie un e-mail
# à Timothée si les signaux s'arrêtent (Pi éteint, internet coupé) ou signalent un problème.
# Réglage dans /etc/sauvegarde-atelier.env :  PING_VIE=https://hc-ping.com/<uuid>
set -uo pipefail
set -a; . /etc/sauvegarde-atelier.env; set +a
[ -n "${PING_VIE:-}" ] || exit 0
probleme=""
curl -fs --max-time 10 http://localhost/api/sante >/dev/null || probleme="l'application ne répond pas"
libre=$(df --output=pcent /srv/atelier | tail -1 | tr -dc '0-9')
[ "${libre:-0}" -ge 90 ] && probleme="${probleme:+$probleme, }disque plein à ${libre} %"
if [ -n "$probleme" ]; then
  curl -fsS --max-time 10 --data-raw "$probleme" "$PING_VIE/fail" >/dev/null
else
  curl -fsS --max-time 10 "$PING_VIE" >/dev/null
fi

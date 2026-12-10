#!/usr/bin/env bash
# Installation de la station sur un Raspberry Pi OS Lite 64 bits déjà démarré sur le SSD.
# Sur le Pi :  curl -fsSL https://raw.githubusercontent.com/... ne marche pas (dépôt privé), donc :
#   scp deploy/install.sh <user>@atelier.local:  puis  sudo bash install.sh
# Le script peut être relancé sans risque : il reprend là où il s'était arrêté.
set -euo pipefail
DEPOT=${DEPOT:-/opt/station-scan/depot}
GIT_URL=${GIT_URL:-git@github.com:Timothee-Rolland/station-scan.git}

apt-get update
apt-get install -y python3-venv python3-dev git samba sane-utils sane-airscan \
                   restic rclone unattended-upgrades avahi-daemon sqlite3 curl

id atelier >/dev/null 2>&1 || useradd --system --create-home --groups scanner atelier
mkdir -p /srv/atelier /opt/station-scan
chown -R atelier:atelier /srv/atelier /opt/station-scan

# Accès au dépôt privé : clé « deploy key » en lecture seule, propre au Pi
CLE=/home/atelier/.ssh/id_ed25519
if [ ! -f "$CLE" ]; then
  sudo -u atelier mkdir -p -m 700 /home/atelier/.ssh
  sudo -u atelier ssh-keygen -q -t ed25519 -N "" -C "station-scan@atelier" -f "$CLE"
  sudo -u atelier sh -c 'ssh-keyscan github.com >> ~/.ssh/known_hosts 2>/dev/null'
fi
if [ ! -d "$DEPOT/.git" ]; then
  if ! sudo -u atelier git clone -q "$GIT_URL" "$DEPOT" 2>/dev/null; then
    echo
    echo "Ajoute cette clé dans GitHub › station-scan › Settings › Deploy keys (lecture seule) :"
    echo
    cat "$CLE.pub"
    echo
    echo "puis relance : sudo bash install.sh"
    exit 1
  fi
fi

# Code et environnement Python
sudo -u atelier python3 -m venv /opt/station-scan/venv
sudo -u atelier /opt/station-scan/venv/bin/pip install -q -r "$DEPOT/requirements.txt"
ln -sfn "$DEPOT" /opt/station-scan/current

# Réglages
[ -f /etc/station-scan.env ] || cp "$DEPOT/deploy/station-scan.env" /etc/station-scan.env
cp "$DEPOT/deploy/station-scan.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now station-scan

# Dossier partagé pour l'imprimante (compte Samba dédié « imprimante »)
id imprimante >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin imprimante
grep -q "^\[arrivee\]" /etc/samba/smb.conf || cat "$DEPOT/deploy/smb-arrivee.conf" >> /etc/samba/smb.conf
echo "Mot de passe Samba du compte « imprimante » (à saisir aussi dans l'imprimante) :"
smbpasswd -a imprimante
systemctl restart smbd

# Mises à jour de sécurité automatiques
dpkg-reconfigure -f noninteractive unattended-upgrades

# Nom réseau : http://atelier.local
hostnamectl set-hostname atelier

# Sauvegarde nocturne
install -m 755 "$DEPOT/deploy/sauvegarde.sh" /usr/local/bin/sauvegarde-atelier
echo "30 2 * * * root /usr/local/bin/sauvegarde-atelier >> /var/log/sauvegarde-atelier.log 2>&1" > /etc/cron.d/sauvegarde-atelier

echo
echo "Reste à faire à la main :"
echo " - Tailscale : curl -fsSL https://tailscale.com/install.sh | sh && tailscale up --ssh"
echo " - Sauvegarde : remplir /etc/sauvegarde-atelier.env (voir deploy/sauvegarde.sh)"
echo " - Test imprimante : scanimage -L  (puis STATION_SCANNER=escl dans /etc/station-scan.env)"

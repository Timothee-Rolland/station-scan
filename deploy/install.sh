#!/usr/bin/env bash
# Installation de la station sur un Raspberry Pi OS 64 bits (Bookworm ou plus récent) déjà démarré sur le SSD.
# À lancer une fois, en root : sudo ./install.sh
set -euo pipefail
DEPOT=${DEPOT:-/opt/station-scan/depot}

apt-get update
apt-get install -y python3-venv python3-dev git samba sane-utils sane-airscan \
                   restic rclone unattended-upgrades avahi-daemon sqlite3 curl

id atelier >/dev/null 2>&1 || useradd --system --create-home --groups scanner atelier
mkdir -p /srv/atelier /opt/station-scan
chown -R atelier:atelier /srv/atelier

# Code et environnement Python
if [ ! -d "$DEPOT/.git" ]; then echo "Clone d'abord le dépôt dans $DEPOT"; exit 1; fi
python3 -m venv /opt/station-scan/venv
/opt/station-scan/venv/bin/pip install -r "$DEPOT/requirements.txt"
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

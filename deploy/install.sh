#!/usr/bin/env bash
# Installation de la station sur un Raspberry Pi OS Lite 64 bits déjà démarré sur le SSD.
# Le dépôt étant privé, copier d'abord ce script sur le Pi depuis le Mac :
#   scp deploy/install.sh <user>@atelier.local:  puis  sudo bash install.sh
# Le script peut être relancé sans risque : il reprend là où il s'était arrêté.
set -euo pipefail
DEPOT=${DEPOT:-/opt/station-scan/depot}
GIT_URL=${GIT_URL:-git@github.com:Timothee-Rolland/station-scan.git}

apt-get update
apt-get install -y python3-venv python3-dev git samba sane-utils sane-airscan \
                   restic rclone unattended-upgrades avahi-daemon sqlite3 curl libimage-exiftool-perl
# libvips : assemblage des longs leporellos en pleine définition, par bandes (peu de mémoire)
apt-get install -y libvips42t64 2>/dev/null || apt-get install -y libvips42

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
else
  sudo -u atelier git -C "$DEPOT" pull -q --ff-only || echo "Mise à jour du dépôt impossible : on garde la version présente."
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

# Partages réseau sans mot de passe (réseau de la maison) : « arrivee » pour l'imprimante,
# « Oeuvres » en lecture seule pour voir les archives depuis le Finder
SMB=/etc/samba/smb.conf
sed -i '/^# >>> atelier/,/^# <<< atelier/d; /^# Ajouté à \/etc\/samba\/smb.conf/,$d' "$SMB"
grep -q "map to guest" "$SMB" || sed -i '/^\[global\]/a\   map to guest = Bad User\n   fruit:metadata = stream\n   fruit:model = MacPro' "$SMB"
cat "$DEPOT/deploy/smb-arrivee.conf" >> "$SMB"
testparm -s >/dev/null 2>&1 || { echo "Configuration Samba invalide"; exit 1; }
# atelier.local annoncé seulement en IPv4 : sinon le Mac peut passer par l'IPv6 publique du Pi,
# que « hosts allow » refuse
sed -i 's/^#\?use-ipv6=.*/use-ipv6=no/; s/^#\?publish-aaaa-on-ipv4=.*/publish-aaaa-on-ipv4=no/' /etc/avahi/avahi-daemon.conf
systemctl enable smbd avahi-daemon
systemctl restart avahi-daemon
systemctl restart smbd

# Mises à jour de sécurité automatiques
dpkg-reconfigure -f noninteractive unattended-upgrades

# Peu de mémoire (Pi 4 de 1 Go) : pas de bureau graphique, et 4 Go d'échange sur le SSD
# pour les grosses images (A3 à 600 dpi, assemblage de leporellos)
MEM_MO=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$MEM_MO" -lt 3000 ]; then
  systemctl set-default multi-user.target
  if [ ! -f /swapfile-atelier ]; then
    fallocate -l 4G /swapfile-atelier && chmod 600 /swapfile-atelier && mkswap /swapfile-atelier >/dev/null
    echo "/swapfile-atelier none swap sw,pri=5 0 0" >> /etc/fstab
  fi
  swapon /swapfile-atelier 2>/dev/null || true
  echo "vm.swappiness=20" > /etc/sysctl.d/90-atelier.conf && sysctl -q -p /etc/sysctl.d/90-atelier.conf
  grep -q STATION_MEMOIRE /etc/station-scan.env || echo "STATION_MEMOIRE=reduite" >> /etc/station-scan.env
fi

# Ventilateur du boîtier GeeekPi/52Pi (fil bleu sur GPIO14) : seulement au-delà de 60 °C
CONFIG_BOOT=/boot/firmware/config.txt
if [ -f "$CONFIG_BOOT" ] && ! grep -q "^dtoverlay=gpio-fan" "$CONFIG_BOOT"; then
  echo "dtoverlay=gpio-fan,gpiopin=14,temp=60000" >> "$CONFIG_BOOT"
fi

# Wi-Fi sans économie d'énergie (évite les décrochages) et journaux gardés après redémarrage
nmcli -g NAME,TYPE connection show 2>/dev/null | awk -F: '$2 ~ /wireless/ {print $1}' |
  while IFS= read -r c; do nmcli connection modify "$c" 802-11-wireless.powersave 2 || true; done
mkdir -p /etc/systemd/journald.conf.d /var/log/journal
printf '[Journal]\nStorage=persistent\nSystemMaxUse=200M\n' > /etc/systemd/journald.conf.d/90-atelier.conf

# Nom réseau : http://atelier.local
hostnamectl set-hostname atelier

# Sauvegarde nocturne, envoi vers le Drive, signal de vie
install -m 755 "$DEPOT/deploy/sauvegarde.sh" /usr/local/bin/sauvegarde-atelier
install -m 755 "$DEPOT/deploy/envoi-drive.sh" /usr/local/bin/envoi-drive-atelier
install -m 755 "$DEPOT/deploy/battement.sh" /usr/local/bin/battement-atelier
install -m 755 "$DEPOT/deploy/sauvegarde-site.py" /usr/local/bin/sauvegarde-site
install -d -m 700 /srv/sauvegarde-site
[ -f /etc/sauvegarde-atelier.env ] || install -m 640 -g atelier "$DEPOT/deploy/sauvegarde-atelier.env" /etc/sauvegarde-atelier.env
cat > /etc/cron.d/atelier <<CRON
0 2 * * * root set -a; . /etc/sauvegarde-atelier.env; set +a; /usr/local/bin/sauvegarde-site >> /var/log/sauvegarde-site.log 2>&1
30 2 * * * root /usr/local/bin/sauvegarde-atelier >> /var/log/sauvegarde-atelier.log 2>&1
*/10 * * * * atelier /usr/local/bin/envoi-drive-atelier >> /tmp/envoi-drive.log 2>&1
*/5 * * * * atelier /usr/local/bin/battement-atelier
CRON
rm -f /etc/cron.d/sauvegarde-atelier

systemctl restart station-scan   # prend en compte les réglages ajoutés plus haut


echo
[ "${MEM_MO:-9999}" -lt 3000 ] && echo "Pi à peu de mémoire : redémarre-le une fois (sudo reboot) pour couper le bureau graphique."
echo "Reste à faire à la main :"
echo " - Tailscale : curl -fsSL https://tailscale.com/install.sh | sh && tailscale up --ssh"
echo " - Remplir /etc/sauvegarde-atelier.env : sauvegarde (disque USB, R2), Drive commun, alertes"
echo " - Drive : sudo -u atelier rclone config  (remote « drive », jeton obtenu sur le Mac par : rclone authorize drive)"
echo " - Test imprimante : scanimage -L  (puis STATION_SCANNER=escl dans /etc/station-scan.env)"

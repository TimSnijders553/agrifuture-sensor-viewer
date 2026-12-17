#!/usr/bin/env bash
# Installs or updates the Arduino Sensor Viewer (online mode) on an Ubuntu/Debian VPS
# that already runs Nginx and MariaDB/MySQL for other websites.
#
#   sudo bash deploy/install-vps.sh                 # uses agrifuturebulgaria.nl
#   sudo bash deploy/install-vps.sh mijn.domein.nl  # another domain
#
# Safe to run again for updates: code is replaced, data/ and the database are kept.
# It only adds its own files: /opt/agrifuture-sensors, one Nginx site, one systemd service,
# one database (esp32_sensors) and one database user (esp32_recorder).
set -euo pipefail

DOMAIN="${1:-agrifuturebulgaria.nl}"
APP_DIR="/opt/agrifuture-sensors"
SERVICE="agrifuture-sensors"
APP_USER="sensorviewer"
APP_PORT="${APP_PORT:-8765}"
DB_NAME="esp32_sensors"
DB_USER="esp32_recorder"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

say()  { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
warn() { printf '\n\033[1;33m!!  %s\033[0m\n' "$*"; }
die()  { printf '\n\033[1;31mXX  %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Start dit script met sudo: sudo bash deploy/install-vps.sh"
[ -f "$SRC_DIR/server.py" ] || die "Kan server.py niet vinden. Start het script vanuit de uitgepakte projectmap."
command -v apt-get >/dev/null || die "Dit script is voor Ubuntu/Debian (apt)."

# ---------------------------------------------------------------- checks
say "Controleren van de server"
[ -d /usr/local/psa ] && die "Deze server gebruikt Plesk. Voeg het domein toe via Plesk in plaats van met dit script."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null \
  || die "Python 3.9 of nieuwer is nodig (Ubuntu 22.04+ of Debian 11+)."

web80="$(ss -ltnpH 'sport = :80' 2>/dev/null | grep -o 'users:(("[^"]*' | head -1 | cut -d'"' -f2 || true)"
if [ -n "$web80" ] && [ "$web80" != "nginx" ]; then
  die "Poort 80 wordt gebruikt door '$web80', niet door Nginx. Dit script ondersteunt alleen Nginx; vraag om een aangepaste versie."
fi
command -v nginx >/dev/null || die "Nginx is niet gevonden. Je andere websites draaien blijkbaar op iets anders; dit script ondersteunt alleen Nginx."
nginx -t >/dev/null 2>&1 || die "De huidige Nginx-configuratie geeft al een fout (sudo nginx -t). Los die eerst op; ik verander niets."

if ss -ltnH "sport = :$APP_PORT" | grep -q . && ! systemctl is-active --quiet "$SERVICE"; then
  die "Poort $APP_PORT is al in gebruik door een ander programma. Start opnieuw met: sudo APP_PORT=8766 bash deploy/install-vps.sh"
fi

MYSQL="$(command -v mariadb || command -v mysql || true)"
[ -n "$MYSQL" ] || die "Geen MariaDB/MySQL-client gevonden. Draait de database van je andere sites in Docker? Vraag dan om een aangepaste versie."

# Root access: socket login first (Ubuntu default), otherwise ask for the password.
ROOT_ARGS=(-uroot)
if ! "$MYSQL" "${ROOT_ARGS[@]}" -e 'SELECT 1' >/dev/null 2>&1; then
  read -r -s -p "MySQL/MariaDB root-wachtwoord: " MYSQL_PWD; echo
  export MYSQL_PWD
  if "$MYSQL" -uroot -e 'SELECT 1' >/dev/null 2>&1; then ROOT_ARGS=(-uroot)
  elif "$MYSQL" -uroot -h127.0.0.1 -e 'SELECT 1' >/dev/null 2>&1; then ROOT_ARGS=(-uroot -h127.0.0.1)
  else die "Inloggen als database-root lukt niet. Controleer het wachtwoord."
  fi
fi
sql() { "$MYSQL" "${ROOT_ARGS[@]}" -e "$1"; }

if [ ! -f "$APP_DIR/data/database.json" ] && sql "SHOW DATABASES LIKE '$DB_NAME'" | grep -q "$DB_NAME"; then
  warn "Er bestaat al een database '$DB_NAME' die niet door dit script is aangemaakt."
  read -r -p "Deze database gebruiken (bestaande gegevens blijven staan)? [j/N] " answer
  [[ "$answer" =~ ^[jJyY]$ ]] || die "Gestopt. Er is niets veranderd."
fi

# ---------------------------------------------------------------- packages
say "Benodigde pakketten"
missing=()
for pkg in python3-venv certbot python3-certbot-nginx; do
  dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if [ "${#missing[@]}" -gt 0 ]; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${missing[@]}"
else
  echo "Alles is al geïnstalleerd."
fi

# ---------------------------------------------------------------- application files
say "Programma installeren in $APP_DIR"
id "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
mkdir -p "$APP_DIR/data"
tar -C "$SRC_DIR" --exclude=./data --exclude=./.git --exclude='*/__pycache__' --exclude=./venv -cf - . \
  | tar -C "$APP_DIR" -xf -
# Code belongs to root (read-only for the app); only data/ belongs to the app user.
find "$APP_DIR" -path "$APP_DIR/data" -prune -o -exec chown root:root {} +
chown -R "$APP_USER:$APP_USER" "$APP_DIR/data"
chmod 700 "$APP_DIR/data"
[ -d "$APP_DIR/venv" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip
"$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

# ---------------------------------------------------------------- database
say "Database '$DB_NAME' voorbereiden (alleen voor deze site)"
if [ -f "$APP_DIR/data/database.json" ]; then
  DB_PASS="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["password"])' "$APP_DIR/data/database.json")"
else
  DB_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  printf '{\n  "user": "%s",\n  "password": "%s",\n  "port": 3306\n}\n' "$DB_USER" "$DB_PASS" > "$APP_DIR/data/database.json"
fi
chown "$APP_USER:$APP_USER" "$APP_DIR/data/database.json"
chmod 600 "$APP_DIR/data/database.json"

sql "CREATE DATABASE IF NOT EXISTS \`$DB_NAME\` CHARACTER SET utf8mb4;"
for h in localhost 127.0.0.1; do
  sql "CREATE USER IF NOT EXISTS '$DB_USER'@'$h' IDENTIFIED BY '$DB_PASS';"
  sql "ALTER USER '$DB_USER'@'$h' IDENTIFIED BY '$DB_PASS';"
  # Full rights on its own database only, just while the tables are created or updated.
  sql "GRANT ALL PRIVILEGES ON \`$DB_NAME\`.* TO '$DB_USER'@'$h';"
done
( cd "$APP_DIR" && sudo -u "$APP_USER" "$APP_DIR/venv/bin/python" -c '
import json
from database import CONFIG, connect, initialize_schema
connection = connect(json.loads(CONFIG.read_text(encoding="utf-8")))
initialize_schema(connection.cursor())
connection.commit()
print("Tabellen klaar.")' )
for h in localhost 127.0.0.1; do
  sql "REVOKE ALL PRIVILEGES ON \`$DB_NAME\`.* FROM '$DB_USER'@'$h';"
  for table in readings sample_readings schools accounts; do
    sql "GRANT SELECT, INSERT, UPDATE ON \`$DB_NAME\`.\`$table\` TO '$DB_USER'@'$h';"
  done
done
sql "FLUSH PRIVILEGES;"

# ---------------------------------------------------------------- first admin (before the site is public)
cd "$APP_DIR"
sudo -u "$APP_USER" env SENSOR_VIEWER_MODE=online "$APP_DIR/venv/bin/python" -m scripts.create_admin

# ---------------------------------------------------------------- DNS
say "DNS van $DOMAIN controleren"
SERVER_IPS="$(hostname -I 2>/dev/null || true) $(curl -4 -fsS --max-time 5 https://ifconfig.me 2>/dev/null || true)"
resolves_here() {
  local ip
  ip="$(getent ahostsv4 "$1" 2>/dev/null | awk 'NR==1{print $1}')"
  [ -n "$ip" ] && [[ " $SERVER_IPS " == *" $ip "* ]]
}
NAMES=("$DOMAIN")
if resolves_here "$DOMAIN"; then
  DNS_OK=1; echo "$DOMAIN wijst naar deze server."
else
  DNS_OK=0; warn "$DOMAIN wijst (nog) niet naar deze server. Zet bij je domeinregistrar een A-record naar het IP van deze VPS."
fi
if resolves_here "www.$DOMAIN"; then NAMES+=("www.$DOMAIN"); fi
HOSTS_CSV="$(IFS=,; echo "${NAMES[*]}")"

# ---------------------------------------------------------------- service
say "Achtergrondservice $SERVICE"
cat > "/etc/systemd/system/$SERVICE.service" <<EOF
[Unit]
Description=Arduino Sensor Viewer (online) for $DOMAIN
After=network.target mariadb.service mysql.service

[Service]
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
Environment=SENSOR_VIEWER_MODE=online
Environment=SENSOR_VIEWER_HOSTS=$HOSTS_CSV
Environment=SENSOR_VIEWER_PORT=$APP_PORT
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP_DIR/venv/bin/python server.py
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$APP_DIR/data

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --quiet "$SERVICE"
systemctl restart "$SERVICE"
sleep 2
systemctl is-active --quiet "$SERVICE" || { journalctl -u "$SERVICE" -n 30 --no-pager; die "De service start niet (zie hierboven)."; }

# ---------------------------------------------------------------- nginx
say "Nginx-site voor ${NAMES[*]}"
# "zz-" makes Nginx load this site last, so it never becomes the fallback site for
# visits by IP address or unknown names: whatever answered those before keeps doing so.
if [ -d /etc/nginx/sites-available ]; then
  SITE_FILE="/etc/nginx/sites-available/zz-$DOMAIN"
  LINK="/etc/nginx/sites-enabled/zz-$DOMAIN"
else
  SITE_FILE="/etc/nginx/conf.d/zz-$DOMAIN.conf"
  LINK=""
fi
MARKER="# Managed by install-vps.sh (Arduino Sensor Viewer)"
if [ -f "$SITE_FILE" ] && grep -q "ssl_certificate" "$SITE_FILE" && grep -qF "$MARKER" "$SITE_FILE"; then
  echo "Bestaande site (met certificaat) blijft staan; alleen de service is bijgewerkt."
else
  if [ -f "$SITE_FILE" ] && ! grep -qF "$MARKER" "$SITE_FILE"; then
    cp "$SITE_FILE" "$SITE_FILE.backup-$(date +%Y%m%d%H%M%S)"
    warn "Er stond al een Nginx-bestand voor $DOMAIN; er is een back-up gemaakt."
  fi
  LISTEN6=""
  [ -f /proc/net/if_inet6 ] && LISTEN6="    listen [::]:80;"
  cat > "$SITE_FILE" <<EOF
$MARKER
server {
    listen 80;
$LISTEN6
    server_name ${NAMES[*]};

    client_max_body_size 1m;

    location / {
        proxy_pass http://127.0.0.1:$APP_PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 60s;
    }
}
EOF
  [ -n "$LINK" ] && ln -sf "$SITE_FILE" "$LINK"
  if ! nginx -t >/dev/null 2>&1; then
    nginx -t || true
    rm -f "$SITE_FILE" ${LINK:+"$LINK"}
    die "Nginx accepteert de nieuwe site niet; ik heb hem weer verwijderd. Je andere sites zijn niet aangeraakt."
  fi
  systemctl reload nginx
fi

# ---------------------------------------------------------------- HTTPS
if [ "$DNS_OK" = 1 ] && ! grep -q "ssl_certificate" "$SITE_FILE"; then
  say "HTTPS-certificaat aanvragen (Let's Encrypt)"
  read -r -p "E-mailadres voor verloopmeldingen van het certificaat (Enter = overslaan): " EMAIL
  args=(--nginx --redirect --agree-tos --non-interactive)
  for name in "${NAMES[@]}"; do args+=(-d "$name"); done
  if [ -n "${EMAIL:-}" ]; then args+=(-m "$EMAIL"); else args+=(--register-unsafely-without-email); fi
  certbot "${args[@]}" || warn "Het certificaat is niet gelukt. Controleer de DNS en draai later: sudo certbot --nginx -d $DOMAIN"
fi

# ---------------------------------------------------------------- check
say "Eindcontrole"
if curl -fsS --max-time 5 -H "Host: $DOMAIN" "http://127.0.0.1:$APP_PORT/api/auth/status" >/dev/null; then
  echo "De app reageert."
else
  warn "De app reageert niet op poort $APP_PORT. Bekijk: sudo journalctl -u $SERVICE -n 50"
fi
echo
if grep -q "ssl_certificate" "$SITE_FILE" 2>/dev/null; then
  echo "Klaar! Open https://$DOMAIN in Chrome, Edge of Firefox op een computer."
else
  echo "De site staat op http://$DOMAIN, maar zonder HTTPS werkt het uitlezen van de Arduino nog niet."
  echo "Zodra de DNS goed staat: sudo certbot --nginx --redirect -d $DOMAIN"
fi
echo "Updaten: pak de nieuwe versie uit en draai dit script opnieuw."
echo "Logboek: sudo journalctl -u $SERVICE -f"

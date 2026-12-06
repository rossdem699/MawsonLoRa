#!/usr/bin/env bash
# Deploy updated Mawson MX921 daemon, CGI API, and Web UI to Duinotech XC-4394 (OpenWrt)
set -euo pipefail

GATEWAY_IP="${1:-10.130.1.1}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Deploying MawsonLoRa Gateway files to root@${GATEWAY_IP} ==="
tar -C "${SCRIPT_DIR}" -cf - mx921_daemon.py mx921_api.py mx921_api_cgi.sh init_mx921_daemon www | \
ssh -o KexAlgorithms=+diffie-hellman-group14-sha1 \
    -o HostKeyAlgorithms=+ssh-rsa \
    -o PubkeyAcceptedAlgorithms=+ssh-rsa \
    "root@${GATEWAY_IP}" '
  set -e
  tar -C /tmp -xf -
  cp /tmp/mx921_daemon.py /root/mx921_daemon.py
  cp /tmp/mx921_api.py /root/mx921_api.py
  mkdir -p /www/cgi-bin
  cp /tmp/mx921_api_cgi.sh /www/cgi-bin/mx921_api
  chmod +x /root/mx921_daemon.py /root/mx921_api.py /www/cgi-bin/mx921_api
  cp /tmp/www/index.html /tmp/www/app.js /tmp/www/style.css /www/
  if [ -d /www/mx921 ]; then
    cp /tmp/www/index.html /tmp/www/app.js /tmp/www/style.css /www/mx921/
  fi
  rm -rf /tmp/mx921_daemon.py /tmp/mx921_api.py /tmp/mx921_api_cgi.sh /tmp/init_mx921_daemon /tmp/www

  # Clear any wedged old CGI workers and restart uhttpd + mx921_daemon cleanly
  killall mx921_api 2>/dev/null || true
  /etc/init.d/uhttpd restart 2>/dev/null || true
  if [ -x /etc/init.d/mx921_daemon ]; then
    /etc/init.d/mx921_daemon restart
  else
    killall python 2>/dev/null || true
    /usr/bin/python -u /root/mx921_daemon.py >/tmp/mx921_daemon.log 2>&1 &
  fi
  echo "Remote services restarted."
'

sleep 7
echo "=== Verifying Gateway REST API (http://${GATEWAY_IP}/cgi-bin/mx921_api) ==="
curl -s -m 3 "http://${GATEWAY_IP}/cgi-bin/mx921_api" | head -c 260 || true
echo ""
echo "=== Done! Hard-refresh http://${GATEWAY_IP}/ (Ctrl+Shift+R) in your browser. ==="

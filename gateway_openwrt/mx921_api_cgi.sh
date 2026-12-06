#!/bin/sh
# Fast OpenWrt CGI shim for Mawson MX921 Web Control Bar (<15 ms vs 5,000 ms Python cold-start)
printf "Status: 200 OK\r\n"
printf "Content-Type: application/json; charset=utf-8\r\n"
printf "Cache-Control: no-cache, no-store, must-revalidate\r\n"
printf "Access-Control-Allow-Origin: *\r\n\r\n"

if [ "${REQUEST_METHOD:-GET}" = "GET" ]; then
  if [ -f /tmp/mx921_state.json ]; then
    cat /tmp/mx921_state.json
  else
    printf '{"gateway":{"status":"INITIALIZING","current_sf":9,"active_target_node":1},"nodes":{},"packet_log":[]}\n'
  fi
  exit 0
fi

# Forward POST body to warm Mx921GatewayDaemon loopback HTTP server on 127.0.0.1:9002
if [ -n "$CONTENT_LENGTH" ] && [ "$CONTENT_LENGTH" -gt 0 ] 2>/dev/null; then
  OUT=$(dd bs=1 count="$CONTENT_LENGTH" 2>/dev/null | curl -s -m 15 -X POST -H "Content-Type: application/json" --data-binary @- http://127.0.0.1:9002/ 2>/dev/null)
else
  OUT=$(curl -s -m 15 -X POST -H "Content-Type: application/json" -d "{}" http://127.0.0.1:9002/ 2>/dev/null)
fi

if [ -n "$OUT" ]; then
  printf "%s\n" "$OUT"
else
  printf '{"success":false,"timeout":true,"error":"TIMEOUT — NO REPLY (Gateway daemon busy or restarting)"}\n'
fi

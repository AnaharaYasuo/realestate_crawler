#!/bin/sh
IFACE="wan_pp1"
DEV="pppoe-wan_pp1"
PORT="8881"
PREF="1010"
TABLE="101"
CONF="/tmp/tinyproxy_wan_pp1.conf"
LOG="/tmp/tinyproxy_wan_pp1.log"
PID="/tmp/tinyproxy_wan_pp1.pid"

# Wait up to 10s for IPv4 assignment; use sed (not awk) to avoid BusyBox/awk SIGILL
IP=""
for i in 1 2 3 4 5 6 7 8 9 10; do
    IP=$(ip -4 addr show dev "$DEV" 2>/dev/null | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -n1)
    [ -n "$IP" ] && break
    sleep 1
done
[ -z "$IP" ] && exit 0

while ip rule del pref "$PREF" 2>/dev/null; do :; done
ip rule add pref "$PREF" from "$IP"/32 lookup "$TABLE"
ip route replace default dev "$DEV" table "$TABLE"

cat <<EOF > "$CONF"
User root
Group root
Port $PORT
Listen 192.168.8.1
Bind $IP
Timeout 60
MaxClients 100
StartServers 5
MinSpareServers 2
MaxSpareServers 10
Allow 192.168.8.0/24
Allow 127.0.0.1
ConnectPort 443
ConnectPort 80
LogFile "$LOG"
LogLevel Error
PidFile "$PID"
EOF

# Stop any existing tinyproxy for this config cleanly, then force-kill stragglers
if [ -f "$PID" ]; then
    kill $(cat "$PID" 2>/dev/null) 2>/dev/null || true
fi
for p in $(ps | grep "tinyproxy -c $CONF" | grep -v grep | sed -n 's/^[[:space:]]*\([0-9]*\).*/\1/p'); do
    kill "$p" 2>/dev/null || true
done
sleep 1
for p in $(ps | grep "tinyproxy -c $CONF" | grep -v grep | sed -n 's/^[[:space:]]*\([0-9]*\).*/\1/p'); do
    kill -9 "$p" 2>/dev/null || true
done

$(which tinyproxy) -c "$CONF"
echo "tinyproxy_wan_pp1 started on 192.168.8.1:$PORT bound to $IP"

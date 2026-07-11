#!/bin/bash
# Start the TRex stateless server on the cPacket 400G (ConnectX-8) setup.
# Kills any prior instance, then launches detached with the flags this box needs:
#   --no-ofed-check    : box uses inbox rdma-core, not MLNX_OFED
#   --no-scapy-server  : scapy daemon (user 'nobody') can't read /home/cpacket
# Usage: sudo ./start_trex.sh [extra t-rex args]   (default: -i -c 16 --no-ofed-check --no-scapy-server)
set -u

SCRIPTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"   # <trex-scripts>
LOG=/tmp/trex_server.log

cd "$SCRIPTS_DIR" || exit 1

# safe: this script's argv does not contain the literal "_t-rex-64", so pkill -f won't hit us
pkill -f _t-rex-64 2>/dev/null
sleep 1

ARGS=("$@")
if [ ${#ARGS[@]} -eq 0 ]; then
    ARGS=(-i -c 16 --no-ofed-check --no-scapy-server)
fi

: > "$LOG"
nohup ./t-rex-64 "${ARGS[@]}" >"$LOG" 2>&1 </dev/null &
echo "started pid $! args: ${ARGS[*]}  log: $LOG"

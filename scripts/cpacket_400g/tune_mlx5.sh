#!/bin/bash
# Sweep mlx5 TX devargs (eMPW / inline) to push 64B pps.
# Writes a tuned trex_cfg from a base + a dpdk_devargs list, restarts the
# stateless server with --cfg, and runs the 64B static test.
# Usage: sudo ./tune_mlx5.sh "<yaml-devargs-list>"   e.g. "['txq_inline_min=0']"  or  "[]"
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
CORES="${CORES:-31}"
DEVARGS="${1:-[]}"
CFG=/tmp/trex_tuned.yaml

cat > "$CFG" <<EOF
- version: 2
  interfaces: ['40:00.0', '40:00.1']
  port_info:
      - ip: 1.1.1.1
        default_gw: 2.2.2.2
      - ip: 2.2.2.2
        default_gw: 1.1.1.1
  port_mtu: 9000
  port_speed: 400000
  port_bandwidth_gb: 400
  dpdk_devargs: ${DEVARGS}
  platform:
      master_thread_id: 0
      latency_thread_id: 47
      dual_if:
        - socket: 0
          threads: [1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32,33,34,35,36,37,38,39,40,41,42,43,44,45,46]
EOF

echo "=== devargs: ${DEVARGS} | cores: ${CORES} ==="
"$HERE/start_trex.sh" -i -c "$CORES" --no-ofed-check --no-scapy-server --cfg "$CFG" >/dev/null
# wait for init
for i in $(seq 1 30); do
    sleep 1
    pgrep -f '[_]t-rex-64' >/dev/null && break
done
sleep 20
if ! pgrep -f '[_]t-rex-64' >/dev/null; then
    echo "SERVER_DOWN — log tail:"; tail -6 /tmp/trex_server.log; exit 1
fi
python3 "$HERE/stl_drive.py" --profile 64b --tx-port 0 --mult 100% --duration 12 2>&1 | grep -E 'single-port|SUMMARY|t=12s|STLError'

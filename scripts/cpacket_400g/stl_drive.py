#!/usr/bin/env python3
"""
cPacket 400G stateless traffic driver for TRex.

Connects to a running TRex stateless server (./t-rex-64 -i ...), loads a
profile onto both loopback ports, injects at a target rate, and reports
per-port L1 throughput / pps / loss.

Profiles:
  <N>b     - constant frame of N bytes (static packet, cheapest TX), e.g. 64b, 1514b, 9000b
  <name>   - any profile under scripts/stl/<name>.py, e.g. imix, imix_mac

Paths are resolved relative to this file, so it runs unchanged on any host
where it lives under <trex-scripts>/cpacket_400g/.
"""
import sys, os, time, argparse, re

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)                       # <trex-scripts>
sys.path.insert(0, os.path.join(SCRIPTS, 'automation/trex_control_plane/interactive'))
from trex.stl.api import *                            # noqa: E402

STL_PROFILES = os.path.join(SCRIPTS, 'stl')

CORE_MASKS = {
    'split':  STLClient.CORE_MASK_SPLIT,   # default; splits DP cores across the port pair
    'pin':    STLClient.CORE_MASK_PIN,     # port0=odd cores, port1=even cores (best for high core counts)
    'single': STLClient.CORE_MASK_SINGLE,  # one core per port
}


def const_streams(size, vary):
    base = Ether() / IP(src="16.0.0.1", dst="48.0.0.1") / UDP(sport=1025, dport=12)
    pad = max(0, size - len(base)) * b'\x00'
    if vary:
        # vary dst IP only -> spreads RSS across RX queues, no software checksum fix (cheap)
        vm = STLVM()
        vm.var(name="dst", min_value="48.0.0.1", max_value="48.0.0.255", size=4, op="inc")
        vm.write(fv_name="dst", pkt_offset="IP.dst")
        pkt = STLPktBuilder(pkt=base / pad, vm=vm)
    else:
        pkt = STLPktBuilder(pkt=base / pad)            # fully static -> cheapest TX path
    return [STLStream(packet=pkt, mode=STLTXCont(percentage=100))]


def imix_static_streams():
    # Same size/pps mix as stl/imix.py (60/590/1514 B at 28:16:4), but each
    # stream is a STATIC packet — Scapy computes the checksum once at build
    # time, so there is NO per-packet software checksum recompute on TX.
    table = [(60, 28, 0.0), (590, 16, 0.1), (1514, 4, 0.2)]
    streams = []
    for size, pps, isg in table:
        base = Ether() / IP(src="16.0.0.1", dst="48.0.0.1") / UDP(sport=1025, dport=12)
        pad = max(0, size - len(base)) * b'\x00'
        pkt = STLPktBuilder(pkt=base / pad)            # static -> checksum precomputed
        streams.append(STLStream(isg=isg, packet=pkt, mode=STLTXCont(pps=pps)))
    return streams


def unique_static_streams(size, n):
    # n distinct STATIC packets (each a unique src IP -> unique precomputed
    # checksum). Tests how many unique static packets stay cache-resident
    # before the working set spills out of L3. Equal pps weight per stream;
    # start(mult) scales the whole set to line rate.
    streams = []
    for i in range(n):
        a, b, c, d = 16 + ((i >> 24) & 0xff), (i >> 16) & 0xff, (i >> 8) & 0xff, i & 0xff
        base = Ether() / IP(src="%d.%d.%d.%d" % (a, b, c, d), dst="48.0.0.1") / UDP(sport=1025, dport=12)
        pad = max(0, size - len(base)) * b'\x00'
        pkt = STLPktBuilder(pkt=base / pad)
        streams.append(STLStream(packet=pkt, mode=STLTXCont(pps=1)))
    return streams


def get_streams(profile, vary):
    m = re.match(r'^(\d+)b$', profile)
    if m:
        sz = int(m.group(1))
        return const_streams(sz, vary), const_streams(sz, vary)
    if profile == 'imix_static':
        return imix_static_streams(), imix_static_streams()
    p = STLProfile.load_py(os.path.join(STL_PROFILES, profile + '.py'))
    return p.get_streams(), p.get_streams()


def l1_gbps(s):
    return (s['tx_bps'] + s['tx_pps'] * 20 * 8) / 1e9


def main():
    ap = argparse.ArgumentParser(description="cPacket 400G stateless traffic driver")
    ap.add_argument('--server', default='127.0.0.1')
    ap.add_argument('--profile', default='64b', help='<N>b (e.g. 64b/1514b/9000b) or an stl/<name> profile')
    ap.add_argument('--mult', default='100%', help='rate: e.g. 100%%, 50gbps, 100mpps')
    ap.add_argument('--duration', type=int, default=12)
    ap.add_argument('--core-mask', default='split', choices=list(CORE_MASKS))
    ap.add_argument('--total', action='store_true', help='mult is total across ports (default: per-port)')
    ap.add_argument('--vary', action='store_true', help='vary dst IP for RSS spread (costs some TX cpu)')
    ap.add_argument('--tx-port', type=int, default=None,
                    help='TX from this single port only (all DP cores on it). '
                         'On PCIe Gen5 one port can hit 400G TX; both cannot. Omit = bidirectional.')
    ap.add_argument('--nstreams', type=int, default=0,
                    help='send N unique static packets (one per stream) instead of --profile; '
                         'measures how many unique static packets stay cache-resident')
    ap.add_argument('--frame-size', type=int, default=64, help='frame size for --nstreams (default 64)')
    a = ap.parse_args()

    def pick_streams():
        if a.nstreams:
            print("building %d unique static %dB packets..." % (a.nstreams, a.frame_size))
            return unique_static_streams(a.frame_size, a.nstreams)
        return get_streams(a.profile, a.vary)[0]

    c = STLClient(server=a.server)
    try:
        c.connect()
        c.reset()
        table = stl_map_ports(c)
        dir0 = [x[0] for x in table['bi']]
        dir1 = [x[1] for x in table['bi']]
        core_mask = CORE_MASKS[a.core_mask]
        if a.tx_port is not None:
            # single-port unidirectional: concentrate all cores on one TX port.
            # Use an explicit right-sized mask (avoids the MASK_ALL 0xff..ff empty-set bug).
            allp = [a.tx_port]
            dp = c.get_server_system_info().get('dp_core_count', 0)
            core_mask = [(1 << dp) - 1] if dp else CORE_MASKS['split']
            print("single-port TX: %d DP cores, mask=%s" % (dp, hex(core_mask[0]) if isinstance(core_mask, list) else core_mask))
            c.add_streams(pick_streams(), ports=allp)
        else:
            s0, s1 = get_streams(a.profile, a.vary)
            c.add_streams(s0, ports=dir0)
            c.add_streams(s1, ports=dir1)
            allp = dir0 + dir1
        c.clear_stats()
        print("START profile=%s mult=%s core_mask=%s vary=%s total=%s ports=%s"
              % (a.profile, a.mult, a.core_mask, a.vary, a.total, allp))
        c.start(ports=allp, mult=a.mult, duration=a.duration,
                total=a.total, core_mask=core_mask)
        peak = {p: 0.0 for p in allp}
        for t in range(a.duration):
            time.sleep(1)
            st = c.get_stats()
            g = st['global']
            for p in allp:
                peak[p] = max(peak[p], l1_gbps(st[p]))
            row = "  ".join("p%d %6.1fG/%5.1fM" % (p, l1_gbps(st[p]), st[p]['tx_pps'] / 1e6) for p in allp)
            print("t=%2ds  %s  cpu=%.0f%% rxdrop=%.1e"
                  % (t + 1, row, g.get('cpu_util', 0), st['total'].get('rx_drop_bps', 0)))
        c.wait_on_traffic(ports=allp)
        st = c.get_stats()
        if a.tx_port is not None:
            # unidirectional: RX lands on the loopback peer port
            rx_port = next((p for p in st if isinstance(p, int) and p != a.tx_port), None)
            opk = st[a.tx_port]['opackets']
            ipk = st[rx_port]['ipackets'] if rx_port is not None else 0
        else:
            opk = sum(st[p]['opackets'] for p in allp)
            ipk = sum(st[p]['ipackets'] for p in allp)
        print("SUMMARY profile=%s core_mask=%s peakL1(TX)/port=%s aggTx=%.1fG txPkts=%d rxPkts=%d lost=%d (%.4f%%)"
              % (a.profile, a.core_mask, {p: round(peak[p], 1) for p in allp},
                 sum(peak.values()), opk, ipk, opk - ipk, (opk - ipk) * 100.0 / max(1, opk)))
    except STLError as e:
        print("STLError:", e)
        sys.exit(2)
    finally:
        try:
            c.disconnect()
        except Exception:
            pass


if __name__ == '__main__':
    main()

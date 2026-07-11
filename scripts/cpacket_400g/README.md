# cPacket 400G Traffic Generation (TRex + ConnectX-8)

Generating 400 Gbps stateless traffic with TRex on the `cpacket-SSG-621E-ACR12H`
test machine (Supermicro SSG-621E, Xeon Platinum 8461V, Mellanox ConnectX-8).

**Goal:** one 400G port TX at line rate (limited by PCIe Gen5 — see below).

---

## TL;DR — what we can hit

Single-port TX, loopback (port0 → port1), zero loss:

| Profile | Max | Reaches 400G? | Limited by |
|---|---|---|---|
| 9000B | 400 Gbps | ✅ | line rate (CPU ~2%) |
| 1514B | 400 Gbps | ✅ | line rate (CPU ~13%) |
| **IMIX (static)** | **400 Gbps** | ✅ | line rate (CPU ~45%) |
| 64B | 163 Gbps / **230 Mpps** | ❌ | packet-rate ceiling (CPU 99%) |

Everything ≥ ~128-byte frames reaches 400G. Pure 64B cannot — it needs
595 Mpps/port and the box tops out at ~230 Mpps (see Bottleneck).

---

## Machine

- **Host:** `cpacket@cpacket-SSG-621E-ACR12H` (10.50.24.115, internal net, no tunnel)
- **CPU:** Xeon Platinum 8461V, 1 socket, 48 cores / 96 threads, single NUMA node
- **NIC (target):** ConnectX-8 dual-port, PCI `40:00.0`/`40:00.1` → `ens2f0np0`/`ens2f1np1`,
  both link-up at 400G, cabled port0 ↔ port1 (loopback). Driver = inbox `mlx5_core` +
  `rdma-core` (NOT MLNX_OFED). Uses the bifurcated mlx5 PMD — ports are *not* unbound to vfio-pci.
- **Kernel tuning (pre-existing):** `isolcpus=1-47,49-95`, `nohz_full`, `rcu_nocbs` — cores isolated for TRex.

---

## How to run

Scripts live in `scripts/cpacket_400g/` (this dir) and deploy to the test machine
under `trex-traffic-gen/scripts/cpacket_400g/`.

```bash
# 1. Start the stateless server (flags this box requires — see below)
sudo ./start_trex.sh -i -c 31 --no-ofed-check --no-scapy-server

# 2. Drive traffic (single-port TX, port 0, all cores on it)
python3 ./stl_drive.py --profile imix_static --tx-port 0 --mult 100% --duration 20
python3 ./stl_drive.py --profile 1514b       --tx-port 0 --mult 100% --duration 12
python3 ./stl_drive.py --profile 64b         --tx-port 0 --mult 100% --duration 12
```

`stl_drive.py` profiles: `<N>b` (constant frame, e.g. `64b`/`1514b`/`9000b`),
`imix_static` (static-checksum IMIX — reaches 400G), `imix` (stock, software checksum),
or any `stl/<name>.py`. `--tx-port N` concentrates all DP cores on one port.

### Required launch flags (why)

- `--no-ofed-check` — box uses inbox rdma-core, not MLNX_OFED; TRex's OFED gate
  `sys.exit`s without it.
- `--no-scapy-server` — the scapy daemon runs as user `nobody` and can't read `/home/cpacket`.

### Other setup gotchas

- **Hugepages:** default 2 GB is too small (9k MTU → big mbuf pools). Bumped to 16 GB
  (`echo 8192 > .../hugepages-2048kB/nr_hugepages`). A crashed TRex leaves stale
  `/dev/hugepages/rtemap_*` pinning pages — delete them before relaunch.
- **`pkill -f _t-rex-64`** never in an ssh command line (the pattern matches the ssh
  shell's own argv and kills the session). It's safe inside a script file (`start_trex.sh`).

---

## The two engineering wins

### 1. IMIX 400G: static packets, not software checksum

Stock `stl/imix.py` runs the TRex VM engine per packet — rewrites header fields and
**recomputes the IP checksum in software** (`fix_chksum()`) on *every* packet. At
130 Mpps that's the entire bottleneck; it capped IMIX at ~75 Gbps with CPU at 96%.

`imix_static` builds three fixed-size packets (60/590/1514 B at the 28:16:4 IMIX ratio)
as **static** packets — Scapy computes each checksum **once** at build time, so there is
zero per-packet checksum work on TX. Result: **75 G → 400 G**, CPU 96% → 45%, zero loss.

The lesson generalizes: for line-rate testing, avoid per-packet VM work (checksum
recompute, field variation). Pre-build the packet; the DP core just hands the NIC the
same buffer repeatedly.

### 2. ≥32 cores: DP core-mask shift-overflow fix

`src/stx/stl/trex_stl_streams_compiler.h` computed the core mask with a 32-bit
`int` shift (`1 << dp_core_count`). At `dp_core_count >= 32` that's undefined behavior —
on x86 the shift wraps to 0, so *any* mask looks empty and every stateless run with
≥ 32 DP cores failed with `core_mask ... generates an empty set`. Fixed to `1ULL <<`
(lines 70 and 86). This unblocks `-c 32`..`-c 46`.

Note: more cores didn't actually help beyond ~31 (see Bottleneck) — the fix is correct
but the practical sweet spot is `-c 31`.

---

## Bottleneck: why 64B can't hit 400G

400G at 64B = **595 Mpps/port**. Measured single-port ceiling ≈ **230 Mpps** — a 2.6×
gap that no software tuning closes.

**It's a packets-per-second limit, not a bits-per-second limit.** Evidence:

- **Memory bandwidth — ruled out.** During 232 Mpps of 64B, DRAM traffic measured
  ~28 MB/s (16 read + 12 write) out of ~307 GB/s available — essentially idle.
  Intel **DDIO** DMAs packets straight into/out of L3 cache; the mbuf + descriptor
  working set stays cache-resident and never touches DRAM.
  (`perf stat -a -e uncore_imc/cas_count_read/,uncore_imc/cas_count_write/`)
- **NIC descriptor path — ruled out.** mlx5 Enhanced Multi-Packet-Write / inline
  devargs (`txq_mpw_en`, `txq_inline_mpw`, `txq_inline_min`) produced no change
  (all within noise of 230 Mpps; full-inline made it worse). eMPW is already default-on
  in DPDK 25.07.
- **Raw per-core CPU — ruled out.** Per-core efficiency *falls* as cores are added
  (16c → 11.1, 31c → 7.4, 46c → 4.9 Mpps/core). Linear compute would stay flat; the
  drop is the signature of shared-resource contention.

**The actual limit:** a fixed **per-packet transaction cost** through the CPU↔NIC
pipeline — descriptor + doorbell + NIC WQE + DMA + completion — paid on the single
shared PCIe pipe to one NIC. It's per-packet, not per-byte. At 232M TX + 232M RX
(loopback) the card moves ~460M packet-DMAs/s but only ~120 Gbps of data, far under
PCIe Gen5's ~500 Gbps. The wall is **message rate**, not bandwidth.

That single ~230 Mpps/port number explains the whole scorecard:

| Frame | pps for 400G | vs ~230 Mpps ceiling |
|---|---|---|
| 9000B | 5.5 M | far under → 400G |
| 1514B | 32.5 M | under → 400G |
| IMIX (~358B) | 132 M | under → 400G ✅ |
| ~127B | ~230 M | = crossover |
| 64B | 595 M | 2.6× over → capped at 230M / 163G |

64B at 400G needs a dedicated hardware ASIC tester — packet gen/DMA in silicon,
not a CPU issuing one descriptor per packet.

---

## Scaling: how many 400G ports on this chassis

Each ConnectX-8 is **PCIe-limited to one 400G port** (Gen5 x16 ≈ 504 Gbps usable per
direction; the CX8 wants Gen6 but the board is Gen5). So **1 card = 1 × 400G line-rate port**.
x8 slots can't do 400G (x8 Gen5 ≈ 252 G).

Physical slots (`dmidecode -t slot`):

```
CPU1 SLOT1  x8  Gen5   IN USE     (x8 — no 400G)
CPU1 SLOT2  x16 Gen5   IN USE     ← ConnectX-8 (current 400G card)
CPU1 SLOT3  x16 Gen5   IN USE     ← ConnectX-5 (100G); swap for a 2nd CX8
CPU2 SLOT4  x16 Gen5   AVAILABLE  ← dead (no CPU2 installed; bus = ff)
CPU2 SLOT5  x16 Gen5   AVAILABLE  ← dead
CPU2 SLOT6  x8  Gen5   AVAILABLE  ← dead
```

**Catch:** only **one CPU is installed** (`Socket(s): 1`). The "Available" SLOT4/5/6
hang off the absent CPU2 (`0000:ff:00.0`) and are electrically dead until a 2nd CPU is added.

| Configuration | 400G IMIX line-rate ports | Aggregate | Bound by |
|---|---|---|---|
| **1 CPU (today)** | **2** | 800 G | 2 usable x16 Gen5 slots (SLOT2+SLOT3) |
| **2 CPUs** | **4** | 1.6 Tbps | 4 x16 Gen5 slots total (board ceiling) |

- **CPU cores are not the limit.** IMIX 400G ≈ 14–16 cores/port; 46 worker cores (1 CPU)
  cover 2 ports easily, ~92 (2 CPUs) cover 4.
- **With 2 CPUs, NUMA pinning is mandatory.** CPU1 slots = node0, CPU2 slots = node1.
  Each port's DP cores must be pinned to the *same socket as its card* (`socket:` per
  interface in `trex_cfg.yaml`), or cross-UPI traffic breaks DDIO locality and kills
  throughput. Also populate DIMMs on CPU2's channels.
- **Beyond 4×400G** needs a different chassis (more x16 Gen5 slots) or PCIe Gen6
  cards+board (Gen6 would also let one card drive both its ports at 400G).
- The two x8 slots can add ~250 G ports or 100 G cards for more *aggregate* below
  per-port line rate.

---

## Files

- `start_trex.sh` — launch the stateless server detached with the required flags.
- `stl_drive.py` — connect, run a profile single-port or bidirectional, report L1/pps/loss.
- `tune_mlx5.sh` — sweep mlx5 TX devargs (eMPW/inline) via a tuned `--cfg` (produced the
  negative result above).

# TRex 400G Traffic Generator — Project Report

**System:** Supermicro SSG-621E-ACR12H · 1× Xeon Platinum 8461V (48c) · Mellanox ConnectX-8 400G NIC
**Scope:** software traffic generator (TRex) — not a dedicated hardware ASIC tester.
**Status:** ✅ one 400G port at line rate, zero loss, for IMIX and frames ≥ ~197 B.

---

## Executive summary

- We stood up TRex on the ConnectX-8 box and reached **400 Gbps single-port TX at line rate, zero loss**, for IMIX and large frames — via in-house fixes to TRex (all committed to `cpacket-400g-fixes`).
- **64B cannot reach 400G** on any CPU-based generator: it needs 595 Mpps/port and the box tops out at ~230 Mpps. This is a fundamental per-packet limit, proven by measurement — not a config gap.
- The chassis scales to **2×400G today (800 Gbps)**, or **4×400G (1.6 Tbps)** with a second CPU — the board's hard ceiling.
- Cost efficiency: **~$2,500 per additional 400G port** (marginal), ~$8k/port fully loaded at 4 ports — roughly an order of magnitude cheaper per port than commercial hardware testers.
- The box can **receive/count at 400G**, but **full lossless capture-to-disk is a separate, storage-bound build**.

---

## 1. Performance Results (measured)

Single-port TX, port0↔port1 loopback, **zero packet loss**:

| Profile | Result | 400G? | Limited by |
|---|---|---|---|
| 9000B | 400 Gbps | ✅ | line rate (CPU ~2%) |
| 1514B | 400 Gbps | ✅ | line rate (CPU ~13%) |
| **IMIX** | **400 Gbps** | ✅ | line rate (CPU ~45%) |
| 64B | 163 Gbps / 230 Mpps | ❌ | packet-rate ceiling (CPU 99%) |

### Rate formula
```
T = min( 400 Gbps , 230 Mpps × (S + 20) × 8 )
```
- `S` = pps-weighted average frame size (bytes, incl. FCS); `+20` = preamble + inter-frame gap.
- 400G reached when **S ≥ ~197 B**; below that, capped at `230M × (S+20) × 8`.
- Validation: 64B → 155 G (measured ~155–163); IMIX (358 B avg) → 400 G ✅.

### The 64B limit — why it's not 400G
64B line rate needs **595 Mpps/port**; the box tops out at **~230 Mpps** regardless of frame size. Proven to be a **packet-rate limit, not bandwidth**:
- DRAM measured **~28 MB/s** during 232 Mpps (of 307 GB/s available) — idle. Intel DDIO keeps packets in L3 cache.
- NIC tuning (mlx5 eMPW / inline devargs) changed nothing; adding cores past ~31 didn't help.
- Root cause: a fixed **per-packet transaction cost** (descriptor + doorbell + DMA + completion) on the CPU↔NIC pipeline. 64B at 400G needs a hardware ASIC tester.

### Unique-packet limit (static approach)
- Full rate holds while the unique-packet set stays cache-resident: **best ~1,000 packets** (238 Mpps). Degrades past ~10K; at TRex's **20,000-stream cap** it drops to ~145 Mpps (working set spills to DRAM, ~25 GB/s).
- For massive flow diversity, use a field-engine VM with a cheap incrementing field (no checksum recompute) rather than many static streams.

---

## 2. In-House Tweaks to the Traffic Gen

Engineering changes made to get TRex working and to 400G (committed to `cpacket-400g-fixes`, under `scripts/cpacket_400g/`):

- **Static IMIX profile** *(the key win)* — stock TRex IMIX recomputes the IP checksum in software on every packet, capping it at ~75 G. Our `imix_static` builds fixed-size packets with the checksum computed **once** at build time → **75 G → 400 G**, CPU 96% → 45%.
- **≥32-core bug fix** — patched a TRex 32-bit shift overflow (`1 << n` → `1ULL << n`) that crashed *any* run with ≥32 DP cores (`core_mask … generates an empty set`).
- **Single-port TX driver** — concentrates all DP cores on one port with a right-sized core mask, so one port reaches 400G (both ports at 400G would exceed the PCIe budget).
- **Bring-up on the inbox mlx5 driver** (no MLNX_OFED): required flags `--no-ofed-check` + `--no-scapy-server`; hugepages bumped 2 GB → 16 GB with stale-page cleanup.
- **Tooling + docs committed:** `start_trex.sh`, `stl_drive.py`, `tune_mlx5.sh`, `README.md`, `RATE_FORMULA.md`.

---

## 3. Capacity & Cost

### Bandwidth per card (key constraint)
ConnectX-8 is dual-port / 800G-capable, but on this board's **PCIe Gen5 x16** slot it's capped at **~504 Gbps usable per card = one 400G port at line rate**. (PCIe Gen6 would unlock 2×400G/card.) x8 slots cannot do 400G.

### Slot / card capacity

| Config | Usable x16 Gen5 slots | Max 400G ports | Aggregate |
|---|---|---|---|
| **1 CPU (today)** | 2 | 2 | 800 Gbps |
| **2 CPUs** | 4 | 4 | 1.6 Tbps |

The 2 spare x16 slots hang off an **empty second CPU socket** — electrically dead until a 2nd CPU is installed. Currently 1 ConnectX-8 is populated (1×400G today).

### Component reference prices (2025–26, approx.)

| Item | Unit price |
|---|---|
| Xeon Platinum 8461V (48-core) | ~$4,500 (Intel list $4,491) |
| ConnectX-8 dual-port 400GbE NIC | ~$2,250–2,800 |
| DDR5-4800 32GB ECC RDIMM | ~$120–160 (×8/socket ≈ $1,000–1,300) |
| 400G DAC cable (loopback) | ~$220–300 |
| 400G optics (to a DUT) | ~$550–720 |

### Upgrade paths (incremental $ on top of the current ~$15–20k box)

| Path | Target | Adds | Est. cost |
|---|---|---|---|
| **A** | 2 × 400G (800 G) | +1 ConnectX-8 + cabling | **~$2,800–3,100** |
| **B** | 4 × 400G (1.6 T) | +3 ConnectX-8, +2nd CPU, +RAM, +cabling | **~$13,700–14,300** |

### Cost per 400 Gbps port

| Basis | $ / 400G port |
|---|---|
| **Marginal** — NIC only, slot + CPU already free | **~$2,500** |
| **Marginal on socket 2** — NIC + share of 2nd CPU & RAM | **~$5,300** |
| **Fully loaded @ 2 ports** — base box + Path A ÷ 2 | **~$9,000–11,500** |
| **Fully loaded @ 4 ports** — base box + Path B ÷ 4 | **~$7,500–8,500** |

More ports = lower $/port (the base box and CPUs amortize), so 4×400G is the most cost-efficient at **~$8k/port**. Commercial **hardware** 400G testers (Ixia/Spirent/Keysight) list well into six figures per port — this software approach is roughly **an order of magnitude cheaper per port** (trade-offs: no 64B line rate, no full capture).

---

## 4. Capture

Two different things get called "capture"; this box does one well, not the other.

**1. Receive / count at line rate — ✅ yes.** In loopback, the RX port received the full 400G stream with **zero drop** for IMIX and large frames — the NIC + DPDK RX path sustains 400G. The same ~230 Mpps/port ceiling applies to RX, so tiny-frame receive is pps-bound just like generation.

**2. Full packet capture to disk (every packet retained) — ⚠️ not with this setup as-is.**
- **TRex's built-in capture** is a bounded ring buffer (a few thousand packets, retrievable as pcap) for debug/verification — not sustained line-rate capture.
- **Sustained 400G capture-to-disk** needs ~**50 GB/s** of write bandwidth: a dedicated NVMe array (~4+ PCIe Gen5 drives in RAID0) plus a DPDK-based capture stack (TRex is not a capture tool).
- **Fit note:** the SSG-621E is a *storage* chassis (12 drive bays), so it can physically host an NVMe capture array — but that competes with NIC slots and CPU cores, and full capture is squarely cPacket's own appliance domain.

**Bottom line:** the box is a **generator that also receives/counts at 400G**; **lossless capture-to-disk at 400G is a separate, storage-bound build.**

---

## Caveats

- Line-rate 400G is for **IMIX / frames ≥ ~197 B**; pure 64B is pps-bound at ~230 Mpps — a per-port limit unchanged by more cards.
- With 2 CPUs you must **NUMA-pin** each port's cores to its card's socket and populate socket-2 DIMMs.
- Beyond 4×400G needs a different chassis (more x16 slots) or a PCIe Gen6 platform.
- Prices are ballpark (exclude labor, tax, reseller markup) — get a Supermicro/reseller quote for firm numbers.

---

## Sources

- [Intel Xeon Platinum 8461V — specs & list price](https://www.intel.com/content/www/us/en/products/sku/231741/intel-xeon-platinum-8461v-processor-97-5m-cache-2-20-ghz/specifications.html)
- [NVIDIA ConnectX-8 400GbE dual-port — pricing (Cloud Ninjas)](https://cloudninjas.com/products/nvidia-connectx-8-400gbe-vpi-dual-port-qsfp112-nic)
- [ConnectX-8 dual-400G review (ServeTheHome)](https://www.servethehome.com/nvidia-connectx-8-dual-400gbe-400g-nic-review/)
- [400G QSFP-DD / OSFP optics & DAC (FS.com)](https://www.fs.com/c/400g-qsfp-dd-osfp-3652)
- [DDR5-4800 ECC RDIMM prices (Memory.net)](https://memory.net/memory-prices/)

# TRex 400G Rate Formula (ConnectX-8, single port)

A model for predicting whether a given traffic profile hits 400G line rate on the
`cpacket-SSG-621E` box, derived from and validated against measurements. See
[README.md](README.md) for the full setup and bottleneck analysis.

There are **two independent gates**. Line rate needs *both*:
1. **Rate gate** — frame size vs the packet-rate ceiling.
2. **Residency gate** — unique-packet count vs cache.

---

## Gate 1 — throughput vs frame size

```
T  =  min( 400 Gbps ,  R_max × (S + 20) × 8 )
```

| Term | Meaning |
|---|---|
| `T` | achieved single-port throughput (bits/s, L1) |
| `S` | **pps-weighted average** Ethernet frame size in bytes, incl. 4B FCS (see below) |
| `+20` | on-wire overhead per frame = preamble (8) + inter-frame gap (12) |
| `× 8` | bytes → bits |
| `R_max` | **≈ 230 Mpps** — measured packet-rate ceiling of this box (see README → Bottleneck) |

`R_max` is a *packets-per-second* limit (a fixed per-packet transaction cost through the
CPU↔NIC pipeline). It does not depend on packet contents or size — so throughput is just
`packet-rate × average-bytes-per-packet`, capped at 400 Gbps.

### When does it reach 400G?

Line rate is reached when the pps needed for 400G is at or below `R_max`:

```
R_max × (S + 20) × 8  ≥  400e9
⇒  S  ≥  400e9 / (230e6 × 8) − 20  ≈  197 bytes
```

- **S ≥ ~197 B** → bandwidth-bound → **400 Gbps** (line rate).
- **S < ~197 B** → pps-bound → `T = 230e6 × (S + 20) × 8` (below 400G).

`~197 B` is the crossover: the frame size where 400G needs exactly `R_max` packets/s.

---

## What `S` is: the pps-weighted average

`S` is **not** one packet's size — it is the average frame size over **all** packets you
transmit, weighted by how many of each you send:

```
S  =  Σ(sizeᵢ × ppsᵢ) / Σ(ppsᵢ)
```

- **Single size / single stream** → `S` = that packet size.
- **A mix (IMIX, or many streams of different sizes)** → `S` = the weighted mean.

This is why a profile full of tiny packets can still hit 400G — the big packets "pay for"
the small ones in the average. The average must clear ~197 B (and total pps stays ≤ R_max).

---

## Validation (measured vs formula)

| Profile | S (avg, B) | Formula T | Measured | Bound |
|---|---|---|---|---|
| 64B | 64 | `230M×84×8` = **155 G** | ~155–163 G | pps |
| 128B | 128 | `230M×148×8` = **272 G** | — | pps |
| ~197B | 197 | **400 G** | — | crossover |
| IMIX | 358 | min(400G, 695G) = **400 G** | ~400 G ✅ | bandwidth |
| 1514B | 1514 | min(400G, …) = **400 G** | ~400 G ✅ | bandwidth |
| 9000B | 9000 | **400 G** | ~400 G ✅ | bandwidth |

IMIX worked example (three sizes at a 28:16:4 pps ratio):

```
S = (28·60 + 16·590 + 4·1514) / (28+16+4) = 17176 / 48 ≈ 358 B
pps for 400G = 400e9 / ((358+20)·8) = 132 Mpps  ≤  230 Mpps  → 400G ✅
```

---

## Gate 2 — unique-packet (stream) count

Gate 1 assumes `R_max` is achievable, which requires the unique-packet working set to stay
cache-resident (static packets hit line rate by living in L3, via Intel DDIO — see README).

```
N_unique  ≤  min( 20000 ,  C_eff / F(S) )
```

| Term | Meaning |
|---|---|
| `N_unique` | number of distinct packets sent (one per static stream) |
| `20000` | TRex hard cap (`MAX_STREAMS` per port) |
| `F(S)` | per-packet memory footprint ≈ `S` rounded to a 64B cache line + mbuf metadata |
| `C_eff` | effective cache working set (< 97.5 MB L3 — the DDIO/hot region) |

The gating quantity is the **total bytes** of the unique set, `Σ F(sizeᵢ)`, not the count —
a few big unique packets fill cache as fast as many small ones.

Measured, 64B single-port static:

```
1 – 1,000 pkts  → full rate (~238 Mpps peak; extra flows spread RX across queues)
~10,000         → ~207 Mpps      (cache pressure)
20,000          → ~145 Mpps      (spilled: DRAM ~25 GB/s vs ~28 MB/s at N=1)
```

Beyond a bounded set (≲ a few thousand unique packets), either use fewer distinct packets,
or generate diversity with a field-engine VM using a cheap incrementing field **without**
`fix_chksum` — one stream then makes unlimited unique packets at low CPU (the software
checksum recompute is the expensive part, not the field increment).

> Caveat: driving many separate continuous streams also adds TRex scheduler overhead on top
> of the pure cache effect, so `C_eff` is not precisely pinned. The 64B curve above is clean;
> a fully closed-form `N(S)` needs a one-stream + no-checksum-VM sweep.

---

## Combined condition

Line rate (400 Gbps) holds when **both** gates pass:

1. `S_avg ≥ ~197 B` (rate gate), **and**
2. `N_unique × F(S) ≤ C_eff` and `N_unique ≤ 20000` (residency gate).

Otherwise:
- `S_avg < 197 B` → pps-capped: `T = 230e6 × (S_avg + 20) × 8`.
- residency exceeded → `R_max` degrades (memory-latency bound), so `T` falls below the
  Gate-1 value even for large frames.

---

## Quick reference

```
R_max        ≈ 230 Mpps   (single-port packet-rate ceiling)
crossover S  ≈ 197 B       (frame incl. FCS; ≥ this → 400G)
MAX_STREAMS  = 20000       (unique static packets / port)
L3           = 97.5 MB     (cache budget for the unique set)

T = min( 400 Gbps , 230e6 × (S_avg + 20) × 8 )      [S_avg = pps-weighted mean]
```

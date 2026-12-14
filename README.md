# latency-lab

Measuring and tuning **tail latency on Linux**: how long it takes one thread to hand a message to another and get
an answer, across seven IPC transports and the usual low-latency tuning knobs, at p50 through p99.99 and max.
It also ships **`lowlat-audit`**, a dependency-free checker that tells you how far a host is from a latency-tuned
configuration and generates the fix.

```
build/pingpong --transport spsc --wait spin --cpus 2,3 --sched fifo --mlock --iters 1000000
{"transport":"spsc","wait":"spin","p50":167,"p99":250,"p999":293,"p9999":6239,"max":26583, ...}
```

## What's here

| | |
|---|---|
| `include/ll/spsc.hpp` | Bounded lock-free single-producer/single-consumer ring: acquire/release only, head and tail on separate 128-byte lines, cached opposite index so the common case touches one shared line. Stress-tested under ThreadSanitizer in CI. |
| `include/ll/histogram.hpp` | Log-linear (HdrHistogram-style) histogram: 2 shifts + an increment per sample, < 0.8% relative error (tested against exact order statistics). |
| `include/ll/clock.hpp` | Cycle counter: `rdtsc` on x86-64, `cntvct_el0` on arm64, with calibration and a measured resolution floor reported with every result. |
| `src/pingpong.cpp` | Round-trip harness over **SPSC ring, futex, eventfd, pipe, Unix socket, UDP loopback, mutex+condvar**, each with spin or blocking receive. Options for CPU pinning, `SCHED_FIFO`, `mlockall`, stack prefaulting and batched timing. |
| `scripts/matrix.py` | Resumable experiment matrix: a core-to-core heatmap, transports, and a tuning ladder on a quiet vs noisy host (stress-ng CPU and cache thrash on all other CPUs). |
| `audit/lowlat_audit.py` | 18 checks covering governor, C-states, isolcpus/nohz_full/rcu_nocbs, IRQ affinity, irqbalance, THP, NUMA balancing, swap, RT throttling, timer migration, vmstat, watchdog, clocksource, invariant TSC, SMT, mitigations, busy polling and memlock. Each check gives *why* and the exact fix. `--emit-tuned` writes a `tuned(8)` profile; `--apply --yes` applies the runtime-safe subset. |

## Results

Environment: Ubuntu 24.04 VM (OrbStack) on Apple silicon, 10 vCPUs, arm64. Medians of 3 runs × 500k round trips.
Full tables are in [results/RESULTS.md](results/RESULTS.md).

![transports](results/transports.png)

**1. There's a ~70× cliff between spinning and sleeping.** A receiver that spins on shared memory gets the message
in **125–170 ns**, while one that sleeps in the kernel takes **11–13 µs**, whatever the transport (futex, eventfd,
pipe, socket, condvar). The transport hardly matters once a thread is asleep; the wakeup does. Spinning through the
kernel (non-blocking `read` in a loop) lands in between, at 0.8–1.5 µs.

![ladder](results/ladder.png)

The same cliff shows up on x86. GitHub's CI runner (an Azure VM, TSC timer at 0.4 ns resolution) measures SPSC spin at
**80 ns** p50 and futex spin at 90 ns, against **13–20 µs** for every blocking transport.

**2. Pinning made blocking transports ~10× slower.** UDP with a blocking receive went from 1.4 µs unpinned to 13 µs
pinned. When the scheduler is free, Linux wakes the receiver *on the sender's core*: cheap and cache-hot. Pinning
forbids that, so every wakeup becomes a cross-core interrupt to a core that has gone idle. Pinning pays only when the
receiver spins.

**3. Idle CPUs are the enemy.** With stress-ng loading every *other* CPU, unpinned futex wakeups got **10× faster**
(11.8 µs → 1.2 µs p50), because busy CPUs never park in an idle state. This is the effect behind disabling C-states,
`idle=poll` and busy-polling on production latency hosts, and why `lowlat-audit` checks for them.

**4. Inside a VM, in-guest tuning can't fix the tail.** `SCHED_FIFO` and `mlockall` didn't move p99.99 on a quiet or
noisy host, and with noise the max reached milliseconds for every configuration. Those stalls are the *hypervisor*
descheduling vCPUs, which nothing inside the guest controls. That's the measured argument for bare metal (or
dedicated-host instances) in latency-sensitive trading.

**5. Core topology is invisible from a VM.** Batched ×100 to get under the 42 ns timer resolution, core-to-core
round trips span 108–174 ns with no cluster structure, and A→B often differs from B→A. vCPUs aren't tied to physical
P- or E-cores. On bare metal the same heatmap shows clear blocks for shared-cache domains and sockets.

![heatmap](results/heatmap.png)

**Measurement notes:**
* Apple silicon's counter ticks every 41.7 ns, so single-trip values are quantized to multiples of it (125, 167,
  208, …). Every JSON result carries `resolution_ns`; `--batch N` gives sub-ns resolution of the *typical* trip at
  the cost of hiding the tail.
* `spsc/block` means the receiver calls `sched_yield()` while waiting, not a true sleep.
* CI also runs every transport on GitHub's x86 runners (TSC timer) as a smoke test; shared cloud runners aren't a
  place to publish tails.

## Run it

```bash
cmake -S . -B build && cmake --build build -j && ctest --test-dir build
sudo python3 scripts/matrix.py heatmap transports ladder      # root for SCHED_FIFO / mlockall; stress-ng for noise
python3 scripts/report.py                                    # needs matplotlib
python3 audit/lowlat_audit.py --cpus 2-5                     # audit the host for those hot CPUs
python3 audit/lowlat_audit.py --emit-tuned ./profile         # tuned(8) profile with the runtime fixes
```

## Next

* Run the same matrix on a bare-metal x86 box with `isolcpus`/`nohz_full`, to quantify what boot-time isolation
  buys once the hypervisor is out of the way.
* Add a kernel-bypass row (`AF_XDP` busy-poll) and `SO_BUSY_POLL` on the UDP path.
* Have an LLM agent drive `lowlat-audit` + `pingpong` to tune a host toward a p99.99 target, and compare it with a
  human-written `tuned` profile.

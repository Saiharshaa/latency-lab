#!/usr/bin/env python3
"""lowlat-audit: how ready is this Linux host for low-latency work?

Read-only by default. Every check reports what it found, what a latency-tuned host looks like, why it matters,
and the exact fix. Standard library only; reads /proc and /sys.

    lowlat_audit.py                     # human report
    lowlat_audit.py --json              # machine-readable
    lowlat_audit.py --cpus 2-5          # judge isolation/IRQs for the CPUs your hot threads will use
    lowlat_audit.py --emit-tuned DIR    # write a tuned(8) profile with the runtime fixes
    sudo lowlat_audit.py --apply --yes  # apply the runtime-safe fixes now (not boot parameters)
"""

import argparse
import glob
import json
import os
import platform
import re
import resource
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field

PASS, WARN, FAIL, INFO, NA = "PASS", "WARN", "FAIL", "INFO", "N/A"


@dataclass
class Check:
    id: str
    title: str
    status: str
    found: str
    want: str
    why: str
    fix: str = ""
    apply: list[str] = field(default_factory=list)  # runtime-safe shell commands for --apply
    tuned: dict = field(default_factory=dict)  # {section: {key: value}} for --emit-tuned


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def sysctl(name):
    return read("/proc/sys/" + name.replace(".", "/"))


def parse_cpulist(s):
    out = set()
    for part in (s or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-")
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


def cmdline_param(name):
    for tok in (read("/proc/cmdline") or "").split():
        if tok == name or tok.startswith(name + "="):
            return tok.partition("=")[2] or True
    return None


def svc_active(name):
    if not shutil.which("systemctl"):
        return None
    r = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True)
    return r.stdout.strip() == "active"


# ------------------------------------------------------------------ checks


def checks(hot_cpus):
    arch = platform.machine()
    ncpu = os.cpu_count() or 1
    hot_desc = f"CPUs {sorted(hot_cpus)}" if hot_cpus else "the hot CPUs (pass --cpus)"
    out = []

    # CPU frequency
    govs = {read(p) for p in glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor")}
    govs.discard(None)
    if not govs:
        out.append(Check("governor", "CPU frequency governor", NA, "no cpufreq (VM or fixed-frequency CPU)",
                         "performance", "Frequency ramps add microseconds of jitter after idle periods."))
    else:
        ok = govs == {"performance"}
        out.append(Check("governor", "CPU frequency governor", PASS if ok else FAIL, ",".join(sorted(govs)),
                         "performance", "Frequency ramps add microseconds of jitter after idle periods.",
                         "cpupower frequency-set -g performance",
                         [] if ok else ["for g in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; "
                                        "do echo performance > $g; done"],
                         {"cpu": {"governor": "performance"}}))

    # C-states
    deep = []
    for st in glob.glob("/sys/devices/system/cpu/cpu0/cpuidle/state*"):
        lat = int(read(st + "/latency", "0") or 0)
        if lat > 10 and read(st + "/disable") == "0":
            deep.append(f"{read(st + '/name')}({lat}us)")
    if not glob.glob("/sys/devices/system/cpu/cpu0/cpuidle/state*"):
        status, found = NA, "no cpuidle states exposed (VM?)"
    elif cmdline_param("idle") == "poll" or cmdline_param("intel_idle.max_cstate") in ("0", "1") or not deep:
        status, found = PASS, "deep C-states disabled"
    else:
        status, found = FAIL, "enabled: " + ", ".join(deep)
    out.append(Check("cstates", "Deep CPU idle states", status, found, "no idle state with exit latency > 10 us",
                     "Waking a core from a deep C-state costs tens to hundreds of microseconds: the classic "
                     "first-packet-after-quiet-period spike.",
                     "boot: intel_idle.max_cstate=1 processor.max_cstate=1 (or hold /dev/cpu_dma_latency at 0)",
                     tuned={"cpu": {"force_latency": "cstate.id_no_zero:1|3"}}))

    # Isolation
    iso = parse_cpulist(read("/sys/devices/system/cpu/isolated", ""))
    # Kernels from 4.2 until late 2025 print the literal "(null)" here when nohz_full= isn't set.
    nohz_raw = read("/sys/devices/system/cpu/nohz_full", "")
    nohz = parse_cpulist("" if nohz_raw == "(null)" else nohz_raw)
    rcu = cmdline_param("rcu_nocbs")
    target = hot_cpus or iso
    missing = sorted(target - iso) if target else []
    if not target:
        status, found = WARN, "no CPUs isolated"
    elif missing:
        status, found = FAIL, f"isolated={sorted(iso) or 'none'}; not isolated: {missing}"
    else:
        status, found = PASS, f"isolated={sorted(iso)} nohz_full={sorted(nohz) or 'none'} rcu_nocbs={rcu or 'none'}"
    out.append(Check("isolation", "CPU isolation for hot threads", status, found,
                     f"{hot_desc} in isolcpus, nohz_full and rcu_nocbs",
                     "Without isolation the scheduler, timer ticks and RCU callbacks still land on the hot cores.",
                     "boot: isolcpus=managed_irq,domain,<cpus> nohz_full=<cpus> rcu_nocbs=<cpus>"))

    # irqbalance + IRQ placement
    ib = svc_active("irqbalance")
    out.append(Check("irqbalance", "irqbalance daemon", NA if ib is None else (WARN if ib else PASS),
                     "unknown" if ib is None else ("running" if ib else "not running"),
                     "stopped once IRQs are pinned by hand",
                     "irqbalance periodically re-spreads interrupts, including onto cores you isolated.",
                     "systemctl disable --now irqbalance", ["systemctl disable --now irqbalance"] if ib else []))
    if target:
        bad = []
        for d in glob.glob("/proc/irq/[0-9]*"):
            cpus = parse_cpulist(read(d + "/effective_affinity_list") or read(d + "/smp_affinity_list", ""))
            if cpus & target and len(cpus) < ncpu:
                bad.append(os.path.basename(d))
        out.append(Check("irq_affinity", "Interrupts routed to hot CPUs", FAIL if bad else PASS,
                         f"{len(bad)} IRQs can fire on {sorted(target)}" + (f" (e.g. {', '.join(bad[:6])})" if bad else ""),
                         "no device IRQs on hot CPUs",
                         "Each interrupt preempts the hot thread for a few microseconds.",
                         "echo <housekeeping-cpus> > /proc/irq/<n>/smp_affinity_list (except the NIC queue you poll)"))

    # Memory
    thp = read("/sys/kernel/mm/transparent_hugepage/enabled", "")
    m = re.search(r"\[(\w+)\]", thp or "")
    thp_mode = m.group(1) if m else "n/a"
    out.append(Check("thp", "Transparent huge pages", PASS if thp_mode in ("never", "madvise") else WARN, thp_mode,
                     "madvise or never", "khugepaged compaction and THP faults cause millisecond-scale stalls.",
                     "echo madvise > /sys/kernel/mm/transparent_hugepage/enabled",
                     ["echo madvise > /sys/kernel/mm/transparent_hugepage/enabled",
                      "echo never > /sys/kernel/mm/transparent_hugepage/defrag"] if thp_mode == "always" else [],
                     {"vm": {"transparent_hugepages": "madvise"}}))
    numa_nodes = len(glob.glob("/sys/devices/system/node/node[0-9]*"))
    nb = sysctl("kernel.numa_balancing")
    out.append(Check("numa_balancing", "Automatic NUMA balancing",
                     NA if nb is None else (PASS if nb == "0" else (WARN if numa_nodes > 1 else INFO)),
                     "n/a" if nb is None else f"{nb} ({numa_nodes} NUMA node{'s' * (numa_nodes != 1)})", "0",
                     "The kernel unmaps pages to sample access patterns: page faults in the hot path.",
                     "sysctl -w kernel.numa_balancing=0", ["sysctl -w kernel.numa_balancing=0"] if nb == "1" else [],
                     {"sysctl": {"kernel.numa_balancing": "0"}}))
    sw = sysctl("vm.swappiness")
    swaps = (read("/proc/swaps", "") or "").splitlines()[1:]
    out.append(Check("swap", "Swap", PASS if not swaps or (sw and int(sw) <= 10) else WARN,
                     f"swappiness={sw}, {len(swaps)} swap device(s)", "no swap, or swappiness <= 10",
                     "A swapped-out page in the hot path is a disk read.", "sysctl -w vm.swappiness=1; swapoff -a",
                     ["sysctl -w vm.swappiness=1"] if sw and int(sw) > 10 else [],
                     {"sysctl": {"vm.swappiness": "1"}}))
    hp = re.search(r"HugePages_Total:\s+(\d+)", read("/proc/meminfo", "") or "")
    out.append(Check("hugepages", "Reserved huge pages", PASS if hp and int(hp.group(1)) > 0 else INFO,
                     f"{hp.group(1) if hp else 0} reserved", "> 0 if the app maps its buffers on huge pages",
                     "Fewer TLB misses for large order books and ring buffers.",
                     "sysctl -w vm.nr_hugepages=<n> (or hugepages=<n> at boot)"))
    mem = resource.getrlimit(resource.RLIMIT_MEMLOCK)[0]
    out.append(Check("memlock", "Locked-memory limit (this shell)", PASS if mem == resource.RLIM_INFINITY else WARN,
                     "unlimited" if mem == resource.RLIM_INFINITY else f"{mem // 1024} KiB", "unlimited",
                     "mlockall() needs it to keep the process's pages resident.",
                     "LimitMEMLOCK=infinity in the service unit, or memlock in /etc/security/limits.d"))

    # Scheduler / kernel housekeeping
    rt, per = sysctl("kernel.sched_rt_runtime_us"), sysctl("kernel.sched_rt_period_us")
    if rt is None or per is None:
        st, found, why = NA, "n/a", "Real-time throttling not exposed by this kernel."
    else:
        rt_i, per_i = int(rt), int(per)
        unthrottled = rt_i < 0 or rt_i >= per_i
        stall_ms = 0 if unthrottled else (per_i - rt_i) / 1000
        st = PASS if unthrottled else WARN
        found = f"runtime={rt} us per {per} us" + ("" if unthrottled else f" -> RT threads paused {stall_ms:.0f} ms/period")
        why = ("SCHED_FIFO threads are forcibly paused for (period - runtime) every period, so a busy-spinning RT "
               "thread takes a guaranteed stall" + (f" of {stall_ms:.0f} ms here." if not unthrottled else "."))
    out.append(Check("rt_throttle", "Real-time throttling", st, found, "-1 (or runtime >= period) on isolated hot cores",
                     why, "sysctl -w kernel.sched_rt_runtime_us=-1 (only with isolated cores, or a spinner can hang a CPU)",
                     tuned={"sysctl": {"kernel.sched_rt_runtime_us": "-1"}}))
    tm = sysctl("kernel.timer_migration")
    out.append(Check("timer_migration", "Timer migration", PASS if tm == "0" else WARN, str(tm), "0",
                     "Lets the kernel move timers onto busy cores; turning it off keeps them on housekeeping CPUs.",
                     "sysctl -w kernel.timer_migration=0", ["sysctl -w kernel.timer_migration=0"] if tm == "1" else [],
                     {"sysctl": {"kernel.timer_migration": "0"}}))
    si = sysctl("vm.stat_interval")
    out.append(Check("vmstat", "vmstat update interval", PASS if si and int(si) >= 10 else WARN, f"{si}s", ">= 10 s",
                     "A per-CPU vmstat work item interrupts every core each interval.", "sysctl -w vm.stat_interval=10",
                     ["sysctl -w vm.stat_interval=10"] if si and int(si) < 10 else [],
                     {"sysctl": {"vm.stat_interval": "10"}}))
    wd = sysctl("kernel.watchdog")
    out.append(Check("watchdog", "Soft/NMI lockup watchdog", NA if wd is None else (PASS if wd == "0" else INFO),
                     "n/a" if wd is None else wd,
                     "0 on dedicated latency hosts (keep it on general-purpose hosts)",
                     "Periodic hrtimer and NMI on every CPU.", "sysctl -w kernel.watchdog=0 (or nowatchdog at boot)",
                     tuned={"sysctl": {"kernel.watchdog": "0"}}))

    # Clocks
    cs = read("/sys/devices/system/clocksource/clocksource0/current_clocksource", "?")
    good = {"x86_64": "tsc", "aarch64": "arch_sys_counter"}.get(arch)
    out.append(Check("clocksource", "Clocksource", PASS if cs == good else (WARN if good else INFO), cs,
                     good or "the CPU's native counter",
                     "A slow clocksource (hpet, xen, acpi_pm) turns every clock_gettime into a syscall or MMIO read.",
                     f"echo {good} > /sys/devices/system/clocksource/clocksource0/current_clocksource" if good else ""))
    if arch == "x86_64":
        flags = set(re.findall(r"^flags\s*:\s*(.*)$", read("/proc/cpuinfo", "") or "", re.M)[0].split())
        inv = {"constant_tsc", "nonstop_tsc"} <= flags
        out.append(Check("tsc", "Invariant TSC", PASS if inv else FAIL, "invariant" if inv else "not invariant",
                         "constant_tsc + nonstop_tsc", "RDTSC timestamps are only comparable across cores and "
                         "C-states if the TSC is invariant.", "pick hardware/VM type with invariant TSC"))
    smt = read("/sys/devices/system/cpu/smt/active")
    out.append(Check("smt", "SMT / hyper-threading", INFO if smt == "1" else PASS,
                     {"1": "on", "0": "off"}.get(smt, "n/a"), "off, or hot threads' siblings left idle",
                     "A busy sibling thread shares the core's caches and execution units.",
                     "boot: nosmt, or keep sibling CPUs out of the workload"))
    mit = cmdline_param("mitigations")
    out.append(Check("mitigations", "CPU vulnerability mitigations", INFO, f"mitigations={mit or 'default'}",
                     "a deliberate, documented choice",
                     "Some mitigations add cost to every syscall/context switch; disabling them is a security "
                     "trade-off for the firm's security team, not a default.", ""))
    bp = sysctl("net.core.busy_poll")
    out.append(Check("busy_poll", "Socket busy polling", NA if bp is None else INFO,
                     "n/a" if bp is None else f"busy_poll={bp} busy_read={sysctl('net.core.busy_read')}",
                     "set per socket (SO_BUSY_POLL) for kernel-stack market-data sockets",
                     "Busy polling skips the interrupt + wakeup path for the sockets that need it.",
                     "setsockopt(SO_BUSY_POLL, 50) on the hot socket, or sysctl net.core.busy_read=50"))
    return out


# ------------------------------------------------------------------ output


def report(cs, host):
    w = {PASS: 0, WARN: 0, FAIL: 0, INFO: 0, NA: 0}
    for c in cs:
        w[c.status] += 1
    lines = [f"lowlat-audit: {host}", ""]
    for c in cs:
        lines.append(f"[{c.status:4}] {c.title}: {c.found}")
        if c.status in (WARN, FAIL):
            lines.append(f"        want: {c.want}")
            lines.append(f"        why : {c.why}")
            if c.fix:
                lines.append(f"        fix : {c.fix}")
    lines += ["", "  ".join(f"{k}={v}" for k, v in w.items())]
    return "\n".join(lines)


def emit_tuned(cs, d):
    os.makedirs(d, exist_ok=True)
    sections = {}
    for c in cs:
        if c.status in (WARN, FAIL):
            for sec, kv in c.tuned.items():
                sections.setdefault(sec, {}).update(kv)
    body = ["[main]", "summary=Low-latency profile generated by lowlat-audit", "include=network-latency", ""]
    for sec, kv in sections.items():
        body.append(f"[{sec}]")
        body += [f"{k}={v}" for k, v in kv.items()]
        body.append("")
    path = os.path.join(d, "tuned.conf")
    with open(path, "w") as f:
        f.write("\n".join(body))
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cpus", default="", help="CPUs the hot threads will run on, e.g. 2-5")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--apply", action="store_true", help="apply runtime-safe fixes (needs --yes and root)")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--emit-tuned", metavar="DIR")
    a = ap.parse_args()
    if platform.system() != "Linux":
        sys.exit("lowlat-audit only runs on Linux")
    cs = checks(parse_cpulist(a.cpus))
    host = f"{platform.node()} {platform.machine()} kernel {platform.release()}, {os.cpu_count()} CPUs"
    if a.json:
        print(json.dumps({"host": host, "checks": [asdict(c) for c in cs]}, indent=1))
    else:
        print(report(cs, host))
    if a.emit_tuned:
        print("\nwrote", emit_tuned(cs, a.emit_tuned), "-> install to /etc/tuned/lowlat/ and run: tuned-adm profile lowlat")
    if a.apply:
        cmds = [cmd for c in cs for cmd in c.apply]
        if not cmds:
            print("\nnothing to apply at runtime (remaining items need boot parameters or hardware choices)")
        elif not a.yes:
            print("\nwould run (re-run with --yes):\n  " + "\n  ".join(cmds))
        else:
            if os.geteuid() != 0:
                sys.exit("--apply needs root")
            for cmd in cmds:
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
                print(f"{'ok  ' if r.returncode == 0 else 'FAIL'} {cmd}" + (f"  ({r.stderr.strip()})" if r.returncode else ""))
    return 1 if any(c.status == FAIL for c in cs) else 0


if __name__ == "__main__":
    sys.exit(main())

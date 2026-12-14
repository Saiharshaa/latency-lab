// Cheap, monotonic cycle counter with a one-time calibration to nanoseconds.
//   x86-64 : RDTSC (invariant TSC assumed; checked by lowlat-audit)
//   arm64  : CNTVCT_EL0, frequency from CNTFRQ_EL0 (24 MHz on Apple silicon -> ~42 ns resolution)
//   other  : clock_gettime(CLOCK_MONOTONIC_RAW)
#pragma once
#include <chrono>
#include <cstdint>
#include <ctime>
#include <thread>

namespace ll {

inline uint64_t ticks() noexcept {
#if defined(__x86_64__)
    uint32_t lo, hi;
    asm volatile("rdtsc" : "=a"(lo), "=d"(hi));
    return (uint64_t(hi) << 32) | lo;
#elif defined(__aarch64__)
    uint64_t v;
    asm volatile("isb; mrs %0, cntvct_el0" : "=r"(v) : : "memory");
    return v;
#else
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return uint64_t(ts.tv_sec) * 1'000'000'000ull + uint64_t(ts.tv_nsec);
#endif
}

inline uint64_t mono_ns() noexcept {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return uint64_t(ts.tv_sec) * 1'000'000'000ull + uint64_t(ts.tv_nsec);
}

// Nanoseconds per tick, measured against CLOCK_MONOTONIC_RAW (arm64 reads the architected frequency directly).
inline double ns_per_tick() {
#if defined(__aarch64__)
    uint64_t f;
    asm volatile("mrs %0, cntfrq_el0" : "=r"(f));
    return 1e9 / double(f);
#elif defined(__x86_64__)
    const uint64_t n0 = mono_ns(), t0 = ticks();
    std::this_thread::sleep_for(std::chrono::milliseconds(200));
    const uint64_t n1 = mono_ns(), t1 = ticks();
    return double(n1 - n0) / double(t1 - t0);
#else
    return 1.0;
#endif
}

// Smallest observable step of the counter, in ns: the floor under every measurement in this run.
inline double resolution_ns(double nspt) {
    uint64_t best = ~0ull;
    for (int i = 0; i < 1000; ++i) {
        uint64_t a = ticks(), b;
        do { b = ticks(); } while (b == a);
        if (b - a < best) best = b - a;
    }
    return double(best) * nspt;
}

}  // namespace ll

// Producer/consumer stress: every value arrives exactly once and in order. Built with -fsanitize=thread in CI.
#include <cassert>
#include <cstdio>
#include <thread>
#include "ll/spsc.hpp"

int main() {
    constexpr uint64_t N = 5'000'000;
    static ll::Spsc<uint64_t, 64> q;  // tiny capacity: exercises the full/empty paths constantly
    std::thread prod([] { for (uint64_t i = 0; i < N; ++i) while (!q.try_push(i)) ll::cpu_relax(); });
    uint64_t expect = 0, v;
    while (expect < N) {
        if (q.try_pop(v)) { assert(v == expect); ++expect; }
        else ll::cpu_relax();
    }
    prod.join();
    assert(!q.try_pop(v));
    std::puts("spsc OK");
}

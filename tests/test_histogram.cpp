#include <cassert>
#include <cmath>
#include <cstdio>
#include <memory>
#include <random>
#include <vector>
#include <algorithm>
#include "ll/histogram.hpp"

int main() {
    // bucket bounds are monotonic and every value lands in a bucket whose upper edge is >= value
    for (uint64_t v : {0ull, 1ull, 127ull, 128ull, 129ull, 255ull, 256ull, 1000ull, 123456789ull, (1ull << 39)}) {
        auto i = ll::Histogram::index(v);
        assert(ll::Histogram::upper(i) >= v);
        assert(i == 0 || ll::Histogram::upper(i - 1) < v);
    }
    // quantiles within the advertised relative error (1/128) of exact order statistics
    std::mt19937_64 rng(42);
    std::lognormal_distribution<double> d(6.0, 1.2);
    std::vector<uint64_t> xs(2'000'000);
    auto h = std::make_unique<ll::Histogram>();
    for (auto& x : xs) { x = uint64_t(d(rng)) + 1; h->record(x); }
    std::sort(xs.begin(), xs.end());
    for (double q : {0.5, 0.9, 0.99, 0.999, 0.9999}) {
        uint64_t exact = xs[size_t(std::ceil(q * xs.size())) - 1], got = h->quantile(q);
        double rel = std::fabs(double(got) - double(exact)) / double(exact);
        std::printf("q=%.4f exact=%llu hist=%llu rel=%.4f\n", q, (unsigned long long)exact, (unsigned long long)got, rel);
        assert(got >= exact && rel <= 1.0 / 128 + 1e-9);
    }
    assert(h->max() == xs.back() && h->min() == xs.front());
    std::puts("histogram OK");
}

// Log-linear latency histogram (HdrHistogram-style): values bucketed by power of two, each power split into
// 2^kSubBits linear sub-buckets, so relative error is < 1 / 2^kSubBits (~0.8% at kSubBits = 7).
// Recording is two shifts and an increment: no allocation, safe in a hot loop.
#pragma once
#include <algorithm>
#include <array>
#include <bit>
#include <cstdint>
#include <cstdio>
#include <string>

namespace ll {

class Histogram {
public:
    static constexpr int kSubBits = 7;
    static constexpr uint64_t kSub = 1ull << kSubBits;
    static constexpr int kMaxPow = 40;  // up to ~1.1e12 ns (~18 min)
    static constexpr size_t kBuckets = (kMaxPow + 1) * kSub;

    void record(uint64_t v) noexcept {
        ++counts_[index(v)];
        ++n_;
        sum_ += v;
        if (v < min_) min_ = v;
        if (v > max_) max_ = v;
    }

    uint64_t count() const noexcept { return n_; }
    uint64_t min() const noexcept { return n_ ? min_ : 0; }
    uint64_t max() const noexcept { return max_; }
    double mean() const noexcept { return n_ ? double(sum_) / double(n_) : 0.0; }

    // Value at quantile q in [0, 1]: the upper edge of the bucket holding the ceil(q * n)-th sample.
    uint64_t quantile(double q) const noexcept {
        if (n_ == 0) return 0;
        const uint64_t rank = std::max<uint64_t>(1, uint64_t(q * double(n_) + 0.999999));
        uint64_t seen = 0;
        for (size_t i = 0; i < kBuckets; ++i) {
            seen += counts_[i];
            if (seen >= rank) return std::min(upper(i), max_);
        }
        return max_;
    }

    void merge(const Histogram& o) noexcept {
        for (size_t i = 0; i < kBuckets; ++i) counts_[i] += o.counts_[i];
        n_ += o.n_;
        sum_ += o.sum_;
        min_ = std::min(min_, o.min_);
        max_ = std::max(max_, o.max_);
    }

    // Non-empty buckets as JSON [[upper_ns, count], ...] for plotting.
    std::string buckets_json() const {
        std::string s = "[";
        char buf[64];
        bool first = true;
        for (size_t i = 0; i < kBuckets; ++i) {
            if (!counts_[i]) continue;
            std::snprintf(buf, sizeof buf, "%s[%llu,%llu]", first ? "" : ",", (unsigned long long)upper(i),
                          (unsigned long long)counts_[i]);
            s += buf;
            first = false;
        }
        return s + "]";
    }

    static size_t index(uint64_t v) noexcept {
        if (v < kSub) return size_t(v);  // exact below 2^kSubBits
        const int p = 63 - std::countl_zero(v);  // floor(log2 v) >= kSubBits
        const int shift = p - kSubBits;
        const size_t i = size_t(p - kSubBits + 1) * kSub + size_t((v >> shift) - kSub);
        return std::min(i, kBuckets - 1);
    }

    static uint64_t upper(size_t i) noexcept {
        if (i < kSub) return i;
        const size_t block = i / kSub, sub = i % kSub;  // block >= 1
        const int shift = int(block) - 1;
        return ((kSub + sub + 1) << shift) - 1;
    }

private:
    std::array<uint64_t, kBuckets> counts_{};
    uint64_t n_ = 0, sum_ = 0, min_ = ~0ull, max_ = 0;
};

}  // namespace ll

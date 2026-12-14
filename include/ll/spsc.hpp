// Bounded single-producer / single-consumer ring buffer.
//  * head and tail live on separate cache lines (no false sharing between producer and consumer)
//  * each side keeps a cached copy of the other side's index and only re-reads the shared one when the
//    cache says full/empty, so the common case touches one shared cache line per operation
//  * acquire/release ordering only; no locks, no RMW instructions
#pragma once
#include <atomic>
#include <cstddef>
#include <type_traits>

namespace ll {

// x86 lines are 64 bytes but the adjacent-line prefetcher pulls pairs; Apple M-series uses 128-byte coherence
// granules. Padding to 128 avoids false sharing on both. (std::hardware_destructive_interference_size is not
// ABI-stable across compilers, so it isn't used.)
inline constexpr size_t kPad = 128;

template <typename T, size_t N>
class Spsc {
    static_assert(N >= 2 && (N & (N - 1)) == 0, "capacity must be a power of two");
    static_assert(std::is_trivially_copyable_v<T>);

public:
    bool try_push(const T& v) noexcept {
        const size_t t = tail_.load(std::memory_order_relaxed);
        if (t - head_cache_ == N) {
            head_cache_ = head_.load(std::memory_order_acquire);
            if (t - head_cache_ == N) return false;  // full
        }
        buf_[t & (N - 1)] = v;
        tail_.store(t + 1, std::memory_order_release);
        return true;
    }

    bool try_pop(T& out) noexcept {
        const size_t h = head_.load(std::memory_order_relaxed);
        if (h == tail_cache_) {
            tail_cache_ = tail_.load(std::memory_order_acquire);
            if (h == tail_cache_) return false;  // empty
        }
        out = buf_[h & (N - 1)];
        head_.store(h + 1, std::memory_order_release);
        return true;
    }

private:
    alignas(kPad) std::atomic<size_t> head_{0};  // written by consumer
    alignas(kPad) size_t tail_cache_ = 0;         // consumer's view of tail
    alignas(kPad) std::atomic<size_t> tail_{0};  // written by producer
    alignas(kPad) size_t head_cache_ = 0;         // producer's view of head
    alignas(kPad) T buf_[N];
};

inline void cpu_relax() noexcept {
#if defined(__x86_64__)
    __builtin_ia32_pause();
#elif defined(__aarch64__)
    asm volatile("yield" ::: "memory");
#endif
}

}  // namespace ll

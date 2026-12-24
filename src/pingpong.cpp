// pingpong: core-to-core round-trip latency over different IPC transports.
//
// Thread A sends a sequence number to thread B, B echoes it, A timestamps the round trip.
// One JSON object per run goes to stdout:
//   pingpong --transport spsc --wait spin --cpus 2,3 --sched fifo --mlock --iters 1000000
#include <fcntl.h>
#include <linux/futex.h>
#include <netinet/in.h>
#include <pthread.h>
#include <sched.h>
#include <sys/eventfd.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>

#include "ll/clock.hpp"
#include "ll/histogram.hpp"
#include "ll/spsc.hpp"

namespace {

struct Opts {
    std::string transport = "spsc", wait = "spin", sched = "other";
    int cpu_a = -1, cpu_b = -1, prio = 50;
    bool mlock = false;
    uint64_t iters = 1'000'000, warmup = 100'000, batch = 1;
    std::string label;
};

[[noreturn]] void die(const std::string& m) {
    std::fprintf(stderr, "pingpong: %s%s%s\n", m.c_str(), errno ? ": " : "", errno ? std::strerror(errno) : "");
    std::exit(2);
}

// ------------------------------------------------------------------ transports
// Each transport is one bidirectional channel: A->B and B->A, carrying a uint64 sequence number.
struct Channel {
    virtual ~Channel() = default;
    virtual void send(int side, uint64_t v) = 0;  // side 0 = A sends to B, side 1 = B sends to A
    virtual uint64_t recv(int side) = 0;          // side 0 = A receives from B, side 1 = B from A
};

struct SpscChannel : Channel {
    ll::Spsc<uint64_t, 1024> ab, ba;
    bool spin;
    explicit SpscChannel(bool s) : spin(s) {}
    void send(int side, uint64_t v) override {
        auto& q = side == 0 ? ab : ba;
        while (!q.try_push(v)) ll::cpu_relax();
    }
    uint64_t recv(int side) override {
        auto& q = side == 0 ? ba : ab;
        uint64_t v;
        while (!q.try_pop(v)) {
            if (spin) ll::cpu_relax();
            else std::this_thread::yield();
        }
        return v;
    }
};

long futex(std::atomic<uint32_t>* a, int op, uint32_t val) {
    return syscall(SYS_futex, reinterpret_cast<uint32_t*>(a), op | FUTEX_PRIVATE_FLAG, val, nullptr, nullptr, 0);
}

struct FutexChannel : Channel {
    // One 32-bit word per direction holding the low bits of the latest value. The sender bumps it and wakes;
    // the receiver spins briefly (if allowed) then sleeps in the kernel until the word changes.
    alignas(ll::kPad) std::atomic<uint32_t> w[2]{};
    alignas(ll::kPad) uint32_t seen[2]{};
    bool spin;
    explicit FutexChannel(bool s) : spin(s) {}
    void send(int side, uint64_t v) override {
        w[side].store(uint32_t(v) + 1, std::memory_order_release);
        if (!spin) futex(&w[side], FUTEX_WAKE, 1);
    }
    uint64_t recv(int side) override {
        auto& word = w[1 - side];
        uint32_t cur;
        while ((cur = word.load(std::memory_order_acquire)) == seen[side]) {
            if (spin) ll::cpu_relax();
            else futex(&word, FUTEX_WAIT, cur);
        }
        seen[side] = cur;
        return uint64_t(cur - 1);
    }
};

struct CondvarChannel : Channel {
    std::mutex m[2];
    std::condition_variable cv[2];
    uint64_t val[2]{};
    bool full[2]{};
    void send(int side, uint64_t v) override {
        {
            std::lock_guard g(m[side]);
            val[side] = v;
            full[side] = true;
        }
        cv[side].notify_one();
    }
    uint64_t recv(int side) override {
        const int d = 1 - side;
        std::unique_lock g(m[d]);
        cv[d].wait(g, [&] { return full[d]; });
        full[d] = false;
        return val[d];
    }
};

// fd-based transports: fds[side] is what `side` writes to; rfds[side] is what `side` reads from.
struct FdChannel : Channel {
    int wfd[2]{-1, -1}, rfd[2]{-1, -1};
    bool spin, dgram;
    FdChannel(bool s, bool d) : spin(s), dgram(d) {}
    ~FdChannel() override {
        for (int f : {wfd[0], wfd[1], rfd[0], rfd[1]})
            if (f >= 0) close(f);
    }
    void nonblock_reads() {
        if (!spin) return;
        for (int f : rfd) {
            // if this failed silently, a "spin" run would measure blocking reads
            const int fl = fcntl(f, F_GETFL);
            if (fl < 0 || fcntl(f, F_SETFL, fl | O_NONBLOCK)) die("fcntl(O_NONBLOCK)");
        }
    }
    void send(int side, uint64_t v) override {
        if (write(wfd[side], &v, sizeof v) != sizeof v) die("write");
    }
    uint64_t recv(int side) override {
        uint64_t v;
        for (;;) {
            ssize_t n = read(rfd[side], &v, sizeof v);
            if (n == sizeof v) return v;
            if (n < 0 && (errno == EAGAIN || errno == EINTR)) {
                errno = 0;
                continue;
            }
            die("read");
        }
    }
};

std::unique_ptr<Channel> make_channel(const Opts& o) {
    const bool spin = o.wait == "spin";
    const std::string& t = o.transport;
    if (t == "spsc") return std::make_unique<SpscChannel>(spin);
    if (t == "futex") return std::make_unique<FutexChannel>(spin);
    if (t == "condvar") {
        if (spin) die("condvar has no spin mode; use --wait block");
        return std::make_unique<CondvarChannel>();
    }
    auto c = std::make_unique<FdChannel>(spin, t != "pipe");
    if (t == "pipe") {
        int ab[2], ba[2];
        if (pipe(ab) || pipe(ba)) die("pipe");
        c->wfd[0] = ab[1]; c->rfd[1] = ab[0];
        c->wfd[1] = ba[1]; c->rfd[0] = ba[0];
    } else if (t == "eventfd") {
        // eventfd carries a counter, not a payload: values are summed. Echoing seq+1 keeps it non-zero and exact
        // because every write is consumed before the next one is made (strict ping-pong).
        struct EvChannel : FdChannel {
            using FdChannel::FdChannel;
            void send(int side, uint64_t v) override { FdChannel::send(side, v + 1); }
            uint64_t recv(int side) override { return FdChannel::recv(side) - 1; }
        };
        auto e = std::make_unique<EvChannel>(spin, true);
        int ab = eventfd(0, 0), ba = eventfd(0, 0);
        if (ab < 0 || ba < 0) die("eventfd");
        e->wfd[0] = ab; e->rfd[1] = ab;
        e->wfd[1] = ba; e->rfd[0] = dup(ba);
        e->rfd[1] = dup(ab);
        if (e->rfd[0] < 0 || e->rfd[1] < 0) die("dup");
        e->nonblock_reads();
        return e;
    } else if (t == "unix") {
        int sv[2];
        if (socketpair(AF_UNIX, SOCK_DGRAM, 0, sv)) die("socketpair");
        c->wfd[0] = sv[0]; c->rfd[0] = dup(sv[0]);
        c->wfd[1] = sv[1]; c->rfd[1] = dup(sv[1]);
    } else if (t == "udp") {
        int s[2];
        sockaddr_in addr[2]{};
        for (int i = 0; i < 2; ++i) {
            s[i] = socket(AF_INET, SOCK_DGRAM, 0);
            if (s[i] < 0) die("socket");
            addr[i].sin_family = AF_INET;
            addr[i].sin_addr.s_addr = htonl(INADDR_LOOPBACK);
            if (bind(s[i], reinterpret_cast<sockaddr*>(&addr[i]), sizeof addr[i])) die("bind");
            socklen_t len = sizeof addr[i];
            if (getsockname(s[i], reinterpret_cast<sockaddr*>(&addr[i]), &len)) die("getsockname");
        }
        for (int i = 0; i < 2; ++i)
            if (connect(s[i], reinterpret_cast<sockaddr*>(&addr[1 - i]), sizeof addr[1 - i])) die("connect");
        c->wfd[0] = s[0]; c->rfd[0] = dup(s[0]);
        c->wfd[1] = s[1]; c->rfd[1] = dup(s[1]);
    } else {
        die("unknown transport " + t);
    }
    if (c->rfd[0] < 0 || c->rfd[1] < 0) die("dup");
    c->nonblock_reads();
    return c;
}

// ------------------------------------------------------------------ thread setup

void setup_thread(int cpu, const Opts& o) {
    if (cpu >= 0) {
        cpu_set_t set;
        CPU_ZERO(&set);
        CPU_SET(cpu, &set);
        // pthread_* return the error number instead of setting errno; hand it to die() so the reason is printed
        if ((errno = pthread_setaffinity_np(pthread_self(), sizeof set, &set))) die("setaffinity");
    }
    if (o.sched == "fifo") {
        sched_param p{};
        p.sched_priority = o.prio;
        if ((errno = pthread_setschedparam(pthread_self(), SCHED_FIFO, &p))) die("SCHED_FIFO (needs CAP_SYS_NICE)");
    }
    volatile char stack[64 * 1024];  // prefault the stack we'll use so the hot loop never page-faults
    for (size_t i = 0; i < sizeof stack; i += 4096) stack[i] = 0;
}

Opts parse(int argc, char** argv) {
    Opts o;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&]() -> std::string {
            if (i + 1 >= argc) die("missing value for " + a);
            return argv[++i];
        };
        if (a == "--transport") o.transport = next();
        else if (a == "--wait") o.wait = next();
        else if (a == "--sched") o.sched = next();
        else if (a == "--prio") o.prio = std::stoi(next());
        else if (a == "--iters") o.iters = std::stoull(next());
        else if (a == "--warmup") o.warmup = std::stoull(next());
        else if (a == "--mlock") o.mlock = true;
        else if (a == "--batch") o.batch = std::max<uint64_t>(1, std::stoull(next()));
        else if (a == "--label") o.label = next();
        else if (a == "--cpus") {
            std::string v = next();
            auto c = v.find(',');
            if (c == std::string::npos) die("--cpus wants A,B");
            o.cpu_a = std::stoi(v.substr(0, c));
            o.cpu_b = std::stoi(v.substr(c + 1));
        } else die("unknown option " + a);
    }
    return o;
}

}  // namespace

int main(int argc, char** argv) {
    const Opts o = parse(argc, argv);
    if (o.mlock && mlockall(MCL_CURRENT | MCL_FUTURE)) die("mlockall");
    const double nspt = ll::ns_per_tick();
    const double res = ll::resolution_ns(nspt);
    auto ch = make_channel(o);
    auto hist = std::make_unique<ll::Histogram>();
    const uint64_t total = o.warmup + o.iters;
    std::atomic<bool> ready{false};
    uint64_t errors = 0;

    std::thread b([&] {
        setup_thread(o.cpu_b, o);
        ready.store(true, std::memory_order_release);
        for (uint64_t i = 0; i < total; ++i) ch->send(1, ch->recv(1));
    });

    setup_thread(o.cpu_a, o);
    while (!ready.load(std::memory_order_acquire)) ll::cpu_relax();
    const uint64_t wall0 = ll::mono_ns();
    // --batch K times K back-to-back round trips per sample and records the per-trip average. That beats the
    // counter's resolution (42 ns on Apple silicon) for *typical* latency, at the cost of hiding the tail.
    for (uint64_t i = 0; i < total; i += o.batch) {
        const uint64_t n = std::min(o.batch, total - i);  // the last batch is short when batch doesn't divide total
        const uint64_t t0 = ll::ticks();
        for (uint64_t k = 0; k < n; ++k) {
            ch->send(0, i + k);
            if (ch->recv(0) != i + k) ++errors;
        }
        const uint64_t t1 = ll::ticks();
        if (i >= o.warmup) hist->record(uint64_t(double(t1 - t0) * nspt / double(n) + 0.5));
    }
    const double wall_s = double(ll::mono_ns() - wall0) / 1e9;
    b.join();

    const auto& h = *hist;
    std::printf(
        "{\"label\":\"%s\",\"transport\":\"%s\",\"wait\":\"%s\",\"sched\":\"%s\",\"cpu_a\":%d,\"cpu_b\":%d,"
        "\"mlock\":%s,\"batch\":%llu,\"iters\":%llu,\"errors\":%llu,\"resolution_ns\":%.1f,\"wall_s\":%.3f,"
        "\"mean\":%.1f,\"min\":%llu,\"p50\":%llu,\"p90\":%llu,\"p99\":%llu,\"p999\":%llu,\"p9999\":%llu,"
        "\"max\":%llu,\"hist\":%s}\n",
        o.label.c_str(), o.transport.c_str(), o.wait.c_str(), o.sched.c_str(), o.cpu_a, o.cpu_b,
        o.mlock ? "true" : "false", (unsigned long long)o.batch, (unsigned long long)o.iters, (unsigned long long)errors, res, wall_s, h.mean(),
        (unsigned long long)h.min(), (unsigned long long)h.quantile(0.5), (unsigned long long)h.quantile(0.9),
        (unsigned long long)h.quantile(0.99), (unsigned long long)h.quantile(0.999),
        (unsigned long long)h.quantile(0.9999), (unsigned long long)h.max(), h.buckets_json().c_str());
    return errors ? 1 : 0;
}

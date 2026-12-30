#include "engine.hpp"
#include <algorithm>
#include <chrono>
#include <memory>
#include <thread>
#include <vector>

using namespace replay;

namespace {
struct Worker {
    std::unique_ptr<Event[]> events;
    std::vector<Index> sizes;
    Stats stats{};

    explicit Worker(const Batch &b)
        : events(new Event[size_t(b.nodes + b.sources) * b.capacity]),
          sizes(b.nodes + b.sources) {}

    void run(const Batch &b, Index first, Index step) {
        // Each worker can reuse the same queues for its next independent trace.
        for (Index lane = first; lane < b.streams; lane += step) {
            for (Index i = 0; i < b.sources; ++i) {
                const size_t row = i * b.streams + lane;
                sizes[i] = b.input_counts[row];
                std::copy_n(b.inputs + row * b.capacity, sizes[i], events.get() + size_t(i) * b.capacity);
            }
            for (Index g = 0; g < b.nodes; ++g) {
                const auto &gate = b.gates[g];
                const Index row = b.sources + g;
                const auto evaluate = gate.width == 1 ? propagate<false, 1> :
                                      gate.width == 2 ? propagate<false, 2> : propagate<false>;
                auto c = evaluate(gate, b.arcs, 1, b.capacity, row, sizes.data(), events.get());
                if (c.overflow) {
                    stats.overflow = 1;
                    return;
                }
                sizes[row] = c.written;
                stats.transitions += c.written;
                stats.cancellations += c.cancelled;
            }
            for (Index i = 0; i < b.pins; ++i) {
                const size_t row = b.select[i];
                const size_t out = i * b.streams + lane;
                b.output_counts[out] = sizes[row];
                std::copy_n(events.get() + row * b.capacity, sizes[row], b.outputs + out * b.capacity);
            }
        }
    }
};
} // namespace

extern "C" int replay_cpu_threads(const Batch *batch, Stats *stats, Index count) {
    const auto &b = *batch;
    *stats = {};
    std::vector<Worker> workers;
    std::vector<std::thread> threads;
    try {
        count = std::min(count, b.streams);
        workers.reserve(count);
        threads.reserve(count);
        for (Index i = 0; i < count; ++i)
            workers.emplace_back(b);
        auto start = std::chrono::steady_clock::now();
        for (Index i = 1; i < count; ++i)
            threads.emplace_back([&, i] { workers[i].run(b, i, count); });
        workers.front().run(b, 0, count);
        for (auto &thread : threads)
            thread.join();
        auto finish = std::chrono::steady_clock::now();
        stats->kernel_ms = std::chrono::duration<double, std::milli>(finish - start).count();
        for (const auto &worker : workers) {
            stats->transitions += worker.stats.transitions;
            stats->cancellations += worker.stats.cancellations;
            stats->overflow += worker.stats.overflow;
        }
        return stats->overflow ? 1 : 0;
    } catch (const std::exception &) {
        for (auto &thread : threads)
            if (thread.joinable())
                thread.join();
        return 2;
    }
}

extern "C" int replay_cpu(const Batch *batch, Stats *stats) {
    return replay_cpu_threads(batch, stats, 1);
}

// Pack binary word streams into the same input queues as the sparse API.
// The caller supplies the first leaf clock and word bit for each launch flop.
extern "C" int pack_words(const Batch *batch, const uint64_t *words, Index length,
                          const Index *bit, const Event *start, Event period,
                          Index *counts, Event *events) {
    const auto &b = *batch;
    for (Index i = 0; i < b.sources; ++i) {
        for (Index lane = 0; lane < b.streams; ++lane) {
            size_t row = i * b.streams + lane;
            const auto *data = words + size_t(lane) * length;
            auto *queue = events + row * b.capacity;
            Index n = 0, previous = unknown;
            for (Index j = 0; j < length; ++j) {
                Index current = (data[j] >> bit[i]) & 1;
                if (current != previous) {
                    if (n == b.capacity)
                        return 1;
                    queue[n++] = ((start[i] + j * period) << 2) | current;
                    previous = current;
                }
            }
            counts[row] = n;
        }
    }
    return 0;
}

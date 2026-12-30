#include "../replay/engine.hpp"
#include <algorithm>
#include <vector>

using namespace replay;

namespace {
struct Source {
    Event clock_fs;
    Index bit;
};

struct Wave {
    Event first, last, output;
    Index first_pin, last_pin, transitions, glitches;
};

struct NodePeak {
    Event earliest, latest, width;
    Index launch, first_launch, last_launch;
};

// The first word is applied at time zero. Give every path time to settle
// before the root edge of the measured word. This keeps startup X events
// out of the width while preserving pulses on bits that finish unchanged.
int scan(const Batch &b, const Source *sources, const Event *words, Index count,
         Event origin, Wave *waves, NodePeak *peaks) {
    std::vector<Event> events(size_t(b.nodes + b.sources) * b.capacity);
    std::vector<Index> sizes(b.nodes + b.sources);
    for (Index n = 0; n < count; ++n) {
        for (Index i = 0; i < b.sources; ++i) {
            const auto &src = sources[i];
            const Index old = (words[n] >> src.bit) & 1;
            const Index next = (words[n + 1] >> src.bit) & 1;
            auto *queue = events.data() + size_t(i) * b.capacity;
            queue[0] = old;
            sizes[i] = 1;
            if (old != next) {
                queue[1] = ((origin + src.clock_fs) << 2) | next;
                sizes[i] = 2;
            }
        }
        for (Index g = 0; g < b.nodes; ++g) {
            const auto &gate = b.gates[g];
            const Index row = b.sources + g;
            const auto evaluate = gate.width == 1 ? propagate<false, 1> :
                                  gate.width == 2 ? propagate<false, 2> : propagate<false>;
            const auto c = evaluate(gate, b.arcs, 1, b.capacity, row, sizes.data(), events.data());
            if (c.overflow)
                return 1;
            sizes[row] = c.written;
            const auto *queue = events.data() + size_t(row) * b.capacity;
            Index j = 0;
            while (j < c.written && (queue[j] >> 2) < origin)
                ++j;
            if (!j || (queue[j - 1] & 3) >= unknown || (queue[c.written - 1] & 3) >= unknown)
                return 2;
            if (j == c.written)
                continue;
            const Event first = (queue[j] >> 2) - origin;
            const Event last = (queue[c.written - 1] >> 2) - origin;
            auto &peak = peaks[g];
            if (peak.earliest == never || last - first > peak.width) {
                peak.width = last - first;
                peak.launch = n;
            }
            if (peak.earliest == never || last > peak.latest) {
                peak.latest = last;
                peak.last_launch = n;
            }
            if (first < peak.earliest) {
                peak.earliest = first;
                peak.first_launch = n;
            }
        }
        auto &wave = waves[n];
        wave.first = never;
        for (Index pin = 0; pin < b.pins; ++pin) {
            const Index row = b.select[pin];
            const auto *queue = events.data() + size_t(row) * b.capacity;
            const Index size = sizes[row];
            const Event last = queue[size - 1];
            wave.output |= (last & 1) << pin;
            if ((last >> 2) < origin)
                continue;
            Index j = size - 1;
            while ((queue[j - 1] >> 2) >= origin)
                --j;
            const Event first = queue[j] - (origin << 2);
            if ((first >> 2) < (wave.first >> 2)) {
                wave.first = first;
                wave.first_pin = pin;
            }
            if (!wave.transitions || (last >> 2) - origin > (wave.last >> 2)) {
                wave.last = last - (origin << 2);
                wave.last_pin = pin;
            }
            wave.transitions += size - j;
            wave.glitches += size - j - ((last ^ queue[j - 1]) & 1);
        }
    }
    return 0;
}
} // namespace

extern "C" int measure_waves(const Batch *batch, const Source *sources, const Event *words,
                             Index count, Event origin, Wave *waves, NodePeak *peaks) {
    try {
        return scan(*batch, sources, words, count, origin, waves, peaks);
    } catch (...) {
        return 3;
    }
}

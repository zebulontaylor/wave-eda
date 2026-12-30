// Sorted event queues for acyclic propagation. An event is (absolute fs << 2) | logic.
#pragma once
#include <cstdint>

namespace replay {
using Event = uint64_t;
using Index = uint32_t;
constexpr Index max_inputs = 6;
constexpr Index unknown = 2;
constexpr Event never = ~Event{0};

struct Gate {
    uint64_t lut;
    Index width, delay;
    Index src[max_inputs];
};

struct Delay {
    Index rise, fall;
};

// Each level is [levels[i], levels[i + 1]) in gates. Source queues occupy
// signal IDs [0, sources), then each gate owns exactly one signal.
struct Batch {
    Index sources, nodes, layers, streams, capacity, pins, delays;
    const Gate *gates;
    const Delay *arcs;
    const Index *levels, *select;
    const Index *input_counts;
    const Event *inputs;
    Index *output_counts;
    Event *outputs;
};

struct Stats {
    double kernel_ms, h2d_ms, d2h_ms;
    uint64_t transitions, cancellations;
    Index overflow;
};

struct Counts {
    Index written = 0, cancelled = 0, overflow = 0;
};

#ifdef __CUDACC__
#define REPLAY_INLINE __host__ __device__ __forceinline__
#else
#define REPLAY_INLINE inline
#endif

// The CPU keeps each queue contiguous. The GPU can interleave stream lanes.
template<bool interleaved>
REPLAY_INLINE uint64_t offset(Index row, Index position, Index streams, Index capacity) {
    if (interleaved)
        return (uint64_t(row / streams) * capacity + position) * streams + row % streams;
    return uint64_t(row) * capacity + position;
}

// Return a known value only if all assignments to X/Z inputs agree.
REPLAY_INLINE Index evaluate(const Gate &gate, Index state, Index missing) {
    Index bit = (gate.lut >> state) & 1;
    for (Index m = missing; m; m = (m - 1) & missing)
        if (((gate.lut >> (state | m)) & 1) != bit)
            return unknown;
    return bit;
}

// Specialize uniform levels so small gates can keep every queue head in registers.
template<bool interleaved, Index fixed_width = 0>
REPLAY_INLINE Counts propagate(const Gate &gate, const Delay *arcs, Index streams,
                             Index capacity, Index row, const Index *sizes, Event *events) {
    const Index width = fixed_width ? fixed_width : gate.width;
    Counts result;
    Index position[max_inputs] = {};
    Event head[max_inputs];
    const Index lane = row % streams;
    for (Index i = 0; i < width; ++i) {
        Index src = gate.src[i] * streams + lane;
        head[i] = sizes[src] ? events[offset<interleaved>(src, 0, streams, capacity)] : never;
    }
    Index state = 0, missing = (1u << width) - 1;
    Index driven = unknown, requested = unknown;
    Event pending = never;
    for (;;) {
        Event now = never;
        for (Index i = 0; i < width; ++i) {
            Event t = head[i] >> 2;
            if (head[i] != never && t < now)
                now = t;
        }

        // A pending transition survives any number of period boundaries.
        // At equal timestamps commit it before processing the new input.
        if (pending != never && (pending >> 2) <= now) {
            if (result.written == capacity) {
                result.overflow = 1;
                return result;
            }
            events[offset<interleaved>(row, result.written++, streams, capacity)] = pending;
            driven = requested;
            pending = never;
        }
        if (now == never)
            return result;

        Index changed = 0;
        for (Index i = 0; i < width; ++i) {
            if ((head[i] >> 2) != now)
                continue;
            Index bit = head[i] & 3;
            Index mask = 1u << i;
            changed |= mask;
            state = (state & ~mask) | (bit == 1 ? mask : 0);
            missing = (missing & ~mask) | (bit >= unknown ? mask : 0);
            Index src = gate.src[i] * streams + lane;
            Index next = ++position[i];
            head[i] = next < sizes[src]
                ? events[offset<interleaved>(src, next, streams, capacity)] : never;
        }
        Index value = evaluate(gate, state, missing);
        if (value == requested)
            continue;
        if (pending != never) {
            ++result.cancelled;
            pending = never;
        }
        requested = value;
        if (value == driven)
            continue;

        // Simultaneous input changes use the shortest matching path.
        Index delay = ~Index{0};
        for (Index i = 0; i < width; ++i) {
            if (!(changed & (1u << i)))
                continue;
            const Delay &arc = arcs[gate.delay + (i << width) + state];
            if (value != 0 && arc.rise < delay)
                delay = arc.rise;
            if (value != 1 && arc.fall < delay)
                delay = arc.fall;
        }
        pending = ((now + delay) << 2) | value;
    }
}
#undef REPLAY_INLINE
} // namespace replay

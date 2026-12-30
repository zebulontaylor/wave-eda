#include "engine.hpp"
#include <cuda_runtime.h>
#include <algorithm>
#include <chrono>
#include <cstdio>

using namespace replay;

namespace {
constexpr Index tile = 32;
constexpr Index block_rows = 8;

// Convert [signal][stream][event] to [signal][event][stream] on the way in.
// The reverse pass gathers only the requested pins, including their lengths.
template<bool gather>
__global__ void transpose(const Event *src, Event *dst, Index streams, Index capacity,
                          const Index *select, const Index *sizes, Index *counts) {
    __shared__ Event data[tile][tile + 1];
    const Index signal = blockIdx.z;
    const Index input = gather ? select[signal] : signal;
    const Index width = gather ? streams : capacity;
    const Index height = gather ? capacity : streams;
    const Index x = blockIdx.x * tile;
    const Index y = blockIdx.y * tile;
    const Index tx = threadIdx.x;
    const Index ty = threadIdx.y;
    const Index count = gather && x + tx < streams ? sizes[input * streams + x + tx] : 0;
    if (gather && y == 0 && ty == 0 && x + tx < streams)
        counts[signal * streams + x + tx] = count;

    for (Index j = ty; j < tile; j += block_rows)
        if (x + tx < width && y + j < height) {
            size_t row = size_t(input) * height + (y + j);
            data[j][tx] = gather && y + j >= count ? 0 : src[row * width + (x + tx)];
        }
    __syncthreads();
    for (Index j = ty; j < tile; j += block_rows)
        if (x + j < width && y + tx < height) {
            size_t row = size_t(signal) * width + (x + j);
            dst[row * height + (y + tx)] = data[tx][j];
        }
}

struct Totals {
    unsigned long long transitions, cancellations;
    Index overflow;
};

// One thread merges the complete input queues for a gate and a stream.
// A kernel boundary makes the output queues visible to the next level.
template<Index width>
__global__ void level(const Gate *gates, const Delay *arcs, Index first, Index rows,
                      Index sources, Index streams, Index capacity,
                      Index *sizes, Event *events, Totals *totals) {
    const Index i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= rows)
        return;
    const Index row = (sources + first) * streams + i;
    const Gate gate = gates[first + i / streams];
    // The layouts coincide for one stream. Use unit stride to avoid a
    // runtime division and remainder in every event lookup.
    Counts c = streams == 1
        ? propagate<false, width>(gate, arcs, 1, capacity, row, sizes, events)
        : propagate<true, width>(gate, arcs, streams, capacity, row, sizes, events);
    sizes[row] = c.overflow ? 0 : c.written;
    atomicAdd(&totals->transitions, c.written);
    atomicAdd(&totals->cancellations, c.cancelled);
    if (c.overflow)
        atomicAdd(&totals->overflow, 1);
}

void check(cudaError_t code) {
    if (code != cudaSuccess)
        throw code;
}

template<class T>
struct Buffer {
    T *ptr = nullptr;
    explicit Buffer(size_t count) {
        check(cudaMalloc(&ptr, count * sizeof(T)));
    }
    ~Buffer() { cudaFree(ptr); }
    Buffer(const Buffer &) = delete;
    Buffer &operator=(const Buffer &) = delete;
};

using Clock = std::chrono::steady_clock;
double elapsed(Clock::time_point start) {
    check(cudaStreamSynchronize(nullptr));
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

Index blocks(Index n, Index threads) {
    return (n - 1) / threads + 1;
}

int run(const Batch &b, Stats &stats) {
    const size_t rows = size_t(b.sources + b.nodes) * b.streams;
    const size_t in = size_t(b.sources) * b.streams;
    const size_t out = size_t(b.pins) * b.streams;
    Buffer<Gate> gates(b.nodes);
    Buffer<Delay> arcs(b.delays);
    Buffer<Index> select(b.pins), sizes(rows), counts(out);
    Buffer<Event> events(rows * b.capacity);
    Buffer<Event> scratch((b.streams == 1 ? out : std::max(in, out)) * b.capacity);
    Buffer<Totals> totals(1);
    auto start = Clock::now();
    check(cudaMemcpy(gates.ptr, b.gates, b.nodes * sizeof(Gate), cudaMemcpyHostToDevice));
    check(cudaMemcpy(arcs.ptr, b.arcs, b.delays * sizeof(Delay), cudaMemcpyHostToDevice));
    check(cudaMemcpy(select.ptr, b.select, b.pins * sizeof(Index), cudaMemcpyHostToDevice));
    check(cudaMemcpy(sizes.ptr, b.input_counts, in * sizeof(Index), cudaMemcpyHostToDevice));
    auto *input = b.streams == 1 ? events.ptr : scratch.ptr;
    check(cudaMemcpy(input, b.inputs, in * b.capacity * sizeof(Event), cudaMemcpyHostToDevice));
    check(cudaMemset(totals.ptr, 0, sizeof(Totals)));
    stats.h2d_ms = elapsed(start);

    start = Clock::now();
    const Index stream_tiles = blocks(b.streams, tile);
    const Index time_tiles = blocks(b.capacity, tile);
    const dim3 threads(tile, block_rows);
    if (b.streams > 1) {
        transpose<false><<<dim3(time_tiles, stream_tiles, b.sources), threads>>>(
            scratch.ptr, events.ptr, b.streams, b.capacity, nullptr, nullptr, nullptr);
        check(cudaGetLastError());
    }
    for (Index l = 0; l < b.layers; ++l) {
        const Index first = b.levels[l], end = b.levels[l + 1];
        Index width = b.gates[first].width;
        for (Index g = first + 1; g < end && width; ++g)
            if (b.gates[g].width != width)
                width = 0;
        // Fixed widths let the compiler keep the input positions and heads
        // in registers for uniform levels of wires and two-input gates.
        auto kernel = width == 1 ? level<1> : width == 2 ? level<2> : level<0>;
        const Index n = (end - first) * b.streams;
        const Index group = n < 4096 ? 32 : 128;
        kernel<<<blocks(n, group), group>>>(
            gates.ptr, arcs.ptr, first, n, b.sources, b.streams, b.capacity,
            sizes.ptr, events.ptr, totals.ptr);
        check(cudaGetLastError());
    }
    transpose<true><<<dim3(stream_tiles, time_tiles, b.pins), threads>>>(
        events.ptr, scratch.ptr, b.streams, b.capacity, select.ptr, sizes.ptr, counts.ptr);
    check(cudaGetLastError());
    stats.kernel_ms = elapsed(start);

    start = Clock::now();
    Totals result;
    check(cudaMemcpy(&result, totals.ptr, sizeof(Totals), cudaMemcpyDeviceToHost));
    stats.transitions = result.transitions;
    stats.cancellations = result.cancellations;
    stats.overflow = result.overflow;
    if (!stats.overflow) {
        check(cudaMemcpy(b.output_counts, counts.ptr, out * sizeof(Index), cudaMemcpyDeviceToHost));
        check(cudaMemcpy(b.outputs, scratch.ptr, out * b.capacity * sizeof(Event), cudaMemcpyDeviceToHost));
    }
    stats.d2h_ms = elapsed(start);
    return stats.overflow ? 1 : 0;
}
} // namespace

extern "C" int replay_cuda(const Batch *batch, Stats *stats) {
    *stats = {};
    try {
        return run(*batch, *stats);
    } catch (cudaError_t code) {
        std::fprintf(stderr, "CUDA replay failed: %s\n", cudaGetErrorString(code));
        return 2;
    }
}

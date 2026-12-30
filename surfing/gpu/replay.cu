// Absolute-time CUDA replay of the dual-rail pulse model in native/pulses.cpp.
#include "../native/pulses.hpp"
#include <cuda_runtime.h>
#include <math_constants.h>
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <limits>
#include <vector>

constexpr int threads = 256;
constexpr int chunk = threads - 1;
constexpr int checks = 6;
constexpr unsigned full = 0xffffffff;
using Bits = unsigned long long;

// Each batch entry owns independent TX waveforms, timing, cell data and receiver limits.
struct Job {
    Run run;
    const double *rx;
    int rows, points;
    Stats *stats;
    uint64_t *actual, *valid;
    Pulse *trace;
};

struct Metrics {
    double h2d_ms, kernel_ms, kernel_wall_ms, d2h_ms, merge_ms;
    uint64_t allocated, uploaded, downloaded;
    char device[128];
};

namespace {
struct Limit { double margin; int launch, errors; };
struct Fault { int launch, kind; double time, margin; };
struct Part {
    Limit limit[checks];
    Fault first;
    double lo, hi;
    int outside;
    int events[4]; // Missing, extra, wrong and mixed receiver samples.
};

struct Device {
    Run r;
    const double *rx;
    Pulse *bank[2], *trace;
    Part *parts;
    Bits *actual, *valid;
    int *bad, *invalid, *crossed;
};

__host__ __device__ int check_at(int k, bool rx) {
    // Preserve the CPU's check order when one pulse violates several limits.
    if (rx) {
        constexpr int order[] = {RX_WIDTH, SETUP, RX_GAP, HOLD};
        return order[k];
    }
    constexpr int order[] = {PHASE, OVERLAP, INPUT_WIDTH, SEPARATION, RECOVERY, OUTPUT_GAP};
    return order[k];
}

__device__ bool fails(int check, double margin) {
    return margin < 0 || (margin == 0 && (check == PHASE || check == OUTPUT_GAP));
}

struct Shared {
    double value[checks+2][threads];
    int outside[threads], first;
};

// Each warp takes one check across this block's consecutive launches.
// Ties use the earliest launch, with graph order resolved when combining parts.
template<bool rx>
__device__ void summarize(Shared& s, Part& result, int start, int* bad, Fault f) {
    const int tid = threadIdx.x, k = tid / 32, lane = tid % 32;
    if (!tid) s.first = threads;
    __syncthreads();
    if (f.kind >= 0) {
        atomicMin(&s.first, tid);
        atomicExch(bad + f.launch, 1);
    }
    __syncthreads();
    if (s.first == tid || (!tid && s.first == threads)) result.first = f;
    if (rx && (k == 4 || k == 5)) return;
    const int check = k < checks ? check_at(k, rx) : -1;
    double best = CUDART_INF;
    int at = threads, count = 0;
    #pragma unroll
    for (int j = lane; j < threads; j += 32) {
        double value = s.value[k][j];
        if (value < best) { best = value; at = j; }
        if (k < checks) count += fails(check, value);
        if (k == checks) count += s.outside[j];
    }
    for (int d = 16; d; d /= 2) {
        double v = __shfl_down_sync(full, best, d);
        int j = __shfl_down_sync(full, at, d);
        if (v < best || (v == best && j < at)) { best = v; at = j; }
        count += __shfl_down_sync(full, count, d);
    }
    if (!lane) {
        if (k < checks) result.limit[k] = {best, start + at, count};
        else if (k == checks) { result.lo = best; result.outside = count; }
        else result.hi = -best;
    }
}

__device__ double2 response(const Curve& row, const Point* p, double phase, bool assist) {
    int lo = 0, hi = row.length - 1;
    if (!assist || phase < p[lo].phase || phase > p[hi].phase)
        return {row.off, row.off_width};
    if (phase == p[hi].phase) return {p[hi].delay, p[hi].width};
    while (hi - lo > 1) {
        int k = (lo + hi) / 2;
        if (p[k].phase <= phase) lo = k;
        else hi = k;
    }
    double f = (phase - p[lo].phase) / (p[hi].phase - p[lo].phase);
    return {p[lo].delay + f * (p[hi].delay - p[lo].delay),
            p[lo].width + f * (p[hi].width - p[lo].width)};
}

__global__ void sources(const Device* batch) {
    const Device& d = batch[blockIdx.z];
    const Run& r = d.r;
    const int i = blockIdx.x * threads + threadIdx.x, bit = blockIdx.y;
    if (i < r.n) {
        const double *src = r.src + 2*i*r.inputs + bit;
        d.bank[0][bit*r.n+i] = {src[0], src[r.inputs], int(r.words[i] >> r.input_bits[bit] & 1), i};
    }
}

struct Previous { double last, ready, rise, fall; };

__global__ void propagate(const Device* batch, int stage, int base, int prev, bool final_stage) {
    const Device& d = batch[blockIdx.z];
    const Run& r = d.r;
    const int j = base + blockIdx.y;
    const Gate& g = r.gates[j];
    const int tid = threadIdx.x;
    // The first thread recomputes the preceding event from the complete input
    // wires. No inter-block ordering or reset at a clock edge is assumed.
    const int start = blockIdx.x * chunk - 1;
    const int i = start + tid;
    const bool live = tid && i < r.n;
    __shared__ Previous history[threads];
    __shared__ Shared s;
    Fault fault{i, -1, 0, 0};
    double first = CUDART_INF, trigger = 0, phase = 0, overlap = CUDART_INF;
    double phase_margin = CUDART_INF, width_margin = CUDART_INF;
    int outside = 0;
    if (i >= 0 && i < r.n) {
        int arity = g.op == SBUF ? 1 : (g.op == SMAJ || g.op == SXOR3) ? 3 : 2;
        Pulse p[3];
        int pattern = 0;
        double last = -CUDART_INF;
        #pragma unroll
        for (int a = 0; a < 3; ++a) if (a < arity) {
            p[a] = d.bank[stage & 1][(g.arg[a]-prev)*r.n + i];
            first = fmin(first, p[a].rise);
            last = fmax(last, p[a].rise + p[a].width);
            pattern = 2*pattern + p[a].rail;
        }
        const int value = g.op == SBUF ? pattern : g.op == SAND ? pattern == 3 :
                          g.op == SMAJ ? pattern == 3 || pattern >= 5 : __popc(pattern) & 1;
        const Curve& row = r.curves[g.row[pattern]];
        int a = 0, b = arity == 1 ? 0 : 1;
        if (g.op == SMAJ) {
            // The first two agreeing pins fire. Stable pin order matters for
            // simultaneous rises with unequal widths or skew coefficients.
            a = b = -1;
            #pragma unroll
            for (int k = 0; k < 3; ++k) if (p[k].rail == value) {
                if (a < 0 || p[k].rise < p[a].rise) { b = a; a = k; }
                else if (b < 0 || p[k].rise < p[b].rise) b = k;
            }
        }
        trigger = fmax(p[a].rise, p[b].rise);
        double expire = fmin(p[a].rise+p[a].width, p[b].rise+p[b].width);
        if (g.op == SXOR3) {
            trigger = fmax(trigger, p[2].rise);
            expire = fmin(expire, p[2].rise + p[2].width);
        }
        overlap = (expire-trigger) - g.scale*row.overlap;
        if (row.high) {
            #pragma unroll
            for (int k = 0; k < 3; ++k) if (k < arity)
                width_margin = fmin(width_margin, fmin(p[k].width - g.scale*row.low,
                                                        g.scale*row.high - p[k].width));
        }
        const int stride = 2*r.depth;
        const double *tap = r.taps + stride*i + g.stage;
        phase = trigger - (tap[0] + g.skew);
        if (r.assist) {
            double before = i ? tap[0] - tap[-stride] : r.period;
            double after = i+1 < r.n ? tap[stride] - tap[0] : r.period;
            phase_margin = fmin(0.5*before + phase, 0.5*after - phase);
        }
        const Point* points = r.points + row.offset;
        outside = phase < points[0].phase || phase > points[row.length-1].phase;
        double2 y = response(row, points, r.frozen ? r.frozen[size_t(j)*r.n+i] : phase, r.assist);
        if (row.clip) {
            double dt = fmin(row.clip, trigger - p[a].rise);
            y.x += dt * row.delay_coeff[a];
            y.y += dt * row.width_coeff[a];
            if (arity > 1) {
                dt = fmin(row.clip, trigger - p[b].rise);
                y.x += dt * row.delay_coeff[b];
                y.y += dt * row.width_coeff[b];
            }
            if (g.op == SXOR3) {
                dt = fmin(row.clip, trigger - p[2].rise);
                y.x += dt * row.delay_coeff[2];
                y.y += dt * row.width_coeff[2];
            }
        }
        double rise = trigger + g.scale*y.x, width = g.scale*y.y;
        if (!(y.x > 0 && width > 0 && isfinite(rise + width))) atomicExch(d.invalid, 1);
        history[tid] = {last, trigger + g.scale*row.recovery, rise, rise + width};
        if (live) d.bank[1-(stage & 1)][blockIdx.y*r.n+i] = {rise, width, value, i};
    } else if (i < 0) {
        history[tid] = {-CUDART_INF, -CUDART_INF, -CUDART_INF, -CUDART_INF};
    }
    __syncthreads();
    if (live) {
        const auto& old = history[tid-1];
        const double rise = history[tid].rise;
        if (final_stage && rise < old.rise) atomicExch(d.crossed + blockIdx.y, 1);
        double margins[] = {phase_margin, overlap, width_margin, first-old.last,
                            trigger-old.ready, rise-old.fall};
        #pragma unroll
        for (int k = 0; k < checks; ++k) {
            s.value[k][tid] = margins[k];
            int check = check_at(k, false);
            if (fault.kind < 0 && fails(check, margins[k]))
                fault = {i, check, k == 3 ? first : k == 5 ? rise : trigger, margins[k]};
        }
    } else {
        for (int k = 0; k < checks; ++k) s.value[k][tid] = CUDART_INF;
    }
    s.value[6][tid] = live ? phase : CUDART_INF;
    s.value[7][tid] = live ? -phase : CUDART_INF;
    s.outside[tid] = live && outside;
    summarize<false>(s, d.parts[j*gridDim.x + blockIdx.x], start, d.bad, fault);
}

// Return the latest settled launch and count arrivals in (previous, sample].
// Violations can reverse two arrivals. In that case scan by timestamp, breaking
// ties by launch ID like the stable CPU sort.
__device__ int select(const Pulse* wire, int n, bool crossed, double settle,
                      double previous, double sample, int& count) {
    count = 0;
    if (crossed) {
        int last = -1;
        for (int j = 0; j < n; ++j) {
            double ready = wire[j].rise + settle;
            if (ready <= sample) {
                if (last < 0 || wire[j].rise >= wire[last].rise) last = j;
                count += ready > previous;
            }
        }
        return last;
    }
    int lo = 0, hi = n;
    while (lo < hi) {
        int mid = (lo + hi) / 2;
        if (wire[mid].rise + settle <= sample) lo = mid + 1;
        else hi = mid;
    }
    for (int j = lo-1; j >= 0 && wire[j].rise + settle > previous; --j) ++count;
    return lo - 1;
}

__global__ void receive(const Device* batch, int base, int bank) {
    const Device& d = batch[blockIdx.z];
    const Run& r = d.r;
    const int bit = blockIdx.y, tid = threadIdx.x;
    const int start = blockIdx.x * chunk, i = start + tid;
    const int pin = r.pins[bit] - base;
    const Pulse* wire = d.bank[bank] + pin*r.n;
    Part& result = d.parts[(r.nodes + bit)*gridDim.x + blockIdx.x];
    __shared__ Shared s;
    Fault f{i, -1, 0, 0};
    for (int k = 0; k < 4; ++k) s.value[k][tid] = CUDART_INF;
    s.outside[tid] = 0;
    s.value[6][tid] = s.value[7][tid] = CUDART_INF;
    if (tid < chunk && i < r.n) {
        Pulse p = wire[i];
        double latency = p.rise - r.src[2*i*r.inputs];
        s.value[6][tid] = latency;
        s.value[7][tid] = -latency;
        int count = 1;
        bool tail = false;
        if (d.rx) {
            const double* rx = d.rx + 1 + bit*4;
            double sample = d.rx[0] + i*r.period;
            s.value[0][tid] = p.width - rx[0];
            s.value[1][tid] = sample - (p.rise + rx[2]);
            if (i) {
                s.value[2][tid] = p.rise - (wire[i-1].rise + wire[i-1].width) - rx[1];
                s.value[3][tid] = p.rise + rx[3] - (sample - r.period);
            }
            #pragma unroll
            for (int k = 0; k < 4; ++k) if (f.kind < 0 && s.value[k][tid] < 0)
                f = {i, check_at(k, true), p.rise, s.value[k][tid]};
            double previous = i ? d.rx[0] + (i-1)*r.period : -CUDART_INF;
            p.launch = select(wire, r.n, d.crossed[pin], rx[2], previous, sample, count);
            if (p.launch != i) {
                atomicAdd(&result.events[MIXED-MISSING], 1);
                if (f.kind < 0) f = {i, MIXED, sample, -1};
            }
            if (count != 1) {
                int error = count ? EXTRA : MISSING;
                atomicAdd(&result.events[error-MISSING], count ? count-1 : 1);
                if (f.kind < 0) f = {i, error, sample, 0};
            }
            tail = p.rise + rx[2] > d.rx[0] + (r.n-1)*r.period;
        }
        if (count == 1) {
            int rail = wire[p.launch].rail;
            if (rail != int(r.expected[i] >> bit & 1)) {
                atomicAdd(&result.events[WRONG-MISSING], 1);
                if (f.kind < 0) f = {i, WRONG, p.rise, -1};
            }
            const Bits mask = Bits(1) << bit;
            if (rail) atomicOr(d.actual + i, mask);
            atomicOr(d.valid + i, mask);
        }
        if (tail) {
            atomicAdd(&result.events[EXTRA-MISSING], 1);
            if (f.kind < 0) f = {i, EXTRA, p.rise, 0};
        }
        if (d.trace) d.trace[bit*r.n+i] = p;
    }
    summarize<true>(s, result, start, d.bad, f);
}

void merge(const Job& job, const Part* parts, int blocks, const int* bad) {
    Stats& s = *job.stats;
    const Run& r = job.run;
    s = {};
    s.fired = int64_t(r.n)*r.nodes;
    s.good = std::count(bad, bad+r.n, 0);
    s.bad_kind = s.bad_node = s.bad_launch = -1;
    s.min_delay = s.min_phase = INFINITY;
    s.max_delay = s.max_phase = -INFINITY;
    for (auto& x: s.minimum) x = INFINITY;
    for (int row = 0; row < r.nodes + r.outputs; ++row) {
        bool rx = row >= r.nodes;
        int node = rx ? r.pins[row-r.nodes] : r.inputs+row;
        for (int b = 0; b < blocks; ++b) {
            const Part& p = *parts++;
            if (rx) {
                s.min_delay = std::min(s.min_delay, p.lo);
                s.max_delay = std::max(s.max_delay, p.hi);
                for (int k = 0; k < 4; ++k) s.errors[MISSING+k] += p.events[k];
            } else {
                s.min_phase = std::min(s.min_phase, p.lo);
                s.max_phase = std::max(s.max_phase, p.hi);
                s.outside += p.outside;
            }
            const Fault& f = p.first;
            if (f.kind >= 0 && (s.bad_launch < 0 || f.launch < s.bad_launch)) {
                s.bad_launch = f.launch;
                s.bad_node = node;
                s.bad_kind = f.kind;
                s.bad_time = f.time;
                s.bad_margin = f.margin;
            }
            for (int k = 0; k < (rx ? 4 : checks); ++k) {
                int check = check_at(k, rx);
                const auto& l = p.limit[k];
                s.errors[check] += l.errors;
                if (l.margin < s.minimum[check] ||
                        (l.margin == s.minimum[check] && l.launch < s.limit_launch[check])) {
                    s.minimum[check] = l.margin;
                    s.limit_node[check] = node;
                    s.limit_launch[check] = l.launch;
                }
            }
        }
    }
}

void check(cudaError_t code) {
    if (code != cudaSuccess) throw code;
}

using Clock = std::chrono::steady_clock;
double elapsed(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

struct Event {
    cudaEvent_t value;
    Event() { check(cudaEventCreate(&value)); }
    ~Event() { cudaEventDestroy(value); }
};

// Size all arrays before allocation. The first pass can reject a batch without
// launching a partial simulation or overwriting any output.
struct Arena {
    char* data = nullptr;
    size_t size = 0;
    uint64_t upload = 0, download = 0;
    ~Arena() { if (data) cudaFree(data); }

    template<class T>
    T* take(size_t n, const T* src = nullptr, bool zero = false) {
        size_t offset = size;
        size += (sizeof(T)*n + 15) & ~size_t(15);
        if (!data || !n) return nullptr;
        auto* dest = reinterpret_cast<T*>(data+offset);
        if (src) {
            upload += sizeof(T)*n;
            check(cudaMemcpy(dest, src, sizeof(T)*n, cudaMemcpyHostToDevice));
        } else if (zero) check(cudaMemset(dest, 0, sizeof(T)*n));
        return dest;
    }

    void read(void* dest, const void* src, size_t bytes) {
        download += bytes;
        check(cudaMemcpy(dest, src, bytes, cudaMemcpyDeviceToHost));
    }
};

int execute(const Job* jobs, int count, uint64_t budget, Metrics& m) {
    const Run& r = jobs[0].run;
    size_t n = r.n;
    int blocks = (n-1)/chunk + 1;
    // The graph validator requires each edge to cross exactly one level.
    // Gate.stage is a tap column and can vary within a level for measured leaves.
    std::vector<int> levels{0, r.inputs};
    for (int i = 1; i < r.nodes; ++i)
        if (r.gates[i].arg[0] >= levels.back()) levels.push_back(r.inputs+i);
    levels.push_back(r.inputs+r.nodes);
    const int depth = int(levels.size()) - 2;
    int width = 0;
    for (int i = 0; i <= depth; ++i) width = std::max(width, levels[i+1] - levels[i]);
    // Device waveform and tap indices are signed 32-bit integers.
    if (width > 65535 || count > 65535 ||
        n * width > std::numeric_limits<int>::max()) return -4;
    size_t parts = size_t(blocks)*(r.nodes + r.outputs);
    Arena a;
    std::vector<Device> desc(count);
    auto layout = [&]() {
        a.size = 0;
        for (int i = 0; i < count; ++i) {
            const Job& job = jobs[i];
            Device& d = desc[i];
            Run& x = d.r;
            x = job.run;
            // The packer aliases immutable inputs only after validating the
            // common graph, timing trace and operand stream.
            auto shared = [&](size_t length, auto Run::*member) {
                if (i && x.*member == r.*member) x.*member = desc[0].r.*member;
                else x.*member = a.take(length, x.*member);
            };
            x.gates = a.take(x.nodes, x.gates);
            shared(x.inputs, &Run::input_bits);
            shared(x.outputs, &Run::pins);
            shared(job.rows, &Run::curves);
            shared(job.points, &Run::points);
            shared(2*n*x.inputs, &Run::src);
            shared(2*n*x.depth, &Run::taps);
            shared(n, &Run::words);
            shared(n, &Run::expected);
            if (x.frozen) x.frozen = a.take(n*x.nodes, x.frozen);
            if (job.rx) d.rx = a.take(1+4*x.outputs, job.rx);
            for (auto& bank: d.bank) bank = a.take<Pulse>(width*n);
            if (job.trace) d.trace = a.take<Pulse>(n*x.outputs);
            d.parts = a.take<Part>(parts, nullptr, true);
            d.actual = a.take<Bits>(n, nullptr, true);
            d.valid = a.take<Bits>(n, nullptr, true);
            d.bad = a.take<int>(n, nullptr, true);
            d.invalid = a.take<int>(1, nullptr, true);
            d.crossed = a.take<int>(width, nullptr, true);
        }
        return a.take(count, desc.data());
    };
    layout();
    m.allocated = a.size;
    if (a.size > budget) return -4;
    cudaDeviceProp prop;
    int id;
    check(cudaGetDevice(&id));
    check(cudaGetDeviceProperties(&prop, id));
    std::snprintf(m.device, sizeof(m.device), "%.127s", prop.name);
    check(cudaMalloc(&a.data, a.size));
    std::vector<Part> partial(count*parts);
    std::vector<int> bad(count*n);
    Event before, after;
    auto start = Clock::now();
    Device* batch = layout();
    check(cudaDeviceSynchronize());
    m.h2d_ms = elapsed(start);
    m.uploaded = a.upload;

    start = Clock::now();
    check(cudaEventRecord(before.value));
    sources<<<dim3((n+threads-1)/threads, r.inputs, count), threads>>>(batch);
    check(cudaGetLastError());
    for (int k = 0; k < depth; ++k) {
        dim3 grid(blocks, levels[k+2]-levels[k+1], count);
        propagate<<<grid, threads>>>(batch, k, levels[k+1]-r.inputs, levels[k], k+1 == depth);
        check(cudaGetLastError());
    }
    receive<<<dim3(blocks, r.outputs, count), threads>>>(batch, levels[depth], depth & 1);
    check(cudaGetLastError());
    check(cudaEventRecord(after.value));
    check(cudaEventSynchronize(after.value));
    m.kernel_wall_ms = elapsed(start);
    float device_ms;
    check(cudaEventElapsedTime(&device_ms, before.value, after.value));
    m.kernel_ms = device_ms;

    start = Clock::now();
    for (int i = 0; i < count; ++i) {
        const Device& d = desc[i];
        int invalid;
        a.read(&invalid, d.invalid, sizeof(invalid));
        if (invalid) return -3;
        a.read(partial.data()+i*parts, d.parts, parts*sizeof(Part));
        a.read(bad.data()+i*n, d.bad, n*sizeof(int));
        a.read(jobs[i].actual, d.actual, n*sizeof(Bits));
        a.read(jobs[i].valid, d.valid, n*sizeof(Bits));
        if (d.trace) a.read(jobs[i].trace, d.trace, n*r.outputs*sizeof(Pulse));
    }
    m.d2h_ms = elapsed(start);
    m.downloaded = a.download;
    start = Clock::now();
    for (int i = 0; i < count; ++i)
        merge(jobs[i], partial.data()+i*parts, blocks, bad.data()+i*n);
    m.merge_ms = elapsed(start);
    return 0;
}
} // namespace

extern "C" __attribute__((visibility("default"))) int replay_cuda_v4(const Job* jobs, int count, uint64_t budget, Metrics* metrics) {
    *metrics = {};
    try {
        return execute(jobs, count, budget, *metrics);
    } catch (cudaError_t code) {
        std::fprintf(stderr, "CUDA pulse replay failed: %s\n", cudaGetErrorString(code));
        return -2;
    } catch (const std::bad_alloc&) {
        return -1;
    }
}

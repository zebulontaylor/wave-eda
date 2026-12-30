#include "pulses.hpp"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <numeric>
#include <stdexcept>
#include <new>
#include <vector>

using std::max;
using std::min;
using std::vector;

using Wire = vector<Pulse>;

constexpr int ARITY[] = {1, 2, 2, 3, 3};

static inline int logic(int op, int pattern) {
    switch (op) {
        case SBUF: return pattern;
        case SAND: return pattern == 3;
        case SXOR: return pattern == 1 || pattern == 2;
        case SMAJ: return pattern == 3 || pattern >= 5;
        default: return pattern == 1 || pattern == 2 || pattern == 4 || pattern == 7;
    }
}

struct Response { double delay, width; };

// Interpolate both half-supply crossings at one phase.
static inline Response lookup(const Curve& c, const Point* points, double phase, bool assist) {
    const Point *p = points + c.offset, *end = p + c.length;
    if (!assist || phase < p->phase || phase > end[-1].phase) return {c.off, c.off_width};
    if (phase == end[-1].phase) return {end[-1].delay, end[-1].width};
    const Point* b = std::upper_bound(p, end, phase,
        [](double x, const Point& y) { return x < y.phase; });
    const auto& a = b[-1];
    const double f = (phase - a.phase) / (b->phase - a.phase);
    return {a.delay + f * (b->delay - a.delay), a.width + f * (b->width - a.width)};
}

struct Monitor {
    Stats& s;
    vector<char> bad;
    Monitor(Stats& stats, int n): s(stats), bad(n) {
        s = {};
        s.good = n;
        s.bad_kind = s.bad_node = s.bad_launch = -1;
        s.min_delay = s.min_phase = INFINITY;
        s.max_delay = s.max_phase = -INFINITY;
        for (auto& x: s.minimum) x = INFINITY;
    }

    void fail(Check check, int launch, int node, double t, double margin=0) {
        ++s.errors[check];
        if (!bad[launch]) {
            bad[launch] = true;
            --s.good;
        }
        if (s.bad_launch < 0 || launch < s.bad_launch) {
            s.bad_kind = check;
            s.bad_launch = launch;
            s.bad_node = node;
            s.bad_time = t;
            s.bad_margin = margin;
        }
    }

    inline bool test(Check check, int launch, int node, double t, double margin) {
        if (margin < s.minimum[check] ||
                (margin == s.minimum[check] && launch < s.limit_launch[check])) {
            s.minimum[check] = margin;
            s.limit_launch[check] = launch;
            s.limit_node[check] = node;
        }
        if (margin > 0 || (margin == 0 && check != PHASE && check != OUTPUT_GAP)) return true;
        fail(check, launch, node, t, margin);
        return false;
    }
};

static void propagate(const Run& r, int node, vector<Wire>& wires, Monitor& mon) {
    const Gate& g = r.gates[node - r.inputs];
    const int narg = ARITY[g.op];
    const Pulse *arg[3];
    for (int j = 0; j < narg; ++j) arg[j] = wires[g.arg[j]].data();
    Wire& out = wires[node];
    out.resize(r.n);
    double prev_end = -INFINITY, prev_fall = -INFINITY;
    double ready = -INFINITY;
    for (int i = 0; i < r.n; ++i) {
        int pattern = 0;
        double first = INFINITY, last = -INFINITY;
        for (int j = 0; j < narg; ++j) {
            const Pulse& p = arg[j][i];
            pattern = 2 * pattern + p.rail;
            first = min(first, p.rise);
            last = max(last, p.fall());
        }
        // A violation invalidates the run. Keep propagating the ideal candidate
        // so the diagnostic trace can identify the other affected launches.
        const Curve& row = r.curves[g.row[pattern]];
        const int value = logic(g.op, pattern);
        int active[3] = {0, 1, 2};
        const int used = g.op == SMAJ ? 2 : narg;
        if (g.op == SMAJ) {
            // Scan in pin order so ties retain the order used by the reference.
            int a = -1, b = -1;
            for (int j = 0; j < 3; ++j) {
                if (arg[j][i].rail != value) continue;
                if (a < 0 || arg[j][i].rise < arg[a][i].rise) {
                    b = a;
                    a = j;
                } else if (b < 0 || arg[j][i].rise < arg[b][i].rise) {
                    b = j;
                }
            }
            active[0] = a;
            active[1] = b;
        }
        double trigger = -INFINITY, expire = INFINITY;
        for (int j = 0; j < used; ++j) {
            const auto& p = arg[active[j]][i];
            trigger = max(trigger, p.rise);
            expire = min(expire, p.fall());
        }
        const int tap_idx = (2*i)*r.depth + g.stage;
        const double tap = r.taps[tap_idx] + g.skew;
        const double phase = trigger - tap;
        if (r.assist) {
            // Never fold a late token onto the next timing pulse.
            const double before = i ? r.taps[tap_idx] - r.taps[tap_idx-2*r.depth] : r.period;
            const double after = i+1 < r.n ? r.taps[tap_idx+2*r.depth] - r.taps[tap_idx] : r.period;
            mon.test(PHASE, i, node, trigger, min(0.5*before + phase, 0.5*after - phase));
        }
        mon.test(OVERLAP, i, node, trigger, (expire-trigger) - g.scale * row.overlap);
        if (row.high) {
            double margin = INFINITY;
            for (int j = 0; j < narg; ++j) {
                const double w = arg[j][i].width;
                margin = min(margin, min(w - g.scale*row.low, g.scale*row.high - w));
            }
            mon.test(INPUT_WIDTH, i, node, trigger, margin);
        }
        mon.test(SEPARATION, i, node, first, first - prev_end);
        mon.test(RECOVERY, i, node, trigger, trigger - ready);
        prev_end = last;
        mon.s.min_phase = min(mon.s.min_phase, phase);
        mon.s.max_phase = max(mon.s.max_phase, phase);
        const Point* samples = r.points + row.offset;
        if (phase < samples[0].phase || phase > samples[row.length-1].phase)
            ++mon.s.outside;
        // Isolate the effect of phase feedback by replaying a separate,
        // unperturbed run's lookup phase at the same gate and launch.
        size_t index = size_t(node - r.inputs)*r.n + i;
        if (r.record) r.record[index] = phase;
        auto y = lookup(row, r.points, r.frozen ? r.frozen[index] : phase, r.assist != 0);
        if (row.clip) {
            for (int j = 0; j < used; ++j) {
                const int pin = active[j];
                const double dt = min(row.clip, trigger - arg[pin][i].rise);
                y.delay += dt * row.delay_coeff[pin];
                y.width += dt * row.width_coeff[pin];
            }
        }
        const double rise = trigger + g.scale * y.delay;
        const double width = g.scale * y.width;
        if (!(y.delay > 0 && width > 0 && std::isfinite(rise + width)))
            throw std::domain_error("invalid response");
        mon.test(OUTPUT_GAP, i, node, rise, rise - prev_fall);
        out[i] = {rise, width, value, i};
        ready = trigger + g.scale * row.recovery;
        prev_fall = rise + width;
        ++mon.s.fired;
    }
}

// Walk settled events in time order. A late arrival can leave one sample
// empty and the next with two arrivals even when the logical bits repeat.
static void receive(const Run& r, Wire& wire, int bit, const double* params,
                    Monitor& mon, uint64_t* actual, uint64_t* valid) {
    const int pin = r.pins[bit];
    const auto mask = uint64_t(1) << bit;
    const double* rx = params ? params + 1 + 4*bit : nullptr;
    vector<int> order(r.n);
    std::iota(order.begin(), order.end(), 0);
    auto earlier = [&](int a, int b) { return wire[a].rise < wire[b].rise; };
    if (rx && !std::is_sorted(order.begin(), order.end(), earlier))
        std::stable_sort(order.begin(), order.end(), earlier);
    int next = 0;
    for (int i = 0; i < r.n; ++i) {
        Pulse& p = wire[i];
        const double dt = p.rise - r.src[2*i*r.inputs];
        mon.s.min_delay = min(mon.s.min_delay, dt);
        mon.s.max_delay = max(mon.s.max_delay, dt);
        int selected = i;
        if (rx) {
            const double sample = params[0] + i*r.period;
            mon.test(RX_WIDTH, i, pin, p.rise, p.width - rx[0]);
            mon.test(SETUP, i, pin, p.rise, sample - (p.rise + rx[2]));
            if (i) {
                mon.test(RX_GAP, i, pin, p.rise, p.rise - wire[i-1].fall() - rx[1]);
                mon.test(HOLD, i, pin, p.rise, p.rise + rx[3] - (sample - r.period));
            }
            int begin = next;
            while (next < r.n && wire[order[next]].rise + rx[2] <= sample) ++next;
            selected = next ? order[next-1] : -1;
            p.launch = selected;
            if (selected != i) mon.fail(MIXED, i, pin, sample, -1);
            if (next == begin) mon.fail(MISSING, i, pin, sample);
            for (int j = begin+1; j < next; ++j) mon.fail(EXTRA, i, pin, sample);
            if (next != begin + 1) continue;
        }
        if (wire[selected].rail != int((r.expected[i] >> bit) & 1)) mon.fail(WRONG, i, pin, p.rise, -1);
        if (wire[selected].rail) actual[i] |= mask;
        valid[i] |= mask;
    }
    for (; rx && next < r.n; ++next) {
        const int i = order[next];
        mon.fail(EXTRA, i, pin, wire[i].rise);
    }
}

extern "C" int replay_native_v4(const Run* run, const double* receiver, Stats* stats,
                             uint64_t* actual, uint64_t* valid, Pulse* trace) {
    try {
        const Run& r = *run;
        Monitor mon(*stats, r.n);
        vector<Wire> wires(r.inputs + r.nodes);
        vector<int> readers(wires.size());
        for (int j = 0; j < r.nodes; ++j) {
            const Gate& g = r.gates[j];
            for (int k = 0; k < ARITY[g.op]; ++k) ++readers[g.arg[k]];
        }
        for (int j = 0; j < r.outputs; ++j) ++readers[r.pins[j]];
        for (int k = 0; k < r.inputs; ++k) {
            auto& input = wires[k];
            input.reserve(r.n);
            for (int i = 0; i < r.n; ++i) {
                double t = r.src[2*i*r.inputs+k], w = r.src[(2*i+1)*r.inputs+k];
                input.push_back({t, w, int((r.words[i] >> r.input_bits[k]) & 1), i});
            }
        }
        for (int j = 0; j < r.nodes; ++j) {
            int node = r.inputs+j;
            propagate(r, node, wires, mon);
            const Gate& g = r.gates[j];
            for (int k = 0; k < ARITY[g.op]; ++k) {
                int src = g.arg[k];
                if (--readers[src] == 0) Wire().swap(wires[src]);
            }
        }
        for (int j = 0; j < r.outputs; ++j) {
            auto& out = wires[r.pins[j]];
            receive(r, out, j, receiver, mon, actual, valid);
            if (trace) std::copy(out.begin(), out.end(), trace + size_t(j)*r.n);
        }
        return 0;
    } catch (const std::domain_error&) {
        return -3;
    } catch (const std::bad_alloc&) {
        return -1;
    } catch (...) {
        return -2;
    }
}

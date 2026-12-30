// For each receiver and launch, accumulate all integer-ps sampling errors as
// differences of intervals. The waveform itself remains in absolute fs.
#include <algorithm>
#include <cstdint>

using i64 = std::int64_t;
using u64 = std::uint64_t;

static i64 floor_ps(i64 fs) {
    return fs / 1000 - (fs % 1000 < 0);
}

// Aperture endpoints are allowed. An event exactly on the clock is a collision,
// even when the corresponding setup or hold requirement is zero.
static void add(i64* delta, i64 high, i64 a, i64 b, i64 weight) {
    a = std::max<i64>(0, a);
    b = std::min(high, b);
    if (a <= b) {
        delta[a] += weight;
        delta[b+1] -= weight;
    }
}

extern "C" void score_pin(const u64* events, unsigned n, const u64* expected,
                          unsigned count, unsigned bit, i64 start_fs, i64 period_fs,
                          i64 span_ps, const i64* limits, i64* errors, i64* aperture) {
    const i64 setup = std::max(limits[0], limits[2]);
    const i64 hold = std::max(limits[1], limits[3]);
    unsigned at = 0;
    for (unsigned i = 0; i < count; ++i) {
        const i64 t0 = start_fs + i * period_fs;
        const unsigned need = (expected[i] >> bit) & 1;
        while (at < n && i64(events[at] >> 2) < t0 - setup) ++at;
        unsigned value = at ? events[at - 1] & 3 : 2;
        for (unsigned j = at; j < n; ++j) {
            const i64 d = i64(events[j] >> 2) - t0;
            if (d > span_ps * 1000 + hold) break;
            const unsigned next = events[j] & 3;
            const i64 s = next > 1 ? setup : limits[2*next];
            const i64 h = next > 1 ? hold : limits[2*next+1];
            add(aperture, span_ps, floor_ps(d-std::max<i64>(1, h))+1,
                floor_ps(d+std::max<i64>(1, s)-1), 1);
            if (d >= 0) {
                if (value == need && d % 1000 == 0)
                    add(errors, span_ps, d/1000, d/1000, 1);
                // Count earlier mismatches relative to the final value below.
                const int change = (value != need) - (next != need);
                if (change) add(errors, span_ps, 0, floor_ps(d), change);
            }
            value = next;
        }
        if (value != need) add(errors, span_ps, 0, span_ps, 1);
    }
}

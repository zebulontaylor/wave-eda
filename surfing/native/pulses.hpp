// Shared CPU/CUDA interface to binding.py. Times are absolute picoseconds.
#pragma once
#include <cstdint>

struct Gate {
    int32_t op, stage, arg[3], row[8];
    double scale, skew;
};

struct Curve {
    int32_t offset, length;
    double off, off_width, recovery, overlap, low, high, clip;
    double delay_coeff[3], width_coeff[3];
};

struct Point { double phase, delay, width; };
struct Pulse {
    double rise, width;
    int32_t rail, launch;
    double fall() const { return rise + width; }
};

enum { SBUF, SAND, SXOR, SMAJ, SXOR3 };

enum Check { SEPARATION, OVERLAP, RECOVERY, OUTPUT_GAP, PHASE,
             RX_WIDTH, RX_GAP, SETUP, HOLD, INPUT_WIDTH, MISSING, EXTRA, WRONG, MIXED, CHECKS };

struct Stats {
    double minimum[CHECKS];
    int64_t errors[CHECKS];
    int32_t limit_launch[CHECKS], limit_node[CHECKS];
    int32_t bad_launch, bad_node, bad_kind, good;
    double bad_time, bad_margin;
    double min_delay, max_delay, min_phase, max_phase;
    int64_t fired, outside;
};

struct Run {
    int32_t n, inputs, nodes, depth, outputs, assist;
    double period;
    const Gate *gates;
    const Curve *curves;
    const Point *points;
    const int32_t *pins;
    const uint64_t *words, *expected;
    const double *src, *taps;
    const double *frozen;
    double *record;
    const int32_t *input_bits;
};

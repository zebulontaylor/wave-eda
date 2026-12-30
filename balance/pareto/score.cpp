// Re-evaluate every path for each proposed chain. One option changes the same
// input in every replica. Input arrays are prepared by local.py.
#include <algorithm>
#include <cmath>
#include <vector>

namespace {
struct Arc {
    int source, sink;
    double early, late;
};
struct Node {
    int begin, end;
    double setup, hold;
};
struct Sink {
    int rise;
    double consumer;
};
struct Chain {
    double rise, fall, pending_rise, pending_fall;
};
static_assert(sizeof(Arc) == 24 && sizeof(Node) == 24 && sizeof(Sink) == 16 && sizeof(Chain) == 32);
}

extern "C" void score(int nodes, int width, int copies,
                      const Node* graph, const Arc* arcs, const Sink* loads,
                      const double* first, const double* last,
                      const Chain* current, int proposals, const int* keys,
                      const Chain* options, double* cost,
                      int cycles, double period, double uncertainty, double temperature) {
    std::vector<double> lo(first, first + nodes), hi(last, last + nodes);
    std::vector<Chain> delays(current, current + width * copies);
    for (int i = 0; i < proposals; ++i) {
        for (int q = 0; q < copies; ++q)
            delays[keys[i] + q * width] = options[i];

        // Minimize a smooth maximum over the endpoint and pulse deficits.
        double penalty = 0;
        auto add = [&](double deficit) {
            if (deficit > -300) penalty += std::exp(deficit / temperature);
        };
        for (int v = 0; v < nodes; ++v) {
            const auto& node = graph[v];
            if (node.begin == node.end) continue; // fixed launch times
            double earliest = INFINITY, latest = -INFINITY;
            for (int a = node.begin; a < node.end; ++a) {
                const auto& edge = arcs[a];
                const auto& d = delays[edge.sink];
                const double delta = edge.source % 2 ? d.fall : d.rise;
                earliest = std::min(earliest, lo[edge.source] + edge.early + delta);
                latest = std::max(latest, hi[edge.source] + edge.late + delta);
            }
            lo[v] = earliest;
            hi[v] = latest;
            if (std::isfinite(node.setup)) {
                add(latest + node.setup - cycles * period);
                add((cycles - 1) * period + node.hold - earliest);
            }
        }
        for (int j = 0; j < width * copies; ++j) {
            const auto& d = delays[j];
            const auto& pin = loads[j];
            const int r = pin.rise, f = r + 1;
            // Pending chain stages can be cancelled by an opposite edge.
            double peak = std::max(hi[r] - lo[f] + d.pending_rise,
                                   hi[f] - lo[r] + d.pending_fall);
            if (pin.consumer > 0) {
                double spread = std::max(hi[r] + d.rise, hi[f] + d.fall)
                              - std::min(lo[r] + d.rise, lo[f] + d.fall);
                peak = std::max(peak, spread + pin.consumer);
            }
            add(peak + uncertainty - period);
        }
        cost[i] += penalty;
        for (int q = 0; q < copies; ++q) {
            const int s = keys[i] + q * width;
            delays[s] = current[s];
        }
    }
}

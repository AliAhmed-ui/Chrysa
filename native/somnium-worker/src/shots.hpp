// Stage 3: shot boundaries.
//
// The film is decoded densely but tiny (64x36 RGB at 6 frames per second) in segments of a few minutes,
// so that a checkpoint can be written after each one. Every sampled frame is reduced to a 64-number
// feature (a luma histogram and a coarse 4x4 colour layout) and consecutive features are compared:
//   * hard cuts: a frame-to-frame distance that is a local peak and clearly above the recent median;
//   * fades through black: a run of near-black frames;
//   * dissolves: a large change across one second that was made of small steps, with a stable picture
//     on both sides.
// Nothing here is a model. Times are accurate to one sample (about 0.17 s).
#pragma once

#include <array>
#include <atomic>
#include <cstdint>
#include <expected>
#include <functional>
#include <string>
#include <vector>

#include "frames.hpp"
#include "json.hpp"
#include "metrics.hpp"
#include "probe.hpp"

namespace somnium {

inline constexpr int kShotsVersion = 2;
inline constexpr int kShotDim = 64;  // 16 luma bins + 4x4 grid of mean R, G, B

struct ShotFeature {
    static constexpr int kTextureWidth = 48;
    static constexpr int kTextureHeight = 24;
    std::array<float, kShotDim> v{};
    std::array<std::int8_t, kTextureWidth * kTextureHeight> texture{};
    float black = 0.f;  // share of pixels below 3% luma
};

enum class BoundaryKind { Cut, Fade, Dissolve };
const char* boundary_name(BoundaryKind kind);

struct Boundary {
    int frame = 0;  // index of the first sample of the new shot
    BoundaryKind kind = BoundaryKind::Cut;
    double strength = 0.0;
};

struct ShotParams {
    double fps = 6.0;
    double cut_floor = 0.20;       // a hard cut is never less different than this
    double cut_ratio = 2.4;        // ... and at least this many times the recent median step
    double texture_cut_floor = 0.32;
    int median_window = 12;        // samples of history for that median
    double min_shot_seconds = 0.4;
    int dissolve_window = 6;       // samples a dissolve is looked for across
    double dissolve_floor = 0.30;
    double stable = 0.10;          // how still the picture must be on either side of a dissolve
    int fade_min_samples = 3;      // near-black samples that make a fade
    double black_share = 0.97;
};

ShotFeature make_feature(const Image& image);
double feature_distance(const ShotFeature& a, const ShotFeature& b);

// Boundaries among the samples (in increasing order of ``frame``).
std::vector<Boundary> detect_boundaries(const std::vector<ShotFeature>& features, const ShotParams& params);

struct ShotsOptions {
    const std::atomic<bool>* pause = nullptr;
    int threads = 1;
    double fps = 6.0;
    double segment_seconds = 240.0;
    double context_seconds = 4.0;  // decoded either side of a segment so its edges are judged in context
    std::string ffmpeg = "ffmpeg";
};

struct ShotsHooks {
    std::function<bool()> gate;
    std::function<void(int done, int total)> progress;
    std::function<void(const json::Value& cursor)> checkpoint;
    const std::atomic<bool>* cancel = nullptr;
};

// Result: {"shots": [{"s": start, "e": end, "k": "start|cut|fade|dissolve", "g": "<64 bytes as hex>"}...],
//          "fps": 6, "samples": n, "version": 1}. ``g`` is the shot's mean feature, quantised.
std::expected<json::Value, FramesError> run_shots(const std::string& path, const ProbeInfo& probe,
                                                  const ShotsOptions& options, const json::Value& cursor,
                                                  const ShotsHooks& hooks);

// Exposed for the tests: the quantised mean of a run of features as hex.
std::string signature_hex(const std::array<double, kShotDim>& sum, int count);

}  // namespace somnium

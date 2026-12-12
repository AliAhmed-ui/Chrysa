// Stages 4-5: representative frame selection and thumbnail generation.
//
// Candidates are spread over the runtime and decoded as *keyframes only* (-skip_frame nokey): one decoded
// picture per candidate instead of a whole GOP, which keeps a 4K HEVC title to a few seconds of work.
// Each candidate is measured (metrics.hpp), the black / blown-out / flat / blurry ones are rejected, near
// duplicates are dropped, and the most appealing remainder is written as JPEG next to nothing else: the
// original file is only ever read.
#pragma once

#include <atomic>
#include <expected>
#include <functional>
#include <optional>
#include <string>
#include <vector>

#include "json.hpp"
#include "metrics.hpp"
#include "probe.hpp"

namespace somnium {

inline constexpr int kFramesVersion = 1;
inline constexpr const char* kToneMap =
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
    "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,";

struct Candidate {
    int index = 0;
    double requested = 0.0;  // where it was asked for (seconds)
    double time = 0.0;       // the keyframe actually decoded
    FrameMetrics metrics;
    bool decoded = false;    // false: nothing could be decoded there

    json::Value to_json() const;
    static Candidate from_json(const json::Value& v);
};

struct FramesOptions {
    const std::atomic<bool>* pause = nullptr;
    int frame_count = 12;     // how many to keep at most
    int candidates = 36;      // how many to look at
    int analysis_width = 384; // decode size for measuring
    int frame_width = 960;    // size of the stored JPEGs
    int hero_width = 1920;    // the single most appealing frame is also stored this wide (0 = not at all)
    int threads = 1;
    std::string ffmpeg = "ffmpeg";
    bool tonemap = false;     // ffmpeg has zscale + tonemap (HDR sources are tone-mapped to SDR)
    bool exact_fallback = true;  // when a keyframe will not decode, also try an exact (slow) decode
};

struct SelectedFrame {
    Candidate candidate;
    std::string path;
    int width = 0;
    int height = 0;
};

// Positions (seconds) of the candidates: evenly spread over 4%..92% of the runtime, skipping the
// opening logos and the end credits.
std::vector<double> candidate_times(double duration, int count);

// Picks up to ``count`` usable, mutually distinct candidates (highest appeal first), returned in
// chronological order. ``rejected`` receives a count per verdict.
std::vector<Candidate> select_frames(const std::vector<Candidate>& candidates, int count, double duration,
                                     json::Value* rejected = nullptr);

struct FramesHooks {
    std::function<bool()> gate;  // blocks while paused; false = stop now (cancel / shutdown)
    std::function<void(int done, int total)> progress;
    std::function<void(const json::Value& cursor)> checkpoint;
    const std::atomic<bool>* cancel = nullptr;
};

struct FramesError {
    std::string code;  // decode_failed | disk_full | cancelled | io
    std::string message;
};

// Runs the stage from ``cursor`` (null = from the start). Returns the stage result:
// {"frames": [...], "candidates": n, "usable": n, "rejected": {...}}.
std::expected<json::Value, FramesError> run_frames(const std::string& path, const ProbeInfo& probe,
                                                   const std::string& output_dir, const FramesOptions& options,
                                                   const json::Value& cursor, const FramesHooks& hooks);

// The time of the frame ffmpeg's showinfo numbered 0, from its log. Exposed for the tests.
double shown_time(const std::string& err);

// Exposed for the tests: decode one keyframe at or after ``time`` as RGB of the given width.
struct Decoded {
    Image image;
    double time = 0.0;
};
std::expected<Decoded, FramesError> decode_keyframe(const std::string& path, const ProbeInfo& probe, double time,
                                                    int width, const FramesOptions& options,
                                                    const std::atomic<bool>* cancel);

}  // namespace somnium

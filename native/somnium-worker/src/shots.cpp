#include "shots.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>

#include "process.hpp"

namespace somnium {

namespace {

constexpr int kW = 64;
constexpr int kH = 36;

double clamp01(double x) { return std::min(1.0, std::max(0.0, x)); }

double median_of(std::vector<double> v) {
    if (v.empty()) return 0.0;
    std::nth_element(v.begin(), v.begin() + static_cast<long>(v.size() / 2), v.end());
    return v[v.size() / 2];
}

double texture_distance(const ShotFeature& a, const ShotFeature& b) {
    int dot = 0, aa = 0, bb = 0;
    for (std::size_t i = 0; i < a.texture.size(); ++i) {
        const int x = a.texture[i], y = b.texture[i];
        dot += x * y;
        aa += x * x;
        bb += y * y;
    }
    if (!aa || !bb) return 0.0;
    return clamp01((1.0 - dot / std::sqrt(static_cast<double>(aa) * bb)) * 0.5);
}

}  // namespace

const char* boundary_name(BoundaryKind kind) {
    switch (kind) {
        case BoundaryKind::Cut: return "cut";
        case BoundaryKind::Fade: return "fade";
        case BoundaryKind::Dissolve: return "dissolve";
    }
    return "cut";
}

ShotFeature make_feature(const Image& image) {
    ShotFeature f;
    if (!image.valid()) return f;
    std::array<double, 16> hist{};
    std::array<double, 48> grid{};
    std::array<int, 16> cell_count{};
    long dark = 0;
    const long pixels = static_cast<long>(image.width) * image.height;
    for (int y = 0; y < image.height; ++y) {
        const int gy = std::min(3, y * 4 / image.height);
        for (int x = 0; x < image.width; ++x) {
            const std::uint8_t* p = &image.rgb[(static_cast<std::size_t>(y) * image.width + x) * 3];
            const double luma = (0.2126 * p[0] + 0.7152 * p[1] + 0.0722 * p[2]) / 255.0;
            hist[std::min(15, static_cast<int>(luma * 16))] += 1.0;
            if (luma < 0.03) ++dark;
            const int cell = gy * 4 + std::min(3, x * 4 / image.width);
            ++cell_count[cell];
            for (int c = 0; c < 3; ++c) grid[cell * 3 + c] += p[c] / 255.0;
        }
    }
    for (int i = 0; i < 16; ++i) f.v[i] = static_cast<float>(hist[i] / pixels);
    for (int cell = 0; cell < 16; ++cell)
        for (int c = 0; c < 3; ++c) f.v[16 + cell * 3 + c] = static_cast<float>(grid[cell * 3 + c] / std::max(1, cell_count[cell]));
    f.black = static_cast<float>(static_cast<double>(dark) / pixels);

    // Remove absolute exposure from a small luma image. The centre crop reduces the
    // influence of letterbox bars and lets the cut detector compare even very dark shots.
    std::array<double, ShotFeature::kTextureWidth * ShotFeature::kTextureHeight> luma{};
    double sum = 0.0, square = 0.0;
    for (int y = 0; y < ShotFeature::kTextureHeight; ++y) {
        const int sy = (y + 3) * image.height / (ShotFeature::kTextureHeight + 6);
        for (int x = 0; x < ShotFeature::kTextureWidth; ++x) {
            const int sx = x * image.width / ShotFeature::kTextureWidth;
            const auto* p = image.rgb.data() + (static_cast<size_t>(sy) * image.width + sx) * 3;
            const double value = (0.2126 * p[0] + 0.7152 * p[1] + 0.0722 * p[2]) / 255.0;
            luma[y * ShotFeature::kTextureWidth + x] = value;
            sum += value;
            square += value * value;
        }
    }
    const double mean = sum / luma.size();
    const double variance = square / luma.size() - mean * mean;
    if (variance > 0.000025) {
        const double scale = 36.0 / std::sqrt(variance);
        for (std::size_t i = 0; i < luma.size(); ++i)
            f.texture[i] = static_cast<std::int8_t>(std::lround(std::clamp((luma[i] - mean) * scale, -127.0, 127.0)));
    }
    return f;
}

double feature_distance(const ShotFeature& a, const ShotFeature& b) {
    double hist = 0.0;
    for (int i = 0; i < 16; ++i) hist += std::fabs(a.v[i] - b.v[i]);
    hist *= 0.5;  // 0..1
    double layout = 0.0;
    for (int i = 16; i < kShotDim; ++i) layout += std::fabs(a.v[i] - b.v[i]);
    layout /= 48.0;
    return 0.5 * hist + 0.5 * clamp01(layout * 3.0);
}

std::vector<Boundary> detect_boundaries(const std::vector<ShotFeature>& f, const ShotParams& p) {
    const int n = static_cast<int>(f.size());
    std::vector<Boundary> found;
    if (n < 3) return found;
    std::vector<double> d(n, 0.0);  // d[i]: step from sample i-1 to i
    std::vector<double> texture(n, 0.0);
    for (int i = 1; i < n; ++i) {
        d[i] = feature_distance(f[i - 1], f[i]);
        texture[i] = texture_distance(f[i - 1], f[i]);
    }
    std::vector<char> black(n, 0);
    for (int i = 0; i < n; ++i) black[i] = f[i].black >= p.black_share;
    std::vector<char> claimed(n, 0);  // samples that belong to a fade or dissolve already

    // Hard cuts. (A jump into or out of black is a cut too: black pieces and black cuts are common.)
    for (int i = 1; i < n; ++i) {
        std::vector<double> history;
        for (int k = std::max(1, i - p.median_window); k < i; ++k) history.push_back(d[k]);
        const double threshold = std::max(p.cut_floor, p.cut_ratio * median_of(history));
        const double next_d = i + 1 < n ? d[i + 1] : 0.0;
        const double adjacent_texture = std::max(texture[i - 1], i + 1 < n ? texture[i + 1] : 0.0);
        const bool abrupt_texture = texture[i] >= p.texture_cut_floor && adjacent_texture < texture[i] * 0.66;
        const bool abrupt_colour = d[i] >= threshold && d[i] >= d[i - 1] && d[i] >= next_d;
        const bool sustained_motion = adjacent_texture > 0.30 && adjacent_texture > texture[i] * 0.66;
        if (!abrupt_texture && (!abrupt_colour || sustained_motion)) continue;
        if (i + 1 < n && feature_distance(f[i - 1], f[i + 1]) < threshold * 0.5 &&
            texture_distance(f[i - 1], f[i + 1]) < p.texture_cut_floor * 0.5) continue;
        if (i >= 2 && feature_distance(f[i - 2], f[i]) < threshold * 0.5 &&
            texture_distance(f[i - 2], f[i]) < p.texture_cut_floor * 0.5) continue;
        found.push_back({i, BoundaryKind::Cut, std::max(d[i], texture[i])});
        claimed[i] = 1;
    }

    // Fades: a run of near-black samples that is entered and left gradually (a run with a hard cut at
    // either end is already two boundaries).
    for (int i = 0; i < n;) {
        if (!black[i]) { ++i; continue; }
        int j = i;
        while (j < n && black[j]) ++j;
        if (j - i >= p.fade_min_samples && i > 0 && j < n) {
            const bool hard = std::any_of(found.begin(), found.end(), [&](const Boundary& b) {
                return b.kind == BoundaryKind::Cut && (std::abs(b.frame - i) <= 1 || std::abs(b.frame - j) <= 1);
            });
            if (!hard) {
                found.push_back({(i + j) / 2, BoundaryKind::Fade, 1.0});
                for (int k = std::max(0, i - 2); k < std::min(n, j + 2); ++k) claimed[k] = 1;
            }
        }
        i = j;
    }

    // Dissolves: a big change across the window that was made of small steps, still on both sides.
    const int g = p.dissolve_window;
    for (int i = g + 2; i + 2 < n; ++i) {
        bool free = true;
        for (int k = i - g; k <= i + 1 && free; ++k) free = !claimed[k];
        if (!free) continue;
        const double across = feature_distance(f[i - g], f[i]);
        if (across < p.dissolve_floor) continue;
        double biggest = 0.0;
        double biggest_texture = 0.0;
        for (int k = i - g + 1; k <= i; ++k) {
            biggest = std::max(biggest, d[k]);
            biggest_texture = std::max(biggest_texture, texture[k]);
        }
        if (biggest >= std::max(p.cut_floor, across * 0.6)) continue;  // one jump, not a gradual change
        if (biggest_texture > p.texture_cut_floor) continue;  // sustained fast motion
        if (feature_distance(f[i - g - 2], f[i - g]) > p.stable || feature_distance(f[i], f[i + 2]) > p.stable) continue;
        found.push_back({i - g / 2, BoundaryKind::Dissolve, across});
        for (int k = i - g; k <= i + 1; ++k) claimed[k] = 1;
        i += g;
    }

    std::sort(found.begin(), found.end(), [](const Boundary& a, const Boundary& b) { return a.frame < b.frame; });
    const int min_gap = std::max(1, static_cast<int>(std::lround(p.min_shot_seconds * p.fps)));
    std::vector<Boundary> kept;
    for (const auto& b : found) {
        if (!kept.empty() && b.frame - kept.back().frame < min_gap) {
            if (b.strength > kept.back().strength) kept.back() = b;
            continue;
        }
        kept.push_back(b);
    }
    return kept;
}

std::string signature_hex(const std::array<double, kShotDim>& sum, int count) {
    static const char* digits = "0123456789abcdef";
    std::string out;
    out.reserve(kShotDim * 2);
    for (int i = 0; i < kShotDim; ++i) {
        const double mean = count > 0 ? sum[i] / count : 0.0;
        // histogram bins are mostly small: a square root spreads them; the layout values are already 0..1
        const double scaled = i < 16 ? std::sqrt(clamp01(mean)) : clamp01(mean);
        const int byte = static_cast<int>(std::lround(scaled * 255.0));
        out.push_back(digits[byte >> 4]);
        out.push_back(digits[byte & 15]);
    }
    return out;
}

namespace {

struct OpenShot {
    double start = 0.0;
    std::string kind = "start";
    std::array<double, kShotDim> sum{};
    int count = 0;
};

json::Value shot_json(const OpenShot& shot, double end) {
    return json::Value::object({{"s", std::round(shot.start * 1000) / 1000}, {"e", std::round(end * 1000) / 1000},
                                {"k", shot.kind}, {"g", signature_hex(shot.sum, shot.count)}});
}

// Decodes [from, from+length) as 64x36 RGB samples at ``fps``. A decode that fails part-way still gives
// the samples that were read (damaged files exist).
std::expected<std::vector<ShotFeature>, FramesError> decode_samples(const std::string& path, double from, double length,
                                                                    const ShotsOptions& o,
                                                                    const std::atomic<bool>* cancel) {
    char fps[96], ss[32], t[32];
    std::snprintf(fps, sizeof fps, "fps=%g,scale=%d:%d:flags=area,format=rgb24", o.fps, kW, kH);
    std::snprintf(ss, sizeof ss, "%.3f", from);
    std::snprintf(t, sizeof t, "%.3f", length);
    RunOptions options;
    options.cancel = cancel;
    options.pause = o.pause;
    options.timeout = std::chrono::minutes(15);
    options.max_output = 64u << 20;
    const auto result = run({o.ffmpeg, "-v", "error", "-nostdin", "-skip_loop_filter", "all", "-threads",
                             std::to_string(std::max(1, o.threads)), "-ss", ss, "-t", t, "-i", path, "-an", "-sn",
                             "-dn", "-vf", fps, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"}, options);
    if (result.cancelled) return std::unexpected(FramesError{"cancelled", "cancelled"});
    if (!result.spawn_error.empty()) return std::unexpected(FramesError{"io", result.spawn_error});
    const std::size_t frame_bytes = static_cast<std::size_t>(kW) * kH * 3;
    std::vector<ShotFeature> out;
    Image image;
    image.width = kW;
    image.height = kH;
    for (std::size_t at = 0; at + frame_bytes <= result.out.size(); at += frame_bytes) {
        image.rgb.assign(result.out.begin() + static_cast<long>(at), result.out.begin() + static_cast<long>(at + frame_bytes));
        out.push_back(make_feature(image));
    }
    if (out.empty() && !result.ok()) return std::unexpected(FramesError{"decode_failed", result.err});
    return out;
}

}  // namespace

std::expected<json::Value, FramesError> run_shots(const std::string& path, const ProbeInfo& probe,
                                                  const ShotsOptions& options, const json::Value& cursor,
                                                  const ShotsHooks& hooks) {
    ShotParams params;
    params.fps = options.fps;
    const double duration = probe.duration;
    const double step = options.segment_seconds;
    const int total = std::max(1, static_cast<int>(std::ceil(duration / step)));

    std::vector<json::Value> done;  // finished shots
    OpenShot open;
    double next = 0.0;
    long samples = 0;
    double motion = 0.0;
    long motion_pairs = 0;
    if (cursor.is_object() && cursor.get("version").integer() == kShotsVersion &&
        std::fabs(cursor.get("fps").number() - options.fps) < 1e-9 && cursor.get("step").number() == step) {
        next = cursor.get("next").number();
        samples = cursor.get("samples").integer();
        motion = cursor.get("motion").number();
        motion_pairs = cursor.get("motion_pairs").integer();
        for (const auto& s : cursor.get("shots").items()) done.push_back(s);
        const auto& o = cursor.get("open");
        open.start = o.get("start").number();
        open.kind = o.get("kind").string_or("start");
        open.count = static_cast<int>(o.get("count").integer());
        const auto& sum = o.get("sum").items();
        if (sum.size() == kShotDim)
            for (int i = 0; i < kShotDim; ++i) open.sum[i] = sum[i].number();
        else
            next = 0.0, done.clear(), open = OpenShot{}, samples = motion_pairs = 0, motion = 0.0;
    }

    int empty_segments = 0, segments = 0;
    for (double seg = next; seg < duration; seg += step) {
        if (hooks.gate && !hooks.gate()) return std::unexpected(FramesError{"cancelled", "cancelled"});
        const double a = std::max(0.0, seg - options.context_seconds);
        const double b = std::min(duration, seg + step + options.context_seconds);
        auto decoded = decode_samples(path, a, b - a, options, hooks.cancel);
        if (!decoded) {
            if (decoded.error().code != "decode_failed") return std::unexpected(decoded.error());
            ++empty_segments;
            ++segments;
        } else {
            ++segments;
            const auto& f = *decoded;
            const auto boundaries = detect_boundaries(f, params);
            const int lead = static_cast<int>(std::lround((seg - a) * options.fps));
            const int stop = std::min<int>(static_cast<int>(f.size()), lead + static_cast<int>(std::lround(step * options.fps)));
            std::size_t bi = 0;
            while (bi < boundaries.size() && boundaries[bi].frame < lead) ++bi;
            for (int i = lead; i < stop; ++i) {
                const bool at_boundary = bi < boundaries.size() && boundaries[bi].frame == i;
                if (i > 0 && !at_boundary) {
                    motion += feature_distance(f[i - 1], f[i]);
                    ++motion_pairs;
                }
                while (bi < boundaries.size() && boundaries[bi].frame == i) {
                    const double at = a + (i - 0.5) / options.fps;  // between sample i-1 and i
                    if (open.count > 0) done.push_back(shot_json(open, at));
                    open = OpenShot{};
                    open.start = at;
                    open.kind = boundary_name(boundaries[bi].kind);
                    ++bi;
                }
                for (int k = 0; k < kShotDim; ++k) open.sum[k] += f[i].v[k];
                ++open.count;
                ++samples;
            }
        }
        if (empty_segments > 2 && empty_segments * 2 > segments)
            return std::unexpected(FramesError{"decode_failed", "most of the film cannot be decoded"});
        if (hooks.progress) hooks.progress(segments, total);
        if (hooks.checkpoint) {
            auto shots = json::Value::array();
            for (const auto& s : done) shots.push(s);
            auto sum = json::Value::array();
            for (double v : open.sum) sum.push(v);
            hooks.checkpoint(json::Value::object({
                {"version", kShotsVersion}, {"fps", options.fps}, {"step", step}, {"next", seg + step},
                {"samples", static_cast<std::int64_t>(samples)}, {"shots", std::move(shots)},
                {"motion", motion}, {"motion_pairs", static_cast<std::int64_t>(motion_pairs)},
                {"open", json::Value::object({{"start", open.start}, {"kind", open.kind}, {"count", open.count},
                                              {"sum", std::move(sum)}})}}));
        }
    }
    if (open.count > 0) done.push_back(shot_json(open, duration));
    auto shots = json::Value::array();
    for (auto& s : done) shots.push(std::move(s));
    return json::Value::object({{"shots", std::move(shots)}, {"fps", options.fps},
                                {"samples", static_cast<std::int64_t>(samples)}, {"version", kShotsVersion},
                                {"visual_change", motion_pairs ? json::Value(motion / motion_pairs) : json::Value()},
                                {"empty_segments", empty_segments}});
}

}  // namespace somnium

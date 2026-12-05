#include "frames.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <set>

#include "process.hpp"

namespace fs = std::filesystem;

namespace somnium {

namespace {

constexpr const char* kToneMap =
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
    "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,";

int height_for(int width, const ProbeInfo& probe) {
    double aspect = probe.display_aspect;
    if (aspect <= 0.0 && probe.height > 0) aspect = double(probe.width) / probe.height;
    if (aspect <= 0.0) aspect = 16.0 / 9.0;
    return std::max(2, static_cast<int>(std::lround(width / aspect / 2.0)) * 2);
}

std::string seconds(double t) {
    char buffer[32];
    std::snprintf(buffer, sizeof buffer, "%.3f", std::max(0.0, t));
    return buffer;
}

FramesError error_from(const RunResult& result, std::string_view what) {
    if (result.cancelled) return {"cancelled", "cancelled"};
    if (!result.spawn_error.empty()) return {"tool_missing", result.spawn_error};
    if (result.err.find("No space left on device") != std::string::npos) return {"disk_full", "no space left on device"};
    std::string message(what);
    if (result.timed_out) message += " (timed out)";
    const auto last = result.err.find_last_not_of("\r\n ");
    if (last != std::string::npos) {
        const auto start = result.err.rfind('\n', last);
        message += ": " + result.err.substr(start == std::string::npos ? 0 : start + 1, last + 1);
    }
    return {"decode_failed", message};
}

std::vector<std::string> input_args(const std::string& path, double time, const FramesOptions& options, bool keyframes) {
    std::vector<std::string> argv = {options.ffmpeg, "-nostdin", "-hide_banner", "-nostats",
                                     "-threads", std::to_string(std::max(1, options.threads))};
    if (keyframes) {
        argv.push_back("-skip_frame");
        argv.push_back("nokey");
    }
    argv.push_back("-ss");
    argv.push_back(seconds(time));
    argv.push_back("-i");
    argv.push_back("file:" + path);
    for (const char* a : {"-map", "0:v:0", "-an", "-sn", "-dn", "-frames:v", "1"}) argv.push_back(a);
    return argv;
}

std::string filter_chain(const ProbeInfo& probe, const FramesOptions& options, bool tonemap, int width, bool showinfo,
                         const char* scaler) {
    std::string chain;
    if (showinfo) chain += "showinfo,";
    if (tonemap && probe.hdr && options.tonemap) chain += kToneMap;
    chain += "scale=" + std::to_string(width) + ":" + std::to_string(height_for(width, probe)) + ":flags=" + scaler;
    chain += ",setsar=1";
    return chain;
}

}  // namespace

// showinfo logs "n:   0 pts: 400 pts_time:0.4 ..." for every frame through the graph, and with
// -frames:v 1 that is still often two frames (the graph pulls one ahead). The picture we keep is n = 0.
double shown_time(const std::string& err) {
    double first = 0.0;
    bool found = false;
    for (std::size_t at = err.find("pts_time:"); at != std::string::npos; at = err.find("pts_time:", at + 9)) {
        const double value = std::strtod(err.c_str() + at + 9, nullptr);
        const std::size_t line = err.rfind('\n', at);
        const std::size_t n = err.find(" n:", line == std::string::npos ? 0 : line);
        if (n != std::string::npos && n < at && std::strtol(err.c_str() + n + 3, nullptr, 10) == 0) return value;
        if (!found) {
            first = value;
            found = true;
        }
    }
    return first;
}

namespace {

std::string frame_name(double time, char prefix = 'f') {
    char buffer[32];
    std::snprintf(buffer, sizeof buffer, "%c%09lld.jpg", prefix, static_cast<long long>(std::llround(time * 1000.0)));
    return buffer;
}

std::expected<void, FramesError> write_jpeg(const std::string& path, const ProbeInfo& probe, double time,
                                            const std::string& target, const FramesOptions& options, int width,
                                            const std::atomic<bool>* cancel) {
    const std::string partial = target + ".part";
    FramesError last{"decode_failed", "no frame written"};
    // Same keyframe as the candidate (seeking just before it), then the exact frame as a fallback, each
    // first with tone mapping when the source is HDR.
    for (const bool keyframes : {true, false}) {
        for (const bool tonemap : {true, false}) {
            if (!tonemap && !(probe.hdr && options.tonemap)) continue;
            auto argv = input_args(path, keyframes ? time - 0.01 : time, options, keyframes);
            argv.insert(argv.begin() + 3, {"-loglevel", "error"});
            for (std::string a : {std::string("-vf"), filter_chain(probe, options, tonemap, width, false, "lanczos"),
                                  std::string("-q:v"), std::string("3"), std::string("-f"), std::string("mjpeg"),
                                  std::string("-y"), partial})
                argv.push_back(a);
            RunOptions run_options;
            run_options.timeout = std::chrono::seconds(90);
            run_options.cancel = cancel;
            const auto result = run(argv, run_options);
            std::error_code ec;
            if (result.ok() && fs::file_size(partial, ec) > 0 && !ec) {
                fs::rename(partial, target, ec);
                if (ec) {
                    fs::remove(partial, ec);
                    return std::unexpected(FramesError{"io", "cannot store frame: " + ec.message()});
                }
                return {};
            }
            fs::remove(partial, ec);
            last = error_from(result, "frame could not be written");
            if (last.code == "cancelled" || last.code == "disk_full" || last.code == "tool_missing")
                return std::unexpected(last);
        }
    }
    return std::unexpected(last);
}

}  // namespace

json::Value Candidate::to_json() const {
    return json::Value::object({
        {"i", index}, {"requested", std::round(requested * 1000) / 1000}, {"time", std::round(time * 1000) / 1000},
        {"decoded", decoded}, {"metrics", decoded ? metrics.to_json(true) : json::Value()},
    });
}

Candidate Candidate::from_json(const json::Value& v) {
    Candidate c;
    c.index = static_cast<int>(v.get("i").integer());
    c.requested = v.get("requested").number();
    c.time = v.get("time").number();
    c.decoded = v.get("decoded").boolean();
    if (c.decoded) c.metrics = FrameMetrics::from_json(v.get("metrics"));
    return c;
}

std::vector<double> candidate_times(double duration, int count) {
    std::vector<double> times;
    if (duration <= 0 || count <= 0) return times;
    for (int i = 0; i < count; ++i) times.push_back(duration * (0.04 + 0.88 * (i + 0.5) / count));
    return times;
}

std::vector<Candidate> select_frames(const std::vector<Candidate>& candidates, int count, double duration,
                                     json::Value* rejected) {
    std::vector<double> sharp;
    for (const auto& c : candidates)
        if (c.decoded) sharp.push_back(c.metrics.sharpness);
    double floor = 0.0;
    if (!sharp.empty()) {
        std::nth_element(sharp.begin(), sharp.begin() + sharp.size() / 2, sharp.end());
        floor = 0.3 * sharp[sharp.size() / 2];
    }
    json::Value counts = json::Value::object();
    std::vector<const Candidate*> usable;
    for (const auto& c : candidates) {
        const char* why = "undecodable";
        if (c.decoded) {
            const Verdict v = judge(c.metrics, floor);
            if (v == Verdict::Usable) {
                usable.push_back(&c);
                continue;
            }
            why = verdict_name(v);
        }
        counts.set(why, counts.get(why).integer() + 1);
    }
    if (rejected) *rejected = counts;
    std::stable_sort(usable.begin(), usable.end(),
                     [](const Candidate* a, const Candidate* b) { return appeal(a->metrics) > appeal(b->metrics); });

    std::vector<const Candidate*> chosen;
    const double gap = count > 0 ? duration / (count * 2.5) : 0.0;
    auto distinct = [&](const Candidate* c, bool spaced) {
        for (const auto* s : chosen) {
            if (s == c) return false;
            if (frame_distance(c->metrics, s->metrics) < 0.12) return false;
            if (spaced && std::abs(c->time - s->time) < gap) return false;
        }
        return true;
    };
    for (const bool spaced : {true, false}) {  // spread over the runtime first, then fill up
        for (const auto* c : usable) {
            if (static_cast<int>(chosen.size()) >= count) break;
            if (distinct(c, spaced)) chosen.push_back(c);
        }
    }
    std::vector<Candidate> out;
    for (const auto* c : chosen) out.push_back(*c);
    std::sort(out.begin(), out.end(), [](const Candidate& a, const Candidate& b) { return a.time < b.time; });
    return out;
}

std::expected<Decoded, FramesError> decode_keyframe(const std::string& path, const ProbeInfo& probe, double time,
                                                    int width, const FramesOptions& options,
                                                    const std::atomic<bool>* cancel) {
    const int height = height_for(width, probe);
    const std::size_t expected = std::size_t(width) * height * 3;
    FramesError last{"decode_failed", "no picture"};
    for (const bool keyframes : {true, false}) {
        if (!keyframes && !options.exact_fallback) break;
        for (const bool tonemap : {true, false}) {
            if (!tonemap && !(probe.hdr && options.tonemap)) continue;
            auto argv = input_args(path, time, options, keyframes);
            argv.insert(argv.begin() + 3, {"-loglevel", "info"});
            for (std::string a : {std::string("-vf"), filter_chain(probe, options, tonemap, width, true, "area"),
                                  std::string("-f"), std::string("rawvideo"), std::string("-pix_fmt"),
                                  std::string("rgb24"), std::string("pipe:1")})
                argv.push_back(a);
            RunOptions run_options;
            run_options.timeout = std::chrono::seconds(60);
            run_options.cancel = cancel;
            run_options.max_output = expected * 2;
            auto result = run(argv, run_options);
            if (result.cancelled) return std::unexpected(FramesError{"cancelled", "cancelled"});
            if (!result.spawn_error.empty()) return std::unexpected(FramesError{"tool_missing", result.spawn_error});
            if (result.ok() && result.out.size() >= expected) {
                Decoded decoded;
                decoded.image.width = width;
                decoded.image.height = height;
                decoded.image.rgb.assign(result.out.begin(), result.out.begin() + static_cast<long>(expected));
                decoded.time = time + shown_time(result.err);
                return decoded;
            }
            last = error_from(result, "no picture decoded");
        }
    }
    return std::unexpected(last);
}

std::expected<json::Value, FramesError> run_frames(const std::string& path, const ProbeInfo& probe,
                                                   const std::string& output_dir, const FramesOptions& options,
                                                   const json::Value& cursor, const FramesHooks& hooks) {
    const auto times = candidate_times(probe.duration, options.candidates);
    std::vector<Candidate> candidates;
    std::size_t next = 0;
    if (cursor.is_object() && cursor.get("version").integer() == kFramesVersion &&
        cursor.get("total").integer() == static_cast<std::int64_t>(times.size())) {
        for (const auto& c : cursor.get("candidates").items()) candidates.push_back(Candidate::from_json(c));
        next = std::min<std::size_t>(static_cast<std::size_t>(cursor.get("next").integer()), times.size());
        if (candidates.size() != next) {  // inconsistent checkpoint: start over rather than guess
            candidates.clear();
            next = 0;
        }
    }
    const int total = static_cast<int>(times.size()) + options.frame_count;
    auto save = [&](std::size_t done) {
        if (!hooks.checkpoint) return;
        auto list = json::Value::array();
        for (const auto& c : candidates) list.push(c.to_json());
        hooks.checkpoint(json::Value::object({{"version", kFramesVersion}, {"total", static_cast<int>(times.size())},
                                              {"next", static_cast<int>(done)}, {"candidates", std::move(list)}}));
    };

    int failures_in_a_row = 0;
    for (std::size_t i = next; i < times.size(); ++i) {
        if (hooks.gate && !hooks.gate()) return std::unexpected(FramesError{"cancelled", "cancelled"});
        Candidate candidate;
        candidate.index = static_cast<int>(i);
        candidate.requested = times[i];
        candidate.time = times[i];
        // A file that keeps failing is damaged: the exact-decode fallback would only grind through
        // corrupt data at full decoding cost, so after two failures in a row only keyframes are tried.
        FramesOptions attempt = options;
        attempt.exact_fallback = options.exact_fallback && failures_in_a_row < 2;
        auto decoded = decode_keyframe(path, probe, times[i], options.analysis_width, attempt, hooks.cancel);
        if (decoded) {
            candidate.decoded = true;
            candidate.time = decoded->time;
            candidate.metrics = measure(decoded->image);
            failures_in_a_row = 0;
        } else if (decoded.error().code != "decode_failed") {
            return std::unexpected(decoded.error());
        } else if (++failures_in_a_row >= 6 && candidates.size() + 1 == static_cast<std::size_t>(failures_in_a_row)) {
            return std::unexpected(decoded.error());  // nothing at all decodes: the file is not usable
        }
        candidates.push_back(std::move(candidate));
        if (hooks.progress) hooks.progress(static_cast<int>(i + 1), total);
        if ((i + 1) % 3 == 0 || i + 1 == times.size()) save(i + 1);
    }

    json::Value rejected;
    const auto chosen = select_frames(candidates, options.frame_count, probe.duration, &rejected);
    std::error_code ec;
    fs::create_directories(output_dir, ec);
    if (ec) return std::unexpected(FramesError{"io", "cannot create " + output_dir + ": " + ec.message()});

    auto frames = json::Value::array();
    std::set<std::string> keep;
    int done = static_cast<int>(times.size());
    for (const auto& c : chosen) {
        if (hooks.gate && !hooks.gate()) return std::unexpected(FramesError{"cancelled", "cancelled"});
        const std::string name = frame_name(c.time);
        const std::string target = (fs::path(output_dir) / name).string();
        if (!fs::exists(target, ec)) {
            auto written = write_jpeg(path, probe, c.time, target, options, options.frame_width, hooks.cancel);
            if (!written) {
                if (written.error().code != "decode_failed") return std::unexpected(written.error());
                continue;  // this one moment cannot be extracted; the others still can
            }
        }
        keep.insert(name);
        auto entry = c.metrics.to_json(false);
        entry.set("time", std::round(c.time * 1000) / 1000);
        entry.set("path", target);
        entry.set("width", options.frame_width);
        entry.set("height", height_for(options.frame_width, probe));
        entry.set("appeal", std::round(appeal(c.metrics) * 1000) / 1000);
        frames.push(std::move(entry));
        if (hooks.progress) hooks.progress(++done, total);
    }
    // The best frame once more, wide enough to fill a screen.
    json::Value hero;
    const Candidate* best = nullptr;
    for (const auto& c : chosen)
        if (keep.contains(frame_name(c.time)) && (!best || appeal(c.metrics) > appeal(best->metrics))) best = &c;
    if (best && options.hero_width > 0) {
        const std::string name = frame_name(best->time, 'h');
        const std::string target = (fs::path(output_dir) / name).string();
        auto written = fs::exists(target, ec) ? std::expected<void, FramesError>{}
                                              : write_jpeg(path, probe, best->time, target, options, options.hero_width,
                                                           hooks.cancel);
        if (written) {
            keep.insert(name);
            hero = json::Value::object({{"time", std::round(best->time * 1000) / 1000}, {"path", target},
                                        {"width", options.hero_width},
                                        {"height", height_for(options.hero_width, probe)}});
        } else if (written.error().code == "cancelled" || written.error().code == "disk_full") {
            return std::unexpected(written.error());
        }
    }
    // Pictures from an earlier run that are no longer selected (only our own f/h*.jpg names are touched).
    for (const auto& entry : fs::directory_iterator(output_dir, ec)) {
        const auto name = entry.path().filename().string();
        if (name.size() == 14 && (name.front() == 'f' || name.front() == 'h') && name.ends_with(".jpg") &&
            !keep.contains(name))
            fs::remove(entry.path(), ec);
    }
    int usable = static_cast<int>(candidates.size());
    for (const auto& count : rejected.items()) usable -= static_cast<int>(count.integer());
    return json::Value::object({{"frames", std::move(frames)}, {"candidates", static_cast<int>(candidates.size())},
                                {"usable", usable}, {"rejected", std::move(rejected)}, {"version", kFramesVersion},
                                {"hero", std::move(hero)}});
}

}  // namespace somnium

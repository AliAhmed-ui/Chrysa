#include "audio.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdlib>
#include <numeric>

#include "process.hpp"

namespace somnium {

namespace {

constexpr int kSampleRate = 8000;
constexpr int kWindow = kSampleRate / 10;
constexpr int kSegment = 120;
constexpr int kDbFloor = -80;
constexpr int kSilence = -50;
using Histogram = std::array<std::int64_t, 1 - kDbFloor>;

int percentile(const Histogram& bins, double fraction) {
    const auto count = std::accumulate(bins.begin() + (kSilence - kDbFloor), bins.end(), std::int64_t{0});
    const auto target = std::max<std::int64_t>(1, static_cast<std::int64_t>(std::ceil(count * fraction)));
    std::int64_t seen = 0;
    for (int db = kSilence; db <= 0; ++db) {
        seen += bins[db - kDbFloor];
        if (seen >= target) return db;
    }
    return kSilence;
}

void measure_loudness(json::Value& summary, const RunResult& result) {
    const auto start = result.err.rfind('{');
    const auto end = result.err.rfind('}');
    if (!result.ok() || start == std::string::npos || end == std::string::npos || end <= start) return;
    const auto measured = json::parse(result.err.substr(start, end - start + 1));
    if (!measured) return;
    for (const auto& [input, output] : {std::pair{"input_i", "integrated_lufs"}, std::pair{"input_tp", "true_peak_db"}}) {
        const auto text = measured->get(input).string();
        char* tail = nullptr;
        const double value = std::strtod(text.c_str(), &tail);
        if (tail != text.c_str() && std::isfinite(value)) summary.set(output, value);
    }
}

}  // namespace

std::expected<json::Value, FramesError> run_audio(
    const std::string& path, const ProbeInfo& probe, const FramesOptions& options,
    const json::Value& cursor, const FramesHooks& hooks) {
    if (probe.audio.empty() || probe.duration <= 0) return json::Value::object({{"windows", 0}});
    Histogram bins{};
    int next = 0;
    const auto& previous = cursor.get("bins").items();
    if (cursor.get("version").integer() == kAudioVersion && previous.size() == bins.size()) {
        next = std::max(0, static_cast<int>(cursor.get("next").integer()));
        for (std::size_t i = 0; i < bins.size(); ++i) bins[i] = previous[i].integer();
    }
    const int total = static_cast<int>(std::ceil(probe.duration / kSegment));
    for (int segment = next; segment < total; ++segment) {
        if (hooks.gate && !hooks.gate()) return std::unexpected(FramesError{"cancelled", "cancelled"});
        RunOptions decode;
        decode.cancel = hooks.cancel;
        decode.pause = options.pause;
        decode.max_output = kSegment * kSampleRate * 2 + 16384;
        const auto audio = run({options.ffmpeg, "-v", "error", "-nostdin", "-threads", "1", "-ss",
                                std::to_string(segment * kSegment), "-i", "file:" + path,
                                "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", std::to_string(kSegment),
                                "-ar", std::to_string(kSampleRate), "-ac", "1", "-f", "s16le", "-"}, decode);
        if (audio.cancelled) return std::unexpected(FramesError{"cancelled", "cancelled"});
        if (audio.timed_out || !audio.spawn_error.empty())
            return std::unexpected(FramesError{"io", audio.timed_out ? "audio decode timed out" : audio.spawn_error});
        const std::size_t bytes = kWindow * 2;
        for (std::size_t offset = 0; offset + bytes <= audio.out.size(); offset += bytes) {
            double squares = 0.0;
            for (std::size_t i = offset; i < offset + bytes; i += 2) {
                int signal = static_cast<unsigned char>(audio.out[i]) |
                             (static_cast<unsigned char>(audio.out[i + 1]) << 8);
                if (signal >= 32768) signal -= 65536;
                squares += static_cast<double>(signal) * signal;
            }
            const double power = squares / (kWindow * 32768.0 * 32768.0);
            const int db = std::clamp(static_cast<int>(std::lround(10.0 * std::log10(std::max(1e-8, power)))),
                                      kDbFloor, 0);
            ++bins[db - kDbFloor];
        }
        if (hooks.checkpoint) {
            auto saved = json::Value::array();
            for (const auto bin : bins) saved.push(bin);
            hooks.checkpoint(json::Value::object({{"version", kAudioVersion}, {"next", segment + 1},
                                                  {"bins", std::move(saved)}}));
        }
        if (hooks.progress) hooks.progress(segment + 1, total);
    }
    const auto count = std::accumulate(bins.begin(), bins.end(), std::int64_t{0});
    if (!count) return json::Value::object({{"windows", 0}});
    const auto silent = std::accumulate(bins.begin(), bins.begin() + (kSilence - kDbFloor), std::int64_t{0});
    auto summary = json::Value::object({{"windows", count}, {"silence", static_cast<double>(silent) / count},
                                        {"range_db", percentile(bins, 0.90) - percentile(bins, 0.10)}});
    if (hooks.gate && !hooks.gate()) return std::unexpected(FramesError{"cancelled", "cancelled"});
    RunOptions loudness;
    loudness.cancel = hooks.cancel;
    loudness.pause = options.pause;
    loudness.timeout = std::chrono::minutes(15);
    const auto levels = run({options.ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-threads", "1", "-i", "file:" + path,
                             "-map", "0:a:0", "-vn", "-sn", "-dn", "-filter_threads", "1",
                             "-af", "loudnorm=I=-23:TP=-2:LRA=7:print_format=json", "-f", "null", "-"}, loudness);
    if (levels.cancelled) return std::unexpected(FramesError{"cancelled", "cancelled"});
    measure_loudness(summary, levels);
    return summary;
}

}  // namespace somnium

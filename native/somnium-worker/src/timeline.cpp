#include "timeline.hpp"

#include <algorithm>
#include <cmath>
#include <filesystem>

#include "process.hpp"

namespace fs = std::filesystem;

namespace somnium {

namespace {

constexpr int kWidth = 224;
constexpr int kHeight = 126;
constexpr int kBatchSeconds = 30;
constexpr int kTargetSamples = 1500;
constexpr std::size_t kFrameBytes = kWidth * kHeight * 3;
constexpr const char* kSize = "224x126";

FramesError process_error(const RunResult& result, const char* code) {
    if (result.cancelled) return {"cancelled", "cancelled"};
    if (!result.spawn_error.empty()) return {"tool_missing", result.spawn_error};
    if (result.err.find("No space left on device") != std::string::npos)
        return {"disk_full", "no space left on device"};
    return {code, result.timed_out ? "timeline sampling timed out" : result.err};
}

}  // namespace

std::expected<json::Value, FramesError> run_timeline(
    const std::string& path, const ProbeInfo& probe, const std::string& output_dir,
    const FramesOptions& options, const json::Value& cursor, const FramesHooks& hooks) {
    auto samples = json::Value::array();
    if (probe.duration <= 0)
        return json::Value::object({{"samples", std::move(samples)}, {"interval", 2}});
    const int interval = std::max(2, static_cast<int>(std::ceil(probe.duration / kTargetSamples)));
    const int batch = std::max(1, kBatchSeconds / interval);
    const int ticks = static_cast<int>(std::ceil(probe.duration / interval));
    const int total = (ticks + batch - 1) / batch;
    int next = 0;
    int decoded_total = 0;
    if (cursor.get("version").integer() == kTimelineVersion && cursor.get("interval").integer() == interval &&
        cursor.get("samples").is_array()) {
        next = std::clamp(static_cast<int>(cursor.get("next").integer()), 0, ticks);
        decoded_total = static_cast<int>(cursor.get("decoded").integer());
        samples = cursor.get("samples");
    }
    if (output_dir.empty()) return std::unexpected(FramesError{"io", "no timeline cache directory"});
    const auto folder = fs::path(output_dir) / ("timeline-v" + std::to_string(kTimelineVersion));
    const auto temporary = folder / "pending";
    std::error_code error;
    fs::create_directories(temporary, error);
    if (error) return std::unexpected(FramesError{"io", error.message()});

    const double aspect = probe.display_aspect > 0 ? probe.display_aspect : 16.0 / 9.0;
    const int width = std::max(2, static_cast<int>(std::min<double>(kWidth, kHeight * aspect)) / 2 * 2);
    const int height = std::max(2, static_cast<int>(std::min<double>(kHeight, kWidth / aspect)) / 2 * 2);
    const std::string filter = "fps=1/" + std::to_string(interval) + ":start_time=0:round=up," +
        (probe.hdr && options.tonemap ? kToneMap : "") +
        "scale=" + std::to_string(width) + ":" + std::to_string(height) + ":flags=area," +
        "setsar=1,pad=224:126:(ow-iw)/2:(oh-ih)/2,format=rgb24";

    for (int tick = next; tick < ticks; tick += batch) {
        if (hooks.gate && !hooks.gate()) return std::unexpected(FramesError{"cancelled", "cancelled"});
        const int count = std::min(batch, ticks - tick);
        const std::string threads = std::to_string(std::max(1, options.threads));
        RunOptions decode;
        decode.cancel = hooks.cancel;
        decode.pause = options.pause;
        decode.max_output = (count + 1) * kFrameBytes;
        const auto pixels = run({options.ffmpeg, "-v", "error", "-nostdin", "-threads", threads,
                                 "-ss", std::to_string(tick * interval), "-i", "file:" + path,
                                 "-map", "0:V:0", "-an", "-sn", "-dn",
                                 "-vf", filter, "-frames:v", std::to_string(count), "-threads:v", "1",
                                 "-f", "rawvideo", "-pix_fmt", "rgb24", "-"}, decode);
        if (pixels.cancelled || pixels.timed_out || !pixels.spawn_error.empty())
            return std::unexpected(process_error(pixels, "decode_failed"));

        RunOptions encode;
        encode.cancel = hooks.cancel;
        encode.pause = options.pause;
        std::vector<std::pair<int, double>> accepted;
        Image image{kWidth, kHeight, {}};
        const int decoded = std::min(count, static_cast<int>(pixels.out.size() / kFrameBytes));
        decoded_total += decoded;
        for (int i = 0; i < decoded; ++i) {
            const char* data = pixels.out.data() + i * kFrameBytes;
            image.rgb.assign(data, data + kFrameBytes);
            const auto metrics = measure(image, 0);
            if (judge(metrics, 8.0) != Verdict::Usable) continue;
            accepted.emplace_back(tick + i, appeal(metrics));
            encode.input.append(data, kFrameBytes);
        }
        if (!accepted.empty()) {
            const auto output = run({options.ffmpeg, "-v", "error", "-f", "rawvideo", "-pixel_format", "rgb24",
                                     "-video_size", kSize, "-i", "pipe:0", "-threads:v", "1", "-q:v", "5",
                                     "-start_number", "0", "-y", (temporary / "%d.jpg").string()}, encode);
            if (!output.ok()) return std::unexpected(process_error(output, "io"));
            for (std::size_t i = 0; i < accepted.size(); ++i) {
                const auto [index, score] = accepted[i];
                const auto destination = folder / (std::to_string(index) + ".jpg");
                fs::rename(temporary / (std::to_string(i) + ".jpg"), destination, error);
                if (error) return std::unexpected(FramesError{"io", error.message()});
                samples.push(json::Value::object({{"t", index * interval}, {"q", score}, {"path", destination.string()}}));
            }
        }
        if (hooks.progress) hooks.progress(tick / batch + 1, total);
        if (hooks.checkpoint)
            hooks.checkpoint(json::Value::object({{"version", kTimelineVersion}, {"next", tick + count},
                                                  {"interval", interval}, {"decoded", decoded_total},
                                                  {"samples", samples}}));
    }
    fs::remove_all(temporary, error);
    if (decoded_total == 0) return std::unexpected(FramesError{"decode_failed", "no video frames for the timeline"});
    return json::Value::object({{"samples", std::move(samples)}, {"interval", interval}});
}

}  // namespace somnium

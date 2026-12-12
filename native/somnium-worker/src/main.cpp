// somnium-worker: Somnium's analysis process.
//
// Chrysa starts it, writes one JSON object per line to its stdin and reads one per line from its stdout
// (protocol version 1, documented in SOMNIUM_ARCHITECTURE.md). It analyses one job at a time, reports
// progress and checkpoints as it goes, and holds no state of its own: everything needed to resume is in
// the checkpoints Chrysa stores. Closing stdin (or Chrysa exiting) ends it.

#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <deque>
#include <filesystem>
#include <iostream>
#include <mutex>
#include <string>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <thread>
#include <unistd.h>

#include "audio.hpp"
#include "frames.hpp"
#include "json.hpp"
#include "probe.hpp"
#include "process.hpp"
#include "shots.hpp"
#include "timeline.hpp"

using somnium::json::Value;

namespace {

constexpr int kProtocol = 1;

std::mutex g_out;

void send(Value message) {
    message.set("v", kProtocol);
    const std::string line = somnium::json::dump(message) + "\n";
    std::lock_guard lock(g_out);
    std::fwrite(line.data(), 1, line.size(), stdout);
    std::fflush(stdout);
}

void log(const std::string& level, const std::string& message) {
    send(Value::object({{"type", "log"}, {"level", level}, {"message", message}}));
}

struct Control {
    std::mutex mutex;
    std::condition_variable wake;
    std::deque<Value> jobs;
    std::string current;
    std::atomic<bool> paused{false};
    std::atomic<bool> cancel{false};
    std::atomic<bool> shutdown{false};

    // Blocks while paused. False means: stop the current job now.
    bool gate() {
        std::unique_lock lock(mutex);
        wake.wait(lock, [&] { return !paused || cancel || shutdown; });
        return !(cancel || shutdown);
    }
};

Control g_control;

void read_commands() {
    std::string line;
    while (std::getline(std::cin, line)) {
        if (line.empty()) continue;
        auto parsed = somnium::json::parse(line);
        if (!parsed || !parsed->is_object()) {
            send(Value::object({{"type", "error"}, {"code", "bad_message"},
                                {"message", parsed ? std::string("not an object") : parsed.error()}}));
            continue;
        }
        const Value& message = *parsed;
        if (message.get("v").integer(kProtocol) != kProtocol) {
            send(Value::object({{"type", "error"}, {"code", "protocol"},
                                {"message", "unsupported protocol version"}}));
            continue;
        }
        const std::string type = message.get("type").string();
        if (type == "job") {
            std::lock_guard lock(g_control.mutex);
            g_control.jobs.push_back(message);
            g_control.wake.notify_all();
        } else if (type == "pause") {
            g_control.paused = true;
            send(Value::object({{"type", "paused"}}));
        } else if (type == "resume") {
            {
                std::lock_guard lock(g_control.mutex);
                g_control.paused = false;
            }
            g_control.wake.notify_all();
            send(Value::object({{"type", "resumed"}}));
        } else if (type == "cancel") {
            const std::string id = message.get("id").string();
            std::lock_guard lock(g_control.mutex);
            std::erase_if(g_control.jobs, [&](const Value& job) { return job.get("id").string() == id; });
            if (id.empty() || id == g_control.current) g_control.cancel = true;
            g_control.wake.notify_all();
        } else if (type == "ping") {
            send(Value::object({{"type", "pong"}, {"token", message.get("token")}}));
        } else if (type == "shutdown") {
            break;
        } else {
            send(Value::object({{"type", "error"}, {"code", "unknown_type"}, {"message", "unknown message: " + type}}));
        }
    }
    // stdin closed (Chrysa quit or asked us to): finish nothing more.
    std::lock_guard lock(g_control.mutex);
    g_control.shutdown = true;
    g_control.cancel = true;
    g_control.wake.notify_all();
}

somnium::ProbeInfo probe_from_json(const Value& v) {
    somnium::ProbeInfo info;
    info.fingerprint = v.get("fingerprint").string();
    info.size = v.get("size").integer();
    info.duration = v.get("duration").number();
    info.width = static_cast<int>(v.get("width").integer());
    info.height = static_cast<int>(v.get("height").integer());
    info.display_aspect = v.get("display_aspect").number();
    info.fps = v.get("fps").number();
    info.video_codec = v.get("video_codec").string();
    info.transfer = v.get("transfer").string();
    info.hdr = v.get("hdr").boolean();
    for (const auto& stream : v.get("audio").items()) {
        somnium::StreamInfo audio;
        audio.index = static_cast<int>(stream.get("index").integer());
        info.audio.push_back(std::move(audio));
    }
    return info;
}

struct Tools {
    std::string ffmpeg;
    std::string ffprobe;
    bool tonemap = false;
};

void fail(const std::string& id, const std::string& stage, const std::string& code, const std::string& message,
          bool retryable) {
    send(Value::object({{"type", "job_failed"}, {"id", id}, {"stage", stage}, {"code", code},
                        {"message", message}, {"retryable", retryable}}));
}

void run_job(const Value& job, const Tools& tools) {
    const std::string id = job.get("id").string();
    const std::string path = job.get("path").string();
    const Value& options = job.get("options");
    std::error_code ec;
    if (!std::filesystem::is_regular_file(path, ec)) {
        fail(id, "probe", "missing_file", "the file is not available", false);
        return;
    }
    if (access(path.c_str(), R_OK) != 0) {
        fail(id, "probe", "unreadable", "the file cannot be read", false);
        return;
    }
    somnium::ProbeInfo probe;
    bool have_probe = false;
    if (job.get("probe").is_object()) {
        probe = probe_from_json(job.get("probe"));
        have_probe = probe.duration > 0;
    }

    for (const auto& stage_value : job.get("stages").items()) {
        const std::string stage = stage_value.string();
        if (!g_control.gate()) {
            send(Value::object({{"type", "cancelled"}, {"id", id}}));
            return;
        }
        send(Value::object({{"type", "stage_started"}, {"id", id}, {"stage", stage}}));
        if (stage == "probe" || !have_probe) {
            auto probed = somnium::probe(path, tools.ffprobe);
            if (!probed) {
                const bool missing = probed.error().find("No such file") != std::string::npos;
                fail(id, "probe", missing ? "tool_missing" : "unsupported", probed.error(), false);
                return;
            }
            probe = *probed;
            have_probe = true;
            if (stage == "probe") {
                send(Value::object({{"type", "stage_done"}, {"id", id}, {"stage", stage}, {"result", probe.to_json()}}));
                continue;
            }
        }
        if (stage == "frames" || stage == "timeline" || stage == "audio") {
            somnium::FramesOptions frames;
            frames.pause = &g_control.paused;
            frames.ffmpeg = tools.ffmpeg;
            frames.tonemap = tools.tonemap;
            frames.frame_count = static_cast<int>(options.get("frame_count").integer(frames.frame_count));
            frames.candidates = static_cast<int>(options.get("candidates").integer(frames.candidates));
            frames.frame_width = static_cast<int>(options.get("frame_width").integer(frames.frame_width));
            frames.threads = static_cast<int>(options.get("threads").integer(frames.threads));
            frames.hero_width = static_cast<int>(options.get("hero_width").integer(frames.hero_width));
            somnium::FramesHooks hooks;
            hooks.gate = [] { return g_control.gate(); };
            hooks.cancel = &g_control.cancel;
            hooks.progress = [&](int done, int total) {
                send(Value::object({{"type", "progress"}, {"id", id}, {"stage", stage}, {"done", done}, {"total", total}}));
            };
            hooks.checkpoint = [&](const Value& cursor) {
                send(Value::object({{"type", "checkpoint"}, {"id", id}, {"stage", stage}, {"cursor", cursor}}));
            };
            const auto output_dir = job.get("output_dir").string();
            const auto& cursor = job.get("resume").get(stage);
            auto result = stage == "frames" ? somnium::run_frames(path, probe, output_dir, frames, cursor, hooks)
                        : stage == "audio" ? somnium::run_audio(path, probe, frames, cursor, hooks)
                                           : somnium::run_timeline(path, probe, output_dir, frames, cursor, hooks);
            if (!result) {
                if (result.error().code == "cancelled") {
                    send(Value::object({{"type", "cancelled"}, {"id", id}}));
                } else {
                    const bool retryable = result.error().code == "disk_full" || result.error().code == "io";
                    fail(id, stage, result.error().code, result.error().message, retryable);
                }
                return;
            }
            send(Value::object({{"type", "stage_done"}, {"id", id}, {"stage", stage}, {"result", std::move(*result)}}));
            continue;
        }
        if (stage == "shots") {
            somnium::ShotsOptions shots;
            shots.pause = &g_control.paused;
            shots.ffmpeg = tools.ffmpeg;
            shots.threads = static_cast<int>(options.get("threads").integer(shots.threads));
            shots.segment_seconds = options.get("segment_seconds").number(shots.segment_seconds);
            somnium::ShotsHooks hooks;
            hooks.gate = [] { return g_control.gate(); };
            hooks.cancel = &g_control.cancel;
            hooks.progress = [&](int done, int total) {
                send(Value::object({{"type", "progress"}, {"id", id}, {"stage", stage}, {"done", done}, {"total", total}}));
            };
            hooks.checkpoint = [&](const Value& cursor) {
                send(Value::object({{"type", "checkpoint"}, {"id", id}, {"stage", stage}, {"cursor", cursor}}));
            };
            auto result = somnium::run_shots(path, probe, shots, job.get("resume").get("shots"), hooks);
            if (!result) {
                if (result.error().code == "cancelled") {
                    send(Value::object({{"type", "cancelled"}, {"id", id}}));
                } else {
                    fail(id, stage, result.error().code, result.error().message, result.error().code == "io");
                }
                return;
            }
            send(Value::object({{"type", "stage_done"}, {"id", id}, {"stage", stage}, {"result", std::move(*result)}}));
            continue;
        }
        fail(id, stage, "unsupported_stage", "this worker cannot run stage " + stage, false);
        return;
    }
    send(Value::object({{"type", "job_done"}, {"id", id}}));
}

bool has_filters(const std::string& ffmpeg) {
    somnium::RunOptions options;
    options.timeout = std::chrono::seconds(10);
    const auto result = somnium::run({ffmpeg, "-hide_banner", "-filters"}, options);
    return result.ok() && result.out.find(" zscale ") != std::string::npos &&
           result.out.find(" tonemap ") != std::string::npos;
}

}  // namespace

int main(int argc, char** argv) {
    int nice = 10;
    bool io_idle = true;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (arg == "--version") {
            std::printf("somnium-worker %s (protocol %d)\n", SOMNIUM_WORKER_VERSION, kProtocol);
            return 0;
        }
        if (arg == "--fingerprint" && i + 1 < argc) {  // diagnostics and tests: print one file's fingerprint
            auto fp = somnium::fingerprint(argv[i + 1]);
            if (!fp) {
                std::fprintf(stderr, "%s\n", fp.error().c_str());
                return 1;
            }
            std::printf("%s\n", fp->c_str());
            return 0;
        }
        if (arg == "--shots" && i + 1 < argc) {  // diagnostics: print one file's detected boundaries
            const char* env = std::getenv("SOMNIUM_FFPROBE");
            auto probed = somnium::probe(argv[i + 1], somnium::which(env ? env : "ffprobe"));
            if (!probed) { std::fprintf(stderr, "%s\n", probed.error().c_str()); return 1; }
            somnium::ShotsOptions options;
            options.ffmpeg = somnium::which("ffmpeg");
            auto result = somnium::run_shots(argv[i + 1], *probed, options, Value{}, {});
            if (!result) { std::fprintf(stderr, "%s\n", result.error().message.c_str()); return 1; }
            for (const auto& s : result->get("shots").items())
                std::printf("%.3f %.3f %s\n", s.get("s").number(), s.get("e").number(), s.get("k").string().c_str());
            return 0;
        }
        if (arg == "--nice" && i + 1 < argc) nice = std::atoi(argv[++i]);
        else if (arg == "--no-io-idle") io_idle = false;
    }
    std::signal(SIGPIPE, SIG_IGN);
    prctl(PR_SET_PDEATHSIG, SIGTERM);  // never outlive Chrysa
    if (nice > 0) setpriority(PRIO_PROCESS, 0, std::min(nice, 19));
    if (io_idle) syscall(SYS_ioprio_set, 1 /* IOPRIO_WHO_PROCESS */, 0, 3 << 13 /* IOPRIO_CLASS_IDLE */);

    Tools tools;
    const char* ffmpeg_env = std::getenv("SOMNIUM_FFMPEG");
    const char* ffprobe_env = std::getenv("SOMNIUM_FFPROBE");
    tools.ffmpeg = somnium::which(ffmpeg_env ? ffmpeg_env : "ffmpeg");
    tools.ffprobe = somnium::which(ffprobe_env ? ffprobe_env : "ffprobe");
    tools.tonemap = !tools.ffmpeg.empty() && has_filters(tools.ffmpeg);

    auto stages = Value::array();
    stages.push("probe");
    stages.push("frames");
    stages.push("shots");
    send(Value::object({
        {"type", "ready"}, {"worker", "somnium-worker"}, {"version", SOMNIUM_WORKER_VERSION}, {"protocol", kProtocol},
        {"stages", stages}, {"ffmpeg", tools.ffmpeg}, {"ffprobe", tools.ffprobe}, {"tonemap", tools.tonemap},
        {"pid", static_cast<int>(getpid())}, {"nice", nice},
        {"versions", Value::object({{"probe", somnium::kFingerprintVersion}, {"frames", somnium::kFramesVersion},
                                  {"shots", somnium::kShotsVersion}, {"timeline", somnium::kTimelineVersion},
                                  {"audio", somnium::kAudioVersion}})},
    }));
    if (tools.ffmpeg.empty() || tools.ffprobe.empty())
        log("warn", "ffmpeg or ffprobe was not found on PATH; analysis jobs will fail");

    std::thread reader(read_commands);
    reader.detach();  // blocked in getline; the process ends without joining it
    while (true) {
        Value job;
        {
            std::unique_lock lock(g_control.mutex);
            g_control.wake.wait(lock, [] { return g_control.shutdown || !g_control.jobs.empty(); });
            if (g_control.shutdown) break;
            job = std::move(g_control.jobs.front());
            g_control.jobs.pop_front();
            g_control.current = job.get("id").string();
            g_control.cancel = false;
        }
        if (tools.ffmpeg.empty() || tools.ffprobe.empty()) {
            fail(job.get("id").string(), "probe", "tool_missing", "ffmpeg/ffprobe not found", true);
        } else {
            run_job(job, tools);
        }
        std::lock_guard lock(g_control.mutex);
        g_control.current.clear();
    }
    send(Value::object({{"type", "bye"}}));
    std::fflush(stdout);
    std::_Exit(0);
}

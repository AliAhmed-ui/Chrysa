// Stage 1: media probing. What the file is (ffprobe) and a content fingerprint that survives renames
// and moves but changes when the bytes change.
#pragma once

#include <cstdint>
#include <expected>
#include <string>
#include <vector>

#include "json.hpp"

namespace somnium {

// Fingerprint v1: SHA-256 over a tag, the size, and sixteen 64 KiB samples spread evenly from the first
// byte to the last (the whole file when it is smaller than that). ~1 MiB of reading per file, whatever
// its size. Returned as "s1-" + 32 hex characters.
inline constexpr int kFingerprintVersion = 1;
std::expected<std::string, std::string> fingerprint(const std::string& path);

struct StreamInfo {
    int index = 0;
    std::string codec;
    std::string language;
    std::string title;
    int channels = 0;
    bool is_default = false;
    bool forced = false;
    bool text = false;  // a subtitle that is text (srt, ass, webvtt, mov_text), not pictures (PGS, VobSub)
};

struct ChapterInfo {
    double start = 0.0;
    double end = 0.0;
    std::string title;
};

struct ProbeInfo {
    std::string fingerprint;
    std::int64_t size = 0;
    double duration = 0.0;
    std::string container;
    int width = 0;            // coded size of the main video stream
    int height = 0;
    double display_aspect = 0.0;  // width / height as displayed (sample aspect applied)
    double fps = 0.0;
    std::string video_codec;
    std::string pixel_format;
    std::string transfer;     // colour transfer; smpte2084 (PQ) or arib-std-b67 (HLG) means HDR
    bool hdr = false;
    double start_time = 0.0;
    std::vector<StreamInfo> audio;
    std::vector<StreamInfo> subtitles;
    std::vector<ChapterInfo> chapters;

    json::Value to_json() const;
};

// Parses ffprobe's JSON (-show_format -show_streams -show_chapters). Exposed for the tests.
std::expected<ProbeInfo, std::string> parse_ffprobe(std::string_view text);

std::expected<ProbeInfo, std::string> probe(const std::string& path, const std::string& ffprobe = "ffprobe");

}  // namespace somnium

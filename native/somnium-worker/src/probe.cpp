#include "probe.hpp"

#include <cerrno>
#include <charconv>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include "process.hpp"
#include "sha256.hpp"

namespace somnium {

namespace {

constexpr std::size_t kSample = 64 * 1024;
constexpr int kSamples = 16;

double parse_rate(const std::string& text) {  // "24000/1001" -> 23.976
    const auto slash = text.find('/');
    double num = 0, den = 1;
    std::from_chars(text.data(), text.data() + (slash == std::string::npos ? text.size() : slash), num);
    if (slash != std::string::npos)
        std::from_chars(text.data() + slash + 1, text.data() + text.size(), den);
    return den > 0 ? num / den : 0.0;
}

double number_of(const json::Value& v) {  // ffprobe writes durations as strings
    if (v.is_number()) return v.number();
    double out = 0.0;
    const auto& s = v.string();
    std::from_chars(s.data(), s.data() + s.size(), out);
    return out;
}

bool is_text_subtitle(const std::string& codec) {
    return codec == "subrip" || codec == "srt" || codec == "ass" || codec == "ssa" || codec == "webvtt" ||
           codec == "mov_text" || codec == "text" || codec == "microdvd" || codec == "subviewer" ||
           codec == "subviewer1" || codec == "realtext" || codec == "sami" || codec == "jacosub" ||
           codec == "mpl2" || codec == "pjs" || codec == "vplayer" || codec == "stl" || codec == "ttml";
}

StreamInfo stream_of(const json::Value& s) {
    StreamInfo info;
    info.index = static_cast<int>(s.get("index").integer());
    info.codec = s.get("codec_name").string();
    info.language = s.get("tags").get("language").string();
    info.title = s.get("tags").get("title").string();
    info.channels = static_cast<int>(s.get("channels").integer());
    info.is_default = s.get("disposition").get("default").integer() == 1;
    info.forced = s.get("disposition").get("forced").integer() == 1;
    info.text = is_text_subtitle(info.codec);
    return info;
}

json::Value stream_json(const StreamInfo& s) {
    auto v = json::Value::object({
        {"index", s.index}, {"codec", s.codec}, {"language", s.language}, {"title", s.title},
        {"default", s.is_default}, {"forced", s.forced},
    });
    if (s.channels) v.set("channels", s.channels);
    return v;
}

}  // namespace

std::expected<std::string, std::string> fingerprint(const std::string& path) {
    const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return std::unexpected(std::string("cannot open: ") + std::strerror(errno));
    struct stat info{};
    if (fstat(fd, &info) != 0) {
        ::close(fd);
        return std::unexpected(std::string("cannot stat: ") + std::strerror(errno));
    }
    const auto size = static_cast<std::uint64_t>(info.st_size);
#ifdef POSIX_FADV_RANDOM
    posix_fadvise(fd, 0, 0, POSIX_FADV_RANDOM);
#endif
    Sha256 hash;
    hash.update(std::string_view("somnium-fp-1\0", 13));
    std::uint8_t size_le[8];
    for (int i = 0; i < 8; ++i) size_le[i] = static_cast<std::uint8_t>(size >> (8 * i));
    hash.update(size_le, sizeof size_le);

    std::string buffer(kSample, '\0');
    auto read_at = [&](std::uint64_t offset, std::size_t length) -> bool {
        std::size_t done = 0;
        while (done < length) {
            const ssize_t r = pread(fd, buffer.data() + done, length - done, static_cast<off_t>(offset + done));
            if (r < 0 && errno == EINTR) continue;
            if (r <= 0) return false;
            done += static_cast<std::size_t>(r);
        }
        hash.update(buffer.data(), length);
        return true;
    };

    bool ok = true;
    if (size <= kSample * kSamples) {
        for (std::uint64_t offset = 0; ok && offset < size; offset += kSample)
            ok = read_at(offset, static_cast<std::size_t>(std::min<std::uint64_t>(kSample, size - offset)));
    } else {
        for (int k = 0; ok && k < kSamples; ++k)
            ok = read_at((size - kSample) * k / (kSamples - 1), kSample);
    }
    ::close(fd);
    if (!ok) return std::unexpected("read error");
    return "s1-" + hash.hex_digest().substr(0, 32);
}

json::Value ProbeInfo::to_json() const {
    auto audio_list = json::Value::array();
    for (const auto& a : audio) audio_list.push(stream_json(a));
    auto subtitle_list = json::Value::array();
    for (const auto& s : subtitles) {
        auto v = stream_json(s);
        v.set("text", s.text);
        subtitle_list.push(std::move(v));
    }
    auto chapter_list = json::Value::array();
    for (const auto& c : chapters)
        chapter_list.push(json::Value::object({{"start", c.start}, {"end", c.end}, {"title", c.title}}));
    return json::Value::object({
        {"fingerprint", fingerprint}, {"size", size}, {"duration", duration}, {"container", container},
        {"width", width}, {"height", height}, {"display_aspect", display_aspect}, {"fps", fps},
        {"video_codec", video_codec}, {"pixel_format", pixel_format}, {"transfer", transfer}, {"hdr", hdr},
        {"start_time", start_time}, {"audio", audio_list}, {"subtitles", subtitle_list}, {"chapters", chapter_list},
    });
}

std::expected<ProbeInfo, std::string> parse_ffprobe(std::string_view text) {
    auto parsed = json::parse(text);
    if (!parsed) return std::unexpected("ffprobe output: " + parsed.error());
    const json::Value& root = *parsed;
    ProbeInfo info;
    const auto& format = root.get("format");
    info.duration = number_of(format.get("duration"));
    info.container = format.get("format_name").string();
    info.size = format.get("size").integer();
    info.start_time = number_of(format.get("start_time"));

    bool have_video = false;
    for (const auto& s : root.get("streams").items()) {
        const auto& type = s.get("codec_type").string();
        if (type == "video" && !have_video && s.get("disposition").get("attached_pic").integer() != 1) {
            have_video = true;
            info.video_codec = s.get("codec_name").string();
            info.width = static_cast<int>(s.get("width").integer());
            info.height = static_cast<int>(s.get("height").integer());
            info.pixel_format = s.get("pix_fmt").string();
            info.transfer = s.get("color_transfer").string();
            info.hdr = info.transfer == "smpte2084" || info.transfer == "arib-std-b67";
            info.fps = parse_rate(s.get("avg_frame_rate").string());
            if (info.fps <= 0) info.fps = parse_rate(s.get("r_frame_rate").string());
            double sar = parse_rate(s.get("sample_aspect_ratio").string_or("1/1"));
            if (sar <= 0) sar = 1.0;
            if (info.height > 0) info.display_aspect = info.width * sar / info.height;
            if (info.duration <= 0) info.duration = number_of(s.get("duration"));
        } else if (type == "audio") {
            info.audio.push_back(stream_of(s));
        } else if (type == "subtitle") {
            info.subtitles.push_back(stream_of(s));
        }
    }
    for (const auto& c : root.get("chapters").items()) {
        info.chapters.push_back({number_of(c.get("start_time")), number_of(c.get("end_time")),
                                 c.get("tags").get("title").string()});
    }
    if (!have_video) return std::unexpected("no video stream");
    if (info.duration <= 0) return std::unexpected("duration unknown");
    return info;
}

std::expected<ProbeInfo, std::string> probe(const std::string& path, const std::string& ffprobe) {
    RunOptions options;
    options.timeout = std::chrono::seconds(60);
    options.max_output = 16u << 20;
    const auto result = run({ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                             "-show_chapters", "-i", "file:" + path}, options);
    if (!result.spawn_error.empty()) return std::unexpected(result.spawn_error);
    if (!result.ok()) {
        std::string why = result.timed_out ? "ffprobe timed out" : "ffprobe failed";
        if (!result.err.empty()) why += ": " + result.err.substr(0, 300);
        return std::unexpected(why);
    }
    auto info = parse_ffprobe(result.out);
    if (!info) return info;
    auto fp = fingerprint(path);
    if (!fp) return std::unexpected("fingerprint: " + fp.error());
    info->fingerprint = *fp;
    struct stat st{};
    if (stat(path.c_str(), &st) == 0) info->size = st.st_size;
    return info;
}

}  // namespace somnium

// Unit tests for the worker's pure parts. No framework: each CHECK prints the failing line, and the exit
// code is the number of failures (ctest reads it).

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <random>
#include <string>

#include "frames.hpp"
#include "json.hpp"
#include "metrics.hpp"
#include "probe.hpp"
#include "sha256.hpp"
#include "shots.hpp"

namespace {

int g_failures = 0;
int g_checks = 0;

#define CHECK(cond)                                                              \
    do {                                                                         \
        ++g_checks;                                                              \
        if (!(cond)) {                                                           \
            ++g_failures;                                                        \
            std::fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
        }                                                                        \
    } while (0)

using namespace somnium;

Image solid(int w, int h, std::uint8_t r, std::uint8_t g, std::uint8_t b) {
    Image image{w, h, std::vector<std::uint8_t>(std::size_t(w) * h * 3)};
    for (std::size_t i = 0; i < image.rgb.size(); i += 3) {
        image.rgb[i] = r;
        image.rgb[i + 1] = g;
        image.rgb[i + 2] = b;
    }
    return image;
}

Image noise(int w, int h, unsigned seed, int lo = 30, int hi = 230) {
    std::mt19937 rng(seed);
    std::uniform_int_distribution<int> dist(lo, hi);
    Image image{w, h, std::vector<std::uint8_t>(std::size_t(w) * h * 3)};
    for (auto& v : image.rgb) v = static_cast<std::uint8_t>(dist(rng));
    return image;
}

void test_json() {
    auto parsed = json::parse(R"({"a":[1,2.5,-3e2,true,null],"s":"café 🎬 \"q\"","o":{}})");
    CHECK(parsed.has_value());
    CHECK(parsed->get("a").size() == 5);
    CHECK(parsed->get("a").items()[2].number() == -300.0);
    CHECK(parsed->get("s").string() == "caf\xc3\xa9 \xf0\x9f\x8e\xac \"q\"");
    CHECK(parsed->get("missing").is_null());
    CHECK(!json::parse("{\"a\":}").has_value());
    CHECK(!json::parse("[1,2").has_value());
    CHECK(!json::parse("{} x").has_value());

    // A file name with a byte that is not UTF-8 survives the trip in both directions (surrogateescape).
    const std::string raw = std::string("/m/a\xff") + "b.mkv";
    const std::string dumped = json::dump(json::Value(raw));
    CHECK(dumped == "\"/m/a\\udcffb.mkv\"");
    CHECK(json::parse(dumped)->string() == raw);
    CHECK(json::dump(json::Value(std::int64_t{3221225472})) == "3221225472");
    CHECK(json::Value("12").integer() == 12);  // ffprobe-style numeric strings
}

void test_sha256() {
    Sha256 empty;
    CHECK(empty.hex_digest() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    Sha256 abc;
    abc.update("abc");
    CHECK(abc.hex_digest() == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    Sha256 two_blocks;
    two_blocks.update("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq");
    CHECK(two_blocks.hex_digest() == "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
    Sha256 split;  // the same text fed in pieces
    split.update("abcdbcdecdefdefgefghfghighij");
    split.update("hijkijkljklmklmnlmnomnopnopq");
    CHECK(split.hex_digest() == "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
}

void test_metrics() {
    const auto black = measure(solid(96, 54, 3, 3, 3));
    CHECK(judge(black, 0) == Verdict::Black);
    const auto white = measure(solid(96, 54, 250, 250, 250));
    CHECK(judge(white, 0) == Verdict::Blown);
    const auto grey = measure(solid(96, 54, 120, 120, 120));
    CHECK(judge(grey, 0) == Verdict::Flat);
    CHECK(grey.palette.size() == 1);
    CHECK(std::abs(grey.luma - 120.0 / 255) < 0.01);

    const auto busy = measure(noise(96, 54, 1));
    CHECK(judge(busy, 0) == Verdict::Usable);
    CHECK(busy.sharpness > 100);
    CHECK(busy.palette.size() == 5);
    double share = 0;
    for (const auto& c : busy.palette) share += c.share;
    CHECK(std::abs(share - 1.0) < 1e-6);
    CHECK(judge(busy, busy.sharpness * 2) == Verdict::Blurry);  // relative floor

    // Letterbox: a picture with black bars top and bottom is measured on the picture only.
    Image boxed = noise(96, 54, 2);
    for (int y = 0; y < 54; ++y) {
        if (y >= 8 && y < 46) continue;
        for (int x = 0; x < 96; ++x) for (int c = 0; c < 3; ++c) boxed.rgb[(y * 96 + x) * 3 + c] = 0;
    }
    const auto box = measure(boxed);
    CHECK(std::abs(box.content - 38.0 / 54) < 0.02);
    CHECK(box.luma > 0.3);

    // Warm vs cool.
    CHECK(measure(solid(32, 18, 200, 120, 60)).warmth > 0.4);
    CHECK(measure(solid(32, 18, 60, 120, 200)).warmth < -0.4);

    // Signatures survive JSON (checkpoints) closely enough for the duplicate test.
    const auto again = FrameMetrics::from_json(json::parse(json::dump(busy.to_json(true))).value());
    CHECK(frame_distance(busy, again) < 0.01);
    CHECK(frame_distance(busy, measure(noise(96, 54, 3, 0, 90))) > 0.2);
}

void test_selection() {
    const auto times = candidate_times(1000.0, 10);
    CHECK(times.size() == 10);
    CHECK(times.front() > 40.0 && times.back() < 920.0);
    CHECK(candidate_times(0.0, 10).empty());

    std::vector<Candidate> candidates;
    for (int i = 0; i < 10; ++i) {
        Candidate c;
        c.index = i;
        c.time = times[i];
        c.decoded = true;
        // 0..3 are near-identical copies of one shot; 4 is black; 5 failed to decode; the rest differ.
        if (i < 4) c.metrics = measure(noise(64, 36, 100));
        else if (i == 4) c.metrics = measure(solid(64, 36, 2, 2, 2));
        else c.metrics = measure(noise(64, 36, 200 + i, 10 * i, 255 - 5 * i));
        c.decoded = i != 5;
        candidates.push_back(c);
    }
    json::Value rejected;
    const auto chosen = select_frames(candidates, 6, 1000.0, &rejected);
    CHECK(rejected.get("black").integer() == 1);
    CHECK(rejected.get("undecodable").integer() == 1);
    int copies = 0;
    for (const auto& c : chosen) copies += c.index < 4;
    CHECK(copies == 1);  // one of the duplicates, not four
    for (std::size_t i = 1; i < chosen.size(); ++i) CHECK(chosen[i - 1].time < chosen[i].time);
    for (const auto& c : chosen) CHECK(c.index != 4 && c.index != 5);
    CHECK(select_frames({}, 6, 1000.0).empty());
}

void test_shown_time() {
    // Two frames pass through the graph for -frames:v 1; the kept picture is n = 0, not the last line.
    const std::string log =
        "Input #0, matroska,webm, from 'file:x.mkv':\n"
        "[Parsed_showinfo_0 @ 0x1] config in time_base: 1/1000, frame_rate: 24/1\n"
        "[Parsed_showinfo_0 @ 0x1] n:   0 pts:    400 pts_time:0.4     duration: 42 fmt:yuv420p\n"
        "[Parsed_showinfo_0 @ 0x1] n:   1 pts:   1400 pts_time:1.4     duration: 42 fmt:yuv420p\n";
    CHECK(std::abs(shown_time(log) - 0.4) < 1e-9);
    CHECK(shown_time("nothing here") == 0.0);
}

void test_ffprobe() {
    const char* sample = R"({
      "streams": [
        {"index": 0, "codec_name": "mjpeg", "codec_type": "video", "width": 600, "height": 900,
         "disposition": {"attached_pic": 1}},
        {"index": 1, "codec_name": "hevc", "codec_type": "video", "width": 3840, "height": 1608,
         "pix_fmt": "yuv420p10le", "color_transfer": "smpte2084", "avg_frame_rate": "24000/1001",
         "sample_aspect_ratio": "1:1", "disposition": {"attached_pic": 0}},
        {"index": 2, "codec_name": "eac3", "codec_type": "audio", "channels": 6, "tags": {"language": "eng"},
         "disposition": {"default": 1}},
        {"index": 3, "codec_name": "subrip", "codec_type": "subtitle", "tags": {"language": "eng", "title": "SDH"},
         "disposition": {"default": 0, "forced": 0}},
        {"index": 4, "codec_name": "hdmv_pgs_subtitle", "codec_type": "subtitle", "tags": {"language": "fre"}}
      ],
      "chapters": [{"start_time": "0.000000", "end_time": "300.5", "tags": {"title": "Opening"}}],
      "format": {"format_name": "matroska,webm", "duration": "5967.123000", "size": "8123456789", "start_time": "0.000000"}
    })";
    auto info = parse_ffprobe(sample);
    CHECK(info.has_value());
    if (!info) return;
    CHECK(info->video_codec == "hevc");  // the cover picture is not the video
    CHECK(info->width == 3840 && info->height == 1608);
    CHECK(info->hdr);
    CHECK(std::abs(info->fps - 23.976) < 0.001);
    CHECK(std::abs(info->duration - 5967.123) < 1e-6);
    CHECK(info->size == 8123456789LL);
    CHECK(info->audio.size() == 1 && info->audio[0].channels == 6 && info->audio[0].is_default);
    CHECK(info->subtitles.size() == 2 && info->subtitles[0].text && !info->subtitles[1].text);
    CHECK(info->subtitles[0].title == "SDH");
    CHECK(info->chapters.size() == 1 && info->chapters[0].title == "Opening");
    CHECK(!parse_ffprobe(R"({"streams": [], "format": {"duration": "10"}})").has_value());
}

}  // namespace

// A "scene": a coloured two-tone picture with a little grain, so consecutive frames differ slightly.
Image scene(int kind, unsigned seed) {
    static const std::uint8_t tones[4][6] = {{200, 60, 40, 30, 30, 90}, {40, 150, 60, 200, 200, 120},
                                             {30, 40, 200, 220, 160, 30}, {120, 120, 130, 20, 20, 25}};
    Image image{64, 36, std::vector<std::uint8_t>(64 * 36 * 3)};
    std::mt19937 rng(seed);
    std::uniform_int_distribution<int> grain(-4, 4);
    for (int y = 0; y < 36; ++y)
        for (int x = 0; x < 64; ++x) {
            const bool upper = (y < 18) == (x < 40);
            for (int c = 0; c < 3; ++c)
                image.rgb[(std::size_t(y) * 64 + x) * 3 + c] = static_cast<std::uint8_t>(
                    std::clamp(int(tones[kind][(upper ? 0 : 3) + c]) + grain(rng), 0, 255));
        }
    return image;
}

Image blend(const Image& a, const Image& b, double t) {
    Image out = a;
    for (std::size_t i = 0; i < out.rgb.size(); ++i) out.rgb[i] = static_cast<std::uint8_t>(a.rgb[i] * (1 - t) + b.rgb[i] * t);
    return out;
}

void test_shots() {
    std::vector<ShotFeature> f;
    unsigned seed = 1;
    auto add = [&](const Image& image) { f.push_back(make_feature(image)); };
    for (int i = 0; i < 18; ++i) add(scene(0, seed++));                                   // 0..17  scene A
    for (int i = 0; i < 18; ++i) add(scene(1, seed++));                                   // 18..35 hard cut to B
    const Image from = scene(1, 900), to = scene(2, 901);
    for (int i = 0; i < 10; ++i) add(blend(from, to, (i + 1) / 11.0));                    // 36..45 dissolve
    for (int i = 0; i < 14; ++i) add(scene(2, seed++));                                   // 46..59 scene C
    for (int i = 0; i < 4; ++i) add(solid(64, 36, 0, 0, 0));                              // 60..63 fade through black
    for (int i = 0; i < 18; ++i) add(scene(3, seed++));                                   // 64..81 scene D
    add(solid(64, 36, 255, 255, 255));                                                    // 82     a one-frame flash
    for (int i = 0; i < 10; ++i) add(scene(3, seed++));                                   // 83..92 still D

    const auto found = detect_boundaries(f, ShotParams{});
    auto near = [&](BoundaryKind kind, int frame, int slack) {
        for (const auto& b : found)
            if (b.kind == kind && std::abs(b.frame - frame) <= slack) return true;
        return false;
    };
    CHECK(near(BoundaryKind::Cut, 18, 0));
    // The synthetic blend of two flat pictures steps unevenly (bins hop), so it may read as cuts; the point is that
    // the change is found. Real dissolves are scored on real footage (SOMNIUM_ANALYSIS.md).
    CHECK(std::any_of(found.begin(), found.end(), [](const Boundary& b) { return b.frame >= 36 && b.frame <= 46; }));
    CHECK(near(BoundaryKind::Fade, 62, 2) || near(BoundaryKind::Cut, 60, 1));  // into black: a cut or a fade
    CHECK(near(BoundaryKind::Cut, 64, 1) || near(BoundaryKind::Fade, 62, 2));
    for (const auto& b : found) CHECK(b.frame < 80 || b.frame > 84 || b.kind != BoundaryKind::Cut);  // the flash is not a cut
    CHECK(found.size() >= 3 && found.size() <= 9);

    // Grain alone never makes a boundary.
    std::vector<ShotFeature> still;
    for (int i = 0; i < 60; ++i) still.push_back(make_feature(scene(2, 100 + i)));
    CHECK(detect_boundaries(still, ShotParams{}).empty());
    CHECK(detect_boundaries({}, ShotParams{}).empty());

    std::array<double, kShotDim> sum{};
    sum.fill(0.5);
    const auto hex = signature_hex(sum, 1);
    CHECK(hex.size() == 128);
    CHECK(hex.substr(32, 2) == "80");  // layout values are plain bytes: 0.5 -> 0x80
}

int main() {
    test_shots();
    test_json();
    test_sha256();
    test_metrics();
    test_selection();
    test_shown_time();
    test_ffprobe();
    std::printf("%d checks, %d failed\n", g_checks, g_failures);
    return g_failures;
}

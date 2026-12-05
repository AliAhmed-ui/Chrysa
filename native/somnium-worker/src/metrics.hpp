// Measurements of one decoded frame. Everything here is directly measured from pixels; nothing is
// inferred by a model. Values are normalised to 0..1 where that is natural (luma, contrast, colourfulness).
#pragma once

#include <array>
#include <cstdint>
#include <span>
#include <vector>

#include "json.hpp"

namespace somnium {

struct Image {
    int width = 0;
    int height = 0;
    std::vector<std::uint8_t> rgb;  // width * height * 3, row-major

    bool valid() const { return width > 0 && height > 0 && rgb.size() == std::size_t(width) * height * 3; }
};

struct PaletteColour {
    std::array<std::uint8_t, 3> rgb{};
    double share = 0.0;
};

struct FrameMetrics {
    double luma = 0.0;          // mean Rec.709 luma of the picture area
    double contrast = 0.0;      // standard deviation of luma
    double sharpness = 0.0;     // variance of the Laplacian of luma (0..255 scale), higher = crisper
    double colourfulness = 0.0; // Hasler & Suesstrunk, divided by 255
    double flat = 0.0;          // share of pixels within +-4% of the mean luma (fades, title cards)
    double warmth = 0.0;        // mean (R - B) / 255: > 0 warm, < 0 cool
    double content = 1.0;       // share of the frame height left after letterbox bars
    std::array<float, 64> histogram{};  // 4x4x4 RGB, sums to 1
    std::array<float, 64> layout{};     // 8x8 mean luma grid of the picture area
    std::vector<PaletteColour> palette; // dominant colours, largest first

    json::Value to_json(bool signatures) const;
    static FrameMetrics from_json(const json::Value& v);
};

FrameMetrics measure(const Image& image, int palette_size = 5);

// How different two frames look: 0 = identical, larger = more different. Combines colour distribution
// and coarse layout, so a shot/reverse-shot pair in one room still counts as distinct.
double frame_distance(const FrameMetrics& a, const FrameMetrics& b);

enum class Verdict { Usable, Black, Blown, Flat, Blurry };
const char* verdict_name(Verdict v);

// Quality gate for a candidate. ``sharpness_floor`` is relative to the other candidates of the same title.
Verdict judge(const FrameMetrics& m, double sharpness_floor);

// A 0..1 preference among usable frames: crisp, contrasty, colourful, sensibly exposed.
double appeal(const FrameMetrics& m);

}  // namespace somnium

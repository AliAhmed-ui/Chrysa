#include "metrics.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>
#include <numeric>

namespace somnium {

namespace {

constexpr double kBarLuma = 0.045;  // a row darker than this (and nearly uniform) is a letterbox bar

inline double luma_of(const std::uint8_t* p) {
    return (0.2126 * p[0] + 0.7152 * p[1] + 0.0722 * p[2]) / 255.0;
}

// First and last rows (exclusive end) that are picture, not black bars.
std::pair<int, int> picture_rows(const Image& image) {
    auto is_bar = [&](int y) {
        const std::uint8_t* row = image.rgb.data() + std::size_t(y) * image.width * 3;
        double sum = 0.0, peak = 0.0;
        for (int x = 0; x < image.width; ++x) {
            const double l = luma_of(row + 3 * x);
            sum += l;
            peak = std::max(peak, l);
        }
        return sum / image.width < kBarLuma && peak < 0.16;
    };
    int top = 0, bottom = image.height;
    while (top < image.height / 2 && is_bar(top)) ++top;
    while (bottom > top + 1 && bottom > image.height / 2 && is_bar(bottom - 1)) --bottom;
    return {top, bottom};
}

std::vector<PaletteColour> palette_of(const Image& image, int top, int bottom, int k) {
    // k-means on at most ~4096 evenly spaced pixels, seeded deterministically (farthest point), so the
    // same frame always yields the same palette.
    std::vector<std::array<double, 3>> samples;
    const std::size_t area = std::size_t(image.width) * (bottom - top);
    const std::size_t step = std::max<std::size_t>(1, area / 4096);
    for (std::size_t i = 0; i < area; i += step) {
        const std::size_t y = top + i / image.width, x = i % image.width;
        const std::uint8_t* p = image.rgb.data() + (y * image.width + x) * 3;
        samples.push_back({double(p[0]), double(p[1]), double(p[2])});
    }
    if (samples.empty() || k <= 0) return {};
    k = std::min<int>(k, static_cast<int>(samples.size()));

    auto dist2 = [](const std::array<double, 3>& a, const std::array<double, 3>& b) {
        const double dr = a[0] - b[0], dg = a[1] - b[1], db = a[2] - b[2];
        return dr * dr + dg * dg + db * db;
    };
    std::array<double, 3> mean{0, 0, 0};
    for (const auto& s : samples) for (int c = 0; c < 3; ++c) mean[c] += s[c] / samples.size();
    std::vector<std::array<double, 3>> centres;
    centres.push_back(*std::min_element(samples.begin(), samples.end(),
                                        [&](auto& a, auto& b) { return dist2(a, mean) < dist2(b, mean); }));
    while (static_cast<int>(centres.size()) < k) {
        double best = -1;
        std::size_t pick = 0;
        for (std::size_t i = 0; i < samples.size(); ++i) {
            double nearest = 1e18;
            for (const auto& c : centres) nearest = std::min(nearest, dist2(samples[i], c));
            if (nearest > best) { best = nearest; pick = i; }
        }
        if (best <= 1.0) break;  // the frame has fewer distinct colours than k
        centres.push_back(samples[pick]);
    }

    std::vector<int> owner(samples.size(), 0);
    for (int iteration = 0; iteration < 10; ++iteration) {
        bool moved = false;
        for (std::size_t i = 0; i < samples.size(); ++i) {
            int best = 0;
            double best_d = 1e18;
            for (std::size_t c = 0; c < centres.size(); ++c) {
                const double d = dist2(samples[i], centres[c]);
                if (d < best_d) { best_d = d; best = static_cast<int>(c); }
            }
            moved |= owner[i] != best;
            owner[i] = best;
        }
        std::vector<std::array<double, 3>> sums(centres.size(), {0, 0, 0});
        std::vector<int> counts(centres.size(), 0);
        for (std::size_t i = 0; i < samples.size(); ++i) {
            for (int c = 0; c < 3; ++c) sums[owner[i]][c] += samples[i][c];
            ++counts[owner[i]];
        }
        for (std::size_t c = 0; c < centres.size(); ++c)
            if (counts[c]) for (int ch = 0; ch < 3; ++ch) centres[c][ch] = sums[c][ch] / counts[c];
        if (!moved && iteration > 0) break;
    }
    std::vector<int> counts(centres.size(), 0);
    for (int o : owner) ++counts[o];
    std::vector<PaletteColour> palette;
    for (std::size_t c = 0; c < centres.size(); ++c) {
        if (!counts[c]) continue;
        PaletteColour colour;
        for (int ch = 0; ch < 3; ++ch)
            colour.rgb[ch] = static_cast<std::uint8_t>(std::clamp(std::lround(centres[c][ch]), 0L, 255L));
        colour.share = double(counts[c]) / samples.size();
        palette.push_back(colour);
    }
    std::sort(palette.begin(), palette.end(), [](auto& a, auto& b) { return a.share > b.share; });
    return palette;
}

double round3(double v) { return std::round(v * 1000.0) / 1000.0; }

}  // namespace

FrameMetrics measure(const Image& image, int palette_size) {
    FrameMetrics m;
    if (!image.valid()) return m;
    const auto [top, bottom] = picture_rows(image);
    const int rows = bottom - top;
    const int w = image.width;
    m.content = double(rows) / image.height;
    if (rows < 3 || w < 3) {
        m.content = 0.0;
        return m;
    }

    const std::size_t n = std::size_t(rows) * w;
    std::vector<double> luma(n);
    double sum = 0, sum2 = 0, rg_sum = 0, rg_sum2 = 0, yb_sum = 0, yb_sum2 = 0, warm = 0;
    std::array<double, 64> layout_sum{};
    std::array<int, 64> layout_count{};
    for (int y = 0; y < rows; ++y) {
        const std::uint8_t* row = image.rgb.data() + std::size_t(top + y) * w * 3;
        for (int x = 0; x < w; ++x) {
            const std::uint8_t* p = row + 3 * x;
            const double l = luma_of(p);
            luma[std::size_t(y) * w + x] = l;
            sum += l;
            sum2 += l * l;
            const double rg = double(p[0]) - p[1];
            const double yb = 0.5 * (double(p[0]) + p[1]) - p[2];
            rg_sum += rg; rg_sum2 += rg * rg;
            yb_sum += yb; yb_sum2 += yb * yb;
            warm += double(p[0]) - p[2];
            m.histogram[(p[0] >> 6) * 16 + (p[1] >> 6) * 4 + (p[2] >> 6)] += 1.0f;
            const int cell = std::min(7, y * 8 / rows) * 8 + std::min(7, x * 8 / w);
            layout_sum[cell] += l;
            ++layout_count[cell];
        }
    }
    m.luma = sum / n;
    m.contrast = std::sqrt(std::max(0.0, sum2 / n - m.luma * m.luma));
    const double rg_mean = rg_sum / n, yb_mean = yb_sum / n;
    const double rg_var = std::max(0.0, rg_sum2 / n - rg_mean * rg_mean);
    const double yb_var = std::max(0.0, yb_sum2 / n - yb_mean * yb_mean);
    m.colourfulness = (std::sqrt(rg_var + yb_var) + 0.3 * std::sqrt(rg_mean * rg_mean + yb_mean * yb_mean)) / 255.0;
    m.warmth = warm / n / 255.0;
    for (auto& h : m.histogram) h = static_cast<float>(h / n);
    for (int c = 0; c < 64; ++c)
        m.layout[c] = layout_count[c] ? static_cast<float>(layout_sum[c] / layout_count[c]) : 0.0f;

    std::size_t near = 0;
    for (double l : luma) near += std::abs(l - m.luma) < 0.04;
    m.flat = double(near) / n;

    // Laplacian variance (4-neighbour), in 0..255 units so the numbers read like the usual blur metric.
    double lap_sum = 0, lap_sum2 = 0;
    std::size_t lap_n = 0;
    for (int y = 1; y < rows - 1; ++y) {
        for (int x = 1; x < w - 1; ++x) {
            const std::size_t i = std::size_t(y) * w + x;
            const double v = 255.0 * (luma[i - 1] + luma[i + 1] + luma[i - w] + luma[i + w] - 4 * luma[i]);
            lap_sum += v;
            lap_sum2 += v * v;
            ++lap_n;
        }
    }
    if (lap_n) {
        const double mean = lap_sum / lap_n;
        m.sharpness = std::max(0.0, lap_sum2 / lap_n - mean * mean);
    }
    m.palette = palette_of(image, top, bottom, palette_size);
    return m;
}

double frame_distance(const FrameMetrics& a, const FrameMetrics& b) {
    double hist = 0.0;  // half the L1 distance: 0..1
    for (int i = 0; i < 64; ++i) hist += std::abs(a.histogram[i] - b.histogram[i]);
    hist *= 0.5;
    double layout = 0.0;  // mean absolute luma difference per cell: 0..1
    for (int i = 0; i < 64; ++i) layout += std::abs(a.layout[i] - b.layout[i]);
    layout /= 64.0;
    return 0.5 * hist + 0.5 * std::min(1.0, layout * 4.0);
}

const char* verdict_name(Verdict v) {
    switch (v) {
        case Verdict::Usable: return "usable";
        case Verdict::Black: return "black";
        case Verdict::Blown: return "blown";
        case Verdict::Flat: return "flat";
        case Verdict::Blurry: return "blurry";
    }
    return "unknown";
}

Verdict judge(const FrameMetrics& m, double sharpness_floor) {
    if (m.content < 0.35 || m.luma < 0.07) return Verdict::Black;
    if (m.luma > 0.93) return Verdict::Blown;
    if (m.contrast < 0.04 || m.flat > 0.8) return Verdict::Flat;
    if (m.sharpness < std::max(8.0, sharpness_floor)) return Verdict::Blurry;
    return Verdict::Usable;
}

double appeal(const FrameMetrics& m) {
    const double sharp = std::min(1.0, std::log1p(m.sharpness) / std::log1p(900.0));
    const double contrast = std::min(1.0, m.contrast / 0.24);
    const double colour = std::min(1.0, m.colourfulness / 0.32);
    const double exposure = std::clamp(1.0 - std::abs(m.luma - 0.42) / 0.42, 0.0, 1.0);
    return 0.38 * sharp + 0.24 * contrast + 0.20 * colour + 0.18 * exposure;
}

json::Value FrameMetrics::to_json(bool signatures) const {
    auto v = json::Value::object({
        {"luma", round3(luma)}, {"contrast", round3(contrast)}, {"sharpness", std::round(sharpness * 10) / 10},
        {"colourfulness", round3(colourfulness)}, {"flat", round3(flat)}, {"warmth", round3(warmth)},
        {"content", round3(content)},
    });
    auto colours = json::Value::array();
    for (const auto& c : palette) {
        char hex[8];
        std::snprintf(hex, sizeof hex, "#%02x%02x%02x", c.rgb[0], c.rgb[1], c.rgb[2]);
        colours.push(json::Value::object({{"rgb", std::string(hex)}, {"share", round3(c.share)}}));
    }
    v.set("palette", std::move(colours));
    if (signatures) {
        auto hist = json::Value::array();
        for (float h : histogram) hist.push(std::round(h * 10000.0) / 10000.0);
        auto lay = json::Value::array();
        for (float l : layout) lay.push(round3(l));
        v.set("histogram", std::move(hist));
        v.set("layout", std::move(lay));
    }
    return v;
}

FrameMetrics FrameMetrics::from_json(const json::Value& v) {
    FrameMetrics m;
    m.luma = v.get("luma").number();
    m.contrast = v.get("contrast").number();
    m.sharpness = v.get("sharpness").number();
    m.colourfulness = v.get("colourfulness").number();
    m.flat = v.get("flat").number();
    m.warmth = v.get("warmth").number();
    m.content = v.get("content").number(1.0);
    const auto& hist = v.get("histogram").items();
    for (std::size_t i = 0; i < hist.size() && i < 64; ++i) m.histogram[i] = static_cast<float>(hist[i].number());
    const auto& lay = v.get("layout").items();
    for (std::size_t i = 0; i < lay.size() && i < 64; ++i) m.layout[i] = static_cast<float>(lay[i].number());
    for (const auto& c : v.get("palette").items()) {
        PaletteColour colour;
        const auto& hex = c.get("rgb").string();
        if (hex.size() == 7) {
            for (int ch = 0; ch < 3; ++ch)
                colour.rgb[ch] = static_cast<std::uint8_t>(std::stoi(hex.substr(1 + 2 * ch, 2), nullptr, 16));
        }
        colour.share = c.get("share").number();
        m.palette.push_back(colour);
    }
    return m;
}

}  // namespace somnium

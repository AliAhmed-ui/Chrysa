#pragma once

#include "frames.hpp"

namespace somnium {

inline constexpr int kTimelineVersion = 1;

// Samples the video sparsely for the scrub bar and scene contact sheet. Each bounded
// batch is decoded once, and only usable pictures are kept in the regenerable cache.
std::expected<json::Value, FramesError> run_timeline(
    const std::string& path, const ProbeInfo& probe, const std::string& output_dir,
    const FramesOptions& options, const json::Value& cursor, const FramesHooks& hooks);

}  // namespace somnium

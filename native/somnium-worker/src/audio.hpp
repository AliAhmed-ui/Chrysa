#pragma once

#include "frames.hpp"

namespace somnium {

inline constexpr int kAudioVersion = 1;

std::expected<json::Value, FramesError> run_audio(
    const std::string& path, const ProbeInfo& probe, const FramesOptions& options,
    const json::Value& cursor, const FramesHooks& hooks);

}  // namespace somnium

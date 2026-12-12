cmake_minimum_required(VERSION 3.25)
project(somnium_worker VERSION 0.1.0 LANGUAGES CXX)

# Somnium's analysis worker: a standalone process Chrysa talks to over stdin/stdout (JSON Lines).
# It needs only a C++23 compiler and the ffmpeg/ffprobe programs at run time; no FFmpeg, OpenCV or
# ONNX development packages are required for the Phase 1 stages (probe, fingerprint, frames).

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

find_package(Threads REQUIRED)

add_library(somnium_core STATIC
  src/json.cpp
  src/process.cpp
  src/sha256.cpp
  src/probe.cpp
  src/metrics.cpp
  src/frames.cpp
  src/shots.cpp
  src/timeline.cpp
  src/audio.cpp
)
target_include_directories(somnium_core PUBLIC src)
target_compile_options(somnium_core PRIVATE -Wall -Wextra -Wpedantic)
target_compile_definitions(somnium_core PUBLIC SOMNIUM_WORKER_VERSION="${PROJECT_VERSION}")
target_link_libraries(somnium_core PUBLIC Threads::Threads)

add_executable(somnium-worker src/main.cpp)
target_compile_options(somnium-worker PRIVATE -Wall -Wextra -Wpedantic)
target_link_libraries(somnium-worker PRIVATE somnium_core)

enable_testing()
add_executable(somnium-worker-tests tests/worker_tests.cpp)
target_link_libraries(somnium-worker-tests PRIVATE somnium_core)
add_test(NAME somnium-worker-tests COMMAND somnium-worker-tests)

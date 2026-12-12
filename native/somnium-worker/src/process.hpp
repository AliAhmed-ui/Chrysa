// Running ffmpeg / ffprobe: argv only (never a shell), stdout and stderr captured, stdin optionally fed,
// a time limit, and a cancellation flag polled while the child runs.
#pragma once

#include <atomic>
#include <chrono>
#include <string>
#include <vector>

namespace somnium {

struct RunResult {
    int exit_code = -1;        // -1 when the program could not be started or was killed
    bool timed_out = false;
    bool cancelled = false;
    std::string out;           // everything written to stdout
    std::string err;           // the last few KB of stderr
    std::string spawn_error;   // set when the program could not be started

    bool ok() const { return exit_code == 0 && !timed_out && !cancelled && spawn_error.empty(); }
};

struct RunOptions {
    std::string input;                                   // written to stdin, then stdin is closed
    std::chrono::milliseconds timeout{std::chrono::seconds(120)};
    const std::atomic<bool>* cancel = nullptr;           // when it turns true the child is killed
    const std::atomic<bool>* pause = nullptr;            // a paused child consumes neither CPU nor its timeout
    std::size_t max_output = 256u << 20;                 // stdout beyond this is an error (runaway decode)
};

RunResult run(const std::vector<std::string>& argv, const RunOptions& options = {});

// Where a program is on PATH ("" if nowhere). Honours an absolute path as is.
std::string which(const std::string& program);

}  // namespace somnium

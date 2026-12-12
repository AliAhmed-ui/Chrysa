#include "process.hpp"

#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <spawn.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

extern char** environ;

namespace somnium {

namespace {

constexpr std::size_t kErrTail = 8192;

struct Pipe {
    int read = -1;
    int write = -1;
    bool open() {
        int fds[2];
        if (pipe2(fds, O_CLOEXEC) != 0) return false;
        read = fds[0];
        write = fds[1];
        return true;
    }
    void close_read() { if (read >= 0) { ::close(read); read = -1; } }
    void close_write() { if (write >= 0) { ::close(write); write = -1; } }
    ~Pipe() { close_read(); close_write(); }
};

void set_nonblocking(int fd) {
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
}

}  // namespace

std::string which(const std::string& program) {
    if (program.find('/') != std::string::npos) {
        return access(program.c_str(), X_OK) == 0 ? program : std::string();
    }
    const char* path = std::getenv("PATH");
    std::string dirs = path ? path : "/usr/local/bin:/usr/bin:/bin";
    std::size_t start = 0;
    while (start <= dirs.size()) {
        const std::size_t end = dirs.find(':', start);
        std::string dir = dirs.substr(start, end == std::string::npos ? std::string::npos : end - start);
        if (!dir.empty()) {
            std::string candidate = dir + "/" + program;
            struct stat info{};
            if (stat(candidate.c_str(), &info) == 0 && S_ISREG(info.st_mode) && access(candidate.c_str(), X_OK) == 0)
                return candidate;
        }
        if (end == std::string::npos) break;
        start = end + 1;
    }
    return {};
}

RunResult run(const std::vector<std::string>& argv, const RunOptions& options) {
    RunResult result;
    if (argv.empty()) {
        result.spawn_error = "empty command";
        return result;
    }
    Pipe in, out, err;
    if (!in.open() || !out.open() || !err.open()) {
        result.spawn_error = std::string("pipe: ") + std::strerror(errno);
        return result;
    }

    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    posix_spawn_file_actions_adddup2(&actions, in.read, STDIN_FILENO);
    posix_spawn_file_actions_adddup2(&actions, out.write, STDOUT_FILENO);
    posix_spawn_file_actions_adddup2(&actions, err.write, STDERR_FILENO);

    std::vector<char*> args;
    args.reserve(argv.size() + 1);
    for (const auto& a : argv) args.push_back(const_cast<char*>(a.c_str()));
    args.push_back(nullptr);

    pid_t pid = -1;
    const int rc = posix_spawnp(&pid, args[0], &actions, nullptr, args.data(), environ);
    posix_spawn_file_actions_destroy(&actions);
    in.close_read();
    out.close_write();
    err.close_write();
    if (rc != 0) {
        result.spawn_error = argv[0] + ": " + std::strerror(rc);
        return result;
    }

    std::size_t written = 0;
    if (options.input.empty()) in.close_write();
    else set_nonblocking(in.write);
    set_nonblocking(out.read);
    set_nonblocking(err.read);

    auto deadline = std::chrono::steady_clock::now() + options.timeout;
    auto paused_since = std::chrono::steady_clock::time_point{};
    bool paused = false;
    char buffer[65536];
    bool killed = false;
    auto kill_child = [&] {
        if (!killed) {
            ::kill(pid, SIGKILL);
            killed = true;
        }
    };

    while (out.read >= 0 || err.read >= 0) {
        const bool hold = options.pause && options.pause->load();
        if (!killed && paused != hold) {
            const auto now = std::chrono::steady_clock::now();
            if (hold) {
                ::kill(pid, SIGSTOP);
                paused_since = now;
            } else {
                deadline += now - paused_since;
                ::kill(pid, SIGCONT);
            }
            paused = hold;
        }
        pollfd fds[3];
        int n = 0;
        int out_index = -1, err_index = -1, in_index = -1;
        if (out.read >= 0) { out_index = n; fds[n++] = {out.read, POLLIN, 0}; }
        if (err.read >= 0) { err_index = n; fds[n++] = {err.read, POLLIN, 0}; }
        if (in.write >= 0 && !paused) { in_index = n; fds[n++] = {in.write, POLLOUT, 0}; }
        const int ready = poll(fds, n, 100);
        if (ready < 0 && errno != EINTR) break;

        if (options.cancel && options.cancel->load()) {
            result.cancelled = true;
            kill_child();
        }
        if (!paused && std::chrono::steady_clock::now() > deadline) {
            result.timed_out = true;
            kill_child();
        }
        if (ready <= 0) continue;

        if (in_index >= 0 && (fds[in_index].revents & (POLLOUT | POLLERR | POLLHUP))) {
            const ssize_t w = ::write(in.write, options.input.data() + written, options.input.size() - written);
            if (w > 0) written += static_cast<std::size_t>(w);
            if (w < 0 && errno != EAGAIN && errno != EINTR) in.close_write();
            if (written >= options.input.size()) in.close_write();
        }
        if (out_index >= 0 && (fds[out_index].revents & (POLLIN | POLLHUP | POLLERR))) {
            const ssize_t r = ::read(out.read, buffer, sizeof buffer);
            if (r > 0) {
                result.out.append(buffer, static_cast<std::size_t>(r));
                if (result.out.size() > options.max_output) kill_child();
            } else if (r == 0 || (errno != EAGAIN && errno != EINTR)) {
                out.close_read();
            }
        }
        if (err_index >= 0 && (fds[err_index].revents & (POLLIN | POLLHUP | POLLERR))) {
            const ssize_t r = ::read(err.read, buffer, sizeof buffer);
            if (r > 0) {
                result.err.append(buffer, static_cast<std::size_t>(r));
                if (result.err.size() > 4 * kErrTail) result.err.erase(0, result.err.size() - kErrTail);
            } else if (r == 0 || (errno != EAGAIN && errno != EINTR)) {
                err.close_read();
            }
        }
    }
    in.close_write();
    if (paused && !killed) ::kill(pid, SIGCONT);

    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    if (!killed && WIFEXITED(status)) result.exit_code = WEXITSTATUS(status);
    if (result.err.size() > kErrTail) result.err.erase(0, result.err.size() - kErrTail);
    return result;
}

}  // namespace somnium

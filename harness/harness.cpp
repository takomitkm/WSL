// Harness: compiles the REAL CreateLoginSession decision logic (copied verbatim from
// microsoft/WSL src/linux/init/config.cpp, tag 3.0.5 == 3.1.0 == master in this region)
// under three variants:
//   ORIGINAL - stock 3.0.5 (fixed 10s BootInitTimeout, no waitpid, no grace)
//   v2       - PR head e19cae74 (60s grace) with the waitpid(LoginLeader) fd/pid bug
//   v3       - v2 + fix: waitpid() uses the forkpty child pid (Result), not the pty fd
// Externalities (forkpty, systemctl exec, SIGCHLD, waitpid) are modeled on a VIRTUAL
// CLOCK driven by the measured per-boot timelines from the 20 cold-start trials.
//
// forkpty() model matches POSIX/glibc semantics: the parent receives the child pid as
// the return value and the pty master fd through *amaster. The fd is a real fd number
// (open /dev/null), deliberately different from the child pid, so the waitpid(fd)
// mistake in v2 is observable (waitpid(fd) returns -1/ECHILD and fail-fast never fires).
//
// Build:  g++ -std=c++20 -O0 -g harness.cpp -o harness   (also: g++ -fsyntax-only)

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <iostream>
#include <map>
#include <mutex>
#include <string>
#include <vector>
#include <format>
#include <csignal>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>
#include <fcntl.h>

double g_now_s = 0.0; // virtual seconds since boot

// ---------------- stubs mirroring the WSL init environment ----------------
static std::vector<std::string> g_log;
#define LOG_INFO(...)    g_log.push_back(std::format("INFO  " __VA_ARGS__))
#define LOG_WARNING(...) g_log.push_back(std::format("WARN  " __VA_ARGS__))
#define LOG_ERROR(...)   g_log.push_back(std::format("ERROR " __VA_ARGS__))
#define THROW_ERRNO(e)   throw std::runtime_error(std::format("errno {}", e))

namespace wil {
struct scope_exit_t
{
    std::function<void()> f;
    explicit scope_exit_t(std::function<void()> fn) : f(std::move(fn)) {}
    void reset() { f = nullptr; }
    ~scope_exit_t() { if (f) f(); }
};
inline scope_exit_t scope_exit(std::function<void()> fn) { return scope_exit_t(std::move(fn)); }
} // namespace wil

namespace wsl::shared::retry {
constexpr auto AlwaysRetry = []() { return true; };
// Virtual-clock mirror of src/shared/inc/retryshared.h (same loop/deadline semantics,
// sleep replaced by virtual advance equal to the period).
template <typename T, typename TPeriod, typename TTimeout>
T RetryWithTimeout(const std::function<T()>& routine, TPeriod retryPeriod, TTimeout timeout, const std::function<bool()>& retryPred = AlwaysRetry)
{
    double stop = g_now_s + std::chrono::duration_cast<std::chrono::duration<double>>(timeout).count();
    double period = std::chrono::duration_cast<std::chrono::duration<double>>(retryPeriod).count();
    for (;;)
    {
        try { return routine(); }
        catch (...)
        {
            if (!retryPred() || g_now_s > stop) throw;
            g_now_s += period;
        }
    }
}
} // namespace wsl::shared::retry

// ---------------- boot model ----------------
struct BootModel
{
    double t_request_s = 0.0;    // when /init sent CreateLoginSession
    double t_active_s = -1.0;    // user@UID 'Started' (measured); <0 => never active
    double t_child_exit_s = -1.0; // login child exits; <0 => stays alive (success shape)
    int child_status = 0;         // exit code (if child_signal == 0)
    int child_signal = 0;         // !=0 => child is killed by this signal
    bool unit_failed = false;     // systemctl is-active returns "failed\n"
    bool reap_externally = false; // another waiter reaps the child (our waitpid -> ECHILD)
    bool early_exit_before_sigdfl = false; // child exits inside the forkpty stub (SIG_IGN race)
};
static BootModel g_model;
static constexpr double ExecCost = 0.25;

// child lifecycle via pipe: parent writes when virtual clock passes exit time; child exits.
static int g_pipe_read = -1, g_pipe_write = -1;
static pid_t g_child_pid = 0;
static int g_master_fd = -1;      // models the pty master fd (must differ from the pid)
static bool g_sigchld_ign = true; // mirrors the interop server's SIG_IGN disposition

static void EnsureChild()
{
    if (g_child_pid) return;
    int fds[2];
    if (pipe(fds) != 0) { perror("pipe"); exit(1); }
    g_pipe_read = fds[0];
    g_pipe_write = fds[1];
    pid_t pid = fork();
    if (pid == 0)
    {
        close(g_pipe_write);
        char b = 0;
        ssize_t r = read(g_pipe_read, &b, 1); // blocks until parent signals exit (or EOF on cleanup)
        (void)r;
        _exit(r == 1 ? (unsigned char)b : 0);
    }
    g_child_pid = pid;
    close(g_pipe_read);
    g_pipe_read = -1;
    if (g_master_fd < 0)
    {
        g_master_fd = open("/dev/null", O_RDONLY);
        if (g_master_fd < 0) { perror("open /dev/null"); exit(1); }
    }
}

// POSIX forkpty() semantics: on return the parent gets child pid and *amaster = pty fd.
// Models the SIG_IGN auto-reap race: with SIGCHLD ignored at fork time (v2 shape), a
// child that exits before the parent's SIG_DFL is auto-reaped -> waitpid() == -1
// (ECHILD); with SIGCHLD default (v3 shape) the zombie survives until waitpid().
static int HarnessForkpty(int* amaster)
{
    EnsureChild();
    if (g_sigchld_ign && g_model.t_child_exit_s >= 0 &&
        g_model.t_child_exit_s <= g_now_s + 0.0 && g_model.early_exit_before_sigdfl)
    {
        // child exits immediately (before the variant's SIG_DFL runs in v2 shape)
        char b = (char)g_model.child_status;
        [[maybe_unused]] auto n = write(g_pipe_write, &b, 1);
        close(g_pipe_write);
        g_pipe_write = -1;
        usleep(2000);
        int st = 0;
        waitpid(g_child_pid, &st, 0); // SIG_IGN disposition reaps it automatically
    }
    *amaster = g_master_fd;
    return static_cast<int>(g_child_pid);
}

static void MaybeKillChild()
{
    if (g_model.t_child_exit_s < 0 || !g_child_pid || g_pipe_write < 0 || g_now_s < g_model.t_child_exit_s)
        return;
    if (g_model.child_signal != 0)
    {
        kill(g_child_pid, g_model.child_signal);
    }
    else
    {
        char b = (char)g_model.child_status;
        [[maybe_unused]] auto n = write(g_pipe_write, &b, 1);
    }
    close(g_pipe_write);
    g_pipe_write = -1;
    usleep(2000); // let the real child wake/exit so waitpid(WNOHANG) sees a zombie
    if (g_model.reap_externally)
    {
        int st = 0;
        waitpid(g_child_pid, &st, 0); // someone else consumes the status
    }
}

static int UtilExecCommandLine_stub(const char* cmd, std::string* output)
{
    g_now_s += ExecCost;
    MaybeKillChild();
    std::string s = cmd;
    if (s.find("is-active") != std::string::npos)
    {
        if (g_model.unit_failed)
        {
            *output = "failed\n";
            return 1;
        }
        if (g_model.t_active_s >= 0 && g_now_s >= g_model.t_active_s)
        {
            *output = "active\n";
            return 0;
        }
        *output = "inactive\n";
        return 3;
    }
    return 1;
}

// ---------------- the variants (bodies verbatim except externals) ----------------
static int BootInitTimeout = 10 * 1000; // WslDistributionConfig.h:74 default, 3.0.5 == 3.1.0

// memoization map hoisted so the driver can reset per case (logic otherwise verbatim)
static std::map<unsigned, int> LoginSessions;

static bool CreateLoginSession_ORIGINAL(unsigned Uid)
{
    static std::mutex LoginSessionsLock;
    LoginSessionsLock.lock();
    auto Unlock = wil::scope_exit([&]() { LoginSessionsLock.unlock(); });
    if (LoginSessions.contains(Uid))
    {
        return true;
    }

    int LoginLeader;
    const int Result = HarnessForkpty(&LoginLeader);
    if (Result < 0)
    {
        LOG_ERROR("forkpty failed {}", errno);
        return false;
    }
    else if (Result == 0)
    {
        Unlock.reset();
        _exit(execl("/bin/login", "/bin/login", "-f", "user", nullptr));
    }

    LoginSessions.emplace(Uid, LoginLeader);

    signal(SIGCHLD, SIG_DFL);
    auto restoreDisposition = wil::scope_exit([]() { signal(SIGCHLD, SIG_IGN); });

    if (BootInitTimeout > 0)
    {
        auto cmd = std::format("systemctl is-active user@{}.service", Uid);
        try
        {
            return wsl::shared::retry::RetryWithTimeout<bool>(
                [&]() {
                    std::string Output;
                    auto exitCode = UtilExecCommandLine_stub(cmd.c_str(), &Output);
                    if (exitCode == 0) // is-active returns 0 if the unit is active.
                    {
                        return true;
                    }
                    else if (Output == "failed\n")
                    {
                        LOG_ERROR("{} returned: {}", cmd, Output);
                        return false;
                    }
                    THROW_ERRNO(EAGAIN);
                },
                std::chrono::milliseconds{250},
                std::chrono::milliseconds{BootInitTimeout});
        }
        catch (...)
        {
            LOG_ERROR("Timed out waiting for user session for uid={}", Uid);
            return false;
        }
    }
    return true;
}

// PR head e19cae74 as merged (contains the waitpid(LoginLeader) fd/pid bug).
static bool CreateLoginSession_v2(unsigned Uid)
{
    static std::mutex LoginSessionsLock;
    LoginSessionsLock.lock();
    auto Unlock = wil::scope_exit([&]() { LoginSessionsLock.unlock(); });
    if (LoginSessions.contains(Uid)) return true;

    int LoginLeader;
    const int Result = HarnessForkpty(&LoginLeader);
    if (Result < 0)
    {
        LOG_ERROR("forkpty failed {}", errno);
        return false;
    }
    else if (Result == 0)
    {
        Unlock.reset();
        _exit(execl("/bin/login", "/bin/login", "-f", "user", nullptr));
    }

    LoginSessions.emplace(Uid, LoginLeader);
    signal(SIGCHLD, SIG_DFL);
    auto restoreDisposition = wil::scope_exit([]() { signal(SIGCHLD, SIG_IGN); });

    if (BootInitTimeout > 0)
    {
        auto cmd = std::format("systemctl is-active user@{}.service", Uid);
        constexpr std::chrono::milliseconds LoginSessionGraceTimeout{60 * 1000};
        try
        {
            return wsl::shared::retry::RetryWithTimeout<bool>(
                [&]() {
                    std::string Output;
                    auto exitCode = UtilExecCommandLine_stub(cmd.c_str(), &Output);
                    if (exitCode == 0) return true;
                    else if (Output == "failed\n") { LOG_ERROR("{} returned: {}", cmd, Output); return false; }
                    int Status = 0;
                    if (waitpid(LoginLeader, &Status, WNOHANG) == LoginLeader) // BUG: fd, not pid
                    {
                        if ((WIFEXITED(Status) && WEXITSTATUS(Status) != 0) || WIFSIGNALED(Status))
                        {
                            LOG_ERROR(
                                "login for uid={} {}",
                                Uid,
                                WIFSIGNALED(Status) ? std::format("was signaled with {}", WTERMSIG(Status))
                                                    : std::format("exited with status {}", WEXITSTATUS(Status)));
                            return false;
                        }
                    }
                    THROW_ERRNO(EAGAIN);
                },
                std::chrono::milliseconds{250},
                std::chrono::milliseconds{BootInitTimeout + LoginSessionGraceTimeout.count()});
        }
        catch (...)
        {
            LOG_ERROR("Timed out waiting for user session for uid={}", Uid);
            return false;
        }
    }
    return true;
}

// v3 = v2 + waitpid on the forkpty child pid + SIG_DFL restored before forkpty
// (addresses the Copilot review: with SIGCHLD still ignored at fork time, an
// early-exiting login child is auto-reaped and waitpid() only sees ECHILD).
static bool CreateLoginSession_v3(unsigned Uid)
{
    static std::mutex LoginSessionsLock;
    LoginSessionsLock.lock();
    auto Unlock = wil::scope_exit([&]() { LoginSessionsLock.unlock(); });
    if (LoginSessions.contains(Uid)) return true;

    g_sigchld_ign = false; // SIG_DFL set before forkpty (new shape)
    signal(SIGCHLD, SIG_DFL);
    auto restoreDisposition = wil::scope_exit([]() { signal(SIGCHLD, SIG_IGN); });

    int LoginLeader;
    const int Result = HarnessForkpty(&LoginLeader);
    if (Result < 0)
    {
        LOG_ERROR("forkpty failed {}", errno);
        return false;
    }
    else if (Result == 0)
    {
        Unlock.reset();
        _exit(execl("/bin/login", "/bin/login", "-f", "user", nullptr));
    }

    LoginSessions.emplace(Uid, LoginLeader);
    //
    // N.B. forkpty() returns the child pid in the parent and stores the pty master fd in
    // LoginLeader; waitpid() below must be given the child pid, not the fd.
    //
    const pid_t LoginPid = Result;

    if (BootInitTimeout > 0)
    {
        auto cmd = std::format("systemctl is-active user@{}.service", Uid);
        constexpr std::chrono::milliseconds LoginSessionGraceTimeout{60 * 1000};
        try
        {
            return wsl::shared::retry::RetryWithTimeout<bool>(
                [&]() {
                    std::string Output;
                    auto exitCode = UtilExecCommandLine_stub(cmd.c_str(), &Output);
                    if (exitCode == 0) return true;
                    else if (Output == "failed\n") { LOG_ERROR("{} returned: {}", cmd, Output); return false; }
                    int Status = 0;
                    if (waitpid(LoginPid, &Status, WNOHANG) == LoginPid)
                    {
                        if ((WIFEXITED(Status) && WEXITSTATUS(Status) != 0) || WIFSIGNALED(Status))
                        {
                            LOG_ERROR(
                                "login for uid={} {}",
                                Uid,
                                WIFSIGNALED(Status) ? std::format("was signaled with {}", WTERMSIG(Status))
                                                    : std::format("exited with status {}", WEXITSTATUS(Status)));
                            return false;
                        }
                    }
                    THROW_ERRNO(EAGAIN);
                },
                std::chrono::milliseconds{250},
                std::chrono::milliseconds{BootInitTimeout + LoginSessionGraceTimeout.count()});
        }
        catch (...)
        {
            LOG_ERROR("Timed out waiting for user session for uid={}", Uid);
            return false;
        }
    }
    return true;
}

// ---------------- driver ----------------
struct Case
{
    const char* name;
    double req;
    double act;
    double child_exit;
    int child_status;
    int child_signal;
    bool unit_failed;
    bool reap_externally;
    bool early_exit_before_sigdfl;
    bool expect_warn_orig;
    bool expect_warn_v2;
    bool expect_warn_v3;
    double expect_waited_v3; // -1 => don't check; otherwise max waited seconds accepted
};

static int g_fail = 0;

static void run(Case c, bool (*fn)(unsigned), const char* label,
                bool expect_warn, double max_waited)
{
    g_model = BootModel{c.req, c.act, c.child_exit, c.child_status, c.child_signal,
                        c.unit_failed, c.reap_externally, c.early_exit_before_sigdfl};
    g_sigchld_ign = true;
    g_now_s = c.req;
    g_log.clear();
    LoginSessions.clear();
    g_child_pid = 0;
    g_pipe_read = g_pipe_write = -1;

    bool ret = fn(1000);
    double waited = g_now_s - c.req;
    if (g_child_pid)
    {
        if (g_pipe_write >= 0) close(g_pipe_write);
        waitpid(g_child_pid, nullptr, 0);
        g_child_pid = 0;
    }
    bool warned = !ret;
    bool ok = (warned == expect_warn) && (max_waited < 0 || waited <= max_waited);
    if (!ok) g_fail++;
    printf("%-18s %-5s result=%-5s warn=%-3s waited=%5.1fs expect_warn=%-3s %s   %s\n",
           c.name, label, ret ? "ok" : "FAIL", warned ? "Y" : "n", waited,
           expect_warn ? "Y" : "n", ok ? "PASS" : "FAIL",
           g_log.empty() ? "" : g_log.back().c_str());
}

int main()
{
    // Measured boot anchors (s from boot start) from replay_anchors.txt;
    // real-world stderr warning observed in exactly iter14 & iter17 (launch connection).
    Case boots[] = {
        {"iter01",        6.41,  6.50, -1, 0, 0, false, false, false, false, false, false, -1},
        {"iter12",        7.09, 12.82, -1, 0, 0, false, false, false, false, false, false, -1},
        {"iter14",        0.02, 31.46, -1, 0, 0, false, false, false, true,  false, false, -1},
        {"iter15",        0.02, 33.55, -1, 0, 0, false, false, false, true,  false, false, -1},
        {"iter17",        4.32, 16.10, -1, 0, 0, false, false, false, true,  false, false, -1},
        {"iter20",        5.82, 28.24, -1, 0, 0, false, false, false, true,  false, false, -1},
        // edge cases: login child lifecycle
        {"login_exit1",   7.0, -1.0, 10.0, 1, 0,          false, false, false, true,  true,  true, 12.0},
        {"login_signed",  7.0, -1.0, 10.0, 0, SIGKILL,    false, false, false, true,  true,  true, 12.0},
        {"login_exit0_ok",7.0, 20.0, 10.0, 0, 0,          false, false, false, true,  false, false, -1},
        {"login_exit0",   7.0, -1.0, 10.0, 0, 0,          false, false, false, true,  true,  true, 75.0},
        // SIG_IGN auto-reap race: child exits before the parent's SIG_DFL (v2 shape).
        // v2: status auto-reaped -> no evidence -> keep polling (rescued if the unit
        // activates, 70s timeout if not). v3: SIG_DFL before forkpty preserves the
        // status -> affirmative failure -> fail fast (by design: a non-zero login exit
        // means session setup failed; the unit-activates-anyway shape is not real).
        {"early_reap",    7.0, -1.0,  0.0, 1, 0,          false, false, true,  true,  true,  true, 2.0},
        {"early_reap_res",7.0, 20.0,  0.0, 1, 0,          false, false, true,  true,  false, true, 2.0},
        // unit-side edge cases
        {"unit_failed",   7.0, -1.0, -1.0, 0, 0,          true,  false, false, true,  true,  true, 10.0},
        {"stuck",         7.0, -1.0, -1.0, 0, 0,          false, false, false, true,  true,  true, 75.0},
        {"late_beyond",   7.0, 80.0, -1.0, 0, 0,          false, false, false, true,  true,  true, 75.0},
        // waitpid error path: someone else already reaped the child (ECHILD)
        {"reaped_ext",    7.0, -1.0, 10.0, 1, 0,          false, true,  false, true,  true,  true, 75.0},
        {"reaped_ext_ok", 7.0, 20.0, 10.0, 1, 0,          false, true,  false, true,  false, false, -1},
    };

    printf("== ORIGINAL (3.0.5 == 3.1.0) ==\n");
    for (auto& c : boots)
        run(c, CreateLoginSession_ORIGINAL, "ORIG", c.expect_warn_orig, -1);
    printf("\n== v2 (PR head e19cae74, waitpid(fd) bug) ==\n");
    for (auto& c : boots)
        run(c, CreateLoginSession_v2, "v2", c.expect_warn_v2, -1);
    printf("\n== v3 (v2 + waitpid(child pid) fix) ==\n");
    for (auto& c : boots)
        run(c, CreateLoginSession_v3, "v3", c.expect_warn_v3, c.expect_waited_v3);

    printf("\n%s (failures=%d)\n", g_fail ? "SOME EXPECTATIONS FAILED" : "ALL EXPECTATIONS PASSED", g_fail);
    return g_fail ? 1 : 0;
}

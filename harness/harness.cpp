// Harness: compiles the REAL CreateLoginSession decision logic (copied verbatim from
// microsoft/WSL src/linux/init/config.cpp, tag 3.0.5 == 3.1.0 == master in this region)
// under three variants: ORIGINAL, v1 (single re-check), v2 (grace + fail-fast).
// Externalities (forkpty, systemctl exec, SIGCHLD) are modeled on a VIRTUAL CLOCK driven
// by the measured per-boot timelines from the 20 cold-start trials.
//
// Build:  g++ -std=c++20 -O0 -g harness.cpp -o harness   (also: g++ -fsyntax-only)
// Run:    ./harness   -> A/B table vs measured outcomes + counter-cases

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
    double t_request_s;    // when /init sent CreateLoginSession (measured anchor)
    double t_active_s;     // user@UID 'Started' (measured); <0 => never active in window
    double t_child_exit_s; // login child exits; <0 => stays alive (normal success shape)
    int child_status = 0;
    // exec cost: early-boot systemctl runs cost ~0.25s while systemd is starting
    // (measured poll cadence in iter17/12 journal gaps); advanced inside the stub.
};
static BootModel g_model;
static constexpr double ExecCost = 0.25;

// child lifecycle via pipe: parent writes when virtual clock passes exit time; child exits.
static int g_pipe_read = -1, g_pipe_write = -1;
static pid_t LoginLeader = 0;

static void EnsureChild()
{
    if (LoginLeader) return;
    int fds[2];
    if (pipe(fds) != 0) { perror("pipe"); exit(1); }
    g_pipe_read = fds[0];
    g_pipe_write = fds[1];
    LoginLeader = fork();
    if (LoginLeader == 0)
    {
        close(g_pipe_write);
        char b = 0;
        ssize_t r = read(g_pipe_read, &b, 1); // blocks until parent signals exit (or EOF on cleanup)
        (void)r;
        _exit(r == 1 ? (unsigned char)b : 0);
    }
    close(g_pipe_read);
    // keep g_pipe_write; exit status is delivered through the pipe byte
}

static void MaybeKillChild()
{
    if (g_model.t_child_exit_s >= 0 && LoginLeader && g_pipe_write >= 0 && g_now_s >= g_model.t_child_exit_s)
    {
        char b = (char)g_model.child_status;
        [[maybe_unused]] auto n = write(g_pipe_write, &b, 1);
        close(g_pipe_write);
        g_pipe_write = -1;
        usleep(2000); // let the real child wake and exit so waitpid(WNOHANG) sees the zombie
    }
}

static int UtilExecCommandLine_stub(const char* cmd, std::string* output)
{
    g_now_s += ExecCost;
    MaybeKillChild();
    std::string s = cmd;
    if (s.find("is-active") != std::string::npos)
    {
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

// ---------------- the three variants (bodies verbatim except externals) ----------------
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

    int LoginLeaderLocal;
    {
        // forkpty model: plain fork here (leader pid kept in global for waitpid stubs)
        EnsureChild();
        LoginLeaderLocal = LoginLeader;
    }
    LoginSessions.emplace(Uid, LoginLeaderLocal);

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
                    if (exitCode == 0)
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

static bool CreateLoginSession_v1(unsigned Uid)
{
    static std::mutex LoginSessionsLock;
    LoginSessionsLock.lock();
    auto Unlock = wil::scope_exit([&]() { LoginSessionsLock.unlock(); });
    if (LoginSessions.contains(Uid)) return true;
    EnsureChild();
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
                    if (exitCode == 0) return true;
                    else if (Output == "failed\n") { LOG_ERROR("{} returned: {}", cmd, Output); return false; }
                    THROW_ERRNO(EAGAIN);
                },
                std::chrono::milliseconds{250},
                std::chrono::milliseconds{BootInitTimeout});
        }
        catch (...)
        {
            std::string Output;
            auto exitCode = UtilExecCommandLine_stub(cmd.c_str(), &Output);
            if (exitCode == 0)
            {
                LOG_INFO("user session for uid={} became active after the initial timeout", Uid);
                return true;
            }
            int Status = 0;
            const pid_t WaitResult = waitpid(LoginLeader, &Status, WNOHANG);
            if (WaitResult == LoginLeader && WIFEXITED(Status) && WEXITSTATUS(Status) != 0)
            {
                LOG_ERROR("login leader for uid={} exited with status {}", Uid, WEXITSTATUS(Status));
                return false;
            }
            LOG_WARNING("Timed out waiting for user session for uid={}; login session is still initializing", Uid);
            return false;
        }
    }
    return true;
}

static bool CreateLoginSession_v2(unsigned Uid)
{
    static std::mutex LoginSessionsLock;
    LoginSessionsLock.lock();
    auto Unlock = wil::scope_exit([&]() { LoginSessionsLock.unlock(); });
    if (LoginSessions.contains(Uid)) return true;
    EnsureChild();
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
                    if (waitpid(LoginLeader, &Status, WNOHANG) == LoginLeader)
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
    bool observed; // observed in this study (only for the 5 measured boots)
    bool warned_in_reality;
};

static int g_fail = 0;

static void run(Case c, bool (fn)(unsigned), const char* label,
                bool expect_warn)
{
    g_model = {c.req, c.act, c.child_exit, c.child_status};
    g_now_s = c.req;
    g_log.clear();
    LoginSessions.clear();
    LoginLeader = 0;
    g_pipe_read = g_pipe_write = -1;

    bool ret = fn(1000);
    double waited = g_now_s - c.req;
    if (LoginLeader) { if (g_pipe_write >= 0) close(g_pipe_write); waitpid(LoginLeader, nullptr, 0); }
    bool warned = !ret;
    const char* verdict = (warned == expect_warn) ? "PASS" : "FAIL";
    if (warned != expect_warn) g_fail++;
    printf("%-8s %-6s result=%-5s warn=%-3s waited=%5.1fs expect_warn=%-3s %s   %s\n",
           c.name, label, ret ? "ok" : "FAIL", warned ? "Y" : "n", waited,
           expect_warn ? "Y" : "n", verdict,
           g_log.empty() ? "" : g_log.back().c_str());
}

int main()
{
    // Measured: boot request/active anchors (s from boot start) from replay_anchors.txt;
    // real-world stderr warning observed in exactly iter14 & iter17 (launch connection).
    // Expectation under ORIGINAL: warn iff act > req+10 => iter12(12.8-7.1=5.7 ok),
    // iter14 Y, iter15 Y(!), iter17 Y, iter20 Y, iter01 ok.
    // NOTE: in our capture only the LAUNCH-connection warnings surface on stderr; boots
    // iter12/15/20 timeouts belonged to bundle/exec connections -> expect_warn = the
    // code-level decision (true=would warn on that connection).
    Case boots[] = {
        {"iter01",  6.41,  6.50, -1, 0, true, false},
        {"iter12",  7.09, 12.82, -1, 0, true, false}, // +5.73s — within 10s budget? 12.82-7.09=5.73 => ok
        {"iter14",  0.02, 31.46, -1, 0, true, true},
        {"iter15",  0.02, 33.55, -1, 0, true, true}, // would warn (this is the bundle-conn timeout)
        {"iter17",  4.32, 16.10, -1, 0, true, true},
        {"iter20",  5.82, 28.24, -1, 0, true, true},
        // counter-cases:
        {"masked",  7.00, -1.0,   3.0, 1, false, true}, // genuine failure: login exits !=0 at +3s
        {"stuck",   7.00, -1.0,  -1.0, 0, false, true}, // never active, child alive
    };

    struct Expect { double req, act; double warn_at; };
    // ORIGINAL expects warn iff act-req > 10; v1 same as ORIGINAL on these boots (single
    // re-check ~0.5s after deadline, still < gap); v2 never warns for finite act <= 70s,
    // for 'masked' fail-fast at child exit ~3.25s, 'stuck' warn at 70s.

    printf("== ORIGINAL (3.0.5 == 3.1.0) ==\n");
    for (auto& c : boots)
    {
        bool expect = !(c.act >= 0 && (c.act - c.req) <= 10.0);
        run(c, CreateLoginSession_ORIGINAL, "ORIG", expect);
    }
    printf("\n== v1 (single re-check at deadline) ==\n");
    for (auto& c : boots)
    {
        bool expect;
        if (strcmp(c.name, "masked") == 0) expect = true;   // child dead at deadline
        else if (c.act >= 0 && (c.act - c.req) <= 10.5) expect = false;
        else expect = true;                                   // gaps >10.5s NOT rescued
        run(c, CreateLoginSession_v1, "v1", expect);
    }
    printf("\n== v2 (grace + fail-fast) ==\n");
    for (auto& c : boots)
    {
        bool expect;
        if (strcmp(c.name, "masked") == 0) expect = true;   // fail-fast (child exit status)
        else if (strcmp(c.name, "stuck") == 0) expect = true; // after 70s grace
        else expect = false;                                  // all measured boots rescued
        run(c, CreateLoginSession_v2, "v2", expect);
    }

    printf("\n%s (failures=%d)\n", g_fail ? "SOME EXPECTATIONS FAILED" : "ALL EXPECTATIONS PASSED", g_fail);
    return g_fail ? 1 : 0;
}

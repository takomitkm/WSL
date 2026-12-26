#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Produce config.305.patched.cpp / config.310.patched.cpp by applying the v2 patch
text (identical to what is in PR#2) to the tag sources (3.0.5 == 3.1.0 region)."""
import re
from pathlib import Path

ROOT = Path(r"S:\apps\llm\agentwork\.tmp")

V2_BLOCK = '''    if (Config.BootInitTimeout > 0)
    {
        auto cmd = std::format("systemctl is-active user@{}.service", Uid);

        //
        // On a slow cold boot, systemd can still be starting when the request arrives,
        // and user@UID legitimately becomes active well after a deadline measured from
        // request time. Treat "deadline expired but nothing failed" as still-initializing
        // and keep waiting for a bounded grace period; only report failure when there is
        // affirmative evidence (the unit reached 'failed', the login leader exited with a
        // non-zero status) or the grace period is exhausted. This avoids the false
        // "wsl: Failed to start the systemd user session" warning on slow boots while
        // keeping the warning for sessions that genuinely never start.
        //
        constexpr std::chrono::milliseconds LoginSessionGraceTimeout{60 * 1000};

        try
        {
            return wsl::shared::retry::RetryWithTimeout<bool>(
                [&]() {
                    std::string Output;
                    auto exitCode = UtilExecCommandLine(cmd.c_str(), &Output, {0}, false);
                    if (exitCode == 0) // is-active returns 0 if the unit is active.
                    {
                        return true;
                    }
                    else if (Output == "failed\\n")
                    {
                        LOG_ERROR("{} returned: {}", cmd, Output);
                        return false;
                    }

                    //
                    // N.B. On the success path the login leader stays alive as the session
                    // leader, so a non-zero exit is affirmative evidence of failure.
                    //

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
                std::chrono::milliseconds{Config.BootInitTimeout + LoginSessionGraceTimeout.count()});
        }
        catch (...)
        {
            LOG_ERROR("Timed out waiting for user session for uid={}", Uid);
            return false;
        }
    }
'''


def patch(src: Path, dst: Path) -> None:
    text = src.read_text(encoding="utf-8")
    # add include (3.0.5/3.1.0 have the same include block)
    anchor_inc = "#include <sys/sysmacros.h>\n"
    assert anchor_inc in text, "include anchor missing"
    if "<sys/wait.h>" not in text:
        text = text.replace(anchor_inc, anchor_inc + "#include <sys/wait.h>\n", 1)

    # locate CreateLoginSession's BootInitTimeout block by line-range search
    m = re.search(r"\nbool CreateLoginSession\(", text)
    assert m, "CreateLoginSession not found"
    start = m.start()
    m2 = re.search(r"\n    if \(Config\.BootInitTimeout > 0\)\n    \{", text[start:])
    assert m2, "block start not found"
    block_start = start + m2.start() + 1
    # end: the matching closing of this if-block = first "\n    }\n" after the catch
    m3 = re.search(r"\n        catch \(\.\.\.\)\n        \{\n            LOG_ERROR\(\"Timed out waiting for user session", text[block_start:])
    assert m3, "catch tail not found"
    tail = block_start + m3.end()
    # find the closing of the catch: next "\n        }\n" then "\n    }\n"
    close_catch = text.index("\n        }\n", tail)
    end = text.index("\n    }\n", close_catch) + len("\n    }\n")
    patched = text[:block_start] + V2_BLOCK + text[end:]
    # binary write: preserve the original file's exact bytes/line endings
    dst.write_bytes(patched.encode("utf-8"))

    # sanity: keyword presence
    assert patched.count("LoginSessionGraceTimeout") == 2
    assert "waitpid(LoginLeader, &Status, WNOHANG)" in patched
    print(f"{src.name} -> {dst.name}: OK ({len(text)} -> {len(patched)} bytes)")


patch(ROOT / "config_305_full.cpp", ROOT / "config.305.patched.cpp")
patch(ROOT / "config_310_full.cpp", ROOT / "config.310.patched.cpp")

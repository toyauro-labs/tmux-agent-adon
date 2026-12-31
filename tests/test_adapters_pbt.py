"""Seeded property-based tests for adapters, hooks, and binding logic."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import unittest
import uuid
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CASES = 500


def load_module(name, relative):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


statusline = load_module("adon_statusline_pbt", "adapters/agy/statusline.py")
lamp_hook = load_module("adon_lamp_hook_pbt", "adapters/hooks/lamp-hook.py")
tmux_hook = load_module("adon_tmux_hook_pbt", "adapters/hooks/tmux-hook.py")
codex_bind = load_module("adon_codex_bind_pbt", "adapters/codex/bind.py")


def expected_status(payload):
    if payload.get("tool_confirmation_pending") is True:
        return "waiting"
    state = payload.get("agent_state")
    if state == "idle":
        count = payload.get("task_count", 0)
        numeric = isinstance(count, (int, float)) and not isinstance(count, bool)
        return "working" if numeric and count > 0 else "idle"
    if state in ("working", "tool_use", "reviewing", "initializing"):
        return "working"
    if state == "authenticating":
        return "waiting"
    if state == "error":
        return "error"
    return "unknown"


def expected_hook_state(agent, event, payload):
    if agent == "claude":
        if event == "SessionStart":
            return "idle", "Claude ready"
        if event == "UserPromptSubmit":
            return "working", "Claude processing"
        if event == "PreToolUse":
            return "working", "Claude processing"
        if event == "PermissionRequest":
            return "waiting", "Claude permission request"
        if event in ("PostToolUse", "PostToolUseFailure"):
            return "working", "Claude processing"
        if event == "StopFailure":
            return "error", "Claude API error"
        if event == "Stop":
            return "idle", "Claude turn stopped"
        if event == "Notification" and payload.get("notification_type") == "idle_prompt":
            return "idle", "Claude idle prompt"
    elif agent == "codex":
        if event == "SessionStart":
            return "idle", "Codex ready"
        if event == "UserPromptSubmit":
            return "working", "Codex processing"
        if event == "PreToolUse":
            return "working", "Codex processing"
        if event == "PermissionRequest":
            return "waiting", "Codex permission request"
        if event == "PostToolUse":
            return "working", "Codex processing"
        if event == "Stop":
            return "idle", "Codex turn stopped"
        if event == "Interrupt":
            return "idle", "Codex interrupted"
    elif agent == "agy":
        if event == "PreInvocation":
            return "working", "Antigravity processing"
        if event in ("PreToolUse", "PostToolUse"):
            tool_call = payload.get("toolCall")
            tool = tool_call.get("name") if isinstance(tool_call, dict) else None
            if event == "PreToolUse" and tool in ("ask_question", "ask_permission"):
                return "waiting", "Antigravity input requested"
            if event == "PostToolUse":
                return "working", "Antigravity processing"
        if event == "Stop":
            if payload.get("terminationReason") == "error":
                return "error", "Antigravity execution error"
            return "unknown", "Antigravity stop observed"
    return None


def random_hook_case(rng, index):
    agent = rng.choices(
        ["claude", "codex", "agy", "agy-y", "other", ""],
        weights=[22, 22, 22, 5, 20, 9],
    )[0]
    event = rng.choice([
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
        "PostToolUse", "PostToolUseFailure", "StopFailure", "Stop",
        "Notification", "SessionEnd", "Interrupt", "PreInvocation", "Unknown",
    ])
    secret = f"secret-{index}-{rng.randrange(10**9)}"
    payload = {
        "prompt": secret,
        "cwd": "/private/" + secret,
        "notification_type": rng.choice(["idle_prompt", "permission_prompt", "other", None, 1, {}]),
        "terminationReason": rng.choice(["error", "cancelled", "", None, 0, True]),
        "toolCall": rng.choice([
            {"name": "ask_question", "args": {"q": secret}},
            {"name": "ask_permission", "args": {"q": secret}},
            {"name": "read_file", "args": {"q": secret}},
            {"name": [secret]},
            {"name": None},
            "not-a-dict",
            None,
        ]),
    }
    return agent, event, payload, secret


class FakeRun:
    SubprocessError = subprocess.SubprocessError
    DEVNULL = subprocess.DEVNULL
    PIPE = subprocess.PIPE

    def __init__(self):
        self.calls = []

    def run(self, args, **kwargs):
        self.calls.append(list(args))
        return None


class StatusLinePbt(unittest.TestCase):
    def test_state_for_pbt(self):
        rng = random.Random(0xA9E7)
        agent_states = [
            "idle", "working", "tool_use", "reviewing", "initializing",
            "authenticating", "error", "future_state", "IDLE", "", None,
            3, True, ["idle"], {"state": "idle"},
        ]
        counts = [
            0, 1, 2, -1, 0.5, 1.0, 1e9, -0.1, True, False, None,
            "2", "1", [2], {"count": 2}, float("nan"),
        ]
        pendings = [True, False, 1, "true", None, []]
        for case in range(CASES):
            payload = {}
            if rng.random() < 0.9:
                payload["agent_state"] = rng.choice(agent_states)
            if rng.random() < 0.7:
                payload["task_count"] = rng.choice(counts)
            if rng.random() < 0.6:
                payload["tool_confirmation_pending"] = rng.choice(pendings)
            payload["prompt"] = f"private-{case}"
            self.assertEqual(
                statusline.state_for(payload), expected_status(payload),
                (case, payload),
            )

    def test_main_corrupt_and_valid_input_pbt(self):
        rng = random.Random(0xC0A7)
        fake = FakeRun()
        original_subprocess = statusline.subprocess
        original_stdin = sys.stdin
        statusline.subprocess = fake
        self.addCleanup(setattr, statusline, "subprocess", original_subprocess)
        self.addCleanup(setattr, sys, "stdin", original_stdin)
        for case in range(CASES):
            fake.calls = []
            mode = rng.randrange(5)
            payload = None
            if mode == 0:
                text = rng.choice(["not json", "{", "[]", "null", "true", "", '{"a":'])
            elif mode == 1:
                payload = rng.choice([[], "text", 42, None, True])
                text = json.dumps(payload)
            else:
                payload = {
                    "agent_state": rng.choice([
                        "idle", "working", "tool_use", "authenticating",
                        "error", "unknown_new", None,
                    ]),
                    "task_count": rng.choice([0, 1, 2, -1, True, False, "3"]),
                    "tool_confirmation_pending": rng.choice([True, False, None, 1]),
                    "email": f"private-{case}@example.invalid",
                }
                text = json.dumps(payload)
                if mode == 2:
                    text = text[:rng.randrange(len(text) + 1)]
            pane = rng.choice(["%0", "%3", "%42", "", "3", "%x"])
            tmux = rng.choice(["sock,1,0", "", "sock,2,0"])
            env = {"TMUX": tmux, "TMUX_PANE": pane, "LAMP_BIN": "/fake/lamp"}
            with mock.patch.dict(os.environ, env, clear=False):
                sys.stdin = io.StringIO(text)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    statusline.main()
            self.assertEqual(out.getvalue(), "", case)
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            expected = []
            if isinstance(parsed, dict) and tmux and pane.startswith("%") and pane[1:].isdigit():
                state = expected_status(parsed)
                if state == "unknown":
                    expected = [
                        ["/fake/lamp", "connect", "--pane", pane],
                        ["/fake/lamp", "set", "unknown", "--pane", pane,
                         "--detail", "Antigravity state unknown"],
                    ]
                else:
                    expected = [[
                        "/fake/lamp", "set", state, "--pane", pane,
                        "--detail", "Antigravity " + state,
                    ]]
            self.assertEqual(fake.calls, expected, (case, text[:50]))
            self.assertNotIn(f"private-{case}", repr(fake.calls))


class HookPbt(unittest.TestCase):
    def test_state_for_pbt(self):
        rng = random.Random(0x40C)
        for case in range(CASES):
            agent, event, payload, secret = random_hook_case(rng, case)
            result = lamp_hook.state_for(agent, event, payload)
            self.assertEqual(result, expected_hook_state(agent, event, payload),
                             (case, agent, event))
            self.assertNotIn(secret, repr(result))

    def test_main_dispatch_pbt(self):
        rng = random.Random(0xD15A7C4)
        fake = FakeRun()
        original_subprocess = lamp_hook.subprocess
        original_argv = sys.argv
        original_stdin = sys.stdin
        lamp_hook.subprocess = fake
        self.addCleanup(setattr, lamp_hook, "subprocess", original_subprocess)
        self.addCleanup(setattr, sys, "argv", original_argv)
        self.addCleanup(setattr, sys, "stdin", original_stdin)
        needed_payload = {
            ("claude", "Notification"), ("agy", "Stop"),
            ("agy", "PreToolUse"), ("agy", "PostToolUse"),
        }
        for case in range(CASES):
            agent, event, payload, secret = random_hook_case(rng, case)
            pane = rng.choice(["%1", "%7", "", "%0"])
            invalid_json = rng.random() < 0.1
            stdin_text = "{" if invalid_json else json.dumps(payload)
            if (agent, event) in needed_payload:
                try:
                    parsed = json.loads(stdin_text)
                    effective = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    effective = {}
            else:
                effective = {}
            state = expected_hook_state(agent, event, effective)
            disconnect = agent in ("claude", "codex") and event == "SessionEnd"
            fake.calls = []
            sys.argv = [str(ROOT / "adapters/hooks/lamp-hook.py"), agent, event]
            sys.stdin = io.StringIO(stdin_text)
            out = io.StringIO()
            with mock.patch.dict(os.environ, {
                "TMUX_PANE": pane, "LAMP_BIN": "/fake/lamp",
            }, clear=False):
                with contextlib.redirect_stdout(out):
                    lamp_hook.main()
            reply = {"decision": "stop"} if (agent, event) == ("agy", "Stop") else {}
            self.assertEqual(json.loads(out.getvalue()), reply, (case, agent, event))
            self.assertNotIn(secret, out.getvalue())
            self.assertNotIn(secret, repr(fake.calls))
            expected = []
            if pane and (state or disconnect):
                if (agent == "claude" and event == "SessionStart") or (state and state[0] == "unknown"):
                    expected.append(["/fake/lamp", "connect"])
                if disconnect:
                    expected.append(["/fake/lamp", "disconnect"])
                elif state:
                    expected.append(["/fake/lamp", "set", state[0], "--detail", state[1]])
            self.assertEqual(fake.calls, expected, (case, agent, event, state))


class TmuxHookPbt(unittest.TestCase):
    def tty_pair(self, rng):
        if rng.random() < 0.5:
            number = rng.randrange(8)
            return f"/dev/pts/{number}", f"pts/{number}"
        number = rng.randrange(100)
        return f"/dev/ttys{number:03d}", f"ttys{number:03d}"

    def test_owner_pane_pbt(self):
        rng = random.Random(0x0AE4)
        agents = ["codex", "claude", "agy"]
        commands = ["codex", "claude", "agy", "/usr/local/bin/codex", "/opt/bin/claude", "node", "sh"]
        invalid_ttys = ["", "?", "??", "-"]
        for case in range(CASES):
            rows = []
            pane_ttys = []
            for index in range(rng.randrange(1, 6)):
                pane_tty, ps_tty = self.tty_pair(rng)
                if pane_ttys and rng.random() < 0.2:
                    pane_tty, ps_tty = rng.choice(pane_ttys)
                pane_ttys.append((pane_tty, ps_tty))
                rows.append([
                    f"%{index}", pane_tty,
                    rng.choice(["s1", "s2"]),
                ])
            ancestors = []
            for _ in range(rng.randrange(1, 5)):
                command = rng.choice(commands)
                if rng.random() < 0.2:
                    tty = rng.choice(invalid_ttys)
                elif pane_ttys and rng.random() < 0.8:
                    tty = rng.choice(pane_ttys)[1]
                else:
                    tty = f"pts/{rng.randrange(100)}"
                ancestors.append((command, tty))
            agent = rng.choice(agents)
            session = rng.choice([None, "s1", "s2"])
            expected = None
            for command, tty in ancestors:
                if Path(command).name != agent:
                    continue
                if tty in invalid_ttys:
                    continue
                matches = [
                    row[0] for row in rows
                    if (row[1][len("/dev/"):] if row[1].startswith("/dev/") else Path(row[1]).name) == tty
                    and (session is None or row[2] == session)
                ]
                expected = matches[0] if len(matches) == 1 else None
                break
            self.assertEqual(
                tmux_hook.owner_pane(agent, rows, ancestors, session),
                expected,
                (case, agent, rows, ancestors, session),
            )

    def test_bound_pane_pbt(self):
        rng = random.Random(0xB0D)
        for case in range(CASES):
            agent = rng.choice(["codex", "codex", "claude", "agy"])
            session_id = rng.choice([
                None, "", 123, "session-a", "00000000-0000-4000-8000-000000000001",
                "other-session",
            ])
            session = rng.choice([None, "s1", "s2", ""])
            rows = []
            processes = {}
            for index in range(rng.randrange(0, 5)):
                pane_tty, ps_tty = self.tty_pair(rng)
                pid = str(rng.randrange(100, 999))
                stored_id = rng.choice([
                    session_id if isinstance(session_id, str) else "x",
                    "session-a", "", "other-session",
                ])
                stored_pid = rng.choice([pid, "", "abc", "-1"])
                stored_start = rng.choice([
                    "Wed Oct 28 00:00:00 2026", "  Wed   Oct 28   00:00:00 2026 ",
                    "other",
                ])
                row = [
                    f"%{index}", pane_tty, rng.choice(["s1", "s2"]),
                    stored_id, stored_pid, stored_start,
                ]
                if rng.random() < 0.1:
                    row = row[:rng.randrange(1, 6)]
                rows.append(row)
                if rng.random() < 0.75:
                    start = stored_start
                    if rng.random() < 0.2:
                        start = "Wed Oct 28 00:01:00 2026"
                    live_tty = ps_tty if rng.random() < 0.85 else f"pts/{rng.randrange(100)}"
                    processes[stored_pid] = {
                        "command": rng.choice(["codex", "/usr/bin/codex", "claude", "node"]),
                        "tty": live_tty,
                        "stat": rng.choice(["S+", "S", "Z+", "X+", "R+", "T"]),
                        "start": start,
                    }
            def inspect(pid):
                return processes.get(pid)
            matches = []
            if agent == "codex" and isinstance(session_id, str) and session_id:
                for row in rows:
                    if len(row) < 6 or row[3] != session_id or not row[4].isdigit():
                        continue
                    if session is not None and row[2] != session:
                        continue
                    process = inspect(row[4])
                    if process is None:
                        continue
                    pane_tty = row[1]
                    normalized = pane_tty[len("/dev/"):] if pane_tty.startswith("/dev/") else Path(pane_tty).name
                    if (Path(process["command"]).name == agent
                            and process["tty"] == normalized
                            and "+" in process["stat"]
                            and not any(flag in process["stat"] for flag in "ZX")
                            and " ".join(process["start"].split()) == " ".join(row[5].split())):
                        matches.append(row[0])
            expected = matches[0] if len(matches) == 1 else None
            self.assertEqual(
                tmux_hook.bound_pane(agent, session_id, rows, inspect, session),
                expected,
                (case, agent, session_id, rows, processes, session),
            )

    def test_main_empty_adon_session_still_matches_pane_tty(self):
        calls = []
        class Fake:
            SubprocessError = subprocess.SubprocessError
            def run(self, args, **kwargs):
                calls.append((list(args), dict(kwargs.get("env") or {})))
                result = subprocess.CompletedProcess(args, 0, "", "")
                if args[0:2] == ["tmux", "list-panes"]:
                    result = subprocess.CompletedProcess(
                        args, 0, "%2\t/dev/pts/5\ts1\t\t\t\n", "")
                elif args[0] == "ps" and "ppid=,tty=,comm=" in args:
                    result = subprocess.CompletedProcess(args, 0, "1 pts/5 codex\n", "")
                return result
        fake = Fake()
        original_subprocess = tmux_hook.subprocess
        original_argv = sys.argv
        original_stdin = sys.stdin
        original_getppid = tmux_hook.os.getppid
        tmux_hook.subprocess = fake
        tmux_hook.os.getppid = lambda: 100
        sys.argv = [str(ROOT / "adapters/hooks/tmux-hook.py"), "codex", "UserPromptSubmit"]
        sys.stdin = io.StringIO("{}")
        self.addCleanup(setattr, tmux_hook, "subprocess", original_subprocess)
        self.addCleanup(setattr, sys, "argv", original_argv)
        self.addCleanup(setattr, sys, "stdin", original_stdin)
        self.addCleanup(setattr, tmux_hook.os, "getppid", original_getppid)
        with mock.patch.dict(os.environ, {
            "TMUX": "fake,1,0", "ADON_SESSION": "", "ADON_DIAGNOSTICS": "",
        }, clear=False):
            tmux_hook.main()
        forwards = [(args, env) for args, env in calls if "lamp-hook.py" in repr(args)]
        self.assertEqual(len(forwards), 1, calls)
        self.assertEqual(forwards[0][1].get("TMUX_PANE"), "%2")


class CodexBindPbt(unittest.TestCase):
    def tty_pair(self, rng):
        if rng.random() < 0.5:
            number = rng.randrange(8)
            return f"/dev/pts/{number}", f"pts/{number}"
        number = rng.randrange(100)
        return f"/dev/ttys{number:03d}", f"ttys{number:03d}"

    def test_foreground_codex_pbt(self):
        rng = random.Random(0xF04E)
        for case in range(CASES):
            tty, norm_tty = self.tty_pair(rng)
            lines = []
            matches = []
            for _ in range(rng.randrange(0, 6)):
                pid = str(rng.randrange(1, 99999))
                process_tty = rng.choice([
                    norm_tty, Path(tty).name, f"pts/{rng.randrange(100)}",
                    f"ttys{rng.randrange(100):03d}", "?",
                ])
                state = rng.choice(["S+", "S", "R+", "Z+", "X+", "Ss+", "T", "D+"])
                command = rng.choice([
                    "codex", "/usr/bin/codex", "./codex", "codex-helper", "node", "codex ",
                ])
                line = f" {pid} {process_tty} {state} {command}"
                if rng.random() < 0.05:
                    line = " malformed"
                lines.append(line)
                parts = line.strip().split(None, 3)
                if len(parts) == 4:
                    row_pid, row_tty, row_state, row_command = parts
                    if (row_tty == norm_tty and Path(row_command).name == "codex"
                            and "+" in row_state
                            and not any(flag in row_state for flag in "ZX")
                            and row_pid.isdigit()):
                        matches.append(row_pid)
            rows = "\n".join(lines)
            run = lambda args, rows=rows: rows + ("\n" if rows else "")
            if len(matches) == 1:
                self.assertEqual(codex_bind.foreground_codex(tty, run=run), matches[0],
                                 (case, tty, rows))
            else:
                with self.assertRaises(codex_bind.BindingError, msg=(case, tty, rows)):
                    codex_bind.foreground_codex(tty, run=run)

    def test_bind_validation_and_writes_pbt(self):
        rng = random.Random(0xB1AD)
        for case in range(CASES):
            if rng.random() < 0.6:
                pane = rng.choice(["%7", "%0", "%12"])
                session = str(uuid.UUID(int=rng.getrandbits(128)))
                env = {"TMUX": "sock,1,0"}
                kind = rng.choice(["pane", "env", "session"])
                if kind == "pane":
                    pane = rng.choice([
                        "", "7", "%", "%x", "%1x", "%1 ", "%%1", "--pane",
                        None, 7,
                    ])
                elif kind == "env":
                    env = rng.choice([{}, {"TMUX": ""}])
                else:
                    session = rng.choice([
                        "", "not-a-session", session.replace("-", ""),
                        "{" + session + "}", session + "x", None, 123,
                        [], b"00000000-0000-4000-8000-000000000001",
                    ])
                calls = []
                def run(args):
                    calls.append(args)
                    raise AssertionError("no metadata call expected")
                with self.assertRaises(codex_bind.BindingError, msg=(case, pane, session, env)):
                    codex_bind.bind(pane, session, env=env, run=run)
                self.assertEqual(calls, [], case)
            else:
                pane = f"%{rng.randrange(0, 100)}"
                tty, norm_tty = self.tty_pair(rng)
                pid = str(rng.randrange(100, 99999))
                raw_session = str(uuid.UUID(int=rng.getrandbits(128)))
                session = raw_session.upper() if rng.random() < 0.5 else raw_session
                start = rng.choice(["Tue Oct  7 12:34:56 2026", "Wed Oct 28 00:00:00 2026"])
                writes = []
                def run(args):
                    if args[0:2] == ["tmux", "display-message"]:
                        return f"{pane}\t{tty}\t{pid}\n"
                    if args[:2] == ["ps", "-axo"]:
                        return f" {pid} {norm_tty} S+ /usr/bin/codex\n"
                    if args[:2] == ["ps", "-p"]:
                        return f"  {start}  \n"
                    if args[:2] == ["tmux", "set-option"]:
                        writes.append(list(args))
                        return ""
                    raise AssertionError(args)
                result = codex_bind.bind(pane, session, env={"TMUX": "sock,1,0"}, run=run)
                self.assertEqual(result, {
                    "pane": pane, "pid": int(pid), "start": start,
                    "session_id": raw_session.lower(),
                })
                self.assertEqual(len(writes), 4)
                self.assertEqual([w[-2] for w in writes], [
                    "@agent_adon_session_id", "@agent_adon_session_pid",
                    "@agent_adon_session_start", "@agent_adon_session_id",
                ])
                self.assertEqual(writes[0][-1], "")
                self.assertEqual(writes[-2][-1], start)
                self.assertEqual(writes[-1][-1], raw_session.lower())
                self.assertTrue(all(w[4] == pane for w in writes))


if __name__ == "__main__":
    unittest.main()

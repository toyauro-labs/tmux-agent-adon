"""Seeded property-based tests for the lamp CLI state machine and validation."""
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
LAMP = ROOT / "bin" / "lamp"
CASES = 500

FAKE_TMUX = r"""#!/bin/sh
state=${FAKE_TMUX_STATE:?}
cmd=${1:-}
shift || true
case "$cmd" in
list-panes)
    while IFS= read -r line; do
        printf '%s\n' "$line"
    done < "$state/panes"
    ;;
show-options)
    pane= key=
    while [ "$#" -gt 0 ]; do
        case "$1" in
        -p|-v) shift ;;
        -t) pane=$2; shift 2 ;;
        *) key=$1; shift ;;
        esac
    done
    dir="$state/pane_${pane#%}"
    file="$dir/${key#@}"
    [ -n "$pane" ] && [ -n "$key" ] && [ -f "$file" ] || exit 1
    IFS= read -r value < "$file" || :
    printf '%s' "$value"
    ;;
set-option)
    pane= key= value=
    while [ "$#" -gt 0 ]; do
        case "$1" in
        -p) shift ;;
        -t) pane=$2; shift 2 ;;
        *)
            if [ -z "$key" ]; then
                key=$1; shift
            else
                value=$1; shift; break
            fi ;;
        esac
    done
    [ -n "$pane" ] && [ -n "$key" ] || exit 1
    case "$value" in
    *';')
        prefix=${value%;}
        case "$prefix" in
        *\\) value=${prefix%\\}';' ;;
        *) value=$prefix ;;
        esac
        ;;
    esac
    dir="$state/pane_${pane#%}"
    printf '%s' "$value" > "$dir/${key#@}"
    ;;
*)
    exit 1 ;;
esac
"""

SAFE_CHARS = (
    list("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ")
    + list("!\"$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
    + ["é", "汉", "🚀", "微信", "·"]
)
CONTROLS = ["\n", "\t", "\r", "\x01", "\x1f", "\x7f", "\x0b", "\x0c"]
STATES = ["working", "waiting", "idle", "error", "unknown"]
FIELDS = ["state", "connected", "name", "detail", "updated"]


def random_safe_text(rng, max_len=20):
    if rng.random() < 0.08:
        return rng.choice(["0", "00", "-x", "--pane", "--help", ""])
    return "".join(rng.choice(SAFE_CHARS) for _ in range(rng.randrange(max_len + 1)))


def random_invalid_text(rng):
    mode = rng.randrange(3)
    if mode == 0:
        text = "".join(rng.choice(SAFE_CHARS) for _ in range(rng.randrange(10)))
        pos = rng.randrange(len(text) + 1)
        return text[:pos] + rng.choice(CONTROLS) + text[pos:]
    if mode == 1:
        text = "".join(rng.choice(SAFE_CHARS) for _ in range(rng.randrange(10)))
        pos = rng.randrange(len(text) + 1)
        return text[:pos] + "#" + text[pos:]
    return rng.choice([
        "a" * 513, "é" * 257, "汉" * 171, "🚀" * 129,
        "x" * 400 + "#" + "y" * 10, "ok\n", ("z" * 512) + "a",
    ])


def text_valid(value):
    return (
        "#" not in value
        and all(ord(c) >= 32 and ord(c) != 127 for c in value)
        and len(value.encode("utf-8")) <= 512
    )


class LampCliPbt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.bin = Path(cls.temp.name) / "bin"
        cls.bin.mkdir()
        fake = cls.bin / "tmux"
        fake.write_text(FAKE_TMUX)
        fake.chmod(0o755)

    def setUp(self):
        self.state = Path(tempfile.mkdtemp(dir=self.temp.name))
        self.addCleanup(shutil.rmtree, self.state, True)
        (self.state / "panes").write_text("%1\n%2\n")
        (self.state / "pane_1").mkdir()
        (self.state / "pane_2").mkdir()
        self.env = dict(
            os.environ,
            PATH=str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
            FAKE_TMUX_STATE=str(self.state),
            TMUX="fake,1,0",
            TMUX_PANE="%1",
        )

    def lamp(self, *args):
        return subprocess.run([str(LAMP), *args], env=self.env, text=True, capture_output=True)

    def get(self, pane, field):
        result = self.lamp("get", "--field", field, "--pane", pane)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.endswith("\n"), result.stdout)
        return result.stdout[:-1]

    def stored(self, pane, key):
        path = self.state / f"pane_{pane[1:]}" / key
        return path.read_text() if path.exists() else ""

    def assert_stored(self, pane, expected):
        state = self.stored(pane, "agent_adon_state") or "unknown"
        connected = self.stored(pane, "agent_adon_connected") or "0"
        self.assertEqual(state, expected["state"])
        self.assertEqual(connected, expected["connected"])
        self.assertEqual(self.stored(pane, "agent_adon_detail"), expected["detail"])
        self.assertEqual(self.stored(pane, "pane_name"), expected["name"])
        updated = self.stored(pane, "agent_adon_updated")
        if expected["updated_seen"]:
            self.assertTrue(updated.isdigit(), updated)
        else:
            self.assertEqual(updated, "")

    def test_state_machine_transitions_pbt(self):
        rng = random.Random(0xC0FFEE)
        panes = ["%1", "%2"]
        model = {
            pane: {"state": "unknown", "connected": "0", "name": "",
                   "detail": "", "updated_seen": False}
            for pane in panes
        }
        for case in range(CASES):
            pane = rng.choice(panes)
            expected = model[pane]
            kind = rng.choices(
                ["set", "connect", "disconnect", "get", "invalid"],
                weights=[45, 10, 10, 10, 25],
            )[0]

            if kind == "set":
                state = rng.choice(STATES)
                args = ["set", state, "--pane", pane]
                name_set = rng.random() < 0.5
                detail_set = rng.random() < 0.5
                name = detail = None
                if name_set:
                    name = random_safe_text(rng)
                    args += ["--name", name]
                if detail_set:
                    detail = random_safe_text(rng)
                    args += ["--detail", detail]
                result = self.lamp(*args)
                self.assertEqual(result.returncode, 0, (case, args, result.stderr))
                expected["state"] = state
                if state != "unknown":
                    expected["connected"] = "1"
                if name_set:
                    expected["name"] = name
                expected["detail"] = detail if detail_set else ""
                expected["updated_seen"] = True
                self.assert_stored(pane, expected)

            elif kind == "connect":
                result = self.lamp("connect", "--pane", pane)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected["connected"] = "1"
                self.assert_stored(pane, expected)

            elif kind == "disconnect":
                result = self.lamp("disconnect", "--pane", pane)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected["connected"] = "0"
                expected["state"] = "unknown"
                expected["detail"] = ""
                expected["updated_seen"] = True
                self.assert_stored(pane, expected)

            elif kind == "get":
                field = rng.choice(FIELDS)
                result = self.lamp("get", "--field", field, "--pane", pane)
                self.assertEqual(result.returncode, 0, result.stderr)
                value = result.stdout[:-1]
                if field == "updated":
                    if expected["updated_seen"]:
                        self.assertTrue(value.isdigit(), value)
                    else:
                        self.assertEqual(value, "")
                else:
                    self.assertEqual(value, expected[field], (case, field))

            else:
                args, valid_pane = self.invalid_operation(rng, pane)
                result = self.lamp(*args)
                self.assertNotEqual(result.returncode, 0, (case, args, result.stdout))
                target = valid_pane or pane
                self.assert_stored(target, model[target])

    def test_get_fields_pbt(self):
        rng = random.Random(0x6E74F1E1D)
        panes = ["%1", "%2"]
        for case in range(CASES):
            pane = rng.choice(panes)
            field = rng.choice(FIELDS)
            directory = self.state / f"pane_{pane[1:]}"
            directory.mkdir(parents=True, exist_ok=True)
            expected = {
                "state": rng.choice(STATES + ["", "bogus"]),
                "connected": rng.choice(["0", "1", "", "yes"]),
                "name": random_safe_text(rng),
                "detail": random_safe_text(rng),
                "updated": rng.choice(["", "123", "9999999999"]),
            }
            for key in ("state", "connected", "name", "detail", "updated"):
                if rng.random() < 0.8:
                    (directory / f"agent_adon_{key}").write_text(expected[key])
            option = "pane_name" if field == "name" else f"agent_adon_{field}"
            stored = self.stored(pane, option)
            if field == "state" and stored == "":
                actual = "unknown"
            elif field == "connected" and stored == "":
                actual = "0"
            else:
                actual = stored
            result = self.lamp("get", "--field", field, "--pane", pane)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout[:-1], actual, (case, field))

    def invalid_operation(self, rng, pane):
        kind = rng.choice(["state", "text", "field", "pane", "option"])
        if kind == "state":
            bad = rng.choice(["", "WORKING", "working ", "blocked", "ok", "idle\n"])
            return ["set", bad, "--pane", pane], pane
        if kind == "text":
            option = rng.choice(["--name", "--detail"])
            return ["set", "working", option, random_invalid_text(rng), "--pane", pane], pane
        if kind == "field":
            bad = rng.choice(["", "State", "pane_name", "bogus", "connected "])
            return ["get", "--field", bad, "--pane", pane], pane
        if kind == "pane":
            bad = rng.choice(["%999", "%x", "1", "%%1", "%1x", "%"])
            op = rng.choice([["get"], ["connect"], ["disconnect"], ["set", "working"]])
            return op + ["--pane", bad], pane
        choice = rng.randrange(5)
        if choice == 0:
            return ["connect", "--name", "x", "--pane", pane], pane
        if choice == 1:
            return ["get", "--name", "x", "--pane", pane], pane
        if choice == 2:
            return ["set", "working", "--bogus", "x", "--pane", pane], pane
        if choice == 3:
            return ["set", "working", "--pane"], pane
        return [], pane

    def test_text_validation_pbt(self):
        rng = random.Random(0x5EED1234)
        pane = "%1"
        baseline = self.lamp("set", "working", "--pane", pane, "--name", "base", "--detail", "base detail")
        self.assertEqual(baseline.returncode, 0, baseline.stderr)
        model = {"state": "working", "name": "base", "detail": "base detail"}

        for case in range(CASES):
            mode = rng.randrange(4)
            if mode == 0:
                candidate = random_safe_text(rng, 40)
            elif mode == 1:
                candidate = random_invalid_text(rng)
            elif mode == 2:
                candidate = rng.choice([
                    "a" * 511, "a" * 512, "a" * 513, "a" * 514,
                    "é" * 255, "é" * 256, "é" * 257,
                    "汉" * 170, "汉" * 171, "汉" * 172,
                    "🚀" * 127, "🚀" * 128, "🚀" * 129,
                ])
            else:
                candidate = "".join(rng.choice(SAFE_CHARS) for _ in range(rng.randrange(200)))
            field = rng.choice(["name", "detail"])
            result = self.lamp("set", "waiting", "--pane", pane, f"--{field}", candidate)
            valid = text_valid(candidate)
            if valid:
                self.assertEqual(result.returncode, 0, (case, field, len(candidate.encode()), result.stderr))
                model["state"] = "waiting"
                if field == "name":
                    model["name"] = candidate
                    model["detail"] = ""
                else:
                    model["detail"] = candidate
            else:
                self.assertNotEqual(result.returncode, 0, (case, field, repr(candidate[:40])))
            option = "pane_name" if field == "name" else "agent_adon_detail"
            self.assertEqual(self.stored(pane, option), model[field], (case, field))
            self.assertEqual(self.stored(pane, "agent_adon_state"), model["state"], (case, field))
            self.assertEqual(self.stored(pane, "agent_adon_detail"), model["detail"], (case, field))
            self.assertEqual(self.stored(pane, "pane_name"), model["name"], (case, field))
            if case % 25 == 0:
                self.assertEqual(self.get(pane, field), model[field], (case, field))
                self.assertEqual(self.get(pane, "state"), model["state"], (case, field))

    def test_fresh_connected_and_disconnect_clears_stale_detail(self):
        pane = "%1"
        self.assertEqual(self.get(pane, "connected"), "0")
        self.assertEqual(self.get(pane, "state"), "unknown")
        result = self.lamp("set", "working", "--pane", pane, "--name", "keep", "--detail", "old reason")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.lamp("disconnect", "--pane", pane)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.get(pane, "connected"), "0")
        self.assertEqual(self.get(pane, "state"), "unknown")
        self.assertEqual(self.get(pane, "detail"), "")
        self.assertEqual(self.get(pane, "name"), "keep")
        self.assertTrue(self.get(pane, "updated").isdigit())


class RealTmuxLampPbt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = "adon-lamp-pbt-" + uuid.uuid4().hex[:10]
        cls.tmux = ["tmux", "-L", server]
        subprocess.run(cls.tmux + ["-f", "/dev/null", "new-session", "-d", "-s", "test"], check=True)
        cls.pane = subprocess.check_output(
            cls.tmux + ["display-message", "-p", "#{pane_id}"], text=True
        ).strip()
        socket = subprocess.check_output(
            cls.tmux + ["display-message", "-p", "#{socket_path},#{pid},0"], text=True
        ).strip()
        cls.env = dict(os.environ, TMUX=socket, TMUX_PANE=cls.pane)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(cls.tmux + ["kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def run_lamp(self, *args):
        return subprocess.run([str(LAMP), *args], env=self.env, text=True, capture_output=True)

    def test_roundtrip_special_and_trailing_separator_text(self):
        values = [
            "0", ";", "foo;", "a\\;", "a\\\\;", ";foo", "foo;bar",
            " spaces ", "中文", "quote\"'\\", "-x", "--pane", "",
        ]
        for value in values:
            result = self.run_lamp(
                "set", "working", "--name", value, "--detail", value, "--pane", self.pane
            )
            self.assertEqual(result.returncode, 0, (value, result.stderr))
            name = self.run_lamp("get", "--field", "name", "--pane", self.pane)
            detail = self.run_lamp("get", "--field", "detail", "--pane", self.pane)
            self.assertEqual(name.stdout[:-1], value)
            self.assertEqual(detail.stdout[:-1], value)

    def test_fresh_connected_and_disconnect_clear_detail(self):
        fresh = self.run_lamp("get", "--field", "connected", "--pane", self.pane)
        self.assertEqual(fresh.stdout.strip(), "0")
        self.run_lamp("set", "error", "--pane", self.pane, "--detail", "stale reason")
        self.run_lamp("disconnect", "--pane", self.pane)
        self.assertEqual(self.run_lamp("get", "--field", "state", "--pane", self.pane).stdout.strip(), "unknown")
        self.assertEqual(self.run_lamp("get", "--field", "connected", "--pane", self.pane).stdout.strip(), "0")
        self.assertEqual(self.run_lamp("get", "--field", "detail", "--pane", self.pane).stdout[:-1], "")


if __name__ == "__main__":
    unittest.main()

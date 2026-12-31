"""Seeded property-based rendering tests against an isolated real tmux server."""
import os
from pathlib import Path
import random
import re
import subprocess
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
CASES = 500
STATES = ["working", "waiting", "error", "idle", "unknown", "bogus", ""]
LIGHTS = [("working", "G"), ("waiting", "Y"), ("error", "R"), ("idle", "I")]
SAFE_CHARS = (
    list("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ")
    + list("!\"$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
    + ["é", "汉", "🚀", "微信", "·"]
)


def random_text(rng, max_len=20):
    if rng.random() < 0.08:
        return rng.choice(["0", "00", "-x", "--pane", "", "false", "no"])
    return "".join(rng.choice(SAFE_CHARS) for _ in range(rng.randrange(max_len + 1)))


class PluginFormatPbt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = "adon-plugin-pbt-" + uuid.uuid4().hex[:12]
        cls.tmux = ["tmux", "-L", cls.server]
        subprocess.run(
            cls.tmux + ["-f", "/dev/null", "new-session", "-d", "-s", "test", "-x", "120", "-y", "24"],
            check=True,
        )
        cls.pane = subprocess.check_output(
            cls.tmux + ["display-message", "-p", "#{pane_id}"], text=True
        ).strip()
        socket = subprocess.check_output(
            cls.tmux + ["display-message", "-p", "#{socket_path},#{pid},0"], text=True
        ).strip()
        cls.env = dict(os.environ, TMUX=socket, TMUX_PANE=cls.pane)
        subprocess.run([str(ROOT / "agent-adon.tmux")], env=cls.env, check=True)
        subprocess.run(
            cls.tmux + ["select-pane", "-t", cls.pane, "-T", "fallback title"], check=True
        )
        controls = subprocess.check_output(
            cls.tmux + ["show-options", "-g", "-v", "@agent_adon_controls_available"], text=True
        ).strip()
        cls.button_suffix = " +" if controls == "1" else ""
        cls.title = subprocess.check_output(
            cls.tmux + ["display-message", "-p", "-t", cls.pane, "#{pane_title}"], text=True
        ).strip()

    @classmethod
    def tearDownClass(cls):
        subprocess.run(cls.tmux + ["kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def render(self, connected, state, name, detail):
        def option_text(value):
            return value[:-1] + "\\;" if value.endswith(";") else value
        args = self.tmux + ["set-option", "-p", "-t", self.pane, "@agent_adon_connected", connected, ";",
                            "set-option", "-p", "-t", self.pane, "@agent_adon_state", state, ";",
                            "set-option", "-p", "-t", self.pane, "@pane_name", option_text(name), ";",
                            "set-option", "-p", "-t", self.pane, "@agent_adon_detail", option_text(detail)]
        subprocess.run(args, check=True, capture_output=True, text=True)
        return subprocess.check_output(
            self.tmux + ["display-message", "-p", "-t", self.pane,
                         "#{E:@agent_adon_ascii_label_format}"],
            text=True,
        )

    def expected_plain(self, connected, state, name, detail):
        left = name if name != "" else self.title
        if detail != "":
            left += " · " + detail
        lights = []
        for marker, letter in LIGHTS:
            lights.append(letter if connected == "1" and state == marker else letter.lower())
        return left + " ".join(lights) + self.button_suffix

    def test_ascii_label_render_pbt(self):
        rng = random.Random(0x7011A)
        for case in range(CASES):
            connected = rng.choice(["0", "1", "1", "", "yes", "01", "10"])
            state = rng.choice(STATES)
            name = random_text(rng)
            detail = random_text(rng)
            displayed = self.render(connected, state, name, detail)
            plain = re.sub(r"#\[[^]]*\]", "", displayed)
            if plain.endswith("\n"):
                plain = plain[:-1]
            self.assertEqual(
                plain,
                self.expected_plain(connected, state, name, detail),
                (case, connected, state, name, detail, displayed),
            )

    def test_zero_name_and_detail_are_visible(self):
        displayed = self.render("0", "unknown", "0", "0")
        plain = re.sub(r"#\[[^]]*\]", "", displayed).rstrip("\n")
        self.assertEqual(plain, self.expected_plain("0", "unknown", "0", "0"))
        self.assertIn("0 · 0", plain)


if __name__ == "__main__":
    unittest.main()

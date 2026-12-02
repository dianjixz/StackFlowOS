"""The assistant's step budget must be visible and editable in the console.

2026-12-02 operator report: "助手总是说已经用满了 6 步……MAX_CHAT_STEPS 这个值在
web 上应该能设置的，但是我没有在 web 上看到".  The knob
(``operator.max_tool_steps``) existed in the config, but no pane rendered it, so
the only way to change it was editing config.json.

These guards are textual, in the style of the other frontend tests: the Python
suite never runs the React tree.  They pin that the pane exists, is reachable
from the settings tabs, writes through ``PATCH /api/config`` and that every
string it shows is translated in both dictionaries.
"""

from __future__ import annotations

import unittest

from tests._frontend import (KEYS_DIR, SCREENS, dictionary_module_keys,
                             merged_keys, read)

SETTINGS = SCREENS / "settings"


class OperatorSettingsPaneTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pane = read(SETTINGS / "OperatorPane.tsx")
        cls.index = read(SETTINGS / "index.tsx")
        cls.keys = read(KEYS_DIR / "settings.ts")
        cls.chat_py = (SCREENS.parent.parent.parent
                       / "stackflowos" / "session" / "chat.py").read_text("utf-8")

    def test_the_pane_edits_the_loop_budget(self) -> None:
        self.assertIn("max_tool_steps", self.pane)
        self.assertIn("settings.operator.max_steps", self.pane)
        # The write path is the same one every other pane uses, so the value is
        # validated by the config layer, not by the UI.
        self.assertIn("submitConfigPatch", self.pane)
        self.assertIn("operator: patch", self.pane)

    def test_the_pane_is_reachable_from_the_settings_tabs(self) -> None:
        self.assertIn("'operator'", self.index)
        self.assertIn("<OperatorPane />", self.index)
        self.assertIn("settings.tab.operator", self.index)

    def test_shell_allowlist_and_timeout_are_editable_too(self) -> None:
        for marker in ("shell_commands", "shell_timeout_s", "allow_shell", "sandbox"):
            self.assertIn(marker, self.pane, f"pane lost {marker}")

    def test_every_string_the_pane_uses_is_translated(self) -> None:
        zh_keys, en_keys = dictionary_module_keys(KEYS_DIR / "settings.ts")
        everything = merged_keys()
        used = [line for line in self.pane.splitlines()
                if "settings.operator." in line or "common.save" in line]
        self.assertTrue(used)
        for line in used:
            for key in self._keys_in(line):
                self.assertIn(key, everything, f"{key} is not translated at all")
                if key.startswith("settings.operator."):
                    # Our own pane's strings must exist in both languages.
                    self.assertIn(key, zh_keys, f"{key} missing from zh")
                    self.assertIn(key, en_keys, f"{key} missing from en")

    def test_both_dictionaries_define_the_new_tab(self) -> None:
        self.assertEqual(self.keys.count("'settings.tab.operator'"), 2)

    def test_step_limit_message_names_the_knob(self) -> None:
        # When the budget runs out the operator must learn how to raise it.
        self.assertIn("operator.max_tool_steps", self.chat_py)

    @staticmethod
    def _keys_in(line: str) -> list[str]:
        out, rest = [], line
        while "settings.operator." in rest or "common.save" in rest:
            positions = [index for index in (
                rest.find("settings.operator."), rest.find("common.save")) if index >= 0]
            start = min(positions)
            quote = rest[start - 1]
            end = rest.find(quote, start)
            if end < 0:
                break
            out.append(rest[start:end])
            rest = rest[end + 1:]
        return out


if __name__ == "__main__":
    unittest.main()

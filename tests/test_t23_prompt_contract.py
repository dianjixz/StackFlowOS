"""t-23 R1/R4: the shell-composition contract must stay in prompts and specs.

The operator layer rejects ``|``, ``&&``, ``;``, ``>``, ``<``, backticks and
``$()`` with BAD_REQUEST.  These assertions keep the tool description and the
coder/tester/lead prompts from silently losing the prohibition or the
equivalent replacements, which is how workers ended up waiting on approvals
for commands that could never run.
"""

from __future__ import annotations

import unittest

from stackflowos.agents.tools import TOOLS
from stackflowos.ai.prompts import role_prompt, tool_call_protocol


class ShellContractTests(unittest.TestCase):
    def test_shell_exec_spec_forbids_control_operators(self) -> None:
        description = TOOLS["shell.exec"].description
        for token in ("一次只允许一条简单命令", "禁止", "|", "&&", ";", ">",
                      "<", "反引号", "$()", "BAD_REQUEST"):
            with self.subTest(token=token):
                self.assertIn(token, description)
        # The equivalent replacements must name the real dotted tools.
        for token in ("多步", "fs.read", "offset", "max_bytes", "fs.list",
                      "cat"):
            with self.subTest(token=token):
                self.assertIn(token, description)

    def test_coder_and_tester_prompts_carry_the_shell_contract(self) -> None:
        for role in ("coder", "tester"):
            with self.subTest(role=role):
                prompt = role_prompt(role)
                self.assertIn("一次只允许一条简单命令", prompt)
                for token in ("|", "&&", ";", ">", "<", "反引号", "$()"):
                    self.assertIn(token, prompt)
                # Three equivalent replacements from review/t-23-review.md.
                self.assertIn("grep", prompt)
                self.assertIn("offset/max_bytes", prompt)
                self.assertIn("cat a && cat b", prompt)
                self.assertIn("两次 fs.read", prompt)
                self.assertIn("ls | wc -l", prompt)
                self.assertIn("fs.list", prompt)
                self.assertIn("工具名带点号", prompt)
                # Prompt budget guard (tests/test_llm.py enforces <1200).
                self.assertLess(len(prompt), 1200)

    def test_lead_prompt_has_dotted_names_and_blocked_repost_flow(self) -> None:
        prompt = role_prompt("lead")
        self.assertIn("工具名一律带点号", prompt)
        self.assertIn("blocked", prompt)
        self.assertIn("task.update", prompt)
        self.assertIn('"status":"todo"', prompt)
        self.assertIn("释放认领", prompt)
        self.assertIn("agent.spawn", prompt)
        self.assertLess(len(prompt), 1200)

    def test_task_update_spec_mentions_claim_release(self) -> None:
        description = TOOLS["task.update"].description
        self.assertIn("status=todo", description)
        self.assertIn("释放认领", description)
        self.assertIn("assignee", description)

    def test_json_protocol_keeps_dotted_tool_names(self) -> None:
        protocol = tool_call_protocol("coder")
        self.assertIn("带点号", protocol)
        self.assertIn("fs.read", protocol)
        self.assertIn("shell.exec", protocol)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

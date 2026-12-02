"""A tool message without its ``tool_calls`` parent is a 400, not a warning.

2026-12-02 operator report: the assistant died with
``LLM HTTP 400: Messages with role 'tool' must be a response to a preceding
message with 'tool_calls'``.  The hub log shows it happened right after
``context trimmed ... 82653 -> 63239 tokens``: dropping messages from the front
cut an assistant ``tool_calls`` / ``tool`` pair in half.

Two guards are pinned here: trimming removes whole groups, and every provider
call sanitises the sequence before it goes on the wire.
"""

from __future__ import annotations

import unittest

from stackflowos.ai.context import sanitize_tool_sequence, trim_messages
from stackflowos.ai.providers import OpenAICompatibleProvider


def assistant_call(*ids: str) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": call_id, "type": "function",
             "function": {"name": "unit_list", "arguments": "{}"}}
            for call_id in ids
        ],
    }


def tool_result(call_id: str, text: str = "ok") -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": text}


class SanitizeToolSequenceTests(unittest.TestCase):
    def test_a_valid_pair_survives(self) -> None:
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "u"},
                    assistant_call("c1"), tool_result("c1"),
                    {"role": "assistant", "content": "done"}]
        out, dropped = sanitize_tool_sequence(messages)
        self.assertEqual(dropped, 0)
        self.assertEqual([m["role"] for m in out],
                         ["system", "user", "assistant", "tool", "assistant"])

    def test_an_orphan_tool_message_is_dropped(self) -> None:
        messages = [{"role": "system", "content": "s"},
                    tool_result("ghost"),
                    {"role": "user", "content": "u"}]
        out, dropped = sanitize_tool_sequence(messages)
        self.assertEqual(dropped, 1)
        self.assertEqual([m["role"] for m in out], ["system", "user"])

    def test_a_call_without_its_response_is_dropped(self) -> None:
        messages = [{"role": "system", "content": "s"},
                    assistant_call("c1", "c2"), tool_result("c1"),
                    {"role": "user", "content": "u"}]
        out, dropped = sanitize_tool_sequence(messages)
        self.assertEqual(dropped, 1)
        self.assertEqual(out[1]["tool_calls"][0]["id"], "c1")

    def test_a_trailing_call_without_response_is_dropped(self) -> None:
        messages = [{"role": "user", "content": "u"}, assistant_call("c9")]
        out, dropped = sanitize_tool_sequence(messages)
        self.assertEqual(dropped, 1)
        self.assertNotIn("tool_calls", out[-1])

    def test_inputs_are_not_mutated(self) -> None:
        messages = [{"role": "user", "content": "u"},
                    assistant_call("c1"), tool_result("c1")]
        before = repr(messages)
        sanitize_tool_sequence(messages)
        self.assertEqual(repr(messages), before)


class TrimKeepsGroupsTests(unittest.TestCase):
    def test_trimming_never_leaves_an_orphan_tool(self) -> None:
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "u" * 4000},
                    assistant_call("c1"), tool_result("c1", "r" * 4000),
                    {"role": "user", "content": "newest"}]
        result = trim_messages(messages, 700, reserve_tokens=0)
        self.assertGreater(result.dropped, 0)
        _out, orphans = sanitize_tool_sequence(result.messages)
        self.assertEqual(orphans, 0, "trim cut a tool group in half")
        self.assertEqual(result.messages[-1]["content"], "newest")

    def test_a_leading_orphan_group_is_removed_without_spinning(self) -> None:
        messages = [{"role": "system", "content": "s"},
                    tool_result("ghost", "r" * 3000),
                    {"role": "user", "content": "u" * 3000},
                    {"role": "user", "content": "newest"}]
        result = trim_messages(messages, 600, reserve_tokens=0)
        self.assertGreater(result.dropped, 0)
        self.assertEqual(sanitize_tool_sequence(result.messages)[1], 0)

    def test_multi_call_groups_are_removed_whole(self) -> None:
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "u" * 2000},
                    assistant_call("c1", "c2"),
                    tool_result("c1", "a" * 500), tool_result("c2", "b" * 500),
                    {"role": "user", "content": "newest"}]
        result = trim_messages(messages, 700, reserve_tokens=0)
        self.assertEqual(sanitize_tool_sequence(result.messages)[1], 0)


class ProviderBoundaryTests(unittest.TestCase):
    """The sanitiser is applied where every provider request is prepared."""

    def setUp(self) -> None:
        self.provider = OpenAICompatibleProvider(base_url="http://127.0.0.1:9/v1",
                                                 model="m", api_key="k")

    def test_prepare_drops_dangling_tool_messages(self) -> None:
        prepared, _estimate = self.provider._prepare(
            [{"role": "system", "content": "s"},
             tool_result("ghost"),
             {"role": "user", "content": "u"}], None)
        self.assertEqual([m["role"] for m in prepared], ["system", "user"])

    def test_prepare_keeps_a_complete_pair(self) -> None:
        prepared, _estimate = self.provider._prepare(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
             assistant_call("c1"), tool_result("c1"),
             {"role": "user", "content": "next"}], None)
        self.assertEqual([m["role"] for m in prepared],
                         ["system", "user", "assistant", "tool", "user"])


if __name__ == "__main__":
    unittest.main()

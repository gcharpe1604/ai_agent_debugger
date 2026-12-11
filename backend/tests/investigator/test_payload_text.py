"""Escaped payload text: the model reads the characters, and what it copies is found by the ledger."""

import json
import unittest

from agent_debugger_api.investigator import anthropic_messages, bedrock_converse
from agent_debugger_api.investigator.payload_text import readable_payload
from agent_debugger_api.investigator.provider import Message, ToolResultBlock
from agent_debugger_api.investigator.tools import run_tool
from tests.investigator.factories import ROOT, captured, sid, span
from tests.investigator.test_ledger import context

VALUE = {"message": "pay · attempt 1 🚀 failed", "note": "naïve"}
STORED = json.dumps(VALUE, ensure_ascii=True, separators=(",", ":"))  # as the SDK stores it
QUOTE = "pay · attempt 1 🚀 failed"


class ReadablePayloadTests(unittest.TestCase):
    def test_printable_non_ascii_is_decoded_and_the_json_value_is_the_same(self):
        self.assertIn("\\u00b7", STORED)
        self.assertIn("\\ud83d\\ude80", STORED)
        shown = readable_payload(STORED)
        self.assertEqual(shown, json.dumps(VALUE, ensure_ascii=False, separators=(",", ":")))
        self.assertEqual(json.loads(shown), VALUE)

    def test_what_is_left_as_stored(self):
        for name, text in {
            "no escape": '{"a": 1}',
            "ASCII and control": r'"\u0041\u0000\n"',
            "lone surrogate": r'"\ud83d x"',
            "invisible": r'"\u200b\u202e\u0085"',
            "escaped backslash": r'"C:\\u00b7"',
            "not JSON": r"cut \u00b7 text",
        }.items():
            with self.subTest(name):
                self.assertEqual(readable_payload(text), text)

    def test_any_json_string_keeps_its_value(self):
        for value in ("\\·", "\\\\·", '"·"', "\ud83d·", "🚀🚀", "\\u00b7", "a\n·"):
            with self.subTest(value=ascii(value)):
                self.assertEqual(json.loads(readable_payload(json.dumps(value))), value)


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self.ctx = context(span(ROOT, operation_type="run", **captured(output=STORED)))

    def get(self, **args):
        result = run_tool(self.ctx, "get_span", {"span_id": sid(ROOT), "fields": ["output"], "offset": None, **args})
        return result, result.content["versions"][0]["output_payload"]

    def found(self, quote):
        return self.ctx.ledger.quote_found(sid(ROOT), "output_payload", quote)

    def test_a_quote_copied_from_get_span_is_found_and_the_escaped_form_is_not(self):
        result, payload = self.get()
        self.assertIn(QUOTE, payload["untrusted_payload"])
        self.assertIn(QUOTE, result.to_json())
        self.assertEqual(payload["full_length"], len(payload["untrusted_payload"]))
        self.assertTrue(self.found(QUOTE))
        self.assertFalse(self.found("pay \\u00b7"))

    def test_both_adapters_send_the_characters(self):
        result, _ = self.get()
        messages = [Message("user", (ToolResultBlock("t1", result.content),))]
        (block,) = anthropic_messages.api_messages(messages)[0]["content"]
        self.assertIn(QUOTE, block["content"])
        self.assertNotIn("\\u", block["content"])
        (block,) = [b for b in bedrock_converse.converse_messages(messages)[0]["content"] if "toolResult" in b]
        sent = block["toolResult"]["content"][0]["json"]["versions"][0]["output_payload"]["untrusted_payload"]
        self.assertIn(QUOTE, sent)

    def test_search_finds_the_characters_at_get_spans_offsets(self):
        result = run_tool(self.ctx, "search_trace", {"text": "· attempt 1 🚀", "cursor": None})
        (match,) = result.content["matches"]
        self.assertTrue(self.found("· attempt 1 🚀"))
        _, payload = self.get()
        start = match["match_offset"]
        self.assertTrue(payload["untrusted_payload"][start:].startswith("· attempt 1 🚀"))


if __name__ == "__main__":
    unittest.main()

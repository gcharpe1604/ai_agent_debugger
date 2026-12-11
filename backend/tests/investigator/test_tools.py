"""Investigator tools: schemas, handlers, error hints, result cap and dedup (`investigator-agent.md` §5)."""

import json
import random
import unittest

from agent_debugger_api.investigator import tools
from agent_debugger_api.investigator.ledger import Ledger
from agent_debugger_api.investigator.tools import (
    MAX_RESULT_CHARS,
    PAYLOAD_SLICE_CHARS,
    SPAN_FIELDS,
    TOOLS,
    UNKNOWN_SPAN,
    ToolContext,
    ToolResult,
    run_tool,
)
from agent_debugger_api.investigator.trace_index import LIST_PAGE_SIZE, SEARCH_PAGE_SIZE, TraceIndex
from tests.investigator.factories import (
    AGENT,
    ORDER,
    ORDER_OUTPUT,
    PLAN,
    PLAN_OUTPUT,
    RESERVE,
    RESERVE_INPUT,
    ROOT,
    captured,
    error_span,
    failed_tool_trace,
    read,
    sid,
    span,
)
from tests.investigator.synthetic import FAULT_DESCRIPTION, reordered, synthetic_trace

MISSING = "f" * 16
EVERYTHING = {"operation_type": None, "status": None, "name_contains": None, "cursor": None}
SIZE_KEYWORDS = {
    "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minItems", "maxItems", "minProperties", "maxProperties", "pattern", "multipleOf", "format",
}  # fmt: skip


def context(*records) -> ToolContext:
    return ToolContext(TraceIndex.from_trace(read(*records)), Ledger())


def tool_03() -> ToolContext:
    return context(*failed_tool_trace())


def ok(test, ctx, name, **args) -> dict:
    result = run_tool(ctx, name, args)
    test.assertFalse(result.is_error, result.content)
    test.assertLessEqual(len(result.to_json()), MAX_RESULT_CHARS)
    return result.content


def hint(test, ctx, name, args) -> str:
    result = run_tool(ctx, name, args)
    test.assertTrue(result.is_error, result.content)
    test.assertEqual(list(result.content), ["error"])
    test.assertNotIn("\n", result.content["error"])
    return result.content["error"]


def get_span(test, ctx, number, *fields, offset=None) -> dict:
    return ok(test, ctx, "get_span", span_id=sid(number), fields=list(fields), offset=offset)


def nodes(schema):
    """Every schema node under `schema`, itself included."""
    if isinstance(schema, dict):
        yield schema
        for value in schema.values():
            yield from nodes(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from nodes(value)


class SchemaTests(unittest.TestCase):
    def test_the_five_tools(self):
        self.assertEqual(
            [tool.name for tool in TOOLS], ["list_spans", "get_span", "get_path", "get_children", "search_trace"]
        )
        self.assertEqual(set(tools._HANDLERS), {tool.name for tool in TOOLS})

    def test_every_object_lists_all_its_properties_as_required_and_allows_no_others(self):
        for tool in TOOLS:
            objects = [node for node in nodes(tool.input_schema) if node.get("type") == "object"]
            self.assertTrue(objects)
            self.assertEqual(tool.input_schema["type"], "object")
            for node in objects:
                with self.subTest(tool=tool.name):
                    self.assertEqual(node["required"], list(node["properties"]))
                    self.assertIs(node["additionalProperties"], False)

    def test_no_length_or_range_keywords(self):
        for tool in TOOLS:
            for node in nodes(tool.input_schema):
                self.assertEqual(SIZE_KEYWORDS & set(node), set(), tool.name)

    def test_optional_arguments_are_nullable_and_the_rest_are_not(self):
        nullable = {
            (tool.name, name)
            for tool in TOOLS
            for name, schema in tool.input_schema["properties"].items()
            if {"type": "null"} in schema.get("anyOf", ())
        }
        self.assertEqual(
            nullable,
            {
                ("list_spans", "operation_type"), ("list_spans", "status"), ("list_spans", "name_contains"),
                ("list_spans", "cursor"), ("get_span", "offset"), ("get_children", "cursor"),
                ("search_trace", "cursor"),
            },
        )  # fmt: skip

    def test_schema_and_validation_model_name_the_same_arguments(self):
        for tool in TOOLS:
            model, _ = tools._HANDLERS[tool.name]
            self.assertEqual(list(tool.input_schema["properties"]), list(model.model_fields), tool.name)
            self.assertTrue(all(field.is_required() for field in model.model_fields.values()), tool.name)

    def test_project_and_trace_are_never_arguments(self):
        for tool in TOOLS:
            names = {name for node in nodes(tool.input_schema) for name in node.get("properties", {})}
            self.assertEqual(names & {"project_id", "trace_id"}, set(), tool.name)
            self.assertTrue(run_tool(tool_03(), tool.name, {"trace_id": "0" * 32}).is_error)

    def test_enums_match_the_contract(self):
        properties = TOOLS[0].input_schema["properties"]
        self.assertEqual(
            properties["operation_type"]["anyOf"][0]["enum"],
            ["run", "agent", "model", "retrieval", "tool", "api", "state", "custom"],
        )
        self.assertEqual(properties["status"]["anyOf"][0]["enum"], ["OK", "ERROR", "UNSET"])
        self.assertEqual(TOOLS[1].input_schema["properties"]["fields"]["items"]["enum"], list(SPAN_FIELDS))

    def test_descriptions_say_when_to_use_the_tool_give_an_example_and_explain_the_result(self):
        for tool in TOOLS:
            with self.subTest(tool=tool.name):
                self.assertIn("Use it", tool.description)
                self.assertIn("Result:", tool.description)
                (example,) = [line for line in tool.description.splitlines() if line.startswith("Example: ")]
                arguments = json.loads(example.removeprefix("Example: "))
                self.assertEqual(list(arguments), list(tool.input_schema["properties"]))
                # The example is a valid call: it fails only because its span is not in this trace.
                result = run_tool(tool_03(), tool.name, arguments)
                if result.is_error:
                    self.assertEqual(result.content, {"error": UNKNOWN_SPAN})


class Tool03Tests(unittest.TestCase):
    """Every tool on TOOL-03's shape: root (ERROR) > agent > plan, order, reserve (ERROR)."""

    def row(self, number, parent, operation_type, name, status, attempt, duration):
        return {
            "span_id": sid(number),
            "parent_span_id": None if parent is None else sid(parent),
            "operation_type": operation_type,
            "span_name": name,
            "status": status,
            "attempt": attempt,
            "retry_of_span_id": None,
            "duration_ms": duration,
        }

    def test_list_spans(self):
        ctx = tool_03()
        content = ok(self, ctx, "list_spans", **EVERYTHING)
        self.assertEqual(
            content,
            {
                "rows": [
                    self.row(ROOT, None, "run", "span-1", "ERROR", None, 50.0),
                    self.row(AGENT, ROOT, "agent", "span-2", "OK", None, 40.0),
                    self.row(PLAN, AGENT, "custom", "controlled.plan", "OK", None, 1.0),
                    self.row(ORDER, AGENT, "tool", "span-4", "OK", 1, 1.0),
                    self.row(RESERVE, AGENT, "tool", "span-5", "ERROR", 1, 1.0),
                ],
                "total": 5,
                "next_cursor": None,
                "truncated": False,
            },
        )
        failed = ok(self, ctx, "list_spans", **{**EVERYTHING, "operation_type": "tool", "status": "ERROR"})
        self.assertEqual([row["span_id"] for row in failed["rows"]], [sid(RESERVE)])
        named = ok(self, ctx, "list_spans", **{**EVERYTHING, "name_contains": "CONTROLLED"})
        self.assertEqual([row["span_id"] for row in named["rows"]], [sid(PLAN)])
        self.assertEqual(ok(self, ctx, "list_spans", **{**EVERYTHING, "status": "UNSET"})["rows"], [])

    def test_get_span_status_and_payloads(self):
        content = get_span(self, tool_03(), RESERVE, "status", "input", "output", "error")
        (version,) = content.pop("versions")
        self.assertEqual(
            content,
            {
                "span_id": sid(RESERVE),
                "parent_span_id": sid(AGENT),
                "retry_of_span_id": None,
                "operation_type": "tool",
                "span_name": "span-5",
                "conflicted": False,
                "versions_total": 1,
                "truncated": False,
            },
        )
        self.assertIsNone(version["content_hash"])
        self.assertEqual(
            version["status"],
            {
                "status_code": "ERROR",
                "status_description": "",
                "error_type": "ToolError",
                "attempt": 1,
                "retry_of_span_id": None,
            },
        )
        self.assertEqual(
            version["input_payload"],
            {
                "state": "captured",
                "untrusted_payload": RESERVE_INPUT,
                "full_length": len(RESERVE_INPUT),
                "offset": 0,
                "next_offset": None,
            },
        )
        self.assertEqual(
            version["output_payload"],
            {"state": "unavailable", "untrusted_payload": None, "full_length": 0, "offset": 0, "next_offset": None},
        )
        self.assertEqual(json.loads(version["error_payload"]["untrusted_payload"])["type"], "ToolError")
        self.assertEqual(set(version), {"content_hash", "status", "input_payload", "output_payload", "error_payload"})

    def test_get_span_attributes_and_events(self):
        (version,) = get_span(self, tool_03(), RESERVE, "events", "attributes")["versions"]
        self.assertEqual(version["attributes"], {"debugger.attempt": "1", "debugger.step": "reserve"})
        self.assertEqual(version["attributes_total"], 2)
        self.assertEqual(
            version["events"],
            [
                {
                    "event_index": 0,
                    "name": "exception",
                    "attributes": {"exception.message": "ToolError during span-5", "exception.type": "ToolError"},
                }
            ],
        )
        self.assertEqual(version["events_total"], 1)
        self.assertNotIn("status", version)
        self.assertNotIn("input_payload", version)

    def test_payload_text_is_only_under_untrusted_payload(self):
        ctx = tool_03()
        for number, text in ((PLAN, PLAN_OUTPUT), (ORDER, ORDER_OUTPUT)):
            content = get_span(self, ctx, number, *SPAN_FIELDS)
            (version,) = content["versions"]
            self.assertEqual(version["output_payload"]["untrusted_payload"], text)
            version["output_payload"]["untrusted_payload"] = None
            self.assertNotIn(text[5:25], json.dumps(content))

    def test_get_path(self):
        content = ok(self, tool_03(), "get_path", span_id=sid(RESERVE))
        self.assertEqual(
            content,
            {
                "span_id": sid(RESERVE),
                "rows": [
                    {"span_id": sid(ROOT), "operation_type": "run", "span_name": "span-1", "status": "ERROR"},
                    {"span_id": sid(AGENT), "operation_type": "agent", "span_name": "span-2", "status": "OK"},
                    {"span_id": sid(RESERVE), "operation_type": "tool", "span_name": "span-5", "status": "ERROR"},
                ],
                "omitted_ancestors": 0,
                "truncated": False,
            },
        )
        self.assertEqual([row["span_id"] for row in ok(self, tool_03(), "get_path", span_id=sid(ROOT))["rows"]], [sid(ROOT)])

    def test_get_children(self):
        ctx = tool_03()
        content = ok(self, ctx, "get_children", span_id=sid(AGENT), cursor=None)
        self.assertEqual([row["span_id"] for row in content["rows"]], [sid(PLAN), sid(ORDER), sid(RESERVE)])
        self.assertEqual(content["rows"][2], self.row(RESERVE, AGENT, "tool", "span-5", "ERROR", 1, 1.0))
        self.assertEqual((content["total"], content["next_cursor"], content["truncated"]), (3, None, False))
        leaf = ok(self, ctx, "get_children", span_id=sid(RESERVE), cursor=None)
        self.assertEqual((leaf["rows"], leaf["total"], leaf["next_cursor"]), ([], 0, None))

    def test_search_trace(self):
        content = ok(self, tool_03(), "search_trace", text="Quantity", cursor=None)
        self.assertEqual(
            content,
            {
                "matches": [
                    {
                        "span_id": sid(PLAN),
                        "content_hash": None,
                        "field": "output_payload",
                        "match_offset": PLAN_OUTPUT.index("quantity"),
                        "snippet_offset": 0,
                        "snippet": PLAN_OUTPUT,
                    },
                    {
                        "span_id": sid(ORDER),
                        "content_hash": None,
                        "field": "output_payload",
                        "match_offset": ORDER_OUTPUT.index("quantity"),
                        "snippet_offset": 0,
                        "snippet": ORDER_OUTPUT,
                    },
                    {
                        "span_id": sid(RESERVE),
                        "content_hash": None,
                        "field": "input_payload",
                        "match_offset": RESERVE_INPUT.index("quantity"),
                        "snippet_offset": 0,
                        "snippet": RESERVE_INPUT,
                    },
                ],
                "next_cursor": None,
                "truncated": False,
            },
        )
        none = ok(self, tool_03(), "search_trace", text="no such text", cursor=None)
        self.assertEqual((none["matches"], none["next_cursor"]), ([], None))

    def test_search_text_is_plain_text_not_a_pattern(self):
        ctx = context(span(ROOT, operation_type="run", **captured(output="cost (USD): 1.50 [a-z]+ .*")))
        self.assertEqual(len(ok(self, ctx, "search_trace", text="[a-z]+", cursor=None)["matches"]), 1)
        self.assertEqual(len(ok(self, ctx, "search_trace", text="(USD)", cursor=None)["matches"]), 1)
        self.assertEqual(ok(self, ctx, "search_trace", text="c.st", cursor=None)["matches"], [])
        self.assertEqual(ok(self, ctx, "search_trace", text="1.*0", cursor=None)["matches"], [])

    def test_results_are_json_with_sorted_keys(self):
        ctx = tool_03()
        for result in (
            run_tool(ctx, "list_spans", EVERYTHING),
            run_tool(ctx, "get_span", {"span_id": sid(RESERVE), "fields": list(SPAN_FIELDS), "offset": None}),
            run_tool(ctx, "search_trace", {"text": "quantity", "cursor": None}),
            run_tool(ctx, "get_span", {"span_id": MISSING, "fields": ["status"], "offset": None}),
        ):
            text = result.to_json()
            self.assertEqual(text, json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"), ensure_ascii=False))
            self.assertEqual(json.loads(text), result.content)

    def test_the_same_spans_in_another_stored_order_give_the_same_results(self):
        trace = read(*failed_tool_trace())
        calls = [
            ("list_spans", EVERYTHING),
            ("get_span", {"span_id": sid(RESERVE), "fields": list(SPAN_FIELDS), "offset": None}),
            ("get_path", {"span_id": sid(RESERVE)}),
            ("get_children", {"span_id": sid(AGENT), "cursor": None}),
            ("search_trace", {"text": "quantity", "cursor": None}),
        ]
        outputs = set()
        for seed in (None, 1, 2, 3):
            ctx = ToolContext(TraceIndex.from_trace(trace if seed is None else reordered(trace, seed)), Ledger())
            outputs.add(tuple(run_tool(ctx, name, args).to_json() for name, args in calls))
        self.assertEqual(len(outputs), 1)


class SyntheticTests(unittest.TestCase):
    """Every tool on a generated tree of 600 spans with one fault at depth 5."""

    @classmethod
    def setUpClass(cls):
        cls.synthetic = synthetic_trace(600, seed=7, fault_depth=5)
        cls.index = TraceIndex.from_trace(cls.synthetic.trace)

    def ctx(self) -> ToolContext:
        return ToolContext(self.index, Ledger())

    def pages(self, ctx, name, key, **args):
        items, cursor, calls = [], None, 0
        while True:
            content = ok(self, ctx, name, **args, cursor=cursor)
            items.extend(content[key])
            cursor, calls = content["next_cursor"], calls + 1
            if cursor is None:
                return items, calls, content

    def test_list_spans_pages_cover_every_span_once_in_tree_order(self):
        ctx = self.ctx()
        rows, calls, last = self.pages(ctx, "list_spans", "rows", operation_type=None, status=None, name_contains=None)
        self.assertEqual([row["span_id"] for row in rows], list(self.index.order))
        self.assertEqual((calls, last["total"]), (600 // LIST_PAGE_SIZE, 600))
        self.assertEqual(ctx.ledger.seen_span_ids, self.index.order)

    def test_list_spans_filters(self):
        ctx = self.ctx()
        failed = ok(self, ctx, "list_spans", **{**EVERYTHING, "status": "ERROR"})
        self.assertEqual([row["span_id"] for row in failed["rows"]], [self.synthetic.fault_span_id])
        self.assertEqual(failed["rows"][0]["span_name"], "tool.fetch")
        tools_only, _, _ = self.pages(ctx, "list_spans", "rows", operation_type="tool", status=None, name_contains="FETCH")
        expected = [s for s in self.index.order if self.index.span(s).span_name == "tool.fetch"]
        self.assertEqual([row["span_id"] for row in tools_only], expected)

    def test_get_path_is_the_fault_path_and_then_the_fault(self):
        content = ok(self, self.ctx(), "get_path", span_id=self.synthetic.fault_span_id)
        self.assertEqual(
            [row["span_id"] for row in content["rows"]], [*self.synthetic.fault_path, self.synthetic.fault_span_id]
        )
        self.assertEqual([row["span_name"] for row in content["rows"]][:3], ["agent.run", "agent.step", "model.plan"])
        self.assertEqual(content["rows"][-1]["status"], "ERROR")

    def test_get_children_pages_cover_every_child_in_order(self):
        parent = max(self.index.order, key=lambda span_id: len(self.index.children(span_id)))
        self.assertGreater(len(self.index.children(parent)), 5)
        rows, calls, last = self.pages(self.ctx(), "get_children", "rows", span_id=parent)
        self.assertEqual([row["span_id"] for row in rows], list(self.index.children(parent)))
        self.assertTrue(all(row["parent_span_id"] == parent for row in rows))
        self.assertEqual((last["total"], calls), (len(rows), 1))

    def test_get_span_and_search_find_the_fault(self):
        ctx = self.ctx()
        content = ok(self, ctx, "search_trace", text="RETURNED 503", cursor=None)
        (match,) = content["matches"]
        self.assertEqual(
            (match["span_id"], match["field"], match["snippet"], match["match_offset"]),
            (self.synthetic.fault_span_id, "status_description", FAULT_DESCRIPTION, FAULT_DESCRIPTION.index("returned")),
        )
        (version,) = ok(
            self, ctx, "get_span", span_id=self.synthetic.fault_span_id, fields=["status", "input"], offset=None
        )["versions"]
        self.assertEqual(
            (version["status"]["status_code"], version["status"]["status_description"], version["status"]["error_type"]),
            ("ERROR", FAULT_DESCRIPTION, "UpstreamError"),
        )
        self.assertEqual(version["input_payload"]["state"], "unavailable")
        self.assertTrue(ctx.ledger.quote_found(self.synthetic.fault_span_id, "status_description", "upstream returned 503"))


class ErrorHintTests(unittest.TestCase):
    def test_unknown_tool(self):
        ctx = tool_03()
        for name in ("submit_findings", "search_reference", "", "LIST_SPANS", None, 3, "x" * 5_000):
            with self.subTest(name=name):
                self.assertEqual(
                    hint(self, ctx, name, {}),
                    "unknown tool; use one of: list_spans, get_span, get_path, get_children, search_trace",
                )

    def test_unknown_span_id(self):
        ctx = tool_03()
        expected = "span_id not in this trace; use list_spans or search_trace"
        self.assertEqual(expected, UNKNOWN_SPAN)
        for span_id in (MISSING, "", "5", "0" * 32, " " + sid(RESERVE), sid(RESERVE) + chr(10)):
            with self.subTest(span_id=span_id):
                self.assertEqual(
                    hint(self, ctx, "get_span", {"span_id": span_id, "fields": ["status"], "offset": None}), expected
                )
                self.assertEqual(hint(self, ctx, "get_path", {"span_id": span_id}), expected)
                self.assertEqual(hint(self, ctx, "get_children", {"span_id": span_id, "cursor": None}), expected)

    def test_invalid_cursor(self):
        ctx = tool_03()
        for cursor in ("abc", "!!!", "e30", "eyJrIjoibGlzdCJ9", sid(RESERVE)):
            with self.subTest(cursor=cursor):
                self.assertEqual(
                    hint(self, ctx, "list_spans", {**EVERYTHING, "cursor": cursor}),
                    "cursor is not valid for this call; call list_spans again with cursor null",
                )
                self.assertEqual(
                    hint(self, ctx, "get_children", {"span_id": sid(AGENT), "cursor": cursor}),
                    "cursor is not valid for this call; call get_children again with cursor null",
                )
                self.assertEqual(
                    hint(self, ctx, "search_trace", {"text": "quantity", "cursor": cursor}),
                    "cursor is not valid for this call; call search_trace again with cursor null",
                )

    def test_a_cursor_only_continues_the_call_it_came_from(self):
        ctx = ToolContext(TraceIndex.from_trace(synthetic_trace(200).trace), Ledger())
        cursor = ok(self, ctx, "list_spans", **EVERYTHING)["next_cursor"]
        self.assertIn("cursor is not valid", hint(self, ctx, "list_spans", {**EVERYTHING, "status": "OK", "cursor": cursor}))
        self.assertIn("cursor is not valid", hint(self, ctx, "search_trace", {"text": "agent", "cursor": cursor}))
        root = ctx.index.roots[0]
        self.assertIn("cursor is not valid", hint(self, ctx, "get_children", {"span_id": root, "cursor": cursor}))

    def test_bad_arguments(self):
        ctx = tool_03()
        good = {"span_id": sid(RESERVE), "fields": ["status"], "offset": None}
        cases = {
            "missing argument": ({"span_id": sid(RESERVE), "fields": ["status"]}, "offset: Field required"),
            "extra argument": ({**good, "trace_id": "0" * 32}, "trace_id: Extra inputs are not permitted"),
            "wrong type": ({**good, "offset": "0"}, "offset: Input should be a valid integer"),
            "float offset": ({**good, "offset": 1.5}, "offset: Input should be a valid integer"),
            "fields not a list": ({**good, "fields": "status"}, "fields: Input should be a valid list"),
            "unknown field": ({**good, "fields": ["status", "payload"]}, "fields.1: Input should be"),
            "span_id not a string": ({**good, "span_id": 5}, "span_id: Input should be a valid string"),
        }
        for name, (args, expected) in cases.items():
            with self.subTest(case=name):
                message = hint(self, ctx, "get_span", args)
                self.assertTrue(message.startswith(f"invalid arguments: {expected}"), message)
                self.assertTrue(message.endswith("expected exactly: span_id, fields, offset"), message)
        for args in (None, [], "{}", 5):
            with self.subTest(args=args):
                self.assertEqual(
                    hint(self, ctx, "get_span", args), "arguments must be a JSON object with: span_id, fields, offset"
                )
        self.assertIn("status: Input should be 'OK', 'ERROR' or 'UNSET'", hint(self, ctx, "list_spans", {**EVERYTHING, "status": "ok"}))
        self.assertIn("operation_type: Input should be", hint(self, ctx, "list_spans", {**EVERYTHING, "operation_type": "llm"}))

    def test_a_validation_hint_does_not_repeat_the_input(self):
        secret = "sk-" + "s3cr3t" * 20
        for args in (
            {"span_id": sid(RESERVE), "fields": [secret], "offset": None},
            {"span_id": sid(RESERVE), "fields": ["status"], "offset": None, secret: 1},
            {"span_id": [secret], "fields": ["status"], "offset": None},
        ):
            message = hint(self, tool_03(), "get_span", args)
            self.assertLessEqual(len(message), 300)
            if secret not in args:  # an unknown argument name is named, cut at 300 characters
                self.assertNotIn("s3cr3t", message)

    def test_get_span_argument_rules_checked_in_code(self):
        ctx = context(*failed_tool_trace(), span(9, ROOT, start=20, **captured(output="x" * 100)))
        self.assertEqual(
            hint(self, ctx, "get_span", {"span_id": sid(RESERVE), "fields": [], "offset": None}),
            "fields must name at least one of: attributes, events, status, input, output, error",
        )
        self.assertEqual(
            hint(self, ctx, "get_span", {"span_id": sid(9), "fields": ["output"], "offset": -1}),
            "offset must be 0 or more; use null to read from the start",
        )
        self.assertEqual(
            hint(self, ctx, "get_span", {"span_id": sid(9), "fields": ["status"], "offset": 10}),
            "offset only applies to input, output and error; use offset null for other fields",
        )
        for offset in (100, 101, 10**9):
            self.assertEqual(
                hint(self, ctx, "get_span", {"span_id": sid(9), "fields": ["output", "input"], "offset": offset}),
                f"offset {offset} is past the end of the requested payloads (longest full_length 100); "
                "use offset null to read from the start",
            )
        self.assertEqual(get_span(self, ctx, 9, "output", offset=99)["versions"][0]["output_payload"]["untrusted_payload"], "x")
        # The unknown span is reported before anything else about the call.
        self.assertEqual(hint(self, ctx, "get_span", {"span_id": MISSING, "fields": [], "offset": -1}), UNKNOWN_SPAN)

    def test_search_text_length_limits(self):
        ctx = context(span(ROOT, operation_type="run", **captured(output="ab abc " + "z" * 300)))
        for text in ("", "a", "ab", "  "):
            with self.subTest(text=text):
                self.assertEqual(
                    hint(self, ctx, "search_trace", {"text": text, "cursor": None}),
                    f"text must be 3 to 200 characters (got {len(text)}); search for a longer, more specific phrase",
                )
        self.assertEqual(
            hint(self, ctx, "search_trace", {"text": "z" * 201, "cursor": None}),
            "text must be 3 to 200 characters (got 201); search for a shorter exact phrase",
        )
        self.assertEqual(len(ok(self, ctx, "search_trace", text="abc", cursor=None)["matches"]), 1)
        self.assertEqual(len(ok(self, ctx, "search_trace", text="z" * 200, cursor=None)["matches"]), 1)
        self.assertIn("name_contains must be at most 200", hint(self, ctx, "list_spans", {**EVERYTHING, "name_contains": "n" * 201}))

    def test_errors_are_counted_and_recorded_nowhere(self):
        ctx = tool_03()
        hint(self, ctx, "nope", {})
        hint(self, ctx, "get_path", {"span_id": MISSING})
        hint(self, ctx, "get_path", {"span_id": MISSING})  # an error is not remembered as a first result
        ok(self, ctx, "get_path", span_id=sid(RESERVE))
        self.assertEqual((ctx.tool_calls, ctx.error_calls), (4, 3))
        self.assertEqual([call.call_no for call in ctx.ledger.calls], [4])

    def test_no_input_makes_run_tool_raise(self):
        ctx = tool_03()
        rng = random.Random(5)
        values = [
            None, True, 0, -1, 2**70, 1.5, "", "x", sid(RESERVE), MISSING, "\x00", "é" * 300, [], [None], ["status"],
            list(SPAN_FIELDS) * 3, {}, {"a": 1}, "abc", "e30", float("nan"),
        ]  # fmt: skip
        names = [tool.name for tool in TOOLS] + ["submit_findings", None, 7]
        keys = ["span_id", "fields", "offset", "cursor", "text", "operation_type", "status", "name_contains", "x"]
        valid = [
            ("list_spans", EVERYTHING),
            ("get_span", {"span_id": sid(RESERVE), "fields": ["status", "input"], "offset": None}),
            ("get_path", {"span_id": sid(RESERVE)}),
            ("get_children", {"span_id": sid(AGENT), "cursor": None}),
            ("search_trace", {"text": "quantity", "cursor": None}),
        ]
        for number in range(3_000):
            if number % 3 == 0:  # a valid call with one argument replaced
                name, args = rng.choice(valid)
                args = {**args, rng.choice(list(args)): rng.choice(values)}
            else:
                name = rng.choice(names)
                args = {key: rng.choice(values) for key in rng.sample(keys, rng.randrange(len(keys)))}
                args = rng.choice([args, args, args, None, [], "x"])
            result = run_tool(ctx, name, args)
            self.assertIsInstance(result, ToolResult)
            self.assertLessEqual(len(result.to_json()), MAX_RESULT_CHARS)
            if result.is_error:
                self.assertEqual(list(result.content), ["error"])
        self.assertEqual(ctx.tool_calls, 3_000)
        self.assertGreater(ctx.error_calls, 2_000)
        self.assertLess(ctx.error_calls, 2_950)


class PayloadPagingTests(unittest.TestCase):
    def read_all(self, ctx, number, kind, expected_calls=None):
        pieces, offset, calls = [], None, 0
        while True:
            (version,) = get_span(self, ctx, number, kind, offset=offset)["versions"]
            payload = version[f"{kind}_payload"]
            self.assertEqual(payload["offset"], offset or 0)
            self.assertLessEqual(len(payload["untrusted_payload"]), PAYLOAD_SLICE_CHARS)
            pieces.append(payload["untrusted_payload"])
            offset, calls = payload["next_offset"], calls + 1
            if offset is None:
                break
            self.assertEqual(offset, sum(map(len, pieces)))
        if expected_calls is not None:
            self.assertEqual(calls, expected_calls)
        return "".join(pieces), payload["full_length"]

    def test_offset_paging_reassembles_the_payload_exactly(self):
        rng = random.Random(11)
        alphabet = 'abc XYZ 0189 {}[]":,\\\n\r\t é ü 日本 ́ \U0001f600'
        for length, calls in ((1, 1), (2_999, 1), (3_000, 1), (3_001, 2), (10_000, 4), (6_000, 2)):
            with self.subTest(length=length):
                payload = "".join(rng.choice(alphabet) for _ in range(length))
                ctx = context(span(ROOT, operation_type="run", **captured(output=payload, input="short")))
                text, full_length = self.read_all(ctx, ROOT, "output", expected_calls=calls)
                self.assertEqual(text, payload)
                self.assertEqual(full_length, length)
                self.assertEqual(
                    [(t.offset_start, t.offset_end) for t in ctx.ledger.texts(sid(ROOT), "output_payload")],
                    [(start, min(start + 3_000, length)) for start in range(0, length, 3_000)],
                )

    def test_a_slice_is_at_most_3000_characters_and_says_where_the_next_one_starts(self):
        payload = "".join(chr(65 + i % 26) for i in range(7_000))
        ctx = context(span(ROOT, operation_type="run", **captured(output=payload)))
        (first,) = get_span(self, ctx, ROOT, "output")["versions"]
        self.assertEqual(
            first["output_payload"],
            {"state": "captured", "untrusted_payload": payload[:3_000], "full_length": 7_000, "offset": 0, "next_offset": 3_000},
        )
        (middle,) = get_span(self, ctx, ROOT, "output", offset=1_234)["versions"]
        self.assertEqual(middle["output_payload"]["untrusted_payload"], payload[1_234:4_234])
        self.assertEqual(middle["output_payload"]["next_offset"], 4_234)
        (last,) = get_span(self, ctx, ROOT, "output", offset=6_000)["versions"]
        self.assertEqual((last["output_payload"]["untrusted_payload"], last["output_payload"]["next_offset"]), (payload[6_000:], None))

    def test_one_offset_applies_to_every_requested_payload(self):
        ctx = context(span(ROOT, operation_type="run", **captured(input="i" * 50, output="o" * 5_000)))
        (version,) = get_span(self, ctx, ROOT, "input", "output", "error", offset=40)["versions"]
        self.assertEqual((version["input_payload"]["untrusted_payload"], version["input_payload"]["next_offset"]), ("i" * 10, None))
        self.assertEqual((len(version["output_payload"]["untrusted_payload"]), version["output_payload"]["next_offset"]), (3_000, 3_040))
        self.assertEqual(version["error_payload"]["untrusted_payload"], None)
        (past,) = get_span(self, ctx, ROOT, "input", "output", offset=60)["versions"]
        self.assertEqual(
            past["input_payload"],
            {"state": "captured", "untrusted_payload": "", "full_length": 50, "offset": 60, "next_offset": None},
        )

    def test_states_without_text_and_states_with_text(self):
        record = span(
            ROOT, operation_type="run",
            input_state="redacted", input_payload='{"key":"[redacted]"}',
            output_state="truncated", output_payload="cut he",
            error_state="disabled",
        )  # fmt: skip
        (version,) = get_span(self, context(record), ROOT, "input", "output", "error")["versions"]
        self.assertEqual(
            (version["input_payload"]["state"], version["input_payload"]["untrusted_payload"]),
            ("redacted", '{"key":"[redacted]"}'),
        )
        self.assertEqual((version["output_payload"]["state"], version["output_payload"]["untrusted_payload"]), ("truncated", "cut he"))
        self.assertEqual(
            version["error_payload"],
            {"state": "disabled", "untrusted_payload": None, "full_length": 0, "offset": 0, "next_offset": None},
        )

    def test_text_that_grows_when_escaped_still_pages_exactly_within_the_cap(self):
        payload = "".join(("\x01", "\\", '"', "\n", "a")[i % 5] for i in range(9_000))  # up to 6 characters each as JSON
        ctx = context(span(ROOT, operation_type="run", **captured(input=payload, output=payload, error=payload)))
        content = get_span(self, ctx, ROOT, "input", "output", "error")
        self.assertTrue(content["truncated"])
        self.assertEqual(content["hint"], "payload slices shortened to 750 characters; continue with next_offset")
        self.assertEqual(content["versions"][0]["input_payload"]["next_offset"], 750)
        for kind in ("input", "output", "error"):
            text, _ = self.read_all(ctx, ROOT, kind)
            self.assertEqual(text, payload)


class ResultCapTests(unittest.TestCase):
    def test_the_cap_is_12000_characters(self):
        self.assertEqual(MAX_RESULT_CHARS, 12_000)

    def pages(self, ctx, name, key, **args):
        items, cursor, contents = [], None, []
        while True:
            content = ok(self, ctx, name, **args, cursor=cursor)
            contents.append(content)
            items.extend(content[key])
            cursor = content["next_cursor"]
            if cursor is None:
                return items, contents

    def test_list_spans_with_long_names_is_cut_and_the_cursor_loses_nothing(self):
        records = [span(ROOT, operation_type="run")] + [
            span(10 + i, ROOT, start=1 + i, span_name=f"{'long name ' * 18}{i}") for i in range(120)
        ]
        ctx = context(*records)
        first = ok(self, ctx, "list_spans", **EVERYTHING)
        self.assertIs(first["truncated"], True)
        self.assertLess(len(first["rows"]), LIST_PAGE_SIZE)
        self.assertEqual(first["hint"], f"cut to {len(first['rows'])} rows to fit the result size; continue with next_cursor")
        self.assertIsNotNone(first["next_cursor"])
        self.assertEqual(first["total"], 121)
        # One more row would not have fitted.
        self.assertGreater(len(run_tool(ctx, "list_spans", EVERYTHING).to_json()) + 390, MAX_RESULT_CHARS - 2 * 390)

        rows, contents = self.pages(ctx, "list_spans", "rows", operation_type=None, status=None, name_contains=None)
        self.assertEqual([row["span_id"] for row in rows], list(ctx.index.order))
        self.assertTrue(all(len(row["span_name"]) <= 200 for row in rows))
        self.assertTrue(all(content["truncated"] for content in contents[:-1]))

        children, _ = self.pages(ctx, "get_children", "rows", span_id=sid(ROOT))
        self.assertEqual([row["span_id"] for row in children], list(ctx.index.children(sid(ROOT))))

    def test_a_page_that_fits_is_not_marked(self):
        records = [span(ROOT, operation_type="run")] + [span(10 + i, ROOT, start=1 + i) for i in range(60)]
        first = ok(self, context(*records), "list_spans", **EVERYTHING)
        self.assertEqual((len(first["rows"]), first["truncated"]), (LIST_PAGE_SIZE, False))
        self.assertNotIn("hint", first)
        self.assertIsNotNone(first["next_cursor"])

    def test_get_children_pages_of_fifty(self):
        records = [span(ROOT, operation_type="run")] + [span(10 + i, ROOT, start=1 + i) for i in range(120)]
        ctx = context(*records)
        rows, contents = self.pages(ctx, "get_children", "rows", span_id=sid(ROOT))
        self.assertEqual([row["span_id"] for row in rows], [sid(10 + i) for i in range(120)])
        self.assertEqual([len(content["rows"]) for content in contents], [50, 50, 20])
        self.assertEqual({content["total"] for content in contents}, {120})
        self.assertFalse(any(content["truncated"] for content in contents))

    def test_search_with_snippets_that_grow_when_escaped_is_cut_and_the_cursor_loses_nothing(self):
        filler = '"\\\n' * 60
        payload = "".join(f"{filler}needle-{i:02d}" for i in range(30)) + filler
        ctx = context(span(ROOT, operation_type="run", **captured(output=payload)))
        first = ok(self, ctx, "search_trace", text="needle-", cursor=None)
        self.assertIs(first["truncated"], True)
        self.assertLess(len(first["matches"]), SEARCH_PAGE_SIZE)
        self.assertIn("continue with next_cursor", first["hint"])
        matches, _ = self.pages(ctx, "search_trace", "matches", text="needle-")
        self.assertEqual([m["match_offset"] for m in matches], [i * 189 + 180 for i in range(30)])
        for match in matches:
            start = match["snippet_offset"]
            self.assertEqual(match["snippet"], payload[start: start + len(match["snippet"])])

    def test_get_span_cuts_events_then_attributes_from_the_end(self):
        events = [{"name": f"event-{i:03d}", "time": 0, "attributes": {"detail": "d" * 150}} for i in range(100)]
        attributes = {f"key-{i:03d}": "v" * 150 for i in range(100)}
        ctx = context(span(ROOT, operation_type="run", events=events, attributes=attributes, **captured(output="o" * 4_000)))

        content = get_span(self, ctx, ROOT, "events")
        (version,) = content["versions"]
        shown = len(version["events"])
        self.assertEqual([event["event_index"] for event in version["events"]], list(range(shown)))
        self.assertEqual((shown, version["events_total"], content["truncated"]), (50, 100, True))
        self.assertEqual(content["hint"], "events cut to the first 50 of events_total")

        content = get_span(self, ctx, ROOT, "attributes")
        (version,) = content["versions"]
        self.assertEqual(list(version["attributes"]), [f"key-{i:03d}" for i in range(50)])
        self.assertEqual((version["attributes_total"], content["truncated"]), (100, True))

        # Everything at once: payload slices give way first, then events, then attributes.
        content = get_span(self, ctx, ROOT, *SPAN_FIELDS)
        (version,) = content["versions"]
        self.assertEqual(len(version["output_payload"]["untrusted_payload"]), 100)
        self.assertEqual(version["output_payload"]["next_offset"], 100)
        self.assertLess(len(version["events"]), 100)
        self.assertIn("payload slices shortened to 100 characters; continue with next_offset", content["hint"])
        self.assertIn("events cut to the first", content["hint"])
        # What was cut is not in the ledger.
        self.assertFalse(ctx.ledger.quote_found(sid(ROOT), "event", "event-099"))
        self.assertTrue(ctx.ledger.quote_found(sid(ROOT), "event", "event-000"))

    def test_long_values_are_cut_at_1000_characters(self):
        ctx = context(
            error_span(ROOT, operation_type="run", status_description="s" * 5_000, attributes={"big": "a" * 5_000})
        )
        content = get_span(self, ctx, ROOT, "status", "attributes")
        (version,) = content["versions"]
        self.assertEqual(version["status"]["status_description"], "s" * 1_000)
        self.assertEqual(version["attributes"], {"big": "a" * 1_000})
        self.assertEqual((content["truncated"], content["hint"]), (True, "values longer than 1000 characters are cut"))
        self.assertTrue(ctx.ledger.quote_found(sid(ROOT), "status_description", "s" * 1_000))
        self.assertFalse(ctx.ledger.quote_found(sid(ROOT), "status_description", "s" * 1_001))

    def test_a_span_that_cannot_fit_is_an_error_with_a_way_forward(self):
        attributes = {"k" * 13_000: "v"}
        ctx = context(span(ROOT, operation_type="run", attributes=attributes))
        content = get_span(self, ctx, ROOT, "attributes", "status")
        self.assertEqual((content["versions"][0]["attributes"], content["versions"][0]["attributes_total"]), ({}, 1))
        self.assertEqual(content["hint"], "attributes cut to the first 0 of attributes_total")

    def test_a_deep_path_keeps_the_rows_nearest_the_span(self):
        depth = 400
        records = [span(1, operation_type="run")] + [span(n, n - 1, start=n) for n in range(2, depth + 1)]
        ctx = context(*records)
        content = ok(self, ctx, "get_path", span_id=sid(depth))
        rows = content["rows"]
        self.assertIs(content["truncated"], True)
        self.assertEqual(rows[-1]["span_id"], sid(depth))
        self.assertEqual(content["omitted_ancestors"], depth - len(rows))
        self.assertEqual([row["span_id"] for row in rows], [sid(n) for n in range(depth - len(rows) + 1, depth + 1)])
        top = sid(content["omitted_ancestors"])
        self.assertEqual(content["hint"], f"{content['omitted_ancestors']} outermost ancestors omitted; call get_path with span_id {top} for them")
        # Following the hint reaches the root.
        seen = [row["span_id"] for row in rows]
        while content["omitted_ancestors"]:
            content = ok(self, ctx, "get_path", span_id=sid(content["omitted_ancestors"]))
            seen = [row["span_id"] for row in content["rows"]] + seen
        self.assertEqual(seen, [sid(n) for n in range(1, depth + 1)])

    def test_every_result_on_a_heavy_trace_fits(self):
        heavy = "".join(("\x02", '"', "\\", "é")[i % 4] for i in range(20_000))
        events = [{"name": heavy[:400], "time": 0, "attributes": {"a": heavy[:900], "b": heavy[:900]}} for _ in range(40)]
        records = [span(ROOT, operation_type="run")] + [
            error_span(
                10 + i, ROOT, start=1 + i, span_name=heavy[:300] + str(i), status_description=heavy[:2_000],
                attributes={f"k{j}": heavy[:700] for j in range(30)}, events=events,
                input_state="captured", input_payload=heavy, output_state="captured", output_payload=heavy,
                error_state="captured", error_payload=heavy,
            )
            for i in range(60)
        ]  # fmt: skip
        ctx = context(*records)
        calls = [
            ("list_spans", EVERYTHING),
            ("get_children", {"span_id": sid(ROOT), "cursor": None}),
            ("search_trace", {"text": '"\\', "cursor": None}),
            ("search_trace", {"text": "\x02", "cursor": None}),
            ("get_path", {"span_id": sid(15)}),
        ] + [("get_span", {"span_id": sid(15), "fields": list(SPAN_FIELDS)[:n], "offset": o}) for n in range(1, 7) for o in (None, 7)]
        for name, args in calls:
            result = run_tool(ctx, name, args)
            if name == "search_trace" and len(args["text"]) < 3:
                self.assertTrue(result.is_error)
                continue
            if name == "get_span" and args["offset"] and not {"input", "output", "error"} & set(args["fields"]):
                self.assertTrue(result.is_error)
                continue
            self.assertFalse(result.is_error, (name, args, result.content))
            self.assertLessEqual(len(result.to_json()), MAX_RESULT_CHARS, (name, args))
            if name != "get_path":  # two rows; a name in a row is its first 200 characters
                self.assertIs(result.content["truncated"], True, (name, args))
                self.assertIn("hint", result.content)
            again = run_tool(ctx, name, args)
            self.assertLessEqual(len(again.to_json()), MAX_RESULT_CHARS, (name, args))
            self.assertIn("note", again.content)


class DedupTests(unittest.TestCase):
    def test_an_identical_call_returns_the_first_result_with_a_note_and_is_counted(self):
        ctx = tool_03()
        args = {"span_id": sid(RESERVE), "fields": ["status", "input"], "offset": None}
        run_tool(ctx, "get_path", {"span_id": sid(RESERVE)})
        first = run_tool(ctx, "get_span", args)
        entries = ctx.ledger.entries
        second = run_tool(ctx, "get_span", args)
        third = run_tool(ctx, "get_span", args)

        self.assertNotIn("note", first.content)
        self.assertEqual(second.content, {**first.content, "note": "duplicate call; same result as call 2"})
        self.assertEqual(third.content, second.content)
        self.assertFalse(second.is_error)
        self.assertEqual((ctx.tool_calls, ctx.error_calls), (4, 0))
        self.assertEqual(ctx.ledger.entries, entries)
        self.assertEqual([call.call_no for call in ctx.ledger.calls], [1, 2])
        self.assertNotIn("note", first.content)  # the first result was not changed by the later calls

    def test_arguments_that_mean_the_same_are_the_same_call(self):
        ctx = tool_03()
        base = run_tool(ctx, "get_span", {"span_id": sid(RESERVE), "fields": ["status", "input"], "offset": None})
        same = [
            {"span_id": sid(RESERVE), "fields": ["input", "status"], "offset": None},
            {"span_id": sid(RESERVE), "fields": ["status", "input", "status"], "offset": 0},
            {"offset": None, "fields": ["status", "input"], "span_id": sid(RESERVE)},
        ]
        for args in same:
            with self.subTest(args=args):
                self.assertEqual(run_tool(ctx, "get_span", args).content.get("note"), "duplicate call; same result as call 1")
        ok(self, ctx, "list_spans", **EVERYTHING)
        self.assertIn("note", run_tool(ctx, "list_spans", {**EVERYTHING, "name_contains": "", "cursor": ""}).content)
        self.assertEqual(len(ctx.ledger.calls), 2)
        self.assertNotIn("note", base.content)

    def test_different_arguments_or_tools_are_different_calls(self):
        ctx = tool_03()
        calls = [
            ("get_span", {"span_id": sid(RESERVE), "fields": ["status"], "offset": None}),
            ("get_span", {"span_id": sid(RESERVE), "fields": ["status", "input"], "offset": None}),
            ("get_span", {"span_id": sid(RESERVE), "fields": ["status", "input"], "offset": 1}),
            ("get_span", {"span_id": sid(ORDER), "fields": ["status"], "offset": None}),
            ("get_path", {"span_id": sid(RESERVE)}),
            ("get_children", {"span_id": sid(RESERVE), "cursor": None}),
            ("search_trace", {"text": "quantity", "cursor": None}),
            ("search_trace", {"text": "Quantity", "cursor": None}),
        ]
        for name, args in calls:
            self.assertNotIn("note", run_tool(ctx, name, args).content, (name, args))
        self.assertEqual(len(ctx.ledger.calls), len(calls))

    def test_dedup_is_per_context(self):
        args = {"span_id": sid(RESERVE)}
        first, second = tool_03(), tool_03()
        run_tool(first, "get_path", args)
        self.assertNotIn("note", run_tool(second, "get_path", args).content)
        self.assertEqual((first.tool_calls, second.tool_calls), (1, 1))


class ConflictedSpanTests(unittest.TestCase):
    def setUp(self):
        self.ok_version = span(RESERVE, AGENT, start=6, attempt=1, **captured(output="reserved 2 units"))
        self.error_version = error_span(RESERVE, AGENT, start=6, attempt=1, status_description="out of stock")
        self.ctx = context(
            span(ROOT, operation_type="run"), span(AGENT, ROOT, start=1, operation_type="agent"),
            self.ok_version, self.error_version,
        )  # fmt: skip

    def test_get_span_returns_every_version_with_its_hash(self):
        content = get_span(self, self.ctx, RESERVE, "status", "output")
        self.assertIs(content["conflicted"], True)
        self.assertEqual(content["versions_total"], 2)
        versions = content["versions"]
        expected = [version.content_hash[:12] for version in self.ctx.index.versions(sid(RESERVE))]
        self.assertEqual([version["content_hash"] for version in versions], expected)
        self.assertEqual(len(set(expected)), 2)
        for content_hash in expected:
            self.assertRegex(content_hash, r"^[0-9a-f]{12}$")
        by_status = {version["status"]["status_code"]: version for version in versions}
        self.assertEqual(by_status["OK"]["output_payload"]["untrusted_payload"], "reserved 2 units")
        self.assertEqual(by_status["ERROR"]["status"]["status_description"], "out of stock")
        self.assertEqual(by_status["ERROR"]["output_payload"]["state"], "unavailable")

    def test_rows_and_search_hits_of_a_conflicted_span(self):
        rows = ok(self, self.ctx, "get_children", span_id=sid(AGENT), cursor=None)["rows"]
        self.assertEqual([(row["span_id"], row["status"]) for row in rows], [(sid(RESERVE), "ERROR")])
        (match,) = ok(self, self.ctx, "search_trace", text="out of stock", cursor=None)["matches"]
        versions = {v.record.status_description: v.content_hash[:12] for v in self.ctx.index.versions(sid(RESERVE))}
        self.assertEqual((match["span_id"], match["content_hash"]), (sid(RESERVE), versions["out of stock"]))

    def test_an_unconflicted_span_has_one_version_and_no_hash(self):
        content = get_span(self, self.ctx, AGENT, "status")
        self.assertEqual((content["conflicted"], content["versions_total"]), (False, 1))
        self.assertEqual([version["content_hash"] for version in content["versions"]], [None])

    def test_versions_are_cut_from_the_end_when_they_do_not_fit(self):
        versions = [
            span(RESERVE, AGENT, start=6, status_description=f"version {i} " + chr(97 + i) * 980) for i in range(20)
        ]
        ctx = context(span(ROOT, operation_type="run"), span(AGENT, ROOT, start=1, operation_type="agent"), *versions)
        content = get_span(self, ctx, RESERVE, "status")
        self.assertEqual(content["versions_total"], 20)
        shown = len(content["versions"])
        self.assertTrue(0 < shown < 20)
        self.assertIs(content["truncated"], True)
        self.assertIn(f"versions cut to the first {shown} of versions_total", content["hint"])
        self.assertEqual(
            [version["content_hash"] for version in content["versions"]],
            [version.content_hash[:12] for version in ctx.index.versions(sid(RESERVE))][:shown],
        )


class ContextTests(unittest.TestCase):
    def test_counters_start_at_zero_and_count_every_call(self):
        ctx = tool_03()
        self.assertEqual((ctx.tool_calls, ctx.error_calls), (0, 0))
        ok(self, ctx, "get_path", span_id=sid(RESERVE))
        ok(self, ctx, "get_path", span_id=sid(RESERVE))
        hint(self, ctx, "get_path", {"span_id": MISSING})
        hint(self, ctx, "get_path", {})
        self.assertEqual((ctx.tool_calls, ctx.error_calls), (4, 2))

    def test_a_handler_only_reads_the_index(self):
        trace = read(*failed_tool_trace())
        ctx = ToolContext(TraceIndex.from_trace(trace), Ledger())
        before = [stored.record.model_dump() for stored in trace.spans]
        for name, args in (
            ("list_spans", EVERYTHING),
            ("get_span", {"span_id": sid(RESERVE), "fields": list(SPAN_FIELDS), "offset": None}),
            ("search_trace", {"text": "quantity", "cursor": None}),
        ):
            run_tool(ctx, name, args)
        self.assertEqual([stored.record.model_dump() for stored in trace.spans], before)


if __name__ == "__main__":
    unittest.main()

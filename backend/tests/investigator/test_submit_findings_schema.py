"""`submit_findings` tool schema: strict-compatible, and it accepts what `InvestigatorOutput` dumps (§7)."""

import json
import unittest

from agent_debugger_api.investigator.schema import (
    SUBMIT_FINDINGS,
    InvestigatorOutput,
    parse_output,
    submit_findings_schema,
    submit_findings_tool,
)
from agent_debugger_api.investigator.tools import ToolDef
from tests.investigator.factories import PLAN, RESERVE, evidence, finding, output, sid

FORBIDDEN = {
    "minLength", "maxLength", "pattern", "format", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "multipleOf", "minItems", "maxItems", "minProperties", "maxProperties", "$ref", "$defs", "definitions",
    "title", "default",
}  # fmt: skip
PHASE_2 = ("contradicts_reference", "reference_evidence", "chunk_id", "doc_id")


def nodes(schema, path="$"):
    """Every schema node with its path. Property names are not keywords, so `properties` is stepped over."""
    yield path, schema
    for name, child in schema.get("properties", {}).items():
        yield from nodes(child, f"{path}.{name}")
    if "items" in schema:
        yield from nodes(schema["items"], f"{path}[]")
    for index, child in enumerate(schema.get("anyOf", ())):
        yield from nodes(child, f"{path}|{index}")


def problems(value, schema, path="$"):
    """A small JSON Schema checker for the keywords this schema uses (jsonschema is not a dependency)."""
    unknown = set(schema) - {"type", "enum", "const", "anyOf", "properties", "required", "additionalProperties", "items"}
    if unknown:
        return [f"{path}: checker does not know {sorted(unknown)}"]
    if "anyOf" in schema:
        if all(problems(value, option, path) for option in schema["anyOf"]):
            return [f"{path}: matches no anyOf option"]
        return []
    found = []
    kind = schema.get("type")
    matches = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "null": value is None,
        None: True,
    }[kind]
    if not matches:
        return [f"{path}: not {kind}"]
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{path}: not in enum")
    if "const" in schema and value != schema["const"]:
        found.append(f"{path}: not the const")
    if kind == "object":
        found += [f"{path}: missing {name}" for name in schema.get("required", ()) if name not in value]
        for name, item in value.items():
            if name in schema.get("properties", {}):
                found += problems(item, schema["properties"][name], f"{path}.{name}")
            elif schema.get("additionalProperties") is False:
                found.append(f"{path}: unexpected {name}")
    if kind == "array" and "items" in schema:
        for index, item in enumerate(value):
            found += problems(item, schema["items"], f"{path}[{index}]")
    return found


def dumped(model: InvestigatorOutput) -> dict:
    return json.loads(model.model_dump_json())


class StrictShapeTests(unittest.TestCase):
    def setUp(self):
        self.schema = submit_findings_schema()

    def test_every_object_lists_all_its_properties_as_required_and_is_closed(self):
        objects = [(path, node) for path, node in nodes(self.schema) if node.get("type") == "object"]
        self.assertEqual(len(objects), 4)  # output, finding, evidence, relation
        for path, node in objects:
            with self.subTest(path=path):
                self.assertEqual(node["required"], list(node["properties"]))
                self.assertIs(node["additionalProperties"], False)

    def test_no_node_has_a_size_keyword_a_reference_or_noise(self):
        for path, node in nodes(self.schema):
            with self.subTest(path=path):
                self.assertEqual(set(node) & FORBIDDEN, set())

    def test_there_is_no_reference_anywhere_so_no_recursion(self):
        text = json.dumps(self.schema)
        self.assertNotIn("$ref", text)
        self.assertNotIn("$defs", text)

    def test_every_node_is_typed_or_a_union_of_typed_nodes(self):
        for path, node in nodes(self.schema):
            with self.subTest(path=path):
                self.assertTrue("type" in node or "anyOf" in node, node)

    def test_only_the_five_absent_able_fields_are_nullable(self):
        unions = sorted(path.rsplit(".", 1)[-1] for path, node in nodes(self.schema) if "anyOf" in node)
        self.assertEqual(unions, ["content_hash", "event_index", "key", "quote", "suspicious_span_id"])
        for path, node in nodes(self.schema):
            if "anyOf" in node:
                self.assertIn({"type": "null"}, node["anyOf"], path)

    def test_lists_are_required_and_not_nullable(self):
        finding_schema = self.schema["properties"]["findings"]["items"]
        for node in (
            self.schema["properties"]["findings"],
            self.schema["properties"]["limitations"],
            finding_schema["properties"]["evidence"],
            finding_schema["properties"]["relations"],
            finding_schema["properties"]["limitations"],
        ):
            self.assertEqual(node["type"], "array")

    def test_it_has_the_fields_of_the_model_and_no_phase_2_field(self):
        self.assertEqual(list(self.schema["properties"]), list(InvestigatorOutput.model_fields))
        text = json.dumps(self.schema)
        for name in PHASE_2:
            self.assertNotIn(name, text)

    def test_enums_are_kept(self):
        self.assertEqual(
            self.schema["properties"]["verdict"]["enum"], ["findings", "no_issue_found", "insufficient_evidence"]
        )
        self.assertEqual(self.schema["properties"]["schema_version"]["const"], 1)

    def test_the_schema_is_built_fresh_and_is_deterministic(self):
        again = submit_findings_schema()
        self.assertEqual(again, self.schema)
        again["properties"].clear()
        self.assertTrue(submit_findings_schema()["properties"])


class ToolDefTests(unittest.TestCase):
    def test_tool_definition(self):
        tool = submit_findings_tool()
        self.assertIsInstance(tool, ToolDef)
        self.assertEqual(tool.name, SUBMIT_FINDINGS)
        self.assertEqual(tool.name, "submit_findings")
        self.assertEqual(tool.input_schema, submit_findings_schema())
        self.assertLess(len(tool.description), 1_700)
        for kind in ("parent_of:", "retry_of:", "link:", "otherwise leave relations empty"):
            self.assertIn(kind, tool.description)


class ValidOutputTests(unittest.TestCase):
    def outputs(self):
        full = finding(
            suspicious_span_id=sid(PLAN),
            claim_type="suspected_origin",
            priority="MEDIUM",
            evidence=[
                evidence(RESERVE),
                evidence(RESERVE, "event", event_index=0, key="exception.type", quote="ToolError"),
                evidence(PLAN, "output_payload", content_hash="a" * 12, quote='"quantity":0'),
                evidence(RESERVE, "attribute", key="debugger.step", quote="reserve"),
            ],
            relations=[{"kind": "parent_of", "from_span_id": sid(PLAN), "to_span_id": sid(RESERVE)}],
            limitations=["The plan step was not re-run."],
        )
        return {
            "no issue": output(verdict="no_issue_found"),
            "insufficient": output(verdict="insufficient_evidence", limitations=["No payloads were recorded."]),
            "one finding": output(finding()),
            "no suspect": output(finding(suspicious_span_id=None)),
            "every field": output(full, limitations=["x" * 300]),
            "five findings": output(*[finding(evidence=[evidence(RESERVE)] * 6)] * 5),
        }

    def test_a_dumped_valid_output_validates_and_parses_back(self):
        schema = submit_findings_schema()
        for name, model in self.outputs().items():
            with self.subTest(name=name):
                value = dumped(model)
                self.assertEqual(problems(value, schema), [])
                self.assertEqual(parse_output(value), model)

    def test_the_checker_rejects_what_the_schema_forbids(self):
        schema = submit_findings_schema()
        good = dumped(output(finding()))
        cases = {
            "missing key": {key: value for key, value in good.items() if key != "limitations"},
            "extra key": {**good, "note": "x"},
            "bad enum": {**good, "verdict": "maybe"},
            "null list": {**good, "limitations": None},
            "wrong const": {**good, "schema_version": 2},
            "extra key in a finding": {**good, "findings": [{**good["findings"][0], "confidence": 0.9}]},
            "omitted nullable": {**good, "findings": [{k: v for k, v in good["findings"][0].items() if k != "suspicious_span_id"}]},
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                self.assertNotEqual(problems(value, schema), [])

    def test_pydantic_still_enforces_what_the_tool_schema_dropped(self):
        schema = submit_findings_schema()
        long = dumped(output(finding()))
        # an over-long quote (prose is trimmed before validation, a quote never is)
        long["findings"][0]["evidence"][0]["quote"] = "x" * 201
        bad_id = dumped(output(finding()))
        bad_id["findings"][0]["evidence"][0]["span_id"] = "not-a-span"
        for value in (long, bad_id):
            self.assertEqual(problems(value, schema), [])
            with self.assertRaises(Exception):
                parse_output(value)


if __name__ == "__main__":
    unittest.main()

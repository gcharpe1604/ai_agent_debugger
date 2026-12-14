"""Structured output of the investigator model (`docs/proposals/investigator.md` §5).

This is shape only. Whether a cited span, event, field or quote exists is the
grounding step's job (`grounding.py`), not the schema's.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError, model_validator

from .tools import ToolDef

SCHEMA_VERSION = 1
MAX_FINDINGS = 5
MAX_EVIDENCE = 6

SpanId = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{16}$")]
HashPrefix = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{12}$")]
LIMITATION_CHARS = 300
EXPLANATION_CHARS = 600
MAX_LIMITATIONS = 5  # top level
MAX_FINDING_LIMITATIONS = 3
Limitation = Annotated[StrictStr, Field(min_length=1, max_length=LIMITATION_CHARS)]

Verdict = Literal["findings", "no_issue_found", "insufficient_evidence"]
Category = Literal[
    "tool_failure",
    "timeout",
    "retry_exhausted",
    "recovered_retry",
    "model_or_api_error",
    "output_contradicts_evidence",
    "unsupported_output",
    "control_flow_anomaly",
    "incomplete_run",
    "telemetry_incomplete",
    "other",
]
ClaimType = Literal[
    "observed_failure", "suspected_origin", "recovered_failure", "inconsistency", "completeness", "reported_error"
]
Priority = Literal["HIGH", "MEDIUM", "LOW"]
EvidenceField = Literal[
    "status_code",
    "status_description",
    "error_type",
    "span_name",
    "attempt",
    "retry_of_span_id",
    "attribute",
    "event",
    "input_payload",
    "output_payload",
    "error_payload",
]
PAYLOAD_FIELDS = frozenset({"input_payload", "output_payload", "error_payload"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceRef(_Strict):
    span_id: SpanId
    content_hash: HashPrefix | None = None  # required when the span is conflicted (R2)
    field: EvidenceField
    key: StrictStr | None = None  # attribute key, when field = "attribute"
    event_index: Annotated[StrictInt, Field(ge=0)] | None = None  # when field = "event"
    quote: Annotated[StrictStr, Field(max_length=200)] | None = None  # exact substring of the cited value


class Relation(_Strict):
    kind: Literal["parent_of", "retry_of", "link"]
    from_span_id: SpanId
    to_span_id: SpanId


class CandidateFinding(_Strict):
    category: Category
    claim_type: ClaimType
    suspicious_span_id: SpanId | None = None
    priority: Priority  # a proposal; grounding may lower it
    explanation: Annotated[StrictStr, Field(min_length=1, max_length=EXPLANATION_CHARS)]
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=MAX_EVIDENCE)]
    relations: Annotated[tuple[Relation, ...], Field(max_length=4)] = ()
    limitations: Annotated[tuple[Limitation, ...], Field(max_length=MAX_FINDING_LIMITATIONS)] = ()


class InvestigatorOutput(_Strict):
    schema_version: Literal[1]
    verdict: Verdict
    findings: Annotated[tuple[CandidateFinding, ...], Field(max_length=MAX_FINDINGS)] = ()
    limitations: Annotated[tuple[Limitation, ...], Field(max_length=MAX_LIMITATIONS)] = ()

    @model_validator(mode="after")
    def _verdict_matches_findings(self) -> InvestigatorOutput:
        # §6.1: "findings" with an empty list, or another verdict with findings, is invalid output.
        if (self.verdict == "findings") != bool(self.findings):
            raise ValueError("verdict and findings disagree")
        return self


class InvalidOutput(Exception):
    """The provider's output is not JSON or does not match the schema.

    The message names the problem's kind only; it never repeats the output.
    """


TRIMMED_TEXT = "trimmed_text"  # the attempt-level adjustment code for `trim_prose`


def _cut(text: str, limit: int) -> str:
    return text[: limit - 1] + "…"


def _trim_list(container: dict, key: str, path: str, max_items: int, trimmed: list[str]) -> None:
    items = container.get(key)
    if not isinstance(items, list):
        return
    container[key] = items = list(items)  # a copy: the caller's object is never changed
    if len(items) > max_items:
        container[key] = items = items[:max_items]
        trimmed.append(path)
    for number, item in enumerate(items):
        if isinstance(item, str) and len(item) > LIMITATION_CHARS:
            items[number] = _cut(item, LIMITATION_CHARS)
            trimmed.append(f"{path}.{number}")


def trim_prose(raw: dict) -> tuple[dict, tuple[str, ...]]:
    """Shorten the model's prose so a long note does not discard the whole answer.

    Only `limitations` (top level and per finding) and a finding's `explanation`:
    a string over its limit becomes limit-1 characters + "…", a list over its item
    count keeps the first items. Evidence (quotes included), span IDs, fields,
    claim types, priorities and relations are never touched, so an over-long quote
    still fails validation. Returns a copy and the paths changed, built only from
    schema field names and list indexes (never model text).
    """
    raw = dict(raw)
    trimmed: list[str] = []
    _trim_list(raw, "limitations", "limitations", MAX_LIMITATIONS, trimmed)
    findings = raw.get("findings")
    if isinstance(findings, list):
        raw["findings"] = findings = [dict(f) if isinstance(f, dict) else f for f in findings]
        for number, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            explanation = finding.get("explanation")
            if isinstance(explanation, str) and len(explanation) > EXPLANATION_CHARS:
                finding["explanation"] = _cut(explanation, EXPLANATION_CHARS)
                trimmed.append(f"findings.{number}.explanation")
            _trim_list(finding, "limitations", f"findings.{number}.limitations", MAX_FINDING_LIMITATIONS, trimmed)
    return raw, tuple(trimmed)


def parse_output(raw: dict | str) -> InvestigatorOutput:
    """Validate a provider response: a parsed object, or text that must be one JSON object."""
    return parse_output_trimmed(raw)[0]


def parse_output_trimmed(raw: dict | str) -> tuple[InvestigatorOutput, tuple[str, ...]]:
    """`parse_output`, also returning the prose paths `trim_prose` shortened before validation."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise InvalidOutput("not_json") from None
    if not isinstance(raw, dict):
        raise InvalidOutput("not_an_object")
    raw, trimmed = trim_prose(raw)
    try:
        return InvestigatorOutput.model_validate(raw), trimmed
    except ValidationError as error:
        raise InvalidOutput(mismatch_detail(error)) from None


MAX_DETAIL_ERRORS = 5
# Every field name the output schema has: the only names a detail may show.
SCHEMA_FIELDS = frozenset(
    name for model in (InvestigatorOutput, CandidateFinding, EvidenceRef, Relation) for name in model.model_fields
)


def _path_part(part: object) -> str:
    """A list index or a schema field name; anything else (a key the model invented) is "*"."""
    if isinstance(part, int):
        return str(part)
    return part if part in SCHEMA_FIELDS else "*"


def mismatch_detail(error: ValidationError) -> str:
    """ "schema_mismatch:" + up to MAX_DETAIL_ERRORS "<loc>:<type>" items, comma-separated.

    Field paths and pydantic error types only: input values, messages and keys the
    model made up are never included (an unknown key shows as "*", the whole object as "$").
    """
    items = [
        f"{'.'.join(_path_part(part) for part in item['loc']) or '$'}:{item['type']}"
        for item in error.errors(include_url=False, include_context=False, include_input=False)[:MAX_DETAIL_ERRORS]
    ]
    return "schema_mismatch:" + ",".join(items)


def output_json_schema() -> dict:
    """JSON Schema handed to the provider with every request."""
    return InvestigatorOutput.model_json_schema()


# The same output as the last call of the tool loop (`investigator-agent.md` §7).

SUBMIT_FINDINGS = "submit_findings"
SUBMIT_DESCRIPTION = (
    "Finish the investigation. Call this once, last, with everything you found. "
    f"At most {MAX_FINDINGS} findings, each with 1 to {MAX_EVIDENCE} evidence items; verdict 'findings' needs at "
    "least one finding, any other verdict needs an empty findings list. "
    "Evidence: span_id is one a tool returned; content_hash is null unless the span is conflicted, then it is the "
    "content_hash of the version you read; key is the attribute key when field is 'attribute' (or an event "
    "attribute key), else null; event_index is the event's index when field is 'event', else null; quote is an "
    "exact substring (200 characters at most) of the text a tool returned for that field, or null for a field "
    "with no text (status_code, attempt, retry_of_span_id). "
    "reported_error: an OK span whose own output_payload reports an error; quote that output. "
    "Relations: a recorded link between two spans, not an explanation. Claim one only when both span IDs and the "
    "link itself appear in a tool result; otherwise leave relations empty. "
    "parent_of: from_span_id is the parent and to_span_id the child, so the child's parent_span_id equals "
    "from_span_id (siblings are not parent_of each other, nor is a grandparent). "
    "retry_of: from_span_id is the later attempt and to_span_id the earlier one, so the later attempt's "
    "retry_of_span_id equals to_span_id. "
    "link: an explicit span link; no tool returns these, so do not use it. "
    "A suspected_origin is rejected unless its relations connect the suspected span to the failing span, "
    "directly or step by step (two siblings connect through their parent with two parent_of relations). "
    f"Explanation ≤ {EXPLANATION_CHARS} characters; each limitation ≤ {LIMITATION_CHARS} characters, at most "
    f"{MAX_FINDING_LIMITATIONS} per finding and {MAX_LIMITATIONS} overall. Send [] for an empty list."
)
# Checked by pydantic after the call, not by the tool schema: strict tool
# schemas do not take them, and `title` / `default` are noise to a model.
_DROPPED_KEYWORDS = frozenset({
    "minLength", "maxLength", "pattern", "format", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "multipleOf", "minItems", "maxItems", "minProperties", "maxProperties", "title", "default",
})  # fmt: skip


def _strict(node: object, definitions: dict) -> object:
    """A copy with references inlined, size keywords dropped and every object closed."""
    if isinstance(node, list):
        return [_strict(item, definitions) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return _strict(definitions[node["$ref"].rsplit("/", 1)[-1]], definitions)
    result = {}
    for keyword, value in node.items():
        if keyword == "$defs" or keyword in _DROPPED_KEYWORDS:
            continue
        if keyword == "properties":
            result[keyword] = {name: _strict(schema, definitions) for name, schema in value.items()}
        else:
            result[keyword] = _strict(value, definitions)
    if "properties" in node:
        result["required"] = list(node["properties"])
        result["additionalProperties"] = False
    return result


def submit_findings_schema() -> dict:
    """`InvestigatorOutput` as a strict-compatible tool schema.

    Every property is required. One that may be absent (`content_hash`, `key`,
    `event_index`, `quote`, `suspicious_span_id`) is nullable; a list that
    may be empty is sent as []. No references, so no recursion. Lengths,
    ranges and patterns are not in it: `parse_output` checks them afterwards.
    """
    schema = InvestigatorOutput.model_json_schema()
    return _strict(schema, schema.get("$defs", {}))


def submit_findings_tool() -> ToolDef:
    return ToolDef(name=SUBMIT_FINDINGS, description=SUBMIT_DESCRIPTION, input_schema=submit_findings_schema())

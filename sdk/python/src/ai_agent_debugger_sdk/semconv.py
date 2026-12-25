"""OpenInference and OpenTelemetry `gen_ai.*` spans -> protocol "1" fields.

Auto-instrumentation libraries describe model calls, tools and retrievals with
their own attribute names. `map_span` reads those names for the durable
exporter; nothing else in the SDK knows them. They are all in the tables below.
The gen_ai conventions are still in Development status: expect to edit these.

Privacy: content reaches the wire as the input, output or error payload only,
under the CaptureConfig switches and redaction. Raw attributes go through an
allowlist. A denylist is not enough: every library adds its own content
attributes (messages, documents, caller metadata).

A bad attribute costs its own field, never the span.
"""

import json
import math
from typing import NamedTuple

from .capture import serialize_capture

# --- foreign names: the only place they appear ----------------------------

OPENINFERENCE_KIND = "openinference.span.kind"
GEN_AI_OPERATION = "gen_ai.operation.name"

# Any other kind or operation is "custom". In every list the first usable name
# wins, and OpenInference comes before gen_ai.
OPENINFERENCE_OPERATIONS = {
    "LLM": "model",
    "EMBEDDING": "model",
    "TOOL": "tool",
    "RETRIEVER": "retrieval",
    "AGENT": "agent",
}
GEN_AI_OPERATIONS = {
    "chat": "model",
    "generate_content": "model",
    "text_completion": "model",
    "embeddings": "model",
    "execute_tool": "tool",
    "retrieval": "retrieval",
    "invoke_agent": "agent",
}
TEXT_FIELDS = {
    "model": (
        "llm.response.model_name",
        "llm.model_name",
        "llm.request.model_name",
        "gen_ai.response.model",
        "gen_ai.request.model",
    ),
    "provider": ("llm.provider", "llm.system", "gen_ai.provider.name"),
}
TOKEN_FIELDS = {
    "input_tokens": ("llm.token_count.prompt", "gen_ai.usage.input_tokens"),
    "output_tokens": ("llm.token_count.completion", "gen_ai.usage.output_tokens"),
    "total_tokens": ("llm.token_count.total",),
}
PAYLOADS = {
    "input": (
        "input.value",
        "gen_ai.input.messages",
        "gen_ai.tool.call.arguments",
        "gen_ai.retrieval.query.text",
    ),
    "output": (
        "output.value",
        "gen_ai.output.messages",
        "gen_ai.tool.call.result",
        "gen_ai.retrieval.documents",
    ),
}
# Raw attributes that may leave the process: identifiers, names and counts.
ALLOWED = frozenset({
    OPENINFERENCE_KIND,
    "tool.name",
    "tool.id",
    "agent.name",
    "session.id",
    "graph.node.id",
    "graph.node.parent_id",
    "llm.finish_reason",
    GEN_AI_OPERATION,
    "gen_ai.agent.name",
    "gen_ai.tool.name",
    "gen_ai.tool.call.id",
    "gen_ai.tool.type",
    "gen_ai.conversation.id",
    "gen_ai.response.finish_reasons",
    "error.type",
    "http.response.status_code",
})
ALLOWED_PREFIXES = ("debugger.", "llm.token_count.", "gen_ai.usage.")
# Older gen_ai instrumentation puts prompts in span events, so events are
# filtered as well. These three are what an exception event may keep.
EXCEPTION_KEYS = frozenset({"exception.type", "exception.message", "exception.escaped"})

# --------------------------------------------------------------------------

_MAX_TOKENS = 2**32 - 1  # the server's UInt32
_TRACEBACK = "Traceback (most recent call last)"

# Limits for JSON text nested inside a payload (_NestedJson), per payload.
MAX_TEXT_LEVELS = 8  # JSON text inside JSON text inside ...
MAX_TEXT_DEPTH = 64  # objects and lists around a value, summed over those levels
MAX_TEXT_CHARS = 1_048_576  # characters parsed in total


class MappedSpan(NamedTuple):
    operation_type: str
    fields: dict  # model, provider and token counts that were found
    payloads: dict  # "input"/"output" -> the attributes SpanHandle would have written
    attributes: dict  # allowlisted raw attributes


def map_span(source, is_root, capture):
    """MappedSpan, or None for a span this module must leave alone."""
    if "debugger.operation.type" in source or not (OPENINFERENCE_KIND in source or GEN_AI_OPERATION in source):
        return None
    operation = _operation(source)
    if is_root and operation in ("agent", "custom"):
        operation = "run"
    fields = {}
    for field, keys in TEXT_FIELDS.items():
        value = next((text for text in (_text(source.get(key)) for key in keys) if text), None)
        if value:
            fields[field] = value
    for field, keys in TOKEN_FIELDS.items():
        value = next((source.get(key) for key in keys if _is_count(source.get(key))), None)
        if value is not None:
            fields[field] = value
    return MappedSpan(
        operation,
        fields,
        {kind: _payload(source, kind, capture) for kind in PAYLOADS},
        allowed(source),
    )


def allowed(source, extra=frozenset()):
    """The attributes of a mapped span, or of one of its events, that may be sent."""
    return {
        key: _text(value) or value
        for key, value in source.items()
        if type(key) is str and (key in ALLOWED or key in extra or key.startswith(ALLOWED_PREFIXES))
    }


def without_traceback(text):
    """The LangChain instrumentor appends the whole traceback to the error text."""
    return text.partition(_TRACEBACK)[0].rstrip() if type(text) is str else text


def _text(value):
    """An exact str, also from a str subclass such as an enum member; else None."""
    return str.__str__(value) if issubclass(type(value), str) else None


def _is_count(value):
    return type(value) is int and 0 <= value <= _MAX_TOKENS


def _operation(source):
    for key, table in (
        (OPENINFERENCE_KIND, OPENINFERENCE_OPERATIONS),
        (GEN_AI_OPERATION, GEN_AI_OPERATIONS),
    ):
        name = _text(source.get(key))
        if name:
            return table.get(name, "custom")
    return "custom"


def _payload(source, kind, capture):
    """The `debugger.<kind>` attributes SpanHandle would have written for this payload."""
    target = f"debugger.{kind}"
    enabled = capture.capture_inputs if kind == "input" else capture.capture_outputs
    own = {key: value for key, value in source.items()
           if type(key) is str and (key == target or key.startswith(f"{target}."))}
    key = next((key for key in PAYLOADS[kind] if source.get(key) is not None), None)
    if not own and key is None:
        return {}
    if not enabled:
        return {f"{target}.disabled": True}
    if own:  # captured explicitly on this span
        return own
    nested = _NestedJson(capture)
    try:
        if capture.is_secret(key):
            captured = serialize_capture({key: None}, capture)
        else:
            # On the whole value: serialize_capture may cut a string anywhere.
            captured = serialize_capture(nested.clean(_parse(source[key])), capture)
    except Exception:
        # Includes RecursionError. Not captured as text: names inside it could
        # not be redacted.
        return {f"{target}.capture_error": True}
    return {
        target: captured.text,
        f"{target}.redacted": captured.redacted or nested.redacted,
        f"{target}.truncated": captured.truncated or nested.truncated,
        f"{target}.unsupported": captured.unsupported,
    }


def _parse(value):
    """JSON text -> its value, so that redaction by field name sees the fields."""
    if type(value) in (tuple, list):
        return [_parse(item) for item in value]
    text = _text(value)
    if text is None:
        return value
    try:
        return _loads(text)
    except ValueError:
        return text


def _loads(text, pairs_hook=None):
    return json.loads(
        text, parse_int=_int, parse_float=_float, parse_constant=str, object_pairs_hook=pairs_hook
    )


# Numbers json.loads would refuse, or that JSON cannot hold, stay as text. An
# error here would turn the whole document into unredacted text.
def _int(digits):
    return int(digits) if len(digits) <= 300 else digits


def _float(digits):
    number = float(digits)
    return number if math.isfinite(number) else digits


class _NestedJson:
    """Redacts by field name inside the JSON text that a parsed payload holds.

    Tool results and tool-call arguments are often JSON inside a JSON string,
    where serialize_capture sees one long string and no field names. A string
    with nothing secret in it is returned as it is. One that cannot be checked
    within the limits becomes a marker. Text that is not JSON is not searched.
    """

    def __init__(self, capture):
        self.capture = capture
        self.redacted = False
        self.truncated = False
        self.changes = 0
        self.chars = MAX_TEXT_CHARS
        self.secret = {}

    def clean(self, value, depth=0, level=0):
        """`value` with its JSON text checked; `level` is how many texts it is inside."""
        if type(value) is str:
            return self._text(value, depth, level) if value.lstrip()[:1] in ("{", "[") else value
        if type(value) not in (dict, list):
            return value
        if level == 0:
            if depth > self.capture.max_depth:
                return value  # serialize_capture drops it
        elif depth > MAX_TEXT_DEPTH:
            raise RecursionError
        if type(value) is list:
            return [self.clean(item, depth + 1, level) for item in value]
        return {
            key: self._field(item, level) if self._is_secret(key) else self.clean(item, depth + 1, level)
            for key, item in value.items()
        }

    def _field(self, item, level):
        if level == 0:
            return item  # serialize_capture redacts it
        self.redacted = True
        self.changes += 1
        return "[redacted]"

    def _text(self, text, depth, level):
        before = self.changes
        if level >= MAX_TEXT_LEVELS or len(text) > self.chars:
            return self._marker()
        self.chars -= len(text)
        hidden = []

        def pairs(items):
            result = dict(items)
            if len(result) != len(items):
                # A repeated name: the text also holds the values dict() dropped.
                hidden.extend(item for key, item in items if item is not result[key])
            return result

        try:
            try:
                value = _loads(text.strip(), pairs)
            except ValueError:
                return text  # not JSON
            value = self.clean(value, depth + 1, level + 1)
            for item in hidden:
                self.clean(item, depth + 1, level + 1)
            return text if self.changes == before else json.dumps(value, ensure_ascii=False)
        except RecursionError:
            return self._marker()

    def _marker(self):
        self.truncated = True
        self.changes += 1
        return "[truncated]"

    def _is_secret(self, key):
        if key not in self.secret:
            self.secret[key] = self.capture.is_secret(key)
        return self.secret[key]

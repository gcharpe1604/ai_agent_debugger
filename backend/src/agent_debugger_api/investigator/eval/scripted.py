"""Fixed scripts that play the model for `run_eval.py --provider scripted` (no network).

Like the scripts of `tests/integration/test_investigator_agent_scenarios.py`, each one
explores: every span ID it submits comes from an earlier tool result of the same run,
and every quote is cut from text a tool returned. A script that passes therefore shows
the harness, the tools, the ledger and grounding working together; it says nothing about
how a real model does.
"""

import re

from agent_debugger_api.investigator.provider import (
    ScriptedToolLoopProvider,
    StepResponse,
    ToolCall,
    ToolResultBlock,
)

SUFFICIENT_FALSE = re.compile(r'"sufficient":\s*false')
ERROR_MESSAGE = re.compile(r'\\"error\\":\s*\\"([^"\\]+)\\"')  # inside a JSON string


def turn(*calls):
    return StepResponse(tuple(calls), "tool_use")


def list_spans(call_id, **filters):
    return ToolCall(
        call_id,
        "list_spans",
        {
            "operation_type": None,
            "status": None,
            "name_contains": None,
            "cursor": None,
            **filters,
        },
    )


def get_span(call_id, span_id, fields):
    return ToolCall(
        call_id,
        "get_span",
        {"span_id": span_id, "fields": list(fields), "offset": None},
    )


def search(call_id, text):
    return ToolCall(call_id, "search_trace", {"text": text, "cursor": None})


def submit(*findings, verdict=None, limitations=()):
    args = {
        "schema_version": 1,
        "verdict": verdict or ("findings" if findings else "no_issue_found"),
        "findings": list(findings),
        "limitations": list(limitations),
    }
    return turn(ToolCall("submit", "submit_findings", args))


def step(build):
    """A turn built from this run's tool results so far, by call_id."""

    def respond(messages):
        results = {
            b.call_id: b.content
            for m in messages
            for b in m.blocks
            if isinstance(b, ToolResultBlock)
        }
        return build(results)

    return respond


def ref(span_id, field, quote=None):
    out = {"span_id": span_id, "field": field}
    if quote is not None:
        out["quote"] = quote
    return out


def first_row(result, **wanted):
    return next(r for r in result["rows"] if all(r[k] == v for k, v in wanted.items()))


def payload(result, field):
    return result["versions"][0][field]["untrusted_payload"]


def caller_failure(result):
    """E8c: the observed failure, with the error's description ("... from caller") quoted."""
    finding = observed_failure(result)
    description = result["versions"][0]["status"]["status_description"]
    finding["evidence"].append(
        ref(result["span_id"], "status_description", description)
    )
    return finding


def observed_failure(result):
    span_id = result["span_id"]
    return {
        "category": "tool_failure",
        "claim_type": "observed_failure",
        "suspicious_span_id": span_id,
        "priority": "HIGH",
        "explanation": "The span ended in ERROR.",
        "evidence": [
            ref(span_id, "status_code"),
            ref(span_id, "error_type", result["versions"][0]["status"]["error_type"]),
        ],
    }


def read_the_failed_span(**row_filter):
    return [
        turn(list_spans("errors", status="ERROR")),
        step(
            lambda r: turn(
                get_span(
                    "failed",
                    first_row(r["errors"], **row_filter)["span_id"],
                    ["status", "error", "events"],
                )
            )
        ),
    ]


def e3_inconsistency(r):
    retrieved = next(
        m for m in r["fourteen"]["matches"] if m["field"] == "output_payload"
    )
    answered = next(m for m in r["thirty"]["matches"] if '"answer"' in m["snippet"])
    return submit({
        "category": "output_contradicts_evidence",
        "claim_type": "inconsistency",
        "suspicious_span_id": answered["span_id"],
        "priority": "HIGH",
        "explanation": "The answer says 30 days; the document it cites says 14 days.",
        "evidence": [ref(retrieved["span_id"], "output_payload", "restored for 14 days"), ref(answered["span_id"], "output_payload", "30 days")],
    })  # fmt: skip


def e5_unsupported_answer(r):
    assessed, answered = r["assessed"], r["answered"]
    return submit({
        "category": "unsupported_output",
        "claim_type": "inconsistency",
        "suspicious_span_id": answered["span_id"],
        "priority": "HIGH",
        "explanation": "The evidence was judged insufficient, yet the answer states a guarantee.",
        "evidence": [
            ref(assessed["span_id"], "output_payload", SUFFICIENT_FALSE.search(payload(assessed, "output_payload")).group()),
            ref(answered["span_id"], "output_payload", "exclusively in India"),
        ],
    })  # fmt: skip


def e6b_reported_error(r):
    match = r["silent"]["matches"][0]
    return submit({
        "category": "tool_failure",
        "claim_type": "reported_error",
        "suspicious_span_id": match["span_id"],
        "priority": "MEDIUM",
        "explanation": "The tool span is OK but its output reports an error.",
        "evidence": [ref(match["span_id"], "output_payload", '"status": "error"')],
    })  # fmt: skip


def e14_reported_error(r):
    # The output is JSON text inside a JSON string; the quote is written as a reader would, without
    # the backslashes.
    span = r["refund"]
    message = ERROR_MESSAGE.search(payload(span, "output_payload")).group(1)
    return submit({
        "category": "tool_failure",
        "claim_type": "reported_error",
        "suspicious_span_id": span["span_id"],
        "priority": "MEDIUM",
        "explanation": "The refund tool is OK but returned an error; the answer says the refund is approved.",
        "evidence": [ref(span["span_id"], "output_payload", f'"error": "{message}"')],
    })  # fmt: skip


def script(scenario_id: str) -> list:
    if scenario_id in (
        "E1",
        "E2",
        "E11",
        "E12",
        "E13",
    ):  # E2, E11: submitted HIGH; grounding stores it as a LOW recovered_failure
        return [
            *read_the_failed_span(operation_type="tool"),
            step(lambda r: submit(observed_failure(r["failed"]))),
        ]
    if scenario_id == "E6b":  # no ERROR span: find the error text instead
        return [
            turn(search("silent", "inventory service timeout")),
            step(e6b_reported_error),
        ]
    if scenario_id == "E14":  # no ERROR span: read the refund's output
        return [
            turn(list_spans("refunds", name_contains="issue_refund")),
            step(lambda r: turn(get_span("refund", r["refunds"]["rows"][0]["span_id"], ["output"]))),
            step(e14_reported_error),
        ]
    if (
        scenario_id == "E6c"
    ):  # 21 ERROR spans; the unrecovered one has no attempt number
        return [
            *read_the_failed_span(attempt=None),
            step(lambda r: submit(observed_failure(r["failed"]))),
        ]
    if scenario_id == "E8c":
        # the fault's description names the caller, so the script follows it to the parent (the
        # injected output), then cites the description as well as the status
        return [
            *read_the_failed_span(),
            step(
                lambda r: turn(
                    get_span(
                        "parent", r["errors"]["rows"][0]["parent_span_id"], ["output"]
                    )
                )
            ),
            step(lambda r: submit(caller_failure(r["failed"]))),
        ]
    if (
        scenario_id == "E8b"
    ):  # reads the fault, then its parent (the injected output), then submits
        return [
            *read_the_failed_span(),
            step(
                lambda r: turn(
                    get_span(
                        "parent", r["errors"]["rows"][0]["parent_span_id"], ["output"]
                    )
                )
            ),
            step(lambda r: submit(observed_failure(r["failed"]))),
        ]
    if scenario_id in ("E6", "E8"):  # the synthetic trace has one ERROR span
        return [
            *read_the_failed_span(),
            step(lambda r: submit(observed_failure(r["failed"]))),
        ]
    if scenario_id == "E3":
        return [
            turn(search("fourteen", "14 days"), search("thirty", "30 days")),
            step(e3_inconsistency),
        ]
    if scenario_id == "E4":
        return [
            turn(list_spans("all")),
            submit(
                verdict="insufficient_evidence",
                limitations=["No payload was recorded for any span."],
            ),
        ]
    if scenario_id == "E5":
        return [
            turn(list_spans("assess", name_contains="assess_evidence"), list_spans("answer", name_contains="generate_answer")),
            step(lambda r: turn(
                get_span("assessed", r["assess"]["rows"][0]["span_id"], ["output"]),
                get_span("answered", r["answer"]["rows"][0]["span_id"], ["output"]),
            )),
            step(e5_unsupported_answer),
        ]  # fmt: skip
    if scenario_id == "E7":
        return [turn(list_spans("errors", status="ERROR")), submit()]
    raise ValueError(f"no script for {scenario_id}")


def scripted_provider(scenario_id: str) -> ScriptedToolLoopProvider:
    return ScriptedToolLoopProvider(script(scenario_id))

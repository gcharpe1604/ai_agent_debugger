"""Real model calls for the investigator tool loop (Bedrock or Anthropic). Costs a few cents; nothing is stored.

    part 1 (bare)   one call: the submit_findings tool with strict: true, forced by the tool
                    choice, thinking disabled. Prints stop reason, usage and latency.
    part 2 (agent)  a schema warm-up, then one full AgentInvestigator run on a stored trace in
                    scripts/fixtures (--scenario TOOL-03, the default, TOOL-07 or RAG-04; in-memory stores, no database).
                    Prints outcome, findings, grounding codes, turns, tool calls, tokens and latency.

Run from the repo root:

    uv run --project backend --locked python scripts/investigator_smoke.py
    uv run --project backend --locked python scripts/investigator_smoke.py --only bare
    uv run --project backend --locked python scripts/investigator_smoke.py --only agent
    uv run --project backend --locked python scripts/investigator_smoke.py --provider anthropic --show-error
    uv run --project backend --locked python scripts/investigator_smoke.py --provider anthropic --only agent --verbose

--provider bedrock | anthropic; default INVESTIGATOR_PROVIDER when it names one of them, else bedrock.

Environment, bedrock: AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key, read by boto3) or any credentials
of the default AWS chain; AWS_REGION (default us-east-1); INVESTIGATOR_MODEL_ID (default: the
Claude Haiku 5.5 US inference profile).
Environment, anthropic: ANTHROPIC_API_KEY (read by the SDK); INVESTIGATOR_MODEL_ID (default claude-haiku-5-5).

--verbose adds, for the agent run, one line per candidate finding (claim type, priority, suspect, the
grounding codes) and one per evidence reference (span, field, key, event index, quote length), each
with whether the overview showed the span and whether a tool returned it, and one per relation (type,
endpoints, kept or dropped). Quotes and explanations
are never printed, only their length.

Never printed: the key, prompts, payloads, the model's text or findings. The provider's error
message only with --show-error, and only for a failed bare call: error class, HTTP status and message.

Exit codes:
  0 ok              3 credentials rejected or missing   6 throttled
  1 other failure   4 no access to this model            7 timeout or service unavailable
                    5 model not found in this region / request rejected
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from agent_debugger_api.contracts import SpanRecord
from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator.attempts import InMemoryAttemptStore
from agent_debugger_api.investigator import anthropic_messages
from agent_debugger_api.investigator.bedrock_converse import (
    READ_TIMEOUT_S,
    THINKING_OFF,
    BedrockToolLoopProvider,
    error_kind,
    tool_config,
)
from agent_debugger_api.investigator.bedrock_provider import make_client
from agent_debugger_api.investigator.engine_agent import AgentInvestigator, GroundingTrace
from agent_debugger_api.investigator.grounding import LedgerEvidence, relation_supported
from agent_debugger_api.investigator.provider import ToolChoice
from agent_debugger_api.investigator.schema import SUBMIT_FINDINGS, submit_findings_tool
from agent_debugger_api.investigator.warmup import warm_up
from agent_debugger_api.trace_writer.content_hash import content_hash

FIXTURES = {
    "TOOL-03": Path(__file__).parent / "fixtures" / "tool_03_trace.json",  # a tool call fails, the run fails
    "TOOL-07": Path(__file__).parent / "fixtures" / "tool_07_trace.json",  # a tool call fails, its retry succeeds
    "RAG-04": Path(__file__).parent / "fixtures" / "rag_04_trace.json",  # every span OK; the answer contradicts the document it cites
}
FIXTURE = FIXTURES["TOOL-03"]

ACCESS_DENIED = (
    "access denied: the credentials work but may not call this model. Check, in this order: "
    "(1) model access: open the model in the Bedrock model catalog in this region and finish any step it shows "
    "(Anthropic models ask for a one-time use-case form); "
    "(2) AWS Marketplace: Anthropic models are sold through Marketplace, so the first call needs "
    "aws-marketplace:Subscribe and aws-marketplace:ViewSubscriptions and a valid payment method on the account, "
    "and promotional credits may not cover them; "
    "(3) the key or role allows bedrock:InvokeModel on the inference profile and on the model in every region the profile routes to"
)
MESSAGES = {
    "auth": (3, "credentials rejected or missing: set AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key, not expired, made in this region) or configure AWS credentials"),
    "AccessDeniedException": (4, ACCESS_DENIED),
    "ResourceNotFoundException": (5, "model not found: check INVESTIGATOR_MODEL_ID and that the inference profile exists in AWS_REGION (aws bedrock list-inference-profiles)"),
    "ValidationException": (5, "request rejected: a model ID that is wrong for this region, a model called without its inference profile, a tool schema the model refuses, or a model that does not accept thinking disabled"),
    "ModelNotReadyException": (7, "model not ready: retry in a minute"),
    "EndpointConnectionError": (5, "cannot reach bedrock-runtime in AWS_REGION: check the region name and the network"),
    "rate_limited": (6, "throttled: wait a minute and retry; new accounts start with low quotas"),
    "timeout": (7, "timed out: retry; the first call with strict tools can compile for up to ~90 s"),
    "unavailable": (7, "Bedrock unavailable: retry later"),
}
ANTHROPIC_MESSAGES = {
    "AuthenticationError": (3, "key rejected or missing: set ANTHROPIC_API_KEY to a valid Claude API key"),
    "auth": (3, "key rejected or not allowed to use this model: check ANTHROPIC_API_KEY and its workspace"),
    "PermissionDeniedError": (4, "permission denied: the key's workspace or organization may not use this model"),
    "NotFoundError": (5, "model not found: check INVESTIGATOR_MODEL_ID (claude-haiku-5-5)"),
    "BadRequestError": (5, "request rejected: a tool schema the model refuses, a parameter it does not accept, or no credit balance (rerun with --show-error)"),
    "rate_limited": (6, "rate limited: wait a minute and retry"),
    "timeout": (7, "timed out: retry; the first call with strict tools can take longer"),
    "unavailable": (7, "Anthropic API unavailable or overloaded: retry later"),
}


def describe_failure(kind: str, code: str, provider: str = "bedrock") -> tuple[int, str]:
    """(exit code, one line) for an error kind and code. Never includes provider text."""
    table = ANTHROPIC_MESSAGES if provider == "anthropic" else MESSAGES
    exit_code, line = table.get(code) or table.get(kind) or (1, "failed")
    return exit_code, f"error: {line} [kind={kind} code={code}]"


def error_details(error: BaseException) -> str:
    """For --show-error: class, HTTP status and the provider's own message. Nothing from the request."""
    status = getattr(error, "status_code", None)
    message = getattr(error, "message", None)
    response = getattr(error, "response", None)
    if isinstance(response, dict):  # botocore ClientError
        status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
        message = (response.get("Error") or {}).get("Message")
    return f"provider error: class={type(error).__name__} status={status} message={message}"


SMOKE_PROMPT = "Smoke test. There is no trace. Submit no findings."


def bare_call_anthropic(client, model_id: str, show_error: bool = False) -> int:
    """One forced, strict submit_findings call straight to the Messages API."""
    started = time.monotonic()
    try:
        response = client.messages.create(
            model=model_id,
            max_tokens=512,
            messages=[{"role": "user", "content": [{"type": "text", "text": SMOKE_PROMPT}]}],
            tools=anthropic_messages.tools_param([submit_findings_tool()]),
            tool_choice=anthropic_messages.tool_choice_param(ToolChoice(SUBMIT_FINDINGS)),
            thinking=dict(anthropic_messages.THINKING_OFF),  # as the adapter sends on every call
        )
    except Exception as error:  # noqa: BLE001
        exit_code, line = describe_failure(*anthropic_messages.error_kind(error), provider="anthropic")
        print(line)
        if show_error:
            print(error_details(error))
        return exit_code
    elapsed_ms = int((time.monotonic() - started) * 1000)
    usage = getattr(response, "usage", None)
    called = [block.name for block in response.content if getattr(block, "type", None) == "tool_use"]
    print(f"bare: ok stop_reason={response.stop_reason} tool_called={called == [SUBMIT_FINDINGS]} latency_ms={elapsed_ms}")
    print(
        f"bare: input_tokens={getattr(usage, 'input_tokens', None)} output_tokens={getattr(usage, 'output_tokens', None)} "
        f"cache_read_input_tokens={getattr(usage, 'cache_read_input_tokens', None)} "
        f"cache_creation_input_tokens={getattr(usage, 'cache_creation_input_tokens', None)}"
    )
    return 0


def bare_call(client, model_id: str, show_error: bool = False) -> int:
    """One forced, strict submit_findings call straight to Converse."""
    started = time.monotonic()
    try:
        response = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": SMOKE_PROMPT}]}],
            toolConfig=tool_config([submit_findings_tool()], ToolChoice(SUBMIT_FINDINGS)),
            inferenceConfig={"maxTokens": 512, "temperature": 0},
            additionalModelRequestFields=THINKING_OFF,  # as the adapter sends on every call
        )
    except Exception as error:  # noqa: BLE001
        exit_code, line = describe_failure(*error_kind(error))
        print(line)
        if show_error:
            print(error_details(error))
        return exit_code
    elapsed_ms = int((time.monotonic() - started) * 1000)
    usage = response.get("usage") or {}
    content = ((response.get("output") or {}).get("message") or {}).get("content") or []
    called = [block["toolUse"].get("name") for block in content if isinstance(block, dict) and "toolUse" in block]
    print(f"bare: ok stopReason={response.get('stopReason')} tool_called={called == [SUBMIT_FINDINGS]} latency_ms={elapsed_ms}")
    print(
        f"bare: inputTokens={usage.get('inputTokens')} outputTokens={usage.get('outputTokens')} "
        f"cacheReadInputTokens={usage.get('cacheReadInputTokens')} cacheWriteInputTokens={usage.get('cacheWriteInputTokens')}"
    )
    return 0


def load_fixture(path: Path = FIXTURE) -> list[SpanRecord]:
    with open(path, encoding="utf-8") as handle:
        return [SpanRecord.model_validate(span) for span in json.load(handle)["spans"]]


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def describe_grounding(trace: GroundingTrace) -> list[str]:
    """The --verbose lines for one grounded run. IDs, field names, codes and lengths only: no recorded or model text."""
    shown = set(trace.overview.shown_span_ids)
    returned = {span_id for call in trace.ledger.calls if call.tool != "overview" for span_id in call.span_ids}
    kept = {finding.candidate_index: finding for finding in trace.grounded.findings}
    evidence = LedgerEvidence(trace.index, trace.ledger)
    lines = [
        f"verbose: verdict={trace.output.verdict} candidates={len(trace.output.findings)} "
        f"overview_spans={len(shown)} tool_returned_spans={len(returned)}"
    ]
    for number, candidate in enumerate(trace.output.findings):
        codes = [
            f"{entry.code}({'kept' if entry.kept else 'rejected'})"
            for entry in trace.grounded.report
            if entry.candidate_index == number
        ]
        result = f"kept claim_type={kept[number].claim_type} priority={kept[number].priority}" if number in kept else "rejected"
        suspect = candidate.suspicious_span_id
        where = f" overview={_yes(suspect in shown)} tool={_yes(suspect in returned)}" if suspect else ""
        lines.append(
            f"candidate {number}: claim_type={candidate.claim_type} priority={candidate.priority} "
            f"suspicious_span_id={suspect}{where} -> {result} codes={codes}"
        )
        for ref_number, ref in enumerate(candidate.evidence):
            lines.append(
                f"  evidence {ref_number}: span_id={ref.span_id} field={ref.field} key={ref.key} "
                f"event_index={ref.event_index} content_hash={ref.content_hash} "
                f"quote_len={None if ref.quote is None else len(ref.quote)} "
                f"overview={_yes(ref.span_id in shown)} tool={_yes(ref.span_id in returned)}"
            )
        for rel_number, relation in enumerate(candidate.relations):
            lines.append(
                f"  relation {rel_number}: type={relation.kind} from={relation.from_span_id} to={relation.to_span_id} "
                f"-> {'kept' if relation_supported(evidence, relation) else 'dropped'}"
            )
    return lines


def agent_run(provider, records: list[SpanRecord], provider_name: str = "bedrock", verbose: bool = False) -> int:
    """Warm-up, then one whole investigation of the fixture trace."""
    warm = warm_up(provider)
    print(f"warm-up: ok={warm.ok} latency_ms={warm.latency_ms} cold={warm.cold} stop_reason={warm.stop_reason} error_kind={warm.error_kind}")

    traces = InMemoryTraceStore(content_hash)
    traces.insert_spans(records)
    started = time.monotonic()
    traced: list[GroundingTrace] = []
    investigator = AgentInvestigator(traces, provider, InMemoryAttemptStore(), on_grounded=traced.append if verbose else None)
    attempt = investigator.investigate(records[0].project_id, records[0].trace_id)
    wall_ms = int((time.monotonic() - started) * 1000)

    print(f"agent: status={attempt.status} outcome={attempt.outcome} failure_code={attempt.failure_code} failure_detail={attempt.failure_detail or None}")
    kept = [entry.code for entry in attempt.grounding_report if entry.kept]
    rejected = [entry.code for entry in attempt.grounding_report if not entry.kept]
    print(f"agent: candidates={attempt.candidate_count} findings={len(attempt.findings)} adjusted={kept} rejected={rejected}")
    print(f"agent: kept={[(finding.claim_type, finding.priority) for finding in attempt.findings]}")
    print(f"agent: turns={attempt.turns} tool_calls={attempt.tool_calls} forced_submit={attempt.forced_submit} forced_reason={attempt.forced_reason}")
    print(
        f"agent: input_tokens={attempt.input_tokens} output_tokens={attempt.output_tokens} "
        f"cache_read_tokens={attempt.cache_read_tokens} cache_write_tokens={attempt.cache_write_tokens}"
    )
    print(f"agent: model_latency_ms={attempt.latency_ms} wall_ms={wall_ms}")
    for trace in traced:
        for line in describe_grounding(trace):
            print(line)
    if attempt.status == "completed":
        return 0
    if attempt.failure_code == "provider_error":
        exit_code, line = describe_failure(attempt.failure_detail or "", "", provider_name)
        print(line)
        return exit_code
    return 1


def main(argv: list[str] | None = None, *, client=None) -> int:
    env_choice = (os.environ.get("INVESTIGATOR_PROVIDER") or "").strip().lower()
    parser = argparse.ArgumentParser(description="Smoke calls for the investigator tool loop.")
    parser.add_argument("--provider", choices=("bedrock", "anthropic"), default=env_choice if env_choice in ("bedrock", "anthropic") else "bedrock")
    parser.add_argument("--scenario", choices=tuple(FIXTURES), default="TOOL-03", help="the stored trace the agent run investigates")
    parser.add_argument("--only", choices=("bare", "agent"), help="run one part (default: both, bare first)")
    parser.add_argument("--show-error", action="store_true", help="on a failed bare call, also print the error class, HTTP status and the provider's message")
    parser.add_argument("--verbose", action="store_true", help="agent run: one line per candidate and per evidence reference (no quotes, no payload text)")
    args = parser.parse_args(argv)

    if args.provider == "anthropic":
        if client is None and not (os.environ.get("ANTHROPIC_API_KEY") or "").strip():
            print("error: ANTHROPIC_API_KEY is not set")
            return 3
        provider = anthropic_messages.AnthropicToolLoopProvider.from_env(client=client or make_anthropic_client())
        print(f"provider=anthropic model_id={provider.model_id} auth=ANTHROPIC_API_KEY")
        bare = bare_call_anthropic
    else:
        provider = BedrockToolLoopProvider.from_env(client=client or make_client(os.environ.get("AWS_REGION") or "us-east-1", READ_TIMEOUT_S))
        auth = "bearer token (AWS_BEARER_TOKEN_BEDROCK)" if os.environ.get("AWS_BEARER_TOKEN_BEDROCK") else "default AWS credential chain"
        print(f"model_id={provider.model_id} region={provider.region} auth={auth}")
        bare = bare_call

    if args.only != "agent":
        exit_code = bare(provider._client, provider.model_id, args.show_error)
        if exit_code:
            return exit_code
    if args.only != "bare":
        return agent_run(provider, load_fixture(FIXTURES[args.scenario]), args.provider, args.verbose)
    return 0


def make_anthropic_client():
    return anthropic_messages.make_client()


if __name__ == "__main__":
    sys.exit(main())

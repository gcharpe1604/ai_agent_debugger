"""Real Bedrock calls for the investigator tool loop. Costs a few cents; nothing is stored.

    part 1 (bare)   one Converse call: the submit_findings tool with strict: true, forced by
                    toolChoice. Prints stop reason, usage and latency.
    part 2 (agent)  a schema warm-up, then one full AgentInvestigator run on the TOOL-03 trace
                    in scripts/fixtures/tool_03_trace.json (in-memory stores, no database).
                    Prints outcome, findings, grounding codes, turns, tool calls, tokens and latency.

Run from the repo root:

    uv run --project backend --locked python scripts/investigator_smoke.py
    uv run --project backend --locked python scripts/investigator_smoke.py --only bare
    uv run --project backend --locked python scripts/investigator_smoke.py --only agent

Environment: AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key, read by boto3) or any credentials of
the default AWS chain; AWS_REGION (default us-east-1); INVESTIGATOR_MODEL_ID (default: the
Claude Haiku 5.5 US inference profile).

Never printed: the key, prompts, payloads, the model's text or findings, the provider's error message.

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
from agent_debugger_api.investigator.bedrock_converse import (
    READ_TIMEOUT_S,
    THINKING_OFF,
    BedrockToolLoopProvider,
    error_kind,
    tool_config,
)
from agent_debugger_api.investigator.bedrock_provider import make_client
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.provider import ToolChoice
from agent_debugger_api.investigator.schema import SUBMIT_FINDINGS, submit_findings_tool
from agent_debugger_api.investigator.warmup import warm_up
from agent_debugger_api.trace_writer.content_hash import content_hash

FIXTURE = Path(__file__).parent / "fixtures" / "tool_03_trace.json"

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


def describe_failure(kind: str, code: str) -> tuple[int, str]:
    """(exit code, one line) for an error kind and AWS code. Never includes provider text."""
    exit_code, line = MESSAGES.get(code) or MESSAGES.get(kind) or (1, "failed")
    return exit_code, f"error: {line} [kind={kind} code={code}]"


def bare_call(client, model_id: str) -> int:
    """One forced, strict submit_findings call straight to Converse."""
    started = time.monotonic()
    try:
        response = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": "Smoke test. There is no trace. Submit no findings."}]}],
            toolConfig=tool_config([submit_findings_tool()], ToolChoice(SUBMIT_FINDINGS)),
            inferenceConfig={"maxTokens": 512, "temperature": 0},
            additionalModelRequestFields=THINKING_OFF,  # as the adapter sends on every call
        )
    except Exception as error:  # noqa: BLE001
        exit_code, line = describe_failure(*error_kind(error))
        print(line)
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


def agent_run(provider, records: list[SpanRecord]) -> int:
    """Warm-up, then one whole investigation of the fixture trace."""
    warm = warm_up(provider)
    print(f"warm-up: ok={warm.ok} latency_ms={warm.latency_ms} cold={warm.cold} stop_reason={warm.stop_reason} error_kind={warm.error_kind}")

    traces = InMemoryTraceStore(content_hash)
    traces.insert_spans(records)
    started = time.monotonic()
    attempt = AgentInvestigator(traces, provider, InMemoryAttemptStore()).investigate(records[0].project_id, records[0].trace_id)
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
    if attempt.status == "completed":
        return 0
    if attempt.failure_code == "provider_error":
        exit_code, line = describe_failure(attempt.failure_detail or "", "")
        print(line)
        return exit_code
    return 1


def main(argv: list[str] | None = None, *, client=None) -> int:
    parser = argparse.ArgumentParser(description="Bedrock smoke calls for the investigator tool loop.")
    parser.add_argument("--only", choices=("bare", "agent"), help="run one part (default: both, bare first)")
    args = parser.parse_args(argv)

    provider = BedrockToolLoopProvider.from_env(client=client or make_client(os.environ.get("AWS_REGION") or "us-east-1", READ_TIMEOUT_S))
    auth = "bearer token (AWS_BEARER_TOKEN_BEDROCK)" if os.environ.get("AWS_BEARER_TOKEN_BEDROCK") else "default AWS credential chain"
    print(f"model_id={provider.model_id} region={provider.region} auth={auth}")

    if args.only != "agent":
        exit_code = bare_call(provider._client, provider.model_id)
        if exit_code:
            return exit_code
    if args.only != "bare":
        return agent_run(provider, load_fixture())
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Pick the investigator provider from the settings (`config.InvestigatorSettings`: environment, then `.env`).

    INVESTIGATOR_MODE      agent (default) | single
    INVESTIGATOR_PROVIDER  agent:  scripted (default) | anthropic | bedrock
                           single: scripted (default) | bedrock

`agent` is the tool loop (`engine_agent.py`); `single` is the one-call path
(`engine.py`), kept reachable until the loop has passed its evaluation
(`investigator-agent.md` D11).

`bedrock` means a different adapter in each mode. In `single` it is the
one-call `bedrock_provider.py`. In `agent` it is the Converse tool-loop adapter
(`bedrock_converse.py`, spec §10.2; model from INVESTIGATOR_MODEL_ID).
`anthropic` (agent mode only) is the Messages API tool-loop adapter
(`anthropic_messages.py`, spec §10.3; key from ANTHROPIC_API_KEY), the
production provider until Bedrock is enabled on the AWS account.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence

from ..config import get_investigator_settings
from .provider import (
    InvestigatorProvider,
    Message,
    ScriptedProvider,
    StepResponse,
    ToolCall,
    ToolChoice,
    ToolLoopProvider,
    ToolResultBlock,
)
from .schema import SUBMIT_FINDINGS
from .tools import ToolDef

NO_MODEL = "No model was called: INVESTIGATOR_PROVIDER is 'scripted'."

# What the default single-call provider answers to every call: it abstains, and says why.
SCRIPTED_DEFAULT_OUTPUT = {
    "schema_version": 1,
    "verdict": "insufficient_evidence",
    "findings": [],
    "limitations": [NO_MODEL],
}


class ProviderNotConfigured(Exception):
    """The chosen provider cannot be built here. The message never repeats a setting's value."""


def _environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return get_investigator_settings().environ() if environ is None else environ


def _export_aws(env: Mapping[str, str]) -> None:
    """Give boto3 the AWS settings: it takes its credentials from the process environment only.

    A variable that is already set there stays, also when it is empty.
    """
    for name, value in env.items():
        if name.startswith("AWS_"):
            os.environ.setdefault(name, value)


def mode_from_env(environ: Mapping[str, str] | None = None) -> str:
    env = _environ(environ)
    mode = (env.get("INVESTIGATOR_MODE") or "agent").strip().lower()
    if mode not in ("agent", "single"):
        raise ProviderNotConfigured("INVESTIGATOR_MODE must be 'agent' or 'single'")
    return mode


def provider_from_env(environ: Mapping[str, str] | None = None) -> InvestigatorProvider:
    """The single-call provider."""
    env = _environ(environ)
    choice = (env.get("INVESTIGATOR_PROVIDER") or "scripted").strip().lower()
    if choice == "scripted":
        return ScriptedProvider([SCRIPTED_DEFAULT_OUTPUT], repeat_last=True)
    if choice == "bedrock":
        from .bedrock_provider import BedrockProvider

        if environ is None:
            _export_aws(env)
        return BedrockProvider.from_env(env)
    raise ValueError("INVESTIGATOR_PROVIDER must be 'bedrock' or 'scripted'")


class ScriptedReader:
    """The default tool-loop provider: no model. It reads a little, then abstains.

        turn 1  list_spans with status ERROR
        turn 2  get_span on the first span that returned, when there is one
        last    submit_findings: insufficient_evidence, with `NO_MODEL` as the limitation

    It keeps no state: each answer is decided from the messages of that call,
    so one instance serves every attempt. It runs the real tools, ledger, step
    log and grounding without making a claim about the trace.
    """

    name = "stub-scripted-loop"
    model_id = "scripted-1"

    def step(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolDef],
        tool_choice: ToolChoice,
        max_tokens: int,
    ) -> StepResponse:
        results = [
            block for message in messages for block in message.blocks if isinstance(block, ToolResultBlock)
        ]
        if tool_choice.name is None and not results:
            call = ToolCall(
                "scripted-1",
                "list_spans",
                {"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None},
            )
            return StepResponse((call,), "tool_use")
        if tool_choice.name is None and len(results) == 1:
            rows = results[0].content.get("rows") or []
            if rows:
                call = ToolCall(
                    "scripted-2",
                    "get_span",
                    {"span_id": rows[0]["span_id"], "fields": ["status", "input", "output", "error"], "offset": None},
                )
                return StepResponse((call,), "tool_use")
        return StepResponse((ToolCall("scripted-submit", SUBMIT_FINDINGS, dict(SCRIPTED_DEFAULT_OUTPUT)),), "tool_use")


def loop_provider_from_env(environ: Mapping[str, str] | None = None) -> ToolLoopProvider:
    """The tool-loop provider."""
    env = _environ(environ)
    choice = (env.get("INVESTIGATOR_PROVIDER") or "scripted").strip().lower()
    if choice == "scripted":
        return ScriptedReader()
    if choice == "bedrock":
        from . import bedrock_converse  # imported here: boto3 loads only when Bedrock is chosen

        try:
            if environ is None:
                _export_aws(env)
            return bedrock_converse.provider_from_env(env)
        except Exception as error:  # e.g. a region name boto3 refuses
            # The type only: the message can repeat a setting's value.
            raise ProviderNotConfigured(f"the bedrock client could not be built ({type(error).__name__})") from None
    if choice == "anthropic":
        from . import anthropic_messages  # imported here: the SDK loads only when chosen

        try:
            return anthropic_messages.provider_from_env(env)
        except Exception as error:  # e.g. no ANTHROPIC_API_KEY
            raise ProviderNotConfigured(f"the anthropic client could not be built ({type(error).__name__})") from None
    raise ProviderNotConfigured("INVESTIGATOR_PROVIDER must be 'anthropic', 'bedrock' or 'scripted'")

"""The support agent: one user message = one agent turn = one trace."""

import json

from ai_agent_debugger_sdk import TraceSession

from .orders import get_order
from .policies import search_policy
from .telemetry import AGENT_PAYLOADS, MODEL_PAYLOADS, TOOL_PAYLOADS

MAX_MODEL_TURNS = 4
SYSTEM = (
    "You are a customer support agent for Acme Store. Be polite and brief. "
    "Answer only from tool results: use get_order for anything about an order, and "
    "search_policy for questions about returns, shipping or cancellations. When you report "
    "on an order, give its status and any dates you have. If the tools do not have the "
    "answer, say so. Reply in plain text, without Markdown."
)
NO_ANSWER = "Sorry, I couldn't find an answer to that. Could you rephrase your question?"


def _tool(name, description, argument, argument_description):
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {argument: {"type": "string", "description": argument_description}},
            "required": [argument],
            "additionalProperties": False,
        },
    }


TOOL_SCHEMAS = [
    _tool(
        "get_order",
        "Look up one order: its status, ship date, estimated arrival and carrier.",
        "order_id",
        "The order number, digits only, for example 1042.",
    ),
    _tool(
        "search_policy",
        "Search the store's policies on returns, shipping times and cancellations.",
        "query",
        "What to look for, in a few words.",
    ),
]
TOOLS = {"get_order": get_order, "search_policy": search_policy}


def answer(client, model, message, history=()):
    """(reply, trace ID). The trace ID is None when no trace was delivered."""
    tracing = TraceSession("acme-support", model=model, provider="https://api.anthropic.com")
    with tracing:  # leaving the block sends the trace
        # A new wrapper per turn: each one belongs to this turn's trace.
        create = tracing.wrap_callable(
            client.messages.create, "model", "messages.create", payloads=MODEL_PAYLOADS
        )
        tools = {
            name: tracing.wrap_callable(function, "tool", name, payloads=TOOL_PAYLOADS)
            for name, function in TOOLS.items()
        }

        def support_agent(message):
            messages = [*history, {"role": "user", "content": message}]
            return _run(create, model, tools, messages)

        turn = tracing.wrap_callable(
            support_agent, "agent", "support_agent", payloads=AGENT_PAYLOADS
        )
        reply = turn(message)
    delivered = tracing.exporter is not None and not tracing.exporter.failures
    return reply, tracing.trace_id if delivered else None


def _run(create, model, tools, messages):
    for turn in range(1, MAX_MODEL_TURNS + 1):
        response = create(
            model=model,
            max_tokens=4096,
            system=SYSTEM,
            tools=TOOL_SCHEMAS,
            # The last turn has to be the answer.
            tool_choice={"type": "none" if turn == MAX_MODEL_TURNS else "auto"},
            # A copy: `messages` grows below.
            messages=list(messages),
        )
        calls = [block for block in response.content if block.type == "tool_use"]
        if response.stop_reason != "tool_use" or not calls:
            break
        # Thinking blocks go back unchanged, so the whole content does.
        messages.append({"role": "assistant", "content": response.content})
        messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": json.dumps(tools[call.name](**call.input), ensure_ascii=False),
                    }
                    for call in calls
                ],
            }
        )
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    return text or NO_ANSWER

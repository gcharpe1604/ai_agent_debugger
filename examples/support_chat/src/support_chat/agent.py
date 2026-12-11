"""The support agent: one user message = one agent turn = one trace."""

import json

from ai_agent_debugger_sdk import TraceSession

from .orders import get_order
from .policies import search_policy
from .refunds import issue_refund
from .telemetry import AGENT_PAYLOADS, MODEL_PAYLOADS, TOOL_PAYLOADS

MAX_MODEL_TURNS = 4
# Fixed, so that the demo orders stay inside the 14-day refund window.
TODAY = "11 Dec"
SYSTEM = (
    "You are a customer support agent for Acme Store, handling refunds. Be polite and brief. "
    f"Today is {TODAY}. When a customer asks for a refund, check the order with get_order and "
    "the policy with search_policy, together. If the policy allows it, issue the full refund "
    "with issue_refund straight away, without asking the customer to confirm, then tell them "
    "the outcome and the amount. Answer only from tool results. If the tools do not have the "
    "answer, say so. Amounts are in rupees (₹). Reply in plain text, without Markdown."
)
NO_ANSWER = "Sorry, I couldn't find an answer to that. Could you rephrase your question?"


def _tool(name, description, **arguments):
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                argument: {"type": kind, "description": text}
                for argument, (kind, text) in arguments.items()
            },
            "required": list(arguments),
            "additionalProperties": False,
        },
    }


ORDER_ID = ("string", "The order number, digits only, for example 1042.")
TOOL_SCHEMAS = [
    _tool(
        "get_order",
        "Look up one order: its status, delivery date and amount.",
        order_id=ORDER_ID,
    ),
    _tool(
        "search_policy",
        "Search the store's policies on refunds, shipping times and cancellations.",
        query=("string", "What to look for, in a few words."),
    ),
    _tool(
        "issue_refund",
        "Refund an order to the customer's original payment method.",
        order_id=ORDER_ID,
        amount=("number", "The amount to refund, in rupees."),
    ),
]
TOOLS = {"get_order": get_order, "search_policy": search_policy, "issue_refund": issue_refund}


def answer(client, model, message, history=()):
    """(reply, trace ID, messages): one turn after `history`, the last turn's messages.

    The trace ID is None when no trace was delivered.
    """
    messages = [*history, {"role": "user", "content": message}]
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
            return _run(create, model, tools, messages)

        turn = tracing.wrap_callable(
            support_agent, "agent", "support_agent", payloads=AGENT_PAYLOADS
        )
        reply = turn(message)
    delivered = tracing.exporter is not None and not tracing.exporter.failures
    return reply, tracing.trace_id if delivered else None, messages


def _run(create, model, tools, messages):
    """The reply. Adds everything said and done to `messages`."""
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
    if response.content and not calls:
        messages.append({"role": "assistant", "content": response.content})
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    return text or NO_ANSWER

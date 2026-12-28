"""The scripted model of the controlled runs, and the real one."""

import os

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage


class ScriptedModel(GenericFakeChatModel):
    """Replays messages. No network, no key."""

    model_name: str = "scripted"

    def bind_tools(self, tools, **kwargs):
        return self


def _call(name, order_id, call_id):
    tool_call = {"name": name, "args": {"order_id": order_id}, "id": call_id}
    return AIMessage(content="", tool_calls=[tool_call])


# name -> (the user's message, what the model answers, one message per turn)
SCENARIOS = {
    "success": (
        "Please refund order ORD-100.",
        [
            _call("get_order", "ORD-100", "call-1"),
            _call("issue_refund", "ORD-100", "call-2"),
            AIMessage(content="Your 40 credits for the desk lamp are on their way."),
        ],
    ),
    "failure": (
        "Please refund order ORD-200.",
        # get_order shows 90 days, but the model asks for the refund anyway.
        [_call("get_order", "ORD-200", "call-1"), _call("issue_refund", "ORD-200", "call-2")],
    ),
    "recovered": (
        "Please refund order ORD-300.",
        [
            _call("issue_refund", "ORD-300", "call-1"),
            _call("issue_refund", "ORD-300", "call-2"),
            AIMessage(content="Your 75 credits for the keyboard are on their way."),
        ],
    ),
    "swallowed": (
        "Please refund order ORD-300.",
        [
            _call("issue_refund", "ORD-300", "call-1"),
            # The tool returned an error. The model says the refund went through.
            AIMessage(content="Your refund of 75 credits for the keyboard is approved."),
        ],
    ),
}


def scripted(scenario):
    question, messages = SCENARIOS[scenario]
    return question, ScriptedModel(messages=iter(messages))


def live():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ask calls the real model: set ANTHROPIC_API_KEY, or use `run`.")
    from langchain_anthropic import ChatAnthropic

    name = os.environ.get("AUTO_TRACED_AGENT_MODEL") or "claude-haiku-5-5"
    return ChatAnthropic(model=name, max_tokens=1024)

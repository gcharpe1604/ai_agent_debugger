"""A small refund agent: a chat model that calls tools in a loop.

Nothing here knows about tracing. See __main__.py for the two SDK calls.
"""

from langchain_core.tools import tool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

ORDERS = {
    "ORD-100": {"item": "desk lamp", "amount": 40, "delivered_days_ago": 5},
    "ORD-200": {"item": "office chair", "amount": 180, "delivered_days_ago": 90},
    "ORD-300": {"item": "keyboard", "amount": 75, "delivered_days_ago": 2},
}


class PaymentTimeout(Exception):
    """Worth another attempt: the model is told and may call the tool again."""


class RefundRejected(Exception):
    """Final: it ends the run."""


def build_tools(*, swallow_timeouts=False):
    timeouts = {"ORD-300": 1}  # refunds of this order time out once

    @tool
    def get_order(order_id: str) -> dict:
        """Look up an order by its ID."""
        return ORDERS.get(order_id, {"error": "unknown order"})

    @tool
    def issue_refund(order_id: str) -> dict:
        """Refund an order in full."""
        order = ORDERS[order_id]
        if order["delivered_days_ago"] > 30:
            raise RefundRejected(f"{order_id} was delivered more than 30 days ago")
        if timeouts.get(order_id):
            timeouts[order_id] -= 1
            error = PaymentTimeout("the payment service did not answer in time")
            if swallow_timeouts:
                return {"error": str(error)}
            raise error
        return {"refunded": order["amount"]}

    return [get_order, issue_refund]


def build_agent(model, *, swallow_timeouts=False):
    """`swallow_timeouts`: the refund tool returns a timeout as an ordinary result, so no step fails."""
    tools = build_tools(swallow_timeouts=swallow_timeouts)
    model = model.bind_tools(tools)

    def call_model(state: MessagesState):
        return {"messages": [model.invoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    # A PaymentTimeout goes back to the model as a message; any other error is raised.
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=(PaymentTimeout,)))
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", tools_condition)
    graph.add_edge("tools", "model")
    return graph.compile()

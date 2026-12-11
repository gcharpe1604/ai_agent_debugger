"""What each traced step records: plain data only, as `(input_fn, output_fn)` pairs."""


def _get(block, key):
    return block.get(key) if isinstance(block, dict) else getattr(block, key, None)


def _block(block):
    kind = _get(block, "type")
    if kind == "text":
        return {"text": _get(block, "text")}
    if kind == "tool_use":
        return {"tool_call": _get(block, "name"), "arguments": dict(_get(block, "input"))}
    if kind == "tool_result":
        return {"tool_result": _get(block, "content")}
    return None  # thinking blocks carry no text


def _message(message):
    content = message["content"]
    if not isinstance(content, str):
        content = [item for item in map(_block, content) if item is not None]
    return {"role": message["role"], "content": content}


def _model_input(*, model, messages, **_):
    return {"model": model, "messages": [_message(message) for message in messages]}


def _model_output(response):
    return {
        "stop_reason": response.stop_reason,
        "text": "".join(block.text for block in response.content if block.type == "text"),
        "tool_calls": [
            {"name": block.name, "arguments": dict(block.input)}
            for block in response.content
            if block.type == "tool_use"
        ],
    }


AGENT_PAYLOADS = (lambda message: {"message": message}, lambda reply: {"reply": reply})
MODEL_PAYLOADS = (_model_input, _model_output)
TOOL_PAYLOADS = (lambda **arguments: arguments, lambda result: result)

"""The web app: one page and one chat endpoint."""

import logging
import os
from collections import OrderedDict
from pathlib import Path
from typing import Annotated
from uuid import UUID

import anthropic
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .agent import answer

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_UI_URL = "https://ai-agent-debugger.duckdns.org"
UNAVAILABLE = "Sorry, support chat is unavailable right now. Please try again in a moment."
MAX_CONVERSATIONS = 100
PAGE = Path(__file__).parent / "static" / "index.html"

logger = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    conversation: UUID
    message: Annotated[str, Field(min_length=1, max_length=2000)]


def trace_url(trace_id):
    base = (os.environ.get("DEBUGGER_UI_URL") or DEFAULT_UI_URL).rstrip("/")
    return f"{base}/#/projects/default/runs/{trace_id}"


def create_app(client=None):
    app = FastAPI(title="Acme Store refunds", docs_url=None, redoc_url=None)
    # Kept here, not in the browser: the model needs its own tool calls from earlier
    # turns, or it doubts what it said and does it again. Lost on restart.
    conversations = OrderedDict()

    @app.get("/")
    def page():
        return FileResponse(PAGE)

    @app.post("/api/chat")
    def chat(request: ChatRequest):  # a plain def: the model call blocks, so it runs in a thread
        nonlocal client
        try:
            if client is None:
                client = anthropic.Anthropic(timeout=60.0)
            reply, trace_id, messages = answer(
                client,
                os.environ.get("SUPPORT_MODEL") or DEFAULT_MODEL,
                request.message,
                conversations.get(request.conversation, ()),
            )
        except Exception:
            logger.exception("The support agent failed")
            return JSONResponse({"error": UNAVAILABLE}, status_code=503)
        conversations[request.conversation] = messages
        conversations.move_to_end(request.conversation)
        if len(conversations) > MAX_CONVERSATIONS:
            conversations.popitem(last=False)
        return {"reply": reply, "trace_url": trace_url(trace_id) if trace_id else None}

    return app

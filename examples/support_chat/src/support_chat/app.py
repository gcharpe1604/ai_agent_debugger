"""The web app: one page and one chat endpoint."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import anthropic
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import orders
from .agent import answer

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_UI_URL = "https://ai-agent-debugger.duckdns.org"
UNAVAILABLE = "Sorry, support chat is unavailable right now. Please try again in a moment."
PAGE = Path(__file__).parent / "static" / "index.html"

logger = logging.getLogger(__name__)


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: Annotated[str, Field(min_length=1, max_length=8000)]


class ChatRequest(BaseModel):
    message: Annotated[str, Field(min_length=1, max_length=2000)]
    history: Annotated[list[Turn], Field(max_length=40)] = []


def trace_url(trace_id):
    base = (os.environ.get("DEBUGGER_UI_URL") or DEFAULT_UI_URL).rstrip("/")
    return f"{base}/#/projects/default/runs/{trace_id}"


def create_app(client=None):
    @asynccontextmanager
    async def lifespan(_):
        orders.warm_up()
        yield

    app = FastAPI(title="Acme Store support", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/")
    def page():
        return FileResponse(PAGE)

    @app.post("/api/chat")
    def chat(request: ChatRequest):  # a plain def: the model call blocks, so it runs in a thread
        nonlocal client
        try:
            if client is None:
                client = anthropic.Anthropic(timeout=60.0)
            reply, trace_id = answer(
                client,
                os.environ.get("SUPPORT_MODEL") or DEFAULT_MODEL,
                request.message,
                [turn.model_dump() for turn in request.history],
            )
        except Exception:
            logger.exception("The support agent failed")
            return JSONResponse({"error": UNAVAILABLE}, status_code=503)
        return {"reply": reply, "trace_url": trace_url(trace_id) if trace_id else None}

    return app

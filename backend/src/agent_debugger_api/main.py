import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.middleware.sessions import SessionMiddleware
from agent_debugger_api.traces.repository import LocalMemoryRepository

from agent_debugger_api.api.router import api_router
from agent_debugger_api.api.routes.auth import validation_error
from agent_debugger_api.auth.settings import SESSION_COOKIE, SESSION_MAX_AGE_S, get_auth_settings
from agent_debugger_api.config import get_investigator_settings
from agent_debugger_api.ingest.kafka_publisher import KafkaSpanPublisher
from agent_debugger_api.ingest.settings import get_ingest_settings
from agent_debugger_api.investigator import attempt_store_pg
from agent_debugger_api.investigator.factory import loop_provider_from_env, mode_from_env
from agent_debugger_api.investigator.warmup import WarmUpGate
from agent_debugger_api.traces.read_store import LazyReadStore


logger = logging.getLogger(__name__)
SWEEP_TIMEOUT_S = 10


async def fail_interrupted_investigations() -> int | None:
    """Startup: investigations the last process left queued or running become failed `interrupted`.

    Never stops the app from starting: without a reachable, migrated database the sweep is
    skipped with a warning (None), and the investigation routes answer 503 on their own.
    """
    try:
        count = await asyncio.wait_for(attempt_store_pg.fail_interrupted(), SWEEP_TIMEOUT_S)
    except Exception as error:  # no DATABASE_URL, no server, no table, timeout
        # The type only: an error message can carry connection settings.
        logger.warning("investigation startup sweep skipped: %s", type(error).__name__)
        return None
    # WARNING when something was cut off, so it shows under uvicorn's default log level.
    logger.log(
        logging.WARNING if count else logging.INFO,
        "investigation startup sweep: %d interrupted attempt(s) marked failed",
        count,
    )
    return count


def start_investigator_warm_up(app: FastAPI) -> WarmUpGate | None:
    """Startup, Bedrock or Anthropic tool loop only: warm the strict tool schemas now and every 12 h (spec §10.4).

    Returns at once: the call runs on a daemon thread. The provider built here is the one the
    investigation routes use, and they wait for a warm-up in progress (`app.state.investigator_warm_up`).
    Never stops the app from starting.
    """
    try:
        if get_investigator_settings().investigator_provider.strip().lower() not in ("bedrock", "anthropic"):
            return None
        if mode_from_env() != "agent":
            return None
        provider = loop_provider_from_env()
    except Exception as error:
        logger.warning("investigator warm-up skipped: %s", type(error).__name__)
        return None
    app.state.investigator_provider = ("agent", provider)
    gate = app.state.investigator_warm_up = WarmUpGate(provider)
    gate.start()
    return gate


@asynccontextmanager
async def lifespan(app: FastAPI):
    await fail_interrupted_investigations()
    warm_up_gate = start_investigator_warm_up(app)
    yield
    if warm_up_gate is not None:
        warm_up_gate.stop()
    # The producer connects lazily on the first durable batch; close it if it did.
    await app.state.span_publisher.close()


app = FastAPI(
    title="AI Agent Debugger API",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(api_router, prefix="/api/v1")
# UI sessions: a signed cookie holding only user_id. SESSION_SECRET is required;
# without it get_auth_settings() raises and the app does not start.
_auth = get_auth_settings()
app.add_middleware(
    SessionMiddleware,
    secret_key=_auth.session_secret.get_secret_value(),
    session_cookie=SESSION_COOKIE,
    max_age=SESSION_MAX_AGE_S,
    same_site="lax",
    https_only=_auth.session_cookie_secure,
)
# /auth 422s leave out submitted values (passwords); other routes keep FastAPI's default.
app.add_exception_handler(RequestValidationError, validation_error)
# Local memory is an explicit runtime profile, not a substitute for Kafka/ClickHouse.
app.state.trace_repository = LocalMemoryRepository()
# Durable path (protocol "1"): POST /api/v1/traces -> Kafka.
_ingest = get_ingest_settings()
app.state.span_publisher = KafkaSpanPublisher(
    _ingest.kafka_bootstrap_servers, _ingest.kafka_trace_topic, timeout_s=_ingest.kafka_publish_timeout_s
)
# Durable read API: GET /api/v1/projects/... <- ClickHouse, connected on the first read.
app.state.trace_store = LazyReadStore()

@app.middleware("http")
async def uncached_telemetry(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/api/v1/local/", "/api/v1/projects", "/api/v1/investigations")):
        response.headers["Cache-Control"] = "no-store"
    return response

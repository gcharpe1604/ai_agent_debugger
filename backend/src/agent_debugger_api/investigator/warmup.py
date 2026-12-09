"""Schema warm-up (`investigator-agent.md` §10.4).

A provider may compile the strict tool schemas on first use, which can take
about 90 s on Bedrock. `warm_up` pays that once, outside any investigation: one
tiny call with the loop's system text, its full tool set and `submit_findings`
as the forced tool, so the request compiles what a real turn compiles.

`WarmUpGate` runs it when the API starts and every 12 hours, on its own daemon
thread. An investigation calls `wait()` before its loop starts, so the time it
waits is not part of its 90 s budget.

A warm-up never raises and never fails an investigation: a failed one is logged
with the error kind only, and the investigation then meets the provider itself.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from .loop import LOOP_TOOLS
from .prompts import INSTRUCTIONS_V3
from .provider import Message, ProviderError, Text, ToolChoice, ToolLoopProvider
from .schema import SUBMIT_FINDINGS

logger = logging.getLogger(__name__)

WARM_UP_TEXT = "Warm-up call. There is no trace. Submit no findings."
WARM_UP_MAX_TOKENS = 16  # the answer is thrown away; a cut one still compiled the schemas
COLD_MS = 10_000  # a tiny call that took this long had to compile (a warm one takes a second or two)
INTERVAL_S = 12 * 60 * 60
WAIT_S = 150.0  # longer than the adapter's 120 s read timeout: a stuck warm-up cannot hold an investigation for ever


@dataclass(frozen=True)
class WarmUpResult:
    ok: bool  # the provider answered; what it answered does not matter
    latency_ms: int
    cold: bool
    stop_reason: str | None = None
    error_kind: str | None = None  # of a ProviderError; its message is never kept


def warm_up(provider: ToolLoopProvider, clock: Callable[[], float] = time.monotonic) -> WarmUpResult:
    """One tiny forced-submit call with the full tool set. Never raises."""
    started = clock()
    stop_reason = error_kind = None
    try:
        response = provider.step(
            INSTRUCTIONS_V3,
            [Message("user", (Text(WARM_UP_TEXT),))],
            LOOP_TOOLS,
            ToolChoice(SUBMIT_FINDINGS),
            WARM_UP_MAX_TOKENS,
        )
        stop_reason = response.stop_reason
    except ProviderError as error:
        error_kind = error.kind
    except Exception:  # noqa: BLE001 - a broken adapter must not stop the API or an investigation
        error_kind = "internal_error"
    latency_ms = round((clock() - started) * 1000)
    return WarmUpResult(error_kind is None, latency_ms, latency_ms >= COLD_MS, stop_reason, error_kind)


class WarmUpGate:
    """Runs warm-ups for one provider and lets investigations wait for the one in progress."""

    def __init__(self, provider: ToolLoopProvider, clock: Callable[[], float] = time.monotonic) -> None:
        self._provider = provider
        self._clock = clock
        self._idle = threading.Event()
        self._idle.set()
        self._stop = threading.Event()
        self.last: WarmUpResult | None = None

    def begin(self) -> None:
        """Mark a warm-up as in progress before its thread has started, so nothing slips past it."""
        self._idle.clear()

    def run(self) -> WarmUpResult:
        self._idle.clear()
        try:
            result = warm_up(self._provider, self._clock)
        finally:
            self._idle.set()
        self.last = result
        logger.log(
            logging.INFO if result.ok else logging.WARNING,
            "investigator warm-up: ok=%s latency_ms=%d cold=%s stop_reason=%s error_kind=%s",
            str(result.ok).lower(),
            result.latency_ms,
            str(result.cold).lower(),
            result.stop_reason,
            result.error_kind,
        )
        return result

    def wait(self, timeout_s: float = WAIT_S) -> bool:
        """Block while a warm-up runs. False if it was still running after `timeout_s`."""
        return self._idle.wait(timeout_s)

    def start(self, interval_s: float = INTERVAL_S) -> threading.Thread:
        """Warm up now and then every `interval_s`, on a daemon thread. Returns at once."""
        self.begin()
        thread = threading.Thread(target=self._forever, args=(interval_s,), name="investigator-warm-up", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()

    def _forever(self, interval_s: float) -> None:
        while not self._stop.is_set():
            self.run()
            self._stop.wait(interval_s)

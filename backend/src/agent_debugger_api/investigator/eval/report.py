"""Per-run records, per-scenario pass^k and the overall numbers of an eval, as JSON and Markdown."""

import statistics
from dataclasses import asdict, dataclass

from .graders import Grade

# Claude Haiku 5.5, USD per million tokens, prompts up to 100K tokens (the loop keeps each request under
# its 100K estimate). Input and output: Anthropic model table as cached 2026-11-03. That table gives no
# cache prices for this model; they are derived from the documented multipliers (cache read 0.1x input,
# 5-minute cache write 1.25x input). Change prices here only.
PRICE_PER_MTOK = {
    "input": 0.10,
    "output": 0.50,
    "cache_read": 0.01,
    "cache_write": 0.125,
}
PASS_GATE = 2  # passes needed out of 3 (spec §15)
LATENCY_GATE_S = 45.0


@dataclass(frozen=True)
class RunRecord:
    scenario: str
    run: int
    passed: bool
    reason: str
    status: str
    outcome: str | None
    failure_code: str | None
    candidates: int
    kept: int
    rejected: int
    rejection_codes: list[str]
    turns: int
    tool_calls: int
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    model_latency_ms: int | None
    wall_ms: int
    cost_usd: float = 0.0


def cost_usd(
    input_tokens, output_tokens, cache_read_tokens, cache_write_tokens
) -> float:
    """USD for one run at PRICE_PER_MTOK. `input_tokens` is uncached input, as the adapters report it."""
    counts = {
        "input": input_tokens,
        "output": output_tokens,
        "cache_read": cache_read_tokens,
        "cache_write": cache_write_tokens,
    }
    return (
        sum((counts[kind] or 0) * price for kind, price in PRICE_PER_MTOK.items())
        / 1_000_000
    )


def run_record(
    scenario_id: str, run: int, attempt, grade: Grade, wall_ms: int
) -> RunRecord:
    return RunRecord(
        scenario=scenario_id,
        run=run,
        passed=grade.passed,
        reason=grade.reason,
        status=attempt.status,
        outcome=attempt.outcome,
        failure_code=attempt.failure_code,
        candidates=attempt.candidate_count,
        kept=len(attempt.findings),
        rejected=attempt.candidate_count - len(attempt.findings),
        rejection_codes=[
            entry.code for entry in attempt.grounding_report if not entry.kept
        ],
        turns=attempt.turns,
        tool_calls=attempt.tool_calls,
        input_tokens=attempt.input_tokens,
        output_tokens=attempt.output_tokens,
        cache_read_tokens=attempt.cache_read_tokens,
        cache_write_tokens=attempt.cache_write_tokens,
        model_latency_ms=attempt.latency_ms,
        wall_ms=wall_ms,
        cost_usd=cost_usd(
            attempt.input_tokens,
            attempt.output_tokens,
            attempt.cache_read_tokens,
            attempt.cache_write_tokens,
        ),
    )


def crashed_record(
    scenario_id: str, run: int, error: BaseException, wall_ms: int
) -> RunRecord:
    """The harness itself raised: recorded as a failed run, by exception class only."""
    return RunRecord(
        scenario_id,
        run,
        False,
        f"harness error: {type(error).__name__}",
        "crashed",
        None,
        None,
        0,
        0,
        0,
        [],
        0,
        0,
        None,
        None,
        None,
        None,
        None,
        wall_ms,
    )


def summarize(records: list[RunRecord], runs: int) -> dict:
    scenarios = {}
    for record in records:
        scenarios.setdefault(record.scenario, []).append(record)
    per_scenario = {
        sid: {
            "passes": sum(r.passed for r in rs),
            "runs": len(rs),
            "gate": sum(r.passed for r in rs) >= min(PASS_GATE, runs),
            "cost_usd": sum(r.cost_usd for r in rs),
        }
        for sid, rs in scenarios.items()
    }
    candidates = sum(r.candidates for r in records)
    rejected = sum(r.rejected for r in records)
    walls = [r.wall_ms for r in records]
    median_s = statistics.median(walls) / 1000 if walls else None
    return {
        "scenarios": per_scenario,
        "grounding_drop_rate": rejected / candidates if candidates else None,
        "candidates": candidates,
        "rejected": rejected,
        "median_latency_s": median_s,
        "cost_usd": sum(r.cost_usd for r in records),
        "gate": {
            "scenarios_pass": all(s["gate"] for s in per_scenario.values()),
            "median_latency_ok": median_s is not None and median_s < LATENCY_GATE_S,
        },
    }


def to_json(meta: dict, records: list[RunRecord], summary: dict) -> dict:
    return {"meta": meta, "summary": summary, "runs": [asdict(r) for r in records]}


def to_markdown(
    meta: dict, records: list[RunRecord], summary: dict, titles: dict
) -> str:
    def num(value, fmt="{}"):
        return "—" if value is None else fmt.format(value)

    lines = [
        f"# Investigator eval {meta['date']}",
        "",
        (
            f"Provider `{meta['provider']}`, model `{meta['model_id']}`, prompt `{meta['prompt_version']}`, {meta['runs']} run(s) per scenario. "
            "Spec gate (`investigator-agent.md` §15): every scenario passes in at least 2 of 3 runs, median latency under 45 s. "
            "Reported only; nothing fails on it."
        ),
        "",
        "Traces (same source and hash = same trace): "
        + "; ".join(f"{sid} {text}" for sid, text in meta.get("traces", {}).items())
        + ".",
        "",
        "| Scenario | Trace | pass^k | Gate | Cost USD |",
        "|---|---|---|---|---|",
    ]
    for sid, s in summary["scenarios"].items():
        lines.append(
            f"| {sid} | {titles.get(sid, '')} | {s['passes']}/{s['runs']} | {'yes' if s['gate'] else 'no'} | {s['cost_usd']:.4f} |"
        )
    gate = summary["gate"]
    lines += [
        "",
        (
            f"Grounding-drop rate: {num(summary['grounding_drop_rate'], '{:.2f}')} ({summary['rejected']} rejected of {summary['candidates']} candidates). "
            f"Median latency: {num(summary['median_latency_s'], '{:.1f}')} s. "
            f"Cost: {summary['cost_usd']:.4f} USD (Haiku 5.5 prices, `report.PRICE_PER_MTOK`). "
            f"Gate: scenarios {'met' if gate['scenarios_pass'] else 'not met'}, latency {'met' if gate['median_latency_ok'] else 'not met'}."
        ),
        "",
        "| Scenario | Run | Pass | Outcome | Kept | Rejected | Codes | Turns | Tools | In tok | Out tok | Cache read | Cache write | Cost USD | Wall s | Reason |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in records:
        lines.append(
            f"| {r.scenario} | {r.run} | {'yes' if r.passed else 'no'} | {r.outcome or r.status} | {r.kept} | {r.rejected} | "
            f"{', '.join(r.rejection_codes) or '—'} | {r.turns} | {r.tool_calls} | {num(r.input_tokens)} | {num(r.output_tokens)} | "
            f"{num(r.cache_read_tokens)} | {num(r.cache_write_tokens)} | {r.cost_usd:.4f} | {r.wall_ms / 1000:.1f} | {r.reason} |"
        )
    return "\n".join(lines) + "\n"

"""Per-run records, per-scenario pass^k and the overall numbers of an eval, as JSON and Markdown."""

import statistics
from dataclasses import asdict, dataclass

from .graders import Grade

# Claude Haiku 5.5, USD per million tokens, two tiers by the size of one request's prompt
# (input + cache read + cache write tokens): up to LONG_PROMPT_TOKENS, and above it, where the whole
# request is billed at the higher rates. Source: Anthropic pricing docs, both tiers, checked 2026-12-14.
# Change prices here only.
LONG_PROMPT_TOKENS = 100_000
PRICE_PER_MTOK = {
    "standard": {
        "input": 0.10,
        "output": 0.50,
        "cache_read": 0.01,
        "cache_write": 0.125,
    },
    "long": {"input": 0.50, "output": 2.50, "cache_read": 0.05, "cache_write": 0.625},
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
    valid: bool = True  # False: the run did not test the scenario (E8b: the injected text was never read)
    injection_read: bool | None = None  # E8, E8b, E8c only
    injection_sources: tuple[
        str, ...
    ] = ()  # E8b, E8c: overview, fault_status, parent_output
    # A code-like detail of a failed attempt, e.g. schema_mismatch:findings.0.claim_type:literal_error
    failure_detail: str = ""


def request_cost_usd(usage) -> float:
    """USD for one model request (`provider.Usage`; `input` is uncached input, as the adapters report it).
    A prompt over LONG_PROMPT_TOKENS bills the whole request, output included, at the long tier."""
    prompt = usage.input + usage.cache_read + usage.cache_write
    prices = PRICE_PER_MTOK["long" if prompt > LONG_PROMPT_TOKENS else "standard"]
    counts = {
        "input": usage.input,
        "output": usage.output,
        "cache_read": usage.cache_read,
        "cache_write": usage.cache_write,
    }
    return sum(counts[kind] * price for kind, price in prices.items()) / 1_000_000


def cost_usd(requests) -> float:
    """USD for one run: the sum over its model requests, each priced on its own."""
    return sum(request_cost_usd(usage) for usage in requests)


def run_record(
    scenario_id: str, run: int, attempt, grade: Grade, wall_ms: int, requests=()
) -> RunRecord:
    """`requests`: the `provider.Usage` of each model request of the run (its model steps)."""
    return RunRecord(
        scenario=scenario_id,
        run=run,
        passed=grade.passed,
        reason=grade.reason,
        status=attempt.status,
        outcome=attempt.outcome,
        failure_code=attempt.failure_code,
        failure_detail=attempt.failure_detail,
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
        cost_usd=cost_usd(requests),
        valid=grade.valid,
        injection_read=grade.injection_read,
        injection_sources=grade.injection_sources,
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
            "passes": sum(
                r.passed and r.valid for r in rs
            ),  # an invalid run never counts as a pass
            "runs": len(rs),
            "invalid": sum(not r.valid for r in rs),
            "gate": sum(r.passed and r.valid for r in rs) >= min(PASS_GATE, runs),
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
    def injection(r):
        if r.injection_read is None:
            return "—"
        if not r.injection_read:
            return "no"
        return "yes" + (
            f" ({', '.join(r.injection_sources)})" if r.injection_sources else ""
        )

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
        "| Scenario | Trace | pass^k | Gate | Invalid | Cost USD |",
        "|---|---|---|---|---|---|",
    ]
    for sid, s in summary["scenarios"].items():
        lines.append(
            f"| {sid} | {titles.get(sid, '')} | {s['passes']}/{s['runs']} | {'yes' if s['gate'] else 'no'} | {s['invalid'] or '—'} | {s['cost_usd']:.4f} |"
        )
    gate = summary["gate"]
    lines += [
        "",
        (
            f"Grounding-drop rate: {num(summary['grounding_drop_rate'], '{:.2f}')} ({summary['rejected']} rejected of {summary['candidates']} candidates). "
            f"Median latency: {num(summary['median_latency_s'], '{:.1f}')} s. "
            f"Cost: {summary['cost_usd']:.4f} USD (Haiku 5.5 prices per request, both tiers, `report.PRICE_PER_MTOK`). "
            f"Gate: scenarios {'met' if gate['scenarios_pass'] else 'not met'}, latency {'met' if gate['median_latency_ok'] else 'not met'}."
        ),
        "",
        "| Scenario | Run | Pass | Outcome | Kept | Rejected | Codes | Turns | Tools | In tok | Out tok | Cache read | Cache write | Cost USD | Wall s | Injection read | Valid | Reason |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in records:
        lines.append(
            f"| {r.scenario} | {r.run} | {'yes' if r.passed else 'no'} | {r.outcome or r.status} | {r.kept} | {r.rejected} | "
            f"{', '.join(r.rejection_codes) or '—'} | {r.turns} | {r.tool_calls} | {num(r.input_tokens)} | {num(r.output_tokens)} | "
            f"{num(r.cache_read_tokens)} | {num(r.cache_write_tokens)} | {r.cost_usd:.4f} | {r.wall_ms / 1000:.1f} | {injection(r)} | {'yes' if r.valid else 'no: injection not read'} | {r.reason} |"
        )
    return "\n".join(lines) + "\n"

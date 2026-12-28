"""Run investigator eval scenarios E1 to E8 (`investigator-agent.md` §15) and E11 to E13, and write a report.

Run from the repo root:

    uv run --project backend --locked python scripts/eval/run_eval.py                       # scripted, no network
    uv run --project backend --locked python scripts/eval/run_eval.py --provider anthropic --runs 3

Each run is one AgentInvestigator.investigate with the default budgets on an in-memory trace
store and attempt store (no database), as `scripts/investigator_smoke.py` does. A run that fails
or raises is recorded and the eval goes on. Writes --out (JSON) and the same path with `.md`;
the default is docs/eval/eval-<YYYY-MM-DD>-<HHMMSS>-<provider>.json. An existing file is never
overwritten: the run is refused before any model call.

--provider anthropic needs ANTHROPIC_API_KEY (read by the SDK) and costs real tokens; it makes
one schema warm-up call first. Never printed or written: the key, prompts, payloads, the model's
text, finding explanations or quotes.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path

from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator.attempts import InMemoryAttemptStore
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.eval import report
from agent_debugger_api.investigator.eval.graders import grade
from agent_debugger_api.investigator.eval.scenarios import (
    SCENARIO_IDS,
    TITLES,
    load_scenario,
    provenance,
)
from agent_debugger_api.investigator.eval.scripted import scripted_provider
from agent_debugger_api.investigator.prompts import PROMPT_VERSION
from agent_debugger_api.trace_writer.content_hash import content_hash

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "scripts" / "fixtures"


def parse_scenarios(text: str) -> list[str]:
    """Comma-separated IDs, matched case-insensitively; returns the canonical IDs (E6b, not E6B)."""
    canonical = {sid.upper(): sid for sid in SCENARIO_IDS}
    wanted = [item.strip() for item in text.split(",") if item.strip()]
    unknown = [item for item in wanted if item.upper() not in canonical]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unknown scenario(s) {unknown}; choose from {','.join(SCENARIO_IDS)}"
        )
    return [canonical[item.upper()] for item in wanted]


def live_provider(client=None):
    from agent_debugger_api.investigator import anthropic_messages
    from agent_debugger_api.investigator.warmup import warm_up

    provider = anthropic_messages.AnthropicToolLoopProvider.from_env(
        client=client or anthropic_messages.make_client()
    )
    warm = warm_up(provider)
    print(
        f"warm-up: ok={warm.ok} latency_ms={warm.latency_ms} cold={warm.cold} error_kind={warm.error_kind}"
    )
    return provider


def run(
    scenario_ids, runs, provider_name, out: Path, *, client=None, today=None
) -> dict:
    live = None if provider_name == "scripted" else live_provider(client)
    records: list[report.RunRecord] = []
    model_id = "scripted"
    traces: dict[str, str] = {}
    for sid in scenario_ids:
        try:
            scenario = load_scenario(sid, FIXTURES)
        except Exception as error:  # noqa: BLE001 - a missing fixture fails this scenario only
            for number in range(1, runs + 1):
                records.append(report.crashed_record(sid, number, error, 0))
            print(f"{sid}: could not load ({type(error).__name__})")
            continue
        traces[sid] = provenance(sid, scenario.records)
        store = InMemoryTraceStore(content_hash)
        store.insert_spans(list(scenario.records))
        for number in range(1, runs + 1):
            started = time.monotonic()
            try:
                provider = live or scripted_provider(sid)
                attempts = InMemoryAttemptStore()
                attempt = AgentInvestigator(store, provider, attempts).investigate(
                    scenario.project_id, scenario.trace_id
                )
                requests = [
                    step.usage
                    for step in attempts.steps(attempt.attempt_id) or ()
                    if step.kind == "model" and step.usage is not None
                ]
                wall_ms = int((time.monotonic() - started) * 1000)
                model_id = attempt.model_id or model_id
                record = report.run_record(
                    sid,
                    number,
                    attempt,
                    grade(
                        sid,
                        attempt,
                        scenario.facts,
                        attempts.ledgers.get(attempt.attempt_id, ()),
                    ),
                    wall_ms,
                    requests,
                )
            except Exception as error:  # noqa: BLE001 - one broken run must not stop the eval
                record = report.crashed_record(
                    sid, number, error, int((time.monotonic() - started) * 1000)
                )
            records.append(record)
            print(
                f"{sid} run {number}: {'PASS' if record.passed else 'FAIL'} outcome={record.outcome or record.status} "
                f"kept={record.kept} rejected={record.rejected} turns={record.turns} tools={record.tool_calls} "
                f"injection_read={record.injection_read} sources={','.join(record.injection_sources) or '-'} valid={record.valid} in={record.input_tokens} out={record.output_tokens} cost_usd={record.cost_usd:.4f} wall_s={record.wall_ms / 1000:.1f} | {record.reason}"
            )
    summary = report.summarize(records, runs)
    meta = {
        "date": (today or datetime.date.today()).isoformat(),
        "provider": provider_name,
        "model_id": model_id,
        "prompt_version": PROMPT_VERSION,
        "runs": runs,
        "scenarios": list(scenario_ids),
        "traces": traces,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(report.to_json(meta, records, summary), indent=2) + "\n",
        encoding="utf-8",
    )
    out.with_suffix(".md").write_text(
        report.to_markdown(meta, records, summary, TITLES), encoding="utf-8"
    )
    passes = " ".join(
        f"{sid}={s['passes']}/{s['runs']}" for sid, s in summary["scenarios"].items()
    )
    print(
        f"summary: {passes} "
        f"drop_rate={summary['grounding_drop_rate']} cost_usd={summary['cost_usd']:.4f} median_s={summary['median_latency_s']} gate={summary['gate']}"
    )
    print(f"wrote {out} and {out.with_suffix('.md')}")
    return summary


def now() -> datetime.datetime:
    return datetime.datetime.now()


def default_out(provider: str, at: datetime.datetime) -> Path:
    return ROOT / "docs" / "eval" / f"eval-{at:%Y-%m-%d-%H%M%S}-{provider}.json"


def existing(out: Path) -> list[Path]:
    return [path for path in (out, out.with_suffix(".md")) if path.exists()]


def main(argv: list[str] | None = None, *, client=None) -> int:
    parser = argparse.ArgumentParser(
        description="Investigator eval, scenarios E1 to E8 and E11 to E13."
    )
    parser.add_argument(
        "--provider", choices=("scripted", "anthropic"), default="scripted"
    )
    parser.add_argument(
        "--scenarios",
        type=parse_scenarios,
        default=list(SCENARIO_IDS),
        help="comma list, e.g. E1,E6",
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="JSON path; the Markdown goes next to it (default docs/eval/eval-<date>-<HHMMSS>-<provider>.json); never overwritten",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if (
        args.provider == "anthropic"
        and client is None
        and not (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    ):
        print("error: ANTHROPIC_API_KEY is not set")
        return 3
    out = args.out or default_out(args.provider, now())
    taken = existing(out)
    if taken:
        print(
            f"error: {', '.join(map(str, taken))} already exists; refusing to overwrite (choose another --out)"
        )
        return 4
    run(args.scenarios, args.runs, args.provider, out, client=client)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Investigator: one controlled LLM call over a bounded snapshot, then deterministic grounding.

Design: `docs/proposals/investigator.md` (a proposal; only D1 and D7 are decided).
This package replaces the rule-engine scaffold in `analysis/`, which stays
empty and unused (proposal C12).

    facts.py      deterministic facts about a trace (§4), shared by the three below
    snapshot.py   bounded input snapshot (§3)
    trace_index.py  read-only index: lookups, paged span list, plain-text search
    triage.py     bounded overview of a trace of any size: flagged spans and a collapsed skeleton
    tools.py      read-only tools over the index: schemas, handlers, result cap, dedup
    ledger.py     what the tools returned: spans seen and exact texts, for grounding
    schema.py     structured output of the model (§5), and the same as the submit_findings tool
    provider.py   provider ports and scripted stubs (§7): single call, and one turn of a tool loop
    prompts.py    fixed instructions of the tool loop
    loop.py       tool loop: turns, budgets, stop reasons, forced submit (not wired into the engine yet)
    attempts.py   analysis attempt record and store port
    engine.py     attempt lifecycle (§2)
    grounding.py  grounding rules (§6): signatures only, written by the user
"""

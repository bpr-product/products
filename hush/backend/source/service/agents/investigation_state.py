"""Transient data exchanged by the investigation subgraph."""
from typing import TypedDict


class InvestigationState(TypedDict, total=False):
    messages: list[dict]
    outputs: list[dict]
    evidence: dict[str, dict]
    private_results: dict[str, dict]
    seen: list[str]
    call_ids: list[str]
    errors: list[str]
    live_errors: list[str]
    external_errors: dict[str, str]
    round_number: int
    attempted: int
    final_only: bool
    pending: list[dict]
    model_answer: str | None
    verified_sources: list[str]
    verified_facts: dict[str, list[str]]
    replan_count: int
    result: dict

"""Transient parallel collection contract. No credentials in state."""
import operator
from typing import Annotated, Literal, TypedDict

Source = Literal['memory', 'gmail', 'calendar', 'github']


class Task(TypedDict, total=False):
    source: Source
    options: dict
    blocked: str
    action: dict


class Finding(TypedDict, total=False):
    source: Source
    status: Literal['checked', 'limited', 'unavailable']
    reason: str
    action: dict
    data: dict


class BriefingState(TypedDict, total=False):
    day: str
    as_of: str
    timezone_name: str
    question: str
    hint: str | None
    previous_repository: str | None
    preferred_repository: str | None
    tasks: list[Task]
    findings: Annotated[list[Finding], operator.add]
    result: dict

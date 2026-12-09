"""Per-object status and route (contract 0.7, moved here in 0.8).

They live in their own module so that pipeline.py (MigrationRun) and readiness.py
(ReadinessReport, RepairTicket) can both use them without importing each other.
pipeline.py re-exports both, so ``from app.contracts.pipeline import Route`` still works.
See pipeline.py for what each status and route means.
"""

from __future__ import annotations

from enum import Enum


class ObjectStatus(str, Enum):
    PASSED = "passed"
    PASSED_NEEDS_REVIEW = "passed_needs_review"
    NEEDS_HUMAN = "needs_human"
    NOT_CONVERTED = "not_converted"
    ERROR = "error"


class Route(str, Enum):
    RULES = "rules"
    GEMINI = "gemini"
    REVIEW = "review"
    SCHEMA = "schema"
    NONE = "none"

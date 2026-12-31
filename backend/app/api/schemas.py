"""Request/response models for the REST API (what the frontend sees)."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_dialect: Literal["oracle"] = "oracle"
    target_dialect: Literal["postgresql"] = "postgresql"


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    source_dialect: str
    target_dialect: str
    status: str
    created_at: datetime
    file_count: int = 0
    #: established | unverified | missing (schema/map_state.py); runs and fix checks need established.
    schema_map_state: Literal["established", "unverified", "missing"] = "missing"
    #: Why runs and fix checks are blocked, or None.
    schema_map_blocked_reason: str | None = None

    @field_validator("schema_map_state", mode="before")
    @classmethod
    def _null_is_missing(cls, value: Any) -> Any:
        return "missing" if value is None else value          # as the table stores it


class SchemaMapOut(BaseModel):
    """A project's schema map (Oracle schema -> PostgreSQL schema), its version and its state."""

    schema_map: dict[str, str] | None = Field(description="None: no established mapping; runs are blocked.")
    version: int
    state: Literal["established", "unverified", "missing"]
    blocked_reason: str | None = Field(None, description="Why runs and fix checks are blocked, or None.")
    upload_schema: str = Field(description="The Oracle schema of every unqualified uploaded name; it must map to public.")


#: Text for the audit trail: not blank, and no NUL character, which PostgreSQL cannot store.
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]*$")]


class SchemaMapUpdate(BaseModel):
    """A new map, based on ``version`` (the one read with GET): refused with 409 if it changed since.
    Setting a valid map establishes it."""

    schema_map: dict[str, Any]
    version: int = Field(ge=1)
    reason: Reason | None = Field(None, description="Why, kept in the audit trail.")


class SchemaMapConfirm(BaseModel):
    """An engineer confirms the stored map as it is, based on ``version``: 409 if it changed since."""

    version: int = Field(ge=1)
    reason: Reason = Field(description="Why the map is right; kept in the audit trail.")


class SourceFileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    path: str
    size_bytes: int
    sha256: str
    uploaded_at: datetime


class SourceFileDetail(SourceFileOut):
    content: str


class JobCreated(BaseModel):
    job_id: uuid.UUID


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID | None
    kind: str
    status: str
    stage: str | None
    progress: int
    result: dict[str, Any] | None
    error: str | None
    created_at: datetime
    updated_at: datetime


class RunCreated(BaseModel):
    run_id: uuid.UUID
    job_id: uuid.UUID | None
    status: str


class RunInput(BaseModel):
    """A file as it was frozen into the run (its content is not repeated here)."""

    path: str
    sha256: str
    size_bytes: int


class RunSummary(BaseModel):
    """A run in a list: its lifecycle and, once completed, the headline numbers."""

    id: uuid.UUID
    project_id: uuid.UUID
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    contract_version: str | None
    summary: dict[str, Any] | None = None


class RunOut(RunSummary):
    """One run. ``result`` is the engine's MigrationRun (contract 0.8 or later) exactly as it was produced:
    the frontend renders it and never re-models it. ``stage`` and ``progress`` come from the job."""

    job_id: uuid.UUID | None
    stage: str | None = None
    progress: int = 0
    inputs: list[RunInput]
    result: dict[str, Any] | None
    #: The schema map the run uses (its snapshot); None for runs created before schema maps existed,
    #: which used the upload schema to public.
    schema_map: dict[str, str] | None = None


class FixSubmit(BaseModel):
    """An expert's fix for a ticket: the PostgreSQL code that creates the ticket's object."""

    code: str = Field(min_length=1)


class FixOut(BaseModel):
    """A submitted fix and, once checked, its verdict (a contract TicketStatus)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    object_id: str
    ticket_id: str
    status: Literal["queued", "running", "done", "failed"]
    verdict: str | None
    reason: str | None
    error: str | None
    shown_code: str
    submitted_by: str | None
    result: dict[str, Any] | None
    created_at: datetime
    finished_at: datetime | None

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import Parameters
from src.enums import RunState


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    parameters: Parameters = Parameters()


class RunItem(BaseModel):
    id: UUID
    dataset_id: UUID
    state: RunState
    parameters: Parameters
    attempts: int
    created_at: datetime
    finished_at: datetime | None
    failure: str | None


class CorrectionRecord(BaseModel):
    id: str
    reason: Literal["not_commissioned", "measurement_wrong"]
    actor: str
    created_at: datetime


class ResolutionRecord(BaseModel):
    model_config = ConfigDict(extra="allow")
    run_id: UUID
    resolution: Literal["substitute", "preserve_members"]
    resolution_label: str
    actor: str | None = None
    created_at: datetime | None = None


class RunCorrections(BaseModel):
    run_id: UUID
    state: RunState
    reference: dict[str, Any]
    corrections: list[CorrectionRecord]
    resolution: ResolutionRecord


class RunResolution(BaseModel):
    model_config = ConfigDict(extra="allow")
    run_id: UUID
    resolution: Literal["substitute", "preserve_members"]
    resolution_label: str
    actor: str | None = None
    created_at: datetime | None = None


class CorrectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    observation_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    reason: Literal["not_commissioned", "measurement_wrong"] = "not_commissioned"


class ResolutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution: Literal["substitute", "preserve_members"]


class RunDetail(RunItem):
    report: dict[str, Any] | None
    corrections: list[CorrectionRecord]
    resolution: ResolutionRecord
    review_version: int | None

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import Verdict


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Verdict
    note: str = Field(min_length=8, max_length=600)


class ReferenceReading(BaseModel):
    closing_ms: float
    rebound_deg: float
    latch_force_n: float
    baseline: int


class ReferenceControl(BaseModel):
    id: str
    digest: str
    readings: ReferenceReading
    margin: float
    accepted: bool
    source: Literal["holdout", "substitute"]


class ReferenceCorrection(BaseModel):
    id: str
    reason: str
    actor: str
    created_at: datetime


class ReferenceResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution: Literal["substitute", "preserve_members"]


class ReferenceCorrectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    observation_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    reason: Literal["not_commissioned", "measurement_wrong"] = "not_commissioned"


class Gate(BaseModel):
    model_config = ConfigDict(extra="allow")
    metric: str
    operator: str
    threshold: float
    observed: float
    eligible: bool
    action: str


class ReviewReceipt(ReviewInput):
    model_config = ConfigDict(extra="allow")
    run_id: UUID
    version: int
    reviewer: str
    resolution: Literal["substitute", "preserve_members"]
    resolution_label: str
    report_sha256: str
    dataset_sha256: str
    gate: Gate
    controls: list[ReferenceControl]
    control_count: int
    corrections: list[ReferenceCorrection]
    created_at: datetime
    supersedes: int | None


class ReviewItem(ReviewReceipt):
    """Compatibility alias for callers that imported the former name."""

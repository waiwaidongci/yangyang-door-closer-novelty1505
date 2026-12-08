from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import wake_worker, write_allowed
from src.enums import Role, RunState
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.runs import (
    CorrectionInput,
    ResolutionInput,
    RunCorrections,
    RunDetail,
    RunInput,
    RunItem,
    RunResolution,
)
from src.services import reviews, runs


router = APIRouter(prefix="/runs", tags=["Model runs"])


@router.post("", response_model=RunItem, status_code=202)
def submit(
    data: RunInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"submit:{user['id']}", 20):
        raise Problem(429, "run_limited", "Run quota reached.")
    return runs.submit(data, user["id"], key)


@router.get("", response_model=list[RunItem])
def list_runs(
    state: RunState | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return runs.list_runs(state, limit, offset)


@router.get("/{run_id}", response_model=RunDetail)
def detail(run_id: UUID, _user=Depends(current_user)):
    return runs.detail(run_id)


@router.get("/{run_id}/reference", response_model=RunCorrections)
def reference_review(run_id: UUID, _user=Depends(current_user)):
    return runs.reference_review(run_id)


@router.post("/{run_id}/reference/corrections", response_model=RunCorrections, status_code=202)
def correct_reference(
    run_id: UUID, data: CorrectionInput, user=Depends(require(Role.REVIEWER)),
):
    if not write_allowed(f"correct:{user['id']}", 20):
        raise Problem(429, "correction_limited", "Correction quota reached.")
    reviews.correct(run_id, user["id"], data)
    wake_worker()
    return runs.reference_review(run_id)


@router.put("/{run_id}/reference/resolution", response_model=RunResolution)
def set_resolution(
    run_id: UUID, data: ResolutionInput, user=Depends(require(Role.REVIEWER)),
):
    result = reviews.set_resolution(run_id, user["id"], data)
    if result.get("requeued"):
        wake_worker()
    return result


@router.get("/{run_id}/reference/resolution", response_model=RunResolution)
def read_resolution(run_id: UUID, _user=Depends(current_user)):
    return runs.reference_review(run_id)["resolution"]

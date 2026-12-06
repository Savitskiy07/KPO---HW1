from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints


Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^/\\\x00-\x1f]+$")]
Status = Literal["storing", "analyzing", "passed", "failed", "error"]


class ErrorDetail(BaseModel):
    code: str
    message: str
    service: str | None = None
    submission_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class Artifact(BaseModel):
    id: UUID
    filename: str
    size: int
    sha256: str
    created_at: datetime


class Check(BaseModel):
    code: str
    title: str
    passed: bool
    detail: str


class AnalysisRequest(BaseModel):
    submission_id: UUID
    artifact_id: UUID
    student_id: Identifier
    assignment_id: Identifier


class Report(AnalysisRequest):
    id: UUID
    status: Literal["passed", "failed"]
    success: bool
    checks: list[Check]
    created_at: datetime
    algorithm: str = "cpp-structure-v1"


class Submission(BaseModel):
    id: UUID
    student_id: str
    assignment_id: str
    artifact_id: UUID
    filename: str
    status: Status
    created_at: datetime
    updated_at: datetime
    error: ErrorDetail | None = None


class SubmissionResult(BaseModel):
    submission: Submission
    report: Report | None = None


class Summary(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0
    error: int = 0
    pending: int = 0


class AssignmentReports(BaseModel):
    assignment_id: str
    summary: Summary
    submissions: list[SubmissionResult]


class Assignment(BaseModel):
    assignment_id: str
    submissions: int = Field(ge=0)


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    service: str

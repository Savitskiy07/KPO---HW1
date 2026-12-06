import hashlib
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from analysis.checker import inspect_cpp
from analysis.repository import ReportRepository
from common.api import ApiError, BodyLimitMiddleware, ERROR_RESPONSES, call_service, install_handlers, parse_response
from common.config import Settings
from common.db import now
from common.models import AnalysisRequest, Artifact, Health, Report


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env("analysis")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.repository = ReportRepository(settings.data_dir)
        async with httpx.AsyncClient(timeout=httpx.Timeout(settings.request_timeout, connect=min(3, settings.request_timeout)), trust_env=False) as client:
            app.state.client = client
            yield

    app = FastAPI(title="ВышBuild · Анализ", version="1.0.0", lifespan=lifespan,
                  description="Эвристическая проверка C++ и хранение отчётов. Код не исполняется.", responses=ERROR_RESPONSES)
    install_handlers(app)
    app.add_middleware(BodyLimitMiddleware, limit=64 * 1024)

    @app.get("/health", response_model=Health, tags=["Состояние"])
    def health():
        with app.state.repository.db.connect() as connection:
            connection.execute("SELECT 1")
        return Health(service="analysis")

    @app.post("/reports", response_model=Report, tags=["Отчёты"], summary="Проверить артефакт и сохранить отчёт")
    async def analyze(request: AnalysisRequest):
        repository = app.state.repository
        existing = repository.get(str(request.submission_id))
        if existing:
            repository.check_identity(existing, request)
            return existing
        url = f"{settings.store_url}/artifacts/{request.artifact_id}"
        response = await call_service(app.state.client, "store", "GET", url)
        artifact = parse_response(response, Artifact, "store")
        if artifact.size > settings.max_file_bytes:
            raise ApiError(413, "FILE_TOO_LARGE", "Артефакт превышает допустимый размер.")
        response = await call_service(app.state.client, "store", "GET", f"{url}/content")
        data = response.content
        if len(data) != artifact.size or hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise ApiError(502, "ARTIFACT_INTEGRITY_ERROR", "Содержимое артефакта не соответствует метаданным.", "store")
        checks = await run_in_threadpool(inspect_cpp, artifact.filename, data)
        success = all(item.passed for item in checks)
        report = Report(**request.model_dump(), id=request.submission_id, status="passed" if success else "failed",
                        success=success, checks=checks, created_at=now())
        return repository.save(report)

    @app.get("/reports/{submission_id}", response_model=Report, tags=["Отчёты"], summary="Отчёт по сдаче")
    def get_report(submission_id: UUID):
        report = app.state.repository.get(str(submission_id))
        if report is None:
            raise ApiError(404, "REPORT_NOT_FOUND", "Отчёт для этой сдачи ещё не создан.")
        return report

    @app.get("/assignments/{assignment_id}/reports", response_model=list[Report], tags=["Отчёты"],
             summary="Отчёты по заданию")
    def assignment_reports(assignment_id: str):
        return app.state.repository.list_for_assignment(assignment_id)

    return app


app = create_app()

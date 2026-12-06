import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import TypeAdapter

from common.api import ApiError, BodyLimitMiddleware, ERROR_RESPONSES, call_service, install_handlers, parse_response, read_upload
from common.config import Settings
from common.models import AnalysisRequest, Artifact, Assignment, AssignmentReports, ErrorDetail, Health, Identifier, Report, Submission, SubmissionResult, Summary
from gateway.repository import SubmissionRepository


logger = logging.getLogger("vyshbuild.gateway")
STATIC_DIR = Path(__file__).parent / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env("gateway")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.repository = SubmissionRepository(settings.data_dir)
        app.state.repository.recover_interrupted()
        async with httpx.AsyncClient(timeout=httpx.Timeout(settings.request_timeout, connect=min(3, settings.request_timeout)), trust_env=False) as client:
            app.state.client = client
            yield

    app = FastAPI(title="ВышBuild · API", version="1.0.0", lifespan=lifespan,
                  responses=ERROR_RESPONSES)
    install_handlers(app)
    app.add_middleware(BodyLimitMiddleware, limit=settings.max_file_bytes + 64 * 1024)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    async def get_remote_report(submission_id: str) -> Report:
        response = await call_service(app.state.client, "analysis", "GET", f"{settings.analysis_url}/reports/{submission_id}")
        return parse_response(response, Report, "analysis")

    async def finish(submission: Submission, upload: bytes | None = None) -> SubmissionResult:
        repository, identifier = app.state.repository, str(submission.id)
        try:
            artifact_url = f"{settings.store_url}/artifacts/{submission.artifact_id}"
            if upload is not None:
                response = await call_service(app.state.client, "store", "PUT", artifact_url,
                                              files={"file": (submission.filename, upload, "application/octet-stream")})
            else:
                # После потерянного ответа отчёт может уже существовать: повтор не зависит от Store.
                try:
                    report = await get_remote_report(identifier)
                except ApiError as error:
                    if error.status != 404:
                        raise
                else:
                    saved = repository.update(identifier, report.status)
                    return SubmissionResult(submission=saved, report=report)
                response = await call_service(app.state.client, "store", "GET", artifact_url)
            parse_response(response, Artifact, "store")
            repository.update(identifier, "analyzing")
            request = AnalysisRequest(submission_id=submission.id, artifact_id=submission.artifact_id,
                                      student_id=submission.student_id, assignment_id=submission.assignment_id)
            response = await call_service(app.state.client, "analysis", "POST", f"{settings.analysis_url}/reports", json=request.model_dump(mode="json"))
            report = parse_response(response, Report, "analysis")
            if any(getattr(report, key) != getattr(request, key) for key in AnalysisRequest.model_fields):
                raise ApiError(502, "REPORT_MISMATCH", "Получен отчёт для другой сдачи.", "analysis")
            saved = repository.update(identifier, report.status)
            logger.info("submission=%s status=%s", identifier, report.status)
            return SubmissionResult(submission=saved, report=report)
        except ApiError as error:
            error.detail.submission_id = identifier
            repository.update(identifier, "error", error.detail)
            logger.warning("submission=%s code=%s service=%s", identifier, error.detail.code, error.detail.service)
            raise
        except asyncio.CancelledError:
            repository.update(identifier, "error", ErrorDetail(code="INTERRUPTED", message="Обработка прервана. Доступен повтор проверки."))
            raise
        except Exception as error:
            detail = ErrorDetail(code="INTERNAL_ERROR", message="Обработка сдачи прервана внутренней ошибкой.", submission_id=identifier)
            repository.update(identifier, "error", detail)
            logger.exception("submission=%s", identifier)
            failure = ApiError(500, detail.code, detail.message)
            failure.detail = detail
            raise failure from error

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health", response_model=Health, tags=["Состояние"])
    def health():
        with app.state.repository.db.connect() as connection:
            connection.execute("SELECT 1")
        return Health(service="gateway")

    @app.post("/submissions", response_model=SubmissionResult, status_code=201, tags=["Сдачи"], summary="Загрузить и сразу проверить работу")
    async def submit(student_id: Annotated[Identifier, Form(description="Идентификатор студента")],
                     assignment_id: Annotated[Identifier, Form(description="Идентификатор задания")],
                     file: Annotated[UploadFile, File(description="ZIP-проект C++ или отдельный CPP/CC/CXX; до 10 МБ")]):
        filename, data = await read_upload(file, settings.max_file_bytes)
        submission = app.state.repository.create(student_id, assignment_id, filename)
        return await finish(submission, data)

    @app.get("/submissions/{submission_id}", response_model=Submission, tags=["Сдачи"], summary="Состояние сдачи, включая техническую ошибку")
    def get_submission(submission_id: UUID):
        return app.state.repository.get(str(submission_id))

    @app.get("/submissions/{submission_id}/report", response_model=Report, tags=["Отчёты"], summary="Подробный отчёт")
    async def report(submission_id: UUID):
        app.state.repository.get(str(submission_id))
        return await get_remote_report(str(submission_id))

    @app.post("/submissions/{submission_id}/retry", response_model=SubmissionResult, tags=["Сдачи"], summary="Повторить обработку после технической ошибки")
    async def retry(submission_id: UUID):
        submission = app.state.repository.claim_retry(str(submission_id))
        if submission.status in {"passed", "failed"}:
            return SubmissionResult(submission=submission, report=await get_remote_report(str(submission_id)))
        return await finish(submission)

    @app.get("/submissions/{submission_id}/artifact", tags=["Сдачи"], summary="Скачать исходный файл",
             response_class=Response, responses={200: {"content": {"application/octet-stream": {}}}})
    async def artifact(submission_id: UUID):
        submission = app.state.repository.get(str(submission_id))
        response = await call_service(app.state.client, "store", "GET", f"{settings.store_url}/artifacts/{submission.artifact_id}/content")
        return Response(response.content, media_type="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(submission.filename, safe='')}"})

    @app.get("/assignments", response_model=list[Assignment], tags=["Задания"], summary="Задания с зарегистрированными сдачами")
    def assignments():
        return app.state.repository.assignments()

    @app.get("/assignments/{assignment_id}/reports", response_model=AssignmentReports, tags=["Отчёты"], summary="Сдачи, отчёты и сводка по заданию")
    async def assignment_reports(assignment_id: Identifier):
        submissions = app.state.repository.list_for_assignment(assignment_id)
        response = await call_service(app.state.client, "analysis", "GET", f"{settings.analysis_url}/assignments/{quote(assignment_id, safe='')}/reports")
        try:
            reports = TypeAdapter(list[Report]).validate_json(response.content)
        except ValueError as error:
            raise ApiError(502, "INVALID_SERVICE_RESPONSE", "Сервис analysis вернул некорректный список отчётов.", "analysis") from error
        reports_by_submission = {item.submission_id: item for item in reports}
        results, summary = [], Summary(total=len(submissions))
        for submission in submissions:
            saved_report = reports_by_submission.get(submission.id)
            if saved_report:
                submission = submission.model_copy(update={"status": saved_report.status, "error": None})
            key = submission.status if submission.status in {"passed", "failed", "error"} else "pending"
            setattr(summary, key, getattr(summary, key) + 1)
            results.append(SubmissionResult(submission=submission, report=saved_report))
        return AssignmentReports(assignment_id=assignment_id, summary=summary, submissions=results)

    return app


app = create_app()

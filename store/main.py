from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, File, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from common.api import ApiError, BodyLimitMiddleware, ERROR_RESPONSES, install_handlers, read_upload
from common.config import Settings
from common.models import Artifact, Health
from store.repository import ArtifactRepository


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env("store")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.repository = ArtifactRepository(settings.data_dir)
        yield

    app = FastAPI(title="ВышBuild · Хранилище", version="1.0.0", lifespan=lifespan,
                  description="Хранение и выдача неизменяемых артефактов.", responses=ERROR_RESPONSES)
    install_handlers(app)
    app.add_middleware(BodyLimitMiddleware, limit=settings.max_file_bytes + 64 * 1024)

    @app.get("/health", response_model=Health, tags=["Состояние"])
    def health():
        with app.state.repository.db.connect() as connection:
            connection.execute("SELECT 1")
        return Health(service="store")

    @app.put("/artifacts/{artifact_id}", response_model=Artifact, tags=["Артефакты"],
             summary="Сохранить файл; повтор идентичного запроса безопасен")
    async def put_artifact(artifact_id: UUID, file: Annotated[UploadFile, File()]):
        filename, data = await read_upload(file, settings.max_file_bytes)
        return await run_in_threadpool(app.state.repository.put, str(artifact_id), filename, data)

    @app.get("/artifacts/{artifact_id}", response_model=Artifact, tags=["Артефакты"], summary="Метаданные файла")
    def get_artifact(artifact_id: UUID):
        return app.state.repository.get(str(artifact_id))

    @app.get("/artifacts/{artifact_id}/content", response_class=FileResponse, tags=["Артефакты"],
             summary="Скачать файл", responses={200: {"content": {"application/octet-stream": {}}}})
    def get_content(artifact_id: UUID):
        artifact = app.state.repository.get(str(artifact_id))
        path = app.state.repository.files / str(artifact_id)
        if not path.is_file():
            raise ApiError(500, "ARTIFACT_CONTENT_MISSING", "Содержимое сохранённого артефакта отсутствует.")
        return FileResponse(path, filename=artifact.filename, media_type="application/octet-stream")

    return app


app = create_app()

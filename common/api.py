import asyncio
import logging
from pathlib import PurePosixPath

import httpx
from fastapi import FastAPI, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from common.models import ErrorDetail, ErrorResponse


logger = logging.getLogger("vyshbuild")
ERROR_RESPONSES = {
    code: {"model": ErrorResponse, "description": text}
    for code, text in {
        404: "Ресурс не найден", 409: "Конфликт состояния", 413: "Файл слишком большой",
        422: "Некорректный запрос", 502: "Ошибка ответа сервиса",
        503: "Сервис недоступен", 504: "Время ожидания истекло",
    }.items()
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, service: str | None = None):
        self.status = status
        self.detail = ErrorDetail(code=code, message=message, service=service)


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error_handler(request, error: ApiError):
        return JSONResponse(status_code=error.status, content={"error": error.detail.model_dump()})

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, error: RequestValidationError):
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
        detail = ErrorDetail(code="VALIDATION_ERROR", message=f"Проверьте параметры: {fields}.")
        return JSONResponse(status_code=422, content={"error": detail.model_dump()})

    @app.exception_handler(HTTPException)
    async def http_error_handler(request, error: HTTPException):
        detail = ErrorDetail(code="HTTP_ERROR", message=str(error.detail))
        return JSONResponse(status_code=error.status_code, content={"error": detail.model_dump()})

    @app.exception_handler(Exception)
    async def internal_error_handler(request, error: Exception):
        logger.exception("Ошибка обработки %s %s", request.method, request.url.path)
        detail = ErrorDetail(code="INTERNAL_ERROR", message="Внутренняя ошибка сервиса.")
        return JSONResponse(status_code=500, content={"error": detail.model_dump()})


class BodyLimitMiddleware:
    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            return await self.app(scope, receive, send)
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            data = message.get("body", b"")
            size += len(data)
            if size > self.limit:
                response = JSONResponse(status_code=413, content={"error": {
                    "code": "REQUEST_TOO_LARGE", "message": "Превышен допустимый размер запроса."
                }})
                return await response(scope, receive, send)
            chunks.append(data)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


async def read_upload(file: UploadFile, limit: int) -> tuple[str, bytes]:
    data = await file.read(limit + 1)
    await file.close()
    if len(data) > limit:
        raise ApiError(413, "FILE_TOO_LARGE", f"Размер файла не должен превышать {limit // 1024 // 1024} МБ.")
    filename = PurePosixPath((file.filename or "artifact").replace("\\", "/")).name
    filename = "".join(c for c in filename if c.isprintable())[:200] or "artifact"
    return filename, data


async def call_service(client: httpx.AsyncClient, service: str, method: str, url: str, **kwargs) -> httpx.Response:
    try:
        async with asyncio.timeout(client.timeout.read or 15):
            response = await client.request(method, url, **kwargs)
    except (httpx.TimeoutException, TimeoutError) as error:
        raise ApiError(504, "SERVICE_TIMEOUT", f"Сервис {service} не ответил вовремя.", service) from error
    except httpx.RequestError as error:
        raise ApiError(503, "SERVICE_UNAVAILABLE", f"Сервис {service} недоступен.", service) from error
    if response.is_error:
        try:
            detail = ErrorResponse.model_validate(response.json()).error
        except (ValueError, TypeError):
            detail = ErrorDetail(code="UPSTREAM_ERROR", message=f"Ошибка ответа сервиса {service}.", service=service)
        status = response.status_code if response.status_code in {404, 409, 413, 422, 503, 504} else 502
        raise ApiError(status, detail.code, detail.message, detail.service or service)
    return response


def parse_response(response: httpx.Response, model, service: str):
    try:
        return model.model_validate(response.json())
    except (ValueError, TypeError) as error:
        raise ApiError(502, "INVALID_SERVICE_RESPONSE", f"Сервис {service} вернул некорректный ответ.", service) from error

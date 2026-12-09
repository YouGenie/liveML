import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr, field_validator

from app.classifier import Category, ClassificationError, Classifier, LMStudioClassifier

MAX_TEXT_LENGTH = 500
LOGGER = logging.getLogger("uvicorn.error")


class Ticket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= MAX_TEXT_LENGTH:
            raise ValueError("text must contain 1 to 500 characters after trimming")
        return value


class Version(BaseModel):
    version: str
    commit: str
    model: str
    prompt_version: str


class PredictionResponse(BaseModel):
    category: Category
    version: str
    request_id: str


def studio_client() -> httpx.Client:
    url = os.environ.get("LM_BASE_URL", "http://127.0.0.1:1234/v1")
    timeout = float(os.environ.get("LM_TIMEOUT_SECONDS", "90"))
    token = os.environ.get("LM_API_TOKEN")
    return httpx.Client(
        base_url=url.rstrip("/") + "/",
        timeout=httpx.Timeout(timeout, connect=min(timeout, 5)),
        headers={"Authorization": f"Bearer {token}"} if token else {},
        trust_env=False,
    )


@asynccontextmanager
async def production_lifespan(app: FastAPI):
    release_id = os.environ["RELEASE_ID"]
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", release_id) is None:
        raise ValueError("Invalid RELEASE_ID")
    path = Path(os.environ.get("RELEASE_DIR", ".runtime/releases")) / f"{release_id}.json"
    manifest = json.loads(path.read_text())
    if manifest["version"] != release_id or manifest["gate"]["passed"] is not True:
        raise ValueError("Release manifest is not approved")
    model = manifest["inputs"]["model"]["id"]
    app.state.version = Version(
        version=release_id,
        commit=manifest["inputs"]["commit"],
        model=model,
        prompt_version=manifest["prompt_registry_uri"],
    )
    with studio_client() as client:
        app.state.classifier = LMStudioClassifier(
            client, model, manifest["prompt"], manifest["inputs"]["model"]["generation"]
        )
        yield


def create_app(classifier: Classifier | None = None, version: Version | None = None) -> FastAPI:
    app = FastAPI(title="Маршрутизация заявок", lifespan=production_lifespan if classifier is None else None)
    if classifier is not None:
        if version is None:
            raise ValueError("An injected classifier needs version metadata")
        app.state.classifier = classifier
        app.state.version = version

    @app.middleware("http")
    async def observe(request: Request, call_next):
        start = perf_counter()
        request_id = str(uuid4())
        request.state.request_id = request_id
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            LOGGER.info(
                json.dumps(
                    {
                        "request_id": request_id,
                        "status": status,
                        "version": app.state.version.version,
                        "duration_ms": round((perf_counter() - start) * 1000, 2),
                        "input_chars": getattr(request.state, "input_chars", None),
                        "input_tokens": getattr(request.state, "input_tokens", None),
                        "output_tokens": getattr(request.state, "output_tokens", None),
                    }
                )
            )

    @app.exception_handler(RequestValidationError)
    async def invalid_ticket(request: Request, _error: RequestValidationError):
        return api_error(request, 422, "invalid_input", "Передайте text от 1 до 500 символов.")

    @app.exception_handler(ClassificationError)
    async def model_error(request: Request, error: ClassificationError):
        return api_error(request, error.status_code, error.code, "Модель не завершила классификацию.")

    @app.get("/health")
    def health():
        return {"status": "ready"}

    @app.get("/version", response_model=Version)
    def get_version():
        return app.state.version

    @app.post("/predict", response_model=PredictionResponse)
    def predict(ticket: Ticket, request: Request):
        request.state.input_chars = len(ticket.text)
        prediction = app.state.classifier.classify(ticket.text)
        request.state.input_tokens = prediction.input_tokens
        request.state.output_tokens = prediction.output_tokens
        return PredictionResponse(
            category=prediction.category,
            version=app.state.version.version,
            request_id=request.state.request_id,
        )

    return app


def api_error(request: Request, status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": request.state.request_id},
    )


app = create_app()

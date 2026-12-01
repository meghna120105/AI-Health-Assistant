import hmac
import logging
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import pymupdf as fitz
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from openai import AsyncOpenAI, OpenAI, OpenAIError
from pydantic import BaseModel, Field

from backend.auth import (
    SESSION_COOKIE_NAME,
    SESSION_LIFETIME_SECONDS,
    AccountExistsError,
    AuthSession,
    AuthStore,
    AuthValidationError,
    InvalidCredentialsError,
    InvalidSessionError,
)
from backend.pipeline import HealthPipeline, HealthProcessingError
from backend.rag import HealthKnowledgeBase, list_fact_sheet_sources
from backend.settings import ROOT_DIR, Settings, get_settings


logger = logging.getLogger(__name__)
settings = get_settings()
chat_client: AsyncOpenAI | None = None
embedding_client: OpenAI | None = None
knowledge_base: HealthKnowledgeBase | None = None
pipeline: HealthPipeline | None = None
active_rag_backend = settings.rag_backend
auth_store = AuthStore(settings.resolved_auth_db_path)


def configuration_errors(config: Settings) -> list[str]:
    problems = []
    if config.llm_provider.strip().lower() != "openrouter":
        problems.append("Set LLM_PROVIDER=openrouter.")
    if not config.openrouter_api_key.strip():
        problems.append("Set OPENROUTER_API_KEY in .env.")
    if not config.chat_model.strip():
        problems.append("Set CHAT_MODEL in .env.")
    if not config.embedding_model.strip():
        problems.append("Set EMBEDDING_MODEL in .env.")
    return problems


@asynccontextmanager
async def lifespan(_app: FastAPI):
    del _app
    global active_rag_backend, auth_store, chat_client, embedding_client
    global knowledge_base, pipeline

    auth_store = AuthStore(settings.resolved_auth_db_path)
    auth_store.initialize()
    problems = configuration_errors(settings)
    if not problems:
        chat_client = AsyncOpenAI(
            api_key=settings.openrouter_api_key,
            base_url="https://openrouter.ai/api/v1",
        )
        embedding_client = OpenAI(
            api_key=settings.openrouter_api_key,
            base_url="https://openrouter.ai/api/v1",
        )
        try:
            knowledge_base = HealthKnowledgeBase(settings, embedding_client)
        except RuntimeError as exc:
            if settings.rag_backend.strip().lower() != "chroma":
                raise
            logger.warning("%s Falling back to the local search index.", exc)
            local_settings = settings.model_copy(update={"rag_backend": "local"})
            knowledge_base = HealthKnowledgeBase(local_settings, embedding_client)
        active_rag_backend = knowledge_base.backend
        pipeline = HealthPipeline(chat_client, settings, knowledge_base)
    yield
    pipeline = None
    knowledge_base = None
    if chat_client is not None:
        await chat_client.close()
        chat_client = None
    if embedding_client is not None:
        embedding_client.close()
        embedding_client = None


app = FastAPI(title="Aarogya AI API", version="0.3.0", lifespan=lifespan)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class CredentialsRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


def ensure_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return
    actual = urlsplit(origin)
    expected_host = request.headers.get("host", "").casefold()
    if actual.scheme != request.url.scheme or actual.netloc.casefold() != expected_host:
        raise HTTPException(status_code=403, detail="This request was not allowed.")


def require_authenticated_session(request: Request) -> None:
    session = auth_store.get_session(request.cookies.get(SESSION_COOKIE_NAME))
    if session is None:
        raise HTTPException(
            status_code=401,
            detail="Sign in to continue. Your session may have expired.",
        )
    csrf_token = request.headers.get("x-csrf-token", "")
    if not csrf_token or not hmac.compare_digest(csrf_token, session.csrf_token):
        raise HTTPException(status_code=403, detail="Refresh the page and try again.")


def set_session_cookie(response: Response, session: AuthSession, request: Request) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session.session_token,
        max_age=SESSION_LIFETIME_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )


def session_response(session: AuthSession) -> dict[str, Any]:
    return {
        "authenticated": True,
        "user": {"email": session.email},
        "csrf_token": session.csrf_token,
    }


def require_pipeline() -> HealthPipeline:
    if pipeline is None:
        problems = configuration_errors(settings)
        if problems:
            detail = "AI is not configured. " + " ".join(problems)
        else:
            detail = "The AI service is not ready. Restart the server and check its setup."
        raise HTTPException(status_code=503, detail=detail)
    return pipeline


async def run_pipeline(
    active_pipeline: HealthPipeline, question: str, report_text: str = ""
) -> dict[str, Any]:
    try:
        return await active_pipeline.run(question, report_text=report_text)
    except OpenAIError as exc:
        logger.warning("OpenRouter request failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail=(
                "OpenRouter could not process this request. Check the API key, "
                "model access, and account limits in your local setup."
            ),
        ) from exc
    except HealthProcessingError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/health")
async def health():
    problems = configuration_errors(settings)
    return {
        "status": "ok",
        "configured": not problems,
        "setup_errors": problems,
        "provider": settings.llm_provider,
        "rag_backend": active_rag_backend,
    }


@app.post("/api/auth/register")
def register_account(
    payload: RegisterRequest, request: Request, response: Response
):
    ensure_same_origin(request)
    try:
        session = auth_store.register(payload.email, payload.password)
    except AccountExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AuthValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    set_session_cookie(response, session, request)
    return session_response(session)


@app.post("/api/auth/login")
def login(payload: CredentialsRequest, request: Request, response: Response):
    ensure_same_origin(request)
    try:
        session = auth_store.login(payload.email, payload.password)
    except (AuthValidationError, InvalidCredentialsError) as exc:
        raise HTTPException(
            status_code=401, detail="Email or password is incorrect."
        ) from exc
    set_session_cookie(response, session, request)
    return session_response(session)


@app.get("/api/auth/session")
def current_session(request: Request, response: Response):
    user = auth_store.get_session(request.cookies.get(SESSION_COOKIE_NAME))
    if user is None:
        response.delete_cookie(
            SESSION_COOKIE_NAME, path="/", httponly=True, samesite="lax"
        )
        return {"authenticated": False}
    return {
        "authenticated": True,
        "user": {"email": user.email},
        "csrf_token": user.csrf_token,
    }


@app.post(
    "/api/auth/password",
    dependencies=[Depends(require_authenticated_session)],
)
def change_password(
    payload: PasswordChangeRequest, request: Request, response: Response
):
    try:
        session = auth_store.change_password(
            request.cookies.get(SESSION_COOKIE_NAME),
            payload.current_password,
            payload.new_password,
        )
    except AuthValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except InvalidCredentialsError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except InvalidSessionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    set_session_cookie(response, session, request)
    return session_response(session)


@app.post(
    "/api/auth/logout",
    dependencies=[Depends(require_authenticated_session)],
)
def logout(request: Request, response: Response):
    auth_store.logout(request.cookies.get(SESSION_COOKIE_NAME))
    response.delete_cookie(
        SESSION_COOKIE_NAME, path="/", httponly=True, samesite="lax"
    )
    return {"authenticated": False}


@app.get("/api/sources")
async def sources():
    return {"sources": list_fact_sheet_sources(settings.resolved_fact_sheets_dir)}


@app.post(
    "/api/chat",
    dependencies=[Depends(require_authenticated_session)],
)
async def chat(request: ChatRequest):
    active_pipeline = require_pipeline()
    return await run_pipeline(active_pipeline, request.question)


@app.post(
    "/api/reports/analyze",
    dependencies=[Depends(require_authenticated_session)],
)
async def analyze_report(
    file: UploadFile = File(...),
    question: str = Form("Please explain this report in simple words."),
):
    active_pipeline = require_pipeline()
    filename = file.filename or ""
    if file.content_type != "application/pdf" and not filename.lower().endswith(
        ".pdf"
    ):
        raise HTTPException(status_code=415, detail="Please upload a PDF file.")

    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"The PDF must be no larger than {settings.max_upload_mb} MB.",
        )
    if not raw:
        raise HTTPException(status_code=400, detail="The uploaded PDF is empty.")

    try:
        with fitz.open(stream=raw, filetype="pdf") as document:
            if document.needs_pass:
                raise HTTPException(
                    status_code=422,
                    detail="This PDF is password-protected. Upload an unlocked PDF.",
                )
            if document.page_count == 0:
                raise HTTPException(
                    status_code=400, detail="This PDF has no readable pages."
                )
            report_text = "\n".join(page.get_text("text") for page in document)
    except HTTPException:
        raise
    except (fitz.FileDataError, RuntimeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="This PDF is damaged or could not be read."
        ) from exc

    if not report_text.strip():
        raise HTTPException(
            status_code=422,
            detail=(
                "No selectable text was found. This may be a scanned or image-only "
                "PDF; OCR is not set up, so it cannot be explained."
            ),
        )

    return await run_pipeline(
        active_pipeline,
        question,
        report_text=report_text[:24000],
    )


@app.get("/", include_in_schema=False)
async def web_home():
    return FileResponse(ROOT_DIR / "index.html")


@app.get("/styles.css", include_in_schema=False)
async def web_styles():
    return FileResponse(ROOT_DIR / "styles.css", media_type="text/css")


@app.get("/app.js", include_in_schema=False)
async def web_script():
    return FileResponse(ROOT_DIR / "app.js", media_type="text/javascript")

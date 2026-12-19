import re
import os
import secrets
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.assessment import (
    PracticeRequest,
    PracticeResponse,
    PracticeSubmitRequest,
    PracticeSubmitResponse,
    evaluate_answer_with_llm,
    generate_practice_with_llm,
    grade_answer,
)
from app.document_indexer import (
    UPLOAD_DIR,
    delete_document,
    index_document_file,
    list_documents,
    parse_keywords,
    rag_status,
)
from app.ollama_client import OllamaClient, OllamaError
from app.progress import build_deadlines, build_progress_report, build_study_plan
from app.sources import (
    Source,
    build_source_context,
    get_citations_from_answer,
    retrieve_sources,
)
from app.storage import (
    DEFAULT_USER_ID,
    add_chat_message,
    consume_google_oauth_state,
    create_auth_session,
    create_course,
    delete_auth_session,
    delete_calendar_event,
    delete_google_calendar_token,
    ensure_user,
    get_course,
    get_chat_messages,
    get_calendar_event,
    get_google_calendar_token,
    get_google_sync_token,
    get_learner_profile,
    get_topic_mastery_record,
    get_user_by_session,
    list_courses,
    list_calendar_events,
    list_chat_sessions,
    list_quiz_attempts,
    list_topic_mastery,
    save_calendar_event,
    save_google_calendar_token,
    save_google_oauth_state,
    save_google_sync_token,
    save_quiz_attempt,
    update_learner_profile,
    update_topic_mastery,
    upsert_google_user,
    upsert_chat_session,
)

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

app = FastAPI(
    title="Personal AI Tutoring Tool Backend",
    version="0.3.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

ollama = OllamaClient()
INDEX_JOBS: dict[str, dict] = {}


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    course: str = "Calculus II"
    topic: str = "Integration by parts"
    sessionId: str | None = None
    courseId: str | None = None


class ChatResponse(BaseModel):
    answer: str
    citations: list[dict]
    model: str
    retrievedSources: list[dict]
    sessionId: str


class DocumentUploadResponse(BaseModel):
    status: str
    document: dict
    rag: dict
    jobId: str | None = None
    message: str = ""


class DocumentDeleteResponse(BaseModel):
    status: str
    document: dict
    rag: dict


class CalendarEventRequest(BaseModel):
    course: str = Field(..., min_length=1, max_length=120)
    topic: str = Field("General review", max_length=120)
    title: str = Field(..., min_length=1, max_length=160)
    type: str = Field("assignment", max_length=40)
    dueDate: str = Field(..., min_length=8, max_length=30)
    source: str = Field("Personal calendar", max_length=80)
    courseId: str | None = None
    startAt: str | None = None
    endAt: str | None = None
    timezone: str = "Asia/Bangkok"


class CalendarEventResponse(BaseModel):
    status: str
    event: dict


class GoogleAuthResponse(BaseModel):
    status: str
    configured: bool
    clientId: str = ""
    authUrl: str = ""
    redirectUri: str = ""
    demoLogin: bool = False
    message: str = ""


class CourseCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field("", max_length=240)
    defaultTopic: str = Field("General review", max_length=120)


class GoogleCredentialRequest(BaseModel):
    credential: str = Field(..., min_length=20)


class LearnerProfileRequest(BaseModel):
    goal: str = Field("", max_length=240)
    explanationStyle: str = "step_by_step"
    preferredLanguage: str = "vi"
    dailyMinutes: int = Field(45, ge=15, le=240)
    studyDays: str = "weekdays"


def _bearer_token(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _current_user(request: Request) -> dict:
    token = _bearer_token(request)
    if token:
        user = get_user_by_session(token)
        if not user:
            raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
        return user

    # Backward-compatible local API access. Browser sessions use a signed-in user.
    return ensure_user(DEFAULT_USER_ID, "demo@tutorflow.local", "Demo student")


def _learner_context(user_id: str, course: str, topic: str) -> dict:
    profile = get_learner_profile(user_id)
    mastery = get_topic_mastery_record(course, topic, user_id=user_id)
    return {"profile": profile, "mastery": mastery}


def build_messages(request: ChatRequest, sources: list[Source], learner_context: dict | None = None) -> list[dict]:
    learner_context = learner_context or {}
    profile = learner_context.get("profile") or {}
    mastery = learner_context.get("mastery") or {}
    mastery_score = int(mastery.get("mastery", 46))
    explanation_style = profile.get("explanation_style") or "step_by_step"
    style_guidance = {
        "step_by_step": "Explain in ordered, incremental steps.",
        "concise": "Give the shortest complete explanation, without extra examples.",
        "example_first": "Start with one source-grounded example, then state the rule.",
        "socratic": "Use one guiding question before giving the final clarification.",
    }.get(explanation_style, "Explain in ordered, incremental steps.")
    learner_goal = profile.get("goal") or "No goal recorded"
    misconceptions = ", ".join((mastery.get("misconceptions") or [])[:5]) or "None recorded"
    source_ids = ", ".join(f"[{source.id}]" for source in sources) or "no source ids"
    system_prompt = (
        "You are a Vietnamese academic tutor inside a personal AI tutoring tool. "
        "Your job is chat tutoring only: explain concepts, examples, hints, and study next steps. "
        "Do not handle document upload, do not grade quiz answers, and do not claim that you changed stored data. "
        "Final answer only; do not show reasoning or hidden analysis. "
        "Write in Vietnamese as one concise tutoring response with at most 4 short sentences. "
        "Use standard Vietnamese only. Never use Chinese, Japanese, Korean, Han characters, or mixed-language fragments. "
        "For C programming, translate pointer as 'con trỏ', address as 'địa chỉ', and dereference as 'truy cập giá trị qua con trỏ'. "
        "If a term sounds unnatural in Vietnamese, keep the English technical term in parentheses. "
        "Use only the provided SOURCES for course-specific facts; if the sources are not enough, say the course material is not enough. "
        "Adapt depth and scaffolding to the supplied learner profile. Address known misconceptions directly, "
        "but never claim the learner has a misconception that is not listed. "
        f"When using a source, cite it exactly with one of these ids: {source_ids}. "
        "Do not invent facts, citations, page numbers, formulas, or source ids."
    )

    user_prompt = f"""
COURSE: {request.course}
TOPIC: {request.topic}

LEARNER PROFILE:
- Mastery: {mastery_score}/100
- Mastery confidence: {float(mastery.get("confidence") or 0):.2f}
- Previous attempts: {int(mastery.get("attempts") or 0)}
- Goal: {learner_goal}
- Preferred explanation style: {explanation_style}
- Style instruction: {style_guidance}
- Known misconceptions: {misconceptions}

SOURCES:
{build_source_context(sources)}

QUESTION:
{request.message}

RESPONSE REQUIREMENTS:
- Answer in Vietnamese.
- Use clear Vietnamese or English technical terms only. Do not mix in Chinese/Japanese/Korean/Han characters.
- For C programming: pointer = con trỏ, address = địa chỉ, dereference = truy cập giá trị qua con trỏ.
- Keep it very concise, at most 4 short sentences. Do not include your reasoning process.
- If mastery is below 50, begin with a foundation-level explanation and one concrete example.
- If mastery is 50-74, connect the concept to an application and ask one checking question.
- If mastery is at least 75, emphasize transfer, comparison, or a harder application.
- Follow the preferred explanation style unless it conflicts with source grounding.
- Cite sources with ids shown in SOURCES, for example [S1] or [S2].
- If the retrieved sources are not enough, say the course material is not enough.
- Do not answer as the upload tool or grading tool; stay in tutor chat mode.
"""

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def serialize_sources(sources: list[Source]) -> list[dict]:
    return [
        {
            "sourceId": source.id,
            "title": source.title,
            "page": source.page,
            "documentId": source.documentId,
            "score": source.score,
        }
        for source in sources
    ]


def _safe_filename(filename: str) -> str:
    stem = Path(filename).stem or "document"
    suffix = Path(filename).suffix.lower()
    safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", stem).strip("-")[:80] or "document"
    return f"{safe_stem}{suffix}"


async def _save_upload(file: UploadFile) -> Path:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".pdf", ".txt", ".md"}:
        raise HTTPException(status_code=400, detail="Only .pdf, .txt, and .md files are supported now")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    destination = UPLOAD_DIR / _safe_filename(file.filename or "document")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    destination.write_bytes(content)
    return destination


async def _run_document_index_job(
    job_id: str,
    saved_path: Path,
    title: str,
    keywords: list[str],
    course: str | None,
    course_id: str | None,
) -> None:
    INDEX_JOBS[job_id].update({"status": "running", "message": "Indexing and embedding document..."})
    try:
        result = await index_document_file(
            file_path=saved_path,
            title=title,
            keywords=keywords,
            embedder=ollama.embed_texts,
            embedding_model=ollama.embedding_model,
            replace_existing_document=True,
            course=course,
            course_id=course_id,
        )
        INDEX_JOBS[job_id].update(
            {
                "status": "complete",
                "message": "Document indexed and embedded.",
                "document": result,
                "rag": rag_status(),
            }
        )
    except Exception as exc:
        INDEX_JOBS[job_id].update(
            {
                "status": "failed",
                "message": f"Document indexing failed: {exc}",
                "error": str(exc),
                "rag": rag_status(),
            }
        )


def _public_base_url(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _google_redirect_uri(request: Request) -> str:
    # Use the current public URL so temporary Colab/Cloudflare domains do not require editing .env.
    return f"{_public_base_url(request)}/api/auth/google/callback"


def _google_auth_url(request: Request, user_id: str) -> tuple[str, str]:
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    redirect_uri = _google_redirect_uri(request)
    if not client_id:
        return "", redirect_uri
    state = secrets.token_urlsafe(32)
    save_google_oauth_state(user_id, state, redirect_uri)
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile https://www.googleapis.com/auth/calendar.events",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}", redirect_uri


def _google_configured_for_calendar() -> bool:
    return bool(
        os.getenv("GOOGLE_CLIENT_ID", "").strip()
        and os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    )


def _token_with_expiry(token: dict, previous: dict | None = None) -> dict:
    merged = {**(previous or {}), **token}
    if token.get("expires_in"):
        merged["expires_at"] = (
            datetime.now(timezone.utc) + timedelta(seconds=int(token["expires_in"]))
        ).isoformat()
    return merged


async def _google_access_token(user_id: str) -> str:
    token = get_google_calendar_token(user_id)
    if not token or not token.get("access_token"):
        raise HTTPException(status_code=401, detail="Google Calendar is not connected")

    expires_at = token.get("expires_at")
    still_valid = True
    if expires_at:
        try:
            still_valid = datetime.fromisoformat(expires_at) > datetime.now(timezone.utc) + timedelta(seconds=60)
        except ValueError:
            still_valid = False
    if still_valid:
        return token["access_token"]

    refresh_token = token.get("refresh_token")
    if not refresh_token:
        raise HTTPException(status_code=401, detail="Google Calendar authorization expired. Reconnect it.")
    payload = {
        "client_id": os.getenv("GOOGLE_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post("https://oauth2.googleapis.com/token", data=payload)
    if response.status_code >= 400:
        raise HTTPException(status_code=401, detail="Google Calendar authorization could not be refreshed")
    refreshed = _token_with_expiry(response.json(), token)
    save_google_calendar_token(user_id, refreshed)
    return refreshed["access_token"]


async def _fetch_google_calendar_events(
    access_token: str,
    sync_token: str = "",
    calendar_id: str = "primary",
) -> tuple[list[dict], str]:
    params = {
        "singleEvents": "true",
        "showDeleted": "true",
        "maxResults": "250",
    }
    if sync_token:
        params["syncToken"] = sync_token
    else:
        params["timeMin"] = (
            datetime.now(timezone.utc) - timedelta(days=30)
        ).isoformat().replace("+00:00", "Z")

    events: list[dict] = []
    next_sync_token = ""
    page_token = ""
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            request_params = {**params}
            if page_token:
                request_params["pageToken"] = page_token
            response = await client.get(
                f"https://www.googleapis.com/calendar/v3/calendars/{quote(calendar_id, safe='')}/events",
                params=request_params,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if response.status_code == 410:
                raise HTTPException(status_code=410, detail="Google Calendar sync token expired")
            if response.status_code >= 400:
                raise HTTPException(status_code=502, detail=f"Google Calendar API error: {response.text[:300]}")
            payload = response.json()
            events.extend(payload.get("items", []))
            page_token = payload.get("nextPageToken", "")
            next_sync_token = payload.get("nextSyncToken", next_sync_token)
            if not page_token:
                break
    return events, next_sync_token


def _calendar_event_to_deadline(event: dict, fallback_course: str = "Current course") -> dict:
    start = event.get("start") or {}
    end = event.get("end") or {}
    due_date = start.get("date") or str(start.get("dateTime") or "")[:10]
    title = event.get("summary") or "Google Calendar event"
    title_lower = title.lower()
    private = ((event.get("extendedProperties") or {}).get("private") or {})
    if any(value in title_lower for value in ("exam", "midterm", "final", "thi ", "kỳ thi")):
        event_type = "exam"
    elif any(value in title_lower for value in ("assignment", "homework", "bài tập")):
        event_type = "assignment"
    elif any(value in title_lower for value in ("quiz", "kiểm tra")):
        event_type = "quiz"
    else:
        event_type = "review"
    return {
        "course": private.get("tutorflowCourse") or fallback_course,
        "topic": private.get("tutorflowTopic") or title,
        "title": title,
        "type": private.get("tutorflowType") or event_type,
        "dueDate": due_date,
        "source": "Google Calendar",
        "googleEventId": event.get("id"),
        "startAt": start.get("dateTime") or start.get("date"),
        "endAt": end.get("dateTime") or end.get("date"),
        "timezone": start.get("timeZone") or end.get("timeZone"),
        "status": event.get("status") or "confirmed",
        "etag": event.get("etag"),
    }


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/api/model/health")
async def model_health() -> dict:
    try:
        tags = await ollama.check_connection()
    except OllamaError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "status": "ok",
        "model": ollama.model,
        "assessmentModel": ollama.assessment_model,
        "embeddingModel": ollama.embedding_model,
        "ollama": tags,
        "rag": rag_status(),
    }


@app.get("/api/rag/status")
def get_rag_status() -> dict:
    return {"status": "ok", "rag": rag_status()}


@app.get("/api/courses")
async def get_courses() -> dict:
    return {"status": "ok", "courses": list_courses()}


@app.post("/api/courses")
async def add_course(request: CourseCreateRequest) -> dict:
    try:
        course = create_course(
            name=request.name,
            description=request.description,
            default_topic=request.defaultTopic,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"Cannot create course: {exc}") from exc
    return {"status": "ok", "course": course}


@app.get("/api/auth/google/login", response_model=GoogleAuthResponse)
async def google_login(request: Request) -> GoogleAuthResponse:
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    demo_login = os.getenv("ENABLE_DEMO_LOGIN", "").strip().lower() in {"1", "true", "yes", "on"}
    redirect_uri = _google_redirect_uri(request)
    if not client_id:
        return GoogleAuthResponse(
            status="config_required",
            configured=False,
            redirectUri=redirect_uri,
            demoLogin=demo_login,
            message=(
                "Google OAuth is not configured. Use teacher demo login for Colab, or set "
                "GOOGLE_CLIENT_ID after creating OAuth credentials in Google Cloud."
            ),
        )
    return GoogleAuthResponse(
        status="ok",
        configured=True,
        clientId=client_id,
        redirectUri=redirect_uri,
        demoLogin=demo_login,
    )


@app.post("/api/auth/google/verify")
async def verify_google_login(payload: GoogleCredentialRequest) -> dict:
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not client_id:
        raise HTTPException(status_code=503, detail="Google Sign-In is not configured")
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": payload.credential},
        )
    if response.status_code >= 400:
        raise HTTPException(status_code=401, detail="Google credential could not be verified")
    profile = response.json()
    if profile.get("aud") != client_id:
        raise HTTPException(status_code=401, detail="Google credential was issued for another application")
    if profile.get("email_verified") not in {True, "true", "True", "1"}:
        raise HTTPException(status_code=401, detail="Google email is not verified")
    user = upsert_google_user(
        google_sub=profile.get("sub", ""),
        email=profile.get("email", ""),
        name=profile.get("name") or profile.get("email", "Student"),
    )
    return {"status": "ok", "user": user, "sessionToken": create_auth_session(user["id"])}


@app.post("/api/auth/demo")
async def demo_login() -> dict:
    enabled = os.getenv("ENABLE_DEMO_LOGIN", "").strip().lower() in {"1", "true", "yes", "on"}
    if not enabled:
        raise HTTPException(status_code=403, detail="Demo login is disabled")
    user = ensure_user("demo-teacher", "cloud-demo@tutorflow.local", "Teacher demo")
    return {"status": "ok", "user": user, "sessionToken": create_auth_session(user["id"])}


@app.get("/api/auth/me")
async def auth_me(request: Request) -> dict:
    return {"status": "ok", "user": _current_user(request)}


@app.post("/api/auth/logout")
async def auth_logout(request: Request) -> dict:
    delete_auth_session(_bearer_token(request))
    return {"status": "ok"}


@app.get("/api/learner/profile")
async def learner_profile(request: Request) -> dict:
    user = _current_user(request)
    return {"status": "ok", "profile": get_learner_profile(user["id"])}


@app.put("/api/learner/profile")
async def save_learner_profile(request: Request, payload: LearnerProfileRequest) -> dict:
    user = _current_user(request)
    profile = update_learner_profile(
        user["id"],
        payload.goal,
        payload.explanationStyle,
        payload.preferredLanguage,
        payload.dailyMinutes,
        payload.studyDays,
    )
    return {"status": "ok", "profile": profile}


@app.get("/api/google/calendar/status")
async def google_calendar_status(request: Request) -> dict:
    user = _current_user(request)
    configured = bool(os.getenv("GOOGLE_CLIENT_ID", "").strip())
    calendar_configured = _google_configured_for_calendar()
    connected = bool(get_google_calendar_token(user["id"]))
    redirect_uri = _google_redirect_uri(request)
    return {
        "status": "ok",
        "configured": configured,
        "calendarConfigured": calendar_configured,
        "connected": connected,
        "redirectUri": redirect_uri,
        "javascriptOrigin": _public_base_url(request),
        "mode": "connected" if connected else ("oauth-ready" if calendar_configured else "config-required"),
        "message": (
            "Google Calendar is connected and can sync events."
            if connected
            else (
                "Google Calendar OAuth can be started."
                if calendar_configured
                else "Google Calendar sync needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET."
            )
        ),
        "requiredScopes": ["openid", "email", "profile", "https://www.googleapis.com/auth/calendar.events"],
    }


@app.post("/api/google/calendar/connect")
async def connect_google_calendar(request: Request) -> dict:
    user = _current_user(request)
    if not _google_configured_for_calendar():
        raise HTTPException(status_code=503, detail="Google Calendar OAuth credentials are missing")
    auth_url, redirect_uri = _google_auth_url(request, user["id"])
    return {"status": "ok", "authUrl": auth_url, "redirectUri": redirect_uri}


@app.get("/api/auth/google/callback")
async def google_auth_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    if error:
        return RedirectResponse(url=f"/?googleCalendar=error&detail={error}")
    if not code:
        return RedirectResponse(url="/?googleCalendar=error&detail=missing_code")
    if not _google_configured_for_calendar():
        return RedirectResponse(url="/?googleCalendar=error&detail=missing_google_secret")
    oauth_state = consume_google_oauth_state(state)
    if not oauth_state:
        return RedirectResponse(url="/?googleCalendar=error&detail=invalid_state")

    payload = {
        "code": code,
        "client_id": os.getenv("GOOGLE_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
        "redirect_uri": oauth_state["redirect_uri"],
        "grant_type": "authorization_code",
    }
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post("https://oauth2.googleapis.com/token", data=payload)
    if response.status_code >= 400:
        return RedirectResponse(url="/?googleCalendar=error&detail=token_exchange_failed")
    save_google_calendar_token(oauth_state["user_id"], _token_with_expiry(response.json()))
    return RedirectResponse(url="/?googleCalendar=connected")


@app.post("/api/google/calendar/sync")
async def sync_google_calendar(request: Request, course: str = "Current course") -> dict:
    user = _current_user(request)
    calendar_id = "primary"
    access_token = await _google_access_token(user["id"])
    sync_token = get_google_sync_token(user["id"], calendar_id)
    try:
        events, next_sync_token = await _fetch_google_calendar_events(
            access_token,
            sync_token=sync_token,
            calendar_id=calendar_id,
        )
    except HTTPException as exc:
        if exc.status_code != 410:
            raise
        save_google_sync_token(user["id"], "", calendar_id)
        events, next_sync_token = await _fetch_google_calendar_events(
            access_token,
            calendar_id=calendar_id,
        )
    saved = []
    for event in events:
        deadline = _calendar_event_to_deadline(event, fallback_course=course)
        if not deadline.get("googleEventId"):
            continue
        saved.append(
            save_calendar_event(
                course=deadline["course"],
                topic=deadline["topic"],
                title=deadline["title"],
                event_type=deadline["type"],
                due_date=deadline["dueDate"],
                source=deadline["source"],
                user_id=user["id"],
                google_event_id=deadline["googleEventId"],
                calendar_id=calendar_id,
                start_at=deadline["startAt"],
                end_at=deadline["endAt"],
                event_timezone=deadline["timezone"],
                status=deadline["status"],
                etag=deadline["etag"],
            )
        )
    if next_sync_token:
        save_google_sync_token(user["id"], next_sync_token, calendar_id)
    return {"status": "ok", "changed": len(saved), "events": saved, "incremental": bool(sync_token)}


@app.post("/api/google/calendar/events", response_model=CalendarEventResponse)
async def create_google_calendar_event(
    http_request: Request,
    request: CalendarEventRequest,
) -> CalendarEventResponse:
    user = _current_user(http_request)
    access_token = await _google_access_token(user["id"])
    calendar_id = "primary"
    if request.startAt:
        start = {"dateTime": request.startAt, "timeZone": request.timezone}
        if request.endAt:
            end_value = request.endAt
        else:
            try:
                end_value = (datetime.fromisoformat(request.startAt) + timedelta(hours=1)).isoformat()
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="startAt must be an ISO date-time") from exc
        end = {"dateTime": end_value, "timeZone": request.timezone}
    else:
        try:
            end_date = (datetime.fromisoformat(request.dueDate).date() + timedelta(days=1)).isoformat()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="dueDate must use YYYY-MM-DD format") from exc
        start = {"date": request.dueDate}
        end = {"date": end_date}
    event_body = {
        "summary": request.title,
        "description": f"TutorFlow study item for {request.course}: {request.topic}",
        "start": start,
        "end": end,
        "extendedProperties": {
            "private": {
                "tutorflowCourse": request.course,
                "tutorflowTopic": request.topic,
                "tutorflowType": request.type,
            }
        },
    }
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"https://www.googleapis.com/calendar/v3/calendars/{quote(calendar_id, safe='')}/events",
            json=event_body,
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Google Calendar create failed: {response.text[:300]}")
    google_event = response.json()
    deadline = _calendar_event_to_deadline(google_event, request.course)
    event = save_calendar_event(
        course=deadline["course"],
        topic=deadline["topic"],
        title=deadline["title"],
        event_type=deadline["type"],
        due_date=deadline["dueDate"],
        source=deadline["source"],
        course_id=request.courseId,
        user_id=user["id"],
        google_event_id=deadline["googleEventId"],
        calendar_id=calendar_id,
        start_at=deadline["startAt"],
        end_at=deadline["endAt"],
        event_timezone=deadline["timezone"],
        status=deadline["status"],
        etag=deadline["etag"],
    )
    return CalendarEventResponse(status="ok", event=event)


@app.delete("/api/google/calendar/disconnect")
async def disconnect_google_calendar(request: Request) -> dict:
    user = _current_user(request)
    token = get_google_calendar_token(user["id"])
    token_to_revoke = (token or {}).get("refresh_token") or (token or {}).get("access_token")
    if token_to_revoke:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(
                    "https://oauth2.googleapis.com/revoke",
                    data={"token": token_to_revoke},
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
        except httpx.HTTPError:
            pass
    delete_google_calendar_token(user["id"])
    return {"status": "ok"}


@app.get("/api/documents")
def get_documents(course: str | None = None) -> dict:
    rag = rag_status(course)
    return {"status": "ok", "documents": rag["documents"], "rag": rag}


@app.get("/api/chat/sessions")
async def get_chat_sessions(request: Request, course: str | None = None) -> dict:
    user = _current_user(request)
    return {"status": "ok", "sessions": list_chat_sessions(course=course, user_id=user["id"])}


@app.get("/api/chat/sessions/{session_id}/messages")
async def get_session_messages(request: Request, session_id: str) -> dict:
    user = _current_user(request)
    messages = get_chat_messages(session_id, user_id=user["id"])
    if not messages:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"status": "ok", "messages": messages}


@app.get("/api/practice/attempts")
async def get_practice_attempts(request: Request, course: str | None = None) -> dict:
    user = _current_user(request)
    return {"status": "ok", "attempts": list_quiz_attempts(course=course, user_id=user["id"])}


@app.get("/api/progress/monitor")
async def get_progress_monitor(request: Request, course: str | None = None) -> dict:
    user = _current_user(request)
    return build_progress_report(
        list_quiz_attempts(limit=100, course=course, user_id=user["id"]),
        list_topic_mastery(course=course, user_id=user["id"]),
        list_calendar_events(course=course, user_id=user["id"]),
        course=course,
    )


@app.get("/api/study-plan")
async def get_study_plan(request: Request, course: str | None = None) -> dict:
    user = _current_user(request)
    profile = get_learner_profile(user["id"])
    progress_report = build_progress_report(
        list_quiz_attempts(limit=100, course=course, user_id=user["id"]),
        list_topic_mastery(course=course, user_id=user["id"]),
        list_calendar_events(course=course, user_id=user["id"]),
        course=course,
    )
    days_per_week = {"daily": 7, "weekends": 2}.get(profile["study_days"], 5)
    return build_study_plan(
        progress_report,
        available_minutes=profile["daily_minutes"] * days_per_week,
        study_days=profile["study_days"],
        session_minutes=profile["daily_minutes"],
    )


@app.get("/api/integrations/mock-deadlines")
async def get_mock_deadlines(request: Request, course: str | None = None) -> dict:
    user = _current_user(request)
    return {
        "status": "ok",
        "deadlines": build_deadlines(
            list_calendar_events(course=course, user_id=user["id"]),
            include_mock=True,
            course=course,
        ),
    }


@app.get("/api/calendar/events")
async def get_calendar_events(request: Request, course: str | None = None) -> dict:
    user = _current_user(request)
    return {"status": "ok", "events": list_calendar_events(course=course, user_id=user["id"])}


@app.post("/api/calendar/events", response_model=CalendarEventResponse)
async def add_calendar_event(http_request: Request, request: CalendarEventRequest) -> CalendarEventResponse:
    user = _current_user(http_request)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", request.dueDate):
        raise HTTPException(status_code=400, detail="dueDate must use YYYY-MM-DD format")
    event = save_calendar_event(
        course=request.course,
        topic=request.topic,
        title=request.title,
        event_type=request.type,
        due_date=request.dueDate,
        source=request.source,
        course_id=request.courseId,
        user_id=user["id"],
        start_at=request.startAt,
        end_at=request.endAt,
        event_timezone=request.timezone,
    )
    return CalendarEventResponse(status="ok", event=event)


@app.delete("/api/calendar/events/{event_id}")
async def remove_calendar_event(request: Request, event_id: str) -> dict:
    user = _current_user(request)
    existing = get_calendar_event(event_id, user_id=user["id"])
    if not existing:
        raise HTTPException(status_code=404, detail="Calendar event not found")
    if existing.get("google_event_id"):
        access_token = await _google_access_token(user["id"])
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.delete(
                (
                    "https://www.googleapis.com/calendar/v3/calendars/"
                    f"{quote(existing.get('calendar_id') or 'primary', safe='')}/events/"
                    f"{quote(existing['google_event_id'], safe='')}"
                ),
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if response.status_code not in {204, 404, 410}:
            raise HTTPException(status_code=502, detail=f"Google Calendar delete failed: {response.text[:300]}")
    event = delete_calendar_event(event_id, user_id=user["id"])
    return {"status": "ok", "event": event}


@app.delete("/api/documents/{document_id}", response_model=DocumentDeleteResponse)
async def remove_document(document_id: str) -> DocumentDeleteResponse:
    document_ids = {document["documentId"] for document in list_documents()}
    if document_id not in document_ids:
        raise HTTPException(status_code=404, detail="Document not found")

    result = delete_document(document_id)
    return DocumentDeleteResponse(status="ok", document=result, rag=rag_status())


@app.post("/api/documents/upload", response_model=DocumentUploadResponse)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    title: str = Form(""),
    keywords: str = Form(""),
    course: str = Form(""),
    courseId: str = Form(""),
) -> DocumentUploadResponse:
    saved_path = await _save_upload(file)
    job_id = f"job-{uuid4().hex[:12]}"
    document_title = title.strip() or Path(file.filename or saved_path.name).stem
    INDEX_JOBS[job_id] = {
        "status": "queued",
        "message": "Document uploaded. Indexing will continue in the background.",
        "document": {
            "title": document_title,
            "sourcePath": str(saved_path),
            "course": course.strip(),
            "courseId": courseId.strip(),
            "chunksWritten": 0,
            "embeddedChunks": 0,
        },
        "rag": rag_status(),
    }
    background_tasks.add_task(
        _run_document_index_job,
        job_id,
        saved_path,
        document_title,
        parse_keywords(keywords),
        course.strip() or None,
        courseId.strip() or None,
    )
    return DocumentUploadResponse(
        status="queued",
        jobId=job_id,
        document=INDEX_JOBS[job_id]["document"],
        rag=INDEX_JOBS[job_id]["rag"],
        message=INDEX_JOBS[job_id]["message"],
    )


@app.get("/api/documents/jobs/{job_id}")
async def get_document_job(job_id: str) -> dict:
    job = INDEX_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Indexing job not found")
    return {"status": "ok", "jobId": job_id, **job}


def _personalized_practice_request(payload: PracticeRequest, user_id: str) -> PracticeRequest:
    profile = get_learner_profile(user_id)
    mastery = get_topic_mastery_record(payload.course, payload.topic, payload.mastery, user_id)
    return payload.model_copy(
        update={
            "mastery": mastery["mastery"],
            "masteryConfidence": mastery["confidence"],
            "attemptCount": mastery["attempts"],
            "learnerGoal": profile["goal"],
            "explanationStyle": profile["explanation_style"],
            "preferredLanguage": profile["preferred_language"],
            "misconceptions": mastery["misconceptions"],
        }
    )


def _personalized_submit_request(payload: PracticeSubmitRequest, user_id: str) -> tuple[PracticeSubmitRequest, dict]:
    mastery = get_topic_mastery_record(
        payload.course,
        payload.question.topic,
        payload.currentMastery,
        user_id,
    )
    return (
        payload.model_copy(
            update={
                "currentMastery": mastery["mastery"],
                "attemptCount": mastery["attempts"],
                "currentStreak": mastery["correct_streak"],
            }
        ),
        mastery,
    )


def _store_practice_result(
    payload: PracticeSubmitRequest,
    result: PracticeSubmitResponse,
    previous_mastery: dict,
    user_id: str,
) -> None:
    misconceptions = list(previous_mastery.get("misconceptions") or [])
    if result.correct and result.score >= 0.8:
        resolved = {
            value.strip().lower()
            for value in [payload.question.topic, *payload.question.expectedKeywords]
            if value.strip()
        }
        misconceptions = [item for item in misconceptions if item.strip().lower() not in resolved]
    else:
        for concept in result.missingConcepts:
            normalized = concept.strip()
            if normalized and normalized not in misconceptions:
                misconceptions.append(normalized)
    update_topic_mastery(
        payload.course,
        payload.question.topic,
        result.newMastery,
        user_id=user_id,
        confidence=result.masteryConfidence,
        attempts=int(previous_mastery.get("attempts") or 0) + 1,
        correct_streak=(int(previous_mastery.get("correct_streak") or 0) + 1 if result.score >= 0.8 else 0),
        misconceptions=misconceptions[-8:],
        last_practiced=datetime.now(timezone.utc).isoformat(),
        next_review=result.nextReview,
        course_id=payload.courseId,
    )
    save_quiz_attempt(
        payload.course,
        payload.question.topic,
        payload.question.model_dump(),
        payload.answer,
        result.model_dump(),
        course_id=payload.courseId,
        user_id=user_id,
    )


@app.post("/api/practice/recommend", response_model=PracticeResponse)
async def recommend_practice_questions(http_request: Request, request: PracticeRequest) -> PracticeResponse:
    user = _current_user(http_request)
    request = _personalized_practice_request(request, user["id"])
    query = request.prompt or request.topic
    sources = await retrieve_sources(
        query,
        request.topic,
        embedder=ollama.embed_texts,
        document_id=request.documentId,
        course=request.course,
    )
    if not sources:
        raise HTTPException(
            status_code=422,
            detail=(
                "Không tìm thấy nội dung phù hợp trong tài liệu của course/topic đã chọn. "
                "Hãy chọn đúng tài liệu, nhập topic sát nội dung hơn, hoặc chờ embedding hoàn tất."
            ),
        )
    try:
        return await generate_practice_with_llm(request, sources, ollama.assessment_chat)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Cannot generate practice questions: {exc}") from exc


@app.post("/api/practice/submit", response_model=PracticeSubmitResponse)
async def submit_practice_answer(http_request: Request, request: PracticeSubmitRequest) -> PracticeSubmitResponse:
    user = _current_user(http_request)
    request, previous_mastery = _personalized_submit_request(request, user["id"])
    if request.question.type == "multiple_choice":
        result = grade_answer(request)
        _store_practice_result(request, result, previous_mastery, user["id"])
        return result

    query = f"{request.question.topic} {request.question.question}"
    sources = await retrieve_sources(
        query,
        request.question.topic,
        embedder=ollama.embed_texts,
        document_id=request.documentId,
        course=request.course,
    )
    try:
        result = await evaluate_answer_with_llm(request, sources, ollama.chat)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Cannot evaluate short answer: {exc}") from exc
    _store_practice_result(request, result, previous_mastery, user["id"])
    return result


@app.post("/api/chat", response_model=ChatResponse)
async def chat(http_request: Request, request: ChatRequest) -> ChatResponse:
    user = _current_user(http_request)
    learner_context = _learner_context(user["id"], request.course, request.topic)
    session_id = upsert_chat_session(
        request.sessionId,
        request.course,
        request.topic,
        request.message,
        request.courseId,
        user_id=user["id"],
    )
    add_chat_message(
        session_id,
        "user",
        request.message,
        {"course": request.course, "topic": request.topic},
        user_id=user["id"],
    )
    sources = await retrieve_sources(request.message, request.topic, embedder=ollama.embed_texts, course=request.course)
    try:
        answer = await ollama.chat(build_messages(request, sources, learner_context))
    except OllamaError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    citations = get_citations_from_answer(answer, sources)
    retrieved_sources = serialize_sources(sources)
    add_chat_message(
        session_id,
        "assistant",
        answer,
        {
            "citations": citations,
            "retrievedSources": retrieved_sources,
            "model": ollama.model,
            "personalization": learner_context,
        },
        user_id=user["id"],
    )

    return ChatResponse(
        answer=answer,
        citations=citations,
        model=ollama.model,
        retrievedSources=retrieved_sources,
        sessionId=session_id,
    )


@app.post("/api/chat/stream")
async def chat_stream(http_request: Request, request: ChatRequest) -> StreamingResponse:
    user = _current_user(http_request)
    learner_context = _learner_context(user["id"], request.course, request.topic)
    sources = await retrieve_sources(request.message, request.topic, embedder=ollama.embed_texts, course=request.course)

    async def token_stream():
        try:
            async for token in ollama.stream_chat(build_messages(request, sources, learner_context)):
                yield token
        except OllamaError as exc:
            yield f"\n[Backend error: {exc}]"

    return StreamingResponse(token_stream(), media_type="text/plain; charset=utf-8")


FRONTEND_DIR = Path(__file__).resolve().parents[2]
FRONTEND_ASSETS = {"app.js", "styles.css"}


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
async def serve_frontend_index() -> FileResponse:
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend index.html not found")
    return FileResponse(index_path)


@app.get("/{asset_name}", include_in_schema=False)
async def serve_frontend_asset(asset_name: str) -> FileResponse:
    if asset_name not in FRONTEND_ASSETS:
        raise HTTPException(status_code=404, detail="Frontend asset not found")
    asset_path = FRONTEND_DIR / asset_name
    if not asset_path.exists():
        raise HTTPException(status_code=404, detail="Frontend asset not found")
    return FileResponse(asset_path)

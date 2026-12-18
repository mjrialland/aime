import os
import json
import uuid
import time
import asyncio
from typing import Optional, List, Dict, Any
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse, JSONResponse
from pydantic import BaseModel

from .config import UPLOADS_DIR, ARTIFACTS_DIR
from .database import (
    init_db, get_personas, get_persona, upsert_persona, delete_persona,
    create_task, get_task, list_tasks, get_task_events,
    list_artifacts, get_artifact, save_chat_message, get_chat_history,
    list_sessions, get_session, create_session, update_session_title, delete_session,
    get_session_grounding, get_latest_session_artifact, list_session_artifacts,
    list_public_profiles, list_users, get_user_by_id, get_user_by_username,
    authenticate_user, create_user_token, get_user_by_token, delete_user_token,
    create_user, update_user_pin, delete_user, set_task_archived, delete_task, get_task_export_data
)
from .llm_client import call_llm, check_llm_health
from .orchestrator import (
    broadcaster, should_dispatch_to_aime, run_aime_workflow, add_user_interjection,
    stop_workflow_task, stop_all_workflow_tasks, get_pool_status, consult_reviewer_on_artifact
)
from .voice import synthesize_speech_wav, transcribe_audio_bytes, LANGUAGE_VOICE_MAP
from .models_manager import (
    get_system_model_status, apply_model_selection, load_settings, save_settings
)
from .sandbox import execute_in_sandbox, ARTIFACTS_SCREENSHOTS_DIR
from .multimodal import (
    parse_image_with_fast_vision_model, interview_vision_model, transcribe_uploaded_audio
)

app = FastAPI(
    title="AIME Backend Engine (Artificial Intelligence Meaningful Execution)",
    version="1.1.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def on_startup():
    init_db()


class PersonaInput(BaseModel):
    id: str
    name: str
    role: str
    avatar_color: str = "#6366f1"
    icon: str = "bot"
    tier: str = "subagent"
    model_endpoint: str = "aime"
    temperature: float = 0.6
    system_prompt: str
    enabled: int = 1


class TTSRequest(BaseModel):
    text: str
    voice: Optional[str] = None
    language: Optional[str] = "en"


class ApplyModelsRequest(BaseModel):
    fast_model: Optional[str] = None
    reasoning_model: Optional[str] = None
    agent_assignments: Optional[dict] = None
    coding_agent_enabled: Optional[bool] = None


class ToggleCoderRequest(BaseModel):
    enabled: bool


class InterviewRequest(BaseModel):
    image_base64: str
    question: str
    mime_type: Optional[str] = "image/png"


class SandboxRunRequest(BaseModel):
    code: str
    task_id: Optional[str] = None
    timeout: Optional[int] = 20


class InterjectionRequest(BaseModel):
    message: str


class SessionCreateRequest(BaseModel):
    id: Optional[str] = None
    title: Optional[str] = "New Chat"


class SessionTitleRequest(BaseModel):
    title: str


class LoginRequest(BaseModel):
    username: str
    pin: str


class CreateUserRequest(BaseModel):
    username: str
    display_name: str
    pin: str
    is_admin: bool = False
    avatar_color: Optional[str] = "#6366f1"


class UpdatePinRequest(BaseModel):
    pin: str


class ArchiveTaskRequest(BaseModel):
    archived: Optional[bool] = None
    is_archived: Optional[bool] = None

    def get_state(self) -> bool:
        if self.is_archived is not None:
            return bool(self.is_archived)
        if self.archived is not None:
            return bool(self.archived)
        return True


def get_current_user_from_req(request: Request) -> Dict[str, Any]:
    """Resolves active user from Bearer token, query token, or X-User-Id header."""
    auth_header = request.headers.get("authorization", "")
    token = None
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
    elif request.query_params.get("token"):
        token = request.query_params.get("token")

    if token:
        user = get_user_by_token(token)
        if user:
            return user

    uid = request.headers.get("x-user-id")
    if uid:
        user = get_user_by_id(uid)
        if user:
            return user

    admin = get_user_by_id("admin")
    if admin:
        return admin
    return {
        "id": "admin",
        "username": "admin",
        "display_name": "Household Admin",
        "is_admin": 1,
        "avatar_color": "#6366f1"
    }


@app.get("/api/health")
async def api_health():
    llm_status = await check_llm_health()
    return {
        "status": "ok",
        "engine": "AIME v1.1",
        "llms": llm_status,
        "voice": "kokoro-82m-onnx",
        "timestamp": time.time()
    }


# ---------------------------------------------------------------------------
# Auth & Household User Management Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/auth/profiles")
async def api_auth_profiles():
    """Returns safe public profiles for avatar switching."""
    return {"profiles": list_public_profiles()}


@app.post("/api/auth/login")
async def api_auth_login(req: LoginRequest):
    """Authenticates household member using their simple PIN."""
    user = authenticate_user(req.username, req.pin)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or PIN")
    token = create_user_token(user["id"])
    return {
        "ok": True,
        "token": token,
        "user": user
    }


@app.get("/api/auth/me")
async def api_auth_me(request: Request):
    """Returns current active user profile."""
    user = get_current_user_from_req(request)
    return {"user": user}


@app.post("/api/auth/logout")
async def api_auth_logout(request: Request):
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        delete_user_token(token)
    return {"ok": True}


@app.get("/api/admin/users")
async def api_admin_list_users(request: Request):
    user = get_current_user_from_req(request)
    if not user or not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    return {"users": list_users()}


@app.post("/api/admin/users")
async def api_admin_create_user(req: CreateUserRequest, request: Request):
    user = get_current_user_from_req(request)
    if not user or not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    try:
        new_user = create_user(
            username=req.username,
            display_name=req.display_name,
            pin=req.pin,
            is_admin=req.is_admin,
            avatar_color=req.avatar_color or "#6366f1"
        )
        return {"user": new_user}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/admin/users/{user_id}/pin")
async def api_admin_update_pin(user_id: str, req: UpdatePinRequest, request: Request):
    user = get_current_user_from_req(request)
    if not user or not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    ok = update_user_pin(user_id, req.pin)
    if not ok:
        raise HTTPException(status_code=404, detail="User not found")
    return {"ok": True}


@app.delete("/api/admin/users/{user_id}")
async def api_admin_delete_user(user_id: str, request: Request):
    user = get_current_user_from_req(request)
    if not user or not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    if user_id == "admin":
        raise HTTPException(status_code=400, detail="Cannot delete default admin account")
    ok = delete_user(user_id)
    if not ok:
        raise HTTPException(status_code=404, detail="User not found")
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Sessions Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/sessions")
async def api_list_sessions(request: Request, filter_user_id: Optional[str] = None):
    cur_user = get_current_user_from_req(request)
    is_admin = bool(cur_user.get("is_admin", 0))
    sessions = list_sessions(user_id=cur_user["id"], filter_user_id=filter_user_id, is_admin=is_admin)
    return {"sessions": sessions, "current_user": cur_user}


@app.post("/api/sessions")
async def api_create_session(req: SessionCreateRequest, request: Request):
    cur_user = get_current_user_from_req(request)
    sess_id = req.id or f"sess-{uuid.uuid4().hex[:8]}"
    sess = create_session(sess_id, req.title or "New Chat", user_id=cur_user["id"])
    return {"session": sess}


@app.get("/api/sessions/{session_id}/history")
async def api_get_session_history(session_id: str, request: Request):
    cur_user = get_current_user_from_req(request)
    sess = get_session(session_id)
    if not sess:
        sess = create_session(session_id, "Main Chat" if session_id == "default" else "Chat", user_id=cur_user.get("id", "admin"))
    history = get_chat_history(session_id, limit=60)
    grounding = get_session_grounding(session_id)
    latest_art = get_latest_session_artifact(session_id)
    session_arts = list_session_artifacts(session_id)
    return {
        "session": sess,
        "history": history,
        "grounding": grounding,
        "latest_artifact": latest_art,
        "artifacts": session_arts
    }


@app.put("/api/sessions/{session_id}/title")
async def api_update_session_title(session_id: str, req: SessionTitleRequest):
    update_session_title(session_id, req.title)
    return {"ok": True}


@app.delete("/api/sessions/{session_id}")
async def api_delete_session(session_id: str, request: Request):
    cur_user = get_current_user_from_req(request)
    is_admin = bool(cur_user.get("is_admin", 0))
    ok = delete_session(session_id, user_id=cur_user["id"], is_admin=is_admin)
    if not ok:
        raise HTTPException(status_code=400, detail="Cannot delete session")
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Amy Chat (Fast Conversational Banter + Grounded Context)
# ---------------------------------------------------------------------------
@app.post("/api/amy/chat")
async def amy_chat(
    request: Request,
    message: str = Form(...),
    session_id: str = Form("default"),
    force_aime: bool = Form(False),
    debate_rounds: int = Form(2),
    language: str = Form("auto"),
    file: Optional[UploadFile] = File(None)
):
    """
    Ultra-low-latency endpoint for Amy!
    1. Checks if a file is attached or deep review requested.
    2. Incorporates any early grounding provided by the Monitor for this session.
    3. Responds immediately with witty banter and creative ideas using Amy's fast model.
    4. Kicks off AIME multi-agent workflow in the background when appropriate.
    5. Supports multilingual auto-detection and strict hard language override.
    """
    t0 = time.time()
    cur_user = get_current_user_from_req(request)
    file_name = ""
    file_content = ""
    file_info_note = ""

    # Ensure session exists
    if not get_session(session_id):
        first_title = message[:28] if len(message) > 4 else "Story Chat"
        create_session(session_id, first_title, user_id=cur_user["id"])

    if file and file.filename:
        file_name = file.filename
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        save_path = os.path.join(UPLOADS_DIR, f"{int(time.time())}_{file_name}")
        raw_bytes = await file.read()
        with open(save_path, "wb") as f:
            f.write(raw_bytes)

        if file_name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            import base64
            file_content = base64.b64encode(raw_bytes).decode("utf-8")
            file_info_note = (
                f"[System Note: User attached image '{file_name}' ({len(raw_bytes)} bytes). "
                f"Visual media verified accessible.]"
            )
        else:
            try:
                file_content = raw_bytes.decode("utf-8", errors="replace")
                line_count = len(file_content.splitlines())
                word_count = len(file_content.split())
                file_info_note = (
                    f"[System Note: User attached file '{file_name}' ({len(raw_bytes)} bytes, "
                    f"{word_count} words, {line_count} lines). File verified accessible and readable.]"
                )
            except Exception as e:
                file_info_note = f"[System Note: User attached file '{file_name}', error reading text: {e}]"

    latest_art = get_latest_session_artifact(session_id)
    msg_lower = message.lower()

    # Multilingual Hard Override Directive
    hard_lang_prompt = ""
    lang_info = LANGUAGE_VOICE_MAP.get(language.lower(), {})
    lang_name = lang_info.get("name", language)
    if language and language != "auto":
        hard_lang_prompt = (
            f"\n\n[STRICT LANGUAGE MANDATE]: The user has chosen {lang_name} ({language}). "
            f"You MUST formulate your entire response strictly in {lang_name}. "
            f"Do NOT reply in English or any other language, even if the user speaks or writes in another language! "
            f"Translate or respond completely in {lang_name}."
        )

    # Determine if user is asking to pivot in a new direction with the team
    is_direction_pivot = any(phrase in msg_lower for phrase in [
        "other direction", "different direction", "new direction",
        "take a look at my idea", "look at my idea", "see how it will work",
        "test my idea", "try this idea", "pivot to", "revise the plan",
        "update the deliverable", "change the direction"
    ])

    # Determine if user is asking a question about the existing artifact / plan for the Reviewer
    is_asking_about_artifact = (
        latest_art is not None
        and not is_direction_pivot
        and (
            "reviewer" in msg_lower
            or "review the" in msg_lower
            or "check the artifact" in msg_lower
            or "check the plan" in msg_lower
            or "what did the artifact" in msg_lower
            or "what did the plan" in msg_lower
            or "what does the artifact" in msg_lower
            or "what does the plan" in msg_lower
            or ("artifact" in msg_lower and "?" in message)
            or ("plan" in msg_lower and "?" in message and "new plan" not in msg_lower)
        )
    )

    # -----------------------------------------------------------------------
    # Branch A: User questions the artifact -> Consult the Reviewer Agent!
    # -----------------------------------------------------------------------
    if is_asking_about_artifact and latest_art:
        rev_text, rev_reasoning, rev_ms = await consult_reviewer_on_artifact(
            session_id=session_id,
            question=message,
            artifact=latest_art
        )

        amy_persona = get_persona("amy")
        amy_messages = [
            {"role": "system", "content": amy_persona["system_prompt"]},
            {"role": "system", "content": (
                f"[Reviewer Agent Analysis on Artifact '{latest_art.get('title')}']:\n{rev_text}\n\n"
                "You consulted the Reviewer for the user! Deliver the Reviewer's core findings conversationally "
                "in 2-3 spoken sentences. Explain what the Reviewer found regarding their question, "
                "and remind them they can ask the team to iterate or take the plan in a new direction anytime!"
            )}
        ]
        if hard_lang_prompt:
            amy_messages.append({"role": "system", "content": hard_lang_prompt})
        amy_messages.append({"role": "user", "content": message})
        reply_text, _, llm_ms = await call_llm(
            endpoint="amy",
            messages=amy_messages,
            temperature=amy_persona.get("temperature", 0.7),
            max_tokens=180,
            enable_thinking=False
        )

        total_ms = int((time.time() - t0) * 1000)
        save_chat_message(session_id, "user", message, task_id="", latency_ms=0, user_id=cur_user["id"])
        save_chat_message(session_id, "amy", reply_text, task_id="", latency_ms=total_ms, user_id=cur_user["id"])

        return {
            "reply": reply_text,
            "latency_ms": total_ms,
            "llm_latency_ms": llm_ms,
            "dispatched_to_aime": False,
            "task": None,
            "file_verified": bool(file_name),
            "session_id": session_id,
            "reviewer_consulted": True,
            "reviewer_text": rev_text,
            "reviewer_reasoning": rev_reasoning,
            "artifact_id": latest_art.get("id")
        }

    # -----------------------------------------------------------------------
    # Branch B: Standard Conversational Banter OR AIME Debate Dispatch
    # -----------------------------------------------------------------------
    dispatch = should_dispatch_to_aime(message, has_file=bool(file_name), force_aime=force_aime or is_direction_pivot)
    task_id = ""
    task_obj = None
    previous_artifact = latest_art if (dispatch and latest_art and is_direction_pivot) else None

    if dispatch:
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        title = (f"File: {file_name}" if file_name else message[:55])
        enabled_personas = [p["id"] for p in get_personas(only_enabled=True) if p["id"] != "amy"]
        task_obj = create_task(
            task_id=task_id,
            title=title,
            user_request=message,
            context_summary=file_info_note,
            file_name=file_name,
            active_agents=enabled_personas,
            session_id=session_id,
            user_id=cur_user["id"]
        )

    # Build conversational prompt for Amy
    amy_persona = get_persona("amy")
    history = get_chat_history(session_id, limit=8)
    llm_messages = [{"role": "system", "content": amy_persona["system_prompt"]}]

    # Inject Monitor's grounding context if available for this session
    grounding = get_session_grounding(session_id)
    if grounding and grounding.get("summary"):
        llm_messages.append({
            "role": "system",
            "content": f"[Monitor Grounding for Amy]: {grounding['summary']}"
        })

    for h in history:
        role = "user" if h["sender"] == "user" else "assistant"
        llm_messages.append({"role": role, "content": h["content"]})

    user_prompt_for_amy = message
    if file_info_note:
        user_prompt_for_amy += f"\n{file_info_note}"
    if dispatch:
        if previous_artifact:
            user_prompt_for_amy += (
                f"\n[System Directive: AIME multi-agent task launched in background (Task: {task_id}). "
                f"The user wants to take the previous plan ('{previous_artifact.get('title')}') in this new direction. "
                "Enthusiastically acknowledge their creative pivot and let them know the Monitor, Skeptic, Builder, Reviewer, and Doer are on it, "
                "then keep chatting and spitballing while they work!]"
            )
        else:
            user_prompt_for_amy += (
                f"\n[System Directive: AIME multi-agent task launched in background (Task: {task_id}). "
                "Enthusiastically acknowledge receiving the request/file and tell the user the team is on it, "
                "then bounce right into spontaneous brainstorming or asking what they'd like to chat about!]"
            )

    if hard_lang_prompt:
        llm_messages.append({"role": "system", "content": hard_lang_prompt})
    llm_messages.append({"role": "user", "content": user_prompt_for_amy})

    reply_text, _, llm_ms = await call_llm(
        endpoint="amy",
        messages=llm_messages,
        temperature=amy_persona.get("temperature", 0.7),
        max_tokens=180,
        enable_thinking=False
    )

    total_ms = int((time.time() - t0) * 1000)

    save_chat_message(session_id, "user", message, task_id=task_id, latency_ms=0, user_id=cur_user["id"])
    save_chat_message(session_id, "amy", reply_text, task_id=task_id, latency_ms=total_ms, user_id=cur_user["id"])

    # Kick off AIME multi-agent debate in background
    if dispatch and task_id:
        asyncio.create_task(
            run_aime_workflow(
                task_id=task_id,
                user_request=message,
                file_name=file_name,
                file_content=file_content,
                debate_rounds=max(1, min(debate_rounds, 4)),
                session_id=session_id,
                previous_artifact=previous_artifact,
                user_id=cur_user["id"]
            )
        )

    return {
        "reply": reply_text,
        "latency_ms": total_ms,
        "llm_latency_ms": llm_ms,
        "dispatched_to_aime": dispatch,
        "task": task_obj,
        "file_verified": bool(file_name),
        "session_id": session_id,
        "previous_artifact_used": bool(previous_artifact),
        "language": language,
        "voice": lang_info.get("voice", "af_heart") if language != "auto" else "af_heart"
    }


# ---------------------------------------------------------------------------
# Agent Pool Control Panel & Task Stop Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/tasks/{task_id}/stop")
async def api_stop_task(task_id: str):
    """Halts execution of a running AIME workflow task."""
    stopped = stop_workflow_task(task_id)
    return {"stopped": stopped, "task_id": task_id}


@app.post("/api/tasks/stop-all")
async def api_stop_all_tasks():
    """Halts all currently running tasks in the agent pool."""
    count = stop_all_workflow_tasks()
    return {"stopped_count": count}


@app.get("/api/pool/status")
async def api_pool_status():
    """Returns real-time status of the agent pool (active tasks, busy state)."""
    return get_pool_status()


@app.get("/api/sessions/{session_id}/artifacts")
async def api_get_session_artifacts(session_id: str):
    """Returns all deliverable artifacts created in this session."""
    return {"artifacts": list_session_artifacts(session_id)}


# ---------------------------------------------------------------------------
# Voice & Audio Endpoints (Kokoro TTS + Whisper STT)
# ---------------------------------------------------------------------------
@app.post("/api/voice/tts")
async def api_tts(req: TTSRequest):
    wav_bytes = await synthesize_speech_wav(
        text=req.text,
        voice=req.voice,
        language=req.language or "en"
    )
    if not wav_bytes:
        raise HTTPException(status_code=500, detail="TTS synthesis failed")
    return Response(content=wav_bytes, media_type="audio/wav")


@app.post("/api/voice/stt")
async def api_stt(audio: UploadFile = File(...), language: Optional[str] = Form(None)):
    raw = await audio.read()
    ext = os.path.splitext(audio.filename or ".wav")[1] or ".wav"
    res = await transcribe_audio_bytes(raw, suffix=ext, language=language)
    return res


# ---------------------------------------------------------------------------
# GGUF Model Management & Agent Allocation Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/models")
async def api_get_models():
    """Returns available GGUF models, active cores, modalities, and agent assignments."""
    return await get_system_model_status()


@app.post("/api/models/apply")
async def api_apply_models(req: ApplyModelsRequest):
    """Updates model configurations, regenerates env files, and reloads llama-servers."""
    res = await apply_model_selection(
        fast_model=req.fast_model,
        reasoning_model=req.reasoning_model,
        agent_assignments=req.agent_assignments,
        coding_agent_enabled=req.coding_agent_enabled
    )
    return res


@app.post("/api/models/toggle-coder")
async def api_toggle_coder(req: ToggleCoderRequest):
    """Enables or disables the Coding Excerpt agent in debate workflows."""
    settings = load_settings()
    settings["coding_agent_enabled"] = req.enabled
    save_settings(settings)
    await broadcaster.publish({
        "type": "coding_agent_toggled",
        "enabled": req.enabled
    })
    return {"ok": True, "coding_agent_enabled": req.enabled}


# ---------------------------------------------------------------------------
# Multimodal Media Upload & Interview Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/upload")
async def api_upload_media(
    file: UploadFile = File(...),
    session_id: str = Form("default"),
    language: Optional[str] = Form("auto")
):
    """Handles upload of images and audio recordings for multimodal analysis."""
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    raw_bytes = await file.read()
    filename = file.filename or f"upload_{int(time.time())}"
    ext = os.path.splitext(filename)[1].lower()
    save_path = os.path.join(UPLOADS_DIR, f"{int(time.time())}_{filename}")
    with open(save_path, "wb") as f:
        f.write(raw_bytes)

    file_type = "document"
    b64_data = ""
    vision_analysis = None
    audio_text = None

    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        import base64
        file_type = "image"
        b64_data = base64.b64encode(raw_bytes).decode("utf-8")
        mime = "image/png" if ext == ".png" else "image/jpeg"
        vis = await parse_image_with_fast_vision_model(b64_data, mime_type=mime)
        if vis.get("success"):
            vision_analysis = vis["analysis"]
    elif ext in (".wav", ".mp3", ".ogg", ".m4a", ".flac"):
        file_type = "audio"
        stt_res = await transcribe_uploaded_audio(raw_bytes, filename, language=language)
        if stt_res.get("success"):
            audio_text = stt_res["text"]

    return {
        "filename": filename,
        "file_url": f"/api/uploads/{os.path.basename(save_path)}",
        "file_type": file_type,
        "base64_data": b64_data,
        "vision_analysis": vision_analysis,
        "audio_text": audio_text
    }


@app.post("/api/multimodal/interview")
async def api_interview_vision(req: InterviewRequest):
    """Allows reasoning agents to interview the vision model for image specifics."""
    res = await interview_vision_model(
        image_base64=req.image_base64,
        question=req.question,
        mime_type=req.mime_type or "image/png"
    )
    return res


@app.get("/api/uploads/{filename}")
async def api_get_upload(filename: str):
    """Serves uploaded user files (images, audio, documents)."""
    path = os.path.join(UPLOADS_DIR, filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Uploaded file not found")
    media_type = "application/octet-stream"
    ext = os.path.splitext(filename)[1].lower()
    if ext == ".png":
        media_type = "image/png"
    elif ext in (".jpg", ".jpeg"):
        media_type = "image/jpeg"
    elif ext == ".webp":
        media_type = "image/webp"
    elif ext in (".wav", ".mp3", ".ogg"):
        media_type = "audio/wav" if ext == ".wav" else "audio/mpeg"
    with open(path, "rb") as f:
        return Response(content=f.read(), media_type=media_type)


# ---------------------------------------------------------------------------
# Sandbox Execution & Visual Screenshots Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/sandbox/run")
async def api_sandbox_run(req: SandboxRunRequest):
    """Executes Python/GUI code inside the isolated container sandbox."""
    t_id = req.task_id or f"manual-{uuid.uuid4().hex[:6]}"
    res = await execute_in_sandbox(req.code, task_id=t_id, timeout_seconds=req.timeout or 20)
    return res


@app.get("/api/artifacts/screenshots/{filename}")
async def api_get_screenshot(filename: str):
    """Serves captured GUI/plot screenshots from sandbox execution."""
    path = os.path.join(ARTIFACTS_SCREENSHOTS_DIR, filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Screenshot not found")
    with open(path, "rb") as f:
        return Response(content=f.read(), media_type="image/png")


# ---------------------------------------------------------------------------
# Personas & Tasks Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/personas")
async def api_get_personas():
    return {"personas": get_personas(only_enabled=False)}


@app.post("/api/personas")
async def api_save_persona(p: PersonaInput):
    saved = upsert_persona(p.dict())
    return {"persona": saved}


@app.delete("/api/personas/{persona_id}")
async def api_delete_persona(persona_id: str):
    ok = delete_persona(persona_id)
    if not ok:
        raise HTTPException(status_code=400, detail="Cannot delete core system personas")
    return {"deleted": True}


@app.get("/api/tasks")
async def api_list_tasks(request: Request, filter_user_id: Optional[str] = None, archived: bool = False):
    cur_user = get_current_user_from_req(request)
    is_admin = bool(cur_user.get("is_admin", 0))
    return {"tasks": list_tasks(limit=40, user_id=cur_user["id"], filter_user_id=filter_user_id, is_admin=is_admin, show_archived=archived)}


@app.get("/api/tasks/{task_id}")
async def api_get_task(task_id: str):
    t = get_task(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    events = get_task_events(task_id)
    artifacts = list_artifacts(task_id)
    return {"task": t, "events": events, "artifacts": artifacts}


@app.post("/api/tasks/{task_id}/archive")
async def api_archive_task(task_id: str, req: ArchiveTaskRequest):
    t = get_task(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    arch_state = req.get_state()
    set_task_archived(task_id, arch_state)
    await broadcaster.publish({
        "type": "task_archived",
        "task_id": task_id,
        "is_archived": arch_state,
        "timestamp": time.time()
    })
    return {"ok": True, "task_id": task_id, "is_archived": arch_state}


@app.delete("/api/tasks/{task_id}")
async def api_delete_task(task_id: str, request: Request):
    t = get_task(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    cur_user = get_current_user_from_req(request)
    # Allow task owner or admin to delete
    if not cur_user.get("is_admin") and t.get("user_id") and t.get("user_id") != cur_user.get("id"):
        raise HTTPException(status_code=403, detail="Unauthorized to delete this task stream")
    delete_task(task_id)
    await broadcaster.publish({
        "type": "task_deleted",
        "task_id": task_id,
        "timestamp": time.time()
    })
    return {"ok": True, "deleted_task_id": task_id}


@app.get("/api/tasks/{task_id}/export")
async def api_export_task(task_id: str, format: str = "markdown"):
    t = get_task(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    export_data = get_task_export_data(task_id)
    if format.lower() == "json":
        return JSONResponse(content=export_data)
    else:
        # Return Markdown as downloadable text file
        md_content = export_data.get("markdown") or export_data.get("markdown_report") or "# No War Room audit data available"
        filename = f"aime_warroom_{task_id[:8]}.md"
        return Response(
            content=md_content,
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'}
        )


@app.post("/api/tasks/{task_id}/interject")
async def api_interject_task(task_id: str, req: InterjectionRequest):
    t = get_task(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    add_user_interjection(task_id, req.message)
    await broadcaster.publish({
        "type": "user_interjection",
        "task_id": task_id,
        "message": req.message,
        "timestamp": time.time()
    })
    return {"ok": True}


@app.get("/api/artifacts")
async def api_list_artifacts(request: Request, task_id: Optional[str] = None, filter_user_id: Optional[str] = None):
    cur_user = get_current_user_from_req(request)
    is_admin = bool(cur_user.get("is_admin", 0))
    return {"artifacts": list_artifacts(task_id=task_id, user_id=cur_user["id"], filter_user_id=filter_user_id, is_admin=is_admin)}


@app.get("/api/artifacts/{artifact_id}")
async def api_get_artifact(artifact_id: str):
    art = get_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return {"artifact": art}


@app.get("/api/stream")
async def api_event_stream(request: Request):
    """Server-Sent Events (SSE) stream for live auditing of AIME debates, thoughts, and artifacts."""
    q = broadcaster.subscribe()

    async def event_generator():
        try:
            yield f"data: {json.dumps({'type': 'connected', 'timestamp': time.time()})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            broadcaster.unsubscribe(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

import os
import io
import base64
import json
import httpx
from typing import Dict, Any, Optional
from .config import AMY_LLM_URL, AIME_LLM_URL, WHISPER_URL
from .models_manager import get_system_model_status


async def parse_image_with_fast_vision_model(image_base64: str, mime_type: str = "image/png") -> Dict[str, Any]:
    """
    Analyzes an uploaded image using the fast multimodal model (Port 8080)
    and produces an extensive structural description for non-vision reasoning models.
    """
    messages = [
        {
            "role": "system",
            "content": (
                "You are the AIME Multimodal Vision Specialist. "
                "Analyze the user's image in thorough detail for the engineering and debate team. "
                "Cover: "
                "1. Overall subject matter and high-level structure. "
                "2. Transcribed text, labels, titles, and annotations. "
                "3. Diagrams, UI layouts, widgets, colors, and visual hierarchies. "
                "4. Noteworthy anomalies, design flaws, or technical edge cases."
            )
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Provide a comprehensive technical visual analysis of this image."},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{image_base64}"}}
            ]
        }
    ]

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{AMY_LLM_URL}/chat/completions",
                json={
                    "model": "amy",
                    "messages": messages,
                    "max_tokens": 600,
                    "temperature": 0.3,
                    "chat_template_kwargs": {"enable_thinking": False}
                }
            )
            if resp.status_code == 200:
                data = resp.json()
                analysis = data["choices"][0]["message"]["content"].strip()
                return {"success": True, "analysis": analysis}
            return {"success": False, "error": f"LLM returned HTTP {resp.status_code}: {resp.text}"}
    except Exception as e:
        return {"success": False, "error": f"Vision analysis request failed: {e}"}


async def interview_vision_model(image_base64: str, question: str, mime_type: str = "image/png") -> Dict[str, Any]:
    """
    Allows the primary reasoning model or debate agents to interview the vision model
    with specific clarifying questions about the visual artifact.
    """
    messages = [
        {
            "role": "system",
            "content": (
                "You are the AIME Vision Specialist being interviewed by the lead reasoning agent. "
                "Answer the question directly and precisely based strictly on the visual evidence in the image. "
                "Be factual, concise, and highlight exact values, labels, or layout coordinates where relevant."
            )
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": f"Question from Lead Reasoning Agent: {question}"},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{image_base64}"}}
            ]
        }
    ]

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{AMY_LLM_URL}/chat/completions",
                json={
                    "model": "amy",
                    "messages": messages,
                    "max_tokens": 300,
                    "temperature": 0.2,
                    "chat_template_kwargs": {"enable_thinking": False}
                }
            )
            if resp.status_code == 200:
                data = resp.json()
                answer = data["choices"][0]["message"]["content"].strip()
                return {"success": True, "answer": answer}
            return {"success": False, "error": f"LLM returned HTTP {resp.status_code}"}
    except Exception as e:
        return {"success": False, "error": f"Interview request failed: {e}"}


async def transcribe_uploaded_audio(audio_bytes: bytes, filename: str, language: Optional[str] = None) -> Dict[str, Any]:
    """Transcribe an uploaded audio clip via the multilingual Whisper server."""
    suffix = os.path.splitext(filename)[1] or ".wav"
    form_data = {
        "response_format": "json",
        "temperature": "0.0"
    }
    if language and language != "auto":
        form_data["language"] = language

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{WHISPER_URL}/inference",
                files={"file": (f"upload{suffix}", audio_bytes, "audio/wav")},
                data=form_data
            )
            if resp.status_code == 200:
                data = resp.json()
                text = (data.get("text") or "").strip()
                return {"success": True, "text": text}
            return {"success": False, "error": f"Whisper HTTP {resp.status_code}"}
    except Exception as e:
        return {"success": False, "error": f"Whisper error: {e}"}

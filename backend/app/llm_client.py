import time
import json
import httpx
from typing import List, Dict, Any, Tuple, AsyncGenerator
from .config import AMY_LLM_URL, AIME_LLM_URL

# The AIME endpoint spends up to its thinking budget (512 tokens) on reasoning BEFORE
# producing visible content, so callers' max_tokens is treated as the budget for the
# *visible answer* and this headroom is added on top.
AIME_THINKING_HEADROOM = 768
MAX_CONTINUATIONS = 3


async def _post(client: httpx.AsyncClient, url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    resp = await client.post(url, json=payload)
    resp.raise_for_status()
    return resp.json()


async def call_llm(
    endpoint: str,
    messages: List[Dict[str, str]],
    temperature: float = 0.6,
    max_tokens: int = 512,
    enable_thinking: Optional[bool] = None
) -> Tuple[str, str, int]:
    """
    Calls either 'amy' (Port 8080, high-speed model) or 'aime' (Port 8081, 12B model).
    Thinking mode can be enabled or disabled on either endpoint via `enable_thinking`.
    - Amy conversational: enable_thinking=False (ultra-low latency, ~31ms TTFT)
    - Skeptic, Builder, Reviewer on 'amy': enable_thinking=True (rapid thinking ~105 tok/s)
    - Monitor, Doer on 'aime': enable_thinking=True (deep oversight & execution)
    """
    is_amy = endpoint == "amy"
    base_url = AMY_LLM_URL if is_amy else AIME_LLM_URL
    url = f"{base_url}/chat/completions"

    thinking_on = (enable_thinking if enable_thinking is not None else (not is_amy))
    budget = max_tokens + (AIME_THINKING_HEADROOM if thinking_on else 0)

    t0 = time.time()
    content_parts: List[str] = []
    reasoning_parts: List[str] = []
    convo = list(messages)

    async with httpx.AsyncClient(timeout=300.0) as client:
        for attempt in range(MAX_CONTINUATIONS + 1):
            data = await _post(client, url, {
                "messages": convo,
                "temperature": temperature,
                "max_tokens": budget,
                "stream": False,
                "chat_template_kwargs": {"enable_thinking": thinking_on}
            })
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            part = msg.get("content") or ""
            reasoning = (msg.get("reasoning_content") or "").strip()
            if reasoning:
                reasoning_parts.append(reasoning)
            if part.strip():
                content_parts.append(part)

            if choice.get("finish_reason") != "length" or not thinking_on:
                break

            # Truncated. If we got visible content, continue it; if the budget was eaten
            # entirely by thinking, retry with a bigger budget.
            if part.strip():
                convo = list(messages) + [
                    {"role": "assistant", "content": "".join(content_parts)},
                    {"role": "user", "content": "Continue exactly where you stopped. Do not repeat anything."}
                ]
            else:
                budget = int(budget * 1.75)

    latency_ms = int((time.time() - t0) * 1000)
    content = "".join(content_parts).strip()
    reasoning_text = "\n\n".join(reasoning_parts).strip()

    if not content:
        content = "_(The model produced no visible answer within its token budget.)_"

    return content, reasoning_text, latency_ms


async def check_llm_health() -> Dict[str, Any]:
    status = {"amy_8080": False, "aime_8081": False, "amy_model": "", "aime_model": ""}
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            r1 = await client.get(f"{AMY_LLM_URL}/models")
            if r1.status_code == 200:
                status["amy_8080"] = True
                models = r1.json().get("data", [])
                if models:
                    status["amy_model"] = models[0].get("id", "gemma-4-E2B")
        except Exception:
            pass

        try:
            r2 = await client.get(f"{AIME_LLM_URL}/models")
            if r2.status_code == 200:
                status["aime_8081"] = True
                models = r2.json().get("data", [])
                if models:
                    status["aime_model"] = models[0].get("id", "Gemma4-12B")
        except Exception:
            pass

    return status

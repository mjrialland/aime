import os
import json
import time
import asyncio
from typing import Dict, Any, List, Optional
import httpx

GGUF_DIR = os.getenv("GGUF_DIR", "/var/ai/ggufs")
LLAMA_CONFIG_DIR = os.getenv("LLAMA_CONFIG_DIR", "/app/llama-config")
PODMAN_SOCKET = os.getenv("PODMAN_SOCKET", "/run/podman/podman.sock")
DATA_DIR = os.getenv("DATA_DIR", "/app/data")
MODEL_SETTINGS_FILE = os.path.join(DATA_DIR, "model_settings.json")

# Model exclusion prefixes and substrings
EXCLUDED_PREFIXES = (
    "acestep", "flux", "t8-flux", "stable-diffusion", "wan2.1",
    "vibevoice", "voice-en-", "tokenizer", "vae-", "mmproj-",
    "mtp-", "umt5-", "ggml-"
)

EXCLUDED_SUBSTRINGS = (
    "-embedding-", "-reranker-", "mmproj", "-vae"
)

# Known model to mmproj associations
KNOWN_MMPROJ_PAIRS = {
    "gemma-4-E4B_q4_0-it.gguf": "gemma-4-E4B-it-mmproj.gguf",
    "Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf": "mmproj-Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-BF16.gguf",
    "minicpm-v-4_5-Q4_K_M.gguf": "minicpm-v-4_5-mmproj-f16.gguf",
    "Qwen3.8-27B-Uncensored-Q4_K_M.gguf": "mmproj-Qwen3.8-27B-Uncensored-F16.gguf",
    "Cyber-Tiel-Coder-35B-A3B-MTP-UD-Q4_K_XL.gguf": "Cyber-Tiel-Coder-35B-A3B-mmproj-BF16.gguf",
    "Qwopus3.6-35B-A3B-Coder-MTP-Q4_K_M.gguf": "Qwopus3.6-35B-A3B-Coder-MTP-mmproj-F32.gguf"
}


def find_matching_mmproj(model_filename: str) -> Optional[str]:
    """Find matching mmproj GGUF file in GGUF_DIR if available."""
    if model_filename in KNOWN_MMPROJ_PAIRS:
        cand = KNOWN_MMPROJ_PAIRS[model_filename]
        if os.path.exists(os.path.join(GGUF_DIR, cand)):
            return cand

    stem = model_filename.replace(".gguf", "")
    candidates = [
        f"mmproj-{stem}.gguf",
        f"{stem}-mmproj.gguf",
        f"mmproj-{stem}-BF16.gguf",
        f"mmproj-{stem}-F16.gguf"
    ]
    for cand in candidates:
        if os.path.exists(os.path.join(GGUF_DIR, cand)):
            return cand
    return None


def is_text_or_multimodal_model(filename: str) -> bool:
    """Filter out non-text models (diffusers, audio, embeddings, vae)."""
    if not filename.endswith(".gguf"):
        return False
    lower = filename.lower()
    for prefix in EXCLUDED_PREFIXES:
        if lower.startswith(prefix):
            return False
    for sub in EXCLUDED_SUBSTRINGS:
        if sub in lower:
            return False
    return True


def list_available_models() -> List[Dict[str, Any]]:
    """Scan GGUF directory and return categorized text/multimodal models."""
    models = []
    if not os.path.exists(GGUF_DIR):
        return models

    for entry in sorted(os.listdir(GGUF_DIR)):
        if is_text_or_multimodal_model(entry):
            full_path = os.path.join(GGUF_DIR, entry)
            size_bytes = os.path.getsize(full_path)
            size_gb = round(size_bytes / (1024 ** 3), 2)
            mmproj = find_matching_mmproj(entry)

            # Detect tags
            tags = ["text"]
            if mmproj or "e4b" in entry.lower() or "minicpm" in entry.lower():
                tags.extend(["vision", "multimodal"])
            if "coder" in entry.lower():
                tags.append("code")

            models.append({
                "filename": entry,
                "size_gb": size_gb,
                "tags": tags,
                "has_vision": "vision" in tags,
                "mmproj": mmproj
            })
    return models


def load_settings() -> Dict[str, Any]:
    """Load model assignments and agent settings from disk."""
    default_settings = {
        "fast_model": "gemma-4-E4B_q4_0-it.gguf",
        "reasoning_model": "Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf",
        "agent_assignments": {
            "coder": "DeepSeek-Coder-V2-Lite-Instruct-Q4_K_M.gguf"
        },
        "coding_agent_enabled": True
    }
    if os.path.exists(MODEL_SETTINGS_FILE):
        try:
            with open(MODEL_SETTINGS_FILE, "r") as f:
                data = json.load(f)
                default_settings.update(data)
        except Exception as e:
            print(f"[ModelManager] Error reading settings: {e}")
    return default_settings


def save_settings(settings: Dict[str, Any]):
    """Save model settings to disk."""
    try:
        os.makedirs(os.path.dirname(MODEL_SETTINGS_FILE), exist_ok=True)
        with open(MODEL_SETTINGS_FILE, "w") as f:
            json.dump(settings, f, indent=2)
    except Exception as e:
        print(f"[ModelManager] Error writing settings: {e}")


def read_active_env(env_file_name: str) -> Dict[str, str]:
    """Parse key=value pairs from a llama-server environment file."""
    path = os.path.join(LLAMA_CONFIG_DIR, env_file_name)
    config = {}
    if os.path.exists(path):
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    config[k.strip()] = v.strip()
    return config


async def get_live_server_props(url: str) -> Dict[str, Any]:
    """Query llama-server endpoint props to detect active model and modalities."""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{url}/props")
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "online": True,
                    "model_path": data.get("model_path", ""),
                    "modalities": data.get("modalities", {"vision": False, "audio": False})
                }
    except Exception:
        pass
    return {"online": False, "modalities": {"vision": False, "audio": False}}


async def get_system_model_status() -> Dict[str, Any]:
    """Return full state: available models, active models, server modalities, and agent assignments."""
    available = list_available_models()
    settings = load_settings()

    fast_props = await get_live_server_props("http://127.0.0.1:8080")
    reason_props = await get_live_server_props("http://127.0.0.1:8081")

    # Read current files from env
    prod_env = read_active_env("prod.env")
    test_env = read_active_env("test.env")

    current_fast_file = os.path.basename(prod_env.get("LLAMA_ARG_MODEL", settings["fast_model"]))
    current_reason_file = os.path.basename(test_env.get("LLAMA_ARG_MODEL", settings["reasoning_model"]))

    return {
        "available_models": available,
        "fast_core": {
            "endpoint": "http://127.0.0.1:8080/v1",
            "model_file": current_fast_file,
            "online": fast_props["online"],
            "modalities": fast_props["modalities"]
        },
        "reasoning_core": {
            "endpoint": "http://127.0.0.1:8081/v1",
            "model_file": current_reason_file,
            "online": reason_props["online"],
            "modalities": reason_props["modalities"]
        },
        "agent_assignments": settings.get("agent_assignments", {}),
        "coding_agent_enabled": settings.get("coding_agent_enabled", True)
    }


def write_env_file(path: str, model_filename: str, mmproj_filename: Optional[str], port: int, ctx_size: int, parallel: int, alias: str):
    """Write an environment configuration file for a llama-server container."""
    lines = [
        f"# llama-server configuration generated by AIME Model Manager",
        f"LLAMA_ARG_MODEL=/models/{model_filename}",
    ]
    if mmproj_filename:
        lines.append(f"LLAMA_ARG_MMPROJ=/models/{mmproj_filename}")
    lines.extend([
        f"LLAMA_ARG_HOST=0.0.0.0",
        f"LLAMA_ARG_PORT={port}",
        f"LLAMA_ARG_CTX_SIZE={ctx_size}",
        f"LLAMA_ARG_N_GPU_LAYERS=99",
        f"LLAMA_ARG_FLASH_ATTN=on",
        f"LLAMA_ARG_CACHE_TYPE_K=q8_0",
        f"LLAMA_ARG_CACHE_TYPE_V=q8_0",
        f"LLAMA_ARG_PARALLEL={parallel}",
        f"LLAMA_ARG_CONT_BATCHING=true",
        f"LLAMA_ARG_ENDPOINT_METRICS=true",
        f"LLAMA_ARG_ENDPOINT_SLOTS=true",
        f"LLAMA_ARG_JINJA=true",
        f"LLAMA_ARG_REASONING=on",
        f"LLAMA_ARG_REASONING_FORMAT=deepseek",
        f"LLAMA_ARG_THINK_BUDGET=512",
        f"LLAMA_ARG_ALIAS={alias}"
    ])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


async def restart_podman_container(container_name: str) -> bool:
    """Trigger container restart via Podman UNIX socket."""
    if not os.path.exists(PODMAN_SOCKET):
        print(f"[ModelManager] Podman socket {PODMAN_SOCKET} not found")
        return False
    try:
        transport = httpx.AsyncHTTPTransport(uds=PODMAN_SOCKET)
        async with httpx.AsyncClient(transport=transport, timeout=30.0) as client:
            resp = await client.post(f"http://d/v4.0.0/libpod/containers/{container_name}/restart")
            return resp.status_code in (200, 204)
    except Exception as e:
        print(f"[ModelManager] Error restarting container {container_name}: {e}")
        return False


async def apply_model_selection(
    fast_model: Optional[str] = None,
    reasoning_model: Optional[str] = None,
    agent_assignments: Optional[Dict[str, str]] = None,
    coding_agent_enabled: Optional[bool] = None
) -> Dict[str, Any]:
    """
    Update llama-server environment configs and reload containers via Podman API.
    """
    settings = load_settings()

    if fast_model:
        settings["fast_model"] = fast_model
    if reasoning_model:
        settings["reasoning_model"] = reasoning_model
    if agent_assignments is not None:
        settings["agent_assignments"] = agent_assignments
    if coding_agent_enabled is not None:
        settings["coding_agent_enabled"] = coding_agent_enabled

    save_settings(settings)

    restarted = []
    prod_env_path = os.path.join(LLAMA_CONFIG_DIR, "prod.env")
    test_env_path = os.path.join(LLAMA_CONFIG_DIR, "test.env")

    # Update Fast Core (Port 8080)
    if fast_model:
        mmproj = find_matching_mmproj(fast_model)
        write_env_file(
            path=prod_env_path,
            model_filename=fast_model,
            mmproj_filename=mmproj,
            port=8080,
            ctx_size=16384,
            parallel=4,
            alias=f"amy,{fast_model},default,chat"
        )
        if await restart_podman_container("llama-server"):
            restarted.append("llama-server (Fast Core)")

    # Update Reasoning Core (Port 8081)
    if reasoning_model:
        mmproj = find_matching_mmproj(reasoning_model)
        write_env_file(
            path=test_env_path,
            model_filename=reasoning_model,
            mmproj_filename=mmproj,
            port=8080,
            ctx_size=32768,
            parallel=2,
            alias=f"aime,monitor,{reasoning_model},default,chat"
        )
        if await restart_podman_container("llama-server-test"):
            restarted.append("llama-server-test (Reasoning Core)")

    # Wait up to 15s for reloaded containers to become healthy
    await asyncio.sleep(4)

    return {
        "success": True,
        "restarted_services": restarted,
        "current_status": await get_system_model_status()
    }

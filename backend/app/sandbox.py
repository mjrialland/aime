import os
import time
import base64
import asyncio
from typing import Dict, Any, Optional
import httpx
from .config import DATA_DIR, AMY_LLM_URL

SANDBOX_IMAGE = os.getenv("SANDBOX_IMAGE", "localhost/aime-sandbox:latest")
PODMAN_SOCKET = os.getenv("PODMAN_SOCKET", "/run/podman/podman.sock")
HOST_SANDBOX_DIR = os.getenv("HOST_SANDBOX_DIR", "/home/mrialland/aime/data/sandboxes")
SANDBOX_DIR = os.path.join(DATA_DIR, "sandboxes")
ARTIFACTS_SCREENSHOTS_DIR = os.path.join(DATA_DIR, "artifacts", "screenshots")

os.makedirs(SANDBOX_DIR, exist_ok=True)
os.makedirs(ARTIFACTS_SCREENSHOTS_DIR, exist_ok=True)


async def execute_in_sandbox(code: str, task_id: str, timeout_seconds: int = 20) -> Dict[str, Any]:
    """
    Executes Python/GUI code inside a secure, network-isolated Podman container with headless Xvfb.
    Uses the Podman socket API to launch localhost/aime-sandbox:latest.
    Automatically captures a screenshot of rendered visuals and returns execution logs.
    """
    workspace_dir = os.path.join(SANDBOX_DIR, task_id)
    host_workspace_dir = os.path.join(HOST_SANDBOX_DIR, task_id)
    os.makedirs(workspace_dir, exist_ok=True)

    script_path = os.path.join(workspace_dir, "script.py")
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(code)

    # Shell wrapper to launch Xvfb, execute python script, capture screenshot, and cleanly terminate
    entry_cmd = (
        "Xvfb :99 -screen 0 1024x768x24 -ac & "
        "XVFB_PID=$!; "
        "export DISPLAY=:99; "
        "python3 script.py > /workspace/stdout.log 2> /workspace/stderr.log & "
        "PY_PID=$!; "
        "sleep 2.5; "
        "scrot /workspace/screenshot.png 2>/dev/null || true; "
        "sleep 1.0; "
        "if kill -0 $PY_PID 2>/dev/null; then "
        "  kill -TERM $PY_PID 2>/dev/null; "
        "  sleep 0.5; "
        "  kill -9 $PY_PID 2>/dev/null; "
        "  PY_EXIT=0; "
        "else "
        "  wait $PY_PID 2>/dev/null; "
        "  PY_EXIT=$?; "
        "fi; "
        "kill -9 $XVFB_PID 2>/dev/null || true; "
        "exit $PY_EXIT"
    )

    start_time = time.time()
    cid = None

    try:
        transport = httpx.AsyncHTTPTransport(uds=PODMAN_SOCKET)
        async with httpx.AsyncClient(transport=transport, timeout=timeout_seconds + 10.0) as client:
            payload = {
                "image": SANDBOX_IMAGE,
                "command": ["-c", entry_cmd],
                "net_mode": "none",
                "userns": {"nsmode": "keep-id"},
                "mounts": [
                    {
                        "Type": "bind",
                        "Source": host_workspace_dir,
                        "Destination": "/workspace",
                        "Options": ["Z", "rw"]
                    }
                ]
            }

            create_resp = await client.post("http://d/v4.0.0/libpod/containers/create", json=payload)
            if create_resp.status_code != 201:
                return {
                    "success": False,
                    "exit_code": -1,
                    "duration_ms": int((time.time() - start_time) * 1000),
                    "stdout": "",
                    "stderr": f"Failed to create sandbox container: {create_resp.text}",
                    "has_screenshot": False,
                    "screenshot_url": None,
                    "screenshot_base64": None,
                    "vision_critique": None
                }

            cid = create_resp.json().get("Id")
            await client.post(f"http://d/v4.0.0/libpod/containers/{cid}/start")

            # Wait for container execution to finish with timeout
            try:
                wait_resp = await asyncio.wait_for(
                    client.post(f"http://d/v4.0.0/libpod/containers/{cid}/wait"),
                    timeout=timeout_seconds
                )
                exit_code = wait_resp.json() if isinstance(wait_resp.json(), int) else wait_resp.json().get("StatusCode", 0)
            except asyncio.TimeoutError:
                exit_code = -1
                await client.post(f"http://d/v4.0.0/libpod/containers/{cid}/kill")

            # Read logs from workspace files
            stdout_path = os.path.join(workspace_dir, "stdout.log")
            stderr_path = os.path.join(workspace_dir, "stderr.log")

            stdout_text = ""
            stderr_text = ""
            if os.path.exists(stdout_path):
                with open(stdout_path, "r", encoding="utf-8", errors="replace") as f:
                    stdout_text = f.read().strip()
            if os.path.exists(stderr_path):
                with open(stderr_path, "r", encoding="utf-8", errors="replace") as f:
                    stderr_text = f.read().strip()

            duration_ms = int((time.time() - start_time) * 1000)

            # Check for screenshots or generated images
            screenshot_path = os.path.join(workspace_dir, "screenshot.png")
            image_base64 = None
            has_screenshot = False

            if not os.path.exists(screenshot_path):
                for fname in os.listdir(workspace_dir):
                    if fname.lower().endswith((".png", ".jpg", ".jpeg")) and fname != "screenshot.png":
                        screenshot_path = os.path.join(workspace_dir, fname)
                        break

            if os.path.exists(screenshot_path) and os.path.getsize(screenshot_path) > 300:
                dest_screenshot = os.path.join(ARTIFACTS_SCREENSHOTS_DIR, f"{task_id}.png")
                try:
                    with open(screenshot_path, "rb") as sf:
                        raw_bytes = sf.read()
                        image_base64 = base64.b64encode(raw_bytes).decode("utf-8")
                    with open(dest_screenshot, "wb") as df:
                        df.write(raw_bytes)
                    has_screenshot = True
                except Exception as e:
                    print(f"[Sandbox] Error preserving screenshot: {e}")

            # If a screenshot was generated, run vision model verification
            vision_critique = None
            if has_screenshot and image_base64:
                vision_critique = await verify_sandbox_visual_with_vision(image_base64)

            is_clean_success = (exit_code == 0) or (has_screenshot and "Traceback (most recent call last)" not in stderr_text)

            return {
                "success": is_clean_success,
                "exit_code": 0 if is_clean_success else exit_code,
                "duration_ms": duration_ms,
                "stdout": stdout_text,
                "stderr": stderr_text,
                "has_screenshot": has_screenshot,
                "screenshot_url": f"/api/artifacts/screenshots/{task_id}.png" if has_screenshot else None,
                "screenshot_base64": image_base64,
                "vision_critique": vision_critique
            }
    except Exception as e:
        return {
            "success": False,
            "exit_code": -1,
            "duration_ms": int((time.time() - start_time) * 1000),
            "stdout": "",
            "stderr": f"Sandbox execution error: {e}",
            "has_screenshot": False,
            "screenshot_url": None,
            "screenshot_base64": None,
            "vision_critique": None
        }
    finally:
        if cid:
            try:
                transport = httpx.AsyncHTTPTransport(uds=PODMAN_SOCKET)
                async with httpx.AsyncClient(transport=transport, timeout=5.0) as client:
                    await client.delete(f"http://d/v4.0.0/libpod/containers/{cid}?force=true")
            except Exception:
                pass


async def verify_sandbox_visual_with_vision(image_base64: str) -> Optional[str]:
    """Inspect sandbox GUI / chart screenshot with the multimodal model."""
    try:
        messages = [
            {
                "role": "system",
                "content": (
                    "You are the AIME Vision Quality Inspector. "
                    "Analyze the provided screenshot generated from sandbox code execution. "
                    "In 2 concise sentences, evaluate: "
                    "1. Visual rendering quality, layout correctness, and UI elements. "
                    "2. Any graphical clipping, overlapping text, or missing widgets."
                )
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Inspect this visual output from the sandbox code execution."},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_base64}"}}
                ]
            }
        ]

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{AMY_LLM_URL}/chat/completions",
                json={
                    "model": "amy",
                    "messages": messages,
                    "max_tokens": 180,
                    "temperature": 0.2,
                    "chat_template_kwargs": {"enable_thinking": False}
                }
            )
            if resp.status_code == 200:
                data = resp.json()
                return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print(f"[Sandbox Vision] Verification error: {e}")
    return None

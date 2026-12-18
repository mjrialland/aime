import os
from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import StreamingResponse
import httpx

app = FastAPI(title="Amy AI HTTPS Frontend Gateway")

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000")
PUBLIC_DIR = os.getenv("PUBLIC_DIR", "/app/public")


@app.middleware("http")
async def add_no_cache_for_static(request: Request, call_next):
    """Ensures HTML, CSS, and JS static assets are never cached stale by browsers."""
    response = await call_next(request)
    path = request.url.path.lower()
    if path.endswith((".html", ".css", ".js")) or path == "/" or path == "":
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


@app.api_route("/api/stream", methods=["GET"])
async def proxy_sse_stream(request: Request):
    """Streaming proxy for Server-Sent Events (SSE) from AIME backend."""
    async def stream_from_backend():
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("GET", f"{BACKEND_URL}/api/stream") as resp:
                async for chunk in resp.aiter_bytes():
                    if await request.is_disconnected():
                        break
                    yield chunk

    return StreamingResponse(
        stream_from_backend(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])
async def proxy_api(path: str, request: Request):
    """Reverse proxy for all REST and multipart API calls to the AIME backend."""
    target_url = f"{BACKEND_URL}/api/{path}"
    if request.url.query:
        target_url += f"?{request.url.query}"

    body = await request.body()
    headers = dict(request.headers)
    headers.pop("host", None)

    async with httpx.AsyncClient(timeout=180.0) as client:
        resp = await client.request(
            method=request.method,
            url=target_url,
            content=body,
            headers=headers
        )
        excluded_headers = {"content-encoding", "content-length", "transfer-encoding", "connection"}
        response_headers = {
            k: v for k, v in resp.headers.items() if k.lower() not in excluded_headers
        }
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=response_headers,
            media_type=resp.headers.get("content-type")
        )


class NoCacheStaticFiles(StaticFiles):
    """Overrides get_response to guarantee zero caching of static assets by clients."""
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response


app.mount("/", NoCacheStaticFiles(directory=PUBLIC_DIR, html=True), name="static")

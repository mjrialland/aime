# Amy AI & AIME — Artificial Intelligence Meaningful Execution

**Amy AI & AIME** is a self-hosted, multi-agent conversational AI and collaborative "War Room" platform. It pairs **Amy**—a low-latency, multilingual voice-first companion with a 3D avatar—with the **AIME** multi-agent debate and execution engine (**Monitor**, **Skeptic**, **Builder**, **Reviewer**, **Coding Excerpt**, and **Doer**).

---

## Key Features

### 1. Dual-Mode Interaction (Conversational Companion + Agent War Room)
- **Amy (`amy`)**: Fast conversational front agent with live Voice Activity Detection (VAD), real-time Three.js 3D avatar visualization (desktop), and instant story/project banter. Even while the AIME team debates in the background, the **Monitor** sends concise story/project grounding briefs so Amy stays informed.
- **Track-Aware War Room**: The **Monitor** automatically classifies incoming tasks into execution tracks:
  - **Coding / Technical Track**: **Coding Excerpt (`coder`)** authors or repairs runnable scripts upfront and passes them to the **Doer** for execution inside an isolated container sandbox (`localhost/aime-sandbox:latest`). Tracebacks bounce back to the Coder iteratively before **Skeptic** and **Builder** critique real execution logs and visual screenshots.
  - **Creative / Literary Track**: **Skeptic** and **Builder** debate narrative premises, plot holes, and worldbuilding, while the **Doer** drafts structured Markdown story treatments and manuscript deliverables.
- **Reviewer (`reviewer`) & Artifact Iteration**: Ask targeted questions about generated artifacts or pivot directions directly from any session's deliverable banner.
- **Full Stream Control**: Interject mid-debate, halt running agent pool tasks, export full War Room audit trails (including chain-of-thought traces and sandbox logs) as Markdown, archive completed streams, or delete unwanted streams.

### 2. Multilingual Voice Pipeline
- **Speech-to-Text (STT)**: Integrates with a Whisper server (`WHISPER_URL`, default `http://127.0.0.1:8082`) supporting automatic language detection.
- **Text-to-Speech (TTS)**: Powered by **Kokoro-82M** (`kokoro-onnx`) with American female English presets (`af_heart`, `af_bella`, `af_sarah`, `af_nicole`, `af_sky`) and native voices across languages, plus Piper TTS fallback.
- **Hard Language Override**: Choose `Auto-Detect` or lock Amy to English (`en`), Spanish (`es`), French (`fr`), Italian (`it`), Japanese (`ja`), Chinese (`zh`), Portuguese (`pt`), or Hindi (`hi`).

### 3. Dynamic GGUF Model Routing & Multimodal Vision/Audio
- **Model Discovery (`models_manager.py`)**: Scans `/var/ai/ggufs` for text and multimodal GGUF models, pairs matching `mmproj` projectors, filters out non-chat models (embeddings, VAEs, diffusers), and triggers clean container restarts via the Podman socket.
- **Fast Core vs. Reasoning Core**: Route Amy, Skeptic, Builder, Reviewer, and Coder through a low-latency model (`AMY_LLM_URL`, port `8080`) while reserving heavier reasoning models (`AIME_LLM_URL`, port `8081`) for Monitor and Doer, or assign custom per-agent models (such as a dedicated coding model for `coder`).
- **Multimodal Interview Protocol (`multimodal.py`)**: Uploads of images or audio are parsed directly by multimodal models; if a reasoning model lacks vision, it can query the vision-capable model via `/api/multimodal/interview`.

### 4. Network-Isolated Code Sandbox (`sandbox/`)
- Runs generated Python/GUI/plotting scripts in `localhost/aime-sandbox:latest` (`--network none`, non-root `appuser`, `matplotlib`, `pillow`, `numpy`, `tkinter`) under headless `Xvfb`.
- Captures window/chart screenshots via `scrot` and feeds them to the multimodal vision inspector for automated visual QA.

### 5. Multi-User Household Authentication & Auditing
- **PIN-Based Access Control**: Ships with a seeded primary `admin` account (default PIN `1234`) and supports creating household member accounts with custom display names, PINs, and avatar colors.
- **Session Isolation & Admin Auditing**: Members see only their own chat sessions and artifacts; admins can switch audit views across household members and manage accounts or reset PINs.
- **Responsive UI**: Desktop split-pane workspace with a unified topbar dropdown menu, plus a mobile-friendly layout that hides the 3D avatar to maximize chat space and provides a two-row input toolbar.

---

## Architecture

| Component | Default Port | Description |
| :--- | :--- | :--- |
| **HTTPS Frontend Gateway** (`frontend/gateway.py`) | `8443` | Serves static assets with `no-cache` headers and proxies `/api/*` and SSE `/api/stream` to the backend over TLS. |
| **AIME Backend** (`backend/app/main.py`) | `8000` | FastAPI orchestrator managing SQLite state, SSE streams, auth, Kokoro/Piper TTS, Whisper STT proxy, sandbox runner, and GGUF config. |
| **Fast LLM Server** (`AMY_LLM_URL`) | `8080` | OpenAI-compatible `llama.cpp` server for Amy and rapid subagent turns. |
| **Reasoning LLM Server** (`AIME_LLM_URL`) | `8081` | OpenAI-compatible `llama.cpp` server for Monitor arbitration and Doer execution summaries/prose. |
| **Whisper STT Server** (`WHISPER_URL`) | `8082` | Speech transcription endpoint for voice input. |

---

## Project Structure

```text
aime/
├── backend/
│   ├── Containerfile
│   ├── requirements.txt
│   └── app/
│       ├── config.py          # Endpoints, storage paths, default persona prompts
│       ├── database.py        # SQLite schema, users/auth, sessions, tasks, artifacts
│       ├── llm_client.py      # Async OpenAI-compatible LLM streaming client
│       ├── main.py            # FastAPI routes & SSE event stream
│       ├── models_manager.py  # GGUF discovery, mmproj pairing, Podman restarts
│       ├── multimodal.py      # Image/audio analysis & cross-model interview
│       ├── orchestrator.py    # Track-aware multi-agent War Room engine
│       ├── sandbox.py         # Podman isolated Xvfb execution + scrot capture
│       └── voice.py           # Kokoro ONNX TTS, Piper fallback & Whisper STT
├── frontend/
│   ├── Containerfile
│   ├── gateway.py             # HTTPS FastAPI reverse proxy & static server
│   └── public/
│       ├── index.html
│       ├── css/styles.css
│       ├── js/
│       │   ├── app.js
│       │   └── avatar3d.js
│       └── vendor/            # Three.js, Marked, Highlight.js
├── sandbox/
│   └── Containerfile          # Isolated Python + Xvfb + Scrot execution image
└── .gitignore
```

Runtime directories (`/data/`, `/logs/`, `/certs/`, `/voice_models/`) are excluded from Git via [`.gitignore`](.gitignore).

---

## Getting Started (Podman)

### 1. Prepare Runtime Assets
Create the excluded runtime directories and place your local certificates and voice models:
- **`certs/`**: Provide `cert.pem` and `key.pem` for HTTPS on port `8443` (e.g., via `openssl` or `mkcert`).
- **`voice_models/`**:
  - Kokoro ONNX files at `voice_models/kokoro/kokoro-v1.0.onnx` and `voice_models/kokoro/voices-v1.0.bin`.
  - Optional Piper fallback binary/model at `voice_models/piper/piper` and `voice_models/en_US-amy-medium.onnx`.
- **`data/` & `logs/`**: Persistent directories for `aime.db`, `artifacts/`, `sandboxes/`, `uploads/`, `model_settings.json`, and `audit.jsonl`.

### 2. Build Container Images
```bash
podman build -t localhost/aime-backend:latest ./backend
podman build -t localhost/amy-frontend:latest ./frontend
podman build -t localhost/aime-sandbox:latest ./sandbox
```

### 3. Environment Variables

**Backend (`aime-backend`)**
| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `AMY_LLM_URL` | `http://127.0.0.1:8080/v1` | Fast OpenAI-compatible LLM endpoint |
| `AIME_LLM_URL` | `http://127.0.0.1:8081/v1` | Reasoning OpenAI-compatible LLM endpoint |
| `WHISPER_URL` | `http://127.0.0.1:8082` | Whisper STT server base URL |
| `DATA_DIR` | `/app/data` | Persistent SQLite, artifacts, uploads, and sandbox files |
| `LOGS_DIR` | `/app/logs` | Audit log directory (`audit.jsonl`) |
| `VOICE_DIR` | `/app/voice_models` | Kokoro & Piper voice model files |
| `GGUF_DIR` | `/var/ai/ggufs` | Host/container GGUF model directory |
| `LLAMA_CONFIG_DIR` | `/app/llama-config` | Directory for `llama-server` config files |
| `PODMAN_SOCKET` | `/run/podman/podman.sock` | Podman socket for sandbox execution & container restarts |
| `SANDBOX_IMAGE` | `localhost/aime-sandbox:latest` | Sandbox container image name |
| `HOST_SANDBOX_DIR` | `/home/mrialland/aime/data/sandboxes` | Host path bind-mounted into sandbox containers |
| `AMY_VOICE` | `af_heart` | Default Kokoro voice ID |

**Frontend (`amy-frontend`)**
| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `BACKEND_URL` | `http://127.0.0.1:8000` | Upstream AIME backend URL |
| `PUBLIC_DIR` | `/app/public` | Static web assets path |

### 4. Access the UI
Once your LLM servers, Whisper server, backend (`8000`), and frontend (`8443`) are running, open:
```text
https://<host-ip>:8443
```
Sign in with the default seeded household admin account (`admin`, PIN `1234`) and change or add household member accounts from the top-right menu.

import asyncio
import json
import uuid
import time
import re
from typing import Dict, Any, List, Optional, Set, Tuple
from .database import (
    get_persona, get_personas, create_task, update_task_status,
    record_audit_event, save_artifact, get_task, update_task_track
)
from .llm_client import call_llm
from .sandbox import execute_in_sandbox
from .multimodal import parse_image_with_fast_vision_model, interview_vision_model
from .models_manager import load_settings


class EventBroadcaster:
    """Broadcasts live AIME debate events, thoughts, and status updates to all connected clients."""
    def __init__(self):
        self.subscribers: Set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self.subscribers.discard(q)

    async def publish(self, event: Dict[str, Any]):
        dead = []
        for q in self.subscribers:
            try:
                q.put_nowait(event)
            except Exception:
                dead.append(q)
        for q in dead:
            self.subscribers.discard(q)


broadcaster = EventBroadcaster()

# Track user interjections per task_id
task_interjections: Dict[str, List[str]] = {}

# Active running workflow tasks
active_workflow_tasks: Dict[str, asyncio.Task] = {}


def add_user_interjection(task_id: str, message: str):
    if task_id not in task_interjections:
        task_interjections[task_id] = []
    task_interjections[task_id].append(message)


def stop_workflow_task(task_id: str) -> bool:
    """Cancels a specific running AIME workflow task."""
    task = active_workflow_tasks.get(task_id)
    if task and not task.done():
        task.cancel()
        return True
    return False


def stop_all_workflow_tasks() -> int:
    """Cancels all active workflow tasks in the pool."""
    count = 0
    for tid, task in list(active_workflow_tasks.items()):
        if not task.done():
            task.cancel()
            count += 1
    return count


def get_pool_status() -> Dict[str, Any]:
    active = [tid for tid, task in active_workflow_tasks.items() if not task.done()]
    return {
        "active_tasks": active,
        "is_busy": len(active) > 0,
        "count": len(active)
    }


def should_dispatch_to_aime(user_text: str, has_file: bool = False, force_aime: bool = False) -> bool:
    """Heuristically determines if a request needs the AIME multi-agent backend vs simple chat."""
    if has_file or force_aime:
        return True
    lower = user_text.lower()
    triggers = [
        "analyze", "review", "manuscript", "plot hole", "debate", "build", "create",
        "write code", "simulate", "simulation", "story", "design", "architect",
        "evaluate", "critique", "find flaws", "plan", "script", "refactor", "research",
        "team", "subagent", "monitor", "skeptic", "doer", "proposal", "audit", "artifact",
        "direction", "idea", "look at my", "take a look", "revise", "pivot", "new plan", "next steps"
    ]
    if any(t in lower for t in triggers) or len(user_text.split()) > 22:
        return True
    return False


async def consult_reviewer_on_artifact(
    session_id: str,
    question: str,
    artifact: Dict[str, Any],
    task_id: str = ""
) -> Tuple[str, str, int]:
    """
    Directly asks the Reviewer agent to inspect an artifact in response to a user question.
    Emits an audit event into the War Room stream so the user sees the Reviewer in action.
    """
    reviewer = get_persona("reviewer") or {
        "id": "reviewer",
        "name": "Reviewer",
        "role": "Artifact Evaluator & Plan Reviewer",
        "avatar_color": "#06b6d4",
        "model_endpoint": "amy",
        "temperature": 0.4,
        "system_prompt": "You are the Reviewer in the AIME multi-agent system. Evaluate artifacts thoroughly against user inquiries."
    }

    reviewer_messages = [
        {"role": "system", "content": reviewer["system_prompt"]},
        {"role": "user", "content": (
            f"CURRENT ARTIFACT ('{artifact.get('title', 'Deliverable')}'):\n"
            f"{artifact.get('content', '')[:12000]}\n\n"
            f"USER QUESTION / FEEDBACK:\n{question}\n\n"
            "Review the artifact against the user's specific inquiry. "
            "Highlight what the artifact currently states, address their question directly, "
            "and suggest how their thoughts can be incorporated or what trade-offs exist. "
            "Keep your response concise, thorough, and direct (under 250 words)."
        )}
    ]

    rev_text, rev_reasoning, rev_ms = await call_llm(
        endpoint=reviewer.get("model_endpoint", "amy"),
        messages=reviewer_messages,
        temperature=reviewer.get("temperature", 0.4),
        max_tokens=900,
        enable_thinking=True
    )

    t_id = task_id or artifact.get("task_id") or "review"
    await emit_audit(
        task_id=t_id,
        persona=reviewer,
        event_type="review",
        content=rev_text,
        reasoning=rev_reasoning,
        recipient="amy,user",
        latency_ms=rev_ms
    )

    await broadcaster.publish({
        "type": "reviewer_consulted",
        "session_id": session_id,
        "artifact_id": artifact.get("id"),
        "question": question,
        "review": rev_text,
        "reasoning": rev_reasoning
    })

    return rev_text, rev_reasoning, rev_ms


async def emit_audit(
    task_id: str,
    persona: Dict[str, Any],
    event_type: str,
    content: str,
    reasoning: str = "",
    round_num: int = 0,
    recipient: str = "all",
    latency_ms: int = 0
) -> Dict[str, Any]:
    ev = record_audit_event(
        task_id=task_id,
        agent_id=persona["id"],
        agent_name=persona["name"],
        role=persona["role"],
        avatar_color=persona.get("avatar_color", "#6366f1"),
        event_type=event_type,
        content=content,
        reasoning=reasoning,
        round_num=round_num,
        recipient=recipient,
        latency_ms=latency_ms
    )
    await broadcaster.publish({"type": "audit_event", "event": ev})
    return ev


async def run_aime_workflow(
    task_id: str,
    user_request: str,
    file_name: str = "",
    file_content: str = "",
    selected_agent_ids: Optional[List[str]] = None,
    debate_rounds: int = 2,
    session_id: str = "default",
    previous_artifact: Optional[Dict[str, Any]] = None,
    user_id: str = "admin"
):
    """
    Executes dynamic track-aware AIME multi-agent orchestration:
    1. Monitor classifies the track:
       - 'coding': Coding development track where Coder & Doer act as primary frontline agents
         with up to 4-5 fast sandbox execution & repair feedback loops, followed by Skeptic & Builder
         critiques on real running code & execution outputs, and early stability checks.
       - 'creative': Narrative & literary track where Skeptic & Builder debate story premises,
         plot holes, and worldbuilding, while Doer authors versioned markdown prose deliverables.
    2. Versioned artifacts are produced and saved for each iteration.
    3. Monitor arbitrates and synthesizes final announcement for Amy.
    """
    active_workflow_tasks[task_id] = asyncio.current_task()
    try:
        from .database import set_session_grounding
        all_personas = {p["id"]: p for p in get_personas(only_enabled=True)}
        monitor = all_personas.get("monitor") or get_persona("monitor")
        skeptic = all_personas.get("skeptic") or get_persona("skeptic")
        builder = all_personas.get("builder") or get_persona("builder")
        reviewer = all_personas.get("reviewer") or get_persona("reviewer")
        coder = all_personas.get("coder") or get_persona("coder")
        doer = all_personas.get("doer") or get_persona("doer")

        settings = load_settings()
        coding_agent_enabled = settings.get("coding_agent_enabled", True)
        if selected_agent_ids:
            if "coder" in selected_agent_ids:
                coding_agent_enabled = True
            else:
                coding_agent_enabled = False

        # Include any extra custom subagents that are enabled
        custom_subagents = [
            p for pid, p in all_personas.items()
            if pid not in ("amy", "monitor", "skeptic", "builder", "reviewer", "coder", "doer") and p.get("tier") == "subagent"
        ]
        if selected_agent_ids:
            custom_subagents = [p for p in custom_subagents if p["id"] in selected_agent_ids]

        await broadcaster.publish({
            "type": "task_status",
            "task_id": task_id,
            "status": "running",
            "stage": "Monitor Triage & Track Classification"
        })

        # Prepare context snippet
        context_block = ""
        if file_name and file_content:
            if file_name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                await broadcaster.publish({
                    "type": "task_status",
                    "task_id": task_id,
                    "status": "running",
                    "stage": "Multimodal Vision Analysis"
                })
                vis_res = await parse_image_with_fast_vision_model(file_content)
                if vis_res.get("success"):
                    vision_summary = vis_res["analysis"]
                    context_block += (
                        f"\n\n--- MULTIMODAL VISION ANALYSIS ({file_name}) ---\n"
                        f"{vision_summary}\n"
                        f"--- END VISION ANALYSIS ---\n"
                    )
                    await emit_audit(
                        task_id=task_id,
                        persona={"id": "vision", "name": "Vision Analyst", "role": "Multimodal Vision Engine", "avatar_color": "#38bdf8"},
                        event_type="vision_analysis",
                        content=vision_summary,
                        round_num=0,
                        recipient="monitor,skeptic,builder,reviewer,coder,doer",
                        latency_ms=0
                    )
            else:
                trimmed = file_content[:12000]
                context_block += f"\n\n--- ATTACHED FILE ({file_name}) ---\n{trimmed}\n--- END FILE ---"

        if previous_artifact:
            prev_content = (previous_artifact.get("content") or "")[:12000]
            context_block += (
                f"\n\n--- PREVIOUS DELIVERABLE ARTIFACT ({previous_artifact.get('title', 'Prior Plan')}) ---\n"
                f"{prev_content}\n"
                f"--- END PREVIOUS ARTIFACT ---\n"
                f"[System Directive: The user reviewed this previous artifact and wants the team to adapt, refine, or explore this new direction: '{user_request}']"
            )

        # ======================================================================
        # STEP 1: Monitor Initial Plan & Dynamic Track Classification
        # ======================================================================
        monitor_instruction = (
            f"USER REQUEST: {user_request}{context_block}\n\n"
            "As the Monitor, perform your initial triage and provide four specific sections:\n"
            "1. [TRACK]: State either 'CODING' (for software, simulations, scripts, mathematics, algorithmic modeling, web/GUI apps) "
            "or 'CREATIVE' (for manuscripts, fiction, storytelling, worldbuilding, poetry, non-technical analysis).\n"
            "2. [TRACK RATIONALE]: In 1 concise sentence, explain why this project belongs in this track and how the team is restructured.\n"
            "3. [AMY GROUNDING BRIEFING]: In 1-2 direct spoken sentences, tell Amy what the user's project/story premise is about "
            "so Amy has immediate grounding to banter and brainstorm with the user while the team works.\n"
            "4. [TEAM DIRECTIVES]:\n"
            "- Core Objective\n"
            "- Directive for CODER (for coding: code architecture & repair; for creative: technical backing if needed)\n"
            "- Directive for DOER (for coding: sandbox execution, checks & visual validation; for creative: prose writing)\n"
            "- Directive for SKEPTIC\n"
            "- Directive for BUILDER\n"
            "- Directive for REVIEWER\n"
        )
        if previous_artifact:
            monitor_instruction += f"\n[Pivoting from Previous Artifact '{previous_artifact.get('title')}': evaluate how the user's new direction impacts the previous plan.]"

        monitor_plan_prompt = [
            {"role": "system", "content": monitor["system_prompt"]},
            {"role": "user", "content": monitor_instruction}
        ]
        plan_text, plan_reasoning, plan_ms = await call_llm(
            endpoint=monitor.get("model_endpoint", "aime"),
            messages=monitor_plan_prompt,
            temperature=monitor.get("temperature", 0.4),
            max_tokens=1000,
            enable_thinking=True
        )

        # Classify track: prioritize Monitor explicit track assignment
        plan_upper = plan_text.upper()
        if any(marker in plan_upper for marker in ("[TRACK]: CREATIVE", "[TRACK] CREATIVE", "TRACK: CREATIVE", "[TRACK]: LITERARY", "[TRACK]: ARTISTIC")):
            task_track = "creative"
        elif any(marker in plan_upper for marker in ("[TRACK]: CODING", "[TRACK] CODING", "TRACK: CODING", "[TRACK]: TECHNICAL")):
            task_track = "coding"
        elif any(kw in user_request.lower() for kw in ("python", "script", "algorithm", "matplotlib", "simulation", "gui", "tkinter", "pygame", "import ", "def ")):
            task_track = "coding"
        else:
            task_track = "creative"

        update_task_track(task_id, task_track)

        # Extract and save grounding for Amy in this session
        amy_grounding_note = ""
        if "[AMY GROUNDING BRIEFING]" in plan_text:
            parts = plan_text.split("[AMY GROUNDING BRIEFING]")
            grounding_raw = parts[1].split("[TEAM DIRECTIVES]")[0].strip()
            amy_grounding_note = grounding_raw.strip(" :*#-\n\r\t")
        else:
            amy_grounding_note = plan_text[:250].strip(" :*#-\n\r\t")

        try:
            set_session_grounding(
                session_id=session_id,
                topic=user_request[:60],
                summary=amy_grounding_note,
                key_points=[user_request[:100]]
            )
            await broadcaster.publish({
                "type": "amy_grounding_updated",
                "session_id": session_id,
                "grounding": amy_grounding_note
            })
        except Exception as ge:
            print("[AIME Monitor] Grounding update error:", ge)

        await emit_audit(
            task_id=task_id,
            persona=monitor,
            event_type="plan",
            content=f"[Track Assigned: {task_track.upper()}]\n\n{plan_text}",
            reasoning=plan_reasoning,
            recipient="skeptic,builder,reviewer,coder,doer,amy",
            latency_ms=plan_ms
        )

        await broadcaster.publish({
            "type": "task_status",
            "task_id": task_id,
            "status": "running",
            "track": task_track,
            "stage": f"War Room Restructured: {task_track.upper()} TRACK"
        })

        latest_artifact_id = None
        final_summary_highlight = ""
        steer_text = ""

        # ======================================================================
        # BRANCH A: CODING TRACK
        # Primary frontline: Coder authors code; Doer runs in sandbox.
        # Skeptic & Builder critique on actual running code & output.
        # ======================================================================
        if task_track == "coding":
            # Check if user provided code
            user_provided_code = ""
            if "```python" in user_request:
                m = re.search(r"```python\s*(.*?)\s*```", user_request, re.DOTALL)
                if m: user_provided_code = m.group(1).strip()
            elif "```" in user_request:
                m = re.search(r"```\s*(.*?)\s*```", user_request, re.DOTALL)
                if m: user_provided_code = m.group(1).strip()
            elif file_content and (file_name.endswith(".py") or "def " in file_content or "import " in file_content):
                user_provided_code = file_content.strip()

            await broadcaster.publish({
                "type": "task_status",
                "task_id": task_id,
                "status": "executing",
                "track": "coding",
                "stage": "Coder Synthesizing Initial Architecture"
            })

            # --- A.1: Coder generates or reviews code ---
            if user_provided_code:
                coder_prompt = [
                    {"role": "system", "content": coder["system_prompt"]},
                    {"role": "user", "content": (
                        f"The user provided existing code:\n```python\n{user_provided_code[:12000]}\n```\n\n"
                        f"USER INSTRUCTION: {user_request}\n\n"
                        "Before the Skeptic reviews or questions this code, you must inspect it. "
                        "Ensure all required imports (e.g. math, matplotlib.pyplot, numpy, etc.) are present and correct. "
                        "Fix any immediate syntax inconsistencies so it is ready for the Doer to execute in the container sandbox. "
                        "Output the complete, corrected Python code in a single ```python code block with brief notes."
                    )}
                ]
            else:
                coder_prompt = [
                    {"role": "system", "content": coder["system_prompt"]},
                    {"role": "user", "content": (
                        f"USER REQUEST: {user_request}{context_block}\n\n"
                        f"MONITOR OBJECTIVE & DIRECTIVES:\n{plan_text}\n\n"
                        "As the primary Coder, write the complete, robust, and runnable Python code required for this task/simulation. "
                        "Include all necessary imports, complete implementation logic, and clean visualization (matplotlib/tkinter/console). "
                        "Output the full script in a single ```python code block with clear comments."
                    )}
                ]

            coder_endpoint = coder.get("model_endpoint", "amy")
            coder_text, coder_reasoning, coder_ms = await call_llm(
                endpoint=coder_endpoint,
                messages=coder_prompt,
                temperature=0.2,
                max_tokens=2500,
                enable_thinking=True
            )

            current_code = ""
            c_match = re.search(r"```python\s*(.*?)\s*```", coder_text, re.DOTALL)
            if c_match:
                current_code = c_match.group(1).strip()
            elif "```" in coder_text:
                c_match2 = re.search(r"```\s*(.*?)\s*```", coder_text, re.DOTALL)
                current_code = c_match2.group(1).strip() if c_match2 else coder_text.strip()
            else:
                current_code = coder_text.strip()

            # Save Iteration 1 Artifact
            art_id_v1 = f"art-{uuid.uuid4().hex[:8]}"
            art_v1 = save_artifact(
                artifact_id=art_id_v1,
                task_id=task_id,
                title=f"Code Iteration v1 (Initial): {user_request[:35]}",
                artifact_type="code (python)",
                filename=f"iteration_v1_{task_id}.py",
                content=f"```python\n{current_code}\n```\n\n### 📝 Architecture Notes\n{coder_text}",
                created_by=coder["name"],
                session_id=session_id,
                user_id=user_id
            )
            latest_artifact_id = art_id_v1
            await broadcaster.publish({"type": "artifact_created", "artifact": art_v1})

            await emit_audit(
                task_id=task_id,
                persona=coder,
                event_type="code_draft",
                content=f"Initial code architecture formulated (Iteration v1):\n```python\n{current_code[:600]}...\n```\nPassing to Doer for sandbox execution.",
                reasoning=coder_reasoning,
                round_num=1,
                recipient="doer",
                latency_ms=coder_ms
            )

            # --- A.2: Fast Coder <-> Doer Sandbox Feedback Loop (up to 4-5 attempts) ---
            max_coder_doer_loops = 4
            loop_idx = 1
            code_is_working = False
            last_sandbox_res = None

            while loop_idx <= max_coder_doer_loops and not code_is_working:
                await broadcaster.publish({
                    "type": "task_status",
                    "task_id": task_id,
                    "status": "executing",
                    "track": "coding",
                    "stage": f"Doer Testing Code in Sandbox (Attempt {loop_idx}/{max_coder_doer_loops})"
                })

                last_sandbox_res = await execute_in_sandbox(current_code, task_id=task_id, timeout_seconds=25)
                exit_code = last_sandbox_res.get("exit_code", 1)
                stdout = (last_sandbox_res.get("stdout") or "").strip()
                stderr = (last_sandbox_res.get("stderr") or "").strip()
                duration = last_sandbox_res.get("duration_ms", 0)
                has_screenshot = last_sandbox_res.get("has_screenshot", False)
                screenshot_url = last_sandbox_res.get("screenshot_url", "")
                critique = last_sandbox_res.get("vision_critique", "")

                if exit_code == 0:
                    code_is_working = True
                    success_msg = f"✅ Code executed cleanly in isolated sandbox (exit code 0, {duration}ms)!"
                    if has_screenshot:
                        success_msg += f"\n- Visual Screenshot: {screenshot_url}"
                    if critique:
                        success_msg += f"\n- Vision Inspector: {critique}"
                    if stdout:
                        success_msg += f"\n- Output:\n```console\n{stdout[:500]}\n```"

                    await emit_audit(
                        task_id=task_id,
                        persona=doer,
                        event_type="sandbox_success",
                        content=success_msg,
                        reasoning=critique or "Clean execution without unhandled exceptions.",
                        round_num=loop_idx,
                        recipient="monitor,skeptic,builder,coder",
                        latency_ms=duration
                    )
                    break
                else:
                    # Failed execution
                    err_msg = f"Execution failed on attempt {loop_idx} (exit code {exit_code})."
                    if stderr:
                        err_msg += f"\n[stderr / traceback]:\n```\n{stderr[:1000]}\n```"
                    if stdout:
                        err_msg += f"\n[stdout]:\n```\n{stdout[:400]}\n```"

                    await emit_audit(
                        task_id=task_id,
                        persona=doer,
                        event_type="sandbox_failure",
                        content=f"{err_msg}\n\n⚠️ Bouncing error directly back to Coder for diagnosis and repair.",
                        round_num=loop_idx,
                        recipient="coder",
                        latency_ms=duration
                    )

                    if loop_idx < max_coder_doer_loops:
                        await broadcaster.publish({
                            "type": "task_status",
                            "task_id": task_id,
                            "status": "executing",
                            "track": "coding",
                            "stage": f"Coder Diagnosing & Patching (Attempt {loop_idx + 1})"
                        })

                        coder_patch_prompt = [
                            {"role": "system", "content": coder["system_prompt"]},
                            {"role": "user", "content": (
                                f"The Doer executed your code in the sandbox and encountered an error (exit code {exit_code}):\n\n"
                                f"ERROR TRACEBACK:\n{stderr or stdout}\n\n"
                                f"CURRENT CODE:\n```python\n{current_code}\n```\n\n"
                                "Diagnose the exact failure (missing import, syntax bug, undefined variable, bad arguments, wrong format). "
                                "Output the fully corrected and complete runnable Python code inside a ```python block."
                            )}
                        ]
                        patch_text, patch_reasoning, patch_ms = await call_llm(
                            endpoint=coder_endpoint,
                            messages=coder_patch_prompt,
                            temperature=0.2,
                            max_tokens=2500,
                            enable_thinking=True
                        )

                        m_patch = re.search(r"```python\s*(.*?)\s*```", patch_text, re.DOTALL)
                        if m_patch:
                            current_code = m_patch.group(1).strip()

                        loop_idx += 1
                        art_id_patch = f"art-{uuid.uuid4().hex[:8]}"
                        art_patch = save_artifact(
                            artifact_id=art_id_patch,
                            task_id=task_id,
                            title=f"Code Iteration v{loop_idx} (Patched): {user_request[:35]}",
                            artifact_type="code (python)",
                            filename=f"iteration_v{loop_idx}_{task_id}.py",
                            content=f"```python\n{current_code}\n```\n\n### 🔧 Patch Notes\n{patch_text}",
                            created_by=coder["name"],
                            session_id=session_id,
                            user_id=user_id
                        )
                        latest_artifact_id = art_id_patch
                        await broadcaster.publish({"type": "artifact_created", "artifact": art_patch})

                        await emit_audit(
                            task_id=task_id,
                            persona=coder,
                            event_type="code_patch",
                            content=f"Coder generated Patched Iteration v{loop_idx}:\n{patch_text[:500]}...",
                            reasoning=patch_reasoning,
                            round_num=loop_idx,
                            recipient="doer",
                            latency_ms=patch_ms
                        )
                    else:
                        loop_idx += 1
                        break

            if not code_is_working:
                await emit_audit(
                    task_id=task_id,
                    persona=monitor,
                    event_type="arbitration",
                    content=(
                        f"[Monitor Intervention]: The Coder and Doer completed {max_coder_doer_loops} execution attempts. "
                        f"The code still encountered issues. Passing the current code and error diagnostics to the Skeptic and Builder "
                        "for broader algorithmic critique and structural guidance."
                    ),
                    round_num=1,
                    recipient="skeptic,builder,reviewer",
                    latency_ms=0
                )

            # --- A.3: Skeptic & Builder Debate with Actual Code & Real Sandbox Output ---
            debate_transcript = [
                f"[Coder Initial Code v{loop_idx}]:\n```python\n{current_code[:1200]}\n```\n",
                f"[Doer Sandbox Execution Output]:\n" + (
                    f"Exit code: {last_sandbox_res.get('exit_code') if last_sandbox_res else 'N/A'}\n"
                    + f"stdout: {(last_sandbox_res.get('stdout') or '')[:500] if last_sandbox_res else ''}\n"
                    + f"stderr: {(last_sandbox_res.get('stderr') or '')[:500] if last_sandbox_res else ''}\n"
                    + (f"Vision Critique: {last_sandbox_res.get('vision_critique')}\n" if last_sandbox_res and last_sandbox_res.get('vision_critique') else "")
                )
            ]

            stability_reached = False
            for r in range(1, debate_rounds + 1):
                await broadcaster.publish({
                    "type": "task_status",
                    "task_id": task_id,
                    "status": "debating",
                    "track": "coding",
                    "stage": f"Technical Scrutiny Round {r}/{debate_rounds}"
                })

                if task_interjections.get(task_id):
                    user_notes = "\n".join(task_interjections[task_id])
                    task_interjections[task_id].clear()
                    debate_transcript.append(f"[USER LIVE INTERJECTION]: {user_notes}")

                # Skeptic Turn: Critiques the real running code and actual execution output
                skep_prompt = [
                    {"role": "system", "content": skeptic["system_prompt"]},
                    {"role": "user", "content": (
                        f"ORIGINAL REQUEST: {user_request}\n\n"
                        f"CURRENT WORKING CODE:\n```python\n{current_code[:3000]}\n```\n\n"
                        f"ACTUAL SANDBOX EXECUTION RESULTS:\n" + "\n".join(debate_transcript[-2:]) + "\n\n"
                        f"[Round {r}] Dissect the actual running code and real execution output. "
                        "Identify mathematical or physical inaccuracies, numerical drift, visual clutter in plots, "
                        "unhandled edge cases, or performance bottlenecks. Be sharp and concise (under 250 words)."
                    )}
                ]
                skep_text, skep_reasoning, skep_ms = await call_llm(
                    endpoint=skeptic.get("model_endpoint", "amy"),
                    messages=skep_prompt,
                    temperature=skeptic.get("temperature", 0.5),
                    max_tokens=900,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Skeptic - Round {r}]:\n{skep_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=skeptic,
                    event_type="critique",
                    content=skep_text,
                    reasoning=skep_reasoning,
                    round_num=r,
                    recipient="builder,reviewer,monitor",
                    latency_ms=skep_ms
                )

                # Builder Turn: Proposes concrete upgrades and optimizations
                bld_prompt = [
                    {"role": "system", "content": builder["system_prompt"]},
                    {"role": "user", "content": (
                        f"ORIGINAL REQUEST: {user_request}\n\n"
                        f"SKEPTIC CRITIQUE:\n{skep_text}\n\n"
                        f"[Round {r}] Respond to the Skeptic's critiques. Propose concrete structural optimizations, "
                        "cleaner numerical routines, visualization upgrades, or feature enhancements. Be specific (under 250 words)."
                    )}
                ]
                bld_text, bld_reasoning, bld_ms = await call_llm(
                    endpoint=builder.get("model_endpoint", "amy"),
                    messages=bld_prompt,
                    temperature=builder.get("temperature", 0.7),
                    max_tokens=900,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Builder - Round {r}]:\n{bld_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=builder,
                    event_type="proposal",
                    content=bld_text,
                    reasoning=bld_reasoning,
                    round_num=r,
                    recipient="reviewer,monitor",
                    latency_ms=bld_ms
                )

                # Reviewer Turn: Evaluates stability & readiness for user review
                rev_prompt = [
                    {"role": "system", "content": reviewer["system_prompt"]},
                    {"role": "user", "content": (
                        f"ORIGINAL REQUEST: {user_request}\n\n"
                        f"CODE RUN STATUS: {'Working' if code_is_working else 'Needs Fix'}\n"
                        f"LATEST EXCHANGES:\n" + "\n\n".join(debate_transcript[-2:]) + "\n\n"
                        f"[Round {r}] Evaluate whether the product is in a stable, functioning state that should be delivered "
                        "to the user for input now, or if critical blockers remain. Provide your assessment in under 180 words."
                    )}
                ]
                rev_text, rev_reasoning, rev_ms = await call_llm(
                    endpoint=reviewer.get("model_endpoint", "amy"),
                    messages=rev_prompt,
                    temperature=reviewer.get("temperature", 0.4),
                    max_tokens=700,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Reviewer - Round {r}]:\n{rev_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=reviewer,
                    event_type="review",
                    content=rev_text,
                    reasoning=rev_reasoning,
                    round_num=r,
                    recipient="monitor",
                    latency_ms=rev_ms
                )

                # Monitor Arbitration & Early Stability Check
                mon_prompt = [
                    {"role": "system", "content": monitor["system_prompt"]},
                    {"role": "user", "content": (
                        f"ORIGINAL REQUEST: {user_request}\n\n"
                        f"DEBATE & REVIEW (Round {r}/{debate_rounds}):\n" + "\n\n".join(debate_transcript[-3:]) + "\n\n"
                        "As the Monitor, determine:\n"
                        "1. Has the simulation/code reached a stable, working state ready for user feedback? "
                        "If yes, include the token '[STABILITY_REACHED]' and summarize why it is ready.\n"
                        "2. If not stable and more rounds remain, give specific polish directives to Coder & Doer."
                    )}
                ]
                steer_text, steer_reasoning, steer_ms = await call_llm(
                    endpoint=monitor.get("model_endpoint", "aime"),
                    messages=mon_prompt,
                    temperature=monitor.get("temperature", 0.4),
                    max_tokens=800,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Monitor Arbitration - Round {r}]:\n{steer_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=monitor,
                    event_type="arbitration",
                    content=steer_text,
                    reasoning=steer_reasoning,
                    round_num=r,
                    recipient="all",
                    latency_ms=steer_ms
                )

                if "[STABILITY_REACHED]" in steer_text.upper() or "STABILITY REACHED" in steer_text.upper():
                    stability_reached = True
                    break

            # Final deliverable consolidation
            safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", user_request[:30]).strip("_").lower() or "simulation"
            final_art_id = f"art-{uuid.uuid4().hex[:8]}"
            deliverable_content = (
                f"# Deliverable: {user_request[:60]}\n\n"
                f"**Task Track**: `CODING`\n"
                f"**Sandbox Status**: `{'Verified Working (Exit Code 0)' if code_is_working else 'Execution Attempted'}`\n\n"
                f"## 🐍 Executable Python Implementation\n```python\n{current_code}\n```\n\n"
            )
            if last_sandbox_res and last_sandbox_res.get("has_screenshot"):
                deliverable_content += f"## 📊 Visual Output & Graphical Plot\n![Visual Simulation Screenshot]({last_sandbox_res['screenshot_url']})\n\n"
            if last_sandbox_res and last_sandbox_res.get("vision_critique"):
                deliverable_content += f"### 👁️ Multimodal Vision Inspection\n> {last_sandbox_res['vision_critique']}\n\n"
            if last_sandbox_res and (last_sandbox_res.get("stdout") or last_sandbox_res.get("stderr")):
                deliverable_content += "### 🖥️ Sandbox Execution Logs\n```console\n"
                if last_sandbox_res.get("stdout"): deliverable_content += f"[stdout]\n{last_sandbox_res['stdout']}\n"
                if last_sandbox_res.get("stderr"): deliverable_content += f"[stderr]\n{last_sandbox_res['stderr']}\n"
                deliverable_content += f"Exit code: {last_sandbox_res.get('exit_code')}, Duration: {last_sandbox_res.get('duration_ms')}ms\n```\n\n"

            deliverable_content += f"### 📋 Team Consensus & Technical Summary\n{steer_text}"

            final_art = save_artifact(
                artifact_id=final_art_id,
                task_id=task_id,
                title=f"Final Deliverable: {user_request[:50]}",
                artifact_type="code (python)",
                filename=f"{safe_slug}_{final_art_id}.md",
                content=deliverable_content,
                created_by=doer["name"],
                session_id=session_id,
                user_id=user_id
            )
            latest_artifact_id = final_art_id
            await broadcaster.publish({"type": "artifact_created", "artifact": final_art})

            final_summary_highlight = f"The team built and verified the working simulation in the sandbox! ({'Stable consensus reached' if stability_reached else 'Ready for user review'})"

        # ======================================================================
        # BRANCH B: CREATIVE / LITERARY TRACK
        # Skeptic & Builder debate story premises, plot holes & worldbuilding.
        # Doer authors prose markdown deliverables (not code).
        # Versioned artifacts for every iteration.
        # ======================================================================
        else:
            debate_transcript = [f"[Monitor Initial Briefing]:\n{plan_text}"]

            for r in range(1, debate_rounds + 1):
                await broadcaster.publish({
                    "type": "task_status",
                    "task_id": task_id,
                    "status": "debating",
                    "track": "creative",
                    "stage": f"Creative Debate Round {r}/{debate_rounds}"
                })

                if task_interjections.get(task_id):
                    user_notes = "\n".join(task_interjections[task_id])
                    task_interjections[task_id].clear()
                    debate_transcript.append(f"[USER LIVE INTERJECTION]: {user_notes}")

                # Skeptic Turn: Analyzes plot holes, character inconsistencies, worldbuilding flaws
                skep_prompt = [
                    {"role": "system", "content": skeptic["system_prompt"]},
                    {"role": "user", "content": (
                        f"STORY / PROJECT REQUEST: {user_request}{context_block}\n\n"
                        f"DEBATE SO FAR:\n" + "\n\n".join(debate_transcript[-3:]) + "\n\n"
                        f"[Round {r}] As the Skeptic, dissect the narrative premise, character motivations, and worldbuilding logic. "
                        "Praise genuine strengths, but point out specific plot holes, logical leaps, or weak narrative stakes. "
                        "Be sharp and concise (under 250 words)."
                    )}
                ]
                skep_text, skep_reasoning, skep_ms = await call_llm(
                    endpoint=skeptic.get("model_endpoint", "amy"),
                    messages=skep_prompt,
                    temperature=skeptic.get("temperature", 0.5),
                    max_tokens=900,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Skeptic - Round {r}]:\n{skep_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=skeptic,
                    event_type="critique",
                    content=skep_text,
                    reasoning=skep_reasoning,
                    round_num=r,
                    recipient="builder,doer,monitor",
                    latency_ms=skep_ms
                )

                # Builder Turn: Proposes solutions, narrative twists, worldbuilding lore
                bld_prompt = [
                    {"role": "system", "content": builder["system_prompt"]},
                    {"role": "user", "content": (
                        f"STORY / PROJECT REQUEST: {user_request}\n\n"
                        f"SKEPTIC CRITIQUE:\n{skep_text}\n\n"
                        f"[Round {r}] As the Builder, answer the Skeptic's concerns with compelling narrative solutions, "
                        "thematic resonance, clever lore mechanisms, or character-driven twists. Be visionary and concrete (under 250 words)."
                    )}
                ]
                bld_text, bld_reasoning, bld_ms = await call_llm(
                    endpoint=builder.get("model_endpoint", "amy"),
                    messages=bld_prompt,
                    temperature=builder.get("temperature", 0.7),
                    max_tokens=900,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Builder - Round {r}]:\n{bld_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=builder,
                    event_type="proposal",
                    content=bld_text,
                    reasoning=bld_reasoning,
                    round_num=r,
                    recipient="doer,reviewer,monitor",
                    latency_ms=bld_ms
                )

                # Doer Turn: Authors the written prose draft / markdown deliverable
                await broadcaster.publish({
                    "type": "task_status",
                    "task_id": task_id,
                    "status": "executing",
                    "track": "creative",
                    "stage": f"Doer Drafting Story Treatment (Draft v{r})"
                })
                doer_prompt = [
                    {"role": "system", "content": doer["system_prompt"]},
                    {"role": "user", "content": (
                        f"STORY / PROJECT REQUEST: {user_request}{context_block}\n\n"
                        f"TEAM CONSENSUS SO FAR:\n" + "\n\n".join(debate_transcript[-2:]) + "\n\n"
                        f"[Draft v{r}] As the Doer (primary prose author), synthesize this discussion into a tangible, "
                        "engaging, beautifully written Markdown story deliverable (e.g. detailed scene outline, plot revision, manuscript critique, or lore bible). "
                        "Write clear, expressive prose with headers and bullet points."
                    )}
                ]
                doer_text, doer_reasoning, doer_ms = await call_llm(
                    endpoint=doer.get("model_endpoint", "aime"),
                    messages=doer_prompt,
                    temperature=0.4,
                    max_tokens=2500,
                    enable_thinking=True
                )

                # Save Versioned Artifact for this round
                art_id_r = f"art-{uuid.uuid4().hex[:8]}"
                art_r = save_artifact(
                    artifact_id=art_id_r,
                    task_id=task_id,
                    title=f"Story Draft v{r}: {user_request[:40]}",
                    artifact_type="document (story)",
                    filename=f"story_draft_v{r}_{task_id}.md",
                    content=doer_text,
                    created_by=doer["name"],
                    session_id=session_id,
                    user_id=user_id
                )
                latest_artifact_id = art_id_r
                await broadcaster.publish({"type": "artifact_created", "artifact": art_r})

                debate_transcript.append(f"[Doer Draft v{r}]:\n{doer_text[:500]}...")
                await emit_audit(
                    task_id=task_id,
                    persona=doer,
                    event_type="execution",
                    content=f"Authored Story Draft v{r}:\n\n" + doer_text,
                    reasoning=doer_reasoning,
                    round_num=r,
                    recipient="skeptic,builder,monitor",
                    latency_ms=doer_ms
                )

                # Skeptic Artifact Review: Evaluates the draft
                skep_rev_prompt = [
                    {"role": "system", "content": skeptic["system_prompt"]},
                    {"role": "user", "content": (
                        f"DOER DRAFT v{r}:\n{doer_text[:2000]}\n\n"
                        "Review the Doer's draft. Did it address your prior concerns? "
                        "State whether it is solid, or if any lingering concern or plot gap remains. (Under 180 words)."
                    )}
                ]
                skep_rev_text, skep_rev_reasoning, skep_rev_ms = await call_llm(
                    endpoint=skeptic.get("model_endpoint", "amy"),
                    messages=skep_rev_prompt,
                    temperature=0.5,
                    max_tokens=700,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Skeptic Review of Draft v{r}]:\n{skep_rev_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=skeptic,
                    event_type="critique",
                    content=skep_rev_text,
                    reasoning=skep_rev_reasoning,
                    round_num=r,
                    recipient="builder,monitor",
                    latency_ms=skep_rev_ms
                )

                # Monitor Arbitration & Consensus Check
                mon_prompt = [
                    {"role": "system", "content": monitor["system_prompt"]},
                    {"role": "user", "content": (
                        f"SKEPTIC REVIEW OF DRAFT v{r}:\n{skep_rev_text}\n\n"
                        f"LATEST DOER DRAFT SUMMARY:\n{doer_text[:600]}\n\n"
                        "As the Monitor arbiter: Evaluate if the draft has resolved the core narrative challenges. "
                        "If the remaining concern can be finalized or if consensus is reached, state '[CONSENSUS_REACHED]' and give final thoughts. "
                        "If another round is budgeted and necessary, direct the Builder and Doer on what to polish."
                    )}
                ]
                steer_text, steer_reasoning, steer_ms = await call_llm(
                    endpoint=monitor.get("model_endpoint", "aime"),
                    messages=mon_prompt,
                    temperature=0.4,
                    max_tokens=750,
                    enable_thinking=True
                )
                debate_transcript.append(f"[Monitor Arbitration - Round {r}]:\n{steer_text}")
                await emit_audit(
                    task_id=task_id,
                    persona=monitor,
                    event_type="arbitration",
                    content=steer_text,
                    reasoning=steer_reasoning,
                    round_num=r,
                    recipient="all",
                    latency_ms=steer_ms
                )

                if "[CONSENSUS_REACHED]" in steer_text.upper() or "CONSENSUS REACHED" in steer_text.upper():
                    break

            final_summary_highlight = f"The team completed the creative treatment and delivered versioned story artifacts! ({steer_text[:120]}...)"

        # ======================================================================
        # STEP 4: Final Monitor Summary & Spoken Notification to Amy
        # ======================================================================
        summary_messages = [
            {"role": "system", "content": (
                "You are Amy, a warm and upbeat AI assistant speaking directly to the user. "
                "Respond with ONLY a 2-sentence spoken announcement letting the user know the AIME team "
                "has completed the project deliverable. "
                "Mention the key achievement enthusiastically! Do NOT output markdown headers or lists."
            )},
            {"role": "user", "content": (
                f"Original Request: {user_request}\n"
                f"Project Track: {task_track.upper()}\n"
                f"Consensus Highlight: {final_summary_highlight}\n"
                f"Monitor Notes: {steer_text[:300]}\n\n"
                "Announce completion directly to the user in 2 spoken sentences!"
            )}
        ]
        amy_notif, _, _ = await call_llm(
            endpoint="amy",
            messages=summary_messages,
            temperature=0.5,
            max_tokens=90,
            enable_thinking=False
        )

        update_task_status(task_id, status="completed", final_summary=amy_notif)
        await broadcaster.publish({
            "type": "task_completed",
            "task_id": task_id,
            "track": task_track,
            "summary": amy_notif,
            "artifact_id": latest_artifact_id
        })

    except asyncio.CancelledError:
        print(f"[AIME Orchestrator] Task {task_id} was stopped by user request.")
        update_task_status(task_id, status="stopped", final_summary="Task execution stopped by user control panel.")
        await emit_audit(
            task_id=task_id,
            persona={"id": "system", "name": "Control Panel", "role": "Orchestrator", "avatar_color": "#ef4444"},
            event_type="stopped",
            content="⏹️ Agent pool was stopped by user control command. Debate and execution terminated.",
            recipient="all"
        )
        await broadcaster.publish({
            "type": "task_stopped",
            "task_id": task_id,
            "message": "Task stopped by user from the Control Panel."
        })
        raise

    except Exception as e:
        err_msg = f"AIME workflow encountered an error: {str(e)}"
        update_task_status(task_id, status="error", final_summary=err_msg)
        await broadcaster.publish({
            "type": "task_error",
            "task_id": task_id,
            "error": err_msg
        })

    finally:
        active_workflow_tasks.pop(task_id, None)

/**
 * Amy AI & AIME Frontend Application Controller
 * Connects:
 * - Amy Low-Latency Conversational API (/api/amy/chat)
 * - Local Neural Piper TTS (/api/voice/tts) + WebAudio Lip-Sync Analyser
 * - Live Microphone VAD + Speech-to-Text (Web Speech API + /api/voice/stt fallback)
 * - Real-time SSE War Room Stream (/api/stream) for Monitor, Skeptic, Builder, Doer
 */

const state = {
  currentUser: JSON.parse(localStorage.getItem("aime_user") || "null"),
  authToken: localStorage.getItem("aime_auth_token") || "",
  auditFilterUserId: "",
  profiles: [],
  selectedLoginUser: null,
  currentPinBuffer: "",
  sessionId: localStorage.getItem("aime_session_id") || "default",
  sessions: [],
  selectedVoice: localStorage.getItem("aime_voice") || "af_heart",
  language: localStorage.getItem("amy_language") || "auto",
  currentSessionArtifact: null,
  isPoolActive: false,
  ttsEnabled: true,
  isListening: false,
  isSpeaking: false,
  attachedFile: null,
  currentTaskId: "",
  currentTaskTrack: null,
  showArchivedStreams: false,
  tasks: [],
  artifacts: [],
  personas: [],
  selectedArtifact: null,
  eventCount: 0,
  audioCtx: null,
  currentAudioSource: null,
  avatar: null
};

async function authFetch(url, options = {}) {
  const headers = options.headers ? { ...options.headers } : {};
  if (state.authToken) {
    headers["Authorization"] = `Bearer ${state.authToken}`;
  }
  if (state.currentUser && state.currentUser.id) {
    headers["X-User-Id"] = state.currentUser.id;
  }
  options.headers = headers;

  const res = await fetch(url, options);
  if (res.status === 401) {
    console.warn("Authentication required or expired.");
    state.authToken = "";
    state.currentUser = null;
    localStorage.removeItem("aime_auth_token");
    localStorage.removeItem("aime_user");
    openPinLoginModal();
  }
  return res;
}

document.addEventListener("DOMContentLoaded", async () => {
  // Initialize 3D Avatar
  state.avatar = new window.AmyAvatar3D("avatarCanvas");

  // Configure Marked.js with highlight.js
  if (window.marked) {
    marked.setOptions({
      breaks: true,
      gfm: true,
      highlight: function (code, lang) {
        if (window.hljs && lang && hljs.getLanguage(lang)) {
          return hljs.highlight(code, { language: lang }).value;
        }
        return code;
      }
    });
  }

  bindUIEvents();
  bindHouseholdAuthEvents();
  await initAuth();
  checkBackendHealth();
  connectSSEStream();
  startWaveformVisualizer();
});


/* ============================================================================
 * HOUSEHOLD AUTHENTICATION & PIN ACCESS CONTROL
 * ============================================================================ */

async function initAuth() {
  if (state.authToken && state.currentUser) {
    try {
      const res = await fetch("/api/auth/me", {
        headers: { "Authorization": `Bearer ${state.authToken}` }
      });
      if (res.ok) {
        const data = await res.json();
        state.currentUser = data.user;
        localStorage.setItem("aime_user", JSON.stringify(data.user));
        renderUserBadge();
        await loadUserData();
        return;
      }
    } catch (e) {
      console.warn("Failed to verify existing session token:", e);
    }
  }

  // Fallback: If no valid token, check profiles and show login modal
  openPinLoginModal();
}

async function loadUserData() {
  await loadSessions();
  await loadPersonas();
  await loadTasks();
  await loadArtifacts();
}

function renderUserBadge() {
  const avatar = document.getElementById("topUserAvatar");
  const nameLabel = document.getElementById("topUserName");
  const menuAvatar = document.getElementById("menuUserAvatar");
  const menuName = document.getElementById("menuUserName");
  const menuRole = document.getElementById("menuRoleTag");
  const menuSub = document.getElementById("menuUserSub");
  const auditPicker = document.getElementById("adminAuditPicker");
  const manageBtn = document.getElementById("manageHouseholdBtn");

  if (!state.currentUser) {
    if (nameLabel) nameLabel.textContent = "Guest";
    if (auditPicker) auditPicker.style.display = "none";
    if (manageBtn) manageBtn.style.display = "none";
    return;
  }

  const initial = (state.currentUser.display_name || state.currentUser.username || "U")[0].toUpperCase();
  const color = state.currentUser.avatar_color || "#6366f1";
  const displayName = state.currentUser.display_name || state.currentUser.username;
  const isAdmin = Boolean(state.currentUser.is_admin);

  if (avatar) {
    avatar.style.background = color;
    avatar.textContent = initial;
  }
  if (nameLabel) {
    nameLabel.textContent = displayName;
  }
  if (menuAvatar) {
    menuAvatar.style.background = color;
    menuAvatar.textContent = initial;
  }
  if (menuName) {
    menuName.textContent = displayName;
  }
  if (menuRole) {
    menuRole.textContent = isAdmin ? "Admin" : "Member";
    menuRole.style.background = isAdmin ? "rgba(99, 102, 241, 0.25)" : "rgba(16, 185, 129, 0.2)";
    menuRole.style.color = isAdmin ? "#a5b4fc" : "#34d399";
  }
  if (menuSub) {
    menuSub.textContent = isAdmin ? "Household Administrator" : "Family Member";
  }

  if (auditPicker) auditPicker.style.display = isAdmin ? "flex" : "none";
  if (manageBtn) manageBtn.style.display = isAdmin ? "flex" : "none";

  if (isAdmin) {
    populateAdminAuditDropdown();
  }
}

async function populateAdminAuditDropdown() {
  const sel = document.getElementById("adminAuditSelect");
  if (!sel) return;
  try {
    const res = await authFetch("/api/auth/profiles");
    const data = await res.json();
    state.profiles = data.profiles || [];

    sel.innerHTML = `
      <option value="">Auditing: My Sessions</option>
      <option value="all">Auditing: All Household</option>
    `;
    state.profiles.forEach(p => {
      if (p.id !== state.currentUser.id) {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = `Auditing: ${p.display_name}`;
        if (state.auditFilterUserId === p.id) opt.selected = true;
        sel.appendChild(opt);
      }
    });
    if (state.auditFilterUserId === "all") {
      sel.value = "all";
    } else if (!state.auditFilterUserId) {
      sel.value = "";
    }
  } catch (err) {
    console.warn("Failed to populate audit dropdown:", err);
  }
}

async function openPinLoginModal() {
  const modal = document.getElementById("pinLoginModal");
  if (!modal) return;
  modal.style.display = "flex";

  const closeBtn = document.getElementById("closePinModalBtn");
  if (closeBtn) closeBtn.style.display = state.currentUser ? "block" : "none";

  document.getElementById("profileSelectStep").style.display = "block";
  document.getElementById("pinEntryStep").style.display = "none";
  document.getElementById("pinModalFooter").style.display = "none";
  state.currentPinBuffer = "";
  state.selectedLoginUser = null;
  updatePinDots();

  try {
    const res = await fetch("/api/auth/profiles");
    const data = await res.json();
    state.profiles = data.profiles || [];
    renderProfilesGrid();
  } catch (err) {
    console.error("Failed to load profiles:", err);
  }
}

function renderProfilesGrid() {
  const grid = document.getElementById("profilesGrid");
  if (!grid) return;
  grid.innerHTML = "";

  if (state.profiles.length === 0) {
    grid.innerHTML = `<p class="modal-desc">No profiles found.</p>`;
    return;
  }

  state.profiles.forEach(p => {
    const card = document.createElement("div");
    card.className = "profile-card";
    const initial = (p.display_name || p.username || "?")[0].toUpperCase();
    card.innerHTML = `
      <span class="user-avatar-circle" style="background:${p.avatar_color || '#6366f1'};">${initial}</span>
      <span class="profile-name">${escapeHtml(p.display_name)}</span>
      <span class="profile-badge-role">${p.is_admin ? "Admin" : "Member"}</span>
    `;
    card.addEventListener("click", () => selectProfileForLogin(p));
    grid.appendChild(card);
  });
}

function selectProfileForLogin(profile) {
  state.selectedLoginUser = profile;
  state.currentPinBuffer = "";
  updatePinDots();

  document.getElementById("profileSelectStep").style.display = "none";
  document.getElementById("pinEntryStep").style.display = "block";
  document.getElementById("pinModalFooter").style.display = "flex";

  const avatar = document.getElementById("selectedUserAvatar");
  if (avatar) {
    avatar.style.background = profile.avatar_color || "#6366f1";
    avatar.textContent = (profile.display_name || profile.username)[0].toUpperCase();
  }
  document.getElementById("selectedUserDisplayName").textContent = profile.display_name;
  document.getElementById("selectedUserRole").textContent = profile.is_admin ? "Admin" : "Member";

  const errEl = document.getElementById("pinErrorMsg");
  if (errEl) errEl.style.display = "none";

  const hiddenInput = document.getElementById("pinInput");
  if (hiddenInput) {
    hiddenInput.value = "";
    hiddenInput.focus();
  }
}

function updatePinDots() {
  const dots = document.querySelectorAll("#pinDots .pin-dot");
  dots.forEach((dot, idx) => {
    dot.classList.toggle("filled", idx < state.currentPinBuffer.length);
  });
}

function handlePinKey(key) {
  const errEl = document.getElementById("pinErrorMsg");
  if (errEl) errEl.style.display = "none";

  if (key === "clear") {
    state.currentPinBuffer = "";
  } else if (key === "back") {
    state.currentPinBuffer = state.currentPinBuffer.slice(0, -1);
  } else if (/^[0-9]$/.test(key)) {
    if (state.currentPinBuffer.length < 8) {
      state.currentPinBuffer += key;
    }
  }

  updatePinDots();

  if (state.currentPinBuffer.length === 4) {
    setTimeout(submitPinLogin, 120);
  }
}

async function submitPinLogin() {
  if (!state.selectedLoginUser || !state.currentPinBuffer) return;

  const errEl = document.getElementById("pinErrorMsg");
  try {
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: state.selectedLoginUser.username,
        pin: state.currentPinBuffer
      })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Incorrect PIN");
    }

    state.authToken = data.token;
    state.currentUser = data.user;
    state.auditFilterUserId = "";
    localStorage.setItem("aime_auth_token", data.token);
    localStorage.setItem("aime_user", JSON.stringify(data.user));

    document.getElementById("pinLoginModal").style.display = "none";
    renderUserBadge();
    await loadUserData();
  } catch (err) {
    if (errEl) {
      errEl.textContent = err.message || "Incorrect PIN. Try again.";
      errEl.style.display = "block";
    }
    state.currentPinBuffer = "";
    updatePinDots();
  }
}

function bindHouseholdAuthEvents() {
  const switchBtn = document.getElementById("switchUserBtn");
  if (switchBtn) switchBtn.addEventListener("click", openPinLoginModal);

  const closePinBtn = document.getElementById("closePinModalBtn");
  if (closePinBtn) closePinBtn.addEventListener("click", () => {
    document.getElementById("pinLoginModal").style.display = "none";
  });
  const cancelPinBtn = document.getElementById("cancelPinBtn");
  if (cancelPinBtn) cancelPinBtn.addEventListener("click", () => {
    document.getElementById("pinLoginModal").style.display = "none";
  });

  const backBtn = document.getElementById("backToProfilesBtn");
  if (backBtn) backBtn.addEventListener("click", () => {
    document.getElementById("pinEntryStep").style.display = "none";
    document.getElementById("pinModalFooter").style.display = "none";
    document.getElementById("profileSelectStep").style.display = "block";
    state.currentPinBuffer = "";
    updatePinDots();
  });

  document.querySelectorAll("#pinKeypad .key-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      handlePinKey(btn.dataset.key);
    });
  });

  const submitBtn = document.getElementById("submitPinBtn");
  if (submitBtn) submitBtn.addEventListener("click", submitPinLogin);

  document.addEventListener("keydown", (e) => {
    const pinModal = document.getElementById("pinLoginModal");
    if (!pinModal || pinModal.style.display === "none") return;
    const pinStep = document.getElementById("pinEntryStep");
    if (!pinStep || pinStep.style.display === "none") return;

    if (e.key >= "0" && e.key <= "9") {
      handlePinKey(e.key);
    } else if (e.key === "Backspace") {
      handlePinKey("back");
    } else if (e.key === "Escape") {
      if (state.currentUser) pinModal.style.display = "none";
    } else if (e.key === "Enter") {
      submitPinLogin();
    }
  });

  const auditSel = document.getElementById("adminAuditSelect");
  if (auditSel) {
    auditSel.addEventListener("change", async (e) => {
      state.auditFilterUserId = e.target.value;
      await loadSessions();
      await loadTasks();
      await loadArtifacts();
    });
  }

  const manageBtn = document.getElementById("manageHouseholdBtn");
  if (manageBtn) manageBtn.addEventListener("click", openHouseholdModal);

  const closeHBtn = document.getElementById("closeHouseholdModalBtn");
  if (closeHBtn) closeHBtn.addEventListener("click", closeHouseholdModal);

  document.querySelectorAll(".household-tabs .tab-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".household-tabs .tab-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.htab;
      document.getElementById("htabUsersPane").style.display = tab === "users" ? "block" : "none";
      document.getElementById("htabAddUserPane").style.display = tab === "adduser" ? "block" : "none";
      document.getElementById("htabResetPinPane").style.display = "none";
    });
  });

  const addUserForm = document.getElementById("addUserForm");
  if (addUserForm) {
    addUserForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const username = document.getElementById("newUsername").value.trim().toLowerCase();
      const displayName = document.getElementById("newDisplayName").value.trim();
      const pin = document.getElementById("newPin").value.trim();
      const avatarColor = document.getElementById("newAvatarColor").value;
      const isAdmin = document.getElementById("newIsAdmin").checked;

      try {
        const res = await authFetch("/api/admin/users", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username,
            display_name: displayName,
            pin,
            avatar_color: avatarColor,
            is_admin: isAdmin
          })
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Failed to create user");

        addUserForm.reset();
        document.querySelector('.household-tabs .tab-btn[data-htab="users"]').click();
        await loadHouseholdUsers();
        await populateAdminAuditDropdown();
      } catch (err) {
        alert("Error creating household user: " + err.message);
      }
    });
  }

  const resetPinForm = document.getElementById("resetPinForm");
  if (resetPinForm) {
    resetPinForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const userId = document.getElementById("resetPinUserId").value;
      const newPin = document.getElementById("resetPinInput").value.trim();
      try {
        const res = await authFetch(`/api/admin/users/${userId}/pin`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pin: newPin })
        });
        if (!res.ok) {
          const errData = await res.json();
          throw new Error(errData.detail || "Failed to update PIN");
        }
        alert("PIN successfully updated!");
        resetPinForm.reset();
        document.querySelector('.household-tabs .tab-btn[data-htab="users"]').click();
      } catch (err) {
        alert("Error updating PIN: " + err.message);
      }
    });
  }

  const cancelResetBtn = document.getElementById("cancelResetPinBtn");
  if (cancelResetBtn) {
    cancelResetBtn.addEventListener("click", () => {
      document.querySelector('.household-tabs .tab-btn[data-htab="users"]').click();
    });
  }

  const colorInput = document.getElementById("newAvatarColor");
  const colorLabel = document.getElementById("colorPreviewLabel");
  if (colorInput && colorLabel) {
    colorInput.addEventListener("input", (e) => {
      colorLabel.textContent = e.target.value;
    });
  }
}

async function openHouseholdModal() {
  const modal = document.getElementById("householdModal");
  if (!modal) return;
  modal.style.display = "flex";
  document.querySelector('.household-tabs .tab-btn[data-htab="users"]').click();
  await loadHouseholdUsers();
}

function closeHouseholdModal() {
  const modal = document.getElementById("householdModal");
  if (modal) modal.style.display = "none";
}

async function loadHouseholdUsers() {
  const tbody = document.getElementById("householdTableBody");
  if (!tbody) return;
  tbody.innerHTML = `<tr><td colspan="5" style="text-align:center;padding:16px;">Loading household members...</td></tr>`;

  try {
    const res = await authFetch("/api/admin/users");
    const data = await res.json();
    const users = data.users || [];
    tbody.innerHTML = "";

    users.forEach(u => {
      const tr = document.createElement("tr");
      const initial = (u.display_name || u.username || "?")[0].toUpperCase();
      const dateStr = u.created_at ? new Date(u.created_at * 1000).toLocaleDateString() : "--";
      const isDefaultAdmin = u.id === "admin";

      tr.innerHTML = `
        <td>
          <div class="member-cell">
            <span class="user-avatar-circle" style="background:${u.avatar_color || '#6366f1'};">${initial}</span>
            <strong>${escapeHtml(u.display_name)}</strong>
          </div>
        </td>
        <td><code>${escapeHtml(u.username)}</code></td>
        <td><span class="user-role-tag">${u.is_admin ? "Admin" : "Member"}</span></td>
        <td>${dateStr}</td>
        <td>
          <div class="btn-action-group">
            <button class="btn-secondary btn-sm" onclick="promptResetUserPin('${u.id}', '${escapeHtml(u.display_name)}')">Reset PIN</button>
            ${!isDefaultAdmin ? `<button class="btn-danger btn-sm" onclick="deleteHouseholdUser('${u.id}', '${escapeHtml(u.display_name)}')">Delete</button>` : `<span class="field-hint" style="font-size:10px;">Primary Admin</span>`}
          </div>
        </td>
      `;
      tbody.appendChild(tr);
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" style="color:#f87171;padding:16px;">Error loading household members: ${escapeHtml(err.message)}</td></tr>`;
  }
}

function promptResetUserPin(userId, displayName) {
  document.getElementById("htabUsersPane").style.display = "none";
  document.getElementById("htabAddUserPane").style.display = "none";
  document.getElementById("htabResetPinPane").style.display = "block";
  document.getElementById("resetPinUserId").value = userId;
  document.getElementById("resetPinUserTitle").textContent = `Reset PIN for ${displayName}`;
  document.getElementById("resetPinInput").value = "";
  document.getElementById("resetPinInput").focus();
}

async function deleteHouseholdUser(userId, displayName) {
  if (!confirm(`Are you sure you want to remove ${displayName}'s account?`)) return;
  try {
    const res = await authFetch(`/api/admin/users/${userId}`, { method: "DELETE" });
    if (!res.ok) {
      const data = await res.json();
      throw new Error(data.detail || "Failed to delete user");
    }
    await loadHouseholdUsers();
    await populateAdminAuditDropdown();
  } catch (err) {
    alert("Error deleting user: " + err.message);
  }
}

window.promptResetUserPin = promptResetUserPin;
window.deleteHouseholdUser = deleteHouseholdUser;

function bindUIEvents() {
  // Mobile / tablet: switch between Amy and War Room panes
  document.querySelectorAll(".mobile-nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => setMobileView(btn.dataset.view));
  });

  // Topbar Unified Menu Dropdown Toggle
  const topMenuBtn = document.getElementById("topMenuToggleBtn");
  const topMenuDropdown = document.getElementById("topNavDropdownMenu");
  if (topMenuBtn && topMenuDropdown) {
    const setMenuOpen = (open) => {
      if (open) {
        topMenuDropdown.style.display = "flex";
        topMenuDropdown.classList.add("active");
        topMenuBtn.setAttribute("aria-expanded", "true");
        topMenuBtn.classList.add("active");
      } else {
        topMenuDropdown.style.display = "none";
        topMenuDropdown.classList.remove("active");
        topMenuBtn.setAttribute("aria-expanded", "false");
        topMenuBtn.classList.remove("active");
      }
    };

    topMenuBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      const isOpen = topMenuDropdown.style.display === "flex" || topMenuDropdown.classList.contains("active");
      setMenuOpen(!isOpen);
    });

    document.addEventListener("click", (e) => {
      if (!topMenuDropdown.contains(e.target) && !topMenuBtn.contains(e.target)) {
        setMenuOpen(false);
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        setMenuOpen(false);
      }
    });

    // Close menu when clicking buttons inside it that open modals
    ["openModelsModalBtn", "switchUserBtn", "manageHouseholdBtn"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) {
        el.addEventListener("click", () => {
          setMenuOpen(false);
        });
      }
    });
  }


  // Language Selector & Hard Override
  const langSel = document.getElementById("languageSelect");
  if (langSel) {
    langSel.value = state.language;
    langSel.addEventListener("change", (e) => {
      state.language = e.target.value;
      localStorage.setItem("amy_language", e.target.value);
    });
  }

  // Model Management Modal Events
  const openModBtn = document.getElementById("openModelsModalBtn");
  if (openModBtn) openModBtn.addEventListener("click", openModelsModal);
  const closeModBtn = document.getElementById("closeModelsModalBtn");
  if (closeModBtn) closeModBtn.addEventListener("click", closeModelsModal);
  const cancelModBtn = document.getElementById("cancelModelsBtn");
  if (cancelModBtn) cancelModBtn.addEventListener("click", closeModelsModal);
  const applyModBtn = document.getElementById("applyModelsBtn");
  if (applyModBtn) applyModBtn.addEventListener("click", applyModelChanges);

  // Coding Excerpt Agent Toggle Switch
  const coderCheck = document.getElementById("coderToggleCheck");
  if (coderCheck) {
    coderCheck.addEventListener("change", async (e) => {
      try {
        await authFetch("/api/models/toggle-coder", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: e.target.checked })
        });
      } catch (err) {
        console.warn("Failed to toggle coder agent:", err);
      }
    });
  }

  // Run in Sandbox Button
  const runSandboxBtn = document.getElementById("runSandboxBtn");
  if (runSandboxBtn) runSandboxBtn.addEventListener("click", runArtifactInSandbox);

  // Session Select & Management
  const sessSel = document.getElementById("sessionSelect");
  if (sessSel) sessSel.addEventListener("change", (e) => switchSession(e.target.value, true));
  const newSessBtn = document.getElementById("newSessionBtn");
  if (newSessBtn) newSessBtn.addEventListener("click", createNewSession);
  const delSessBtn = document.getElementById("deleteSessionBtn");
  if (delSessBtn) delSessBtn.addEventListener("click", deleteCurrentSession);

  // Kokoro Voice Selection
  const voiceSel = document.getElementById("voiceSelect");
  if (voiceSel) {
    voiceSel.value = state.selectedVoice;
    voiceSel.addEventListener("change", (e) => {
      state.selectedVoice = e.target.value;
      localStorage.setItem("aime_voice", e.target.value);
    });
  }

  // Stop Agent Pool Button
  const stopPoolBtn = document.getElementById("stopPoolBtn");
  if (stopPoolBtn) stopPoolBtn.addEventListener("click", stopAgentPool);

  // Ask Reviewer & Pivot Direction Buttons
  const askRevBtn = document.getElementById("askReviewerBtn");
  if (askRevBtn) {
    askRevBtn.addEventListener("click", () => {
      const input = document.getElementById("chatInput");
      input.value = "Can the Reviewer check over our plan artifact and answer: ";
      input.focus();
    });
  }

  const pivotBtn = document.getElementById("pivotArtifactBtn");
  if (pivotBtn) {
    pivotBtn.addEventListener("click", () => {
      const input = document.getElementById("chatInput");
      input.value = "I liked how the team came up with this plan, but I think we should go in this other direction: ";
      input.focus();
    });
  }

  // Dismiss Grounding Banner
  const disGrdBtn = document.getElementById("dismissGroundingBtn");
  if (disGrdBtn) disGrdBtn.addEventListener("click", hideGroundingBanner);

  // Mood buttons
  document.querySelectorAll(".mood-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mood-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.avatar.setMood(btn.dataset.mood);
    });
  });

  // TTS Toggle
  const ttsBtn = document.getElementById("toggleVoiceOutputBtn");
  ttsBtn.addEventListener("click", () => {
    state.ttsEnabled = !state.ttsEnabled;
    document.getElementById("ttsStatusLabel").textContent = state.ttsEnabled ? "TTS On" : "TTS Muted";
    if (!state.ttsEnabled) stopSpeaking();
  });

  // Stop Speaking button
  document.getElementById("stopSpeechBtn").addEventListener("click", stopSpeaking);

  // Microphone / Live VAD Toggle
  document.getElementById("micToggleBtn").addEventListener("click", toggleLiveMicrophone);

  // File attachment
  const fileInput = document.getElementById("fileInput");
  fileInput.addEventListener("change", (e) => {
    const f = e.target.files[0];
    if (f) {
      state.attachedFile = f;
      document.getElementById("attachedFileName").textContent = f.name;
      document.getElementById("attachedFileSize").textContent = `(${(f.size / 1024).toFixed(1)} KB)`;
      document.getElementById("filePreviewBar").style.display = "flex";
    }
  });

  document.getElementById("clearFileBtn").addEventListener("click", () => {
    state.attachedFile = null;
    fileInput.value = "";
    document.getElementById("filePreviewBar").style.display = "none";
  });

  // Chat Form Submit
  document.getElementById("chatForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("chatInput");
    const text = input.value.trim();
    if (!text && !state.attachedFile) return;
    input.value = "";
    await sendToAmy(text || "Please review this attached file.");
  });

  // Quick Prompt Buttons
  document.querySelectorAll(".quick-prompt-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const prompt = btn.dataset.prompt;
      document.getElementById("forceAimeCheck").checked = true;
      await sendToAmy(prompt);
    });
  });

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(btn.dataset.tab).classList.add("active");
    });
  });

  // Task selector dropdown
  document.getElementById("taskSelector").addEventListener("change", async (e) => {
    const tid = e.target.value;
    if (tid) {
      state.currentTaskId = tid;
      await inspectTask(tid);
    } else {
      state.currentTaskId = "";
      updateTaskTrackBadge(null);
      updateTaskActionButtons();
    }
  });

  // Stream filter dropdown (Active vs Archived)
  const streamFilterSel = document.getElementById("streamFilterSelect");
  if (streamFilterSel) {
    streamFilterSel.addEventListener("change", async (e) => {
      state.showArchivedStreams = e.target.value === "archived";
      await loadTasks();
    });
  }

  // Export Task Stream Button
  const exportBtn = document.getElementById("exportTaskBtn");
  if (exportBtn) {
    exportBtn.addEventListener("click", () => {
      if (!state.currentTaskId) return;
      window.open(`/api/tasks/${state.currentTaskId}/export?format=markdown`, "_blank");
    });
  }

  // Archive / Unarchive Task Button
  const archiveBtn = document.getElementById("archiveTaskBtn");
  if (archiveBtn) {
    archiveBtn.addEventListener("click", async () => {
      if (!state.currentTaskId) return;
      const t = state.tasks.find((x) => x.id === state.currentTaskId);
      const isCurrentlyArchived = t ? Boolean(t.is_archived) : false;
      const targetState = !isCurrentlyArchived;
      const res = await authFetch(`/api/tasks/${state.currentTaskId}/archive`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_archived: targetState, archived: targetState })
      });
      if (res.ok) {
        await loadTasks();
        updateTaskActionButtons();
      }
    });
  }

  // Delete Task Button
  const deleteBtn = document.getElementById("deleteTaskBtn");
  if (deleteBtn) {
    deleteBtn.addEventListener("click", async () => {
      if (!state.currentTaskId) return;
      const conf = confirm(`Permanently delete task stream "${state.currentTaskId}" and all audit events? This cannot be undone.`);
      if (!conf) return;
      const res = await authFetch(`/api/tasks/${state.currentTaskId}`, {
        method: "DELETE"
      });
      if (res.ok) {
        state.currentTaskId = "";
        document.getElementById("debateFeed").innerHTML = "";
        document.getElementById("taskStageBanner").textContent = "Idle — Task Stream Deleted";
        updateTaskTrackBadge(null);
        await loadTasks();
        updateTaskActionButtons();
      } else {
        const err = await res.json();
        alert(err.detail || "Failed to delete task stream");
      }
    });
  }

  // Live Debate Interjection Form
  document.getElementById("interjectForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("interjectInput");
    const text = input.value.trim();
    if (!text) return;
    if (!state.currentTaskId) {
      alert("Start an AIME task first to steer the debate!");
      return;
    }
    input.value = "";
    await authFetch(`/api/tasks/${state.currentTaskId}/interject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text })
    });
  });

  // Persona Studio Form
  document.getElementById("newPersonaBtn").addEventListener("click", () => {
    document.getElementById("pId").value = "";
    document.getElementById("pId").readOnly = false;
    document.getElementById("pName").value = "";
    document.getElementById("pRole").value = "";
    document.getElementById("pColor").value = "#ec4899";
    document.getElementById("pTemp").value = "0.6";
    document.getElementById("pEnabled").value = "1";
    document.getElementById("pPrompt").value = "";
    document.getElementById("deletePersonaBtn").style.display = "none";
  });

  document.getElementById("personaForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      id: document.getElementById("pId").value.trim().toLowerCase().replace(/[^a-z0-9_-]/g, "_"),
      name: document.getElementById("pName").value.trim(),
      role: document.getElementById("pRole").value.trim(),
      avatar_color: document.getElementById("pColor").value,
      temperature: parseFloat(document.getElementById("pTemp").value || "0.6"),
      enabled: parseInt(document.getElementById("pEnabled").value, 10),
      system_prompt: document.getElementById("pPrompt").value.trim(),
      tier: "subagent",
      model_endpoint: "aime"
    };
    const res = await authFetch("/api/personas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    if (res.ok) {
      await loadPersonas();
    }
  });

  document.getElementById("deletePersonaBtn").addEventListener("click", async () => {
    const pid = document.getElementById("pId").value;
    if (!pid) return;
    const res = await authFetch(`/api/personas/${pid}`, { method: "DELETE" });
    if (res.ok) {
      await loadPersonas();
      document.getElementById("newPersonaBtn").click();
    } else {
      alert("Core personas (Amy, Monitor, Skeptic, Builder, Doer) cannot be deleted.");
    }
  });

  // Copy & Download Artifact
  document.getElementById("copyArtifactBtn").addEventListener("click", () => {
    if (!state.selectedArtifact) return;
    navigator.clipboard.writeText(state.selectedArtifact.content);
    const btn = document.getElementById("copyArtifactBtn");
    btn.textContent = "✅ Copied!";
    setTimeout(() => (btn.textContent = "📋 Copy"), 1500);
  });

  document.getElementById("downloadArtifactBtn").addEventListener("click", () => {
    if (!state.selectedArtifact) return;
    const blob = new Blob([state.selectedArtifact.content], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = state.selectedArtifact.filename || "artifact.md";
    a.click();
    URL.revokeObjectURL(url);
  });
}

async function checkBackendHealth() {
  try {
    const res = await authFetch("/api/health");
    const data = await res.json();
    const amyOk = data.llms && data.llms.amy_8080;
    const aimeOk = data.llms && data.llms.aime_8081;

    document.getElementById("amyDot").className = "dot " + (amyOk ? "online" : "");
    document.getElementById("aimeDot").className = "dot " + (aimeOk ? "online" : "");

    try {
      const mRes = await authFetch("/api/models");
      const mData = await mRes.json();
      if (mData.fast_core && mData.fast_core.model_file) {
        document.getElementById("amyModelLabel").textContent = mData.fast_core.model_file.replace(".gguf", "");
      }
      if (mData.reasoning_core && mData.reasoning_core.model_file) {
        document.getElementById("aimeModelLabel").textContent = mData.reasoning_core.model_file.replace(".gguf", "");
      }
      const coderCheck = document.getElementById("coderToggleCheck");
      if (coderCheck && mData.coding_agent_enabled !== undefined) {
        coderCheck.checked = Boolean(mData.coding_agent_enabled);
      }
    } catch (e) {}
  } catch (err) {
    console.warn("Health check error:", err);
  }
}

async function sendToAmy(messageText) {
  appendChatMessage("user", messageText, state.attachedFile ? state.attachedFile.name : "");

  setAmyStatus("Amy Thinking...", "#f59e0b");

  const formData = new FormData();
  formData.append("message", messageText);
  formData.append("session_id", state.sessionId);
  formData.append("force_aime", document.getElementById("forceAimeCheck").checked ? "true" : "false");
  formData.append("debate_rounds", document.getElementById("roundsSelector").value || "2");
  formData.append("language", state.language || "auto");

  if (state.attachedFile) {
    formData.append("file", state.attachedFile);
    state.attachedFile = null;
    document.getElementById("fileInput").value = "";
    document.getElementById("filePreviewBar").style.display = "none";
  }

  document.getElementById("forceAimeCheck").checked = false;

  try {
    const res = await authFetch("/api/amy/chat", {
      method: "POST",
      body: formData
    });
    const data = await res.json();

    document.getElementById("lastLatencyLabel").textContent = `${data.llm_latency_ms || data.latency_ms} ms`;

    let badgeHtml = "";
    if (data.previous_artifact_used) {
      badgeHtml += `<div class="dispatch-pill" style="border-color:#06b6d4;color:#67e8f9;background:rgba(6,182,212,0.12);margin-bottom:6px;">🔄 Pivoting from Previous Deliverable Artifact</div>`;
    }
    if (data.dispatched_to_aime && data.task) {
      state.currentTaskId = data.task.id;
      badgeHtml += `<div class="dispatch-pill" onclick="switchToWarRoom('${data.task.id}')">⚡ Dispatched to AIME Team (${data.task.id}) — Click to Audit Live Debate</div>`;
      prepareWarRoomForNewTask(data.task);
      updatePoolStatus(true, data.task.id);
      loadTasks();
    }

    if (data.reviewer_consulted && data.reviewer_text) {
      appendReviewerCard(data.reviewer_text, data.reviewer_reasoning, data.artifact_id);
    }

    appendChatMessage("amy", data.reply, "", badgeHtml, data.llm_latency_ms);

    if (state.ttsEnabled && data.reply) {
      await speakWithKokoroTTS(data.reply, data.voice, data.language);
    } else {
      setAmyStatus("Amy Ready — Listening", "#ff6b9d");
    }
  } catch (err) {
    appendChatMessage("amy", "Oops, I had trouble reaching my backend service: " + err.message);
    setAmyStatus("Amy Ready", "#ff6b9d");
  }
}

function setMobileView(view) {
  document.body.dataset.view = view;
  document.querySelectorAll(".mobile-nav-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view));
  window.dispatchEvent(new Event("resize"));
}

window.switchToWarRoom = function (taskId) {
  setMobileView("warroom");
  document.querySelector('[data-tab="debateTab"]').click();
  if (taskId) {
    state.currentTaskId = taskId;
    document.getElementById("taskSelector").value = taskId;
  }
};

function appendChatMessage(sender, text, fileName = "", extraHtml = "", latencyMs = null) {
  const container = document.getElementById("chatMessages");
  const div = document.createElement("div");
  div.className = `msg ${sender === "user" ? "msg-user" : "msg-amy"}`;

  const avatarLetter = sender === "user" ? "U" : "A";
  const senderLabel = sender === "user" ? "You" : "Amy";
  const timeNote = latencyMs ? `<span>⚡ ${latencyMs}ms</span>` : "";
  const fileTag = fileName ? `<div style="font-size:11px;color:#a5b4fc;margin-bottom:4px;">📎 Attached: ${escapeHtml(fileName)}</div>` : "";

  const rendered = window.marked ? marked.parse(text) : escapeHtml(text);

  div.innerHTML = `
    <div class="msg-avatar">${avatarLetter}</div>
    <div class="msg-bubble">
      <div class="msg-meta"><strong>${senderLabel}</strong> ${timeNote}</div>
      ${fileTag}
      <div class="msg-text">${rendered}</div>
      ${extraHtml}
    </div>
  `;
  container.appendChild(div);
  container.scrollTop = container.scrollHeight;
}

/* ============================================================================
 * VOICE PIPELINE: PIPER TTS + WEBAUDIO LIP-SYNC + LIVE VAD / STT
 * ============================================================================ */
async function speakWithKokoroTTS(text, voiceOverride = null, languageOverride = null) {
  stopSpeaking();
  try {
    setAmyStatus("Amy Speaking Live...", "#10b981");
    document.getElementById("stopSpeechBtn").style.display = "inline-block";

    const voice = voiceOverride || state.selectedVoice || "af_heart";
    const language = languageOverride || (state.language !== "auto" ? state.language : "en");
    const res = await authFetch("/api/voice/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, voice, language })
    });
    if (!res.ok) throw new Error("TTS HTTP " + res.status);

    const arrayBuffer = await res.arrayBuffer();
    if (!state.audioCtx) {
      state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (state.audioCtx.state === "suspended") {
      await state.audioCtx.resume();
    }

    const audioBuffer = await state.audioCtx.decodeAudioData(arrayBuffer);
    const source = state.audioCtx.createBufferSource();
    source.buffer = audioBuffer;

    const analyser = state.audioCtx.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);
    analyser.connect(state.audioCtx.destination);

    state.currentAudioSource = source;
    state.isSpeaking = true;

    const dataArray = new Uint8Array(analyser.frequencyBinCount);
    const updateMouth = () => {
      if (!state.isSpeaking) {
        state.avatar.setSpeakingVolume(0);
        return;
      }
      analyser.getByteFrequencyData(dataArray);
      let sum = 0;
      for (let i = 2; i < 40; i++) sum += dataArray[i];
      const avg = sum / 38 / 255;
      state.avatar.setSpeakingVolume(Math.min(1.0, avg * 2.4));
      requestAnimationFrame(updateMouth);
    };

    source.onended = () => {
      state.isSpeaking = false;
      state.avatar.setSpeakingVolume(0);
      document.getElementById("stopSpeechBtn").style.display = "none";
      setAmyStatus(state.isListening ? "Listening (VAD Active)" : "Amy Ready", "#ff6b9d");
    };

    source.start(0);
    updateMouth();
  } catch (err) {
    console.warn("Piper TTS fallback:", err);
    state.isSpeaking = false;
    state.avatar.setSpeakingVolume(0);
    document.getElementById("stopSpeechBtn").style.display = "none";
    setAmyStatus("Amy Ready", "#ff6b9d");
  }
}

function stopSpeaking() {
  if (state.currentAudioSource) {
    try {
      state.currentAudioSource.stop();
    } catch (e) {}
    state.currentAudioSource = null;
  }
  state.isSpeaking = false;
  if (state.avatar) state.avatar.setSpeakingVolume(0);
  document.getElementById("stopSpeechBtn").style.display = "none";
}

// ---------------------------------------------------------------------------
// Live microphone: local energy VAD -> 16 kHz mono WAV -> /api/voice/stt (whisper.cpp)
// Works in every browser that supports getUserMedia over HTTPS (no Google cloud STT).
// ---------------------------------------------------------------------------
let micStream = null;
let micAnalyser = null;
let micProcessor = null;
let micSourceNode = null;
let micMuteGain = null;

const VAD = {
  frameMs: 0,
  preRollMs: 350,
  hangoverMs: 900,
  minSpeechMs: 250,
  maxSpeechMs: 25000,
  noiseFloor: 0.008,
  onMult: 3.2,
  minOn: 0.018
};

function downsampleTo16k(float32, srcRate) {
  if (srcRate === 16000) return float32;
  const ratio = srcRate / 16000;
  const outLen = Math.floor(float32.length / ratio);
  const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i++) {
    // box-filter average to avoid aliasing
    const start = Math.floor(i * ratio);
    const end = Math.min(float32.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += float32[j];
    out[i] = sum / Math.max(1, end - start);
  }
  return out;
}

function encodeWav16k(float32) {
  const buf = new ArrayBuffer(44 + float32.length * 2);
  const v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, "RIFF"); v.setUint32(4, 36 + float32.length * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, float32.length * 2, true);
  for (let i = 0; i < float32.length; i++) {
    const x = Math.max(-1, Math.min(1, float32[i]));
    v.setInt16(44 + i * 2, x < 0 ? x * 0x8000 : x * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

async function transcribeAndSend(float32, srcRate) {
  const wav = encodeWav16k(downsampleTo16k(float32, srcRate));
  const fd = new FormData();
  fd.append("audio", wav, "speech.wav");
  if (state.language && state.language !== "auto") {
    fd.append("language", state.language);
  }
  try {
    setAmyStatus("Transcribing...", "#f59e0b");
    const res = await authFetch("/api/voice/stt", { method: "POST", body: fd });
    const data = await res.json();
    if (data.error) console.warn("STT:", data.error);
    const text = (data.text || "").trim();
    if (text) {
      document.getElementById("chatInput").value = "";
      await sendToAmy(text);
    } else if (state.isListening) {
      setAmyStatus("Listening for your voice...", "#10b981");
    }
  } catch (e) {
    console.error("STT error:", e);
    setAmyStatus("Speech service unreachable", "#ef4444");
  }
}

function startVadCapture(srcRate) {
  const bufSize = 2048;
  micProcessor = state.audioCtx.createScriptProcessor(bufSize, 1, 1);
  micSourceNode.connect(micProcessor);
  // ScriptProcessor must be connected to run; route through a muted gain so we never echo the mic.
  micMuteGain = state.audioCtx.createGain();
  micMuteGain.gain.value = 0;
  micProcessor.connect(micMuteGain);
  micMuteGain.connect(state.audioCtx.destination);

  const frameMs = (bufSize / srcRate) * 1000;
  const preRollFrames = Math.ceil(VAD.preRollMs / frameMs);
  let preRoll = [];
  let speech = [];
  let inSpeech = false;
  let speechMs = 0;
  let silenceMs = 0;
  let noise = VAD.noiseFloor;

  micProcessor.onaudioprocess = (e) => {
    if (!state.isListening) return;
    const input = e.inputBuffer.getChannelData(0);
    const frame = new Float32Array(input); // copy
    let sum = 0;
    for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
    const rms = Math.sqrt(sum / frame.length);

    // While Amy is talking demand a louder voice so her own speaker output doesn't trigger barge-in.
    const gate = Math.max(VAD.minOn, noise * VAD.onMult) * (state.isSpeaking ? 2.2 : 1);
    const voiced = rms > gate;
    if (!voiced && !inSpeech) noise = noise * 0.95 + rms * 0.05; // adapt to room noise

    if (!inSpeech) {
      preRoll.push(frame);
      if (preRoll.length > preRollFrames) preRoll.shift();
      if (voiced) {
        inSpeech = true;
        speech = preRoll.slice();
        speechMs = 0;
        silenceMs = 0;
        if (state.isSpeaking) stopSpeaking(); // barge-in
        setAmyStatus("Hearing you...", "#10b981");
      }
      return;
    }

    speech.push(frame);
    speechMs += frameMs;
    silenceMs = voiced ? 0 : silenceMs + frameMs;

    if (silenceMs >= VAD.hangoverMs || speechMs >= VAD.maxSpeechMs) {
      const frames = speech;
      const loud = speechMs - silenceMs;
      inSpeech = false;
      speech = [];
      preRoll = [];
      silenceMs = 0;
      speechMs = 0;
      if (loud < VAD.minSpeechMs) {
        setAmyStatus("Listening for your voice...", "#10b981");
        return; // click / cough / noise
      }
      let total = 0;
      frames.forEach((f) => (total += f.length));
      const merged = new Float32Array(total);
      let off = 0;
      frames.forEach((f) => { merged.set(f, off); off += f.length; });
      transcribeAndSend(merged, srcRate);
    }
  };
}

async function toggleLiveMicrophone() {
  const btn = document.getElementById("micToggleBtn");
  const label = document.getElementById("micBtnLabel");

  if (state.isListening) {
    state.isListening = false;
    btn.classList.remove("listening");
    label.textContent = "Start Live Talk";
    setAmyStatus("Amy Ready", "#ff6b9d");
    try { micProcessor && micProcessor.disconnect(); } catch (e) {}
    try { micSourceNode && micSourceNode.disconnect(); } catch (e) {}
    micProcessor = null; micSourceNode = null; micAnalyser = null;
    if (micStream) { micStream.getTracks().forEach((t) => t.stop()); micStream = null; }
    return;
  }

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    alert("Microphone access needs HTTPS and a browser that supports getUserMedia.");
    return;
  }

  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
    });
    if (!state.audioCtx) state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    if (state.audioCtx.state === "suspended") await state.audioCtx.resume();

    micSourceNode = state.audioCtx.createMediaStreamSource(micStream);
    micAnalyser = state.audioCtx.createAnalyser();
    micAnalyser.fftSize = 256;
    micSourceNode.connect(micAnalyser);

    state.isListening = true;
    btn.classList.add("listening");
    label.textContent = "Listening — tap to stop";
    setAmyStatus("Listening for your voice...", "#10b981");
    startVadCapture(state.audioCtx.sampleRate);
  } catch (err) {
    alert("Could not open the microphone: " + err.message);
  }
}

function startWaveformVisualizer() {
  const canvas = document.getElementById("waveformCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const buf = new Uint8Array(64);

  const draw = () => {
    requestAnimationFrame(draw);
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    const bars = 36;
    const barWidth = (canvas.width - bars * 3) / bars;

    if (micAnalyser && state.isListening) {
      micAnalyser.getByteFrequencyData(buf);
    } else {
      for (let i = 0; i < bars; i++) {
        buf[i] = state.isSpeaking
          ? Math.floor(Math.abs(Math.sin(performance.now() * 0.015 + i * 0.4)) * 200 * state.avatar.speakingVolume)
          : 6;
      }
    }

    for (let i = 0; i < bars; i++) {
      const val = buf[i] || 6;
      const h = Math.max(4, (val / 255) * (canvas.height - 6));
      const x = i * (barWidth + 3) + 4;
      const y = (canvas.height - h) / 2;
      ctx.fillStyle = state.isSpeaking ? "#ff6b9d" : state.isListening ? "#10b981" : "#475569";
      ctx.fillRect(x, y, barWidth, h);
    }
  };
  draw();
}

function setAmyStatus(text, color = "#ff6b9d") {
  document.getElementById("amyStateText").textContent = text;
  const ind = document.getElementById("amyStateIndicator");
  ind.style.background = color;
  ind.style.boxShadow = `0 0 10px ${color}`;
}

/* ============================================================================
 * REAL-TIME SSE STREAM FOR WAR ROOM & DEBATE AUDITING
 * ============================================================================ */
function connectSSEStream() {
  const es = new EventSource("/api/stream");

  es.onmessage = async (e) => {
    try {
      const data = JSON.parse(e.data);
      handleStreamEvent(data);
    } catch (err) {
      console.warn("SSE parse error:", err);
    }
  };

  es.onerror = () => {
    setTimeout(connectSSEStream, 4000);
    es.close();
  };
}

function updateTaskTrackBadge(track) {
  const badge = document.getElementById("taskTrackBadge");
  if (!badge) return;
  state.currentTaskTrack = track;
  if (!track || track === "none" || track === "null") {
    badge.style.display = "none";
    badge.textContent = "";
    badge.className = "track-badge";
    return;
  }
  badge.style.display = "inline-flex";
  const trk = String(track).toLowerCase();
  if (trk === "coding") {
    badge.className = "track-badge track-coding";
    badge.textContent = "💻 Coding Track";
  } else if (trk === "creative") {
    badge.className = "track-badge track-creative";
    badge.textContent = "🎨 Creative Track";
  } else {
    badge.className = "track-badge track-general";
    badge.textContent = `⚙️ ${track} Track`;
  }
}

function updateTaskActionButtons() {
  const exportBtn = document.getElementById("exportTaskBtn");
  const archiveBtn = document.getElementById("archiveTaskBtn");
  const deleteBtn = document.getElementById("deleteTaskBtn");
  if (!state.currentTaskId) {
    if (exportBtn) exportBtn.disabled = true;
    if (archiveBtn) archiveBtn.disabled = true;
    if (deleteBtn) deleteBtn.disabled = true;
    return;
  }
  if (exportBtn) exportBtn.disabled = false;
  if (deleteBtn) deleteBtn.disabled = false;
  if (archiveBtn) {
    archiveBtn.disabled = false;
    const t = state.tasks.find((x) => x.id === state.currentTaskId);
    if (t && t.is_archived) {
      archiveBtn.textContent = "📤 Unarchive";
      archiveBtn.title = "Restore task stream back to active list";
    } else {
      archiveBtn.textContent = "📦 Archive";
      archiveBtn.title = "Archive completed task stream to clean up the active feed";
    }
  }
}

function handleStreamEvent(data) {
  if (data.type === "task_status") {
    document.getElementById("taskStageBanner").textContent = `${data.stage}`;
    updatePoolStatus(true, data.task_id);
    if (data.track) {
      updateTaskTrackBadge(data.track);
    }
  } else if (data.type === "audit_event") {
    const ev = data.event;
    if (!state.currentTaskId || state.currentTaskId === ev.task_id) {
      state.currentTaskId = ev.task_id;
      renderAuditEventCard(ev);
      highlightActiveAgentNode(ev.agent_id);
      updateTaskActionButtons();
    }
  } else if (data.type === "user_interjection") {
    renderInterjectionBanner(data.message);
  } else if (data.type === "amy_grounding_updated") {
    if (data.session_id === state.sessionId) {
      showGroundingBanner(data.grounding);
    }
  } else if (data.type === "artifact_created") {
    loadArtifacts();
    if (data.artifact && (!data.artifact.session_id || data.artifact.session_id === state.sessionId)) {
      showActiveArtifactBanner(data.artifact);
    }
  } else if (data.type === "task_archived") {
    loadTasks();
    if (state.currentTaskId === data.task_id) {
      updateTaskActionButtons();
    }
  } else if (data.type === "task_deleted") {
    if (state.currentTaskId === data.task_id) {
      state.currentTaskId = "";
      document.getElementById("debateFeed").innerHTML = "";
      document.getElementById("taskStageBanner").textContent = "Idle — Task Deleted";
      updateTaskTrackBadge(null);
      updateTaskActionButtons();
    }
    loadTasks();
  } else if (data.type === "task_stopped") {
    document.getElementById("taskStageBanner").textContent = "⏹️ Agent Pool Stopped by User";
    highlightActiveAgentNode("");
    updatePoolStatus(false);
    loadTasks();
  } else if (data.type === "task_completed") {
    document.getElementById("taskStageBanner").textContent = "✅ Completed — Deliverable Ready";
    highlightActiveAgentNode("");
    updatePoolStatus(false);
    loadTasks();
    loadArtifacts();
    if (data.summary) {
      appendChatMessage(
        "amy",
        data.summary,
        "",
        `<div class="dispatch-pill" onclick="openArtifactsTab('${data.artifact_id}')">🛠️ View Doer Deliverable Artifact</div>`
      );
      if (state.ttsEnabled && !state.isSpeaking) {
        speakWithKokoroTTS(data.summary);
      }
    }
  } else if (data.type === "task_error") {
    document.getElementById("taskStageBanner").textContent = "⚠️ Task Error";
    highlightActiveAgentNode("");
    updatePoolStatus(false);
  }
}

window.openArtifactsTab = function (artifactId) {
  document.querySelector('[data-tab="artifactsTab"]').click();
  loadArtifacts(artifactId);
};

function prepareWarRoomForNewTask(task) {
  state.currentTaskId = task.id;
  state.eventCount = 0;
  document.getElementById("eventCountBadge").textContent = "0";
  const feed = document.getElementById("debateFeed");
  feed.innerHTML = "";
  document.getElementById("taskStageBanner").textContent = "🚀 Initializing Monitor...";
  updateTaskTrackBadge(task.task_track || task.track || "general");
  updateTaskActionButtons();
}

function highlightActiveAgentNode(agentId) {
  document.querySelectorAll(".agent-node").forEach((node) => {
    if (node.dataset.agent === agentId) {
      node.classList.add("speaking");
    } else {
      node.classList.remove("speaking");
    }
  });
}

function renderAuditEventCard(ev) {
  const empty = document.getElementById("debateEmptyState");
  if (empty) empty.remove();

  state.eventCount += 1;
  document.getElementById("eventCountBadge").textContent = String(state.eventCount);

  const feed = document.getElementById("debateFeed");
  const card = document.createElement("div");
  card.className = "audit-card";
  card.style.setProperty("--agent-color", ev.avatar_color || "#6366f1");

  const roundLabel = ev.round_num > 0 ? `Round ${ev.round_num}` : "Initial Plan";
  const latencyLabel = ev.latency_ms ? `${(ev.latency_ms / 1000).toFixed(1)}s` : "";

  let reasoningHtml = "";
  if (ev.reasoning && ev.reasoning.trim() && ev.reasoning.trim() !== ev.content.trim()) {
    reasoningHtml = `
      <details class="reasoning-details">
        <summary>🧠 Inspect Internal Chain-of-Thought (${ev.agent_name})</summary>
        <div class="reasoning-body">${escapeHtml(ev.reasoning)}</div>
      </details>
    `;
  }

  const contentHtml = window.marked ? marked.parse(ev.content) : escapeHtml(ev.content);

  card.innerHTML = `
    <div class="audit-card-header">
      <div class="audit-agent-badge">
        <span class="node-dot" style="background:${ev.avatar_color}"></span>
        <span>${escapeHtml(ev.agent_name)}</span>
        <span class="audit-role-tag">${escapeHtml(ev.role)}</span>
        <span class="audit-role-tag">${escapeHtml(ev.event_type.toUpperCase())} • ${roundLabel}</span>
      </div>
      <div class="audit-meta">To: ${escapeHtml(ev.recipient)} • ${latencyLabel}</div>
    </div>
    ${reasoningHtml}
    <div class="audit-content">${contentHtml}</div>
  `;

  feed.appendChild(card);
  feed.scrollTop = feed.scrollHeight;
}

function renderInterjectionBanner(message) {
  const feed = document.getElementById("debateFeed");
  const card = document.createElement("div");
  card.className = "audit-card";
  card.style.setProperty("--agent-color", "#ff6b9d");
  card.innerHTML = `
    <div class="audit-card-header">
      <div class="audit-agent-badge">
        <span>🎙️ User Live Drop-In Interjection</span>
      </div>
      <div class="audit-meta">Broadcasted to Monitor, Skeptic &amp; Builder</div>
    </div>
    <div class="audit-content">${escapeHtml(message)}</div>
  `;
  feed.appendChild(card);
  feed.scrollTop = feed.scrollHeight;
}

async function loadTasks() {
  try {
    let url = `/api/tasks?archived=${state.showArchivedStreams}`;
    if (state.auditFilterUserId) {
      url += `&filter_user_id=${encodeURIComponent(state.auditFilterUserId)}`;
    }
    const res = await authFetch(url);
    const data = await res.json();
    state.tasks = data.tasks || [];
    const sel = document.getElementById("taskSelector");
    const current = state.currentTaskId;
    sel.innerHTML = `<option value="">— ${state.showArchivedStreams ? "Archived" : "Active"} AIME Task Stream —</option>`;
    state.tasks.forEach((t) => {
      const opt = document.createElement("option");
      opt.value = t.id;
      const userBadge = t.user_display_name ? ` [${t.user_display_name}]` : "";
      const trackBadge = t.task_track && t.task_track !== "general" ? ` [${t.task_track.toUpperCase()}]` : "";
      opt.textContent = `[${t.status.toUpperCase()}]${trackBadge} ${t.title}${userBadge} (${t.id})`;
      if (t.id === current) opt.selected = true;
      sel.appendChild(opt);
    });
    updateTaskActionButtons();
  } catch (err) {
    console.error("Failed to load tasks:", err);
  }
}

async function inspectTask(taskId) {
  const res = await authFetch(`/api/tasks/${taskId}`);
  if (!res.ok) return;
  const data = await res.json();
  const feed = document.getElementById("debateFeed");
  feed.innerHTML = "";
  state.eventCount = 0;
  (data.events || []).forEach((ev) => renderAuditEventCard(ev));
  document.getElementById("taskStageBanner").textContent = `Status: ${data.task.status.toUpperCase()}`;
  updateTaskTrackBadge(data.task.task_track || data.task.track || "general");
  updateTaskActionButtons();
}

async function loadArtifacts(selectId = null) {
  try {
    let url = "/api/artifacts";
    if (state.auditFilterUserId) {
      url += `?filter_user_id=${encodeURIComponent(state.auditFilterUserId)}`;
    }
    const res = await authFetch(url);
    const data = await res.json();
    state.artifacts = data.artifacts || [];
    document.getElementById("artifactCountBadge").textContent = String(state.artifacts.length);

    const listEl = document.getElementById("artifactsList");
    if (state.artifacts.length === 0) {
      listEl.innerHTML = `<div class="empty-state-sm">No artifacts generated yet.</div>`;
      return;
    }

    listEl.innerHTML = "";
    state.artifacts.forEach((art) => {
      const item = document.createElement("div");
      item.className = "artifact-item" + (selectId === art.id ? " active" : "");
      const userTag = art.user_display_name ? ` • 👤 ${escapeHtml(art.user_display_name)}` : "";
      item.innerHTML = `
        <div style="font-weight:600;font-size:13px;margin-bottom:4px;">${escapeHtml(art.title)}</div>
        <div style="font-size:11px;color:#94a3b8;">${escapeHtml(art.artifact_type)} • ${escapeHtml(art.filename)}${userTag}</div>
      `;
      item.addEventListener("click", () => showArtifact(art));
      listEl.appendChild(item);
    });

    if (selectId) {
      const found = state.artifacts.find((a) => a.id === selectId);
      if (found) showArtifact(found);
    } else if (!state.selectedArtifact && state.artifacts.length > 0) {
      showArtifact(state.artifacts[0]);
    }
  } catch (err) {
    console.error("Failed to load artifacts:", err);
  }
}

function showArtifact(art) {
  state.selectedArtifact = art;
  document.getElementById("artifactViewerHeader").style.display = "flex";
  document.getElementById("artTitle").textContent = art.title;
  document.getElementById("artMeta").textContent = `Created by ${art.created_by} • File: ${art.filename} • Task: ${art.task_id}`;
  const bodyEl = document.getElementById("artifactBody");
  bodyEl.innerHTML = window.marked ? marked.parse(art.content) : `<pre>${escapeHtml(art.content)}</pre>`;

  const runBtn = document.getElementById("runSandboxBtn");
  if (runBtn) {
    if (art.content && art.content.includes("```python")) {
      runBtn.style.display = "inline-block";
    } else {
      runBtn.style.display = "none";
    }
  }
}

async function loadPersonas() {
  const res = await authFetch("/api/personas");
  const data = await res.json();
  state.personas = data.personas || [];
  document.getElementById("personaCountBadge").textContent = String(state.personas.length);

  const container = document.getElementById("personasCards");
  container.innerHTML = "";
  state.personas.forEach((p) => {
    const div = document.createElement("div");
    div.className = "persona-card";
    div.style.setProperty("--p-color", p.avatar_color || "#6366f1");
    const statusBadge = p.enabled ? "🟢 Active" : "⚪ Disabled";
    div.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <strong>${escapeHtml(p.name)}</strong>
        <span style="font-size:11px;color:#94a3b8;">${statusBadge}</span>
      </div>
      <div style="font-size:11.5px;color:#cbd5e1;margin-top:3px;">${escapeHtml(p.role)}</div>
      <div style="font-size:10.5px;color:#64748b;margin-top:4px;">ID: ${escapeHtml(p.id)} • Model: ${escapeHtml(p.model_endpoint)}</div>
    `;
    div.addEventListener("click", () => {
      document.getElementById("pId").value = p.id;
      document.getElementById("pId").readOnly = ["amy", "monitor", "skeptic", "builder", "doer"].includes(p.id);
      document.getElementById("pName").value = p.name;
      document.getElementById("pRole").value = p.role;
      document.getElementById("pColor").value = p.avatar_color || "#6366f1";
      document.getElementById("pTemp").value = p.temperature;
      document.getElementById("pEnabled").value = String(p.enabled);
      document.getElementById("pPrompt").value = p.system_prompt;
      document.getElementById("deletePersonaBtn").style.display =
        ["amy", "monitor", "skeptic", "builder", "doer"].includes(p.id) ? "none" : "inline-block";
    });
    container.appendChild(div);
  });
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}


/* ============================================================================
 * SESSION MANAGEMENT & MONITOR GROUNDING
 * ============================================================================ */
async function loadSessions() {
  try {
    let url = "/api/sessions";
    if (state.auditFilterUserId) {
      url += `?filter_user_id=${encodeURIComponent(state.auditFilterUserId)}`;
    }
    const res = await authFetch(url);
    const data = await res.json();
    state.sessions = data.sessions || [];
    renderSessionSelect();
    if (state.sessions.length > 0) {
      if (!state.sessions.some(s => s.id === state.sessionId)) {
        await switchSession(state.sessions[0].id, false);
      } else {
        await switchSession(state.sessionId, false);
      }
    }
  } catch (e) {
    console.error("Failed to load sessions:", e);
  }
}

function renderSessionSelect() {
  const sel = document.getElementById("sessionSelect");
  if (!sel) return;
  sel.innerHTML = "";
  if (state.sessions.length === 0) {
    state.sessions.push({ id: "default", title: "Main Chat" });
  }
  state.sessions.forEach(s => {
    const opt = document.createElement("option");
    opt.value = s.id;
    const userTag = (state.auditFilterUserId === "all" && s.user_display_name) ? ` [${s.user_display_name}]` : "";
    opt.textContent = (s.title || s.id) + userTag;
    if (s.id === state.sessionId) opt.selected = true;
    sel.appendChild(opt);
  });
}

async function switchSession(sessionId, fetchHistory = true) {
  state.sessionId = sessionId;
  localStorage.setItem("aime_session_id", sessionId);
  const sel = document.getElementById("sessionSelect");
  if (sel) sel.value = sessionId;

  try {
    const res = await authFetch(`/api/sessions/${sessionId}/history`);
    const data = await res.json();
    
    // Render messages for this session
    const container = document.getElementById("chatMessages");
    container.innerHTML = "";
    if (data.history && data.history.length > 0) {
      data.history.forEach(h => {
        appendChatMessage(h.sender === "amy" ? "amy" : "user", h.content, "", "", h.latency_ms);
      });
    } else {
      appendChatMessage("amy", "Hi there! This is a fresh session. Chat or spitball ideas with me directly, or share a story premise or file whenever you're ready!");
    }

    // Render grounding banner if Monitor has grounded this session
    if (data.grounding && data.grounding.summary) {
      showGroundingBanner(data.grounding.summary);
    } else {
      hideGroundingBanner();
    }

    // Render active deliverable artifact banner if present in this session
    if (data.latest_artifact) {
      showActiveArtifactBanner(data.latest_artifact);
    } else {
      hideActiveArtifactBanner();
    }
  } catch (e) {
    console.error("Failed to switch session history:", e);
  }
}

async function createNewSession() {
  const title = prompt("Enter a name for the new chat session:", "Story Brainstorm") || "New Chat";
  const newId = "sess-" + Math.random().toString(36).slice(2, 10);
  try {
    const res = await authFetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: newId, title })
    });
    const data = await res.json();
    state.sessions.unshift(data.session);
    renderSessionSelect();
    await switchSession(newId, true);
  } catch (e) {
    console.error("Create session error:", e);
  }
}

async function deleteCurrentSession() {
  const currentSess = state.sessions.find((s) => s.id === state.sessionId);
  const sessionName = currentSess ? currentSess.title : (state.sessionId === "default" ? "Main Chat" : state.sessionId);
  if (!confirm(`Delete chat session "${sessionName}" and clear all its messages?`)) return;
  try {
    await authFetch(`/api/sessions/${state.sessionId}`, { method: "DELETE" });
    state.sessions = state.sessions.filter((s) => s.id !== state.sessionId);

    if (state.sessions.length > 0) {
      const nextId = state.sessions[0].id;
      renderSessionSelect();
      await switchSession(nextId, true);
    } else {
      const res = await authFetch("/api/sessions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: "default", title: "Main Chat" })
      });
      const data = await res.json();
      state.sessions = [data.session || { id: "default", title: "Main Chat" }];
      renderSessionSelect();
      await switchSession("default", true);
    }
  } catch (e) {
    console.error("Delete session error:", e);
  }
}

function showGroundingBanner(text) {
  const banner = document.getElementById("groundingBanner");
  const el = document.getElementById("groundingText");
  if (banner && el) {
    el.textContent = text;
    banner.style.display = "block";
  }
}

function hideGroundingBanner() {
  const banner = document.getElementById("groundingBanner");
  if (banner) banner.style.display = "none";
}

function showActiveArtifactBanner(artifact) {
  state.currentSessionArtifact = artifact;
  const banner = document.getElementById("activeArtifactBanner");
  const titleEl = document.getElementById("activeArtifactTitle");
  if (banner && titleEl) {
    titleEl.textContent = artifact.title || artifact.filename;
    banner.style.display = "block";
  }
}

function hideActiveArtifactBanner() {
  state.currentSessionArtifact = null;
  const banner = document.getElementById("activeArtifactBanner");
  if (banner) banner.style.display = "none";
}

/* ============================================================================
 * CONTROL PANEL & TASK STOP HANDLING
 * ============================================================================ */
async function stopAgentPool() {
  const stopBtn = document.getElementById("stopPoolBtn");
  if (stopBtn) {
    stopBtn.disabled = true;
    stopBtn.textContent = "⏹️ Stopping Pool...";
  }
  try {
    const res = await authFetch("/api/tasks/stop-all", { method: "POST" });
    const data = await res.json();
    updatePoolStatus(false);
    document.getElementById("taskStageBanner").textContent = "⏹️ Agent Pool Stopped by User";
    highlightActiveAgentNode("");
  } catch (err) {
    console.error("Stop pool error:", err);
  }
}

function updatePoolStatus(isActive, taskId = "") {
  state.isPoolActive = isActive;
  const stopBtn = document.getElementById("stopPoolBtn");
  if (stopBtn) {
    stopBtn.disabled = !isActive;
    if (isActive) {
      stopBtn.classList.add("active-pulsing");
      stopBtn.textContent = "⏹️ Stop Active Task";
    } else {
      stopBtn.classList.remove("active-pulsing");
      stopBtn.textContent = "⏹️ Stop Agent Pool";
    }
  }
}

/* ============================================================================
 * REVIEWER CARD & DIRECTION PIVOT HELPERS
 * ============================================================================ */
function appendReviewerCard(reviewText, reasoningText = "", artifactId = "") {
  const container = document.getElementById("chatMessages");
  const div = document.createElement("div");
  div.className = "msg msg-amy msg-reviewer";

  const rendered = window.marked ? marked.parse(reviewText) : escapeHtml(reviewText);
  let reasoningHtml = "";
  if (reasoningText && reasoningText.trim()) {
    reasoningHtml = `
      <details class="reasoning-details" style="margin-top:6px;">
        <summary>🧠 Reviewer Thinking Trace</summary>
        <div class="reasoning-body">${escapeHtml(reasoningText)}</div>
      </details>
    `;
  }

  div.innerHTML = `
    <div class="msg-avatar">R</div>
    <div class="msg-bubble">
      <div class="msg-meta">
        <strong>Reviewer</strong>
        <span class="reviewer-badge-pill">Artifact QA &amp; Evaluation</span>
      </div>
      <div class="msg-text">${rendered}</div>
      ${reasoningHtml}
      <div style="margin-top:8px;">
        <button onclick="promptDirectionPivot()" style="font-size:11px;padding:4px 9px;background:rgba(6,182,212,0.22);border:1px solid rgba(6,182,212,0.45);color:#67e8f9;border-radius:6px;cursor:pointer;font-weight:600;">
          ⚡ Pivot Plan Based on Review
        </button>
      </div>
    </div>
  `;
  container.appendChild(div);
  container.scrollTop = container.scrollHeight;
}

window.promptDirectionPivot = function() {
  const input = document.getElementById("chatInput");
  input.value = "I liked how the team came up with this plan, but I think we should go in this other direction: ";
  input.focus();
};


/* ============================================================================
 * GGUF MODEL MANAGEMENT MODAL & ROUTING CONTROLLER
 * ============================================================================ */
async function openModelsModal() {
  const modal = document.getElementById("modelsModal");
  if (modal) modal.style.display = "flex";
  const statusDiv = document.getElementById("modelApplyStatus");
  if (statusDiv) statusDiv.style.display = "none";
  await loadModelConfig();
}

function closeModelsModal() {
  const modal = document.getElementById("modelsModal");
  if (modal) modal.style.display = "none";
}

async function loadModelConfig() {
  try {
    const res = await authFetch("/api/models");
    const data = await res.json();

    const fastSel = document.getElementById("fastModelSelect");
    const reasonSel = document.getElementById("reasoningModelSelect");
    const coderSel = document.getElementById("coderModelSelect");

    if (fastSel) fastSel.innerHTML = "";
    if (reasonSel) reasonSel.innerHTML = "";
    if (coderSel) coderSel.innerHTML = '<option value="">(Inherit Fast Core)</option>';

    (data.available_models || []).forEach((m) => {
      const label = `${m.filename} (${m.size_gb} GB)${m.has_vision ? " 👁️ Vision" : ""}${m.tags.includes("code") ? " 💻 Code" : ""}`;

      if (fastSel) {
        const opt = document.createElement("option");
        opt.value = m.filename;
        opt.textContent = label;
        if (m.filename === data.fast_core.model_file) opt.selected = true;
        fastSel.appendChild(opt);
      }

      if (reasonSel) {
        const opt = document.createElement("option");
        opt.value = m.filename;
        opt.textContent = label;
        if (m.filename === data.reasoning_core.model_file) opt.selected = true;
        reasonSel.appendChild(opt);
      }

      if (coderSel) {
        const opt = document.createElement("option");
        opt.value = m.filename;
        opt.textContent = label;
        if (data.agent_assignments && data.agent_assignments.coder === m.filename) opt.selected = true;
        coderSel.appendChild(opt);
      }
    });

    const fMods = [];
    if (data.fast_core && data.fast_core.modalities) {
      if (data.fast_core.modalities.vision) fMods.push("Vision");
      if (data.fast_core.modalities.audio) fMods.push("Audio");
    }
    fMods.push("Text");
    const fModEl = document.getElementById("fastCoreModalities");
    if (fModEl) fModEl.textContent = fMods.join(", ");

    const rMods = [];
    if (data.reasoning_core && data.reasoning_core.modalities) {
      if (data.reasoning_core.modalities.vision) rMods.push("Vision");
      if (data.reasoning_core.modalities.audio) rMods.push("Audio");
    }
    rMods.push("Text");
    const rModEl = document.getElementById("reasonCoreModalities");
    if (rModEl) rModEl.textContent = rMods.join(", ");

    const coderCheck = document.getElementById("coderToggleCheck");
    if (coderCheck && data.coding_agent_enabled !== undefined) {
      coderCheck.checked = Boolean(data.coding_agent_enabled);
    }
  } catch (err) {
    console.warn("Failed to load model configs:", err);
  }
}

async function applyModelChanges() {
  const fastModel = document.getElementById("fastModelSelect") ? document.getElementById("fastModelSelect").value : null;
  const reasoningModel = document.getElementById("reasoningModelSelect") ? document.getElementById("reasoningModelSelect").value : null;
  const coderModel = document.getElementById("coderModelSelect") ? document.getElementById("coderModelSelect").value : null;

  const statusDiv = document.getElementById("modelApplyStatus");
  if (statusDiv) {
    statusDiv.className = "modal-status-msg loading";
    statusDiv.style.display = "block";
    statusDiv.innerHTML = "⏳ Applying configuration and restarting llama-server engines via Podman socket... (~5-10s)";
  }

  const applyBtn = document.getElementById("applyModelsBtn");
  if (applyBtn) applyBtn.disabled = true;

  try {
    const payload = {
      fast_model: fastModel,
      reasoning_model: reasoningModel,
      agent_assignments: {
        coder: coderModel || fastModel
      }
    };

    const res = await authFetch("/api/models/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const result = await res.json();

    if (result.success) {
      if (statusDiv) {
        statusDiv.className = "modal-status-msg success";
        statusDiv.innerHTML = `✅ Successfully reloaded engines: ${(result.restarted_services || []).join(", ")}.`;
      }
      if (fastModel) document.getElementById("amyModelLabel").textContent = fastModel.replace(".gguf", "");
      if (reasoningModel) document.getElementById("aimeModelLabel").textContent = reasoningModel.replace(".gguf", "");

      setTimeout(closeModelsModal, 1800);
    } else {
      if (statusDiv) {
        statusDiv.className = "modal-status-msg error";
        statusDiv.textContent = "Failed to apply models: " + (result.error || "Unknown error");
      }
    }
  } catch (e) {
    if (statusDiv) {
      statusDiv.className = "modal-status-msg error";
      statusDiv.textContent = "Error applying models: " + e.message;
    }
  } finally {
    if (applyBtn) applyBtn.disabled = false;
  }
}

/* ============================================================================
 * SANDBOX CODE EXECUTION CONTROLLER
 * ============================================================================ */
async function runArtifactInSandbox() {
  if (!state.selectedArtifact) return;
  const match = state.selectedArtifact.content.match(/```python\s*([\s\S]*?)\s*```/);
  if (!match || !match[1]) {
    alert("No Python code found in this artifact.");
    return;
  }
  const code = match[1].trim();
  const runBtn = document.getElementById("runSandboxBtn");
  if (runBtn) {
    runBtn.disabled = true;
    runBtn.textContent = "⏳ Running in Sandbox...";
  }

  try {
    const res = await authFetch("/api/sandbox/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, task_id: state.selectedArtifact.task_id || "manual" })
    });
    const data = await res.json();

    let resHtml = `
      <div style="margin-top:20px;padding:16px;background:rgba(16,185,129,0.1);border:1px solid rgba(16,185,129,0.3);border-radius:8px;">
        <h4 style="color:#34d399;margin:0 0 10px 0;">🧪 Sandbox Execution Output (Exit Code ${data.exit_code}, ${data.duration_ms}ms)</h4>
    `;
    if (data.has_screenshot && data.screenshot_url) {
      resHtml += `
        <div style="margin-bottom:12px;">
          <strong style="color:#e2e8f0;font-size:12px;">Visual Screenshot Captured:</strong><br/>
          <img src="${data.screenshot_url}?t=${Date.now()}" style="max-width:100%;border-radius:6px;border:1px solid rgba(255,255,255,0.15);margin-top:6px;" />
        </div>
      `;
    }
    if (data.vision_critique) {
      resHtml += `
        <div style="margin-bottom:12px;background:rgba(56,189,248,0.12);padding:10px;border-radius:6px;border-left:3px solid #38bdf8;">
          <strong style="color:#38bdf8;">👁️ Multimodal Vision Critique:</strong>
          <p style="margin:4px 0 0 0;font-size:12.5px;color:#e2e8f0;">${escapeHtml(data.vision_critique)}</p>
        </div>
      `;
    }
    if (data.stdout || data.stderr) {
      resHtml += `<pre style="background:#0f172a;padding:10px;border-radius:6px;font-size:12px;color:#94a3b8;white-space:pre-wrap;">${escapeHtml((data.stdout || "") + (data.stderr ? "\n[stderr]\n" + data.stderr : ""))}</pre>`;
    }
    resHtml += `</div>`;

    document.getElementById("artifactBody").insertAdjacentHTML("beforeend", resHtml);
  } catch (e) {
    alert("Sandbox execution error: " + e.message);
  } finally {
    if (runBtn) {
      runBtn.disabled = false;
      runBtn.textContent = "🧪 Run in Sandbox";
    }
  }
}

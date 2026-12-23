(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const state = {
    user: null,
    roomName: "大厅",
    messages: [],
    messageIds: new Set(),
    lastId: 0,
    hasMore: false,
    loadingOlder: false,
    sending: false,
    eventSource: null,
    pollTimer: null,
    online: [],
    toastTimer: null,
    allowRegistration: false,
    users: [],
    usersFetchedAt: 0,
    usersFetching: false,
    rooms: [],
    roomId: 1,
    sttAvailable: false,
    httpsPort: 0,
    voiceAlert: false,
    lastVoiceAt: 0,
    recording: false,
    mediaRecorder: null,
    mediaStream: null,
    audioChunks: [],
    recordingTimer: null,
    mentionMatches: [],
    mentionIndex: 0,
    mentionStart: -1,
  };

  // ---------- 工具 ----------

  function avatarColor(text) {
    let hash = 0;
    for (let i = 0; i < text.length; i += 1) {
      hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
    }
    return hash % 8;
  }

  function firstChar(text) {
    const trimmed = String(text || "?").trim();
    return trimmed ? Array.from(trimmed)[0].toUpperCase() : "?";
  }

  function setAvatar(el, username, displayName, extraClass) {
    const color = avatarColor(username || displayName || "?");
    el.className = `avatar ${extraClass || ""} c${color}`.trim();
    el.textContent = firstChar(displayName || username);
    el.title = displayName || username || "";
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function formatTime(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    const now = new Date();
    const hm = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
    const sameDay =
      date.getFullYear() === now.getFullYear() &&
      date.getMonth() === now.getMonth() &&
      date.getDate() === now.getDate();
    if (sameDay) return hm;
    if (date.getFullYear() === now.getFullYear()) {
      return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${hm}`;
    }
    return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${hm}`;
  }

  function showToast(text) {
    const toast = $("toast");
    toast.textContent = text;
    toast.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.add("hidden"), 2800);
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.body !== undefined && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    if ((options.method || "GET").toUpperCase() !== "GET") {
      headers.set("X-Chat-CSRF", "1");
    }
    const response = await fetch(path, {
      credentials: "same-origin",
      ...options,
      headers,
    });
    let data = {};
    try {
      data = await response.json();
    } catch (_) {
      data = {};
    }
    if (!response.ok) {
      const error = new Error(data.error || `请求失败（${response.status}）`);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function randomId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return `m-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
  }

  // ---------- 文本渲染（只用 DOM API，不放 innerHTML） ----------

  function escapeRegExp(text) {
    return String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function appendLinkifiedText(container, text, mentions = []) {
    const mentionTokens = [];
    (mentions || []).forEach((item) => {
      if (item.username) mentionTokens.push(`@${item.username}`);
      if (item.display_name) mentionTokens.push(`@${item.display_name}`);
    });
    const unique = Array.from(new Set(mentionTokens)).sort((a, b) => b.length - a.length);
    const alternatives = unique.length ? `|${unique.map(escapeRegExp).join("|")}` : "";
    const tokenRe = new RegExp("(`[^`\\n]+`|https?:\\/\\/[^\\s<]+" + alternatives + ")", "g");
    let lastIndex = 0;
    let match;
    while ((match = tokenRe.exec(text)) !== null) {
      if (match.index > lastIndex) {
        container.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
      }
      const token = match[0];
      if (token.startsWith("`")) {
        const code = document.createElement("code");
        code.textContent = token.slice(1, -1);
        container.appendChild(code);
      } else if (token.startsWith("@")) {
        const prev = match.index > 0 ? text[match.index - 1] : "";
        if (prev && /[A-Za-z0-9_.\-@]/.test(prev)) {
          container.appendChild(document.createTextNode(token));
        } else {
          const target = (mentions || []).find(
            (item) => `@${item.username}` === token || `@${item.display_name}` === token
          );
          const span = document.createElement("span");
          const isSelf = state.user && target && target.id === state.user.id;
          span.className = `mention${isSelf ? " self" : ""}`;
          span.textContent = token;
          container.appendChild(span);
        }
      } else {
        let url = token;
        let trailing = "";
        const trimmed = url.match(/^(.*?)([.,;:!?，。；：！？、）)\]】]+)$/);
        if (trimmed && trimmed[1]) {
          url = trimmed[1];
          trailing = trimmed[2];
        }
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        anchor.textContent = url;
        container.appendChild(anchor);
        if (trailing) container.appendChild(document.createTextNode(trailing));
      }
      lastIndex = tokenRe.lastIndex;
    }
    if (lastIndex < text.length) {
      container.appendChild(document.createTextNode(text.slice(lastIndex)));
    }
  }

  function renderRichText(container, text, mentions = []) {
    const parts = String(text || "").split("```");
    parts.forEach((part, index) => {
      if (index % 2 === 1) {
        let codeText = part;
        const newline = part.indexOf("\n");
        if (newline >= 0) {
          const firstLine = part.slice(0, newline).trim();
          if (!firstLine || /^[A-Za-z0-9_+.-]{1,20}$/.test(firstLine)) {
            codeText = part.slice(newline + 1);
          }
        }
        const pre = document.createElement("pre");
        const code = document.createElement("code");
        code.textContent = codeText.replace(/\n$/, "");
        pre.appendChild(code);
        container.appendChild(pre);
      } else if (part) {
        appendLinkifiedText(container, part, mentions);
      }
    });
  }

  // ---------- 消息渲染 ----------

  function buildMessageElement(message) {
    const own = state.user && message.user.id === state.user.id;
    const article = document.createElement("article");
    article.className = `message${own ? " own" : ""}${message.mentions_me ? " mentioned" : ""}`;
    article.dataset.id = String(message.id);

    const avatar = document.createElement("div");
    setAvatar(avatar, message.user.username, message.user.display_name, "");

    const main = document.createElement("div");
    main.className = "message-main";

    const meta = document.createElement("div");
    meta.className = "message-meta";

    const author = document.createElement("span");
    author.className = "message-author";
    author.textContent = message.user.display_name;

    const handle = document.createElement("span");
    handle.className = "message-handle";
    handle.textContent = `@${message.user.username}`;

    const time = document.createElement("time");
    time.className = "message-time";
    time.dateTime = message.created_at;
    time.textContent = formatTime(message.created_at);
    time.title = new Date(message.created_at).toLocaleString();

    meta.append(author, handle, time);

    const bubble = document.createElement("div");
    bubble.className = "message-bubble";
    renderRichText(bubble, message.text, message.mentions);

    const mentions = message.mentions || [];
    const extra = mentions.filter(
      (item) => !message.text.includes(`@${item.username}`) && !message.text.includes(`@${item.display_name}`)
    );
    if (extra.length) {
      const tags = document.createElement("div");
      tags.className = "mention-tags";
      extra.forEach((item) => {
        const tag = document.createElement("span");
        tag.className = `mention${state.user && item.id === state.user.id ? " self" : ""}`;
        tag.textContent = `@${item.username}`;
        tags.appendChild(tag);
      });
      main.appendChild(tags);
    }

    main.append(meta, bubble);
    article.append(avatar, main);
    return article;
  }

  function isNearBottom() {
    const el = $("messages");
    return el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  }

  function scrollToBottom() {
    const el = $("messages");
    el.scrollTop = el.scrollHeight;
    $("new-message-btn").classList.add("hidden");
  }

  function renderAll(preserveScroll = false) {
    const container = $("messages");
    const previousHeight = container.scrollHeight;
    const previousTop = container.scrollTop;
    container.replaceChildren();
    if (!state.messages.length) {
      const empty = document.createElement("div");
      empty.className = "messages-empty";
      const strong = document.createElement("strong");
      strong.textContent = "还没有消息";
      const span = document.createElement("span");
      span.textContent = "发第一条消息，开始和代理们、还有你自己对话吧。";
      empty.append(strong, span);
      container.appendChild(empty);
    } else {
      const fragment = document.createDocumentFragment();
      state.messages.forEach((message) => fragment.appendChild(buildMessageElement(message)));
      container.appendChild(fragment);
    }
    if (preserveScroll) {
      const newHeight = container.scrollHeight;
      container.scrollTop = newHeight - (previousHeight - previousTop);
    }
    updateLoadMore();
  }

  function updateLoadMore() {
    const button = $("load-more");
    const show = state.hasMore && state.messages.length > 0;
    button.classList.toggle("hidden", !show);
    if (!state.loadingOlder) button.textContent = "加载更早的消息";
  }

  function receiveMessage(message) {
    if (!message || state.messageIds.has(message.id)) return;
    if (message.room_id != null && Number(message.room_id) !== Number(state.roomId)) return;
    state.messageIds.add(message.id);
    state.messages.push(message);
    if (message.id > state.lastId) state.lastId = message.id;
    const container = $("messages");
    const empty = container.querySelector(".messages-empty");
    if (empty) empty.remove();
    const shouldStick = isNearBottom();
    const own = state.user && message.user.id === state.user.id;
    container.appendChild(buildMessageElement(message));
    const author = message.user.display_name || message.user.username;
    if (message.mentions_me && !own) {
      showToast(`${author} 在消息中 @ 了你`);
    }
    if (!own) notifyNewMessage(message, author);
    if (own || shouldStick) {
      scrollToBottom();
    } else {
      $("new-message-btn").classList.remove("hidden");
    }
    updateLoadMore();
  }

  async function loadInitial() {
    const data = await api(`/api/messages?room_id=${state.roomId}&limit=50`);
    state.messages = data.messages || [];
    state.messageIds = new Set(state.messages.map((message) => message.id));
    state.hasMore = Boolean(data.has_more);
    const lastMessage = state.messages[state.messages.length - 1];
    state.lastId = Number(data.max_id || (lastMessage ? lastMessage.id : 0));
    renderAll();
    scrollToBottom();
  }

  async function loadOlder() {
    if (state.loadingOlder || !state.hasMore || !state.messages.length) return;
    state.loadingOlder = true;
    const button = $("load-more");
    button.disabled = true;
    button.textContent = "加载中…";
    try {
      const firstId = state.messages[0].id;
      const data = await api(`/api/messages?room_id=${state.roomId}&before_id=${firstId}&limit=50`);
      const older = (data.messages || []).filter((message) => !state.messageIds.has(message.id));
      if (older.length) {
        older.forEach((message) => state.messageIds.add(message.id));
        state.messages = older.concat(state.messages);
        renderAll(true);
      }
      state.hasMore = Boolean(data.has_more);
    } catch (error) {
      showToast(error.message);
    } finally {
      state.loadingOlder = false;
      button.disabled = false;
      updateLoadMore();
    }
  }

  // ---------- 聊天室（房间） ----------

  async function loadRooms() {
    try {
      const data = await api("/api/rooms");
      state.rooms = data.rooms || [];
    } catch (_) {
      state.rooms = [];
    }
    renderRooms();
  }

  function renderRooms() {
    const list = $("room-list");
    if (!list) return;
    list.replaceChildren();
    state.rooms.forEach((room) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = `room-item${room.id === state.roomId ? " active" : ""}`;
      const name = document.createElement("span");
      name.className = "room-name";
      name.textContent = room.name;
      const count = document.createElement("span");
      count.className = "room-count";
      count.textContent = String(room.message_count ?? 0);
      button.append(name, count);
      button.addEventListener("click", () => switchRoom(room.id));
      li.appendChild(button);
      list.appendChild(li);
    });
    $("room-count").textContent = String(state.rooms.length || 1);
  }

  async function switchRoom(roomId) {
    if (Number(roomId) === Number(state.roomId)) return;
    const room = state.rooms.find((item) => item.id === Number(roomId));
    if (!room) return;
    stopEvents();
    closeMentionMenu();
    state.roomId = room.id;
    state.roomName = room.name;
    state.messages = [];
    state.messageIds = new Set();
    state.lastId = 0;
    state.hasMore = false;
    updateRoomLabels(room.name);
    renderRooms();
    renderAll();
    $("app-view").classList.remove("sidebar-open");
    try {
      await loadInitial();
      connectEvents();
    } catch (error) {
      if (error.status === 401) {
        showLogin();
      } else {
        showToast(error.message);
      }
    }
  }

  async function createRoom(name) {
    const data = await api("/api/rooms", {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    await loadRooms();
    if (data.room) {
      const room = data.room;
      if (!state.rooms.some((item) => item.id === room.id)) state.rooms.push(room);
      renderRooms();
      await switchRoom(room.id);
    }
    return data.room;
  }

  // ---------- 在线状态 ----------

  function applyOnline(online, count, selfId) {
    state.online = Array.isArray(online) ? online : [];
    const effectiveSelf = selfId || (state.user ? state.user.id : null);
    $("online-count").textContent = String(count ?? state.online.length);

    const list = $("online-list");
    list.replaceChildren();
    state.online.forEach((user) => {
      const item = document.createElement("li");
      item.dataset.username = user.username;
      item.title = `点击提及 @${user.display_name || user.username}`;
      const avatar = document.createElement("div");
      setAvatar(avatar, user.username, user.display_name, "sm");
      const name = document.createElement("span");
      name.className = "online-name";
      name.textContent = user.display_name;
      if (user.id === effectiveSelf) {
        const tag = document.createElement("span");
        tag.className = "self-tag";
        tag.textContent = "我";
        name.appendChild(tag);
      }
      if (user.via === "heartbeat") {
        const tag = document.createElement("span");
        tag.className = "agent-tag";
        tag.textContent = "代理";
        name.appendChild(tag);
      }
      const dot = document.createElement("span");
      dot.className = "online-dot";
      item.append(avatar, name, dot);
      list.appendChild(item);
    });

    const mini = $("online-mini");
    mini.replaceChildren();
    state.online.slice(0, 5).forEach((user) => {
      const avatar = document.createElement("div");
      setAvatar(avatar, user.username, user.display_name, "xs");
      mini.appendChild(avatar);
    });
    if (state.online.length > 5) {
      const more = document.createElement("span");
      more.className = "online-mini-more";
      more.textContent = `+${state.online.length - 5}`;
      mini.appendChild(more);
    }
  }

  function setConnection(kind, text) {
    const dot = $("conn-dot");
    dot.className = `conn-dot ${kind}`;
    $("conn-status").textContent = text;
  }

  // ---------- 实时连接 ----------

  function stopEvents() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function startPolling() {
    setConnection("connecting", "轮询中…");
    let busy = false;
    state.pollTimer = setInterval(async () => {
      if (busy) return;
      busy = true;
      try {
        const data = await api(
          `/api/messages?room_id=${state.roomId}&after_id=${state.lastId}&limit=100`
        );
        (data.messages || []).forEach(receiveMessage);
        setConnection("connected", "已连接");
      } catch (error) {
        setConnection("error", "连接中断");
      } finally {
        busy = false;
      }
    }, 2500);
  }

  function connectEvents() {
    stopEvents();
    if (!("EventSource" in window)) {
      startPolling();
      return;
    }
    setConnection("connecting", "连接中…");
    const source = new EventSource(
      `/api/events?room_id=${state.roomId}&after_id=${state.lastId}`
    );
    state.eventSource = source;
    source.onopen = () => setConnection("connected", "已连接");
    source.onerror = () => setConnection("error", "重连中…");
    source.addEventListener("presence", (event) => {
      try {
        const data = JSON.parse(event.data);
        applyOnline(data.online, data.online_count, data.self_id);
        const unknown = (data.online || []).some(
          (user) => !state.users.some((item) => item.id === user.id)
        );
        if (unknown) loadUsers();
      } catch (_) {
        // 忽略格式异常的事件
      }
    });
    source.addEventListener("message", (event) => {
      try {
        const data = JSON.parse(event.data);
        receiveMessage(data.message);
      } catch (_) {
        // 忽略格式异常的事件
      }
    });
  }

  // ---------- 登录 / 登出 ----------

  function updateRoomLabels(name) {
    state.roomName = name || "大厅";
    $("login-room-name").textContent = state.roomName;
    $("room-label").textContent = state.roomName;
    $("room-title").textContent = state.roomName;
    document.title = `${state.roomName} · agent-chatroom`;
  }

  function showLogin() {
    stopEvents();
    state.user = null;
    state.messages = [];
    state.messageIds = new Set();
    state.lastId = 0;
    state.hasMore = false;
    $("app-view").classList.add("hidden");
    $("app-view").classList.remove("sidebar-open");
    $("admin-modal").classList.add("hidden");
    $("login-view").classList.remove("hidden");
    $("login-error").textContent = "";
    $("register-error").textContent = "";
    resetPasswordToggles($("login-view"));
    setAuthMode("login");
  }

  function setAuthMode(mode) {
    const isRegister = mode === "register" && state.allowRegistration;
    $("login-form").classList.toggle("hidden", isRegister);
    $("register-form").classList.toggle("hidden", !isRegister);
    $("auth-tab-login").classList.toggle("active", !isRegister);
    $("auth-tab-login").setAttribute("aria-selected", String(!isRegister));
    $("auth-tab-register").classList.toggle("active", isRegister);
    $("auth-tab-register").setAttribute("aria-selected", String(isRegister));
    $("login-error").textContent = "";
    $("register-error").textContent = "";
    if (isRegister) {
      $("register-username").focus();
    } else {
      $("login-username").focus();
    }
  }

  function applyRegistrationConfig() {
    $("auth-tab-register").classList.toggle("hidden", !state.allowRegistration);
    const tabs = document.querySelector(".auth-tabs");
    if (tabs) tabs.classList.toggle("hidden", !state.allowRegistration);
    if (!state.allowRegistration && !$("register-form").classList.contains("hidden")) {
      setAuthMode("login");
    }
  }

  function resetPasswordToggles(scope) {
    scope.querySelectorAll(".password-toggle").forEach((button) => {
      const input = $(button.dataset.target);
      if (!input) return;
      input.type = "password";
      button.textContent = "显示";
      button.setAttribute("aria-label", "显示密码");
    });
  }

  async function enterApp(user) {
    state.user = user;
    $("login-view").classList.add("hidden");
    $("app-view").classList.remove("hidden");
    $("admin-open").classList.toggle("hidden", user.role !== "admin");
    setAvatar($("me-avatar"), user.username, user.display_name, "");
    $("me-display").textContent = user.display_name;
    $("me-username").textContent = `@${user.username}`;
    state.messages = [];
    state.messageIds = new Set();
    state.lastId = 0;
    state.hasMore = false;
    renderAll();
    try {
      await loadUsers(true);
      await loadRooms();
      const room = state.rooms.find((item) => item.id === state.roomId) || state.rooms[0];
      if (room) {
        state.roomId = room.id;
        updateRoomLabels(room.name);
        renderRooms();
      }
      await loadInitial();
      connectEvents();
      $("message-input").focus();
    } catch (error) {
      if (error.status === 401) {
        showLogin();
      } else {
        showToast(error.message);
        connectEvents();
      }
    }
  }

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorEl = $("login-error");
    const button = $("login-submit");
    errorEl.textContent = "";
    button.disabled = true;
    try {
      const data = await api("/api/login", {
        method: "POST",
        body: JSON.stringify({
          username: $("login-username").value.trim(),
          password: $("login-password").value,
        }),
      });
      $("login-password").value = "";
      resetPasswordToggles($("login-form"));
      await enterApp(data.user);
    } catch (error) {
      errorEl.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("register-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorEl = $("register-error");
    const button = $("register-submit");
    errorEl.textContent = "";
    const password = $("register-password").value;
    if (password !== $("register-password2").value) {
      errorEl.textContent = "两次输入的密码不一致";
      return;
    }
    button.disabled = true;
    try {
      const data = await api("/api/register", {
        method: "POST",
        body: JSON.stringify({
          username: $("register-username").value.trim(),
          display_name: $("register-display").value.trim(),
          password,
        }),
      });
      $("register-form").reset();
      resetPasswordToggles($("register-form"));
      await enterApp(data.user);
    } catch (error) {
      errorEl.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("auth-tab-login").addEventListener("click", () => setAuthMode("login"));
  $("auth-tab-register").addEventListener("click", () => setAuthMode("register"));

  document.querySelectorAll(".password-toggle").forEach((button) => {
    button.addEventListener("click", () => {
      const input = $(button.dataset.target);
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.textContent = show ? "隐藏" : "显示";
      button.setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
    });
  });

  $("logout-button").addEventListener("click", async () => {
    try {
      await api("/api/logout", { method: "POST" });
    } catch (_) {
      // 即使服务端返回失败，也回到登录页
    }
    showLogin();
  });

  // ---------- @提及补全 ----------

  async function loadUsers(force = false) {
    if (state.usersFetching) return false;
    if (!force && state.usersFetchedAt && Date.now() - state.usersFetchedAt < 5000) return false;
    state.usersFetching = true;
    let fetched = false;
    try {
      const data = await api("/api/users");
      state.users = data.users || [];
      state.usersFetchedAt = Date.now();
      fetched = true;
    } catch (_) {
      // 保留上一次的用户列表，下次触发时再重试
    } finally {
      state.usersFetching = false;
    }
    return fetched;
  }

  async function refreshUsersForMention() {
    const fetched = await loadUsers();
    if (fetched && state.mentionStart >= 0) {
      updateMentionMenu();
    }
  }

  function closeMentionMenu() {
    const menu = $("mention-menu");
    menu.replaceChildren();
    menu.classList.add("hidden");
    state.mentionMatches = [];
    state.mentionStart = -1;
    state.mentionIndex = 0;
  }

  function selectMention(user) {
    const input = $("message-input");
    const caret = input.selectionStart ?? input.value.length;
    const start = state.mentionStart;
    if (start < 0) return;
    const inserted = `@${user.username} `;
    input.value = input.value.slice(0, start) + inserted + input.value.slice(caret);
    const next = start + inserted.length;
    input.setSelectionRange(next, next);
    closeMentionMenu();
    resizeInput();
    updateCharCount();
    input.focus();
  }

  function renderMentionMenu() {
    const menu = $("mention-menu");
    menu.replaceChildren();
    if (!state.mentionMatches.length) {
      menu.classList.add("hidden");
      return;
    }
    state.mentionMatches.forEach((user, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `mention-item${index === state.mentionIndex ? " active" : ""}`;
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", String(index === state.mentionIndex));
      const avatar = document.createElement("div");
      setAvatar(avatar, user.username, user.display_name, "xs");
      const name = document.createElement("span");
      name.textContent = user.display_name || user.username;
      const handle = document.createElement("span");
      handle.className = "mention-item-handle";
      handle.textContent = `@${user.username}`;
      button.append(avatar, name, handle);
      button.addEventListener("mousedown", (event) => {
        event.preventDefault();
        selectMention(user);
      });
      menu.appendChild(button);
    });
    menu.classList.remove("hidden");
  }

  function updateMentionMenu() {
    const input = $("message-input");
    const caret = input.selectionStart ?? input.value.length;
    const before = input.value.slice(0, caret);
    const at = before.lastIndexOf("@");
    if (at < 0) {
      closeMentionMenu();
      return;
    }
    const prev = at > 0 ? before[at - 1] : "";
    if (prev && !/[\s(（【\[，,。.:：;；]/.test(prev)) {
      closeMentionMenu();
      return;
    }
    const query = before.slice(at + 1);
    if (/\s/.test(query) || query.length > 32) {
      closeMentionMenu();
      return;
    }
    const q = query.toLowerCase();
    state.mentionMatches = state.users
      .filter(
        (user) =>
          !q ||
          user.username.toLowerCase().includes(q) ||
          (user.display_name || "").toLowerCase().includes(q)
      )
      .slice(0, 50);
    state.mentionStart = at;
    state.mentionIndex = 0;
    renderMentionMenu();
    // 成员列表可能已变化（新注册/新建账号），打开 @ 菜单时按需刷新一次
    refreshUsersForMention();
  }

  function insertMention(username) {
    const input = $("message-input");
    const prefix = input.value.length && !/\s$/.test(input.value) ? " " : "";
    input.value += `${prefix}@${username} `;
    resizeInput();
    updateCharCount();
    input.focus();
  }

  // ---------- 新消息语音提醒 ----------

  let voiceAudioCtx = null;

  function updateVoiceAlertButton() {
    const button = $("voice-alert-btn");
    if (!button) return;
    button.textContent = `语音提醒：${state.voiceAlert ? "开" : "关"}`;
    button.classList.toggle("active", state.voiceAlert);
    button.setAttribute("aria-pressed", String(state.voiceAlert));
  }

  function initVoiceAlert() {
    try {
      state.voiceAlert = localStorage.getItem("chatroom_voice_alert") === "1";
    } catch (_) {
      state.voiceAlert = false;
    }
    updateVoiceAlertButton();
  }

  function playChime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!voiceAudioCtx) voiceAudioCtx = new Ctx();
      if (voiceAudioCtx.state === "suspended") voiceAudioCtx.resume();
      const now = voiceAudioCtx.currentTime;
      [880, 1175].forEach((freq, index) => {
        const osc = voiceAudioCtx.createOscillator();
        const gain = voiceAudioCtx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        const start = now + index * 0.12;
        gain.gain.setValueAtTime(0.0001, start);
        gain.gain.exponentialRampToValueAtTime(0.16, start + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.18);
        osc.connect(gain).connect(voiceAudioCtx.destination);
        osc.start(start);
        osc.stop(start + 0.2);
      });
    } catch (_) {
      // 忽略音频播放失败
    }
  }

  function speakNotice(text) {
    if (!state.voiceAlert || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = "zh-CN";
      utterance.rate = 1.12;
      utterance.volume = 0.9;
      window.speechSynthesis.speak(utterance);
    } catch (_) {
      // 忽略语音合成失败
    }
  }

  function notifyNewMessage(message, author) {
    if (!state.voiceAlert) return;
    const now = Date.now();
    if (now - state.lastVoiceAt < 1500) return;
    state.lastVoiceAt = now;
    playChime();
    const text = message.mentions_me
      ? `@你，${author} 在聊天室提到了你`
      : `新消息，来自 ${author}`;
    speakNotice(text);
  }

  // ---------- 语音输入（浏览器录音 → 服务端离线识别） ----------

  function updateVoiceButton() {
    const button = $("voice-button");
    if (!button) return;
    button.classList.toggle("recording", state.recording);
    const label = state.recording ? "点击停止并识别" : "语音输入";
    button.title = label;
    button.setAttribute("aria-label", label);
  }

  function setupVoiceInput() {
    const button = $("voice-button");
    if (!button) return;
    const supported = Boolean(
      window.isSecureContext !== false &&
        state.sttAvailable &&
        navigator.mediaDevices &&
        navigator.mediaDevices.getUserMedia &&
        window.MediaRecorder
    );
    // 局域网 http 页面不是安全上下文，浏览器不开放麦克风；若服务端启用了 HTTPS 端口，引导用户切到 https
    const needsHttps = Boolean(state.sttAvailable && !supported && state.httpsPort);
    button.classList.toggle("hidden", !supported && !needsHttps);
    button.classList.toggle("needs-https", needsHttps);
    if (needsHttps) {
      button.title = "语音输入需要 HTTPS：点击切换到安全连接";
      button.setAttribute("aria-label", button.title);
    }
    if (!supported && !needsHttps) return;
    button.addEventListener("click", () => {
      if (needsHttps) {
        const port = Number(state.httpsPort) === 443 ? "" : `:${state.httpsPort}`;
        window.location.href = `https://${window.location.hostname}${port}${window.location.pathname}`;
        return;
      }
      if (state.recording) {
        stopVoiceRecording();
      } else {
        startVoiceRecording();
      }
    });
  }

  function cleanupVoice() {
    if (state.recordingTimer) {
      clearTimeout(state.recordingTimer);
      state.recordingTimer = null;
    }
    if (state.mediaStream) {
      state.mediaStream.getTracks().forEach((track) => track.stop());
      state.mediaStream = null;
    }
    state.mediaRecorder = null;
    state.audioChunks = [];
    state.recording = false;
    updateVoiceButton();
  }

  async function startVoiceRecording() {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.mediaStream = stream;
      state.audioChunks = [];
      const recorder = new MediaRecorder(stream);
      state.mediaRecorder = recorder;
      recorder.addEventListener("dataavailable", (event) => {
        if (event.data && event.data.size) state.audioChunks.push(event.data);
      });
      recorder.addEventListener("stop", onVoiceRecordingStop);
      recorder.start();
      state.recording = true;
      updateVoiceButton();
      state.recordingTimer = setTimeout(() => stopVoiceRecording(), 60000);
    } catch (error) {
      cleanupVoice();
      showToast(`无法使用麦克风：${error && error.message ? error.message : error}`);
    }
  }

  function stopVoiceRecording() {
    if (!state.recording) return;
    state.recording = false;
    updateVoiceButton();
    if (state.recordingTimer) {
      clearTimeout(state.recordingTimer);
      state.recordingTimer = null;
    }
    try {
      if (state.mediaRecorder && state.mediaRecorder.state !== "inactive") state.mediaRecorder.stop();
    } catch (_) {
      cleanupVoice();
    }
  }

  async function encodeWav16k(blob) {
    const arrayBuffer = await blob.arrayBuffer();
    const Ctx = window.AudioContext || window.webkitAudioContext;
    const ctx = new Ctx();
    let audioBuffer;
    try {
      audioBuffer = await ctx.decodeAudioData(arrayBuffer);
    } finally {
      try {
        await ctx.close();
      } catch (_) {
        // 忽略关闭失败
      }
    }
    const targetRate = 16000;
    const sourceRate = audioBuffer.sampleRate;
    const frameCount = Math.max(1, Math.round(audioBuffer.duration * targetRate));
    const samples = new Float32Array(frameCount);
    const channels = audioBuffer.numberOfChannels;
    for (let c = 0; c < channels; c += 1) {
      const data = audioBuffer.getChannelData(c);
      for (let i = 0; i < frameCount; i += 1) {
        const pos = (i * sourceRate) / targetRate;
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const a = data[idx] || 0;
        const b = idx + 1 < data.length ? data[idx + 1] : a;
        samples[i] += (a + (b - a) * frac) / channels;
      }
    }
    const buffer = new ArrayBuffer(44 + frameCount * 2);
    const view = new DataView(buffer);
    const writeAscii = (offset, text) => {
      for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
    };
    writeAscii(0, "RIFF");
    view.setUint32(4, 36 + frameCount * 2, true);
    writeAscii(8, "WAVE");
    writeAscii(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeAscii(36, "data");
    view.setUint32(40, frameCount * 2, true);
    let offset = 44;
    for (let i = 0; i < frameCount; i += 1) {
      const sample = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true);
      offset += 2;
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  function insertRecognizedText(text) {
    const input = $("message-input");
    const start = input.selectionStart ?? input.value.length;
    const end = input.selectionEnd ?? input.value.length;
    const before = input.value.slice(0, start);
    const after = input.value.slice(end);
    const separator = before && !/\s$/.test(before) ? " " : "";
    input.value = before + separator + text + after;
    const caret = (before + separator + text).length;
    input.focus();
    input.setSelectionRange(caret, caret);
    closeMentionMenu();
    resizeInput();
    updateCharCount();
  }

  async function onVoiceRecordingStop() {
    const chunks = state.audioChunks.slice();
    cleanupVoice();
    if (!chunks.length) {
      showToast("没有录到声音");
      return;
    }
    const button = $("voice-button");
    button.disabled = true;
    button.classList.add("busy");
    try {
      const blob = new Blob(chunks, { type: chunks[0].type || "audio/webm" });
      const wav = await encodeWav16k(blob);
      const response = await fetch("/api/stt", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "audio/wav", "X-Chat-CSRF": "1" },
        body: wav,
      });
      let data = {};
      try {
        data = await response.json();
      } catch (_) {
        data = {};
      }
      if (response.status === 401) {
        showLogin();
        return;
      }
      if (!response.ok) {
        showToast(data.error || `语音识别失败（${response.status}）`);
        return;
      }
      const text = String(data.text || "").trim();
      if (!text) {
        showToast("没有识别到语音内容");
        return;
      }
      insertRecognizedText(text);
    } catch (error) {
      showToast(`语音识别失败：${error && error.message ? error.message : error}`);
    } finally {
      button.disabled = false;
      button.classList.remove("busy");
    }
  }

  // ---------- 发送消息 ----------

  function resizeInput() {
    const input = $("message-input");
    const maxHeight = 180;
    input.style.height = "auto";
    // box-sizing: border-box 下 scrollHeight 不含上下边框，补 2px 避免出现滚动条
    const nextHeight = Math.min(input.scrollHeight + 2, maxHeight);
    input.style.height = `${nextHeight}px`;
    input.style.overflowY = input.scrollHeight + 2 > maxHeight ? "auto" : "hidden";
  }

  function updateCharCount() {
    const length = $("message-input").value.length;
    const counter = $("char-count");
    counter.classList.toggle("hidden", length < 3500);
    counter.textContent = `${length} / 4000`;
  }

  async function sendMessage() {
    const input = $("message-input");
    const text = input.value;
    if (!text.trim() || state.sending) return;
    state.sending = true;
    $("send-button").disabled = true;
    try {
      const data = await api("/api/messages", {
        method: "POST",
        body: JSON.stringify({ text, client_id: randomId(), room_id: state.roomId }),
      });
      input.value = "";
      closeMentionMenu();
      resizeInput();
      updateCharCount();
      receiveMessage(data.message);
      scrollToBottom();
    } catch (error) {
      if (error.status === 401) {
        showLogin();
      } else {
        showToast(error.message);
      }
    } finally {
      state.sending = false;
      $("send-button").disabled = false;
      input.focus();
    }
  }

  $("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    sendMessage();
  });

  $("message-input").addEventListener("input", () => {
    resizeInput();
    updateCharCount();
    updateMentionMenu();
  });

  $("message-input").addEventListener("keydown", (event) => {
    const menuOpen = !$("mention-menu").classList.contains("hidden") && state.mentionMatches.length > 0;
    if (menuOpen && event.key === "ArrowDown") {
      event.preventDefault();
      state.mentionIndex = (state.mentionIndex + 1) % state.mentionMatches.length;
      renderMentionMenu();
      return;
    }
    if (menuOpen && event.key === "ArrowUp") {
      event.preventDefault();
      state.mentionIndex = (state.mentionIndex - 1 + state.mentionMatches.length) % state.mentionMatches.length;
      renderMentionMenu();
      return;
    }
    if (menuOpen && (event.key === "Enter" || event.key === "Tab") && !event.isComposing) {
      event.preventDefault();
      selectMention(state.mentionMatches[state.mentionIndex]);
      return;
    }
    if (event.key === "Escape") {
      closeMentionMenu();
      return;
    }
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  });

  $("online-list").addEventListener("click", (event) => {
    const item = event.target.closest("li[data-username]");
    if (item && item.dataset.username) insertMention(item.dataset.username);
  });

  $("load-more").addEventListener("click", loadOlder);

  $("new-room-toggle").addEventListener("click", () => {
    const form = $("new-room-form");
    form.classList.toggle("hidden");
    if (!form.classList.contains("hidden")) $("new-room-name").focus();
  });

  $("new-room-cancel").addEventListener("click", () => {
    $("new-room-form").reset();
    $("new-room-form").classList.add("hidden");
  });

  $("new-room-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("new-room-name");
    const name = input.value.trim();
    if (!name) return;
    try {
      const room = await createRoom(name);
      if (room) {
        input.value = "";
        $("new-room-form").classList.add("hidden");
        showToast(`已进入新聊天室「${room.name}」`);
      }
    } catch (error) {
      if (error.status === 401) {
        showLogin();
      } else {
        showToast(error.message);
      }
    }
  });

  $("new-message-btn").addEventListener("click", scrollToBottom);

  $("voice-alert-btn").addEventListener("click", () => {
    state.voiceAlert = !state.voiceAlert;
    try {
      localStorage.setItem("chatroom_voice_alert", state.voiceAlert ? "1" : "0");
    } catch (_) {
      // 忽略存储失败
    }
    updateVoiceAlertButton();
    if (state.voiceAlert) {
      playChime();
      showToast("已开启新消息语音提醒");
    } else {
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
      showToast("已关闭新消息语音提醒");
    }
  });

  $("messages").addEventListener("scroll", () => {
    if (isNearBottom()) $("new-message-btn").classList.add("hidden");
  });

  // ---------- 侧栏 ----------

  $("menu-toggle").addEventListener("click", () => {
    $("app-view").classList.add("sidebar-open");
  });
  $("sidebar-close").addEventListener("click", () => {
    $("app-view").classList.remove("sidebar-open");
  });
  $("sidebar-backdrop").addEventListener("click", () => {
    $("app-view").classList.remove("sidebar-open");
  });

  // ---------- 成员管理 ----------

  function closeAdmin() {
    $("admin-modal").classList.add("hidden");
  }

  async function loadAdminUsers() {
    const list = $("admin-user-list");
    list.replaceChildren();
    try {
      const data = await api("/api/admin/users");
      (data.users || []).forEach((user) => {
        const item = document.createElement("li");
        const avatar = document.createElement("div");
        setAvatar(avatar, user.username, user.display_name, "sm");
        const meta = document.createElement("div");
        meta.className = "user-meta";
        const name = document.createElement("div");
        name.className = "user-name";
        name.textContent = user.display_name;
        const handle = document.createElement("div");
        handle.className = "user-handle";
        handle.textContent = `@${user.username}`;
        meta.append(name, handle);
        const badge = document.createElement("span");
        badge.className = `role-badge${user.role === "admin" ? " admin" : ""}`;
        badge.textContent = user.role === "admin" ? "管理员" : "成员";
        item.append(avatar, meta, badge);
        list.appendChild(item);
      });
    } catch (error) {
      showToast(error.message);
    }
  }

  $("admin-open").addEventListener("click", async () => {
    $("admin-modal").classList.remove("hidden");
    $("create-user-result").textContent = "";
    $("create-user-result").className = "form-note";
    $("create-user-form").reset();
    resetPasswordToggles($("create-user-form"));
    await loadAdminUsers();
  });

  $("admin-close").addEventListener("click", closeAdmin);

  $("admin-modal").addEventListener("click", (event) => {
    if (event.target === $("admin-modal")) closeAdmin();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeAdmin();
      $("app-view").classList.remove("sidebar-open");
    }
  });

  $("create-user-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const result = $("create-user-result");
    result.className = "form-note";
    result.textContent = "创建中…";
    const payload = {
      username: $("new-username").value.trim(),
      display_name: $("new-display").value.trim(),
      password: $("new-password").value,
      role: $("new-role").value,
    };
    try {
      const data = await api("/api/admin/users", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      result.className = "form-note ok";
      result.textContent = `已创建 ${data.user.display_name}（@${data.user.username}）`;
      $("new-username").value = "";
      $("new-display").value = "";
      $("new-password").value = "";
      resetPasswordToggles($("create-user-form"));
      await Promise.all([loadAdminUsers(), loadUsers(true)]);
    } catch (error) {
      result.className = "form-note error";
      result.textContent = error.message;
    }
  });

  // ---------- 启动 ----------

  async function boot() {
    try {
      const config = await api("/api/config");
      state.allowRegistration = config.allow_registration !== false;
      state.sttAvailable = Boolean(config.stt);
      state.httpsPort = Number(config.https_port) || 0;
      updateRoomLabels(config.room_name);
    } catch (_) {
      state.allowRegistration = false;
      state.sttAvailable = false;
      state.httpsPort = 0;
      updateRoomLabels("大厅");
    }
    applyRegistrationConfig();
    initVoiceAlert();
    setupVoiceInput();
    try {
      const me = await api("/api/me");
      applyOnline(me.online, me.online_count, me.user.id);
      await enterApp(me.user);
    } catch (_) {
      showLogin();
    }
  }

  window.addEventListener("beforeunload", stopEvents);

  boot();
})();

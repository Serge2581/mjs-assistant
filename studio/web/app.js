const S = {
  tasks: [],
  current: null,
  values: {},
  running: false,
  agentReloading: false,
  state: "idle",
  step: "等待启动",
  startedAt: 0,
  logs: [],
  onlyKey: false,
  frameBusy: false,
  hasFrame: false,
  winrate: null,
  wr: null,
};

const DEV = new URLSearchParams(location.search).has("dev");

const $ = (sel) => document.querySelector(sel);

/* 自动保存：改完就落盘，不用非得点「开始任务」 */
const SAVE_DELAY = 600;      // 连续输入时合并请求
let saveTimer = null;
let saveTaskName = "";
let saveSnapshot = null;
let saveFlashed = null;      // 最近一次触发保存的输入框，用于闪一下提示

/* ---------------------------------------------------------------- 初始化 */
async function init() {
  const boot = await fetch("/api/bootstrap").then((r) => r.json());
  S.tasks = boot.tasks || [];
  $("#brandSub").textContent = `自动化控制台 · ${boot.version || ""}`.trim();
  document.title = "名将杀助手";
  $("#metaEngine").textContent = boot.engine || "MaaFramework";
  $("#metaVersion").textContent = (boot.version || "").replace(/^v/, "v");
  renderTasks();
  applyDevice(boot.device);
  selectTask(S.tasks[0] ? S.tasks[0].name : null);
  (boot.logs || []).forEach((l) => pushLog(l, true));
  S.agentReloading = !!(boot.agent && boot.agent.reloading);
  setState(boot.state, boot.stateText);
  setStep(boot.step || "等待启动");
  applySettings(boot.settings);
  bindSettings();
  applyPick(boot.pick);
  bindPick();
  applyWinrate(boot.winrate);
  bindWinrate();
  applyWr(boot.wr);
  setInterval(refreshPick, 5000);
  setInterval(refreshWr, 3000);
  setInterval(heartbeat, 5000);      // 助手被杀掉时页面要能自己说出来
  openStream();
  pollFrame();
  setInterval(tickTimer, 1000);
}

/* ---------------------------------------------------------------- 任务列表 */
function renderTasks() {
  const box = $("#taskList");
  box.innerHTML = "";
  $("#taskCount").textContent = S.tasks.length;
  S.tasks.forEach((t) => {
    const el = document.createElement("div");
    el.className = "task-card";
    el.dataset.name = t.name;
    el.innerHTML = `
      <div class="t-head">
        <div class="t-name">${escapeHtml(t.name)}</div>
        <div class="t-badge">${escapeHtml(t.entry)}</div>
      </div>
      <div class="t-sub">${escapeHtml(firstLine(t.description))}</div>`;
    el.onclick = () => selectTask(t.name);
    box.appendChild(el);
  });
}

function selectTask(name) {
  commitSave();          // 切任务前先把上一个任务没提交的改动落盘
  S.current = name;
  const task = S.tasks.find((t) => t.name === name);
  document.querySelectorAll(".task-card").forEach((c) => {
    c.classList.toggle("active", c.dataset.name === name);
  });
  if (!task) return;
  S.values = { ...task.values };
  $("#taskDesc").textContent = task.description ? firstLine(task.description) : "无额外说明";
  $("#taskEntry").textContent = task.entry;
  $("#statusTask").textContent = task.name;
  renderForm(task);
}

/* ---------------------------------------------------------------- 自动保存 */
function collectValues() {
  const values = { ...S.values };
  // 表单里所有输入框的当前值一并收进来（没动过的字段也固化下来）
  document.querySelectorAll("#form [data-key]").forEach((el) => {
    values[el.dataset.key] = el.value;
  });
  return values;
}

function scheduleSave(el) {
  if (!S.current) return;
  saveTaskName = S.current;
  saveSnapshot = collectValues();   // 当场快照，避免切任务后读到别的表单
  saveFlashed = el || null;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(commitSave, SAVE_DELAY);
}

let savePending = null;      // 保存没成功的快照：留在页面，等助手恢复后自动补写
let saveRetryTimer = null;

async function postSave(task, values) {
  const r = await fetch("/api/save", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task, values }),
  }).then((x) => x.json());
  return !!r.ok;
}

function markSaved(task, values, flash) {
  const t = S.tasks.find((x) => x.name === task);
  if (t) t.values = { ...values };   // 同步内存副本，切走再切回来不丢
  if (flash && flash.isConnected) {
    flash.classList.remove("saved-flash");
    void flash.offsetWidth;
    flash.classList.add("saved-flash");
    setTimeout(() => flash.classList.remove("saved-flash"), 1000);
  }
}

async function commitSave() {
  if (!saveTimer && !saveSnapshot) return;
  clearTimeout(saveTimer);
  saveTimer = null;
  const task = saveTaskName;
  const values = saveSnapshot;
  const flash = saveFlashed;
  saveSnapshot = null;
  saveFlashed = null;
  if (!task || !values) return;

  // 助手刚重启、刚被系统回收那几秒是连不上的，先给三次机会，别急着报错
  for (let i = 0; i < 3; i++) {
    try {
      if (await postSave(task, values)) {
        markSaved(task, values, flash);
        return;
      }
    } catch (e) { /* 连不上，继续 */ }
    await new Promise((r) => setTimeout(r, 600 + i * 700));
  }

  // 还是不行：改动留在页面，后台每 3 秒探一次，助手一回来就自动补写。
  // 这样不再反复弹「保存失败」，用户也不用重新点一遍开关。
  savePending = { task, values, flash };
  ensureSaveRecover();
}

function ensureSaveRecover() {
  if (saveRetryTimer) return;
  toast("助手暂时没响应，改动已保留，恢复后自动保存", "err");
  saveRetryTimer = setInterval(async () => {
    if (!savePending) {
      clearInterval(saveRetryTimer);
      saveRetryTimer = null;
      return;
    }
    try {
      if (await postSave(savePending.task, savePending.values)) {
        markSaved(savePending.task, savePending.values, savePending.flash);
        savePending = null;
        clearInterval(saveRetryTimer);
        saveRetryTimer = null;
        toast("已经连上助手，设置已保存", "ok");
        hideOffline();
      }
    } catch (e) { /* 还没回来，继续等 */ }
  }, 3000);
}

// 离线提示：连续几次探不到服务才显示，避免偶发抖动就报错
let offlineFails = 0;
function showOffline() {
  let el = $("#offlineBar");
  if (!el) {
    el = document.createElement("div");
    el.id = "offlineBar";
    el.textContent = "助手已退出。双击「启动名将杀助手.bat」重新打开，本页面的改动会在恢复后自动保存。";
    el.style.cssText =
      "position:fixed;left:50%;top:12px;transform:translateX(-50%);z-index:9999;" +
      "padding:10px 18px;border-radius:10px;font:14px/1.5 'Microsoft YaHei',sans-serif;" +
      "background:#7f1d1d;color:#fff;box-shadow:0 6px 20px rgba(0,0,0,.35);cursor:pointer";
    el.onclick = () => el.remove();
    document.body.appendChild(el);
  }
}
function hideOffline() {
  offlineFails = 0;
  const el = $("#offlineBar");
  if (el) el.remove();
}

async function heartbeat() {
  try {
    const r = await fetch("/api/bootstrap", { cache: "no-store" });
    if (!r.ok) throw new Error("bad");
    offlineFails = 0;
    hideOffline();
    if (savePending) ensureSaveRecover();      // 助手回来了，补写挂起的设置
  } catch (e) {
    offlineFails += 1;
    if (offlineFails >= 3) showOffline();
  }
}

// 关窗口/刷新前，把还没提交的那一次用 beacon 补发
function flushSave() {
  const job = saveSnapshot
    ? { task: saveTaskName, values: saveSnapshot }
    : savePending;
  if (!job) return;
  clearTimeout(saveTimer);
  saveTimer = null;
  try {
    const blob = new Blob([JSON.stringify(job)], { type: "application/json" });
    navigator.sendBeacon("/api/save", blob);
    saveSnapshot = null;
    savePending = null;
  } catch (e) { /* 关窗口时无暇处理 */ }
}

/* ---------------------------------------------------------------- 设置表单 */
function renderForm(task) {
  const form = $("#form");
  form.innerHTML = "";
  if (!task.options || !task.options.length) {
    form.innerHTML = `<div class="panel-sub">该任务没有可配置项，直接点击「开始任务」即可。</div>`;
    return;
  }
  let lastGroup = "";
  task.options.forEach((opt) => {
    if (opt.group && opt.group !== lastGroup) {
      const cap = document.createElement("div");
      cap.className = "opt-group";
      cap.textContent = opt.group;
      form.appendChild(cap);
      lastGroup = opt.group;
    }
    if (opt.kind === "select") {
      form.appendChild(selectRow(opt));
    } else if (opt.kind === "switch") {
      form.appendChild(switchRow(opt));
    } else {
      opt.inputs.forEach((f) => form.appendChild(inputField(f, opt)));
    }
  });
}

function inputField(f, opt) {
  const row = document.createElement("div");
  row.className = "field";
  const label = document.createElement("label");
  label.textContent = f.label;
  const textarea = f.kind === "textarea";
  const input = document.createElement(textarea ? "textarea" : "input");
  if (textarea) {
    input.rows = 3;
  } else {
    input.type = "text";
  }
  input.value = S.values[f.name] ?? f.default ?? "";
  input.spellcheck = false;
  input.dataset.key = f.name;
  input.oninput = () => { S.values[f.name] = input.value; scheduleSave(input); };
  input.onblur = () => { commitSave(); };
  row.append(label, input);
  const desc = f.description || (opt && opt.description) || "";
  if (desc) {
    const hint = document.createElement("div");
    hint.className = "field-hint";
    hint.textContent = desc;
    row.appendChild(hint);
  }
  return row;
}

/* 下拉框（例：龚行天罚 → 难度 极限/挑战/普通） */
function selectRow(opt) {
  const row = document.createElement("div");
  row.className = "field";
  const label = document.createElement("label");
  label.textContent = opt.label;
  const sel = document.createElement("select");
  (opt.cases || []).forEach((c) => {
    const o = document.createElement("option");
    o.value = c.name;
    o.textContent = c.label || c.name;
    sel.appendChild(o);
  });
  const cur = S.values[opt.name] ?? opt.defaultCase;
  if (cur && (opt.cases || []).some((c) => c.name === cur)) sel.value = cur;
  sel.dataset.key = opt.name;
  sel.onchange = () => { S.values[opt.name] = sel.value; scheduleSave(sel); commitSave(); };
  row.append(label, sel);
  const desc = opt.description || "";
  if (desc) {
    const hint = document.createElement("div");
    hint.className = "field-hint";
    hint.textContent = desc;
    row.appendChild(hint);
  }
  return row;
}

function switchRow(opt) {
  const row = document.createElement("div");
  row.className = "switch-row";
  const text = document.createElement("div");
  text.className = "switch-text";
  text.innerHTML = `<div class="s-label">${escapeHtml(opt.label)}</div>
    <div class="s-desc">${escapeHtml(opt.description || "")}</div>`;
  const sw = document.createElement("div");
  const isOn = () => (S.values[opt.name] ?? opt.defaultCase) === (opt.cases[0] ? opt.cases[0].name : "Yes");
  sw.className = "switch" + (isOn() ? " on" : "");
  sw.title = opt.cases.map((c) => c.label).join(" / ");
  sw.onclick = () => {
    const on = !sw.classList.contains("on");
    sw.classList.toggle("on", on);
    const target = on ? opt.cases[0] : (opt.cases[1] || opt.cases[0]);
    S.values[opt.name] = target ? target.name : "";
    scheduleSave(sw);
  };
  row.append(text, sw);
  return row;
}

/* ---------------------------------------------------------------- 开始/停止 */
async function startTask() {
  if (S.agentReloading) {
    toast("正在重载自定义动作环境，请等重载完成后再开始", "err");
    return;
  }
  if (!S.current) return;
  await commitSave();     // 先把刚改的设置落盘，再启动
  if (!S.connected) {
    toast("设备还没连接，正在尝试连接…");
    const ok = await connectDevice();
    if (!ok) return;
  }
  const res = await fetch("/api/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task: S.current, values: S.values }),
  }).then((r) => r.json());
  if (!res.ok) toast("启动失败，请看日志", "err");
}

async function stopTask() {
  await fetch("/api/stop", { method: "POST" });
}

async function restartAgent() {
  if (S.agentReloading || S.running) return;
  S.agentReloading = true;
  setState(S.state, "");
  toast("正在重建动作进程并重载配置，约需几秒（详见日志）…");
  try {
    const res = await fetch("/api/restart_agent", { method: "POST" }).then((r) => r.json());
    if (res.ok) {
      toast("重载完成：新代码与 pipeline 配置已生效，可直接开始任务", "ok");
    } else {
      toast(res.msg || "重载失败，请查看日志", "err");
    }
  } catch (e) {
    toast("重载请求异常，请查看日志", "err");
  } finally {
    S.agentReloading = false;
    setState(S.state, "");
  }
}

async function connectDevice() {
  $("#btnConnect").disabled = true;
  const res = await fetch("/api/connect", { method: "POST" }).then((r) => r.json());
  $("#btnConnect").disabled = false;
  if (res.ok) {
    toast("设备已连接", "ok");
  } else {
    openDevSet(true);   // 连不上就把设置面板摊开，别让人去找（显式 true：toggle 语义会被"已展开"吞掉）
    toast("连不上？点「自动检测」扫一遍，再点「保存」", "err");
  }
  return res.ok;
}

function openDevSet(open) {
  const box = $("#devSet");
  if (!box) return;
  // 2026-12-06 修：原写法 `!box.classList.contains("hidden")` 取反了，面板收起时 want=false
  // → 又给它加回 hidden，于是「设备设置」按钮点了永远没反应（v3.0.1 起一直如此）。
  const show = open === undefined ? box.classList.contains("hidden") : !!open;
  box.classList.toggle("hidden", !show);
  $("#btnDevSet").textContent = show ? "收起设置" : "设备设置";
  // 左栏是可滚动容器，展开后把面板带进视野（否则下半截在屏幕外）
  if (show) setTimeout(() => box.scrollIntoView({ block: "nearest" }), 0);
}

/* 设备设置：换盘符 / 换机器时不用再去改 profile.json */
function fillDeviceForm(dev) {
  if (!dev) return;
  if (document.activeElement !== $("#setAdb")) $("#setAdb").value = dev.adbPath || "";
  if (document.activeElement !== $("#setSerial")) $("#setSerial").value = dev.serial || "";
  if (document.activeElement !== $("#setMumu")) $("#setMumu").value = dev.mumuPath || "";
}

async function detectDevice() {
  const btn = $("#btnDetect");
  btn.disabled = true;
  btn.textContent = "检测中…";
  try {
    const res = await fetch("/api/device", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "detect" }),
    }).then((r) => r.json());
    if (!res.ok || !res.adbPath) {
      toast("没找到 MuMu，请手动填 adb 路径", "err");
      return;
    }
    $("#setAdb").value = res.adbPath || "";
    $("#setSerial").value = res.serial || "";
    $("#setMumu").value = res.mumuPath || "";
    toast("已找到 MuMu，点保存生效", "ok");
  } finally {
    btn.disabled = false;
    btn.textContent = "自动检测";
  }
}

async function saveDevice() {
  const body = {
    adbPath: $("#setAdb").value.trim(),
    serial: $("#setSerial").value.trim(),
    mumuPath: $("#setMumu").value.trim(),
  };
  let res = null;
  for (let i = 0; i < 3; i++) {
    try {
      res = await fetch("/api/device", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }).then((r) => r.json());
      if (res && res.ok) break;
    } catch (e) { res = null; }
    await new Promise((r) => setTimeout(r, 600 + i * 700));
  }
  if (!res) {
    // 连不上助手（进程被回收了）：给出可操作的一句话，而不是干巴巴的"保存失败"
    offlineFails = 3;
    showOffline();
    ensureDeviceRecover(body);
    return;
  }
  if (!res.ok) {
    toast(res.error || "设备设置没能写进去", "err");
    return;
  }
  fillDeviceForm(res);
  toast("已保存，正在重新连接", "ok");
  await connectDevice();
}

let devicePending = null;
let deviceRetryTimer = null;
function ensureDeviceRecover(body) {
  devicePending = body;
  if (deviceRetryTimer) return;
  deviceRetryTimer = setInterval(async () => {
    try {
      const r = await fetch("/api/device", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(devicePending || body),
      }).then((x) => x.json());
      if (r && (r.ok || r.error)) {
        fillDeviceForm(r);
        devicePending = null;
        clearInterval(deviceRetryTimer);
        deviceRetryTimer = null;
        hideOffline();
        toast("已保存，正在重新连接", "ok");
        await connectDevice();
      }
    } catch (e) { /* 助手还没回来，继续等 */ }
  }, 3000);
}

/* ---------------------------------------------------------------- 状态 */
function setState(state, text) {
  S.state = state;
  const running = state === "running" || state === "stopping";
  S.running = running;
  $("#btnStart").classList.toggle("hidden", running);
  $("#btnStop").classList.toggle("hidden", !running);
  $("#btnStart").disabled = state === "connecting" || !!S.agentReloading;
  const btnReload = $("#btnReloadAgent");
  if (btnReload) {
    btnReload.disabled = running || !!S.agentReloading || state === "connecting";
    btnReload.textContent = S.agentReloading ? "重载中…" : "重载动作";
  }
  $("#btnConnect").textContent = S.connected ? "重新连接" : "连接设备";
  const tag = $("#liveTag");
  tag.classList.toggle("running", running);
  tag.classList.toggle("on", S.connected && !running);
  tag.innerHTML = `<span class="dot"></span>${running ? "运行中" : S.connected ? "已连接" : "待机"}`;
  if (running) {
    if (!S.startedAt) S.startedAt = Date.now();
  } else {
    S.startedAt = 0;
  }
}

function setStep(text) {
  S.step = (text || "等待启动").replace(/^→\s*/, "");
  $("#statusStep").textContent = S.step;
}

function applyDevice(dev) {
  if (!dev) return;
  S.connected = !!dev.ok;
  $("#deviceText").textContent = dev.ok ? deviceLabel(dev.resolution) : "未连接";
  $("#devicePill").classList.toggle("on", !!dev.ok);
  $("#devName").textContent = (dev.name || "MuMu").replace(/^MuMu安卓设备-?/, "");
  $("#devSerial").textContent = dev.serial || "-";
  $("#devAdb").textContent = dev.adbPath || "-";
  const res = dev.resolution || [];
  $("#devRes").textContent = res[0] ? `${res[0]} × ${res[1]}` : "-";
  $("#btnConnect").textContent = dev.ok ? "重新连接" : "连接设备";
  fillDeviceForm(dev);
  setState(S.state, "");
}

function tickTimer() {
  if (!S.startedAt) { $("#statusTimer").textContent = "00:00:00"; return; }
  const s = Math.floor((Date.now() - S.startedAt) / 1000);
  const hh = String(Math.floor(s / 3600)).padStart(2, "0");
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  $("#statusTimer").textContent = `${hh}:${mm}:${ss}`;
}

/* ---------------------------------------------------------------- 日志 */
function pushLog(item, silent) {
  S.logs.push(item);
  if (S.logs.length > 500) S.logs.shift();
  if (S.onlyKey && item.level !== "focus") return;
  const box = $("#log");
  const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  const row = document.createElement("div");
  row.className = `log-row lv-${item.level || "info"}`;
  row.innerHTML = `<span class="ts">${item.ts || ""}</span><span class="msg">${escapeHtml(item.text)}</span>`;
  box.appendChild(row);
  while (box.childElementCount > 400) box.removeChild(box.firstChild);
  if (stick || silent === false) box.scrollTop = box.scrollHeight;
  if (silent) box.scrollTop = box.scrollHeight;
}

function rerenderLog() {
  const box = $("#log");
  box.innerHTML = "";
  S.logs.forEach((l) => {
    if (S.onlyKey && l.level !== "focus") return;
    const row = document.createElement("div");
    row.className = `log-row lv-${l.level || "info"}`;
    row.innerHTML = `<span class="ts">${l.ts || ""}</span><span class="msg">${escapeHtml(l.text)}</span>`;
    box.appendChild(row);
  });
  box.scrollTop = box.scrollHeight;
}

/* ---------------------------------------------------------------- 智能挂机 */
function applySettings(st) {
  if (!st) return;
  $("#autoRestart").checked = !!st.autoRestart;
  $("#soundDone").checked = !!st.soundOnDone;
  if (document.activeElement !== $("#restartMax")) $("#restartMax").value = st.restartMax ?? 5;
  if (document.activeElement !== $("#restartDelay")) $("#restartDelay").value = st.restartDelay ?? 12;
  setRestartCount(st.restartCount || 0);
}

function setRestartCount(n) {
  const el = $("#restartCount");
  if (!el) return;
  el.textContent = n ? `已重试 ${n} 次` : "未触发";
  el.classList.toggle("hot", n > 0);
}

async function saveSettings(patch) {
  // 连不上助手时不要反复报错：留住最后一次改动，恢复后补写
  for (let i = 0; i < 3; i++) {
    try {
      const r = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      }).then((x) => x.json());
      if (r && r.ok) {
        applySettings(r);
        return;
      }
    } catch (e) { /* 继续重试 */ }
    await new Promise((r) => setTimeout(r, 600 + i * 700));
  }
  pendingSettings = { ...(pendingSettings || {}), ...patch };
  ensureSettingsRecover();
}

let pendingSettings = null;
let settingsRetryTimer = null;

function ensureSettingsRecover() {
  if (settingsRetryTimer) return;
  settingsRetryTimer = setInterval(async () => {
    if (!pendingSettings) {
      clearInterval(settingsRetryTimer);
      settingsRetryTimer = null;
      return;
    }
    try {
      const r = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(pendingSettings),
      }).then((x) => x.json());
      if (r && r.ok) {
        applySettings(r);
        pendingSettings = null;
        clearInterval(settingsRetryTimer);
        settingsRetryTimer = null;
      }
    } catch (e) { /* 助手还没回来 */ }
  }, 3000);
}

function bindSettings() {
  $("#autoRestart").onchange = (e) => saveSettings({ autoRestart: e.target.checked });
  $("#soundDone").onchange = (e) => saveSettings({ soundOnDone: e.target.checked });
  $("#restartMax").onchange = (e) => saveSettings({ restartMax: Number(e.target.value) || 5 });
  $("#restartDelay").onchange = (e) => saveSettings({ restartDelay: Number(e.target.value) || 12 });
}

/* ---------------------------------------------------------------- 选将胜率浮层 */
function applyPick(st) {
  if (!st) return;
  const on = !!st.alive;
  const box = $("#pickOn");
  const tag = $("#pickState");
  if (box) box.checked = on;
  if (tag) {
    tag.textContent = on ? "面板已显示" : "未打开";
    tag.classList.toggle("hot", on);
  }
  const btn = $("#btnPickOverlay");
  if (btn) {
    btn.textContent = on ? "关闭选将胜率" : "打开选将胜率";
    btn.classList.toggle("on", on);
    btn.disabled = false;
  }
  S.pickOn = on;
}

async function refreshPick() {
  try {
    const st = await fetch("/api/pick").then((r) => r.json());
    applyPick(st);
  } catch (e) {
    /* 服务重启时忽略 */
  }
}

async function togglePick(on) {
  const box = $("#pickOn");
  if (box) box.disabled = true;
  try {
    const r = await fetch("/api/pick", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ on }),
    }).then((x) => x.json());
    applyPick(r);
    if (!r.ok) toast(r.error || "浮层没打开");
    else if (on) toast("胜率面板已打开，右键它可设置");
  } catch (e) {
    toast("操作失败");
    if (box) box.checked = !on;
  } finally {
    if (box) box.disabled = false;
  }
}

function bindPick() {
  const box = $("#pickOn");
  if (box) box.onchange = (e) => togglePick(e.target.checked);
}

/* ---------------------------------------------------------------- 顶栏：胜率表 */
function applyWinrate(st) {
  if (!st) return;
  S.winrate = { ...(S.winrate || {}), ...st };
  const lnk = $("#lnkWinrate");
  if (lnk) {
    lnk.href = S.winrate.link || "#";
    lnk.title = `左键打开官方胜率专题页（两周一更新）· 右键改链接\n${S.winrate.link || ""}`;
  }
}

async function saveWinrateLink(link) {
  try {
    const j = await fetch("/api/winrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ link }),
    }).then((r) => r.json());
    applyWinrate(j);
    if (j.ok) toast("胜率表链接已更新");
    else toast(j.error || "链接没存上", "err");
  } catch (e) {
    toast("链接没存上", "err");
  }
}

async function openWinrateFile() {
  const path = (S.winrate && S.winrate.file) || "resource/归隐名单及胜率表.xlsx";
  const btn = $("#btnWinrateFile");
  btn.disabled = true;
  try {
    const j = await fetch("/api/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    }).then((r) => r.json());
    if (j.ok) toast("归隐名单及胜率表已打开，改完记得保存");
    else toast(j.error || "打不开，检查是不是没装 Excel / WPS", "err");
  } catch (e) {
    toast("打不开表格", "err");
  } finally {
    btn.disabled = false;
  }
}

/* 更新表：一次点完 —— 读官网接口算名单，接着直接写表（旧表自动备份 .bak） */
const WR_TEXT = {
  idle: ["更新表", false],
  scan: ["识别中…", true],
  ready: ["写入中…", true],
  apply: ["写入中…", true],
  done: ["更新表", false],
  failed: ["更新表", false],
};

function applyWr(st) {
  if (!st) return;
  const prev = (S.wr && S.wr.phase) || "idle";
  S.wr = { ...(S.wr || {}), ...st };
  const phase = S.wr.phase || "idle";
  const btn = $("#btnWinrateUpdate");
  if (btn) {
    const [text, busy] = WR_TEXT[phase] || WR_TEXT.idle;
    btn.textContent = text;
    btn.disabled = busy;
    btn.classList.toggle("on", busy);
    btn.title = S.wr.msg || "读官网胜率接口 → 算名单 → 直接写进表格（旧表自动备份 .bak）";
  }
  if (phase !== prev) {
    if (phase === "done") toast("胜率表已更新");
    else if (phase === "failed") toast(S.wr.msg || "更新失败，看运行日志", "err");
  }
}

async function refreshWr() {
  try {
    applyWr(await fetch("/api/wr").then((r) => r.json()));
  } catch (e) { /* 服务重启时忽略 */ }
}

async function postWr(action) {
  try {
    const j = await fetch("/api/wr", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    }).then((r) => r.json());
    applyWr(j);
    if (!j.ok) toast(j.error || "跑不起来", "err");
  } catch (e) {
    toast("跑不起来", "err");
  }
}

function updateWinrate() {
  const phase = (S.wr && S.wr.phase) || "idle";
  if (phase === "scan" || phase === "apply" || phase === "ready") return;
  if (!window.confirm("读官网本期胜率并直接写进表格（旧表自动备份 .bak）。开始？")) return;
  postWr("update");
}

function bindWinrate() {
  const lnk = $("#lnkWinrate");
  const file = $("#btnWinrateFile");
  const pick = $("#btnPickOverlay");
  const edit = $("#btnWinrateLink");
  const upd = $("#btnWinrateUpdate");
  if (file) file.onclick = openWinrateFile;
  if (upd) upd.onclick = updateWinrate;
  if (pick) pick.onclick = async () => {
    pick.disabled = true;
    try { await togglePick(!S.pickOn); } finally { pick.disabled = false; }
  };
  if (edit) edit.onclick = () => {
    const cur = (S.winrate && S.winrate.link) || "";
    const next = window.prompt("官方胜率表链接（换新一期就贴这里）", cur);
    if (next === null) return;
    saveWinrateLink(next.trim());
  };
  if (lnk) {
    lnk.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      if (edit) edit.click();          // 右键也能改，和「改链接」一个入口
    });
  }
}

/* ---------------------------------------------------------------- SSE */
function openStream() {
  const es = new EventSource("/api/events");
  es.addEventListener("log", (e) => pushLog(JSON.parse(e.data)));
  es.addEventListener("state", (e) => {
    const d = JSON.parse(e.data);
    setState(d.state, d.text);
  });
  es.addEventListener("step", (e) => setStep(JSON.parse(e.data).text));
  es.addEventListener("agent", (e) => {
    const d = JSON.parse(e.data);
    S.agentReloading = !!d.reloading;
    setState(S.state, "");
  });
  es.addEventListener("settings", (e) => applySettings(JSON.parse(e.data)));
  es.addEventListener("device", (e) => {
    const d = JSON.parse(e.data);
    S.connected = d.ok;
    $("#devicePill").classList.toggle("on", d.ok);
    $("#deviceText").textContent = d.ok ? deviceLabel(d.resolution) : "未连接";
    $("#btnConnect").textContent = d.ok ? "重新连接" : "连接设备";
    const r = d.resolution || [];
    if (r[0]) $("#devRes").textContent = `${r[0]} × ${r[1]}`;
    if (d.ok) { S.hasFrame = false; }
    setState(S.state, "");
  });
  es.onerror = () => {
    setTimeout(() => { es.close(); openStream(); }, 2000);
  };
}

/* ---------------------------------------------------------------- 画面 */
async function pollFrame() {
  if (!S.frameBusy) {
    S.frameBusy = true;
    try {
      const resp = await fetch(`/api/frame?t=${Date.now()}`);
      if (resp.status === 200) {
        const blob = await resp.blob();
        if (blob.size > 1000) {
          const url = URL.createObjectURL(blob);
          const img = $("#screen");
          const old = img.dataset.url;
          img.onload = () => {
            if (old) URL.revokeObjectURL(old);
            $(".screen").classList.add("has-frame");
          };
          img.dataset.url = url;
          img.src = url;
        }
      }
    } catch (e) { /* ignore */ }
    S.frameBusy = false;
  }
  setTimeout(pollFrame, S.running ? 320 : 700);
}

/* ---------------------------------------------------------------- 工具 */
function escapeHtml(str) {
  return String(str ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function deviceLabel(res) {
  const r = res || [];
  return r[0] ? `已连接 · ${r[0]}×${r[1]}` : "已连接";
}

function firstLine(text) {
  return String(text || "").split("\n")[0];
}

function toast(msg, kind) {
  const el = document.createElement("div");
  el.className = "toast " + (kind || "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 2800);
}

/* ---------------------------------------------------------------- 事件绑定 */
$("#btnStart").onclick = startTask;
$("#btnStop").onclick = stopTask;
$("#btnReloadAgent").onclick = restartAgent;
$("#btnConnect").onclick = connectDevice;
$("#btnReconnect").onclick = connectDevice;
$("#btnDevSet").onclick = () => openDevSet();
$("#btnDetect").onclick = detectDevice;
$("#btnSaveDev").onclick = saveDevice;
$("#btnClear").onclick = () => { S.logs = []; $("#log").innerHTML = ""; };
$("#onlyKey").onchange = (e) => { S.onlyKey = e.target.checked; rerenderLog(); };
$("#btnQuit").onclick = async () => {
  await commitSave();
  await fetch("/api/shutdown", { method: "POST" });
  window.close();
  document.body.innerHTML = `<div style="display:grid;place-items:center;height:100vh;color:#8d96a9;font-family:sans-serif">已退出，可关闭此窗口</div>`;
};
window.addEventListener("beforeunload", () => {
  // 只补发未提交的设置。**不要**在这里调 /api/shutdown：
  // F5 刷新、点链接都会触发 beforeunload，一 beacon 就把助手和正在跑的任务一起关掉
  // （2026-12-13 用户「设置一直保存失败」就是它把服务关了之后留下的空壳页面）。
  // 真要退出用右下角「退出」按钮；关窗口由 main.py 监听窗口句柄来做。
  flushSave();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) startTask();
  // Esc 以前会直接停任务：按一下 Esc 就把正在跑的日常/千里停掉，太容易误触，去掉。
});

init();

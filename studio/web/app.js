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
  weights: {},
  weightsMeta: [],
  weightsDefault: {},
  weightsPresets: [],
  scoreFeifei: { boost: 0 },
  scoreBlacklist: {},
  scoreRecords: { run: "", started: "", items: [] },
  activePresetSlot: (() => {
    try { return Number(localStorage.getItem("mjsWeightsSlot")) || 0; } catch (e) { return 0; }
  })(),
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
  openStream();
  pollFrame();
  setInterval(tickTimer, 1000);
  if (location.hash === "#score") openWeightsPage();   // 支持 #score 直达「千里选点偏好」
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
  // 只有「千里总入口」这套配置用到事件权重与事件选项偏好，其他任务隐藏入口
  $("#btnWeights").classList.toggle("hidden", (task.entry || "") !== "千里总入口");
  if (window.EventPrefs) window.EventPrefs.syncEntry(task);
  // 导入/导出配置目前只做「无尽千里单骑」
  $("#taskIoBtns").classList.toggle("hidden", task.name !== TASK_IO_NAME);
  renderForm(task);
}

/* ---------------------------------------------------------------- 二级页面：事件选项权重 */
let weightsSaveTimer = null;

async function openWeightsPage() {
  await commitSave();     // 先把主表单里还没提交的改动落盘，避免旧黑名单/旧名单盖掉表格
  $("#weightsPage").classList.remove("hidden");
  loadWeights();
}

function closeWeightsPage() {
  $("#weightsPage").classList.add("hidden");
}

async function loadWeights() {
  try {
    const d = await fetch("/api/score").then((r) => r.json());
    if (!d.ok) throw new Error(d.error || "读取评分表失败");
    S.weights = d.weights || {};
    S.weightsDefault = d.default || {};
    S.weightsMeta = d.meta || [];
    S.weightsPresets = d.presets || [];
    S.scoreFeifei = d.feifei || { boost: 0 };
    S.scoreBlacklist = d.blacklist || {};
    S.scoreRecords = d.records || { run: "", started: "", items: [] };
    const meta = $("#scoreTableMeta");
    if (meta && d.table) meta.textContent = `当前表：${d.table.name}`;
    renderPresets();
    renderWeights();
    renderFeifei();
    renderBlacklist();
    renderPickRecords();
  } catch (e) {
    toast("读取评分表失败：" + e.message, "err");
  }
}

function sameWeightSet(a, b) {
  if (!a || !b) return false;
  const ka = Object.keys(a);
  if (ka.length !== Object.keys(b).length) return false;
  return ka.every((k) => Number(a[k]) === Number(b[k]));
}

function markActivePresetSlot(slot) {
  S.activePresetSlot = Number(slot) || 0;
  try {
    if (S.activePresetSlot) localStorage.setItem("mjsWeightsSlot", String(S.activePresetSlot));
    else localStorage.removeItem("mjsWeightsSlot");
  } catch (e) { /* 隐私模式等忽略 */ }
}

function activeWeightsSlot() {
  const presets = S.weightsPresets || [];
  const pinned = presets.find((p) => p.slot === S.activePresetSlot);
  if (pinned && sameWeightSet(pinned.weights, S.weights)) return pinned.slot;
  // 记住的那套对不上了（手动改过 / 被清空）：清掉记忆，再按内容找
  if (S.activePresetSlot) markActivePresetSlot(0);
  const hit = presets.find((p) => sameWeightSet(p.weights, S.weights));
  return hit ? hit.slot : 0;
}

function syncWeightsTheme() {
  const page = $("#weightsPage");
  if (!page) return;
  [1, 2, 3].forEach((n) => page.classList.remove("preset-slot-" + n));
  const slot = activeWeightsSlot();
  if (slot) page.classList.add("preset-slot-" + slot);
}

function renderPresets() {
  const box = $("#weightsPresets");
  box.innerHTML = "";
  const title = document.createElement("div");
  title.className = "presets-title";
  title.textContent = "预设方案（3 套，可自定义名称，点「应用」立即切换）";
  box.appendChild(title);
  const row = document.createElement("div");
  row.className = "presets-row";
  const curSlot = activeWeightsSlot();
  (S.weightsPresets || []).forEach((p) => {
    // 两套内容一样时（比如把当前权重又存了一份），只高亮最近「应用 / 存当前」的那一套
    const same = p.slot === curSlot;
    const card = document.createElement("div");
    card.className = "preset-card preset-slot-" + p.slot + (same ? " active" : "");
    card.innerHTML = `
      <div class="preset-top">
        <span class="preset-badge" title="预设 ${p.slot}">${p.slot}</span>
        <input class="preset-name" type="text" maxlength="20" value="${escapeHtml(p.name)}" />
        <span class="preset-time">${same ? "当前 · " : ""}${p.saved_at ? escapeHtml(p.saved_at) : "未保存"}</span>
      </div>
      <div class="preset-btns">
        <button class="btn mini p-save" type="button" title="把页面当前权重存到这一套">存当前</button>
        <button class="btn mini p-apply" type="button" title="应用这一套并立即生效" ${p.weights ? "" : "disabled"}>应用</button>
        <button class="btn mini p-del" type="button" title="清空这一套" ${p.weights ? "" : "disabled"}>清空</button>
      </div>`;
    card.querySelector(".p-save").onclick = () => presetOp("save", p.slot);
    card.querySelector(".p-apply").onclick = () => presetOp("apply", p.slot);
    card.querySelector(".p-del").onclick = () => presetOp("delete", p.slot);
    card.querySelector(".preset-name").onchange = (e) => {
      const nm = e.target.value.trim();
      if (nm && nm !== p.name) presetOp("rename", p.slot, nm);
    };
    row.appendChild(card);
  });
  box.appendChild(row);
  syncWeightsTheme();
}

async function presetOp(action, slot, name) {
  clearTimeout(weightsSaveTimer);
  const body = { preset: { action: action === "rename" ? "save" : action, slot } };
  if (action === "save") { body.preset.weights = S.weights; body.preset.name = name; }
  if (action === "rename") { body.preset.name = name; }
  try {
    const r = await fetch("/api/weights", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then((res) => res.json());
    if (!r.ok) {
      toast("预设操作失败：" + (r.error || "未知错误"), "err");
      return;
    }
    S.weightsPresets = r.presets || S.weightsPresets;
    if (action === "apply") S.weights = r.weights || S.weights;
    if (action === "apply" || action === "save") markActivePresetSlot(slot);
    if (action === "delete" && S.activePresetSlot === slot) markActivePresetSlot(0);
    renderPresets();
    if (action === "apply") renderWeights();
    const msg = { save: "已保存到预设", apply: "已应用预设，立即生效", delete: "已清空预设", rename: "已重命名预设" }[action];
    toast(`${msg} ${slot}`, "ok");
  } catch (e) {
    toast("预设操作失败：" + e.message, "err");
  }
}

function fallbackWeightGroup(key) {
  if (key.startsWith("node_")) return "地图节点选择（事件节点表一级评分）";
  if (key.startsWith("attr_")) return "战役属性（左列增加，右列减少）";
  if (key.startsWith("hp_")) return "3 体力（每 1 点）";
  if (key.startsWith("deck_")) return "4 牌堆加牌（每张）";
  if (key.startsWith("option_money_")) return "5 太平百钱";
  if (key.startsWith("cost_")) return "7 代价词（同一条取最重，不叠加）";
  if (key === "option_veto_score") return "8 否决 / 黑名单（一律 −100）";
  return "6 固定动作（每项）";
}

function makeWeightCard([key, label, def, lo, hi, desc]) {
  const cur = S.weights[key] ?? def;
  const card = document.createElement("div");
  card.className = "w-card" + (cur !== def ? " changed" : "");
  card.title = desc;
  card.innerHTML = `
    <div class="w-name">${escapeHtml(label)}</div>
    <input class="w-input" type="number" min="${lo}" max="${hi}" step="1" value="${cur}" />
    <div class="w-default"></div>`;
  const input = card.querySelector(".w-input");
  const defEl = card.querySelector(".w-default");
  const refreshDefault = () => {
    const changed = Number(input.value) !== def;
    card.classList.toggle("changed", changed);
    defEl.textContent = changed ? "已改" : `默认 ${def}`;
  };
  refreshDefault();
  input.oninput = () => {
    const v = Number(input.value);
    if (input.value.trim() === "" || !Number.isFinite(v)) return;
    S.weights[key] = Math.max(lo, Math.min(hi, Math.trunc(v)));
    refreshDefault();
    clearTimeout(weightsSaveTimer);
    weightsSaveTimer = setTimeout(() => saveWeights(true), 600);
  };
  input.onkeydown = (e) => { if (e.key === "Enter") saveWeights(false); };
  return card;
}

function renderWeights() {
  const grid = $("#weightsGrid");
  grid.innerHTML = "";
  const order = [];
  const groups = {};
  S.weightsMeta.forEach((it) => {
    const key = it[0];
    let group = it[6] || "";
    let layout = it[7] || "grid";
    // 属性增加 / 属性减少合成一组：左列增加、右列减少
    if (key.startsWith("attr_")) {
      group = "战役属性（左列增加，右列减少）";
      layout = "attr2";
    }
    if (!group) group = fallbackWeightGroup(key);
    if (!groups[group]) {
      groups[group] = { title: group, layout, items: [] };
      order.push(group);
    }
    groups[group].items.push(it);
  });
  order.forEach((gname) => {
    const g = groups[gname];
    const cap = document.createElement("div");
    cap.className = "w-group";
    cap.textContent = g.title;
    grid.appendChild(cap);
    if (g.layout === "attr2") {
      const box = document.createElement("div");
      box.className = "w-attr-cols";
      const adds = g.items.filter(([k]) => k.endsWith("_add"));
      const subs = g.items.filter(([k]) => k.endsWith("_sub"));
      [[adds, "属性增加"], [subs, "属性减少"]].forEach(([list, subTitle]) => {
        const col = document.createElement("div");
        col.className = "w-attr-col";
        const h = document.createElement("div");
        h.className = "w-subhead";
        h.textContent = subTitle;
        col.appendChild(h);
        list.forEach((it) => col.appendChild(makeWeightCard(it)));
        box.appendChild(col);
      });
      grid.appendChild(box);
    } else {
      const wrap = document.createElement("div");
      wrap.className = "w-subgrid";
      g.items.forEach((it) => wrap.appendChild(makeWeightCard(it)));
      grid.appendChild(wrap);
    }
  });
  syncWeightsTheme();
}

/* 朏朏选取设置：只设「先拿几次」；拿取顺序固定 先战斗后商店（N=0 即 战斗→商店）（写 rules 表 + profile.node_feifei_boost） */
function renderFeifei() {
  const bst = $("#feifeiBoost");
  if (!bst) return;
  const f = S.scoreFeifei || {};
  if (document.activeElement !== bst) bst.value = String(f.boost ?? 0);
  if (!bst.dataset.bound) {
    bst.dataset.bound = "1";
    bst.onkeydown = (e) => { if (e.key === "Enter") saveFeifei(); };
  }
}

async function saveFeifei() {
  const bst = $("#feifeiBoost");
  let boost = Number((bst && bst.value) || 0);
  if (!Number.isFinite(boost)) boost = 0;
  boost = Math.max(0, Math.min(3, Math.trunc(boost)));
  clearTimeout(saveTimer); saveTimer = null; saveSnapshot = null;
  try {
    const r = await fetch("/api/score/feifei", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ boost }),
    }).then((x) => x.json());
    if (!r.ok) { toast("保存朏朏设置失败：" + (r.error || "未知错误"), "err"); return; }
    S.scoreFeifei = { ...(S.scoreFeifei || {}), boost: r.boost ?? boost };
    if (bst) bst.value = String(r.boost ?? boost);
    updateTaskValue("node_feifei_boost", String(r.boost ?? boost));
    toast(`朏朏设置已保存：先拿 ${r.boost ?? boost} 次伙伴概率（已写回评分表）`, "ok");
  } catch (e) {
    toast("保存朏朏设置失败：" + e.message, "err");
  }
}

/* 最近一局拿取记录：只读展示 studio/logs/拿取记录.jsonl 里最后一局 */
function renderPickRecords() {
  const list = $("#pickRecordList");
  const meta = $("#pickRecordMeta");
  if (!list) return;
  const r = S.scoreRecords || {};
  const items = (r.items || []).filter((x) => x.kind && x.kind !== "局开始");
  if (meta) meta.textContent = r.run ? `（${r.run} · 共 ${items.length} 条）` : "";
  if (!items.length) {
    list.innerHTML = `<div class="pick-record-empty">本局还没有拿取记录（开新局后每拿到信物 / 战令 / 朏朏 会记一条）</div>`;
    return;
  }
  list.innerHTML = items.map((x) => {
    const fl = x.floor ? `<span class="pr-floor">第${escapeHtml(String(x.floor))}层</span>` : "";
    const ts = String(x.ts || "").slice(11, 19);
    return `<div class="pr-row"><span class="pr-ts">${escapeHtml(ts)}</span>${fl}`
      + `<span class="pr-kind">${escapeHtml(String(x.kind || ""))}</span>`
      + `<span class="pr-item">${escapeHtml(String(x.item || ""))}</span>`
      + (x.detail ? `<span class="pr-detail">${escapeHtml(String(x.detail))}</span>` : "")
      + `</div>`;
  }).join("");
}

/* 黑名单：保存后写回 profile + 同步评分表（赠礼命中格直接 -100） */
function renderBlacklist() {
  const b = S.scoreBlacklist || {};
  const map = {
    blkXinwu: "block_xinwu", blkZizhu: "block_zizhu", blkChiyuan: "block_chiyuan",
    blkBattle: "block_battle_heroes", blkManu: "block_manu_skills",
  };
  Object.entries(map).forEach(([id, key]) => {
    const el = $("#" + id);
    if (el && document.activeElement !== el) el.value = b[key] || "";
  });
}

async function saveBlacklist() {
  const body = {
    block_xinwu: ($("#blkXinwu").value || "").trim(),
    block_zizhu: ($("#blkZizhu").value || "").trim(),
    block_chiyuan: ($("#blkChiyuan").value || "").trim(),
    block_battle_heroes: ($("#blkBattle").value || "").trim(),
    block_manu_skills: ($("#blkManu").value || "").trim(),
  };
  clearTimeout(saveTimer); saveTimer = null; saveSnapshot = null;
  try {
    const r = await fetch("/api/score/blacklist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then((x) => x.json());
    if (!r.ok) { toast("保存黑名单失败：" + (r.error || "未知错误"), "err"); return; }
    S.scoreBlacklist = r.blacklist || body;
    renderBlacklist();
    Object.entries(S.scoreBlacklist).forEach(([k, v]) => updateTaskValue(k, v));
    const n = (r.changed || []).length;
    toast(`黑名单已保存${n ? `，已同步评分表 ${n} 处（命中 -100）` : "（评分表已是最新）"}`, "ok");
  } catch (e) {
    toast("保存黑名单失败：" + e.message, "err");
  }
}

function updateTaskValue(key, val) {
  const t = S.tasks.find((x) => x.name === "无尽千里单骑");
  if (!t) return;
  t.values = { ...(t.values || {}), [key]: val };
  if (S.current === "无尽千里单骑") {
    S.values = { ...(S.values || {}), [key]: val };
    renderForm(t);   // 主表单跟着刷新，避免旧值在下次自动保存时写回去
  }
}

async function saveWeights(silent) {
  clearTimeout(weightsSaveTimer);
  try {
    const r = await fetch("/api/weights", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ weights: S.weights }),
    }).then((res) => res.json());
    if (!r.ok) {
      toast("保存评分失败：" + (r.error || "未知错误"), "err");
      return;
    }
    S.weights = r.weights || S.weights;
    S.weightsPresets = r.presets || S.weightsPresets;
    renderPresets();
    renderWeights();
    if (!silent) toast("评分已写回评分表，下一次判定即按新值", "ok");
  } catch (e) {
    toast("保存评分失败：" + e.message, "err");
  }
}

async function resetWeights() {
  clearTimeout(weightsSaveTimer);
  try {
    const r = await fetch("/api/weights", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reset: true }),
    }).then((res) => res.json());
    if (!r.ok) {
      toast("恢复默认失败：" + (r.error || "未知错误"), "err");
      return;
    }
    S.weights = r.weights || {};
    S.weightsPresets = r.presets || S.weightsPresets;
    renderPresets();
    renderWeights();
    toast("已恢复默认评分并写回评分表", "ok");
  } catch (e) {
    toast("恢复默认失败：" + e.message, "err");
  }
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
  try {
    const r = await fetch("/api/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task, values }),
    }).then((r) => r.json());
    if (!r.ok) {
      toast("设置没能保存，请重试", "err");
      return;
    }
    const t = S.tasks.find((x) => x.name === task);
    if (t) t.values = { ...values };   // 同步内存副本，切走再切回来不丢
    if (flash) {
      flash.classList.remove("saved-flash");
      void flash.offsetWidth;
      flash.classList.add("saved-flash");
      setTimeout(() => flash.classList.remove("saved-flash"), 1000);
    }
  } catch (e) {
    toast("设置没能保存，请重试", "err");
  }
}

// 关窗口/刷新前，把还没提交的那一次用 beacon 补发
function flushSave() {
  if (!saveSnapshot) return;
  clearTimeout(saveTimer);
  saveTimer = null;
  try {
    const blob = new Blob(
      [JSON.stringify({ task: saveTaskName, values: saveSnapshot })],
      { type: "application/json" }
    );
    navigator.sendBeacon("/api/save", blob);
    saveSnapshot = null;
  } catch (e) { /* 关窗口时无暇处理 */ }
}

/* ---------------------------------------------------------------- 设置表单 */
// 数字设置项并进对应开关行（「战斗中做日常」+ 间隔、「允许使用军令状」+ 上限 等）。
// interface.json 里也配了 inline_with；这里留一份兜底，服务端没重启时刷新页面也能生效。
const INLINE_WITH_FALLBACK = {
  "战斗日常间隔": "战斗中做日常",
  "军令状使用上限": "允许使用军令状",
  "整理背包间隔": "自动整理背包",
  "检查间隔": "麒麟扫荡（未实装）",
};

function renderForm(task) {
  const form = $("#form");
  form.innerHTML = "";
  if (!task.options || !task.options.length) {
    form.innerHTML = `<div class="panel-sub">该任务没有可配置项，直接点击「开始任务」即可。</div>`;
    return;
  }
  const names = new Set(task.options.map((o) => o.name));
  const inlineKids = {};
  task.options.forEach((opt) => {
    const parent = opt.inlineWith || INLINE_WITH_FALLBACK[opt.name] || "";
    if (parent && names.has(parent)) (inlineKids[parent] = inlineKids[parent] || []).push(opt);
  });
  const inlined = new Set(Object.values(inlineKids).flat());
  let lastGroup = "";
  task.options.forEach((opt) => {
    if (inlined.has(opt)) return;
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
      form.appendChild(switchRow(opt, inlineKids[opt.name] || []));
    } else {
      opt.inputs.forEach((f) => form.appendChild(inputField(f, opt)));
    }
  });
}

/* 开关行右侧的数字输入框（如「间隔(场)」「上限(张)」），和开关同一行 */
function inlineField(f, opt) {
  const box = document.createElement("label");
  box.className = "inline-field";
  box.title = f.description || (opt && opt.description) || "";
  const cap = document.createElement("span");
  cap.textContent = f.label;
  const input = document.createElement("input");
  input.type = "text";
  input.value = S.values[f.name] ?? f.default ?? "";
  input.spellcheck = false;
  input.dataset.key = f.name;
  input.oninput = () => { S.values[f.name] = input.value; scheduleSave(input); };
  input.onblur = () => { commitSave(); };
  box.append(cap, input);
  return box;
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

function switchRow(opt, extras) {
  const row = document.createElement("div");
  row.className = "switch-row";
  const text = document.createElement("div");
  text.className = "switch-text";
  text.innerHTML = `<div class="s-label">${escapeHtml(opt.label)}</div>
    <div class="s-desc">${escapeHtml(opt.description || "")}</div>`;
  const sw = document.createElement("div");
  const isOn = () => (S.values[opt.name] ?? opt.defaultCase) === (opt.cases[0] ? opt.cases[0].name : "Yes");
  sw.className = "switch" + (isOn() ? " on" : "");
  sw.dataset.option = opt.name;
  sw.title = opt.cases.map((c) => c.label).join(" / ");
  sw.onclick = () => {
    const on = !sw.classList.contains("on");
    sw.classList.toggle("on", on);
    const target = on ? opt.cases[0] : (opt.cases[1] || opt.cases[0]);
    S.values[opt.name] = target ? target.name : "";
    scheduleSave(sw);
  };
  const side = document.createElement("div");
  side.className = "switch-side";
  (extras || []).forEach((extra) => {
    (extra.inputs || []).forEach((f) => side.appendChild(inlineField(f, extra)));
  });
  side.appendChild(sw);
  row.append(text, side);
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
  const res = await fetch("/api/device", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then((r) => r.json());
  if (!res.ok) {
    toast("保存失败", "err");
    return;
  }
  fillDeviceForm(res);
  toast("已保存，正在重新连接", "ok");
  await connectDevice();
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
  if ($("#selfhealEnabled")) $("#selfhealEnabled").checked = st.selfhealEnabled !== false;
  if ($("#selfhealAfter") && document.activeElement !== $("#selfhealAfter")) $("#selfhealAfter").value = st.selfhealAfter ?? 3;
  setRestartCount(st.restartCount || 0);
  setSelfhealCount(st.selfhealCount || 0);
}

function setRestartCount(n) {
  const el = $("#restartCount");
  if (!el) return;
  el.textContent = n ? `已重试 ${n} 次` : "未触发";
  el.classList.toggle("hot", n > 0);
}

function setSelfhealCount(n) {
  const el = $("#selfhealCount");
  if (!el) return;
  el.hidden = !n;
  el.textContent = n ? `已脱困 ${n} 次` : "";
  el.classList.toggle("hot", n > 0);
}

async function saveSettings(patch) {
  try {
    const r = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }).then((x) => x.json());
    if (r && r.ok) applySettings(r);
    else toast("设置没保存上");
  } catch (e) {
    toast("设置没保存上");
  }
}

function bindSettings() {
  $("#autoRestart").onchange = (e) => saveSettings({ autoRestart: e.target.checked });
  $("#soundDone").onchange = (e) => saveSettings({ soundOnDone: e.target.checked });
  $("#restartMax").onchange = (e) => saveSettings({ restartMax: Number(e.target.value) || 5 });
  $("#restartDelay").onchange = (e) => saveSettings({ restartDelay: Number(e.target.value) || 12 });
  if ($("#selfhealEnabled")) $("#selfhealEnabled").onchange = (e) => saveSettings({ selfhealEnabled: e.target.checked });
  if ($("#selfhealAfter")) $("#selfhealAfter").onchange = (e) => saveSettings({ selfhealAfter: Number(e.target.value) || 3 });
  $("#btnOpenLogs").onclick = () => openFolder("agent/logs", "日志文件夹已打开", "#btnOpenLogs");
  $("#btnOpenRewards").onclick = () => openFolder("agent/logs/奖励", "奖励文件夹已打开", "#btnOpenRewards");
}

async function openFolder(path, okMsg, sel) {
  const btn = $(sel);
  btn.disabled = true;
  try {
    const j = await fetch("/api/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, folder: true }),
    }).then((r) => r.json());
    if (j.ok) toast(okMsg);
    else toast(j.error || "打不开文件夹", "err");
  } catch (e) {
    toast("打不开文件夹", "err");
  } finally {
    btn.disabled = false;
  }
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
  es.addEventListener("ordersOff", (e) => {
    const { task } = JSON.parse(e.data);
    const key = "允许使用军令状";
    const target = S.tasks.find((t) => t.name === task);
    if (target) target.values[key] = "No";
    if (saveTaskName === task && saveSnapshot) saveSnapshot[key] = "No";
    if (S.current === task) {
      S.values[key] = "No";
      document.querySelector('#form [data-option="允许使用军令状"]')?.classList.remove("on");
    }
  });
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

/* ---------------------------------------------------------------- 无尽千里单骑：配置导入 / 导出 */
const TASK_IO_NAME = "无尽千里单骑";

async function exportTaskConfig() {
  const task = S.tasks.find((t) => t.name === TASK_IO_NAME);
  if (!task) return;
  try {
    // 先把界面上还没落盘的参数改动收齐并保存，保证导出的就是当前界面看到的值
    if (S.current === TASK_IO_NAME) {
      clearTimeout(saveTimer);
      saveTimer = null;
      saveSnapshot = null;
      const cur = collectValues();
      const sv = await fetch("/api/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ task: TASK_IO_NAME, values: cur }),
      }).then((r) => r.json());
      if (!sv.ok) { toast("导出前保存当前设置失败，请重试", "err"); return; }
      S.values = { ...cur };
      task.values = { ...cur };
    }
    // 权重若有未触发的防抖保存，一并先写盘再取服务端最新值
    clearTimeout(weightsSaveTimer);
    if (Object.keys(S.weights || {}).length) {
      await fetch("/api/weights", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ weights: S.weights }),
      });
    }
    const wd = await fetch("/api/weights").then((r) => r.json());
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    const payload = {
      app: "名将杀助手",
      type: TASK_IO_NAME,
      version: 1,
      exported_at: stamp,
      task: TASK_IO_NAME,
      values: { ...task.values },
      weights: wd.weights || {},
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${TASK_IO_NAME}配置_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast(`已导出：任务参数 ${Object.keys(payload.values).length} 项 + 权重 ${Object.keys(payload.weights).length} 项`, "ok");
  } catch (e) {
    toast("导出失败：" + e.message, "err");
  }
}

async function importTaskConfig(file) {
  if (!file) return;
  let data;
  try {
    data = JSON.parse(await file.text());
  } catch (e) {
    toast("导入失败：文件不是有效的 JSON", "err");
    return;
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    toast("导入失败：文件内容格式不对", "err");
    return;
  }
  if (data.task && data.task !== TASK_IO_NAME) {
    toast(`导入失败：这是「${data.task}」的配置，不是无尽千里单骑`, "err");
    return;
  }
  let rawVals = data.values;
  if ((!rawVals || typeof rawVals !== "object" || Array.isArray(rawVals)) && data["选将"] !== undefined) {
    rawVals = data;   // 兼容只含参数字典的旧文件
  }
  if (!rawVals || typeof rawVals !== "object" || Array.isArray(rawVals)) {
    toast("导入失败：文件里找不到任务参数 values", "err");
    return;
  }
  const cleanVals = {};
  Object.entries(rawVals).forEach(([k, v]) => {
    if (!k) return;
    if (typeof v === "string") cleanVals[k] = v;
    else if (typeof v === "number" || typeof v === "boolean") cleanVals[k] = String(v);
  });
  const hasWeights = !!(data.weights && typeof data.weights === "object" && !Array.isArray(data.weights) && Object.keys(data.weights).length);
  const wCount = hasWeights ? Object.keys(data.weights).length : 0;
  const tip = `确定把这份配置导入「${TASK_IO_NAME}」吗？\n\n· 任务参数：${Object.keys(cleanVals).length} 项\n· 权重设置：${hasWeights ? wCount + " 项（立即热生效）" : "文件未包含，保持不变"}\n\n会覆盖当前对应项（任务参数下次点「开始任务」生效）。`;
  if (!window.confirm(tip)) return;

  try {
    const task = S.tasks.find((t) => t.name === TASK_IO_NAME);
    if (!task) return;
    // 先写权重，失败则整体中止、不动任务参数，避免只导一半
    if (hasWeights) {
      clearTimeout(weightsSaveTimer);
      const wr = await fetch("/api/weights", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ weights: data.weights }),
      }).then((r) => r.json());
      if (!wr.ok) {
        toast("导入失败，权重未通过校验：" + (wr.error || "未知错误"), "err");
        return;
      }
      S.weights = wr.weights || data.weights;
    }
    // 清掉还没提交的自动保存快照，防止旧值把刚导入的值覆盖回去
    clearTimeout(saveTimer);
    saveTimer = null;
    saveSnapshot = null;

    const merged = { ...(task.values || {}), ...cleanVals };
    const sv = await fetch("/api/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task: TASK_IO_NAME, values: merged }),
    }).then((r) => r.json());
    if (!sv.ok) {
      toast("任务参数写入失败，请重试", "err");
      return;
    }
    task.values = { ...merged };
    if (S.current === TASK_IO_NAME) {
      S.values = { ...merged };
      renderForm(task);
    }
    if (hasWeights) await loadWeights();   // 同步权重页卡片显示（若打开着也是最新）
    toast(`已导入：任务参数 ${Object.keys(cleanVals).length} 项${hasWeights ? " + 权重 " + wCount + " 项（已生效）" : ""}`, "ok");
  } catch (e) {
    toast("导入失败：" + e.message, "err");
  }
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
$("#btnWeights").onclick = openWeightsPage;
$("#btnXinwuTable").onclick = openXinwuPage;
$("#btnPetTable").onclick = openPetPage;
$("#btnExportTask").onclick = exportTaskConfig;
$("#btnImportTask").onclick = () => $("#importTaskFile").click();
$("#importTaskFile").onchange = (e) => {
  const f = e.target.files && e.target.files[0];
  importTaskConfig(f);
  e.target.value = "";   // 清空以便连续选同一个文件也能再次触发
};
$("#btnWeightsBack").onclick = closeWeightsPage;
$("#btnWeightsReset").onclick = resetWeights;
$("#btnWeightsSave").onclick = () => saveWeights(false);
$("#btnFeifeiSave").onclick = saveFeifei;
$("#btnBlacklistSave").onclick = saveBlacklist;
$("#btnPickRecRefresh").onclick = loadWeights;
$("#btnQuit").onclick = async () => {
  await commitSave();
  await fetch("/api/shutdown", { method: "POST" });
  window.close();
  document.body.innerHTML = `<div style="display:grid;place-items:center;height:100vh;color:#8d96a9;font-family:sans-serif">已退出，可关闭此窗口</div>`;
};
// 关掉任意一个助手网页窗口都不再停掉整个服务，也不在 unload 时补发设置
// （多窗口叠开或误关窗口时不再打断挂机、不再把界面配置刷空）；
// 只有显式点「退出」按钮才走 /api/shutdown。
if ($("#btnConsole")) {
  $("#btnConsole").onclick = openConsoleModal;
  $("#btnConsoleClose").onclick = closeConsoleModal;
  $("#btnConsoleRun").onclick = runConsoleCode;
  $("#btnConsoleClear").onclick = () => {
    $("#consoleOut").textContent = "（暂无输出）";
    $("#consoleOut").className = "console-out";
    $("#consoleStatus").textContent = "";
    $("#consoleStatus").className = "console-status";
  };
  $("#consoleModal").addEventListener("mousedown", (e) => {
    if (e.target === $("#consoleModal")) closeConsoleModal();
  });
  $("#consoleFilter").addEventListener("input", renderConsoleMenu);
  $("#btnConsoleRefresh").onclick = loadConsoleMenu;
  $("#consoleMenuList").addEventListener("click", (e) => {
    const fill = e.target.closest("[data-fill]");
    if (fill) {
      const code = $("#consoleCode");
      code.value = fill.getAttribute("data-fill");
      code.focus();
      return;
    }
    const copy = e.target.closest("[data-copy]");
    if (copy) consoleCopy(copy.getAttribute("data-copy"));
  });
  $("#consoleCode").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      runConsoleCode();
    }
  });
}

if ($("#btnSelfhealRules")) {
  $("#btnSelfhealRules").onclick = openSelfhealRulesModal;
  $("#btnShRulesClose").onclick = closeSelfhealRulesModal;
  $("#btnShRulesCancel").onclick = closeSelfhealRulesModal;
  $("#btnShRulesSave").onclick = saveSelfhealRules;
  $("#btnShRuleAdd").onclick = () => addSelfhealRuleRow("", "", "");
  $("#btnShRulesReset").onclick = () => {
    $("#shRulesRows").innerHTML = "";
    addSelfhealRuleRow("十常侍蛊惑", ["蛊惑"], "handle_ten_reward");
    toast("已填入默认规则，点「保存」后生效");
  };
  $("#selfhealRulesModal").addEventListener("mousedown", (e) => {
    if (e.target === $("#selfhealRulesModal")) closeSelfhealRulesModal();
  });
}

window.addEventListener("beforeunload", () => {});
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) startTask();
  if (e.key === "Escape") {
    const cModal = $("#consoleModal");
    if (cModal && !cModal.classList.contains("hidden")) {
      closeConsoleModal();
      return;
    }
    if (!$("#weightsPage").classList.contains("hidden")) {
      closeWeightsPage();
      return;
    }
    if (!$("#eventPrefsPage").classList.contains("hidden")) {
      closeEventPrefsPage();
      return;
    }
    if (S.running) stopTask();
  }
});

async function saveSelfhealRules() {
  const rules = [];
  for (const row of document.querySelectorAll("#shRulesRows .sh-row")) {
    const name = row.querySelector(".sh-c-name").value.trim();
    const kws = row.querySelector(".sh-c-kws").value.trim();
    const action = row.querySelector(".sh-c-act").value.trim();
    if (!name && !kws && !action) continue;
    rules.push({ name, all_of: kws, action });
  }
  try {
    const r = await fetch("/api/selfheal_rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rules }),
    }).then((x) => x.json());
    if (r && r.ok) {
      toast(`内置脱困规则已保存（${r.rules.length} 条），立即生效`, "ok");
      closeSelfhealRulesModal();
    } else {
      toast(r && r.error ? r.error : "保存失败", "err");
    }
  } catch (e) {
    toast("保存异常：" + e.message, "err");
  }
}

function _shRuleKwsText(r) {
  const k = r && r.all_of;
  if (Array.isArray(k)) return k.join(", ");
  return String(k || "");
}

function addSelfhealRuleRow(name, kws, action) {
  const box = $("#shRulesRows");
  const row = document.createElement("div");
  row.className = "sh-row";
  row.innerHTML =
    `<input type="text" class="sh-c-name" placeholder="如：十常侍蛊惑" maxlength="30" value="${escapeHtml(name || "")}" />` +
    `<input type="text" class="sh-c-kws" placeholder="如：蛊惑, 请选择" value="${escapeHtml(_shRuleKwsText({ all_of: kws }))}" />` +
    `<input type="text" class="sh-c-act" list="shActionList" placeholder="handle_ten_reward" value="${escapeHtml(action || "")}" />` +
    `<button class="btn mini" type="button" title="删除这一行">×</button>`;
  row.lastElementChild.onclick = () => row.remove();
  box.appendChild(row);
}

async function openSelfhealRulesModal() {
  try {
    const r = await fetch("/api/selfheal_rules").then((x) => x.json());
    if (!r.ok) {
      toast("读取内置脱困规则失败：" + (r.error || "未知错误"), "err");
      return;
    }
    $("#shActionList").innerHTML = (r.actions || []).map((a) => `<option value="${escapeHtml(a)}"></option>`).join("");
    $("#shRulesRows").innerHTML = "";
    (r.rules || []).forEach((it) => addSelfhealRuleRow(it.name, it.all_of, it.action));
    $("#selfhealRulesModal").classList.remove("hidden");
  } catch (e) {
    toast("读取内置脱困规则异常：" + e.message, "err");
  }
}

function closeSelfhealRulesModal() {
  $("#selfhealRulesModal").classList.add("hidden");
}

let consoleMenuGroups = [];
async function loadConsoleMenu() {
  const list = $("#consoleMenuList");
  try {
    const r = await fetch("/api/console_menu").then((x) => x.json());
    consoleMenuGroups = r.groups || [];
    renderConsoleMenu();
  } catch (e) {
    list.textContent = "加载函数菜单失败：" + e.message;
  }
}
function renderConsoleMenu() {
  const list = $("#consoleMenuList");
  const kw = ($("#consoleFilter").value || "").trim().toLowerCase();
  let html = "";
  let total = 0;
  for (const g of consoleMenuGroups) {
    const items = (g.items || []).filter((it) =>
      !kw || (it.call || "").toLowerCase().includes(kw) || (it.doc || "").toLowerCase().includes(kw)
    );
    if (!items.length) continue;
    total += items.length;
    html += `<div class="console-group-label">${escapeHtml(g.label)} (${items.length})</div>`;
    for (const it of items) {
      const call = it.call || "";
      html += `<div class="console-item">
        <div class="console-item-main">
          <div class="console-item-call" title="可手动选中复制">${escapeHtml(call)}</div>
          ${it.doc ? `<div class="console-item-doc">${escapeHtml(it.doc)}</div>` : ""}
        </div>
        <div class="console-item-btns">
          <button class="btn mini" type="button" data-fill="${escapeHtml(call)}" title="填入代码框">填入</button>
          <button class="btn mini" type="button" data-copy="${escapeHtml(call)}" title="复制到剪贴板">复制</button>
        </div>
      </div>`;
    }
  }
  list.innerHTML = html || `<div class="console-empty">${kw ? "没有匹配的函数" : "暂无可用函数"}</div>`;
}
async function consoleCopy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制：" + text.slice(0, 60), "ok");
  } catch (e) {
    // 退回到临时 textarea 选中复制
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); toast("已复制", "ok"); } catch (_) { toast("复制失败，请手动选中复制", "err"); }
    ta.remove();
  }
}
function openConsoleModal() {
  $("#consoleModal").classList.remove("hidden");
  const code = $("#consoleCode");
  if (!code.value.trim()) code.value = "app.state, backend.tasker";
  loadConsoleMenu();
  setTimeout(() => code.focus(), 30);
}
function closeConsoleModal() {
  $("#consoleModal").classList.add("hidden");
}
async function runConsoleCode() {
  const code = $("#consoleCode").value;
  const out = $("#consoleOut");
  const status = $("#consoleStatus");
  status.textContent = "执行中…";
  status.className = "console-status";
  try {
    const r = await fetch("/api/console", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    }).then((x) => x.json());
    out.textContent = r.out || "（无输出）";
    out.className = "console-out" + (r.ok ? "" : " err");
    status.textContent = r.ok ? "成功" : "异常";
    status.className = "console-status " + (r.ok ? "ok" : "err");
  } catch (e) {
    out.textContent = "请求失败：" + e.message;
    out.className = "console-out err";
    status.textContent = "失败";
    status.className = "console-status err";
  }
}

/* ---------------------------------------------------------------- 二级页面：信物对照表编辑 */
const xwEditor = {
  items: [],          // [{item, hero, icon, iconData, tableIcon}]
  aliases: [],        // [{key, val}]
  builtin: {},        // 内置默认表（用来标来源：内置/已改/新增）
  iconVersion: "",    // 评分表 mtime（表里信物图片变了就换 URL，不吃旧缓存）
  loading: false,
  saving: false,
};

function openXinwuPage() {
  $("#xinwuOwnerPage").classList.remove("hidden");
  loadXinwuEditor();
}

function closeXinwuPage() {
  $("#xinwuOwnerPage").classList.add("hidden");
}

async function loadXinwuEditor() {
  if (xwEditor.loading) return;
  xwEditor.loading = true;
  try {
    const d = await fetch("/api/xinwu_owner").then((r) => r.json());
    if (!d.ok) {
      toast(d.error || "读取信物对照表失败", "err");
      $("#xwSummary").textContent = d.error || "读取失败";
      $("#xwRowsBox").innerHTML = `<div class="xw-empty">${escapeHtml(d.error || "读取失败")}</div>`;
      return;
    }
    const iconMap = d.icons || {};
    xwEditor.items = (d.items || []).map((r) => ({ item: r.item, hero: r.hero, source: r.source || "补充", tableIcon: !!r.tableIcon, icon: iconMap[r.item] || "", iconData: "" }));
    xwEditor.aliases = Object.entries(d.aliases || {}).map(([key, val]) => ({ key, val }));
    xwEditor.builtin = d.builtin || {};
    xwEditor.iconVersion = d.icon_version || "";
    $("#xwSearch").value = "";
    renderXinwuRows();
    renderXwAliases();
  } catch (e) {
    toast("读取信物对照表异常：" + e.message, "err");
  } finally {
    xwEditor.loading = false;
  }
}

function xwBadgeInfo(r) {
  if (r.source === "评分表") return { text: "评分表", cls: "b-builtin" };
  return { text: "补充", cls: "b-new" };
}

function updateXwSummary() {
  const mainN = xwEditor.items.filter((r) => r.source === "评分表").length;
  const suppN = xwEditor.items.length - mainN;
  $("#xwSummary").innerHTML =
    `共 <b>${xwEditor.items.length}</b> 条：评分表「武将赠礼」<b>${mainN}</b> 条（只读） + 「信物补充」<b>${suppN}</b> 条（可改，保存写回评分表）`;
}

function renderXinwuRows() {
  const kw = ($("#xwSearch").value || "").trim().toLowerCase();
  const box = $("#xwRowsBox");
  box.innerHTML = "";
  const view = [];
  xwEditor.items.forEach((r, i) => {
    const text = ((r.item || "") + " " + (r.hero || "")).toLowerCase();
    if (!kw || text.includes(kw)) view.push({ r, i });
  });
  if (!view.length) {
    box.innerHTML = `<div class="xw-empty">${kw ? "没有匹配的信物或武将" : "对照表为空（点上方「+ 新增信物」添加）"}</div>`;
    updateXwSummary();
    return;
  }
  view.forEach(({ r, i }) => {
    const row = document.createElement("div");
    row.className = "xw-row";
    const inItem = document.createElement("input");
    inItem.type = "text";
    inItem.value = r.item;
    inItem.placeholder = "信物名（≤6字）";
    inItem.spellcheck = false;
    const inHero = document.createElement("input");
    inHero.type = "text";
    inHero.value = r.hero;
    inHero.placeholder = "武将标准名，如 韩信";
    inHero.spellcheck = false;
    if (r.source === "评分表") {
      inItem.readOnly = true; inHero.readOnly = true;
      inItem.title = "来自评分表「武将赠礼」sheet，要改请直接改那张表";
      inHero.title = "来自评分表「武将赠礼」sheet，要改请直接改那张表";
    }
    const badge = document.createElement("div");
    badge.className = "c";
    const paintBadge = () => {
      const b = xwBadgeInfo(r);
      badge.innerHTML = `<span class="xw-badge ${b.cls}">${b.text}</span>`;
      updateXwSummary();
    };
    inItem.oninput = () => { r.item = inItem.value; paintBadge(); };
    inHero.oninput = () => { r.hero = inHero.value; paintBadge(); };
    paintBadge();

    const delWrap = document.createElement("div");
    delWrap.className = "c";
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn mini xw-del";
    if (r.source === "评分表") {
      del.textContent = "只读";
      del.disabled = true;
      del.title = "来自评分表「武将赠礼」sheet，要删请直接改那张表";
    } else {
      del.textContent = "删除";
      del.onclick = () => {
        xwEditor.items.splice(i, 1);
        renderXinwuRows();
      };
    }
    delWrap.appendChild(del);

    const iconCell = document.createElement("div");
    iconCell.className = "xw-icon-cell";
    const prevBox = document.createElement("div");
    prevBox.className = "xw-icon-prev";
    const xwIconSrc = () => {
      if (r.iconData) return r.iconData;
      if (r.icon) return `/api/xinwu_owner/icon_preview?path=${encodeURIComponent(r.icon)}`;
      if (r.tableIcon) {
        const it = (r.item || "").replace(/\s+/g, "");
        const v = xwEditor.iconVersion ? `&v=${encodeURIComponent(xwEditor.iconVersion)}` : "";
        return `/api/xinwu_owner/table_icon?item=${encodeURIComponent(it)}${v}`;
      }
      return "";
    };
    const paintPrev = () => {
      const src = xwIconSrc();
      prevBox.innerHTML = "";
      if (!src) { prevBox.innerHTML = `<span>无图标</span>`; return; }
      const im = document.createElement("img");
      im.alt = "";
      im.src = src;
      im.onerror = () => { prevBox.innerHTML = `<span>无图标</span>`; };
      prevBox.appendChild(im);
    };
    paintPrev();
    const inIcon = document.createElement("input");
    inIcon.type = "text";
    inIcon.value = r.source === "评分表" ? "" : (r.icon || "");
    inIcon.placeholder = "图标路径（可选）";
    inIcon.spellcheck = false;
    inIcon.title = "可填助手目录内相对路径（如 resource/xinwu_tpl/象棋.png）或本机图片绝对路径；留空表示不用图标";
    inIcon.oninput = () => { r.icon = inIcon.value; r.iconData = ""; };
    inIcon.onchange = () => paintPrev();

    const fileIn = document.createElement("input");
    fileIn.type = "file";
    fileIn.accept = "image/*";
    fileIn.style.display = "none";
    fileIn.onchange = () => {
      const f = fileIn.files && fileIn.files[0];
      if (!f) return;
      const rd = new FileReader();
      rd.onload = () => { r.iconData = String(rd.result || ""); paintPrev(); toast("图标已选好，点右上角「保存并生效」写入", "ok"); };
      rd.readAsDataURL(f);
    };
    const pickBtn = document.createElement("button");
    pickBtn.type = "button";
    pickBtn.className = "btn mini";
    pickBtn.textContent = "选图";
    pickBtn.title = "从本机选一张信物图标图片（保存时自动复制到 resource/xinwu_tpl/）";
    pickBtn.onclick = () => fileIn.click();
    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "btn mini";
    clearBtn.textContent = "×";
    clearBtn.title = "清除这行的图标配置";
    clearBtn.onclick = () => { r.icon = ""; r.iconData = ""; inIcon.value = ""; paintPrev(); };

    if (r.source === "评分表") {
      // 评分表「武将赠礼」行的图片只读：直接显示表里嵌入的那张图
      inIcon.readOnly = true;
      inIcon.placeholder = r.tableIcon ? "评分表里的信物图片" : "评分表里无图片";
      inIcon.title = "信物图片从评分表「武将赠礼」sheet 读取（前台只读）；要换图请直接改评分表";
      iconCell.append(prevBox, inIcon);
    } else {
      iconCell.append(prevBox, inIcon, pickBtn, clearBtn, fileIn);
    }
    row.append(inItem, inHero, iconCell, badge, delWrap);
    box.appendChild(row);
  });
  updateXwSummary();
}

function renderXwAliases() {
  const box = $("#xwAliasList");
  box.innerHTML = "";
  xwEditor.aliases.forEach((a, i) => {
    const row = document.createElement("div");
    row.className = "xw-alias-row";
    const inK = document.createElement("input");
    inK.type = "text";
    inK.value = a.key;
    inK.placeholder = "别名 / OCR 错名";
    inK.spellcheck = false;
    inK.oninput = () => { a.key = inK.value; };
    const inV = document.createElement("input");
    inV.type = "text";
    inV.value = a.val;
    inV.placeholder = "标准武将名";
    inV.spellcheck = false;
    inV.oninput = () => { a.val = inV.value; };
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn mini xw-del";
    del.textContent = "删除";
    del.onclick = () => { xwEditor.aliases.splice(i, 1); renderXwAliases(); };
    row.append(inK, inV, del);
    box.appendChild(row);
  });
}

async function saveXinwuEditor() {
  if (xwEditor.saving) return;
  const items = xwEditor.items.map((r) => ({
    item: (r.item || "").replace(/\s+/g, ""),
    hero: (r.hero || "").trim(),
    source: r.source || "补充",
  })).filter((r) => r.item || r.hero);

  const seen = new Set();
  for (const r of items) {
    if (!r.item) { toast("有信物行没填「信物名」", "err"); return; }
    if (r.item.length > 6) { toast(`信物「${r.item}」超过 6 个字，目前只支持最多 6 字信物名`, "err"); return; }
    if (!r.hero) { toast(`信物「${r.item}」还没填归属武将名`, "err"); return; }
    if (seen.has(r.item)) { toast(`信物「${r.item}」重复了，请删掉重复行`, "err"); return; }
    seen.add(r.item);
  }
  const aliases = {};
  for (const a of xwEditor.aliases) {
    const k = (a.key || "").trim(), v = (a.val || "").trim();
    if (!k && !v) continue;
    if (!k || !v) { toast("武将别名里有只填了一半的行", "err"); return; }
    if (k.startsWith("_")) { toast(`别名「${k}」不能以下划线开头`, "err"); return; }
    aliases[k] = v;
  }

  const iconsPayload = {};
  const uploadsPayload = [];
  for (const r of xwEditor.items) {
    const it = (r.item || "").replace(/\s+/g, "");
    if (!it || !items.some((x) => x.item === it)) continue;
    const ic = (r.icon || "").trim();
    if (ic) iconsPayload[it] = ic;
    if (r.iconData) uploadsPayload.push({ item: it, data_b64: r.iconData });
  }

  xwEditor.saving = true;
  $("#btnXwSave").disabled = true;
  try {
    const res = await fetch("/api/xinwu_owner", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items, aliases, icons: iconsPayload, icon_uploads: uploadsPayload }),
    }).then((r) => r.json());
    if (!res.ok) {
      toast(res.error || "保存对照表失败", "err");
      return;
    }
    toast(`已保存 ${res.count} 条对照，助手 2~3 秒内自动生效（无需重启）`, "ok");
    await loadXinwuEditor();
  } catch (e) {
    toast("保存异常：" + e.message, "err");
  } finally {
    xwEditor.saving = false;
    $("#btnXwSave").disabled = false;
  }
}

$("#btnXwBack").onclick = closeXinwuPage;
$("#btnXwSave").onclick = saveXinwuEditor;
$("#btnXwAdd").onclick = () => {
  xwEditor.items.unshift({ item: "", hero: "", source: "补充", icon: "", iconData: "" });
  $("#xwSearch").value = "";
  renderXinwuRows();
  const first = $("#xwRowsBox .xw-row input");
  if (first) first.focus();
};
$("#btnXwReset").onclick = async () => {
  if (!window.confirm("确定恢复为代码内置的信物对照表吗？你在对照表里新增、修改、删除的映射都会被还原（你的信物武将名单不受影响）。")) return;
  const res = await fetch("/api/xinwu_owner", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "reset" }),
  }).then((r) => r.json());
  if (res.ok) {
    toast("已恢复内置默认对照表，助手 2~3 秒内自动加载", "ok");
    await loadXinwuEditor();
  } else {
    toast(res.error || "恢复失败", "err");
  }
};
$("#btnXwOpenJson").onclick = async () => {
  const res = await fetch("/api/open", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: "resource/赠礼节点选择评分表.xlsx" }),
  }).then((r) => r.json());
  if (!res.ok) toast(res.error || "打开文件失败", "err");
};
$("#btnXwAlias").onclick = () => $("#xwAliasBox").classList.toggle("hidden");
$("#btnXwAddAlias").onclick = () => {
  xwEditor.aliases.push({ key: "", val: "" });
  renderXwAliases();
};
$("#xwSearch").addEventListener("input", renderXinwuRows);

function showXwImportMsg(text, ok) {
  const box = $("#xwImportMsg");
  if (!text) { box.className = "xw-import-msg hidden"; box.textContent = ""; return; }
  box.className = "xw-import-msg " + (ok ? "ok" : "err");
  box.textContent = text;
}

$("#btnXwExport").onclick = () => {
  showXwImportMsg("");
  const a = document.createElement("a");
  a.href = "/api/xinwu_owner/export";
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast("正在导出 Excel（含图标缩略图），请到浏览器下载目录查看", "ok");
};

$("#btnXwImport").onclick = () => {
  const f = $("#xwExcelFile");
  f.value = "";
  f.click();
};
$("#xwExcelFile").addEventListener("change", async (e) => {
  const file = e.target.files && e.target.files[0];
  if (!file) return;
  showXwImportMsg("");
  toast("正在解析并导入 Excel…");
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const rd = new FileReader();
      rd.onload = () => resolve(rd.result);
      rd.onerror = () => reject(new Error("读取本地文件失败"));
      rd.readAsDataURL(file);
    });
    const res = await fetch("/api/xinwu_owner/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ data_b64: String(dataUrl || "") }),
    }).then((r) => r.json());
    if (!res.ok) {
      showXwImportMsg(res.error || "导入失败", false);
      toast("导入未生效，请看页面里的具体行号错误", "err");
      return;
    }
    const msg = `导入成功：新增 ${res.added} 条、更新 ${res.updated} 条、本次写入图标 ${res.icons} 个；当前对照表共 ${res.total} 条。助手约 2~3 秒内自动热加载，无需重启。`;
    showXwImportMsg(msg, true);
    toast("Excel 导入成功并已生效", "ok");
    await loadXinwuEditor();
  } catch (err) {
    showXwImportMsg("导入异常：" + err.message, false);
    toast("导入异常：" + err.message, "err");
  }
});

/* ---------------------------------------------------------------- 二级页面：宠物对照表编辑（头像 / 技能 / 名字） */
const petEditor = { items: [], builtin: {}, loading: false, saving: false };

function openPetPage() {
  $("#petSkillPage").classList.remove("hidden");
  loadPetEditor();
}
function closePetPage() { $("#petSkillPage").classList.add("hidden"); }

async function loadPetEditor() {
  if (petEditor.loading) return;
  petEditor.loading = true;
  try {
    const d = await fetch("/api/pet_skill").then((r) => r.json());
    if (!d.ok) {
      toast(d.error || "读取宠物对照表失败", "err");
      $("#petSummary").textContent = d.error || "读取失败";
      $("#petRowsBox").innerHTML = `<div class="xw-empty">${escapeHtml(d.error || "读取失败")}</div>`;
      return;
    }
    petEditor.items = (d.rows || []).map((r) => ({ name: r.name, skill: r.skill, iconData: "" }));
    petEditor.builtin = d.builtin || {};
    $("#petSearch").value = "";
    renderPetRows();
  } catch (e) {
    toast("读取宠物对照表异常：" + e.message, "err");
  } finally {
    petEditor.loading = false;
  }
}

function petBadgeInfo(r) {
  const n = (r.name || "").trim();
  if (!Object.prototype.hasOwnProperty.call(petEditor.builtin, n)) return { text: "新增", cls: "b-new" };
  if (petEditor.builtin[n] !== (r.skill || "").trim()) return { text: "已改", cls: "b-mod" };
  return { text: "内置", cls: "b-builtin" };
}

function updatePetSummary() {
  const cur = petEditor.items.map((r) => (r.name || "").trim()).filter(Boolean);
  const curSet = new Set(cur);
  let addN = 0, modN = 0;
  for (const r of petEditor.items) {
    const n = (r.name || "").trim();
    if (!n) continue;
    if (!Object.prototype.hasOwnProperty.call(petEditor.builtin, n)) addN++;
    else if (petEditor.builtin[n] !== (r.skill || "").trim()) modN++;
  }
  let delN = 0;
  Object.keys(petEditor.builtin).forEach((k) => { if (!curSet.has(k)) delN++; });
  $("#petSummary").innerHTML =
    `当前共 <b>${petEditor.items.length}</b> 条（来自评分表「宠物表」sheet；相对内置表：新增 <b>${addN}</b> · 改内置 <b>${modN}</b> · 删内置 <b>${delN}</b>）`;
}

function renderPetRows() {
  const kw = ($("#petSearch").value || "").trim().toLowerCase();
  const box = $("#petRowsBox");
  box.innerHTML = "";
  const view = [];
  petEditor.items.forEach((r, i) => {
    const text = ((r.name || "") + " " + (r.skill || "")).toLowerCase();
    if (!kw || text.includes(kw)) view.push({ r, i });
  });
  if (!view.length) {
    box.innerHTML = `<div class="xw-empty">${kw ? "没有匹配的宠物或技能" : "对照表为空（点上方「+ 新增宠物」添加）"}</div>`;
    updatePetSummary();
    return;
  }
  view.forEach(({ r, i }) => {
    const row = document.createElement("div");
    row.className = "pet-row";

    const avatarCell = document.createElement("div");
    avatarCell.className = "pet-avatar-cell";
    const prev = document.createElement("div");
    prev.className = "pet-avatar-prev";
    const paintPrev = () => {
      const src = r.iconData || ((r.name || "").trim()
        ? `/api/pet_skill/icon?name=${encodeURIComponent(r.name.trim())}&t=${Date.now()}` : "");
      if (!src) { prev.innerHTML = `<span>无头像</span>`; return; }
      const im = document.createElement("img");
      im.alt = "";
      im.src = src;
      im.onerror = () => { prev.innerHTML = `<span>无头像</span>`; };
      prev.innerHTML = "";
      prev.appendChild(im);
    };
    paintPrev();
    const fileIn = document.createElement("input");
    fileIn.type = "file";
    fileIn.accept = "image/*";
    fileIn.style.display = "none";
    fileIn.onchange = () => {
      const f = fileIn.files && fileIn.files[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => { r.iconData = reader.result; paintPrev(); };
      reader.readAsDataURL(f);
      fileIn.value = "";
    };
    const pickBtn = document.createElement("button");
    pickBtn.type = "button";
    pickBtn.className = "btn mini";
    pickBtn.textContent = "选图";
    pickBtn.title = "上传头像（存到 resource/pet/<名字>.png；不传就由头像自学习自动补齐）";
    pickBtn.onclick = () => {
      if (!(r.name || "").trim()) { toast("请先填宠物名字再选图", "err"); return; }
      fileIn.click();
    };
    avatarCell.append(prev, pickBtn, fileIn);

    const inSkill = document.createElement("input");
    inSkill.type = "text";
    inSkill.value = r.skill || "";
    inSkill.placeholder = "官方技能名（1~5 汉字）";
    inSkill.spellcheck = false;

    const nameCell = document.createElement("div");
    nameCell.className = "pet-name-cell";
    const inName = document.createElement("input");
    inName.type = "text";
    inName.value = r.name || "";
    inName.placeholder = "游戏内实际名字";
    inName.spellcheck = false;
    const badge = document.createElement("div");
    const paintBadge = () => {
      const b = petBadgeInfo(r);
      badge.innerHTML = `<span class="xw-badge ${b.cls}">${b.text}</span>`;
      updatePetSummary();
    };
    inName.oninput = () => { r.name = inName.value; r.iconData = ""; paintPrev(); paintBadge(); };
    inSkill.oninput = () => { r.skill = inSkill.value; paintBadge(); };
    paintBadge();
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn mini pet-del";
    del.textContent = "删除";
    del.onclick = () => { petEditor.items.splice(i, 1); renderPetRows(); };
    nameCell.append(inName, badge, del);

    row.append(avatarCell, inSkill, nameCell);
    box.appendChild(row);
  });
  updatePetSummary();
}

async function savePetEditor() {
  if (petEditor.saving) return;
  const rows = petEditor.items
    .map((r) => ({ name: (r.name || "").trim(), skill: (r.skill || "").trim() }))
    .filter((r) => r.name || r.skill);
  const iconUploads = petEditor.items
    .filter((r) => r.iconData && (r.name || "").trim())
    .map((r) => ({ name: r.name.trim(), data_b64: r.iconData }));
  petEditor.saving = true;
  $("#btnPetSave").disabled = true;
  try {
    const res = await fetch("/api/pet_skill", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rows, icon_uploads: iconUploads }),
    }).then((r) => r.json());
    if (!res.ok) { toast(res.error || "保存宠物对照表失败", "err"); return; }
    toast(`已保存 ${res.count} 条宠物对照，助手 2~3 秒内自动生效（无需重启）`, "ok");
    await loadPetEditor();
  } catch (e) {
    toast("保存异常：" + e.message, "err");
  } finally {
    petEditor.saving = false;
    $("#btnPetSave").disabled = false;
  }
}

$("#btnPetBack").onclick = closePetPage;
$("#btnPetSave").onclick = savePetEditor;
$("#btnPetAdd").onclick = () => {
  petEditor.items.unshift({ name: "", skill: "", iconData: "" });
  $("#petSearch").value = "";
  renderPetRows();
  const first = $("#petRowsBox .pet-row input");
  if (first) first.focus();
};
$("#btnPetReset").onclick = async () => {
  if (!window.confirm("确定恢复为代码内置的宠物对照表吗？你在对照表里新增、修改、删除的宠物映射都会被还原。")) return;
  const res = await fetch("/api/pet_skill", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "reset" }),
  }).then((r) => r.json());
  if (res.ok) {
    toast("已恢复内置默认宠物对照表，助手 2~3 秒内自动加载", "ok");
    await loadPetEditor();
  } else toast(res.error || "恢复失败", "err");
};
$("#btnPetOpenJson").onclick = async () => {
  const res = await fetch("/api/open", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: "resource/赠礼节点选择评分表.xlsx" }),
  }).then((r) => r.json());
  if (!res.ok) toast(res.error || "打开文件失败", "err");
};
$("#petSearch").addEventListener("input", renderPetRows);


init();

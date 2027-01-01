/* 事件选项偏好二级页（PR9）：完整移植旧版「事件选项」页面，逻辑改为预设选项=100分、其余=0分，
   走评分系统分高优先。独立脚本，复用 app.js 的 $ / escapeHtml / toast / S。 */
const EP = {
  single_table: [],
  tree_table: [],
  single: {},
  tree: {},
  presets: [],
  pref_score: 100,
  other_score: 0,
  score_events: {},
  saveTimer: null,
};

/* 从评分表「福袋事件」sheet 读到的该事件选项与当前分值（后端 /api/event_option_prefs 返回） */
function epScoreReading(evKey) {
  const e = (EP.score_events || {})[evKey];
  if (!e || !e.levels) return "";
  const names = { r1: "第1轮", r2: "第2轮", r3: "第3轮" };
  const parts = [];
  ["r1", "r2", "r3"].forEach((k) => {
    const arr = e.levels[k] || [];
    if (!arr.length) return;
    parts.push(names[k] + "：" + arr.map((o) => `${o.title} ${o.score === "" ? "?" : o.score}分`).join("、"));
  });
  return parts.length ? "评分表读数（福袋事件）：" + parts.join(" ｜ ") : "";
}

function epNormObj(o) {
  const out = {};
  Object.keys(o || {}).sort().forEach((k) => { out[k] = o[k]; });
  return JSON.stringify(out);
}

function epSave(silent) {
  return fetch("/api/event_option_prefs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ single: EP.single, tree: EP.tree }),
  }).then((r) => r.json()).then((d) => {
    if (!d.ok) { toast("事件选项偏好保存失败：" + (d.error || "未知错误"), "err"); return; }
    EP.single = d.prefs.single || {};
    EP.tree = d.prefs.tree || {};
    EP.presets = d.presets || EP.presets;
    if (!silent) toast("事件选项偏好已生效：预设项 100 分、其余 0 分", "ok");
  }).catch((e) => toast("事件选项偏好保存失败：" + e.message, "err"));
}

function epScheduleSave() {
  clearTimeout(EP.saveTimer);
  EP.saveTimer = setTimeout(() => epSave(true), 400);
}

function epPresetOp(action, slot, name) {
  const ep = { action: action === "rename" ? "save" : action, slot };
  if (action === "save") {
    ep.single = EP.single;
    ep.tree = EP.tree;
  }
  if (action === "rename") ep.name = name;
  return fetch("/api/event_option_prefs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ preset: ep }),
  }).then((r) => r.json()).then((d) => {
    if (!d.ok) { toast("偏好预设操作失败：" + (d.error || "未知错误"), "err"); return; }
    EP.presets = d.presets || EP.presets;
    if (action === "apply") {
      EP.single = d.prefs.single || {};
      EP.tree = d.prefs.tree || {};
    }
    renderEventPrefsPage();
    const msg = {
      save: "已保存事件选项偏好到预设",
      apply: "已应用事件选项偏好预设，立即生效",
      delete: "已清空偏好预设槽位（当前偏好不变）",
      rename: "已重命名偏好预设",
    }[action];
    toast(`${msg} ${slot}`, "ok");
  }).catch((e) => toast("偏好预设操作失败：" + e.message, "err"));
}

function renderEventPrefPresets() {
  const box = $("#epPresetsBar");
  if (!box) return;
  box.innerHTML = "";
  const title = document.createElement("div");
  title.className = "presets-title presets-title-row";
  title.innerHTML = `<span>偏好预设（3 套，整套保存下方单次 + 树状偏好；预设项 ${EP.pref_score} 分、其余 ${EP.other_score} 分，不改评分表原分值）</span>`;
  box.appendChild(title);
  const row = document.createElement("div");
  row.className = "ep-presets-row";
  (EP.presets || []).forEach((p) => {
    const has = Object.keys(p.single || {}).length || Object.keys(p.tree || {}).length;
    const same = has && epNormObj(p.single) === epNormObj(EP.single)
      && epNormObj(p.tree) === epNormObj(EP.tree);
    const card = document.createElement("div");
    card.className = "ep-preset-card" + (same ? " active" : "");
    card.innerHTML = `
      <div class="ep-preset-top">
        <input class="ep-preset-name" type="text" maxlength="20" value="${escapeHtml(p.name)}" />
        <span class="ep-preset-time">${same ? "当前 · " : ""}${p.saved_at ? escapeHtml(p.saved_at) : "未保存"}</span>
      </div>
      <div class="ep-preset-btns">
        <button class="btn mini p-save" type="button" title="把当前全部事件选项偏好（含树状）存到这一套">存当前</button>
        <button class="btn mini p-apply" type="button" title="应用这一套偏好并立即生效" ${has ? "" : "disabled"}>应用</button>
        <button class="btn mini p-del" type="button" title="清空这一套预设记录（不影响当前已生效偏好）" ${has ? "" : "disabled"}>清空</button>
      </div>`;
    card.querySelector(".p-save").onclick = () => epPresetOp("save", p.slot);
    card.querySelector(".p-apply").onclick = () => epPresetOp("apply", p.slot);
    card.querySelector(".p-del").onclick = () => epPresetOp("delete", p.slot);
    card.querySelector(".ep-preset-name").onchange = (e) => {
      const nm = e.target.value.trim();
      if (nm && nm !== p.name) epPresetOp("rename", p.slot, nm);
      else e.target.value = p.name;
    };
    row.appendChild(card);
  });
  box.appendChild(row);
}

function renderEventPrefTree() {
  const box = $("#epTreeList");
  if (!box) return;
  box.innerHTML = "";
  const table = EP.tree_table || [];
  if (!table.length) {
    box.innerHTML = `<div class="weights-intro">树状事件列表未加载，请确认后端已更新后刷新页面。</div>`;
    return;
  }
  table.forEach((ev) => {
    // 按 Excel 树结构校验当前路径的标题串
    const cfg = Object.assign({}, EP.tree[ev.label] || {});
    let cur = ev.r1 || [];
    const path = [];
    const childKey = { r1: "r2", r2: "r3" };
    ["r1", "r2", "r3"].forEach((rnd) => {
      const pick = cfg[rnd];
      const hit = typeof pick === "string" ? cur.find((n) => n.name === pick) : null;
      if (hit) {
        path.push(hit.name);
        cur = childKey[rnd] ? (hit[childKey[rnd]] || []) : [];
      } else {
        delete cfg[rnd];
        cur = [];
      }
    });
    const stateText = path.length ? `已预选：${path.join(" → ")}（${EP.pref_score} 分）` : "未预选 · 走评分表";
    const card = document.createElement("div");
    card.className = "evc-card evc-tree-card" + (path.length ? " changed" : "");

    const disabledSlots = (n, title, desc) => {
      let h = "";
      for (let i = 0; i < n; i++) {
        h += `<div class="evc-opt disabled" aria-disabled="true" title="此位置不可选">
          <span class="evc-opt-name">${escapeHtml(title)}</span>
          <span class="evc-opt-desc">${escapeHtml(desc)}</span>
        </div>`;
      }
      return h;
    };
    const optionSlots = (list, rndKey, curVal) => {
      let h = "";
      list.forEach((o) => {
        const on = curVal === o.name;
        h += `<label class="evc-opt${on ? " checked" : ""}">
          <input type="radio" name="tr_${ev.label}_${rndKey}" value="${escapeHtml(o.name)}" ${on ? "checked" : ""} />
          <span class="evc-opt-name">${escapeHtml(o.name)}</span>
          <span class="evc-opt-desc">${escapeHtml(o.desc || "")}</span>
        </label>`;
      });
      if (list.length > 0 && list.length < 3) h += disabledSlots(3 - list.length, "空白", "无此选项");
      return h;
    };

    // 依据已选路径展开各轮候选
    const r1node = cfg.r1 ? (ev.r1 || []).find((n) => n.name === cfg.r1) : null;
    const r2list = r1node ? (r1node.r2 || []) : [];
    const r2node = cfg.r2 ? r2list.find((n) => n.name === cfg.r2) : null;
    const r3list = r2node ? (r2node.r3 || []) : [];
    const r1Html = optionSlots(ev.r1 || [], "r1", cfg.r1);
    let r2Html = "", r3Html = "";
    if (!r1node) {
      r2Html = disabledSlots(3, "待展开", "先选第1轮后展开");
      r3Html = disabledSlots(3, "待展开", "先选第1、2轮");
    } else if (!r2list.length) {
      r2Html = disabledSlots(3, "无第二轮", "此项选完即结束");
      r3Html = disabledSlots(3, "无第三轮", "此项选完即结束");
    } else {
      r2Html = optionSlots(r2list, "r2", cfg.r2);
      if (!r2node) r3Html = disabledSlots(3, "待展开", "先选第2轮后展开");
      else if (!r3list.length) r3Html = disabledSlots(3, "无第三轮", "选完上一项已结束");
      else r3Html = optionSlots(r3list, "r3", cfg.r3);
    }
    const roundRow = (rnd, name, html, hasSel) => `
      <div class="evc-tree-round">
        <div class="evc-round-side">
          <span class="evc-round-name">${name}</span>
          <button type="button" class="evc-w-btn" data-rnd="${rnd}" ${hasSel ? "" : "disabled"}
            title="${rnd === "r1" ? "取消整个事件的偏好，走评分表" : "本轮取消偏好并清空本轮之后的偏好"}">按评分</button>
        </div>
        <div class="evc-round-main"><div class="evc-opts">${html}</div></div>
      </div>`;

    const rdTree = epScoreReading(ev.label);
    card.innerHTML = `
      <div class="evc-head">
        <span class="evc-title">${escapeHtml(ev.label)}${ev.tag ? `（${escapeHtml(ev.tag)}）` : ""}</span>
        <div class="evc-right">
          <span class="evc-state">${escapeHtml(stateText)}</span>
          <button class="evc-clear-one t-clear" type="button" title="清空这个树状事件的全部偏好">清空</button>
        </div>
      </div>
      ${rdTree ? `<div class="evc-score-line">${escapeHtml(rdTree)}</div>` : ""}
      <div class="evc-tree-rounds">
        ${roundRow("r1", "第1轮", r1Html, !!cfg.r1)}
        ${roundRow("r2", "第2轮", r2Html, !!cfg.r2)}
        ${roundRow("r3", "第3轮", r3Html, !!cfg.r3)}
      </div>`;

    const writeCfg = (nextCfg) => {
      const nextAll = Object.assign({}, EP.tree);
      if (Object.keys(nextCfg).length) nextAll[ev.label] = nextCfg;
      else delete nextAll[ev.label];
      EP.tree = nextAll;
      renderEventPrefTree();
      epScheduleSave();
    };
    card.querySelectorAll('input[type="radio"]').forEach((inp) => {
      inp.addEventListener("change", () => {
        const val = inp.value;
        const key = inp.name.endsWith("_r1") ? "r1" : inp.name.endsWith("_r2") ? "r2" : "r3";
        if (key === "r1") writeCfg({ r1: val });
        else if (key === "r2") writeCfg({ r1: cfg.r1, r2: val });
        else writeCfg({ r1: cfg.r1, r2: cfg.r2, r3: val });
      });
    });
    card.querySelectorAll(".evc-w-btn").forEach((btn) => {
      btn.onclick = () => {
        const rk = btn.dataset.rnd;
        if (rk === "r1") writeCfg({});
        else if (rk === "r2") writeCfg({ r1: cfg.r1 });
        else writeCfg({ r1: cfg.r1, r2: cfg.r2 });
      };
    });
    card.querySelector(".t-clear").onclick = () => writeCfg({});
    box.appendChild(card);
  });
}

function renderEventPrefsPage() {
  renderEventPrefPresets();
  renderEventPrefTree();
  const grid = $("#epChoicesGrid");
  if (!grid) return;
  grid.innerHTML = "";
  const rows = EP.single_table || [];
  if (!rows.length) {
    grid.innerHTML = `<div class="weights-intro">事件列表还没加载出来，请稍等或点右上角「保存并立即生效」旁返回重进。</div>`;
    return;
  }
  rows.forEach((row) => {
    const chosen = EP.single[row.event];
    const card = document.createElement("div");
    card.className = "evc-card" + (chosen ? " changed" : "");
    card.dataset.evkey = row.event;
    const optsHtml = row.opts.map((nm) => `
      <label class="evc-opt">
        <input type="radio" name="evc_${row.event}" value="${escapeHtml(nm)}" ${chosen === nm ? "checked" : ""} />
        <span class="evc-opt-name">${escapeHtml(nm)}</span>
        <span class="evc-opt-desc">${escapeHtml((row.descs || [])[row.opts.indexOf(nm)] || "")}</span>
      </label>`).join("");
    const rdSingle = epScoreReading(row.event);
    card.innerHTML = `
      <div class="evc-head">
        <span class="evc-title">${escapeHtml(row.label)}</span>
        <div class="evc-right">
          <span class="evc-state">${chosen ? `已预设：${escapeHtml(chosen)}（${EP.pref_score} 分）` : "未预设 · 走评分表"}</span>
          <button class="evc-clear-one" type="button" title="取消这个事件的偏好，恢复按评分表打分">取消</button>
        </div>
      </div>
      ${rdSingle ? `<div class="evc-score-line">${escapeHtml(rdSingle)}</div>` : ""}
      <div class="evc-opts">${optsHtml}</div>`;
    const refreshCard = () => {
      const has = !!EP.single[row.event];
      card.classList.toggle("changed", has);
      card.querySelector(".evc-state").textContent = has
        ? `已预设：${EP.single[row.event]}（${EP.pref_score} 分）`
        : "未预设 · 走评分表";
      card.querySelectorAll(".evc-opt").forEach((lb) => {
        const r = lb.querySelector("input");
        const on = r.value === EP.single[row.event];
        lb.classList.toggle("checked", on);
        if (r) r.checked = on;
      });
    };
    card.querySelectorAll('input[type="radio"]').forEach((inp) => {
      inp.addEventListener("change", () => {
        const next = Object.assign({}, EP.single, { [row.event]: inp.value });
        EP.single = next;
        refreshCard();
        epScheduleSave();
      });
    });
    card.querySelector(".evc-clear-one").onclick = () => {
      const next = Object.assign({}, EP.single);
      delete next[row.event];
      EP.single = next;
      refreshCard();
      epScheduleSave();
    };
    grid.appendChild(card);
  });
}

async function openEventPrefsPage() {
  $("#eventPrefsPage").classList.remove("hidden");
  renderEventPrefsPage();
  await epLoad();
  renderEventPrefsPage();
}

function closeEventPrefsPage() {
  $("#eventPrefsPage").classList.add("hidden");
}

function epSyncEntry(task) {
  const btn = $("#btnEventPrefs");
  if (btn) btn.classList.toggle("hidden", (task && task.entry || "") !== "千里总入口");
}

async function epLoad() {
  try {
    const d = await fetch("/api/event_option_prefs").then((r) => r.json());
    if (!d.ok) { toast("事件选项偏好加载失败：" + (d.error || "未知错误"), "err"); return; }
    EP.single_table = d.single_table || [];
    EP.tree_table = d.tree_table || [];
    EP.single = d.single || {};
    EP.tree = d.tree || {};
    EP.presets = d.presets || [];
    EP.pref_score = d.pref_score ?? 100;
    EP.other_score = d.other_score ?? 0;
    EP.score_events = d.score_events || {};
  } catch (e) {
    toast("事件选项偏好加载失败：" + e.message, "err");
  }
}

const EP_IO_TYPE = "事件选项偏好";

async function epExportConfig() {
  try {
    clearTimeout(EP.saveTimer);
    await epSave(true);   // 保证界面上还没触发防抖的改动先落盘
    const d = await fetch("/api/event_option_prefs").then((r) => r.json());
    if (!d.ok) { toast("导出失败：读取事件选项偏好失败", "err"); return; }
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    const presets = {};
    (d.presets || []).forEach((p) => {
      const hasData = Object.keys(p.single || {}).length || Object.keys(p.tree || {}).length
        || (p.name && p.name !== `预设 ${p.slot}`);
      if (hasData) {
        presets[String(p.slot)] = {
          name: p.name, single: p.single || {}, tree: p.tree || {}, saved_at: p.saved_at,
        };
      }
    });
    const payload = {
      app: "名将杀助手",
      type: EP_IO_TYPE,
      version: 1,
      exported_at: stamp,
      single: d.single || {},
      tree: d.tree || {},
      presets,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `事件选项偏好_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast(`已导出：单次 ${Object.keys(payload.single).length} 项、树状 ${Object.keys(payload.tree).length} 项、预设 ${Object.keys(presets).length} 套（仅事件设置）`, "ok");
  } catch (e) {
    toast("导出失败：" + e.message, "err");
  }
}

async function epImportConfig(file) {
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
  if (data.task || data.values || data.weights) {
    toast("导入失败：这是任务配置，不是事件选项偏好", "err");
    return;
  }
  if (data.type && data.type !== EP_IO_TYPE) {
    toast(`导入失败：这是「${data.type}」的配置，不是事件选项偏好`, "err");
    return;
  }
  const single = data.single === undefined ? {} : data.single;
  const tree = data.tree === undefined ? {} : data.tree;
  if (typeof single !== "object" || Array.isArray(single)
    || typeof tree !== "object" || Array.isArray(tree)) {
    toast("导入失败：事件偏好字段格式不对", "err");
    return;
  }
  const hasPresets = data.presets && typeof data.presets === "object" && !Array.isArray(data.presets);
  const presets = hasPresets ? data.presets : null;
  const sCount = Object.keys(single).length;
  const tCount = Object.keys(tree).length;
  const pCount = presets ? Object.keys(presets).length : 0;
  const tip = `确定把这份事件选项偏好导入吗？\n\n· 单次事件：${sCount} 项\n· 树状事件：${tCount} 项\n· 偏好预设：${pCount ? pCount + " 套" : "文件未包含，保持不变"}\n\n会覆盖当前事件选项偏好（立即生效），不影响任务参数、权重和评分表。`;
  if (!window.confirm(tip)) return;
  try {
    clearTimeout(EP.saveTimer);
    const body = { single, tree };
    if (presets) body.presets = presets;
    const d = await fetch("/api/event_option_prefs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then((r) => r.json());
    if (!d.ok) { toast("导入失败：" + (d.error || "未知错误"), "err"); return; }
    EP.single = d.prefs.single || {};
    EP.tree = d.prefs.tree || {};
    EP.presets = d.presets || EP.presets;
    renderEventPrefsPage();
    toast(`已导入：单次 ${sCount} 项、树状 ${tCount} 项${pCount ? "、预设 " + pCount + " 套" : ""}（已生效）`, "ok");
  } catch (e) {
    toast("导入失败：" + e.message, "err");
  }
}

window.EventPrefs = {
  syncEntry: epSyncEntry,
  open: openEventPrefsPage,
  close: closeEventPrefsPage,
  load: epLoad,
};

$("#btnEventPrefs").onclick = openEventPrefsPage;
$("#btnEventPrefsBack").onclick = closeEventPrefsPage;
$("#btnEventPrefsSave").onclick = () => epSave(false);
$("#btnEventPrefsExport").onclick = epExportConfig;
$("#btnEventPrefsImport").onclick = () => $("#importEventPrefsFile").click();
$("#importEventPrefsFile").onchange = (e) => {
  const f = e.target.files && e.target.files[0];
  epImportConfig(f);
  e.target.value = "";
};
$("#btnEventPrefsClear").onclick = () => {
  EP.single = {};
  EP.tree = {};
  renderEventPrefsPage();
  clearTimeout(EP.saveTimer);
  epSave(true);
  toast("已清空事件选项偏好，全部恢复走评分表", "ok");
};
// 本脚本在 app.js 之后加载，首次 selectTask 时 EventPrefs 尚未定义，这里补一次初始显隐
epSyncEntry({ entry: ($("#taskEntry") || {}).textContent || "" });
epLoad();

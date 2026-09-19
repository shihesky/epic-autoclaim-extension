// background.js — orchestrator (v1.3.0)
// 流程：带 autoclaim=1 的页面（或 popup 按钮）触发 → 拉取免费游戏 API →
// 逐个导航到 /p/{slug} 详情页 → content.js 点「免费获取」+ 确认 →
// 结果写入 chrome.storage.local（外部 read_ext_storage.py 直读 LevelDB）。
// 关键设计：
//  - chrome.alarms 每 30s 唤醒 SW 续跑队列（MV3 SW 会被闲置杀死）
//  - 游戏在"领取完成后"才出队：SW 中途被杀也能在下次唤醒时幂等重试
//  - 消息带 expectUrl 握手，防止旧页面 content script 抢答误点
//  - inFlight 互斥 + runId 校验，防止 alarm tick 与首轮回调并发双跑

const STORAGE_KEY = "epicAutoclaim";
const ALARM_NAME = "epicAutoclaimKeepAlive";
const API_URL =
  "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=zh-CN&country=CN&allowCountries=CN";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- state helpers ----------
function getState() {
  return new Promise((res) =>
    chrome.storage.local.get([STORAGE_KEY], (s) => res(s[STORAGE_KEY] || null))
  );
}
function setState(s) {
  return new Promise((res) =>
    chrome.storage.local.set({ [STORAGE_KEY]: s }, () => res())
  );
}
async function patchState(patch) {
  const cur = (await getState()) || {};
  const next = { ...cur, ...patch, updatedAt: new Date().toISOString() };
  await setState(next);
  return next;
}

// ---------- URL / page matching ----------
function normUrl(u) {
  return (u || "").split("#")[0].split("?")[0].replace(/\/+$/, "");
}
function pageMatches(url, expectUrl) {
  if (!url || !expectUrl) return false;
  if (normUrl(url) === normUrl(expectUrl)) return true;
  // 允许 locale 重定向（/zh-CN/p/x → /p/x），只比较 slug
  const slugOf = (u) => {
    const m = (u || "").split("?")[0].match(/\/p\/([^\/?#]+)/);
    return m ? m[1] : null;
  };
  const a = slugOf(url);
  const b = slugOf(expectUrl);
  return !!(a && b && a === b);
}

// ---------- keep-alive alarm ----------
async function ensureAlarm() {
  const has = await chrome.alarms.get(ALARM_NAME);
  if (!has) {
    // periodInMinutes: 0.5 依赖 Chromium 120+（旧版会钳到 1 分钟，仅影响续跑频率，不影响正确性）
    chrome.alarms.create(ALARM_NAME, { periodInMinutes: 0.5 }); // 30s，Chrome 最小周期
  }
}
chrome.alarms.onAlarm.addListener((a) => {
  if (a.name !== ALARM_NAME) return;
  consumeQueue().catch((e) => console.error("[epic-autoclaim] consumeQueue:", e));
});

// ---------- free games API ----------
function promoActiveNow(groups, now) {
  // 只认 promotionalOffers 里"当前时间窗口内"的促销，过期/未开始的都不进队列
  for (const grp of groups || []) {
    for (const off of grp.promotionalOffers || []) {
      const s = off.startDate ? new Date(off.startDate).getTime() : 0;
      const e = off.endDate ? new Date(off.endDate).getTime() : Infinity;
      if (s <= now && now <= e) return true;
    }
  }
  return false;
}

async function fetchJson(url, timeoutMs = 10000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const resp = await fetch(url, {
      headers: { "Accept-Language": "zh-CN" },
      credentials: "omit",
      signal: ctrl.signal,
    });
    if (!resp.ok) throw new Error("API HTTP " + resp.status);
    return await resp.json();
  } finally {
    clearTimeout(t);
  }
}

async function fetchFreeGames() {
  let json = null;
  let lastErr = null;
  for (let i = 0; i < 3; i++) {
    try {
      json = await fetchJson(API_URL);
      break;
    } catch (e) {
      lastErr = e;
      console.error("[epic-autoclaim] fetch attempt", i + 1, "failed:", e?.message || e);
      await sleep(2000);
    }
  }
  if (!json) throw lastErr || new Error("fetch failed");

  const els = json?.data?.Catalog?.searchStore?.elements || [];
  const now = Date.now();
  const out = [];
  for (const e of els) {
    const slug = e.productSlug || "";
    const pageSlug =
      (e.offerMappings || []).map((m) => m && m.pageSlug).find(Boolean) || "";
    const slugForUrl = pageSlug || slug;
    if (!slugForUrl) continue;
    if (!promoActiveNow(e.promotions?.promotionalOffers, now)) continue;
    out.push({
      title: e.title,
      slug,
      pageSlug,
      url: "https://store.epicgames.com/zh-CN/p/" + slugForUrl,
    });
  }
  return out;
}

// ---------- tab management ----------
async function findOrCreateTab(url) {
  // 优先复用本 run 固定的 activeTabId，避免劫持用户随手开的其他 Epic 标签页
  const s = await getState();
  if (s && s.activeTabId != null) {
    try {
      const t = await chrome.tabs.get(s.activeTabId);
      if (t && t.id != null) {
        await chrome.tabs.update(t.id, { url, active: true });
        return t.id;
      }
    } catch (_e) {
      // tab 已关闭，走兜底
    }
  }
  const tabs = await chrome.tabs.query({ url: "https://store.epicgames.com/*" });
  if (tabs.length > 0) {
    try {
      await chrome.tabs.update(tabs[0].id, { url, active: true });
      return tabs[0].id;
    } catch (_e) {}
  }
  const t = await chrome.tabs.create({ url });
  return t.id;
}

// ---------- claim one game ----------
async function claimOne(tabId, wantUrl) {
  const deadline = Date.now() + 45000;

  // Phase 1: 等导航真正落到目标详情页（防止旧页面 content script 抢答）
  const navDeadline = Date.now() + 15000;
  let navOk = false;
  while (Date.now() < navDeadline) {
    try {
      const t = await chrome.tabs.get(tabId);
      if (t && pageMatches(t.url, wantUrl) && t.status === "complete") {
        navOk = true;
        break;
      }
    } catch (_e) {
      return { ok: false, reason: "tab-closed" };
    }
    await sleep(400);
  }
  if (!navOk) return { ok: false, reason: "nav-timeout" };

  // Phase 2: 握手 + 领取（content 未就绪则重试）
  while (Date.now() < deadline) {
    let r = null;
    try {
      r = await chrome.tabs.sendMessage(tabId, {
        type: "claim-this-page",
        expectUrl: wantUrl,
      });
    } catch (_e) {
      r = null; // Receiving end does not exist
    }
    if (r && r.reason !== "stale-page") return r;
    await sleep(800);
  }
  return { ok: false, reason: "timeout" };
}

// ---------- queue consumer ----------
let inFlight = false; // 同一 SW 实例内的互斥（SW 重启自然复位）

async function consumeQueue() {
  if (inFlight) return;
  const s0 = await getState();
  if (!s0 || !s0.running) {
    if (s0 && s0.stage === "finished") {
      chrome.alarms.clear(ALARM_NAME).catch(() => {});
    }
    return;
  }
  inFlight = true;
  const runId = s0.runId;
  try {
    await ensureAlarm();

    // 僵死检测：超过 15 分钟没有状态更新，判定 run 已丢失
    const upd = s0.updatedAt ? new Date(s0.updatedAt).getTime() : 0;
    if (upd && Date.now() - upd > 15 * 60 * 1000) {
      await patchState({
        running: false,
        stage: "error",
        error: "run stalled >15min, aborted",
        finishedAt: new Date().toISOString(),
      });
      chrome.alarms.clear(ALARM_NAME).catch(() => {});
      return;
    }

    const queue = s0.queue || [];
    if (queue.length === 0) {
      await patchState({
        running: false,
        stage: "finished",
        finishedAt: new Date().toISOString(),
      });
      chrome.alarms.clear(ALARM_NAME).catch(() => {});
      return;
    }

    const next = queue[0]; // 注意：领取完成后才出队，中途被杀可幂等重试
    await patchState({ stage: "claiming", current: { title: next.title, url: next.url } });

    const tabId = await findOrCreateTab(next.url);
    const result = (await claimOne(tabId, next.url)) || { ok: false, reason: "no-response" };

    // 领取期间状态可能被新 run 重置，需校验 runId
    const s1 = await getState();
    if (!s1 || s1.runId !== runId || !s1.running) return;

    const rest = (s1.queue || []).slice(1);
    const claimed = (s1.claimed || []).slice();
    const failed = (s1.failed || []).slice();
    const skipped = (s1.skipped || []).slice();
    if (result.alreadyOwned) {
      skipped.push({ title: next.title });
    } else if (result.ok) {
      claimed.push({ title: next.title });
    } else {
      failed.push({ title: next.title, reason: result.reason || "unknown" });
    }

    if (rest.length === 0) {
      await patchState({
        queue: [],
        claimed,
        failed,
        skipped,
        activeTabId: tabId,
        running: false,
        stage: "finished",
        finishedAt: new Date().toISOString(),
      });
      chrome.alarms.clear(ALARM_NAME).catch(() => {});
    } else {
      await patchState({
        queue: rest,
        claimed,
        failed,
        skipped,
        activeTabId: tabId,
        stage: "transition",
      });
      await sleep(1500); // 稍作停顿再导航下一款
    }
  } finally {
    inFlight = false;
  }
}

// ---------- run entry ----------
let starting = false; // 同步置位，防止并发触发双双通过检查

async function startRun({ dryRun = false, tabId = null } = {}) {
  if (starting) return;
  starting = true;
  try {
    const cur = await getState();
    // 已在跑且是近 10 分钟内启动的，不重复触发（防止 onUpdated 多次 complete）
    if (cur && cur.running) {
      const st = cur.startedAt ? new Date(cur.startedAt).getTime() : 0;
      if (st && Date.now() - st < 10 * 60 * 1000) return;
    }

    const runId = Date.now() + ":" + Math.random().toString(36).slice(2, 8);
    await setState({
      running: true,
      dryRun,
      runId,
      startedAt: new Date().toISOString(),
      activeTabId: tabId,
      queue: [],
      claimed: [],
      failed: [],
      skipped: [],
      stage: "fetch",
      error: null,
    });

    const games = await fetchFreeGames();
    if (!games.length) {
      await patchState({
        running: false,
        stage: "no-cards",
        finishedAt: new Date().toISOString(),
      });
      chrome.alarms.clear(ALARM_NAME).catch(() => {});
      return;
    }

    await patchState({ queue: games, stage: dryRun ? "dry-finished" : "ready" });
    if (dryRun) {
      await patchState({ running: false, finishedAt: new Date().toISOString() });
      chrome.alarms.clear(ALARM_NAME).catch(() => {});
      return;
    }

    await ensureAlarm();
    await consumeQueue(); // 立即处理第一款，后续由 alarm 续跑
  } catch (e) {
    await patchState({
      running: false,
      stage: "error",
      error: String(e?.message || e),
      finishedAt: new Date().toISOString(),
    });
    chrome.alarms.clear(ALARM_NAME).catch(() => {});
  } finally {
    starting = false;
  }
}

// ---------- bootstrap ----------
chrome.runtime.onInstalled.addListener(() => {
  console.log("[epic-autoclaim] installed");
});

// 定时任务打开 free-games?autoclaim=1 → 页面加载完成即触发
chrome.tabs.onUpdated.addListener((tabId, info, tab) => {
  if (info.frameId != null && info.frameId !== 0) return; // 只认主 frame
  if (!tab || !tab.url) return;
  // 只认 Epic 商店域的页面：任何其他网站 URL 里混入 autoclaim=1 都不得触发真实领取
  if (!/^https:\/\/store\.epicgames\.com\//.test(tab.url)) return;
  if (!/autoclaim=1/.test(tab.url)) return;
  if (info.status !== "complete") return;
  startRun({ dryRun: false, tabId }).catch((e) =>
    console.error("[epic-autoclaim] startRun:", e)
  );
});

chrome.runtime.onMessage.addListener((msg, _s, res) => {
  if (!msg) return false;
  if (msg.type === "get-status") {
    getState().then((s) => res({ ok: true, state: s || {} }));
    return true;
  }
  if (msg.type === "start-dry-run") {
    startRun({ dryRun: true })
      .then(() => getState())
      .then((s) => res({ ok: true, state: s }));
    return true;
  }
  if (msg.type === "start-claim") {
    startRun({ dryRun: false })
      .then(() => getState())
      .then((s) => res({ ok: true, state: s }));
    return true;
  }
  return false;
});

// content.js — 仅顶层 frame 生效；按 background 指令在详情页点「免费获取」+ 确认
// v1.3.0 修复：
//  - expectUrl 握手：旧页面/列表页收到指令直接回 stale-page，不再乱点卡片
//  - 确认按钮排除「不同意/取消」等否定词（旧版 /同意/ 子串会匹配到不同意！）
//  - 移除月份日期误判（"May 15" 之类文案不再被当成即将推出）
//  - owned 检测收敛到按钮/CTA 文本，避免营销文案误报
//  - 支持弹窗内 EULA/年龄 复选框自动勾选

const TAG = "[epic-autoclaim]";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function log(...a) {
  console.log(TAG, ...a);
}

function toast(text, ms = 2500) {
  try {
    let host = document.getElementById("epic-autoclaim-toast");
    if (!host) {
      host = document.createElement("div");
      host.id = "epic-autoclaim-toast";
      host.style.cssText =
        "position:fixed;top:20px;right:20px;z-index:2147483647;background:#222;" +
        "color:#fff;padding:14px 18px;border-radius:8px;font:14px/1.4 sans-serif;" +
        "box-shadow:0 6px 24px rgba(0,0,0,.4);max-width:420px;";
      document.documentElement.appendChild(host);
    }
    host.textContent = text;
    host.style.display = "block";
    if (host._timer) clearTimeout(host._timer);
    host._timer = setTimeout(() => (host.style.display = "none"), ms);
  } catch (_e) {}
}

// ---------- URL matching（与 background 保持一致） ----------
function normUrl(u) {
  return (u || "").split("#")[0].split("?")[0].replace(/\/+$/, "");
}
function pageMatches(url, expectUrl) {
  if (!expectUrl) return true;
  if (normUrl(url) === normUrl(expectUrl)) return true;
  const slugOf = (u) => {
    const m = (u || "").split("?")[0].match(/\/p\/([^\/?#]+)/);
    return m ? m[1] : null;
  };
  const a = slugOf(url);
  const b = slugOf(expectUrl);
  return !!(a && b && a === b);
}

// ---------- page state checks ----------
function cleanText(el) {
  return (el.textContent || "").replace(/\s+/g, " ").trim();
}
function isVisible(el) {
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0;
}

const OWN_RE = /在库中|已在您的库|已拥有|In Library|In your library|You already own/i;
// 整页回退匹配只保留强特异短语；"In your library" 等泛化文案可能出现在推荐位，不做整页匹配
const BODY_OWN_RE = /已在您的库中|You already own this/i;
function checkOwned() {
  const ctaEls = document.querySelectorAll("button, a, [role='button']");
  for (const el of ctaEls) {
    const txt = cleanText(el);
    if (txt && txt.length < 40 && OWN_RE.test(txt)) return true;
  }
  const body = (document.body && document.body.innerText || "").replace(/\s+/g, " ");
  return BODY_OWN_RE.test(body);
}

function checkLoginWall() {
  const ctaEls = document.querySelectorAll("button, a, [role='button']");
  for (const el of ctaEls) {
    const txt = cleanText(el);
    if (/^(登录|登陆|注册或登录|登录以继续|Log ?in|Sign ?in)$/i.test(txt)) return true;
  }
  return false;
}

function checkComingSoon() {
  // 只认明确的"即将推出"文案；不要用月份日期猜测（页面描述里常有）
  const body = (document.body && document.body.innerText || "").replace(/\s+/g, " ");
  return /即将推出|Coming Soon/i.test(body);
}

function checkSuccessText() {
  const body = (document.body && document.body.innerText || "").replace(/\s+/g, " ");
  return /已添加到您的库|添加成功|领取成功|订单已完成|Added to your library|Thank you for your purchase/i.test(body);
}

// ---------- detail page actions ----------
const GET_PATTERNS = [
  /免费获取/,
  /立即获取/,
  /^获取$/,
  /^领取$/,
  /添加到库/,
  /添加到您的?库/,
  /添加至.*库/,
  /添加到帐号/,
  /^兑换$/,
  /Get for free/i,
  /^Get$/i,
  /^Redeem$/i,
];

function findGetButton() {
  const candidates = document.querySelectorAll("button, a, [role='button']");
  for (const el of candidates) {
    const txt = cleanText(el);
    if (!txt) continue;
    if (!GET_PATTERNS.some((re) => re.test(txt))) continue;
    if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 18) continue;
    return el;
  }
  return null;
}

// 否定词优先：绝不能点到「不同意/取消/关闭」
const CONFIRM_RE =
  /^(下订单|立即获取|获取|下单|确认领取|确认购买|确认|同意|我同意|接受|继续|是的|是|Place Order|Accept|I Accept|I understand|Continue|Yes)$/i;
const NEG_RE = /不同意|拒绝|取消|关闭|返回|稍后|Decline|Cancel|Close|Back|Not now|No,? thanks/i;

function findConfirmButton() {
  const scopes = document.querySelectorAll("[role='dialog'], [aria-modal='true']");
  for (const scope of scopes) {
    for (const el of scope.querySelectorAll("button, a, [role='button']")) {
      const txt = cleanText(el);
      if (!txt || txt.length > 24) continue;
      if (NEG_RE.test(txt)) continue;
      if (!CONFIRM_RE.test(txt)) continue;
      if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
      if (!isVisible(el)) continue;
      return el;
    }
  }
  return null;
}

async function clickGetButton() {
  let btn = null;
  const t0 = Date.now();
  while (Date.now() - t0 < 12000) {
    btn = findGetButton();
    if (btn) break;
    await sleep(300);
  }
  if (!btn) {
    if (checkLoginWall()) {
      toast("检测到未登录 Epic，跳过", 3000);
      return { ok: false, reason: "login-required" };
    }
    // 只在确实找不到领取按钮时才看 coming-soon 文案，
    // 避免推荐位/相关促销的 "Coming Soon" 把可领取页面误判成未开领
    if (checkComingSoon()) {
      toast("还未到免费时间，跳过", 2000);
      return { ok: false, reason: "coming-soon" };
    }
    toast("未找到「免费获取」按钮，已跳过", 2500);
    return { ok: false, reason: "no-button" };
  }
  log("found get-button:", cleanText(btn));
  btn.scrollIntoView({ block: "center" });
  await sleep(200);
  const target = btn.closest("button, a, [role='button']") || btn;
  target.click();
  await sleep(1200);
  const confirmed = await confirmPurchase();
  return { ok: confirmed, reason: confirmed ? "clicked" : "confirm-failed" };
}

async function confirmPurchase() {
  // 循环处理：复选框(EULA/年龄) → 确认按钮 → 可能连出多个弹窗 → owned/成功文案即停
  const deadline = Date.now() + 12000;
  let clickedAny = false;
  let lastProgress = Date.now();
  while (Date.now() < deadline) {
    // 1) 勾选弹窗内未勾选的复选框
    const boxes = document.querySelectorAll(
      "[role='dialog'] input[type='checkbox']:not(:checked), [aria-modal='true'] input[type='checkbox']:not(:checked)"
    );
    if (boxes.length) {
      for (const b of boxes) {
        try { b.click(); } catch (_e) {}
      }
      await sleep(500);
      lastProgress = Date.now();
      continue;
    }
    // 2) 点确认按钮
    const btn = findConfirmButton();
    if (btn) {
      log("click confirm:", cleanText(btn));
      btn.click();
      clickedAny = true;
      lastProgress = Date.now();
      await sleep(1200);
      continue;
    }
    // 3) 领取成功信号
    if (checkOwned() || checkSuccessText()) return true;
    // 4) 弹窗已消失且 4s 无任何进展 → 结束
    const hasDialog = !!document.querySelector("[role='dialog'], [aria-modal='true']");
    if (!hasDialog && Date.now() - lastProgress > 4000) {
      // 点过确认但无终态文案，按成功算（避免误报失败）；从未有弹窗则失败
      return clickedAny;
    }
    await sleep(400);
  }
  return clickedAny;
}

// ---------- claim entry ----------
async function claimCurrentPage() {
  // 等 SPA 渲染出正文（最多 ~6s）
  for (let i = 0; i < 20; i++) {
    if ((document.body && document.body.innerText || "").length > 200) break;
    await sleep(300);
  }
  if (checkOwned()) {
    toast("已在库中，跳过", 2000);
    return { ok: true, alreadyOwned: true };
  }
  // 注意：不再提前用整页 coming-soon 文案拦截，改由 clickGetButton 在
  // 找不到领取按钮时再判定，避免推荐位文案误判
  return await clickGetButton();
}

// ---------- page entry（仅顶层 frame） ----------
if (window.self === window.top) {
  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    (async () => {
      try {
        if (msg && msg.type === "claim-this-page") {
          // 握手：当前页面不是目标详情页 → 旧页面抢答，拒绝执行
          if (!pageMatches(location.href, msg.expectUrl)) {
            sendResponse({ ok: false, reason: "stale-page" });
            return;
          }
          sendResponse(await claimCurrentPage());
          return;
        }
        if (msg && msg.type === "ping") {
          sendResponse({ ok: true, url: location.href });
        }
      } catch (e) {
        try {
          sendResponse({ ok: false, reason: "throw: " + (e?.message || e) });
        } catch (_e2) {}
      }
    })();
    return true; // 保持异步响应通道
  });
  log("ready on", location.href);
}

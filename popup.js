// popup.js — display status, expose buttons to start dry or claim runs
const statusEl = document.getElementById("status");
const dryBtn = document.getElementById("dry");
const runBtn = document.getElementById("run");

function fmt(state) {
  if (!state) return "无状态";
  const lines = [];
  lines.push("阶段: " + (state.stage || "?"));
  lines.push("运行时: " + (state.running ? "是" : "否"));
  if (state.queue && state.queue.length) lines.push("剩余: " + state.queue.length);
  if (state.claimed && state.claimed.length) {
    lines.push("已领取(" + state.claimed.length + "): " + state.claimed.map((c) => c.title).join("、"));
  }
  if (state.skipped && state.skipped.length) {
    lines.push("已拥有(" + state.skipped.length + "): " + state.skipped.map((c) => c.title).join("、"));
  }
  if (state.failed && state.failed.length) {
    lines.push("失败(" + state.failed.length + "): " + state.failed.map((c) => `${c.title} [${c.reason}]`).join("、"));
  }
  if (state.error) lines.push("错误: " + state.error);
  if (state.startedAt) lines.push("开始: " + state.startedAt);
  if (state.finishedAt) lines.push("结束: " + state.finishedAt);
  return lines.join("\n");
}

async function refresh() {
  let resp = null;
  try {
    resp = await chrome.runtime.sendMessage({ type: "get-status" });
  } catch (_e) {
    statusEl.textContent = "扩展服务启动中…稍后自动刷新";
    return;
  }
  statusEl.textContent = fmt(resp?.state);
  const running = !!(resp && resp.state && resp.state.running);
  runBtn.disabled = running;
  dryBtn.disabled = running;
}
async function startClaim() {
  statusEl.textContent = "启动真实领取…";
  try {
    await chrome.runtime.sendMessage({ type: "start-claim" });
  } catch (_e) {}
  setTimeout(refresh, 600);
}
async function startDry() {
  statusEl.textContent = "演练中…";
  try {
    await chrome.runtime.sendMessage({ type: "start-dry-run" });
  } catch (_e) {}
  setTimeout(refresh, 600);
}

runBtn.addEventListener("click", startClaim);
dryBtn.addEventListener("click", startDry);

refresh();
setInterval(refresh, 1500);

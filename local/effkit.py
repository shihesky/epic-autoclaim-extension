# effkit —— 三个可迁移的 Agent 效率机制（本地实现）
#
# 思路来源：NVIDIA NVlabs/SoL-Pi（装在 Pi harness 上的效率增强层）。
# 这里是脱离 Pi 的独立实现，任何脚本/Agent 都能 import 或走 CLI 使用。
#
#   1. ObservationPack            大结果落盘成句柄，按需分页取回，不反复进上下文
#   2. EvidencePreservingReducer  长日志压成短凭证，每条引用都可回溯原文校验
#   3. ActionFusion               写入/编辑后的固定后续命令合并成一次调用
#
# CLI:
#   eff obs put  < 大文本            -> 句柄 JSON
#   eff obs get <id> [--page N]      -> 分页取回
#   eff reduce <file> [--max N]      -> 凭证（--json / --digest / --verify）
#   eff fuse "<cmd1>" "<cmd2>" ...   -> 一次调用跑完序列，返回合并结果
#   eff selftest                     -> 自检

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

__version__ = "0.1.0"

HOME = Path(os.environ.get("EFFKIT_HOME", Path.home() / ".cache" / "effkit"))
OBS_DIR = HOME / "observations"
OBS_DIR.mkdir(parents=True, exist_ok=True)

PAGE_SIZE = 80


# ---------------------------------------------------------------------------
# 1. ObservationPack
# ---------------------------------------------------------------------------

def obs_put(text: str, meta: dict | None = None) -> dict:
    """把大文本落盘，返回小句柄。句柄里不含正文，只含位置与摘要。"""
    raw = text.encode("utf-8")
    oid = hashlib.sha256(raw).hexdigest()[:10]
    path = OBS_DIR / f"{oid}.txt"
    path.write_text(text, encoding="utf-8")
    lines = text.splitlines()
    return {
        "id": oid,
        "path": str(path),
        "bytes": len(raw),
        "chars": len(text),
        "lines": len(lines),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "preview": lines[0][:120] if lines else "",
        "meta": meta or {},
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def obs_get(handle: dict | str, page: int = 1, page_size: int = PAGE_SIZE) -> dict:
    """按句柄分页取回正文。page 从 1 开始，超出范围返回空串。"""
    oid = handle if isinstance(handle, str) else handle.get("id")
    if not oid:
        raise ValueError("需要句柄 id")
    path = OBS_DIR / f"{oid}.txt"
    if not path.exists():
        raise FileNotFoundError(f"句柄不存在或已清理: {oid}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    pages = max(1, (len(lines) + page_size - 1) // page_size)
    page = max(1, min(page, pages))
    start = (page - 1) * page_size
    return {
        "id": oid,
        "page": page,
        "pages": pages,
        "lines": len(lines),
        "text": "\n".join(lines[start:start + page_size]),
    }


# ---------------------------------------------------------------------------
# 2. Evidence-Preserving Reducer
# ---------------------------------------------------------------------------

RULES: list[tuple[str, str, str]] = [
    ("error", "错误/异常", r"(?i)(error|exception|traceback|failed|失败|异常|错误|denied|refused|timeout|超时)"),
    ("warn", "警告/重试", r"(?i)(warn|警告|重试|retry|deprecat|跳过|未找到)"),
    ("key", "关键结果", r"(?i)(领取成功|已拥有|汇总|成功|完成|owned|claimed|success|claimed:|免费)"),
]


LEVEL_RE = re.compile(r"\[(CRITICAL|ERROR|WARNING|INFO|DEBUG)\]")


def _classify(line: str) -> tuple[str, str] | None:
    """先认日志级别标记（更准），再退化为关键词匹配。"""
    m = LEVEL_RE.search(line)
    if m:
        lvl = m.group(1)
        if lvl in ("CRITICAL", "ERROR"):
            return "error", "错误/异常"
        if lvl == "WARNING":
            return "warn", "警告/重试"
        if lvl == "INFO":
            return ("key", "关键结果") if re.search(RULES[2][2], line) else None
        return None
    for level, label, pattern in RULES:
        if re.search(pattern, line):
            return level, label
    return None


def reduce_text(text: str, source: str = "<stdin>", max_quotes: int = 12,
                keep_head: int = 2, keep_tail: int = 4) -> dict:
    """长文本 -> 短凭证。只保留命中的行 + 头尾，每条引用带行号与字节偏移。"""
    lines = text.splitlines()
    total = len(lines)
    hits: list[dict] = []
    counts = {"error": 0, "warn": 0, "key": 0}

    offset = 0
    for idx, line in enumerate(lines, start=1):
        hit = _classify(line)
        if hit:
            level, label = hit
            counts[level] += 1
            hits.append({
                "line": idx,
                "level": level,
                "label": label,
                "text": line.strip(),
                "offset": offset,
            })
        offset += len(line.encode("utf-8")) + 1

    # 头尾必留，中间按等级排序取关键行；error > warn > key
    priority = {"error": 0, "warn": 1, "key": 2}
    picked: list[dict] = []
    head_idx = {1, 2}
    tail_idx = set(range(max(1, total - keep_tail + 1), total + 1))
    for h in hits:
        if h["line"] in head_idx or h["line"] in tail_idx:
            picked.append(h)
    rest = sorted(
        (h for h in hits if h not in picked),
        key=lambda h: (priority[h["level"]], h["line"]),
    )
    for h in rest:
        if len(picked) >= max_quotes:
            break
        picked.append(h)
    picked = sorted(picked[:max_quotes], key=lambda h: h["line"])

    kept = len(picked)
    ratio = round(100 * kept / total, 2) if total else 0.0
    digest_lines = [
        f"[日志摘要] {source}",
        f"总 {total} 行 -> 保留 {kept} 行（压缩到 {ratio}%）",
        f"错误 {counts['error']} / 警告 {counts['warn']} / 关键 {counts['key']}",
    ]
    for h in picked[:8]:
        prefix = {"error": "E", "warn": "W", "key": "K"}[h["level"]]
        digest_lines.append(f"{prefix}|L{h['line']}| {h['text'][:160]}")
    digest_lines.append("（每条引用可回溯原文校验：eff reduce <file> --verify）")

    return {
        "version": 1,
        "source": source,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "total_lines": total,
        "kept_lines": kept,
        "compress_ratio": ratio,
        "counts": counts,
        "quotes": picked,
        "digest": "\n".join(digest_lines),
    }


def verify_receipt(receipt: dict, source_text: str) -> tuple[bool, list[int]]:
    """凭证校验：每条引用必须能在原文对应行号处逐字找到。失败就当作没压缩。"""
    lines = source_text.splitlines()
    bad: list[int] = []
    for q in receipt.get("quotes", []):
        n = q["line"]
        if n < 1 or n > len(lines):
            bad.append(n)
            continue
        if q["text"] not in lines[n - 1]:
            bad.append(n)
    return (not bad), bad


def reduce_file(path: str | Path, max_quotes: int = 12, verify: bool = True) -> dict:
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    receipt = reduce_text(text, source=str(p), max_quotes=max_quotes)
    if verify:
        ok, bad = verify_receipt(receipt, text)
        receipt["verified"] = ok
        receipt["bad_quotes"] = bad
    return receipt


# ---------------------------------------------------------------------------
# 3. Action Fusion
# ---------------------------------------------------------------------------

def fuse(steps: list[str] | list[dict], cwd: str | None = None,
         timeout: int = 300, tail_lines: int = 30) -> dict:
    """把「写入/编辑 + 紧随的验证命令」合成一次调用：一次跑完，只回合并结果。

    steps 可以是命令字符串列表，或 [{"name":..., "cmd":...}, ...]。
    每个步骤的完整输出都会走 ObservationPack 落盘，只有尾部摘要回到调用方。
    """
    normalized: list[dict] = []
    for i, s in enumerate(steps, start=1):
        if isinstance(s, str):
            normalized.append({"name": f"step{i}", "cmd": s})
        else:
            normalized.append({"name": s.get("name", f"step{i}"), "cmd": s["cmd"]})

    results: list[dict] = []
    ok = True
    for st in normalized:
        started = time.time()
        proc = subprocess.run(
            st["cmd"], shell=True, cwd=cwd, timeout=timeout,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        merged = (proc.stdout or "") + (proc.stderr or "")
        handle = obs_put(merged, meta={"cmd": st["cmd"], "rc": proc.returncode})
        tail = "\n".join(merged.splitlines()[-tail_lines:])
        results.append({
            "name": st["name"],
            "cmd": st["cmd"],
            "rc": proc.returncode,
            "ok": proc.returncode == 0,
            "seconds": round(time.time() - started, 2),
            "obs": handle["id"],
            "tail": tail,
        })
        if proc.returncode != 0:
            ok = False
            break

    merged_text = "\n\n".join(
        f"### {r['name']} (rc={r['rc']}, {r['seconds']}s)\n{r['tail']}" for r in results
    )
    return {"ok": ok, "steps": results, "merged": merged_text}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _selftest() -> int:
    sample = "\n".join(
        [f"line {i} " + ("ERROR something failed" if i % 37 == 0 else "ordinary chatter")
         for i in range(1, 401)]
    )
    h = obs_put(sample, meta={"test": True})
    assert obs_get(h, page=1)["pages"] == 5, "分页计算错误"
    assert obs_get(h, page=1)["text"].startswith("line 1"), "首页内容错误"

    r = reduce_text(sample, source="selftest")
    assert r["total_lines"] == 400 and r["kept_lines"] <= 12, "压缩结果异常"
    ok, bad = verify_receipt(r, sample)
    assert ok and not bad, f"凭证校验失败: {bad}"

    tampered = r.copy()
    tampered["quotes"] = [{"line": 5, "level": "error", "label": "x", "text": "不存在的内容"}]
    ok2, bad2 = verify_receipt(tampered, sample)
    assert not ok2 and bad2 == [5], "篡改未被发现"

    f = fuse(["echo fused-ok"], tail_lines=5)
    assert f["ok"] and "fused-ok" in f["merged"], "fuse 执行失败"

    print("selftest: 4/4 通过")
    print(f"  样例 400 行 -> 凭证 {r['kept_lines']} 行（{r['compress_ratio']}%）")
    print(f"  样例输出句柄: {h['id']}  落盘 {h['bytes']}B")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eff", description="effkit 命令行入口")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_obs = sub.add_parser("obs", help="ObservationPack")
    sub_obs = p_obs.add_subparsers(dest="act", required=True)
    sub_obs.add_parser("put", help="stdin 大文本 -> 句柄")
    g = sub_obs.add_parser("get", help="按句柄分页取回")
    g.add_argument("id")
    g.add_argument("--page", type=int, default=1)
    g.add_argument("--page-size", type=int, default=PAGE_SIZE)

    r = sub.add_parser("reduce", help="Evidence-Preserving Reducer")
    r.add_argument("file")
    r.add_argument("--max", type=int, default=12, dest="max_quotes")
    r.add_argument("--json", action="store_true")
    r.add_argument("--digest", action="store_true")
    r.add_argument("--verify", action="store_true")

    f = sub.add_parser("fuse", help="Action Fusion：一次调用跑完命令序列")
    f.add_argument("steps", nargs="+")
    f.add_argument("--cwd", default=None)
    f.add_argument("--timeout", type=int, default=300)
    f.add_argument("--tail", type=int, default=30)

    sub.add_parser("selftest", help="自检")

    args = ap.parse_args(argv)

    if args.cmd == "obs":
        if args.act == "put":
            text = sys.stdin.read()
            print(json.dumps(obs_put(text), ensure_ascii=False, indent=2))
        else:
            out = obs_get(args.id, page=args.page, page_size=args.page_size)
            print(out["text"])
            print(f"\n-- page {out['page']}/{out['pages']}  id={out['id']}", file=sys.stderr)
        return 0

    if args.cmd == "reduce":
        if args.verify or args.json or args.digest:
            rec = reduce_file(args.file, max_quotes=args.max_quotes, verify=True)
            if args.verify:
                print(json.dumps({"verified": rec.get("verified"), "bad_quotes": rec.get("bad_quotes")},
                                 ensure_ascii=False))
            elif args.json:
                print(json.dumps(rec, ensure_ascii=False, indent=2))
            else:
                print(rec["digest"])
            return 0
        rec = reduce_file(args.file, max_quotes=args.max_quotes, verify=True)
        print(rec["digest"])
        return 0

    if args.cmd == "fuse":
        res = fuse(args.steps, cwd=args.cwd, timeout=args.timeout, tail_lines=args.tail)
        print(res["merged"])
        return 0 if res["ok"] else 1

    if args.cmd == "selftest":
        return _selftest()

    return 1


if __name__ == "__main__":
    sys.exit(main())

"""Decode final state of epic-autoclaim extension from Edge LevelDB log.

局限：
- 只读 *.log；LevelDB compaction 后数据可能已迁入 *.ldb，此时读不全（定期重跑无妨，
  每次领取后 .log 都是最新写入）。
- 扩展 ID 为硬编码：unpacked 扩展 ID 由加载路径决定，若移动项目目录需同步更新。
"""
import os, json, glob, re

BASE = r"C:/Users/xiaomi/AppData/Local/Microsoft/Edge/User Data/Default/Local Extension Settings/okdpkplblaofgbffimmijaholjppdkec"

def main():
    files = sorted(glob.glob(os.path.join(BASE, "*.log")))
    chunks = []
    for p in files:
        with open(p, "rb") as f:
            chunks.append(f.read())
    blob = b"".join(chunks)
    # Decode the whole blob as utf-8 (lossy), then pull out all { ... } JSON-ish blobs after `epicAutoclaim`
    text = blob.decode("utf-8", errors="replace")
    parts = []
    pos = 0
    while True:
        i = text.find("epicAutoclaim", pos)
        if i < 0:
            break
        # read forward to first '{'
        j = text.find("{", i)
        if j < 0 or j > i + 50:  # the actual JSON value is right after the key
            pos = i + 1
            continue
        # find matching close brace
        depth = 0
        k = j
        while k < len(text):
            c = text[k]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        if depth != 0:
            pos = i + 1
            continue
        snippet = text[j:k + 1]
        # Heuristic: must contain 'epicAutoclaim' log signature
        if '"claimed"' in snippet or '"stage"' in snippet:
            try:
                d = json.loads(snippet)
                parts.append(d)
            except Exception:
                pass
        pos = i + 1

    print("total valid snapshots:", len(parts))
    if not parts:
        return
    # final state
    final = parts[-1]
    print(json.dumps(final, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

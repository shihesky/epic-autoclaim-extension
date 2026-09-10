"""Decode final state of epic-autoclaim extension from Edge LevelDB log."""
import os, json, glob, re

BASE = r"C:/Users/xiaomi/AppData/Local/Microsoft/Edge/User Data/Default/Local Extension Settings/okdpkplblaofgbffimmijaholjppdkec"

def main():
    files = sorted(glob.glob(os.path.join(BASE, "*.log")))
    blob = b"".join(open(p, "rb").read() for p in files)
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

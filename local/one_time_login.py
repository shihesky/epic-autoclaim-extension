"""
一次性登录助手（自动检测版）：在专用 Edge profile 里登录 Epic Games。
启动后弹出浏览器窗口，用户手动登录；脚本每 5 秒轮询一次，
检测到离开 /login 且能访问账户页即视为成功，写 login_ok 旗标后退出。
"""

import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from stealth_patch import apply_stealth

WORKSPACE = Path(__file__).resolve().parent
PROFILE = WORKSPACE / "edge_automation_profile"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
LOGIN_OK_FLAG = PROFILE / "login_ok"

EPIC_LOGIN_URL = "https://www.epicgames.com/login"
ACCOUNT_CHECK_URL = "https://www.epicgames.com/account/personal"  # 未登录会被重定向回 /login

TIMEOUT_SECONDS = 480  # 最多等 8 分钟
POLL_INTERVAL = 5


def looks_logged_in(page) -> bool:
    """双重判定：当前不在 /login，且访问账户页不会被踢回登录页。"""
    try:
        url = page.url
        if "/login" in url:
            return False
        # 访问账户页做权威校验
        page.goto(ACCOUNT_CHECK_URL, wait_until="domcontentloaded", timeout=30_000)
        page.wait_for_timeout(3_000)
        return "/login" not in page.url
    except Exception:
        return False


def main():
    PROFILE.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE),
            executable_path=EDGE,
            headless=False,
            args=[
                "--test-type",
                "--no-first-run",
                "--no-default-browser-check",
                "--window-size=1280,800",
            ],
            ignore_default_args=["--enable-automation"],
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        apply_stealth(ctx)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        print(f"[INFO] Edge 已启动（stealth 已启用），profile：{PROFILE}", flush=True)
        print("[INFO] 正在打开 Epic 登录页，请在窗口中登录...", flush=True)
        page.goto(EPIC_LOGIN_URL, wait_until="domcontentloaded", timeout=60_000)

        deadline = time.time() + TIMEOUT_SECONDS
        logged_in = False
        n = 0
        while time.time() < deadline:
            time.sleep(POLL_INTERVAL)
            n += 1
            # 停留在登录页 → 继续等
            try:
                if "/login" in page.url:
                    if n % 4 == 0:
                        print(f"[WAIT] 还在登录页（{int(deadline - time.time())}s 剩余）...", flush=True)
                    continue
            except Exception:
                continue
            # 已离开登录页，做权威校验
            if looks_logged_in(page):
                logged_in = True
                break
            if n % 4 == 0:
                print(f"[WAIT] 登录中/校验未通过（{int(deadline - time.time())}s 剩余）...", flush=True)

        if logged_in:
            print("[OK] 检测到 Epic 登录成功！正在保存登录态...", flush=True)
            page.wait_for_timeout(2_000)
            ctx.close()
            LOGIN_OK_FLAG.write_text(
                time.strftime("%Y-%m-%d %H:%M:%S 登录成功\n"), encoding="utf-8"
            )
            print(f"[OK] 登录旗标已写入：{LOGIN_OK_FLAG}", flush=True)
            print("[OK] 可运行 claim_epic_free_games.py --dry-run 验证。", flush=True)
        else:
            print("[FAIL] 超时未检测到登录。窗口即将关闭，可稍后重跑本脚本。", flush=True)
            ctx.close()


if __name__ == "__main__":
    main()

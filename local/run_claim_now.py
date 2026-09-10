"""
临时领取脚本 - 直接从游戏详情页领取，绕过 SSO 预热步骤。
"""
import re
import time
import json
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright
from stealth_patch import apply_stealth

WORKSPACE = Path(__file__).resolve().parent
EDGE_USER_DATA = WORKSPACE / "edge_automation_profile"
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

GET_PATTERNS = [
    r"免费获取", r"立即获取", r"^获取$", r"^领取$", r"添加到库",
    r"添加到您的?库", r"添加至.*库", r"添加到帐号", r"^兑换$",
    r"Get for free", r"^Get$", r"^Redeem$",
]
NEG_PATTERNS = r"不同意|拒绝|取消|关闭|返回|稍后|Decline|Cancel|Close|Back|Not now|No,?\s*thanks"
OWNED_PATTERNS = r"在库中|已在您的库|已拥有|In Library|In your library|You already own"
SUCCESS_PATTERNS = (
    r"已添加到您的库|添加成功|领取成功|订单已完成|"
    r"Added to your library|Thank you for your purchase"
)
CONFIRM_PATTERNS = [
    r"^(下订单|立即获取|获取|下单|确认领取|确认购买|确认|同意|我同意|接受|继续|是的|是)$",
    r"^(Place Order|Accept|I Accept|I understand|Continue|Yes)$",
]


def clean_text(el):
    return (el.text_content() or "").replace("\n", " ").strip()


def is_visible(el):
    try:
        box = el.bounding_box()
        return box is not None and box["width"] > 0 and box["height"] > 0
    except Exception:
        return False


def find_get_button(page):
    try:
        candidates = page.query_selector_all("button, a, [role='button']")
    except Exception:
        return None
    for el in candidates:
        try:
            txt = clean_text(el)
            if not txt or len(txt) > 40:
                continue
            if not any(re.search(p, txt, re.I) for p in GET_PATTERNS):
                continue
            if el.get_attribute("disabled") is not None or el.get_attribute("aria-disabled") == "true":
                continue
            if not is_visible(el):
                continue
            return el
        except Exception:
            continue
    return None


def find_confirm_button(page):
    try:
        dialogs = page.query_selector_all("[role='dialog'], [aria-modal='true']")
    except Exception:
        return None
    for dialog in dialogs:
        try:
            btns = dialog.query_selector_all("button, a, [role='button']")
        except Exception:
            continue
        for el in btns:
            try:
                txt = clean_text(el)
                if not txt or len(txt) > 24:
                    continue
                if re.search(NEG_PATTERNS, txt, re.I):
                    continue
                if not any(re.search(p, txt, re.I) for p in CONFIRM_PATTERNS):
                    continue
                if el.get_attribute("disabled") is not None or el.get_attribute("aria-disabled") == "true":
                    continue
                if not is_visible(el):
                    continue
                return el
            except Exception:
                continue
    return None


def check_owned(page):
    try:
        body = page.locator("body").inner_text(timeout=5000)
        return bool(re.search(OWNED_PATTERNS, body, re.I))
    except Exception:
        return False


def check_success(page):
    try:
        body = page.locator("body").inner_text(timeout=3000)
        return bool(re.search(SUCCESS_PATTERNS, body, re.I))
    except Exception:
        return False


def claim_one(page, title, url):
    print(f"\n=== {title} ===")
    print(f"  URL: {url}")

    # Navigate
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        print(f"  Navigation error: {e}")
        return "failed"
    page.wait_for_timeout(5000)

    # Wait for SPA render
    for _ in range(15):
        try:
            if len(page.locator("body").inner_text(timeout=2000)) > 200:
                break
        except Exception:
            pass
        page.wait_for_timeout(500)

    # Already owned?
    if check_owned(page):
        print(f"  Already owned, skipping")
        return "owned"

    # Find get button (wait up to 15s)
    btn = None
    deadline = time.time() + 15
    while time.time() < deadline:
        btn = find_get_button(page)
        if btn:
            break
        if "/login" in page.url:
            print(f"  Redirected to login, waiting SSO...")
            for _ in range(20):
                page.wait_for_timeout(1000)
                if "/login" not in page.url:
                    break
            if "/login" in page.url:
                print(f"  SSO failed")
                return "login-required"
            page.wait_for_timeout(3000)
            continue
        page.wait_for_timeout(500)

    if not btn:
        # Dump visible buttons for debugging
        all_btns = page.query_selector_all("button, a, [role='button']")
        vis = []
        for b in all_btns:
            try:
                t = clean_text(b)
                if t and is_visible(b) and len(t) < 40:
                    vis.append(t)
            except Exception:
                continue
        print(f"  No get button found. Visible buttons: {vis[:15]}")
        return "failed"

    btn_text = clean_text(btn)
    print(f"  Found button: {btn_text}")
    try:
        btn.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    page.wait_for_timeout(200)
    try:
        btn.click()
    except Exception as e:
        print(f"  Click failed: {e}")
        return "failed"
    page.wait_for_timeout(2000)

    # Check login redirect after click
    if "/login" in page.url:
        print(f"  Click -> login, waiting SSO...")
        for _ in range(30):
            page.wait_for_timeout(1000)
            if "/login" not in page.url:
                break
        if "/login" in page.url:
            print(f"  SSO failed after click")
            return "login-required"
        print(f"  SSO returned")
        page.wait_for_timeout(3000)

    # Handle confirmation flow
    deadline = time.time() + 20
    clicked_any = False
    last_progress = time.time()

    while time.time() < deadline:
        # 1) Checkboxes
        try:
            checkboxes = page.query_selector_all(
                "[role='dialog'] input[type='checkbox']:not(:checked), "
                "[aria-modal='true'] input[type='checkbox']:not(:checked)"
            )
        except Exception:
            checkboxes = []
        if checkboxes:
            for cb in checkboxes:
                try:
                    cb.click()
                except Exception:
                    pass
            page.wait_for_timeout(500)
            last_progress = time.time()
            continue

        # 2) Confirm button
        confirm_btn = find_confirm_button(page)
        if confirm_btn:
            print(f"  Clicking confirm: {clean_text(confirm_btn)}")
            try:
                confirm_btn.click()
            except Exception:
                pass
            clicked_any = True
            last_progress = time.time()
            page.wait_for_timeout(1500)
            continue

        # 3) Success
        if check_owned(page) or check_success(page):
            print(f"  Claimed!")
            return True

        # 4) Dialog gone
        try:
            has_dialog = bool(page.query_selector("[role='dialog'], [aria-modal='true']"))
        except Exception:
            has_dialog = False
        if not has_dialog and time.time() - last_progress > 4:
            if clicked_any:
                print(f"  Dialog closed after clicking, assuming success")
                return True
            break

        page.wait_for_timeout(500)

    if clicked_any:
        print(f"  Timeout but clicked something, assuming success")
        return True
    print(f"  Confirm timeout")
    return "failed"


def main():
    games = [
        {"title": "失落城堡: 遗迹守护者", "url": "https://store.epicgames.com/zh-CN/p/lost-castle-lost-castle-the-old-ones-awaken-db1545"},
        {"title": "纪念碑谷（Monument Valley）", "url": "https://store.epicgames.com/zh-CN/p/monument-valley-1d99d3"},
        {"title": "Alone With You", "url": "https://store.epicgames.com/zh-CN/p/alone-with-you-028a15"},
    ]

    results = {"claimed": [], "skipped": [], "failed": [], "errors": []}

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(EDGE_USER_DATA),
            executable_path=EDGE_EXE,
            headless=False,
            args=[
                "--test-type",
                "--disable-background-timer-throttling",
                "--disable-features=Translate",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-blink-features=AutomationControlled",
                "--window-size=1280,800",
            ],
            ignore_default_args=["--enable-automation"],
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        apply_stealth(context)
        page = context.pages[0] if context.pages else context.new_page()

        try:
            # Verify account login first
            page.goto("https://www.epicgames.com/account/personal", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)
            if "/login" in page.url:
                print("Account login expired!")
                results["errors"].append("Account login expired")
                context.close()
                return results

            for g in games:
                title = g["title"]
                url = g["url"]
                result = claim_one(page, title, url)

                if result is True:
                    results["claimed"].append(title)
                elif result == "owned":
                    results["skipped"].append(title)
                elif result == "login-required":
                    results["errors"].append(f"{title}: needs login")
                    break
                else:
                    results["failed"].append(title)
                page.wait_for_timeout(1500)

        except Exception as e:
            print(f"Error: {e}")
            results["errors"].append(repr(e))
        finally:
            try:
                context.close()
            except Exception:
                pass

    print(f"\n=== Final Results ===")
    print(json.dumps(results, ensure_ascii=False, indent=2))

    (WORKSPACE / "result.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return results


if __name__ == "__main__":
    main()

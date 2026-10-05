"""
每周自动领取 Epic Games Store 免费游戏
- 通过专用 Edge profile + 现有登录态免密领取
- 使用 Epic 官方 API 获取免费游戏列表（比页面抓取可靠）
- 改进的按钮匹配逻辑（借鉴 autoclaim-extension v1.3.0 的 content.js）
- 仅在每周一 14:00 由定时任务触发
"""

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urljoin

from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from stealth_patch import apply_stealth

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

WORKSPACE = Path(__file__).resolve().parent
LOG_FILE = WORKSPACE / "epic_claim.log"

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
# 专用自动化 Edge profile（绝不使用 Edge 默认目录——会被拒绝远程调试）
EDGE_USER_DATA = WORKSPACE / "edge_automation_profile"

FREE_GAMES_URL = "https://store.epicgames.com/zh-CN/free-games"
EPIC_STORE_URL = "https://store.epicgames.com/zh-CN/"
ACCOUNT_CHECK_URL = "https://www.epicgames.com/account/personal"
FREE_GAMES_API = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    "?locale=zh-CN&country=CN&allowCountries=CN"
)

# effkit：本地效率工具（ObservationPack / Evidence-Preserving Reducer / ActionFusion）
# 只用于把长日志压成可校验的短摘要，任何异常都不影响领取主流程。
EFFKIT_DIR = Path(r"C:\Users\xiaomi\Tools\agent-efficiency")

# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------

logger = logging.getLogger("epic_claim")
logger.setLevel(logging.INFO)
_fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
_sh = logging.StreamHandler(sys.stdout)
_sh.setFormatter(_fmt)
logger.addHandler(_sh)
_fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
_fh.setFormatter(_fmt)
logger.addHandler(_fh)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def find_edge() -> str:
    for p in EDGE_PATHS:
        if Path(p).exists():
            return p
    raise RuntimeError("未在标准路径找到 msedge.exe，请安装 Edge 浏览器。")


def close_edge_automation_if_running():
    """只关掉在专用 profile 下启动的 Edge，避免影响用户主 Edge。
    说明：wmic 在 Windows 11 24H2+ 已被移除，taskkill 窗口标题过滤不可靠，
    改用 PowerShell CIM 按 CommandLine 过滤（无需管理员权限）。
    """
    try:
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
            "Where-Object { $_.CommandLine -like '*edge_automation_profile*' } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        time.sleep(1)
    except Exception as e:  # noqa: BLE001
        logger.warning("关闭自动化 Edge 时出现异常：%s", e)


# ---------------------------------------------------------------------------
# Epic API — 获取当前免费游戏列表
# ---------------------------------------------------------------------------

def _parse_epic_date(s: str | None) -> float:
    """解析 Epic API 的 ISO 时间字符串，返回 ms 时间戳。"""
    if not s:
        return 0
    # Epic 格式: 2024-01-11T15:00:00.000Z
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.timestamp() * 1000
    except Exception:
        return 0


def fetch_free_games() -> list[dict]:
    """从 Epic 官方 API 获取当前正在免费的促销游戏列表。"""
    req = urllib.request.Request(
        FREE_GAMES_API,
        headers={
            "Accept-Language": "zh-CN",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0"
            ),
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read())

    elements = (
        data.get("data", {}).get("Catalog", {})
        .get("searchStore", {})
        .get("elements", [])
    )
    now_ms = time.time() * 1000
    games = []
    for e in elements:
        slug = e.get("productSlug", "")
        page_slug = ""
        for m in e.get("offerMappings", []):
            if m and m.get("pageSlug"):
                page_slug = m["pageSlug"]
                break
        slug_for_url = page_slug or slug
        if not slug_for_url:
            continue

        # 只认当前时间窗口内有效的促销
        promo_groups = (e.get("promotions") or {}).get("promotionalOffers", [])
        active = False
        for grp in promo_groups:
            for off in grp.get("promotionalOffers", []):
                start_ms = _parse_epic_date(off.get("startDate"))
                if start_ms <= 0:
                    continue  # startDate 缺失/无法解析视为不可信，直接跳过
                end_ms = _parse_epic_date(off.get("endDate")) or float("inf")
                if start_ms <= now_ms <= end_ms:
                    active = True
                    break
            if active:
                break

        if active:
            games.append({
                "title": e.get("title", "未知游戏"),
                "url": f"https://store.epicgames.com/zh-CN/p/{slug_for_url}",
            })

    return games


# ---------------------------------------------------------------------------
# 登录态校验
# ---------------------------------------------------------------------------

def verify_login(page) -> bool:
    """访问账户页，如果未被重定向到 /login 则认为已登录。"""
    try:
        page.goto(ACCOUNT_CHECK_URL, wait_until="domcontentloaded", timeout=30_000)
        page.wait_for_timeout(3_000)
        if "/login" in page.url:
            logger.warning("访问账户页被重定向到登录页，登录态已失效")
            return False
        logger.info("登录态有效，当前 URL: %s", page.url)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("登录态校验异常（按已登录处理）: %s", e)
        return True  # 校验失败不阻塞，让后续流程自然报错


def warmup_store_session(page) -> bool:
    """通过登录页 redirectUri 刷新 store.epicgames.com 的 SSO 会话。

    Epic 账户域 (epicgames.com) 和商店域 (store.epicgames.com) 使用不同的
    session cookie。访问商店首页不会触发 SSO（首页是公开的），
    需要通过登录页带 redirectUri 让 SSO 重建商店会话。
    """
    try:
        # 用登录页带 redirectUri 触发 SSO：已登录则会自动跳回商店
        sso_url = (
            "https://www.epicgames.com/login"
            "?redirectUri=https://store.epicgames.com/zh-CN/"
        )
        logger.info("预热商店会话: %s", sso_url)
        page.goto(sso_url, wait_until="domcontentloaded", timeout=60_000)

        # 等待 SSO 重定向链完成（最多等 20s）
        for _ in range(20):
            page.wait_for_timeout(1_000)
            current = page.url
            if "store.epicgames.com" in current and "/login" not in current:
                break
            if "epicgames.com/id" in current:
                # 可能在身份验证中间页，继续等
                continue

        current = page.url
        if "/login" in current:
            logger.warning("SSO 未完成，停在登录页: %s", current)
            return False

        logger.info("商店 SSO 完成，当前 URL: %s", current)

        # 验证商店登录态：检查 header 是否还有"登录"按钮
        page.wait_for_timeout(3_000)
        if check_login_wall(page):
            logger.warning("商店 SSO 后仍检测到登录按钮，商店会话可能未建立")
            return False

        logger.info("商店会话验证通过")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("商店会话预热失败：%s", e)
        return False


# ---------------------------------------------------------------------------
# 领取逻辑（按钮匹配借鉴 autoclaim-extension v1.3.0 content.js）
# ---------------------------------------------------------------------------

# 「免费获取」类按钮
GET_PATTERNS = [
    r"免费获取",
    r"立即获取",
    r"^获取$",
    r"^领取$",
    r"添加到库",
    r"添加到您的?库",
    r"添加至.*库",
    r"添加到帐号",
    r"^兑换$",
    r"Get for free",
    r"^Get$",
    r"^Redeem$",
]

# 确认弹窗按钮（肯定词）
CONFIRM_PATTERNS = [
    r"^(下订单|立即获取|获取|下单|确认领取|确认购买|确认|同意|我同意|接受|继续|是的|是)$",
    r"^(Place Order|Accept|I Accept|I understand|Continue|Yes)$",
]

# 否定词（绝不点击）
NEG_PATTERNS = r"不同意|拒绝|取消|关闭|返回|稍后|Decline|Cancel|Close|Back|Not now|No,?\s*thanks"

# 已在库中
OWNED_PATTERNS = r"在库中|已在您的库|已拥有|In Library|In your library|You already own"

# 领取成功
SUCCESS_PATTERNS = (
    r"已添加到您的库|添加成功|领取成功|订单已完成|"
    r"Added to your library|Thank you for your purchase"
)

# 需要登录
LOGIN_WALL_PATTERNS = r"^(登录|登陆|注册或登录|登录以继续|Log\s*in|Sign\s*in)$"


def _clean_text(el) -> str:
    return (el.text_content() or "").replace("\n", " ").strip()


def _is_visible(el) -> bool:
    try:
        box = el.bounding_box()
        return box is not None and box["width"] > 0 and box["height"] > 0
    except Exception:
        return False


def check_coming_soon(page) -> bool:
    """仅在确认页面没有领取按钮后调用，避免推荐位文案误判。"""
    try:
        body = page.locator("body").inner_text(timeout=3_000)
        return bool(re.search(r"即将推出|Coming Soon", body, re.I))
    except Exception:
        return False


def check_owned(page) -> bool:
    """检查页面是否显示“已在库中”。
    仅在找不到领取按钮后作为兜底判定（已拥有页面的按钮文本是“在库中”，
    不会命中 GET_PATTERNS）。
    """
    try:
        body = page.locator("body").inner_text(timeout=5_000)
        if re.search(OWNED_PATTERNS, body, re.I):
            return True
    except Exception:
        pass
    return False


def find_get_button(page):
    """在详情页找「免费获取」类按钮。"""
    try:
        candidates = page.query_selector_all("button, a, [role='button']")
    except Exception:
        return None
    for el in candidates:
        try:
            txt = _clean_text(el)
            if not txt or len(txt) > 40:
                continue
            if not any(re.search(p, txt, re.I) for p in GET_PATTERNS):
                continue
            if el.get_attribute("disabled") is not None or el.get_attribute("aria-disabled") == "true":
                continue
            if not _is_visible(el):
                continue
            return el
        except Exception:
            continue
    return None


def find_confirm_button(page):
    """在弹窗中找确认按钮（排除否定词）。"""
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
                txt = _clean_text(el)
                if not txt or len(txt) > 24:
                    continue
                if re.search(NEG_PATTERNS, txt, re.I):
                    continue
                if not any(re.search(p, txt, re.I) for p in CONFIRM_PATTERNS):
                    continue
                if el.get_attribute("disabled") is not None or el.get_attribute("aria-disabled") == "true":
                    continue
                if not _is_visible(el):
                    continue
                return el
            except Exception:
                continue
    return None


def check_success(page) -> bool:
    """检查页面是否显示领取成功文案。"""
    try:
        body = page.locator("body").inner_text(timeout=3_000)
        return bool(re.search(SUCCESS_PATTERNS, body, re.I))
    except Exception:
        return False


def check_login_wall(page) -> bool:
    """检查是否需要登录。优先看 URL，再看页面元素。"""
    # URL 被重定向到 /login → 确定需要登录
    if "/login" in page.url:
        return True
    # 检查页面元素
    try:
        candidates = page.query_selector_all("button, a, [role='button']")
        for el in candidates:
            txt = _clean_text(el)
            if txt and re.search(LOGIN_WALL_PATTERNS, txt, re.I):
                # 排除不可见元素（可能是隐藏的模板节点）
                if _is_visible(el):
                    return True
    except Exception:
        pass
    return False


def _claim_single(page, game_url: str, title: str):
    """跳到详情页，依次点「免费获取 → 下单确认」。
    带导航重试：首次 domcontentloaded 超时则降级到 commit。
    """
    if not game_url:
        return False
    # 尝试导航到详情页（首次 90s，降级 commit 30s）
    nav_ok = False
    for wait_strategy, timeout in [("domcontentloaded", 90_000), ("commit", 30_000)]:
        try:
            page.goto(game_url, wait_until=wait_strategy, timeout=timeout)
            nav_ok = True
            break
        except Exception as e:  # noqa: BLE001
            logger.warning("[%s] 导航失败 (%s, %dms)：%s", title, wait_strategy, timeout, e)
    if not nav_ok:
        logger.warning("[%s] 所有导航策略均失败", title)
        return False

    page.wait_for_timeout(5_000)

    # 等 SPA 渲染
    for _ in range(20):
        try:
            if len(page.locator("body").inner_text(timeout=2_000)) > 200:
                break
        except Exception:
            pass
        page.wait_for_timeout(300)

    # 找「免费获取」按钮（最多等 15s）
    # 不做登录墙提前拦截——即使未登录，商店也会显示“免费获取”按钮，
    # 点击后可能触发登录流程，而账户 session 有效时 SSO 会自动跳转回来。
    # owned/coming-soon 判定延后到找不到按钮时再做，避免推荐位文案误判。
    btn = None
    deadline = time.time() + 15
    while time.time() < deadline:
        btn = find_get_button(page)
        if btn:
            break
        # 已拥有页面会显示“在库中”按钮而非领取按钮，提前判定避免白等 15s
        if check_owned(page):
            logger.info("[%s] 已在库中，跳过", title)
            return "owned"
        # 如果 URL 跳到了 login，说明被重定向了
        if "/login" in page.url:
            # 等待 SSO 自动跳回（最多 20s）
            logger.info("[%s] 页面跳转到登录页，等待 SSO 自动回跳...", title)
            for _ in range(20):
                page.wait_for_timeout(1_000)
                if "/login" not in page.url:
                    break
            if "/login" in page.url:
                logger.warning("[%s] SSO 未自动回跳", title)
                return "login-required"
            # 回跳后重新等按钮
            page.wait_for_timeout(3_000)
            continue
        page.wait_for_timeout(300)

    if not btn:
        if check_login_wall(page):
            return "login-required"
        # 没有领取按钮时才判定已拥有/未开领，避免推荐位文案误判
        if check_owned(page):
            logger.info("[%s] 已在库中，跳过", title)
            return "owned"
        if check_coming_soon(page):
            logger.info("[%s] 尚未开领（coming soon），跳过", title)
            return "coming-soon"
        logger.warning("[%s] 未找到免费获取按钮", title)
        return False

    logger.info("[%s] 找到按钮: %s", title, _clean_text(btn))
    try:
        btn.scroll_into_view_if_needed(timeout=3_000)
    except Exception:
        pass
    page.wait_for_timeout(200)
    try:
        btn.click()
    except Exception as e:  # noqa: BLE001
        logger.warning("[%s] 点击主按钮失败：%s", title, e)
        return False

    page.wait_for_timeout(1_500)

    # 点击后可能触发登录重定向——如果跳到 login，等 SSO 回跳
    if "/login" in page.url:
        logger.info("[%s] 点击后跳转到登录页，等待 SSO 自动回跳...", title)
        for _ in range(30):
            page.wait_for_timeout(1_000)
            if "/login" not in page.url:
                break
        if "/login" in page.url:
            logger.warning("[%s] SSO 未自动回跳", title)
            return "login-required"
        logger.info("[%s] SSO 回跳成功，继续确认流程", title)
        page.wait_for_timeout(3_000)

    return _confirm_purchase(page, title)


def _confirm_purchase(page, title: str) -> bool:
    """循环处理确认弹窗：复选框 → 确认按钮 → 可能连出多个弹窗。"""
    deadline = time.time() + 15
    clicked_any = False
    last_progress = time.time()

    while time.time() < deadline:
        # 1) 勾选弹窗内未勾选的复选框（EULA / 年龄验证）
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

        # 2) 点确认按钮
        confirm_btn = find_confirm_button(page)
        if confirm_btn:
            logger.info("[%s] 点击确认: %s", title, _clean_text(confirm_btn))
            try:
                confirm_btn.click()
            except Exception:
                pass
            clicked_any = True
            last_progress = time.time()
            page.wait_for_timeout(1_200)
            continue

        # 3) 成功信号
        if check_owned(page) or check_success(page):
            logger.info("[%s] 领取成功", title)
            return True

        # 4) 弹窗消失且 4s 无进展 → 结束
        try:
            has_dialog = bool(page.query_selector("[role='dialog'], [aria-modal='true']"))
        except Exception:
            has_dialog = False
        if not has_dialog and time.time() - last_progress > 4:
            return clicked_any

        page.wait_for_timeout(400)

    logger.warning("[%s] 确认超时", title)
    return clicked_any


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def claim_free_games(dry_run: bool = False) -> dict:
    """
    遍历本周免费游戏并点击「免费获取」按钮。
    返回领到的 / 失败的游戏清单。
    """
    summary = {"claimed": [], "skipped": [], "failed": [], "errors": []}

    # 1. 用 API 获取免费游戏列表
    try:
        games = fetch_free_games()
    except Exception as e:  # noqa: BLE001
        logger.error("获取免费游戏列表失败：%s", e)
        summary["errors"].append(f"API 获取失败: {e}")
        # 降级到页面抓取
        games = []

    if games:
        logger.info("API 返回 %d 款免费游戏:", len(games))
        for g in games:
            logger.info("  - %s  %s", g["title"], g["url"])
    else:
        logger.warning("API 未返回游戏，将降级到页面抓取")

    edge_exe = find_edge()
    logger.info("Edge 路径：%s", edge_exe)
    logger.info("专用 Profile：%s", EDGE_USER_DATA)

    # 检查 profile 是否存在且有 cookies
    cookies_file = EDGE_USER_DATA / "Default" / "Network" / "Cookies"
    if not cookies_file.exists():
        msg = (
            "自动化 Edge profile 还没初始化。"
            "请先运行 one_time_login.py 完成 Epic 登录。"
        )
        logger.error(msg)
        summary["errors"].append(msg)
        return summary

    close_edge_automation_if_running()

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(EDGE_USER_DATA),
            executable_path=edge_exe,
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
            # 登录态校验
            if not dry_run:
                if not verify_login(page):
                    msg = (
                        "Epic 登录态已失效。请运行 one_time_login.py 重新登录。"
                    )
                    logger.error(msg)
                    summary["errors"].append(msg)
                    return summary
                # 校验通过，写入 login_ok 标记
                login_ok = EDGE_USER_DATA / "login_ok"
                if not login_ok.exists():
                    login_ok.write_text(
                        time.strftime("%Y-%m-%d %H:%M:%S 登录校验通过\n"),
                        encoding="utf-8",
                    )
                    logger.info("已写入 login_ok 标记")

                # 预热商店会话（刷新 store.epicgames.com 的 SSO cookie）
                # SSO 可能失败（token 过期），但不阻塞——按钮点击也会触发登录流程
                warmup_store_session(page)

            # 如果 API 没拿到列表，降级到页面抓取
            if not games:
                games = _scrape_games_from_page(page)

            if not games:
                logger.info("本周没有需要领取的免费游戏")
                return summary

            if dry_run:
                for g in games:
                    summary["skipped"].append(g["title"])
                logger.info("dry-run 模式，跳过 %d 款游戏", len(games))
                return summary

            # 逐个领取
            for g in games:
                title = g["title"]
                url = g["url"]
                logger.info("开始领取：%s", title)
                result = _claim_single(page, url, title)

                # 登录墙重试：刷新商店会话后再试一次
                if result == "login-required":
                    logger.info("[%s] 检测到登录墙，尝试刷新商店会话后重试...", title)
                    if warmup_store_session(page):
                        result = _claim_single(page, url, title)

                if result is True:
                    summary["claimed"].append(title)
                    logger.info("[%s] 领取成功", title)
                elif result in ("owned", "coming-soon"):
                    summary["skipped"].append(title)
                elif result == "login-required":
                    summary["errors"].append(f"{title}: 需要登录（重试后仍失败）")
                    # 登录确实失效，没必要继续
                    break
                else:
                    summary["failed"].append(title)
                page.wait_for_timeout(1_500)

        except PlaywrightTimeoutError as e:
            logger.error("页面超时：%s", e)
            summary["errors"].append(str(e))
        except Exception as e:  # noqa: BLE001
            logger.exception("领取流程异常：%s", e)
            summary["errors"].append(repr(e))
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass

    return summary


def _scrape_games_from_page(page) -> list[dict]:
    """降级方案：从免费游戏页面抓取卡片。"""
    games = []
    try:
        page.goto(FREE_GAMES_URL, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(8_000)
        for _ in range(6):
            page.mouse.wheel(0, 1500)
            page.wait_for_timeout(1_000)

        cards = page.locator("a[data-testid^='offer-card']").all()
        logger.info("页面抓取到 %d 个候选卡片", len(cards))
        for card in cards:
            try:
                title_el = card.locator(
                    "div[data-testid='offer-card-info'] [data-testid='offer-card-title'], "
                    "div[data-testid='offer-card-info'] h3, "
                    "div[data-testid='offer-card-info'] span"
                ).first
                title = title_el.inner_text().strip() if title_el.count() else "未知游戏"
                href = card.get_attribute("href") or ""
                if not href.startswith("http"):
                    href = urljoin("https://store.epicgames.com", href)
                if href:
                    games.append({"title": title, "url": href})
            except Exception:  # noqa: BLE001
                continue
    except Exception as e:  # noqa: BLE001
        logger.warning("页面抓取失败：%s", e)
    return games


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="自动领取 Epic 周免游戏")
    parser.add_argument("--dry-run", action="store_true", help="只列举，不真正点击")
    parser.add_argument(
        "--wechat",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="完成后推送结果（默认开启，--no-wechat 关闭）",
    )
    args = parser.parse_args()

    logger.info("=== Epic 周免领取开始 ===")
    try:
        summary = claim_free_games(dry_run=args.dry_run)
    except Exception as e:  # noqa: BLE001
        logger.exception("脚本顶层失败：%s", e)
        summary = {"claimed": [], "skipped": [], "failed": [], "errors": [repr(e)]}

    logger.info(
        "汇总：领取 %d，已拥有 %d，失败 %d，错误 %d",
        len(summary["claimed"]),
        len(summary["skipped"]),
        len(summary["failed"]),
        len(summary["errors"]),
    )

    # 落盘到 workspace 便于第三方任务读取
    (WORKSPACE / "result.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if args.wechat and not args.dry_run:
        _push_wechat(summary)

    return summary


def log_digest(max_quotes: int = 8) -> str:
    """把本次运行的长日志压成短凭证摘要（每条引用可回溯原文校验）。

    护栏：effkit 缺失、日志不存在、压缩失败或校验不通过 → 一律返回空串，
    主流程与推送内容不受影响。
    """
    try:
        if str(EFFKIT_DIR) not in sys.path:
            sys.path.insert(0, str(EFFKIT_DIR))
        import effkit

        receipt = effkit.reduce_file(LOG_FILE, max_quotes=max_quotes, verify=True)
        if not receipt.get("verified", False):
            logger.warning("日志摘要校验未通过，放弃附加摘要")
            return ""
        body = "\n".join(
            f"· {q['text'][:110]}"
            for q in receipt["quotes"]
            if q["level"] in ("error", "key")
        )
        return (
            f"\n\n[日志摘要] {receipt['total_lines']} 行 → "
            f"{receipt['kept_lines']} 行（错误 {receipt['counts']['error']}）\n"
            + (body or "  无关键行")
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("日志摘要不可用（忽略）：%s", e)
        return ""


def _push_wechat(summary: dict):
    """
    通过 Windows 任务计划调用 WeChatWork / 微信的推送机制。
    首选：从环境变量 WECHAT_PUSH_KEY 读取 pushplus/sct.ft07.com 等通道。
    降级：写入 wechat_payload.txt 让外部 watchdog 读取。
    """
    text = (
        f"【Epic 周免领取结果】\n"
        f" 领取：{len(summary['claimed'])}  失败：{len(summary['failed'])}\n"
        + ("\n".join(f" - {g}" for g in summary["claimed"]) or "  无")
        + (
            "\n失败：\n" + "\n".join(f" - {g}" for g in summary["failed"])
            if summary["failed"]
            else ""
        )
        + log_digest()
    )

    payload_file = WORKSPACE / "wechat_payload.txt"
    payload_file.write_text(text, encoding="utf-8")
    logger.info("已写入微信推送载荷：%s", payload_file)

    # 如果用户配了 pushplus 之类的服务，调用它
    push_key = os.environ.get("WECHAT_PUSH_KEY")
    if push_key:
        try:
            # Server酱 .send 接口要求 application/x-www-form-urlencoded 表单，
            # 发 JSON body 会被静默拒绝
            data = urlencode({"title": "Epic 周免", "desp": text}).encode("utf-8")
            req = urllib.request.Request(
                "https://sct.ftqq.com/" + push_key + ".send",
                data=data,
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10)
            logger.info("已通过 WECHAT_PUSH_KEY 推送")
        except Exception as e:  # noqa: BLE001
            logger.warning("推送失败，请检查 WECHAT_PUSH_KEY：%s", e)


if __name__ == "__main__":
    main()

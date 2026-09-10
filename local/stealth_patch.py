"""
给 Playwright 挂 stealth 指纹，降低 Cloudflare / Epic 风控识别率。

用法（在 launch_persistent_context 之后）：
    from stealth_patch import apply_stealth
    apply_stealth(context)

优先使用 playwright-stealth 2.x 的完整指纹方案（navigator.webdriver、
chrome.runtime、permissions、plugins、webgl vendor 等全套伪装）；
若其初始化失败，退回到手工注入最关键的几条 navigator 遮蔽脚本。
"""

import logging

logger = logging.getLogger("epic_claim")

_stealth = None
try:
    from playwright_stealth import Stealth

    _stealth = Stealth()
except Exception as _e:  # noqa: BLE001
    logger.warning("playwright-stealth 不可用，退回手工指纹注入：%s", _e)

# 手工兜底脚本：遮蔽最常见的自动化特征
_FALLBACK_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
window.chrome = window.chrome || { runtime: {} };
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
Object.defineProperty(navigator, 'permissions', {get: () => ({ query: () => Promise.resolve({ state: 'granted' }) }) });
const getParameter = WebGLRenderingContext.prototype.getParameter;
WebGLRenderingContext.prototype.getParameter = function (p) {
    if (p === 37445) return 'Google Inc. (NVIDIA)';
    if (p === 37446) return 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0)';
    return getParameter.call(this, p);
};
"""


def apply_stealth(context) -> None:
    """对 BrowserContext 或 Page 应用 stealth 指纹。"""
    if _stealth is not None:
        try:
            _stealth.apply_stealth_sync(context)
            logger.info("stealth 指纹已应用（playwright-stealth 全套方案）")
            return
        except Exception as e:  # noqa: BLE001
            logger.warning("playwright-stealth 应用失败，退回手工注入：%s", e)
    try:
        context.add_init_script(_FALLBACK_JS)
        logger.info("stealth 指纹已应用（手工兜底方案）")
    except Exception as e:  # noqa: BLE001
        logger.warning("手工 stealth 注入也失败：%s", e)

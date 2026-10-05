# local/ — Epic 周免自动化外围脚本（本机专属）

> ⚠️ 这些脚本包含本机专属配置（绝对路径、Edge 扩展 ID），仅适用于维护者的 Windows 机器。
> 完整链路是「Playwright 备用方案 + 扩展主方案」双轨，详见下文。

## 完整链路

```
[WorkBuddy 自动化「每周自动领取游戏」]
  每周一 14:00 (FREQ=WEEKLY;BYDAY=MO;BYHOUR=14;BYMINUTE=0)
        │
        ▼
claim_epic_free_games.py   ← 主方案：Playwright + 专用 Edge profile
        │  ① Epic API 拉取免费列表（失败降级页面抓取）
        │  ② 校验登录态（失效则报错提示重跑 one_time_login.py）
        │  ③ 逐个详情页点「免费获取」+ 确认弹窗
        │  ④ 结果写 result.json + epic_claim.log
        │  ⑤ 微信推送（见下）
        ▼
微信推送：
  - 配置了环境变量 WECHAT_PUSH_KEY → 直接调 sct.ftqq.com (Server酱)
  - 未配置 → 写 wechat_payload.txt，由外部 watchdog 读取

read_ext_storage.py        ← 辅助：直读主 Edge 扩展的 LevelDB，
                              还原 epic-autoclaim 扩展（本仓库根目录）的
                              chrome.storage.local 最终状态（claimed/failed）
one_time_login.py          ← 初始化：弹浏览器窗口手动登录 Epic 一次，
                              写 login_ok 旗标，之后脚本免密复用登录态
run_claim_now.py           ← 备用：硬编码游戏列表的临时领取脚本（少用）
stealth_patch.py           ← 公共模块：playwright-stealth 指纹伪装 + 手工兜底
```

## 初始化（新机器重建环境）

```powershell
pip install -r local/requirements.txt
python local/one_time_login.py        # 手动登录 Epic（最多等 8 分钟）
python local/claim_epic_free_games.py --dry-run   # 预演，不点击
python local/claim_epic_free_games.py             # 正式领取 + 微信推送
```

## 环境变量

| 变量 | 用途 |
|---|---|
| `WECHAT_PUSH_KEY` | Server酱 (sct.ftqq.com) SendKey，配置后自动推送领取结果 |

## 本机专属配置（换机器需改）

- `claim_epic_free_games.py`：`EDGE_PATHS`（msedge.exe 路径）、`EDGE_USER_DATA`（脚本同级 `edge_automation_profile/`，不随仓库分发）
- `read_ext_storage.py`：`BASE` 常量里的 Edge 扩展 ID 目录（`okdpkp...`），扩展重装后会变
- 触发方式：维护者用 WorkBuddy 内置自动化定时触发；如改用 Windows 任务计划程序，建议任务指向 `python local/claim_epic_free_games.py`

## 运行产物（不入库）

`result.json`、`wechat_payload.txt`、`epic_claim.log`、`edge_automation_profile/`（含登录态 Cookie，**绝不提交**）。

## effkit：日志摘要（Evidence-Preserving Reducer）

`local/effkit.py` 是从 NVIDIA [SoL-Pi](https://github.com/NVlabs/SoL-Pi) 抽出的三个效率机制的独立实现
（ObservationPack / Evidence-Preserving Reducer / ActionFusion），仅依赖标准库。

本机安装位置：`C:/Users/xiaomi/Tools/agent-efficiency/effkit.py`，命令行 `eff`（`C:/Users/xiaomi/bin` 已在 PATH）。
完整用法见该目录的 README.md。

`claim_epic_free_games.py` 里的接入点：

- 新增 `log_digest()`：把 `epic_claim.log` 压成短凭证（行号可回溯、逐字校验），附加到微信推送末尾
- 护栏：effkit 缺失 / 日志不存在 / 压缩失败 / 校验不通过 → 返回空串，领取主流程不受影响
- 实测：374 行日志 → 8 行引用（约 600 字），校验 `verified: true`

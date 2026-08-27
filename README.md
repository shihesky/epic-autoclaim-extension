# Epic 周免自动领取 (epic-autoclaim-extension)

Edge 浏览器扩展（Manifest V3），在主 Edge 真实登录态下自动领取 Epic Games 每周免费游戏。

## 功能

- 每周一自动打开带 `autoclaim` 标记的页面触发领取流程
- 在 Edge 真实登录态下运行，无需额外输入账号密码
- 支持领取结果检测与状态展示（popup 面板）
- 支持定时任务（`alarms`）+ 页面自动触发两种模式

## 安装

1. 打开 Edge，进入 `edge://extensions/`
2. 开启「开发人员模式」
3. 点击「加载解压缩的扩展」，选择本项目目录
4. 扩展安装完成后，进入任意 `store.epicgames.com` 页面即可看到生效

## 使用

- 扩展默认由每周一定时任务自动触发（配合 Windows 任务计划程序打开带 `?autoclaim=1` 的 Epic 商店页面）
- 点击扩展图标打开 popup，可查看最近一次领取状态

## 文件结构

```
├── manifest.json    # MV3 清单
├── background.js    # 后台 service worker（定时与领取逻辑）
├── content.js       # 页面注入脚本（领取操作）
├── popup.html       # 弹窗界面
└── popup.js         # 弹窗逻辑
```

## 免责声明

本项目仅供学习交流使用，请遵守 Epic Games 服务条款。

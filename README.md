# Codex Auto Pilot

Windows 11 上的第三方 Codex 桌面助手。普通会话或原生 Goal 因额度耗尽而中断时，工具会等待额度恢复，再尝试让原会话继续运行。本项目与 OpenAI 无隶属关系。

**[下载 Windows 预览版 v0.2.0-preview.2](https://github.com/white6688/codex-auto-pilot/releases/tag/v0.2.0-preview.2)** · [部署说明](docs/INSTALL.md) · [已知限制](docs/KNOWN_ISSUES.md)

> 默认开启自动恢复。恢复后的任务会继续消耗套餐额度，并可能切换桌面当前会话。首次使用建议先在设置中限定项目范围。
>
> 已验证官方额度读取、跨进程排队和隔离环境中的 Goal 续跑。真实账户自然耗尽后自动恢复的完整流程，以及桌面端 Goal 全程回显，仍待验证。

![浅色运行总览（模拟数据）](docs/overview-light.png)

[查看深色预览](docs/overview-dark.png) · 蓝底白勾表示开启，空框表示关闭。在「设置」中选择「深色模式」并保存即可切换主题。

## 快速使用

1. 使用已登录的 Microsoft Store 版 Codex。退出其他自动续跑工具，避免争抢。工具不会停止它们。
2. 在发布页下载 `CodexAutoPilot-Portable.zip`，解压后双击 `CodexAutoPilot.exe`。如需安装到当前用户目录，下载 `CodexAutoPilot-Setup.zip`，解压后按[部署说明](docs/INSTALL.md)运行安装脚本。两种方式都无需另装 Python。GitHub 自动生成的 Source code 压缩包仅含源码。
3. 确认总览显示监控状态和官方窗口。默认全局开启，30 秒检查一次，串行恢复，可自动打开目标会话。首次运行从现有文件末尾建立基线，避免重放旧任务。希望在夜间工作时请提前启动。
4. 在会话管理中按 ID 或路径查找目标，可关闭单个会话或调整优先级。设置支持项目目录列表，包含子目录，排除优先。关闭窗口保留托盘，显式退出停止监控。已由 Codex 接收的请求仍归 Codex 管理。
5. 查看运行日志，只有同一消息 ID 对应的回合出现模型输出或已完成命令，才标为已执行。若显示提交结果未知，请先查原会话与排队内容。程序不会自动重发该事件。

自定义恢复文案仅用于普通会话。原生 Goal 先恢复原状态，再向同一会话排入一次专用唤醒消息。程序要求目标、创建时间和预算不变，且同一唤醒回合出现执行证据、原目标累计用量增加。开启后可能切换桌面当前页面。可在设置关闭「恢复原 Goal」。不会把原任务推理档位改高，正常续跑沿用原会话配置，仍会消耗套餐额度。监控、调度、解析和查询本身不调用模型。

## 工程入口

- [源码调查](docs/RESEARCH.md) · [架构](docs/ARCHITECTURE.md) · [兼容性](docs/COMPATIBILITY.md)
- [测试记录](docs/TEST_REPORT.md) · [安全](docs/SECURITY.md) · [限制](docs/KNOWN_ISSUES.md) · [路线](ROADMAP.md)

开发测试使用 Python 3.13。安装 requirements.txt 后运行 python -m unittest discover。离线协议测试见测试记录。

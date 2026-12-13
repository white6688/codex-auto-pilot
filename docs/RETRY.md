# Codex Auto Retry 源码调查

2026-12-12 核对了 [GitHub 最新稳定发行版 v0.7.12](https://github.com/sybxxx/codex-auto-retry/releases/tag/v0.7.12)、近期 12 条提交记录及 [HEAD 源码快照](https://github.com/sybxxx/codex-auto-retry/tree/867da682d1863c4d4eb142aab3078aca4df8e0f3/scripts/source)。ZIP 注释、提交列表首项均为 `867da682d1863c4d4eb142aab3078aca4df8e0f3`，提交标题为发布 v0.7.12。用户此前安装的版本号与最新稳定版本号一致。未核对旧安装二进制的哈希。

## 为什么额度恢复后可能没有继续

**上游重试链存在 30 分钟硬上限，即使把重试次数设得很大，也无法依靠它跨越数小时的套餐限制。** 这项限制有上游测试覆盖。以下证据来自静态阅读，文件均相对 `scripts/source/`。没有对应时段的本机事件与守护进程记录，不能据此断言用户当时触发了哪条路径。

| 可能中断的位置 | 源码与证据 | 可核查的现象 |
| --- | --- | --- |
| 没有创建重试任务 | `events.go` 的 `parseRelevantEvent` 只接收部分生命周期事件，独立的 `event_msg/error` 和额度快照未进入该分支。重试决策依赖 `task_complete` 的错误或空响应 | 只有独立错误事件、没有匹配回合的结束事件 |
| 等待期间先耗尽重试次数 | `classifier.go` 的 `classifyFailure` 将 HTTP 429 归为 `rate_limit`。默认值见 `config.go:67`，连续无进展 5 次，一次故障共 15 次。未识别错误默认还受 3 次上限约束 | `retry exhausted`，核对类别和计数。实际配置可能不同 |
| 等待时间过长 | `retry_state.go:8,411-417` 在再次调度时检查累计时长，`daemon.go:824` 在领取到期任务前再次判断。超过 30 分钟则终止，`transport_recovery.go` 的重开逻辑也有时限 | `recovery_time_limit`。在 Go 实现中未找到 `account/rateLimits/read` 或 `account/rateLimits/updated` 驱动的独立唤醒流程 |
| 原生 Goal 被保护 | `goal_recovery.go` 的 `handleGoalUpdatedLocked` 和 `goalRequiresHold` 会对 `usageLimited` 保持挂起，常规路径清除待重试和等待确认的任务。`shared_controller.go:656` 的 `appGoalHoldReason` 也拒绝该状态 | `goal_held` 或 `goal_usage_limited`。后续状态解除也不等于原重试记录还在 |
| 桌面端没有可操作的会话所有者 | `codex_ipc_windows.go:57` 的 `StartTurn` 要先定位目标所有者。`shared_controller.go` 的 `Dispatch` 会在找不到时返回稍后重试 | `codex_thread_owner_unavailable`，需要对比打开、切换、未加载和重启后的实测结果 |

## 后台进程与冲突判定

仓库根目录 `.mcp.json` 以 `codex-auto-retry-mcp.exe mcp` 启动管理接口。`main.go:90` 在 `mcp` 分支启动 `mcp_server.go` 的 `runManagementMCP`，通过标准输入输出提供管理服务，返回后退出。该分支不会继续获取 `daemon.lock` 或启动重试调度。`supervise` 负责监护，默认的 `run` 分支才启动守护逻辑。

仅看到 MCP 进程不足以认定旧软件正在恢复任务。应核实运行模式、实际守护进程及近期调度日志，允许提示冲突，保留原软件与配置。不能仅凭可执行文件名推断参数。

## 可借鉴的实现

1. **增量读取和去重。** `scanner.go` 的 `scanSessionDirectory` 同时考虑普通和归档目录。首次建立文件末尾基线，后续基于偏移读取追加内容。带两个 UUID 的文件名取第一个作为会话 ID。Goal 事件采用载荷目标。`events.go` 的 `eventKey` 组合会话、类型、回合、时间和内容摘要，`retry_state.go:173` 排除重复事件。文件缩短时直接跳到当前末尾，有漏掉新事件的风险。
2. **临时故障与熔断。** `runner.go:345` 的 `retryDelay` 可选固定、线性或指数延迟，默认从 5 秒开始，最高 300 秒。有效进展可重置连续计数。对本项目，套餐等待单独持久化，超时或提交结果未知先核实原回合，明确认证失败需转人工。
3. **桌面通信。** `shared_controller.go:404` 的 `preflight` 探测桌面传输方式。旧式标准输入输出模式可独立使用项目称为 official IPC 的本地机制。`codex_ipc_windows.go` 通过 Windows 命名管道 `\\.\pipe\codex-ipc` 完成初始化，按会话查找所有者，向指定客户端请求继承线程设置并以空输入启动回合。命名来源于该项目，未证实属于官方稳定协议。
4. **共享服务。** 默认关闭。启用且确认桌面连接该服务时，`Dispatch` 判断线程是否加载，按需调用 `thread/resume`，读取线程状态，并在提交前复查 Goal。普通会话由 `startAppConversation` 优先提交空输入，仅在明确不支持空输入时才提交提示词。允许恢复的 `blocked` Goal 可通过 `thread/goal/set` 仅改变状态。该项目以失败前 2 秒至后 5 秒辅助匹配阻塞，时间邻近不足以单独证明用户没有主动暂停。
5. **子任务与回执。** 共享服务路径仅处理空响应的子任务，通过 `injectSubagentNotice` 通知父会话，并复查子会话是否已运行。`subagent_recovery.go` 处理关联事件。`daemon.go` 从待重试切换到等待确认，`retry_state.go` 关联实际启动、用户操作、进展及回合结束。对本项目，已发出请求和已接受请求均不得直接计为恢复成功。

## 历史修正与测试边界

- [c03acc66](https://github.com/sybxxx/codex-auto-retry/commit/c03acc661e06f15f6da95410d4ed9b290a1b195e) 将桌面 IPC 重试与共享后端解耦。[661dea95](https://github.com/sybxxx/codex-auto-retry/commit/661dea95fbfb8a425ea33d70435642873a97e059) 调整认证重试上限与次数保留。上述历史依据来自提交信息，现行行为另由快照核对。
- `recovery_policy_test.go` 中的 `TestRecoveryChainStopsAtTimeSafetyLimit` 将次数上限调高并注入超时 1 秒，预期停止。另有 `TestConsecutiveNoProgressLimitStopsBeforeRecoveryBudget` 覆盖连续无进展。
- `daemon_test.go` 覆盖手动操作取消、暂停后拒绝过期结果、已确认子任务通知不重复发送及会话生命周期复查。
- `shared_controller_test.go` 的 `TestSharedControllerResumesUnloadedTaskAndDesktopObservesRetry` 使用模拟服务和第二条观察连接。`codex_ipc_windows_test.go` 的实机探测可在路由不可用时跳过，只检查可连接性。这些测试均不能证明本机客户端真实续跑。本次没有执行第三方程序或测试。

## 许可

根目录 `LICENSE` 为 MIT，版权归属 Copyright (c) 2026 sybxxx (TQY Local Tools)。本调查仅分析实现。若后续复制实质代码，应保留版权和许可文本，分发相关依赖时还需核对 `THIRD_PARTY_NOTICES.md`。

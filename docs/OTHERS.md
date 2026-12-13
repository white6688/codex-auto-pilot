# 日志监控与桌面队列实现调查

2026-12-12 静态审阅。将 GitHub 源码归档的 ZIP 注释与对应仓库的最新提交记录比对，两个 SHA 均一致。下文测试部分描述上游用例覆盖范围，未运行第三方程序或测试。两个项目都没有提供这台电脑上旧工具失效的直接证据。

## unsnooze

[v1.21.2 源码](https://github.com/saaranshM/unsnooze/tree/3b8f13b2ff66f1b9deccfcb7ebd487a9614f7cea)，提交 `3b8f13b2ff66f1b9deccfcb7ebd487a9614f7cea`。根目录 LICENSE 为 MIT，Copyright (c) 2026 Saaransh Menon。

### 从日志到重新执行

1. `src/watcher.js` 的 `codexSource` 与 `createWatcher` 按文件保存字节偏移。内部 `readAppended` 只消费最后一个换行符之前的完整行。首次冷启动把已存在的文件定位到末尾，文件变短也定位到新末尾。这样可避开旧任务回放，但可能跳过截断后已经写入的新事件。恢复程序应将读取进度与任务更新一起提交，并通过最新回合状态对账。
2. `src/watchers/codex.js` 的 `parseRolloutLines` 关联额度快照和错误。`parseSnapshot` 在多个耗尽窗口中取最晚恢复时间，对付费余额耗尽、工作区限制等情况单独判断。`previousSnapshot` 从同一文件当前读取位置之前补充上下文。只剩极少额度时使用的经验判断不宜直接作为自动发送依据。
3. `src/state.js` 的 `updateState` 在文件锁内读取、修改、写入状态。`upsertSession` 合并相近时间的重复发现，`dueSessions` 按绝对时间选出待处理记录。重启后仍需有进程重新读取这些记录。唤醒或重启后应重新查询官方额度，避免仅凭时间触发。
4. `src/resumer.js` 的 `assessPane`、`planFor`、`claimStopForResume`、`reviveTarget` 处理目标归属、恢复计划、竞争及进程重建。`src/multiplexers/headless.js` 的 `createHeadless` 跟踪进程退出与输出。`src/agents/codex.js` 的 `resumeArgs` 在无终端环境使用 `codex exec ... resume`。其缺少 ID 时回退到 `--last` 的逻辑不适合本项目。此路径不能保证桌面端同步。
5. `src/monitor.js` 的 `tick` 调用 `src/watchers/codex.js` 的 `hasCodexProgressAfter`，从尾部倒查中断后的模型消息或工具调用，以及更新的限制事件。文件不可读时该函数返回空值，上游允许回退。本项目应保留“待核实”，还要区分用户手动发起的新回合与本次自动恢复。

### 证据与边界

- `src/agents/codex.js` 的 `reviveRefusals` 明确识别已有进程持有写入权和不能单独恢复未加载子 Agent 的拒绝原因。遇到前者应定位拥有原会话的服务，遇到后者应检查父任务状态。单纯增加 CLI 重试次数无助于消除这些限制。
- `test/codex-premium-limit.test.js` 覆盖跨批次和重启、周窗口更晚、余额状态与单独出现 99% 的区别。`test/codex-progress.test.js` 覆盖提示消失但未产生输出、重试仍被拒绝、回滚后的最新日志与跨块长行。
- 历史修复包括 [6211e8ee](https://github.com/saaranshM/unsnooze/commit/6211e8ee) 对子 Agent 与拒绝恢复的处理、[ed039bd1](https://github.com/saaranshM/unsnooze/commit/ed039bd1) 对多行页脚下未提交提示的识别、[a5b7b656](https://github.com/saaranshM/unsnooze/commit/a5b7b656) 对后台进程清理的修复。终端外观会变化，优先核对协议事件。

## Codex Desktop Usage Monitor Windows

[v3.3.6 源码](https://github.com/JiaYang-BUAA/Codex-Desktop-Usage-Monitor-Windows/tree/f2f5e1bf67c870530037f46f780ae8fc8a782049)，提交 `f2f5e1bf67c870530037f46f780ae8fc8a782049`。根目录 LICENSE 为 MIT，Copyright (c) 2026 Codex Usage Monitor contributors。另见 NOTICE.md 的界面注入思路来源和外部数据说明。这里仅参考设计。若复制两项目源码或实质部分，需要保留相应版权声明和许可全文。

### 额度与状态

- `scripts/usage-client.mjs` 使用 `account/rateLimits/read` 与 `account/rateLimits/updated`，按 limitId 合并更新。`parseLocalTokenUsageEvent` 解析 token_count。`parseLocalTaskCompleteEvent` 和 `quotaExceededFromCompletion` 识别 event_msg 下 task_complete 的 error.codex_error_info 为 usage_limit_exceeded，从回合、时间与重置时间计算事件摘要。Token 数量不能用于推算订阅剩余比例。
- `normalizeUsageView` 遍历多池，`toOfficialUsageSource` 对 Pro 主窗口显示有特判。恢复依据 `buildResumeQuota` 只使用 codex 池或兼容快照的原始窗口。`scripts/usage/history.mjs` 的 `quotaWindowId` 仅识别 300 分钟及 6 到 8 天的周期。模型独立池或新周期不能直接套用这套逻辑。应从实际响应保存池 ID、窗口与模型关联证据，未知映射应显示原因。
- `scripts/auto-resume.mjs` 的 `createAutoResumePending` 绑定账户与阻塞窗口。`blockedWindows` 在有预计重置时间时要求找到相差不超过 30 分钟的匹配窗口。`isAutoResumeQuotaRecovered` 要求原账户、新鲜官方读数、所有相关窗口存在且可用。若只在恢复后才首次读取，重置时间已滚动，可能无法补齐原阻塞窗口。应在中断时立即保存证据。
- `AutoResumeController.reconcile` 在提交前持久化未确认标志，并再次检查会话设置、当前错误和余额。若回复丢失，不能直接切换通道补发。已排队时单独标记 queued，后续新回合也可能来自用户操作。

### 两条发送通道

1. `scripts/desktop-request.mjs` 的 `createDesktopResumeSender` 优先使用 `sendContinueThroughQueue`。短期 App Server 进程检查 `thread/queue/list`，已有相同 clientUserMessageId 则复用回执，其他排队消息则等待。`thread/turns/list` 再核对最新回合 ID、failed 状态和 usageLimitExceeded，然后 `thread/queue/add`。写入方不接管线程。若原服务未加载该会话，提交成功后可能一直没有执行者。
2. 只有确认通道不可用时才尝试桌面内部请求。`scripts/injector.mjs` 的 `getTargetStatus` 等通过本地 CDP 发现窗口，使用 WebSocket 与各页面通信。`scripts/desktop-request.mjs` 的 `findDesktopRequestClient` 寻找内部请求对象，`prepareDesktopAutoResumeExpression` 调用 `thread/resume`，`buildDesktopAutoResumeExpression` 调用 `turn/start`，按稳定消息 ID 缓存尝试并比对排队消息。依赖窗口内部结构，返回 turnId 只说明请求已被接受。优先独立进程和官方协议，避免默认启用调试端口。

### 可复用的测试思路

- `tests/auto-resume.mjs` 验证旧回合无法清除排队回执、取消后旧事件不能重新触发、崩溃后未确认状态仍保留。
- `tests/desktop-queue-integration.mjs` 使用隔离的 CODEX_HOME、真实 App Server 持有者和写入者、环回地址模拟 Responses 服务。先返回 HTTP 429 usage_limit_reached，再提供成功的 SSE，检查原回合错误、晚连接、回执丢失、重启、用户队列保留与未加载时不执行。测试会在缺少指定运行时或不支持相应命令时跳过。模拟响应没有真实模型输出，不能据此声称通过桌面端真实验收。
- [3c370c09](https://github.com/JiaYang-BUAA/Codex-Desktop-Usage-Monitor-Windows/commit/3c370c09) 涉及新版桌面额度恢复，[c42d7dcb](https://github.com/JiaYang-BUAA/Codex-Desktop-Usage-Monitor-Windows/commit/c42d7dcb) 涉及多窗口与回合不一致，[91c0c965](https://github.com/JiaYang-BUAA/Codex-Desktop-Usage-Monitor-Windows/commit/91c0c965) 涉及不同模型通知覆盖。版本变化后应重新执行兼容测试。

## 如何定位“额度恢复却未继续”

按同一线程和中断回合串联时间线。没有待恢复记录时查日志偏移、错误类型和监控范围。有记录但等待未解除时查账户、池 ID、窗口是否滚动及读数时间。已排队但回合未变时查拥有会话的服务和加载状态。已有新回合但没有执行证据时，区分再次被限、权限等待、用户介入和通信丢失。各环节分别记录时间、原因及匿名标识，不保存聊天正文。缺少事发时的完整证据，无法把具体原因归给任一旧工具。

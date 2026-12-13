# 研究记录 · 2026-12-12

[Auto Resume Windows](RESUME.md)、[Auto Retry](RETRY.md) 和 [unsnooze 与 Usage Monitor](OTHERS.md) 分别记录版本、许可证、源码位置、测试和故障假设。Git 协议连接重置后使用 GitHub API 与 ZIP 注释核对提交。没有执行下载项目的安装器或直接引入其运行代码。

## 官方实现

[App Server 文档](https://developers.openai.com/codex/app-server/) 与 [官方仓库](https://github.com/openai/codex)，Apache-2.0。下载标签 rust-v0.164.0（6aaac694803004a63c6f393d153c96d22521a6b9）及 rust-v0.177.3（58a34cdec07973026e933ce8ee6d436df11d22b9）。以下路径相对后一个版本的 codex-rs。实机桌面运行时为 0.177.1，不能直接假设和补丁版完全相同。

- cli/src/queue_cmd.rs 的 run_queue_command 将 UUID、文案和 resume 参数传入 tui/src/session_queue_commands.rs 的 run_session_queue_command。先提交，再尝试 resume_if_unloaded。唤醒出错时可打印警告并返回成功。本机内置 queue --help 也明确描述该行为。外部 CLI 0.164.0 未列出 queue 子命令。
- app-server/src/request_processors/account_processor.rs 的 get_account_rate_limits_response 依据 threadId 选择提供商。独立服务没有载入桌面线程，采用账户级查询，限定原始提供商 openai，并比对账号摘要。app-server/src/outgoing_message.rs 有 verify_account_rate_limits_notification_serialization。本版以主动查询为准，未证实桌面通知跨进程到达。
- 同目录 thread_processor.rs 的 thread_turns_list_response_inner 支持分页。独立服务看到 notLoaded 不能单独判断桌面未运行。app-server/tests/suite/v2/thread_queue.rs 中 idle_queue_dispatch_preserves_client_id、cold_thread_resume_dispatches_a_persisted_queued_submission、queue_start_while_active_returns_busy_and_preserves_the_queue 覆盖空闲、冷启动和忙碌三类行为。
- thread_goal_processor.rs 的 thread_goal_set_inner 对省略的 objective 与 tokenBudget 使用 Keep。状态记录、通知和 apply_runtime_effects 有先后顺序。跨进程实测确认仅看 active 不可靠，见测试记录。

仅观察到 Auto Retry 的 MCP 管理进程，无法判断后台重试工作进程是否在额度恢复时正常运行。
## 0.2 追加实验与源码追踪

官方 rust-v0.177.3 的 codex-rs/ext/goal/src/api.rs 中，GoalService 保存本进程内的 runtime 弱引用。apply_runtime_effects 找不到该线程的 runtime 就不会调用 apply_external_goal_set。未传 objective 时会先要求已有目标，更新使用 existing_goal.goal_id。外部进程写数据库并不意味着它持有原进程的运行对象。

同版本的 extension.rs 在 on_thread_idle 调用 runtime.continue_if_idle，runtime.rs 重新读取目标并要求 active、可用的线程和没有延后标记。stop_active_goal_for_turn 将 UsageLimit 映射成 usageLimited，将 TurnError 映射成 blocked。blocked 还用于空回复等场景，不能仅根据这个值重启。

[Auto Resume Windows 上游的高级版](https://github.com/songyb111-gachon/codex-auto-resume-windows/blob/de3e0d24fa47c0bf14dbcfe86b9c4fbec348a8b8/advanced/src/codex_auto_resume_advanced/engine/goal.py) 提出先激活再排队且要求实际测量。这里独立实现并在本机内置 0.177.1 验证。仅改状态的对照组 36 秒内没有新请求，空输入被拒绝，错误码 -32600。带专用唤醒消息的队列由原进程消费，随后原生 Goal 再次自行执行。冷会话在激活后直接重新加载的实验也能续跑，发布程序仍先等桌面持有者就绪再操作，避免自行长期持有用户线程。

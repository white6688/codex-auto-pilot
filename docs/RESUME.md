# Codex Auto Resume Windows 源码核查

2026-12-12。最直接的复现线索来自上游 [test_engine.py](https://github.com/songyb111-gachon/codex-auto-resume-windows/blob/de3e0d24fa47c0bf14dbcfe86b9c4fbec348a8b8/tests/test_engine.py#L340-L395)。标准版在额度恢复后若仍读到 `notLoaded`，连续轮询 20 次都不会发送。用户重新打开对应会话才可能触发续跑。即便会话实际已打开，进程配对错误也可能产生相同现象。缺少事发时的旧工具版本、日志及线程状态，无法判定本机的历史根因。

## 样本与范围

| 样本 | 版本及内容 |
|---|---|
| [最新稳定版 v0.6.26](https://github.com/songyb111-gachon/codex-auto-resume-windows/tree/29115e6e646191b1c25336c7db60a44309ee4139) | GitHub 标签解析到 `29115e6e646191b1c25336c7db60a44309ee4139`。最后一个 Python 稳定版。抽查 dispatch、transport、usage、goal 四份关键源文件。 |
| [主分支快照](https://github.com/songyb111-gachon/codex-auto-resume-windows/tree/de3e0d24fa47c0bf14dbcfe86b9c4fbec348a8b8) | GitHub ZIP 注释与提交 API 均为 `de3e0d24fa47c0bf14dbcfe86b9c4fbec348a8b8`。插件版本 0.6.27-beta.6，版本提交 `3293e7ce`，此时已切换 Rust 核心。 |
| [许可证](https://github.com/songyb111-gachon/codex-auto-resume-windows/blob/29115e6e646191b1c25336c7db60a44309ee4139/LICENSE) | MIT，Copyright (c) 2026 songyb111-gachon。如复制或分发大段实现，须保留版权和许可声明。本报告仅分析设计。 |

以下文件均相对上游仓库。Python 路径以主分支保留的参考实现为准。测试结论指已阅读的上游断言，未运行第三方程序，不能计入本项目实测。

## 标准版如何处理一次中断

以 `src/codex_auto_resume/` 为根。

1. **登记故障**。后台入口是 `runtime/loop.py` 的 `WatchLoop._loop`，配有互斥量和停止事件。`startup.py` 的 `install`、`uninstall` 管理当前用户 Run 键。引擎 `engine/detect.py::collect` 调用 `codex/history.py::latest_failures`，从 `thread_turns` 选出检测窗口内每个线程最后一次且状态为 failed 的回合，借助 `_owner` 校验归属。`codex/payload.py::detect` 按线程 UUID、回合 UUID、完成时间及顺序号形成中断标识。若故障未入库，后续等待逻辑根本不会启动。
2. **推算检查时间**。`codex/history.py::reset_hint` 先确认原回合属于额度故障，再用日志结束偏移定位 `codex/rollout.py::reset_scan`。`codex/payload.py::_choose_reset` 对已满窗口取最晚有效重置时间。缺少已满证据时，部分高占用主窗口只提供不确定的提示。日志中不可信的文本不能充当执行指令。
3. **读取最新额度**。`codex/transport.py::Backend.usage` 调用 `account/rateLimits/read`。`codex/usage.py::parse_usage` 优先解析 `rateLimitsByLimitId`，兼容 `rateLimits`，检查 primary、secondary、限制类别及消费控制。任意公开窗口用满均会阻止发送，缺失或不可解析的快照会继续等待。某个独立额度池可能与当前模型无关，应单独记录阻塞池和判断依据。
4. **定位原会话**。`codex/pairing.py::desktop_pair` 与 `Backend.loaded` 核对桌面进程以及 Windows Restart Manager 返回的 `thread-writer-locks/<UUID>.lock` 打开者。仅文件存在无法证明已加载。无持有者、其他会话持有、识别结果不确定分别对应 `notLoaded`、`elsewhere`、`unknown`。标准版要求桌面端已持有目标会话。
5. **提交与对账**。`engine/dispatch.py::_attempt`、`dispatch` 检查用户开关、计划、会话、额度等条件，并在提交锁内复核。`Backend._queue_interface_ok` 检查 CLI 参数，`Backend.send` 绑定线程执行 `codex queue --thread <UUID> --message=<文字>`，按守护进程能力选择远程参数。进程已启动后若结果不明，不能据此再次提交。`engine/reconcile.py::watch_record`、`correlate` 用标记或客户端 ID 关联新回合，核对先后顺序、发起人和回合 ID。队列中有记录、已启动回合和最终恢复分别跟踪。

Rust 迁移后可交叉检查 `rust/crates/car-engine/src/dispatch.rs` 的 `attempt_once`、`dispatch`，`rust/crates/car-codex/src/transport/mod.rs` 的 `loaded_inner` 及 `rust/crates/car-codex/src/usage.rs` 的 `parse_usage`。迁移版本仍保留 `waiting_for_loaded_thread`。

## 高级版的额外通道

以 `advanced/src/codex_auto_resume_advanced/` 为根。

- `engine/goal.py::GoalContinuation` 的 `_limited`、`unloaded`、`sender` 和 `resume` 将额度暂停与人工暂停分开。未加载路径要求桌面运行且未持有该会话，再次核验后仅向 `thread/goal/set` 提供 threadId 和 active 状态，回读同一 goal_id 并检查归属。已加载通道还受引擎兼容性验证约束。Rust 对应 `advanced/rust/crates/car-adv/src/engine/goal.rs::resume_in`。设置 active 后仍要验证新回合实际执行。
- `engine/headless.py::HeadlessRunCode.unloaded` 和 `codex/headless.py::HeadlessRun.resume` 对客户端关闭且线程无人持有的场景另行处理。先 `thread/resume`，核对原配置和权限，再 `turn/start`，跟踪回合直到结束。开启客户端、出现竞争或配置不满足时有独立的阻止或中断路径。该方案对本机桌面同步效果仍需专项实测。

## 复核线索及对应实验

| 上游报告 | 需要核对的证据 |
|---|---|
| [#27](https://github.com/songyb111-gachon/codex-auto-resume-windows/issues/27)、[#30](https://github.com/songyb111-gachon/codex-auto-resume-windows/issues/30) 监控正常仍漏报 | 对照原回合失败状态、历史映射和待恢复记录。不能按最新文件猜会话。 |
| [#67](https://github.com/songyb111-gachon/codex-auto-resume-windows/issues/67)、[#68](https://github.com/songyb111-gachon/codex-auto-resume-windows/issues/68) 已打开却被判其他进程持有 | 比较真实 app-server、exec-server 与写锁归属，覆盖经过中间进程启动的情形。 |
| [#75](https://github.com/songyb111-gachon/codex-auto-resume-windows/issues/75) v0.6.26 跨盘路径配对失败 | 观察 `desktop_app_unavailable`，对比包安装目录、重解析后的进程路径与服务连接。本机观察到 C、D 两种 WindowsApps 路径，只能作为排查线索。[变更记录](https://github.com/songyb111-gachon/codex-auto-resume-windows/blob/de3e0d24fa47c0bf14dbcfe86b9c4fbec348a8b8/docs/CHANGELOG.md#L78-L112) 在 beta.5 说明已调整识别逻辑。 |
| [#59](https://github.com/songyb111-gachon/codex-auto-resume-windows/issues/59)、[#73](https://github.com/songyb111-gachon/codex-auto-resume-windows/issues/73) Goal 单日上限或连续恢复上限 | 检查多周期内原 Goal ID、预算、暂停原因及每轮实际进展。beta.2 已将有进展的额度中断与无进展重试分开。 |

建议将上游 `tests/test_engine.py` 的 08–11、15b、15d 用例和 `advanced/tests/test_advanced_goal.py`、`advanced/tests/test_advanced_headless.py` 中的场景转换成本项目独立测试。重点检查未加载等待、用户抢先继续、响应丢失、原 Goal 未执行以及桌面重开时的互斥。诊断至少应能分辨未登记、等待额度、等待客户端、等待会话、提交不确定和未出现执行证据。

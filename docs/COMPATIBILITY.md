# 兼容性与诊断

0.4 预览版在 Windows 11 的 OpenAI.Codex 26.1212.4238.0、内置 codex-cli 0.178.0-alpha.5 上复查了真实账户额度读取和隔离环境的队列、Goal 协议。桌面端更新后仍应检查兼容性。

本机 Windows 11，OpenAI.Codex 26.1209.2770.0，内置 codex-cli 0.177.1，外部 0.164.0。0.3 另使用 OpenAI.Codex 26.1209.4107.0 内置的 codex-cli 0.177.3 做了隔离协议验证。程序通过 Get-AppxPackage OpenAI.Codex 查找安装路径，使用 app/resources/codex.exe app-server 标准输入输出，实验握手。无需打开调试端口。未验证第三方客户端、远程会话、CLI 独立会话及便携 Codex。

| 依赖 | 验证和降级 |
|---|---|
| account/rateLimits/read | 需要 accountId、ordinaryUsageAllowed 及完整的相关窗口。缺少原始池 ID 时对所有可见池逐一核验，已记录的池或窗口缺失时等待。拒绝仅根据重置时间放行 |
| thread/list、thread/read、thread/turns/list | 桌面顶层、未归档、openai 提供商。最新失败回合 ID 和错误类型必须一致 |
| thread/goal/get、thread/queue/list | 任一查询失败时不提交。已排队则让客户端处理 |
| thread/goal/set | 已存在的 Goal 仅传 threadId、status=active、origin=automatic。省略目标和预算，激活前后核对原目标、用量及同一失败回合。无明确回执时不重复激活 |
| thread/queue/add | 持久化 clientUserMessageId。当前使用实验接口，桌面升级后需回归测试 |
| thread-writer-locks 和 codex://threads/ | 用 Windows Restart Manager 查对应锁是否归 codex.exe app-server 持有。无持有者时可启动桌面。未验证持有者时不排队 |
| sessions 下的 JSONL | 逐行增量处理，仅识别结构化 task_complete。未知字段忽略，未知错误默认不重试 |

若一直等待客户端，检查安装包、登录和项目路径，打开对应会话后点立即检查。若状态为提交结果未知，查看原队列及回合，不要连续手动重发。无额度数据时先核对桌面账户状态。

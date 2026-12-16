# Windows 安装与维护

适用于 Windows 11 x64。使用已登录 Codex 的同一个 Windows 用户运行。运行时使用 Microsoft Store 版 Codex 桌面内置服务，外部 CLI 仅供开发诊断。普通会话自动恢复默认开启，首次启动从当前进度开始。默认开启原生 Goal 恢复，适用于明确的额度耗尽或特定临时 HTTP 错误。恢复时会在原会话中排队一次专用唤醒消息，仍按该会话原配置消耗额度。可在设置中关闭「恢复原 Goal」。真实账户自然耗尽仍待验收。发布包内含 Python 运行环境，不包含 Codex、账号或登录信息。以下命令均在 PowerShell 中执行，不需要管理员权限。

## 查看状态与清空日志

总览中的「正在监控」和上次检查时间会随后台检查更新。额度读取失败时，程序会暂停提交并自动重试。无法读取额度期间不会用重置时间猜测是否可以恢复。关闭面板可保留托盘监控，点击「退出」会停止监控。

在「运行总览」或「运行日志」点击「清空日志」，确认后会删除本机全部运行日志，包含筛选条件之外的记录。需要留存时请先导出。清空不影响任务、已提交消息、重试次数、额度采样、历史计数或 Codex 聊天内容。新事件仍会正常记录。

## 预览版恢复行为

总览显示服务连接、账户数据及官方使用许可。窗口、项目和会话还需分别通过检查。会话管理中可以查看具体等待原因、打开次数和预计检查时间。

开启「恢复时允许启动 Codex」后，单次中断最多尝试打开原会话四次，可能切换前台。四次后仍未加载时，请手动打开原会话，软件会继续检查。关闭此选项会停止自动打开操作。

「已排队」表示消息仍在队列里。程序会追踪原消息，等待执行证据。若显示「提交结果未知」，请核对原会话和排队内容，避免重复发送。切换版本前请退出旧程序，升级会自动为本机历史数据库添加字段。旧版已进入「需处理」的任务不会自动重放。不要交替使用新旧版本读写同一数据库。

## 选择一种方式

下载后可用 `Get-FileHash .\CodexAutoPilot-Setup.zip -Algorithm SHA256` 与可信来源提供的 `SHA256SUMS.txt` 比对。解压整个 ZIP 后进入解压目录。若系统策略限制脚本，请使用符合本机策略的签名脚本，或直接打开便携版 EXE。不要关闭系统防护。

### 当前用户安装版

解压 `CodexAutoPilot-Setup.zip`，运行以下命令完成安装并打开管理面板。

```powershell
.\install.ps1 -Launch
```

安装到 `%LOCALAPPDATA%\Programs\CodexAutoPilot`，开始菜单新增 **Codex Auto Pilot**。省略 `-Launch` 只安装。需要登录 Windows 后自动启动到托盘时，加上 `-AutoStart`。该选项仅写入当前用户的 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下的 `CodexAutoPilot` 项。首次安装默认不开启，升级时省略此参数会保留原设置。

升级前请退出正在运行的便携版，将新的安装包解压到独立目录，重新执行安装命令。安装脚本会请求已安装版本正常退出，退出失败时停止复制。请勿直接解压到安装目录。

### 便携版

解压 `CodexAutoPilot-Portable.zip`，双击 `CodexAutoPilot.exe`，或者在解压目录执行 `.\start.ps1`。可用 `.\start.ps1 -Hidden` 直接进入托盘。便携版免安装，数据仍按 Windows 用户保存。两个版本共用数据，请勿同时运行。需要移除时先关闭自启动并退出程序，再移走解压目录。

## 停止与卸载

从托盘选择退出，或在程序所在目录执行 `.\stop.ps1`。脚本检查该路径的进程，调用 `CodexAutoPilot.exe --quit`，等待正常退出。不强杀 Codex 或其他工具。关闭面板后仍可能在托盘运行。已交给 Codex 的任务需在 Codex 内单独管理。

卸载安装版时，关闭安装目录下打开的文件，从其他目录执行以下命令。

```powershell
& "$env:LOCALAPPDATA\Programs\CodexAutoPilot\uninstall.ps1"
```

脚本仅清理本安装的已知程序文件及指向它的快捷方式和登录启动项。保留 `%LOCALAPPDATA%\CodexAutoPilot` 中的配置和恢复记录。备份前正常退出，将该数据目录整体复制到可信的本地位置。恢复前同样先退出并备份当前数据。旧备份中的待恢复任务可能已经过期，请核实目标会话。

## 从源码构建

建议使用 Python 3.13 x64，包含 Tcl/Tk。在项目根目录执行以下命令。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
.\build.ps1
```

构建脚本会优先搜索项目的 `.local\deps`。全新构建应使用干净的源码目录，避免引入该目录下的其他依赖。构建结果位于 `dist`，含单文件 EXE、便携 ZIP、安装 ZIP、SHA-256 清单及第三方声明。安装 ZIP 通过 PowerShell 脚本安装，未制作 MSI。分发时请保留 `THIRD_PARTY.txt`，并按各组件的许可要求提供相应材料。

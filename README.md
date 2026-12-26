# Agent_Mobile

一个让 Agent 操作 Android 的本地 MCP 服务。首次传应用名或包名，之后只传上次返回的 `view`。已知路径可以整批完成，遇到同名按钮会停下并返回候选。

[给 Agent 的调用说明](docs/agent.md) · [雷电实测和局限](docs/performance-0.5.md) · [配置示例](examples/codex.toml) · [设计原稿](docs/agent-interface-design.md)

## 先试一次

在 Windows PowerShell 中执行。以下步骤使用独立虚拟环境，演示只操作内存中的笔记应用。已有源码时从仓库根目录运行最后三行。

```powershell
git clone https://github.com/kakahuote1/Agent_Mobile.git
Set-Location -LiteralPath '.\Agent_Mobile'
uv venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -e .
.\.venv\Scripts\python.exe -B tests/device/phase1.py --rounds 1
```

脚本通过真实 MCP stdio 握手，并逐字比对保存后重新打开的笔记。再故意查找“保存”，利用“保存草稿”候选继续。退出码为 0 表示断言通过。

| 工具 | 典型调用 |
| --- | --- |
| `Agent_Mobile_run` | `{"app":"笔记"}` 或 `{"view":"上次的标识","steps":[{"op":"tap","text":"新建笔记","until":"编辑笔记"}]}` |
| `Agent_Mobile_inspect` | `{"mode":"status"}` 取回执，`{"mode":"refresh"}` 重读页面 |
| `Agent_Mobile_find` | `{"query":"输入文字"}` 查动作，`{"kind":"device"}` 查设备 |

## 接入

0.5.0 统一使用 `Agent_Mobile` 作为 Python 包名、命令名和 MCP 服务名。升级时同步更新工具前缀、配置中的启动路径和脚本导入。经典模式也使用新前缀。文件交换默认使用设备上的 `/sdcard/Download/Agent_Mobile`，不迁移历史文件。

[示例配置](examples/codex.toml) 默认运行演示。项目没有修改全局客户端配置。将解释器和 `run.py` 填成绝对路径，按需替换 `--demo`。以下序列号、包名均为示例。

| 目标 | 参数 |
| --- | --- |
| 固定一个已启动的模拟器 | `--emulator emulator-5554 --allow-app com.example.notes --alias 笔记=com.example.notes` |
| 固定本机已连接的端口 | `--emulator 127.0.0.1:16416 --allow-app com.example.notes` |
| 指定 USB 真机 | `--phone USB_SERIAL --minutes 15 --allow-app com.example.notes` |
| 两个模拟器 | `--target left=emulator-5554 --target right=emulator-5556 --allow-app com.example.notes` |
| 使用经典操作接口 | 原启动参数加 `--profile classic`，见[旧接口指南](docs/classic.md) |

- 设备模式需要 Android Platform Tools 和支持双向管道的旧版 UI Automator 运行器。用 `adb devices -l` 核实序列号、在线状态和 `transport_id`。服务不扫描端口。回环地址本身不能证明设备类型。
- 建议总是指定设备和包。省略设备时只考虑符合模拟器格式的唯一在线目标。省略 `--allow-app` 会放宽普通应用范围。跨应用、任务剪贴板、文件和 WebView 导出都需要单独授权。
- 真机须已授权 USB 调试，1 至 60 分钟的窗口从服务启动计时。不要将临时授权放进自动重启配置。多目标仅接受模拟器，手机单独启服务。
- 接入检查可在测试应用已在前台时运行 `python -B check_device.py --emulator emulator-5554 --package com.example.notes`。会临时推送桥接 JAR，检查结束后尝试删除。清理方法见[设备检查](docs/verification.md)。

## 运行环境

本仓库包含由随附 Java 源码编译的 Android 桥。使用 Python 3.11+，依赖见 [pyproject.toml](pyproject.toml)。安装后也可使用 `Agent_Mobile --demo` 或 `python -m Agent_Mobile --demo` 启动 stdio 服务。源码检出后若缺少桥接 JAR，可用 JDK 17、配置了 `ANDROID_HOME` 的 SDK 运行 `python -B -I build_bridge.py`。本地 OCR 需要 Windows 对应语言组件。

[工具定义](Agent_Mobile/interface.py) · [会话与回执](Agent_Mobile/agent.py) · [执行器](Agent_Mobile/engine.py) · [采集](Agent_Mobile/content.py) · [交接与文件](Agent_Mobile/exchange.py) · [设备调度](Agent_Mobile/fleet.py) · [桥接源码](android/AgentMobileBridge.java)

设计时参考了 [Agent Device](https://github.com/callstack/agent-device) 的控件引用、[Mobile MCP](https://github.com/mobile-next/mobile-mcp) 的移动端工具、[uiautomator2](https://github.com/openatx/uiautomator2) 的控件操作和 [Maestro](https://github.com/mobile-dev-inc/Maestro) 的流程表达。这些项目均无需安装。

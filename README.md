# Agent_Mobile

一个让 Agent 操作 Android 的本地 MCP 服务。首次传应用名或包名，之后只传上次返回的 `view`。已知路径可以整批完成，遇到同名按钮会停下并返回候选。

[0.10 截图与点击验证](docs/performance-0.10.md) · [0.9 真机复测](docs/performance-0.9-device.md) · [0.9 连续操作与视觉定位验收](docs/performance-0.9.md) · [0.8 真机与界面回归](docs/performance-0.8.md) · [0.7 功能和性能验证](docs/performance-0.7.md) · [混合设备接入](docs/devices.md) · [0.6 验收](docs/acceptance-0.6.md) · [给 Agent 的调用说明](docs/agent.md) · [雷电实测和局限](docs/performance-0.5.md) · [配置示例](examples/codex.toml) · [设计原稿](docs/agent-interface-design.md)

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

0.11.0 支持用 `ready_region` 检查画布内容，合并站点校验和点击前截图，复用点击验证的末帧生成预览和 OCR。页面持续空白或滚动容器丢失时，工具停止后续动作并尝试刷新视图。见[真机验证和适用范围](docs/performance-0.11.md)。

0.10.1 修复部分 ADB 通道改写换行字节导致截图失败的问题。连接时自动选择传输方式。可确认边界的损坏图片会触发 PNG 降级，已派发的动作不会重放。详见[兼容性和性能验证](docs/performance-0.10.1.md)。

0.10.0 支持手机端裁剪并传输截图、同帧 OCR 和预览、地图标签重新定位、点击效果验证、等待非输入框结果和按引用选择滚动容器。[调用示例](docs/agent.md#截图和操作验证)

0.9.0 在一次调用里支持连续操作、查询多个控件和查看最终画面。使用 `pick` 批量定位，`look` 返回最后一帧的截图、OCR 或地图圆圈预览。列表可选原生翻页。详见[批量操作示例](docs/agent.md#少一次往返)。

0.8.0 支持[临时 USB 绑定](docs/devices.md)、截图坐标点按、动态截图恢复和 Windows OCR 进程复用。启用 `--usb-attach` 后，先用 `find(kind="discover")` 选择设备，再传返回的 `attach` 和已在前台的完整包名。不会自动接管手机。

0.7.0 可用 `run({"app":"@foreground"})` 接手当前已打开的应用。`inspect` 新增会话总览、可操作控件筛选和变化查询。批量步骤可以等待多个结果、清空编辑框或只在指定容器内滚动。具体参数见[调用指南](docs/agent.md)。

0.6.0 支持在同一 MCP 服务中同时操作 USB 真机、无线平板、模拟器和其他已连接的 Android 虚拟机。用 `find` 的 `discover` 看连接、`device` 看配置、`profile` 看指定设备的实际能力。详见[混合设备接入](docs/devices.md)。

0.5.0 统一使用 `Agent_Mobile` 作为 Python 包名、命令名和 MCP 服务名。升级时同步更新工具前缀、配置中的启动路径和脚本导入。经典模式也使用新前缀。文件交换默认使用设备上的 `/sdcard/Download/Agent_Mobile`，不迁移历史文件。

[示例配置](examples/codex.toml) 默认运行演示。项目没有修改全局客户端配置。将解释器和 `run.py` 填成绝对路径，按需替换 `--demo`。以下序列号、包名均为示例。

| 目标 | 参数 |
| --- | --- |
| 固定一个已启动的模拟器 | `--emulator emulator-5554 --allow-app com.example.notes --alias 笔记=com.example.notes` |
| 固定本机已连接的端口 | `--emulator 127.0.0.1:16416 --allow-app com.example.notes` |
| 指定 USB 真机 | `--phone USB_SERIAL --minutes 15 --allow-app com.example.notes` |
| 两个模拟器 | `--target left=emulator-5554 --target right=emulator-5556 --allow-app com.example.notes` |
| 真机和模拟器同用 | `--target phone=usb:USB123 --target ld=emulator-5554 --target pad=wifi:192.0.2.8:41233 --allow-app com.example.notes` |
| 专用测试机全部在线设备 | `--auto --minutes 30 --allow-app com.example.notes`，包括启动时已连接的手机 |
| 使用经典操作接口 | 原启动参数加 `--profile classic`，见[旧接口指南](docs/classic.md) |

- 设备模式需要 Android Platform Tools 和支持双向管道的旧版 UI Automator 运行器。用 `adb devices -l` 核实序列号、在线状态和 `transport_id`。服务不扫描端口。回环地址本身不能证明设备类型。
- 建议总是指定设备和包。省略设备时只考虑唯一在线的 `emulator-N` 目标。回环地址需要显式指定。省略 `--allow-app` 会放宽普通应用范围。跨应用、任务剪贴板、文件和 WebView 导出都需要单独授权。
- USB、无线和通用 `adb:` 目标须先完成调试授权和连接。授权从服务启动计时，默认 15 分钟，可设为 1 至 1440 分钟。可用 `--target-minutes` 和 `--target-app` 分别限制不同设备。不要将临时授权放进自动重启配置。
- 接入检查可在测试应用已在前台时运行 `python -B check_device.py --emulator emulator-5554 --package com.example.notes`。会临时推送桥接 JAR，检查结束后尝试删除。清理方法见[设备检查](docs/verification.md)。

## 运行环境

本仓库包含由随附 Java 源码编译的 Android 桥。使用 Python 3.11+，依赖见 [pyproject.toml](pyproject.toml)。安装后也可使用 `Agent_Mobile --demo` 或 `python -m Agent_Mobile --demo` 启动 stdio 服务。源码检出后若缺少桥接 JAR，可用 JDK 17、配置了 `ANDROID_HOME` 的 SDK 运行 `python -B -I build_bridge.py`。本地 OCR 需要 Windows 对应语言组件。

[工具定义](Agent_Mobile/interface.py) · [会话与回执](Agent_Mobile/agent.py) · [执行器](Agent_Mobile/engine.py) · [采集](Agent_Mobile/content.py) · [交接与文件](Agent_Mobile/exchange.py) · [设备调度](Agent_Mobile/fleet.py) · [桥接源码](android/AgentMobileBridge.java)

设计时参考了 [Agent Device](https://github.com/callstack/agent-device) 的控件引用、[Mobile MCP](https://github.com/mobile-next/mobile-mcp) 的移动端工具、[uiautomator2](https://github.com/openatx/uiautomator2) 的控件操作和 [Maestro](https://github.com/mobile-dev-inc/Maestro) 的流程表达。这些项目均无需安装。

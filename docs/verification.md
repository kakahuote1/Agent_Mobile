# 0.3.0 验证记录

> 本文记录 0.3 系列的设备检查与清理方法。历史性能见 [0.5 验收](performance-0.5.md)，设备适配见 [0.6 验收](acceptance-0.6.md)，新功能与开销见 [0.7 验收](performance-0.7.md)。

| 检查 | 本机结果 | 能说明什么 |
| --- | --- | --- |
| Python 测试 | 63 项通过，无跳过 | 包括参数、选择器、窗口变化、设备隔离、过期、断连、错误恢复及下列 JVM 用例 |
| MCP stdio | 通过 | 从另一个工作目录启动服务，发现三个工具，在演示应用中一次调用跑完五步，3190 个字符逐字回读一致 |
| Java 桥双向管道 | 通过 | 编译原版 `AgentMobileBridge.java` 配合替身控件，检查 3600 个含中文、换行和表情的字符、分段读取、换窗、密码页和退出应用 |
| Android 构建 | 通过 | 真实 SDK 编译出含 `classes.dex` 的 JAR。生产构建未打入测试控件 |
| Windows OCR | 通过 | 合成图片的中文、英文目标均命中，裁剪后的坐标位于预期区域 |
| 雷电 9，Android 9 | 通过 | [实测详情](ldplayer.md)涵盖 100 次点击、41 轮草稿回读、12 次滚动和前后台切换 |
| AVD、MuMu、USB 手机 | 待实测 | 雷电结果只适用于本次环境 |

测试环境为 Windows、Python 3.11、MCP 1.14.0、Pydantic 2.11.9、Pillow 10.4.0、JDK 17、Android SDK 36 与 Build Tools 36.0.0。离线单元测试使用合成数据，另外单独开展了雷电实测。JVM 联测跑的是桌面 Java 环境，设备端还取决于安卓系统和厂商实现。

## 复验

在项目根目录执行。构建命令会替换本项目的 `Agent_Mobile/bridge.jar`，其他离线检查无需 ADB 设备。

```powershell
python -B -I build_bridge.py
python -B -m unittest discover -s tests -v
python -B check_stdio.py
python -B check_device.py --demo
python -B check_ocr.py
```

- 没有 JDK 或 `org.json` 时会跳过 JVM 联测。可通过当前进程的 `ANDROID_TEST_JSON_JAR` 指定本地可信的 `org.json` JAR，默认查找 Maven 缓存中的 `org.json:json:20260522`。该库仅用于 JVM 测试。没有编译产物时会跳过 DEX 检查。查看测试末尾的 `skipped` 数量。
- `check_ocr.py` 使用 Windows 的简体中文和英文 OCR、微软雅黑字体。无法识别时先检查语言包及脚本执行策略，项目不会更改系统策略。
- `check_device.py --demo` 只验证检查脚本本身。毫秒数不代表真实设备的速度。工作流中的 `observations` 统计电脑端主动请求的页面数，不包含设备内部复核。

## 第一次连设备

在自有或已获授权的设备上选择没有敏感信息的测试应用。先让应用保持前台，确认 ADB 显示唯一的在线设备序列号，再替换示例值。下面两种模式任选一种。真机模式请在本人方便把手机交给 Agent 使用时再运行。

```powershell
python -B check_device.py --emulator emulator-5554 --package com.example.notes --reads 3
python -B check_device.py --phone USB_SERIAL --package com.example.notes --reads 3
```

- 只做连接和观察。会短暂使用系统 UI Automator，将随机命名的桥接 JAR 放在设备 `/data/local/tmp/`。不安装 APK，不更换输入法。工具退出时会尝试清理该文件。它可能与已经运行的其他 UI 自动化程序冲突。
- 首先确认 `ok=true`、`cleanup_pending=null`，再看 `controls`、`median_observe_ms`。能连接但控件数为零时，可能为自绘页面。该检查不会验证点击和输入。
- 在 MCP 客户端固定同一设备与应用，先 `connect`，再通过 `query` 查一个可撤销的目标，使用 `preview` 核对。体验输入时可用临时草稿，回读后退出，在应用内重新打开确认。不要把测试内容发给其他人。
- 服务不监听 HTTP 端口，不主动保存屏幕。但页面、读出的文字和主动请求的图片会作为 MCP 结果交给客户端。客户端与模型如何存储这些数据取决于它们的配置。密码保护依靠系统报告的控件属性，无法涵盖所有自绘界面或悬浮窗。

## 遇到问题

| 现象 | 处理 |
| --- | --- |
| `devices` 为空 | 核对启动模式、指定序列号和 `adb devices -l`。模拟器应使用已连接的 `emulator-数字` 或 `127.0.0.1:端口`。未授权、离线和重复序列号会被排除 |
| `Bridge disconnected` 或超时 | 检查设备是否提供 `uiautomator runtest`、`/system/framework/android.test.base.jar` 与双向 shell 管道。旧版接口有兼容性限制。检查是否有其他自动化会话占用设备 |
| `no_app_window` 或前台发生变化 | 核对目标包名，确认已经解锁且处于该应用，再刷新或重新连接 |
| `Expired or consumed frame` | 保存最近一次返回的帧，或只传 `session` 重新 `observe` |
| `last_input=unknown` | 先在设备上确认结果，不要重放可能已经生效的输入 |
| `cleanup_pending` 非空 | 连接中断或设备标识已变化。核实原设备后只处理返回的那个随机 JAR 路径，不要批量清空临时目录 |

本机并发锁按设备序列号区分。正常关闭时释放锁，系统临时目录可能留下空锁文件。不要把同一台设备同时通过 USB 和回环地址交给不同进程。

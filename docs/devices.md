# Android 设备接入与混合调度

同一服务里可以有 USB 手机、无线平板、雷电、MuMu 和通过网络连接的 Android 虚拟机。每个目标用稳定的名称。手机和平板接入方式相同。无需预先登记厂商、机型、处理器或分辨率。当前操作后端是 Android ADB，尚未接入 iOS。

## 临时接入已打开应用的 USB 手机

在未固定设备的 `agent` 服务启动参数中加 `--usb-attach`。这个选项默认关闭，与 `--target`、`--phone`、`--emulator`、`--demo` 和 `--auto` 互斥。它不改变未指定设备时的模拟器选择。原有显式设备模式继续可用。

1. 确认用户同意操作指定手机和应用。调用 `find({"kind":"discover"})`，按设备核对型号与序列号。该调用只读 ADB 列表。已就绪的 USB 或普通序列号记录可返回有效期 90 秒的 `attach` 值。序列号格式不证明物理连接方式，网络地址、回环和标准模拟器不提供此入口。
2. 用该值替换下例中的占位符。首次调用只连接用户已经打开的高德地图。必须指定完整包名，不能传 `@foreground`、应用别名、输入步骤或历史页面。
   ```json
   {"device":"<attach>","app":"com.autonavi.minimap"}
   ```
3. 之后只传带设备前缀的 `view`。这条会话仅限该包和该次 ADB 传输，最多 15 分钟，可用 `--minutes` 缩短。不能借此使用文件交换、剪贴板、应用跳转或附加 DOM 权限。服务端已有的应用白名单仍然生效。
4. 如返回 `reconnect`，先核实用户已恢复同一应用、原授权仍有效，再以返回的设备与包名进行只读重连。不会自动启动应用或重放输入。遇到密码、权限提示或不确定的前台时先停下。
5. `run({"view":"<最新 view>","steps":[{"op":"disconnect"}]})` 释放会话。关闭后旧选择失效，重新接入需要重新发现。需要长期配置多个应用与设备时，使用下文的显式目标。

## 选设备

先在有授权的电脑上用 `adb devices -l` 确认序列号。无线调试须先在 Android 上完成配对并建立连接，参见 [Android 官方 ADB 指南](https://developer.android.com/tools/adb)。将实际列表中的完整第一列填在相应前缀后。下例中所有设备标识和包名都是示例。

```powershell
python -B run.py --target phone=usb:USB123 --target pad=wifi:192.0.2.8:41233 --target ld=emulator-5554 --target mu=127.0.0.1:16384 --allow-app com.example.notes --allow-app com.example.lab --target-app phone=com.example.notes --target-minutes phone=30
```

| 接入方式 | 绑定写法 | 使用条件 |
| --- | --- | --- |
| USB 手机或平板 | `phone=usb:USB123` | 已确认调试授权。部分 Windows 驱动不报告 USB 总线，列表中的连接方式可能显示 `serial` |
| 无线或网络 | `pad=wifi:192.0.2.8:41233`、`pad=wifi:[2001:db8::4]:4321` | 地址和端口以已连接的序列号为准。配对端口可能不同 |
| 无线服务名 | `pad=wifi:adb-XYZ-t._adb-tls-connect._tcp` | 仅当该服务名出现在 ADB 列表时使用 |
| 模拟器 | `ld=emulator-5554`、`mu=127.0.0.1:16384` | 这两种简写沿用模拟器模式，没有时间限制。仅用于明确知道归属的模拟器 |
| 其他 ADB 目标 | `vm=adb:vm.example:5555`、`tunnel=adb:127.0.0.1:33001` | 接入已连接的 Android 虚拟机、转发真机等，按限时授权处理 |

- `--minutes` 控制 USB、无线和 `adb:` 目标的授权时长，默认 15 分钟，范围 1 至 1440 分钟。`--target-minutes phone=30` 只覆盖一个目标。从服务启动计时，过期后重新核实设备并重启服务。也可以给模拟器加 `adb:` 前缀使用限时模式。
- `--allow-app` 是服务级应用范围。`--target-app` 可重复使用，把一台设备限定到其中几个包。上例中手机只能操作笔记，其他设备可操作两个应用。应用别名、跨应用交接、文件、任务剪贴板和 DOM 授权会按设备取交集。省略 `--allow-app` 时普通操作没有包名白名单。
- `--auto` 适合专用测试机。它一次性授权启动时已在线、可解析且传输编号唯一的**所有目标，包括手机**。调用 `find` 查看 `d1`、`d2` 等本次编号，即使只有一台也要明确选择。新插入的设备不会自动加入，重新启动后编号可能改变。所有目标受 `--minutes` 限制。不与 `--target`、实例管理、按名称分配的权限或本地文件交换混用。
- 没指定目标时只选择唯一在线的 `emulator-N`。回环端口需要显式配置。`--demo` 完全离线。经典接口保留单目标模式。

## Agent 如何使用

| 场景 | 工具 | 参数 |
| --- | --- | --- |
| 只查看 ADB 元数据，包括未授权和离线目标 | `Agent_Mobile_find` | `{"kind":"discover"}` |
| 取得服务已配置的设备名和当前状态 | `Agent_Mobile_find` | `{"kind":"device"}` |
| 读取一台设备的系统与显示信息 | `Agent_Mobile_find` | `{"kind":"profile","device":"pad"}` |
| 查看该设备的应用权限和剩余时间 | `Agent_Mobile_find` | `{"kind":"doctor","device":"pad"}` |
| 打开应用 | `Agent_Mobile_run` | `{"device":"pad","app":"com.example.notes"}` |
| 使用上一步原样返回的视图 | `Agent_Mobile_inspect` | `{"view":"pad:实际标识","mode":"refresh"}` |

`discover` 只运行一次 `adb devices -l`，不会在设备上执行命令或新增授权。结果包含 ADB 序列号和型号，请只交给受信任的客户端。`device` 也只查一次列表，已配置的限时目标首次上线后锁定传输编号。`ready` 表示 ADB 已连接。`absent`、`offline`、`unauthorized`、`ambiguous`、`missing_transport` 分别表示缺席、离线、未授权、身份冲突和缺少有效传输编号。`changed` 或 `expired` 后重新核对并重启服务。

`profile` 使用固定的只读探测命令，读取后会再核对连接。它不启动应用，不推送 JAR。`size` 和 `density` 优先采用 Android 覆盖值，`short_edge_dp` 仅估算布局空间。`form_factor` 取自系统声明，`virtualization_evidence` 标明 QEMU 标志或本服务管理的模拟器进程。缺少证据时保留 `unknown`。厂商、设备型号和连接地址均无法单独证明真机身份。

开始会话时检查桥接条件，按系统实际文件选择是否加载 `android.test.base.jar`。`bridge=candidate` 只说明 API 至少为 23 且有 `uiautomator` 命令。具体 ROM 仍需支持旧版运行器、双向管道及目标应用的界面读取。`unsupported` 会在启动应用和推送 JAR 前停止。`unknown` 表示信息不全。自绘、游戏、受保护窗口可能缺少可读控件。

不同目标各有锁、视图、回执和任务剪贴板。不要跨设备复用控件编号或像素坐标。`DEVICE_MISMATCH` 表示设备名与视图冲突，`DEVICE_CHANGED` 表示核对期间连接已变化。同一设备同时暴露 USB 和无线时，优先只配置一个入口。可读内核启动标识时，两条路径共享本机互斥锁。`alias_protection=endpoint_only` 表示只能对单一端点加锁。ADB 服务重启后可能复用编号，需重新确认映射。

## 可选的模拟器启停

只控制已存在并明确登记的测试实例。对已通过 ADB 连接的设备直接使用上面的普通模式即可。管理参数适用于 Windows。

```powershell
python -B run.py --target ld=emulator-5556 --target mu=127.0.0.1:16448 --ldconsole 'C:\LDPlayer\LDPlayer9\ldconsole.exe' --ld-instance ld=1:TestLD --mumu-manager 'D:\MuMu\nx_main\MuMuManager.exe' --mumu-instance mu=2:TestMu --allow-app com.example.notes
```

实例编号、名称、端口要与本机匹配。MuMu 需在对应实例中允许本地 ADB。启动后只对管理器报告且与配置一致的回环地址尝试一次连接。服务不扫描端口、不配对、不修改调试开关。MuMu 冷启动可能较慢，建议 MCP 客户端为管理命令预留 245 秒。

1. `Agent_Mobile_run` 传 `{"device":"mu","steps":[{"op":"start_emulator"}]}`。管理动作单独执行。
2. 只有启动确认后才打开应用。遇到 `ADB_CONNECT_FAILED` 先核对本地 ADB 开关和实际端口。`BOOT_INCOMPLETE` 或 `CHECK_INSTANCE` 时查看管理器和 `inspect` 的 `status`，不要重复启动。
3. 用最后的 `view` 执行 `disconnect`，再传 `{"device":"mu","steps":[{"op":"stop_emulator"}]}`。只关闭本服务启动且身份仍匹配的实例。退出服务不会自动关机。

验证范围见[本版验收](acceptance-0.6.md)。

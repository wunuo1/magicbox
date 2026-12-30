# MagicBox 控制逻辑隔离模拟

本目录把原 `/userdata/mbtest-ctrl49/run_tests.py` 整理的隔离检查脚本收进仓库，供在开发机上重复运行。检查对象仍是仓库中的两份产品源码，但只把它们加载到内存中的桩环境里，不启动真实控制器、服务或硬件。

## 覆盖范围

脚本共执行 **32 项检查**（全部沿用原脚本的断言、源码行号引用和观察结果格式）：

- **R02（8 项）**：相机首帧超时后的原地重试与就绪恢复；30 秒内再次超时；普通启动超时；关键进程异常退出；非图像失败标记不重试。
- **R03（8 项）**：语音关键进程就绪后 59 秒 / 60 秒退出；自愈恢复；30 分钟内第 4 次异常拒绝重启与窗口过期；非关键 `voice_web` 页面掉线只重启该页；用户主动关闭语音不自愈。
- **F16（8 项）**：常驻语音切走与切回；常驻模式下 local -> cloud、cloud -> local 的后端切换重建；非常驻语音按需启动及切走释放；开闸失败观察（附加观察）。
- **F14（8 项）**：手势事件多手/多属性选择、映射与 flap、取整与置信度、空帧/无 gesture 属性、无 ROI、无手框回退（附加观察），以及双 WebSocket 客户端广播、断线、重连。

“F16-OBS”“F14-OBS”是原脚本中的附加观察项，不是清单显式验收项；保留它们是为了记录当前行为。

## 纯隔离安全说明

运行前已核对脚本：它只读取以下产品源码，并在内存中加载：

- `launch/start.py`
- `app/ros_ws/src/gesture_game_web/gesture_game_web/gesture_game_server.py`

脚本不会修改仓库文件或 `/userdata` 下的真实配置；它不调用控制器 `main()`，不创建真实子进程，不启动真实 HTTP/WebSocket 服务，不访问 ROS、GPIO、摄像头、音频或网络。具体隔离手段包括：

- 加载 `start.py` 前注入假的 `web.config`、`web.vlm_models`、`web.api`、`lamp.ws2812b`、`Hobot.GPIO` 模块；配置读取、内存查询、drop caches、预取文件列表和线程/定时器均替换为桩。
- 控制器通过 `Controller.__new__` 构造，进程、时间、闸门、命令队列、日志、LED 写入等使用 `FakeProc`、`FakeTime`、`RecordingGate`、`StepQueue` 等内存对象。
- 加载 `gesture_game_server.py` 前注入 `rclpy`、`ai_msgs`、`websockets` 桩；节点通过 `__new__` 构造，广播和 WebSocket 客户端均为内存中的假对象。
- 保留 `sys.dont_write_bytecode = True`，并以 `-B` 运行，避免生成 `__pycache__`。

## 运行方式

在仓库根目录（`/userdata/magicbox`）执行：

```bash
python -B tests/control/controller_simulation.py
```

脚本以自身位置解析仓库根目录（`Path(__file__).resolve().parents[2]`），因此从其他工作目录运行也可以。stdout 打印汇总 JSON 和每项 PASS/FAIL；全部通过时退出码为 0，有失败项时为 1。

可用环境变量覆盖输出目录（支持绝对路径或相对路径）：

```bash
MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/control \
  python -B tests/control/controller_simulation.py
```

## 输出位置

默认输出目录是 `/userdata/magicbox-tests/control`，由脚本在 `main()` 开始时自动 `mkdir(parents=True, exist_ok=True)`。运行后在该目录生成：

- `results.json`：汇总（`total_checks` / `passed` / `failed` / `failed_ids`）、逐项检查与日志。
- `run.log`：隔离桩收集的控制日志（即使为空也会生成该文件）。

不会写入仓库或 `/userdata` 中的真实配置；本目录不保存 `results/`、`run.log` 或重复的另一套测试代码。

## 局限

- 这是**行为模拟**，不是实机回归或验收证据：进程生命周期、超时/退避/自愈窗口、手势事件字段与广播均基于假时钟、假进程和假客户端验证。
- 不验证真实进程能否拉起、真实运行时间和调度、系统负载/资源竞争，也不验证真实温控限流/降频等运行环境表现；这些运行/限流上下文属于需要另行实机验证的非验收观察范围，本轮未覆盖。
- 不验证真实 GPIO、LED/灯效、音频输出、相机图像、ROS 话题、网络传输和 HTTP/WebSocket 端口的实际行为；LED、启动音效等仅在内存桩中绕过或记录。
- 不验证实际硬件上的手势识别准确率，只验证 `gesture_game_server.py` 对模拟 `PerceptionTargets` 的消息处理逻辑。
- 不替代对 `docs/TEST-GAPS-2026-12-25.md` 各条目的完整验收，也不修改或扩展原脚本的断言与测试目标。

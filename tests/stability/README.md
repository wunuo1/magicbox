# MagicBox 稳定性长测与诊断工具

本目录把原有的板端长测夹具整理成可复用入口。**这些入口不是默认自动回归，也不会在导入/测试收集时启动任何设备操作**：只有显式执行对应脚本才会运行。实机长测会真实切换双目、YOLO、VLM、游戏并占用相机/BPU，必须先确认独占授权；相机诊断工具还会启动真实 YOLO + MIPI 相机，默认拒绝运行。

| 文件 | 作用 | 设备副作用 |
|---|---|---|
| `endurance.py` | 30 轮 `stereo → yolo → vlm → game` + 独立 YOLO 2 小时 soak | 真实切换模式、开相机/BPU/网页、订阅 DDS |
| `verify_switch.py` | 仅 30 轮四模式切换，不做 soak | 真实切换模式、开相机/BPU/网页 |
| `progress.py` | 只读读取 `events.jsonl`，汇总进度、时延与指标；可选轮询等待 | 无（只读文件） |
| `ownership.py` | Fast DDS 共享内存归属保护隔离测试 | 不切模式、不开相机/BPU；仅在 `/dev/shm` 建本轮随机临时文件并启动一个等待退出的子进程 |
| `camera_shm_ab.py` | **手工诊断**相机共享内存残留；默认拒绝运行 | 获明确授权并显式确认后启动真实 YOLO/MIPI 相机；不删除任何共享内存 |
| `_stability_common.py` | 两个长测入口共用的运行器、产物目录与保护线 | 由入口调用，不单独执行 |

本目录**未包含**全局共享内存清理脚本，也不调用任何外部清理器；没有任何遍历 `/dev/shm` 删除文件的逻辑。相机诊断也**不会**自动清理残留，只报告本轮新出现的段。不要自行把历史清理脚本接到本目录的运行链上。

## 所有入口共同前提

1. **仓库根目录**：长测、相机诊断与 `ownership.py` 入口以 `Path(__file__).resolve().parents[2]` 定位 MagicBox 仓库根，不依赖旧夹具目录或 `/userdata` 下某个固定临时目录；`progress.py` 只读产物文件，不需要导入仓库代码。长测与相机诊断要求当前目录就是该仓库根（例如 `/userdata/magicbox`）；根目录或 `launch/start.py` 缺失、长测或相机诊断所见 `launch/web/config.json` 缺失都会直接报错，不会静默改用别的目录。把本目录移动进其他项目时，必须保持 `<repo>/tests/stability/` 的层级。
2. **明确授权和独占**：先阅读 `skills/magicbox-regression/SKILL.md` 与 `references/procedures.md`，再确认没有别的长测、模式切换、相机/BPU 任务或使用者。设备必须可独占；只读预检不能替代人工确认。
3. **不复用旧运行目录**：每次使用新的 `--run-id`（或省略由脚本生成 `前缀-时间-PID`）；已有同名目录会报错而不是覆盖。旧证据保留在原处。脚本不提交 git，不修改产品配置或服务。
4. **产物目录**：`MAGICBOX_TEST_ARTIFACTS` 优先，缺省为 `/userdata/magicbox-tests/stability`。长测/相机诊断会在其下新建本轮目录，并拒绝把产物写在仓库内部；产物不写入本目录。建议用绝对路径和 `umask 077`。`progress.py` 读取同一环境变量来定位默认产物根。

## 长测入口

### 前提与命令

长测入口（`endurance.py`、`verify_switch.py`）需要：控制器 `magicbox-start`、`magicbox-web` 正常运行；`:8091/api/state` 可达且**当前 `mode=idle`、所有模式卡片 `idle`**；`:8090/api/stats` 提供温度/BPU；`:8092/api/state` 供 VLM 就绪校验；`:8088/` 供游戏 HTTP 校验；`systemctl show` 可查两个主 PID。基线条件还要求温度、可用内存、`/dev/shm` 余量在当前保护线之上，否则不会开始。

建议先只读预检并记录版本：

```bash
cd /userdata/magicbox
git rev-parse --show-toplevel
git status --short
python3 -B skills/magicbox-regression/scripts/check.py preflight
```

然后对**已确认的独占窗口**调用。长测需要观察 `/hobot_dnn_detection`，因此还要能导入 `rclpy` 与 `ai_msgs`，并让观察进程与控制器使用同一个 RMW/ROS 域（不能像相机诊断那样换域）：

```bash
source /opt/tros/humble/setup.bash
source app/ros_ws/install/local_setup.bash
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
# 控制器如通过 systemd 设置了非默认 ROS_DOMAIN_ID，观察进程要导出同一个值。

umask 077
# 仅 30 轮切换（不含 soak）：
python3 -B tests/stability/verify_switch.py --run-id switches-YYYYMMDD-HHMM

# 30 轮切换 + 从首条 YOLO 检测消息起 7200 秒 soak：
python3 -B tests/stability/endurance.py --run-id endurance-YYYYMMDD-HHMM
```

两个入口只有可选的 `--run-id`；没有缩短 30 轮或缩短 7200 秒的开关，以保持验收口径一致。`--help` 可查看参数。

**时长预算**：`verify_switch.py` 每个模式就绪上限 85 秒，ready 后固定停 1 秒；120 次模式启动最坏约 2 小时 52 分（实际取决于启动速度）。`endurance.py` 还要在此之后独立启动 YOLO，并从第一帧起计满 2 小时 soak 且每 30 秒采样一次；应按最坏情况预留约 5 小时独占窗口，不要只按“2 小时”安排。测试期间保持电源、SSH 管理通道和散热稳定；结束时脚本会停掉自己拥有的模式并回到 idle。

### 核心语义与保护线（不要放宽）

- 固定 30 轮、每轮严格按 `stereo → yolo → vlm → game`，共 120 次 ready；每轮发出 `request` 后等待到卡片状态真正就绪，再等 1 秒进入下一次。就绪判定是控制器 `mode` 等于目标且所有 `status=ready` 的卡片恰好为目标模式；VLM 还要求 `:8092/api/state` 的 `ready` 为真，游戏还要求 `:8088/` HTTP 200。
- 任一模式从请求起超过 **85 秒**未就绪即 `TimeoutError`；每次请求前检查上一模式没有被外部接管；切换前后以同一状态采样。
- 资源保护线：任一次采样中最高温度 **≥85℃**、`MemAvailable` **≤500 MiB** 或 `/dev/shm` 可用量 **≤600 MiB** 即中止失败（通过条件是 `max(temps) < 85`、`available > 500`、`shm_free > 600`）。采样点包括 baseline、转换期间至少每 15 秒、就绪后按 15 秒节流、每轮 `cycle`、切换后空闲、soak 每 30 秒和最终采样。
- 完整长测的 soak 在 30 轮后先回到 idle，再独立启动第 31 次 `yolo`；等待首条 `/hobot_dnn_detection` 最多 25 秒，从**首条消息**开始按 monotonic 计满 **7200 秒**；每约 30 秒记录频率/最大消息间隔，超过 **10 秒**没有 YOLO 消息即失败；期间还确认模式仍是本轮 YOLO。不保存图像。
- 运行结束前校验 `launch/web/config.json` 字节未变；`finally` 再执行自有模式关闭、最终资源采样和 `cleanup(idle, config_unchanged, rounds)`。出现保护线、外部接管、HTTP/API 失败、异常或中断时保留 `failure`，失败证据不能当通过。

`verify_switch.py` 只走完 30 轮后正常停止并写 `switches_complete`/`cleanup`；`endurance.py` 还写 `soak_start`、`rate`、`soak_complete`。两者都不补造缺失事件；事件格式与仓库的 `check.py endurance` 检查器兼容。

### 产物与只读进度

默认每轮目录 `/userdata/magicbox-tests/stability/<run-id>/` 包含：

- `events.jsonl`：每行一条 JSON，公共字段 `time`、`elapsed`、`kind`。示例事件为 `sample`、`request`、`ready`、`cycle_done`、`switches_complete`、`soak_start`、`rate`、`soak_complete`、`cleanup`，失败时另有 `failure(error)`。样本含温度、可用内存、`shm_free`、控制器/网页的 `[PID, FD, RSS KiB]` 和 BPU；`cleanup` 含 `idle`、`rounds`、`config_unchanged`。
- `latest.json`、`state.tmp`：最后一条事件的快照，便于快速查看；权威时间线是 `events.jsonl`。

`progress.py` 是只读观察工具，不是验收器。可在另开终端查看当前进度/指标（不会创建目录、不会访问控制器）：

```bash
cd /userdata/magicbox
# 省略 run：只看长测 schema，取产物根下最近修改的 events.jsonl；也可传 run-id、运行目录或 events 文件绝对路径。
python3 -B tests/stability/progress.py
python3 -B tests/stability/progress.py switches-YYYYMMDD-HHMM
python3 -B tests/stability/progress.py /userdata/magicbox-tests/stability/endurance-YYYYMMDD-HHMM/events.jsonl

# 最多观察 30 秒；默认看到 cleanup/failure 提前结束。
python3 -B tests/stability/progress.py endurance-YYYYMMDD-HHMM --wait-seconds 30
# 保留旧观察口径：出现新的 soak_start 就提前结束等待，适合只看切换阶段。
python3 -B tests/stability/progress.py endurance-YYYYMMDD-HHMM --wait-seconds 3600 --until-soak-start
```

它汇总事件计数、30 轮完成进度、温度峰值、最低可用内存/共享内存余量、共享内存余量相对 baseline 变化、控制器/网页 PID/FD/RSS、每模式首 30 轮就绪时延中位数/p95/最大、YOLO Hz 和最大间隔、soak 已运行时长。运行中途事件不全时以 `n/a` 显示；最后一行不完整（正在追加）会被忽略，下次轮询再读。

正式证据仍要交给仓库检查器，纯切换必须显式 `--switch-only`：

```bash
python3 -B skills/magicbox-regression/scripts/check.py endurance \
  /userdata/magicbox-tests/stability/endurance-YYYYMMDD-HHMM/events.jsonl
python3 -B skills/magicbox-regression/scripts/check.py endurance \
  /userdata/magicbox-tests/stability/switches-YYYYMMDD-HHMM/events.jsonl --switch-only
```

自动检查通过也只说明事件完整性满足；仍需人工核对自愈/重试、共享内存差额、RSS/FD 趋势和现场状态。日志缺窗、失败后不完整、被外部接管或 `cleanup.idle=false` 都不能报通过。

### 停止与恢复

- 正常完成：最后回到 idle，写 `cleanup`。不要在脚本收尾期间同时手动切模式。
- 按 Ctrl-C 或发送 `SIGTERM`：入口把信号转成 `InterruptedError`，记录 `failure`，`finally` 执行 `stop()`，再采样、校验配置并尝试写 `cleanup`。
- 脚本的 `stop()` **只在控制器仍处于本轮拥有的模式和 `ready/starting` 时**向同一个模式名再发一次 toggle（接口语义是同名关闭），随后等待回到全 idle；如果发现模式已被外部接管，会报 `external intervention`，不会向别人的模式发关闭请求。它不按进程名杀进程、不重启 systemd 服务、不清理共享内存、不覆盖配置。
- 如果脚本被 `SIGKILL`、断电或 SSH/进程异常导致 `finally` 没执行：先只读查看 `:8091/api/state` 和对应运行目录的 `events.jsonl`。**确认当前模式确是该轮脚本启动且无其他操作者**时，通过控制台点击该卡片（或仅对仍拥有的同名模式调用一次关闭接口）等待全 idle；模式被外部接管或状态不明时不要重复发 toggle，交回现场处理。恢复后检查服务、温度、内存和 `/dev/shm`，用新的 run-id 重新开始；不要自动重跑或删除旧证据。
- 如果 `stop()` 自身超时或最终采样触发保护线，`cleanup` 可能不存在/`idle=false`：这已经是失败或不完整证据，先按上述步骤确认现场恢复，不要改判为通过。

## 相机共享内存残留诊断（仅手工会话）

`camera_shm_ab.py` 是**诊断工具，不是自动测试**，没有默认调用方。它会在需要时启动真实 YOLO + MIPI 相机及 BPU，**默认直接拒绝**；必须同时设置环境变量、传确认开关并给出私有 ROS 域，且当前控制器所有模式都 idle：

```bash
cd /userdata/magicbox
source /opt/tros/humble/setup.bash
source app/ros_ws/install/local_setup.bash
umask 077
MAGICBOX_CAMERA_DIAG=1 python3 -B tests/stability/camera_shm_ab.py \
  --confirm-camera-diagnostic --ros-domain 87 \
  --run-id camera-diag-YYYYMMDD-HHMM leader int
```

先决条件与边界：

- **只限获得明确授权、确认独占相机/BPU 的人工诊断窗口**；脚本只检查控制器卡片是否全 idle，无法取代人工确认。运行前确认没有语音常驻占用、手势/其他相机/BPU 使用者或别的长测，并准备好人能监护的方式结束。
- `--ros-domain` 必须在 `1..232`，且脚本会读取 `magicbox-start` 主进程环境中的 `ROS_DOMAIN_ID`（未设置按 0 处理）并要求二者不同；生产域与诊断域相同会拒绝。子进程环境强制 `ROS_DOMAIN_ID=<诊断域>`、`ROS_LOCALHOST_ONLY=1`、`RMW_IMPLEMENTATION=rmw_fastrtps_cpp`、`CAM_TYPE=mipi`；`ROS_LOG_DIR`、子进程工作目录和节点日志全在本轮产物目录，避免向仓库或生产日志目录写入。仍需先 `source` TROS/工作区，确保 `ros2 launch` 和包可找到。
- `modes` 是顺序执行的一个或多个手工场景：`leader` 只给 launch 领导进程发送 SIGINT；`int` 给本轮新会话进程组发送 SIGINT；`term` 给该组发送 SIGTERM。每个场景独立计时。可先用 `--help` 查看。人工按 Ctrl-C/SIGTERM 会记 `failure` 并走 `finally` 清理自建进程组，脚本不会清理任何残留共享内存。
- 每个场景等待最多约 20 秒（若出现新的 `fast_datasharing_*` 且已至少 9 秒则提前进入收尾），记录新共享内存段，随后按场景发信号，等待/回收**本次 Popen 启动的会话/进程组**（必要时组内 TERM/KILL），等待 1 秒后再次列出仍新增的段并写 `exit` 事件。若监控超时则先 TERM、再 KILL 仅该自建组。绝不对其它进程按名/session 发信号。
- **只观察、不删除**：脚本只对 `/dev/shm/fast_datasharing_*` 做 glob 前后对比，列出本轮新出现且仍存在的名字/大小；任何残留都留给后续归属分析或被授权的独立处置。没有全局共享内存清理脚本、没有删除共享内存段、没有按通配符清理。

产物在 `MAGICBOX_TEST_ARTIFACTS` 下的 `camera-shm-<...>/`：

- `events.jsonl`：此诊断独立的 schema（`diagnostic_start`、`launch`、`new_shm`、`exit`、`failure`），含独立/生产域、YOLO argv、各场景新段/残留和退出码；**不要**拿 `progress.py` 的长测 schema 去判读它。
- `camera-<序号>-<mode>.log`：该场景节点 stdout/stderr。
- `work-<序号>-<mode>/`：该场景的工作目录（YOLO launch 会把示例配置复制到这里，而不是写仓库）。
- `ros_log/`：独立 ROS 日志目录。

## `ownership.py` 隔离测试

前提：当前仓库的 `launch/start.py` 能被导入（需要板端 Python/硬件绑定依赖已安装），`/dev/shm` 至少余 1 MiB；建议在控制器全 idle、无别人清理共享内存的窗口运行。它**不启动相机、不占用 BPU、不切换任何模式**，只导入 `launch/start.py` 的 `Proc._camera_segments` / `_release_camera_segments` 做归属保护验证：

```bash
cd /userdata/magicbox
python3 -B tests/stability/ownership.py
```

测试动作：在 `/dev/shm` 创建**本轮随机命名**的一组 `fastrtps_<16hex>` 段和 `_el` 锁文件（共 11 个 4 KiB 小文件），启动一个独立会话子进程并映射其中 6 段；验证存活时不会被回收、同组无锁的非目标段不被认领；子进程退出后仅无人使用的 `a` 与 `lock(a)` 被回收；仍被父进程持有的 fd、仍持有的锁、被替换成新 inode 的段、仍映射的段以及无关段都保留。`finally` 会结束/等待本测试的子进程、关闭映射和 fd，并只删除本轮随机文件名对应的 `/dev/shm` 文件；不会按通配符扫描删除其它共享内存。测试打印两个断言阶段和回收日志后以 0 退出即通过。

## 不要做的事

- 不要在未获授权或设备非独占时运行长测/相机诊断；不要用 `pkill`/按进程名批量杀进程、重启服务、写生产配置来“救场”。
- 不要把 `progress.py` 的摘要当作正式验收；不要用缩短时长或修改保护线让失败变通过。
- 不要在仓库内设置 `MAGICBOX_TEST_ARTIFACTS`；长测/相机诊断会拒绝，正确做法是指向仓库外的独立目录。
- 不要把 `camera_shm_ab.py` 加进自动回归/CI 默认流程；它的默认路径必须拒绝启动相机。真正的长测与诊断都需要实机授权窗口。

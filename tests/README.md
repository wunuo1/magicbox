# MagicBox 测试代码包

本目录是 MagicBox 回归测试代码和合成音频固件的统一入口（2026-12-30 汇总）。之前散落在
`/userdata/mb50/`、`mb51/`、`mb52/`、`mbtest-*` 的夹具，以及被 `.gitignore`
忽略的 `audio_test/` 中可复用测试和必要音频固件，已经按功能整理到这里的子目录；
旧目录已清理。历史文本报告仍在 `docs/` 中。

## 目录结构

| 子目录 | 主要脚本 | 覆盖内容 / 编号 | 运行环境 |
|---|---|---|---|
| `asr/` | `asr_turns.py`、`vtn_audio_regression.py`、`vtn_tts_regression.py`、`kws_verify.py`、`legacy/guard_logic.cpp`、`fixtures/` | R04 连续语音、H1–H6、F09 唤醒、H4/H5/H7 播报、R05 内存/无信号逻辑 | board、私有 ROS 域、真实音频 SDK 和模型；合成 WAV 夹具已随包提供 |
| `vlm/` | `color_compare.py`、`color_logic_test.py`、`http_contract.py`、`readiness_ui.py`、`timer_ui.py` | V1–V3 本地/常驻/云对比、R08 HTTP 契约、UX-01/02 计时与就绪门禁 | 隔离项需 TROS Python；其余需空闲控制器、本地模型/相机和 Firefox |
| `vision/` | `depth_pointcloud.py`、`yolo_samples.py` | F11/F15 双目深度、点云和 YOLO 样图/阈值 | board、相机/BPU、样本图 |
| `gesture/` | `mapping_stub.py` | F13 手势动作映射、25 帧众数、过期清理、OK 灯 | board、g++（隔离、不驱动舵机） |
| `games/` | `regress.cjs` | F14 四款游戏逻辑 | Node.js 18+，读取仓库真实 HTML |
| `ui/` | `console_browser.py`、`monitor_history.py`、`voice_overlay_mock.py`、`voice_loading_live.py`、`vlm_save_order.cjs` | G4/F12 控制台、F05/UX-04 监控历史、UX-03 语音加载、R07 保存顺序 | board Firefox；部分会切换真实模式，必须空闲且获授权 |
| `control/` | `controller_simulation.py` | R02/R03/F16/F14 事件、广播等 32 项隔离检查 | board Python，纯源码加桩，不碰生产服务 |
| `cloud/` | `lib.py`、`test_r06_clients.py`、`test_r06_web.py`、`test_f03_config.py`、`test_f07_models.py`、`test_f08_presets.py`、`test_f10_settings.py` | R06、F03、F07、F08、F10 云端异常、配置、模型管理、预设、语音参数隔离测试 | Mock HTTP、临时配置；不读取真实密钥或生产配置 |
| `stability/` | `endurance.py`、`verify_switch.py`、`progress.py`、`ownership.py`、`camera_shm_ab.py` | S01/R01 长测与 30 轮切换、Fast DDS 归属保护、相机共享内存诊断 | 长测需独占控制器；诊断默认拒绝运行 |

每个子目录的 `README.md` 写有具体命令、前置条件、产物及限制。先读对应说明再运行。

## 产物目录约定

测试代码不把产物写到仓库内。每个套件用 `MAGICBOX_TEST_ARTIFACTS` 指定本套件的产物目录；
未设置时默认：

| 套件 | 默认产物目录 |
|---|---|
| asr | `/userdata/magicbox-tests/asr` |
| vlm | `/userdata/magicbox-tests/vlm` |
| vision | `/userdata/magicbox-tests/vision` |
| gesture | `/userdata/magicbox-tests/gesture` |
| games | `/userdata/magicbox-tests/games` |
| ui | `/userdata/magicbox-tests/ui` |
| control | `/userdata/magicbox-tests/control` |
| cloud | `/userdata/magicbox-tests/cloud` |
| stability | `/userdata/magicbox-tests/stability` |

该变量按套件解释，若为多个套件指定目录，请分别传入（或在各自命令前临时设置）。
产物目录不能位于仓库内，脚本会拒绝污染工作树。日志、截图、JSON 与临时配置应视为
现场证据；不要提交含密钥或隐私画面的输出。

## 先跑不占设备的检查

```bash
cd /userdata/magicbox
# 隔离控制器与事件逻辑（32 项）
python3 -B tests/control/controller_simulation.py

# VLM HTTP 契约（需 source TROS 环境）
source /opt/tros/humble/setup.bash && source app/ros_ws/install/local_setup.bash
python3 -B tests/vlm/http_contract.py
python3 -B tests/vlm/color_logic_test.py

# 手势固件桩（只编译隔离代码，不驱动舵机）
python3 -B tests/gesture/mapping_stub.py

# 共享内存归属保护（只创建并清理自己的临时文件）
python3 -B tests/stability/ownership.py

# 云端/配置/模型/预设/语音参数 Mock 测试（不读取真实密钥）
for t in tests/cloud/test_*.py; do python3 -B "$t" || exit 1; done

# Node 逻辑测试（需要 Node.js；不在板端则在工作机同步后的仓库中运行）
node tests/games/regress.cjs
node tests/ui/vlm_save_order.cjs
```

以上命令仍会写各自套件的测试产物到 `/userdata/magicbox-tests`，不会写生产配置。
`tests/vlm/color_logic_test.py` 只测像素测色与分派，不执行真实模型；`http_contract.py`
用回环临时端口和模拟云端。

## 需要独占或现场条件

| 脚本 | 会做什么 | 前置 |
|---|---|---|
| `tests/asr/*.py` | 启动独立 `audio_io`，真实 ASR/TTS/VTN | 先停生产语音、控制器全 idle、私有非零 ROS 域、真实音频设备；ASR/TTS/KWS 模型与素材在位；含真实硬件/模型限制见 tests/asr/README.md |
| `tests/vision/depth_pointcloud.py` | 启动双目并读取话题 | 控制器 idle；相机、深度模型；执行后脚本只关闭自己拥有的 stereo |
| `tests/vision/yolo_samples.py` | 使用当前 YOLO 配置跑样图/翻转/空图/阈值 | 控制器 idle；BPU、模型和 config/target.jpg |
| `tests/vlm/color_compare.py` | 本地单次/本地常驻/云端颜色对照 | 控制器 idle 且本地模型在位；云端需显式 --cloud-config 或环境，不自动读取生产配置 |
| `tests/vlm/readiness_ui.py` | 切换 VLM 模式，检查加载/就绪/作答/恢复并关闭 | 控制器全 idle、 Firefox、相机、本地模型，执行期间独占 |
| `tests/vlm/timer_ui.py` | 对已运行的 VLM 页面提问并比对计时 | VLM 已 ready；不启动/停止模式，但会提交一条真实问题 |
| `tests/ui/console_browser.py` | 启动 VLM 与游戏模式并走页面/四游戏 | idle、Firefox、授权独占；执行后关闭本轮拥有的模式 |
| `tests/ui/voice_loading_live.py` | 启动真实 voice 模式并等 ASR 就绪 | idle、授权；结束后关闭本轮语音模式 |
| `tests/ui/voice_overlay_mock.py` | 仅启动本地 Mock HTTP 与 headless Firefox | 端口 18081/28951 空闲；不碰生产 8091/8081，但会运行浏览器 |
| `tests/ui/monitor_history.py` | 读取生产 8090 监控接口和浏览器页面 | 只读，不切模式；需要后台已有约 68 个历史点 |
| `tests/stability/endurance.py` / `verify_switch.py` | 30 轮切换；前者另做 7200 秒 YOLO 连续检测 | 明确授权、完全空闲、长时独占；先读 README 的保护线/恢复说明 |

运行真实模式前先执行 `python3 -B skills/magicbox-regression/scripts/check.py preflight`。
不得在无人看护时驱动舵机，不得擅自断网、重启、清日志或删除 /dev/shm 内容。

## 与飞书测试项的对应

- 编号规则、完整操作判据与最近记录见飞书文档《MagicBox RDK X5 测试项清单》。
- 历史文本报告在 `docs/TEST-REPORT-2026-12-25.md`、`docs/TEST-GAPS-2026-12-25.md`、
  `docs/TEST-RESULTS-2026-12-25.md`、`docs/REGRESSION-FOLLOWUP-2026-12-25.md`。
- 测试计划/长测日志证据校验仍在 `skills/magicbox-regression/scripts/check.py`。
- 本包的 `asr/legacy/guard_logic.cpp` 是一次历史逻辑抽取桩，不随产品主机构建；
  保留用于理解历史 A4/A6 保护检查，当前产品仍以源码和实机测试为准。

## 版本控制与打包

`tests/` 随 GitHub 仓库提交（包括 `tests/asr/fixtures/` 的合成音频固件）。根目录
`.gitattributes` 设置了 `/tests export-ignore`，所以 `git archive` 生成的源码包不包含测试。
若使用仓库外的自建打包脚本，需要在该脚本中额外排除 `tests/`；仓库内没有其他打包脚本可修改。

## 不在 Code 包里的东西

模型、产品样图、现场录音、生成的日志、截图、真实配置和 API Key 不进仓库。
`tests/asr/fixtures/` 中只保留运行语音回归所需的少量合成 WAV/PCM 固件（配 `fixtures/README.md` 来源说明）。
旧目录 `/userdata/mb50`、`mb51`、`mb52`、`mbtest-*`、`vtn-test.*` 和仓库内 `audio_test/` 已在确认后删除；
历史结果仍以 `docs/` 的文字报告为准。

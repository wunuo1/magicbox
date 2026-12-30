# tests/cloud — 云端异常 / 配置 / 模型 / 预设 / 语音参数隔离回归

本目录整理了早期隔离测试中的 **6 个独立测试脚本 + `lib.py`**
（只整理测试代码；不含结果 JSON、日志、产品快照或真实密钥）。
测试断言与分支逻辑保持不变，只改了路径与产物装载方式。

## 文件与测试重点

| 文件 | 重点 |
| --- | --- |
| `lib.py` | 共享夹具：仓库路径探测、产物目录、私有临时配置、ROS/硬件内存桩、本地 `MockCloud` OpenAI 兼容端点。 |
| `test_r06_clients.py` | **R06 云端异常（客户端路径）**：用 `MockCloud` 驱动真实的 `voice_cloud_node` / `vlm_chat_server` 方法：超时、401/429/500/503、空正文、空响应体、非 JSON、中途断流；仅 reasoning 时 `max_tokens` 翻倍有限重试（4096→8192、1024→2048→4096）；长度截断提示；失败不沿用旧答、busy 释放；语音固定失败播报、历史保留与恢复；历史轮数/人设进入请求；回答只播报一次。另测控制台 `vlm_cloud_test` / `voice_cloud_test`：留空 Key 沿用已存 Key、空正文判失败、401 提示、测试连接只发文字。 |
| `test_r06_web.py` | **R06 云端异常（网页配置隔离）**：`/api/vlm/backend` 与 `/api/voice/backend` 互不污染；留空 Key 保留原值；只改超时不影响后端/模型/Key；预置/人设互不串；`clear_key` 只清对应一路；状态/预设/模型/声音/识别接口及服务日志不回显 Key；测试连接留空 Key、只发文字、401 报错。 |
| `test_f03_config.py` | **F03 配置**：`/api/config` 的 schema 与边界（左/右臂 2.5、12.5；断句 100、2000ms；布尔/数字/未知参数）；非法或合法+非法混合提交 400 且配置文件字节不变；新 Python 进程持久化；保存不丢非表单字段（含哨兵 Key）；`clear_logs_on_boot` 开启时清理隔离的 `ROS_LOG_DIR` 并调用 `journalctl --rotate` / `--vacuum-time=1s`（`journalctl` 用桩），关闭分支只做静态确认。 |
| `test_f07_models.py` | **F07 模型管理**：ION 320MB 不可用/1024MB 可用；下载进度、重复下载 409、下载中删除 400；完成后重下；选择/删除保护；切换模型后删除旧模型；下载断流判失败、保留 `.part`、不可选、重试从头成功；磁盘满（ENOSPC）失败与恢复后重试；旧版根目录迁移；已下线旧 id 回退（含状态页 selected 的记录）。 |
| `test_f08_presets.py` | **F08 预设**：预设增删、空行、去重、保序、按行文本提交；8/9 条上限；单条 200/201 字截断；截断后去重边界；系统提示词 600/601 字；空提示词；清空全部预设；按钮预设发问与下一问使用新系统提示词；reasoning/length 有限重试；新进程持久化。 |
| `test_f10_settings.py` | **F10 语音参数隔离**：控制台 TTS 音色/语速/音调/非法引擎/非法音色、音量与断句边界保存回读；语音页 `set_tts`/`set_volume`/`set_end_silence` 夹紧与发布 payload；开场白压缩、历史轮数、人设保存与边界；新节点实例重建后持久化；开场白派生与实际发布；`history_turns`/人设进入实际请求；授权文件状态机（仅临时目录文件元数据）。 |

## 隔离与安全保证

- **不读真实密钥**：所有 Key 都是合成的测试字符串（如 `TEST-VISION-KEY`、`VLM-OLD-SECRET-0001`、`F08-TEST-KEY-0005`），只存在内存和临时配置里；写结果前用 `lib.scrub_secrets` 清洗。
- **不碰生产配置**：`lib.prepare_web()` 在导入产品模块后、任何产品调用前，把
  `config.PATH/ROOT`、`vlm_models.MODEL_ROOT/MIRROR`、`app.MARKS` 指向临时目录；
  `test_f03_config.py` 还把 `web.config.PATH` / `start` 读取的路径指向临时配置；
  `test_f10_settings.py` 把 ASR/TTS SDK 根指向临时目录；
  `lib` 加载语音/视觉节点模块后还会把模块级 `DEFAULT_CONFIG` 改到临时路径，
  防止意外的默认构造回读生产配置。
- **不碰真实模型/设备/ROS**：`vlm_chat_server` 通过 `object.__new__` 构造并用内存假帧；
  `rclpy`、消息包、Hobot GPIO、lamp 等用内存桩替换；`ion_total_mb` 用 lambda 替换；
  下载源 `vlm_models.MIRROR` 指向 127.0.0.1 的本地文件 HTTP 桩（不访问外网/镜像站）；
  授权检查只看临时文件元数据；不启动真实 VLM/BPU/音频/ROS 进程。
- **不碰真实系统日志**：F03 只清理测试自己的 `ROS_LOG_DIR`，`start.subprocess.run` 被替换为记录桩，`start._dir_bytes` 对隔离工作目录之外的路径一律返回 0，不 stat/walk 真实 journal 或产品日志。
- **不碰外网/生产服务**：所有 HTTP 都是 127.0.0.1 临时端口上的本地服务；不访问真实云端、不占用生产端口。
- **不改产品文件 / 不生成 `__pycache__`**：产品代码只读打开或被导入；`lib` 顶部设置 `sys.dont_write_bytecode = True`，命令统一用 `python3 -B`；产物全部写到仓库外。
- **不写仓库产物**：结果与临时文件只写到 `MAGICBOX_TEST_ARTIFACTS` 指向的目录（默认在仓库外）。

## 运行

依赖：Linux + Python 3（在 3.10 验证）、`numpy` 与 `cv2`（导入 `vlm_chat_server` 需要）。
**不需要**生产服务、ROS 运行时、设备或真实密钥。所有端口为回环临时端口。

```bash
cd /userdata/magicbox

# 可选；这就是默认值
export MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/cloud

# 单套件
python3 -B tests/cloud/test_r06_clients.py
python3 -B tests/cloud/test_r06_web.py
python3 -B tests/cloud/test_f03_config.py
python3 -B tests/cloud/test_f07_models.py
python3 -B tests/cloud/test_f08_presets.py
python3 -B tests/cloud/test_f10_settings.py

# 全部
for t in tests/cloud/test_*.py; do python3 -B "$t"; done
```

`MAGICBOX_TEST_ARTIFACTS` 是套件的基础产物目录（默认 `/userdata/magicbox-tests/cloud`），
结果写到 `$MAGICBOX_TEST_ARTIFACTS/results`，临时文件写到 `$MAGICBOX_TEST_ARTIFACTS/tmp`；
默认即 `/userdata/magicbox-tests/cloud/results` 与 `/userdata/magicbox-tests/cloud/tmp`，都在仓库外。

> 注意：这些脚本记录的是修复后的期望行为，在更旧的（修前）代码树上出现“失败”记录是预期结果，不代表夹具损坏。

## 输出

- `<BASE>/results/r06_clients.json`、`r06_web.json`、`f03_config.json`、`f07_models.json`、`f08_presets.json`、`f10_settings.json`
  （各套件的 `lib.write_result(...)` 名称）。每条记录含 `id / version / input / expected / observed / result / evidence / recovery`；
  `result` 为 `通过`、`失败`，或 `未测（原因）` 之类的字符串。
- 每个脚本结束时 stdout 打印一行 JSON：`{"result_file":..., "counts": {"pass": n, "fail": n, ...}}`。
- `<BASE>/tmp/<suite>/...`：每次运行的临时配置、假模型文件、日志、桩服务状态等，保留供排查；每次运行通过 `lib.fresh_dir` 重建对应目录。
  临时配置可能含合成测试 Key（如 r06_web 收尾会清空），不包含真实密钥。

## 局限

- **Mock 不证明真实云端可用**：`MockCloud` 和本地文件 HTTP 只验证产品对 OpenAI 兼容协议的请求构造、重试与错误分支，不代表真实云端服务、真实网络（TLS/DNS/代理）、真实模型/API Key 的兼容性、鉴权或限流行为。
- **Mock 不证明真实模型加载/下载**：F07 使用本地 HTTP 与假模型文件，不验证真实 BPU/GGUF 加载、真实 ION 占用、真实下载速度/断点续传（Range）以及重启后实际加载；“重启后实际加载模型”在结果里明确记为未测。
- **Mock 不证明真实听感**：F10 只验证配置、请求消息、发布 payload 与授权文件状态机；不做真实 TTS 合成、ASR 识别、麦克风回放，不能证明真实听感、延迟、实际音量或授权恢复后的引擎行为。
- **测试连接只发文字**：视觉测试连接只验证文字连通性，不能证明带图请求可用；`test_r06_clients.py` / `test_r06_web.py` 专门记录了这一差异。
- **F03 开机分支只覆盖隔离清理**：不执行 `start.py` 的 `main()`（会操作 GPIO/相机/服务）；关闭分支只静态确认门控位置，不代表真实开机/重启流程。
- **外部依赖/真实设备分支**：F07 的“重启后实际加载模型”、F10 的“真实合成与识别(授权恢复后)”“下一句真实声音/停顿分句”按约束跳过，结果 JSON 中标记为“未测”；需要真实板卡/设备/授权才能验证。
- **环境依赖**：导入 `vlm_chat_server` 需要 `numpy` 和 `cv2`；无需真实 `rclpy`（脚本会装桩）。如果换到没有 `cv2` 的主机，相关脚本会导入失败。
- 未随附 `build_report.py`：原报告生成器绑定旧的结果目录、修前/修后报告叙述，不属于可复用测试逻辑；结果 JSON 可按需自行汇总。

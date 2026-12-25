# MagicBox 全功能与历史问题验证报告

- 日期：2026-12-25
- 设备：RDK X5，Ubuntu，TROS Humble，MagicBox 工作目录 `/userdata/magicbox`
- 基线提交：`7749359`
- VLM 修复提交：`27c898d`
- 测试方式：实机；systemd 服务、控制器/Web API、ROS 2 话题、日志、隔离 WAV 注入
- 覆盖范围：本表 30 项中，24 项按表内判据通过（M2、M4 不含实际动作或游玩），W2 未复测，G1–G5 人工未执行。另见[补充测试清单](TEST-GAPS-2026-12-25.md)和[后续补测结果与遗留问题](TEST-RESULTS-2026-12-25.md)。
- 本轮结果：发现并解决 2 个问题——本地 VLM 常驻引擎回答错位（代码修复并复测）、VLM 原云端地址不可达（后改用与语音 LLM 相同的 DeepSeek 云端并验证通过）。实体按键、舵机、真人语音/手势和浏览器像素级显示未在本次远程会话中执行，列为人工项。

## 1. 测试项与结果

| ID | 模块 | 测试项 | 方法/判据 | 结果 | 证据与备注 |
| --- | --- | --- | --- | --- | --- |
| BAS-1 | 基线 | 服务与模式基线 | 两个 systemd 服务 active；控制器 `mode=idle`；六个功能卡片均 idle | 通过 | `systemctl is-active magicbox-start magicbox-web` 均为 active；`/api/state` 为 idle |
| BAS-2 | 基线 | 运行资源 | 抓取 CPU 频率/负载、内存、温度 | 通过 | 8 核 1500 MHz；load ≈ 1.31/1.81/1.34；可用内存约 4.28 GB；CPU/BPU 约 49.5 °C；DDR 约 50.7 °C（采样于测试前段） |
| BAS-3 | 基线 | 配置基线 | 对比语音与 VLM 关键配置 | 通过 | 语音恢复为 `backend=cloud`、`asr_engine=speech_agent`、`tts_engine=speech_agent`、`tts_voice=x3_lingfeichen_assist`、`continuous_wake_mode=true`、`speaker_volume=7`、`end_silence_ms=890`；VLM 最终为 `backend=cloud`，云端配置与语音 LLM 相同，见第 2.2 节 |
| M1 | 双目深度 | 启动、图像与深度输出 | 启动/停止双目；检查左右目图像与深度话题 | 通过 | 约 10.4 s 就绪；左右目相机流均有；`/StereoNetNode/stereonet_depth` 约 21.65 Hz；停止后无残留 |
| M2 | 手势控制 | 启动与检测链路 | 启动后检查躯干/手部/手势/融合话题；停止 | 通过（未做实体动作） | 各检测节点均在，融合话题约 30 fps；舵机未实际驱动，列为人工项 |
| M3 | 目标检测 | 启动与 YOLO 输出 | 启动后检查检测话题；停止 | 通过 | 约 5.5 s 就绪；`/hobot_dnn_detection` 约 30.0 Hz；停止干净 |
| M4 | 小游戏 | 服务与页面 | 启动；访问 :8088；检查 :8765 与融合话题 | 通过（未实际游玩） | 约 9.7 s 就绪；页面 HTTP 200；WS 端口监听；融合约 30 fps；完整玩法需挡在摄像头前用手势操作，列为人工项 |
| M5 | 语音（云端） | 启动、授权、问答与停止 | 语音模式启动；检查 ASR/TTS 授权文件；云端一轮问答；关闭 | 通过 | 启动约 40~50 s；ASR/TTS license 均为 `present`；回复“测试成功”，记录 `llm_ms=836`、`tts_ms=254`；停止后清理干净 |
| M6 | 视觉问答 | 页面、抓帧、MJPEG 预览 | 启动 VLM；检查页面、`/frame.jpg`、`/stream.mjpg` | 通过 | 页面 200；帧 960×544；`/stream.mjpg` 返回 `multipart/x-mixed-replace`，2 秒收到 450560 字节并含多帧 JPEG；停止干净 |
| H1 | 历史：VTN/KWS | 真实 SDK 集成闭环 | 使用 VTN + ASR + TTS + 打断的隔离脚本 | 通过 | `/userdata/vtn-test.84JDRSWs/integrated.py` 退出码 0 |
| H2 | 历史：长语音崩溃 | 8.4 s 长 WAV 识别 | 隔离喂入长句中带尾静音的 WAV，检查识别结果/崩溃 | 通过 | 识别出“……大家如果对我的研究感兴趣呢”；完成 134400 采样；exit 0；无 `AUDIO CRASH`/`NOFINAL` |
| H3 | 历史：静音误触发 | 6 s 静音输入 | 注入静音 WAV，检查是否产生 prompt 或崩溃 | 通过 | 无 prompt、无崩溃；完成 96000 采样；exit 0 |
| H4 | 历史：TTS 期间自回声 | TTS 播放中间插入人声 | 隔离注入长 TTS 并在播放期间灌入语音；检查播放期 prompt 与麦克风恢复 | 通过 | TTS 合成 96267 采样；播放期 `prompts=[]`；随后记录“麦克风已恢复采集（可以说话）” |
| H5 | 历史：播报后可继续对话 | 播报结束后的识别 | TTS 结束后注入“今天天气怎么样” | 通过 | 识别出“今天天气怎么样”；exit 0 |
| H6 | 历史：ASR 回退 | SenseVoice 回退路径 | 临时把 `asr_engine` 切到 `sensevoice`，隔离注入 8.4 s WAV | 通过 | `asr_ready=true`；识别出“……大家如果对我的研究感兴趣呢”；exit 0；测试后恢复官方引擎 |
| H7 | 历史：TTS 回退 | matcha（sherpa-onnx）回退路径 | 临时切 `tts_engine=matcha`，隔离注入 TTS 文本 | 通过 | 合成 122185 采样 @22050 Hz；exit 0；测试后恢复官方引擎（测试脚本时序修正见第 2.3 节） |
| H8 | 语音：本地大模型 | 本地 Qwen 对话闭环 | 切换 `backend=local`，启动语音；注入“一加一等于几？”；核对回复/耗时 | 通过 | 本地 Qwen2.5-1.5B 加载；`asr_ready=true`、`voice_ready=true`；“一加一等于几？请只回答一个数字。”→“二”；`llm_ms=1851`；TTS 合成并播报；停止约 4.6 s。质量观察：首次要求“只回复四个字”时回复较泛化（“好的我会尽力提供帮助。”），随后算术题回答“二”；属 1.5B 小模型的指令遵循质量，不是链路失败 |
| C1 | 控制台 API | 状态、服务、日志、诊断 | 读取 `/api/state`、`/api/services`、`/api/stats`、`/api/logs`、`/api/mode/diag`、`/api/camera/diag` | 通过 | 均 HTTP 200；`/api/logs` 返回 2957 字符；相机诊断 7 项均 ok；六模式诊断没有 `bad`，未知模式返回 `ok:false` |
| C2 | 控制台 API | 参数校验与失败路径 | 非法 mode、非法绑定冲突、非法唤醒设置 | 通过 | 非法 mode 400（缺 mode 或 unknown mode）；重复绑定左键 BCM 22 到双目/手势返回 409，且绑定保持 `16→2, 22→4, 26→5`；唤醒设置非布尔值 400 |
| C3 | 控制台 API | WiFi 状态与扫描 | 读取状态并触发扫描 | 通过 | 已连接 `D-robotics-cpe-sz-5G`，IP 192.168.66.35；扫描返回 13 个网络 |
| V1 | VLM 云端 | 云端后端可用性（原地址与最终 DeepSeek） | 先测试原 `ai-api.d-robotics.cc`；随后改为与语音 LLM 相同的 `https://api.deepseek.com` / `deepseek-flash`，用 `/cloud-test` 和真实相机帧 `/ask` 验证 | **已解决/通过** | 原地址：DNS 解析到 120.48.29.239，TCP 80/443 超时，`/cloud-test` 20 s 无响应，`/ask` 60 s 后报“连不上云端接口：timed out”；最终：云端配置与语音的 base_url/model/timeout/max_tokens/Key 完全一致，`/cloud-test` 返回“连通”，真实画面提问 2.5 s 返回“这是一张在室内以仰视角度拍摄的画面……” |
| V2 | VLM 本地（回退单次） | 本地模型单次推理正确性 | 直接以 `feed_type=0` 运行本地模型并核对回答 | 通过 | 返回“画面显示一个有天花板灯的室内环境，似乎是一个办公或会议室。”，证明模型文件与本地推理本身可用 |
| V3 | VLM 本地（常驻） | 多轮、按问题回答 | 启动常驻引擎，多轮提问；修复后复测 | **发现缺陷→已修复→通过** | 修复前出现默认问题自动回答/轮次错位；修复后“请只回复两个字：你好”→“你好”，“请只回复四个字：画面正常”→“画面正常”，“人物穿什么颜色衣服？”→“红色”；最终复测“请用一句话描述你看到的画面。”→“办公室的天花板上安装了多盏明亮的荧光灯。”；冷启动模型加载 21.3 s，热启动 12.4 s |
| W1 | 语音页联动 | 每轮唤醒开关 | API 切换 `continuous_wake_mode` true→false→true 并检查落盘 | 通过 | 配置值往返正确；语音重启后生效；页面视觉状态本次未逐像素检查 |
| W2 | 语音页 UI | “你好地瓜/结束对话”高亮标签、授权徽标 | 早前已人工检查；本轮未重复像素检查 | 未复测（已有记录） | 授权文件接口本轮为 `asr=present,tts=present`；缺失/空/partial 分支为早前测试内容 |
| G1 | 实体按键 | 板载按键 / 远程按键 | 需要人工按压并观察模式切换 | **人工/未执行** | 远程会话无法物理按压；控制器 API 的模式切换已测 |
| G2 | 手势执行 | 舵机实际动作、真人手势与人脸 | 需要真实目标与机械执行器 | **人工/未执行** | 检测话题与融合链路已测；未判断机械动作准确性 |
| G3 | 真实声学 | 真人说唤醒词/问答、听扬声器 | 需要现场人员与音量 | **人工/未执行** | 合成 WAV 注入和隔离 TTS 已验证；本次未验证真实麦克风拾音、唤醒率与可听音量 |
| G4 | Web 视觉 | 浏览器布局、样式、交互 | 需要浏览器与截图/像素检查 | **人工/未执行** | 本会话只做了 HTTP/HTML/API 结构检查；脚本化浏览器不可用 |
| G5 | 游戏玩法 | 实际手势游玩、计分 | 需要摄像头前真人操作 | **人工/未执行** | 服务、端口和检测话题已测 |

## 2. 发现与处理

### 2.1 本地 VLM 常驻引擎回答错位（已修复）

涉及文件：[`app/ros_ws/src/magicbox_vlm/scripts/vlm_chat_server`](../app/ros_ws/src/magicbox_vlm/scripts/vlm_chat_server)。

根因有两点：

1. 常驻引擎此前以 `feed_type=1, pre_infer=0` 启动。该组合下节点收到图片后会先用**默认提示词自动回答一次**，不会等 `/vlm_prompt`；真正的问题后发，于是这一轮显示的是上一问/默认问题的答案。
2. `ask_local()` 曾用 `proc_cpu()` 轮询“CPU 占用升高”来等视觉编码完成，但读取的是包装脚本进程，真正的 `hobot_llamacpp` 子进程 CPU 不计入该统计，循环基本每次等满 15 s；问题发得更晚，进一步放大了错位。

修复：

- 常驻引擎参数改为 `pre_infer=1`：收到图片只做视觉编码，等问题。
- 删除 `proc_cpu()` 及等待循环；图像发布后只留 `0.2 s` 投递时间，然后把问题发到 `/vlm_prompt`。
- 同步更新 VLM README 中的常驻/回退说明。

验证：修复后按顺序提问“你好”“画面正常”“衣服颜色”和最终画面描述均与当前问题对应；重复启动冷/热加载均正常，停止后无残留 `hobot_llamacpp` 进程。该脚本由 `app/ros_ws/install` 下的符号链接直接引用，无需重新 colcon 构建，重启功能卡片即生效。

### 2.2 VLM 云端改用与语音 LLM 相同的 DeepSeek（已解决）

最初的问题：

- 原始配置：`https://ai-api.d-robotics.cc/v1`。
- 板上 `getent ahostsv4 ai-api.d-robotics.cc` → `120.48.29.239`；TCP 80 和 443 均超时，`curl` 访问 `/v1`、`/v1/models` 无响应。
- `/cloud-test` 20 s 返回 HTTP 000；`/ask` 等待 60 s 后报“连不上云端接口：timed out”。
- 板子访问 `www.baidu.com`、`www.d-robotics.cc`、`api.deepseek.com` 的 HTTPS 均正常；`iptables OUTPUT` 默认 `ACCEPT`，无代理；另一台机器能建立到 `120.48.29.239:443` 的 TCP 连接。拦截发生在板子到该目标地址的路径上；原 d-robotics 的 API Key/模型因此无法验证。

解决：

- 将 `vlm.cloud` 的 `base_url`、`api_key`、`model`、`timeout`、`max_tokens` 全部对齐语音 LLM：`https://api.deepseek.com`、同一 Key、`deepseek-flash`、60 s、4096。
- 设置 `vlm.backend=cloud` 并重启 VLM；云端模式约 3.9 s 就绪，不启动本地 `hobot_llamacpp`。
- VLM 的 `/cloud-test` 返回“连通”；用当前相机帧问“请用一句话描述你看到的画面。”，2.5 s 返回“这是一张在室内以仰视角度拍摄的画面，上方是布满通风口、条形灯和射灯的裸露式天花板……”。
- 另用同一 DeepSeek 配置直接发送带 `image_url` 的图片请求，返回 HTTP 200 且回答正确，确认该模型支持 OpenAI 兼容的图像输入。
- 结论：VLM 云端现在与语音 LLM 使用同一套云端配置，并已实机验证。两处仍是独立保存的配置字段，当前值一致。

### 2.3 测试脚本自身时序问题（非产品缺陷）

隔离 TTS 脚本最初在收到 `asr_ready` 后立即发布 `/tts_text`。首次 matcha 测试中，DDS 发现尚未完成，消息没有到达订阅者；节点随后才打印 3 条 `tts prewarmed`。脚本当时只按“是否出现 prompt”判成功，未把“TTS 是否真正合成”纳入判定，因此给出了假阳性结果。

已调整 `audio_test/scripts/vtn_tts_regression.py`：等待 3 s（DDS 发现 + matcha 预合成），并把 `tts synthesized` 作为通过的必选项。修正后 matcha 合成 122185 采样 @22050 Hz，测试通过。该脚本位于被 `.gitignore` 忽略的 `audio_test/`，不影响生产。

## 3. 覆盖缺口与人工项

以下内容本次远程自动化无法给出有效结论，需现场人员执行：

1. 实体按键/遥控按键切换模式，以及断电/重启后的物理交互。
2. 舵机实际角度、稳定性和真人手势/人脸触发的准确率。
3. 真人说唤醒词和问答的实际唤醒率、识别率；扬声器实际可听音量与音质。
4. 浏览器中控制台、语音页、VLM 页、游戏页的视觉布局和交互（本次仅做 HTTP/HTML/结构检查）。
5. 完整手势游戏玩法与计分。
6. 长时间稳定性/温升/压力测试（本次为功能性验证；历史压测见 `audio_test/report/`）。

## 4. 设备恢复状态

- 两个服务均 active；控制器 `mode=idle`；六个功能全部 idle。
- 无 `audio_io`、`qwen_llm`、`vlm_chat_server`、`hobot_llamacpp`、`mipi_cam`、`hobot_codec`、`asr_worker` 等残留进程；空闲时仅 :8090（Web 控制台）和 :8091（控制器）监听。
- 语音配置已恢复原值（云端、官方 ASR/TTS 引擎、持续唤醒、音量 7、断句 890 ms）。
- VLM 已切换为云端运行（`backend=cloud`），云端地址/模型/Key 与语音 LLM 相同（`https://api.deepseek.com`、`deepseek-flash`）；本地 `internvl3-1b` 模型与代码仍保留，可切回。
- 修复后的 VLM 代码位于 `app/ros_ws/src/magicbox_vlm/scripts/vlm_chat_server`，安装目录通过符号链接同步；其他设备部署仍需正常构建/安装。

## 附录：关键复现命令与证据位置

隔离回归（与生产语音互斥，使用独立 ROS 域）：

```bash
cd /userdata/magicbox
source /opt/tros/humble/setup.bash
source app/ros_ws/install/local_setup.bash
export ROS_DOMAIN_ID=82 RMW_IMPLEMENTATION=rmw_cyclonedds_cpp ROS_LOCALHOST_ONLY=1
export PYTHONPATH=/userdata/magicbox/launch:$PYTHONPATH

# 语音 ASR / 长句 / 回退（切换 asr_engine 后运行，测完恢复）
python3 audio_test/scripts/vtn_audio_regression.py /tmp/vtn_long_plus_sil.wav 0

# TTS 合成/播放自回声（切换 tts_engine 后运行）
python3 audio_test/scripts/vtn_tts_regression.py \
  audio_test/assets/silence_6s.wav \
  '这是一条测试语音，用于检查本地语音合成引擎是否正常。' none

# 真实 VTN + ASR + TTS + 打断集成
python3 /userdata/vtn-test.84JDRSWs/integrated.py
```

VLM 复现（当前 `backend=cloud`）：

```bash
curl -s -X POST localhost:8091/api/mode -d mode=vlm
curl -s -X POST localhost:8092/cloud-test -H 'Content-Type: application/json' -d '{}'
curl -s -X POST localhost:8092/ask -H 'Content-Type: application/json' \
  -d '{"q":"请用一句话描述你看到的画面。"}'
curl -s localhost:8092/state
curl -s -X POST localhost:8091/api/mode -d mode=vlm   # 再发一次停止
```

本地常驻路径仍可通过配置页切回 `local` 并重启视觉问答验证。

主要证据：

- `/tmp/vtn_long2.log`、`/tmp/vtn_silence.log`、`/tmp/vtn_tts_during.log`、`/tmp/vtn_tts_after.log`
- `/tmp/vtn_sensevoice.log`、`/tmp/vtn_matcha_tts2.log`
- `/tmp/vtn_tts_during.log` 中“麦克风已恢复采集（可以说话）”
- `journalctl -u magicbox-start` 中 VLM 的 `对话服务已就绪`、`回答(2.5s)`（云端最终验证），以及本地修复验证时的 `模型已加载（…常驻）`；语音的 `ASR 引擎就绪` / `asr_ready -> true`
- `/tmp/cloud_vlm_shot.jpg`（VLM 云端回答时使用的相机帧）
- 历史压测与 A1~A6 修复记录：`audio_test/report/FIXES.md`、`audio_test/report/FINDINGS.md`

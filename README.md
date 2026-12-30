# MagicBox

MagicBox 是运行在 **地瓜机器人 RDK X5** 上的交互式机器人演示工程，包含网页控制台、语音对话、视觉问答（VLM）、YOLO 检测、手势识别与手势游戏、双目、灯光与舵机控制等功能。

> 本仓库**只包含源代码、脚本与配置模板**。模型权重、第三方依赖（`dep/`）、ROS 构建产物、运行日志和含密钥的本机运行配置都不在仓库中，请按「依赖与模型」章节自行准备。

## 目录结构

```
launch/                    启动控制、Web 控制台、灯效、systemd
  start.sh                 启动入口（只准备环境并 exec start.py）
  start.py                 控制器：按键状态机 + 各功能进程生命周期（内置 API :8091）
  web/                     Web 后端（:8090）
    app.py                 静态页面 + /api/*，并转发控制器接口
    api.py                 控制器侧的本地控制 API
    config.py              配置默认值（config.json 不存在时使用默认值）
    config.example.json    运行配置模板（API key 留空）
    vlm_models.py          VLM 模型清单与下载地址
    static/index.html      主控制台前端（单文件 HTML，CSS/JS 内联，无构建步骤）
  lamp/                    电源指示灯（WS2812）
  systemd/                 systemd 单元与 drop-in
app/
  ros_ws/src/              ROS 2 功能包
    magicbox/               双目/立体相机相关脚本包
    magicbox_audio_io/      音频输入输出、ASR、TTS、KWS
    magicbox_qwen_llm/      本地/云端 LLM 对话节点
    magicbox_vlm/           视觉问答服务
    magicbox_voice_web/     语音对话可视化页面（:8081）
    magicbox_gesture_interaction/ 手势识别与控制
    magicbox_lighting_control/    灯光控制
    magicbox_servo_control/       舵机控制
    gesture_game_web/       手势小游戏（:8088 / ws :8765）
config/                     小体积文本配置（YOLO workconfig、类别表等）；模型不入库
voice/                      开机提示音
docs/                       报告、界面截图
tests/                      回归测试代码包与合成音频固件（唯一测试入口）
.bench/                     历史性能压测脚本（不属于 tests 回归套件）
```

## 运行环境

- 硬件：RDK X5 + MagicBox 音频板/麦克风/扬声器/相机等外设
- 系统：RDK X5 Ubuntu 22.04
- TROS：`/opt/tros/humble`（ROS 2 Humble 与 Hobot 消息/BPU 组件）
- 编译：`colcon`、CMake、gcc
- Python：3.10（Web 控制台只用标准库，不依赖 Flask）
- 部署路径：默认固定为 `/userdata/magicbox`（代码与 systemd 单元里有多处硬编码）

## 依赖与模型

以下内容**不在仓库内**，需要自行获取；路径与 `launch/web/config.py` 中的默认值保持一致即可。

### 1. llama.cpp（供 `magicbox_qwen_llm` 使用）

```bash
cd /userdata/magicbox
mkdir -p dep
git clone https://github.com/ggml-org/llama.cpp -b b8990 dep/llama.cpp
cd dep/llama.cpp
cmake -B build
cmake --build build --config Release
```

仓库中 `app/ros_ws/src/magicbox_qwen_llm/llama.cpp` 是指向 `dep/llama.cpp` 的相对软链。
（版本以 `app/ros_ws/src/magicbox_qwen_llm/README.md` 为准。）

### 2. sherpa-onnx（ASR/TTS/KWS 相关）

```bash
cd /userdata/magicbox
git clone https://github.com/k2-fsa/sherpa-onnx.git dep/sherpa-onnx
cd dep/sherpa-onnx
mkdir -p build && cd build
cmake -DCMAKE_BUILD_TYPE=Release ..
make -j6
# 按包 README 将编译产物安装到系统库目录（如 /usr/local/lib）
```

TTS / KWS 模型（放入 `dep/sherpa-onnx/`）：

```bash
cd /userdata/magicbox/dep/sherpa-onnx
wget https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/matcha-icefall-zh-baker.tar.bz2
tar xvf matcha-icefall-zh-baker.tar.bz2
wget https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2
tar xf sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2
```

### 3. 语言模型 / 语音识别模型

放入 `config/`：

| 文件 | 说明 |
|---|---|
| `qwen2.5-1.5b-instruct-q5_k_m.gguf` | Qwen2.5-1.5B-Instruct 的 GGUF 量化文件（Q5_K_M，约 1.2 GB），用于本地对话 |
| `sense-voice-small-fp16.gguf` | SenseVoice-small GGUF（约 450 MB），用于 ASR |

参考来源：

- Qwen2.5-1.5B-Instruct-GGUF：<https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF>
- SenseVoiceGGUF：<https://www.modelscope.cn/models/lovemefan/SenseVoiceGGUF>

### 4. VLM 模型

网页「配置 → 功能配置」可从 `hf-mirror.com` 下载到 `dep/vlm/`（可用环境变量 `MAGICBOX_VLM_MIRROR` 换源）。
当前默认模型为 InternVL3-1B：

- 仓库：`D-Robotics/InternVL3-1B-Instruct-GGUF-BPU`
- 视觉塔：`rdkx5/vit_model_int16_VL3_1B_Instruct_X5.bin`
- 语言模型：`qwen2_5_q8_0_InternVL3_1B_Instruct.gguf`

### 5. YOLO 模型

`config/yolo26s_workconfig.json` 指向 `config/yolo26s_detect_bayese_640x640_nv12.bin`（约 11 MB），需从官方模型资源另行获取。
如需其他工作配置，`config/` 下已有 `yolov*.json` 等模板，按需替换 `model_file`。

### 6. 手势游戏依赖

手势游戏使用 TROS 自带模型，部署时在工程根目录的 `config/` 下建立以下软链（若系统中不存在对应文件，请先安装 TROS 的 `hand_lmk_detection` / `mono2d_body_detection` 包）：

```bash
cd /userdata/magicbox
ln -sf /opt/tros/humble/lib/hand_lmk_detection/config/handLMKs.hbm config/handLMKs.hbm
ln -sf /opt/tros/humble/lib/mono2d_body_detection/config/multitask_body_head_face_hand_kps_960x544.hbm \
       config/multitask_body_head_face_hand_kps_960x544.hbm
```

## 编译

```bash
cd /userdata/magicbox/app/ros_ws
source /opt/tros/humble/setup.bash
colcon build
source install/local_setup.bash
```

说明：

- 各功能包的具体编译参数见 `app/ros_ws/src/<包>/README.md`；`qwen_llm` 需要 X5 平台参数时按其 README 加 `-DPLATFORM_X5=ON`。
- 不使用 SPI 灯光时，`audio_io` 可按其 README 加 `--cmake-args -DUSE_LIGHT_CONTROL=OFF`。
- 没有 `dep/` 与模型时编译/运行可能失败，请先完成上一章。

## 启动

### 方式一：手动运行

```bash
cd /userdata/magicbox
source /opt/tros/humble/setup.bash
source app/ros_ws/install/local_setup.bash

# 控制器（按键状态机 + 各功能进程 + 内置 API :8091）
bash launch/start.sh

# 另开一个终端：Web 控制台（:8090）
python3 -u launch/web/app.py
```

浏览器打开 `http://<板卡IP>:8090/`。

### 方式二：systemd（推荐，开机自启）

```bash
cd /userdata/magicbox
sudo cp launch/systemd/magicbox-*.service /etc/systemd/system/
sudo mkdir -p /etc/systemd/system/magicbox-start.service.d
sudo cp launch/systemd/magicbox-start.service.d/gate.conf \
        /etc/systemd/system/magicbox-start.service.d/
sudo systemctl daemon-reload
sudo systemctl enable --now magicbox-cpufreq.service magicbox-start.service magicbox-web.service
```

## 端口

| 端口 | 服务 |
|---|---|
| 8090 | Web 控制台（`launch/web/app.py`，含系统资源监控：CPU / BPU / 内存 / 温度） |
| 8091 | 控制器本地 API（仅 127.0.0.1，`launch/web/api.py`） |
| 8081 | 语音对话可视化页（`magicbox_voice_web`） |
| 8088 | 手势小游戏网页 |
| 8765 | 手势小游戏 WebSocket |

## 配置

- 运行配置为 `launch/web/config.json`，**不入库**（`config.py` 内有默认值；在网页上保存配置时自动生成）。
- 首次使用可从模板开始：

  ```bash
  cp launch/web/config.example.json launch/web/config.json
  ```

- 云端对话/视觉问答的 `api_key` 只在网页上填写或写入本机 `config.json`，不要提交到仓库。
- `config.json` 同时保存按键绑定、语音/视觉后端、YOLO workconfig、音量等本机设置。

## 仓库范围说明

**已忽略、不随仓库分发**：`dep/`、`config/*.gguf`、`config/*.hbm`、`config/*.bin`、`config/*.nv12`、`config/*.jpg`、`app/ros_ws/build|install|log`、`log/`、`audio_test/`、`launch/python-libs/`（未使用的 vendored 库）、`__pycache__/`、`*.bak`、`launch/web/config.json`、`fbank_lfr_cmvn_feature.json`、`performance_*.txt`、`solver.bin`、`launch/web/static/asr_long.wav`。

如果你是从某块已部署的板子上导出这份源码，**请确认 `launch/web/config.json` 中的 API key 已作废/轮换**；本仓库不包含该文件。

## 许可证与第三方组件

- 本项目自身代码的许可证见仓库根目录 `LICENSE`（如有）。
- 第三方组件（llama.cpp、sherpa-onnx、Qwen、SenseVoice、InternVL、TROS 等）及模型权重遵循各自的上游许可证；本仓库不重新分发模型权重，请从官方/上游渠道获取并遵守其许可。

## 已知限制

- 代码与 systemd 单元硬编码了 `/userdata/magicbox` 路径，部署到其他路径需要自行修改。
- 页面与控制器依赖硬件（GPIO、音频、相机、BPU），在非 RDK X5 环境只能做静态开发。
- `launch/web/static/index.html` 是单文件前端，直接编辑即可，不需要构建。

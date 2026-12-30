# tests/asr — MagicBox ASR / TTS / 唤醒回归探针

本目录把原先散落在 `.bench/`、`audio_test/scripts/` 和板端临时目录里的语音测试入口汇总为
可复用的实机探针。它们启动独立的 `audio_io` 进程、使用真实音频设备与本地模型，**不是单元测试**，
不要在开发机或带有生产语音的 ROS 域里运行，也不要并行运行。

| 文件 | 用途 |
|---|---|
| `asr_turns.py` | 多轮 ASR 连续喂入：固定长/短句配对 WAV × 10 对，断言 20 条交替回复 |
| `vtn_audio_regression.py` | 单遍 WAV 自测探针：mock LLM，报告 prompt/ASR phase/崩溃等指标 |
| `vtn_tts_regression.py` | TTS 播报与麦克风交互探针：注入 `/tts_text`，校验合成与 `expect` 门控 |
| `kws_verify.py` | 唤醒词（VTN 流式 KWS）探针：`continuous_wake_mode=True` 喂唤醒词 WAV，检查日志中的唤醒证据 |
| `legacy/guard_logic.cpp` | 旧 `audio_io` 内存闸门重试与 15 s 麦克风零信号告警的纯逻辑桩（无硬件） |

这些脚本只启动一个隔离的 `audio_io` 进程，并用 `/pcm_probe` 这个 mock LLM 节点代替真实 LLM
（`llm_node_name:=/pcm_probe`、`wait_for_llm:=True`）。它们**不会**启动生产控制器、云端 LLM，
不会切换控制器模式，也不会点灯/按键/切摄像头。

## 运行前提

### 1. 独立 ROS 域 + 生产语音空闲

- 必须使用未占用的非零 `ROS_DOMAIN_ID`，并设置 `ROS_LOCALHOST_ONLY=1`。
  四个 Python 脚本启动时会检查这两项，不满足就直接退出。
- 脚本会请求 `http://127.0.0.1:8091/api/state`，只有 `mode == "idle"` 才继续。
  请先确认控制器/Web 在 8091 端口可达，且生产语音空闲（没有驻留的 `audio_io` 正在对话）。
  脚本只读状态，不会替你停止或切换任何服务；若状态不是 idle，先按常规流程处理，不要用测试脚本代替。
- 同一时刻只跑一个探针（两档 `MB_ASR_SELFTEST_SLEEP_MS` 也要串行）。

```bash
cd <product-root>                      # 仓库位于板端产品根目录，即 tests 的上两级
source /opt/tros/humble/setup.bash
source app/ros_ws/install/local_setup.bash
export ROS_DOMAIN_ID=82                # 任意未占用的非零值，请按现场调整
export ROS_LOCALHOST_ONLY=1
export MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/asr   # 可选，这是默认值
mkdir -p "$MAGICBOX_TEST_ARTIFACTS"
curl -fsS --max-time 5 http://127.0.0.1:8091/api/state         # 确认 "mode":"idle"
```

脚本通过 `PRODUCT_ROOT = Path(__file__).resolve().parents[2]` 找到产品根，再把
`<product-root>/launch` 加入 `sys.path` 并 `import start`，用 `start.audio_argv()` 和
`start.audio_env()` 生成 `audio_io` 的命令行与环境。因此：

- 本目录必须位于仓库内的 `tests/asr/`，不能单独拷贝到别处运行。
- `audio_io` 仍从安装目录 `<product-root>/app/ros_ws/install/audio_io/lib/audio_io/audio_io` 启动。
  `launch/start.py` 自身保留的产品根/安装路径逻辑不在本包修改范围内；如果仓库不在设备上的产品根
  原位，需要先由部署方修正 `launch/start.py`，否则它会去找原路径的 install/config。
- 需要 `rclpy`、`std_msgs`（TROS Humble 的 ROS 2 Python 环境）。

### 2. 模型、运行时与配置（均不随仓库分发）

仓库只保存脚本与说明，不含模型、二进制和录音素材。运行前需确认以下内容已在本机就位：

| 依赖 | 期望位置 / 说明 |
|---|---|
| `audio_io` 可执行文件（含 `asr_worker` 等） | `<product-root>/app/ros_ws/install/audio_io/...`，由 `colcon build` 产生，`install/` 被 gitignore |
| ASR 模型 | 由 `launch/web/config.json` 的 `voice.asr_model` 指定；示例为 `<product-root>/config/sense-voice-small-fp16.gguf`（`*.gguf` 不入库） |
| TTS 资源 | 由 `voice.tts_config` 指定；示例为 `<product-root>/dep/sherpa-onnx/matcha-icefall-zh-baker`（`dep/` 不入库），或使用思必驰 TTS SDK |
| 唤醒（KWS）资源 | 由 `voice.kws_config` 指定；示例为 `<product-root>/dep/speech_agent_audio`（不入库） |
| 思必驰 SDK | `/opt/tros/humble/lib/speech_agent_asr`、`/opt/tros/humble/lib/speech_agent_tts`（按 `TROS_DISTRO` 定位），由板端 TROS 包安装，不在仓库内 |
| 板端配置 | `<product-root>/launch/web/config.json`，从同目录的 `config.example.json` 在设备上生成/保存；**可能含云端 API key，绝不提交**。测试脚本只读它来拼 `audio_io` 参数，不打印密钥 |
| 音频素材 | 常用合成语音素材已随本目录的 `fixtures/` 提供：`paired.wav`（5.6s 长句 +1.5s 静音 +1.2s 短句 +1.5s 静音）、`wake-hello-dihua-padded.wav`（“你好地瓜”+2s 静音）、`mix_round.wav`、`silence_6s.wav` 及从中派生它们的 `short/mid/long*.raw/.wav`。也可传入任意 16 kHz mono WAV。`fixtures/README.md` 有来源与 sha256。 |

WAV 约定为 16 kHz、单声道、signed 16-bit little-endian（`s16le`）。
脚本固定了 `MB_ASR_SELFTEST_FRAME=640`、`MB_STRESS_MUTE_MIC=1` 和 `speaker_volume:=0`，
但**仍然会打开音频设备**；`vtn_tts_regression.py` 虽然音量为 0，仍会走 ALSA 播放与 TTS 合成路径。
这些自测开关（`MB_ASR_SELFTEST_*`、`MB_ASR_DEBUG`、`MB_STRESS_DIR`）是仓库里已有的测试门控，默认关闭。

### 3. 产物目录

所有日志与运行期 dump 都写到 `MAGICBOX_TEST_ARTIFACTS`（默认 `/userdata/magicbox-tests/asr`），
不会写进仓库。脚本会创建该目录。日志文件名与环境变量覆盖：

| 脚本 | 默认日志 | 覆盖用环境变量 |
|---|---|---|
| `asr_turns.py` | `<artifacts>/asr_turns.log` | `VTN_REGRESSION_LOG` |
| `vtn_audio_regression.py` | `<artifacts>/vtn_audio_regression.log` | `VTN_REGRESSION_LOG` |
| `kws_verify.py` | `<artifacts>/kws_verify.log` | `VTN_REGRESSION_LOG` |
| `vtn_tts_regression.py` | `<artifacts>/vtn_tts_regression.log` | `VTN_TTS_LOG` |

脚本把 `start.audio_env()` 使用的 `MB_STRESS_DIR` 也指向产物目录；当配置的
`asr_engine` 为 `speech_agent` 时，`start.audio_env()` 会在 `<artifacts>/runs/<MB_STRESS_RUN 或 latest>/dump/feed.raw`
下创建喂入 PCM 的 dump。每个脚本还会把汇总以 `RESULT_JSON=...` 打到标准输出。

## 各脚本运行命令

### `asr_turns.py`（多轮 ASR 回归）

输入必须是脚本期望的固定配对 WAV：`5.6 s 长句 + 1.5 s 静音 + 1.2 s 短句 + 1.5 s 静音`
（16 kHz mono s16le）。脚本设置 `MB_ASR_SELFTEST_REPEAT=10`，audio_io 会把这一对重复 10 遍；
mock LLM 对每条 `/prompt_text` 回 `end`。期望 20 条 prompt，长句含“介绍”和“感兴趣”，短句只含“介绍”，
按长/短交替。可选第二个参数为 `wake_required`（`0`/`1`，默认 `0`）。
`MB_ASR_SELFTEST_SLEEP_MS` 由外部环境传入，历史回归用 `40`（正常速度）和 `20`（两倍速）两档，串行执行：

```bash
# 用原始素材现场拼出配对 WAV（示例；素材路径按实际位置调整）
python3 -B - "$MAGICBOX_TEST_ARTIFACTS/pair.wav" <<'PY'
import pathlib, sys, wave
with wave.open(sys.argv[1], 'wb') as w:
    w.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
    for name, n in [('long_5.6s', 179200), ('short_1.2s', 38400)]:
        b = pathlib.Path('tests/asr/fixtures', name + '.raw').read_bytes()
        if len(b) != n:
            raise ValueError('核对原始素材: ' + name)
        w.writeframes(b + bytes(48000))   # 每段后接 1.5 s 数字静音
PY

for ms in 40 20; do
  MB_ASR_SELFTEST_SLEEP_MS=$ms \
  VTN_REGRESSION_LOG="$MAGICBOX_TEST_ARTIFACTS/asr_turns-$ms.log" \
    python3 -B tests/asr/asr_turns.py "$MAGICBOX_TEST_ARTIFACTS/pair.wav" 0
done
```

退出码 0 的条件：`audio_io` 退出 0、10/10 遍自测喂完、恰好 20 条期望的交替 prompt，
且日志中没有 `NOFINAL`、`FINALTIMEOUT`、`AUDIO CRASH`、`session already active`、`落后实时`。
换用别的素材或不同的句子会破坏这个断言；请对照 `RESULT_JSON` 和完整日志逐条核对尾词、
重复、错序、丢句与 VAD 记录。

### `vtn_audio_regression.py`（单遍音频自测探针）

```bash
python3 -B tests/asr/vtn_audio_regression.py tests/asr/fixtures/mix_round.wav 0
# 或指定任意 16 kHz mono WAV；第二个参数 1 表示要求唤醒（continuous_wake_mode=True）
python3 -B tests/asr/vtn_audio_regression.py /path/to/phrase.wav 1
```

使用 `MB_ASR_SELFTEST_WAV` 喂入一遍（默认 1/1 遍），启动 mock LLM，麦克风静音、音量为 0。
它是**探针**：退出码直接取 `audio_io` 的退出码，不自行断言转写内容；请看 `RESULT_JSON` 中的
`prompts`、`asr_ready`、`session_count`、`asr_phases`、`crash`、`nofinal` 等字段和完整日志。

### `vtn_tts_regression.py`（TTS/播放交互探针）

用法：`<wav> <tts_text> <expect:prompt|none>`。脚本等待日志出现 `asr_ready -> true` 后等 3 s，
再向 `/tts_text` 发 `<tts_text>` 和 `end`；`continuous_wake_mode` 固定为 `False`。

```bash
python3 -B tests/asr/vtn_tts_regression.py tests/asr/fixtures/mix_round.wav "测试播报" prompt
python3 -B tests/asr/vtn_tts_regression.py tests/asr/fixtures/mix_round.wav "测试播报" none
```

判定：`audio_io` 退出 0、日志出现 `tts synthesized`，并且 prompt 是否非空与 `expect` 一致
（`prompt` 要求至少一条 prompt，`none` 要求没有 prompt）。`RESULT_JSON` 另外给出
`ignore_while_playing`、`ignore_post_playback_echo`、`mic_recovered`、`nofinal` 等计数/标志。
`expect` 的选择要与 WAV 内容和“播放期间/结束后注入”的时序实验对应，不要随意改成 `none`。
音量为 0 只验证播放门控逻辑，不代表真实扬声器声学回声测试。

### `kws_verify.py`（唤醒词探针）

```bash
python3 -B tests/asr/kws_verify.py tests/asr/fixtures/wake-hello-dihua-padded.wav
```

`continuous_wake_mode` 固定为 `True`，其余同 audio_io 隔离探针。WAV 必须包含当前
`kws_config`（`dep/speech_agent_audio`）所配置的唤醒词；历史回归用过的示例是“你好地瓜”，
本目录的 `fixtures/wake-hello-dihua-padded.wav` 是历史 TTS 合成的“你好地瓜”+2 s 尾部静音（16 kHz mono s16le），也可自行准备同格式素材。脚本判定 `audio_io` 退出 0、
1/1 遍喂完、`asr_ready -> true`、无 `AUDIO CRASH`/`NOFINAL`/`FINALTIMEOUT`，并且日志出现
SDK 唤醒证据（`V3_WAKE_PARSER: wake_info[n]` 或 `got first prewake`）。`RESULT_JSON` 的
`keywords` 是日志中 `keyword="..."` 的去重结果，`kws_enabled` 记录是否看到
`[KWS] VTN 流式关键词已启用`。如果 SDK 升级改了日志措辞，需要同步更新脚本顶部的匹配规则。
唤醒词 WAV 之外的内容/唤醒后对话流程不在本探针断言范围内；`prompts` 可能为空。

### `legacy/guard_logic.cpp`（旧逻辑桩，无硬件）

这是历史 `audio_io` 中“ASR 内存闸门（`MB_ASR_GUARD_RETRIES`，默认 6、范围 1..60）重试”和
“开麦连续 15 s 零电平告警（15 s 冷却、有信号后重置）”逻辑的独立 C++ 桩，用假的毫秒时钟和假的
`available` 内存值驱动断言。纯 CPU、不打开音频设备，不属于生产构建，也不会被 pytest 收集：

```bash
mkdir -p "$MAGICBOX_TEST_ARTIFACTS/legacy"
g++ -std=c++17 -O0 -pthread tests/asr/legacy/guard_logic.cpp \
    -o "$MAGICBOX_TEST_ARTIFACTS/legacy/guard_logic"
"$MAGICBOX_TEST_ARTIFACTS/legacy/guard_logic"
```

正常输出三行 `guard ... PASS` 加一行 `silence 14999/15000ms, reset, rearm PASS`。

## 边界与本次未验证项

- 这是一组**实机**探针：依赖 RDK X5 的真实音频设备、已构建的 `audio_io`、板端 ASR/TTS/KWS 模型与
  SDK 许可证、有效的 `launch/web/config.json` 以及匹配的 WAV 素材。仓库整理阶段只做了 Python
  语法编译检查；**没有**在这些脚本上运行真实音频、语音模式或控制器切换。
- 脚本不验证真实云端 LLM 延迟、现场麦克风拾音质量、真实扬声器声学回声、按键、灯效与唤醒后的灯效，
  也不等同于生产控制器/30 轮切换/长时间稳定性测试。
- `asr_turns.py` 的 20 条交替断言只对固定配对素材（及其中文句子）成立；换素材要同时改断言。
- `kws_verify.py` 的判定依赖当前思必驰/audio_io 日志中的唤醒标记；引擎版本不同可能需调整。

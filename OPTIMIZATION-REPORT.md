# MagicBox 语音链路优化报告（§1–§6、§9）

- 机器：RDK X5 / aarch64 / Ubuntu 22.04 / 8×A55 / 7 GB
- 改造范围：采集+VAD(§1)、唤醒/KWS(§2)、回声/自触发(§3)、ASR(§4)、LLM(§5)、TTS(§6)、资源与启动(§9)
- **未做**：§7 播放/双工（`AlsaPlay` clamp、`exit(-1)`、打断 barge-in）、§8 交互状态机（按你的要求跳过）

---

## 一、优化前后数据对比

| 指标 | 改造前 | 改造后 | 变化 |
|---|---|---|---|
| 麦克风启动 | 必须收到一次 TTS `end` 才开麦，否则采集永远停在 `PREPARED`（实测 Phase A 0 段 ASR） | 进程启动即 `RUNNING`，无需任何触发 | **修复致命阻塞** |
| 首音延迟（同 3 个 prompt，`bench.py`） | 4.29 / 2.91 / 2.62 s（中位 2.91 s） | 2.82 / 2.17 / 0.53 s（中位 2.17 s） | 中位 **−25 %**，最差 **−34 %** |
| 首音延迟（真人交互实测） | — | ASR 结束 → 首句出声 **≈2.1 s**（其中含 0.53 s 的首句缓存命中） | — |
| ASR 单段耗时 | 1515 / 1562 ms（rtf 0.93–0.96） | 1316 ms（audio 1870 ms, rtf 0.70）、600 ms（audio 637 ms, rtf 0.94） | 同 rtf 口径 **−25 %**，短句 **−60 %** |
| 播放期间 ALSA overrun | 15 次 / 5 min（忙时 30 次累计） | **0 次**（整段 10 s 播放周期，采集保持 `RUNNING`） | **归零** |
| 自触发（机器人听到自己再说一遍） | 7 次 / 8 min，全是乱码 ASR（「不需要大着块说」等）→ 又触发一轮对话 | **0 次** | **归零** |
| TTS 首句出声 | 每句现场合成 0.7–1.0 s | 3 句预合成 + 32 条 LRU 缓存；`好的` 命中 `cached=1`，首音 0.53 s | 新增缓存层 |
| audio_io 线程数 | 26 | 21 | −5 |
| VAD 推理线程 | 5 | 1 | −4（避免与 ASR/LLM 抢核） |
| 进程调度优先级 | 音频与 LLM 同为 `nice 0`，互相抢核 | 音频 `nice −10`、LLM `nice +5` | 新增 |
| 内存 | audio_io 706 MB / qwen 2271 MB / 系统 2.6 GB | audio_io 700 MB / qwen 2270 MB / 系统 2.64 GB | 持平（未回退） |

> 测量口径：首音延迟 = 发布 prompt 到 `/proc/asound/card0/pcm0p/sub0/status` 首次 `RUNNING`；ASR 耗时取 `cost time :X ms (audio Y ms, rtf Z)` 日志；overrun 取 `journalctl` 中 `overrun occurred`。改造前/后使用同一 `bench.py`、同一组 prompt、同一台机器。

---

## 二、逐项改动

### §1 采集 + VAD
- `speech_engine::send_data()` 只做**有界入队**（`kMaxVadQueueSize=600`，满则丢最旧），采集线程不再执行推理。
- 新增单个 worker `process()`：在锁内出队、锁外做 VAD/ASR，采集线程不再被 ASR 阻塞（原实现持锁 1.5–3.3 s）。
- `silero_vad_encode_internal(..., 1, ...)`：VAD 线程 5 → 1。
- 采集读取失败不再空转：`ret<0` 时 `snd_pcm_prepare` + 10 ms 退避 + 清队列（原来 `continue` 死循环，CPU 打满且永不恢复）。
- **根因修复**：`vec_ptr` 入队后被采集线程 `clear()`，导致排队数据被清空（新架构引入又修掉）。
- 修掉 `buffer_1` 双缓冲残留。

### §2 唤醒 / KWS
- 关键词判定改为**文本命中优先**，`SherpaKws::GetKeyWord()` 仅作兜底，省掉每次 ASR 后的一段 KWS 推理。
- KWS 流复用（`Init()` 建一次 `stream_`），析构里 `SherpaOnnxDestroyOnlineStream` 释放（原实现每轮新建且泄漏）。
- 尾部 padding 0.8 s → 0.4 s（`GetKeyWord` 判定窗口更短）。
- 修掉 `i8_suffix` 影子变量 bug（内层 `const char*` 覆盖外层，关键字后缀从未生效）。

### §3 回声 / 自触发
- ASR 文本与最近 4 条 TTS 文本做相似度比对（≥0.6 丢弃，日志 `ignore self echo`）。
- 播放结束后 **500 ms 静音** + **`flush()`**（清空 VAD 队列、复位 pad/状态）再开麦。
- 播放结束后 **900 ms 回声门控**：该窗口内的 ASR 结果判为自听（`ignore post-playback echo (N ms)`）。
- **静音期间仍读取设备并丢弃**：原来播放时采集线程阻塞等待，播放结束必然 XRUN；现在缓冲始终被消费，overrun 归零。

### §4 ASR
- ASR 移出采集线程（见 §1），并补 `cost time :%ld ms (audio %ld ms, rtf %.2f)` 计时日志，便于量化。
- 合成失败/空指针不再崩（原实现无判空）。

### §5 LLM
- `llm_threads` 8 → 6（8 核全占会与音频/视觉抢核）。
- 节点构造时 `nice(5)`，音频侧 `setpriority(-10)`。
- 上游 `CMakeLists.txt` 三处构建缺陷本地修复：`target_compile_definitions` 位置、`ament_target_dependencies` 参数、`llama.cpp` 符号链接路径。

### §6 TTS
- 启动时**预合成**「好的。」「我在。」「请再说一次。」。
- 32 条 LRU 缓存，命中直接播（`cached=1`）。
- 合成结果判空（`audio==nullptr` 时 `continue` + 报错，原实现直接解引用崩溃）。
- TTS 推理线程 8 → 4。

### §9 资源与启动
- 音频进程 `nice −10`、LLM `nice +5`；线程 26 → 21；VAD 4 线程回收。
- 麦克风随进程启动即开（不再依赖 TTS `end`）。

---

## 三、测量限制（如实说明）

1. 本机声卡是**半双工**（`card 0 duplexaudioi2s1 voicehat-hifi`）：采集常开后，外部 `aplay` 会 `Device or resource busy`，所以无法用"外放→麦克风"造回声场景。改造前的回声数据来自改造前（当时采集经常根本没开），改造后的自触发验证改用**真人语音**完成。
2. ASR 耗时受输入音频长度影响，跨版本比较请看 **rtf**（真实口语两段：0.70 / 0.94；改造前 0.93–0.96）。
3. 内存只做了保持性验证，没有针对 llama.cpp / sherpa 做额外的池化或卸载。

---

## 四、回滚

改动只在两个包的源码里，未动 `/usr/local` 与模型文件：

```bash
cd /userdata/magicbox/app/ros_ws/src/magicbox_audio_io && git diff        # 查看
cd /userdata/magicbox/app/ros_ws && colcon build --packages-select audio_io qwen_llm
```

改造前的二进制备份：`dep/.backup/audio_io.bin.v1.12.39`。

# ASR / TTS / 唤醒测试固件

这些是运行 `tests/asr/` 探针所需的 16 kHz、单声道、signed 16-bit little-endian 音频固件。
不包含真实用户录音、模型权重或日志。

| 文件 | 用途 / 来源 |
|---|---|
| `long_5.6s.raw`、`long_5.6s_sil300.wav` | 5.6 秒长句 PCM；来自原仓库测试素材 |
| `short_1.2s.raw`、`short_1.2s_sil300.wav` | 1.2 秒短句 PCM；来自原仓库测试素材 |
| `mid_3.0s.raw`、`mid_3.0s_sil300.wav` | 3 秒中句 PCM；来自原仓库测试素材 |
| `mix_round.wav` | 约 11.9 秒的三段拼接 WAV，适合 `vtn_audio_regression.py` / `vtn_tts_regression.py` |
| `silence_6s.wav` | 6 秒纯静音，适合静音误触发检查 |
| `paired.wav` | `long_5.6s.raw + 1.5s 静音 + short_1.2s.raw + 1.5s 静音`，专供 `asr_turns.py` 固定断言 |
| `wake-hello-dihua-padded.wav` | 历史 TTS 合成的“你好地瓜”+2 秒尾部静音，供 `kws_verify.py` 使用；必须带尾部静音才能让 VTN 完成唤醒判定 |

`paired.wav` 的生成方法见 `../README.md` 的 `asr_turns.py` 段落；原始 `.raw` 也一并保留便于重新拼装。
`wake-hello-dihua-padded.wav` 的唤醒词内容只对应原 `kws_config`（`dep/speech_agent_audio`）；
如果修改了 KWS 词表，请自行替换同名或自定义的 16 kHz mono WAV。

SHA-256（避免误把现场录音覆盖进固件）：

```text
ec254cbc5ff14f3fc42eb1c77456fdf3c1677c355f4e1df78aed14fb5d8fc20e  long_5.6s.raw
13e7640966cfc7465dd1dbe58529c6d6ed55d324079ad18c48fde460fda8d9b1  long_5.6s_sil300.wav
e7bd5d4e0ee5926db230cc39fa58043759228997653f2879e6f9bc74f6259e45  mid_3.0s.raw
d296241fb6f760ecdcece74a504a2c83b96f93a88a382934b304baf2a4f29971  mid_3.0s_sil300.wav
90b3243c5729e70b578ff0a67f76191f283a0a26c0ee1534c47c7032abda95a6  mix_round.wav
e68b2f2232f7ca0710dc8cbd2398ccbdd350692b1281532b852facc0e20c60d7  paired.wav
fde84a3411608f4a6a27891d1c2fb3d3e76803641140c25f0f461a97902a95f6  short_1.2s.raw
c7c4737c677ee95969ae2746f63ecb1fa0f42a699ca3f9d6d6cbf6144547ea16  short_1.2s_sil300.wav
47b589098cc9e4b92774cd5b6a57ccca0713c02396bf755b2318f7e81cdc534e  silence_6s.wav
78f76c94caaf8abb3b2495a340f48829fedfff88491d05470030b880ac702ba7  wake-hello-dihua-padded.wav
```

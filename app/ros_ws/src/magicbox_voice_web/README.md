# magicbox_voice_web

语音对话可视化页面：把 **ASR 识别到的内容** 和 **LLM 的回复** 实时显示在浏览器里。

纯 Python 标准库实现 HTTP 服务（不依赖 Flask），只用 `rclpy` 订阅话题。

## 话题来源

| 方向 | 话题 | 类型 | 发布者 |
|---|---|---|---|
| 订阅 | `/prompt_text` | `std_msgs/String` | `audio_io`（ASR 结果） |
| 订阅 | `/tts_text` | `std_msgs/String` | `qwen_llm`（回复分句，`end` 表示一轮结束） |

一轮对话 = 一条 ASR 文本 + 其后到 `end` 之前的所有回复分句。
`/tts_text` 先到而没有对应 ASR 的消息，按"机器人主动说话"单独成一条。

## 编译

```bash
cd /userdata/magicbox/app/ros_ws
source /opt/tros/humble/setup.bash
colcon build --packages-select magicbox_voice_web
source install/local_setup.bash
```

## 运行

```bash
# 注意：audio_io / qwen_llm 用的是 cyclonedds，这里必须对齐，否则收不到消息
RMW_IMPLEMENTATION=rmw_cyclonedds_cpp \
  ros2 run magicbox_voice_web voice_web_node --ros-args -p port:=8081
```

或：

```bash
RMW_IMPLEMENTATION=rmw_cyclonedds_cpp ros2 launch magicbox_voice_web voice_web.launch.py
```

然后浏览器打开 **http://<板卡IP>:8081/**。

`start.sh` 已经接入：`magicbox-start.service` 启动时会自动拉起该节点（包未编译时自动跳过）。

## 本地 / 云端大模型

语音对话的大模型有两种实现，**订阅同一个 `/prompt_text`、发布同一个 `/tts_text`**，
所以 audio_io、TTS、可视化页面、按键流程完全不用区分：

| 实现 | 节点 | 说明 |
|---|---|---|
| 本地 | `qwen_llm`（`magicbox_qwen_llm`） | llama.cpp 在板子上跑 gguf |
| 云端 | `voice_cloud_node`（本包） | 调 OpenAI 兼容的 `/v1/chat/completions` |

切换方式：`launch/web/config.json` 的 `voice.backend` 改成 `local` / `cloud`
（网页「配置 → 功能配置 → 语音对话」里改，有「保存并重启语音功能」按钮）。
改完要**重启一次语音功能**——本地/云端是两个不同的进程，控制器只在启动时选一个。

云端相关配置（同一个 config.json）：

```json
"voice": {
  "backend": "cloud",
  "cloud": {"base_url": "https://api.openai.com/v1", "api_key": "sk-...",
            "model": "gpt-4o-mini", "timeout": 60, "max_tokens": 1024},
  "history_turns": 3,
  "system_prompt": ""
}
```

- 只把 **ASR 识别出来的文字** 发到云端，音频不出板子。
- `history_turns` 是带几轮上下文（0 = 每次都是新话题）。
- `system_prompt` 留空用内置默认：短句、口语、适合朗读。
- 推理型模型（如 `deepseek-flash`）会先写思考再写正文，`max_tokens` 给小了会只有思考内容，
  节点会自动加大预算重试（最多 4096）。
- 云端节点同样会在第一句时发 `cute_words` + `end`（和本地节点一致），收到 `audio_status`
  服务后才开始答话。

单独调试云端节点：

```bash
cd /userdata/magicbox/app/ros_ws
source /opt/tros/humble/setup.bash
RMW_IMPLEMENTATION=rmw_cyclonedds_cpp \
  ros2 run magicbox_voice_web voice_cloud_node \
  --ros-args -p config_path:=/userdata/magicbox/launch/web/config.json \
  -p wait_for_audio:=false
# 另开一个终端发一句话，看它往 /tts_text 发什么
RMW_IMPLEMENTATION=rmw_cyclonedds_cpp \
  ros2 topic pub --once /prompt_text std_msgs/String "{data: 你好}"
```

## 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `port` | `8081` | HTTP 端口（`voice_web_node`） |
| `bind` | `0.0.0.0` | 监听地址（`127.0.0.1` 可限制为仅本机） |
| `asr_topic` | `/prompt_text` | ASR 话题 |
| `reply_topic` | `/tts_text` | LLM 回复话题 |
| `max_turns` | `100` | 页面保留的历史轮数 |

`voice_cloud_node` 的参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `asr_topic` / `reply_topic` | `/prompt_text` / `/tts_text` | 和本地节点一致 |
| `config_path` | `/userdata/magicbox/launch/web/config.json` | 读 `voice.cloud` / `system_prompt` |
| `cute_words` | 空 | 第一句的应答（与本地节点一致） |
| `wait_for_audio` | `true` | 先等 audio_io 的 `audio_status` 服务 |

## HTTP 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 对话页面 |
| GET | `/api/state` | 当前全部对话 JSON（页面每 400 ms 轮询） |
| POST | `/api/clear` | 清空页面上的对话记录 |
| GET | `/api/volume` | 扬声器音量，返回 `{"ok": true, "volume": 70}` |
| POST | `/api/volume` | 改扬声器音量，body `{"volume": 0~100}` |
| GET | `/api/tts` | 声音设置：`voice` / `speed` / `pitch` / `engine` / `voices[]` |
| POST | `/api/tts` | 改声音设置（只传要改的字段），**下一句话就生效**，不用重启语音功能 |

节点还会把音量发到 `/speaker_volume`（`std_msgs/msg/Int32`），`audio_io` 订阅它做软件增益。
| GET | `/healthz` | 健康检查，返回 `ok` |

`/api/state` 返回示例：

```json
{
  "version": 11,
  "open": false,
  "turns": [
    {"id": 1, "asr": "你好地瓜今天天气怎么样",
     "reply": "今天天气晴朗适宜户外活动。", "done": true, "ts": "20:35:32"}
  ]
}
```

`version` 每次内容变化自增，页面据此判断是否需要重绘。

## 就绪提示音

`voice_web_node` 起来后会等 `audio_io` 的 `audio_status` 服务（它在 audio_io Init 末尾才创建，
大约 20 秒），服务一出现就往 `/tts_text` 发一句 `config.json` 里的 `voice.cute_words`
（默认「你好，请问有什么可以帮你的吗？」）再发两个 `end`。听到这句话就说明可以说话了。

**本地后端不说**：qwen 节点模型加载完自己会先说这句（日志里 `LLM: 你好，请问…`），
这里再说一遍就重复了；**云端后端由这里代劳**（云端节点不主动开口）。
两种后端听到的是同一句（都取 `voice.cute_words`），只是说的人不同。

不想要就传 `-p greeting_enabled:=false`，或者把 `cute_words` 清空；
想强制由本节点说，传 `-p greeting:=你好…` 即可（显式指定就不看后端了）。

| 参数 | 默认 | 说明 |
|---|---|---|
| `greeting_enabled` | `true` | 是否说就绪提示音 |
| `greeting` | 空 | 自定义提示语，留空则用 `config.json` 的 `voice.cute_words` |

## 页面说明

- 右侧蓝色气泡 = 你说话被识别出的文字；左侧绿色气泡 = 地瓜的回答。
- 回答还在生成时，气泡末尾有光标闪烁，顶部状态点变黄显示「对话中」。
- 顶部「清空」只清页面服务端的缓存，不影响对话本身。
- 顶部喇叭 + 滑块是**扬声器音量**（0~100，点喇叭图标在静音和上次音量之间切换）。
- 标题下面那条是**声音条**：音色（叶子/依菲/小媛/凌飞尘，中英文都用它）/ 语速 / 音调，
  改完下一句话就生效（不用重启）。它把 `voice=…;speed=…;pitch=…;auto_lang=0`
  发到 `/tts_config`（`std_msgs/String`），`audio_io` 收到就更新——思必驰的
  `sa_tts_params`（vcn/speed/pitch）本来就是每次合成逐次传的，所以能实时改。
  值同样存进 `config.json` 的 `voice.tts_*`，重启后还在；引擎是 matcha 时这条会变灰，
  因为内置 matcha 只有一种音色。
  板子的扬声器挂在 voicehat 的简单功放上，`amixer -c 0` 里一个控件都没有，所以音量是
  `audio_io` 里的软件增益：节点把 `/api/volume` 的值发到 `/speaker_volume`（`std_msgs/Int32`），
  播放线程每送一块 PCM 都重读一次，**正在说话时拖动也立刻生效**。
  值存在 `config.json` 的 `voice.speaker_volume`，重启后仍然生效；节点每 3 秒重发一次，
  保证 `audio_io` 后启动时也能拿到用户设置的值。
- 断线时右上角变红显示「连接断开」，恢复后自动继续（无需刷新）。

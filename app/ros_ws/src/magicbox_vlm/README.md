# magicbox_vlm（视觉问答 / 对话，模型可切换）

MagicBox 的第 6 个功能：点「视觉问答」卡片后，「效果展示」页会打开一个对话页
（左边是相机实时画面，右边是对话框），可以连着问多个关于画面的问题。

## 组成

```
mipi_cam(shared_mem, 960x544) -> /hbmem_img
        └─ hobot_codec(jpeg)   -> /image(CompressedImage)
             └─ vlm_chat_server  --+-- 8092 端口的对话网页（相机预览 + 问答）
                                   └-- 常驻 hobot_llamacpp(feed_type=1, pre_infer=1)
                                        （启动失败时回退到每问一个 feed_type=0 进程）
```

## 对话是怎么实现的

`hobot_llamacpp` 这版节点有两种喂图方式：

- 常驻：`feed_type=1`，订阅图像和问题两个话题，进程只加载一次。
  - `pre_infer=1` 时，收到图片只做视觉编码，等 `/vlm_prompt` 再回答；
  - `pre_infer=0` 时，收到图片会先用默认提示词自动答一次，不适合多轮问答，
    会出现「这一问拿到的其实是上一问/默认问题的回答」。
- 回退：`feed_type=0`，一进程一图一答，图片和问题在启动时固定。

`vlm_chat_server` 默认使用常驻引擎；引擎进程起不来、加载超时或运行中退出时，
自动回退到 `feed_type=0` 的每问一进程路径。

提问是**异步**的：`POST /ask` 立刻返回轮次 id，网页每 0.9 秒轮询 `/state`，
`pending`（正在看图思考…N 秒）→ `done`/`error`，所以不用刷新页面。

1. 网页 `POST /ask {"q": "问题"}` → `{"ok": true, "id": 7}`
2. 服务取相机最新一帧，连问题一起存成一个 turn（图片留在内存里，`/shot/<id>.jpg` 可看图）
3. 后台线程把这一帧发到引擎图像话题，留 0.2 s 让话题投递完成，再发 `/vlm_prompt`；
   `run_hobot_llamacpp` 做增量 UTF-8 解码（一个汉字可能被拆成两次 write），
   用 `__VLM_DONE__` 标记这一轮结束
4. 服务收集回答、把 turn 标成 done，同时把「问/答」写进控制台日志
5. 网页把这一轮的**图片 + 问题 + 回答（含用时）**显示在对话气泡里（内存保留最近 40 轮）

常驻引擎只在启动时加载一次模型；每问主要是视觉编码 + 生成，X5 上约 20~25 秒。
回退路径每问都要重新加载模型，约 15~40 秒。

### 相机预览为什么用 MJPEG

最早网页是每 1.2 秒重新拉一张 `frame.jpg`，等于 **0.8 fps**，看起来就是一顿一顿的。
现在改成 `/stream.mjpg`（`multipart/x-mixed-replace`）长连接推送：

- 服务端收到 `/image` 就唤醒推送线程，最多 **15 fps**，有多个观看者时共享同一张编码结果；
- 推的是 **480×272、质量 72** 的预览图（约 17 KB/帧，~190 KB/s），
  用 `cv2.IMREAD_REDUCED_COLOR_2` 半解码，单帧约 7 ms，比全解码再缩放（22 ms）省一半 CPU；
- 相机原分辨率那一帧仍然保留在内存里，**提问时送给模型的还是 960×544 原图**，预览图只用于显示；
- 浏览器不支持 MJPEG 时，网页会自动退回 `/frame.jpg` 轮询。

### 预设提问 / 系统提示词

「配置 → 功能配置」里有两块可编辑内容，存在 `config.json` 的 `vlm.presets` /
`vlm.system_prompt`，**改完不用重启**：

- **预设提问**：在「配置 → 功能配置 → 视觉问答 → 提问预设」里一行一条地加（点「＋ 追加一条」，每条可单独删，最多 8 条），对话页把它渲染成快捷按钮，点一下直接问；
  对话页每 0.9 秒轮询 `/state`，里面有 `presets`，所以改完几秒内按钮自己就换了；
- **系统提示词**：喂给模型的人设/指令，本地推理时作为 `system_prompt` 传给
  `hobot_llamacpp`，云端推理时作为 `messages[0]` 的 system 消息；留空回落到
  启动参数里的默认值。

### 本地 / 云端

`vlm.backend` 在卡片启动时确定。切换本地/云端后点「保存并重启视觉问答」；云端参数和预设可在运行中更新。本地常驻引擎启动失败或加载超过 45 秒时，服务等待首帧后以单次推理模式就绪。常驻推理超时后，下一问改用单次推理。

- `local`：板子上跑上面那套；
- `cloud`：把这一帧 base64 塞进 OpenAI 兼容的 `/chat/completions` 请求
  （OpenAI、DeepSeek、通义、智谱、Ollama、vLLM 都行），一般 1~5 秒出答案。
  配置项在 `vlm.cloud`：`base_url` / `api_key` / `model` / `timeout` / `max_tokens`，
  网页「配置 → 功能配置 → 识别方式」里有表单和「测试连接」。

  推理型模型（`deepseek-flash`、`qwen3` 思考模式这类）会先输出 `reasoning_content`
  再写正文，`max_tokens` 给小了会出现「正文被截断」甚至「只有思考、正文为空」。
  所以遇到 `finish_reason=length` 或正文为空但有 reasoning 时，服务会自动把预算
  翻倍重试（128→256→512… 封顶 8192），仍不完整才在气泡里标「⚠ 回答达到长度上限」。
  默认 `max_tokens=4096`。

### 多轮上下文（可选）

`vlm_history_turns`（默认 0）> 0 时，会把最近 N 轮问答拼进 prompt 一起送进去。
早期 500M 模型实测经常直接复述上一轮答案；当前 1B 模型仍建议按需开启：

```bash
ros2 launch magicbox_vlm magicbox_vlm.launch.py vlm_history_turns:=2
```

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 对话网页 |
| GET | `/frame.jpg` | 最新一帧（原分辨率，预览流的兜底方案） |
| GET | `/stream.mjpg` | 相机预览流（MJPEG，480 宽 / 约 10~15 fps） |
| GET | `/state` | `{ready, busy, backend, model_label, turns[]}`（turns 含 status/答案/用时） |
| GET | `/shot/<id>.jpg` | 第 id 轮提问时用的那一帧 |
| POST | `/ask` | `{"q": "问题"}` → `{"ok": true, "id": 7}`（异步，去 `/state` 取结果） |
| POST | `/cloud-test` | `{"cloud": {...}}` → `{"ok": true, "reply": "..."}`，测云端连通 |
| POST | `/reset` | 清空对话 |

## 模型文件

模型清单在 `launch/web/vlm_models.py`，网页「配置 → 功能配置」里可以
**下载 / 删除 / 切换**，选中的 id 存在 `launch/web/config.json` 的 `vlm.model`。
文件按模型分目录：`/userdata/magicbox/dep/vlm/<id>/`（可用 `MAGICBOX_VLM_DIR` 覆盖根目录）。

| id | 模型 | model_type | 大小 | 实测（X5，ION 扩到 1 GB 后） |
| --- | --- | --- | --- | --- |
| `internvl3-1b` | InternVL3-1B (Q8)（唯一保留） | 0 | 1084 MB | 可用，~22~26 s，中文回答准确 |

> 已下线的两个型号（`LEGACY_IDS` 会把旧配置自动落到 `internvl3-1b`）：
>
> - **SmolVLM2-500M / 256M**：只支持英文，系统提示词写「用简体中文回答」也不听，
>   中文提问照样输出英文（256M 还经常幻觉）。`model_type=1` 那条链路代码保留着，
>   以后要再挂英文型号不用重写。
> - **InternVL2.5-1B (Q4)**：同一套代码下它的 vit 输出正常、896 维与 Qwen2.5-0.5B
>   对得上，但 vit+Q4 语言塔这一对的视觉对齐很差——同一张图时而描述正确、时而答
>   「我看不到图像 / 你正在浏览一个中文网站」。交叉换件（VL3 的 vit 配 2.5 的 gguf、
>   2.5 的 vit 配 VL3 的 gguf）都正常，说明是那对权重本身的问题。

`model_type` 是 `hobot_llamacpp` 的模型结构：`1` = SmolVLM（SigLIP 视觉塔），
`0` = InternVL（InternViT 视觉塔）。InternVL 的视觉塔 400+ MB，加载时要把模型整个
搬进 BPU 能访问的 ION 堆。X5 默认 ION 只有 320 MB，会报
`hbrtErrorBPUMemAllocFail` / `Load model ... fail, ret: -6000007`；
把 ION 扩到 1 GB 后实测可跑（InternVL3-1B 一轮约 22~26 s）。

`vlm_models.py` 里的 `needs_ion_mb`（InternVL3 800）就是给这种情况
做前置提示的：ION 不够时页面标「本机不支持」，文件仍然能下载，选中会二次确认，
提问时 `/ask` 直接返回「BPU 内存装不下（ION 堆只有 N MB）」，不会静默卡住。

InternVL 的启动日志和 SmolVLM 不一样（没有 `Inserting image embedding` 标记，
还会把参数表、DNN/HBRT 版本号全打一遍），`run_hobot_llamacpp` 里加了对应的噪声过滤，
`vlm_chat_server` 对 `model_type=0` 直接从第一行开始收回答。

下载走 `hf-mirror.com`（板子直连 huggingface 不通），可用 `MAGICBOX_VLM_MIRROR` 换源。

## 实现备注

- `scripts/run_hobot_llamacpp` 里的三个 workaround：
  1. 把 `/opt/tros/humble/lib/aarch64-linux-gnu` 放到 `LD_LIBRARY_PATH` 最前，
     否则会被工作区 `qwen_llm` 的新版 `libllama` 抢走，报
     `undefined symbol: llama_apply_adapter_cvec`。
  2. 增量 UTF-8 解码：节点逐 token 打印，一个汉字可能被拆成两次 write，
     `ros2 launch` 按行解码会把半截汉字变成 `�`。
  3. 生成结束打印 `__VLM_DONE__`、丢弃节点重复打印的整段回答、去掉 `</s>` 等特殊 token。
- 当前模型为 InternVL3-1B；中文回答整体可用，但复杂指令和严格格式约束不一定完全遵守，属模型能力限制。
- 启动参数：`vlm_port`、`vlm_history_turns`、`vlm_answer_timeout`、`vlm_system_prompt`、
  `vlm_image_width/height`、`vlm_video_device`、`vlm_model_type`、`vlm_vit_model`、
  `vlm_gguf_model`、`vlm_llm_threads`。控制器每次启动卡片时按 `config.json` 里的
  `vlm.model` 拼前三个，所以换模型只要重开卡片，不用重启控制器。
- 模型加载失败时（例如手动选了 InternVL），`/ask` 会返回中文原因，不再只是「没有回答」。

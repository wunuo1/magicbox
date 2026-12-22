# 功能介绍

MagicBox 默认从同一个麦克风分流到思必驰 VTN 关键词检测和 VAD/ASR。VTN 单独运行，不等待 ASR 完成。TTS 播报时关闭 ASR 输入，VTN 仅接受“停止播放”。

- 默认开机可直接提问。“结束对话”进入仅听唤醒词的休眠状态；说“你好地瓜 / 地瓜你好 / 地瓜地瓜 / 开始对话”后稍停再提问。命中控制词会清空当前 ASR 片段，不支持无停顿连说的保证。
- 16 kHz 单声道复制到四路，另外两路补零，按 10 ms 输入 VTN；不提供真实阵列定位或播放参考回采。SDK 内置的“土豆土豆”不会触发业务控制。
- 编译依赖 D-Robotics/speech_agent_audio 的 `tros_1.3.0` 头文件（CMake `VTN_INCLUDE_DIR`，默认 `/userdata/audio_repo/speech_agent_audio/include`）。运行时将官方 `speech_agent_audio_v1.1.0.tar.gz` 解压到 `/userdata/magicbox/dep/`，或用 `MB_VTN_ROOT` 指向含 `lib/` 和 `res/` 的可写目录。
- 仅使用思必驰 VTN。初始化失败时记录错误，关键词不可用；免唤醒模式仍可普通对话。观察 `[KWS]` 日志确认实际后端和命令。


# 板端编译

1、编译环境确认

- 板端已安装X5 Ubuntu系统。
- 当前编译终端已设置TogetherROS环境变量：`source PATH/setup.bash`。其中PATH为TogetherROS的安装路径。
- 已安装ROS2编译工具colcon。安装的ROS不包含编译工具colcon, 需要手动安装colcon。colcon安装命令：`pip install -U colcon-common-extensions`

2、依赖安装
```shell
apt install libfst-dev ros-humble-std-srvs
```

3、编译依赖

链接第三方仓库 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx.git):
 
```shell
git clone https://github.com/k2-fsa/sherpa-onnx.git
cd sherpa-onnx  
mkdir build
cd build
cmake -DCMAKE_BUILD_TYPE=Release ..
make -j6
# 链接sherpa-onnx到工程目录下，路径自行配置
cd audio_io && ln -s sherpa-onnx_path .

# 拉取TTS模型，路径可通过tts_config_path配置
wget https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/matcha-icefall-zh-baker.tar.bz2
tar xvf matcha-icefall-zh-baker.tar.bz2
rm matcha-icefall-zh-baker.tar.bz2

# KWS 使用上面说明的 VTN 资源包。
```

4、编译
```shell
colcon build --packages-select audio_io

#不支持SPI灯光
colcon build --packages-select audio_io --cmake-args -DUSE_LIGHT_CONTROL=OFF
```


# 使用方法

## 准备工作

在体验之前，需要具备以下基本条件：

- RDK X5已烧录好Ubuntu 22.04系统镜像
- 确保MagicBox的麦克风扬声器能够正常使用
- 或者USB音响正确连接到RDK X5的usb接口、音频板正确连接到RDK X5的3.5mm的耳麦接口


## 运行智能语音程序

启动audio_io package：

`ros2 launch audio_io audio_io.launch.py`

## 功能说明
- 该功能于qwen_llm功能包一起使用，所有会堵塞等待大模型功能启动，若想单独使用请设置wait_for_llm。
- 扬声器和麦克风不会同时开启，在ASR完成且确认为中文后会停止麦克风获取(灯光进入思考模式)，等待TTS的输出完成且接受到"end"的消息之后重新开启(灯光常亮)，主要为了适应大模型的持续输出。播放队列播空、`/tts_text` 上暂时没有新句子时也会自动开麦，`end` 丢失不会把麦克风永久锁在静音状态（那种情况表现为“说话完全没反应”）。开麦时会打印 `麦克风已恢复采集（可以说话）`。
- `/tts_text` 上的 `end` 是结束标记，不会被当成一句话朗读（早期把它当英文句子读出来，结束标记就丢了，麦克风会一直静音）。
- 默认为持续对话模式，若想使用“一唤醒一对话”方式，请设置continuous_wake_mode，“你好地瓜”唤醒

## 识别延迟：边说边喂（流式）

思必驰这套离线引擎是"喂完再解"的：整句攒齐后 `create → write 全部 → finish`，
`finish` 要等它把整段解完才返回。实测（1.5 s 录音、同一台板子）：

| 喂法 | 说完→出字的耗时 |
| ---- | ---- |
| 整句一次性喂（旧） | 3.2~4.1 s |
| 20 ms 一帧边收边喂（现在） | **0.3~1.2 s** |

所以 `speech_engine` 在 VAD 判定开口时就把会话建起来（`Begin`），每来一帧音频
立刻 `Feed`，说话的那几秒引擎已经在解码了，说完只等尾巴（`End`，最多等 2.5 s）。
`finish` 返回比它给 final 再晚 1~2 s，那段时间我们不等——拿到字就走。

另外断句静音从写死的 500 ms 改成 250 ms（`speech_engine` 里的 `end_silence_ms_`，
和 audio_all 的 200 ms 一个量级），少等 250 ms。日志里会打
`[asr/stream] 说完→出字 N ms (audio M ms)`。

没有麦克风时想验证这条链路，可以设环境变量把 wav 当麦克风灌进去：

```
MB_ASR_SELFTEST_WAV=/tmp/asr_seg/seg_0000.wav MB_ASR_SELFTEST_REPEAT=3 \
  ros2 launch audio_io audio_io.launch.py      # 需要 --ros-args 传参数时直接跑 audio_io 可执行文件
```

# 接口说明
## 话题

| 名称    | 消息类型                                                   | 说明                               |
| ------------ | -----------------------------------------------------| ---------------------------------- |
| /prompt_text | std_msgs/msg/String                                  | 发布ASR识别结果，该名称与大模型输入话题一致 |
| /tts_text    | std_msgs/msg/String                                  | 接收要TTS的内容，与大模型结果发布话题一致   |
| /speaker_volume | std_msgs/msg/Int32                               | 接收扬声器音量（0~100），随时可改           |

## 参数

| 参数名               | 类型        | 解释               | 是否必须 | 支持的配置       | 默认值       |
| -------------------- | ----------- | ------------------ | -------- | ---------------- | ------------ |
| micphone_name          | std::string | 语音采集设备       | 否       | 根据实际情况配置 | plughw:0,0     |
| continuous_wake_mode | bool | 是否启动持续唤醒模型 | 否       | true/false | false |
| wait_for_llm         | bool | 是否等待大模型启动   | 否   | true/false | true |
| speaker_volume       | int  | 扬声器音量 0~100    | 否   | 0~100 | 100 |
| llm_node_name        | std::string | 等哪个大模型节点上线才开麦 | 否 | /llamacpp_node（本地）、/voice_cloud_llm（云端） | /llamacpp_node |
| asr_pub_topic_name   | std::string | ASR结果发布话题    | 否       | 根据实际情况配置 | /prompt_text   |
| tts_sub_topic_name   | std::string | TTS内容接收话题    | 否       | 根据实际情况配置 | /tts_text   |
| tts_config_path      | std::string | 配置TTS路径       | 否        | 根据实际情况配置 | /userdata/magicbox/dep/matcha-icefall-zh-baker |
| kws_config_path      | std::string | 配置KWS路径       | 否        | 根据实际情况配置 | /userdata/magicbox/dep/speech_agent_audio |
| tts_engine           | std::string | 音色引擎 | 否 | matcha / speech_agent | matcha |
| tts_sdk_root         | std::string | 思必驰 TTS SDK 资源目录 | 否 | 实际解压路径 | /opt/tros/humble/lib/speech_agent_tts |
| tts_voice            | std::string | 思必驰音色名 | 否 | 见下节 | x_yezi_cpu5_10 |
| tts_speed            | int | 思必驰语速 | 否 | 1~100 | 75 |
| tts_pitch            | int | 思必驰音调 | 否 | 1~100 | 80 |
| tts_voice_en         | std::string | 英文句子用的音色（中文句子仍用 `tts_voice`） | 否 | 英文 vcn | x3_EnGam_Lindsay |
| tts_auto_lang        | bool | 一句话里没有汉字就自动切英文音色 | 否 | true / false | true |
| asr_engine           | std::string | 识别引擎 | 否 | sensevoice / speech_agent | sensevoice |
| asr_sdk_root         | std::string | 思必驰 ASR SDK 资源目录 | 否 | 实际解压路径 | /opt/tros/humble/lib/speech_agent_asr |
| asr_warmup_delay     | int | 音频起来后等多少秒再加载思必驰识别 | 否 | 0~600 | 45 |
| asr_min_free_mb      | int | 可用内存低于这个值就不加载（0 = 不检查） | 否 | 0~8192 | 1800 |
```

## 和大模型节点的关系

`wait_for_llm=true` 时，麦克风线程会一直等 `llm_node_name` 指定的节点出现在 ROS 图里才开麦
（避免大模型还没起来就白录）。本地 qwen 节点叫 `/llamacpp_node`，云端节点叫 `/voice_cloud_llm`，
**这个参数配错了的表现就是"说话完全没反应"**——日志里没有 `Node '...' has come online!`，
麦克风线程一直堵在等待上。

## 扬声器音量

板子的扬声器接在 voicehat 的简单功放上（`amixer -c 0` 一个控件都没有），**没有硬件音量可调**，
所以 `speaker_volume` 是在把 float 采样送 ALSA 之前乘一个 0~1 的增益：

- 参数 `speaker_volume` 是开机初值（控制器从 `config.json` 的 `voice.speaker_volume` 传进来）；
- 话题 `/speaker_volume` 可以随时改，播放线程每一块都重读增益，**正在说话时拖动也立刻生效**；
- 0 = 数字静音，100 = 满幅（和以前不加增益时一样）；
- 语音对话页面右上角那个喇叭 + 滑块就是往这个话题发的。

## 音色引擎（TTS）

说的是"哪把嗓子"。两套引擎产出的都是单声道 PCM，之后的播放、音量增益、回声门控、
唤醒闸门完全一样，所以换引擎不会改变对话行为：

| engine | 来源 | 说明 |
| --- | --- | --- |
| `matcha` | 板上 sherpa-onnx（`tts_config_path`） | 默认，单音色，随语音功能一起加载 |
| `speech_agent` | 地瓜官方 `speech_agent_tts`（思必驰 xtts） | 6 个音色、韵律更自然；16 kHz 输出 |

`speech_agent` 需要先按官方文档把资源包放到 `/opt/tros/<distro>/lib/speech_agent_tts/`
（`lib/` + `resource/` 两棵树，约 108 MB）。本板上的来源是
`/userdata/audio_code/speech_agent_tts/speech_agent_tts/`，装法是：

```bash
mkdir -p /opt/tros/humble/lib/speech_agent_tts
cp -r /userdata/audio_code/speech_agent_tts/speech_agent_tts/{lib,resource} \
      /opt/tros/humble/lib/speech_agent_tts/
```

实测可用的音色：

| vcn | 名字 | 语言 |
| --- | --- | --- |
| `x_yezi_cpu5_10` | 叶子（默认） | 中文 |
| `x3_yifei` | 依菲 | 中文 |
| `x3_xiaoyuan` | 小媛 | 中文 |
| `x3_lingfeichen_assist` | 凌飞尘（助手） | 中文 |

（`x3.0_CnCn_front` / `x3_EnGam_front` 是前端模型，不是音色，选了会 `SA_ERR_ENGINE_FAILED`。
资源包里还有 `x3_EnGam_Catherine` / `x3_EnGam_Lindsay` 两个英文音色，但高频明显偏少、
听着发糊，界面里已经不提供；上面这几个中文音色读英文照样能用。）

**两个运行前提**，start.py 已经处理好了，手工跑的时候要注意：

1. `LD_LIBRARY_PATH` 必须包含 `<sdk>/lib` 和 `<sdk>/resource/engine/tts`——
   引擎是按名字 dlopen 自己那堆 `.so` 的，进程起来后再改环境没用；
2. 引擎用了 OpenMP，缺 `libgomp` 会 `symbol lookup error` 崩进程；本节点里用
   `dlopen(..., RTLD_GLOBAL)` 预加载了它，不依赖官方的 `LD_PRELOAD`。

初始化失败（资源没装、授权不过、环境不对）时节点会打一行 ERROR 并**自动退回
matcha**，语音功能照样能用——不会因为换音色把整条链路搞挂。

### 在线改音色（/tts_config）

订阅 `/tts_config`（`std_msgs/String`，`k=v;k=v` 形式，只传要改的字段）：

```bash
ros2 topic pub --once /tts_config std_msgs/msg/String \
  "data: 'voice=x3_yifei;speed=90;pitch=85'"
```

可用的键：`voice`（音色）、`speed` / `pitch`（1~100），以及兼容用的 `voice_en` / `auto_lang`
（默认关闭，`start.py` 固定传 `tts_auto_lang:=false`，只有一套音色）。改完**下一句话就生效**——思必驰的 `sa_tts_params`
（vcn/speed/pitch/volume）是每次合成逐次传的，所以不用重启节点。
语音对话页（`:8081`）顶部的声音条就是往这个话题发消息。

### 英文句子

现在只留一套音色（叶子/依菲/小媛/凌飞尘），**中英文都走同一个音色**——这几个音色的英文
发音带点口音，但清楚、也能被识别（实测 "how are you today" 在 `ch_en` 模型下能整句认对）。

- 句子里没有汉字、只有英文字母时，仍然照常朗读（以前这种句子会被**整句跳过**，纯英文回复没声音）；
- 标点跟着走：中文句末补 `。`，英文句末补 `.`；
- `tts_voice_en` / `tts_auto_lang` 两个参数还留着（`/tts_config` 也认），但默认关闭：
  `start.py` 固定传 `tts_auto_lang:=false`，界面上也不再提供英文音色。

> 为什么去掉英文音色：资源包里的 `x3_EnGam_*` 高频明显偏少（4 kHz 以上能量只有叶子音色的
> 1/100 左右），听起来发闷，送进识别也基本认不出来。

### 识别慢 / 中英混着说才乱：先看 next_g.cfg 的 LanguageTypeChoice

实测同一段 5.5 s 的录音（用户说「介绍一下深圳」），只改这一个参数：

| `wdec_param_LanguageTypeChoice` | 耗时 | 识别结果 |
| --- | --- | --- |
| 1（中英混合，出厂默认） | **12.4 s** | 国外吗对他经常找顾客然后师村又跑来问我  ❌ |
| 5（中文+少量英文） | **3.9 s** | 介绍一下深圳  ✅ |
| 4（纯中文） | 3.8 s | 介绍一下深圳  ✅ |

模式 1 要同时挂两套语言模型，搜索空间大得多，在 X5 上就是 3 倍耗时 + 明显更容易听错；
纯中文指令、只有个别英文单词的场景（"帮我连一下 wifi"）用 **5** 足够。
文件在 `/opt/tros/humble/lib/speech_agent_asr/resource/engine/asr/next_g.cfg`（GBK 编码），
改完重启语音才生效；原文件备份成 `next_g.cfg.orig-mixed`。

### 英文识别不准时查这里

引擎本身对英文没问题：拿干净音频直接测（TTS 合成的英文 wav 喂 `sa_asr`），

| 输入 | 结果 |
| --- | --- |
| what is your name | what is your name |
| how are you today（削到 peak 675，和 4 倍过载各一遍） | 都对 |
| i want to buy an apple | i want to buy an apple |
| 今天天气怎么样 | 今天天气怎么样 |

所以问题都出在**送进引擎的那段音频**上，而不是 `ch_en` 模型。前级原来有两个毛病，已修：

1. **句首起音被切**：VAD 是"概率过阈值才开始收"，英文 `what`/`how`/`the` 这种低能量
   起音常常还没进 buffer 就被漏掉（实测把一句话开头 250 ms 硬切掉，`i want to buy an apple`
   会变成 `want to buy an apple`）。现在每个 chunk 都滚动留最近的 300 ms，起句时补回去。
2. **句尾被切**：VAD 检测到静音才收尾，最后几个音素（英文词尾的 s/t/d）容易丢。现在
   送去识别前统一补 250 ms 静音。

顺带把单句上限从 5 s 提到 8 s（`max_speech_duration_ms`），长句子不会从中间被强行切断。

调参入口都在 `resource/engine/asr/next_g.cfg`（GBK 编码，改完要重启语音功能）：
`wdec_param_LanguageTypeChoice`（1=中英混合，3=纯英文，4=纯中文）、
`wdec_param_nEnglishAcouScorePenalty`（中文模式下对英文候选的惩罚分）。纯英文模式会把
中文识别搞坏，除非只讲英文，一般别改。

**自己复现这套测试**：`tools/` 下有两个小工具（`tts_wav.cpp` 合成测试音频、
`asr_wav.cpp` 直接识别 wav），在 `magicbox_audio_io` 目录里这样编：
`g++ -O2 -std=c++17 -I include tools/tts_wav.cpp src/speech_agent_tts.cpp -ldl -lpthread -o /tmp/tts_wav`
（合成测试音频），
`g++ -O2 -std=c++17 -I include tools/asr_wav.cpp src/speech_agent_asr.cpp -ldl -lpthread -o /tmp/asr_wav`
（直接识别 wav），跑的时候要带 `LD_LIBRARY_PATH=<sdk>/lib:<sdk>/resource/engine/asr[:rspp/bin:rspp/thirdparty]`。

## 识别引擎（ASR）

> **中英双语**：官方这版识别模型是 `ch_en` 混合的（`resource/engine/asr/res/…ch_en.onnx`，
> `next_g.cfg` 里 `wdec_param_LanguageTypeChoice = 1` 就是"支持大段中文和大段英文混合"），
> 所以中英文都可以直接说、不用切模式。代码上原本有两处会**把英文结果丢掉**：
> 识别结果只放行"含中文/数字"的（`if(containsChinese(cmd_word) == false) return;`），
> TTS 也只朗读含中文的句子——现在都改成"有汉字或有英文字母就放行"。
> 唤醒词仍然是中文的「小美小美」（KWS 模型是中文关键词，这一点没动）。

说的是"哪只耳朵"。两套引擎吃的是**同一段 VAD 切出来的音频**（`speech_engine`
里的 silero-vad 判定说话起止），所以唤醒词、回声门控、唤醒闸门、句末发布
`/prompt_text` 的行为完全一致，换引擎不影响对话流程：

| engine | 来源 | 说明 |
| --- | --- | --- |
| `sensevoice` | 板上 sense-voice（`asr_model_path`） | 默认，随语音功能一起加载 |
| `speech_agent` | 地瓜官方 `speech_agent_asr`（思必驰，v1.2.0 = SDK 1.0.1，onnx chunk 模型） | 更准，**建会话约 27s（一次）、常驻约 0.8~1GB；会话按句 reset 复用** |

接法上是**不走官方那条 `/vad_data` + `/asr_data` 的话题链**的：官方方案要先跑
`hobot_audio` 抢麦克风（唤醒词就没了）。这里的做法是 audio_io 自己的 VAD 判到
"一句话说完"，把这段 16 kHz 单声道 PCM 直接 `sa_asr_write` 进去、`finish` 拿结果，
和 sense-voice 完全是同一个出口。v1.2.0 的 SDK 1.0.1 起，会话在初始化时只创建一次，
每句走 `sa_asr_finish` → `sa_asr_reset` 复用（旧版没有 `sa_asr_reset` 时自动退回每句
destroy/create，代码里两条路都在）。

几个实测结论（都在板子上量过）：

- `sa_asr_finish` 是**阻塞**的，会一直等到这一句解码完（v1.2.0 实测 3.3s 音频
  约 0.9s），返回前 final 文本已经通过回调送回来了；
- v1.2.0 的 `sa_asr_create` 要加载 onnx 模型，**约 27 秒**（v1.1.0 旧引擎整套初始化
  约 50s）。所以会话在 worker 的 `Init` 里就建好，之后每句只 finish+reset，不再
  付 create 的代价；RSS 约 **0.8 GB**。`asr_warmup_delay`（背景加载）和
  `asr_min_free_mb`（可用内存不够就不加载）两个保护还在；加载完之前的每一句
  仍然走 sense-voice（不会出现"说话没反应"），日志里看到
  `ASR 引擎就绪: speech_agent` 才算真正切过去；
- 资源包 v1.2.0 约 627 MB（解压后 695 MB），装法：

```bash
# 下载（约 627 MB；v1.2.0 = SDK 1.0.1，含 sa_asr_reset）
curl -L -o /userdata/speech_agent_asr_v1.2.0.tar.gz \
  https://archive.d-robotics.cc/TogetheROS/files/speech_solution/speech_agent_asr/speech_agent_asr_v1.2.0.tar.gz
tar zxf /userdata/speech_agent_asr_v1.2.0.tar.gz -C /opt/tros/humble/lib/
# 覆盖旧目录后把原授权文件拷回来（否则要重新联网授权）
cp /opt/tros/humble/lib/speech_agent_asr.bak-*/logs/device_license \
   /opt/tros/humble/lib/speech_agent_asr/logs/
```

> v1.2.0 换了 sherpa-onnx chunk-160ms 模型（不再是旧版 srec 引擎）。实测进程内
> create→write→finish→reset 连续多句稳定，退出时 destroy+deinit 也正常
> （旧版 v1.1.0 每句 destroy/create 在并发 Reset 时会 sRecAudioWrite bad_alloc，
> 这就是 12-18 那次"话被吞"的根因，升级 + 复用后不再走那条路径）。

> 第一次 init 会联网做授权（`auth.aiui.xfyun.cn`），成功后把 license 写到
> `<sdk>/logs/device_license`，之后离线也能用。换板子/换目录要重新授权。

# 常见问题

1. 无法打开音频设备？

- 确认音频设备连接是否正常
- 确认是否正确配置音频设备

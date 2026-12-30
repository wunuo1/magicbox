# 分模块验收手册

## 基线与控制器（BAS、M、C、R01–03、F01–06、F16）

- `systemctl is-active magicbox-start magicbox-web`，读 `:8091/api/state` 和 `:8090/api/stats`。常见空闲端口为 8090、8091；语音常驻时另核对进程与开关，不能把待命误判成残留。对照安装文件与仓库源码，记录 ROS 域、模型、选中引擎、分支和未提交改动，不记录 Key。对设备确有独占许可时，才按模式单独发 `curl -fsS --max-time 6 -d mode=yolo http://127.0.0.1:8091/api/mode`，等卡片 ready 并验实际输出；确认仍是本轮启动的同名模式才再发一次关闭，等全 idle。
- 负例在桩环境测初次图像超时、30 秒内二次超时、普通启动失败和关键退出；只对指定图像错误重试一次。语音 59/60 秒边界、半小时内最多三次自愈、非关键页面独立重启、开闸失败不能假就绪。按键冲突、配置混合非法提交不能部分写入。重启、清理、断网仅在可恢复环境测，清日志标记与删除旧日志分开。

监控曲线另做跨时钟离页回归：模拟浏览器和板端系统日期相差数年，切走超过 10 秒再返回，1 分钟窗口的 CPU/BPU/内存曲线均应连续，不能只显示进入页面之后的数据。

## 语音（M5、H1–8、W1–2、G3、R04–06、F09–10）

- 先在隔离会话执行 `source /opt/tros/humble/setup.bash && source app/ros_ws/install/local_setup.bash`，设置未占用的非零 `ROS_DOMAIN_ID`、`ROS_LOCALHOST_ONLY=1`，核实 DDS 实现可用。确认板端 SDK、许可证、ASR/TTS、音频设备和 `tests/asr/asr_turns.py`，确认生产语音已停、非驻留。脚本依赖实际 `/userdata/magicbox/launch` 和可用硬件；其它路径先适配。脚本仅给模拟 LLM 回 `end`，不测真实云延迟。
- 配对 WAV：16 kHz 单声道有符号 16 位小端；`tests/asr/fixtures/paired.wav` 已是 `long_5.6s.raw`、1.5 秒数字静音、`short_1.2s.raw`、1.5 秒静音。原样本长句包含“介绍”“感兴趣”，短句只含“介绍”。如需重拼：

```bash
python3 - "$RUN/pair.wav" <<'PY'
import pathlib,sys,wave
with wave.open(sys.argv[1],'wb') as w:
    w.setparams((1,2,16000,0,'NONE','not compressed'))
    for name,n in [('long_5.6s',179200),('short_1.2s',38400)]:
        b=pathlib.Path('tests/asr/fixtures',name+'.raw').read_bytes()
        if len(b)!=n: raise ValueError('核对原始素材')
        w.writeframes(b+bytes(48000))
PY
# 仅在以上成功、环境和资产确认为原样本后执行。两档串行，不并行。
for ms in 40 20; do
  MB_ASR_SELFTEST_SLEEP_MS=$ms VTN_REGRESSION_LOG="$RUN/asr-$ms.log" \
    python3 tests/asr/asr_turns.py "$RUN/pair.wav" 0 >"$RUN/asr-$ms.out" 2>&1 || break
done
```

- 每档 10 对、20 条交替，逐条查尾词、重复、错序、丢句、VAD drop、NOFINAL、FINALTIMEOUT、崩溃、会话冲突和积压时 SenseVoice 介入次数。退出码 0 不等于全部正确。加入 6 秒停顿对照，区分 SDK 收尾、静音门控和脚本未发 end。真实播放、纯静音、播放中人声、结束后继续识别分别验证；必须看到 TTS 实际合成、无自触发且重新开麦。零音量测试不等于声学验收。A4 内存用桩验证等待/恢复/耗尽；A6 超过 15 秒零电平告警，6 秒静音只测不误触。每轮唤醒与免唤醒、结束对话、再唤醒、停止播放、0 轮历史、开场白和引擎切换看运行行为，不仅回读配置。

- 语音页模型加载遮罩：`asr_ready !== true` 时页面中央显示大字号「语音识别模型加载中」、加载动画和提示；真实 ASR 就绪后自动隐藏。连接中断时显示重连提示，不能仅凭页头小标签提示。

- 唤醒灯效：命中“你好地瓜/地瓜你好/地瓜地瓜/开始对话”后应为纯蓝快速闪两次（约 50ms 灭 + 100ms 蓝，重复两轮）再恢复待机蓝；结束对话、停止播放不闪；VAD 已进入思考时不得覆盖思考灯。用带尾随静音的唤醒词 WAV 触发真实 VTN，日志核对“蓝灯快速闪烁两次”。

## 视觉问答和云端（M6、V1–3、R06–09、F07–08）

- 同一批有真值的合成 JPEG，固定问题，重复比较 `run_model` 单次、`ask_local` 常驻和获准的云端；另测真实入口 `run_local`。近单色整图的中文颜色问句可能命中像素测色，不能计为模型答对。负例含混色、物体局部颜色、无效帧和一般描述。场景轮换后对照 `/ask`、`/state`、`/shot/<id>.jpg` 和 `/reset`，查上一轮错位、忙时重复提交、清空、首帧前、退出及挂起回退。故障注入只作用于测试进程，不能让两套模型并占 BPU。
- 模拟超时、401/429/5xx、空正文、断流、仅思考、长度截断、恢复后下一问。`cloud-test` 只发文字，不能证明支持图片。两路分别保存，不预设永久同步。验证留空保留、通用配置无 Key、0 轮历史实际不携带旧消息、直接保存重启后新端点生效。测试下载断流、磁盘不足用模拟文件服务和临时模型目录，半成品不可选；预设清空、截断去重、模型切换、旧 ID 迁移测页面与实际运行一致。

- 另测时钟异常：让浏览器时钟与板端相差数年，pending 的“已等待 N 秒”仍按真实经过时间递增，完成后“用时”与 `/state` 的 `elapsed` 一致，不能拿浏览器绝对时间减服务器时间戳。

- 就绪门控：本地模型加载中或连接断开时，输入框、发送按钮、快捷提问必须禁用并置灰，状态、模型名和语言标签也应为灰色；模型就绪后自动恢复，作答期间同样不能重复提交。

## 感知、动作、游戏、浏览器（M1–4、G1–5、F11–15）

- YOLO：核对当前 workconfig、类别、阈值与 BPU 文件，用 `dnn_node_example` 的 `feed_type=0` 在私有目录跑标注样图、水平翻转、空白图和至少两档阈值。图像翻转后同步翻框，按类一对一匹配，记录 IoU、置信度和漏误检，单图不是 mAP。双目核对左右帧、深度单位、时间戳、有效 XYZ、坐标系和可视化；FOV 异常单列，实测距离需标定靶。
- 手势先替换 PWM/灯效/时钟为桩，注入融合消息。验证只采 gesture 属性、左右映射、25 帧众数、平票、空目标清票、499/500ms、断流重入、OK 灯熄灭、线程退出。500ms 是失效判据，不保证阻塞动作立即停止。实物必须有人监护。
- 四款游戏分别测键鼠、模拟 WS 手势、多手选取、断线重连、得分、失败冻结、重开 HUD、返回大厅。关注像素鸟防抖、赛车方向、飞机五道、水果连切与生命。真实浏览器用隔离临时配置访问已有 :8090、:8092、:8088；核对六主标签、六卡片、内嵌页刷新、配置/日志/监控、返回历史，记录实际视口。脚本桩不算浏览器，浏览器不算真人。不要发送真实私密画面。

## 长测与恢复（S01、S02）

- 仅在用户选择长测且可独占时，记录临时作业、停止方法和最大时长；先读 `tests/stability/README.md` 和源码，使用 `tests/stability/endurance.py`（30 轮 + 7200 秒）或 `tests/stability/verify_switch.py`（仅 30 轮切换），产物由 `MAGICBOX_TEST_ARTIFACTS` 指定且不得覆盖旧目录；没有合适运行器时按下列协议实现，禁止执行未经核对的旧脚本。
- 30 轮，每轮 `stereo → yolo → vlm → game`，记录 `request` 到 `ready` 的秒数、卡片状态、实际话题/页面、重试和空闲前后指标。稳定输出检测与轮换分开：先停止回 idle，再独立启动 YOLO，首条 `/hobot_dnn_detection` 起按 monotonic 计满 7200 秒，30 秒一窗，记频率、最大消息间隔、温度、可用内存、共享内存、PID、RSS、FD。不存图。历史保护线：温度 ≥85℃、可用内存 ≤500 MiB、共享内存余量 ≤600 MiB、消息中断 >10 秒或模式被接管时停测。异常先记录，再释放自己持有的资源。
- 证据格式为每行一个 JSON 对象，公共字段 `kind,elapsed,time`，事件依次为 `sample(tag=baseline)`、每轮四对 `request/ready(cycle,mode,seconds仅ready)`、`cycle_done(cycle)`、`sample(tag=idle_after_switches)`、`switches_complete(rounds,ready)`，完整长测另有 `request/ready(cycle=31,mode=yolo)`、`soak_start`、多条 `sample(tag=soak)` 和 `rate(duration,count,hz,max_gap)`、`soak_complete(duration,messages,max_gap)`。最终 `sample(tag=final)`、`cleanup(idle,config_unchanged,rounds)`。样本含 `temps`、`available`、`shm_free`、`controller`/`web`（PID、FD、RSS KiB）。任何 `failure` 保留。记录不全不能补造。对比同状态下的共享内存差额，区分图像池、传输段、端口、锁，禁止全局删除。重试成功独立于首试成功。S02 在备用镜像上验证干净安装、缺依赖/模型提示和重启持久化。

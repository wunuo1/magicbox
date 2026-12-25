// Copyright (c) 2024，D-Robotics.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#ifndef INCLUDE_HBAUDIOIO_H_
#define INCLUDE_HBAUDIOIO_H_

#include <std_msgs/msg/bool.hpp>
#include <std_msgs/msg/int32.hpp>

#include <atomic>
#include <deque>
#include <fstream>
#include <iostream>
#include <memory>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>
#include <queue>
#include <mutex>
#include <condition_variable>
#include <cstdint>
#include <utility>
#include <alsa/asoundlib.h>

#include "sherpa_tts.h"
#include "speech_agent_asr.h"
#include "vtn_kws.h"
#include "speech_agent_tts.h"
#include "utils/alsa_device.h"
#include "utils/alsa-play.h"

#include "audio_msg/msg/smart_audio_data.hpp"
#include "rclcpp/rclcpp.hpp"
#include "std_msgs/msg/int32.hpp"
#include "std_msgs/msg/string.hpp"
#include "std_srvs/srv/trigger.hpp"
#include "std_srvs/srv/set_bool.hpp"

#ifdef USE_LIGHT_CONTROL
#include "lighting_control/ws2812b.h"
#endif

namespace hobot {
namespace audio {

using rclcpp::NodeOptions;
class HBAudioIo : public rclcpp::Node {
 public:
  // node_name为创建的节点名，options为选项，用法和ROS Node相同
  HBAudioIo(const std::string& node_name,
                 const NodeOptions& options = NodeOptions());

  virtual ~HBAudioIo();
  int Run();

 public:
  int Init();
  int DeInit();
  int Start();
  int Stop();
  void LoadTtsModelAsync();
  // 自测钩子：设了 MB_ASR_SELFTEST_WAV=<wav> 就把这个 wav 按 20ms 一帧
  // 灌进识别链路（等价于对着麦克风说话），用来在没有麦克风的场合验证
  // VAD 断句 + 流式识别 + 回调这一整条路。
  void SelftestFeedWav();
  void OnKeyword(const std::string &word);
  void FeedKeyword(const double *samples, size_t count);
  VtnKws vtn_;
  std::atomic<bool> vtn_active_{false};
  std::atomic<bool> wake_once_{false};
  std::thread selftest_thread_;
  std::atomic<bool> selftest_stop_{false};
 private:
  int MicphoneGetThread();
  int SpeakerThread();
  void FinishPlayback();
  int TTSThread();
  void asr_send_th();
  void TTSMsgCallback(const std_msgs::msg::String::SharedPtr msg);
  // 扬声器音量（0~100）：voicehat 的功放没有 ALSA 音量控件，只能改播放增益
  void SetSpeakerVolume(int percent);
  // 合成一句 → PlaybackItem：matcha / 思必驰两种引擎共用这个出口
  bool SynthesizeTts(const std::string &text, PlaybackItem *item);
  // 按句子语言挑音色：有汉字用 tts_voice_，纯英文用 tts_voice_en_
  std::string PickTtsVoice(const std::string &text) const;
  // /tts_config：语音对话页右上角的声音条，改音色/语速/音调时实时下发，
  // 不用重启语音功能。格式 voice=xx;voice_en=yy;speed=75;pitch=80;auto_lang=1
  void OnTtsConfig(const std_msgs::msg::String::SharedPtr msg);
  // 识别链路的运行参数（目前只有断句时间）：控制台「效果展示」页调完发到这里
  void OnAsrConfig(const std_msgs::msg::String::SharedPtr msg);
  void CheckLLMNodeExistence();
  void PubASRDataFunc(std::string cmd_word);
  // 进入"思考"：静音 + 清掉采集链路上残留的音频/分段结果
  void MuteForThink(bool keep_pending = false);
  // 灯的统一入口：true=思考灯（VAD 一开口就点），false=常亮待机。
  // 只在状态真的变了时才写 SPI + 打日志，避免每句话刷屏。
  void SetThinkLamp(bool on);
  // 打断当前 TTS：丢掉还没播/还没合成的句子，正在播的立刻停，然后开麦
  void InterruptPlayback();
  // 开麦：解除静音并记下开麦时刻
  void OpenMic();
  void AudioASRFunc(std::string asr);
  void StatusServiceHandle(const std::shared_ptr<std_srvs::srv::Trigger::Request> request,
      std::shared_ptr<std_srvs::srv::Trigger::Response> response);

 private:
  int micphone_enable_ = 1;
  std::shared_ptr<std::thread> micphone_thread_;
  alsa_device_t* micphone_device_ = nullptr;
  alsa_device_t* speaker_device_ = nullptr;
  int audio_num_ = 0;
  std::string micphone_name_ = "plughw:0,0";
  int micphone_rate_ = 16000;
  int micphone_chn_ = 2;
  int micphone_buffer_time_ = 0;
  int micphone_nperiods_ = 12;  // X5: 约 128ms 容量，仍逐周期读取
  int micphone_period_size_ = 512;
  int voip_mode_ = 0;
  int mic_type_ = 0;
  int asr_output_mode_ = 0;
  int asr_output_channel_ = 3;

  // audio_sdk_path_ will be updated at runtime with env "TROS_DISTRO"
  std::string pkg_name_ = "audio_io";
  std::string asr_model_path_ = "/userdata/magicbox/config/sense-voice-small-fp16.gguf";
  std::string kws_config_path_ = "/userdata/magicbox/dep/speech_agent_audio";
  std::string audio_pub_topic_name_ = "/audio_smart";
  std::string asr_pub_topic_name_ = "/prompt_text";
  std::string tts_sub_topic_name_ = "/tts_text";
  // 等哪个大模型节点上线才开麦：本地是 /llamacpp_node，云端是 /voice_cloud_llm
  std::string llm_node_name_ = "/llamacpp_node";
  std::string tts_config_path_ = "/userdata/magicbox/dep/matcha-icefall-zh-baker";
  std::ofstream audio_infile_;
  std::ofstream audio_sdk_;
  std::atomic<bool> continuous_wake_mode_{false};
  std::mutex wake_mode_mutex_;
  rclcpp::Service<std_srvs::srv::SetBool>::SharedPtr wake_mode_srv_;
  rclcpp::Publisher<std_msgs::msg::Bool>::SharedPtr wake_mode_pub_;
  bool save_audio_ = false;
  void* tts_ = nullptr;
  char* pcm_data_ = nullptr;
  std::queue<PlaybackItem> playback_queue_;

  std::mutex tts_queue_mtx_;
  std::mutex micphone_mtx_;
  std::mutex playback_queue_mtx_;
  std::mutex llm_node_init_mtx_;

  std::condition_variable tts_queue_cv_;
  std::condition_variable micphone_cv_;
  std::condition_variable playback_queue_cv_;
  std::condition_variable llm_node_init_cv_;

  bool llm_node_init_ = false;
  bool wait_for_llm_ = true;
  std::atomic<bool> micphone_stop_{true};
  std::atomic<bool> publish_{true};
  // 语音功能总开关（网页/控制器通过 /voice_enable 服务控制）：
  // 关掉时既不发布 ASR 结果、也不播 TTS，采集照旧读空丢弃（避免 XRUN）。
  // 语料常驻场景下，这个开关让"模型一直加载着但机器人不插话"。
  std::atomic<bool> voice_disabled_{false};
  rclcpp::Service<std_srvs::srv::SetBool>::SharedPtr voice_srv_;

  bool exit_ = true;
  bool is_init_ = false;
  bool exiting_ = false;


  std::string tts_msg_ = "";
  std::queue<std::string> tts_data_queue_;

  // 回声抑制：最近播放过的 TTS 文本（用于丢弃"自己听到自己"的 ASR 结果）
  // 每条带记录时刻：只跟最近十几秒的播报比对。开场白是很早的文本，
  // 一直留在表里会把那之后几分钟内的英文提问全都当成回声。
  std::mutex recent_tts_mtx_;
  std::deque<std::pair<int64_t, std::string>> recent_tts_texts_;
  static constexpr size_t kMaxRecentTts = 4;
  static constexpr int64_t kRecentTtsTtlMs = 12000;
  // 播放结束后静默期（毫秒），避免扬声器余音被当成用户说话
  // 播完到开麦之间的静音保护。原来是 500ms，句首现在有 300ms 预录，
  // 这段收到 300ms：用户常常听到最后一个字就开口，太长会把第一句开头吃掉。
  static constexpr int kPostPlaybackSilenceMs = 300;
  // 播放结束后的回声门控窗口：这段时间内的 ASR 结果按"自己听到自己"丢弃
  // 900 太短：播完 1.2s 后收到的一句"简单介绍"（其实是扬声器/环境残音）
  // 就漏过去了，被当成新问题又答一轮。放到 1.5s。
  static constexpr int kEchoGateMs = 1500;
  std::atomic<int64_t> last_playback_end_ms_{0};
  // 麦克风最近一次开麦的时刻（steady_clock ms）。ASR 结果带回来的是
  // "整段音频时长"，用它反推这段声音开始采的时刻，早于开麦的就是残留。
  std::atomic<int64_t> mic_open_ms_{0};
  // 正在放音（扬声器出声期间）。放音时麦克风必须是关的：
  // 之前识别引擎恰好在播放中途加载完，会无条件开麦，结果把大模型自己的话
  // 当成用户说话，播完立马又自己接一轮。
  std::atomic<bool> playing_{false};
  // 打断当前播报：AlsaPlay::Play 每块 PCM 都看；TTSThread 合成完也看。
  std::atomic<bool> interrupt_play_{false};
  // 灯当前是不是思考态。只用于 SetThinkLamp 去抖和日志。
  std::atomic<bool> lamp_thinking_{false};
  // 打断后丢掉这一轮还在路上的 /tts_text（LLM 不会停），直到下一句用户说话。
  std::atomic<bool> accept_tts_{true};
  rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr interrupt_srv_;
  // 最近一次收到 tts 文本的时间（含 end）。一轮回答是逐句合成播放的，
  // 句与句之间队列会短暂空掉好几秒，兜底逻辑不能一空就开麦。
  std::atomic<int64_t> last_tts_activity_ms_{0};
  // 兜底判定"这轮确实说完了"：超过这么久没再收到 tts 文本才算结束
  static constexpr int kIdleEndMs = 6000;
  // TTS 预合成缓存：命中则跳过合成，直接播放
  std::mutex tts_cache_mtx_;
  std::unordered_map<std::string, PlaybackItem> tts_cache_;
  static constexpr size_t kMaxTtsCache = 32;
  rclcpp::Publisher<audio_msg::msg::SmartAudioData>::SharedPtr msg_publisher_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr asr_msg_publisher_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr kws_hit_pub_;
  // 识别引擎真的能用了的信号（思必驰要后台加载 ~100s）。
  // voice_web 收到之后才说就绪提示音，否则会出现刚听到问候就说话、只录到后半句。
  rclcpp::Publisher<std_msgs::msg::Bool>::SharedPtr asr_ready_publisher_;
  // "真的可以说话了"：问候播完、麦克风已打开的那一刻才置 true。
  // 控制台的"启动成功"就看它，而不是看进程有没有起来。
  rclcpp::Publisher<std_msgs::msg::Bool>::SharedPtr voice_ready_publisher_;
  // 耗时上报（网页把三个数字放进回复气泡里）：
  //   asr_cost_ms = 这一句引擎解码用了多久
  //   tts_cost_ms = 大模型这段回复的文字到达 -> 第一声真的播出来，隔了多久
  rclcpp::Publisher<std_msgs::msg::Int32>::SharedPtr asr_cost_publisher_;
  rclcpp::Publisher<std_msgs::msg::Int32>::SharedPtr tts_cost_publisher_;
  std::atomic<bool> tts_report_pending_{false};
  std::atomic<long long> tts_reply_t0_ms_{0};
  std::atomic<bool> tts_reply_open_{false};
  rclcpp::Subscription<std_msgs::msg::String>::SharedPtr tts_msg_subscriber_;
  rclcpp::Subscription<std_msgs::msg::Int32>::SharedPtr volume_subscriber_;
  // 播放增益（0~1），AlsaPlay 每块都读它，拖动滑块立即生效
  std::atomic<float> speaker_gain_{1.0f};
  int speaker_volume_ = 100;
  rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr status_service_;
  #ifdef USE_LIGHT_CONTROL
  WS2812B lamp;
  #endif
  SherpaTTS sherpa_tts_;
  // TTS 引擎：matcha（sherpa-onnx，默认）/ speech_agent（思必驰 xtts，官方 SDK）
  std::string tts_engine_ = "matcha";
  std::string tts_sdk_root_ = "/opt/tros/humble/lib/speech_agent_tts";
  mutable std::mutex tts_cfg_mtx_;   // 护着下面几个"可以在线改"的字段
  std::string tts_voice_ = "x_yezi_cpu5_10";
  // 英文句子自动换用的音色（思必驰的英文 vcn）；空串表示不换、一律用 tts_voice_
  std::string tts_voice_en_ = "x3_EnGam_Lindsay";
  // 一句话里没有汉字、只有英文时，自动切英文音色
  bool tts_auto_lang_ = true;
  int tts_speed_ = 75;
  int tts_pitch_ = 80;
  // 实际生效的引擎（speech_agent 初始化失败会自动退回 matcha）
  bool tts_engine_speech_agent_ = false;
  rclcpp::Subscription<std_msgs::msg::String>::SharedPtr tts_config_subscriber_;
  rclcpp::Subscription<std_msgs::msg::String>::SharedPtr asr_config_subscriber_;
  SpeechAgentTTS speech_agent_tts_;

  // 识别引擎（sense-voice / speech_agent）
  std::string asr_engine_ = "sensevoice";
  std::string asr_sdk_root_ = "/opt/tros/humble/lib/speech_agent_asr";
  SpeechAgentASR speech_agent_asr_;
  std::thread asr_thread_;              // 后台加载思必驰 ASR 用
  std::atomic<bool> asr_init_done_{false};
  std::atomic<bool> asr_init_cancel_{false};
  // 等音频/大模型先起来再加载思必驰识别：它初始化要 50s、占 1GB，
  // 还会 drop_caches 清页缓存，和 qwen 同时来会把板子拖到 IO 挤兑。
  int asr_warmup_delay_ = 45;
  // 内存不足就别加载（MemAvailable 低于这个数直接跳过，继续用 sense-voice）
  int asr_min_free_mb_ = 1800;
  // 断句时间（毫秒，说完静音多久算一句）：配置页「效果展示」里可实时调，
  // 这里只是启动时的初值
  int end_silence_ms_ = 250;
  // 仅播放线程使用，同一轮同采样率的分句共享句柄。
  std::unique_ptr<sherpa_onnx::AlsaPlay> alsa_;
  int playback_rate_ = 0;
  bool start_run_ = false;
  rclcpp::TimerBase::SharedPtr timer_;
};

}  // namespace audio
}  // namespace hobot

#endif

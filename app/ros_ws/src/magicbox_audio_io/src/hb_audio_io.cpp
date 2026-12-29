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

#include "hb_audio_io.h"

#include <sys/resource.h>

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>

#include <fstream>
#include <iostream>
#include <memory>
#include <string>
#include "speech_engine.h"
#include <json/json.h>
#include <chrono>
#include <thread>
#include "ament_index_cpp/get_package_prefix.hpp"

namespace hobot {
namespace audio {

//判断是否包含中文
static bool containsChinese(const std::string& str) {
    for (size_t i = 0; i < str.size(); ) {
        unsigned char c = static_cast<unsigned char>(str[i]);
        if (c >= '0' && c <= '9') return true;
        if (c >= 0xE4 && c <= 0xE9) {
            if (i + 2 < str.size()) {
                unsigned char c1 = static_cast<unsigned char>(str[i + 1]);
                unsigned char c2 = static_cast<unsigned char>(str[i + 2]);
                if ((c1 & 0xC0) == 0x80 && (c2 & 0xC0) == 0x80) {
                    return true;
                }
            }
            i += 3;
        } else if (c >= 0xC0) {
            i += 2;
        } else {
            i += 1;
        }
    }
    return false;
}

//只判断汉字（0x4E00-0x9FFF 的 UTF-8 首字节 0xE4~0xE9），不含数字
static bool hasHanzi(const std::string& str) {
    for (size_t i = 0; i + 2 < str.size(); ) {
        unsigned char c = static_cast<unsigned char>(str[i]);
        if (c >= 0xE4 && c <= 0xE9) {
            unsigned char c1 = static_cast<unsigned char>(str[i + 1]);
            unsigned char c2 = static_cast<unsigned char>(str[i + 2]);
            if ((c1 & 0xC0) == 0x80 && (c2 & 0xC0) == 0x80) return true;
            i += 3;
        } else if (c >= 0xC0) {
            i += 2;
        } else {
            i += 1;
        }
    }
    return false;
}

//有没有英文字母（用来判断这句是英文、也能放过纯英文的识别结果）
static bool hasLatinLetters(const std::string& str) {
    for (unsigned char c : str) {
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')) return true;
    }
    return false;
}

HBAudioIo::HBAudioIo(const std::string &node_name,
                               const NodeOptions &options)
    : rclcpp::Node(node_name, options), 
#ifdef USE_LIGHT_CONTROL
      lamp(5),
#endif
      sherpa_tts_()
{
  std::string tros_distro
      = std::string(std::getenv("TROS_DISTRO")? std::getenv("TROS_DISTRO") : "");

  this->declare_parameter<std::string>("micphone_name",
                                       micphone_name_);
  this->declare_parameter<std::string>("audio_pub_topic_name",
                                       audio_pub_topic_name_);
  this->declare_parameter<std::string>("asr_pub_topic_name",
                                       asr_pub_topic_name_);
  this->declare_parameter<std::string>("tts_sub_topic_name",
                                       tts_sub_topic_name_);
  this->declare_parameter<std::string>("tts_config_path",
                                       tts_config_path_);
  this->declare_parameter<std::string>("asr_model_path",
                                       asr_model_path_);
  this->declare_parameter<std::string>("kws_config_path",
                                       kws_config_path_);
  continuous_wake_mode_ = declare_parameter<bool>("continuous_wake_mode", false);
  this->declare_parameter<bool>("wait_for_llm",
                                       wait_for_llm_);
  // 扬声器音量 0~100（默认 100 = 和以前一样满音量）
  this->declare_parameter<int>("speaker_volume", speaker_volume_);
  // 等哪个大模型节点上线才开麦（本地 qwen 是 /llamacpp_node，云端是 /voice_cloud_llm）
  this->declare_parameter<std::string>("llm_node_name", llm_node_name_);
  // TTS 引擎：matcha（sherpa-onnx，默认）/ speech_agent（思必驰 xtts 离线引擎）
  this->declare_parameter<std::string>("tts_engine", tts_engine_);
  this->declare_parameter<std::string>("asr_engine", asr_engine_);
  this->declare_parameter<std::string>("asr_sdk_root", asr_sdk_root_);
  this->declare_parameter<int>("asr_warmup_delay", asr_warmup_delay_);
  this->declare_parameter<int>("asr_min_free_mb", asr_min_free_mb_);
  this->declare_parameter<int>("end_silence_ms", end_silence_ms_);
  this->declare_parameter<std::string>("tts_sdk_root", tts_sdk_root_);
  this->declare_parameter<std::string>("tts_voice", tts_voice_);
  this->declare_parameter<std::string>("tts_voice_en", tts_voice_en_);
  this->declare_parameter<bool>("tts_auto_lang", tts_auto_lang_);
  this->declare_parameter<int>("tts_speed", tts_speed_);
  this->declare_parameter<int>("tts_pitch", tts_pitch_);

  this->get_parameter<std::string>("micphone_name",
                                   micphone_name_);
  this->get_parameter<std::string>("audio_pub_topic_name",
                                   audio_pub_topic_name_);
  this->get_parameter<std::string>("asr_pub_topic_name",
                                   asr_pub_topic_name_);
  this->get_parameter<std::string>("tts_sub_topic_name",
                                   tts_sub_topic_name_);
  this->get_parameter<std::string>("tts_config_path",
                                   tts_config_path_);
  this->get_parameter<std::string>("asr_model_path",
                                   asr_model_path_);
  this->get_parameter<std::string>("kws_config_path",
                                   kws_config_path_);
  this->get_parameter<bool>("wait_for_llm",
                                       wait_for_llm_);
  int speaker_volume_param = speaker_volume_;
  this->get_parameter<int>("speaker_volume", speaker_volume_param);
  SetSpeakerVolume(speaker_volume_param);
  this->get_parameter<std::string>("llm_node_name", llm_node_name_);
  this->get_parameter<std::string>("tts_engine", tts_engine_);
  this->get_parameter<std::string>("asr_engine", asr_engine_);
  this->get_parameter<std::string>("asr_sdk_root", asr_sdk_root_);
  this->get_parameter<int>("asr_warmup_delay", asr_warmup_delay_);
  this->get_parameter<int>("asr_min_free_mb", asr_min_free_mb_);
  this->get_parameter<int>("end_silence_ms", end_silence_ms_);
  this->get_parameter<std::string>("tts_sdk_root", tts_sdk_root_);
  this->get_parameter<std::string>("tts_voice", tts_voice_);
  this->get_parameter<std::string>("tts_voice_en", tts_voice_en_);
  this->get_parameter<bool>("tts_auto_lang", tts_auto_lang_);
  this->get_parameter<int>("tts_speed", tts_speed_);
  this->get_parameter<int>("tts_pitch", tts_pitch_);


  
  int err_code = 0;
  std::stringstream ss;
  ss << "Parameter:"
     << "\n micphone_name: " << micphone_name_
     << "\n audio_pub_topic_name: " << audio_pub_topic_name_
     << "\n asr_pub_topic_name: " << asr_pub_topic_name_
     << "\n asr_model_path_: " << asr_model_path_
     << "\n tts_sub_topic_name: " << tts_sub_topic_name_;
  RCLCPP_WARN(rclcpp::get_logger("audio_io"), "%s", ss.str().c_str());
}

HBAudioIo::~HBAudioIo() { DeInit(); }


int HBAudioIo::Init() {
  // 断句时间初值在这里落一次：构造函数里那次（speech_engine Init 之后）实测
  // 打不出日志、像是没生效，这里再落一次，保证配置里的值一定会应用。
  speech_engine::Instance()->set_end_silence_ms(end_silence_ms_);
  RCLCPP_INFO(rclcpp::get_logger("audio_io"), "init to capture audio");
  micphone_device_ = alsa_device_allocate();
  if (!micphone_device_) {
    RCLCPP_INFO(rclcpp::get_logger("audio_io"), "open mic device fail");
    return -1;
  }

  /* init micphone device*/
  micphone_device_->name = const_cast<char *>(micphone_name_.c_str());
  micphone_device_->format = SND_PCM_FORMAT_S16;
  micphone_device_->direct = SND_PCM_STREAM_CAPTURE;
  micphone_device_->rate = micphone_rate_;
  micphone_device_->channels = micphone_chn_;
  micphone_device_->buffer_time = micphone_buffer_time_;
  micphone_device_->nperiods = micphone_nperiods_;
  micphone_device_->period_size = micphone_period_size_;
  int ret = alsa_device_init(micphone_device_);
  if (ret < 0) {
    RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                 "alsa device micphone init fail, ret=%d", ret);
    return -1;
  }

  // 加载 TTS：默认 matcha；配置成 speech_agent 时用思必驰离线引擎。
  // 引擎挂了不能让整条语音链路挂，所以初始化失败就退回 matcha。
  tts_engine_speech_agent_ = false;
  if (tts_engine_ == "speech_agent") {
    if (speech_agent_tts_.Init(tts_sdk_root_, tts_voice_, tts_speed_, tts_pitch_,
                               100)) {
      tts_engine_speech_agent_ = true;
      RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                  "TTS 引擎: speech_agent（思必驰 xtts，音色 %s，速度 %d，音调 %d，"
                  "英文音色 %s，自动切语言 %s）",
                  tts_voice_.c_str(), tts_speed_, tts_pitch_,
                  tts_auto_lang_ && !tts_voice_en_.empty() ? tts_voice_en_.c_str() : "关",
                  tts_auto_lang_ ? "开" : "关");
    } else {
      RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                   "TTS 引擎 speech_agent 初始化失败，退回 matcha：%s",
                   speech_agent_tts_.last_error().c_str());
    }
  }
  if (!tts_engine_speech_agent_) {
    sherpa_tts_.Init(micphone_name_, tts_config_path_);
    RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                "TTS 引擎: matcha（sherpa-onnx）");
  }

  // 识别引擎：默认 sense-voice；配置成 speech_agent 时用思必驰离线引擎。
  // 思必驰引擎光初始化就要 50s 左右、常驻 1GB，所以放后台线程加载：
  // 加载完之前的每一句仍由 sense-voice 兜着，用户不会觉得"说话没反应"。
  // 就绪信号（transient_local：晚订阅的 voice_web 也能拿到最后一次状态）
  asr_ready_publisher_ = this->create_publisher<std_msgs::msg::Bool>(
      "asr_ready", rclcpp::QoS(1).transient_local());
  voice_ready_publisher_ = this->create_publisher<std_msgs::msg::Bool>(
      "voice_ready", rclcpp::QoS(1).transient_local());
  // 耗时上报：网页把这三个数字（ASR / 大模型 / TTS）放进回复气泡
  asr_cost_publisher_ = this->create_publisher<std_msgs::msg::Int32>("asr_cost_ms", 10);
  tts_cost_publisher_ = this->create_publisher<std_msgs::msg::Int32>("tts_cost_ms", 10);
  auto publish_asr_ready = [this](bool ready) {
    std_msgs::msg::Bool msg;
    msg.data = ready;
    asr_ready_publisher_->publish(msg);
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "asr_ready -> %s",
                ready ? "true" : "false");
  };
  if (asr_engine_ == "speech_agent") {
    speech_engine::Instance()->SetSpeechAgentAsr(&speech_agent_asr_);
    asr_init_done_ = false;
    asr_thread_ = std::thread([this, publish_asr_ready]() {
      // 先等音频/大模型安顿下来（可配 asr_warmup_delay，默认 45s）
      for (int i = 0; i < asr_warmup_delay_ && !asr_init_cancel_.load(); ++i) {
        std::this_thread::sleep_for(std::chrono::seconds(1));
      }
      if (asr_init_cancel_.load()) {
        asr_init_done_ = true;
        publish_asr_ready(false);
        return;
      }
      // 内存闸门：不够就先不加载，等内存回来再试。
      // 以前的问题：① 只在加载前看一眼，内存一直不够就永久退回 sense-voice；
      // ② 日志只有"内存不足"一句，实测值不可见——压测里出现过 available
      //    1546MB（< 阈值 1800MB）却照样加载成功的情况，无从解释。
      // 现在每次都把实测值打出来，并按 MB_ASR_GUARD_RETRIES 轮询重试。
      auto read_avail_mb = []() -> long {
        long mb = 0;
        if (FILE *fp = fopen("/proc/meminfo", "r")) {
          char line[256];
          while (fgets(line, sizeof(line), fp)) {
            if (strncmp(line, "MemAvailable:", 13) == 0) {
              mb = atol(line + 13) / 1024;
              break;
            }
          }
          fclose(fp);
        }
        return mb;
      };
      const int kMaxGuardAttempts = [] {
        const char *v = getenv("MB_ASR_GUARD_RETRIES");
        int n = v ? atoi(v) : 6;
        return n < 1 ? 1 : (n > 60 ? 60 : n);
      }();
      bool engine_loaded = false;
      long last_avail_mb = 0;
      for (int attempt = 1; attempt <= kMaxGuardAttempts && !asr_init_cancel_.load(); ++attempt) {
        last_avail_mb = read_avail_mb();
        const bool pass = (asr_min_free_mb_ <= 0) || (last_avail_mb >= asr_min_free_mb_);
        RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                    "ASR 内存闸门: available=%ld MB / 阈值=%d MB -> %s（第 %d/%d 次）",
                    last_avail_mb, asr_min_free_mb_, pass ? "放行" : "等待",
                    attempt, kMaxGuardAttempts);
        if (!pass) {
          publish_asr_ready(false);
          for (int i = 0; i < 20 && !asr_init_cancel_.load(); ++i) {
            std::this_thread::sleep_for(std::chrono::seconds(1));
          }
          continue;
        }
        if (speech_agent_asr_.Init(asr_sdk_root_)) {
          RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                      "ASR 引擎就绪: speech_agent（思必驰，sdk=%s，available=%ld MB）",
                      asr_sdk_root_.c_str(), last_avail_mb);
          publish_asr_ready(true);
          SelftestFeedWav();
          engine_loaded = true;
        } else {
          RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                       "ASR 引擎 speech_agent 初始化失败，继续用 sense-voice：%s",
                       speech_agent_asr_.last_error().c_str());
          publish_asr_ready(false);
        }
        break;
      }
      if (!engine_loaded && !asr_init_cancel_.load()) {
        RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                     "内存始终不足（最后一次 available=%ld MB < %d MB），"
                     "本次不加载思必驰识别，继续用 sense-voice（可用参数 asr_min_free_mb 放宽）",
                     last_avail_mb, asr_min_free_mb_);
      }
      asr_init_done_ = true;
      // 大模型可能早就上线了（那时因为引擎没就绪被压住），这里补开麦
      // 静音期间虽然没往下喂，但引擎的 VAD 队列/预录环里可能还压着
      // 静音之前的音频（实测会出现：开麦瞬间就把上一轮的问题又"识别"
      // 一遍，然后自己接一轮）。开麦前先清一遍，只保留开麦之后的声音。
      speech_engine::Instance()->flush();
      speech_agent_asr_.Reset();
      // 正在播音就别开麦：否则会把大模型自己的话当成用户说话（播完
      // FinishPlayback 会正常开麦，不用这里抢）
      if (!exiting_ && !playing_.load()) OpenMic();
      if (playing_.load()) {
        RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                    "识别引擎加载完成；正在播音，播完再开麦");
      } else {
        RCLCPP_WARN(rclcpp::get_logger("audio_io"), "麦克风已打开（识别引擎加载完成）");
      }
    });
    RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                "ASR 引擎: speech_agent（思必驰，后台加载中，加载完之前的识别仍走 sense-voice）");
  } else {
    publish_asr_ready(true);   // 内置 sense-voice：一上电就能听
    if (getenv("MB_ASR_SELFTEST_WAV") != nullptr) SelftestFeedWav();
  }

  RCLCPP_WARN_STREAM(rclcpp::get_logger("audio_io"),
    "asr_model_path_ is [" << asr_model_path_ << "]");
  const char *root = std::getenv("MB_VTN_ROOT");
  kws_hit_pub_ = create_publisher<std_msgs::msg::String>("/voice/kws_hit", 10);
  vtn_active_ = vtn_.Start(root && *root ? root : kws_config_path_,
                           [this](const std::string &word) { OnKeyword(word); });
  if (vtn_active_) {
    RCLCPP_WARN(get_logger(), "[KWS] VTN 流式关键词已启用");
  } else {
    RCLCPP_ERROR(get_logger(), "[KWS] VTN 初始化失败，唤醒与命令词不可用，无备用引擎");
  }
  speech_engine::Instance()->Init(asr_model_path_, std::bind(&HBAudioIo::PubASRDataFunc, this, std::placeholders::_1));
   speech_engine::Instance()->set_end_silence_ms(end_silence_ms_);
  // VAD 一触发就点思考灯：等 ASR 出字才亮的话，说完到有反馈之间要黑 2~3 秒。
  // 这段音频最后没用上（太短/没字/被过滤）再由 discard 回调收回常亮蓝。
  speech_engine::Instance()->SetVadTriggerCallback([this]() {
    if (!publish_ || (continuous_wake_mode_ && !wake_once_)) return;
    SetThinkLamp(true);    // 开口这一刻就亮，不等 ASR 出字
  });
  speech_engine::Instance()->SetVadDiscardCallback([this]() {
    SetThinkLamp(false);   // 这句最后没交给大模型，灯收回待机
  });
  // system("rm ./*.pcm -rf");
  if (save_audio_) {
    audio_infile_.open("./audio_in.pcm",
                       std::ios::app | std::ios::out | std::ios::binary);
  }
  msg_publisher_ = this->create_publisher<audio_msg::msg::SmartAudioData>(
      audio_pub_topic_name_, 10);
  asr_msg_publisher_ = this->create_publisher<std_msgs::msg::String>(asr_pub_topic_name_, 10);
  volume_subscriber_ = this->create_subscription<std_msgs::msg::Int32>(
      "speaker_volume", 10,
      [this](const std_msgs::msg::Int32::SharedPtr msg) {
        SetSpeakerVolume(msg->data);
      });
  tts_msg_subscriber_ = this->create_subscription<std_msgs::msg::String>(tts_sub_topic_name_, 100, std::bind(&HBAudioIo::TTSMsgCallback, this, std::placeholders::_1));
  // 语音对话页的声音条：音色/语速/音调在线改，下一句就生效
  tts_config_subscriber_ = this->create_subscription<std_msgs::msg::String>(
      "tts_config", 10, std::bind(&HBAudioIo::OnTtsConfig, this, std::placeholders::_1));
  asr_config_subscriber_ = this->create_subscription<std_msgs::msg::String>(
      "asr_config", 10, std::bind(&HBAudioIo::OnAsrConfig, this, std::placeholders::_1));
  
  if(wait_for_llm_ == true){
    status_service_ = this->create_service<std_srvs::srv::Trigger>("audio_status", std::bind(&HBAudioIo::StatusServiceHandle, this, std::placeholders::_1, std::placeholders::_2));
    timer_ = this->create_wall_timer(std::chrono::duration<double>(1.0), std::bind(&HBAudioIo::CheckLLMNodeExistence, this));
  } else {
    llm_node_init_ = true;
    micphone_stop_ = false;
  }
  
  
  // 语音总开关：常驻时靠它决定"要不要真的干活"
  voice_srv_ = this->create_service<std_srvs::srv::SetBool>(
      "voice_enable",
      [this](const std::shared_ptr<std_srvs::srv::SetBool::Request> req,
             std::shared_ptr<std_srvs::srv::SetBool::Response> res) {
        voice_disabled_.store(!req->data);
        if (!req->data) speech_engine::Instance()->flush();
        RCLCPP_WARN(rclcpp::get_logger("audio_io"), "voice_enable -> %s",
                    req->data ? "on" : "off");
        res->success = true;
        res->message = req->data ? "voice on" : "voice off";
      });

  // 页面以音频节点确认的模式为准，避免配置落盘却未生效。
  wake_mode_pub_ = create_publisher<std_msgs::msg::Bool>(
      "/voice/wake_required", rclcpp::QoS(1).transient_local().reliable());
  auto publish_mode = [this]() {
    std_msgs::msg::Bool state;
    state.data = continuous_wake_mode_.load();
    wake_mode_pub_->publish(state);
  };
  wake_mode_srv_ = create_service<std_srvs::srv::SetBool>(
      "/voice/set_wake_required",
      [this, publish_mode](const std::shared_ptr<std_srvs::srv::SetBool::Request> req,
                          std::shared_ptr<std_srvs::srv::SetBool::Response> res) {
        std::lock_guard<std::mutex> guard(wake_mode_mutex_);
        if (req->data && !vtn_active_) {
          res->success = false;
          res->message = "唤醒引擎不可用，请先检查思必驰 VTN";
          return;
        }
        if (continuous_wake_mode_.load() != req->data) {
          // 清掉旧模式的半句和唤醒许可。正在播放或等回复时不碰播放队列。
          wake_once_ = false;
          continuous_wake_mode_.store(req->data);
          const bool was_asleep = !publish_.exchange(true);
          if (!micphone_stop_ && !voice_disabled_ && !playing_) {
            speech_engine::Instance()->flush();
            speech_agent_asr_.Reset();
            SetThinkLamp(false);
#ifdef USE_LIGHT_CONTROL
            if (was_asleep) lamp.set_all_same_color(0, 0, 255);
#endif
          }
          RCLCPP_WARN(get_logger(), "[KWS] 实时切换：%s", req->data ? "每轮唤醒" : "直接对话");
        }
        publish_mode();
        res->success = true;
      });
  publish_mode();

  interrupt_srv_ = this->create_service<std_srvs::srv::Trigger>(
      "tts_interrupt",
      [this](const std::shared_ptr<std_srvs::srv::Trigger::Request>,
             std::shared_ptr<std_srvs::srv::Trigger::Response> res) {
        InterruptPlayback();
        res->success = true;
        res->message = "interrupted";
      });

  is_init_ = true;
  
  RCLCPP_WARN(rclcpp::get_logger("audio_io"), "init success");
  return 0;
}

void HBAudioIo::SelftestFeedWav() {
  const char *path = getenv("MB_ASR_SELFTEST_WAV");
  if (path == nullptr || path[0] == '\0') return;
  std::string wav_path = path;
  if (selftest_thread_.joinable()) return;
  selftest_thread_ = std::thread([this,wav_path]() {
    // 等 1s：让麦克风/大模型那条线先跑起来，日志顺序也好读
    std::this_thread::sleep_for(std::chrono::seconds(1));
    FILE *f = fopen(wav_path.c_str(), "rb");
    if (f == nullptr) {
      RCLCPP_ERROR(rclcpp::get_logger("audio_io"), "自测：打不开 %s", wav_path.c_str());
      return;
    }
    std::vector<int16_t> pcm;
    fseek(f, 12, SEEK_SET);   // 跳过 RIFF<size>WAVE
    char id[4];
    int32_t sz = 0;
    while (fread(id, 1, 4, f) == 4 && fread(&sz, 4, 1, f) == 1) {
      if (memcmp(id, "data", 4) == 0) {
        pcm.resize(sz / 2);
        size_t got = fread(pcm.data(), 1, sz, f);
        pcm.resize(got / 2);
        break;
      }
      fseek(f, sz, SEEK_CUR);
    }
    fclose(f);
    if (pcm.empty()) {
      RCLCPP_ERROR(rclcpp::get_logger("audio_io"), "自测：%s 里没有 PCM", wav_path.c_str());
      return;
    }
    RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                "自测：把 %s（%.2fs）按 20ms 一帧灌进识别链路",
                wav_path.c_str(), pcm.size() / 16000.0);
    // 注入帧长可配：默认 320（20ms），压测时可设 640/800 对齐生产里送进 VAD 的包长
    size_t frame = 320;
    if (const char *fs = getenv("MB_ASR_SELFTEST_FRAME")) {
      int v = atoi(fs);
      if (v < 160) v = 160;
      if (v > 4000) v = 4000;
      frame = (size_t)v;
    }
    int repeat = 1;
    if (const char *r = getenv("MB_ASR_SELFTEST_REPEAT")) repeat = std::max(1, atoi(r));
    for (int round = 0; round < repeat; ++round) {
    if (round > 0) std::this_thread::sleep_for(std::chrono::milliseconds(1500));
    auto t0 = std::chrono::steady_clock::now();
    for (size_t off = 0; off < pcm.size(); off += frame) {
      if (selftest_stop_) return;
      const size_t n = std::min(frame, pcm.size() - off);
      // 和麦克风那条线保持同样的幅度（麦克风那边乘 2.5）
      auto vec = std::make_shared<std::vector<double>>();
      vec->reserve(n);
      for (size_t i = 0; i < n; ++i) vec->push_back(pcm[off + i] * 2.5);
      if (vtn_active_) {
        std::vector<double> raw(pcm.begin()+off, pcm.begin()+off+n);
        FeedKeyword(raw.data(), raw.size());
      }
      if (publish_ && !micphone_stop_ && !voice_disabled_ && (!continuous_wake_mode_ || wake_once_))
        speech_engine::Instance()->send_data(vec);
      // 按真实时间推进：frame 个样本在 16kHz 下就是 frame/16 毫秒；
      // MB_ASR_SELFTEST_SLEEP_MS 可覆盖（压测里用来制造 backlog：sleep 小于真实时长
      // 就是超实时灌入，能稳定复现「SDK 积压 → finish 踩堆 → bad_alloc」）
      long pause_ms = (long)frame / 16;
      if (const char *sl = getenv("MB_ASR_SELFTEST_SLEEP_MS")) pause_ms = atoi(sl);
      if (pause_ms < 0) pause_ms = 0;
      std::this_thread::sleep_for(std::chrono::milliseconds(pause_ms));
    }
    auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                  std::chrono::steady_clock::now() - t0).count();
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "自测：第 %d/%d 遍灌完 %zu 采样，用时 %ld ms",
                round + 1, repeat, pcm.size(), (long)ms);
    }
  });
}

int HBAudioIo::DeInit() {
  RCLCPP_INFO(rclcpp::get_logger("audio_io"), "deinit");
  selftest_stop_ = true;
  asr_init_cancel_ = true;
  vtn_.Stop();
  if (!is_init_) return 0;
  if (!micphone_device_) return -1;
  if (micphone_device_) {
    alsa_device_deinit(micphone_device_);
    alsa_device_free(micphone_device_);
    micphone_device_ = nullptr;
  }
  speech_engine::Instance()->Stop();
  speech_engine::Instance()->DeInit();
  // ASR 在独立进程 asr_worker 里。先 Shutdown 把它杀掉并唤醒
  // 可能正卡在 Init() 里的加载线程，再 join。
  asr_init_cancel_ = true;
  speech_agent_asr_.Shutdown();
  if (asr_thread_.joinable()) asr_thread_.join();
  if (selftest_thread_.joinable()) selftest_thread_.join();
  // 思必驰 TTS 的 sa_destroy 在停服务时实测会 abort：
  //   terminate called without an active exception（SDK 内部线程对象没 join）
  // 它抛在 SDK 里，接不住；进程马上要退出，所以直接放弃 SDK 侧清理，
  // 只把 OURS 的线程/子进程收干净（ASR worker 已在上一步杀掉）。
  speech_agent_tts_.SkipSdkTeardown();
  if (audio_infile_.is_open()) {
    audio_infile_.close();
  }
  if (audio_sdk_.is_open()) {
    audio_sdk_.close();
  }
  return 0;
}


int HBAudioIo::Run() {
  if (!is_init_) {
    RCLCPP_ERROR(rclcpp::get_logger("audio_io"), "HBAudioIo not init.");
    return -1;
  }
  // 音频链路（采集/VAD/ASR/播放）提高调度优先级，避免被大模型抢占导致 XRUN
  setpriority(PRIO_PROCESS, 0, -10);

  speech_engine::Instance()->Start();

  //麦克风采集线程
  auto capture_task = std::make_shared<std::thread>(
      std::bind(&HBAudioIo::MicphoneGetThread, this));
  //TTS线程 
  auto tts_task = std::make_shared<std::thread>(
      std::bind(&HBAudioIo::TTSThread, this));
  //扬声器播放线程
  auto speaker_task = std::make_shared<std::thread>(
      std::bind(&HBAudioIo::SpeakerThread, this));

  // 创建并运行执行器
  rclcpp::executors::SingleThreadedExecutor exec;
  exec.add_node(this->get_node_base_interface());
  exec.spin();
  // 退出时关闭线程
  if (capture_task && capture_task->joinable()) {
    std::unique_lock<std::mutex> micphone_lock(micphone_mtx_);
    micphone_stop_ = false;
    exiting_ = true;
    micphone_lock.unlock();
    micphone_cv_.notify_one();

    std::unique_lock<std::mutex> llm_node_init_lock(llm_node_init_mtx_);
    llm_node_init_ = true;
    llm_node_init_lock.unlock();
    llm_node_init_cv_.notify_all();
    
    capture_task->join();
    capture_task.reset();
  }
  if (speaker_task && speaker_task->joinable()) {
    std::unique_lock<std::mutex> playback_queue_lock(playback_queue_mtx_);
    while (!playback_queue_.empty()) {
        playback_queue_.pop();
    }
    exiting_ = true;
    playback_queue_lock.unlock();
    playback_queue_cv_.notify_one();
    speaker_task->join();
    speaker_task.reset();
  }
  if (tts_task && tts_task->joinable()) {
    std::unique_lock<std::mutex> tts_queue_lock(tts_queue_mtx_);
    while (!tts_data_queue_.empty()) {
        tts_data_queue_.pop();
    }
    exiting_ = true;
    tts_queue_lock.unlock();
    tts_queue_cv_.notify_one();

    std::unique_lock<std::mutex> llm_node_init_lock(llm_node_init_mtx_);
    llm_node_init_ = true;
    llm_node_init_lock.unlock();
    llm_node_init_cv_.notify_all();
    
    tts_task->join();
    tts_task.reset();
  }
  return 0;
}

//麦克风线程
int HBAudioIo::MicphoneGetThread() {
  RCLCPP_WARN(rclcpp::get_logger("audio_io"), "start to capture audio");
  if (!micphone_device_) {
    RCLCPP_ERROR(rclcpp::get_logger("audio_io"), "micphone device is null");
    return -1;
  }
  int ret = -1;
  snd_pcm_sframes_t frames;
  frames = micphone_device_->period_size;
  int buffer_size = snd_pcm_frames_to_bytes(micphone_device_->handle, frames);
  char *buffer = new char[buffer_size];

  auto vec_ptr = std::make_shared<std::vector<double>>();
  vec_ptr->reserve(4096);
  const bool kStressMuteMic = (getenv("MB_STRESS_MUTE_MIC") != nullptr);
  int num = 0;
  std::vector<double> kws_samples;
  kws_samples.reserve(512);
  // 静音仅丢帧，不停 PCM。分开记录调度间隔、ALSA 错误和无数据超时。
  using Clock = std::chrono::steady_clock;
  auto last_loop = Clock::now();
  auto last_read = last_loop;
  int failures = 0;
  auto start_capture = [&]() {
    auto *cap = micphone_device_->handle;
    snd_pcm_drop(cap);
    int rc = snd_pcm_prepare(cap);
    if (rc >= 0) rc = snd_pcm_start(cap);
    if (rc < 0) RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                             "采集启动失败: %s", snd_strerror(rc));
    last_read = Clock::now();
    return rc >= 0;
  };
  // 采集流要显式 start（改成"avail 够了才 read"之后，read 不再负责启动流），
  // 但**不能在场外提前 start**：等大模型节点上线的那几十秒没人读 ALSA，
  // ring buffer 必然撑爆成 XRUN，开机就会报一次假的"采集流停了"。
  bool stream_started = false;
  while (rclcpp::ok()) {
    {
      //等待大模型启动
      std::unique_lock<std::mutex> llm_node_init_lock(llm_node_init_mtx_);
      llm_node_init_cv_.wait(llm_node_init_lock, [this] { return llm_node_init_ || exiting_;});
      llm_node_init_lock.unlock();
      if (exiting_) break;
      if (!micphone_device_) break;
      if (failures >= 3) {
        // 仅连续三次恢复后仍读不到帧才升级为重开；成功读一次即清零。
        alsa_device_deinit(micphone_device_);
        if (alsa_device_init(micphone_device_) < 0 || !micphone_device_->handle) {
          RCLCPP_ERROR(rclcpp::get_logger("audio_io"), "重开麦克风失败，2s 后重试");
          std::this_thread::sleep_for(std::chrono::seconds(2));
          continue;
        }
        frames = micphone_device_->period_size;
        const int need = snd_pcm_frames_to_bytes(micphone_device_->handle, frames);
        if (need > buffer_size) {
          delete[] buffer;
          buffer = new char[need];
          buffer_size = need;
        }
        failures = 0;
        stream_started = false;
        RCLCPP_WARN(rclcpp::get_logger("audio_io"), "连续恢复失败，已重开麦克风");
      }
      auto *cap = micphone_device_->handle;
      if (!stream_started) {
        stream_started = start_capture();
        last_loop = Clock::now();
        if (!stream_started) {
          ++failures;
          std::this_thread::sleep_for(std::chrono::milliseconds(50));
          continue;
        }
      }
      const auto now = Clock::now();
      const auto gap = std::chrono::duration_cast<std::chrono::milliseconds>(now - last_loop).count();
      last_loop = now;
      if (gap >= 60) {
        RCLCPP_WARN(rclcpp::get_logger("audio_io"), "采集循环间隔 %ldms，PCM=%s",
                    static_cast<long>(gap), snd_pcm_state_name(snd_pcm_state(cap)));
      }
      const auto idle = std::chrono::duration_cast<std::chrono::milliseconds>(now - last_read).count();
      const bool muted = micphone_stop_.load() || voice_disabled_.load();
      const auto avail = snd_pcm_avail_update(cap);
      const bool readable = avail >= frames;
      ret = readable ? alsa_device_read(micphone_device_, buffer, frames) :
                       (avail < 0 ? static_cast<int>(avail) : 0);
      if (ret <= 0) {
        const bool transient = ret == 0 || ret == -EAGAIN || ret == -EINTR;
        if (transient && idle < 1000) {
          std::this_thread::sleep_for(std::chrono::milliseconds(5));
          continue;
        }
        ++failures;
        RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                    "采集恢复 cause=%s op=%s rc=%d state=%s idle=%ldms gap=%ldms muted=%d attempt=%d",
                    transient ? "timeout" : ret == -EPIPE ? "XRUN" :
                    ret == -ESTRPIPE ? "suspend" : "error", readable ? "read" : "avail",
                    ret, snd_pcm_state_name(snd_pcm_state(cap)), static_cast<long>(idle),
                    static_cast<long>(gap), int(muted), failures);
        // 短暂溢出不清空正在识别的句子；长断流才丢弃过期上下文。
        if (idle >= 1000) speech_engine::Instance()->flush();
        if (ret == -ESTRPIPE && snd_pcm_resume(cap) == 0) {
          last_read = Clock::now();
        } else {
          stream_started = false;
        }
        continue;
      }
      last_read = Clock::now();
      failures = 0;
      // 独立于 VAD 和 ASR 静音门控；沿用真人测评的左声道原始幅度。
      if (vtn_active_ && !kStressMuteMic && !voice_disabled_ && (!muted || playing_)) {
        const auto *pcm = reinterpret_cast<const int16_t *>(buffer);
        kws_samples.resize(ret);
        for (int i=0; i<ret; ++i) kws_samples[i] = pcm[2*i];
        FeedKeyword(kws_samples.data(), kws_samples.size());
      }
      // 逐轮唤醒时，唤醒前只给 VTN 送音频，不启动 VAD、思考灯和 ASR。
      if (muted || micphone_stop_.load() || voice_disabled_.load() || !publish_ ||
          (continuous_wake_mode_ && !wake_once_)) {
        num = 0;
        vec_ptr->clear();
        continue;
      }
      audio_num_++;
      const int data_audio_size = ret;  // 短读时只处理实际返回的帧
      int16_t *src_ptr = (int16_t *)buffer;

      // 麦克风电平打点 + 无信号看门狗：「说了没反应，也不报错」时，先要能分清
      // 是"设备送进来就是静音"还是"VAD 不触发"。电平是读出来的原始 int16。
      static long mic_stat_last_ms = 0;
      static long mic_peak = 0;
      static long mic_zero_since_ms = 0;
      static long mic_warn_last_ms = 0;
      {
        int peak = 0;
        for (int i = 0; i < data_audio_size; ++i) {
          const int v = src_ptr[i * 2];
          const int a = v < 0 ? -v : v;
          if (a > peak) peak = a;
        }
        if (peak > mic_peak) mic_peak = peak;
        const long now_ms = static_cast<long>(std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count());
        if (peak > 32) {
          mic_zero_since_ms = 0;
        } else if (mic_zero_since_ms == 0) {
          mic_zero_since_ms = now_ms;
        }
        if (getenv("MB_ASR_DEBUG") != nullptr &&
            (mic_stat_last_ms == 0 || now_ms - mic_stat_last_ms >= 2000)) {
          if (mic_stat_last_ms != 0) {
            fprintf(stdout, "MICSTAT\tpeak=%ld\talsa_num=%d\n", mic_peak, audio_num_);
            fflush(stdout);
          }
          mic_stat_last_ms = now_ms;
          mic_peak = 0;
        }
        // 开着麦却持续 15s 一点信号都没有：大概率设备/通路出了问题，别静默
        if (mic_zero_since_ms > 0 && now_ms - mic_zero_since_ms >= 15000 &&
            now_ms - mic_warn_last_ms >= 15000) {
          mic_warn_last_ms = now_ms;
          RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                      "麦克风已 %.0f 秒无任何信号（电平≈0），检查设备/增益/静音开关",
                      (now_ms - mic_zero_since_ms) / 1000.0);
        }
      }

      for (int i = 0; i < data_audio_size; i++) {
        vec_ptr->push_back((double)(src_ptr[i * 2])*2.5);
      }
      if(num % 4 == 0){
        // 把包长对齐到 160 样本（10ms）的整数倍再送。注：反汇编 libasr_sdk.so 的
        // AsrSession::write_audio 可确认它内部是按 1280 字节（640 样本 / 40ms）切帧、
        // 且自己会攒余数，所以对齐不是崩溃的根因（实测改了对齐仍会崩）；这里保持
        // 对齐只是让 VAD/ASR 两侧的包边界干净、便于复现与比对。
        static constexpr size_t kAlignSamples = 160;
        const size_t n = vec_ptr->size() - (vec_ptr->size() % kAlignSamples);
        if (n > 0) {
          // MB_STRESS_MUTE_MIC=1：压测时把真实麦克风这条线掐掉（只为可重复，
          // 结果发布/页面都不受影响），音频由 SelftestFeedWav 注入
          if (!kStressMuteMic) {
            auto out = std::make_shared<std::vector<double>>(
                vec_ptr->begin(), vec_ptr->begin() + n);
            speech_engine::Instance()->send_data(out);
          }
          vec_ptr->erase(vec_ptr->begin(), vec_ptr->begin() + n);
        }
        num = 0;
      }
      if (save_audio_ && audio_infile_.is_open()) {
        audio_infile_.write(buffer, buffer_size / 2);
      }
      num++;
    }
  }
  RCLCPP_WARN(rclcpp::get_logger("audio_io"), "stop capture audio");
  delete[] buffer;

  return 0;
}

// UTF-8 字符数（中文 1 字 = 3 字节，不能用 std::string::size() 判断字数）
static size_t utf8_length(const std::string &s) {
  size_t n = 0;
  for (size_t i = 0; i < s.size();) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    if ((c & 0x80) == 0) i += 1;
    else if ((c & 0xE0) == 0xC0) i += 2;
    else if ((c & 0xF0) == 0xE0) i += 3;
    else i += 4;
    ++n;
  }
  return n;
}

// 只保留中文/字母/数字，避免标点、空格影响相似度比较
static std::vector<std::string> text_chars(const std::string &s) {
  std::vector<std::string> out;
  for (size_t i = 0; i < s.size();) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    size_t len = 1;
    if ((c & 0x80) == 0) len = 1;
    else if ((c & 0xE0) == 0xC0) len = 2;
    else if ((c & 0xF0) == 0xE0) len = 3;
    else len = 4;
    if (i + len > s.size()) break;
    std::string ch = s.substr(i, len);
    i += len;
    if (len == 1) {
      if (isalnum(static_cast<unsigned char>(ch[0]))) out.push_back(ch);
    } else {
      // 中文/日韩等：只保留 CJK 区间（U+4E00-U+9FFF）
      if (len == 3) {
        unsigned cp = ((static_cast<unsigned char>(ch[0]) & 0x0F) << 12) |
                      ((static_cast<unsigned char>(ch[1]) & 0x3F) << 6) |
                      (static_cast<unsigned char>(ch[2]) & 0x3F);
        if (cp >= 0x4E00 && cp <= 0x9FFF) out.push_back(ch);
      }
    }
  }
  return out;
}

// 纯英文时按"词"切（小写字母/数字连成的串），供回声比对用
static std::vector<std::string> text_words(const std::string &s) {
  std::vector<std::string> out;
  std::string cur;
  for (unsigned char c : s) {
    if (std::isalnum(c)) {
      cur.push_back(static_cast<char>(std::tolower(c)));
    } else if (!cur.empty()) {
      out.push_back(cur);
      cur.clear();
    }
  }
  if (!cur.empty()) out.push_back(cur);
  return out;
}

static bool has_cjk(const std::vector<std::string> &chars) {
  for (const auto &ch : chars) {
    if (ch.size() > 1) return true;  // 多字节字只剩 CJK 区间，见 text_chars
  }
  return false;
}

static double text_similarity(const std::string &a, const std::string &b) {
  auto ca = text_chars(a);
  auto cb = text_chars(b);
  if (ca.empty() || cb.empty()) return 0.0;
  // 两边都是纯英文：按词比，不要按字母比。
  // 中文字色读英文时，任意两句英文的字母重合度都在 0.6 上下
  // （'please introduce shenzhen' 对 'Is there anything I can help you with'
  // 就是 0.61），按字母比会把用户每句英文都判成"自己听到自己"丢掉——
  // 表现就是问英文没文字也没声音，而说 hello 这种短词反而正常。
  if (!has_cjk(ca) && !has_cjk(cb)) {
    auto wa = text_words(a);
    auto wb = text_words(b);
    if (wa.empty() || wb.empty()) return 0.0;
    std::multiset<std::string> wpool(wb.begin(), wb.end());
    size_t wh = 0;
    for (const auto &w : wa) {
      auto it = wpool.find(w);
      if (it != wpool.end()) { wpool.erase(it); ++wh; }
    }
    return static_cast<double>(wh) / static_cast<double>(std::max(wa.size(), wb.size()));
  }
  // 中文（或中英混）：按字比，同一条 TTS 的回声几乎逐字相同
  std::multiset<std::string> pool(cb.begin(), cb.end());
  size_t hit = 0;
  for (const auto &ch : ca) {
    auto it = pool.find(ch);
    if (it != pool.end()) { pool.erase(it); ++hit; }
  }
  return static_cast<double>(hit) / static_cast<double>(std::max(ca.size(), cb.size()));
}

// 进入"思考"状态：静音麦克风，并把采集链路上残留的东西全清掉。
// 不这么做的话，上一句的尾巴（已入队的音频帧、引擎里没吐完的分段文本）
// 会被下一轮当成用户说话，表现就是"它答完你没说话，它又答了一轮"。
// 灯的统一入口：VAD 一开口就进思考态（不用等 ASR 出字），播报结束、
// 或这句最终没交给大模型时回常亮待机。
void HBAudioIo::SetThinkLamp(bool on) {
#ifdef USE_LIGHT_CONTROL
  if (on && voice_disabled_.load()) return;        // 语音关着：灯是全灭的
  if (lamp_thinking_.exchange(on) == on) return;   // 状态没变：不写 SPI、不刷日志
  if (on) {
    lamp.set_lamp_effects(LightMode::Thinking);
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "灯 → 思考（VAD 已开口）");
  } else {
    lamp.set_all_same_color(0, 0, 255);
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "灯 → 常亮待机");
  }
#else
  (void)on;
#endif
}

void HBAudioIo::MuteForThink(bool keep_pending) {
  bool was_open = false;
  {
    std::unique_lock<std::mutex> micphone_lock(micphone_mtx_);
    was_open = !micphone_stop_;
    micphone_stop_ = true;
  }
  micphone_cv_.notify_one();
  // 打点：万一以后卡在静音，日志最后一条会停在"麦克风静音"，
  // 一眼就能分清是"没采集到"还是"采集到了但没往下送"。
  if (was_open) {
    RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                "麦克风静音（等大模型/播报中）");
  }
  if (keep_pending) speech_engine::Instance()->hold_pending();
  else speech_engine::Instance()->flush();
  speech_agent_asr_.Reset();
  mic_open_ms_.store(0);
}

// 开麦（可以说话了）：记下开麦时刻，之后用来判断 ASR 结果里有没有开麦前的残留
void HBAudioIo::InterruptPlayback() {
  interrupt_play_.store(true);
  accept_tts_.store(false);   // 这一轮 LLM 还在推的句子全部丢掉
  tts_reply_open_.store(false);
  tts_report_pending_.store(false);
  last_tts_activity_ms_.store(0);
  {
    std::lock_guard<std::mutex> lk(tts_queue_mtx_);
    while (!tts_data_queue_.empty()) tts_data_queue_.pop();
  }
  tts_queue_cv_.notify_one();
  {
    std::lock_guard<std::mutex> lk(playback_queue_mtx_);
    while (!playback_queue_.empty()) playback_queue_.pop();
  }
  playback_queue_cv_.notify_one();
  RCLCPP_WARN(rclcpp::get_logger("audio_io"), "TTS 被打断");
}

void HBAudioIo::OpenMic() {
  {
    std::unique_lock<std::mutex> micphone_lock(micphone_mtx_);
    micphone_stop_ = false;
  }
  micphone_cv_.notify_one();
  mic_open_ms_.store(std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now().time_since_epoch()).count());
}

void HBAudioIo::FeedKeyword(const double *samples, size_t count) {
  if (voice_disabled_ || (micphone_stop_ && !playing_)) return;
  vtn_.Feed(samples, count);
}

void HBAudioIo::OnKeyword(const std::string &word) {
  std::lock_guard<std::mutex> guard(wake_mode_mutex_);
  if (!vtn_active_ || voice_disabled_ || selftest_stop_) return;
  if (playing_) {
    if (word != "停止播放" || interrupt_play_) return;
    // 不让播报内容里提到的命令触发自打断。
    {
      std::lock_guard<std::mutex> lk(recent_tts_mtx_);
      const auto now = std::chrono::duration_cast<std::chrono::milliseconds>(
          std::chrono::steady_clock::now().time_since_epoch()).count();
      for (const auto &t : recent_tts_texts_)
        if (now-t.first < kRecentTtsTtlMs && t.second.find(word)!=std::string::npos) return;
    }
    RCLCPP_WARN(get_logger(), "[KWS] 停止播放 → 打断");
    InterruptPlayback();
    return;
  }
  if (micphone_stop_) return;
  if (word == "结束对话") {
    publish_ = false;
    wake_once_ = false;
  } else if (word != "停止播放") {
    publish_ = true;
    wake_once_ = true;
  }
  if (word == "你好地瓜" || word == "结束对话") {
    std_msgs::msg::String hit;
    hit.data = word;
    kws_hit_pub_->publish(hit);
  }
  // 仅消费控制词，不把它发给大模型。休眠时继续给 VTN 送音频。
  speech_engine::Instance()->flush();
  speech_agent_asr_.Reset();
  SetThinkLamp(false);
  const bool wake_hit = word != "结束对话" && word != "停止播放";
#ifdef USE_LIGHT_CONTROL
  if (!publish_) lamp.set_lamp_effects(LightMode::Breathing);
  else lamp.set_all_same_color(0, 0, 255);
  if (wake_hit) {
    // 唤醒词命中：蓝灯快速闪烁两次作为确认（熄灭→蓝色，重复两次），
    // 常亮蓝色待机时也能看出来。若用户已开口，VAD 会把灯切成思考态，
    // 这时停止闪烁，不能把思考灯覆盖回待机。
    RCLCPP_WARN(get_logger(), "[KWS] 唤醒命中 → 蓝灯快速闪烁两次");
    for (int i = 0; i < 2 && !lamp_thinking_.load(); ++i) {
      lamp.set_all_same_color(0, 0, 0);
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
      if (lamp_thinking_.load()) break;
      lamp.set_all_same_color(0, 0, 255);
      std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    if (!lamp_thinking_.load()) {
      if (!publish_) lamp.set_lamp_effects(LightMode::Breathing);
      else lamp.set_all_same_color(0, 0, 255);
    }
  }
#endif
  RCLCPP_WARN(get_logger(), "[KWS] %s → %s", word.c_str(), publish_ ? "对话" : "休眠");
}

//ASR 只发布普通对话，关键词由 VTN 处理。
void HBAudioIo::PubASRDataFunc(std::string cmd_word) {
  // VAD 一触发就把灯点成「思考」了（提前 2~3 秒）。这句要是被下面的过滤拦掉、
  // 不会交给大模型，就得把灯收回常亮蓝，否则一直停在思考态。
  auto lamp_idle = [this]() { SetThinkLamp(false); };
  if (voice_disabled_.load()) { lamp_idle(); return; }   // 语音功能关着：识别到了也不发
  if (!publish_ || micphone_stop_) return;
  if (utf8_length(cmd_word) < 2) { lamp_idle(); return; }
  if (playing_.load()) {
    // 正在放音：麦克风本该是关的，漏进来的只可能是我们自己的声音
    RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                "ignore while playing: %s", cmd_word.c_str());
    lamp_idle();
    return;
  }
  // 这一段音频里如果混进了"开麦之前"的声音（预录环/引擎残帧），整段不算。
  // 用片段时长反推它开始采的时刻：早于开麦时刻的就是上一句的残留。
  {
    const long long now_steady = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
    const long audio_ms = speech_engine::Instance()->last_asr_audio_ms();
    const long long open_ms = mic_open_ms_.load();
    if (open_ms > 0 && audio_ms > 0 && now_steady - audio_ms < open_ms - 100) {
      RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                  "ignore stale audio (%ld ms, 开麦前就把前一段喂进去了): %s",
                  audio_ms, cmd_word.c_str());
      lamp_idle();
      return;
    }
  }
  {
    auto now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    if (last_playback_end_ms_ > 0 && now_ms - last_playback_end_ms_ < kEchoGateMs) {
      RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                  "ignore post-playback echo (%lld ms): %s",
                  (long long)(now_ms - last_playback_end_ms_), cmd_word.c_str());
      lamp_idle();
      return;
    }
  }
  // 回声/自触发抑制：ASR 结果与刚播放过的 TTS 文本高度相似 -> 判定为自己听到自己
  {
    std::lock_guard<std::mutex> lk(recent_tts_mtx_);
    const int64_t now_steady = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
    for (const auto &t : recent_tts_texts_) {
      if (now_steady - t.first > kRecentTtsTtlMs) continue;
      if (text_similarity(cmd_word, t.second) >= 0.6) {
        RCLCPP_WARN(rclcpp::get_logger("audio_io"),
                    "ignore self echo: '%s' ~ '%s'", cmd_word.c_str(), t.second.c_str());
        lamp_idle();
        return;
      }
    }
  }
  // 中英文都放行：思必驰识别模型是中英混的（ch_en），英文句子也照常送大模型
  if(containsChinese(cmd_word) == false && hasLatinLetters(cmd_word) == false) { lamp_idle(); return; }
  
  if (continuous_wake_mode_ && !wake_once_.exchange(false)) {
    lamp_idle();
    return;
  }
  MuteForThink(!continuous_wake_mode_.load());
  accept_tts_.store(true);
  SetThinkLamp(true);
  RCLCPP_WARN(get_logger(), "recv cmd word:%s", cmd_word.c_str());
  auto message = std::make_unique<std_msgs::msg::String>();
  message->data = std::move(cmd_word);
  std_msgs::msg::Int32 cost;
  cost.data = static_cast<int32_t>(speech_engine::Instance()->last_asr_cost_ms());
  asr_cost_publisher_->publish(cost);
  asr_msg_publisher_->publish(std::move(message));
}

//TTS线程
int HBAudioIo::TTSThread() {
  std::unique_ptr<float[]> pcm_data;
  int pcm_size;
  // 预合成常用短句：命中缓存后唤醒应答几乎零延迟
  {
    static const char *kWarmTexts[] = {"好的。", "我在。", "请再说一次。"};
    for (const char *t : kWarmTexts) {
      PlaybackItem p;
      if (SynthesizeTts(t, &p)) {
        std::lock_guard<std::mutex> lk(tts_cache_mtx_);
        tts_cache_[t] = p;
        RCLCPP_WARN(rclcpp::get_logger("audio_io"), "tts prewarmed: %s", t);
      }
    }
  }

  while (rclcpp::ok()) {

    // 等待大模型节点启动
    std::unique_lock<std::mutex> llm_node_init_lock(llm_node_init_mtx_);
    llm_node_init_cv_.wait(llm_node_init_lock, [this] { return llm_node_init_ || exiting_;});
    llm_node_init_lock.unlock();

    std::unique_lock<std::mutex> tts_queue_lock(tts_queue_mtx_);
    tts_queue_cv_.wait(tts_queue_lock, [this] { return !tts_data_queue_.empty() || exiting_;});
    if(exiting_ == true) break;
    tts_msg_ = tts_data_queue_.front();
    tts_data_queue_.pop();
    tts_queue_lock.unlock();
    if (interrupt_play_.load()) {
      if (tts_msg_ == "end") {
        // 打断后这轮的 end 直接丢掉，由 SpeakerThread 自己 FinishPlayback
      }
      continue;
    }
    if(rclcpp::ok()){
      // "end" 是结束标记，必须先判，而且不能再当成文字合成。
      // 之前 hasLatinLetters() 把 "end" 当成英文句子，"end" 被读出来、结束标记丢了，
      // 麦克风静音标记 micphone_stop_ 就永远不恢复 -> 开机说什么都没反应。
      if(tts_msg_ == "end"){
        std::unique_lock<std::mutex> playback_queue_lock(playback_queue_mtx_);
        PlaybackItem p;
        p.playback = false;
        playback_queue_.push(p);
        playback_queue_lock.unlock();
        playback_queue_cv_.notify_one();
      } else if (containsChinese(tts_msg_) || hasLatinLetters(tts_msg_)){
        //所有文字内容加个句末标点，保证TTS朗读正常（英文用句点）
        tts_msg_ = tts_msg_ + (hasHanzi(tts_msg_) ? "。" : ".");
        PlaybackItem p;
        bool cached = false;
        {
          std::lock_guard<std::mutex> lk(tts_cache_mtx_);
          auto it = tts_cache_.find(tts_msg_);
          if (it != tts_cache_.end()) { p = it->second; cached = true; }
        }
        if (!cached) {
          if (!SynthesizeTts(tts_msg_, &p)) {
            RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                         "tts synthesize failed: %s", tts_msg_.c_str());
            continue;
          }
          std::lock_guard<std::mutex> lk(tts_cache_mtx_);
          if (tts_cache_.size() < kMaxTtsCache) tts_cache_[tts_msg_] = p;
        }

        // 合成可能要 0.8~1s。这段时间用户点了打断：FinishPlayback 会把
        // interrupt_play_ 清掉，只看它会把这句又推进喇叭。accept_tts_ 要
        // 等下一句用户开口才打开，用它挡掉打断后的余句。
        if (interrupt_play_.load() || !accept_tts_.load()) continue;
        RCLCPP_WARN(rclcpp::get_logger("audio_io"), "tts synthesized %zu samples @%d (cached=%d)",
                    p.samples.size(), p.sample_rate, (int)cached);
        std::unique_lock<std::mutex> playback_queue_lock(playback_queue_mtx_);
        playback_queue_.push(p);
        playback_queue_lock.unlock();
        playback_queue_cv_.notify_one();
      }
    }

  }
  RCLCPP_WARN(rclcpp::get_logger("audio_io"), "stop speaker audio");
  return 0;
}

// 两种 TTS 引擎共用：文本 -> PlaybackItem（float 样本 + 采样率）
// 音色引擎换掉，播放/音量/回声门控都不动。
// 一句话用哪个音色：中文（含汉字）用界面选的音色，纯英文用英文音色。
// 英文音色没配、或者关掉了自动切换，就还用它。
std::string HBAudioIo::PickTtsVoice(const std::string &text) const {
  if (!tts_engine_speech_agent_) return std::string();
  std::lock_guard<std::mutex> lk(tts_cfg_mtx_);
  if (!tts_auto_lang_ || tts_voice_en_.empty()) return tts_voice_;
  if (!hasHanzi(text) && hasLatinLetters(text)) return tts_voice_en_;
  return tts_voice_;
}

// 语音对话页的声音条：voice=叶子;voice_en=Lindsay;speed=75;pitch=80;auto_lang=1
// 只改传过来的字段，其它保持不变；下一句合成就按新值走。
void HBAudioIo::OnAsrConfig(const std_msgs::msg::String::SharedPtr msg) {
  if (!msg || msg->data.empty()) return;
  const std::string &body = msg->data;
  // 载荷格式：end_silence_ms=600（也接受直接给数字 "600"）
  std::string key = "end_silence_ms", val = body;
  size_t eq = body.find('=');
  if (eq != std::string::npos) {
    key = body.substr(0, eq);
    val = body.substr(eq + 1);
  }
  if (key != "end_silence_ms") {
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "asr_config 不认识的参数: %s", body.c_str());
    return;
  }
  int ms = 0;
  try {
    ms = std::stoi(val);
  } catch (...) {
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "asr_config 值不是数字: %s", body.c_str());
    return;
  }
  if (ms == speech_engine::Instance()->end_silence_ms()) return;   // 没变就别刷日志
  speech_engine::Instance()->set_end_silence_ms(ms);
  RCLCPP_WARN(rclcpp::get_logger("audio_io"),
              "断句时间 -> %d ms（说完后静默这么久算一句）",
              speech_engine::Instance()->end_silence_ms());
}

void HBAudioIo::OnTtsConfig(const std_msgs::msg::String::SharedPtr msg) {
  if (!msg || msg->data.empty()) return;
  std::string body = msg->data;
  std::string applied;
  {
    std::lock_guard<std::mutex> lk(tts_cfg_mtx_);
    size_t pos = 0;
    while (pos < body.size()) {
      size_t sep = body.find(';', pos);
      std::string item = body.substr(pos, sep == std::string::npos ? std::string::npos
                                                                    : sep - pos);
      pos = (sep == std::string::npos) ? body.size() : sep + 1;
      size_t eq = item.find('=');
      if (eq == std::string::npos) continue;
      std::string key = item.substr(0, eq);
      std::string val = item.substr(eq + 1);
      // 只记真正变了的字段：语音对话页会定时重发同一份设置，不然日志会被刷屏
      if (key == "voice" && !val.empty() && val.size() < 64) {
        if (tts_voice_ != val) { tts_voice_ = val; applied += "音色=" + val + " "; }
      } else if (key == "voice_en" && !val.empty() && val.size() < 64) {
        if (tts_voice_en_ != val) { tts_voice_en_ = val; applied += "英文音色=" + val + " "; }
      } else if (key == "speed" || key == "pitch") {
        int num = std::atoi(val.c_str());
        if (num < 1 || num > 100) continue;
        int &slot = (key == "speed") ? tts_speed_ : tts_pitch_;
        if (slot != num) {
          slot = num;
          applied += (key == "speed" ? "语速=" : "音调=") + std::to_string(num) + " ";
        }
      } else if (key == "auto_lang") {
        bool val_flag = (val == "1" || val == "true");
        if (tts_auto_lang_ != val_flag) {
          tts_auto_lang_ = val_flag;
          applied += std::string("自动切语言=") + (tts_auto_lang_ ? "开" : "关") + " ";
        }
      }
    }
  }
  if (!applied.empty()) {
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "TTS 参数更新: %s", applied.c_str());
  }
}

bool HBAudioIo::SynthesizeTts(const std::string &text, PlaybackItem *item) {
  if (item == nullptr || text.empty()) return false;
  if (tts_engine_speech_agent_) {
    int32_t rate = 0;
    std::string voice;
    int speed = 0, pitch = 0;
    {
      std::lock_guard<std::mutex> lk(tts_cfg_mtx_);
      speed = tts_speed_;
      pitch = tts_pitch_;
    }
    voice = PickTtsVoice(text);
    if (!speech_agent_tts_.SynthesizeWithVoice(text, voice, speed, pitch,
                                               &item->samples, &rate)) {
      RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                   "speech_agent 合成失败（%s）：%s",
                   speech_agent_tts_.last_error().c_str(), text.c_str());
      return false;
    }
    item->sample_rate = rate > 0 ? rate : 16000;
    item->playback = true;
    return true;
  }
  const SherpaOnnxGeneratedAudio *audio = SherpaOnnxOfflineTtsGenerateWithConfig(
      sherpa_tts_.tts_ptr_, text.c_str(), &sherpa_tts_.tts_cfg_, NULL, NULL);
  if (audio == nullptr || audio->samples == nullptr) {
    return false;  // 原实现不判空，合成失败会空指针崩溃
  }
  item->samples.assign(audio->samples, audio->samples + audio->n);
  item->sample_rate = audio->sample_rate;
  item->playback = true;
  SherpaOnnxDestroyOfflineTtsGeneratedAudio(audio);
  return true;
}

void HBAudioIo::SetSpeakerVolume(int percent) {
  int pct = std::min(100, std::max(0, percent));
  bool changed = (pct != speaker_volume_);
  speaker_volume_ = pct;
  speaker_gain_.store(static_cast<float>(pct) / 100.0f);
  if (changed) {
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "speaker volume -> %d%%", pct);
  }
}

//音频播放线程
// 一段话播完（队列空了）或收到 end：静音一小会儿再开麦。
// 扬声器余音+房间混响会被麦克风收进来，否则机器人会"听到自己说的话"。
void HBAudioIo::FinishPlayback() {
  alsa_.reset();  // 只释放本轮播放句柄，采集流始终运行
  const bool cancelled = interrupt_play_.exchange(false);
  const bool played = playing_.exchange(false);
  if (played) {
    std::this_thread::sleep_for(std::chrono::milliseconds(kPostPlaybackSilenceMs));
    auto now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    last_playback_end_ms_ = now_ms;
  }
  bool was_muted;
  {
    std::unique_lock<std::mutex> lk(micphone_mtx_);
    was_muted = micphone_stop_;
  }
  speech_agent_asr_.Reset();
  // 不恢复被打断、已休眠、已切模式或要求单独唤醒的上一轮输入。
  long held_ms = 0;
  if (cancelled || voice_disabled_ || !publish_ || continuous_wake_mode_) {
    speech_engine::Instance()->flush();
  } else {
    held_ms = speech_engine::Instance()->resume_pending(played);
  }
  OpenMic();
  if (held_ms) mic_open_ms_.fetch_sub(held_ms);
  if (was_muted) {
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "麦克风已恢复采集（可以说话）");
    // 问候/回答播完、麦克风重新打开 = 用户现在真的能说话了，
    // 控制台据此才把语音卡片标成"启动成功"
    if (voice_ready_publisher_) {
      std_msgs::msg::Bool msg;
      msg.data = true;
      voice_ready_publisher_->publish(msg);
    }
  }
  SetThinkLamp(false);        // 播报结束/被打断：回常亮待机
}

int HBAudioIo::SpeakerThread() {
  
  while (rclcpp::ok()) {
    
    PlaybackItem item;
    std::unique_lock<std::mutex> playback_queue_lock(playback_queue_mtx_);
    playback_queue_cv_.wait(playback_queue_lock, [this] {
      return !playback_queue_.empty() || exiting_ || interrupt_play_.load();
    });
    if(exiting_ == true) break;
    if (interrupt_play_.load() && playback_queue_.empty()) {
      playback_queue_lock.unlock();
      FinishPlayback();
      continue;
    }
    item = std::move(playback_queue_.front());

    playback_queue_.pop();
    playback_queue_lock.unlock();
    if(item.playback == false){
      // 云端会连发两个 end。首次结束已经开麦，不能再次 flush 新一句。
      if (!playing_.load() && !micphone_stop_.load()) {
        RCLCPP_DEBUG(this->get_logger(), "忽略重复播报结束标记");
        continue;
      }
      FinishPlayback();
      continue;
    }
    if (interrupt_play_.load() || !accept_tts_.load()) {
      FinishPlayback();
      continue;
    }
    playing_.store(true);
    micphone_stop_ = true;
    if (tts_report_pending_.exchange(false)) {
      const long long now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
          std::chrono::steady_clock::now().time_since_epoch()).count();
      std_msgs::msg::Int32 cmsg;
      cmsg.data = static_cast<int32_t>(now_ms - tts_reply_t0_ms_.load());
      tts_cost_publisher_->publish(cmsg);
    }
    if (!item.samples.empty()) {
      const int rate = item.sample_rate > 0 ? item.sample_rate : 16000;
      if (!alsa_ || playback_rate_ != rate) {
        alsa_.reset();  // 独占设备须先关旧句柄再开新句柄
        alsa_.reset(new sherpa_onnx::AlsaPlay(micphone_name_.c_str(), rate));
        playback_rate_ = rate;
        alsa_->SetGainSource(&speaker_gain_);
        alsa_->SetStopSource(&interrupt_play_);
      }
      alsa_->Play(item.samples);
      if (!interrupt_play_.load()) alsa_->Drain();
    }
    if (interrupt_play_.load()) {
      FinishPlayback();
      continue;
    }
    // 兜底：不依赖 end 标记，但也不能"队列一空就开麦"——一轮回答是
    // 逐句合成播放的，句与句之间队列本来就会空几秒，一空就开麦会导致
    // 播到一半灯就常亮、麦克风也开了（然后把自己下一句当用户说话）。
    // 这里要求「队列空 + 超过 kIdleEndMs 没再收到 tts 文本」才算说完；
    // end 标记正常时走上面的 FinishPlayback，本来就不用等。
    bool idle = false;
    {
      std::unique_lock<std::mutex> lk(playback_queue_mtx_);
      idle = playback_queue_.empty();
    }
    if (idle) {
      std::this_thread::sleep_for(std::chrono::milliseconds(kPostPlaybackSilenceMs));
      {
        std::unique_lock<std::mutex> lk(playback_queue_mtx_);
        idle = playback_queue_.empty();
      }
      const long long now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
          std::chrono::steady_clock::now().time_since_epoch()).count();
      const long long quiet_ms = now_ms - last_tts_activity_ms_.load();
      if (idle && (last_tts_activity_ms_.load() == 0 || quiet_ms >= kIdleEndMs)) {
        FinishPlayback();
      }
    }
  }
  return 0;
}

//检查大模型节点是否启动
void HBAudioIo::CheckLLMNodeExistence()
{
  auto node_names_and_namespaces = this->get_node_names();
  std::set<std::string> current_nodes(node_names_and_namespaces.begin(), node_names_and_namespaces.end());
  static std::set<std::string> observed_nodes;

  const std::string &target_node_name = llm_node_name_;
  bool exists_now = current_nodes.find(target_node_name) != current_nodes.end();
  bool existed_before = observed_nodes.find(target_node_name) != observed_nodes.end();

  // 大模型节点上线，上线后重置publish标志
  if (exists_now && !existed_before) {
      RCLCPP_WARN(this->get_logger(), "Node '%s' has come online!", target_node_name.c_str());
      std::unique_lock<std::mutex> llm_node_init_lock(llm_node_init_mtx_);
      llm_node_init_ = true;
      llm_node_init_lock.unlock();
      llm_node_init_cv_.notify_all();
      publish_ = true;
      // 大模型就绪即开始采集：原逻辑要等第一次 TTS "end" 才放开麦克风，
      // 导致开机后一直不说话。
      // 但识别引擎要是还在后台加载（思必驰约 100s），这时开麦只会让用户
      // 听到自己在跟 sense-voice 说话（识别出一堆乱码），所以先压住：
      // 等加载完由 asr 线程补一次开麦。
      if (asr_engine_ == "speech_agent" && !asr_init_done_.load()) {
        RCLCPP_WARN(this->get_logger(),
                    "识别引擎还在加载，先不开麦（加载完自动打开并提示）");
      } else {
        std::unique_lock<std::mutex> mic_lock(micphone_mtx_);
        micphone_stop_ = false;
        mic_lock.unlock();
        micphone_cv_.notify_one();
      }
  }

  // 大模型节点下线
  if (!exists_now && existed_before) {
      RCLCPP_WARN(this->get_logger(), "Node '%s' has gone offline!", target_node_name.c_str());
      std::unique_lock<std::mutex> llm_node_init_lock(llm_node_init_mtx_);
      llm_node_init_ = false;
      llm_node_init_lock.unlock();
      llm_node_init_cv_.notify_all();

      MuteForThink();
      #ifdef USE_LIGHT_CONTROL
      lamp_thinking_.store(false);
      lamp.clear();
      #endif
  }

  // 更新观察状态
  if (exists_now)
      observed_nodes.insert(target_node_name);
  else
      observed_nodes.erase(target_node_name);
}

//接收大模型输出内容
void HBAudioIo::TTSMsgCallback(const std_msgs::msg::String::SharedPtr msg){
  if (voice_disabled_.load()) return;          // 语音功能关着：不播报
  if (!accept_tts_.load()) return;             // 刚打断：丢掉这一轮还在路上的句子
  last_tts_activity_ms_.store(std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now().time_since_epoch()).count());
  {
    {
      // 记录最近播放的文本，供回声抑制比对（带时刻，过期的不再参与）
      std::lock_guard<std::mutex> lk(recent_tts_mtx_);
      if (!msg->data.empty()) {
        const int64_t now_steady = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count();
        recent_tts_texts_.push_back({now_steady, msg->data});
        while (recent_tts_texts_.size() > kMaxRecentTts) recent_tts_texts_.pop_front();
      }
    }
    RCLCPP_WARN(rclcpp::get_logger("audio_io"), "tts msg recv: %s", msg->data.c_str());
    if (msg->data == "end") {
      tts_reply_open_.store(false);
    } else if (!tts_reply_open_.exchange(true)) {
      // 一轮新回复的第一句：开始计时，第一声真的播出来时上报给网页
      tts_reply_t0_ms_.store(std::chrono::duration_cast<std::chrono::milliseconds>(
          std::chrono::steady_clock::now().time_since_epoch()).count());
      tts_report_pending_.store(true);
    }
    std::lock_guard<std::mutex> tts_queue_lock(tts_queue_mtx_);
    tts_data_queue_.push(msg->data);
    tts_queue_cv_.notify_one();
  }
}

//处理大模型节点状态确认的请求
void HBAudioIo::StatusServiceHandle(const std::shared_ptr<std_srvs::srv::Trigger::Request> request,
    std::shared_ptr<std_srvs::srv::Trigger::Response> response)
{
  (void)request; // 触发 service，但不使用请求
  response->success = true;
  response->message = "Start";
  RCLCPP_WARN(this->get_logger(), "Service was called. Responded with Start.");
}

}  // namespace audio
}  // namespace hobot

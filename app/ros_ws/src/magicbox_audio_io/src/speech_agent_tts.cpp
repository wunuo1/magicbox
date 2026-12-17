#include "speech_agent_tts.h"

#include <dlfcn.h>

#include <chrono>
#include <cstring>
#include <iostream>
#include <thread>

namespace {

// 引擎的 e9722c7ad_v101_aee.so 引用了 omp_set_num_threads，但没把 libgomp 写进
// DT_NEEDED：进程里没有 OpenMP 运行时就会 "symbol lookup error" 直接退出。
// 官方 setup_env.sh 用 LD_PRELOAD 解决，这里用 RTLD_GLOBAL 预加载，效果一样，
// 好处是 audio_io 单独跑（不 source setup_env.sh）也不会崩。
void PreloadOpenMP() {
  static bool inited = false;
  if (inited) return;
  inited = true;
  const char *candidates[] = {
      "/usr/lib/aarch64-linux-gnu/libgomp.so.1",
      "libgomp.so.1",
  };
  for (const char *path : candidates) {
    if (dlopen(path, RTLD_NOW | RTLD_GLOBAL) != nullptr) {
      return;
    }
  }
  std::cerr << "[speech_agent_tts] 警告: libgomp 加载失败，合成时可能崩" << std::endl;
}

constexpr int32_t kSampleRate = 16000;  // 引擎固定输出 16k 单声道 S16

}  // namespace

void SpeechAgentTTS::OnPcm(const void *data, size_t len, int is_end, void *user) {
  auto *self = static_cast<SpeechAgentTTS *>(user);
  if (self == nullptr) return;
  const auto *samples = static_cast<const int16_t *>(data);
  const size_t n = len / sizeof(int16_t);
  if (samples != nullptr && n > 0) {
    self->pcm_.insert(self->pcm_.end(), samples, samples + n);
  }
  if (is_end) self->done_ = true;
}

SpeechAgentTTS::~SpeechAgentTTS() { Shutdown(); }

bool SpeechAgentTTS::Init(const std::string &sdk_root, const std::string &voice,
                          int speed, int pitch, int volume) {
  sdk_root_ = sdk_root;
  voice_ = voice.empty() ? "x_yezi_cpu5_10" : voice;
  speed_ = speed > 0 ? speed : 75;
  pitch_ = pitch > 0 ? pitch : 80;
  volume_ = volume > 0 ? volume : 90;

  PreloadOpenMP();

  std::string boot_path = sdk_root_ + "/lib/libspeech_agent_tts_bootstrap.so";
  boot_handle_ = dlopen(boot_path.c_str(), RTLD_NOW | RTLD_GLOBAL);
  if (boot_handle_ == nullptr) {
    last_error_ = std::string("dlopen ") + boot_path + " 失败: " + dlerror();
    return false;
  }
  auto boot_init = reinterpret_cast<BootInitFn>(
      dlsym(boot_handle_, "speech_agent_tts_init"));
  deinit_ = reinterpret_cast<BootDeinitFn>(
      dlsym(boot_handle_, "speech_agent_tts_deinit"));
  if (boot_init == nullptr || deinit_ == nullptr) {
    last_error_ = "bootstrap 里没有 speech_agent_tts_init/deinit";
    return false;
  }
  lib_handle_ = boot_init(sdk_root_.c_str());
  if (lib_handle_ == nullptr) {
    // 最常见原因：LD_LIBRARY_PATH 少了 <sdk>/resource/engine/tts，
    // 引擎内部按名字加载自己的 .so 失败；其次才是资源/授权问题。
    last_error_ =
        "speech_agent_tts_init 返回空（检查 LD_LIBRARY_PATH 是否含 "
        + sdk_root_ + "/lib 与 /resource/engine/tts，以及资源是否完整）";
    return false;
  }
  create_ = reinterpret_cast<SaCreateFn>(dlsym(lib_handle_, "sa_tts_create"));
  synthesize_ =
      reinterpret_cast<SaSynthFn>(dlsym(lib_handle_, "sa_tts_synthesize"));
  destroy_ = reinterpret_cast<SaDestroyFn>(dlsym(lib_handle_, "sa_tts_destroy"));
  if (create_ == nullptr || synthesize_ == nullptr || destroy_ == nullptr) {
    last_error_ = "libtts_sdk 缺少 sa_tts_create/synthesize/destroy 符号";
    return false;
  }
  int ret = create_(&tts_handle_, &SpeechAgentTTS::OnPcm, this);
  if (ret != 0 || tts_handle_ == nullptr) {
    last_error_ = "sa_tts_create 失败 ret=" + std::to_string(ret);
    tts_handle_ = nullptr;
    return false;
  }
  return true;
}

bool SpeechAgentTTS::Synthesize(const std::string &text,
                                std::vector<float> *samples,
                                int32_t *sample_rate) {
  return SynthesizeWithVoice(text, std::string(), 0, 0, samples, sample_rate);
}

bool SpeechAgentTTS::SynthesizeWithVoice(const std::string &text,
                                         const std::string &voice,
                                         int speed, int pitch,
                                         std::vector<float> *samples,
                                         int32_t *sample_rate) {
  if (synthesize_ == nullptr || tts_handle_ == nullptr || samples == nullptr ||
      text.empty()) {
    return false;
  }
  std::lock_guard<std::mutex> lk(mtx_);
  pcm_.clear();
  done_ = false;
  // vcn/speed/pitch/volume 每次合成都能改，所以一句话一种音色是允许的
  // （中文音色读中文、英文音色读英文）。音量留给 audio_io 自己的软件增益
  // （滑块对两种引擎行为一致）。
  const std::string &vcn = voice.empty() ? voice_ : voice;
  const int spd = speed > 0 ? speed : speed_;
  const int pit = pitch > 0 ? pitch : pitch_;
  struct {
    const char *vcn;
    int speed;
    int pitch;
    int volume;
  } params{vcn.c_str(), spd, pit, volume_};

  int ret = synthesize_(tts_handle_, text.c_str(), &params);
  if (ret != 0) {
    last_error_ = "sa_tts_synthesize ret=" + std::to_string(ret);
    return false;
  }
  // 回调在引擎线程里送礼，正常情况下 synthesize 返回前就送完了；
  // 这里再等一小会儿兜底，避免偶发拿半句。
  for (int i = 0; i < 200 && !done_; ++i) {
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  if (pcm_.empty()) {
    last_error_ = "合成没有产出 PCM";
    return false;
  }
  constexpr float kScale = 1.0f / 32768.0f;
  samples->resize(pcm_.size());
  for (size_t i = 0; i < pcm_.size(); ++i) {
    (*samples)[i] = static_cast<float>(pcm_[i]) * kScale;
  }
  if (sample_rate != nullptr) *sample_rate = kSampleRate;
  return true;
}

void SpeechAgentTTS::SkipSdkTeardown() { skip_teardown_ = true; }

void SpeechAgentTTS::Shutdown() {
  std::lock_guard<std::mutex> lk(mtx_);
  if (skip_teardown_) return;   // 进程要退出了：SDK 的 sa_destroy 会 terminate
  if (destroy_ != nullptr && tts_handle_ != nullptr) {
    destroy_(tts_handle_);
    tts_handle_ = nullptr;
  }
  if (deinit_ != nullptr && lib_handle_ != nullptr) {
    deinit_(lib_handle_);
    lib_handle_ = nullptr;
  }
  // boot_handle_ 不主动 dlclose：引擎销毁后还有静态对象引用它的符号，
  // 提前 unload 容易踩到 SDK 的退出析构（试过会 double free）。
  create_ = nullptr;
  synthesize_ = nullptr;
  destroy_ = nullptr;
}

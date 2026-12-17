#ifndef INCLUDE_SPEECH_AGENT_TTS_H_
#define INCLUDE_SPEECH_AGENT_TTS_H_

#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

// 思必驰（AISpeech）离线 TTS 的薄封装。
//
// 官方 speech_agent_tts 包里真正的引擎是两个二进制：
//   lib/libspeech_agent_tts_bootstrap.so   负责 dlopen 引擎 + sa_init + 授权
//   lib/libtts_sdk.so                      引擎本体（xtts30）
// 资源在 <sdk>/resource 下（音色 .irf/.dat、libaikit、device_license 等）。
//
// 这里不启动他们那个 ROS 节点（它自己抢声卡、自己订阅 /tts_text），只借 SDK
// 合成 PCM：播放、音量增益、回声门控、唤醒闸门都还走 audio_io 原来的路，
// 这样换音色引擎不会改变对话行为。
//
// 两个运行前提：
//   1) LD_LIBRARY_PATH 必须包含 <sdk>/lib 和 <sdk>/resource/engine/tts
//      （引擎是从这两个目录里按名字 dlopen 的；进程起来后改环境没用，
//        所以由 start.py 在拉起 audio_io 时带上）
//   2) 引擎 .so 引用 OpenMP 符号（omp_set_num_threads），缺 libgomp 会
//      "symbol lookup error" 崩进程；这里用 dlopen RTLD_GLOBAL 自己补上，
//      不依赖 vendor setup_env.sh 里的 LD_PRELOAD
class SpeechAgentTTS {
 public:
  SpeechAgentTTS() = default;
  ~SpeechAgentTTS();

  // sdk_root 例：/opt/tros/humble/lib/speech_agent_tts
  bool Init(const std::string &sdk_root, const std::string &voice,
            int speed, int pitch, int volume);

  // 合成一句话，输出单声道 float 样本（-1~1）和采样率（固定 16000）
  bool Synthesize(const std::string &text, std::vector<float> *samples,
                  int32_t *sample_rate);

  // 指定音色/语速/音调合成：这三个参数每次合成都能改（sa_tts_params 是逐次传的），
  // 所以"中文用中文音色、英文用英文音色"，以及界面上拖动语速音调都能实时生效。
  // voice 为空、speed/pitch <= 0 时用 Init 里的值。
  bool SynthesizeWithVoice(const std::string &text, const std::string &voice,
                           int speed, int pitch,
                           std::vector<float> *samples, int32_t *sample_rate);

  bool ok() const { return tts_handle_ != nullptr; }
  const std::string &last_error() const { return last_error_; }

  void Shutdown();

  // 进程要退出时用来「放弃」SDK 侧清理：思必驰的 sa_destroy 在本机会
  // std::terminate（terminate called without an active exception，SDK 内部
  // 有没 join 的线程对象），接不住也躲不掉。调用它之后 Shutdown() 变成空操作，
  // 由内核回收，进程退出不受影响。
  void SkipSdkTeardown();

 private:
  using SaCreateFn = int (*)(void **, void (*)(const void *, size_t, int, void *),
                             void *);
  using SaSynthFn = int (*)(void *, const char *, const void *);
  using SaDestroyFn = void (*)(void *);
  using BootInitFn = void *(*)(const char *);
  using BootDeinitFn = void (*)(void *);

  static void OnPcm(const void *data, size_t len, int is_end, void *user);

  void *boot_handle_ = nullptr;  // bootstrap .so 的 dlopen 句柄
  void *lib_handle_ = nullptr;   // speech_agent_tts_init 返回的 LIB_HANDLE
  void *tts_handle_ = nullptr;   // sa_tts_handle
  BootDeinitFn deinit_ = nullptr;
  SaCreateFn create_ = nullptr;
  SaSynthFn synthesize_ = nullptr;
  SaDestroyFn destroy_ = nullptr;

  std::string sdk_root_;
  std::string voice_ = "x_yezi_cpu5_10";
  int speed_ = 75;
  int pitch_ = 80;
  int volume_ = 90;
  std::string last_error_;

  std::mutex mtx_;            // 引擎一次只合成一句
  std::vector<int16_t> pcm_;  // 回调往里追加
  bool done_ = false;
  bool skip_teardown_ = false;  // 见 SkipSdkTeardown()：退出时不动 SDK
};

#endif  // INCLUDE_SPEECH_AGENT_TTS_H_

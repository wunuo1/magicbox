#ifndef INCLUDE_SPEECH_AGENT_ASR_ENGINE_H_
#define INCLUDE_SPEECH_AGENT_ASR_ENGINE_H_

#include <atomic>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

// 思必驰 ASR 的进程内封装。只给 asr_worker 用。
// audio_io 走 SpeechAgentASR 代理，通过 Unix socket 调这个进程。
class SpeechAgentAsrEngine {
 public:
  SpeechAgentAsrEngine() = default;
  ~SpeechAgentAsrEngine();

  bool Init(const std::string &sdk_root);

  bool Begin();
  bool Feed(const double *samples, size_t count);
  bool FeedS16(const int16_t *samples, size_t count);
  std::string End(int wait_ms = 600);
  void RequestEnd(long seq);
  void AbortStream();
  void Reset();
  std::string Recognize(const std::vector<double> &samples);

  bool ok() const { return lib_handle_ != nullptr; }
  bool ready() const { return ready_.load(); }
  bool abandoned() const { return abandoned_.load(); }
  const std::string &last_error() const { return last_error_; }

  void SetTextListener(std::function<void(const char *, int)> fn) {
    text_listener_ = std::move(fn);
  }
  void SetEndAckListener(std::function<void(long)> fn) {
    end_ack_listener_ = std::move(fn);
  }

  void Shutdown();

 private:
  struct CallbackCtx {
    CallbackCtx(SpeechAgentAsrEngine *s, long g) : self(s), gen(g) {}
    SpeechAgentAsrEngine *self;
    std::atomic<long> gen;
  };

  using SaCreateFn = int (*)(void **, void (*)(const char *, int, void *), void *);
  using SaWriteFn = int (*)(void *, const void *, size_t);
  using SaFinishFn = int (*)(void *);
  using SaDestroyFn = void (*)(void *);
  using SaResetFn = int (*)(void *);   // 新版 SDK(>=1.0.1) 才有：清空状态复用会话
  using BootInitFn = void *(*)(const char *);
  using BootDeinitFn = void (*)(void *);

  static void OnText(const char *text, int is_final, void *user);

  enum class Cmd { kStart, kAudio, kEnd, kAbort, kQuit };
  struct Item {
    Cmd type;
    std::vector<int16_t> data;
    long seq = 0;
  };

  void WorkerLoop();
  void Push(Item item);

  void *boot_handle_ = nullptr;
  void *lib_handle_ = nullptr;
  BootDeinitFn deinit_ = nullptr;
  SaCreateFn create_ = nullptr;
  SaWriteFn write_ = nullptr;
  SaFinishFn finish_ = nullptr;
  SaDestroyFn destroy_ = nullptr;
  SaResetFn reset_ = nullptr;

  std::string sdk_root_;
  std::string last_error_;
  std::atomic<long> gen_{0};
  std::atomic<bool> final_seen_{false};
  // 会话句柄 + 它的回调上下文。Init 时创建一次；有 reset_ 时整段进程复用，
  // 没有 reset_（旧版 SDK）时按老办法每句 destroy/create。
  void *handle_ = nullptr;
  CallbackCtx *handle_ctx_ = nullptr;
  std::vector<std::unique_ptr<CallbackCtx>> cb_ctxs_;

  std::atomic<bool> ready_{false};
  std::atomic<bool> abandoned_{false};
  std::string text_;
  std::mutex text_mutex_;

  static constexpr size_t kMaxQueue = 4000;
  std::deque<Item> queue_;
  std::mutex queue_mutex_;
  std::condition_variable queue_cv_;
  std::thread worker_;

  std::mutex end_mutex_;
  std::condition_variable end_cv_;
  bool end_done_ = false;
  std::string end_text_;
  bool closing_ = false;
  std::atomic<long> end_req_{0};
  std::atomic<long> end_ack_{0};

  std::function<void(const char *, int)> text_listener_;
  std::function<void(long)> end_ack_listener_;
};

#endif  // INCLUDE_SPEECH_AGENT_ASR_ENGINE_H_

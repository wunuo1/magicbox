#ifndef INCLUDE_SPEECH_AGENT_ASR_H_
#define INCLUDE_SPEECH_AGENT_ASR_H_

#include <sys/types.h>

#include <atomic>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "asr_ipc.h"

// audio_io 侧的思必驰 ASR 代理。
// SDK（srec.so）跑在独立进程 asr_worker 里：它内部线程抛 std::bad_alloc
// 时只带走 worker，麦克风 / TTS / 大模型继续活着，2 秒后自动拉起。
class SpeechAgentASR {
 public:
  SpeechAgentASR() = default;
  ~SpeechAgentASR();

  bool Init(const std::string &sdk_root);

  bool Begin();
  bool Feed(const double *samples, size_t count);
  std::string End(int wait_ms = 600);
  void AbortStream();
  void Reset();
  std::string Recognize(const std::vector<double> &samples);

  bool ok() const { return child_pid_.load() > 0; }
  bool ready() const { return ready_.load(); }
  // asr_worker 退出次数（含崩溃）。上层用它判断"这句话是不是被引擎崩掉打断了"。
  int crash_count() const { return crash_count_.load(); }
  bool abandoned() const { return abandoned_.load(); }
  const std::string &last_error() const { return last_error_; }

  void Shutdown();

 private:
  bool SpawnWorker();
  void KillWorker();
  void ReaderLoop();
  void ReaperLoop();
  bool Send(AsrMsg type, uint32_t seq, const void *payload, uint32_t len);

  std::string sdk_root_;
  std::string last_error_;
  std::string sock_path_;
  std::string worker_path_;

  int listen_fd_ = -1;
  int conn_fd_ = -1;
  std::mutex fd_mutex_;
  std::atomic<pid_t> child_pid_{-1};
  std::atomic<bool> ready_{false};
  std::atomic<bool> abandoned_{false};
  std::atomic<bool> stopping_{false};
  std::atomic<bool> engine_ok_{false};
  std::atomic<int> crash_count_{0};

  std::thread reader_;
  std::thread reaper_;

  std::string text_;
  std::mutex text_mutex_;
  std::mutex end_mutex_;
  std::condition_variable end_cv_;
  bool end_done_ = false;
  std::string end_text_;
  std::atomic<long> end_req_{0};
  std::atomic<long> end_ack_{0};
};

#endif  // INCLUDE_SPEECH_AGENT_ASR_H_

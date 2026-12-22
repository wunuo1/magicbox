#include "speech_agent_asr.h"
#include "asr_ipc.h"

#include <fcntl.h>
#include <libgen.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <vector>

namespace {

std::string DirnameOf(const std::string &path) {
  char buf[4096];
  std::snprintf(buf, sizeof(buf), "%s", path.c_str());
  return dirname(buf);
}

std::string SelfDir() {
  char buf[4096];
  ssize_t n = ::readlink("/proc/self/exe", buf, sizeof(buf) - 1);
  if (n <= 0) return ".";
  buf[n] = '\0';
  return DirnameOf(buf);
}

std::string FindWorker() {
  if (const char *env = getenv("MB_ASR_WORKER")) return env;
  const std::string here = SelfDir() + "/asr_worker";
  struct stat st {};
  if (::stat(here.c_str(), &st) == 0 && (st.st_mode & S_IXUSR)) return here;
  return "asr_worker";
}

}  // namespace

SpeechAgentASR::~SpeechAgentASR() { Shutdown(); }

bool SpeechAgentASR::Init(const std::string &sdk_root) {
  sdk_root_ = sdk_root;
  sock_path_ = "/tmp/magicbox-asr-" + std::to_string(::getpid()) + ".sock";
  ::unlink(sock_path_.c_str());
  listen_fd_ = ::socket(AF_UNIX, SOCK_STREAM, 0);
  if (listen_fd_ < 0) {
    last_error_ = std::string("socket 失败: ") + strerror(errno);
    return false;
  }
  sockaddr_un addr{};
  addr.sun_family = AF_UNIX;
  std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", sock_path_.c_str());
  if (::bind(listen_fd_, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) != 0) {
    last_error_ = std::string("bind ") + sock_path_ + " 失败: " + strerror(errno);
    ::close(listen_fd_);
    listen_fd_ = -1;
    return false;
  }
  if (::listen(listen_fd_, 1) != 0) {
    last_error_ = std::string("listen 失败: ") + strerror(errno);
    ::close(listen_fd_);
    listen_fd_ = -1;
    return false;
  }
  stopping_ = false;
  engine_ok_ = false;
  if (!SpawnWorker()) {
    if (listen_fd_ >= 0) {
      ::close(listen_fd_);
      listen_fd_ = -1;
    }
    if (!sock_path_.empty()) ::unlink(sock_path_.c_str());
    return false;
  }
  reader_ = std::thread(&SpeechAgentASR::ReaderLoop, this);
  reaper_ = std::thread(&SpeechAgentASR::ReaperLoop, this);
  // 等 worker Ready。思必驰加载大约 50s，给 120s。
  // 超时后必须先放掉 end_mutex_ 再 Shutdown：Reader 断连时也要这把锁。
  bool ok = false;
  {
    std::unique_lock<std::mutex> lk(end_mutex_);
    ok = end_cv_.wait_for(lk, std::chrono::seconds(120),
                          [this] { return ready_.load() || stopping_.load(); });
  }
  if (!ok || !ready_.load()) {
    if (last_error_.empty()) {
      last_error_ = ok ? "asr_worker 启动失败" : "asr_worker 120s 内没有 Ready";
    }
    Shutdown();
    return false;
  }
  return true;
}

bool SpeechAgentASR::SpawnWorker() {
  worker_path_ = FindWorker();
  pid_t pid = ::fork();
  if (pid < 0) {
    last_error_ = std::string("fork asr_worker 失败: ") + strerror(errno);
    return false;
  }
  if (pid == 0) {
    // 子进程：关掉监听 fd，exec worker。stdout/stderr 继承，journal 里能看到。
    if (listen_fd_ >= 0) ::close(listen_fd_);
    const char *args[] = {
        worker_path_.c_str(), sock_path_.c_str(), sdk_root_.c_str(), nullptr};
    ::execv(worker_path_.c_str(), const_cast<char **>(args));
    fprintf(stderr, "[speech_agent_asr] exec %s 失败: %s\n",
            worker_path_.c_str(), strerror(errno));
    _exit(127);
  }
  child_pid_.store(pid);
  // accept 不能无限等：exec 失败时子进程立刻退出，否则 Shutdown 会卡在这里。
  int fd = -1;
  for (int i = 0; i < 50 && !stopping_.load(); ++i) {
    pollfd pfd{listen_fd_, POLLIN, 0};
    int pr = ::poll(&pfd, 1, 200);
    if (pr > 0 && (pfd.revents & POLLIN)) {
      fd = ::accept(listen_fd_, nullptr, nullptr);
      break;
    }
    int st = 0;
    if (::waitpid(pid, &st, WNOHANG) == pid) {
      last_error_ = "asr_worker 启动后立刻退出";
      child_pid_.store(-1);
      return false;
    }
  }
  if (fd < 0) {
    last_error_ = "accept asr_worker 超时";
    ::kill(pid, SIGKILL);
    int st = 0;
    ::waitpid(pid, &st, 0);
    child_pid_.store(-1);
    return false;
  }
  {
    std::lock_guard<std::mutex> lk(fd_mutex_);
    if (conn_fd_ >= 0) ::close(conn_fd_);
    conn_fd_ = fd;
  }
  std::cerr << "[speech_agent_asr] asr_worker pid=" << pid
            << " sock=" << sock_path_ << std::endl;
  return true;
}

void SpeechAgentASR::KillWorker() {
  pid_t pid = child_pid_.exchange(-1);
  {
    std::lock_guard<std::mutex> lk(fd_mutex_);
    if (conn_fd_ >= 0) {
      ::shutdown(conn_fd_, SHUT_RDWR);
      ::close(conn_fd_);
      conn_fd_ = -1;
    }
  }
  if (pid > 0) {
    ::kill(pid, SIGKILL);
    int st = 0;
    ::waitpid(pid, &st, 0);
  }
}

bool SpeechAgentASR::Send(AsrMsg type, uint32_t seq, const void *payload,
                          uint32_t len) {
  std::lock_guard<std::mutex> lk(fd_mutex_);
  if (conn_fd_ < 0) return false;
  return asr_write_msg(conn_fd_, type, seq, payload, len);
}

void SpeechAgentASR::ReaderLoop() {
  for (;;) {
    int fd = -1;
    {
      std::lock_guard<std::mutex> lk(fd_mutex_);
      fd = conn_fd_;
    }
    if (stopping_.load()) break;
    if (fd < 0) {
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
      continue;
    }
    AsrHdr h{};
    std::string payload;
    if (!asr_read_msg(fd, &h, &payload)) {
      if (stopping_.load()) break;
      std::cerr << "[speech_agent_asr] asr_worker 连接断开，准备拉起"
                << std::endl;
      ready_ = false;
      {
        std::lock_guard<std::mutex> lk(fd_mutex_);
        if (conn_fd_ == fd) {
          ::close(conn_fd_);
          conn_fd_ = -1;
        }
      }
      {
        std::lock_guard<std::mutex> el(end_mutex_);
        end_done_ = true;
      }
      end_cv_.notify_all();
      continue;
    }
    const auto type = static_cast<AsrMsg>(h.type);
    if (type == AsrMsg::Ready) {
      ready_ = true;
      engine_ok_ = true;
      end_cv_.notify_all();
      std::cerr << "[speech_agent_asr] asr_worker Ready" << std::endl;
    } else if (type == AsrMsg::InitFail) {
      last_error_ = payload.empty() ? "asr_worker Init 失败" : payload;
      ready_ = false;
      end_cv_.notify_all();
    } else if (type == AsrMsg::Partial) {
      if (!payload.empty()) {
        std::lock_guard<std::mutex> tl(text_mutex_);
        text_ = payload;
      }
    } else if (type == AsrMsg::Final) {
      {
        std::lock_guard<std::mutex> lk(end_mutex_);
        std::lock_guard<std::mutex> tl(text_mutex_);
        if (!payload.empty()) text_ = payload;
        end_text_ = text_;
        end_done_ = true;
      }
      end_cv_.notify_all();
    } else if (type == AsrMsg::EndAck) {
      long seq = static_cast<long>(h.seq);
      long cur = end_ack_.load();
      while (cur < seq && !end_ack_.compare_exchange_weak(cur, seq)) {}
      {
        std::lock_guard<std::mutex> lk(end_mutex_);
        // 上一句的迟到 ACK 仅更新回收进度，不能提前结束当前句。
        if (seq == end_req_.load() && !end_done_) {
          end_done_ = true;
        }
      }
      end_cv_.notify_all();
    } else if (type == AsrMsg::Log) {
      std::cerr << payload << std::endl;
    }
  }
}

void SpeechAgentASR::ReaperLoop() {
  int crashes = 0;
  auto last = std::chrono::steady_clock::now();
  while (!stopping_.load()) {
    pid_t pid = child_pid_.load();
    if (pid > 0) {
      int st = 0;
      pid_t r = ::waitpid(pid, &st, WNOHANG);
      if (r == pid) {
        child_pid_.store(-1);
        ready_ = false;
        auto now = std::chrono::steady_clock::now();
        if (now - last > std::chrono::minutes(10)) crashes = 0;
        last = now;
        crashes++;
        int code = WIFEXITED(st) ? WEXITSTATUS(st)
                                 : (WIFSIGNALED(st) ? -WTERMSIG(st) : -1);
        std::cerr << "[speech_agent_asr] asr_worker 退出 code=" << code
                  << " 第 " << crashes << " 次" << std::endl;
        crash_count_.fetch_add(1);   // 上层据此判断"这句是被引擎崩掉打断的"
        // 崩掉的那个 worker 永远不会回 EndAck，end_req_ 会永久大于 end_ack_，
        // 那之后 Recognize() 就会一直以"上一句还在收尾"为由跳过。这里把账做平。
        end_ack_.store(end_req_.load());
        if (!engine_ok_.load()) {
          // 还没 Ready 就退了：交给 Init() 报错，不要在这里循环拉起。
          continue;
        }
        std::cerr << "[speech_agent_asr] 2s 后拉起 asr_worker" << std::endl;
        {
          std::lock_guard<std::mutex> lk(fd_mutex_);
          if (conn_fd_ >= 0) {
            ::close(conn_fd_);
            conn_fd_ = -1;
          }
        }
        {
          std::lock_guard<std::mutex> el(end_mutex_);
          end_done_ = true;
        }
        end_cv_.notify_all();
        if (stopping_.load()) break;
        if (crashes > 8) {
          std::cerr << "[speech_agent_asr] asr_worker 10 分钟内崩了 "
                    << crashes << " 次，先停 30s" << std::endl;
          std::this_thread::sleep_for(std::chrono::seconds(30));
          crashes = 0;
        } else {
          std::this_thread::sleep_for(std::chrono::seconds(2));
        }
        if (stopping_.load()) break;
        if (!SpawnWorker()) {
          std::cerr << "[speech_agent_asr] 拉起失败: " << last_error_
                    << std::endl;
        }
      }
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(200));
  }
}

bool SpeechAgentASR::Begin() {
  if (!ready_.load()) return false;
  abandoned_.store(false);
  {
    std::lock_guard<std::mutex> tl(text_mutex_);
    text_.clear();  // 不沿用上一句的 partial
  }
  return Send(AsrMsg::Begin, 0, nullptr, 0);
}

bool SpeechAgentASR::Feed(const double *samples, size_t count) {
  if (!ready_.load() || samples == nullptr || count == 0) return false;
  static constexpr size_t kMaxFeedSamples = 16000u * 20u;
  if (count > kMaxFeedSamples) return false;
  static constexpr size_t kChunk = 640;
  size_t off = 0;
  while (off < count) {
    const size_t n = std::min(kChunk, count - off);
    std::vector<int16_t> pcm(n);
    for (size_t i = 0; i < n; ++i) {
      double v = std::round(samples[off + i]);
      v = std::max(-32768.0, std::min(32767.0, v));
      pcm[i] = static_cast<int16_t>(v);
    }
    if (!Send(AsrMsg::Audio, 0, pcm.data(),
              static_cast<uint32_t>(n * sizeof(int16_t)))) {
      return false;
    }
    off += n;
  }
  return true;
}

std::string SpeechAgentASR::End(int wait_ms) {
  if (!ready_.load()) return "";
  const long seq = ++end_req_;
  {
    std::lock_guard<std::mutex> lk(end_mutex_);
    end_done_ = false;
    end_text_.clear();
  }
  if (!Send(AsrMsg::End, static_cast<uint32_t>(seq), nullptr, 0)) return "";
  if (wait_ms < 2500) wait_ms = 2500;
  if (wait_ms > 20000) wait_ms = 20000;
  std::unique_lock<std::mutex> lk(end_mutex_);
  if (!end_cv_.wait_for(lk, std::chrono::milliseconds(wait_ms),
                        [this] { return end_done_ || !ready_.load(); })) {
    std::string partial;
    {
      std::lock_guard<std::mutex> tl(text_mutex_);
      partial = text_;
    }
    std::cerr << "FINALTIMEOUT\tseq=" << seq << "\twait=" << wait_ms
              << "ms\t[" << partial << "]" << std::endl;
    return partial;
  }
  return end_text_;
}

void SpeechAgentASR::AbortStream() {
  if (!ready_.load()) return;
  Send(AsrMsg::Abort, 0, nullptr, 0);
}

void SpeechAgentASR::Reset() {
  if (!ready_.load() && child_pid_.load() <= 0) return;
  abandoned_.store(true);
  Send(AsrMsg::Reset, 0, nullptr, 0);
  {
    std::lock_guard<std::mutex> tl(text_mutex_);
    text_.clear();
  }
  {
    // 只放行卡在 End() 里的调用。end_ack_ 必须等 worker 真的 EndAck，
    // 否则 Recognize 会以为上一句已经收完，立刻再开一句。
    std::lock_guard<std::mutex> el(end_mutex_);
    end_text_.clear();
    end_done_ = true;
  }
  end_cv_.notify_all();
}

std::string SpeechAgentASR::Recognize(const std::vector<double> &samples) {
  if (!ready_.load() || samples.empty()) return "";
  if (end_req_.load() > end_ack_.load()) {
    std::cerr << "[speech_agent_asr] Recognize 跳过：上一句还在收尾" << std::endl;
    return "";
  }
  Begin();
  Feed(samples.data(), samples.size());
  return End(12000);
}

void SpeechAgentASR::Shutdown() {
  stopping_ = true;
  ready_ = false;
  end_cv_.notify_all();
  Send(AsrMsg::Quit, 0, nullptr, 0);
  KillWorker();
  if (reader_.joinable()) reader_.join();
  if (reaper_.joinable()) reaper_.join();
  if (listen_fd_ >= 0) {
    ::close(listen_fd_);
    listen_fd_ = -1;
  }
  if (!sock_path_.empty()) ::unlink(sock_path_.c_str());
}

#include "speech_agent_asr_engine.h"

#include <dlfcn.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <vector>
#include <exception>
#include <iostream>
#include <functional>

namespace {

// 和 TTS 一样：ASR 引擎的 .so 也引用了 OpenMP 符号，进程里没有 libgomp 会
// "symbol lookup error" 直接退出。官方 setup_env.sh 用 LD_PRELOAD，这里用
// RTLD_GLOBAL 预加载达到同样效果。
void PreloadOpenMP() {
  static bool inited = false;
  if (inited) return;
  inited = true;
  const char *candidates[] = {
      "/usr/lib/aarch64-linux-gnu/libgomp.so.1",
      "libgomp.so.1",
  };
  for (const char *path : candidates) {
    if (dlopen(path, RTLD_NOW | RTLD_GLOBAL) != nullptr) return;
  }
  std::cerr << "[speech_agent_asr] 警告: libgomp 加载失败，识别时可能崩" << std::endl;
}

long MsSince(std::chrono::steady_clock::time_point t0) {
  return (long)std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now() - t0).count();
}

}  // namespace

void SpeechAgentAsrEngine::OnText(const char *text, int is_final, void *user) {
  auto *ctx = static_cast<CallbackCtx *>(user);
  if (ctx == nullptr || ctx->self == nullptr || text == nullptr) return;
  auto *self = ctx->self;
  // 迟到的回调（上一句的 final 在我们放弃等待之后才来）不能算到当前这句头上，
  // 否则会出现"答非所问 / 串台 / 空文本但下一句莫名其妙有字"。
  if (ctx->gen.load() != self->gen_.load()) {
    if (getenv("MB_ASR_DEBUG") != nullptr) {
      fprintf(stdout, "STALE\tgen=%ld\tcur=%ld\t%s\n", ctx->gen.load(),
              self->gen_.load(), text);
      fflush(stdout);
    }
    return;
  }
  if (getenv("MB_ASR_STREAM") != nullptr || getenv("MB_ASR_DEBUG") != nullptr) {
    static const char *tag = is_final ? "FINAL" : "PARTIAL";
    fprintf(stdout, "%s\t%s\n", tag, text);
    fflush(stdout);
  }
  if (is_final) {
    {
      std::lock_guard<std::mutex> lk(self->end_mutex_);
      std::lock_guard<std::mutex> tl(self->text_mutex_);
      if (text[0] != '\0') self->text_ = text;
      self->end_text_ = self->text_;   // 保留最后一条（final 覆盖 partial）
      self->end_done_ = true;
      self->final_seen_ = true;        // "SDK 收尾结束"的唯一可靠信号
    }
    self->end_cv_.notify_all();
    if (self->text_listener_) self->text_listener_(text, 1);
    return;
  }
  if (text[0] != '\0') {
    {
      std::lock_guard<std::mutex> tl(self->text_mutex_);
      self->text_ = text;  // partial：只更新，不结束
    }
    if (self->text_listener_) self->text_listener_(text, 0);
  }
}

SpeechAgentAsrEngine::~SpeechAgentAsrEngine() { Shutdown(); }

bool SpeechAgentAsrEngine::Init(const std::string &sdk_root) {
  sdk_root_ = sdk_root;
  PreloadOpenMP();

  std::string boot_path = sdk_root_ + "/lib/libspeech_agent_asr_bootstrap.so";
  boot_handle_ = dlopen(boot_path.c_str(), RTLD_NOW | RTLD_GLOBAL);
  if (boot_handle_ == nullptr) {
    last_error_ = std::string("dlopen ") + boot_path + " 失败: " + dlerror();
    return false;
  }
  auto boot_init = reinterpret_cast<BootInitFn>(
      dlsym(boot_handle_, "speech_agent_asr_init"));
  deinit_ = reinterpret_cast<BootDeinitFn>(
      dlsym(boot_handle_, "speech_agent_asr_deinit"));
  if (boot_init == nullptr || deinit_ == nullptr) {
    last_error_ = "bootstrap 里没有 speech_agent_asr_init/deinit";
    return false;
  }
  lib_handle_ = boot_init(sdk_root_.c_str());
  if (lib_handle_ == nullptr) {
    last_error_ =
        "speech_agent_asr_init 返回空（检查 LD_LIBRARY_PATH 是否含 "
        + sdk_root_ + "/lib 与 /resource/engine/asr，以及资源是否完整）";
    return false;
  }
  create_ = reinterpret_cast<SaCreateFn>(dlsym(lib_handle_, "sa_asr_create"));
  write_ = reinterpret_cast<SaWriteFn>(dlsym(lib_handle_, "sa_asr_write"));
  finish_ = reinterpret_cast<SaFinishFn>(dlsym(lib_handle_, "sa_asr_finish"));
  destroy_ = reinterpret_cast<SaDestroyFn>(dlsym(lib_handle_, "sa_asr_destroy"));
  reset_ = reinterpret_cast<SaResetFn>(dlsym(lib_handle_, "sa_asr_reset"));
  if (create_ == nullptr || write_ == nullptr || finish_ == nullptr ||
      destroy_ == nullptr) {
    last_error_ = "libasr_sdk 缺少 sa_asr_create/write/finish/destroy 符号";
    return false;
  }
  {
    std::lock_guard<std::mutex> lk(end_mutex_);
    closing_ = false;
    end_done_ = false;
    end_text_.clear();
  }
  // 会话在初始化时就建好（和官方节点一致）：新版 SDK(>=1.0.1) 的 create 要加载
  // 模型，一次约 20~30s，不能每句都付这个代价；建好后每句用 sa_asr_reset 复用。
  // 旧版 SDK 没有 reset，就退化回旧的每句 destroy/create（create 很快）。
  handle_ctx_ = new CallbackCtx(this, 0);
  cb_ctxs_.push_back(std::unique_ptr<CallbackCtx>(handle_ctx_));
  {
    auto t0 = std::chrono::steady_clock::now();
    int rc = create_(&handle_, &SpeechAgentAsrEngine::OnText, handle_ctx_);
    const long ms = static_cast<long>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - t0).count());
    if (rc != 0 || handle_ == nullptr) {
      last_error_ = "sa_asr_create 失败 rc=" + std::to_string(rc);
      handle_ = nullptr;
      handle_ctx_ = nullptr;
      return false;
    }
    std::cout << "[speech_agent_asr] 会话已建立(" << ms << "ms)，"
              << (reset_ != nullptr ? "支持 reset 复用" : "旧 SDK 无 reset，每句重建")
              << std::endl;
  }
  worker_ = std::thread(&SpeechAgentAsrEngine::WorkerLoop, this);
  ready_ = true;
  return true;
}

/* ---------------------------- 队列 ---------------------------- */

void SpeechAgentAsrEngine::Push(Item item) {
  {
    std::lock_guard<std::mutex> lk(queue_mutex_);
    if (queue_.size() >= kMaxQueue) {
      // 丢最旧的一条音频，别让采集侧被拖住
      for (auto it = queue_.begin(); it != queue_.end(); ++it) {
        if (it->type == Cmd::kAudio) {
          queue_.erase(it);
          break;
        }
      }
    }
    queue_.push_back(std::move(item));
  }
  queue_cv_.notify_one();
}

bool SpeechAgentAsrEngine::Begin() {
  if (!ready_.load()) return false;
  Push(Item{Cmd::kStart, {}});
  return true;
}

bool SpeechAgentAsrEngine::Feed(const double *samples, size_t count) {
  if (!ready_.load() || samples == nullptr || count == 0) return false;
  // 一次最多喂 20 秒：异常大的缓冲会让 SDK 内部按错位的长度去分配，
  // 直接 bad_alloc（它抛在自己线程里，接不住）
  static constexpr size_t kMaxFeedSamples = 16000u * 20u;
  if (count > kMaxFeedSamples) return false;
  // SDK 内部按 1280 字节（640 样本 / 40ms）切帧。把整句/预录一次性
  // sa_asr_write 进去，它会按错位的长度去分配 → 未捕获 bad_alloc。
  // 所有入口（开口首包、Recognize 整句、追实时突发）都在这里切成 40ms。
  static constexpr size_t kChunk = 640;
  size_t off = 0;
  while (off < count) {
    const size_t n = std::min(kChunk, count - off);
    Item item;
    item.type = Cmd::kAudio;
    item.data.resize(n);
    for (size_t i = 0; i < n; ++i) {
      double v = std::round(samples[off + i]);
      v = std::max(-32768.0, std::min(32767.0, v));
      item.data[i] = static_cast<int16_t>(v);
    }
    Push(std::move(item));
    off += n;
  }
  return true;
}

bool SpeechAgentAsrEngine::FeedS16(const int16_t *samples, size_t count) {
  if (!ready_.load() || samples == nullptr || count == 0) return false;
  static constexpr size_t kMaxFeedSamples = 16000u * 20u;
  if (count > kMaxFeedSamples) return false;
  static constexpr size_t kChunk = 640;
  size_t off = 0;
  while (off < count) {
    const size_t n = std::min(kChunk, count - off);
    Item item;
    item.type = Cmd::kAudio;
    item.data.assign(samples + off, samples + off + n);
    Push(std::move(item));
    off += n;
  }
  return true;
}

void SpeechAgentAsrEngine::RequestEnd(long seq) {
  if (!ready_.load()) return;
  if (seq <= 0) {
    seq = ++end_req_;
  } else {
    long cur = end_req_.load();
    while (cur < seq && !end_req_.compare_exchange_weak(cur, seq)) {}
  }
  {
    std::lock_guard<std::mutex> lk(end_mutex_);
    end_done_ = false;
    end_text_.clear();
  }
  Item end_item;
  end_item.type = Cmd::kEnd;
  end_item.seq = seq;
  Push(std::move(end_item));
}

std::string SpeechAgentAsrEngine::End(int wait_ms) {
  if (!ready_.load()) return "";
  const long seq = ++end_req_;
  {
    std::lock_guard<std::mutex> lk(end_mutex_);
    end_done_ = false;
    end_text_.clear();
  }
  Item end_item;
  end_item.type = Cmd::kEnd;
  end_item.seq = seq;
  Push(std::move(end_item));
  // 字到就返回：OnText(is_final) 置 end_done_。sa_asr_finish 还要再堵 ~2.8s
  // 才 destroy（17:48 四句 finishing→destroying 都是 2.6~3.1s）。那段时间
  // 字已经有了，上层可以先出字、开 TTS。
  // 17:49 崩：final 一到 End() 返回 → MuteForThink/Reset 把队列里还在跑的
  // kEnd 清掉 → finish 没走到 destroy → 下一句再 finish 叠在 SDK worker 上
  // → sRecAudioWrite bad_alloc。所以 Reset 不再清正在处理的 kEnd；worker
  // 必须把 finish+destroy 做完再 ack。Recognize 仍看 end_ack_，挡着重开。
  if (wait_ms < 2500) wait_ms = 2500;
  if (wait_ms > 20000) wait_ms = 20000;
  std::unique_lock<std::mutex> lk(end_mutex_);
  if (!end_cv_.wait_for(lk, std::chrono::milliseconds(wait_ms),
                        [this] { return end_done_; })) {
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

void SpeechAgentAsrEngine::AbortStream() {
  if (!ready_.load()) return;
  Push(Item{Cmd::kAbort, {}});
}

void SpeechAgentAsrEngine::Reset() {
  if (!ready_.load()) return;
  abandoned_.store(true);   // 让调用方知道这句是被主动打断的，不要再兜底
  {
    // 只丢掉还没写进 SDK 的音频。正在跑的 kEnd/kStart 必须留着：
    // 17:49 把 kEnd 清掉后 finish 没走到 destroy，下一句再 finish 就
    // sRecAudioWrite bad_alloc。SDK 会话仍留给 worker 自己收尾。
    std::lock_guard<std::mutex> lk(queue_mutex_);
    std::deque<Item> keep;
    while (!queue_.empty()) {
      Item it = std::move(queue_.front());
      queue_.pop_front();
      if (it.type == Cmd::kEnd || it.type == Cmd::kStart || it.type == Cmd::kQuit)
        keep.push_back(std::move(it));
    }
    queue_ = std::move(keep);
  }
  {
    std::lock_guard<std::mutex> tl(text_mutex_);
    text_.clear();
  }
  {
    // 把可能正卡在 End() 里的调用放出来：结果按空串算。
    // 18:55 之前这里还把 end_ack_ 抬到 end_req_，等于告诉 Recognize
    // 「上一句已经收完了」。kEnd 其实还在 worker 里 finish，下一句再
    // Begin/finish 就会叠会话。ack 只允许 kEnd 真正做完时再往前走。
    std::lock_guard<std::mutex> el(end_mutex_);
    end_text_.clear();
    end_done_ = true;
  }
  end_cv_.notify_all();
}

std::string SpeechAgentAsrEngine::Recognize(const std::vector<double> &samples) {
  if (!ready_.load() || samples.empty()) return "";
  // 流式会话还在收尾时不要再开一句：15:13 就是 End 超时后立刻 Recognize，
  // 上一句的 sa_asr_finish 还在 SDK worker 里，下一句 finish 抛 bad_alloc。
  if (end_req_.load() > end_ack_.load()) {
    std::cerr << "[speech_agent_asr] Recognize 跳过：上一句还在收尾" << std::endl;
    return "";
  }
  Begin();
  Feed(samples.data(), samples.size());
  return End(12000);
}

/* ---------------------------- 工作线程 ---------------------------- */

void SpeechAgentAsrEngine::WorkerLoop() {
  // 会话句柄 handle_ 在 Init 里建好；有 sa_asr_reset 时整段进程复用，
  // 旧 SDK（没有 reset）才每句 destroy/create。
  bool finished = false;   // 当前会话已经 finish（还没回收）
  bool clean = true;       // 句柄是新建/reset 后的干净状态，可直接喂下一句
  uint64_t write_errors = 0;
  auto t_start = std::chrono::steady_clock::now();
  long feed_ms = 0;      // 这一句的音频总时长（毫秒）
  auto t_feed_done = std::chrono::steady_clock::now();
  bool fed_since_start = false;   // 这一句有没有喂过音频（决定收尾要不要排空）
  std::vector<int16_t> pending;   // 不足 640 的尾巴，攒满一帧再 write
  static constexpr size_t kSdkFrame = 640;
  // MB_ASR_DUMP / MB_ASR_DUMP_PATH：把真正喂进 SDK 的 PCM 原样落盘（16k 单声道 int16），
  // 崩溃后可以拿这段字节在复现程序里原样重放，确认到底是数据问题还是时序问题。
  // 压测时由 start.py 把路径指到 audio_test/runs/<ts>/dump/，生产不设就不落盘。
  const char *dump_path = getenv("MB_ASR_DUMP_PATH");
  if (dump_path == nullptr && getenv("MB_ASR_DUMP") != nullptr) dump_path = "/tmp/asr_feed.raw";
  FILE *dump_fp = nullptr;
  long dump_total = 0;            // 已落盘的样本数（= 文件字节数 / 2）

  auto write_frame = [&](const int16_t *pcm, size_t n, const char *what) -> int {
    if (handle_ == nullptr || finished || pcm == nullptr || n == 0) return 0;
    int wr = -1;
    if (dump_path != nullptr) {
      if (dump_fp == nullptr) {
        dump_fp = fopen(dump_path, "ab");
        if (dump_fp != nullptr) setvbuf(dump_fp, nullptr, _IOFBF, 1 << 16);
      }
      if (dump_fp != nullptr) {
        fwrite(pcm, sizeof(int16_t), n, dump_fp);
        dump_total += (long)n;
      }
    }
    try {
      wr = write_(handle_, pcm, n * sizeof(int16_t));
    } catch (const std::exception &e) {
      std::cerr << "[speech_agent_asr] " << what << " write 抛异常: " << e.what() << std::endl;
      wr = -1;
    } catch (...) {
      std::cerr << "[speech_agent_asr] " << what << " write 抛未知异常" << std::endl;
      wr = -1;
    }
    return wr;
  };
  auto flush_pending = [&](bool pad) {
    if (pending.empty() || handle_ == nullptr || finished) {
      pending.clear();
      return;
    }
    if (pad && pending.size() % kSdkFrame != 0) {
      pending.resize(pending.size() + (kSdkFrame - pending.size() % kSdkFrame), 0);
    }
    size_t off = 0;
    while (off + kSdkFrame <= pending.size()) {
      write_frame(pending.data() + off, kSdkFrame, "flush");
      off += kSdkFrame;
      feed_ms += 40;
    }
    pending.erase(pending.begin(), pending.begin() + static_cast<long>(off));
    if (!pad) return;
    pending.clear();
  };

  // SDK 是 C++ 写的，极短/空的音频上 sa_asr_finish 会抛 std::bad_alloc 把整个进程带走。
  // 这里把所有 SDK 调用包起来：抛了就丢掉这次会话，进程继续活着（下句重建）。
  auto safe_finish = [this](void *h, const char *what) {
    if (h == nullptr) return;
    try {
      finish_(h);
    } catch (const std::exception &e) {
      std::cerr << "[speech_agent_asr] " << what << " finish 抛异常: " << e.what() << std::endl;
    } catch (...) {
      std::cerr << "[speech_agent_asr] " << what << " finish 抛未知异常" << std::endl;
    }
  };
  auto safe_destroy = [this](void *h, const char *what) {
    if (h == nullptr) return;
    try {
      destroy_(h);
    } catch (const std::exception &e) {
      std::cerr << "[speech_agent_asr] " << what << " destroy 抛异常: " << e.what() << std::endl;
    } catch (...) {
      std::cerr << "[speech_agent_asr] " << what << " destroy 抛未知异常" << std::endl;
    }
  };

  // 收尾前排空：SDK 的 finish **不**等它自己的 worker 把队列里的音频写完。
  // 我们喂完最后一包立刻 finish，它的 worker 还在 sRecAudioWrite 里给"正在收尾"
  // 的会话拼字符串（srec.so 0x71288 → 0x6e0cc string::_M_create），长度被算成
  // 天文数字 → std::bad_alloc。这个异常抛在它自己的线程里，下面的 try/catch
  // 接不到，只能 terminate → abort。
  //
  // 旧逻辑用 `now >= t_feed_done + kDrainMs` 判断"已经排空过了就跳过"。
  // 生产路径上 VAD 的 end_silence 正好是 250ms，等嘴停再 End()——比较几乎
  // 永远成立，drain 形同虚设（14:05:58 那次崩溃的 finishing 前就没有"前排空"）。
  // VAD 等的是"人停嘴"，不是"SDK 写完"，所以这里改为：只要这句喂过音频，
  // finish 前无条件再让出 kDrainMs。
  static const int kDrainMs = [] {
    const char *s = getenv("MB_ASR_DRAIN_MS");
    int v = s ? atoi(s) : 200;
    if (v < 0) v = 0;
    if (v > 2000) v = 2000;
    return v;
  }();
  // 只在写得比实时快时把节奏拉回 1×。生产麦克风本就是实时到达；
  // 再按 2.6× 拉慢等于给 SDK 喂「墙钟 2.6s / 音频 1s」的带空洞帧，
  // finish 时 sRecAudioWrite 和 poll 时 sRecGetResult 都会炸
  // （15:39/15:41 finishing bad_alloc，15:49 开会话 4s 后 SIGSEGV）。
  auto drain_before_finish = [&](const char *what) {
    if (!fed_since_start) return;
    const long wall = MsSince(t_start);
    long remain = feed_ms - wall;
    if (remain < 0) remain = 0;
    long wait = static_cast<long>(kDrainMs) + remain;
    if (wait > 4000) wait = 4000;
    if (wait > 0) {
      std::this_thread::sleep_for(std::chrono::milliseconds(wait));
    }
    std::cout << "[speech_agent_asr] " << what << " 前排空 " << wait
              << "ms (feed=" << feed_ms << "ms wall=" << wall
              << "ms remain=" << remain << "ms)" << std::endl;
  };

  // destroy 之后、create 之前的静置。SDK 同一时刻只允许一个会话，必须先销毁
  // 再新建；但 sa_asr_destroy 返回并不等于它内部的 AsrSession::worker_loop
  // 已经退出——1~2ms 后立刻 create（14:05:55.888 destroy / .889 create）会让
  // 新会话的 sRecAudioWrite 踩到还没退干净的堆，std::string 长度被算成天文
  // 数字 → 未捕获 bad_alloc。这个间隔以前只在 abandoned_（Reset 打断）时才
  // 睡，正常换句走不到。现在无条件睡。
  static const long kSettleMs = [] {
    const char *v = getenv("MB_ASR_SETTLE_MS");
    long ms = v ? atol(v) : 300;
    return ms < 0 ? 0 : (ms > 3000 ? 3000 : ms);
  }();
  bool need_create_settle = false;
  auto after_destroy = [&](const char *what) {
    handle_ = nullptr;
    handle_ctx_ = nullptr;
    finished = false;
    clean = false;
    need_create_settle = true;
    (void)what;
  };
  auto before_create = [&](const char *what) {
    if (!need_create_settle || kSettleMs <= 0) {
      need_create_settle = false;
      return;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(kSettleMs));
    std::cout << "[speech_agent_asr] " << what << " destroy→create 静置 "
              << kSettleMs << "ms" << std::endl;
    need_create_settle = false;
  };

  // 一句结束后的回收：有 sa_asr_reset 就清空状态、保留句柄（新版官方做法），
  // 否则退回销毁（下次 kStart 再 create）。返回 true 表示会话可复用。
  auto recycle_session = [&](const char *what) -> bool {
    finished = true;
    if (reset_ != nullptr && handle_ != nullptr) {
      int rr = -1;
      try {
        rr = reset_(handle_);
      } catch (const std::exception &e) {
        std::cerr << "[speech_agent_asr] " << what << " reset 抛异常: " << e.what()
                  << std::endl;
      } catch (...) {
        std::cerr << "[speech_agent_asr] " << what << " reset 抛未知异常" << std::endl;
      }
      if (rr == 0) {
        finished = false;
        clean = true;   // 已清空，下一句直接复用
        return true;
      }
      std::cerr << "[speech_agent_asr] " << what << " sa_asr_reset 失败 rc=" << rr
                << std::endl;
    }
    safe_destroy(handle_, what);
    after_destroy(what);
    return false;
  };

  // 收尾闸门：destroy 之前必须等上一句自己的 final 回调。
  // 依据：SDK 的 final 是在它内部解码线程真正收尾后才发的，所以"final 到了"
  // 等价于"那条线程已经不在 sRecAudioWrite 里了"。早期版本不看这个信号、
  // 也不等，直接 destroy → 线程踩到已释放状态，构造 std::string 抛未捕获的
  // bad_alloc → SIGABRT（sig=6）。
  // 为什么不能改成"延迟一会儿再 destroy"：SDK 同一时刻只允许一个活跃会话，
  // 旧句柄挂着会让 sa_asr_create 直接失败（"session already active"），
  // 表现为新句子完全识别不出来。
  // 少于这个时长（毫秒）的会话不值得 finish：SDK 对"几乎没有音频"的会话
  // 往往不吐 final，finish 会空等，最后变成 NOFINAL（崩溃残留风险）。
  static const long kFinishMinMs = [] {
    const char *v = getenv("MB_ASR_FINISH_MIN_MS");
    long ms = v ? atol(v) : 300;
    return ms < 0 ? 0 : (ms > 3000 ? 3000 : ms);
  }();
  static const long kFinalGraceMs = [] {
    const char *v = getenv("MB_ASR_DESTROY_GRACE_MS");
    long ms = v ? atol(v) : 3000;
    if (ms < 0) ms = 0;
    if (ms > 15000) ms = 15000;
    return ms;
  }();
  auto wait_final = [this](long grace_ms, const char *what) -> bool {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(grace_ms);
    std::unique_lock<std::mutex> el(end_mutex_);
    const bool got = end_cv_.wait_until(el, deadline, [this] { return final_seen_.load(); });
    if (!got) {
      // 这是唯一"没有收尾证据就销毁"的路径，也就是崩溃残留风险所在：
      // 必须无条件打出来，不能只在调试开关下可见。
      std::cerr << "NOFINAL\t" << what << "\tgrace=" << grace_ms
                << "ms（没等到 final 就销毁，有踩崩风险）" << std::endl;
      // 没 final 证据就 destroy 是崩溃残留路径：再让出一小段，
      // 给 SDK worker 一个离开 sRecAudioWrite 的机会。
      std::this_thread::sleep_for(std::chrono::milliseconds(400));
    }
    return got;
  };

  for (;;) {
    Item item;
    {
      std::unique_lock<std::mutex> lk(queue_mutex_);
      queue_cv_.wait(lk, [this] {
        return !queue_.empty() || !ready_.load();
      });
      if (!ready_.load() && queue_.empty()) break;
      item = std::move(queue_.front());
      queue_.pop_front();
    }

    switch (item.type) {
      case Cmd::kQuit:
        if (handle_ != nullptr) {
          if (!finished && !clean) {
            flush_pending(true);
            safe_finish(handle_, "退出时");
          }
          safe_destroy(handle_, "退出时");
          handle_ = nullptr;
          handle_ctx_ = nullptr;
          finished = false;
          clean = false;
        }
        return;

      case Cmd::kStart:
        if (handle_ != nullptr && !clean) {  // 上一句没收干净（异常路径，正常走 kEnd）
          if (!finished && feed_ms >= kFinishMinMs) {
            flush_pending(true);
            drain_before_finish("上一句");
            safe_finish(handle_, "上一句");
            // 等到它的 final（= SDK 解码线程收尾结束），再回收才安全
            wait_final(kFinalGraceMs, "上一句");
          } else if (!finished) {
            // 没喂够音频：SDK 不会给 final，finish 只会空等几分钟
            std::cerr << "DESTROY\tshort=" << feed_ms << "ms（跳过 finish）"
                      << std::endl;
          } else if (!final_seen_.load()) {
            wait_final(kFinalGraceMs, "上一句(已finish)");
          }
          recycle_session("上一句");
        }
        {
          std::lock_guard<std::mutex> el(end_mutex_);
          end_done_ = false;          // 清掉上一句的 final 标记，别让新句子"直接就绪"
          end_text_.clear();
          final_seen_ = false;
        }
        {
          std::lock_guard<std::mutex> tl(text_mutex_);
          text_.clear();
        }
        write_errors = 0;
        feed_ms = 0;
        fed_since_start = false;
        pending.clear();
        abandoned_.store(false);   // 新一句开始，Reset 标记复位
        t_start = std::chrono::steady_clock::now();
        if (handle_ != nullptr) {
          // 复用上一句 reset 好的会话：不 create（新版 create 要 ~20-30s）。
          // 只把回调代际切到本句，旧句迟到的回调会被 OnText 丢掉。
          const long my_gen = ++gen_;
          if (handle_ctx_ != nullptr) handle_ctx_->gen.store(my_gen);
          finished = false;
          clean = false;
          if (getenv("MB_ASR_DEBUG") != nullptr) {
            fprintf(stdout, "STREAM\treuse\n");
            fflush(stdout);
          }
        } else {
          before_create("开句");
          {
            auto t0 = std::chrono::steady_clock::now();
            int rc = -1;
            // 本句的会话代际：回调里用它判断"这是不是当前这句"
            const long my_gen = ++gen_;
            CallbackCtx *ctx = new CallbackCtx(this, my_gen);
            handle_ctx_ = ctx;
            // 不回收旧 ctx：SDK 可能在任何时刻回调，释放即 use-after-free
            cb_ctxs_.push_back(std::unique_ptr<CallbackCtx>(ctx));
            try {
              rc = create_(&handle_, &SpeechAgentAsrEngine::OnText, ctx);
            } catch (const std::exception &e) {
              std::cerr << "[speech_agent_asr] create 抛异常: " << e.what() << std::endl;
              handle_ = nullptr;
            } catch (...) {
              std::cerr << "[speech_agent_asr] create 抛未知异常" << std::endl;
              handle_ = nullptr;
            }
            if (rc != 0 || handle_ == nullptr) {
              std::cerr << "[speech_agent_asr] sa_asr_create 失败" << std::endl;
              handle_ = nullptr;
              handle_ctx_ = nullptr;
            } else {
              finished = false;
              clean = false;
              if (getenv("MB_ASR_DEBUG") != nullptr) {
                fprintf(stdout, "STREAM\tcreate=%ldms\n", MsSince(t0));
                fflush(stdout);
              }
            }
          }
        }
        if (dump_path != nullptr) {
          fprintf(stdout, "DUMP\tsession begin\tsamples=%ld\n", dump_total);
          fflush(stdout);
        }
        break;

      case Cmd::kAudio:
        // SDK write_audio 内部按 1280 字节（640 样本）切帧，余数留着。
        // 我们这边也只写整帧：不足的尾巴攒着，End 时再补零 flush。
        // 已经 finish 过的会话不能再写。
        if (handle_ != nullptr && !finished && !item.data.empty()) {
          pending.insert(pending.end(), item.data.begin(), item.data.end());
          size_t off = 0;
          while (off + kSdkFrame <= pending.size()) {
            int wr = write_frame(pending.data() + off, kSdkFrame, "audio");
            write_errors = (wr == 0) ? 0 : write_errors + 1;
            if (write_errors != 0 && write_errors % 50 == 0) {
              std::cerr << "[speech_agent_asr] sa_asr_write 连续报错 "
                        << write_errors << " 次" << std::endl;
            }
            if (write_errors >= 30) {
              pending.clear();
              drain_before_finish("写坏了");
              safe_finish(handle_, "写坏了");
              wait_final(kFinalGraceMs, "写坏了");
              recycle_session("写坏了");
              write_errors = 0;
              break;
            }
            off += kSdkFrame;
            feed_ms += 40;
          }
          if (off > 0) pending.erase(pending.begin(), pending.begin() + static_cast<long>(off));
        }
        t_feed_done = std::chrono::steady_clock::now();
        fed_since_start = true;
        if (handle_ != nullptr && !finished && feed_ms > 0) {
          const long wall = MsSince(t_start);
          if (feed_ms > wall + 80) {
            std::this_thread::sleep_for(
                std::chrono::milliseconds(feed_ms - wall - 80));
          }
        }
        break;

      case Cmd::kEnd: {
        std::string out;
        if (handle_ != nullptr && !finished) {
          flush_pending(true);
          drain_before_finish("收尾");
          // 注意：**任何情况下都先 finish 再 destroy**。思必驰 SDK 被
          // "没 finish 直接 destroy" 之后，下一个会话 finish 时它自己的
          // 线程会抛 std::bad_alloc 把整个进程带走（11:02 / 11:31 两次崩溃
          // 都是这个套路：先出现一条只有 "destroying session" 没有
          // "finishing session" 的会话，紧接着的下一次 finish 就崩）。
          {
            auto t_fin = std::chrono::steady_clock::now();
            safe_finish(handle_, "收尾");
            wait_final(kFinalGraceMs, "收尾");
            const long fin_ms = MsSince(t_fin);
            {
              std::lock_guard<std::mutex> lk(end_mutex_);
              std::lock_guard<std::mutex> tl(text_mutex_);
              if (end_done_) out = end_text_;
              else out = text_;
            }
            if (getenv("MB_ASR_DEBUG") != nullptr || getenv("MB_ASR_STREAM") != nullptr) {
              fprintf(stdout,
                      "PHASE\taudio=%ldms feed=%ldms finish=%ldms total=%ldms text=[%s]\n",
                      feed_ms, MsSince(t_start) - fin_ms, fin_ms,
                      MsSince(t_start), out.c_str());
              fflush(stdout);
            }
            // wait_final 等到了 OnText(is_final)，SDK worker 已不在
            // sRecAudioWrite。必须在这里销毁：17:29 那次 finish 后把会话
            // 挂过整段 TTS（58s），下一句 destroy→create→finish 立刻
            // sRecAudioWrite bad_alloc。僵尸会话比「finish 后马上 destroy」更毒。
            // 回收：有 reset 就清空复用（不销毁），没有才销毁。官方做法是
            // finish → reset，会话句柄整段进程只 create 一次。
            recycle_session("收尾");

            // MB_ASR_FINISH_SETTLE_MS：压测 A/B 用，默认 0
            if (const char *sv = getenv("MB_ASR_FINISH_SETTLE_MS")) {
              int settle = atoi(sv);
              if (settle > 0) {
                const int ms = settle > 20000 ? 20000 : settle;
                fprintf(stdout, "SETTLE\t%dms\n", ms);
                fflush(stdout);
                std::this_thread::sleep_for(std::chrono::milliseconds(ms));
              }
            }
          }
        }
        if (dump_path != nullptr) {
          if (dump_fp != nullptr) fflush(dump_fp);
          fprintf(stdout, "DUMP\tsession end\tsamples=%ld\n", dump_total);
          fflush(stdout);
        }
        {
          std::lock_guard<std::mutex> lk(end_mutex_);
          end_text_ = out;
          end_done_ = true;
        }
        if (item.seq > 0) {
          long cur = end_ack_.load();
          while (cur < item.seq && !end_ack_.compare_exchange_weak(cur, item.seq)) {}
        }
        end_cv_.notify_all();
        if (end_ack_listener_) end_ack_listener_(item.seq);
        feed_ms = 0;
        break;
      }

      case Cmd::kAbort:
        if (handle_ != nullptr) {
          // 喂过音频太少的会话不要 finish：SDK 对这种会话不吐 final。
          if (!finished && feed_ms >= kFinishMinMs) {
            flush_pending(true);
            drain_before_finish("取消");
            safe_finish(handle_, "取消");
            wait_final(kFinalGraceMs, "取消");
          } else if (!finished) {
            std::cerr << "ABORT\tshort=" << feed_ms << "ms（不 finish，直接 recycle）"
                      << std::endl;
          }
          recycle_session("取消");
        }
        {
          std::lock_guard<std::mutex> tl(text_mutex_);
          text_.clear();
        }
        feed_ms = 0;
        break;
    }
  }
  // Shutdown() 不 push kQuit，而是 ready_=false 让上面的 wait 直接 break；
  // 走到这里时复用着的会话句柄还在，必须在这里销毁，否则 deinit 时 SDK 会踩空。
  if (handle_ != nullptr) {
    if (!finished && !clean) {
      flush_pending(true);
      safe_finish(handle_, "退出时");
    }
    safe_destroy(handle_, "退出时");
    handle_ = nullptr;
    handle_ctx_ = nullptr;
  }
}

void SpeechAgentAsrEngine::Shutdown() {
  if (!ready_.load() && worker_.joinable() == false) {
    if (handle_ != nullptr && destroy_ != nullptr) {
      destroy_(handle_);
      handle_ = nullptr;
      handle_ctx_ = nullptr;
    }
    if (deinit_ != nullptr && lib_handle_ != nullptr) {
      deinit_(lib_handle_);
      lib_handle_ = nullptr;
    }
    return;
  }
  ready_ = false;
  queue_cv_.notify_all();
  if (worker_.joinable()) worker_.join();
  if (deinit_ != nullptr && lib_handle_ != nullptr) {
    deinit_(lib_handle_);
    lib_handle_ = nullptr;
  }
  // boot_handle_ 不主动 dlclose（和 TTS 一样，避免 SDK 退出析构踩空）
  create_ = nullptr;
  write_ = nullptr;
  finish_ = nullptr;
  destroy_ = nullptr;
  reset_ = nullptr;
}

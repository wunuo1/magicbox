#include "vtn_kws.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <dlfcn.h>
#include <exception>
#include <mutex>
#include <thread>
#include <utility>
#include <vector>

#include <json/json.h>

#if defined(__has_include)
#  if __has_include("vtn_api.h")
#    include "vtn_api.h"
#  else
#    include "vtn/vtn_api.h"
#  endif
#  if __has_include("speech_agent_bootstrap/speech_agent_bootstrap.h")
#    include "speech_agent_bootstrap/speech_agent_bootstrap.h"
#  elif __has_include("speech_agent_bootstrap.h")
#    include "speech_agent_bootstrap.h"
#  else
#    include "speech_agent_bootstrap/speech_agent_bootstrap.h"
#  endif
#else
#  include "vtn_api.h"
#  include "speech_agent_bootstrap/speech_agent_bootstrap.h"
#endif

namespace {

constexpr size_t kFrameSamples = 160;   // 10 ms @ 16 kHz
constexpr size_t kMicCopies = 4;        // 4mic
constexpr size_t kChannels = 6;         // 4 路单麦 + 2 路 0
constexpr size_t kFrameTotalSamples = kFrameSamples * kChannels;  // 960
constexpr size_t kFrameBytes = kFrameTotalSamples * sizeof(int16_t);  // 1920
constexpr size_t kMaxQueuedFrames = 64;  // 约 640 ms，满了丢最旧帧

// 已验证的生成格式：中文;拼音，多个词用逗号分隔。
const char kWordSpec[] =
    "你好地瓜;ni3 hao3 di4 gua1,"
    "地瓜你好;di4 gua1 ni3 hao3,"
    "地瓜地瓜;di4 gua1 di4 gua1,"
    "开始对话;kai1 shi3 dui4 hua4,"
    "结束对话;jie2 shu4 dui4 hua4,"
    "停止播放;ting2 zhi3 bo1 fang4";

struct WordEntry {
  const char *zh;
  const char *pinyin;
};

const WordEntry kWords[] = {
    {"你好地瓜", "ni3 hao3 di4 gua1"},
    {"地瓜你好", "di4 gua1 ni3 hao3"},
    {"地瓜地瓜", "di4 gua1 di4 gua1"},
    {"开始对话", "kai1 shi3 dui4 hua4"},
    {"结束对话", "jie2 shu4 dui4 hua4"},
    {"停止播放", "ting2 zhi3 bo1 fang4"},
};

std::string TrimAscii(const std::string &s) {
  size_t b = 0;
  size_t e = s.size();
  while (b < e && std::isspace(static_cast<unsigned char>(s[b]))) ++b;
  while (e > b && std::isspace(static_cast<unsigned char>(s[e - 1]))) --e;
  return s.substr(b, e - b);
}

std::string NormalizePinyin(const std::string &s) {
  std::string out;
  out.reserve(s.size());
  for (size_t i = 0; i < s.size(); ++i) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    if (c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '-' || c == '_') {
      continue;
    }
    if (c >= 'A' && c <= 'Z') c = static_cast<unsigned char>(c - 'A' + 'a');
    out.push_back(static_cast<char>(c));
  }
  return out;
}

// 回调只放行白名单里的中文词；不含“土豆土豆”。兼容引擎可能返回的拼音写法。
std::string CanonicalKeyword(const std::string &raw) {
  std::string trimmed = TrimAscii(raw);
  if (trimmed.empty()) return std::string();
  for (size_t i = 0; i < sizeof(kWords) / sizeof(kWords[0]); ++i) {
    if (trimmed == kWords[i].zh) return std::string(kWords[i].zh);
  }
  std::string norm = NormalizePinyin(trimmed);
  for (size_t i = 0; i < sizeof(kWords) / sizeof(kWords[0]); ++i) {
    if (norm == NormalizePinyin(kWords[i].pinyin)) return std::string(kWords[i].zh);
  }
  return std::string();
}

std::string CallbackString(const vtn_callback_data_t *data) {
  if (!data || !data->data || data->data_size <= 0) return std::string();
  const char *p = static_cast<const char *>(data->data);
  size_t n = static_cast<size_t>(data->data_size);
  size_t len = strnlen(p, n);
  return std::string(p, len);
}

template <typename Fn>
void *FnToVoidPtr(Fn fn) {
  static_assert(sizeof(Fn) == sizeof(void *), "function pointer size mismatch");
  void *p = nullptr;
  std::memcpy(&p, &fn, sizeof(p));
  return p;
}

}  // namespace

struct VtnKws::Impl {
  typedef int (*InitCallback)(speech_agent_vtn_ctx_t *, void *, void *, const char *, const char *);
  typedef int (*DeinitCallback)(speech_agent_vtn_ctx_t *);
  typedef std::array<int16_t, kFrameTotalSamples> Frame;

  std::mutex lifecycle_mutex_;

  void *lib_evad_ = nullptr;
  void *lib_bootstrap_ = nullptr;
  InitCallback init_fn_ = nullptr;
  DeinitCallback deinit_fn_ = nullptr;
  speech_agent_vtn_ctx_t ctx_{};
  proc_vtn_api_interact interact_ = nullptr;
  std::string root_;

  bool started_ = false;
  std::atomic<bool> accepting_{false};
  std::atomic<bool> stopping_{false};

  std::mutex cb_mutex_;
  std::function<void(const std::string&)> cb_;

  std::mutex queue_mutex_;
  std::condition_variable queue_cv_;
  std::deque<Frame> queue_;
  std::array<int16_t, kFrameSamples> partial_{};
  size_t partial_count_ = 0;
  bool stop_worker_ = false;
  std::thread worker_;
  std::atomic<unsigned long long> dropped_frames_{0};

  std::atomic<int> inflight_{0};
  std::mutex inflight_mutex_;
  std::condition_variable inflight_cv_;

  ~Impl() {
    if (started_ || worker_.joinable() || ctx_.vtn_handle || ctx_.proc_interact ||
        lib_evad_ || lib_bootstrap_) {
      ShutdownEngine();
    }
  }

  static int VtnCallbackHandler(const vtn_callback_data_t *data, void *user_data) {
    if (!data || !user_data) return 0;
    Impl *self = static_cast<Impl *>(user_data);
    self->inflight_.fetch_add(1, std::memory_order_acq_rel);

    struct InflightGuard {
      Impl *self;
      ~InflightGuard() {
        if (self->inflight_.fetch_sub(1, std::memory_order_acq_rel) == 1) {
          std::lock_guard<std::mutex> lk(self->inflight_mutex_);
          self->inflight_cv_.notify_all();
        }
      }
    } guard{self};

    if (self->stopping_.load(std::memory_order_acquire)) return 0;

    if (data->type == VTN_CALLBACK_TYPE_AUTHORIZATION) {
      std::string info = CallbackString(data);
      Json::Value root;
      Json::Reader reader;
      if (reader.parse(info, root, false) && root["params"].isObject() &&
          root["params"]["result"].isString()) {
        std::fprintf(stderr, "[vtn_kws] auth result: %s\n",
                     root["params"]["result"].asString().c_str());
      }
      return 0;
    }

    if (data->type != VTN_CALLBACK_TYPE_WAKEUP) return 0;

    std::string info = CallbackString(data);
    Json::Value root;
    Json::Reader reader;
    if (!reader.parse(info, root, false) || !root.isObject()) {
      std::fprintf(stderr, "[vtn_kws] wakeup callback json parse failed\n");
      return 0;
    }
    if (!root["params"].isObject() || !root["params"]["keyword"].isString()) {
      return 0;
    }
    std::string zh = CanonicalKeyword(root["params"]["keyword"].asString());
    if (zh.empty()) return 0;

    std::function<void(const std::string&)> cb;
    {
      std::lock_guard<std::mutex> lk(self->cb_mutex_);
      cb = self->cb_;
    }
    if (!cb || self->stopping_.load(std::memory_order_acquire)) return 0;
    cb(zh);
    return 0;
  }

  bool GenerateAndAddResources() {
    if (!interact_ || !ctx_.vtn_handle) return false;

    Json::Value root;
    root["params"]["word"] = kWordSpec;
    Json::FastWriter writer;
    std::string payload = writer.write(root);
    if (payload.size() + 1 > 4096) {
      std::fprintf(stderr, "[vtn_kws] word payload too large: %zu\n", payload.size());
      return false;
    }

    std::vector<char> gen_in_str(4096, 0);
    std::vector<char> gen_in_raw(512, 0);
    std::vector<char> gen_out_str(512, 0);
    std::vector<char> gen_out_raw(16384, 0);
    vtn_interact_info_t gen;
    std::memset(&gen, 0, sizeof(gen));
    gen.type = VTN_INTERACT_TYPE_GENERATE_WAKE_WORD_RES;
    gen.in.str = gen_in_str.data();
    gen.in.str_size = gen_in_str.size();
    gen.in.raw = gen_in_raw.data();
    gen.in.raw_size = 0;
    gen.out.str = gen_out_str.data();
    gen.out.str_size = gen_out_str.size();
    gen.out.raw = gen_out_raw.data();
    gen.out.raw_size = gen_out_raw.size();
    gen.with_out = VTN_INTERACT_OUTPUT_TYPE_NONE;
    std::memcpy(gen_in_str.data(), payload.data(), payload.size() + 1);
    gen.in.str_size = payload.size() + 1;

    vtn_status_code_e rc = interact_(static_cast<vtn_handle>(ctx_.vtn_handle), &gen);
    if (rc != VTN_STATUS_SUCCESS) {
      std::fprintf(stderr, "[vtn_kws] generate wake word res failed: %d\n", static_cast<int>(rc));
      return false;
    }
    if ((gen.with_out & VTN_INTERACT_OUTPUT_TYPE_RAW) == 0 || gen.out.raw_size == 0 ||
        gen.out.raw_size > gen_out_raw.size()) {
      std::fprintf(stderr, "[vtn_kws] generate wake word res bad output: with_out=%d size=%zu\n",
                   gen.with_out, gen.out.raw_size);
      return false;
    }
    const size_t res_size = gen.out.raw_size;
    if (res_size > 16384) {
      std::fprintf(stderr, "[vtn_kws] generated resource too large: %zu\n", res_size);
      return false;
    }
    std::vector<char> res(res_size);
    std::memcpy(res.data(), gen.out.raw, res_size);

    std::vector<char> add_in_str(512, 0);
    std::vector<char> add_in_raw(16384, 0);
    std::vector<char> add_out_str(512, 0);
    std::vector<char> add_out_raw(512, 0);
    vtn_interact_info_t add;
    std::memset(&add, 0, sizeof(add));
    add.type = VTN_INTERACT_TYPE_ADD_WAKE_WORD_RES;
    add.in.str = add_in_str.data();
    add.in.str_size = 0;
    add.in.raw = add_in_raw.data();
    add.in.raw_size = res_size;
    add.out.str = add_out_str.data();
    add.out.str_size = add_out_str.size();
    add.out.raw = add_out_raw.data();
    add.out.raw_size = add_out_raw.size();
    add.with_out = VTN_INTERACT_OUTPUT_TYPE_NONE;
    std::memcpy(add_in_raw.data(), res.data(), res_size);

    rc = interact_(static_cast<vtn_handle>(ctx_.vtn_handle), &add);
    if (rc != VTN_STATUS_SUCCESS) {
      std::fprintf(stderr, "[vtn_kws] add wake word res failed: %d\n", static_cast<int>(rc));
      return false;
    }
    if ((add.with_out & VTN_INTERACT_OUTPUT_TYPE_STR) == 0) {
      std::fprintf(stderr, "[vtn_kws] add wake word res no result string\n");
      return false;
    }
    std::fprintf(stderr, "[vtn_kws] custom words loaded (%zu bytes)\n", res_size);
    return true;
  }

  bool FeedFrame(const Frame &frame) {
    if (!interact_ || !ctx_.vtn_handle) return false;
    char in_str[1024] = {0};
    char out_str[1024] = {0};
    vtn_interact_info_t info;
    std::memset(&info, 0, sizeof(info));
    info.type = VTN_INTERACT_TYPE_FEED_AUDIO;
    info.in.str = in_str;
    info.in.str_size = sizeof(in_str);
    info.in.raw = const_cast<int16_t *>(frame.data());
    info.in.raw_size = kFrameBytes;
    info.out.str = out_str;
    info.out.str_size = sizeof(out_str);
    info.out.raw = nullptr;
    info.out.raw_size = 0;
    info.with_out = VTN_INTERACT_OUTPUT_TYPE_NONE;
    vtn_status_code_e rc = interact_(static_cast<vtn_handle>(ctx_.vtn_handle), &info);
    return rc == VTN_STATUS_SUCCESS;
  }

  void WorkerLoop() {
    unsigned long long feed_failures = 0;
    while (true) {
      Frame frame;
      {
        std::unique_lock<std::mutex> lk(queue_mutex_);
        queue_cv_.wait(lk, [this] { return stop_worker_ || !queue_.empty(); });
        if (stop_worker_) break;
        frame = queue_.front();
        queue_.pop_front();
      }
      if (stopping_.load(std::memory_order_acquire) ||
          !accepting_.load(std::memory_order_acquire)) {
        break;
      }
      if (!FeedFrame(frame)) {
        ++feed_failures;
        if (feed_failures <= 3 || feed_failures % 100 == 1) {
          std::fprintf(stderr, "[vtn_kws] feed audio failed (count=%llu)\n", feed_failures);
        }
      }
    }
  }

  // 采集线程调用：只做组帧 + 短临界区入队，队列满丢最旧帧，不等待引擎。
  void PushSamples(const double *samples, size_t count) {
    if (!samples || count == 0 || !accepting_.load(std::memory_order_acquire) ||
        stopping_.load(std::memory_order_acquire)) {
      return;
    }
    std::lock_guard<std::mutex> lk(queue_mutex_);
    if (stop_worker_ || !accepting_.load(std::memory_order_acquire)) return;
    for (size_t i = 0; i < count; ++i) {
      double v = samples[i];
      if (!(v == v)) v = 0.0;  // NaN
      if (v > 32767.0) v = 32767.0;
      if (v < -32768.0) v = -32768.0;
      partial_[partial_count_++] = static_cast<int16_t>(std::lrint(v));
      if (partial_count_ != kFrameSamples) continue;

      Frame frame;
      for (size_t n = 0; n < kFrameSamples; ++n) {
        const int16_t x = partial_[n];
        for (size_t c = 0; c < kChannels; ++c) {
          frame[n * kChannels + c] = (c < kMicCopies) ? x : 0;
        }
      }
      partial_count_ = 0;
      if (queue_.size() >= kMaxQueuedFrames) {
        queue_.pop_front();
        dropped_frames_.fetch_add(1, std::memory_order_relaxed);
      }
      queue_.push_back(frame);
      queue_cv_.notify_one();
    }
  }

  // 在 lifecycle_mutex_ 保护下调用。
  void ShutdownEngine() {
    stopping_.store(true, std::memory_order_release);
    accepting_.store(false, std::memory_order_release);
    {
      std::lock_guard<std::mutex> lk(queue_mutex_);
      stop_worker_ = true;
      queue_.clear();
      partial_count_ = 0;
    }
    queue_cv_.notify_all();

    if (worker_.joinable()) {
      if (worker_.get_id() == std::this_thread::get_id()) {
        // 正常情况下不会走到：Start/Stop 不可从回调/工作线程调用。
        worker_.detach();
      } else {
        worker_.join();
      }
    }

    // 先停掉喂音线程，再销毁引擎；随后等待仍在执行的 VTN 回调退出。
    if (deinit_fn_ && (ctx_.vtn_handle || ctx_.proc_interact || ctx_._internal)) {
      deinit_fn_(&ctx_);
    }
    ctx_ = speech_agent_vtn_ctx_t{};
    interact_ = nullptr;
    init_fn_ = nullptr;
    deinit_fn_ = nullptr;

    {
      std::unique_lock<std::mutex> lk(inflight_mutex_);
      inflight_cv_.wait(lk, [this] { return inflight_.load(std::memory_order_acquire) == 0; });
    }

    if (lib_bootstrap_) {
      dlclose(lib_bootstrap_);
      lib_bootstrap_ = nullptr;
    }
    if (lib_evad_) {
      dlclose(lib_evad_);
      lib_evad_ = nullptr;
    }

    {
      std::lock_guard<std::mutex> lk(cb_mutex_);
      cb_ = nullptr;
    }
    {
      std::lock_guard<std::mutex> lk(queue_mutex_);
      stop_worker_ = false;
      queue_.clear();
      partial_count_ = 0;
    }
    started_ = false;
    stopping_.store(false, std::memory_order_release);
  }

  void CleanupLibrariesOnly() {
    if (lib_bootstrap_) {
      dlclose(lib_bootstrap_);
      lib_bootstrap_ = nullptr;
    }
    if (lib_evad_) {
      dlclose(lib_evad_);
      lib_evad_ = nullptr;
    }
  }

  bool Start(const std::string &root,
             std::function<void(const std::string&)> cb) {
    std::lock_guard<std::mutex> lifecycle(lifecycle_mutex_);
    if (started_) {
      std::fprintf(stderr, "[vtn_kws] already started\n");
      return false;
    }
    if (root.empty()) {
      std::fprintf(stderr, "[vtn_kws] empty resource root\n");
      return false;
    }

    if (worker_.joinable()) {
      ShutdownEngine();
    }

    ctx_ = speech_agent_vtn_ctx_t{};
    interact_ = nullptr;
    init_fn_ = nullptr;
    deinit_fn_ = nullptr;
    stopping_.store(false, std::memory_order_release);
    accepting_.store(false, std::memory_order_release);
    {
      std::lock_guard<std::mutex> lk(cb_mutex_);
      cb_ = std::move(cb);
    }
    {
      std::lock_guard<std::mutex> lk(queue_mutex_);
      queue_.clear();
      partial_count_ = 0;
      stop_worker_ = false;
    }

    root_ = root;
    if (root_.back() != '/') root_.push_back('/');

    // libevad 是 bootstrap 的 NEEDED 依赖，必须先从 root/lib 以 GLOBAL 预加载。
    const std::string evad_path = root_ + "lib/libevad.so";
    lib_evad_ = dlopen(evad_path.c_str(), RTLD_NOW | RTLD_GLOBAL);
    if (!lib_evad_) {
      std::fprintf(stderr, "[vtn_kws] dlopen %s failed: %s\n", evad_path.c_str(), dlerror());
      ShutdownEngine();
      return false;
    }

    const std::string bootstrap_path = root_ + "lib/libspeech_agent_audio_bootstrap.so";
    lib_bootstrap_ = dlopen(bootstrap_path.c_str(), RTLD_NOW | RTLD_LOCAL);
    if (!lib_bootstrap_) {
      std::fprintf(stderr, "[vtn_kws] dlopen %s failed: %s\n", bootstrap_path.c_str(), dlerror());
      ShutdownEngine();
      return false;
    }

    init_fn_ = reinterpret_cast<InitCallback>(
        dlsym(lib_bootstrap_, "speech_agent_vtn_init"));
    deinit_fn_ = reinterpret_cast<DeinitCallback>(
        dlsym(lib_bootstrap_, "speech_agent_vtn_deinit"));
    if (!init_fn_ || !deinit_fn_) {
      std::fprintf(stderr, "[vtn_kws] dlsym bootstrap vtn init/deinit failed: %s\n", dlerror());
      init_fn_ = nullptr;
      deinit_fn_ = nullptr;
      CleanupLibrariesOnly();
      {
        std::lock_guard<std::mutex> lk(cb_mutex_);
        cb_ = nullptr;
      }
      stopping_.store(false, std::memory_order_release);
      return false;
    }

    int rc = init_fn_(&ctx_, FnToVoidPtr(&Impl::VtnCallbackHandler), this,
                      root_.c_str(), "4mic");
    if (rc != 0 || !ctx_.proc_interact || !ctx_.vtn_handle) {
      std::fprintf(stderr, "[vtn_kws] speech_agent_vtn_init failed: rc=%d handle=%p interact=%p\n",
                   rc, ctx_.vtn_handle, ctx_.proc_interact);
      ShutdownEngine();
      return false;
    }
    interact_ = reinterpret_cast<proc_vtn_api_interact>(ctx_.proc_interact);
    if (!interact_) {
      std::fprintf(stderr, "[vtn_kws] invalid proc_interact\n");
      ShutdownEngine();
      return false;
    }

    if (!GenerateAndAddResources()) {
      std::fprintf(stderr, "[vtn_kws] resource generate/add failed\n");
      ShutdownEngine();
      return false;
    }

    try {
      worker_ = std::thread(&Impl::WorkerLoop, this);
    } catch (const std::exception &e) {
      std::fprintf(stderr, "[vtn_kws] start worker thread failed: %s\n", e.what());
      ShutdownEngine();
      return false;
    }

    started_ = true;
    accepting_.store(true, std::memory_order_release);
    std::fprintf(stderr, "[vtn_kws] started, root=%s\n", root_.c_str());
    return true;
  }
};

VtnKws::VtnKws() : impl_(new Impl()) {}

VtnKws::~VtnKws() {
  if (!impl_) return;
  std::lock_guard<std::mutex> lk(impl_->lifecycle_mutex_);
  impl_->ShutdownEngine();
}

bool VtnKws::Start(const std::string &root,
                   std::function<void(const std::string&)> cb) {
  if (!impl_) return false;
  return impl_->Start(root, std::move(cb));
}

void VtnKws::Feed(const double* samples, size_t count) {
  if (!impl_) return;
  impl_->PushSamples(samples, count);
}

void VtnKws::Stop() {
  if (!impl_) return;
  std::lock_guard<std::mutex> lk(impl_->lifecycle_mutex_);
  impl_->ShutdownEngine();
}

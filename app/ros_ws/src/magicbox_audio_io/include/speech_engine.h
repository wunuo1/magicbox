
#ifndef INCLUDE_SPEECH_ENGINE_H_
#define INCLUDE_SPEECH_ENGINE_H_

#include <atomic>
#include <cstdint>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <queue>
#include <thread>
#include <functional>

#include "sense-voice.h"
#include "silero-vad.h"
#include "sherpa_kws.h"
#include "speech_agent_asr.h"

using ASRCallBackFunc = std::function<void(std::string, std::string)>;


// /**
//  * This the arbitrary data which will be passed to each callback.
//  * Later on we can for example add operation or tensor name filter from the CLI arg, or a file descriptor to dump the tensor.
//  */

// command-line parameters
struct sense_voice_params {
    int32_t n_threads     = std::min(5, (int32_t) std::thread::hardware_concurrency());
    int32_t n_processors  = 1;
    int32_t offset_t_ms   = 0;
    int32_t offset_n      = 0;
    int32_t duration_ms   = 0;
    int32_t progress_step = 5;
    int32_t max_context   = -1;
    int32_t max_len       = 0;
    int32_t n_mel       = 80;
    int32_t best_of       = sense_voice_full_default_params(SENSE_VOICE_SAMPLING_GREEDY).greedy.best_of;
    int32_t beam_size     = sense_voice_full_default_params(SENSE_VOICE_SAMPLING_BEAM_SEARCH).beam_search.beam_size;
    int32_t audio_ctx     = 0;

    float word_thold      =  0.01f;
    float entropy_thold   =  2.40f;
    float logprob_thold   = -1.00f;
    float grammar_penalty = 100.0f;
    float temperature     = 0.0f;
    float temperature_inc = 0.2f;

    // vad params
    float threshold      = 0.5f;
    float neg_threshold = 0.35f;
    int32_t min_speech_duration_ms = 250;
    int32_t max_speech_duration_ms = 8000;
    int32_t min_silence_duration_ms = 100;
    int32_t speech_pad_ms = 30;

    bool debug_mode      = false;
    bool translate       = false;
    bool detect_language = false;
    bool diarize         = false;
    bool tinydiarize     = false;
    bool split_on_word   = false;
    bool no_fallback     = false;
    bool output_txt      = false;
    bool output_vtt      = false;
    bool output_srt      = false;
    bool output_wts      = false;
    bool output_csv      = false;
    bool output_jsn      = false;
    bool output_jsn_full = false;
    bool output_lrc      = false;
    bool no_prints       = false;
    bool print_special   = false;
    bool print_colors    = false;
    bool print_progress  = false;
    bool no_timestamps   = false;
    bool log_score       = false;
    bool use_gpu         = false;
    bool flash_attn      = false;
    bool use_itn         = false;

    std::string language  = "zh";
    std::string prompt;
    std::string model     = "models/ggml-base.en.bin";

    std::string openvino_encode_device = "CPU";

    std::vector<std::string> fname_inp = {};
    std::vector<std::string> fname_out = {};

};

class speech_engine {
 public:
  static std::shared_ptr<speech_engine> &Instance() {
    static std::shared_ptr<speech_engine> engine;
    static std::once_flag init_flag;
    std::call_once(init_flag, []() {
      engine = std::shared_ptr<speech_engine>(new speech_engine());
    });
    return engine;
  }
  ~speech_engine(){}
  int Init(const std::string &cfg_path, const std::string &kws_cfg_path, ASRCallBackFunc cmd_func);
  int DeInit();
  int Start();
  int Stop();

  // 外部 ASR 引擎（思必驰）：设了就用它识别，没设（或还没加载完）就用
  // 板上原来的 sense-voice。指针由 HBAudioIo 持有，生命周期比本对象长。
  void SetSpeechAgentAsr(SpeechAgentASR *asr) { speech_agent_asr_ = asr; }
  // VAD 一触发（判断有人开始说话）就回调：audio_io 用它在「开口」这一刻点亮
  // 思考灯，而不是等 ASR 出字（出字还要 1~3 秒，那段时间灯是死的）。
  // 回调跑在本对象的后台处理线程里：必须快、不许阻塞。
  void SetVadTriggerCallback(std::function<void()> cb) {
    vad_trigger_cb_ = std::move(cb);
  }
  // 这段音频最终没交给大模型（太短被丢 / 没识别出字 / 结果被外层过滤）：
  // 把提前点亮的思考灯收回去，否则会一直停在思考态。
  void SetVadDiscardCallback(std::function<void()> cb) {
    vad_discard_cb_ = std::move(cb);
  }
  // 最近一次识别（run_asr）里引擎解码花了多少毫秒；识别结果回调时读它，
  // 由 HBAudioIo 发到 /asr_cost_ms 给网页显示耗时
  long last_asr_cost_ms() const { return last_asr_cost_ms_; }
  // 断句时间（毫秒）：说话停顿超过它就算一句说完了
  int end_silence_ms() const { return end_silence_ms_.load(); }
  void set_end_silence_ms(int ms);
  // 刚识别完那一段音频有多长（毫秒）。audio_io 用它反推这段声音是
  // 什么时候开始采的，判断里面有没有"开麦之前"的残留。
  long last_asr_audio_ms() const { return last_asr_audio_ms_; }

  void send_data(std::shared_ptr<std::vector<double>> data);
  // 丢弃已排队音频并复位 VAD 状态（解除静音后用，避免把播放残音当成人说话）
  void flush();
  // 只在处理线程里调用：把 VAD/分段状态清零
  void reset_stream_state();
  void process(void);
  void handle_audio_chunk(std::shared_ptr<std::vector<double>> &data,
                          const std::vector<std::string> &key_words_list);
  void run_asr(std::shared_ptr<std::vector<double>> data,
               const std::vector<std::string> &key_words_list);
  // 流式识别（思必驰）：开口就建会话、边说边喂，说完只等尾巴
  void stream_finish(std::shared_ptr<std::vector<double>> &data,
                     const std::vector<std::string> &key_words_list);
  void emit_result(const std::string &text,
                   std::shared_ptr<std::vector<double>> &data,
                   const std::vector<std::string> &key_words_list);

 private:
  speech_engine():sherpa_kws_(){}
  speech_engine(const speech_engine &);
  speech_engine &operator=(const speech_engine &);

 private:

  struct sense_voice_context * ctx = nullptr;
  sense_voice_full_params wparams;
  int sample_rate = 16000;
  std::function<void()> vad_trigger_cb_;   // 见 SetVadTriggerCallback
  std::function<void()> vad_discard_cb_;   // 见 SetVadDiscardCallback
  struct sense_voice_params params;
  std::vector<float> vad_pad;
  int triggered = 0;
  // 静音多久算一句说完。原来写死 500ms，用户说完还要干等半秒才开始识别；
  // 250ms 和 audio_all 一致，听得出来但断得早。
  // 断句时间：说到这儿之后静音这么久就算一句说完（可在控制台「效果展示」页实时调）
  std::atomic<int> end_silence_ms_{250};
  // 当前这句是不是已经开了流式会话（思必驰引擎可用时才会开）
  bool stream_open = false;
  // flush() 只置这个标志，真正的状态清理在处理线程里做（见 process()）：
  // 从别的线程直接改 vad_data_ptr / pre_roll 会和 handle_audio_chunk 抢
  // 同一个 shared_ptr，实测会把堆搞坏——表现就是随机 std::bad_alloc / SIGSEGV。
  std::atomic<bool> flush_requested_{false};
  std::shared_ptr<std::vector<double>> vad_data_ptr = nullptr;
  std::vector<double> vad_mute;
  // 最近 300ms 的原始音频。VAD 是"概率过阈值才开始收"，句子第一个音
  // （英文的 what/how/the 这类低能量起音）常常还没进 buffer 就被漏掉，
  // 起句时把这段补回去。
  std::vector<double> pre_roll;
  static constexpr size_t kPreRollSamples = 4800;  // 300ms @16kHz

  std::thread process_thread;

  std::atomic<bool> stop_flag{false};
  // 采集线程 -> 工作线程的音频队列（有界，满了丢最旧，保证采集永不阻塞）。
  // 上限**故意很小**：这是实时语音，积压超过 ~2s 的音频对"用户现在说的这句话"
  // 已经没有价值，只会让延迟滚雪球（旧上限 600 帧 ≈ 24s，实测掉到过这种状态：
  // VAD 判的一直是 20 多秒前的音频，每句结果都被"过期音频"拦掉，
  // 表现就是彻底没反应、也不报错）。48 帧 ≈ 2s（40ms/帧）。
  static constexpr size_t kMaxVadQueueSize = 48;
  // 积压超过这个帧数且当前没在收句时，处理线程直接丢弃旧音频追到实时（见
  // handle_audio_chunk）：宁可少听半秒，也不能让延迟无限累积。
  static constexpr size_t kMaxLagChunks = 24;   // ≈1s
  std::queue<std::shared_ptr<std::vector<double>>> vad_in_queue;
  std::atomic<uint64_t> vad_drop_count{0};
  // VAD 心跳：「说了没反应、也不报错」的现场取证。只在处理线程里读写，
  // 每 2s 打一行 fps/队列积压/丢帧/语音概率峰值/多久没建过会话。
  // 三种可能一眼分开：①数据没进 VAD（fps 低、q 满、drop 涨）
  // ②进了但 VAD 不给概率（fps 正常、maxprob 上不去）③有概率但会话没建（no_session 涨）
  struct VadHealth {
    long t0_ms = 0;
    long chunks = 0;
    long last_chunks = 0;
    long last_report_ms = 0;
    long last_session_ms = 0;
    double maxprob = 0;
    double peak = 0;
    long stall_warn_count = 0;
    long catchup_count = 0;   // 积压追实时（丢旧音频）的次数
  };
  VadHealth health_;
  std::mutex mutex;
  std::condition_variable cv;

  bool enable_asr = true;
  bool asr_final = false;
  std::mutex web_mutex;
  ASRCallBackFunc asr_data_cb_ = nullptr;
  long last_asr_cost_ms_ = 0;
  std::atomic<long> last_asr_audio_ms_{0};
  // 这一句开口时 asr_worker 的崩溃计数快照。收尾时如果计数变了，说明这句话
  // 是被 bad_alloc 打断的（不是用户没说话），要用内置 sense-voice 补识别。
  int seg_crash_base_ = 0;
  std::shared_ptr<std::vector<std::string>> v_cmd_word_;

  std::chrono::system_clock::time_point vad_start;
  std::chrono::system_clock::time_point vad_pre;
  std::chrono::system_clock::time_point vad_send;
  std::chrono::system_clock::time_point vad_stop;
  SherpaKWS sherpa_kws_;
  SpeechAgentASR *speech_agent_asr_ = nullptr;
};

#endif

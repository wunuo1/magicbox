
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <sstream>
#include <thread>
#include <stdlib.h>

#include "speech_engine.h"

#include <sys/stat.h>
#include <cstdio>

#define CHUNK_SIZE 512
#define CONTEXT_SIZE 576
#define SENSE_VOICE_VAD_CHUNK_PAD_SIZE 64
#define VAD_LSTM_STATE_MEMORY_SIZE 2048
#define VAD_LSTM_STATE_DIM 128

int wkp_count = 0;

// 单调时钟毫秒（计时/心跳统一用它，避免各处的 clock 混用）
static long SteadyMsNow() {
  return static_cast<long>(std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now().time_since_epoch()).count());
}


/**
 * This the arbitrary data which will be passed to each callback.
 * Later on we can for example add operation or tensor name filter from the CLI arg, or a file descriptor to dump the tensor.
 */
struct callback_data {
    std::vector<uint8_t> data;
};

static std::string ggml_ne_string(const ggml_tensor * t) {
    std::string str;
    for (int i = 0; i < GGML_MAX_DIMS; ++i) {
        str += std::to_string(t->ne[i]);
        if (i + 1 < GGML_MAX_DIMS) {
            str += ", ";
        }
    }
    return str;
}

static void ggml_print_tensor(uint8_t * data, ggml_type type, const int64_t * ne, const size_t * nb, int64_t n) {
    GGML_ASSERT(n > 0);
    float sum = 0;
    for (int64_t i3 = 0; i3 < ne[3]; i3++) {
        printf("                                     [\n");
        for (int64_t i2 = 0; i2 < ne[2]; i2++) {
            if (i2 == n && ne[2] > 2*n) {
                printf("                                      ..., \n");
                i2 = ne[2] - n;
            }
            printf("                                      [\n");
            for (int64_t i1 = 0; i1 < ne[1]; i1++) {
                if (i1 == n && ne[1] > 2*n) {
                    printf("                                       ..., \n");
                    i1 = ne[1] - n;
                }
                printf("                                       [");
                for (int64_t i0 = 0; i0 < ne[0]; i0++) {
                    if (i0 == n && ne[0] > 2*n) {
                        printf("..., ");
                        i0 = ne[0] - n;
                    }
                    size_t i = i3 * nb[3] + i2 * nb[2] + i1 * nb[1] + i0 * nb[0];
                    float v = 0;
                    if (type == GGML_TYPE_F16) {
                        v = ggml_fp16_to_fp32(*(ggml_fp16_t *) &data[i]);
                    } else if (type == GGML_TYPE_F32) {
                        v = *(float *) &data[i];
                    } else if (type == GGML_TYPE_I32) {
                        v = (float) *(int32_t *) &data[i];
                    } else if (type == GGML_TYPE_I16) {
                        v = (float) *(int16_t *) &data[i];
                    } else if (type == GGML_TYPE_I8) {
                        v = (float) *(int8_t *) &data[i];
                    } else {
                        printf("fatal error");
                    }
                    printf("%12.4f", v);
                    sum += v;
                    if (i0 < ne[0] - 1) printf(", ");
                }
                printf("],\n");
            }
            printf("                                      ],\n");
        }
        printf("                                     ]\n");
        printf("                                     sum = %f\n", sum);
    }
    return;
}

/**
 * GGML operations callback during the graph execution.
 *
 * @param t current tensor
 * @param ask when ask is true, the scheduler wants to know if we are interested in data from this tensor
 *            if we return true, a follow-up call will be made with ask=false in which we can do the actual collection.
 *            see ggml_backend_sched_eval_callback
 * @param user_data user data to pass at each call back
 * @return true to receive data or continue the graph, false otherwise
 */
static bool ggml_debug(struct ggml_tensor * t, bool ask, void * user_data) {
    auto * cb_data = (callback_data *) user_data;

    const struct ggml_tensor * src0 = t->src[0];
    const struct ggml_tensor * src1 = t->src[1];

    if (ask) {
        return true; // Always retrieve data
    }

    char src1_str[128] = {0};
    if (src1) {
        snprintf(src1_str, sizeof(src1_str), "%s{%s}", src1->name, ggml_ne_string(src1).c_str());
    }

    printf("%s: %24s = (%s) %10s(%s{%s}, %s}) = {%s}\n", __func__,
           t->name, ggml_type_name(t->type), ggml_op_desc(t),
           src0->name, ggml_ne_string(src0).c_str(),
           src1 ? src1_str : "",
           ggml_ne_string(t).c_str());


    // copy the data from the GPU memory if needed
    const bool is_host = ggml_backend_buffer_is_host(t->buffer);

    if (!is_host) {
        auto n_bytes = ggml_nbytes(t);
        cb_data->data.resize(n_bytes);
        ggml_backend_tensor_get(t, cb_data->data.data(), 0, n_bytes);
    }

    if (!ggml_is_quantized(t->type)) {
        uint8_t * data = is_host ? (uint8_t *) t->data : cb_data->data.data();
        ggml_print_tensor(data, t->type, t->ne, t->nb, 3);
    }

    return true;
}

void sense_voice_free(struct sense_voice_context * ctx) {
    if (ctx) {
        ggml_free(ctx->model.ctx);
        //ggml_free(ctx->vad_model.ctx); // not used.
        ggml_backend_buffer_free(ctx->model.buffer);
        ggml_backend_buffer_free(ctx->vad_model.buffer);

        sense_voice_free_state(ctx->state);

        delete ctx->model.model->encoder;
        delete ctx->model.model;
        delete ctx->vad_model.model;
        delete ctx;
    }
    return;
}


int speech_engine::Init(const std::string &cfg_path, ASRCallBackFunc cmd_func) {
  asr_data_cb_ = cmd_func;
  params.model = cfg_path;
  vad_pad.resize(64, 0.0f);
  vad_mute.clear();
  struct sense_voice_context_params cparams;
  memset(&cparams, 0, sizeof(struct sense_voice_context_params));
  cparams = sense_voice_context_default_params();

  callback_data cb_data;

  memset(&cb_data, 0, sizeof(callback_data));

  cparams.cb_eval = ggml_debug;
  cparams.cb_eval_user_data = &cb_data;

  cparams.use_gpu    = params.use_gpu;
  cparams.flash_attn = params.flash_attn;
  cparams.use_itn    = params.use_itn;
  
  ctx = sense_voice_small_init_from_file_with_params(params.model.c_str(), cparams);
  if (ctx == nullptr) {
      fprintf(stderr, "error: failed to initialize sense voice context\n");
      return -1;
  }

  ctx->language_id = sense_voice_lang_id(params.language.c_str());
  wparams = sense_voice_full_default_params(SENSE_VOICE_SAMPLING_GREEDY);
  wparams.strategy = (params.beam_size > 1 ) ? SENSE_VOICE_SAMPLING_BEAM_SEARCH : SENSE_VOICE_SAMPLING_GREEDY;
  wparams.print_progress   = params.print_progress;
  wparams.print_timestamps = !params.no_timestamps;
  wparams.language         = params.language.c_str();
  wparams.n_threads        = params.n_threads;
  wparams.n_max_text_ctx   = params.max_context >= 0 ? params.max_context : wparams.n_max_text_ctx;
  wparams.offset_ms        = params.offset_t_ms;
  wparams.duration_ms      = params.duration_ms;
  wparams.debug_mode       = params.debug_mode;
  wparams.greedy.best_of        = params.best_of;
  wparams.beam_search.beam_size = params.beam_size;
  wparams.no_timestamps    = params.no_timestamps;


  // init state
  ctx->state->vad_ctx = ggml_init({VAD_LSTM_STATE_MEMORY_SIZE, nullptr, true});
  ctx->state->vad_lstm_context = ggml_new_tensor_1d(ctx->state->vad_ctx, GGML_TYPE_F32, VAD_LSTM_STATE_DIM);
  ctx->state->vad_lstm_hidden_state = ggml_new_tensor_1d(ctx->state->vad_ctx, GGML_TYPE_F32, VAD_LSTM_STATE_DIM);
  ctx->state->vad_lstm_context_buffer = ggml_backend_alloc_buffer(ctx->state->backends[0],
                                                                  ggml_nbytes(ctx->state->vad_lstm_context)
                                                                          + ggml_backend_get_alignment(ctx->state->backends[0]));
  ctx->state->vad_lstm_hidden_state_buffer = ggml_backend_alloc_buffer(ctx->state->backends[0],
                                                                        ggml_nbytes(ctx->state->vad_lstm_hidden_state)
                                                                                + ggml_backend_get_alignment(ctx->state->backends[0]));
  auto context_alloc = ggml_tallocr_new(ctx->state->vad_lstm_context_buffer);
  ggml_tallocr_alloc(&context_alloc, ctx->state->vad_lstm_context);
  auto state_alloc = ggml_tallocr_new(ctx->state->vad_lstm_hidden_state_buffer);
  ggml_tallocr_alloc(&state_alloc, ctx->state->vad_lstm_hidden_state);

  ggml_set_zero(ctx->state->vad_lstm_context);
  ggml_set_zero(ctx->state->vad_lstm_hidden_state);

  fprintf(stdout, "hrsc init success ! \n");


  return 0;
}


int speech_engine::DeInit() {
  if (ctx) {
    sense_voice_free(ctx);
    ctx = nullptr;
  }
  return 0;
}

int speech_engine::Start() {
  fprintf(stdout, "hrsc start success ! \n");
  stop_flag = false;
  process_thread = std::thread(&speech_engine::process, this);
  return 0;
}

int speech_engine::Stop() {
  fprintf(stdout, "befor stop sdk ! \n");
  stop_flag = true;
  cv.notify_all();
  if (process_thread.joinable()) {
    process_thread.join();
  }
  return 0;
}

// 采集线程调用：只入队，不做任何推理。
// 原实现把 Silero VAD 放在采集线程内执行，且 ASR 持锁推理，
// ASR 一旦变慢就会卡住 ALSA 读取 -> XRUN。
void speech_engine::send_data(std::shared_ptr<std::vector<double>> data) {
  if (!data || data->empty()) return;
  {
    std::lock_guard<std::mutex> lock(mutex);
    if (vad_in_queue.size() >= kMaxVadQueueSize) {
      vad_in_queue.pop();
      vad_drop_count++;
    }
    vad_in_queue.push(std::move(data));
  }
  cv.notify_one();
}

void speech_engine::set_end_silence_ms(int ms) {
  // VAD 帧只有几十毫秒，给太小会一句话被切成好几段；太大又半天不出字
  if (ms < 100) ms = 100;
  if (ms > 3000) ms = 3000;
  end_silence_ms_.store(ms);
  fprintf(stdout, "[asr] 断句时间 -> %d ms\n", ms);
  fflush(stdout);
}

void speech_engine::hold_pending() {
  std::lock_guard<std::mutex> lock(mutex);
  pending_input_ = {};
  pending_input_.swap(vad_in_queue);
  pending_since_ms_ = SteadyMsNow();
  flush_requested_.store(true);
}

long speech_engine::resume_pending(bool played) {
  std::lock_guard<std::mutex> lock(mutex);
  // 仅保留闭麦前就已采到的队列，播报期间的输入不得进入下一轮。
  vad_in_queue = {};
  const long gap = SteadyMsNow() - pending_since_ms_;
  if (gap > 6000) pending_input_ = {};
  pending_input_.swap(vad_in_queue);
  flush_requested_.store(true);
  if (vad_in_queue.empty()) return 0;
  // 真正发过声时在边界插入静音，防止把两次开麦的语音拼起来。
  if (played) {
    auto silence = std::make_shared<std::vector<double>>(640, 0.0);
    for (int ms = 0; ms < end_silence_ms_.load() + 200 &&
         vad_in_queue.size() < kMaxVadQueueSize; ms += 40) vad_in_queue.push(silence);
  }
  cv.notify_one();
  return static_cast<long>(vad_in_queue.size() * 40);
}

void speech_engine::flush() {
  {
    // 队列有锁，可以在任何线程清
    std::lock_guard<std::mutex> lock(mutex);
    pending_input_ = {};
    while (!vad_in_queue.empty()) vad_in_queue.pop();
  }
  // 其余状态交给处理线程（见 process()）：别的线程直接改 vad_data_ptr /
  // pre_roll / stream_open 会和正在跑的 handle_audio_chunk 打架
  flush_requested_.store(true);
}

void speech_engine::reset_stream_state() {
  vad_pad.assign(SENSE_VOICE_VAD_CHUNK_PAD_SIZE, 0.0f);
  vad_mute.clear();
  pre_roll.clear();
  vad_data_ptr = nullptr;
  // 会话也可能被上层丢掉（派发回答后 Reset），这里必须同步复位，
  // 否则下一句会以为会话还开着、只 Feed 不 Begin，整句被吞掉。
  stream_open = false;
  triggered = 0;
  asr_final = false;
}

void speech_engine::process(void) {
  while (!stop_flag) {
    std::shared_ptr<std::vector<double>> data;
    {
      std::unique_lock<std::mutex> lock(mutex);
      cv.wait(lock, [this] { return !vad_in_queue.empty() || stop_flag.load(); });
      if (stop_flag.load() && vad_in_queue.empty()) break;
      data = vad_in_queue.front();
      vad_in_queue.pop();
    }
    if (!data) continue;
    // 别的线程请求过 flush：在这一帧处理之前把上一句的残留清掉
    if (flush_requested_.exchange(false)) reset_stream_state();
    try {
      handle_audio_chunk(data);
    } catch (const std::exception &e) {
      fprintf(stderr, "speech_engine: chunk error: %s\n", e.what());
    } catch (...) {
      fprintf(stderr, "speech_engine: unknown chunk error\n");
    }
  }
  return;
}

// VAD + 断句：在工作线程里执行，与采集线程彻底解耦
void speech_engine::handle_audio_chunk(std::shared_ptr<std::vector<double>> &data) {
  // 落后实时太久 -> 丢弃旧音频，追到"现在"。
  // 处理线程同时干着断句和识别收尾（End() 一句要等 2.5~12s），忙的时候音频
  // 只进不出，队列越积越深。语音是流式的：几秒前的音频对"用户此刻说的话"
  // 没有意义，继续啃旧数据等于让整条链路永久延迟（实测积压满 24s 后，
  // 每句结果都因为"音频太旧"被上游拦掉——用户看到的就是完全不响应）。
  // 所以：一旦积压超过 kMaxLagChunks，直接把旧帧全丢，从最新音频继续。
  // 只在"没在收句"时丢，避免把正在说的句子中间戳个洞。
  if (!triggered) {
    size_t qsz = 0;
    {
      std::lock_guard<std::mutex> lk(mutex);
      qsz = vad_in_queue.size();
    }
    if (qsz > kMaxLagChunks) {
      size_t dropped = 0;
      {
        std::lock_guard<std::mutex> lk(mutex);
        // 保留最近约 800ms（含起音），不要处理最旧一帧却清空新话音。
        while (vad_in_queue.size() > 18) {
          data = vad_in_queue.front();
          vad_in_queue.pop();
          ++dropped;
        }
      }
      if (dropped) pre_roll.clear();
      vad_drop_count += dropped;
      health_.catchup_count++;
      const long frame_ms = data->empty() ? 0 : static_cast<long>(data->size() * 1000 / sample_rate);
      // 只打第 1 次和每 20 次，避免持续落后时把 journal 刷爆
      if (health_.catchup_count == 1 || health_.catchup_count % 20 == 0) {
        fprintf(stdout,
                "[asr] 落后实时 %zu 帧（≈%ldms），丢弃旧音频追到当前（累计 %ld 次）\n",
                dropped, static_cast<long>(dropped) * frame_ms, health_.catchup_count);
        fflush(stdout);
      }
    }
  }

  const int size = static_cast<int>(data->size());
  std::vector<float> chunk(2 * SENSE_VOICE_VAD_CHUNK_PAD_SIZE + size);
  memcpy(chunk.data(), vad_pad.data(), SENSE_VOICE_VAD_CHUNK_PAD_SIZE * sizeof(float));
  const double *src = data->data();
  for (int i = 0; i < size; i++) {
    chunk[i + SENSE_VOICE_VAD_CHUNK_PAD_SIZE] = static_cast<float>(src[i] / 32768.f);
  }
  const int context_size = SENSE_VOICE_VAD_CHUNK_PAD_SIZE + size;
  for (int j = context_size; j < static_cast<int>(chunk.size()); j++) {
    chunk[j] = chunk[2 * context_size - j - 2];
  }
  memcpy(vad_pad.data(), chunk.data() + (context_size - SENSE_VOICE_VAD_CHUNK_PAD_SIZE),
         SENSE_VOICE_VAD_CHUNK_PAD_SIZE * sizeof(float));

  float speech_prob = 0;
  // VAD 模型很小，单线程即可（原先用 5 线程，纯属浪费核心）
  silero_vad_encode_internal(*ctx, *ctx->state, chunk, 1, speech_prob);

  // ---- VAD 心跳 /「说了没反应也不报错」现场取证 ----
  // 每 2s 一行（MB_ASR_DEBUG 打开时必打；没打开时只在"处理跟不上实时"才打）：
  //   fps=实际处理帧率/实时帧率  q=队列积压  drop=累计丢帧
  //   maxprob=窗口内语音概率峰值  trig=是否在收句  stream=是否已开流式会话
  //   no_session=多久没建过识别会话  asr_ready=思必驰引擎是否就绪
  // 三种"没反应"一眼分开：
  //   ① 数据没进 VAD：fps 远低于实时、q 顶满 600、drop 一直涨
  //   ② 进了但 VAD 不给概率：fps 正常、maxprob 上不去 0.5
  //   ③ 有概率但会话没建起来：no_session 一直涨而 trig/stream 正常
  {
    const long hb_ms = SteadyMsNow();
    if (health_.t0_ms == 0) {
      health_.t0_ms = health_.last_report_ms = health_.last_session_ms = hb_ms;
    }
    health_.chunks++;
    if (speech_prob > health_.maxprob) health_.maxprob = speech_prob;
    double peak = 0;
    for (int i = 0; i < size; ++i) {
      const double v = src[i] < 0 ? -src[i] : src[i];
      if (v > peak) peak = v;
    }
    if (peak > health_.peak) health_.peak = peak;

    const double frame_ms = size > 0 ? static_cast<double>(size) * 1000.0 / sample_rate : 40.0;
    const double real_fps = frame_ms > 0 ? 1000.0 / frame_ms : 25.0;
    if (hb_ms - health_.last_report_ms >= 2000) {
      const long dt_ms = hb_ms - health_.last_report_ms;
      const long n = health_.chunks - health_.last_chunks;
      const double fps = dt_ms > 0 ? n * 1000.0 / static_cast<double>(dt_ms) : 0.0;
      size_t qsz = 0;
      {
        std::lock_guard<std::mutex> lk(mutex);
        qsz = vad_in_queue.size();
      }
      const bool behind = fps < real_fps * 0.6;
      if (getenv("MB_ASR_DEBUG") != nullptr || behind) {
        fprintf(stdout,
                "%s\tfps=%.1f/%.1f\tq=%zu\tdrop=%llu\tpeak=%.0f\tmaxprob=%.2f\t"
                "trig=%d\tstream=%d\tno_session=%ldms\tasr_ready=%d\tcatchup=%ld\n",
                behind ? "VADSTALL" : "VADTICK",
                fps, real_fps, qsz,
                static_cast<unsigned long long>(vad_drop_count.load()),
                health_.peak, health_.maxprob, triggered ? 1 : 0, stream_open ? 1 : 0,
                hb_ms - health_.last_session_ms,
                (speech_agent_asr_ != nullptr && speech_agent_asr_->ready()) ? 1 : 0,
                health_.catchup_count);
        fflush(stdout);
        if (behind) health_.stall_warn_count++;
      }
      health_.last_report_ms = hb_ms;
      health_.last_chunks = health_.chunks;
      health_.maxprob = 0;
      health_.peak = 0;
    }
  }

  // 太短的句子根本不进思必驰：实测 160ms 的畸形句（VAD 误触发/咔哒声）送进
  // SDK 后，finish 要 5s 以上而且**始终不给 final**，最后只能在没有 final 证据
  // 的情况下销毁会话——这正是 bad_alloc 崩溃的唯一残留路径（日志里的 NOFINAL）。
  // 所以：攒够 kMinAsrMs 才 Begin；不够的句子走 run_asr（整句识别）或直接丢。
  static const long kMinAsrMs = [] {
    const char *v = getenv("MB_ASR_MIN_SEGMENT_MS");
    long ms = v ? atol(v) : 700;
    return ms < 200 ? 200 : (ms > 3000 ? 3000 : ms);
  }();

  if (triggered) {
    if (speech_prob < params.neg_threshold) {
      vad_stop = std::chrono::system_clock::now();
      // Queued frames and accelerated WAVs do not advance at wall-clock speed.
      const auto quiet = vad_mute.size() + data->size();
      const long interval = static_cast<long>(quiet * 1000 / sample_rate);
      const long interval2 = interval + static_cast<long>(
          (vad_data_ptr ? vad_data_ptr->size() : 0) * 1000 / sample_rate);
      if (interval >= end_silence_ms_.load()) {
        if ((interval2 > params.min_speech_duration_ms) && (vad_data_ptr)) {
          if (stream_open) {
            stream_finish(vad_data_ptr);
          } else {
            run_asr(vad_data_ptr, catchup_segment_);
          }
        } else {
          if (stream_open && speech_agent_asr_ != nullptr) {
            speech_agent_asr_->AbortStream();   // 太短：把这条会话扔掉
          }
          // 太短的一句：不会交给大模型，把开口时提前点亮的思考灯收回
          if (vad_discard_cb_) vad_discard_cb_();
        }
        stream_open = false;
        vad_data_ptr = nullptr;
        vad_mute.clear();
        triggered = 0;
        asr_final = true;
      } else {
        vad_mute.insert(vad_mute.end(), data->begin(), data->end());
      }
    } else {
      if (vad_data_ptr == nullptr) {
        vad_data_ptr = std::make_shared<std::vector<double>>();
      }
      const size_t pending_start = vad_data_ptr->size();
      if (!vad_mute.empty()) {
        vad_data_ptr->insert(vad_data_ptr->end(), vad_mute.begin(), vad_mute.end());
        vad_mute.clear();
      }
      vad_data_ptr->insert(vad_data_ptr->end(), data->begin(), data->end());
      // 流式：这一段新音频立刻喂给引擎（它在工作线程里边收边解）
      if (!catchup_segment_ && speech_agent_asr_ != nullptr && speech_agent_asr_->ready()) {
        if (!stream_open) {
          // 还没够长就继续攒，不急着开会话（避免畸形短句进 SDK）
          const long buf_ms =
              static_cast<long>(vad_data_ptr->size() * 1000 / sample_rate);
          if (buf_ms >= kMinAsrMs) {
            // 超长被切断后重开的会话：把已经攒下的这段头一并补进去。
            // 首包按 160 样本（10ms）对齐：后续每包都是对齐的，首包不对齐的话
            // SDK 内部的余数会一直带着（它按 10ms 帧累加）。
            speech_agent_asr_->Begin();
            const size_t kAlign = 160;
            size_t n = vad_data_ptr->size() - (vad_data_ptr->size() % kAlign);
            if (n == 0) n = vad_data_ptr->size();
            speech_agent_asr_->Feed(vad_data_ptr->data(), n);
            stream_open = true;
            health_.last_session_ms = SteadyMsNow();
          }
        } else {
          // 停顿后继续说话：中间低概率帧也要喂，不能只给最后一包。
          speech_agent_asr_->Feed(vad_data_ptr->data() + pending_start,
                                  vad_data_ptr->size() - pending_start);
        }
      }
      vad_pre = std::chrono::system_clock::now();
      const long interval2 = static_cast<long>(vad_data_ptr->size() * 1000 / sample_rate);
      if (interval2 >= params.max_speech_duration_ms) {
        if (stream_open) {
          stream_finish(vad_data_ptr);
        } else {
          run_asr(vad_data_ptr, catchup_segment_);
        }
        stream_open = false;
        vad_data_ptr = nullptr;
        vad_send = vad_pre;
      }
    }
  } else if (speech_prob >= params.threshold) {
    vad_pre = vad_send = vad_start = std::chrono::system_clock::now();
    triggered = 1;
    // SDK 按实时速率喂入。积压超过 3 秒时，用已加载的内置引擎整句追帧。
    {
      std::lock_guard<std::mutex> lk(mutex);
      catchup_segment_ = vad_in_queue.size() * data->size() > 3u * sample_rate;
    }
    if (catchup_segment_) fprintf(stderr, "[asr] backlog -> SenseVoice\n");
    // 记下这一刻 asr_worker 的崩溃计数：收尾时如果变了，说明这句话是被
    // bad_alloc 打断的，不是用户没说话。
    seg_crash_base_ = speech_agent_asr_ ? speech_agent_asr_->crash_count() : 0;
    // 开口这一刻就点思考灯：ASR 出字要 1~3 秒，等出字才亮的话
    // 用户说完到看到反馈之间灯是死的。
    if (vad_trigger_cb_) vad_trigger_cb_();
    if (vad_data_ptr == nullptr) {
      vad_data_ptr = std::make_shared<std::vector<double>>();
    }
    // 补回 VAD 触发前的 300ms：句首低能量起音（英文的 wh/th 之类）本来会被切掉
    if (!pre_roll.empty()) {
      vad_data_ptr->insert(vad_data_ptr->end(), pre_roll.begin(), pre_roll.end());
      pre_roll.clear();
    }
    if (!vad_mute.empty()) {
      vad_data_ptr->insert(vad_data_ptr->end(), vad_mute.begin(), vad_mute.end());
      vad_mute.clear();
    }
    vad_data_ptr->insert(vad_data_ptr->end(), data->begin(), data->end());
    // 开口先攒，够 kMinAsrMs 再 Begin。以前这里立刻开会话，300ms 预录 +
    // 一帧就进 SDK；短句 finish 不给 final，是 NOFINAL / bad_alloc 的温床。
    // 不够长的句子在静音断句时走 run_asr（整句识别），不进流式会话。
    if (!catchup_segment_ && speech_agent_asr_ != nullptr && speech_agent_asr_->ready()) {
      const long buf_ms =
          static_cast<long>(vad_data_ptr->size() * 1000 / sample_rate);
      if (buf_ms >= kMinAsrMs) {
        speech_agent_asr_->Begin();
        const size_t kAlign = 160;
        size_t n = vad_data_ptr->size() - (vad_data_ptr->size() % kAlign);
        if (n == 0) n = vad_data_ptr->size();
        speech_agent_asr_->Feed(vad_data_ptr->data(), n);
        stream_open = true;
        health_.last_session_ms = SteadyMsNow();
      }
    }
  } else {
    if (asr_final) {
      vad_stop = std::chrono::system_clock::now();
      auto interval = std::chrono::duration_cast<std::chrono::milliseconds>(vad_stop - vad_pre).count();
      if (interval >= 1000) {
        asr_final = false;
      }
    }
  }

  // 滚动保存最近 kPreRollSamples 个采样，供下一句起句时回补
  if (triggered == 0) {
    pre_roll.insert(pre_roll.end(), data->begin(), data->end());
    if (pre_roll.size() > kPreRollSamples) {
      pre_roll.erase(pre_roll.begin(),
                     pre_roll.begin() + (pre_roll.size() - kPreRollSamples));
    }
  } else {
    pre_roll.clear();
  }
  return;
}


void speech_engine::run_asr(std::shared_ptr<std::vector<double>> data, bool builtin_only) {
  if (!data || data->empty()) return;
  health_.last_session_ms = SteadyMsNow();
  const long audio_ms = static_cast<long>(data->size() * 1000 / sample_rate);
  last_asr_audio_ms_.store(audio_ms);
  // 句尾**不要**补数字静音。实测同一段录音（1.15s「这可不是好事」）：
  //   末尾 0ms/50/100ms 静音 -> 3.2s 解码；150ms 以上 -> 8.3s（多 5 秒！）
  // 引擎对尾部超过 ~120ms 的纯零会多跑一遍，识别结果一样，白等 5 秒。
  // VAD 收尾时本身已经带上 300~500ms 房间噪声，够用，不需要再补。
  {
    // 兜底：万一某段音频首尾真的是一长串数字零（麦克风静音/驱动补零），
    // 各自只保留 100ms，避免踩上面的坑。
    constexpr double kZeroEps = 0.5;
    const size_t keep = static_cast<size_t>(sample_rate) * 100 / 1000;
    size_t head = 0;
    while (head < data->size() && std::fabs((*data)[head]) <= kZeroEps) ++head;
    if (head > keep) data->erase(data->begin(), data->begin() + (head - keep));
    size_t tail = 0;
    while (tail < data->size() && std::fabs((*data)[data->size() - 1 - tail]) <= kZeroEps) ++tail;
    if (tail > keep) data->resize(data->size() - (tail - keep));
  }
  std::string text;
  bool use_builtin = false;

  // A clipped segment can be much shorter after trimming the pre-roll.
  // Do not send it back to the same SDK via the non-streaming path.
  if (data->size() * 1000 < static_cast<size_t>(sample_rate) * 200) {
    if (vad_discard_cb_) vad_discard_cb_();
    return;
  }
  if (data->size() * 1000 < static_cast<size_t>(sample_rate) * 700) builtin_only = true;
  if (!builtin_only && speech_agent_asr_ != nullptr && speech_agent_asr_->ready()) {
    // 思必驰引擎：一次喂一整句，finish 阻塞到解码完
    const int crash_base = speech_agent_asr_->crash_count();
    const auto start_time = std::chrono::system_clock::now();
    text = speech_agent_asr_->Recognize(*data);
    const auto cost = std::chrono::duration_cast<std::chrono::milliseconds>(
                          std::chrono::system_clock::now() - start_time).count();
    last_asr_cost_ms_ = static_cast<long>(cost);
    fprintf(stdout, "[asr/speech_agent] cost %ld ms (audio %ld ms)\n",
            static_cast<long>(cost), audio_ms);
    fflush(stdout);
    if (text.empty()) {
      // 和流式同一条路径：asr_worker 崩溃时 ReaderLoop 先置 ready_=false
      // 并唤醒 End()，crash_count_ 要等 ReaperLoop 回收子进程才加一，
      // 中间有窗口。两种信号都看，别把"崩了"当成"没识别出来"把句子丢掉。
      if (speech_agent_asr_->crash_count() > crash_base || !speech_agent_asr_->ready()) {
        fprintf(stderr,
                "[asr/speech_agent] 识别进程被打断（audio=%ldms），"
                "改用内置引擎补识别这一句\n", audio_ms);
        use_builtin = true;
      } else {
        if (speech_agent_asr_->abandoned() || flush_requested_.load() || audio_ms < 500) {
          if (vad_discard_cb_) vad_discard_cb_();
          return;
        }
        fprintf(stderr, "[asr] 整句空结果，改用内置引擎补识别 %ldms\n", audio_ms);
        use_builtin = true;
      }
    }
  } else {
    use_builtin = true;
  }

  if (use_builtin) {
    const auto start_time = std::chrono::system_clock::now();
    if (sense_voice_full_parallel(ctx, wparams, *data, static_cast<int>(data->size()),
                                  params.n_processors) != 0) {
      fprintf(stderr, "failed to process audio\n");
      if (vad_discard_cb_) vad_discard_cb_();
      return;
    }
    const auto end_time = std::chrono::system_clock::now();
    const auto cost = std::chrono::duration_cast<std::chrono::milliseconds>(end_time - start_time).count();
    last_asr_cost_ms_ = static_cast<long>(cost);
    fprintf(stdout, "cost time :%ld ms (audio %ld ms, rtf %.2f)\n",
            static_cast<long>(cost), audio_ms,
            audio_ms > 0 ? static_cast<double>(cost) / audio_ms : 0.0);
    fflush(stdout);

    const auto &ids = ctx->state->ids;
    for (size_t i = 4; i < ids.size(); i++) {
      if (i > 0 && ids[i - 1] == ids[i]) continue;
      if (ids[i]) text += ctx->vocab.id_to_token[ids[i]];
    }
  }

  if (text.empty() || flush_requested_.load()) {
    fprintf(stderr, "[asr] 无有效结果或已重置 audio=%ldms\n", audio_ms);
    if (vad_discard_cb_) vad_discard_cb_();
    return;
  }
  emit_result(text);
}

// 唤醒和命令词由独立 VTN 线程处理，ASR 只上报文本。
void speech_engine::emit_result(const std::string &text) {
  if (!flush_requested_.load()) asr_data_cb_(text);
}

// 流式收尾：说完 → 等引擎吐字（解码大部分已经在说话过程中做完了）
void speech_engine::stream_finish(std::shared_ptr<std::vector<double>> &data) {
  if (speech_agent_asr_ == nullptr || !speech_agent_asr_->ready()) {
    run_asr(data);
    return;
  }
  const long audio_ms = data ? static_cast<long>(data->size() * 1000 / sample_rate) : 0;
  last_asr_audio_ms_.store(audio_ms);
  if (audio_ms < 300) {
    // 兜底：只有**碎片**会走到这里（上一句收尾后残留的 80~120ms 尾巴）。
    // 直接丢弃即可——绝不能 AbortStream：那会让一个没喂过音频的会话留下
    // "没有 final"，下次销毁时就变成 NOFINAL（崩溃残留风险）。
    fprintf(stderr, "[asr/stream] 丢弃过短碎片（%ldms），不进引擎\n", audio_ms);
    return;
  }
  const auto t0 = std::chrono::steady_clock::now();
  // 引擎给 final 的时刻：实测整句一次性喂是 ~1.7s，边喂边解是 ~0.5s
  // （finish_ 返回还要再等 1.5s，那段时间我们已经拿到字了，不等）
  // finish 等待时长：按句子长度自适应。实测 SDK 的 finish 要 1.2~2.5 倍音频
  // 时长（OMP 单线程），固定 2.5s 对 3s 以上的句子必然截断——拿半句文本，
  // 而且下一句紧接着开新会话，是崩溃的温床。这里给足余量，硬上限 12s。
  // MB_ASR_FINISH_WAIT_MS 可强制指定（压测/回归用）。
  static const int finish_wait_override = [] {
    const char *v = getenv("MB_ASR_FINISH_WAIT_MS");
    return v ? atoi(v) : 0;
  }();
  int finish_wait_ms;
  if (finish_wait_override > 0) {
    finish_wait_ms = finish_wait_override < 200 ? 200
                   : (finish_wait_override > 30000 ? 30000 : finish_wait_override);
  } else {
    finish_wait_ms = static_cast<int>(1800 + audio_ms * 3 / 2);
    if (finish_wait_ms < 2500) finish_wait_ms = 2500;
    if (finish_wait_ms > 12000) finish_wait_ms = 12000;
  }
  std::string text = speech_agent_asr_->End(finish_wait_ms);
  last_asr_cost_ms_ = static_cast<long>(std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now() - t0).count());
  fprintf(stdout, "[asr/stream] 收尾 %ld ms (audio %ld ms, bytes=%zu)\n",
          last_asr_cost_ms_, audio_ms, text.size());
  fflush(stdout);
  if (text.empty()) {
    // 不在仍可能收尾的 worker 里重开会话。只用本句保留的 PCM 补识别一次。
    const bool crashed = speech_agent_asr_->crash_count() > seg_crash_base_ ||
                         !speech_agent_asr_->ready();
    if (flush_requested_.load() || (!crashed && speech_agent_asr_->abandoned()) || audio_ms < 500) {
      fprintf(stderr, "[asr/stream] 已重置或过短，取消补识别 audio=%ldms\n", audio_ms);
      if (vad_discard_cb_) vad_discard_cb_();
      return;
    }
    fprintf(stderr, "[asr/stream] %s，内置引擎补识别 audio=%ldms\n",
            crashed ? "worker 不可用" : "流式空结果", audio_ms);
    run_asr(data, true);
    return;
  }
  emit_result(text);
}

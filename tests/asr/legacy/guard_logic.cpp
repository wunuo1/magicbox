// Legacy logic stub for the audio_io ASR memory guard and the 15 s silence
// warning. Standalone and hardware-free: compile and run it directly, see
// tests/asr/README.md. It is not part of the production build and is not
// collected by pytest; it only preserves the old guard/silence scenario.
#include <cstdio>
#include <cstdlib>
#include <atomic>
#include <cassert>
#include <chrono>
#include <thread>
#include <string>
#include <vector>
using namespace std;
int warns=0,errors=0,feed=0;
#define RCLCPP_WARN(log,fmt,...) do{if(string(fmt).find("无任何信号")!=string::npos)warns++;}while(0)
#define RCLCPP_ERROR(...) errors++
long fake_ms; int audio_num_=1;
void mic(int input){short src_ptr[2]={(short)input,0};int data_audio_size=1;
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
const long now_ms=fake_ms;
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
}
struct ASR{bool Init(int){return true;} string last_error(){return "";}}speech_agent_asr_;
void SelftestFeedWav(){feed++;}
void test(vector<long> values,vector<bool> expected,int err){
 int asr_min_free_mb_=1800,asr_sdk_root_=0;atomic<bool> asr_init_cancel_(false); int n=0;auto read_avail_mb=[&](){return values.at(n++);}; vector<bool> results;auto publish_asr_ready=[&](bool on){results.push_back(on);};errors=feed=0;setenv("MB_ASR_GUARD_RETRIES","2",1);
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
            ;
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
 assert(results==expected && errors==err && feed==1-err);printf("guard trials=%d ready=%d errors=%d PASS\n",n,feed,errors);
}
int main(){test({1500,1800},{false,true},0);test({1799,1000},{false,false},1);test({1801},{true},0);fake_ms=20000;mic(0);fake_ms=34999;mic(0);assert(!warns);fake_ms=35000;mic(0);assert(warns==1);fake_ms=36000;mic(300);fake_ms=51000;mic(0);assert(warns==1);fake_ms=66000;mic(0);assert(warns==2);puts("silence 14999/15000ms, reset, rearm PASS");}

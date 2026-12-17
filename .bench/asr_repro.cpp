// 复现用小程序：直接驱动 SpeechAgentASR（和 audio_io 里跑的是同一套封装），
// 按真实节奏喂一段 16k 单声道 PCM，循环若干句，看会不会复现
// "finish 时 SDK 自己的线程抛 std::bad_alloc → abort"（sRecAudioWrite+0x13f4）。
//
// 用法：asr_repro <句数> <每句音频ms> <收尾前补静音ms> [raw pcm 路径] [块大小]
//   例：asr_repro 50 1500 0 /tmp/test16k.raw 640
#include "speech_agent_asr.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

int main(int argc, char **argv) {
  const int sessions = argc > 1 ? atoi(argv[1]) : 50;
  const int audio_ms = argc > 2 ? atoi(argv[2]) : 1500;
  const int tail_silence_ms = argc > 3 ? atoi(argv[3]) : 0;
  const char *raw_path = argc > 4 ? argv[4] : "/tmp/test16k.raw";
  const size_t chunk = argc > 5 ? (size_t)atoi(argv[5]) : 640;
  const double gain = argc > 6 ? atof(argv[6]) : 1.0;

  FILE *f = fopen(raw_path, "rb");
  if (!f) {
    fprintf(stderr, "打不开 %s\n", raw_path);
    return 1;
  }
  fseek(f, 0, SEEK_END);
  const long bytes = ftell(f);
  rewind(f);
  std::vector<int16_t> pcm((size_t)bytes / 2);
  if (fread(pcm.data(), 2, pcm.size(), f) != pcm.size()) {
    fprintf(stderr, "读 %s 失败\n", raw_path);
    fclose(f);
    return 1;
  }
  fclose(f);
  if (pcm.empty()) {
    fprintf(stderr, "pcm 空\n");
    return 1;
  }
  printf("[repro] pcm=%zu 样本 (%.2fs) sessions=%d audio=%dms tail=%dms chunk=%zu gain=%.2f\n",
         pcm.size(), pcm.size() / 16000.0, sessions, audio_ms, tail_silence_ms, chunk, gain);
  fflush(stdout);

  SpeechAgentASR asr;
  if (!asr.Init("/opt/tros/humble/lib/speech_agent_asr")) {
    fprintf(stderr, "ASR Init 失败: %s\n", asr.last_error().c_str());
    return 1;
  }
  printf("[repro] 等引擎加载…\n");
  fflush(stdout);
  const auto t_ready = std::chrono::steady_clock::now();
  while (!asr.ready()) {
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
    if (std::chrono::steady_clock::now() - t_ready > std::chrono::seconds(180)) {
      fprintf(stderr, "引擎 180s 没就绪\n");
      return 1;
    }
  }
  printf("[repro] 引擎就绪，开始\n");
  fflush(stdout);

  const size_t want = (size_t)audio_ms * 16;   // 16 样本/ms
  std::vector<double> buf(chunk);
  int empty = 0;
  for (int s = 0; s < sessions; s++) {
    asr.Begin();
    size_t off = 0;
    const auto t0 = std::chrono::steady_clock::now();
    while (off < want) {
      const size_t take = std::min(chunk, want - off);
      for (size_t i = 0; i < take; i++) {
        double v = (double)pcm[(off + i) % pcm.size()] * gain;
        if (v > 32767.0) v = 32767.0;      // 和 Feed() 里的 clamp 一致
        if (v < -32768.0) v = -32768.0;
        buf[i] = v;
      }
      asr.Feed(buf.data(), take);
      off += take;
      // 按真实时间节奏喂（麦克风就是每 42.5ms 到一包）
      std::this_thread::sleep_until(t0 + std::chrono::milliseconds((long)(off * 1000 / 16000)));
    }
    if (tail_silence_ms > 0) {   // 收尾前补一段静音（模拟把断句静音也喂给引擎）
      const size_t zeros = (size_t)tail_silence_ms * 16;
      std::fill(buf.begin(), buf.end(), 0.0);
      const auto t1 = std::chrono::steady_clock::now();
      for (size_t z = 0; z < zeros; z += chunk) {
        const size_t take = std::min(chunk, zeros - z);
        asr.Feed(buf.data(), take);
        std::this_thread::sleep_until(t1 + std::chrono::milliseconds((long)((z + take) * 1000 / 16000)));
      }
    }
    const std::string txt = asr.End(3000);
    if (txt.empty()) empty++;
    printf("S%-3d [%s]\n", s, txt.c_str());
    fflush(stdout);
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
  }
  printf("[repro] DONE sessions=%d empty=%d\n", sessions, empty);
  return 0;
}

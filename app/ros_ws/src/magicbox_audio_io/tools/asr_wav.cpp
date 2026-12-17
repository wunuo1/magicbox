// 用思必驰 ASR 识别一个 wav（16k 单声道 int16），测量识别效果
#include <chrono>
#include <cstdio>
#include <cstring>
#include <cmath>
#include <algorithm>
#include <string>
#include <vector>
#include "speech_agent_asr.h"

static bool read_wav(const char *path, std::vector<double> *out, int *rate) {
  FILE *f = fopen(path, "rb");
  if (!f) return false;
  char riff[12];
  if (fread(riff, 1, 12, f) != 12) { fclose(f); return false; }
  int32_t r = 0;
  while (!feof(f)) {
    char id[4]; int32_t sz = 0;
    if (fread(id, 1, 4, f) != 4) break;
    if (fread(&sz, 4, 1, f) != 1) break;
    if (!memcmp(id, "fmt ", 4)) {
      uint16_t fmt = 0, ch = 0, bits = 0; int32_t sr = 0;
      fread(&fmt, 2, 1, f); fread(&ch, 2, 1, f); fread(&sr, 4, 1, f);
      fseek(f, 6, SEEK_CUR); fread(&bits, 2, 1, f);
      if (sz > 16) fseek(f, sz - 16, SEEK_CUR);
      if (fmt != 1 || ch != 1 || bits != 16) {
        fprintf(stderr, "只支持 16k/单声道/16bit: fmt=%d ch=%d bits=%d\n", fmt, ch, bits);
        fclose(f); return false;
      }
      r = sr;
    } else if (!memcmp(id, "data", 4)) {
      std::vector<uint8_t> raw(sz);
      size_t got = fread(raw.data(), 1, sz, f);
      out->resize(got / 2);
      const int16_t *p = (const int16_t *)raw.data();
      for (size_t i = 0; i < out->size(); ++i) (*out)[i] = p[i];
      break;
    } else {
      fseek(f, sz, SEEK_CUR);
    }
  }
  fclose(f);
  *rate = r;
  return !out->empty();
}

int main(int argc, char **argv) {
  if (argc < 3) {
    fprintf(stderr, "usage: %s <sdk_root> <a.wav> [a.wav ...]\n", argv[0]);
    return 2;
  }
  SpeechAgentASR asr;
  auto ti = std::chrono::steady_clock::now();
  if (!asr.Init(argv[1])) {
    fprintf(stderr, "ASR init 失败: %s\n", asr.last_error().c_str());
    return 1;
  }
  printf("INIT\t%ldms\n", (long)std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now() - ti).count());
  fflush(stdout);
  for (int i = 2; i < argc; ++i) {
    std::vector<double> s; int rate = 0;
    if (!read_wav(argv[i], &s, &rate)) { fprintf(stderr, "读不了 %s\n", argv[i]); continue; }
    auto t0 = std::chrono::steady_clock::now();
    std::string text = asr.Recognize(s);
    auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - t0).count();
    printf("RESULT\t%s\t%ldms\t%s\n", argv[i], (long)ms, text.c_str());
    fflush(stdout);
  }
  return 0;
}

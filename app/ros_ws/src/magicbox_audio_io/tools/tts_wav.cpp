// 合成一句话成 wav（用思必驰 TTS），用来做 ASR 对比测试
#include <cstdio>
#include <cstdint>
#include <string>
#include <vector>
#include "speech_agent_tts.h"

int main(int argc, char **argv) {
  if (argc < 5) {
    fprintf(stderr, "usage: %s <sdk_root> <voice> <text> <out.wav>\n", argv[0]);
    return 2;
  }
  SpeechAgentTTS tts;
  if (!tts.Init(argv[1], argv[2], 75, 80, 100)) {
    fprintf(stderr, "init failed: %s\n", tts.last_error().c_str());
    return 1;
  }
  std::vector<float> samples;
  int32_t rate = 0;
  if (!tts.SynthesizeWithVoice(argv[3], "", 0, 0, &samples, &rate)) {
    fprintf(stderr, "synth failed\n");
    return 1;
  }
  FILE *f = fopen(argv[4], "wb");
  uint32_t data = (uint32_t)(samples.size() * 2), chunk = 36 + data, sr = (uint32_t)rate;
  uint32_t byterate = sr * 2; uint32_t sub1 = 16; uint32_t unk = data;
  uint16_t fmt = 1, ch = 1, block = 2, bits = 16;
  fwrite("RIFF", 1, 4, f); fwrite(&chunk, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f);
  fwrite(&sub1, 4, 1, f); fwrite(&fmt, 2, 1, f); fwrite(&ch, 2, 1, f);
  fwrite(&sr, 4, 1, f); fwrite(&byterate, 4, 1, f); fwrite(&block, 2, 1, f);
  fwrite(&bits, 2, 1, f); fwrite("data", 1, 4, f); fwrite(&unk, 4, 1, f);
  for (float s : samples) {
    int v = (int)(s * 32767.0f);
    if (v > 32767) v = 32767;
    if (v < -32768) v = -32768;
    int16_t o = (int16_t)v;
    fwrite(&o, 2, 1, f);
  }
  fclose(f);
  printf("%s %zu samples @%d (%.2fs)\n", argv[4], samples.size(), rate,
         samples.size() / (double)(rate ? rate : 16000));
  return 0;
}

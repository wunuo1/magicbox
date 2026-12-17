// sherpa-onnx/csrc/alsa-play.h
//
// Copyright (c)  2022-2023  Xiaomi Corporation

#ifndef SHERPA_ONNX_CSRC_ALSA_PLAY_H_
#define SHERPA_ONNX_CSRC_ALSA_PLAY_H_

#include <atomic>
#include <cstdint>
#include <memory>
#include <vector>

#include "alsa/asoundlib.h"
#include "utils/resample.h"

namespace sherpa_onnx {

class AlsaPlay {
 public:
  AlsaPlay(const char *device_name, int32_t sample_rate);
  ~AlsaPlay();
  void Play(const std::vector<float> &samples);

  // 软件音量：板子的扬声器是 voicehat 的简单功放（ALSA 上 0 个控件），
  // 没有硬件音量可调，所以在送 PCM 之前乘一个 0~1 的增益。
  // 传进来的是外部的原子量，播放过程中每块都重读一次，拖动滑块能立刻生效。
  void SetGainSource(const std::atomic<float> *src) { gain_src_ = src; }

  // 打断：Play()/Drain() 每块 PCM 都看这个标志，置位后立刻 drop 设备缓冲并返回。
  void SetStopSource(const std::atomic<bool> *src) { stop_src_ = src; }

  // wait for all the samples to be played
  void Drain();

 private:
  void SetParameters(int32_t sample_rate);

 private:
  const std::atomic<float> *gain_src_ = nullptr;
  const std::atomic<bool> *stop_src_ = nullptr;
  snd_pcm_t *handle_ = nullptr;
  std::unique_ptr<LinearResample> resampler_;
  std::vector<int16_t> buf_;
};

}  // namespace sherpa_onnx

#endif  // SHERPA_ONNX_CSRC_ALSA_PLAY_H_

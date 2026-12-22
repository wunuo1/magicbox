#ifndef MAGICBOX_AUDIO_IO_VTN_KWS_H_
#define MAGICBOX_AUDIO_IO_VTN_KWS_H_

#include <cstddef>
#include <functional>
#include <memory>
#include <string>

// 全局 KWS 封装：4mic 方案（单麦复制到 4 路 + 2 路 0），16 kHz / 10 ms。
// Start/Stop 不可从回调线程里直接调用；回调只会上报白名单中的中文词。
class VtnKws {
 public:
  VtnKws();
  ~VtnKws();

  VtnKws(const VtnKws&) = delete;
  VtnKws& operator=(const VtnKws&) = delete;

  // root 为资源根目录（其下应有 lib/ 与 res/）。
  bool Start(const std::string &root,
             std::function<void(const std::string&)> cb);

  // samples 为 16 kHz 的 S16 数值（double 承载，范围约 -32768..32767）。
  // 非阻塞：只做组帧并入有界队列，队列满时丢弃最旧帧。
  void Feed(const double* samples, size_t count);

  void Stop();

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

#endif  // MAGICBOX_AUDIO_IO_VTN_KWS_H_

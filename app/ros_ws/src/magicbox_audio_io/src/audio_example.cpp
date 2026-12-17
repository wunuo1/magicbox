// Copyright (c) 2024，D-Robotics.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#include <execinfo.h>
#include <signal.h>

#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>

#include "hb_audio_io.h"
#include "rclcpp/rclcpp.hpp"

namespace {
// 崩溃时把当前线程的调用栈打到 stderr（journal 里能看到）：SIGSEGV/SIGABRT
// 这种信号死掉的时候，光看业务日志完全不知道死在哪，加这个才能定位。
void CrashHandler(int sig) {
  void *bt[64];
  int n = backtrace(bt, 64);
  fprintf(stderr, "\n===== AUDIO CRASH sig=%d =====\n", sig);
  backtrace_symbols_fd(bt, n, 2);
  fflush(stderr);
  signal(sig, SIG_DFL);
  raise(sig);
}

void InstallCrashHandler() {
  const int sigs[] = {SIGSEGV, SIGBUS, SIGABRT, SIGFPE, SIGILL};
  for (int s : sigs) signal(s, CrashHandler);
}
}  // namespace

int main(int argc, char** argv) {
  InstallCrashHandler();
  rclcpp::init(argc, argv);
  RCLCPP_WARN(rclcpp::get_logger("audio_io"),
              "This is audio capture example!");

  std::string node_name = "audio_io";
  hobot::audio::HBAudioIo audio_io(node_name);
  if (audio_io.Init() == 0) {
    if (audio_io.Run() != 0) {
      RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                   "Run HBAudioIo failed!");
    } else {
      RCLCPP_INFO(rclcpp::get_logger("audio_io"),
                  "Run HBAudioIo done!");
    }
  } else {
    RCLCPP_ERROR(rclcpp::get_logger("audio_io"),
                 "Init HBAudioIo failed!");
  }

  rclcpp::shutdown();
  // 显式收尾（幂等）：杀掉 asr_worker、停线程，然后直接 _Exit。
  // 不能只 return 0：进程退出时会跑 SDK 的静态析构（思必驰引擎/语音识别），
  // 那些析构实测会 terminate/double free，把「正常停语音」变成一次崩溃。
  audio_io.DeInit();
  std::fflush(nullptr);
  std::_Exit(0);
  return 0;
}

#include "asr_ipc.h"
#include "speech_agent_asr_engine.h"

#include <execinfo.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/un.h>

#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

namespace {

int g_fd = -1;
std::mutex g_fd_mu;

void CrashHandler(int sig) {
  void *bt[64];
  int n = backtrace(bt, 64);
  fprintf(stderr, "\n===== ASR WORKER CRASH sig=%d =====\n", sig);
  backtrace_symbols_fd(bt, n, 2);
  fflush(stderr);
  signal(sig, SIG_DFL);
  raise(sig);
}

void InstallCrashHandler() {
  const int sigs[] = {SIGSEGV, SIGBUS, SIGABRT, SIGFPE, SIGILL};
  for (int s : sigs) signal(s, CrashHandler);
  signal(SIGPIPE, SIG_IGN);
}

bool Send(AsrMsg type, uint32_t seq, const void *payload, uint32_t len) {
  std::lock_guard<std::mutex> lk(g_fd_mu);
  if (g_fd < 0) return false;
  return asr_write_msg(g_fd, type, seq, payload, len);
}

bool SendText(AsrMsg type, uint32_t seq, const std::string &s) {
  return Send(type, seq, s.data(), static_cast<uint32_t>(s.size()));
}

int ConnectUnix(const char *path) {
  int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
  if (fd < 0) return -1;
  sockaddr_un addr{};
  addr.sun_family = AF_UNIX;
  std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path);
  if (::connect(fd, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) != 0) {
    ::close(fd);
    return -1;
  }
  return fd;
}

}  // namespace

int main(int argc, char **argv) {
  InstallCrashHandler();
  if (argc < 3) {
    fprintf(stderr, "usage: %s <unix-socket> <sdk_root>\n", argv[0]);
    return 2;
  }
  const char *sock = argv[1];
  const char *sdk = argv[2];

  g_fd = ConnectUnix(sock);
  if (g_fd < 0) {
    fprintf(stderr, "[asr_worker] 连不上 %s: %s\n", sock, strerror(errno));
    return 1;
  }

  SpeechAgentAsrEngine engine;
  engine.SetTextListener([](const char *text, int is_final) {
    SendText(is_final ? AsrMsg::Final : AsrMsg::Partial, 0, text ? text : "");
  });
  engine.SetEndAckListener([](long seq) {
    uint64_t s = static_cast<uint64_t>(seq);
    Send(AsrMsg::EndAck, static_cast<uint32_t>(seq), &s, sizeof(s));
  });

  if (!engine.Init(sdk)) {
    SendText(AsrMsg::InitFail, 0, engine.last_error());
    return 1;
  }
  SendText(AsrMsg::Ready, 0, "ok");
  fprintf(stdout, "[asr_worker] 就绪 sdk=%s\n", sdk);
  fflush(stdout);

  for (;;) {
    AsrHdr h{};
    std::string payload;
    if (!asr_read_msg(g_fd, &h, &payload)) break;
    const auto type = static_cast<AsrMsg>(h.type);
    switch (type) {
      case AsrMsg::Begin:
        engine.Begin();
        break;
      case AsrMsg::Audio: {
        if (payload.size() % sizeof(int16_t) != 0) break;
        const auto *pcm = reinterpret_cast<const int16_t *>(payload.data());
        engine.FeedS16(pcm, payload.size() / sizeof(int16_t));
        break;
      }
      case AsrMsg::End:
        engine.RequestEnd(static_cast<long>(h.seq));
        break;
      case AsrMsg::Abort:
        engine.AbortStream();
        break;
      case AsrMsg::Reset:
        engine.Reset();
        break;
      case AsrMsg::Quit:
        engine.Shutdown();
        return 0;
      default:
        break;
    }
  }
  engine.Shutdown();
  return 0;
}

#ifndef INCLUDE_ASR_IPC_H_
#define INCLUDE_ASR_IPC_H_

#include <cstdint>
#include <cstring>
#include <string>
#include <unistd.h>
#include <errno.h>

// audio_io ↔ asr_worker 的长度前缀协议。
// 魔数 ASR1。所有多字节都是本机端序（同机 Unix socket）。
static constexpr uint32_t kAsrMagic = 0x31525341u;  // 'ASR1'
static constexpr uint32_t kAsrMaxPayload = 256u * 1024u;

enum class AsrMsg : uint16_t {
  Init = 1,
  Begin = 2,
  Audio = 3,
  End = 4,
  Abort = 5,
  Reset = 6,
  Quit = 7,
  Ready = 10,
  InitFail = 11,
  Partial = 12,
  Final = 13,
  EndAck = 14,
  Log = 15,
};

struct AsrHdr {
  uint32_t magic;
  uint16_t type;
  uint16_t pad;
  uint32_t seq;
  uint32_t len;
} __attribute__((packed));

inline bool asr_write_all(int fd, const void *buf, size_t n) {
  const auto *p = static_cast<const uint8_t *>(buf);
  size_t off = 0;
  while (off < n) {
    ssize_t w = ::write(fd, p + off, n - off);
    if (w < 0) {
      if (errno == EINTR) continue;
      return false;
    }
    if (w == 0) return false;
    off += static_cast<size_t>(w);
  }
  return true;
}

inline bool asr_read_all(int fd, void *buf, size_t n) {
  auto *p = static_cast<uint8_t *>(buf);
  size_t off = 0;
  while (off < n) {
    ssize_t r = ::read(fd, p + off, n - off);
    if (r < 0) {
      if (errno == EINTR) continue;
      return false;
    }
    if (r == 0) return false;
    off += static_cast<size_t>(r);
  }
  return true;
}

inline bool asr_write_msg(int fd, AsrMsg type, uint32_t seq,
                          const void *payload, uint32_t len) {
  if (len > kAsrMaxPayload) return false;
  AsrHdr h{};
  h.magic = kAsrMagic;
  h.type = static_cast<uint16_t>(type);
  h.pad = 0;
  h.seq = seq;
  h.len = len;
  if (!asr_write_all(fd, &h, sizeof(h))) return false;
  if (len == 0) return true;
  return asr_write_all(fd, payload, len);
}

inline bool asr_read_msg(int fd, AsrHdr *h, std::string *payload) {
  if (!asr_read_all(fd, h, sizeof(*h))) return false;
  if (h->magic != kAsrMagic || h->len > kAsrMaxPayload) return false;
  payload->assign(h->len, '\0');
  if (h->len == 0) return true;
  return asr_read_all(fd, &(*payload)[0], h->len);
}

#endif  // INCLUDE_ASR_IPC_H_

#!/bin/bash
# MagicBox 语音链路基准测试
# 用法: bench.sh <tag>   （需先启动 magicbox-start.service 与 qwen_llm）
# 输出: /userdata/magicbox/.bench/<tag>.txt
set +u
TAG=$1
OUT=/userdata/magicbox/.bench/${TAG}.txt
mkdir -p /userdata/magicbox/.bench
echo "sourcing ros..." >> $OUT
export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
source /opt/tros/humble/setup.bash >/dev/null 2>&1
source /userdata/magicbox/app/ros_ws/install/local_setup.bash >/dev/null 2>&1
echo "ros ready" >> $OUT

WAV=/userdata/magicbox/dep/sherpa-onnx/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/test_wavs/0.wav
PCM=/proc/asound/card0/pcm0p/sub0/status

mkdir -p /userdata/magicbox/.bench
: > $OUT
echo "=== bench $TAG @ $(date '+%F %T') pid=$$ ===" >> $OUT

# 等 qwen 上线
for i in $(seq 1 60); do
  n=$(ros2 topic info /prompt_text 2>/dev/null | grep -oP 'Subscription count: \K[0-9]+')
  [ "${n:-0}" -ge 1 ] && break
  sleep 1
done
echo "qwen_subscribers=${n:-0}" >> $OUT
sleep 3

# ---------- Phase A: 回声/误触发测试 ----------
A_START=$(date +%s)
echo "--- Phase A: 外放 5 段语音，统计 ASR 结果数/误触发数 ---" >> $OUT
( timeout 60 ros2 topic echo /prompt_text std_msgs/msg/String 2>/dev/null | grep -c "data:" > /tmp/bench_prompt_count.txt ) &
ECHO_PID=$!
for i in 1 2 3 4 5; do
  aplay -D plughw:0,0 "$WAV" >/dev/null 2>&1
  sleep 5
done
sleep 4
kill $ECHO_PID 2>/dev/null; wait $ECHO_PID 2>/dev/null
echo "forwarded_to_llm=$(cat /tmp/bench_prompt_count.txt 2>/dev/null)" >> $OUT

# ---------- Phase B: 端到端延迟 ----------
echo "--- Phase B: 3 轮问答延迟 ---" >> $OUT
i=0
for q in "用一句话介绍你自己" "今天天气怎么样" "讲个短笑话"; do
  i=$((i+1))
  t0=$(date +%s.%N)
  ( timeout 10 ros2 topic pub --once /prompt_text std_msgs/msg/String "{data: \"$q\"}" >/dev/null 2>&1 & )
  start=""
  for k in $(seq 1 300); do
    case "$(head -1 $PCM 2>/dev/null)" in *RUNNING*) start=$(date +%s.%N); break;; esac
    sleep 0.05
  done
  if [ -n "$start" ]; then
    echo "q$i first_audio=$(echo "$start - $t0" | bc)" >> $OUT
  else
    echo "q$i first_audio=timeout" >> $OUT
  fi
  for k in $(seq 1 300); do
    case "$(head -1 $PCM 2>/dev/null)" in *closed*) break;; esac
    sleep 0.05
  done
  sleep 1
done

# ---------- Phase C: 资源 ----------
echo "--- Phase C: 资源占用 ---" >> $OUT
for p in audio_io qwen_llm; do
  pid=$(pgrep -f "install/$p/lib/$p/$p" | head -1)
  [ -n "$pid" ] && echo "$p rss_mb=$(awk '/VmRSS/{printf "%d", $2/1024}' /proc/$pid/status) cpu_pct=$(ps -o %cpu= -p $pid | tr -d ' ')" >> $OUT
done
echo "mem_used_mb=$(free -m | awk '/Mem:/{print $3}')" >> $OUT
echo "threads_asr=$(pgrep -c cc1plus 2>/dev/null || echo 0)" >> $OUT

# ---------- 汇总 ----------
echo "--- overruns (journal, 最近 5 分钟) ---" >> $OUT
journalctl -u magicbox-start.service --since "-5 min" --no-pager 2>/dev/null | grep -c "overrun occurred" >> $OUT
echo "--- asr cost times (ms) ---" >> $OUT
journalctl -u magicbox-start.service --since "-5 min" --no-pager 2>/dev/null | grep -oP 'cost time :\K[0-9]+' | tail -12 | tr '\n' ' ' >> $OUT
echo "" >> $OUT
echo "=== done $(date '+%T') ===" >> $OUT

#!/usr/bin/env python3
"""语音对话可视化节点。

订阅：
  /prompt_text (std_msgs/String)  ASR 识别结果（audio_io 发布）
  /tts_text    (std_msgs/String)  LLM 回复分句，以 "end" 表示一轮结束（qwen_llm 发布）

对浏览器提供（默认 0.0.0.0:8081）：
  GET  /            对话页面
  GET  /api/state   当前全部对话（页轮询）
  POST /api/clear   清空对话
  GET  /api/volume  扬声器音量（0~100）
  GET  /api/tts     声音设置（音色/英文音色/语速/音调/自动切语言）+ 可选音色表
  POST /api/tts     在线改声音设置，立刻对下一句话生效（不重启语音功能）
  GET  /api/asr_config   断句时间（静音多久算一句话，毫秒）
  POST /api/asr_config   改断句时间 {"ms": 100~2000}，下一句话就按新值断
  POST /api/interrupt    打断当前 TTS 播报（调 audio_io 的 /tts_interrupt）

启动后（audio_io 的 audio_status 服务可用时）会主动往 /tts_text 说一句
「你好，请问有什么可以帮你的吗」，让用户知道可以开口了——本地 qwen 和云端
两种后端都由这里负责，行为一致。发完就是两个 end。
  POST /api/volume  改扬声器音量 {"volume": 0~100}

音量走 /speaker_volume（std_msgs/Int32）发给 audio_io：板子的扬声器是 voicehat 的
简单功放，ALSA 上一个控件都没有（`amixer -c 0` 是空的），所以 audio_io 在送 PCM
前乘一个增益来做软件音量。值存在 config.json 的 voice.speaker_volume 里。

声音设置同理走 /tts_config（std_msgs/String，`k=v;k=v`）：思必驰的
sa_tts_params（vcn/speed/pitch）本来就是逐次传的，所以改音色、拖语速音调
下一句话就生效，不用重启语音功能。值存在 config.json 的 voice.tts_* 里。

特意只用 Python 标准库实现 HTTP，不引入 Flask 等额外依赖：
板子上只有 TROS 环境，少一个依赖少一类“页面打不开”的问题。
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rclpy
from ament_index_python.packages import get_package_share_directory
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import Bool, Int32, String

try:
    from std_srvs.srv import Trigger, SetBool
except Exception:                       # noqa: BLE001
    Trigger = SetBool = None

import os

DEFAULT_CONFIG = '/userdata/magicbox/launch/web/config.json'

# 和 launch/web/app.py 里的 SA_TTS_VOICES 保持一致：(vcn, 显示名, 语言)
# 只留一套音色：这几个中文音色读英文也没问题，x3_EnGam_* 那套英文音色高频太闷，去掉了
TTS_VOICES = (
    ('x_yezi_cpu5_10', '叶子（默认）', 'zh'),
    ('x3_yifei', '依菲', 'zh'),
    ('x3_xiaoyuan', '小媛', 'zh'),
    ('x3_lingfeichen_assist', '凌飞尘（助手）', 'zh'),
)
TTS_DEFAULTS = {
    'voice': 'x_yezi_cpu5_10',
    'speed': 75,
    'pitch': 80,
}


class ConversationStore:
    """线程安全的对话缓存：ASR 一次一句，回复按分句追加，end 收尾。"""

    def __init__(self, max_turns=100):
        self._lock = threading.Lock()
        self._kws_until = {}
        self._turns = []
        self._max_turns = max_turns
        self._version = 0
        self._next_id = 1
        self._open = None          # 正在接收回复的那一轮
        self._last_asr_ts = 0.0

    # ---------- 写入 ----------

    def on_asr(self, text, asr_ms=None):
        text = (text or '').strip()
        if not text:
            return
        with self._lock:
            if self._open is not None:
                # 上一轮没有收到 end（例如被打断），先收尾
                self._open['done'] = True
                self._open = None
            turn = {
                'id': self._next_id,
                'asr': text,
                'reply': '',
                'done': False,
                'ts': time.strftime('%H:%M:%S'),
                'has_audio': False,
                # 耗时（毫秒）：识别引擎解码 / 大模型首字与全句 / 文字到第一声
                'asr_ms': asr_ms,
                'llm_ms': None,
                'llm_total_ms': None,
                'tokens': None,      # 本地大模型这一轮生成的 token 数（云端没有）
                'perf': None,        # 引擎口径 {n, ms, pn, pms}：生成 token/耗时、prefill token/耗时
                'tts_ms': None,
            }
            self._next_id += 1
            self._turns.append(turn)
            self._open = turn
            self._trim()
            self._version += 1
            self._last_asr_ts = time.time()
            return turn['id']

    def on_reply(self, text, llm_ms=None, llm_total_ms=None, tokens=None, perf=None):
        text = (text or '').strip()
        if not text:
            return
        with self._lock:
            if text == 'end':
                if self._open is not None:
                    if llm_total_ms:
                        self._open['llm_total_ms'] = llm_total_ms
                    if tokens:
                        self._open['tokens'] = tokens
                    if perf:
                        self._open['perf'] = perf
                    self._open['done'] = True
                    self._open = None
                    self._version += 1
                return

            if self._open is None:
                # 主动说话（例如唤醒应答），没有对应的 ASR
                turn = {
                    'id': self._next_id,
                    'asr': '',
                    'reply': '',
                    'done': False,
                    'ts': time.strftime('%H:%M:%S'),
                    'has_audio': False,
                    'asr_ms': None,
                    'llm_ms': None,
                    'llm_total_ms': None,
                    'tokens': None,
                    'perf': None,
                    'tts_ms': None,
                }
                self._next_id += 1
                self._turns.append(turn)
                self._open = turn
                self._trim()

            turn = self._open
            if llm_ms and not turn.get('llm_ms'):
                turn['llm_ms'] = llm_ms      # 从识别完成到第一个字
            cur = turn['reply']
            # 中文分句直接拼接；英文才补空格（单词之间、以及「China, known」这种标点后）
            sep = ''
            if cur and text[0].isascii() and text[0].isalnum():
                last = cur[-1]
                if last.isascii() and (last.isalnum() or last in ',.!?;:)'):
                    sep = ' '
            turn['reply'] = cur + sep + text
            turn['has_audio'] = True
            self._version += 1

    def set_asr_ms(self, turn_id, ms):
        """识别耗时是另一条话题发来的，偶尔比识别结果晚到：事后补到那一轮上。"""
        if not ms:
            return False
        with self._lock:
            for turn in self._turns:
                if turn['id'] == turn_id:
                    turn['asr_ms'] = ms
                    self._version += 1
                    return True
        return False

    def set_perf(self, perf):
        """引擎口径性能走另一条话题，谁先到都补到最近一轮上。"""
        if not perf:
            return False
        with self._lock:
            for turn in reversed(self._turns):
                if turn.get('reply') and not turn.get('perf'):
                    turn['perf'] = perf
                    self._version += 1
                    return True
        return False

    def set_tokens(self, n):
        """token 数和 end 走两条话题，谁先到都能补到最近一轮上。"""
        if not n:
            return False
        with self._lock:
            for turn in reversed(self._turns):
                if turn.get('reply') and not turn.get('tokens'):
                    turn['tokens'] = int(n)
                    self._version += 1
                    return True
        return False

    def set_tts_ms(self, ms):
        """播报耗时（文字到第一声）稍后才到，补到最近一轮回复上。"""
        with self._lock:
            for turn in reversed(self._turns):
                if turn.get('reply'):
                    turn['tts_ms'] = ms
                    self._version += 1
                    return True
        return False

    def clear(self):
        with self._lock:
            self._turns = []
            self._open = None
            self._version += 1

    def _trim(self):
        if len(self._turns) > self._max_turns:
            del self._turns[:len(self._turns) - self._max_turns]

    # ---------- 读取 ----------

    def on_keyword(self, msg):
        if msg.data in ('你好地瓜', '结束对话'):
            with self._lock:
                self._kws_until[msg.data] = time.monotonic() + 2.0

    def snapshot(self):
        with self._lock:
            return {
                'version': self._version,
                'kws_hits': [word for word, until in self._kws_until.items()
                             if until > time.monotonic()],
                'turns': [dict(t) for t in self._turns],
                'open': self._open is not None,
                'asr_ready': None,
                'idle_s': round(time.time() - self._last_asr_ts, 1) if self._last_asr_ts else None,
            }


class VoiceWebNode(Node):
    def __init__(self):
        super().__init__('voice_web_node')
        self.declare_parameter('port', 8081)
        self.declare_parameter('bind', '0.0.0.0')
        self.declare_parameter('asr_topic', '/prompt_text')
        self.declare_parameter('reply_topic', '/tts_text')
        self.declare_parameter('max_turns', 100)
        self.declare_parameter('volume_topic', '/speaker_volume')
        self.declare_parameter('tts_topic', '/tts_config')
        self.declare_parameter('asr_config_topic', '/asr_config')
        self.declare_parameter('config_path', DEFAULT_CONFIG)
        # 就绪提示音：留空就不说；默认用 config.json 的 voice.cute_words
        self.declare_parameter('greeting', '')
        self.declare_parameter('greeting_enabled', True)

        self.port = int(self.get_parameter('port').value)
        self.bind = str(self.get_parameter('bind').value)
        self.store = ConversationStore(int(self.get_parameter('max_turns').value))

        asr_topic = str(self.get_parameter('asr_topic').value)
        reply_topic = str(self.get_parameter('reply_topic').value)

        self.create_subscription(String, asr_topic, self._on_asr, 10)
        # 回复按句连发：云端后端拿到整段回答后一次能突发出十几条（再加两条 end），
        # 队列只有 10 时 Python 回调稍慢就会丢句——页面少几句话、语音却全念了。
        # 队列留足，保证显示内容和大模型输出/语音一致。
        self.create_subscription(String, reply_topic, self._on_reply, 100)

        # 耗时：audio_io 报「识别解码」和「文字到第一声」，大模型耗时在这里自己量
        self.asr_cost_ms = None          # 最近一次识别耗时（audio_io 发在 /asr_cost_ms）
        self.asr_cost_ts = 0.0
        self.asr_cost_lock = threading.Lock()
        self.asr_cost_event = threading.Event()
        self.llm_t0 = None               # 收到识别结果、把问题交给大模型的时刻
        self.llm_first_ms = None
        self.create_subscription(Int32, 'asr_cost_ms', self._on_asr_cost, 10)
        self.create_subscription(Int32, 'tts_cost_ms', self._on_tts_cost, 10)
        # 本地大模型每轮生成的 token 数（云端后端不发，页面就只显示秒数）
        self.pending_tokens = None
        self.pending_tokens_ts = 0.0
        self.create_subscription(Int32, 'llm_tokens', self._on_llm_tokens, 10)
        # 引擎口径（llama.cpp 自己的 n_eval/t_eval_ms）：云端后端不发
        self.pending_perf = None
        self.pending_perf_ts = 0.0
        self.create_subscription(String, 'llm_perf', self._on_llm_perf, 10)

        # 识别引擎是否真的能用了（思必驰要后台加载 ~100s）。
        # 用它压住就绪提示音：提示音一响用户就开口，引擎没好的话只能录到后半句。
        self.create_subscription(String, '/voice/kws_hit', self.store.on_keyword, 10)
        self.asr_ready = None
        self.asr_ready_event = threading.Event()
        self.voice_ready = None      # 问候播完、麦克风打开 = 真能说话了
        self.voice_ready_event = threading.Event()
        self.create_subscription(
            Bool, 'asr_ready', self._on_asr_ready,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                       reliability=ReliabilityPolicy.RELIABLE))
        self.create_subscription(
            Bool, 'voice_ready', self._on_voice_ready,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                       reliability=ReliabilityPolicy.RELIABLE))

        # 扬声器音量：初值从 config.json 读，改了立刻发，另外每 3 秒重发一次
        # （audio_io 可能比页面后启动，重发保证它拿到的是用户设的值）
        self.wake_required = None
        self._config_write = threading.RLock()
        self.wake_client = self.create_client(SetBool, '/voice/set_wake_required') if SetBool else None
        self.create_subscription(Bool, '/voice/wake_required', self._wake_state,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                       reliability=ReliabilityPolicy.RELIABLE))
        self.config_path = str(self.get_parameter('config_path').value)
        self._vol_lock = threading.Lock()
        self.volume = self._load_volume()
        volume_topic = str(self.get_parameter('volume_topic').value)
        self.vol_pub = self.create_publisher(Int32, volume_topic, 10)
        self._publish_volume()
        self.create_timer(3.0, self._publish_volume)

        # 声音设置：初值来自 config.json，改了立刻发；同样每 3 秒重发一次
        self._tts_lock = threading.Lock()
        self.tts = self._load_tts()
        tts_topic = str(self.get_parameter('tts_topic').value)
        self.tts_cfg_pub = self.create_publisher(String, tts_topic, 10)
        self._publish_tts()
        # 15 秒重发一次：audio_io 可能比页面后启动（或重启过），重发保证它拿到用户设的值
        self.create_timer(15.0, self._publish_tts)
        self.get_logger().info('声音设置: %s' % self._tts_line(self.tts))

        # 断句时间：说完后静默多久算一句话（VAD 的 end_silence_ms）。
        # 和音量/声音一样走话题发给 audio_io，改完下一句话就生效；存在 voice.end_silence_ms。
        self._vad_lock = threading.Lock()
        self.end_silence_ms = self._load_end_silence()
        self.asr_cfg_pub = self.create_publisher(
            String, str(self.get_parameter('asr_config_topic').value), 10)
        self._publish_asr_config()
        # 5 秒重发一次：audio_io 崩了会被控制器自动重启，重启后自己不认识之前的值
        self.create_timer(5.0, self._publish_asr_config)
        self.get_logger().info('断句时间: %d ms' % self.end_silence_ms)

        # 就绪提示音：audio_io 一起来就说一句，用户听到就知道可以说话了。
        # 本地 qwen 节点加载完模型自己会先说这句（日志里 LLM: 你好，请问…），
        # 所以本地后端不再重复说；云端节点不会主动开口，由这里代劳。
        self.reply_topic = reply_topic
        self.tts_pub = self.create_publisher(String, reply_topic, 10)
        voice_conf = self._read_voice_conf()
        backend = str(voice_conf.get('backend') or 'local').strip().lower()
        explicit = str(self.get_parameter('greeting').value or '').strip()
        self.greeting = explicit or str(voice_conf.get('cute_words') or '').strip()
        enabled = bool(self.get_parameter('greeting_enabled').value)
        if not self.greeting:
            enabled = False
        elif not explicit and backend == 'local':
            enabled = False      # 本地节点自己会说，别重复
        self.greeting_enabled = enabled
        self.audio_client = None
        if self.greeting_enabled:
            threading.Thread(target=self._greet_when_ready, daemon=True).start()
        else:
            self.get_logger().info('就绪提示音交给本地模型节点（后端 %s）' % backend)

        self.interrupt_client = None
        if Trigger is not None:
            self.interrupt_client = self.create_client(Trigger, 'tts_interrupt')

        self.page = self._load_page()
        self.get_logger().info(
            'voice_web_node: ASR<%s> reply<%s> tts<%s> http://%s:%d/'
            % (asr_topic, reply_topic, str(self.get_parameter('tts_topic').value),
               self.bind, self.port))

    def _load_page(self):
        paths = []
        try:
            paths.append(os.path.join(get_package_share_directory('magicbox_voice_web'),
                                      'web', 'index.html'))
        except Exception:
            pass
        here = os.path.dirname(os.path.abspath(__file__))
        paths.append(os.path.join(here, 'web', 'index.html'))
        for p in paths:
            if os.path.isfile(p):
                with open(p, 'r', encoding='utf-8') as f:
                    return f.read()
        self.get_logger().warn('未找到 index.html，返回占位页面：%s' % paths)
        return '<h1>magicbox_voice_web</h1><p>index.html not installed</p>'

    # ---------- 扬声器音量 ----------

    def _load_volume(self):
        try:
            with open(self.config_path, encoding='utf-8') as f:
                conf = json.load(f) or {}
            return max(0, min(100, int((conf.get('voice') or {}).get('speaker_volume', 100))))
        except Exception:
            return 100

    def _read_voice_conf(self):
        try:
            with open(self.config_path, encoding='utf-8') as f:
                conf = json.load(f) or {}
            return conf.get('voice') or {}
        except Exception:
            return {}

    # ---------- 声音设置（音色/语速/音调）----------

    def _load_tts(self):
        conf = self._read_voice_conf()
        out = dict(TTS_DEFAULTS)
        if isinstance(conf.get('tts_voice'), str) and conf['tts_voice'].strip():
            out['voice'] = conf['tts_voice'].strip()
        for key in ('speed', 'pitch'):
            try:
                out[key] = max(1, min(100, int(conf.get('tts_' + key) or TTS_DEFAULTS[key])))
            except (TypeError, ValueError):
                pass
        return out

    @staticmethod
    def _tts_line(t):
        return '音色=%s 语速=%d 音调=%d' % (t['voice'], t['speed'], t['pitch'])

    def tts_payload(self):
        t = dict(self.tts)
        t['ok'] = True
        t['engine'] = str(self._read_voice_conf().get('tts_engine') or 'matcha')
        t['voices'] = [{'id': i, 'name': n, 'lang': lang} for i, n, lang in TTS_VOICES]
        return t

    def _publish_tts(self):
        with self._tts_lock:
            t = dict(self.tts)
        # auto_lang 固定关：只有一套音色，不切英文音色
        body = 'voice=%s;speed=%d;pitch=%d;auto_lang=0' % (
            t['voice'], t['speed'], t['pitch'])
        self.tts_cfg_pub.publish(String(data=body))

    def _save_tts(self, t):
        try:
            with open(self.config_path, encoding='utf-8') as f:
                conf = json.load(f) or {}
            voice = conf.setdefault('voice', {})
            voice['tts_voice'] = t['voice']
            voice['tts_speed'] = int(t['speed'])
            voice['tts_pitch'] = int(t['pitch'])
            voice['tts_auto_lang'] = False
            tmp = self.config_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(conf, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.config_path)
        except Exception as exc:     # noqa: BLE001
            self.get_logger().warn('保存声音设置失败：%s' % exc)

    def set_tts(self, patch):
        """只改传进来的字段；返回改完之后的设置。"""
        ids = {v[0] for v in TTS_VOICES}
        with self._tts_lock:
            t = dict(self.tts)
            voice = str(patch.get('voice') or '').strip()
            if voice and voice in ids:
                t['voice'] = voice
            for key in ('speed', 'pitch'):
                if key in patch:
                    try:
                        t[key] = max(1, min(100, int(patch[key])))
                    except (TypeError, ValueError):
                        pass
            changed = t != self.tts
            self.tts = t
        self._publish_tts()
        if changed:
            with self._config_write:
                self._save_tts(t)
            self.get_logger().info('声音设置 -> %s' % self._tts_line(t))
        return t

    # ---------- 断句时间（VAD 的 end_silence_ms）----------

    END_SILENCE_DEFAULT = 250
    END_SILENCE_MIN = 100
    END_SILENCE_MAX = 2000
    END_SILENCE_STEP = 10

    def _load_end_silence(self):
        try:
            ms = int((self._read_voice_conf() or {}).get('end_silence_ms') or 0)
        except (TypeError, ValueError):
            ms = 0
        if ms <= 0:
            ms = self.END_SILENCE_DEFAULT
        return max(self.END_SILENCE_MIN, min(self.END_SILENCE_MAX, ms))

    def vad_payload(self):
        return {'ok': True, 'ms': int(self.end_silence_ms),
                'min': self.END_SILENCE_MIN, 'max': self.END_SILENCE_MAX,
                'step': self.END_SILENCE_STEP}

    def _publish_asr_config(self):
        with self._vad_lock:
            ms = int(self.end_silence_ms)
        # audio_io 那边值没变就直接 return，所以定时重发不会刷日志
        self.asr_cfg_pub.publish(String(data='end_silence_ms=%d' % ms))

    def _save_end_silence(self, ms):
        try:
            with open(self.config_path, encoding='utf-8') as f:
                conf = json.load(f) or {}
            conf.setdefault('voice', {})['end_silence_ms'] = int(ms)
            tmp = self.config_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(conf, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.config_path)
        except Exception as exc:     # noqa: BLE001
            self.get_logger().warn('保存断句时间失败：%s' % exc)

    def set_end_silence(self, value):
        try:
            ms = int(round(float(value)))
        except (TypeError, ValueError):
            ms = int(self.end_silence_ms)
        ms = max(self.END_SILENCE_MIN, min(self.END_SILENCE_MAX, ms))
        with self._vad_lock:
            changed = ms != self.end_silence_ms
            self.end_silence_ms = ms
        self._publish_asr_config()
        if changed:
            with self._config_write:
                self._save_end_silence(ms)
            self.get_logger().info('断句时间 -> %d ms（说完后静默这么久算一句话）' % ms)
        return self.end_silence_ms

    def _on_asr_ready(self, msg):
        self.asr_ready = bool(msg.data)
        self.asr_ready_event.set()
        if self.asr_ready:
            # 兜底：问候要是没播出去（TTS 失败），15 秒后也认为就绪，
            # 免得控制台一直卡在"启动中"
            def _fallback():
                if not self.voice_ready_event.wait(15.0):
                    self.voice_ready = True
                    self.voice_ready_event.set()
            threading.Thread(target=_fallback, daemon=True).start()

    def _on_voice_ready(self, msg):
        self.voice_ready = bool(msg.data)
        self.voice_ready_event.set()

    def _wake_state(self, msg):
        self.wake_required = msg.data

    def set_wake_required(self, value):
        if not isinstance(value, bool):
            return 400, {'error': '开关必须是布尔值'}
        if not self.wake_client or not self.wake_client.wait_for_service(timeout_sec=0.5):
            return 503, {'error': '音频服务尚未就绪'}
        with self._config_write:
            try:
                done = threading.Event()
                future = self.wake_client.call_async(SetBool.Request(data=value))
                future.add_done_callback(lambda _: done.set())
                if not done.wait(2):
                    self.wake_client.remove_pending_request(future)
                    return 504, {'error': '切换超时，请查看当前状态'}
                reply = future.result()
                if not reply.success:
                    return 409, {'error': reply.message or '切换失败'}
            except Exception as exc:
                self.get_logger().error('切换唤醒模式失败: %s' % exc)
                return 503, {'error': '音频服务暂不可用'}
            self.wake_required = value
            result = {'ok': True, 'continuous_wake_mode': value}
            try:
                with open(self.config_path, encoding='utf-8') as f:
                    conf = json.load(f)
                conf.setdefault('voice', {})['continuous_wake_mode'] = value
                tmp = self.config_path + '.wake.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(conf, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.config_path)
            except Exception as exc:
                self.get_logger().error('唤醒配置保存失败: %s' % exc)
                result['warning'] = '当前已生效，但未保存到设备'
            return 200, result

    def interrupt_tts(self):
        """打断当前 TTS。audio_io 还没起来时返回 False，不抛。"""
        if Trigger is None or self.interrupt_client is None:
            return False, 'tts_interrupt 服务不可用'
        if not self.interrupt_client.wait_for_service(timeout_sec=0.4):
            return False, 'audio_io 还没起来'
        try:
            fut = self.interrupt_client.call_async(Trigger.Request())
            # 主线程已经在 spin，这里不能再 spin_until_future_complete（会死锁）
            deadline = time.time() + 1.0
            while not fut.done() and time.time() < deadline:
                time.sleep(0.02)
            if not fut.done():
                return False, '打断超时'
            res = fut.result()
            if res is None:
                return False, '打断失败'
            return bool(res.success), res.message or 'interrupted'
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def _greet_when_ready(self):
        """等 audio_io 的 audio_status 服务（Init 末尾才建），再开口。

        不能一开始就说：audio_io 加载 ASR/TTS 要 20 秒左右，这之前订阅者还不存在。
        """
        if Trigger is None:
            return
        try:
            if self.audio_client is None:
                self.audio_client = self.create_client(Trigger, 'audio_status')
            if not self.audio_client.wait_for_service(timeout_sec=120.0):
                self.get_logger().warn('audio_status 没出现，跳过就绪提示音')
                return
            # 等识别引擎就绪（思必驰后台加载 ~100s）。超时也照说：
            # 引擎因为内存不足没加载时 audio_io 会发 false，这里一样放行。
            if self.asr_ready is None:
                if self.asr_ready_event.wait(timeout=180.0):
                    self.get_logger().info(
                        '识别引擎就绪信号: %s' % ('思必驰' if self.asr_ready else '内置 sense-voice'))
                else:
                    self.get_logger().warn('等识别就绪超时 180s，照样说就绪提示音')
            time.sleep(0.3)          # 让 audio_io 把播放线程、麦克风都串好
            self.tts_pub.publish(String(data=self.greeting))
            for _ in range(2):       # 和 qwen 节点一样连发两次 end
                self.tts_pub.publish(String(data='end'))
            self.get_logger().info('就绪提示音：%s' % self.greeting)
        except Exception as exc:     # noqa: BLE001
            self.get_logger().warn('就绪提示音失败：%s' % exc)

    def _save_volume(self, value):
        # 读-改-写整个 config.json（网页那边也是这么存的）；失败只记日志，不影响播放
        try:
            with open(self.config_path, encoding='utf-8') as f:
                conf = json.load(f) or {}
            conf.setdefault('voice', {})['speaker_volume'] = value
            tmp = self.config_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(conf, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.config_path)
        except Exception as exc:
            self.get_logger().warn('保存音量失败：%s' % exc)

    def _publish_volume(self):
        self.vol_pub.publish(Int32(data=int(self.volume)))

    def set_volume(self, value):
        try:
            value = int(value)
        except (TypeError, ValueError):
            return self.volume
        value = max(0, min(100, value))
        with self._vol_lock:
            changed = value != self.volume
            self.volume = value
        self._publish_volume()
        if changed:
            with self._config_write:
                self._save_volume(value)
            self.get_logger().info('扬声器音量 -> %d%%' % value)
        return self.volume

    # ---------- 订阅回调 ----------

    def _on_asr_cost(self, msg):
        with self.asr_cost_lock:
            self.asr_cost_ms = int(msg.data) if msg.data > 0 else None
            self.asr_cost_ts = time.time()
        self.asr_cost_event.set()

    def _take_asr_cost(self, max_age=2.0):
        """取走当前的识别耗时（太老的不要，避免串到下一轮）。"""
        with self.asr_cost_lock:
            cost = self.asr_cost_ms
            ts = self.asr_cost_ts
            self.asr_cost_ms = None
        if cost and time.time() - ts <= max_age:
            return cost
        return None

    def _fill_asr_cost(self, turn_id):
        """识别耗时和识别结果走两条话题，DDS 不保证先后；晚到就补一次。"""
        deadline = time.time() + 1.0
        while time.time() < deadline:
            self.asr_cost_event.wait(0.02)
            self.asr_cost_event.clear()
            cost = self._take_asr_cost()
            if cost:
                if self.store.set_asr_ms(turn_id, cost):
                    self.get_logger().info('识别耗时(晚到) %d ms -> 第 %d 轮' % (cost, turn_id))
                return

    def _on_llm_perf(self, msg):
        # 格式：n_eval,t_eval_ms,n_p_eval,t_p_eval_ms（本轮增量，引擎自己统计的）
        try:
            n, ms, pn, pms = (msg.data or '').split(',')
            perf = {'n': int(float(n)), 'ms': float(ms),
                    'pn': int(float(pn)), 'pms': float(pms)}
        except Exception:
            return
        self.pending_perf = perf
        self.pending_perf_ts = time.time()
        self.store.set_perf(perf)

    def _on_llm_tokens(self, msg):
        n = int(msg.data)
        self.pending_tokens = n
        self.pending_tokens_ts = time.time()
        if n > 0:
            # end 可能先到一轮（两条话题没有顺序保证）：直接补到最近一轮
            self.store.set_tokens(n)

    def _on_tts_cost(self, msg):
        self.store.set_tts_ms(int(msg.data))

    def _on_asr(self, msg):
        self.llm_t0 = time.time()
        self.llm_first_ms = None
        cost = self._take_asr_cost()
        turn_id = self.store.on_asr(msg.data, asr_ms=cost)
        if cost is None:
            # 耗时还没到（两条话题没有顺序保证）：后台等一会儿补上
            threading.Thread(target=self._fill_asr_cost, args=(turn_id,),
                             daemon=True).start()
        self.get_logger().info('ASR: %s%s' % (msg.data, '' if cost else ' (等耗时)'))

    def _on_reply(self, msg):
        if msg.data == 'end':
            total = None
            if self.llm_t0:
                total = int((time.time() - self.llm_t0) * 1000)
            tokens = None
            if self.pending_tokens and time.time() - self.pending_tokens_ts <= 0.5:
                tokens = self.pending_tokens
            perf = None
            if self.pending_perf and time.time() - self.pending_perf_ts <= 0.5:
                perf = self.pending_perf
            self.pending_tokens = None
            self.pending_perf = None
            self.store.on_reply('end', llm_total_ms=total, tokens=tokens, perf=perf)
            self.llm_t0 = None
            return
        first = None
        if self.llm_t0 is not None and self.llm_first_ms is None:
            self.llm_first_ms = int((time.time() - self.llm_t0) * 1000)
            first = self.llm_first_ms
        self.store.on_reply(msg.data, llm_ms=first)
        self.get_logger().info('LLM: %s' % msg.data)


def make_handler(node):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'magicbox-voice-web/0.1'

        def log_message(self, fmt, *args):  # 静音访问日志，避免刷屏
            return

        def _send(self, code, body, ctype='application/json; charset=utf-8'):
            data = body.encode('utf-8') if isinstance(body, str) else body
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path in ('/', '/index.html'):
                self._send(200, node.page, 'text/html; charset=utf-8')
            elif path == '/api/state':
                snap = node.store.snapshot()
                snap['continuous_wake_mode'] = node.wake_required
                snap['asr_ready'] = node.asr_ready       # 识别引擎加载完了没
                snap['voice_ready'] = node.voice_ready   # 问候播完、麦克风打开=能说话了
                self._send(200, json.dumps(snap, ensure_ascii=False))
            elif path == '/api/volume':
                self._send(200, json.dumps({'ok': True, 'volume': node.volume}))
            elif path == '/api/tts':
                self._send(200, json.dumps(node.tts_payload(), ensure_ascii=False))
            elif path == '/api/asr_config':
                self._send(200, json.dumps(node.vad_payload()))
            elif path == '/healthz':
                self._send(200, 'ok', 'text/plain; charset=utf-8')
            else:
                self._send(404, json.dumps({'error': 'not found'}))

        def do_POST(self):
            path = self.path.split('?', 1)[0]
            if path == '/api/clear':
                node.store.clear()
                self._send(200, json.dumps({'ok': True}))
            elif path == '/api/volume':
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                    body = json.loads(self.rfile.read(length) or '{}') if length else {}
                except Exception:
                    body = {}
                value = node.set_volume(body.get('volume', node.volume))
                self._send(200, json.dumps({'ok': True, 'volume': value}))
            elif path == '/api/tts':
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                    body = json.loads(self.rfile.read(length) or '{}') if length else {}
                except Exception:
                    body = {}
                t = node.set_tts(body if isinstance(body, dict) else {})
                out = node.tts_payload()
                out.update(t)
                self._send(200, json.dumps(out, ensure_ascii=False))
            elif path == '/api/asr_config':
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                    body = json.loads(self.rfile.read(length) or '{}') if length else {}
                except Exception:
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                ms = node.set_end_silence(body.get('ms', node.end_silence_ms))
                out = node.vad_payload()
                out['ms'] = ms
                self._send(200, json.dumps(out, ensure_ascii=False))
            elif path == '/api/wake_mode':
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                    body = json.loads(self.rfile.read(length)) if 0 < length <= 512 else {}
                except ValueError:
                    body = {}
                code, out = node.set_wake_required(body.get('enabled') if isinstance(body, dict) else None)
                self._send(code, json.dumps(out, ensure_ascii=False))
            elif path == '/api/interrupt':
                ok, msg = node.interrupt_tts()
                self._send(200, json.dumps({'ok': ok, 'message': msg}, ensure_ascii=False))
            else:
                self._send(404, json.dumps({'error': 'not found'}))

    return Handler


def main(args=None):
    rclpy.init(args=args)
    node = VoiceWebNode()

    httpd = ThreadingHTTPServer((node.bind, node.port), make_handler(node))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    node.get_logger().info('页面已就绪：http://%s:%d/' % (node.bind, node.port))

    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        # systemctl stop / Ctrl-C：rclpy 的信号处理已经把 context 关掉了，这时
        # 再走正常收尾（destroy_node + 解释器退出）会卡住，controller 于是等满
        # 超时再 SIGKILL（日志里一串 WARNING）。直接 exit，端口由内核回收。
        os._exit(0)


if __name__ == '__main__':
    main()

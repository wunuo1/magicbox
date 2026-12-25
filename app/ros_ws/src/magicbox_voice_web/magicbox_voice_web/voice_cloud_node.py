#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""语音对话的「云端大模型」节点：和 qwen_llm（本地 gguf）二选一。

入口/出口和本地节点完全一样，所以 audio_io（唤醒、ASR、TTS）、voice_web 页面、
按键启停都不需要改：

    订阅 /prompt_text (std_msgs/String)   ASR 一句话
    发布 /tts_text    (std_msgs/String)   回复按句发出，最后发 "end"

中间那段从「板子上跑 llama.cpp」换成「调 OpenAI 兼容接口」。

配置统一读 launch/web/config.json 的 voice 段：
    voice.backend         local / cloud（本节点只在 cloud 时启动）
    voice.cloud           {base_url, api_key, model, timeout, max_tokens}
    voice.system_prompt   人设（本地云端共用）
    voice.history_turns   带几轮上下文

ROS 参数可以覆盖配置里的值（暂时没用到，方便单独调试）。
"""

import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from std_msgs.msg import String

try:
    from std_srvs.srv import Trigger
except Exception:                                   # noqa: BLE001
    Trigger = None

DEFAULT_CONFIG = '/userdata/magicbox/launch/web/config.json'
DEFAULT_SYSTEM = '你是一个中文语音助手，回答要简短、口语化，适合直接朗读；不要用列表、代码或表情符号。'
MAX_CHUNK = 60          # 单句最长字数，太长的句子 TTS 读起来会拖

# 句末标点：遇到就切一句发出去（和本地 qwen 节点一样按句喂 TTS）
_SENT_END = '。！？!?…\n'
_SOFT_END = '，,；;、：:'


def split_sentences(text, max_chunk=MAX_CHUNK):
    """把长回复切成适合朗读的短句。"""
    out = []
    buf = ''
    for ch in (text or ''):
        buf += ch
        if ch in _SENT_END:
            piece = buf.strip()
            if piece:
                out.append(piece)
            buf = ''
        elif len(buf) >= max_chunk and ch in _SOFT_END:
            piece = buf.strip()
            if piece:
                out.append(piece)
            buf = ''
        elif len(buf) >= max_chunk * 2:             # 兜底：实在没标点就硬切
            piece = buf.strip()
            if piece:
                out.append(piece)
            buf = ''
    piece = buf.strip()
    if piece:
        out.append(piece)
    return out or ([text.strip()] if (text or '').strip() else [])


def clean_reply(text):
    """去掉云端回答里不适合念出来的记号：markdown 强调、代码块、列表符号。"""
    text = (text or '').strip()
    text = re.sub(r'```.*?```', '', text, flags=re.S)
    text = text.replace('**', '').replace('__', '').replace('`', '')
    text = re.sub(r'^\s*[-*+]\s+', '', text, flags=re.M)
    text = re.sub(r'^\s*#+\s*', '', text, flags=re.M)
    text = re.sub(r'[ \t]+', ' ', text)
    return text.strip()


class VoiceCloudNode(Node):
    def __init__(self):
        super().__init__('voice_cloud_llm')
        self.declare_parameter('asr_topic', '/prompt_text')
        self.declare_parameter('reply_topic', '/tts_text')
        self.declare_parameter('config_path', DEFAULT_CONFIG)
        self.declare_parameter('base_url', '')
        self.declare_parameter('api_key', '')
        self.declare_parameter('model', '')
        self.declare_parameter('timeout', 60.0)
        self.declare_parameter('max_tokens', 1024)
        self.declare_parameter('history_turns', 3)
        self.declare_parameter('cute_words', '')
        self.declare_parameter('wait_for_audio', True)

        self.config_path = str(self.get_parameter('config_path').value)
        asr_topic = str(self.get_parameter('asr_topic').value)
        reply_topic = str(self.get_parameter('reply_topic').value)

        # 回复是整段一次性按句连发的，队列深一点，别让慢订阅者（页面）丢句
        self.pub = self.create_publisher(String, reply_topic, 100)
        self.create_subscription(String, asr_topic, self._on_prompt, 10)

        self.queue = queue.Queue()
        self.history = []                     # [(问, 答), ...]
        self.audio_client = None
        self.audio_checked = False
        self.started = False

        threading.Thread(target=self._loop, daemon=True).start()

        self.get_logger().info('voice_cloud_llm: ASR<%s> reply<%s> 后端 %s'
                               % (asr_topic, reply_topic, self.model_label()))
        # start.py 用这一行判断语音能力就绪（本地节点是 llama.cpp 的
        # "Chat: interactive mode on"）
        print('[voice-cloud] 云端对话已就绪（%s）' % self.model_label(), flush=True)

    # ---------- 配置 ----------
    def load_config(self):
        data = {}
        try:
            with open(self.config_path, encoding='utf-8') as fp:
                data = json.load(fp) or {}
        except Exception:                          # noqa: BLE001
            data = {}
        voice = data.get('voice') if isinstance(data.get('voice'), dict) else {}
        cloud = voice.get('cloud') if isinstance(voice.get('cloud'), dict) else {}

        def pick(param, key, default=''):
            value = self.get_parameter(param).value
            if value not in ('', None):
                return value
            return cloud.get(key, default)

        cloud = {
            'base_url': str(pick('base_url', 'base_url', '') or '').strip(),
            'api_key': str(pick('api_key', 'api_key', '') or '').strip(),
            'model': str(pick('model', 'model', '') or '').strip(),
            'timeout': float(cloud.get('timeout') or 60),
            'max_tokens': int(cloud.get('max_tokens') or 1024),
        }
        try:
            turns = int(voice.get('history_turns', self.get_parameter('history_turns').value))
        except (TypeError, ValueError):
            turns = 3
        return {
            'backend': voice.get('backend') or 'cloud',
            'cloud': cloud,
            'system_prompt': (voice.get('system_prompt') or '').strip() or DEFAULT_SYSTEM,
            'history_turns': max(0, min(10, turns)),
        }

    def model_label(self):
        cfg = self.load_config()
        return '云端 · ' + (cfg['cloud'].get('model') or '未配置模型')

    # ---------- 回调 ----------
    def _on_prompt(self, msg):
        text = (msg.data or '').strip()
        if text:
            self.queue.put(text)

    def _loop(self):
        while rclpy.ok():
            text = self.queue.get()
            if text is None:
                return
            try:
                if not self.started:
                    # 就绪提示音（"你好，请问有什么可以帮你的吗"）现在由 voice_web_node
                    # 在 audio_io 起来的那一刻说，本地/云端一致；这里只等音频就绪。
                    self._wait_audio()
                    self.started = True
                self._answer(text)
            except Exception as exc:               # noqa: BLE001
                self.get_logger().warn('云端回答失败：%s' % exc)
                print('[voice-cloud] 失败: %s' % exc, flush=True)
                self._say('云端暂时没连上，请稍后再试。')
                self._end()

    def _wait_audio(self):
        """和本地节点一致：先确认 audio_io 的 audio_status 服务在，TTS 才有人接。"""
        if self.audio_checked or not bool(self.get_parameter('wait_for_audio').value):
            return
        self.audio_checked = True
        if Trigger is None:
            return
        if self.audio_client is None:
            self.audio_client = self.create_client(Trigger, 'audio_status')
        if not self.audio_client.wait_for_service(timeout_sec=100.0):
            self.get_logger().warn('audio_status 服务没出现，继续（可能没有音频节点）')

    def _answer(self, question):
        cfg = self.load_config()
        cloud = cfg['cloud']
        if cfg['backend'] != 'cloud':
            self.get_logger().warn('配置已经是本地模式，但云端节点还在跑；'
                                   '重启一次语音功能才会切回本地模型')
        if not cloud['model']:
            raise RuntimeError('云端模型名没填（配置 → 功能配置 → 语音对话）')
        if not cloud['base_url']:
            raise RuntimeError('云端接口地址没填（配置 → 功能配置 → 语音对话）')

        messages = [{'role': 'system', 'content': cfg['system_prompt']}]
        turns = cfg.get('history_turns') or 0
        if turns > 0:
            for q, a in self.history[-turns:]:
                messages.append({'role': 'user', 'content': q})
                messages.append({'role': 'assistant', 'content': a})
        messages.append({'role': 'user', 'content': question})

        print('[voice-cloud] 提问: %s' % question, flush=True)
        t0 = time.time()
        reply, note = self.chat(cloud, messages)
        cost = time.time() - t0
        reply = clean_reply(reply)
        if not reply:
            raise RuntimeError('云端返回空回答')
        print('[voice-cloud] 回答(%.1fs): %s' % (cost, reply), flush=True)
        if note:
            print('[voice-cloud] 注意: %s' % note, flush=True)

        self.history.append((question, reply))
        del self.history[:-20]
        self._say(reply)
        self._end()

    # ---------- 云端接口 ----------
    def _endpoint(self, cloud):
        base = cloud['base_url'].rstrip('/')
        if base.endswith('/chat/completions'):
            return base
        return base + '/chat/completions'

    def _post(self, cloud, messages, max_tokens):
        payload = {'model': cloud['model'], 'messages': messages,
                   'max_tokens': int(max_tokens), 'temperature': 0.3, 'stream': False}
        headers = {'Content-Type': 'application/json', 'User-Agent': 'MagicBox/1.0'}
        if cloud['api_key']:
            headers['Authorization'] = 'Bearer ' + cloud['api_key']
        req = urllib.request.Request(self._endpoint(cloud),
                                     data=json.dumps(payload).encode('utf-8'),
                                     headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=cloud['timeout']) as resp:
                data = json.loads(resp.read().decode('utf-8', 'replace'))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode('utf-8', 'replace')[:200]
            raise RuntimeError('云端返回 HTTP %s：%s' % (exc.code, body))
        except urllib.error.URLError as exc:
            raise RuntimeError('连不上云端接口：%s' % exc.reason)
        except ValueError:
            raise RuntimeError('云端返回的不是 JSON，检查接口地址是不是 /v1 兼容接口')

        choices = data.get('choices') or []
        if not choices:
            raise RuntimeError('云端返回里没有 choices：%s' % str(data)[:200])
        choice = choices[0]
        msg = choice.get('message') or {}
        content = msg.get('content')
        if isinstance(content, list):
            content = ''.join(part.get('text', '') for part in content
                              if isinstance(part, dict))
        return {'content': (content or '').strip(),
                'reasoning': (msg.get('reasoning_content') or '').strip(),
                'finish': choice.get('finish_reason') or ''}

    def chat(self, cloud, messages):
        """调接口；推理型模型会先思考再回答，预算不够就翻倍重试（同视觉问答）。"""
        budget = max(128, int(cloud.get('max_tokens') or 1024))
        best = ''
        note = ''
        for attempt in range(3):
            res = self._post(cloud, messages, budget)
            if res['content']:
                best = res['content']
            cut = res['finish'] == 'length'
            if res['content'] and not cut:
                return res['content'], ''
            if res['content'] and cut:
                note = '回答达到长度上限，可能被截断（配置里把「最大回答长度」调大）'
            if attempt < 2 and (cut or (not res['content'] and res['reasoning'])):
                budget = min(4096, budget * 2)
                continue
            break
        if best:
            return best, note
        raise RuntimeError('云端只返回了思考内容、没有正文（推理型模型？把「最大回答长度」调大）')

    # ---------- 发布 ----------
    def _say(self, text):
        text = clean_reply(text)
        for piece in split_sentences(text):
            self.pub.publish(String(data=piece))
            print('[voice-cloud] TTS: %s' % piece, flush=True)

    def _end(self):
        for _ in range(2):                      # 和本地节点一样连发两次，容错
            self.pub.publish(String(data='end'))


def main(args=None):
    rclpy.init(args=args)
    node = VoiceCloudNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        # 同 voice_web：context 已被信号处理关掉，正常收尾会卡住，直接退
        os._exit(0)
    finally:
        # context 已被信号处理关掉时 destroy_node() 会卡住，只在还活着时收尾
        if rclpy.ok():
            try:
                node.destroy_node()
                rclpy.shutdown()
            except Exception:                    # noqa: BLE001
                pass


if __name__ == '__main__':
    main()

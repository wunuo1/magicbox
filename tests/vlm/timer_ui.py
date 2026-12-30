#!/usr/bin/env python3
"""VLM page elapsed-time UI regression test via headless Firefox + Marionette.

Simulates a browser clock far ahead of the board clock and checks that the
pending bubble still shows a small "已等待 N 秒" value (computed from the
server's monotonic elapsed time), then finishes with a "用时" meta line.

PRECONDITIONS (the script does not start them itself):
  * VLM mode is already running and its page is reachable at
    127.0.0.1:8092 with a real local model and a live camera frame;
  * `firefox` on PATH and Marionette port 28951 free.

The script resets the VLM conversation and sends one real prompt to 8092; it
does not switch controller mode or start/stop any service.  Screenshots,
result JSON, Firefox log and temporary profile are written under
MAGICBOX_TEST_ARTIFACTS (default /userdata/magicbox-tests/vlm); the temporary
profile is removed after Firefox exits.
"""
import base64
import itertools
import json
import os
import pathlib
import re
import signal
import socket
import subprocess as sp
import tempfile
import time
import urllib.request as ur

ROOT = pathlib.Path(__file__).resolve().parents[2]
ARTIFACTS = pathlib.Path(
    os.environ.get('MAGICBOX_TEST_ARTIFACTS', '/userdata/magicbox-tests/vlm')
).expanduser()

ids = itertools.count(1)
sock = None
f = None


def recv():
    n = b''
    while True:
        b = f.read(1)
        if b == b':':
            break
        if not b:
            raise EOFError
        n += b
    return json.loads(f.read(int(n)))


def cmd(name, **params):
    i = next(ids)
    b = json.dumps([0, i, 'WebDriver:' + name, params]).encode()
    sock.sendall(str(len(b)).encode() + b':' + b)
    while True:
        v = recv()
        if v[0] == 1 and v[1] == i:
            break
    if v[2]:
        raise ValueError(name, v[2]['message'][:200])
    return v[3].get('value', v[3]) if isinstance(v[3], dict) else v[3]


def js(expr):
    return cmd('ExecuteScript', script='return ' + expr, args=[], newSandbox=False,
               sandbox='default', line=1, filename='elapsed.js')


def until(test, delay):
    end = time.monotonic() + delay
    last = None
    while time.monotonic() < end:
        try:
            last = test()
            if last:
                return last
        except Exception as exc:  # noqa: BLE001 - keep polling while the page boots
            last = str(exc)
        time.sleep(.2)
    raise RuntimeError('timeout ' + str(last))


def main():
    global sock, f
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    proc = None
    session = False
    with tempfile.TemporaryDirectory(dir=str(ARTIFACTS), prefix='timer-fx-') as tmp:
        pathlib.Path(tmp, 'user.js').write_text(
            'user_pref("marionette.port", 28951);\n'
            'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n')
        log = open(ARTIFACTS / 'timer-fx.log', 'w')
        try:
            proc = sp.Popen(
                ['firefox', '--headless', '--no-remote', '--profile', tmp,
                 '--marionette', 'about:blank'],
                stdout=log, stderr=sp.STDOUT, start_new_session=True)
        finally:
            log.close()
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError('firefox exit ' + str(proc.returncode))
                try:
                    sock = socket.create_connection(('127.0.0.1', 28951), timeout=2)
                    break
                except OSError:
                    time.sleep(.25)
            else:
                raise RuntimeError('Firefox Marionette port 28951 did not open')
            sock.settimeout(35)
            f = sock.makefile('rb')
            recv()
            cmd('NewSession', capabilities={'alwaysMatch': {'pageLoadStrategy': 'normal'}})
            session = True
            cmd('SetWindowRect', width=1280, height=900)
            cmd('Navigate', url='http://127.0.0.1:8092/')
            until(lambda: js(
                "document.readyState==='complete' && document.querySelector('#statusText') "
                "&& document.querySelector('#statusText').textContent==='就绪'"), 45)
            print('original clocks',
                  js('({browser:Date.now(),serverTime:document.querySelector("#model").textContent})'))
            # Simulate a browser in another year while the board clock is in 2000.
            js('Date.now = () => 1798180000000; true')
            print('patched clocks', js('({browser:Date.now()})'))
            ur.urlopen(ur.Request('http://127.0.0.1:8092/reset', data=b'{}',
                                  method='POST'), timeout=5).read()
            until(lambda: not js("!!document.querySelector('.msg.bot')"), 8)
            print('ask', ur.urlopen(ur.Request(
                'http://127.0.0.1:8092/ask',
                data=json.dumps({'q': '请用一句话描述画面。'}).encode(),
                headers={'Content-Type': 'application/json'},
                method='POST'), timeout=5).read().decode())
            t = time.monotonic()
            last = None
            saw_small = False
            shot = False
            samples = []
            while time.monotonic() - t < 95:
                snap = js(
                    "(()=>{const b=document.querySelector('.msg.bot'),"
                    "m=document.querySelector('#msgs .meta');return {"
                    "bot:b?b.textContent:'',cls:b?b.className:'',"
                    "meta:m?m.textContent:'',status:document.querySelector('#statusText').textContent,"
                    "serverTs:window.__x}})()")
                if snap['bot'] != last:
                    last = snap['bot']
                    print('ui', round(time.monotonic() - t, 1),
                          json.dumps(snap, ensure_ascii=False))
                    samples.append({'wall': time.monotonic() - t, **snap})
                match = re.search(r'已等待 (\d+) 秒', snap['bot'])
                if 'pending' in snap['cls'] and match:
                    n = int(match.group(1))
                    if 1 <= n < 120:
                        saw_small = True
                    if not shot and n >= 1:
                        png = cmd('TakeScreenshot')
                        (ARTIFACTS / 'timer-pending.png').write_bytes(base64.b64decode(png))
                        shot = True
                if snap['bot'] and 'pending' not in snap['cls'] and '用时' in snap['meta']:
                    break
                time.sleep(.25)
            done = js(
                "(()=>{const b=document.querySelector('.msg.bot'),"
                "m=document.querySelector('#msgs .meta');return {"
                "bot:b?b.textContent:'',meta:m?m.textContent:'',"
                "status:document.querySelector('#statusText').textContent,now:Date.now()}})()")
            print('done clocks', js('({browser:Date.now()})'))
            print('done', json.dumps(done, ensure_ascii=False))
            print('TIMER_OK', saw_small, 'wall', round(time.monotonic() - t, 2))
            assert saw_small and '用时' in done['meta']
            (ARTIFACTS / 'timer-result.json').write_text(
                json.dumps({'clockUsed': 1798180000000, 'samples': samples,
                            'done': done, 'wallSeconds': time.monotonic() - t},
                           ensure_ascii=False, indent=2),
                encoding='utf-8')
        finally:
            if session:
                try:
                    cmd('DeleteSession')
                except Exception:  # noqa: BLE001 - best-effort browser cleanup
                    pass
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            if proc is not None and proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
            if proc is not None:
                try:
                    proc.wait(timeout=10)
                except sp.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


if __name__ == '__main__':
    main()

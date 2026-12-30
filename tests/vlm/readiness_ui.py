#!/usr/bin/env python3
"""VLM page readiness UI test via headless Firefox + Marionette.

Checks that the VLM page disables input while the model loads, enables it when
ready, disables it again while answering, and recovers afterwards.

PRECONDITIONS (the script does not start them itself):
  * controller at 127.0.0.1:8091 with mode == "idle" and every module idle;
  * real local VLM model and a live camera frame;
  * VLM web service reachable at 127.0.0.1:8092 after the controller switches;
  * `firefox` on PATH, Marionette port 28951 free.

The script runs `POST /api/mode mode=vlm` to start VLM mode and, in its finally
block, switches VLM off again (the controller's same-mode toggle) and waits for
all modules to return to idle.  Do not run it on a controller you cannot switch.
Screenshots, JSON result, Firefox log and temporary profile are written under
MAGICBOX_TEST_ARTIFACTS (default /userdata/magicbox-tests/vlm); the temporary
profile is removed after Firefox exits.
"""
import base64
import itertools
import json
import os
import pathlib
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


def ctl(path='state', data=None):
    return json.load(ur.urlopen('http://127.0.0.1:8091/api/' + path, data, timeout=5))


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
               sandbox='default', line=1, filename='readiness.js')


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


SNAP_JS = """(()=>{const a=document.querySelector('.app'),st=document.querySelector('#status'),q=document.querySelector('#q'),send=document.querySelector('#send'),field=document.querySelector('.field'),chip=document.querySelector('.chip-model'),en=document.querySelector('.chip-en'),cs=getComputedStyle;return {status:document.querySelector('#statusText').textContent,statusClass:st.className,dot:document.querySelector('#dot').style.background,qDisabled:q.disabled,sendDisabled:send.disabled,appClass:a.className,fieldBg:cs(field).backgroundColor,qColor:cs(q).color,sendBg:cs(send).backgroundColor,sendBgImage:cs(send).backgroundImage,modelChip:cs(chip).color,modelChipBg:cs(chip).backgroundColor,enColor:cs(en).color,enHidden:en.hidden,hint:document.querySelector('#hint').textContent,chips:[...document.querySelectorAll('#chips .chip')].map(b=>({text:b.textContent,disabled:b.disabled,color:cs(b).color,bg:cs(b).backgroundColor})),turns:document.querySelector('#turnMeta').textContent}})()"""


def main():
    global sock, f
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    state = ctl()
    assert state['mode'] == 'idle' and all(m['status'] == 'idle' for m in state['modes'])
    proc = None
    session = False
    with tempfile.TemporaryDirectory(dir=str(ARTIFACTS), prefix='readiness-fx-') as tmp:
        pathlib.Path(tmp, 'user.js').write_text(
            'user_pref("marionette.port", 28951);\n'
            'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n')
        log = open(ARTIFACTS / 'readiness-fx.log', 'w')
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
            ur.urlopen(ur.Request('http://127.0.0.1:8091/api/mode',
                                  data=b'mode=vlm'), timeout=5).read()

            def server_ready():
                try:
                    return json.load(ur.urlopen('http://127.0.0.1:8092/state', timeout=2))
                except Exception:  # noqa: BLE001 - the service may still be starting
                    return None

            first = until(server_ready, 25)
            print('server state while loading', json.dumps(first, ensure_ascii=False))
            assert first['ready'] is False and first['model_ready'] is False
            cmd('Navigate', url='http://127.0.0.1:8092/')
            until(lambda: js(
                "document.readyState==='complete' && document.querySelector('#statusText') "
                "&& document.querySelector('#statusText').textContent==='模型加载中…'"), 10)
            loading = js(SNAP_JS)
            print('LOADING', json.dumps(loading, ensure_ascii=False))
            assert loading['qDisabled'] and loading['sendDisabled']
            assert 'not-ready' in loading['appClass'] and 'is-disabled' in loading['appClass'] \
                and 'off' in loading['statusClass']
            assert loading['hint'] == '模型加载中，请稍候…'
            assert loading['fieldBg'] == 'rgb(238, 240, 243)' \
                and loading['qColor'] == 'rgb(154, 163, 175)' \
                and loading['sendBg'] == 'rgb(203, 210, 218)' \
                and loading['sendBgImage'] == 'none'
            assert loading['modelChip'] == 'rgb(139, 148, 158)' \
                and loading['enColor'] == 'rgb(139, 148, 158)'
            assert loading['chips'] and all(
                b['disabled'] and b['color'] == 'rgb(161, 168, 178)'
                and b['bg'] == 'rgb(241, 243, 245)' for b in loading['chips'])
            (ARTIFACTS / 'vlm_loading_disabled.png').write_bytes(
                base64.b64decode(cmd('TakeScreenshot')))
            until(lambda: js(
                "document.querySelector('#statusText').textContent==='就绪'"), 70)
            time.sleep(.6)
            ready = js(SNAP_JS)
            print('READY', json.dumps(ready, ensure_ascii=False))
            assert not ready['qDisabled'] and not ready['sendDisabled'] \
                and 'not-ready' not in ready['appClass'] \
                and 'is-disabled' not in ready['appClass'] \
                and 'off' not in ready['statusClass']
            assert ready['chips'] and all(not b['disabled'] for b in ready['chips']) \
                and ready['modelChip'] != 'rgb(139, 148, 158)'
            print('INPUT', js(
                "(()=>{const el=document.querySelector('#q'); el.focus(); "
                "el.value='只回复两个字：你好'; return [el.value,el.disabled];})()"))
            print('CLICK', js(
                "(()=>{const w=window.wrappedJSObject; "
                "const el=w.document.querySelector('#q'); el.focus(); "
                "el.value='只回复两个字：你好'; "
                "el.dispatchEvent(new w.Event('input',{bubbles:true})); "
                "w.document.querySelector('#send').click(); "
                "return [w.document.querySelector('#q').value,"
                "w.document.querySelector('#send').disabled,"
                "w.document.querySelector('.app').className];})()"))
            time.sleep(1.2)
            print('AFTERCLICK', js(SNAP_JS))
            print('AFTERCLICK_MSG', js("document.querySelector('#msgs').innerText"))
            print('SERVER', json.load(ur.urlopen(
                'http://127.0.0.1:8092/state', timeout=5))['busy'])
            until(lambda: js(
                "document.querySelector('#statusText').textContent==='回答中…'"), 8)
            busy = js(SNAP_JS)
            print('BUSY', json.dumps(busy, ensure_ascii=False))
            assert busy['qDisabled'] and busy['sendDisabled'] \
                and 'is-disabled' in busy['appClass'] \
                and 'not-ready' not in busy['appClass'] \
                and 'off' not in busy['statusClass']
            assert busy['fieldBg'] == 'rgb(238, 240, 243)' \
                and busy['sendBg'] == 'rgb(203, 210, 218)' \
                and busy['chips'] and all(b['disabled'] for b in busy['chips'])
            (ARTIFACTS / 'vlm_busy_disabled.png').write_bytes(
                base64.b64decode(cmd('TakeScreenshot')))
            until(lambda: js(
                "document.querySelector('#statusText').textContent==='就绪'"), 100)
            done = js(SNAP_JS)
            print('DONE', json.dumps(done, ensure_ascii=False))
            assert not done['qDisabled'] and not done['sendDisabled'] \
                and 'not-ready' not in done['appClass'] \
                and 'is-disabled' not in done['appClass'] \
                and done['chips'] and all(not b['disabled'] for b in done['chips'])
            assert 'scaled' not in done['appClass']
            (ARTIFACTS / 'vlm_ready_enabled.png').write_bytes(
                base64.b64decode(cmd('TakeScreenshot')))
            (ARTIFACTS / 'readiness-result.json').write_text(
                json.dumps({'loading': loading, 'ready': ready,
                            'busy': busy, 'done': done},
                           ensure_ascii=False, indent=2),
                encoding='utf-8')
            print('READINESS PASS', flush=True)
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
            # The controller toggles a mode when the same mode is requested again.
            s = ctl()
            if s['mode'] == 'vlm':
                ur.urlopen(ur.Request('http://127.0.0.1:8091/api/mode',
                                      data=b'mode=vlm'), timeout=5).read()
            for _ in range(70):
                s = ctl()
                if s['mode'] == 'idle' and all(m['status'] == 'idle' for m in s['modes']):
                    print('RESTORED idle')
                    break
                time.sleep(.5)
            else:
                print('WARNING NOT IDLE', s['mode'])


if __name__ == '__main__':
    main()

"""Isolated voice-page loading overlay regression using a local mock HTTP server.

SAFE/ISOLATED: only serves the checked-out voice page and mock API responses on
127.0.0.1:18081.  It never calls the controller (:8091) or production voice
service (:8081).  It does start a private headless Firefox and needs port 18081
and Marionette port 28951 to be free; run outside the real mode/browser flows.
"""

import http.server
import json
import threading

from _harness import REPO_ROOT, artifact_dir, firefox_session, until

HTML_PATH = (
    REPO_ROOT
    / "app/ros_ws/src/magicbox_voice_web/magicbox_voice_web/web/index.html"
)
SNAP_JS = """(()=>{const o=document.querySelector('#asrOverlay'),c=o.querySelector('.asr-overlay-card'),s=o.querySelector('.asr-spinner'),t=document.querySelector('#asrOverlayTitle'),r=c.getBoundingClientRect();return {hidden:o.hidden,ariaHidden:o.getAttribute('aria-hidden'),title:t.textContent,sub:document.querySelector('#asrOverlaySub').textContent,bodyClass:document.body.className,rect:{x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)},cx:Math.round(r.x+r.width/2),vw:innerWidth,vh:innerHeight,titleFont:getComputedStyle(t).fontSize,titleColor:getComputedStyle(t).color,cardBg:getComputedStyle(c).backgroundColor,cardBorder:getComputedStyle(c).borderTopColor,spinnerDisplay:getComputedStyle(s).display,spinnerAnimation:getComputedStyle(s).animationName,asrStatus:document.querySelector('#asrStatus').textContent}})()"""


class MockState:
    def __init__(self):
        self.mock = {
            "asr_ready": False,
            "voice_ready": False,
            "version": 1,
            "turns": [],
            "open": False,
            "kws_hits": [],
            "continuous_wake_mode": True,
        }
        self.fail = False


STATE = MockState()


class MockHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def out(self, code, obj, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            return self.out(200, HTML_PATH.read_bytes(), "text/html")
        if self.path.startswith("/api/state"):
            if STATE.fail:
                return self.out(503, {"error": "mock down"})
            return self.out(200, STATE.mock)
        if self.path.startswith("/api/volume"):
            return self.out(200, {"volume": 7})
        if self.path.startswith("/api/tts"):
            return self.out(
                200,
                {
                    "voice": "x3_lingfeichen_assist",
                    "speed": 82,
                    "pitch": 80,
                    "engine": "speech_agent",
                    "voices": [{"id": "x3_lingfeichen_assist", "name": "凌飞尘（助手）"}],
                },
            )
        if self.path.startswith("/api/asr_config"):
            return self.out(200, {"ms": 890, "min": 100, "max": 2000, "step": 10})
        return self.out(200, {})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return self.out(200, {"ok": True})


def main() -> None:
    # Read now rather than at import time so a missing checkout fails clearly.
    if not HTML_PATH.is_file():
        raise FileNotFoundError(HTML_PATH)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 18081), MockHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with firefox_session("voice_overlay_mock_firefox.log", width=1280, height=820) as client:
            def js(expr):
                return client.execute(expr, filename="overlay.js")

            client.command("Navigate", url="http://127.0.0.1:18081/")
            until(
                lambda: js(
                    "document.readyState==='complete' && "
                    "!document.querySelector('#asrOverlay').hidden"
                ),
                8,
            )
            loading = js(SNAP_JS)
            print("LOADING", json.dumps(loading, ensure_ascii=False))
            assert (
                loading["title"] == "语音识别模型加载中"
                and not loading["hidden"]
                and loading["ariaHidden"] == "false"
            )
            assert (
                loading["rect"]["w"] >= 560
                and loading["titleFont"] == "36px"
                and loading["spinnerDisplay"] != "none"
                and loading["spinnerAnimation"] == "asrSpin"
            )
            assert (
                abs(loading["cx"] - loading["vw"] / 2) <= 2
                and loading["rect"]["h"] >= 250
                and "语音模型加载中" in loading["asrStatus"]
            )
            assert (
                "asr-loading" in loading["bodyClass"]
                and loading["cardBg"] == "rgb(255, 253, 251)"
                and loading["cardBorder"] == "rgb(253, 186, 116)"
            )
            client.screenshot("voice_loading_overlay.png")

            STATE.mock.update(asr_ready=True, voice_ready=True, version=2)
            until(lambda: js("document.querySelector('#asrOverlay').hidden"), 5)
            ready = js(SNAP_JS)
            print("READY", json.dumps(ready, ensure_ascii=False))
            assert (
                ready["hidden"]
                and ready["ariaHidden"] == "true"
                and "asr-loading" not in ready["bodyClass"]
                and ready["asrStatus"] == "语音识别已就绪"
            )
            client.screenshot("voice_ready.png")

            STATE.fail = True
            until(
                lambda: js(
                    "!document.querySelector('#asrOverlay').hidden && "
                    "document.querySelector('#asrOverlayTitle').textContent"
                    "==='语音识别服务连接中'"
                ),
                5,
            )
            down = js(SNAP_JS)
            print("DISCONNECTED", json.dumps(down, ensure_ascii=False))
            assert "重新连接" in down["sub"] and "asr-loading" in down["bodyClass"]

            STATE.fail = False
            STATE.mock.update(asr_ready=False, voice_ready=False, version=3)
            until(
                lambda: js(
                    "document.querySelector('#asrOverlayTitle').textContent"
                    "==='语音识别模型加载中'"
                ),
                5,
            )
            print("VOICE OVERLAY PASS")
            (artifact_dir() / "voice_overlay_mock_result.json").write_text(
                json.dumps(
                    {"loading": loading, "ready": ready, "disconnected": down},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()

"""Live voice-page ASR loading overlay regression.

REAL MODE: requires explicit user authorisation and an exclusive, fully idle
board.  This script starts voice mode on :8091, opens the real voice page on
:8081 and waits for real ASR/voice readiness.  In finally it toggles the same
mode off if it still owns it and waits up to 35 seconds for all modes to be idle.
"""

import json
import time

from _harness import artifact_dir, firefox_session, http_post, json_get, until

CONTROL = "http://127.0.0.1:8091"
VOICE = "http://127.0.0.1:8081"
SNAP_JS = """(()=>{const o=document.querySelector('#asrOverlay'),c=o.querySelector('.asr-overlay-card'),s=o.querySelector('.asr-spinner'),t=document.querySelector('#asrOverlayTitle'),r=c.getBoundingClientRect();return {hidden:o.hidden,title:t.textContent,sub:document.querySelector('#asrOverlaySub').textContent,bodyClass:document.body.className,rect:{x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)},cx:Math.round(r.x+r.width/2),vw:innerWidth,titleFont:getComputedStyle(t).fontSize,cardBg:getComputedStyle(c).backgroundColor,cardBorder:getComputedStyle(c).borderTopColor,spinnerDisplay:getComputedStyle(s).display,spinnerAnimation:getComputedStyle(s).animationName,asrStatus:document.querySelector('#asrStatus').textContent,connection:document.querySelector('#status').textContent}})()"""


def control_state():
    return json_get(CONTROL + "/api/state", timeout=4)


def page_state():
    return json_get(VOICE + "/api/state", timeout=3)


def set_mode(name: str) -> bytes:
    return http_post(CONTROL + "/api/mode", f"mode={name}")


def main() -> None:
    initial = control_state()
    assert initial["mode"] == "idle" and all(
        mode["status"] == "idle" for mode in initial["modes"]
    )
    own_voice = False
    try:
        with firefox_session("voice_loading_live_firefox.log", width=1280, height=820) as client:
            def js(expr):
                return client.execute(expr, filename="voice-live.js")

            own_voice = True
            set_mode("voice")

            def not_asr_ready():
                value = page_state().get("asr_ready")
                return value is False or value is None

            until(not_asr_ready, 15)
            client.command("Navigate", url=VOICE + "/")
            until(
                lambda: js(
                    "document.readyState==='complete' && "
                    "!document.querySelector('#asrOverlay').hidden && "
                    "document.querySelector('#asrOverlayTitle').textContent"
                    "==='语音识别模型加载中'"
                ),
                12,
            )
            loading = js(SNAP_JS)
            st = page_state()
            print("LOADING state", {k: st.get(k) for k in ("asr_ready", "voice_ready", "version")})
            print("LOADING UI", json.dumps(loading, ensure_ascii=False))
            assert (
                loading["title"] == "语音识别模型加载中"
                and not loading["hidden"]
                and "asr-loading" in loading["bodyClass"]
                and abs(loading["cx"] - loading["vw"] / 2) <= 2
                and loading["rect"]["w"] >= 560
                and loading["titleFont"] == "36px"
                and loading["spinnerAnimation"] == "asrSpin"
                and loading["cardBorder"] == "rgb(253, 186, 116)"
            )
            client.screenshot("voice_live_loading.png")

            print("waiting for real ASR ready...")
            started = time.monotonic()
            until(lambda: page_state().get("asr_ready") is True, 115)
            print(
                "ASR ready after",
                round(time.monotonic() - started, 1),
                "seconds from overlay check",
            )
            until(lambda: js("document.querySelector('#asrOverlay').hidden"), 8)
            ready = js(SNAP_JS)
            print("READY UI", json.dumps(ready, ensure_ascii=False))
            assert (
                ready["hidden"]
                and "asr-loading" not in ready["bodyClass"]
                and ready["asrStatus"] == "语音识别已就绪"
            )
            client.screenshot("voice_live_ready.png")

            print("waiting for greeting/voice_ready...")
            until(lambda: page_state().get("voice_ready") is True, 50)
            st = page_state()
            final_state = {k: st.get(k) for k in ("asr_ready", "voice_ready", "version")}
            print("FINAL state", final_state)
            assert st["asr_ready"] and st["voice_ready"]
            print("VOICE LIVE OVERLAY PASS")
            (artifact_dir() / "voice_live_result.json").write_text(
                json.dumps(
                    {"loading": loading, "ready": ready, "finalState": final_state},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
    finally:
        if own_voice:
            try:
                state = control_state()
                if state["mode"] == "voice":
                    set_mode("voice")
                for _ in range(70):
                    state = control_state()
                    if state["mode"] == "idle" and all(
                        mode["status"] == "idle" for mode in state["modes"]
                    ):
                        print("RESTORED idle")
                        break
                    time.sleep(0.5)
                else:
                    print("WARNING NOT IDLE", state["mode"])
            except Exception as exc:
                print("WARNING voice restore failed:", repr(exc))


if __name__ == "__main__":
    main()

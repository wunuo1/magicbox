"""Resource monitor off-page history and cross-clock regression.

Read-only against the running control dashboard (:8090).  Does not start or
stop any mode or service.  The dashboard must already have at least 68 one-minute
history points (the script waits up to 60 seconds for them).  Uses a private
headless Firefox on fixed Marionette port 28951.
"""

import json
import time

from _harness import artifact_dir, firefox_session, json_get, until

HISTORY = "http://127.0.0.1:8090/api/stats/history?limit=90"
APP = "http://127.0.0.1:8090"
SNAP_JS = """(()=>{const out={};for(const k of ['cpu','bpu','mem']){const raw=document.querySelector('#mon-'+k+'-line').getAttribute('points').trim();const pts=raw?raw.split(' ').map(x=>x.split(',').map(Number)):[];const xs=pts.map(p=>p[0]);let gap=0;for(let i=1;i<xs.length;i++)gap=Math.max(gap,xs[i]-xs[i-1]);out[k]={n:pts.length,minX:pts.length?Math.min(...xs):null,maxX:pts.length?Math.max(...xs):null,maxGap:gap};}return {lines:out,badge:document.querySelector('#mon-badge').textContent,cpu:document.querySelector('#mon-cpu').textContent,bpu:document.querySelector('#mon-bpu').textContent,mem:document.querySelector('#mon-mem').textContent,now:Date.now(),perf:performance.now(),pane:document.querySelector('.tab-pane.active-pane').id}})()"""


def hist():
    return json_get(HISTORY, timeout=5)


def main() -> None:
    # Wait for a full 1-minute backend history (68 samples).
    until(lambda: len(hist()["points"]) >= 68, 60)
    before = hist()
    print(
        "HISTORY before",
        len(before["points"]),
        "span",
        before["span"],
        "first age",
        before["points"][0]["age"],
        "last age",
        before["points"][-1]["age"],
    )
    with firefox_session("monitor_history_firefox.log", width=1280, height=900) as client:
        def js(expr):
            return client.execute(expr, filename="monitor.js")

        client.command("Navigate", url=APP + "/")
        until(
            lambda: js(
                "document.readyState==='complete' && "
                "document.querySelectorAll('.tab-button').length===6"
            ),
            15,
        )
        # Simulate a browser in 2026 while the board's wall clock is in 2000.
        js("Date.now = () => 1798180000000; true")
        js("document.querySelector('[data-tab=monitor]').click(); true")
        until(
            lambda: js(
                "document.querySelector('.tab-pane.active-pane').id==='tab-monitor' && "
                "document.querySelector('#mon-cpu-line').getAttribute('points').length>0"
            ),
            10,
        )
        time.sleep(1.5)
        first = js(SNAP_JS)
        print("INITIAL", json.dumps(first, ensure_ascii=False))
        assert first["now"] == 1798180000000
        for key in ("cpu", "bpu", "mem"):
            line = first["lines"][key]
            assert (
                line["n"] >= 55
                and line["minX"] < 5
                and line["maxX"] > 95
                and line["maxGap"] < 5
            ), (key, line)
        client.screenshot("monitor_initial.png")

        js("document.querySelector('[data-tab=control]').click(); true")
        until(
            lambda: js("document.querySelector('.tab-pane.active-pane').id==='tab-control'"),
            5,
        )
        away = time.monotonic()
        time.sleep(12)
        away = time.monotonic() - away
        mid = hist()
        print(
            "AWAY seconds",
            round(away, 1),
            "history count",
            len(mid["points"]),
            "ages",
            round(mid["points"][0]["age"], 1),
            round(mid["points"][-1]["age"], 1),
        )
        assert mid["points"][-1]["age"] < 3 and mid["points"][0]["age"] > 50

        js("document.querySelector('[data-tab=monitor]').click(); true")
        until(
            lambda: js("document.querySelector('.tab-pane.active-pane').id==='tab-monitor'"),
            5,
        )
        time.sleep(1.6)
        second = js(SNAP_JS)
        print("RETURN", json.dumps(second, ensure_ascii=False))
        for key in ("cpu", "bpu", "mem"):
            line = second["lines"][key]
            assert (
                line["n"] >= 55
                and line["minX"] < 5
                and line["maxX"] > 95
                and line["maxGap"] < 5
            ), (key, line)
        assert second["badge"] == "近 1 分钟 · 后台持续记录（切走也不中断）"
        client.screenshot("monitor_after_return.png")
        (artifact_dir() / "monitor_history_result.json").write_text(
            json.dumps(
                {
                    "historyBefore": {
                        "count": len(before["points"]),
                        "span": before["span"],
                        "oldestAge": before["points"][0]["age"],
                    },
                    "initial": first,
                    "awaySeconds": away,
                    "historyAfterAway": {
                        "count": len(mid["points"]),
                        "span": mid["span"],
                        "oldestAge": mid["points"][0]["age"],
                        "newestAge": mid["points"][-1]["age"],
                    },
                    "returned": second,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("MONITOR PASS")


if __name__ == "__main__":
    main()

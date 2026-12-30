"""Control-console and four-game Firefox regression.

REAL MODES: requires explicit authorisation, exclusivity and all modes idle.
It opens the real control console (:8090) at desktop and narrow widths, checks
all six tabs and their data, then starts VLM (:8092) and game (:8088) modes in
turn, including all four games, and toggles each back off.  A finally block also
stops a mode started by this run if it is still active.  Uses headless Firefox.
"""

import time

from _harness import firefox_session, http_post, json_get, until

CONTROL = "http://127.0.0.1:8091"
CONSOLE = "http://127.0.0.1:8090"


def state():
    return json_get(CONTROL + "/api/state", timeout=5)


def set_mode(name: str) -> bytes:
    return http_post(CONTROL + "/api/mode", f"mode={name}")


def ready(name: str) -> bool:
    return any(
        mode["name"] == name and mode["status"] == "ready"
        for mode in state()["modes"]
    )


def is_idle() -> bool:
    return all(mode["status"] == "idle" for mode in state()["modes"])


def open_tab(client, name: str, js) -> None:
    js('document.querySelector(\'[data-tab="' + name + '"]\').click()')
    until(
        lambda: js('document.querySelector(".tab-pane.active-pane").id') == "tab-" + name,
        15,
    )


def main() -> None:
    assert is_idle()
    with firefox_session("console_browser_firefox.log", width=1280, height=860) as client:
        def js(expr):
            return client.execute(expr, filename="probe.js", new_sandbox=True)

        own = None
        try:
            for width, height in ((1280, 860), (390, 844)):
                client.command("SetWindowRect", width=width, height=height)
                client.command("Navigate", url=CONSOLE + "/")
                until(lambda: js('document.querySelectorAll("#grid > *").length') == 6, 15)
                print(
                    "grid",
                    js('[innerWidth,document.querySelectorAll("#grid > *").length]'),
                )
                for name in ("view", "monitor", "logs", "config", "notes", "control"):
                    open_tab(client, name, js)
                    time.sleep(0.6)
                    print(name, js("[document.documentElement.scrollWidth,innerWidth]"))
                    if name == "config":
                        until(lambda: js('document.querySelector("#vlm-cloud-model").value.length>0'), 15)
                        assert js(
                            '!document.querySelector("#vlm-cloud-key").value && '
                            '!document.querySelector("#voice-cloud-key").value'
                        )
                        print("config loaded")
                    if name == "logs":
                        js('document.querySelector("#log-refresh").click()')
                        until(lambda: js('document.querySelector("#tab-logs").innerText.length>180'), 15)

            client.command("SetWindowRect", width=1280, height=860)
            for own, port in (("vlm", 8092), ("game", 8088)):
                assert is_idle()
                set_mode(own)
                until(lambda: ready(own), 65)
                open_tab(client, "view", js)
                until(lambda: str(port) in js('document.querySelector("#view-frame").src'), 15)
                js('document.querySelector("#view-reload").click()')
                print("iframe reload", own)
                client.command("Navigate", url=f"http://127.0.0.1:{port}/")
                print("page", js("document.title"))
                if own == "game":
                    for game in ("flappy", "racing", "space_lanes", "fruit_ninja"):
                        js('document.querySelector(\'a[href="' + game + '.html"]\').click()')
                        until(lambda: js('!!document.querySelector("canvas")'), 15)
                        time.sleep(0.6)
                        print(
                            game,
                            js(
                                '[location.pathname,'
                                'document.querySelector("canvas").width,'
                                'document.querySelector("canvas").getBoundingClientRect().width]'
                            ),
                        )
                        client.command("Back")
                        until(lambda: js('document.querySelectorAll("a[href$=html]").length') >= 4, 15)
                        print("returned", game)
                client.command("Navigate", url=CONSOLE + "/")
                set_mode(own)
                until(is_idle, 35)
                own = None
            print("BROWSER PASS")
        finally:
            if own is not None:
                try:
                    current = state()
                    if current["mode"] == own:
                        set_mode(own)
                        until(is_idle, 35)
                except Exception as exc:
                    print("WARNING console restore failed:", repr(exc))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F07 (automatable part): model list/availability, download progress, duplicate
download, interrupted retry, disk-full failure, select/delete, legacy migration.

Uses temp MODEL_ROOT and a local mock file HTTP server; no real network/model.
Actual VLM process load is not tested here (requires device/BPU model).
"""

import builtins
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

OUT = []
VERSION = "e698061"
MID = "internvl3-1b"
FAKE = "fake-f07-model"


def rec(branch, expected, observed, passed, evidence, recovery="仅临时目录/进程内桩，无需恢复"):
    OUT.append({
        "id": "F07/" + branch,
        "version": VERSION,
        "input": branch,
        "expected": expected,
        "observed": observed,
        "result": "通过" if passed is True else ("失败" if passed is False else str(passed)),
        "evidence": evidence,
        "recovery": recovery,
    })


class FileHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        srv = self.server
        with srv.lock:
            srv.requests.append({"path": self.path,
                                 "range": self.headers.get("Range")})
        size = srv.size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        try:
            if srv.mode == "cut":
                self.wfile.write(b"z" * 10000)
                self.wfile.flush()
                self.close_connection = True
                return
            sent = 0
            while sent < size:
                n = min(4096, size - sent)
                self.wfile.write(b"z" * n)
                self.wfile.flush()
                sent += n
                if srv.mode == "slow":
                    time.sleep(0.05)
        except Exception:  # noqa: BLE001
            self.close_connection = True


def main():
    mock = lib.MockCloud()
    work, mbconfig, vlmm, webapp = lib.prepare_web("f07", {
        "controller": {"api_port": lib.free_port()},
        "vlm": {"backend": "local", "model": MID}})
    cfg_path = mbconfig.PATH
    cfg = mbconfig.load()
    original_ion = vlmm.ion_total_mb
    assert cfg["vlm"]["model"] == MID
    httpd, port = lib.start_app_server(webapp)

    fs = ThreadingHTTPServer(("127.0.0.1", 0), FileHandler)
    fs.lock = threading.Lock()
    fs.requests = []
    fs.size = 65536
    fs.mode = "full"
    fs_thread = threading.Thread(target=fs.serve_forever, daemon=True)
    fs_thread.start()
    vlmm.MIRROR = "http://127.0.0.1:%d" % fs.server_address[1]

    def clear_dl(mid):
        with webapp._VLM_LOCK:
            webapp._VLM_DL.pop(mid, None)

    def wait_state(mid, timeout=25):
        samples = []
        deadline = time.time() + timeout
        entry = None
        prog = {}
        while time.time() < deadline:
            st = webapp.vlm_state()
            entry = next(m for m in st["models"] if m["id"] == mid)
            prog = entry["progress"] or {}
            samples.append({"state": prog.get("state"),
                            "done": prog.get("done"), "total": prog.get("total")})
            if prog.get("state") in ("done", "failed"):
                return entry, samples
            time.sleep(0.02)
        return entry, samples

    def find_model(mid):
        st = webapp.vlm_state()
        return next(m for m in st["models"] if m["id"] == mid)

    try:
        # ---------- list + availability ----------
        vlmm.ion_total_mb = lambda: 320
        st320 = webapp.vlm_state()
        m320 = st320["models"][0]
        vlmm.ion_total_mb = lambda: 1024
        st1024 = webapp.vlm_state()
        m1024 = st1024["models"][0]
        rec("模型清单与ION可用性判断", "ION 320MB 时不可用并给出原因；1024MB 时可用；默认选中 InternVL3-1B",
            {"ion320": {"available": m320["available"], "reason": m320["reason"],
                        "selected": m320["selected"]},
             "ion1024": {"available": m1024["available"], "reason": m1024["reason"],
                         "selected": m1024["selected"], "dir": st1024["dir"]}},
            m320["available"] is False and "320" in (m320["reason"] or "") and
            m1024["available"] is True and m320["selected"] is True and
            m1024["id"] == MID,
            "results/f07_models.json")

        # ---------- download progress / duplicate / delete during download ----------
        clear_dl(MID)
        fs.mode = "slow"
        code, b = webapp.vlm_download(MID)
        code_dup, b_dup = webapp.vlm_download(MID)
        code_del, b_del = webapp.vlm_delete(MID)
        entry, samples = wait_state(MID)
        progress_seen = [s for s in samples
                         if s["state"] == "downloading" and s["done"]]
        rec("下载进度/重复下载/下载中删除", "开始下载成功；下载中再次提交 409；下载中删除 400；"
            "进度递进；完成后 installed 且文件落盘",
            {"start": [code, b], "duplicate": [code_dup, b_dup],
             "delete_during": [code_del, b_del],
             "samples_with_progress": progress_seen[:4],
             "final_progress": entry["progress"],
             "installed": entry["installed"], "bytes": entry["bytes"]},
            code == 200 and code_dup == 409 and code_del == 400 and
            len(progress_seen) >= 1 and entry["progress"].get("state") == "done" and
            entry["progress"].get("done") == 2 * fs.size and entry["installed"] is True and
            entry["bytes"] == 2 * fs.size,
            "results/f07_models.json")

        # ---------- re-download after completion ----------
        fs.mode = "full"
        code2, b2 = webapp.vlm_download(MID)
        entry2, _ = wait_state(MID)
        rec("完成后再次下载", "记录完成后重复下载的行为（允许重下且最终一致）",
            {"http": code2, "body": b2, "final_state": entry2["progress"].get("state"),
             "installed": entry2["installed"]},
            code2 == 200 and entry2["progress"].get("state") == "done" and
            entry2["installed"] is True,
            "results/f07_models.json")

        # ---------- select / delete guards ----------
        c_sel_unknown, b_sel_unknown = webapp.vlm_select("no-such-model")
        c_del_selected, b_del_selected = webapp.vlm_delete(MID)
        c_select, b_select = webapp.vlm_select(MID)
        rec("选择/删除保护", "未知模型选择 400；删除当前选中模型 400；已安装模型可选择",
            {"select_unknown": [c_sel_unknown, b_sel_unknown],
             "delete_selected": [c_del_selected, b_del_selected],
             "select_ok": [c_select, b_select]},
            c_sel_unknown == 400 and c_del_selected == 400 and c_select == 200 and
            mbconfig.load()["vlm"]["model"] == MID,
            "results/f07_models.json")

        # add fake installed second model to test switching and deleting old
        fake = {"id": FAKE, "name": "Fake F07", "params": "0", "model_type": 0,
                "repo": "fake/repo", "vit": "vit.bin", "gguf": "model.gguf",
                "size_mb": 1, "needs_ion_mb": 0, "desc": "test only"}
        vlmm.MODELS.append(fake)
        vlmm._BY_ID[FAKE] = fake
        for _url, dest in vlmm.files_of(fake):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as fp:
                fp.write(b"fake")
        c1, b1 = webapp.vlm_select(FAKE)
        c2, b2 = webapp.vlm_delete(MID)
        orig_dir_gone = not os.path.isdir(vlmm.model_dir(vlmm.get(MID)))
        c3, b3 = webapp.vlm_delete(FAKE)
        rec("切换模型后删除旧模型/当前模型保护", "切换到伪安装模型后删除旧模型成功；"
            "当前选中模型仍不可删",
            {"select_fake": [c1, b1], "delete_old": [c2, b2],
             "old_dir_gone": orig_dir_gone, "delete_selected_fake": [c3, b3],
             "selected": mbconfig.load()["vlm"]["model"]},
            c1 == 200 and c2 == 200 and b2.get("removed") is True and orig_dir_gone and
            c3 == 400 and mbconfig.load()["vlm"]["model"] == FAKE,
            "results/f07_models.json")

        # re-download origin, delete blocked mid-flight, then switch back and delete fake
        clear_dl(MID)
        fs.mode = "slow"
        webapp.vlm_download(MID)
        c_block, b_block = webapp.vlm_delete(MID)
        entry_b, _ = wait_state(MID)
        webapp.vlm_select(MID)
        c_del_fake, b_del_fake = webapp.vlm_delete(FAKE)
        rec("下载中被删除保护与删回", "未选中但下载中的模型删除 400；下载完成后可选中并删除伪模型",
            {"delete_during": [c_block, b_block],
             "download_state": entry_b["progress"].get("state"),
             "delete_fake": [c_del_fake, b_del_fake],
             "selected": mbconfig.load()["vlm"]["model"]},
            c_block == 400 and entry_b["progress"].get("state") == "done" and
            c_del_fake == 200 and mbconfig.load()["vlm"]["model"] == MID,
            "results/f07_models.json")

        # ---------- interrupted download + retry (no Range) ----------
        vlmm.remove(vlmm.get(MID))
        clear_dl(MID)
        with fs.lock:
            fs.requests.clear()
        fs.mode = "cut"
        code_int, b_int = webapp.vlm_download(MID)
        entry_fail, _ = wait_state(MID)
        part_files = [p for p in vlmm.local_paths(vlmm.get(MID))
                      if os.path.exists(p + ".part")]
        installed_after_cut = vlmm.installed(vlmm.get(MID))
        c_sel_after_cut, b_sel_after_cut = webapp.vlm_select(MID)
        fs.mode = "full"
        with fs.lock:
            fs.requests.clear()
        code_retry, b_retry = webapp.vlm_download(MID)
        entry_ok, _ = wait_state(MID)
        ranges = [r["range"] for r in fs.requests]
        rec("中途断流/失败残留/重试", "断流应判失败（failed、保留 .part、不可选），重试从头成功",
            {"start": [code_int, b_int], "after_cut": entry_fail["progress"],
             "installed_after_cut": installed_after_cut, "part_count": len(part_files),
             "select_after_cut": [c_sel_after_cut, b_sel_after_cut],
             "retry": [code_retry, b_retry], "retry_ranges": ranges,
             "retry_state": entry_ok["progress"].get("state"),
             "installed": entry_ok["installed"]},
            code_int == 200 and entry_fail["progress"].get("state") == "failed" and
            len(part_files) == 1 and installed_after_cut is False and
            c_sel_after_cut == 400 and code_retry == 200 and
            entry_ok["progress"].get("state") == "done" and
            entry_ok["installed"] is True and all(r is None for r in ranges) and
            bool(fs.requests),
            "results/f07_models.json")

        # ---------- disk full during write ----------
        vlmm.remove(vlmm.get(MID))
        clear_dl(MID)
        fs.mode = "full"
        real_open = builtins.open

        class DiskFullFile:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def write(self, data):
                raise OSError(28, "No space left on device")

        def fake_open(path, mode="r", *a, **kw):
            f = real_open(path, mode, *a, **kw)
            if str(path).endswith(".part") and "w" in mode:
                return DiskFullFile(f)
            return f

        builtins.open = fake_open
        try:
            code_ns, b_ns = webapp.vlm_download(MID)
            entry_ns, _ = wait_state(MID)
            ns_part = [p for p in vlmm.local_paths(vlmm.get(MID))
                       if os.path.exists(p + ".part")]
            ns_installed = vlmm.installed(vlmm.get(MID))
        finally:
            builtins.open = real_open
        fs.mode = "full"
        clear_dl(MID)
        code_after, b_after = webapp.vlm_download(MID)
        entry_after, _ = wait_state(MID)
        rec("磁盘空间不足(ENOSPC)", "写入失败进入 failed 并保留 .part；恢复空间后重试成功",
            {"start": [code_ns, b_ns], "failed": entry_ns["progress"],
             "part_count": len(ns_part), "installed": ns_installed,
             "retry_after": [code_after, b_after],
             "retry_state": entry_after["progress"].get("state"),
             "retry_installed": entry_after["installed"]},
            code_ns == 200 and entry_ns["progress"].get("state") == "failed" and
            "space" in (entry_ns["progress"].get("error") or "").lower() and
            len(ns_part) == 1 and ns_installed is False and
            entry_after["progress"].get("state") == "done" and
            entry_after["installed"] is True,
            "results/f07_models.json")

        # ---------- legacy migration ----------
        vlmm.remove(vlmm.get(MID))
        clear_dl(MID)
        legacy_root = vlmm.MODEL_ROOT
        for _url, dest in vlmm.files_of(vlmm.get(MID)):
            legacy = os.path.join(legacy_root, os.path.basename(dest))
            with open(legacy, "wb") as fp:
                fp.write(b"legacy")
        before = sorted(os.listdir(legacy_root))
        moved1 = vlmm.migrate_legacy()
        moved2 = vlmm.migrate_legacy()
        after = sorted(os.listdir(legacy_root))
        legacy_files_gone = all(
            not os.path.exists(os.path.join(legacy_root, os.path.basename(p)))
            for p in vlmm.local_paths(vlmm.get(MID)))
        rec("旧版根目录文件迁移", "根目录旧文件移入 <id>/，第二次迁移无操作，迁移后视为已安装",
            {"before": before, "after": after, "moved1": moved1, "moved2": moved2,
             "legacy_removed": legacy_files_gone,
             "installed": vlmm.installed(vlmm.get(MID))},
            moved1 is True and moved2 is False and legacy_files_gone and
            vlmm.installed(vlmm.get(MID)) is True,
            "results/f07_models.json")

        # legacy selected id: launch resolution vs state display
        conf = mbconfig.load()
        conf["vlm"]["model"] = "smolvlm2-500m"
        mbconfig.save(conf)
        st_legacy = webapp.vlm_state()
        resolved = vlmm.get("smolvlm2-500m")
        resolved_files = [os.path.basename(p) for p in vlmm.local_paths(resolved)]
        rec("已下线模型旧id回退", "旧 id 在状态/启动解析中落到 internvl3-1b（记录状态页选中显示）",
            {"configured": "smolvlm2-500m", "state_selected": st_legacy["selected"],
             "resolved_id": resolved["id"], "resolved_files": resolved_files,
             "resolved_installed": vlmm.installed(resolved)},
            resolved["id"] == MID and resolved_files and vlmm.installed(resolved),
            "results/f07_models.json")
        rec("已下线模型旧id的状态页选中显示", "状态页 selected 应与实际回退后的模型 id 一致",
            {"configured": "smolvlm2-500m", "state_selected": st_legacy["selected"],
             "actual_resolved": resolved["id"]},
            st_legacy["selected"] == MID,
            "results/f07_models.json")  # low: state keeps legacy id even though launch resolves it

        rec("重启后实际加载模型", "需要真实 BPU/模型进程启动验证，本轮不执行",
            {"executed": False, "reason": "约束禁止改模型/设备；已覆盖下载、落盘、选择与迁移状态"},
            "未测（设备/真实模型不可用）",
            "results/f07_models.json", "未触碰设备")

    finally:
        vlmm.ion_total_mb = original_ion
        if FAKE in vlmm._BY_ID:
            vlmm._BY_ID.pop(FAKE, None)
        vlmm.MODELS[:] = [m for m in vlmm.MODELS if m["id"] != FAKE]
        fs.shutdown()
        fs.server_close()
        httpd.shutdown()
        httpd.server_close()
        mock.stop()

    path = lib.write_result("f07_models", OUT)
    print(json.dumps({"result_file": path, "counts": {
        "pass": sum(1 for x in OUT if x["result"] == "通过"),
        "fail": sum(1 for x in OUT if x["result"] == "失败"),
        "not_run": sum(1 for x in OUT if x["result"] not in ("通过", "失败")),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()

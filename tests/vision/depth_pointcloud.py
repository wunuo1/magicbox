#!/usr/bin/env python3
"""Board-side stereo depth/point-cloud smoke check.

This test switches the local MagicBox controller to stereo mode, so it must only
be run with exclusive permission to use the camera. It has no external mb50 or
mbtest dependency.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTROLLER_URL = "http://127.0.0.1:8091/"
DEFAULT_ARTIFACTS = "/userdata/magicbox-tests/vision"
TOPIC_PREFIX = "/StereoNetNode/stereonet_"


def artifacts_dir() -> Path:
    """Return the artifact directory, refusing paths inside the repository."""
    path = Path(
        os.environ.get("MAGICBOX_TEST_ARTIFACTS", DEFAULT_ARTIFACTS)
    ).expanduser().resolve()
    if path == REPO_ROOT or REPO_ROOT in path.parents:
        raise RuntimeError(
            f"MAGICBOX_TEST_ARTIFACTS must be outside the repository: {path}"
        )
    path.mkdir(parents=True, exist_ok=True)
    return path


def api(path: str = "api/state", post: bytes | None = None, timeout: float = 5.0):
    headers = {}
    if post is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = urllib.request.Request(CONTROLLER_URL + path, data=post, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def state() -> dict:
    return api("api/state")


def toggle(mode: str) -> None:
    print("request", mode, flush=True)
    api("api/mode", urllib.parse.urlencode({"mode": mode}).encode())


def wait(mode: str, timeout: float = 100.0) -> None:
    started = time.monotonic()
    last = None
    while time.monotonic() - started < timeout:
        current = state()
        active = [
            (item["name"], item["status"])
            for item in current["modes"]
            if item["status"] != "idle"
        ]
        key = (current.get("mode"), active)
        if key != last:
            print(round(time.monotonic() - started, 2), key, flush=True)
            last = key
        expected = (
            mode,
            [] if mode == "idle" else [(mode, "ready")],
        )
        if key == expected:
            return
        time.sleep(0.35)
    raise RuntimeError(f"timed out after {timeout}s waiting for mode {mode!r}; last state {last!r}")


def switch(mode: str) -> None:
    toggle(mode)
    wait(mode)


def release_stereo() -> None:
    """Turn stereo off only if it is the currently active controller mode."""
    if state().get("mode") == "stereo":
        toggle("stereo")
        wait("idle")


def run_probe() -> dict:
    import numpy as np
    import rclpy
    from rclpy.qos import qos_profile_sensor_data as qos
    from sensor_msgs.msg import Image, PointCloud2

    initial = state()
    if initial.get("mode") != "idle":
        raise RuntimeError(
            "depth test requires controller mode 'idle' before start; "
            f"current mode is {initial.get('mode')!r}"
        )

    samples: dict = {}

    def sample_cloud(message) -> None:
        if "pc" in samples:
            return
        offsets = {field.name: field.offset for field in message.fields}
        missing_fields = [axis for axis in "xyz" if axis not in offsets]
        if missing_fields:
            raise ValueError(f"PointCloud2 is missing fields: {missing_fields}")
        dtype = np.dtype(
            {
                "names": list("xyz"),
                "formats": ["<f4"] * 3,
                "offsets": [offsets[axis] for axis in "xyz"],
                "itemsize": message.point_step,
            }
        )
        points = np.ndarray(
            (message.height, message.width),
            dtype=dtype,
            buffer=message.data,
            strides=(message.row_step, message.point_step),
        )
        valid = (
            np.isfinite(points["x"])
            & np.isfinite(points["y"])
            & np.isfinite(points["z"])
            & (points["z"] > 0)
        )
        valid_count = int(valid.sum())
        median_z = float(np.median(points["z"][valid])) if valid_count else None
        samples["pc"] = [
            message.width,
            message.height,
            message.header.frame_id,
            valid_count,
            median_z,
        ]

    def capture_image(message, key: str) -> None:
        if key not in samples:
            samples[key] = [
                message.width,
                message.height,
                message.encoding,
                len(message.data),
            ]

    rclpy.init()
    node = None
    try:
        node = rclpy.create_node("mb_point_check")
        node.create_subscription(
            PointCloud2,
            TOPIC_PREFIX + "pointcloud2",
            sample_cloud,
            qos,
        )
        node.create_subscription(
            Image,
            TOPIC_PREFIX + "depth",
            lambda message: capture_image(message, "depth"),
            qos,
        )
        node.create_subscription(
            Image,
            TOPIC_PREFIX + "visual",
            lambda message: capture_image(message, "visual"),
            qos,
        )

        switch("stereo")
        deadline = time.monotonic() + 12.0
        while len(samples) < 3 and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.3)

        missing = [key for key in ("pc", "depth", "visual") if key not in samples]
        if missing:
            raise RuntimeError(
                f"timed out waiting for stereo topics; missing samples: {missing}; got {samples}"
            )
        if samples["pc"][3] <= 0:
            raise RuntimeError(f"PointCloud2 has no valid z>0 points: {samples['pc']}")
        if samples["depth"][-1] <= 0:
            raise RuntimeError(f"depth image has no payload: {samples['depth']}")

        print(json.dumps(samples, ensure_ascii=False), flush=True)
        return samples
    finally:
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        release_stereo()


def main() -> int:
    artifacts = artifacts_dir()
    report = {"ok": False, "samples": {}}
    try:
        report["samples"] = run_probe()
        report["ok"] = True
        return 0
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
        return 1
    finally:
        report_path = artifacts / "depth_pointcloud.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"artifact: {report_path}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

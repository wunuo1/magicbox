#!/usr/bin/env python3
"""Board-side YOLO sample/threshold regression on the real DNN example.

Requires exclusive use of the BPU and the repository's external sample image
config/target.jpg. The sample is gitignored and is never synthesized here.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARTIFACTS = "/userdata/magicbox-tests/vision"
TARGET = REPO_ROOT / "config" / "target.jpg"
WORKCONFIG = REPO_ROOT / "config" / "yolo26s_workconfig.json"
DNN_EXAMPLE = Path("/opt/tros/humble/lib/dnn_node_example/example")

# Ground truth for the external 640x640 sample config/target.jpg.
TRUTH = [
    ("couch", (103, 331, 553, 515)),
    ("potted plant", (475, 216, 639, 466)),
    ("potted plant", (167, 392, 238, 442)),
    ("book", (209, 417, 293, 447)),
]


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


def iou(a, b) -> float:
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))

    def area(rect) -> float:
        return (rect[2] - rect[0]) * (rect[3] - rect[1])

    return round(width * height / (area(a) + area(b) - width * height), 3)


def load_workconfig() -> dict:
    if not WORKCONFIG.is_file():
        raise FileNotFoundError(f"missing YOLO workconfig: {WORKCONFIG}")
    config = json.loads(WORKCONFIG.read_text(encoding="utf-8"))
    for key in ("model_file", "cls_names_list"):
        raw = config.get(key)
        if not isinstance(raw, str) or not raw:
            raise ValueError(f"{WORKCONFIG} has no usable {key!r}")
        path = Path(raw)
        if not path.is_absolute():
            path = REPO_ROOT / path
        path = path.resolve()
        if not path.is_file():
            raise FileNotFoundError(f"missing {key} referenced by {WORKCONFIG}: {path}")
        config[key] = str(path)
    return config


def run_variant(
    name: str,
    image_path: Path,
    config_path: Path,
    threshold: float,
    run_dir: Path,
) -> str:
    out_dir = run_dir / name
    out_dir.mkdir()
    log_path = out_dir / "test.txt"
    command = [
        str(DNN_EXAMPLE),
        "--ros-args",
        "-p",
        "feed_type:=0",
        "-p",
        "config_file:=" + str(config_path),
        "-p",
        "image:=" + str(image_path),
        "-p",
        "image_type:=0",
        "-p",
        "dump_render_img:=1",
    ]
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            cwd=out_dir,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(70):
                if (
                    (out_dir / "render_feedback_0_0.jpeg").exists()
                    or process.poll() is not None
                ):
                    break
                time.sleep(0.1)
            time.sleep(0.3)
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return log_path.read_text(encoding="utf-8", errors="replace")


def parse_boxes(log_text: str) -> list:
    boxes = []
    for rect, label, score in re.findall(
        r"det rect: ([\d. -]+), det type: (.*?), score:([\d.]+)", log_text
    ):
        coordinates = [float(value) for value in rect.split()]
        if len(coordinates) != 4:
            raise ValueError(f"unexpected detection rectangle: {rect!r}")
        boxes.append((label, coordinates, float(score)))
    return boxes


def main() -> int:
    missing = []
    if not TARGET.is_file():
        missing.append(
            f"external sample image {TARGET} (gitignored; provide the genuine 640x640 sample)"
        )
    if not DNN_EXAMPLE.is_file():
        missing.append(f"TROS DNN example executable {DNN_EXAMPLE}")
    if missing:
        for item in missing:
            print(f"MISSING: {item}", file=sys.stderr)
        print(
            "YOLO sample regression not run; no substitute image or model was created.",
            file=sys.stderr,
        )
        return 2

    try:
        config = load_workconfig()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"MISSING/INVALID: {exc}", file=sys.stderr)
        print("YOLO sample regression not run.", file=sys.stderr)
        return 2

    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        print(f"MISSING dependency: {exc}", file=sys.stderr)
        return 2

    image = cv2.imread(str(TARGET))
    if image is None:
        print(f"ERROR: cannot decode sample image {TARGET}", file=sys.stderr)
        return 2
    if image.shape[:2] != (640, 640):
        print(
            f"ERROR: sample {TARGET} is {image.shape[1]}x{image.shape[0]}, "
            "but the fixed truth annotations require 640x640",
            file=sys.stderr,
        )
        return 2

    artifacts = artifacts_dir()
    run_dir = Path(tempfile.mkdtemp(prefix="yolo-", dir=str(artifacts)))

    flipped = cv2.flip(image, 1)
    blank = np.zeros_like(image)
    if not cv2.imwrite(str(run_dir / "flip.jpg"), flipped):
        raise RuntimeError(f"failed to write flipped image in {run_dir}")
    if not cv2.imwrite(str(run_dir / "blank.jpg"), blank):
        raise RuntimeError(f"failed to write blank image in {run_dir}")

    std_config = dict(config)
    std_config["score_threshold"] = 0.25
    high_config = dict(config)
    high_config["score_threshold"] = 0.8
    std_path = run_dir / "std.json"
    high_path = run_dir / "high.json"
    std_path.write_text(
        json.dumps(std_config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    high_path.write_text(
        json.dumps(high_config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    width = image.shape[1]
    flipped_truth = [
        (label, (width - box[2], box[1], width - box[0], box[3]))
        for label, box in TRUTH
    ]
    variants = [
        ("base", TARGET, std_path, 0.25, TRUTH),
        ("strict", TARGET, high_path, 0.8, TRUTH[:2]),
        ("flip", run_dir / "flip.jpg", std_path, 0.25, flipped_truth),
        ("empty", run_dir / "blank.jpg", std_path, 0.25, []),
    ]

    summary = {}
    for name, image_path, config_path, threshold, expected in variants:
        log_text = run_variant(
            name, image_path, config_path, threshold, run_dir
        )
        if "Output from frame_id" not in log_text:
            raise RuntimeError(
                f"{name}: DNN example produced no 'Output from frame_id'; "
                f"see {run_dir / name / 'test.txt'}"
            )
        boxes = parse_boxes(log_text)
        print(name, [(label, round(score, 3)) for label, _, score in boxes], flush=True)

        below = [
            (label, score) for label, _, score in boxes if score < threshold
        ]
        if below:
            raise AssertionError(
                f"{name}: detection score below threshold {threshold}: {below}"
            )

        if name == "empty":
            if "out box size: 0" not in log_text or boxes:
                raise AssertionError(
                    f"empty: expected 'out box size: 0' and no boxes, got {boxes}"
                )
            summary[name] = {"detections": [], "truth_iou": []}
            continue

        truth_iou = []
        for label, expected_box in expected:
            best = max(
                (
                    iou(expected_box, detected_box)
                    for detected_label, detected_box, _ in boxes
                    if detected_label == label
                ),
                default=0,
            )
            print(label, expected_box, best, flush=True)
            truth_iou.append(
                {"label": label, "box": list(expected_box), "best_iou": best}
            )

        if name == "strict" and len(boxes) != 2:
            raise AssertionError(f"strict: expected 2 boxes, got {boxes}")

        summary[name] = {
            "detections": [
                {"label": label, "box": box, "score": score}
                for label, box, score in boxes
            ],
            "truth_iou": truth_iou,
        }

    report = {
        "target": str(TARGET),
        "run_dir": str(run_dir),
        "thresholds": {"std": 0.25, "high": 0.8},
        "variants": summary,
    }
    report_path = artifacts / "yolo_samples.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"artifact: {report_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

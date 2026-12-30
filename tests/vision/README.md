# tests/vision

板端视觉冒烟回归脚本。脚本需要真实相机/控制器或 BPU 与模型，**语法检查不会启动硬件，这不是 CI 模拟测试**。本次整理未运行这两个硬件脚本。

## 文件与用途

- `depth_pointcloud.py`：检查双目 `stereo` 模式下的点云、深度图和视觉图。先确认控制器为 `idle`，切到 `stereo` 后订阅 `/StereoNetNode/stereonet_pointcloud2`、`/StereoNetNode/stereonet_depth`、`/StereoNetNode/stereonet_visual`，等待三类消息，断言有效 `z > 0` 点数大于 0、深度图字节数大于 0，并记录尺寸、帧号、编码与中位深度。模式切换/等待函数已内联，不依赖外部 `mb50` 或 `mbtest` 文件。
- `yolo_samples.py`：通过真实 TROS DNN example 跑 `config/target.jpg` 的标准阈值 0.25、严格阈值 0.8、水平翻转和纯黑空白图；记录检测框、置信度及与固定真值的 IoU，检查阈值、严格档 2 个框、空图 `out box size: 0` 等原始判据。

## 运行前提

- 仓库根为 `/userdata/magicbox`；脚本用 `Path(__file__).resolve().parents[2]` 定位仓库根。
- 仅用 `MAGICBOX_TEST_ARTIFACTS` 指定产物根目录，默认 `/userdata/magicbox-tests/vision`，必须位于仓库外；含仓库路径时脚本会拒绝写。
- 需要板端 TROS Humble 环境、Python 3、`numpy`、`rclpy`、`sensor_msgs`、`cv2`，并确认控制器 `http://127.0.0.1:8091` 可达、相机/BPU 可独占使用。
- `depth_pointcloud.py` 启动前要求 `/api/state` 的 `mode == "idle"`；运行时切到 `stereo`，在 `finally` 中仅当当前模式仍是 `stereo` 时关闭并等待 `idle`。不要与 Web/语音/其他模式测试并发。
- `yolo_samples.py` 依赖真实 `/opt/tros/humble/lib/dnn_node_example/example`、仓库 `config/yolo26s_workconfig.json`、其中引用的模型与 `config/coco.list`；默认使用仓库 `config/yolo26s_detect_bayese_640x640_nv12.bin`。它不自动切换控制器模式，运行前需确认 BPU 空闲并得到实机测试许可。
- **外部样图 `config/target.jpg` 是仓库忽略文件（`.gitignore` 的 `config/*.jpg`），不在 Git 中分发。**脚本要求它真实存在、可解码且为 640x640；缺失会打印 `MISSING: external sample image ...` 并以 2 退出，**不会生成替代样图或伪造成绩**。固定真值框对应原始样图，换图需同步复核真值。

## 命令

```bash
cd /userdata/magicbox
source /opt/tros/humble/setup.bash   # 按板端 TROS 环境需要加载

# 双目：切模式并实际访问相机，只在获准独占时运行
MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/vision \
  python3 -B tests/vision/depth_pointcloud.py

# YOLO：实际占用 BPU，只在获准独占且外部样图存在时运行
MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/vision \
  python3 -B tests/vision/yolo_samples.py
```

只做无硬件语法检查：

```bash
cd /userdata/magicbox
python3 -B -c "from pathlib import Path; [compile(p.read_text(encoding='utf-8'), str(p), 'exec') for p in Path('tests/vision').glob('*.py')]; print('syntax ok')"
```

## 产物

- 双目：`$MAGICBOX_TEST_ARTIFACTS/depth_pointcloud.json`（默认 `/userdata/magicbox-tests/vision/depth_pointcloud.json`），含 `ok`、`samples`（`pc`、`depth`、`visual`）或 `error`。
- YOLO：每次运行在 `$MAGICBOX_TEST_ARTIFACTS` 下新建 `yolo-*` 目录，包含生成的 `std.json`/`high.json`、翻转图 `flip.jpg`、空白图 `blank.jpg`、各分支 `{base,strict,flip,empty}/test.txt` 及 DNN 渲染输出；另写 `yolo_samples.json` 汇总（后一次运行覆盖该汇总文件）。所有临时图和日志都在产物目录，不写仓库。

## 限制

- 双目脚本只证明消息按时到达、有效点数和深度负载非零，并记录中位深度；不做标定、测距精度、时间戳同步、坐标系/FOV 或深度单位验收。相机/服务未就绪、模式状态异常或消息超时会失败并写错误摘要。
- YOLO 脚本只做单张外部标注样图、固定阈值和翻转/空图的规则回归；打印并记录 IoU，但未设 IoU 最低阈值，也不计算 mAP、不测实时性能。没有真实模型、样图或 DNN example 时不能运行。空白图和翻转图只在产物目录由样图生成，不是伪造的目标检测结果。
- 两脚本都需要硬件和显式执行许可，不能以桩结果替代实机相机/BPU 验收。

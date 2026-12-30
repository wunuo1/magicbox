# VLM 测试

这里存放可复用的视觉问答（VLM）验证脚本，按职责分开；不包含一次性修补/编辑脚本、
运行日志、截图结果或与这些测试重复的脚本，也不包含语音、控制台监控、整机续航等
非 VLM 专用测试。

## 通用约定

- 仓库根目录由脚本从自身位置推导：`Path(__file__).resolve().parents[2]`，不依赖当前工作目录。
- 测试图片、临时配置、截图、结果 JSON 与浏览器临时 profile 全部写入
  `MAGICBOX_TEST_ARTIFACTS`，默认 `/userdata/magicbox-tests/vlm`；脚本会自行创建该目录，
  不向仓库写结果。
- 所有脚本都会导入 `magicbox_vlm` 的 `vlm_chat_server`（`runpy.run_path` 读取仓库内脚本），
  因此板端需要先加载 TROS Python 环境，并具备 `cv2`、`numpy` 等依赖：

  ```bash
  cd /userdata/magicbox
  source /opt/tros/humble/setup.bash
  # 可选：改变产物目录
  export MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/vlm
  ```

- 不使用真实密钥作为测试素材，不调用或打印仓库里的云端配置。`color_compare.py` 的
  `cloud` 模式只读取操作者**显式**给出的配置文件路径（见下文）。
- 真实模型/相机测试不会在语法检查或隔离契约测试中自动运行；本目录脚本都不会自动启动
  控制器，也不会自动进入/退出 VLM 模式（`readiness_ui.py` 被显式运行时例外，见其说明）。

## 脚本清单

| 文件 | 目的 | 真实本地模型 | 相机 | 控制器 / 模式 | 额外前置 | 产物 |
|---|---|---|---|---|---|---|
| `color_compare.py` | 同一问句下对比单次、常驻、云端三种后端的合成纯色色卡回答 | `single`/`resident`：需要；`cloud`：不需要本地模型，但会调用真实云端接口 | 否 | 控制器需已在 `127.0.0.1:8091` 运行，`mode == idle` 且所有模块 `status == idle`；脚本只检查，不切换、不启动或停止控制器/VLM 服务。本地模式在测试进程内自行拉起单次或常驻推理引擎 | 本地模型文件；云端模式另需显式配置并联网 | `probe-<colour>.jpg`、`vlm-local.json`（仅 resident 临时配置）；stdout `RESULT ...` |
| `color_logic_test.py` | 纯色像素测色路由：8 种纯色直答、混色/坏图/物体问句/非颜色问句回退到模型分发 | 否（回退路径使用 `Mock`；不加载权重） | 否 | 不需要，不访问 8091 | TROS Python 模块、`cv2`、`numpy`；会解析模型清单路径 | `query.jpg`（回退分发时写入产物目录）；stdout 断言结果 |
| `http_contract.py` | 常驻引擎提前退出/加载超时回退，以及 `/ask`、`/shot/<id>.jpg`、`/reset`、`/state` 的 HTTP 契约（R08） | 否（云端推理被 mock，引擎命令为假进程） | 否 | 不需要；不连接 8091/8092，不写配置 | TROS Python 模块、`cv2`、`numpy`；使用 `/bin/false` 与 `/bin/sleep` 假进程（会被清理） | 仅 stdout；使用临时 `127.0.0.1:0` 回环 HTTP 端口 |
| `readiness_ui.py` | VLM 页面加载中/就绪/回答中/完成四态的禁用与恢复行为 | 是，真实本地模型 | 是，需要实时画面 | **必须**先 `mode == idle` 且所有模块 `status == idle`；脚本会 `POST /api/mode mode=vlm` 切换，最后在 `finally` 中切换回 idle 并等待恢复 | `firefox`（`--headless --marionette`）、Marionette 端口 28951 空闲、VLM 页面在 8092 | `vlm_loading_disabled.png`、`vlm_busy_disabled.png`、`vlm_ready_enabled.png`、`readiness-result.json`、`readiness-fx.log` |
| `timer_ui.py` | 浏览器时钟被调快时，VLM 回答等待秒数仍按服务端时钟正确显示（回归测试） | 是，真实本地模型 | 是，需要实时画面 | VLM 模式必须**已经运行且页面就绪**（8092）；脚本不切换控制器模式，只向 8092 发重置和一次真实提问 | `firefox` + Marionette 端口 28951；VLM 页面已就绪 | `timer-pending.png`、`timer-result.json`、`timer-fx.log` |

Firefox 的临时 profile 放在产物目录下，并在脚本退出时删除；`*-fx.log` 保留用于排查。

## 运行

以下命令都在仓库根目录、已 `source /opt/tros/humble/setup.bash` 后执行。

### 1. 隔离测试（不需要 VLM/相机/模型/控制器）

```bash
python3 -B tests/vlm/color_logic_test.py
python3 -B tests/vlm/http_contract.py
```

`color_logic_test.py` 只做本地像素分类与 mock 分发；`http_contract.py` 只绑定临时
回环端口，不访问 8091 或 8092，也不会启动真实推理。

### 2. 颜色后端对比（需要真实本地模型与空闲控制器）

前置：

- 控制器已在运行（`GET http://127.0.0.1:8091/api/state` 可读），`mode == idle` 且所有模块 `status == idle`；
- `single` / `resident`：本地 VLM 模型已安装（默认 `dep/vlm/`，可用 `MAGICBOX_VLM_DIR`
  改模型根目录），脚本不下载模型；
- 脚本只检查空闲状态，**不会**自动切换模式或调用控制器的启动/停止接口；如果控制器忙碌，
  它会直接退出。测试会真实占用 BPU/CPU 做本地推理。

```bash
python3 -B tests/vlm/color_compare.py single red blue green white yellow
python3 -B tests/vlm/color_compare.py resident red blue green white yellow
```

`single` 每张图拉起一次单次推理；`resident` 在进程内创建临时配置并启动常驻
`ChatServer`，结束后关闭引擎、HTTP 端口和 ROS 节点。两者都不读取真实云端配置。

云端合成色卡对比（可选、会调用外部接口，需要显式配置）：

```bash
export MAGICBOX_TEST_CLOUD_CONFIG=/path/to/cloud-only.json   # 不要放进仓库
python3 -B tests/vlm/color_compare.py cloud red blue
```

该 JSON 形状为 `{"vlm": {"cloud": {...}}}`，`vlm.cloud` 字段与原配置一致
（`base_url`、`model` 以及调用所需凭据等）。脚本不会自动读取
`launch/web/config.json`，只读上述显式路径；不复制、不输出配置内容或 `api_key`。

### 3. 需要真实模型/相机/浏览器的 UI 测试（仅手工、经授权时）

```bash
# 会切换控制器到 VLM，并在结束后切回 idle
python3 -B tests/vlm/readiness_ui.py

# 运行前先人工启动并确认 VLM 页面已就绪；本脚本不切换模式
python3 -B tests/vlm/timer_ui.py
```

这两个脚本使用 Firefox 的 Marionette 端口 `28951`，不要并发运行；`readiness_ui.py`
访问真实模型和相机并修改控制器模式，`timer_ui.py` 会清空 VLM 对话记录并提交一条真实
问题。没有授权时不要在生产控制器上运行。UI 断言包含状态文案和样式颜色，页面改版时
需要同步更新。

## 环境限制与已知事项

- 板端没有 TROS Python 环境时，所有脚本都会在导入 `vlm_chat_server` 处失败；这不是
  隔离测试的依赖问题，而是源服务本身依赖 ROS 消息类型。
- `color_compare.py` 的 `single`/`resident` 与 UI 测试需要模型权重、BPU 内存和相机；
  这些素材不在仓库中。云端模式还需要有效凭据和网络。本次整理未运行它们。
- `http_contract.py` 的假引擎只用于可控地模拟启动失败/超时，不会调用
  `run_hobot_llamacpp`；测试结束会清理假进程并关闭临时 HTTP 服务。
- `timer_ui.py` 依赖当前 VLM 页面的 `elapsed`（服务端单调时钟）文案与 `用时` meta；
  `readiness_ui.py` 依赖当前加载/回答中的禁用样式与提示文字。

# MagicBox UI 回归脚本（tests/ui）

本目录保存从板端历史脚本整理出的 Web UI 回归用例。**脚本面向 RDK X5 板端运行**，依赖板端
`firefox`、本地服务端口与对应模式；不包含截图、日志、模型、测试图片或其他二进制资产。
本地 Windows Chrome 专用的 `browser_elapsed.cjs` 未移入本目录。

去重说明：VLM 就绪门禁和跨时钟计时用例由 `tests/vlm/readiness_ui.py`、`tests/vlm/timer_ui.py`
负责，本目录不再保留 `vlm_timer_browser.py`、`vlm_readiness.py`。本目录负责主控台、语音页遮罩/
真实语音加载、监控历史和 VLM 保存顺序。

## 路径与产物约定

- Python 中共用 `_harness.py`，仓库根为 `Path(__file__).resolve().parents[2]`。
- Node 脚本用 `path.resolve(__dirname, '..', '..')` 定位仓库根。
- 产品文件均使用仓库相对路径：
  - 主控台：`launch/web/static/index.html`
  - 语音页：`app/ros_ws/src/magicbox_voice_web/magicbox_voice_web/web/index.html`
- `MAGICBOX_TEST_ARTIFACTS` 是 **ui 套件的产物目录**，默认 `/userdata/magicbox-tests/ui`。
  目录不存在时由 `_harness.py` 自动创建；若路径落在仓库内部会直接报错，避免污染工作树。
- 所有临时 Firefox profile、Firefox 日志、截图和 JSON 结果都在
  `$MAGICBOX_TEST_ARTIFACTS/` 下。临时 profile 目录为 `firefox-profile-*`，脚本正常退出或
  异常退出时都会清理；Firefox 日志、截图与结果 JSON 保留供取证。产物文件名固定，需要保留
  多轮证据时请为每轮指定不同的 `MAGICBOX_TEST_ARTIFACTS` 目录。
  不要在 `tests/` 内保存测试产物。

## 运行前提与安全边界

1. **仅板端运行**：需要 PATH 中有 `firefox`，支持 `--headless --no-remote --marionette`；
   所有 Python 脚本只使用 Python 3 标准库。`vlm_save_order.cjs` 需要 Node.js（`node --version`
   可用，本目录不安装 Node）。
2. **固定 Marionette 端口 28951**：所有 Python 脚本启动私有 headless Firefox 时使用固定端口
   28951。脚本必须**串行**运行，不能并行；运行前确保没有其他 Marionette/Firefox 占用该端口。
   共用辅助层检测到 28951 已被监听时会拒绝启动，避免误连到别人的 Firefox。
3. **独占与模式前提**：真实模式用例必须由用户明确授权，并确认板卡当前空闲、没有他人使用或
   长测、所有模式卡片为 `idle`。可先按仓库回归技能做只读预检；脚本中的断言只是最后一道保护，
   不能代替独占确认。端口：控制 API 8091，主控台/监控 8090，VLM 页面 8092，语音页 8081，
   游戏 8088，隔离 mock 18081。
4. **不要盲目抢占**：控制 API 的 `/api/mode` 是切换语义，重复发同名模式会关闭模式。真实模式
   脚本只在 `state.mode` 仍等于自己启动的模式时发同名请求关闭；清理失败会打印
   `WARNING ...`，此时必须由现场人工检查并恢复，不要重复盲目发送。
5. **真实模式脚本**：`voice_loading_live.py`、`console_browser.py` 涉及真实语音/游戏页面或模式，
   不能仅凭“脚本会清理”就运行。`voice_loading_live.py` 会启动**真实语音模式**，必须获得用户
   授权且板卡空闲；`console_browser.py` 会真实启动 VLM 与游戏模式。
6. **两个隔离安全用例**：`vlm_save_order.cjs` 和 `voice_overlay_mock.py`。
   - `vlm_save_order.cjs` 只在 Node 内存里执行当前仓库 HTML 的事件处理函数，不启动浏览器、
     不访问网络、不调用控制 API。
   - `voice_overlay_mock.py` 只用本轮临时 HTTP 服务在 `127.0.0.1:18081` 提供仓库语音页和
     mock JSON，不访问生产语音端 8081 或控制端 8091；但会启动一个私有 headless Firefox，
     因此需要 18081 与 28951 空闲，且同样只能在获得隔离测试许可时运行。它不启动任何真实模式。
7. **不发送私密内容**：真实模式可能使用相机、麦克风或当前设备状态；仅在有授权、确认可使用时
   运行。不要将任何输出截图或日志提交到仓库。

## 推荐运行顺序

从仓库根执行。务必逐项串行，每项完成后确认再进入下一项。真实模式脚本不要并行。

| 顺序 | 命令 | 是否启动真实模式 / 前置 | 覆盖点 |
| --- | --- | --- | --- |
| 1 | `node tests/ui/vlm_save_order.cjs` | 否；仅需 Node 与仓库 HTML | VLM 保存并重启按钮事件顺序：直点、先保存云端再应用、保存失败不进重启、local 应用 |
| 2 | `python3 -B tests/ui/voice_overlay_mock.py` | 否；需 18081、28951 空闲 | mock 语音页加载遮罩的布局/样式/动画、就绪隐藏、503 断线重连提示、重新加载遮罩 |
| 3 | `python3 -B tests/ui/monitor_history.py` | 否；需要 8090 主控台服务及至少 68 条后台监控历史点（最多等 60s） | 模拟浏览器与板端时钟跨年；监控页初始三曲线、切走 12s 后后台历史仍更新、返回后三曲线连续且徽标正确 |
| 4 | `python3 -B tests/ui/voice_loading_live.py` | **启动真实语音模式**；需所有模式 idle、用户授权、独占；等待真实 ASR 与 greeting 就绪 | 真实语音页加载遮罩出现、ASR 就绪后隐藏、voice_ready 完成；`finally` 关闭 |
| 5 | `python3 -B tests/ui/console_browser.py` | **启动真实 VLM 与游戏模式**；需所有模式 idle、用户授权、独占 | 1280 与 390 宽下六主标签/六卡片、配置页无明文云 Key、日志刷新；VLM 与游戏 iframe 刷新和页面；四款游戏入口、canvas、返回大厅；每轮结束关闭，最后兜底清理 |

> 顺序说明：步骤 4/5 会自行切换模式，运行前都要求所有模式 idle；步骤 4 结束并确认全 idle 后
> 再执行步骤 5。VLM 就绪/计时用例不在本目录，请按 `tests/vlm/` 下的说明执行。

## 每个脚本的模式所有权与停止恢复

- **`voice_loading_live.py`**：从全 idle 断言开始，启动真实 `voice`；`finally` 中若
  `mode == 'voice'` 再发同名 `mode=voice` 关闭并等待全 idle（最多 35s）。这是对原历史脚本
  “只启动不停止”的整理性补强；若原运行由外部启动，本脚本不会去停止非自己拥有的模式。
- **`console_browser.py`**：从全 idle 断言开始；按 `vlm` → `game` 顺序启动，每个模式检查完
  页面后发同名请求关闭并等待全 idle；`finally` 兜底只在 `state.mode` 仍是本轮启动模式时关闭。
  不启动语音、视觉、手势或长测模式。
- **`monitor_history.py`**：只读 8090 的统计历史和页面，不改模式、不重启服务；会切走页面
  12 秒来验证后台仍采样。若监控历史不足，先等待最多 60 秒，不制造或清理后端历史。
- **`voice_overlay_mock.py`**：不调用控制 API，不接触 8081 生产语音；退出时关闭本轮临时 HTTP
  服务，清理自己的 Firefox 与 profile。它只把仓库语音 HTML 与 mock JSON 提供给 Firefox。
- **`vlm_save_order.cjs`**：只读仓库 HTML，无浏览器、无网络、无文件写入；用内存 DOM/API 桩
  调用当前页面事件处理器并断言调用顺序。

## 产物清单（均在 `$MAGICBOX_TEST_ARTIFACTS/`）

| 脚本 | 日志/截图/结果文件 |
| --- | --- |
| `voice_overlay_mock.py` | `voice_overlay_mock_firefox.log`、`voice_loading_overlay.png`、`voice_ready.png`、`voice_overlay_mock_result.json` |
| `voice_loading_live.py` | `voice_loading_live_firefox.log`、`voice_live_loading.png`、`voice_live_ready.png`、`voice_live_result.json` |
| `monitor_history.py` | `monitor_history_firefox.log`、`monitor_initial.png`、`monitor_after_return.png`、`monitor_history_result.json` |
| `console_browser.py` | `console_browser_firefox.log`；结果打印到 stdout，无 JSON/截图；临时 `firefox-profile-*` 自动删除 |

Python 脚本的私有 Firefox 进程只按本轮 `Popen` 的进程组清理：先 `DeleteSession`，再
`SIGTERM` 自己进程组并最多等 10s，超时后只 `SIGKILL` 自己启动的进程组。不会按名称杀其他
Firefox 或生产进程。

## 语法检查（不生成 `__pycache__`）

在仓库根执行以下只解析 AST、不启动浏览器或模式的检查：

```bash
python3 -B - <<'PY'
import ast
from pathlib import Path
for path in sorted(Path('tests/ui').glob('*.py')):
    ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    print('OK', path)
PY
```

指定产物目录的示例（先获得相应授权）：

```bash
cd /userdata/magicbox
MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/ui-$(date +%Y%m%d-%H%M%S) \
  python3 -B tests/ui/voice_overlay_mock.py
# 实际产物目录：/userdata/magicbox-tests/ui-<时间戳>/
```

Node 隔离用例可从任意工作目录运行（路径由脚本自身定位）；推荐在仓库根运行：

```bash
cd /userdata/magicbox
node tests/ui/vlm_save_order.cjs
```

## 历史来源对应

- `mb51/voice_overlay_test.py` → `voice_overlay_mock.py`
- `mb51/voice_live_test.py` → `voice_loading_live.py`
- `mb51/monitor_test.py` → `monitor_history.py`
- `mb50/browser.py` → `console_browser.py`
- `form.cjs` → `vlm_save_order.cjs`（默认 HTML 路径修正为仓库相对路径，并增加顺序断言）
- `mb51/browser_fixed.py`、`mb51/readiness_test.py` 的 VLM 用例已归入 `tests/vlm/timer_ui.py`、
  `tests/vlm/readiness_ui.py`，本目录不重复保留。

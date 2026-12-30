# tests/games

## 用途

`regress.cjs` 是四款小游戏（flappy、racing、space_lanes、fruit_ninja）的虚拟 DOM 回归。它直接读取仓库真实 HTML（`index.html` 和四个游戏页面）中的内联脚本，在 Node `vm` 中提供模拟的 DOM、Canvas、定时器、键盘/指针事件和 WebSocket，检查：

- WebSocket 打开、错误状态、1000 ms 重连和非 gesture 消息忽略；
- 四款游戏的键鼠/手势输入、计分与 HUD、碰撞/失败冻结、重开、生命和特殊规则；
- 页面静态链接同帧跳转、无 history 拦截；`history.pop()` 仅作模拟返回，不代表真实浏览器导航；
- 不复制任何 HTML 副本，不修改仓库文件。

## 运行前提

- 需要已安装 Node.js 的机器（使用内置 `node:vm`、`node:assert/strict`、`node:fs`、`node:path`，无 npm 依赖）。当前目标板环境可能没有 `node` 命令；可在有 Node 的开发机对仓库代码/真实 HTML 的同步副本运行。本次代码在远端写入，Node 验证在本地镜像上用 Node v24.24.0 完成。
- 默认网页目录为仓库真实路径：

  `/userdata/magicbox/app/ros_ws/src/gesture_game_web/gesture_game_web/web`

  脚本用 `path.resolve(__dirname, '..', '..')` 定位仓库根；也可用可选的第一个命令行参数指定包含 `index.html` 和四个游戏 HTML 的目录（例如本地同步副本），默认不指向 `mb50/games`。
- 不需要浏览器、真实 WebSocket 服务、Device/BPU/相机或控制器；运行不会访问网络。

## 命令

```bash
cd /userdata/magicbox
node --check tests/games/regress.cjs

# 默认使用仓库真实 HTML；产物默认在 /userdata/magicbox-tests/games
MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/games \
  node tests/games/regress.cjs

# 可选：指定一个包含 index.html 和四个游戏页面的真实 HTML 目录
node tests/games/regress.cjs /path/to/gesture_game_web/web
```

## 产物

- 控制台输出每款游戏的 PASS/FAIL/STATIC 结果及最终 `FAILURES <n>`，FAIL 时退出码为 1，否则为 0。
- 将同一份结果文本写到 `$MAGICBOX_TEST_ARTIFACTS/regress.log`，未设置时默认 `/userdata/magicbox-tests/games/regress.log`；不写仓库。若产物目录写在仓库内，脚本会直接报错并停止；若目录不可写会打印 `ARTIFACT_WRITE_FAILED ...`（测试逻辑仍按真实 HTML 结果退出）。
- 在本次本地镜像使用真实仓库 HTML 运行的结果为 `FAILURES 0`，四款游戏和静态导航检查全部通过；这是当前 HTML 的脚本结果，不是浏览器或实机手势验收。

## 限制

- 这是模拟 DOM/Canvas/时钟/WebSocket 的脚本回归，不是真实浏览器测试：不验证渲染像素、布局、触摸、真实鼠标/键盘、真实 WebSocket 网关、手势模型或舵机，也不验证真实浏览器历史/导航。
- 静态链接检查和 `history.pop()` 回退是源码/模型级检查，不是浏览器行为证明；实际游戏画面、设备手势与端到端体验仍需真实浏览器和实机补测。
- 当前结果是针对读取时仓库 HTML 的快照；页面脚本改变后需重跑，FAIL 用例不能被当作脚本自身失败而忽略。

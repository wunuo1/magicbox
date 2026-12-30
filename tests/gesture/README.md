# tests/gesture

## 用途

`mapping_stub.py` 是手势映射/模式投票的隔离 C++ 桩回归：

1. 只读仓库产品源码 `app/ros_ws/src/magicbox_gesture_interaction/` 的头文件和实现文件；
2. 先用 SHA-256 锁定四个被测文件的版本，再按固定行号范围提取被测代码；
3. 在 `MAGICBOX_TEST_ARTIFACTS` 下的临时目录里，把提取代码与内存中的 PWM、LED、时钟睡眠、消息和 ROS 桩编译成测试程序并运行；
4. 覆盖舵机左右映射、默认值、摇手/站立/OK 时序、25 帧众数、平票、空目标清票、499/500 ms 过期、超时归中、LED 清理、析构和线程退出等断言。

脚本不启动产品节点，不访问真实相机、BPU、舵机、PWM、灯效或控制器。

## 运行前提

- Linux 板端可执行 `/usr/bin/g++`，支持 C++17 和 pthread；Python 3 标准库即可，无需 ROS 运行时。
- 仓库根为 `/userdata/magicbox`；脚本用 `Path(__file__).resolve().parents[2]` 定位仓库根和产品源码。
- 被测四个源文件的 SHA-256 必须与脚本固定值一致；若产品源码变化，脚本会抛出 `Re-review changed source before executing: <file>`，必须先人工复核改动及提取行号，再更新脚本的锁定值，不能绕过检查直接跑。
- 只能把产物写到 `MAGICBOX_TEST_ARTIFACTS`，默认 `/userdata/magicbox-tests/gesture`；脚本拒绝仓库内路径。

## 命令

```bash
cd /userdata/magicbox
MAGICBOX_TEST_ARTIFACTS=/userdata/magicbox-tests/gesture \
  python3 -B tests/gesture/mapping_stub.py
```

## 产物

- `$MAGICBOX_TEST_ARTIFACTS/mapping_stub.txt`（默认 `/userdata/magicbox-tests/gesture/mapping_stub.txt`）：桩测试程序的标准输出和标准错误；成功时为 39 条 `PASS` 及 `39 checks passed` 汇总。
- 编译失败时写 `$MAGICBOX_TEST_ARTIFACTS/mapping_stub_build.log`，保留编译器错误。
- 临时目录 `$MAGICBOX_TEST_ARTIFACTS/gesture-*` 在运行结束后自动清理；编译产物不会写入仓库。

当前固定源码版本实测隔离桩运行通过（退出码 0，39 checks passed）。整理时仅修正原脚本测试表达式里的单等号笔误 `check(z.frame({})=0` → `check(z.frame({})==0`，没有改变被测断言语义。

## 限制

- 这是提取源码 + 内存桩的映射逻辑回归，不是实机手势/ROS 端到端验收：不验证真实相机与模型识别、ROS 调度延迟、实时消息队列、实际 PWM 波形/舵机机械响应、LED 灯效硬件或 500 ms 外的线程安全边界。
- 行号切片与哈希严格绑定；产品源码改变后脚本会拒绝执行，必须复核。
- 不驱动任何硬件，也不替代实机回归；在获得设备和动作许可前不要运行产品节点。

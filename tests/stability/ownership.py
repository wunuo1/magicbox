#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fast DDS 共享内存归属保护的隔离测试（不启动相机/BPU，不切换任何模式）。

在 /dev/shm 新建本测试独占的随机段及锁文件，并让一个子进程映射其中若干段，
然后直接调用仓库 launch/start.py 的 Proc._camera_segments /
Proc._release_camera_segments，验证：
  * 存活进程拥有的段不会被回收；不属于本组的映射（例如 f）不会被认领；
  * 子进程退出后，仅无人使用的 a / lock(a) 被回收；
  * 仍被占用或已换 inode 的段，以及其他同组文件均保留。

本测试的临时文件固定位于 /dev/shm，并只按本轮随机文件名在 finally 中清理；
不会按通配符或全局目录清理任何共享内存，也不会操作 magicbox 服务。
"""
from __future__ import annotations

import mmap
import secrets
import select
import shutil
import signal
import subprocess as sp
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
SHM = Path("/dev/shm")


def main():
    if not ROOT.is_dir():
        raise SystemExit("仓库根目录不存在: %s" % ROOT)
    if shutil.disk_usage(SHM).free < 1024 * 1024:
        raise RuntimeError("/dev/shm 余量不足 1 MiB，停止隔离测试")
    sys.path.insert(0, str(ROOT / "launch"))
    import start  # 只导入模块，不调用 main()，不启动相机/控制器/服务。

    names = [SHM / ("fastrtps_" + secrets.token_hex(8)) for _ in range(6)]
    a, b, c, d, e, f = names
    files = [a, b, c, d, e, f, Path(str(a) + "_el"), Path(str(b) + "_el"),
             Path(str(c) + "_el"), Path(str(d) + "_el"), Path(str(e) + "_el")]
    fds = []
    proc = None
    mapped = None

    def terminate(*_args):
        raise InterruptedError("cancelled")

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    try:
        for path in files:
            assert path.parent == SHM
            with path.open("xb") as stream:
                stream.truncate(4096)

        code = (
            "import sys,mmap,os\n"
            "fs=[open(x,'rb+') for x in sys.argv[1:]]\n"
            "maps=[mmap.mmap(f.fileno(),0) for f in fs[:6]]\n"
            "print('started',flush=True)\n"
            "input()\n"
        )
        proc = sp.Popen(
            [sys.executable, "-c", code, *map(str, files)],
            start_new_session=True,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
        )
        ready, _, _ = select.select([proc.stdout], [], [], 10)
        assert ready and proc.stdout.readline().strip() == b"started", "隔离子进程未启动"
        record = start.Proc._camera_segments(proc.pid)
        assert set(record) == {a, b, c, d, e}
        start.Proc._release_camera_segments(record)
        assert all(path.exists() for path in files)
        print("live protected; unrelated mapping excluded")
        proc.communicate(b"quit\n", timeout=3)

        fds.append(b.open("rb"))
        fds.append(Path(str(c) + "_el").open("rb"))
        old = d.open("rb")
        fds.append(old)
        assert d.resolve() == d
        d.unlink()
        d.touch(exist_ok=False)
        holder = e.open("rb")
        mapped = mmap.mmap(holder.fileno(), 0, access=mmap.ACCESS_READ)
        holder.close()

        start.Proc._release_camera_segments(record)
        assert not a.exists() and not Path(str(a) + "_el").exists()
        assert all(
            path.exists() for path in files if path not in (a, Path(str(a) + "_el"))
        )
        print(
            "owner exited: unused pair reclaimed; held fd, held lock, "
            "new inode, active map and unrelated segment retained"
        )
        mapped.close()
        mapped = None
    finally:
        # 无论断言在哪一步失败，都先结束本测试拥有的子进程。
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except sp.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            for stream in (proc.stdin, proc.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
        if mapped is not None:
            mapped.close()
        for fd in fds:
            fd.close()
        # 只删除本轮在 /dev/shm 下按随机名创建的那一组文件，绝不遍历或删除其它段。
        for path in files:
            assert path.parent == SHM
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

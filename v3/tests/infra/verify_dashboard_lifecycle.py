"""仪表盘生命周期自测（9.27 第三节）：relaunch / 闲置回收 / 数量上限 / 孤儿清理。

真起 streamlit 进程，用临时 output 根目录，不碰真实 output/。测完清掉全部进程和临时目录。
运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.infra.verify_dashboard_lifecycle
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import psutil

from v3.infra.local_dashboard import (
    LocalDashboardManager, _is_our_streamlit, is_valid_thread_id, _wait_port_ready,
)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail and not ok else ""))


def make_dashboard(root: Path, tid: str | None = None) -> str:
    """造一个最小的 output/<tid>/dashboard/（app.py + 数据文件），形态同 _build_app_code 的产物。"""
    tid = tid or str(uuid.uuid4())
    d = root / tid / "dashboard"
    d.mkdir(parents=True)
    data = (d / "data.csv").resolve()
    data.write_text("a\n1\n", encoding="utf-8")
    (d / "app.py").write_text(
        "import streamlit as st\n"
        f"DATA_PATH = r'{str(data).replace(chr(92), '/')}'\n"
        "st.write('ok')\n", encoding="utf-8")
    return tid


def port_of(url: str) -> int:
    return int(url.rsplit(":", 1)[1])


def listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="dash_lifecycle_"))
    mgr = LocalDashboardManager(output_root=str(root))
    stray: list[subprocess.Popen] = []
    try:
        # ---------- 1. tid 校验 ----------
        check("uuid 通过", is_valid_thread_id(str(uuid.uuid4())))
        check("路径穿越被拒", not is_valid_thread_id("../../etc"))
        try:
            mgr.relaunch("../x")
            check("非法 tid relaunch 抛 ValueError", False)
        except ValueError:
            check("非法 tid relaunch 抛 ValueError", True)

        # ---------- 2. 文件不全 → FileNotFoundError ----------
        try:
            mgr.relaunch(str(uuid.uuid4()))
            check("app.py 不存在 → FileNotFoundError", False)
        except FileNotFoundError:
            check("app.py 不存在 → FileNotFoundError", True)
        t_nodata = make_dashboard(root)
        (root / t_nodata / "dashboard" / "data.csv").unlink()
        try:
            mgr.relaunch(t_nodata)
            check("数据文件缺失 → FileNotFoundError", False)
        except FileNotFoundError:
            check("数据文件缺失 → FileNotFoundError", True)

        # ---------- 3. relaunch：端口就绪 + pid/port 写回 + 幂等 ----------
        t1 = make_dashboard(root)
        url1 = mgr.relaunch(t1)
        check("relaunch 返回时端口已就绪", listening(port_of(url1)), url1)
        info = json.loads((root / t1 / "dashboard.json").read_text(encoding="utf-8"))
        pid1 = info.get("pid")
        check("dashboard.json 写回 pid/port/running",
              isinstance(pid1, int) and info.get("port") == port_of(url1) and info.get("running") is True,
              str(info))
        check("pid 的 cmdline 核对通过",
              _is_our_streamlit(psutil.Process(pid1).cmdline(),
                                app_path=root / t1 / "dashboard" / "app.py"))
        url1b = mgr.relaunch(t1)
        check("在跑时再 relaunch 返回同一 URL、不起第二个进程",
              url1b == url1 and len(mgr.list_active()) == 1)

        # ---------- 4. stop 连进程树一起停 ----------
        tree = [pid1] + [c.pid for c in psutil.Process(pid1).children(recursive=True)]
        mgr.stop(t1)
        time.sleep(0.5)
        check("stop 后进程树全部退出", not any(psutil.pid_exists(p) and
                                           psutil.Process(p).status() != psutil.STATUS_ZOMBIE
                                           for p in tree), str(tree))
        info = json.loads((root / t1 / "dashboard.json").read_text(encoding="utf-8"))
        check("stop 后 dashboard.json running=False、pid 清空",
              info.get("running") is False and info.get("pid") is None, str(info))
        check("stop 后 get_url 为 None", mgr.get_url(t1) is None)

        # ---------- 5. 进程死了 get_url 不再给死链接，GET 会重新拉起 ----------
        url = mgr.relaunch(t1)
        psutil.Process(mgr._processes[t1].pid).kill()
        mgr._processes[t1].wait(5)
        check("进程被外部杀掉后 get_url 为 None", mgr.get_url(t1) is None)
        url = mgr.relaunch(t1)
        check("死掉后 relaunch 重新拉起", listening(port_of(url)), url)

        # ---------- 6. 闲置回收：有连接不回收，没连接超时回收 ----------
        os.environ["DASHBOARD_IDLE_MINUTES"] = str(3 / 60)      # 3 秒
        sock = socket.create_connection(("127.0.0.1", port_of(url)), timeout=2)
        time.sleep(4)
        reaped = mgr.reap_idle()
        check("有 ESTABLISHED 连接时不回收", t1 not in reaped and mgr.is_running(t1), str(reaped))
        sock.close()
        time.sleep(1)
        mgr.reap_idle()                                         # 连接已断：刷新不到 last_seen
        time.sleep(3.5)
        reaped = mgr.reap_idle()
        check("连接断开超过阈值后回收", t1 in reaped and not mgr.is_running(t1), str(reaped))
        os.environ.pop("DASHBOARD_IDLE_MINUTES")

        # ---------- 7. 数量上限：超了停最久没人连的 ----------
        os.environ["DASHBOARD_MAX_RUNNING"] = "2"
        ta, tb, tc = make_dashboard(root), make_dashboard(root), make_dashboard(root)
        mgr.relaunch(ta)
        time.sleep(0.2)
        mgr.relaunch(tb)
        mgr._last_seen[tb] = time.time()        # tb 更"新鲜"
        mgr._last_seen[ta] = time.time() - 100  # ta 最久没人连
        mgr.relaunch(tc)
        running = {a["thread_id"] for a in mgr.list_active() if a["running"]}
        check("上限 2：起第 3 个时停掉最久没人连的", running == {tb, tc}, str(running))
        os.environ.pop("DASHBOARD_MAX_RUNNING")
        mgr.cleanup_all()
        check("cleanup_all 后一个不剩", not mgr.list_active())

        # ---------- 8. 孤儿清理（模拟后端重启：新 manager 内存表是空的） ----------
        t_orphan = make_dashboard(root)
        mgr.relaunch(t_orphan)
        orphan_pid = mgr._processes[t_orphan].pid
        orphan_tree = [orphan_pid] + [c.pid for c in psutil.Process(orphan_pid).children(recursive=True)]
        # 旧版本没写 pid 的孤儿：进程表里扫出来
        t_nopid = make_dashboard(root)
        app_nopid = (root / t_nopid / "dashboard" / "app.py").resolve()
        p_nopid = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", str(app_nopid), "--server.port=8599",
             "--server.headless=true", "--browser.gatherUsageStats=false"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stray.append(p_nopid)
        _wait_port_ready("127.0.0.1", 8599, timeout=30, proc=p_nopid)
        # pid 被复用：dashboard.json 记的 pid 实际是个无关进程
        t_reuse = make_dashboard(root)
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stray.append(bystander)
        (root / t_reuse / "dashboard.json").write_text(
            json.dumps({"thread_id": t_reuse, "pid": bystander.pid}), encoding="utf-8")

        own_killed = mgr.cleanup_orphans()
        check("cleanup_orphans 不碰自己登记的进程（含 uv 启动器的子进程）",
              mgr.is_running(t_orphan) and orphan_pid not in own_killed
              and not set(orphan_tree) & set(own_killed), f"killed={own_killed}")
        # 上一步会顺手清掉 p_nopid，重新起一个给下面的新 manager 用
        p_nopid.wait(10)
        p_nopid = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", str(app_nopid), "--server.port=8599",
             "--server.headless=true", "--browser.gatherUsageStats=false"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stray.append(p_nopid)
        _wait_port_ready("127.0.0.1", 8599, timeout=30, proc=p_nopid)

        mgr2 = LocalDashboardManager(output_root=str(root))
        killed = mgr2.cleanup_orphans()
        time.sleep(0.5)
        check("dashboard.json 里记的孤儿被清掉", orphan_pid in killed and
              not any(psutil.pid_exists(p) for p in orphan_tree), f"killed={killed}")
        check("没记 pid 的孤儿按 cmdline 扫出来清掉", p_nopid.poll() is not None or p_nopid.wait(5) is not None)
        check("pid 被复用的无关进程没被误杀", bystander.poll() is None)
        info = json.loads((root / t_orphan / "dashboard.json").read_text(encoding="utf-8"))
        check("孤儿清理后 dashboard.json running=False", info.get("running") is False, str(info))
        check("cmdline 判据：别的目录的 streamlit 不算我们的",
              not _is_our_streamlit(["python", "-m", "streamlit", "run", r"C:\other\app.py"],
                                    output_root=root))

        # ---------- 9. 回收线程可起、重复起只有一个 ----------
        mgr2.start_reaper(interval=0.5)
        first = mgr2._reaper
        mgr2.start_reaper(interval=0.5)
        check("start_reaper 幂等", mgr2._reaper is first and first.is_alive())
        mgr2.stop_reaper()
    finally:
        mgr.cleanup_all()
        for p in stray:
            try:
                psutil.Process(p.pid).kill()
            except Exception:
                pass
        # 兜底：临时目录下任何残留 streamlit 都清掉，再删目录
        LocalDashboardManager(output_root=str(root)).cleanup_orphans()
        time.sleep(0.5)
        shutil.rmtree(root, ignore_errors=True)
        os.environ.pop("DASHBOARD_IDLE_MINUTES", None)
        os.environ.pop("DASHBOARD_MAX_RUNNING", None)

    n_fail = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"\n{len(RESULTS) - n_fail} PASS / {n_fail} FAIL")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())

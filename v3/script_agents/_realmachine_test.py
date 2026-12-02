"""真机端到端验证 —— 真 LLM + 真 Daytona 沙箱跑完整脚本生成流程。

跑法（仓库根，需 .env 里有 API_KEY / DAYTONA_API_KEY）：
    .venv/Scripts/python.exe -m v3.script_agents._realmachine_test

与 verify_s1~s4 / 两套 selftest 的区别（这是它们验不到的部分）：
  那些全是纯规则 / 桩测 / **本机**真跑，一次 LLM 都没调、一个沙箱都没建。
  本文件走真实链路：建箱 → 上传 xlsx → LLM 理解需求 → interrupt 确认 → LLM 规划 →
  LLM 生成专属 skill → LLM 写脚本 → 静态检查 → **沙箱内跑三遍** → LLM 评审 →
  打 zip → 沉淀教训。

专门覆盖本机测不到的五处风险：
  1. **沙箱 with_ml=False 能不能建起来**（脚本子系统不装 torch，与训练侧不同的路径）
  2. **confirm_requirement 的 interrupt / resume 续程**（本机只测了节点函数，
     没测过 LangGraph 真的中断再恢复；resume 时含 interrupt 的节点会从头重跑）
  3. **三遍验证的 harness 在 Daytona 里能否跑通**（本机 subprocess 跑通 ≠ 沙箱跑通：
     沙箱的 python 路径、pandas 版本、中文文件名支持都可能不同）
  4. **LLM 按 skill 写出的脚本**能否过静态检查 + 三遍验证
     （本机测的是 skill 原文里的参考代码，真机是 LLM 重写的版本 —— 那才是线上跑的）
  5. **zip 里的中文文件名/中文内容**在真实产物上是否完好

耗时约 3~8 分钟，会产生真实 API 调用与沙箱费用。
"""
from __future__ import annotations

import asyncio
import os
import sys
import zipfile

from dotenv import load_dotenv

_DATA = os.path.join("v3", "docs_开发日志", "复杂销售数据_测试.xlsx")
_THREAD = "rm_script_006"
_PASS, _FAIL = [], []


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}", flush=True)
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}", flush=True)


def _log_event(ev: dict) -> None:
    """把子图事件打成一行，真机跑的时候能看见进度。"""
    t = ev.get("type", "?")
    if t in ("code_token", "think"):
        return                      # 流式碎片太吵，不逐条打
    msg = ev.get("message") or ev.get("content") or ""
    print(f"    · {t}: {str(msg)[:110]}", flush=True)


async def main() -> int:
    load_dotenv()
    print("=" * 70)
    print("真机端到端：脚本生成（真 LLM + 真 Daytona 沙箱）")
    print("=" * 70)

    for key in ("API_KEY", "DAYTONA_API_KEY"):
        if not os.getenv(key):
            print(f"[SKIP] .env 缺 {key}，跳过真机测试")
            return 0
    if not os.path.exists(_DATA):
        print(f"[SKIP] 测试数据不存在: {_DATA}")
        return 0

    from langgraph.types import Command

    from v3.script_agents.graph.script_graph import create_script_agent

    agent = create_script_agent(
        base_url=os.getenv("BASE_URL"),
        api_key=os.getenv("API_KEY"),
        model=os.getenv("MODEL_NAME", "gpt-4.1"),
        daytona_api_key=os.getenv("DAYTONA_API_KEY", ""),
    )
    config = {"configurable": {"thread_id": _THREAD}}

    # 需求刻意选一个【纯搬运整形】的活儿：按地区拆成多个文件。
    # 好处：结果对不对一眼能核（地区数 == 产出文件数），
    # 且数据里有"客户身份证号"这种必须当字符串处理的列，能顺带暴露 dtype 坑。
    init = {
        "messages": [],
        "file_path": _DATA,
        "file_name": "复杂销售数据_测试.xlsx",
        "user_intent": "写个脚本，把这个表按地区拆成多个 Excel 文件，每个地区一个文件，"
                       "以后每个月我自己拿新数据跑",
        "thread_id": _THREAD,
    }

    # ---------- 首程：跑到 confirm_requirement 中断 ----------
    print("\n[1] 首程：建沙箱 → 理解需求 → 应在需求确认处中断")
    interrupted = False
    intake_done = False
    try:
        async for chunk in agent.astream(
            init, config=config, stream_mode=["updates", "custom"], version="v2",
        ):
            # chunk 形态在不同 langgraph 版本/驱动方式下有 dict 与元组两种，
            # 照抄 supervisor._drive_subgraph 的兼容写法（那里是线上真正走的路径）。
            mode = chunk["type"] if isinstance(chunk, dict) and "type" in chunk else chunk[0]
            data = chunk["data"] if isinstance(chunk, dict) and "data" in chunk else chunk[1]
            if mode == "custom":
                _log_event(data)
                if data.get("type") == "script_intake_done":
                    intake_done = True
            elif mode == "updates" and isinstance(data, dict) and "__interrupt__" in data:
                interrupted = True
                intr = data["__interrupt__"]
                payload = getattr(intr[0], "value", {}) if intr else {}
                print(f"    ★ INTERRUPT: {str(payload.get('question', ''))[:200]}", flush=True)
                _check("interrupt 的 kind 是 confirm_requirement",
                       payload.get("kind") == "confirm_requirement", str(payload.get("kind")))
                summary = payload.get("summary") or {}
                _check("interrupt 带 summary（前端渲染用）", bool(summary), str(summary)[:200])
                _check("summary 有前端约定的 5 个 key",
                       set(summary) == {"task_summary", "input_columns", "steps",
                                        "output_desc", "deps"},
                       str(sorted(summary)))
                cols = summary.get("input_columns") or []
                _check("★ LLM 认出了真实列名『地区』（没编造列名）",
                       "地区" in cols, str(cols))
                print(f"    理解的步骤: {summary.get('steps')}", flush=True)
                break
    except Exception as e:
        _check("首程未抛异常", False, f"{type(e).__name__}: {e}")
        return _summary()

    _check("★ 沙箱建起来了且跑到了需求理解（with_ml=False 路径）", intake_done)
    _check("★ 真的在 confirm_requirement 处中断了（不是一路跑完）", interrupted)
    if not interrupted:
        return _summary()

    # ---------- 续程：确认需求，跑到交付 ----------
    print("\n[2] 续程：确认需求 → 规划 → 生成 skill → 写脚本 → 三遍验证 → 评审 → 交付")
    verified: dict = {}
    delivered: dict = {}
    skill_ev: dict = {}
    try:
        async for chunk in agent.astream(
            Command(resume={"action": "confirm"}),
            config=config, stream_mode=["updates", "custom"], version="v2",
        ):
            # chunk 形态在不同 langgraph 版本/驱动方式下有 dict 与元组两种，
            # 照抄 supervisor._drive_subgraph 的兼容写法（那里是线上真正走的路径）。
            mode = chunk["type"] if isinstance(chunk, dict) and "type" in chunk else chunk[0]
            data = chunk["data"] if isinstance(chunk, dict) and "data" in chunk else chunk[1]
            if mode == "custom":
                _log_event(data)
                t = data.get("type")
                if t == "script_verified":
                    verified = data
                elif t == "script_delivered":
                    delivered = data
                elif t == "skill_generated":
                    skill_ev = data
    except Exception as e:
        _check("续程未抛异常", False, f"{type(e).__name__}: {e}")
        return _summary()

    _check("★ resume 续程成功（interrupt/resume 协议真的通了）", bool(delivered or verified))

    # ---------- skill 生成 ----------
    print("\n[3] 任务专属 skill")
    _check("发出了 skill_generated 事件", bool(skill_ev), str(skill_ev)[:150])
    if skill_ev:
        _check("skill 名以 script_ 开头", str(skill_ev.get("skill_name", "")).startswith("script_"),
               str(skill_ev.get("skill_name")))

    # ---------- 三遍验证（★ 本测试最核心的一段）----------
    print("\n[4] ★ 沙箱内三遍验证（本机跑通 ≠ 沙箱跑通）")
    _check("发出了 script_verified 事件", bool(verified), str(verified)[:200])
    if verified:
        cases = {c["case"]: c for c in verified.get("cases", [])}
        _check("三遍都执行到了", set(cases) == {"real", "missing_col", "empty"},
               str(sorted(cases)))
        for case, label in (("real", "真实文件跑通并产出"),
                            ("missing_col", "缺列文件优雅报错"),
                            ("empty", "空表文件优雅报错")):
            c = cases.get(case, {})
            _check(f"{case}: {label}", c.get("passed") is True,
                   str(c.get("reason"))[:200])
        _check("★ 三遍全过（LLM 写的脚本真的够鲁健）",
               verified.get("all_passed") is True,
               str([(k, v.get("reason")) for k, v in cases.items() if not v.get("passed")])[:300])
        _check("real 那遍产出了文件", bool(verified.get("output_files")),
               str(verified.get("output_files"))[:200])
        # ★ 2026-08-03 修复验证：上一次真机跑出的脚本用裸 read_excel，
        #   身份证号/订单编号被静默写坏（三遍全过、评审放行）。
        #   现在 codegen 注入 dtype 指令 + real 那遍查数据保真，
        #   这里确认 LLM 真的照着写了（本机只能验"检查能抓住坏脚本"，
        #   验不了"LLM 会写对"——那只有真机能验）。
        real_case = next((c for c in verified.get("cases", [])
                          if c.get("case") == "real"), {})
        # ★ 事件里的 key 是 "reason"，state 里才叫 "verdict_reason"
        #   （sandbox_verify 发事件时做了改名）。读错就永远是空串 ——
        #   这条断言最初就写错成 verdict_reason，于是"保真检查有没有跑"根本没验到。
        reason = str(real_case.get("reason") or real_case.get("verdict_reason") or "")
        _check("★ real 那遍跑了数据保真检查", "保真" in reason, reason[:200])
        _check("★★ LLM 生成的脚本没把 ID 列写坏（真机验修复是否生效）",
               "数据被改坏" not in reason, reason[:300])

    # ---------- 交付 ----------
    print("\n[5] 交付产物（含中文文件名）")
    _check("发出了 script_delivered 事件", bool(delivered), str(delivered)[:200])
    if delivered:
        if delivered.get("degraded"):
            # 降级不算失败（脚本能跑、只是评审有意见），但要看到留痕
            print(f"    ⚠ 降级交付：{delivered.get('degraded_note')}", flush=True)
            _check("降级交付带了 degraded_note（产物留痕）",
                   bool(delivered.get("degraded_note")))
        _check("zip_failed 为 False", delivered.get("zip_failed") is False,
               str(delivered.get("zip_failed")))

    out_dir = os.path.join("output", _THREAD, "script")
    _check("产物目录已生成", os.path.isdir(out_dir), out_dir)
    if os.path.isdir(out_dir):
        files = os.listdir(out_dir)
        print(f"    产物: {sorted(files)}", flush=True)
        zips = [f for f in files if f.endswith(".zip")]
        _check("zip 已生成", bool(zips), str(files))
        if zips:
            zpath = os.path.join(out_dir, zips[0])
            zf = zipfile.ZipFile(zpath)
            names = set(zf.namelist())
            print(f"    zip 内容: {sorted(names)}", flush=True)
            _check("zip 无损坏", zf.testzip() is None)
            _check("★ zip 里的中文文件名完好（说明.txt）",
                   "说明.txt" in names, str(sorted(names)))
            _check("zip 含脚本", any(n.endswith(".py") for n in names))
            # ★ 2026-08-03 精简：交付物只有 result/ + .py + 说明.txt
            _check("★ zip 里没有 运行.bat / requirements.txt（已砍掉）",
                   "运行.bat" not in names and "requirements.txt" not in names,
                   str(sorted(names)))
            _check("★ zip 含 result/（真实数据跑出的结果，也是跑通的证据）",
                   any(n.startswith("result/") for n in names), str(sorted(names)))
            rm = zf.read("说明.txt").decode("utf-8-sig")
            _check("★ 说明.txt 结果在前、Python 要求在后",
                   rm.index("result/") < rm.index("Python"), rm[:200])
            _check("说明.txt 给了重复跑的命令", "python " in rm, rm[:400])

        # ---------- 用交付的脚本处理一份【全新数据】 ----------
        print("\n[6] ★★ 终极验收：交付的脚本能不能处理一份没见过的数据")
        pys = [f for f in files if f.endswith(".py")]
        if pys:
            import shutil
            import subprocess
            import tempfile

            import pandas as pd

            tmp = tempfile.mkdtemp(prefix="rm_deliver_")
            try:
                script = os.path.join(tmp, pys[0])
                shutil.copyfile(os.path.join(out_dir, pys[0]), script)
                # 全新数据：同样的列，但地区/行数都不同（模拟"下个月的数据"）
                src = pd.read_excel(_DATA)
                new = src.head(40).copy()
                new["地区"] = (["华北", "华南", "西部"] * 20)[:len(new)]
                # ★ 换成【纯数字】ID：源数据那批以 X 结尾（object），
                #   pandas 不会转换、掩盖了问题。纯数字才暴露真风险。
                new["客户身份证号"] = [f"1101011990030{i:05d}" for i in range(len(new))]
                new["订单编号"] = [f"{i:07d}" for i in range(len(new))]
                _want_id = set(new["客户身份证号"])
                _want_no = set(new["订单编号"])
                newpath = os.path.join(tmp, "下个月的数据.xlsx")
                new.to_excel(newpath, index=False)

                r = subprocess.run([sys.executable, script, newpath],
                                   capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", cwd=tmp, timeout=180)
                print(f"    exit={r.returncode}", flush=True)
                print("    " + (r.stdout or "").strip()[:400].replace("\n", "\n    "),
                      flush=True)
                if r.stderr.strip():
                    print(f"    STDERR: {(r.stderr or '').strip()[:300]}", flush=True)
                _check("★★ 交付的脚本能处理全新数据（exit 0）", r.returncode == 0,
                       (r.stderr or r.stdout)[:300])
                produced = [p for p in os.listdir(tmp)
                            if p not in (os.path.basename(script), "下个月的数据.xlsx")]
                _check("★★ 产出了结果（3 个地区应产出 3 份或一个含 3 sheet 的文件）",
                       bool(produced), str(os.listdir(tmp)))
                print(f"    产出: {produced}", flush=True)

                # ★★ 终极数据保真：交付到用户手上的脚本，处理纯数字 ID 列会不会写坏
                import pandas as _pd
                _bad_cols = []
                for f in produced:
                    if not f.endswith(".xlsx"):
                        continue
                    try:
                        got = _pd.read_excel(os.path.join(tmp, f), dtype=str)
                    except Exception:
                        continue
                    if "客户身份证号" in got.columns:
                        extra = set(got["客户身份证号"].dropna()) - _want_id
                        if extra:
                            _bad_cols.append(f"{f} 身份证号 {sorted(extra)[:2]}")
                    if "订单编号" in got.columns:
                        extra = set(got["订单编号"].dropna()) - _want_no
                        if extra:
                            _bad_cols.append(f"{f} 订单编号 {sorted(extra)[:2]}")
                _check("★★ 交付的脚本处理纯数字 ID 列不会写坏（真机端到端）",
                       not _bad_cols, "; ".join(_bad_cols)[:300])

                # 异常输入在用户机器上也要优雅报错
                bad = os.path.join(tmp, "缺列.xlsx")
                src.head(10).drop(columns=["地区"]).to_excel(bad, index=False)
                r2 = subprocess.run([sys.executable, script, bad],
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", cwd=tmp, timeout=180)
                _check("交付的脚本对缺列文件优雅报错（非零退出 + 无裸 traceback）",
                       r2.returncode != 0 and "Traceback" not in (r2.stderr or ""),
                       f"rc={r2.returncode} {(r2.stderr or '')[:200]}")
            finally:
                shutil.rmtree(tmp, ignore_errors=True)

    # ---------- 教训沉淀 ----------
    print("\n[7] 教训沉淀（跨任务学习的唯一通道）")
    from v3.agents.memory_agent import get_lessons_for_stage

    lessons = get_lessons_for_stage("script_codegen", limit=10)
    print(f"    memory/lessons 现有 {len(lessons)} 条可注入教训", flush=True)
    entries = os.path.join("memory", "entries")
    _check("entry 已落盘", os.path.isdir(entries), entries)

    return _summary()


def _summary() -> int:
    print()
    print("=" * 70)
    print(f"真机结果: {len(_PASS)} PASS / {len(_FAIL)} FAIL")
    if _FAIL:
        print("\n失败项：")
        for f in _FAIL:
            print(f"  - {f}")
    print("=" * 70)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

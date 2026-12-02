"""S3 验证 —— 交付组装（zip 内容 + 解压真跑 + 降级留痕 + 端点），不调 LLM、不建沙箱。

运行：./.venv/Scripts/python.exe -m v3.tests.script_agents.verify_s3

★ 本文件的核心验收是【解压出来真能跑】，不是"文件齐全"。
  交付物级别的验证必须走用户实际会走的那条路：解压到全新目录 → 拿一份**没见过的**
  数据跑 → 确认产出。只检查 zip 里有几个文件的话，一个内容全错的 zip 也能通过。

  这与 _verify_selftest 里"三遍验证"的哲学一致：
  证明"当前这份数据能跑"没有意义，要证明"换一份同类数据也能跑"。
"""
from __future__ import annotations

import asyncio
import base64
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


REPO = pathlib.Path(__file__).resolve().parents[3]
SKILL_PATH = REPO / "v3" / "skills" / "script_excel_tool.md"

# ★ 本测试全程在临时目录里跑（chdir），因为 deliver 按 **相对路径** 写 output/{tid}/script/
#   —— 与 mining_memory / main.py 的既有约定一致（服务的 cwd = analysis_agent/）。
#   chdir 后 import 仍要能找到 v3 包，故显式把仓库根加进 sys.path。
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

SPEC = {
    "script_name": "split_by_dept",
    "task_summary": "按部门把表拆开，每个部门一个 sheet",
    "steps": ["读取 Excel 文件", "按部门列分组", "每组写成同一个文件里的一个 sheet"],
    "output_desc": "一个 xlsx，每个部门一个 sheet",
    "output_files": ["各部门数据.xlsx"],
    "required_columns": ["部门"],
    # 刻意混入标准库：说明.txt 的 pip install 那行不能出现它们（pip 装不了会直接报错）
    "deps": ["pandas", "openpyxl", "os", "sys", "argparse"],
}
VERIFY_SUMMARY = ("- 真实文件：通过（产出结果表 各部门数据.xlsx）\n"
                  "- 缺少一列的文件：通过（优雅报错）\n"
                  "- 只有表头的空表：通过（优雅报错）")


def _xlsx_b64(sheets: dict) -> str:
    """造一个【真】xlsx 的 base64（deliver 现在会打开结果表复核，假字节会被正确拒掉）。"""
    import io

    import pandas as pd

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for name, df in sheets.items():
            df.to_excel(w, sheet_name=name, index=False)
    return base64.b64encode(buf.getvalue()).decode()


def _two_sheet_result() -> dict:
    import pandas as pd

    return {"各部门数据.xlsx": _xlsx_b64({
        "销售": pd.DataFrame({"部门": ["销售"] * 2, "金额": [1, 2]}),
        "技术": pd.DataFrame({"部门": ["技术"], "金额": [3]}),
    })}


def _script_code() -> str:
    md = SKILL_PATH.read_text(encoding="utf-8")
    return re.findall(r"```python\n(.*?)```", md, re.DOTALL)[0]


def _deliver(tid: str, *, review_passed: bool, result_files: dict,
             review: dict | None = None, verify_cases: list | None = None,
             source_sheet: str = "") -> dict:
    """跑 deliver（按相对路径写 output/，故调用方须已 chdir 到临时目录）。"""
    from v3.script_agents.agents.deliver import create_deliver_node

    return create_deliver_node()({
        "thread_id": tid,
        "script_code": _script_code(),
        "script_spec": SPEC,
        "result_files": result_files,
        "verify_result": {"summary": VERIFY_SUMMARY, "cases": verify_cases if verify_cases
                          is not None else [{"case": c, "passed": True}
                                            for c in ("real", "missing_col", "empty")]},
        "source_sheet": source_sheet,
        "review_passed": review_passed,
        "script_review": review or {"passed": review_passed},
    })


def main() -> int:
    print("=" * 60)
    print("S3 验证：交付组装（统一 zip）")
    print("=" * 60)

    tmp = tempfile.mkdtemp(prefix="verify_s3_")
    _orig_cwd = os.getcwd()
    os.chdir(tmp)     # deliver 写相对路径，全程在此目录内验
    try:
        # ============================================================
        print("\n[1] 正常交付：产物齐全 + zip 内容正确")
        _res = _two_sheet_result()
        out = _deliver("ok1", review_passed=True, result_files=_res, source_sheet="原始数据")
        dr = out["deliver_result"]
        check("degraded=False", out["degraded"] is False)
        check("zip_failed=False", dr["zip_failed"] is False)
        check("zip 已生成", dr["zip_path"] and os.path.exists(dr["zip_path"]),
              dr["zip_path"])
        check("脚本单文件也落盘了（zip 失败时的降级交付）",
              dr["script_path"] and os.path.exists(dr["script_path"]))
        check("结果文件已还原", len(dr["result_paths"]) == 1, str(dr["result_paths"]))
        check("★ deliver_result 带主交付物 result_xlsx",
              dr["result_xlsx"].endswith("各部门数据.xlsx") and os.path.exists(dr["result_xlsx"]),
              dr["result_xlsx"])
        check("★ result_sheets 是宿主机上现读的 sheet 清单（前端按它插 sheet）",
              dr["result_sheets"] == [{"name": "销售", "rows": 2, "cols": 2},
                                      {"name": "技术", "rows": 1, "cols": 2}],
              str(dr["result_sheets"]))

        zf = zipfile.ZipFile(dr["zip_path"])
        names = set(zf.namelist())
        for must in ("split_by_dept.py", "说明.txt"):
            check(f"zip 含 {must}", must in names, str(sorted(names)))
        check("zip 含 result/ 下的结果表",
              "result/各部门数据.xlsx" in names, str(sorted(names)))
        check("zip 无损坏（CRC 校验）", zf.testzip() is None)
        check("★ 结果文件内容还原正确（base64 往返无误）",
              base64.b64encode(zf.read("result/各部门数据.xlsx")).decode()
              == _res["各部门数据.xlsx"])

        # ★ 2026-08-03 精简（用户决策）：交付物只留 result/ + .py + 说明.txt。
        #   反向断言 —— 光断言"该有的有"抓不到"顺手又加回来了"。
        check("★ zip 里没有 运行.bat（已砍掉，见 deliver.py docstring）",
              "运行.bat" not in names, str(sorted(names)))
        check("★ zip 里没有 requirements.txt（并进说明.txt 的一行 pip 命令）",
              "requirements.txt" not in names, str(sorted(names)))
        check("★ zip 里没有 使用说明.md（已换成短的 说明.txt）",
              "使用说明.md" not in names, str(sorted(names)))
        check("★ zip 里只有 3 个条目（脚本 + 说明 + 1 个结果表）",
              len(names) == 3, str(sorted(names)))

        # ============================================================
        print("\n[2] 说明.txt 的信息顺序（★ 结果在前、装 Python 在后）")
        # 原 使用说明.md 把"⚠️ 运行前提：需要本机安装 Python"放在第三节，
        # 而"你的结果在 result/ 里"在倒数第二节 —— 用户一打开就以为
        # "这东西要先配环境才能用"，其实结果就在旁边、不装任何东西也能看。
        raw = zf.read("说明.txt")
        check("★ 带 UTF-8 BOM（Windows 记事本无 BOM 会显示乱码，.txt 没有编辑器兜底）",
              raw.startswith(b"\xef\xbb\xbf"), str(raw[:6]))
        rm = raw.decode("utf-8-sig")
        check("★ 结果说明在最前面（前 120 字内提到 result/）",
              "result/" in rm[:120], rm[:200])
        i_result, i_python = rm.index("result/"), rm.index("Python")
        check("★ 【结果】节在【想以后自己重复跑】节之前（信息顺序不能反）",
              i_result < i_python, f"result@{i_result} python@{i_python}")
        check("★ 明说结果不需要装东西就能打开",
              "不需要装" in rm, rm[:300])

        check("给了 Python 下载地址（想重复跑的人才需要）", "python.org" in rm)
        check("说明了命令行用法", "python split_by_dept.py" in rm)
        # ★ 断言落在【那一行的实际内容】上，不是"全文里有没有出现 os"
        #   —— 全文别处提到 os 也算通过就等于没测（本子系统栽过三次同类）。
        pip_line = next(l for l in rm.splitlines() if "pip install" in l)
        pip_pkgs = set(pip_line.split("pip install", 1)[1].split())
        check("★ pip 命令含第三方库 pandas/openpyxl",
              {"pandas", "openpyxl"} <= pip_pkgs, pip_line)
        check("★ pip 命令不含标准库 os/sys/argparse（照抄会报找不到包）",
              not ({"os", "sys", "argparse"} & pip_pkgs), pip_line)
        check("列出了必需列", "部门" in rm)
        check("列出了本次结果表", "result/各部门数据.xlsx" in rm, rm[:200])
        check("★ 列出了结果表里的 sheet（与前端插进去的一致）",
              "销售（2 行 × 2 列）" in rm and "技术（1 行 × 2 列）" in rm, rm[:400])
        check("★ 命令行示例带上了本次处理的 sheet（多 sheet 工作簿照抄就能复现）",
              '--sheet "原始数据"' in rm, rm)
        check("三遍都过时才说三种输入都实测过", "三种输入" in rm, rm)
        check("提到 Excel 占用导致写入失败的排查", "Excel 打开" in rm)
        check("正常交付无降级警告块", "未通过完整评审" not in rm)
        check("★ 够短（十几行，不是九节长文）", len(rm.splitlines()) <= 30,
              f"{len(rm.splitlines())} 行")

        # ============================================================
        print("\n[3] ★★ 解压真跑：拿一份【没见过的】数据（S3 的核心验收）")
        import pandas as pd

        dest = os.path.join(tmp, "用户电脑")
        zipfile.ZipFile(dr["zip_path"]).extractall(dest)
        check("解压成功", os.path.exists(os.path.join(dest, "split_by_dept.py")))

        newdata = os.path.join(dest, "下个月的数据.xlsx")
        # 与交付时那份完全不同的数据：不同部门、不同行数、含合并单元格效果
        pd.DataFrame({"部门": ["财务", None, "法务", "法务"],
                      "金额": [9, 8, 7, 6],
                      "人": list("xyzw")}).to_excel(newdata, index=False)

        r = subprocess.run(
            [sys.executable, os.path.join(dest, "split_by_dept.py"), newdata],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=dest, timeout=120)
        check("★ 交付的脚本能处理全新数据（exit 0）", r.returncode == 0,
              f"rc={r.returncode} {(r.stderr or r.stdout)[:300]}")
        outdir = os.path.join(dest, "输出结果")
        produced = sorted(os.listdir(outdir)) if os.path.isdir(outdir) else []
        check("★ 只产出一个结果文件（产物契约）", produced == ["各部门数据.xlsx"], str(produced))
        _sheets = (pd.read_excel(os.path.join(outdir, produced[0]), sheet_name=None)
                   if produced else {})
        check("★ 合并单元格 ffill 生效（财务 2 行、法务 2 行 → 2 个 sheet）",
              sorted(_sheets) == ["法务", "财务"]
              and all(len(v) == 2 for v in _sheets.values()),
              str({k: len(v) for k, v in _sheets.items()}))
        check("处理了全部 4 行（没漏行）", "共 4 行" in (r.stdout or ""),
              (r.stdout or "")[-200:])

        # 异常输入在用户机器上同样要优雅报错
        bad = os.path.join(dest, "缺列.xlsx")
        pd.DataFrame({"金额": [1], "人": ["a"]}).to_excel(bad, index=False)
        r2 = subprocess.run(
            [sys.executable, os.path.join(dest, "split_by_dept.py"), bad],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=dest, timeout=120)
        check("交付的脚本对缺列文件优雅报错（非零退出 + 无裸 traceback）",
              r2.returncode != 0 and "Traceback" not in (r2.stderr or ""),
              f"rc={r2.returncode} {(r2.stderr or '')[:200]}")

        rh = subprocess.run(
            [sys.executable, os.path.join(dest, "split_by_dept.py"), "--help"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=dest, timeout=120)
        check("--help 可用（用户重复跑时唯一的自助入口）", rh.returncode == 0)

        # ============================================================
        print("\n[4] 降级交付留痕（★ 允许交付但产物里必须看得出有问题）")
        out2 = _deliver("deg1", review_passed=False, result_files=_two_sheet_result(),
                        review={"passed": False,
                                "issues": ["按部门分组可能漏掉部门为空的行",
                                           "没有处理同名部门大小写差异"],
                                "suggestion": "建议核对输出总行数与输入是否一致"})
        dr2 = out2["deliver_result"]
        check("degraded=True", out2["degraded"] is True)
        check("degraded_note 记录了问题", bool(dr2["degraded_note"]),
              dr2["degraded_note"])
        check("★ 降级也照样交付（不让用户空手而归）",
              dr2["zip_path"] and os.path.exists(dr2["zip_path"]))

        rm2 = zipfile.ZipFile(dr2["zip_path"]).read("说明.txt").decode("utf-8-sig")
        # ★ 说明.txt 是 zip 里【唯一】的长期留痕处：script_delivered 事件带 degraded，
        #   但聊天窗口一关就没了，zip 才是留在用户硬盘上的那份。
        check("★ 说明.txt 顶部有警告块", "未通过完整评审" in rm2, rm2[:300])
        check("★ 警告块在文件最开头（用户不会往下翻）",
              rm2.index("未通过完整评审") < 80, str(rm2.index("未通过完整评审")))
        check("警告块列出了具体问题", "漏掉部门为空的行" in rm2)
        check("警告块带上了评审建议", "核对输出总行数" in rm2)
        check("警告块提示先核对结果", "核对" in rm2)

        # ============================================================
        print("\n[4b] ★★ 交付闸：没有合格结果表 → 不交付、置 blocked（2026-09-28）")
        # 原先 result 为空也照发 script_delivered —— 前端收到"成功"却没有能插进工作簿的表
        for _i, (_label, _rf) in enumerate([
            ("没有结果文件", {}),
            ("结果不是真 xlsx（取回的字节损坏）", {"结果.xlsx": base64.b64encode(b"NOT_XLSX").decode()}),
            ("结果表所有 sheet 都是 0 行", {"结果.xlsx": _xlsx_b64({"S": pd.DataFrame({"a": []})})}),
            ("结果不止一个 xlsx", {**_two_sheet_result(),
                                  "另一个.xlsx": _xlsx_b64({"S": pd.DataFrame({"a": [1]})})}),
            ("只有 csv", {"结果.csv": base64.b64encode(b"a,b\n1,2").decode()}),
        ]):
            _o = _deliver(f"gate{_i}", review_passed=True, result_files=_rf)
            check(f"★ {_label} → blocked", _o.get("blocked") is True, str(_o)[:200])
            check("  └ 给出了原因", "结果表" in (_o.get("block_reason") or ""),
                  str(_o.get("block_reason")))
            check("  └ 不带 result_xlsx", not _o["deliver_result"].get("result_xlsx"))

        # 健壮性两遍没过（不阻断）：说明里不能再写"三种输入都实测过"这句假话
        out_soft = _deliver("soft1", review_passed=True, result_files=_two_sheet_result(),
                            verify_cases=[{"case": "real", "passed": True},
                                          {"case": "missing_col", "passed": False},
                                          {"case": "empty", "passed": True}])
        rm_soft = zipfile.ZipFile(out_soft["deliver_result"]["zip_path"]).read(
            "说明.txt").decode("utf-8-sig")
        check("★ 缺列那遍没过 → 仍交付（健壮性不阻断）", not out_soft.get("blocked"))
        check("★ 缺列那遍没过 → 说明不写『三种输入实测过』", "三种输入" not in rm_soft, rm_soft)
        check("★ 缺列那遍没过 → 说明如实提示异常输入处理不完善", "不完善" in rm_soft, rm_soft)

        # ============================================================
        print("\n[5] zip 打包失败的降级路径（至少把 .py 和结果交出去）")
        # 造一个"zip 路径被目录占住"的情形 → ZipFile 写入必失败
        blocked_dir = pathlib.Path("output") / "zipfail" / "script"
        blocked_dir.mkdir(parents=True, exist_ok=True)
        (blocked_dir / "split_by_dept.zip").mkdir()   # 同名目录占位
        out3 = _deliver("zipfail", review_passed=True, result_files=_two_sheet_result())
        dr3 = out3["deliver_result"]
        check("★ zip 失败被捕获（不抛异常崩掉整个子图）", dr3["zip_failed"] is True)
        check("zip_path 置空", dr3["zip_path"] == "")
        check("★ 脚本单文件仍然交付了", os.path.exists(dr3["script_path"]))
        check("★ 结果文件仍然交付了", len(dr3["result_paths"]) == 1,
              str(dr3["result_paths"]))
        check("说明.txt 仍然生成了", dr3["readme_path"] and
              os.path.exists(dr3["readme_path"]))

        # ============================================================
        print("\n[6] 路径安全（沙箱回传的相对路径不能穿越出 result/）")
        out4 = _deliver("trav1", review_passed=True, result_files={
            "../../../evil.xlsx": base64.b64encode(b"EVIL").decode(),
            "正常.xlsx": _two_sheet_result()["各部门数据.xlsx"],
        })
        dr4 = out4["deliver_result"]
        check("★ 含 .. 的路径被跳过", len(dr4["result_paths"]) == 1,
              str(dr4["result_paths"]))
        check("正常文件不受影响",
              any("正常.xlsx" in p for p in dr4["result_paths"]))
        check("★ 没有文件被写到 output 之外",
              not os.path.exists("evil.xlsx") and not os.path.exists(os.path.join("..", "evil.xlsx")))

        # ============================================================
        print("\n[7] GET /script/artifact/{tid}（前端拉产物）")
        from v3.main import get_script_artifact

        if True:

            res = asyncio.run(get_script_artifact("ok1"))
            check("返回 zip URL", res.get("zip", "").endswith(".zip"), str(res.get("zip")))
            check("返回 script URL", res.get("script", "").endswith(".py"))
            check("URL 是 /output 静态路径（对齐 mining 侧形态）",
                  res.get("zip", "").startswith("/output/ok1/script/"))
            check("返回结果文件清单", len(res.get("results", [])) == 1,
                  str(res.get("results")))
            check("★ 返回主交付物 result_xlsx", res.get("result_xlsx", "")
                  == "/output/ok1/script/result/各部门数据.xlsx", str(res.get("result_xlsx")))
            check("★ 返回 result_sheets（端点按文件现读，历史记录打开旧任务也能拿到）",
                  [x["name"] for x in res.get("result_sheets", [])] == ["销售", "技术"],
                  str(res.get("result_sheets")))
            check("结果 URL 里的子目录用正斜杠（前端可直接用）",
                  all("\\" not in u for u in res.get("results", [])),
                  str(res.get("results")))
            check("带上 readme 全文（前端可直接渲染）",
                  "【结果" in res.get("readme_text", ""),
                  res.get("readme_text", "")[:120])
            # ★ deliver 用 utf-8-sig 写（Windows 记事本要 BOM），端点必须同样用
            #   utf-8-sig 读 —— 否则 readme_text 开头多个不可见的 ﻿，
            #   前端渲染出个怪字符、"未通过完整评审" 的判定位置也可能被它错开。
            check("★ readme_text 开头没有残留 BOM（读侧编码与写侧一致）",
                  not res.get("readme_text", "").startswith("﻿"),
                  repr(res.get("readme_text", "")[:8]))
            check("正常交付 degraded=False", res.get("degraded") is False)
            check("正常交付 zip_failed=False", res.get("zip_failed") is False)

            res2 = asyncio.run(get_script_artifact("deg1"))
            check("★ 降级交付 degraded=True（前端据此显著提示）",
                  res2.get("degraded") is True)

            res3 = asyncio.run(get_script_artifact("zipfail"))
            check("zip 失败时 zip_failed=True 且 script 仍可下载",
                  res3.get("zip_failed") is True and res3.get("script"),
                  str(res3))

            res4 = asyncio.run(get_script_artifact("不存在的线程"))
            check("不存在的 thread_id → 404",
                  getattr(res4, "status_code", None) == 404, str(res4))

        # ============================================================
        print("\n[8] 事件与 state 契约")
        from v3.script_agents.state import ScriptState

        fields = set(ScriptState.__annotations__)
        check("deliver 返回的 deliver_result 在 ScriptState 里",
              "deliver_result" in fields)
        check("deliver 返回的 degraded 在 ScriptState 里", "degraded" in fields)
        check("节点返回字段全在 ScriptState 内（防 LangGraph 静默丢字段）",
              set(out.keys()) <= fields, f"越界: {set(out.keys()) - fields}")

        # ★ 事件白名单必须验【真实集合】而不是源码里搜字符串 ——
        #   注释里出现 "script_delivered" 也能让字符串检查通过，但事件照样被降级。
        #   （本条最初就是写成搜源码，改成查集合后才发现事件真的没登记。）
        from v3.main import _ROUTE_SSE_EVENTS, _SCRIPT_SSE_EVENTS

        for ev in ("script_intake_done", "skill_generated", "script_verified",
                   "script_delivered", "code_token", "code_done", "error"):
            check(f"★ {ev} 在 /route SSE 白名单里（不在会被静默降级成 progress）",
                  ev in _ROUTE_SSE_EVENTS)
        check("_SCRIPT_SSE_EVENTS 已并入 _ROUTE_SSE_EVENTS",
              _SCRIPT_SSE_EVENTS <= _ROUTE_SSE_EVENTS,
              str(_SCRIPT_SSE_EVENTS - _ROUTE_SSE_EVENTS))

        # deliver 实际发出的事件名必须在白名单里（发一个没登记的等于白发）
        import inspect

        from v3.script_agents.agents import deliver as _dl

        emitted = set(re.findall(r'"type":\s*"([a-z_]+)"',
                                 inspect.getsource(_dl)))
        # progress 是兜底事件本身（未命中白名单的一律归它），不需要也不应该登记
        emitted -= {"progress"}
        check("deliver 发出的事件全部已登记（progress 除外，它就是兜底）",
              emitted <= _ROUTE_SSE_EVENTS,
              f"未登记: {emitted - _ROUTE_SSE_EVENTS}")

        main_src = (REPO / "v3" / "main.py").read_text(encoding="utf-8")
        check("GET /script/artifact 端点已注册",
              '"/script/artifact/{thread_id}"' in main_src)

        # 图里 deliver 已换成真实实现
        graph_src = (REPO / "v3" / "script_agents" / "graph" /
                     "script_graph.py").read_text(encoding="utf-8")
        check("★ 图里的 S3 占位节点已移除",
              "deliver_placeholder" not in graph_src)
        check("图里挂的是真实 deliver 节点",
              "create_deliver_node" in graph_src and
              'g.add_node("deliver", deliver)' in graph_src)

    finally:
        os.chdir(_orig_cwd)     # Windows 上不能删正被占用的 cwd
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

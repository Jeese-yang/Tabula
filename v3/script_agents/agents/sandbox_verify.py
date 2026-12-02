"""sandbox_verify 节点 —— 沙箱内跑三遍验证（README §三）。

三遍：真实文件 / 缺列变体 / 空表变体。变体合成是**确定性**的，不调 LLM。

★ 判定标准不是"跑成功"，而是分 case 的：
    real        → exit 0 且**产出一个合格的结果表**（★ 唯一硬门槛，见 _judge_result）
    missing_col → **优雅报错**：非零退出码 + 可读中文提示 + 无裸 traceback
    empty       → 同上
  ★ 2026-09-28 定位收窄：本子系统的产品是结果 Excel（前端按 sheet 插进用户工作簿），
    脚本是附带产物。所以 verify_passed 只看 real；后两遍只关乎"脚本以后复用好不好用"，
    不过只留痕（进评审 + 说明.txt），不烧重试、不挡住一张已经做对了的表。

★ 为什么必须用 subprocess 起脚本，不能直接 run_code(脚本源码)：
  脚本的硬契约是 `argparse` + `sys.argv`（交付时用户拖文件到 .bat 上，
  路径作为命令行参数传入）。`run_code` 是在解释器里执行代码字符串 ——
  **没有 argv、没有退出码**，argparse 会读到沙箱自己的参数，`sys.exit(1)` 也测不出来。
  那样验证等于没验到交付时真正要走的那条路径。

  注意区分：这里用 subprocess 的是**我们自己写的 harness 代码**（本文件里的常量字符串），
  它在**沙箱内**执行。LLM 生成的脚本始终只在沙箱里跑，宿主机从不执行 ——
  安全基线（README §一）没有被破坏。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import base64
import json
import re
import time

from loguru import logger

from .._util import safe_stream_writer
from ..config import script_config
from ..id_columns import detect_id_columns, fidelity_check_snippet
from ..models import BLOCKING_CASES, VERIFY_CASES

# 沙箱内的工作目录（与 ANN 训练侧的 /home/daytona/model 平级，互不干扰）
_SANDBOX_DIR = "/home/daytona/script_verify"
_SANDBOX_SCRIPT = f"{_SANDBOX_DIR}/user_script.py"

# 沙箱准备（建目录/写脚本/传数据）的重试次数与退避基数。
# Daytona 的 WebSocket 偶发瞬时断连（真机实测），重试一次多数就好；
# 连续失败则判为环境故障、不计入 code_retry（见 sandbox_verify_node 的说明）。
_PREPARE_RETRY = 3
_PREPARE_BACKOFF = 2.0
# 结果 JSON 的分隔标记：stdout 里可能混着 pip 输出或脚本自己的打印，
# 靠标记定位而不是"取最后一行"（脚本可能多行输出）。
_MARK = "___VERIFY_RESULT_JSON___"
# 结果表取回上限。超了判不合格并明说（原先是静默跳过 → "交付成功但结果不在"）。
MAX_RESULT_BYTES = 20 * 1024 * 1024


# ============================================================
# 沙箱内 harness（我们自己的代码，非 LLM 生成）
# ============================================================

# 变体合成 + 三遍执行 + 结果汇总，全在沙箱内一次跑完（少几次往返）。
# 每个 case 有独立工作目录，避免 real 那遍的产出被后两遍看见（会误判"有产出"）。
_HARNESS = r'''
import base64, json, os, shutil, subprocess, sys, traceback

BASE = {base_dir!r}
SCRIPT = {script!r}
SRC_XLSX = {src_xlsx!r}
SRC_SHEET = {src_sheet!r}      # 用户选定的源 sheet（空串 = 按脚本默认）
DROP_COL = {drop_col!r}
TIMEOUT = {timeout}
MAX_RESULT_BYTES = {max_result_bytes}

import pandas as pd

def _read_src():
    """按选定 sheet 读源表（与脚本读的是同一张，核对才有意义）。"""
    if SRC_SHEET:
        return pd.read_excel(SRC_XLSX, sheet_name=SRC_SHEET)
    return pd.read_excel(SRC_XLSX)

def _read_all_sheets(path):
    """多 sheet 文件要整份复制变体，否则脚本读第二个 sheet 时行为不一致。"""
    return pd.read_excel(path, sheet_name=None)

def make_variants():
    """确定性合成两个变体（不调 LLM）。返回 {{case: xlsx_path}}。"""
    out = {{}}
    # ★ 每个 case 目录必须【先清空再建】—— 沙箱在多轮重试间是复用的，
    #   上一轮的产出会留在这里。不清的话 snapshot 的 after-before 差集为空，
    #   一个正确的脚本会被判成"跑完了但没产出任何文件"（真机实测：第 1 轮通过、
    #   第 2~4 轮全被误判，白耗重试预算还可能触发 skill 重生成/降级交付）。
    for case in ("real", "missing_col", "empty"):
        d = os.path.join(BASE, case)
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
        out[case] = os.path.join(d, os.path.basename(SRC_XLSX))

    sheets = _read_all_sheets(SRC_XLSX)

    # real：原文件直接拷（保留公式/格式，最贴近用户真实输入）
    shutil.copyfile(SRC_XLSX, out["real"])

    # missing_col：删掉指定列（脚本声明的必需列之一）。列不存在则删首列兜底 ——
    # 目的是"制造一个缺列的文件"，删哪列不是重点，有缺列才是。
    with pd.ExcelWriter(out["missing_col"]) as w:
        for name, df in sheets.items():
            d2 = df.copy()
            target = DROP_COL if DROP_COL in d2.columns else (
                d2.columns[0] if len(d2.columns) else None)
            if target is not None:
                d2 = d2.drop(columns=[target])
            d2.to_excel(w, sheet_name=str(name)[:31], index=False)

    # empty：只留表头，0 行
    with pd.ExcelWriter(out["empty"]) as w:
        for name, df in sheets.items():
            df.iloc[0:0].to_excel(w, sheet_name=str(name)[:31], index=False)

    return out

def snapshot(d):
    """记录目录下已有文件（含子目录），用于事后 diff 出"脚本产出了什么"。"""
    got = set()
    for root, _dirs, files in os.walk(d):
        for f in files:
            got.add(os.path.relpath(os.path.join(root, f), d))
    return got

{fidelity_snippet}
def check_fidelity_safe(src_path, out_dir):
    """数据保真检查（★ 2026-08-03 真机暴露的 bug，见 id_columns.py）。

    三遍验证原本只判"跑不跑通、报错优不优雅"，**不判单元格里的值有没有变**。
    于是裸 pd.read_excel 把身份证号读成 int64、末位被 float 精度改掉，
    三遍全过、评审放行、用户拿到的表已经是错的 —— 静默且严重。
    这里比对 ID 列的值集合：输出里出现源数据没有的值 = 被转换过了。
    """
    try:
        return _check_fidelity(src_path, out_dir)
    except Exception:
        # 检查本身出错不能拖垮验证（宁可这一项不判，也不要让整遍验证失败）
        return {{'checked': False, 'ok': True, 'detail': 'fidelity check error'}}

def run_case(case, xlsx):
    """跑一遍。★ 用 subprocess 起脚本 —— 才有真实的 argv 与退出码。

    ★ 输出目录由 harness 用 --out 指定（2026-09-28 产物契约）：
      结果表只认 OUT 目录里的 .xlsx。写到别处 = 没交出结果，不再"目录里多了任意文件就算产出"。
    """
    workdir = os.path.dirname(xlsx)
    out_dir = os.path.join(workdir, "out")
    before = snapshot(workdir)
    rec = {{"case": case, "exit_code": -1, "stdout": "", "stderr": "",
           "timed_out": False, "output_files": []}}
    argv = [sys.executable, SCRIPT, xlsx, "--out", out_dir]
    if SRC_SHEET:
        argv += ["--sheet", SRC_SHEET]
    try:
        p = subprocess.run(
            argv,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=workdir, timeout=TIMEOUT,
        )
        rec["exit_code"] = p.returncode
        rec["stdout"] = (p.stdout or "")[:4000]
        rec["stderr"] = (p.stderr or "")[:4000]
    except subprocess.TimeoutExpired:
        rec["timed_out"] = True
        rec["stderr"] = "执行超时（可能存在死循环或等待输入）"
    except Exception:
        rec["stderr"] = traceback.format_exc()[:4000]

    after = snapshot(workdir)
    new_files = sorted(after - before)
    # 输入文件本身不算产出
    rec["output_files"] = [f for f in new_files if os.path.basename(f) != os.path.basename(xlsx)]

    # ★ 结果核对与数据保真只在 real 那遍查：另两遍是异常输入，本就不该有产出。
    if case == "real":
        rec["result"] = inspect_result_safe(out_dir)
        if rec["result"].get("xlsx"):
            rec["fidelity"] = check_fidelity_safe(xlsx, out_dir)
            rec["output_shapes"] = describe_outputs_safe(out_dir, xlsx)
    return rec, out_dir

def inspect_result_safe(out_dir):
    """结果表的【确定性事实】（判定在本地 _judge 里做，这里只报事实）。

    xlsx        OUT 目录里的 .xlsx（相对路径）—— 契约要求恰好一个
    others      OUT 目录里的其他文件（不交付，只用于提示）
    sheets      [{{name, rows, cols, columns}}]（仅 xlsx 恰好一个且能打开时）
    open_error  openpyxl 打不开的原因（文件损坏 / 不是真 xlsx）
    src_rows / src_columns  源 sheet 的行数与列名（形状核对用）
    size / too_large        结果文件大小、是否超过取回上限
    """
    info = {{"xlsx": [], "others": [], "sheets": [], "open_error": "",
            "src_rows": -1, "src_columns": [], "size": 0, "too_large": False}}
    try:
        try:
            src = _read_src()
            info["src_rows"] = int(len(src))
            info["src_columns"] = [str(c).strip() for c in src.columns]
        except Exception:
            pass
        if not os.path.isdir(out_dir):
            return info
        for root, _dirs, names in os.walk(out_dir):
            for n in sorted(names):
                rel = os.path.relpath(os.path.join(root, n), out_dir)
                if n.startswith("~$"):
                    continue          # Excel 锁文件
                (info["xlsx"] if n.lower().endswith(".xlsx") else info["others"]).append(rel)
        if len(info["xlsx"]) != 1:
            return info
        full = os.path.join(out_dir, info["xlsx"][0])
        info["size"] = os.path.getsize(full)
        info["too_large"] = info["size"] > MAX_RESULT_BYTES
        try:
            from openpyxl import load_workbook
            wb = load_workbook(full, read_only=True)
            wb.close()
        except Exception as e:
            info["open_error"] = str(e)[:300]
            return info
        for sname, sdf in pd.read_excel(full, sheet_name=None).items():
            info["sheets"].append({{
                "name": str(sname), "rows": int(len(sdf)), "cols": int(len(sdf.columns)),
                "columns": [str(c) for c in sdf.columns][:60],
            }})
    except Exception:
        info["open_error"] = info["open_error"] or ("结果检查出错: " + traceback.format_exc()[-300:])
    return info

def describe_outputs_safe(out_dir, src_path):
    """读产出表的【列名 / 行列数】给评审当证据（2026-08-06 真机打回的第二个原因）。

    背景：评审原先只拿到产出**文件名清单**，判不了"删除年龄列"到底做没做成 ——
    于是写出"没有展示产出文件的列名、列数、行数，无法据此证明核心结果正确"
    这类打回。它抱怨的是【证据不足】，不是脚本有错。

    只读表头与形状，不读数据内容：判"列对不对"够用，也不会把整张表塞进 prompt。
    读失败不抛（同 check_fidelity_safe：宁可这项没有，不要拖垮整遍验证）。
    """
    out = []
    try:
        src_cols = []
        try:
            src_cols = [str(c) for c in _read_src().columns]
        except Exception:
            pass
        for root, _dirs, names in os.walk(out_dir):
            for n in sorted(names):
                full = os.path.join(root, n)
                if os.path.basename(full) == os.path.basename(src_path):
                    continue
                rel = os.path.relpath(full, out_dir)
                low = n.lower()
                try:
                    if low.endswith((".xlsx", ".xls")):
                        sheets = pd.read_excel(full, sheet_name=None)
                        for sname, sdf in sheets.items():
                            # ★ 带前几行数据（2026-09-28）：结果表本身就是交付物，
                            #   评审只看列名判不了"数算得对不对"。只取 5 行、单元格截断，
                            #   不会把整张表塞进 prompt。
                            head = json.loads(sdf.head(5).to_json(
                                orient="values", force_ascii=False, default_handler=str))
                            out.append({{
                                "file": rel, "sheet": str(sname),
                                "rows": int(len(sdf)), "cols": int(len(sdf.columns)),
                                "columns": [str(c) for c in sdf.columns][:40],
                                "head": [[str(v)[:40] for v in row[:15]] for row in head],
                            }})
                    elif low.endswith(".csv"):
                        cdf = pd.read_csv(full)
                        out.append({{
                            "file": rel, "sheet": "",
                            "rows": int(len(cdf)), "cols": int(len(cdf.columns)),
                            "columns": [str(c) for c in cdf.columns][:40],
                        }})
                except Exception:
                    out.append({{"file": rel, "sheet": "", "rows": -1, "cols": -1,
                                "columns": [], "error": "读取产出文件失败"}})
                if len(out) >= 20:   # 逐组输出多文件时可能上百个，取样即可
                    break
        return {{"src_columns": src_cols[:40], "outputs": out}}
    except Exception:
        return {{"src_columns": [], "outputs": []}}

def collect_outputs(out_dir, rec):
    """取回 real 那遍的结果表（base64）。

    ★ 只取那【一个】.xlsx（2026-09-28 产物契约）。原先把整个工作目录的文件全取回、
      超过 8MB 的静默 continue 跳过 —— "交付成功但结果不在"就是这么来的。
      现在超限由 inspect_result 报 too_large、本地判定为失败，不会悄悄少一个文件。
    """
    info = rec.get("result") or {{}}
    xs = info.get("xlsx") or []
    if len(xs) != 1 or info.get("too_large") or info.get("open_error"):
        return {{}}
    try:
        with open(os.path.join(out_dir, xs[0]), "rb") as fp:
            return {{xs[0]: base64.b64encode(fp.read()).decode()}}
    except Exception:
        return {{}}

def main():
    os.makedirs(BASE, exist_ok=True)
    result = {{"cases": [], "result_files": {{}}, "harness_error": ""}}
    try:
        paths = make_variants()
    except Exception:
        result["harness_error"] = "变体合成失败: " + traceback.format_exc()[:2000]
        print({mark!r}); print(json.dumps(result, ensure_ascii=False)); return

    for case in ("real", "missing_col", "empty"):
        rec, out_dir = run_case(case, paths[case])
        result["cases"].append(rec)
        if case == "real":
            result["result_files"] = collect_outputs(out_dir, rec)

    print({mark!r})
    print(json.dumps(result, ensure_ascii=False))

main()
'''


def build_harness(*, src_xlsx: str, src_sheet: str = "", drop_col: str = "",
                  id_cols: list[str] | None = None, base_dir: str = _SANDBOX_DIR,
                  script: str = _SANDBOX_SCRIPT, timeout: int | None = None) -> str:
    """拼 harness 源码（节点与本机自测共用，保证测的就是线上跑的那份）。"""
    return _HARNESS.format(
        base_dir=base_dir, script=script, src_xlsx=src_xlsx, src_sheet=src_sheet,
        drop_col=drop_col, timeout=timeout or script_config.verify_timeout, mark=_MARK,
        max_result_bytes=MAX_RESULT_BYTES,
        fidelity_snippet=fidelity_check_snippet(id_cols or []),
    )


# ============================================================
# 判定（在本地做，纯规则）
# ============================================================

# 进度类打印的开头特征。这些行不是报错，只是脚本在说"我正在干什么"。
# ★ 为什么要认它们（2026-08-06 真机实证）：脚本几乎总是先打一句
#   "正在读取 Excel 文件: xxx.xlsx" 再做校验，所以 stdout 的【第一行】通常是进度而非错误。
#   摘要原先取第一行，于是 verify_summary 写成"优雅报错：正在读取 Excel 文件: ..." ——
#   看起来像是脚本除了这句什么都没说。script_review 读到这个摘要，
#   合理地推断"报错提示无法指导用户"，把一份**其实正确**的脚本判成 robustness 有实质问题。
#   两次真机的第一轮打回都源于此。摘要写得不准 = 下游按错的证据做判断。
_PROGRESS_PREFIXES = (
    "正在", "开始", "读取成功", "已读取", "处理中", "写入中",
    "reading", "loading", "processing", "start",
)


def _is_progress_line(line: str) -> bool:
    """这一行是进度打印而非错误提示。"""
    s = line.strip().lstrip("[(#-> ").lower()
    return any(s.startswith(p.lower()) for p in _PROGRESS_PREFIXES)


def _error_message(rec: dict) -> str:
    """从一遍执行的输出里摘出【真正的错误提示】。

    非零退出时错误提示在进度打印之后，所以先滤掉进度行。剩下的取**最前面**两条：
    错误的主句（"缺少必需的列：年龄"）总是先出现，补充说明（"实际有这些列：..."、
    "请补充数据后重试"）跟在后面。
    ★ 不要从后往前取：那样会摘到补充说明而丢掉主句 —— 评审看到
      "文件里实际有这些列：用户编号、姓名"却不知道到底缺了哪一列，
      跟原先摘进度行是同一类错误（证据不完整 → 下游按错的证据判断）。

    全是进度行时退回原始首行 —— 那种情况本来就该被判不合格，
    但摘要得如实反映脚本到底说了什么，不能凭空造一句。
    """
    text = (rec.get("stdout") or "").strip() or (rec.get("stderr") or "").strip()
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    meaningful = [ln for ln in lines if not _is_progress_line(ln)]
    if not meaningful:
        return lines[0]
    return " ".join(meaningful[:2])


def _looks_graceful(rec: dict) -> tuple[bool, str]:
    """异常输入那两遍的合格判定：优雅报错。

    三个条件都要满足：
      1. 非零退出码 —— 静默正常退出等于"悄悄产出了错误结果"，比崩掉更坏
      2. 无裸 traceback —— 用户看不懂，且暴露内部实现
      3. 有可读提示 —— 空输出等于什么都没说，用户不知道该怎么办

    ★ 合格时返回的那句话会进 verify_summary、再进 script_review 的 prompt，
      是评审判 robustness 的**主要证据**。所以摘的必须是真正的错误提示
      （见 _error_message），摘错了会让评审按错的证据打回正确的脚本。
    """
    if rec.get("timed_out"):
        return False, _t('script.sandbox_verify.execution_timed_out_the_script_may_be_waiting_for')
    if rec.get("exit_code", -1) == 0:
        return False, _t('script.sandbox_verify.invalid_input_still_exited_with_code_a_nonzero_exit')
    combined = (rec.get("stderr") or "") + (rec.get("stdout") or "")
    if "Traceback (most recent call last)" in combined:
        return False, _t('script.sandbox_verify.an_unhandled_traceback_was_printed_catch_it_and_provide')
    msg = (rec.get("stdout") or "").strip() or (rec.get("stderr") or "").strip()
    if not msg:
        return False, _t('script.sandbox_verify.nonzero_exit_without_any_message_the_user_cannot_tell')
    if not re.search(_t('script.sandbox_verify.error_language_pattern'), msg):
        return False, _t('script.sandbox_verify.the_message_is_not_in_english_v_delivery_to', v1=msg[:80])

    # ★ 只有进度打印、没有任何真错误提示 → 判不合格。
    #   这种脚本"非零退出了但没说为什么"，用户看到的只是"正在读取 xxx"然后就没了。
    #   原先取首行会把这种情况写成"优雅报错：正在读取 ..."，反而盖住了缺陷。
    err = _error_message(rec)
    if not err or _is_progress_line(err):
        return False, (_t('script.sandbox_verify.only_progress_messages_were_printed_such_as_reading_without'))
    return True, _t('script.sandbox_verify.graceful_error_v', v1=err[:200])


def _has_cjk(text: str) -> bool:
    """粗判是否含中文（交付对象是中文用户，报错必须看得懂）。"""
    return any("一" <= ch <= "鿿" for ch in text)


def _judge_result(info: dict, shape: str = "") -> tuple[bool, str]:
    """结果表的合格判定（★ 2026-09-28 产物契约，纯确定性）。

    本子系统的产品是【一个结果 Excel】，前端把它的每个 sheet 插进用户工作簿。
    原判据只有"退出码 0 且目录里多了任意文件"，于是只写了 csv / 日志 / 空表的脚本
    全都算通过，一路交付 —— "流程成功了但没有 Excel 或是错的文件"就是这么来的。

    形状核对刻意保守（宁可漏报不误报）：只有 add_columns 能下"行数必须等于源表"
    的强结论；其余只查"不超过源表"。误报会把一张做对了的表打回。
    """
    xs = info.get("xlsx") or []
    others = info.get("others") or []
    if not xs:
        hint = _t('script.sandbox_verify.the_output_directory_contains_only_v', v1=_t('analysis.text.list_separator').join(others[:5])) if others else ""
        return False, (_t('script.sandbox_verify.no_xlsx_result_table_was_written_to_the_directory') + hint + _t('script.sandbox_verify.the_result_must_be_one_xlsx_file_in_the'))
    if len(xs) > 1:
        return False, (_t('script.sandbox_verify.generated_v_xlsx_files_v_write_only_one_result', v1=len(xs), v2=_t('analysis.text.list_separator').join(xs[:5])))
    if info.get("open_error"):
        return False, _t('script.sandbox_verify.result_table_v_cannot_be_opened_v_use_to', v1=xs[0], v2=info['open_error'][:200])
    sheets = info.get("sheets") or []
    if not sheets:
        return False, _t('script.sandbox_verify.result_table_v_has_no_sheets', v1=xs[0])
    if sum(s.get("rows", 0) for s in sheets) == 0:
        return False, _t('script.sandbox_verify.result_table_v_is_empty_all_sheets_have_rows', v1=xs[0])
    for s in sheets:
        leaked = [c for c in s.get("columns", []) if str(c).startswith("Unnamed:")]
        if leaked:
            return False, (_t('script.sandbox_verify.sheet_v_has_unnamed_columns_v_to_excel_probably', v1=s['name'], v2=leaked[:3]))

    src_rows = info.get("src_rows", -1)
    if src_rows >= 0 and shape in ("summary", "filter", "split_sheets"):
        over = [s for s in sheets if s.get("rows", 0) > src_rows]
        if over:
            return False, (_t('script.sandbox_verify.sheet_v_has_v_rows_more_than_the_source', v1=over[0]['name'], v2=over[0]['rows'], v3=src_rows))
    if src_rows >= 0 and shape == "add_columns":
        src_cols = set(info.get("src_columns") or [])
        fit = [s for s in sheets if s.get("rows") == src_rows
               and src_cols <= {str(c).strip() for c in s.get("columns", [])}]
        if not fit:
            main = max(sheets, key=lambda s: s.get("rows", 0))
            gone = sorted(src_cols - {str(c).strip() for c in main.get("columns", [])})
            why = (_t('script.sandbox_verify.row_count_v_source_row_count_v', v1=main.get('rows'), v2=src_rows) if main.get("rows") != src_rows
                   else _t('script.sandbox_verify.original_columns_lost_v', v1=gone[:5]))
            return False, _t('script.sandbox_verify.adding_calculated_columns_must_preserve_all_original_rows_and', v1=why)

    total = sum(s.get("rows", 0) for s in sheets)
    return True, _t('script.sandbox_verify.generated_result_table_v_v_sheets_v_rows_in', v1=xs[0], v2=len(sheets), v3=total)


def _judge(rec: dict, shape: str = "") -> tuple[bool, str]:
    """按 case 判定单遍结果。shape = ScriptSpec.output_shape（real 那遍的形状核对用）。"""
    case = rec.get("case")
    if case == "real":
        if rec.get("timed_out"):
            return False, _t('script.sandbox_verify.original_file_execution_timed_out')
        if rec.get("exit_code", -1) != 0:
            err = (rec.get("stderr") or rec.get("stdout") or "").strip()
            return False, _t('script.sandbox_verify.original_file_execution_failed_exit_code_v_v', v1=rec.get('exit_code'), v2=err[:600])
        info = rec.get("result")
        if info is None:
            # 旧 harness 形态（无 result 字段）：退回"有产出文件"的旧判据
            if not rec.get("output_files"):
                return False, _t('script.sandbox_verify.original_file_execution_finished_but_produced_no_files')
            ok_msg = _t('script.sandbox_verify.execution_succeeded_and_generated_v_files', v1=len(rec['output_files']))
        else:
            ok, ok_msg = _judge_result(info, shape)
            if not ok:
                return False, _t('script.sandbox_verify.original_file_execution_succeeded_but_the_result_did_not', v1=ok_msg)
        # ★ 数据保真（2026-08-03 真机暴露）：跑通 ≠ 数据没被改坏。
        #   身份证号被 float 精度改末位、编号丢前导零，都是【静默】损坏 ——
        #   不报错、产出文件数也对，但用户拿到的表已经是错的。
        fid = rec.get("fidelity") or {}
        if fid.get("checked") and not fid.get("ok", True):
            return False, (
                _t('script.sandbox_verify.execution_succeeded_but_data_was_corrupted_v_this_is', v1=fid.get('detail', '')[:400]))
        suffix = _t('script.sandbox_verify.id_column_values_preserved') if fid.get("checked") and fid.get("ok") else ""
        return True, f"{ok_msg}{suffix}"
    # missing_col / empty
    ok, reason = _looks_graceful(rec)
    label = _t('script.sandbox_verify.file_with_a_missing_column') if case == "missing_col" else _t('script.sandbox_verify.empty_table_file')
    return ok, _t('script.sandbox_verify.v_v', v1=label, v2=reason)


def _summarize(cases: list[dict]) -> str:
    """三遍结论的可读汇总（进评审的判断依据；说明.txt 里只用一句话概括）。"""
    name = {"real": _t('script.sandbox_verify.original_file'), "missing_col": _t('script.sandbox_verify.file_with_one_column_removed'), "empty": _t('script.sandbox_verify.empty_table_with_headers_only')}
    lines = []
    for c in cases:
        flag = _t('script.sandbox_verify.passed') if c.get("passed") else _t('script.sandbox_verify.failed')
        lines.append(_t('script.sandbox_verify.v_v_v', v1=name.get(c['case'], c['case']), v2=flag, v3=c.get('verdict_reason', '')))
    return "\n".join(lines)


def _failure_feedback(cases: list[dict]) -> str:
    """把未通过的 case 拼成给 codegen 的修正信息。

    ★ 要带上 stderr 的真实 traceback —— codegen 靠它定位问题。
      只说"缺列那遍没通过"等于让 LLM 猜。
    """
    parts = []
    for c in cases:
        if c.get("passed"):
            continue
        head = f"[{c['case']}] {c.get('verdict_reason', '')}"
        detail = (c.get("stderr") or "").strip()
        if detail:
            head += _t('script.sandbox_verify.actual_error_output_v', v1=detail[:1500])
        out = (c.get("stdout") or "").strip()
        if out:
            head += _t('script.sandbox_verify.script_output_v', v1=out[:600])
        parts.append(head)
    return "\n\n".join(parts)


# ============================================================
# 节点工厂
# ============================================================

def create_sandbox_verify_node(sandbox_mgr):
    """返回三遍沙箱验证节点。

    节点签名：(state: dict) -> dict
    读取：script_code / script_spec / file_path / thread_id / sandbox_id
    写入：verify_result / verify_passed / verify_error / result_files、
          失败时 code_retry+1
    依赖注入 sandbox_mgr（DaytonaSandboxManager，与主图共用）。
    """

    def sandbox_verify_node(state: dict) -> dict:
        writer = safe_stream_writer()
        code: str = state.get("script_code") or ""
        spec: dict = state.get("script_spec") or {}
        required = spec.get("required_columns") or []
        drop_col = required[0] if required else ""

        if not code.strip():
            return {"verify_passed": False, "verify_error": _t('script.sandbox_verify.no_script_code_is_available_for_verification'),
                    "code_retry": state.get("code_retry", 0) + 1}

        writer({"type": "progress",
                "message": _t('script.sandbox_verify.sandbox_verification_original_file_missing_column_empty_table')})
        logger.info(f"sandbox_verify 开始（drop_col={drop_col!r}）")

        # ★ 沙箱准备失败是【基础设施故障】，不是脚本的错（2026-08-03 真机实测）。
        #   真机跑到一半 Daytona 的 WebSocket 掉了（"connection closed unexpectedly"、
        #   "server rejected WebSocket connection: HTTP 404"），当时的代码把它当成
        #   代码问题：code_retry 照加、加到超限还升级重生成了 skill ——
        #   拿一个完全正确的脚本去反复"修"一个根本不在脚本里的问题。
        #   现在：先重试建连（瞬时抖动多数一次就好），仍失败则**不计 code_retry**，
        #   直接终止并说明是环境问题（对齐 sandbox.create_sandbox 已有的重试思路）。
        src = None
        infra_err = ""
        for attempt in range(1, _PREPARE_RETRY + 1):
            try:
                src = _prepare_sandbox(sandbox_mgr, state, code)
                infra_err = ""
                break
            except Exception as e:  # noqa: BLE001
                infra_err = str(e)
                logger.warning(f"sandbox_verify: 沙箱准备失败（第 {attempt}/"
                               f"{_PREPARE_RETRY} 次）: {e}")
                if attempt < _PREPARE_RETRY:
                    writer({"type": "progress",
                            "message": _t('script.sandbox_verify.sandbox_connection_error_retrying_v_v', v1=attempt, v2=_PREPARE_RETRY)})
                    time.sleep(_PREPARE_BACKOFF * attempt)
        if src is None:
            logger.error(f"sandbox_verify: 沙箱准备连续失败，判为环境故障: {infra_err}")
            writer({"type": "error",
                    "message": _t('script.sandbox_verify.sandbox_infrastructure_error_the_script_could_not_be_verified', v1=infra_err[:200])})
            # ★ 不加 code_retry：这不是脚本的问题，重写代码也解决不了。
            #   置 blocked 让图走终止分支 —— 宁可如实告诉用户"环境挂了，请重试"，
            #   也不要交付一个从未被验证过的脚本。
            return {"verify_passed": False,
                    "verify_error": _t('script.sandbox_verify.sandbox_infrastructure_failure_not_a_script_issue_v', v1=infra_err),
                    "blocked": True,
                    "block_reason": _t('script.sandbox_verify.sandbox_infrastructure_error_script_verification_could_not_be_completed', v1=infra_err[:200])}

        # ★ ID 列由本地画像确定性识别后注入 harness（2026-08-03 真机暴露的 bug，
        #   见 id_columns.py）：真实那遍跑完要比对 ID 列值集合，
        #   防"跑通了但身份证号被 float 精度改了末位"这类静默损坏被三遍验证放过。
        id_cols = detect_id_columns(state.get("data_profile") or {})
        harness = build_harness(
            src_xlsx=src, src_sheet=state.get("source_sheet") or "",
            drop_col=drop_col, id_cols=id_cols)
        if id_cols:
            logger.info(f"sandbox_verify: 将检查 ID 列数据保真 {id_cols}")
        # 三遍串行 + 变体合成，总耗时上限给单遍的 3 倍再加 60s 余量
        total_timeout = script_config.verify_timeout * 3 + 60
        # truncate_stdout=False：结果 JSON 里带 base64 产物，截断会让解码失败
        # （ANN 侧 _fetch_file_b64 踩过这个坑）
        res = sandbox_mgr.run_code(harness, timeout=total_timeout, truncate_stdout=False)

        parsed = _parse_harness_output(res.stdout or "")
        if parsed is None:
            err = (res.stderr or "")[:1500] or (res.stdout or "")[-1500:]
            logger.error(f"sandbox_verify: harness 未返回结果 JSON: {err[:300]}")
            return {"verify_passed": False,
                    "verify_error": _t('script.sandbox_verify.sandbox_verification_could_not_be_completed_results_could_not', v1=err),
                    "code_retry": state.get("code_retry", 0) + 1}

        if parsed.get("harness_error"):
            logger.error(f"sandbox_verify: {parsed['harness_error'][:300]}")
            return {"verify_passed": False,
                    "verify_error": _t('script.sandbox_verify.verification_preparation_failed_v', v1=parsed['harness_error'][:800]),
                    "code_retry": state.get("code_retry", 0) + 1}

        # ---- 判定每一遍 ----
        shape = spec.get("output_shape") or ""
        cases = parsed.get("cases", [])
        for rec in cases:
            ok, reason = _judge(rec, shape)
            rec["passed"] = ok
            rec["verdict_reason"] = reason

        got = {c["case"] for c in cases}
        missing_cases = VERIFY_CASES - got
        all_passed = bool(cases) and not missing_cases and all(c["passed"] for c in cases)
        # ★★ 能不能交付只看 real 那遍（2026-09-28 定位收窄，见 models.BLOCKING_CASES）。
        #   缺列/空表两遍不过只进 verify_result 留痕 + 评审参考，不烧重试、不挡交付。
        real = next((c for c in cases if c["case"] == "real"), None)
        result_files = parsed.get("result_files") or {}
        result_ok = bool(real and real["passed"] and len(result_files) == 1)
        if real and real["passed"] and len(result_files) != 1:
            # 判定合格却没取回（取回异常）—— 不能当成功，否则又是"成功了但没表"
            real["passed"] = False
            real["verdict_reason"] = _t('script.sandbox_verify.the_result_table_passed_checks_but_could_not_be')
        result_xlsx = next(iter(result_files)) if result_ok else ""
        result_sheets = ([{"name": s["name"], "rows": s["rows"], "cols": s["cols"]}
                          for s in (real.get("result") or {}).get("sheets", [])]
                         if result_ok else [])

        verify_result = {
            "cases": cases,
            "all_passed": all_passed,
            "result_ok": result_ok,
            "result_xlsx": result_xlsx,
            "result_sheets": result_sheets,
            # ★ 只有 result_ok 才带产物：不合格的产物不能流到交付（原先失败也保留，
            #   配合"全局耗尽转评审"那条路，就能把没验过的结果交出去）
            "result_files": result_files if result_ok else {},
            "summary": _summarize(cases),
        }
        event_cases = [{"case": c["case"], "passed": c["passed"],
                        "blocking": c["case"] in BLOCKING_CASES,
                        "reason": c["verdict_reason"]} for c in cases]

        if result_ok:
            soft_failed = [c["case"] for c in cases if not c["passed"]]
            if soft_failed:
                logger.warning(f"sandbox_verify: 结果表合格，健壮性未过 {soft_failed}（不阻断）")
            else:
                logger.info("sandbox_verify: 三遍全过")
            writer({"type": "script_verified", "all_passed": all_passed,
                    "result_ok": True, "result_xlsx": result_xlsx,
                    "result_sheets": result_sheets, "cases": event_cases,
                    "output_files": [result_xlsx],
                    "message": (_t('script.sandbox_verify.all_three_verification_runs_passed_original_missing_column_empty') if all_passed else
                                _t('script.sandbox_verify.the_result_table_was_generated_and_passed_checks_invalid'))})
            return {"verify_result": verify_result, "verify_passed": True,
                    "verify_error": "", "result_files": verify_result["result_files"]}

        # real 没过：只把 real 的失败喂给 codegen（健壮性问题这一轮不追究，先把表做对）
        feedback = _failure_feedback([real] if real else cases)
        if missing_cases:
            feedback = (_t('script.sandbox_verify.these_verification_runs_were_not_executed_v', v1=sorted(missing_cases)) + feedback).strip()
        logger.warning(f"sandbox_verify: 结果表不合格 — {(real or {}).get('verdict_reason', '')[:200]}")
        writer({"type": "script_verified", "all_passed": False, "result_ok": False,
                "result_xlsx": "", "result_sheets": [], "cases": event_cases,
                "message": _t('script.sandbox_verify.the_result_table_did_not_pass_checks_regenerating_the')})
        return {"verify_result": verify_result, "verify_passed": False,
                "verify_error": feedback,
                "result_files": {},
                "code_retry": state.get("code_retry", 0) + 1}

    return sandbox_verify_node


# ============================================================
# 沙箱准备与输出解析
# ============================================================

def _prepare_sandbox(sandbox_mgr, state: dict, code: str) -> str:
    """建目录、写脚本、确保数据已上传。返回沙箱内的源数据路径。"""
    sandbox_mgr.run_code(
        f"import os; os.makedirs({_SANDBOX_DIR!r}, exist_ok=True); print('ok')",
        timeout=30)

    # 写脚本：base64 中转，避免源码里的引号/反斜杠/中文在字符串拼接时被破坏
    b64 = base64.b64encode(code.encode("utf-8")).decode()
    writer_code = (
        "import base64\n"
        f"open({_SANDBOX_SCRIPT!r}, 'wb').write(base64.b64decode({b64!r}))\n"
        "print('script written')"
    )
    r = sandbox_mgr.run_code(writer_code, timeout=60)
    if "script written" not in (r.stdout or ""):
        raise RuntimeError(_t('script.sandbox_verify.could_not_write_the_script_to_the_sandbox_v', v1=(r.stderr or r.stdout or '')[:300]))

    # 源数据：主图 profiling 已上传过就复用；独立测试子系统时补传
    local = state.get("file_path") or ""
    name = (local.replace("\\", "/").rsplit("/", 1)[-1]) or "data.xlsx"
    remote = f"{_SANDBOX_DIR}/{name}"
    exists = sandbox_mgr.run_code(
        f"import os; print('YES' if os.path.exists({remote!r}) else 'NO')", timeout=30)
    if "NO" in (exists.stdout or "") and local:
        sandbox_mgr.upload_file(local, remote)
    return remote


def _parse_harness_output(stdout: str) -> dict | None:
    """从 stdout 里按标记取出结果 JSON。

    不用"取最后一行"：harness 之前可能有 pip / pandas 的告警输出，
    之后也可能有沙箱自己追加的东西。靠标记定位最稳。
    """
    if _MARK not in stdout:
        return None
    tail = stdout.split(_MARK, 1)[1].strip()
    if not tail:
        return None
    # 标记后的第一个 JSON 对象（可能后面还跟别的输出）
    for candidate in (tail, tail.splitlines()[0] if tail.splitlines() else ""):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            continue
    # 兜底：找第一个 { 到最后一个 } 之间
    if "{" in tail and "}" in tail:
        try:
            obj = json.loads(tail[tail.index("{"):tail.rindex("}") + 1])
            return obj if isinstance(obj, dict) else None
        except (json.JSONDecodeError, ValueError):
            return None
    return None

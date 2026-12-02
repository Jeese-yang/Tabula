"""deliver 节点 —— 组装交付物（确定性，不调 LLM）。

README §七：**统一交一个 zip**（oneshot/tool 二分已取消）。

output/{tid}/script/
  {脚本名}.py           脚本单文件（zip 打不出来时的降级交付）
  result/               真实文件那遍跑出的结果（从 state["result_files"] 的 base64 还原）
  说明.txt
  {脚本名}.zip          ★ 主交付物，把上面几样打进去

★★ 2026-08-03 精简（用户决策）：原先还有 `运行.bat` 与 `requirements.txt`，
   `使用说明.md` 是一份带九个小节的长文档，**第三节就是"⚠️ 运行前提：需要本机安装 Python"**。
   问题不在"提了 Python"，而在**把装 Python 摆成了整个交付物的前提** ——
   而 `result/` 里的结果根本不需要装任何东西就能打开。信息顺序反了。
   现在只留 `result/` + `.py` + 十几行的 `说明.txt`，顺序是
   **结果在哪 → 想以后自己重复跑再看依赖**。
   `运行.bat` 一并砍掉：不做便携 Python 的话，它里面必然要有 `where python` 检查和
   首次 `pip install`，那正是"把装环境摆在最前面"的另一种形态。
   `requirements.txt` 就 pandas/openpyxl 两行，并进 `说明.txt` 的一行 pip 命令里。

两条硬要求（原第 1 条已被上面的精简取代）：
1. **降级留痕**：评审没过但脚本能跑时仍交付，但产物里必须看得出有问题
   （对齐预测侧 invalid_input 的 force 分支决策）。`说明.txt` 是 zip 里
   **唯一**的长期留痕处 —— `script_delivered` 事件关掉聊天窗口就没了。
   所以警告块必须在文件**开头**（用户不会翻到末尾）。
2. **失败降级**：zip 打不出来，至少把 .py 和结果文件单独交出去，别啥都不给。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import base64
import os
import zipfile
from datetime import datetime
from pathlib import Path

from loguru import logger

from .._util import safe_stream_writer


# ============================================================
# 文本产物模板
# ============================================================

_README_TEMPLATE = _t('script.deliver.degraded_block_results_ready_to_open_result_line_double')

# ★ 降级警告必须在文件【开头】：`说明.txt` 是 zip 里唯一的长期留痕处
#   （script_delivered 事件关掉聊天窗口就没了），放末尾等于没写。
# ★ "未通过完整评审" 这几个字是 GET /script/artifact 判 degraded 的依据，改措辞要同步 main.py。
_DEGRADED_BLOCK = _t('script.deliver.this_result_has_not_passed_full_review_please_check')


def _robust_line(verify: dict) -> str:
    """说明里关于"异常输入"的那句 —— 按缺列/空表两遍的真实结论写，不写没验证过的承诺。

    ★ 2026-09-28 起这两遍不阻断交付，所以可能没过；原先写死"交付前已用这三种输入实测过"，
      没过时就是一句假话。
    """
    soft = [c for c in verify.get("cases", []) if c.get("case") in ("missing_col", "empty")]
    if soft and all(c.get("passed") for c in soft):
        return (_t('script.deliver.if_columns_are_missing_the_table_is_empty_or'))
    if soft:
        return (_t('script.deliver.handling_of_invalid_input_such_as_missing_columns_or'))
    return ""


# ============================================================
# 节点工厂
# ============================================================

def create_deliver_node():
    """返回交付组装节点（确定性，不调 LLM）。

    节点签名：(state: dict) -> dict
    读取：script_code / script_spec / result_files /
          script_review / review_passed / thread_id
    写入：deliver_result、degraded
    """

    def deliver_node(state: dict) -> dict:
        writer = safe_stream_writer()
        thread_id = str(state.get("thread_id", "unknown"))
        spec: dict = state.get("script_spec") or {}
        review: dict = state.get("script_review") or {}
        code: str = state.get("script_code") or ""
        result_files: dict = state.get("result_files") or {}

        # 降级判定：评审没过（但能走到这里说明脚本本身可用，见 after_review_router）
        degraded = not bool(state.get("review_passed"))
        issues = (review.get("issues") or [])
        if degraded and review.get("suggestion"):
            issues = issues + [review["suggestion"]]
        degraded_note = _t('analysis.text.semicolon').join(issues[:5]) if degraded else ""

        script_stem = spec.get("script_name") or "process_excel"
        script_file = f"{script_stem}.py"

        writer({"type": "progress", "message": _t('script.deliver.assembling_the_deliverables')})
        logger.info(f"deliver 开始（degraded={degraded}, "
                    f"结果文件 {len(result_files)} 个）")

        out_dir = Path("output") / thread_id / "script"
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.error(f"deliver: 创建输出目录失败: {e}")
            writer({"type": "error", "message": _t('script.deliver.could_not_create_the_delivery_directory_v', v1=e)})
            return {"deliver_result": _empty_result(degraded, degraded_note),
                    "degraded": degraded}

        # ---- 1. 脚本单文件 ----
        script_path = out_dir / script_file
        try:
            script_path.write_text(code, encoding="utf-8")
        except OSError as e:
            logger.error(f"deliver: 写脚本失败: {e}")
            script_path = None

        # ---- 2. 结果文件（base64 还原）----
        result_dir = out_dir / "result"
        result_paths: list[str] = []
        if result_files:
            try:
                result_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                logger.warning(f"deliver: 创建 result 目录失败: {e}")
            for rel, b64 in result_files.items():
                # 沙箱里的相对路径可能带子目录，也可能是 Windows 风格反斜杠 —— 统一后按相对路径落盘。
                safe_rel = str(rel).replace("\\", "/").lstrip("/")
                # 防目录穿越：拒绝 .. 段（沙箱里的路径理论上可信，但便宜的保险值得做）
                if ".." in safe_rel.split("/"):
                    logger.warning(f"deliver: 跳过可疑路径 {rel}")
                    continue
                target = result_dir / safe_rel
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(base64.b64decode(b64))
                    result_paths.append(str(target))
                except (OSError, ValueError) as e:
                    logger.warning(f"deliver: 还原结果文件 {rel} 失败: {e}")

        # ---- 2b. ★ 交付闸（2026-09-28）：结果表落盘并能打开，才算交付 ----
        #   原先 result 为空也照发 script_delivered（"本次没有取回结果文件，只交付脚本"）——
        #   前端收到的是"成功"，却没有能插进工作簿的表。现在没有表就是失败。
        xlsx_paths = [p for p in result_paths if p.lower().endswith(".xlsx")]
        result_sheets = _read_sheets(xlsx_paths[0]) if len(xlsx_paths) == 1 else []
        if not result_sheets:
            why = (_t('script.deliver.no_result_table_was_retrieved') if not xlsx_paths else
                   _t('script.deliver.incorrect_number_of_result_tables_v', v1=len(xlsx_paths)) if len(xlsx_paths) != 1 else
                   _t('script.deliver.the_saved_result_table_cannot_be_opened_or_is'))
            logger.error(f"deliver: {why}，不交付")
            writer({"type": "error", "message": _t('script.deliver.could_not_generate_the_result_table_v', v1=why)})
            return {"deliver_result": _empty_result(degraded, degraded_note),
                    "degraded": degraded, "blocked": True,
                    "block_reason": _t('script.deliver.could_not_generate_the_result_table_v', v1=why)}
        result_xlsx_path = Path(xlsx_paths[0])
        result_rel = os.path.relpath(result_xlsx_path, result_dir).replace("\\", "/")

        # ---- 3. 说明.txt（十几行，结果优先）----
        # ★ 原先这里还写 requirements.txt 与 运行.bat，2026-08-03 一并砍掉（见模块 docstring）。
        #   pip 依赖并进说明里的一行命令；标准库要过滤掉，写进去 pip 会报找不到包。
        deps = spec.get("deps") or ["pandas", "openpyxl"]
        third_party = [d for d in deps if d not in _STDLIB] or ["pandas", "openpyxl"]

        readme_path = out_dir / "说明.txt"
        degraded_block = _DEGRADED_BLOCK.format(
            issues="\n".join(f"  - {i}" for i in issues[:5])) if degraded else ""
        result_line = _t('script.deliver.result_table_result_v_generated_using_your_uploaded_data', v1=result_rel)
        result_list = (_t('script.deliver.sheets_included') + "\n".join(
            _t('script.deliver.v_v_rows_v_columns', v1=s['name'], v2=s['rows'], v3=s['cols']) for s in result_sheets) + "\n"
            if result_sheets else "")
        try:
            readme_path.write_text(_README_TEMPLATE.format(
                script_file=script_file,
                degraded_block=degraded_block,
                task_summary=spec.get("task_summary", _t('script.deliver.no_description')),
                required_columns=_t('analysis.text.list_separator').join(spec.get("required_columns", []))
                                 or _t('script.deliver.no_special_requirements'),
                pip_deps=" ".join(third_party),
                result_line=result_line,
                result_list=result_list,
                sheet_arg=(f' --sheet "{state["source_sheet"]}"'
                           if state.get("source_sheet") else ""),
                robust_line=_robust_line(state.get("verify_result") or {}),
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            # ★ utf-8-sig：Windows 记事本按本地代码页猜编码，无 BOM 的 UTF-8 中文会显示成乱码。
            #   .txt 不像 .md 有编辑器兜底，用户多半就是双击用记事本打开。
            ), encoding="utf-8-sig")
        except OSError as e:
            logger.warning(f"deliver: 写说明失败: {e}")
            readme_path = None

        # ---- 4. 打 zip（主交付物）----
        zip_path = out_dir / f"{script_stem}.zip"
        zip_failed = False
        try:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                if script_path and script_path.exists():
                    zf.write(script_path, script_file)
                if readme_path and Path(readme_path).exists():
                    zf.write(readme_path, "说明.txt")
                for p in result_paths:
                    arc = "result/" + os.path.relpath(p, result_dir).replace("\\", "/")
                    zf.write(p, arc)
            logger.info(f"deliver: zip 已生成 {zip_path}")
        except (OSError, zipfile.BadZipFile) as e:
            # 降级：zip 打不出来也要把 .py 和结果交出去（README §七）
            zip_failed = True
            logger.warning(f"deliver: zip 打包失败（{e}），降级为单文件交付")
            writer({"type": "progress",
                    "message": _t('script.deliver.could_not_create_the_zip_archive_the_script_and')})

        result = {
            "zip_path": "" if zip_failed else str(zip_path),
            "script_path": str(script_path) if script_path else "",
            "result_paths": result_paths,
            "result_xlsx": str(result_xlsx_path),
            "result_sheets": result_sheets,
            "readme_path": str(readme_path) if readme_path else "",
            "degraded": degraded,
            "degraded_note": degraded_note,
            "zip_failed": zip_failed,
        }

        base = f"/output/{thread_id}/script"
        writer({"type": "script_delivered",
                "review_passed": not degraded,   # ★ 前端据此显示降级提示
                "degraded": degraded,
                "degraded_note": degraded_note,
                # ★ 主交付物：前端把它的每个 sheet 插进用户当前工作簿
                "result_xlsx": f"{base}/result/{result_rel}",
                "result_sheets": result_sheets,
                "source_sheet": state.get("source_sheet") or "",
                "zip": f"{base}/{script_stem}.zip" if not zip_failed else "",
                "script": f"{base}/{script_file}",
                "result_count": len(result_paths),
                "zip_failed": zip_failed,
                "message": (_t('script.deliver.the_result_table_is_ready_full_review_was_not')
                            if degraded else _t('script.deliver.the_result_table_is_ready'))})
        return {"deliver_result": result, "degraded": degraded}

    return deliver_node


# 标准库（不写进说明里的 pip 命令 —— pip 装不了这些，照抄会直接报错）
_STDLIB = frozenset({
    "os", "sys", "json", "re", "pathlib", "argparse", "math", "collections",
    "csv", "decimal", "itertools", "datetime", "shutil", "typing", "functools",
})


def _read_sheets(path: str) -> list[dict]:
    """宿主机上复核结果表：能打开、至少一个 sheet 有数据。返回 [{name, rows, cols}]，不合格返回 []。

    沙箱里已经核对过一次；这里再读一次是因为 base64 往返、落盘都可能出错，
    而前端拿的是**这一份**。读失败 = 前端插 sheet 会失败，不能当交付成功。
    """
    try:
        import pandas as pd

        books = pd.read_excel(path, sheet_name=None, engine="openpyxl")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver: 结果表打不开 {path}: {e}")
        return []
    sheets = [{"name": str(n), "rows": int(len(df)), "cols": int(len(df.columns))}
              for n, df in books.items()]
    return sheets if any(s["rows"] > 0 for s in sheets) else []


def _empty_result(degraded: bool, note: str) -> dict:
    return {"zip_path": "", "script_path": "", "result_paths": [],
            "result_xlsx": "", "result_sheets": [],
            "readme_path": "", "degraded": degraded, "degraded_note": note,
            "zip_failed": True}

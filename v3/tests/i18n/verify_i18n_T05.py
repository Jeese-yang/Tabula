"""Offline checks for the T05 Excel script skill translation.

Run: PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.i18n.verify_i18n_T05
Reads only the paired skills; all example Excel I/O uses synthetic temporary files.
No application/service imports, credentials, API calls, registry, or memory access.
"""
from __future__ import annotations

import ast
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch
from v3.tests.i18n.verify_i18n_T12 import expected_headings, actual_headings, english_title, english_contract, skill_baseline_bytes


SKILLS = Path(__file__).resolve().parents[2] / "skills"
ZH_SHA256 = "f6e3f0909d0bce6f2bdb517a334a358b60aa5aca7f4e27c717cdd5e44b87c7df"
CJK = re.compile(
    "[\u2e80-\u2fdf\u3040-\u30ff\u3100-\u312f\u3130-\u318f"
    "\u31a0-\u31bf\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
    "\u1100-\u11ff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff"
    "\uff66-\uff9f\U0001b000-\U0001b16f\U00020000-\U000323af]"
)
HEADING = re.compile(r"^#{1,6} ")
CONTRACT = re.compile(r"^\s*# (?:选定列|选定方案|Selected columns|Selected plan):")
# T05 explicitly preserves filenames. Also retain the existing directory default
# rather than implicitly migrating an output path in a translation.
PATH_LITERALS = (
    "各部门数据.xlsx", "数据.xlsx", "脚本.py", "文件.xlsx", "脚本名.py",
    "新文件.xlsx", "输出结果",
)
COLUMNS = {
    "部门": "department", "客户身份证号": "customer_id_number",
    "订单编号": "order_number", "金额": "amount", "利润": "profit",
    "利润率": "profit_margin", "日期": "date",
}
LITERALS = {
    **COLUMNS, "_计算": "_calculated", "未命名": "Unnamed", "、": ", ",
    "输出结果": "输出结果", "各部门数据.xlsx": "各部门数据.xlsx",
    "（": " (", "」。": "'.", "」）": "')",
}


def english_name(value: str) -> str:
    for original in sorted(COLUMNS, key=len, reverse=True):
        value = value.replace(original, COLUMNS[original])
    return value.replace("_计算", "_calculated")


def without_paths(value: str) -> str:
    for literal in sorted(PATH_LITERALS, key=len, reverse=True):
        value = value.replace(literal, "")
    return value


def sections(text: str):
    headings, contracts, body, blocks, fences, layout = [], [], [], [], [], []
    current = None
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fences.append(line)
            layout.append(line)
            if current is None:
                current = []
            else:
                blocks.append("\n".join(current))
                current = None
        elif current is not None:
            current.append(line)
            if CONTRACT.match(line):
                contracts.append(line)
            else:
                body.append((number, line))
        else:
            if CONTRACT.match(line):
                contracts.append(line)
                layout.append(line)
            elif HEADING.match(line):
                headings.append(line)
                layout.append(line)
            else:
                body.append((number, line))
                if line.startswith("|"):
                    layout.append("|" * line.count("|"))
                elif match := re.match(r"^\s*- ", line):
                    layout.append(match.group())
                else:
                    layout.append("text" if line else "blank")
    assert current is None, "Unclosed Markdown fence"
    return headings, contracts, body, blocks, fences, layout


def compare_python(source, translated, location="root"):
    """Protect every AST field except explicitly translated text/column literals."""
    assert type(source) is type(translated), (location, type(source), type(translated))
    if isinstance(source, ast.Constant) and isinstance(source.value, str):
        original, english = source.value, translated.value
        assert isinstance(english, str), location
        if original in LITERALS:
            assert english == LITERALS[original], (location, original, english)
        elif CJK.search(original):
            assert english and not CJK.search(without_paths(english)), (location, english)
            # Protect filenames embedded in docstrings/help text too.
            for literal in PATH_LITERALS:
                # A standalone help label such as "output directory" is prose.
                if original != literal:
                    assert original.count(literal) == english.count(literal), (location, literal)
        else:
            assert original == english, (location, original, english)
    elif isinstance(source, ast.AST):
        for field, value in ast.iter_fields(source):
            compare_python(value, getattr(translated, field), f"{location}.{field}")
    elif isinstance(source, list):
        assert len(source) == len(translated), (location, "Length changed")
        for index, (left, right) in enumerate(zip(source, translated)):
            compare_python(left, right, f"{location}[{index}]")
    else:
        assert source == translated, (location, source, translated)


def splice(blocks: list[str], shape: int) -> str:
    if shape == 0:
        return blocks[0]
    tree = ast.parse(blocks[0])
    node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == "process")
    lines = blocks[0].splitlines()
    return "\n".join(lines[:node.lineno - 1] + [blocks[shape]] + lines[node.end_lineno:])


def run_script(code: str, argv: list[str], workdir: Path, pd):
    """Execute the actual CLI entry point in-process with isolated argv and cwd."""
    output, errors = io.StringIO(), io.StringIO()
    namespace = {"__name__": "__main__", "__file__": str(workdir / "split_by_dept.py")}
    previous = Path.cwd()
    exit_code = 0
    excel_file_type = pd.ExcelFile
    opened = []

    def excel_file(*args, **kwargs):
        book = excel_file_type(*args, **kwargs)
        opened.append(book)
        return book

    try:
        os.chdir(workdir)
        with patch.object(sys, "argv", ["split_by_dept.py", *argv]), \
                patch.object(pd, "ExcelFile", side_effect=excel_file), \
                redirect_stdout(output), redirect_stderr(errors):
            try:
                exec(compile(code, "<T05 example>", "exec"), namespace)
            except SystemExit as error:
                exit_code = error.code
    finally:
        # The unchanged source leaves ExcelFile open on early exits. Close the
        # actual readers in the harness so Windows can remove temporary fixtures.
        for book in opened:
            book.close()
        os.chdir(previous)
    return exit_code, output.getvalue(), errors.getvalue()


def verify_pair(zh_blocks, en_blocks, case, temporary, pd):
    """Compare results and independently check what each case is meant to protect."""
    label, shape, data, mode = case
    results = []
    for language, blocks in (("zh", zh_blocks), ("en", en_blocks)):
        workdir = temporary / label / language
        workdir.mkdir(parents=True)
        frame = pd.DataFrame(data)
        if language == "en":
            frame = frame.rename(columns=english_name)
        input_path = workdir / "input.xlsx"
        argv = [str(input_path), "--out", str(workdir / "out")]
        if mode in {"multi", "bad_sheet"}:
            with pd.ExcelWriter(input_path) as writer:
                pd.DataFrame({"unrelated": [1]}).to_excel(writer, sheet_name="Previous", index=False)
                frame.to_excel(writer, sheet_name="Source", index=False)
            argv += ["--sheet", "Source" if mode == "multi" else "Absent"]
        elif mode == "corrupt":
            input_path.write_bytes(b"not an Excel workbook")
        elif mode != "not_found":
            frame.to_excel(input_path, index=False)
        if mode == "no_args":
            argv = []
        elif mode == "help":
            argv = ["--help"]
        elif mode == "default":
            argv = [str(input_path)]
        code, stdout, stderr = run_script(splice(blocks, shape), argv, workdir, pd)
        success = mode in {"normal", "multi", "default", "help"}
        assert code == (0 if success else 1), (language, code, stdout, stderr)
        assert stdout.strip() and not stderr, (language, stdout, stderr)
        assert "Traceback" not in stdout + stderr, (language, stdout, stderr)
        if language == "en":
            assert not CJK.search(without_paths(stdout + stderr)), stdout + stderr
        out_dir = workdir / ("输出结果" if mode == "default" else "out")
        files = sorted(out_dir.iterdir()) if out_dir.exists() else []
        if not success or mode == "help":
            assert not files, files
            if mode in {"no_args", "help"}:
                assert "python" in stdout, stdout
            if mode == "bad_sheet":
                assert "Previous" in stdout and "Source" in stdout, stdout
            if mode == "missing_columns":
                assert "observed_column" in stdout, stdout
            results.append((code, None))
            continue
        assert [p.name for p in files] == ["各部门数据.xlsx"], files
        id_column = "客户身份证号" if language == "zh" else "customer_id_number"
        sheets = pd.read_excel(files[0], sheet_name=None, dtype={id_column: str,
                              "订单编号" if language == "zh" else "order_number": str})
        assert sheets and all(not df.empty for df in sheets.values()), sheets
        assert all(len(name) <= 31 and not re.search(r"[\\/:*?\[\]]", name) for name in sheets), sheets.keys()
        assert all(not str(c).startswith("Unnamed:") for df in sheets.values() for c in df.columns)
        normalized = {
            "Unnamed" if name == "未命名" else name: df.rename(columns=english_name)
            for name, df in sheets.items()
        }
        if shape == 0:
            assert sum(len(df) for df in normalized.values()) == len(frame), normalized
            if label == "split":
                assert set(normalized) == {"Sales", "CD", "L" * 31, "L" * 29 + "_2", "Unnamed"}
                combined = pd.concat(normalized.values())
                assert set(combined["customer_id_number"]) == set(data["客户身份证号"])
                assert set(combined["order_number"]) == set(data["订单编号"])
        elif shape == 1:
            result = next(iter(normalized.values())).set_index("department")
            assert list(result.columns) == ["amount_sum", "amount_count"], result
            # Preserve the existing coercion: '1,200' becomes NaN, not 1200.
            assert result.loc["Sales"].tolist() == [300, 1], result
            assert result.loc["Tech"].tolist() == [45, 2], result
        elif shape == 2:
            result = next(iter(normalized.values()))
            original_columns = [english_name(c) for c in data]
            added = "profit_margin_calculated" if "profit_margin" in original_columns else "profit_margin"
            assert list(result.columns) == original_columns + [added], result.columns
            assert len(result) == 4 and pd.isna(result.loc[1, added]), result
            assert result[added].dropna().tolist() == [0.1, 0, 0.2], result
            if "profit_margin" in original_columns:
                assert result["profit_margin"].tolist() == [9, 8, 7, 6], result
        else:
            result = next(iter(normalized.values()))
            assert len(result) == 2, result
            assert set(result["customer_id_number"]) == {"110101199003078888", "0012345"}, result
            latest = result.set_index("customer_id_number").loc["110101199003078888"]
            assert latest["amount"] == 1, result
        results.append((code, normalized))
    assert results[0][0] == results[1][0], label
    if results[0][1] is not None:
        assert results[0][1].keys() == results[1][1].keys(), label
        for name, frame in results[0][1].items():
            pd.testing.assert_frame_equal(frame, results[1][1][name])


def main() -> int:
    passed = failed = 0

    def check(label, action):
        nonlocal passed, failed
        try:
            action()
        except Exception as error:
            failed += 1
            print(f"FAIL {label}: {type(error).__name__}: {error}")
        else:
            passed += 1
            print(f"PASS {label}")

    def require(condition, detail=""):
        assert condition, detail

    source_path = SKILLS / "script_excel_tool.md"
    english_path = SKILLS / "en/script_excel_tool.md"
    check("paired files and unchanged filename", lambda: require(source_path.is_file() and english_path.is_file()))
    if not source_path.is_file() or not english_path.is_file():
        return 1
    check("Chinese baseline preserved", lambda: require(hashlib.sha256(skill_baseline_bytes(source_path, 'zh')).hexdigest() == ZH_SHA256))
    zh_text, en_text = source_path.read_text(encoding="utf-8"), english_path.read_text(encoding="utf-8")
    zh, en = sections(zh_text), sections(en_text)
    check("all Markdown headings translated in order", lambda: require(expected_headings(zh_text) == actual_headings(en_text)))
    check("complete selection contract lines translated", lambda: require([english_contract(line) for line in zh[1]] == en[1]))
    check("four Python blocks and fences unchanged", lambda: require(zh[4] == en[4] and len(en[3]) == 4))
    expected_layout = [line.split(' ',1)[0] + ' ' + english_title(line.split(' ',1)[1]) if HEADING.match(line) else line for line in zh[5]]
    check("paragraph/list/table layout unchanged", lambda: require(expected_layout == en[5]))
    residual = [(n, line) for n, line in en[2] if CJK.search(without_paths(line))]
    check("English body and code except fixed paths/contracts", lambda: require(not residual, residual))
    file_pattern = r"[\w.-]+\.(?:py|xlsx|xls|txt)\b"
    check("all mentioned filenames unchanged and in order", lambda: require(
        re.findall(file_pattern, zh_text) == re.findall(file_pattern, en_text)))
    check("inline APIs, arguments and commands unchanged", lambda: require(
        re.findall(r"(?<!`)`([^`\n]+)`(?!`)", zh_text) == re.findall(r"(?<!`)`([^`\n]+)`(?!`)", en_text)))
    for index, (left, right) in enumerate(zip(zh[3], en[3]), 1):
        check(f"block {index}: Python AST and computational constants unchanged",
              lambda left=left, right=right: compare_python(ast.parse(left), ast.parse(right)))

    import pandas as pd

    simple = {"部门": ["Sales", None, "Tech"], "金额": [1, 2, 3]}
    ratio = {"部门": ["A", "B", "C", "D"], "利润": [10, 20, 0, 5], "金额": [100, 0, 50, 25]}
    cases = [
        ("split", 0, {"部门 ": ["Sales", None, "C:D", "L" * 31 + "A", "L" * 31 + "B", "/"],
                      "客户身份证号": ["110101199003078888", "0012345", "003", "004", "005", "006"],
                      "订单编号": ["0001", "0002", "0003", "0004", "0005", "0006"],
                      "金额": [1, 2, 3, 4, 5, 6]}, "normal"),
        ("summary", 1, {"部门": ["Sales", None, "Tech", "Tech"], "金额": ["1,200", "300", "40", "5"]}, "normal"),
        ("calculated_column", 2, ratio, "normal"),
        ("existing_column", 2, {**ratio, "利润率": [9, 8, 7, 6]}, "normal"),
        ("deduplication", 3, {"部门": ["Sales", "Sales", "Tech"],
                              "客户身份证号": ["110101199003078888", "110101199003078888", "0012345"],
                              "日期": ["2026-03-01", "2026-01-01", "2026-02-01"], "金额": [1, 2, 3]}, "normal"),
        ("selected_sheet", 0, simple, "multi"),
        ("default_directory", 0, simple, "default"),
        ("missing_columns", 0, {"observed_column": [1]}, "missing_columns"),
        ("empty_table", 0, {"部门": [], "金额": []}, "empty"),
        ("no_arguments", 0, simple, "no_args"),
        ("missing_file", 0, simple, "not_found"),
        ("invalid_workbook", 0, simple, "corrupt"),
        ("missing_sheet", 0, simple, "bad_sheet"),
        ("command_help", 0, simple, "help"),
    ]
    with tempfile.TemporaryDirectory(prefix="verify_i18n_T05_") as directory, \
            patch("socket.create_connection", side_effect=AssertionError("Offline verification")):
        for case in cases:
            check(f"paired runtime: {case[0]}", lambda case=case: verify_pair(zh[3], en[3], case, Path(directory), pd))

    print(f"T05: {passed} passed / {failed} failed; {len(cases)} paired runtime cases (four shapes).")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

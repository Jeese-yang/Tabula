"""确定性语法检查工具 — 不依赖 LLM"""
import ast
import re
from typing import TypedDict


class CheckResult(TypedDict):
    """检查结果"""
    valid: bool
    errors: list[str]


def ast_syntax_check(code: str) -> CheckResult:
    """AST 语法检查"""
    errors = []

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        errors.append(f"语法错误 (行 {e.lineno}): {e.msg}")
        return {"valid": False, "errors": errors}

    # 检查危险操作
    #
    # 精确匹配调用结构，避免子串误伤：
    # - 内置危险函数按“裸名字调用”识别（ast.Name），如 eval(...) / exec(...) / __import__(...)。
    #   对象方法调用（ast.Attribute）如 model.eval() / df.eval() 不在此列 —— 否则会与
    #   内评审强制要求的 model.eval() 相矛盾，造成 codegen 死循环。
    # - 危险模块调用按完整点号路径识别，如 os.system(...) / subprocess.run(...)，
    #   用等值或前缀匹配而非子串包含。
    dangerous_builtins = {"eval", "exec", "__import__"}
    dangerous_paths = ("os.system", "subprocess")

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            # 裸名字调用：eval(...) / exec(...) / __import__(...)
            if isinstance(func, ast.Name) and func.id in dangerous_builtins:
                errors.append(f"安全检查失败: 禁止调用 {func.id}")
                continue
            # 点号路径调用：os.system(...) / subprocess.xxx(...)
            func_name = ast.unparse(func) if hasattr(ast, "unparse") else ""
            if any(func_name == p or func_name.startswith(p + ".") for p in dangerous_paths):
                errors.append(f"安全检查失败: 禁止调用 {func_name}")

    return {"valid": len(errors) == 0, "errors": errors}


def column_reference_check(code: str, data_schema: dict) -> CheckResult:
    """检查代码中引用的列名是否存在于数据中"""
    errors = []

    # 提取真实列名
    valid_columns = set()
    for col_info in data_schema.get("columns", []):
        valid_columns.add(col_info["name"])

    if not valid_columns:
        # 没有 schema 信息，跳过检查
        return {"valid": True, "errors": []}

    # 提取代码中的列名引用
    # 匹配: df['xxx'], df["xxx"], df[['xxx', 'yyy']]
    patterns = [
        r"""df\[['"](.+?)['"]\]""",  # df['col']
        r"""df\[\[(.+?)\]\]""",       # df[['col1', 'col2']]
    ]

    referenced = set()
    for pattern in patterns:
        matches = re.findall(pattern, code)
        for match in matches:
            # 处理多列情况: 'col1', 'col2'
            cols = re.findall(r"""['"](.+?)['"]""", match)
            referenced.update(cols)

    # 检查不存在的列名
    invalid = referenced - valid_columns
    if invalid:
        errors.append(
            f"列名不存在: {invalid}\n"
            f"可用列名: {valid_columns}"
        )

    return {"valid": len(errors) == 0, "errors": errors}


def check_code(code: str, data_schema: dict) -> CheckResult:
    """综合检查：语法 + 列名引用 + 安全性"""

    # 1. AST 语法检查
    syntax_result = ast_syntax_check(code)
    if not syntax_result["valid"]:
        return syntax_result

    # 2. 列名引用检查
    column_result = column_reference_check(code, data_schema)
    if not column_result["valid"]:
        return column_result

    return {"valid": True, "errors": []}

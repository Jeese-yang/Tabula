"""static_review 节点 —— 确定性静态检查，本子系统的安全闸。

五类检查（README §八）：
1. 语法          AST 能不能解析（解析不了后面全都没法查）
2. 危险调用      ★ 真安全价值。命中 → 硬终止，绝不交付（README §六）
3. import 白名单  依赖可控：用户装得上、装得少、说明.txt 里那行 pip 命令可信
4. __main__ 守卫  工程契约：业务逻辑在 main() 内，被 import 时不自己动起来
5. argparse 契约  统一必查。缺了它用户就没法 python xxx.py 你的文件.xlsx 重复跑

【为什么 2 与 3/4/5 必须分开】
危险调用是"不该存在的东西"，其余是"没写好的东西"。前者硬终止（README §六：
static_review 始终不过就绝不交付，因为脚本要交到用户手上跑），后者回 codegen 重写。
所以 StaticResult 除了 valid 还单独带 has_dangerous，不能合并成一个布尔值。

【匹配粒度是本模块最容易写错的地方】
照 tools/syntax_checker.ast_syntax_check 的既有写法：
- 裸名字调用（ast.Name）如 eval(...) → 精确匹配名字
- 点号路径调用（ast.Attribute）如 os.system(...) → 完整路径等值或前缀匹配
绝不用子串包含 —— 否则 model.eval() 会被当成 eval()、os.path 会被当成 os.system。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import ast

from ..models import (
    DANGEROUS_BUILTINS,
    DANGEROUS_CALL_PATHS,
    IMPORT_WHITELIST,
)


# ============================================================
# 单项检查（纯函数，便于 verify_s1 逐条测）
# ============================================================

def _issue(kind: str, message: str, lineno: int = 0, detail: str = "") -> dict:
    """构造一条 StaticIssue。"""
    return {"kind": kind, "message": message, "lineno": lineno, "detail": detail}


def check_syntax(code: str) -> tuple[ast.AST | None, list[dict]]:
    """AST 语法检查。返回 (tree, issues)；tree 为 None 表示解析失败。"""
    try:
        return ast.parse(code), []
    except SyntaxError as e:
        return None, [_issue(
            "syntax",
            _t('script.static_review.syntax_error_line_v_v', v1=e.lineno, v2=e.msg),
            lineno=e.lineno or 0,
            detail=e.msg or "",
        )]


def _call_path(func: ast.expr) -> str:
    """把调用的函数部分还原成点号路径字符串。

    os.system      → "os.system"
    Path(x).unlink → "Path().unlink"（ast.unparse 的形态，下面按后缀匹配兜底）
    """
    try:
        return ast.unparse(func)
    except Exception:
        return ""


# 无论挂在谁身上都算毁灭性的方法名 —— 正常的 Excel 处理脚本不会出现这些。
# 用于 getattr 字面量与后缀兜底两处。
# ★ 刻意不含 rename/replace/move/load：df.rename / df.replace / json.load 是日常写法，
#   放进来会误伤到 codegen 永远改不好（误拦比漏拦更难排查，因为表现是死循环不是事故）。
_DESTRUCTIVE_METHODS = frozenset({
    "system", "popen", "rmtree", "unlink", "rmdir", "removedirs",
    "execv", "execve", "spawnv", "fork",
})

# getattr 第一参数落在这些模块上就算可疑（动态取属性可绕过一切静态路径匹配）
_SENSITIVE_MODULES = frozenset({
    "os", "shutil", "subprocess", "socket", "pathlib",
    "pickle", "importlib", "ctypes", "marshal", "builtins",
})


def _collect_import_aliases(tree: ast.AST) -> tuple[dict, dict]:
    """收集 import 别名，用于把调用路径还原成真实模块路径。

    ★ 没有这一步，黑名单有三个洞（实测确认，见 verify_s1 §2b）：
        from os import system  → system(...)      裸名字，点号匹配看不见
        import os as o         → o.system(...)    路径头是 o，匹配不上 os.system
        from os import system as f → f(...)       同上加改名

    返回 (module_alias, from_alias)：
        module_alias: 局部名 → 真实模块路径（o → os、plt → matplotlib.pyplot）
        from_alias:   局部名 → 完整符号路径（system → os.system、Path → pathlib.Path）
    """
    module_alias: dict[str, str] = {}
    from_alias: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                local = a.asname or a.name.split(".")[0]
                module_alias[local] = a.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:            # 相对导入，由 check_imports 单独拦
                continue
            mod = node.module or ""
            for a in node.names:
                local = a.asname or a.name
                from_alias[local] = f"{mod}.{a.name}" if mod else a.name

    return module_alias, from_alias


def _resolve_path(path: str, module_alias: dict, from_alias: dict) -> str:
    """把调用路径里的别名换成真实路径，再交给黑名单匹配。"""
    head, dot, rest = path.partition(".")
    if not dot:
        # 裸名字调用：system(...) —— 查它是不是 from X import Y 进来的
        return from_alias.get(head, path)
    if head in module_alias:
        return f"{module_alias[head]}.{rest}"
    if head in from_alias:
        return f"{from_alias[head]}.{rest}"
    return path


def _check_getattr_bypass(node: ast.Call, module_alias: dict,
                          from_alias: dict) -> dict | None:
    """查 getattr 动态取属性绕过（getattr(os, "system")(...)）。

    静态路径匹配对动态取属性天然无能，所以这里按"取谁的属性"和"取什么名字"两头查。
    """
    func = node.func
    if not (isinstance(func, ast.Name) and func.id == "getattr"):
        return None
    if not node.args:
        return None

    lineno = getattr(node, "lineno", 0)
    target = _resolve_path(_call_path(node.args[0]), module_alias, from_alias)
    target_top = target.split(".")[0]

    # 第二参数是字符串字面量：能精确判断取的是什么
    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
            and isinstance(node.args[1].value, str):
        attr = node.args[1].value
        full = f"{target}.{attr}"
        if full in DANGEROUS_CALL_PATHS or attr in _DESTRUCTIVE_METHODS \
                or attr in DANGEROUS_BUILTINS:
            return _issue(
                "dangerous",
                _t('script.static_review.using_getattr_to_access_dangerous_attribute_v_is_prohibited', v1=full),
                lineno=lineno, detail=attr,
            )
        return None

    # 第二参数不是字面量：取什么完全不可知，只看取谁的属性
    if target_top in _SENSITIVE_MODULES:
        return _issue(
            "dangerous",
            _t('script.static_review.dynamic_attribute_access_on_v_is_prohibited_the_attribute', v1=target),
            lineno=lineno, detail=target_top,
        )
    return None


def check_dangerous_calls(tree: ast.AST) -> list[dict]:
    """危险调用黑名单（★ 调用粒度，见模块 docstring）。

    命中即硬终止依据。宁可误拦一个正常脚本（用户重说一次需求），
    也不能放过一个删库脚本 —— 它会在用户机器上真的跑。
    """
    issues: list[dict] = []
    module_alias, from_alias = _collect_import_aliases(tree)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        lineno = getattr(node, "lineno", 0)

        # ---- getattr 动态绕过（要在裸名字分支之前查，getattr 本身不在黑名单里）----
        got = _check_getattr_bypass(node, module_alias, from_alias)
        if got:
            issues.append(got)
            continue

        # ---- 裸名字调用：eval(...) / exec(...) / __import__(...) ----
        # 只认 ast.Name，所以 model.eval() / df.eval() 不会误伤
        # （这条正是 syntax_checker 用来避免与内评审"必须 model.eval()"矛盾的写法）。
        if isinstance(func, ast.Name) and func.id in DANGEROUS_BUILTINS:
            issues.append(_issue(
                "dangerous",
                _t('script.static_review.calling_dangerous_builtin_v_is_prohibited', v1=func.id),
                lineno=lineno, detail=func.id,
            ))
            continue

        # ---- 点号路径调用：os.system(...) / subprocess.run(...) ----
        #      先把别名还原成真实路径，否则 import os as o 就绕过去了
        raw_path = _call_path(func)
        if not raw_path:
            continue
        path = _resolve_path(raw_path, module_alias, from_alias)
        for banned in DANGEROUS_CALL_PATHS:
            # 等值：os.system(...)；前缀：subprocess.run(...) 命中 "subprocess"
            if path == banned or path.startswith(banned + "."):
                issues.append(_issue(
                    "dangerous",
                    _t('script.static_review.calling_v_is_prohibited_dangerous_operation_cannot_be_delivered', v1=path),
                    lineno=lineno, detail=banned,
                ))
                break
            # 后缀兜底：Path(x).unlink() / p.rmtree() 这类拿不到完整模块路径的写法
            # （别名还原也救不了 —— 路径头是个运行时变量，静态看不出它是什么）。
            # 只对 _DESTRUCTIVE_METHODS 里的方法名做后缀匹配，且要求点号边界对齐：
            # 那些名字在正常 pandas/numpy 代码里不会出现，而 df.rename / df.replace
            # 这类日常写法刻意没进那个集合（误拦会让 codegen 永远改不好）。
            if "." in banned:
                method = banned.rsplit(".", 1)[1]
                if method in _DESTRUCTIVE_METHODS and path.endswith("." + method):
                    issues.append(_issue(
                        "dangerous",
                        _t('script.static_review.calling_v_is_prohibited_destructive_operation_cannot_be_delivered', v1=path),
                        lineno=lineno, detail=method,
                    ))
                    break

    return issues


def check_imports(tree: ast.AST) -> list[dict]:
    """import 白名单（模块粒度）。只看顶层包名。"""
    issues: list[dict] = []

    for node in ast.walk(tree):
        names: list[str] = []
        lineno = getattr(node, "lineno", 0)

        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            # from pandas.api.types import is_numeric_dtype → 顶层是 pandas
            # from . import x（level>0，相对导入）在单文件脚本里不合法，一并拦
            if node.level and node.level > 0:
                issues.append(_issue(
                    "import",
                    _t('script.static_review.a_single_file_script_cannot_use_relative_imports'),
                    lineno=lineno, detail=f"level={node.level}",
                ))
                continue
            names = [node.module or ""]

        for name in names:
            top = name.split(".")[0]
            if not top:
                continue
            if top not in IMPORT_WHITELIST:
                issues.append(_issue(
                    "import",
                    _t('script.static_review.dependency_v_is_not_in_the_allowlist_dependencies_must', v1=top),
                    lineno=lineno, detail=top,
                ))

    return issues


# 模块级允许出现的语句类型：import / 常量赋值 / 函数与类定义 / docstring /
# if __name__ == "__main__" 守卫 / from __future__。
# 其余（for、while、直接调用表达式等）都是"业务逻辑写在模块级"，违反契约。
_ALLOWED_MODULE_LEVEL = (
    ast.Import, ast.ImportFrom,
    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
    ast.Assign, ast.AnnAssign,
)


def _is_main_guard(node: ast.stmt) -> bool:
    """判断一条语句是不是 if __name__ == "__main__": 守卫。"""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    # __name__ == "__main__" 与 "__main__" == __name__ 都认
    def _is_dunder_name(n): return isinstance(n, ast.Name) and n.id == "__name__"
    def _is_main_str(n): return isinstance(n, ast.Constant) and n.value == "__main__"
    return (_is_dunder_name(left) and _is_main_str(right)) or \
           (_is_main_str(left) and _is_dunder_name(right))


def check_main_guard(tree: ast.AST) -> list[dict]:
    """__main__ 守卫契约：必须有守卫，且模块级不能有业务逻辑。

    README §八③：这条已从"安全措施"降级为工程契约（没有宿主机 import 了），
    但仍然要查 —— 给人跑的脚本要有正经 CLI，被 import 时不该自己动起来。
    """
    issues: list[dict] = []
    body = getattr(tree, "body", [])

    has_guard = any(_is_main_guard(n) for n in body)
    if not has_guard:
        issues.append(_issue(
            "main_guard",
            _t('script.static_review.missing_if_name_main_guard_business_logic_must_be'),
        ))

    for node in body:
        if _is_main_guard(node):
            continue
        # 模块 docstring / 字符串表达式放过
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            continue
        if isinstance(node, _ALLOWED_MODULE_LEVEL):
            continue
        issues.append(_issue(
            "main_guard",
            _t('script.static_review.business_logic_at_module_level_is_prohibited_v_only', v1=type(node).__name__),
            lineno=getattr(node, "lineno", 0),
            detail=type(node).__name__,
        ))

    return issues


def check_argparse(tree: ast.AST, code: str) -> list[dict]:
    """argparse 契约（README §八⑤，原 tool 模式独有，二分取消后统一必查）。

    要求两样：
    1. 真的用了 argparse（ArgumentParser 构造）
    2. 有 sys.argv 兜底路径

    为什么是交付物级别的硬要求：用户重复跑这个脚本的唯一方式是
    `python xxx.py 你的文件.xlsx`（说明.txt 里就是这么写的）。脚本不接命令行参数
    → 用户只能改源码里的路径常量，等于交付了个跑不了的东西。
    光靠生成提示词只是"大概率遵守"，这里才是保证。

    ★ 2026-08-03：交付物精简掉了 运行.bat（原先靠它的 %1 传拖拽路径），
      但这条检查**照旧必查** —— 换路径的入口从"拖到 bat 上"变成"命令行传参"，
      对 argparse 的依赖没有变化，只是理由换了个说法。
    """
    issues: list[dict] = []

    has_parser = False
    has_argv = False
    options: set[str] = set()

    for node in ast.walk(tree):
        # argparse.ArgumentParser(...) 或 from argparse import ArgumentParser 后裸用
        if isinstance(node, ast.Call):
            path = _call_path(node.func)
            if path.endswith("ArgumentParser"):
                has_parser = True
            if path.endswith("add_argument"):
                options |= {a.value for a in node.args
                            if isinstance(a, ast.Constant) and isinstance(a.value, str)}
        # sys.argv 的属性访问
        if isinstance(node, ast.Attribute) and node.attr == "argv":
            has_argv = True
        # from sys import argv 后裸用 argv
        if isinstance(node, ast.Name) and node.id == "argv":
            has_argv = True

    if not has_parser:
        issues.append(_issue(
            "argparse",
            _t('script.static_review.missing_argparse_argumentparser_users_pass_paths_using_python_xxx'),
        ))
    if not has_argv:
        issues.append(_issue(
            "argparse",
            _t('script.static_review.missing_sys_argv_fallback_the_file_path_must_still'),
        ))
    # ★ 2026-09-28 产物契约：沙箱用 --out 指定结果目录、--sheet 指定读哪张表。
    #   缺了它们，脚本要么把结果写到别处（被判"没有产出"），要么读错 sheet ——
    #   后者尤其糟：跑得通、结果也像样，只是处理的不是用户选的那张表。
    #   只在已有 ArgumentParser 时查，免得同一个根因报三条。
    if has_parser:
        for opt, why in (("--out", _t('script.static_review.which_directory_receives_the_result')), ("--sheet", _t('script.static_review.which_sheet_in_the_file_is_read'))):
            if opt not in options:
                issues.append(_issue(
                    "argparse", _t('script.static_review.missing_v_option_v_required_for_verification_and_delivery', v1=opt, v2=why)))

    return issues


# ============================================================
# 汇总入口（纯函数，节点与自测共用）
# ============================================================

def run_static_review(code: str) -> dict:
    """跑全部静态检查，返回 StaticResult。

    顺序有意义：语法不过就直接返回 —— AST 建不起来，后面四项全都没法查，
    继续跑只会抛异常或给出误导性的"没发现问题"。
    """
    if not (code or "").strip():
        return {
            "valid": False,
            "issues": [_issue("syntax", _t('script.static_review.the_script_is_empty'))],
            "has_dangerous": False,
        }

    tree, syntax_issues = check_syntax(code)
    if tree is None:
        return {"valid": False, "issues": syntax_issues, "has_dangerous": False}

    issues: list[dict] = []
    issues += check_dangerous_calls(tree)
    issues += check_imports(tree)
    issues += check_main_guard(tree)
    issues += check_argparse(tree, code)

    has_dangerous = any(i["kind"] == "dangerous" for i in issues)
    return {
        "valid": len(issues) == 0,
        "issues": issues,
        "has_dangerous": has_dangerous,
    }


def format_issues(issues: list[dict]) -> str:
    """把问题清单压成一段可读文字（进 codegen 的修复提示 / 日志）。"""
    if not issues:
        return _t('script.static_review.no_issues')
    lines = []
    for i in issues:
        loc = _t('script.static_review.line_v', v1=i['lineno']) if i.get("lineno") else ""
        lines.append(f"- [{i['kind']}] {loc}{i['message']}")
    return "\n".join(lines)


# ============================================================
# 节点工厂
# ============================================================

def create_static_review_node():
    """创建 static_review 节点。

    纯确定性，不调 LLM、不建沙箱 —— 所以没有 base_url/api_key 参数。
    README §九：本节点【明确不做 think】（纯静态规则检查，同 inner_review 的既定判断）。
    """
    from loguru import logger

    from .._util import safe_stream_writer

    def static_review_node(state: dict) -> dict:
        writer = safe_stream_writer()
        code = state.get("script_code", "")

        result = run_static_review(code)
        issues = result["issues"]

        if result["valid"]:
            logger.info("static_review: 通过")
            writer({"type": "progress", "message": _t('script.static_review.static_checks_passed_syntax_safety_dependencies_cli_contracts')})
            return {"static_passed": True, "static_errors": []}

        # 危险调用与"没写好"要分开报 —— 前者是硬终止依据（README §六），
        # 用户看到的话术也该不同："这脚本不安全"vs"这脚本还没写好"。
        if result["has_dangerous"]:
            hits = [i["detail"] for i in issues if i["kind"] == "dangerous"]
            logger.error(f"static_review: 命中危险调用 {hits}")
            writer({"type": "progress",
                    "message": _t('script.static_review.safety_checks_blocked_dangerous_calls_v', v1=', '.join(hits))})
        else:
            kinds = sorted({i["kind"] for i in issues})
            logger.warning(f"static_review: 不通过（{len(issues)} 项，类别 {kinds}）")
            writer({"type": "progress",
                    "message": _t('script.static_review.static_checks_found_v_issues_regenerating_the_script', v1=len(issues))})

        return {
            "static_passed": False,
            "static_errors": [i["message"] for i in issues],
            # 完整结构给路由/降级判定用（has_dangerous 决定硬终止还是回 codegen）
            "static_result": result,
        }

    return static_review_node

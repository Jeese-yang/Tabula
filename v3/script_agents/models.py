"""脚本生成子系统的共享数据结构 —— 对齐 ann_agents/models.py 的 TypedDict 风格。

设计依据：README.md §二～§八。
所有结构化输出节点用 with_structured_output 时以此为 schema 基准
（Pydantic 模型在各 agent 内定义，字段与此处 TypedDict 保持一致）。

★ 没有 script_mode —— oneshot/tool 二分已取消（README §三）。
"""
from typing import TypedDict


# ============================================================
# 枚举（锁死，防 LLM 漂移）
# ============================================================

# import 白名单（模块粒度）。见 README §八②。
# 砍掉 exe 打包后不再为体积服务，改为保证：用户装得上、装得少、
# 说明.txt 里那行 pip install 可信（照抄就能装上）。
# 超白名单的需求由评审打回，并在生成提示词里前置约束。
IMPORT_WHITELIST = frozenset({
    "pandas", "numpy", "openpyxl", "xlsxwriter", "matplotlib",
    "datetime", "os", "sys", "json", "re", "pathlib", "argparse",
    "math", "collections", "csv", "decimal", "itertools",
})

# 危险调用黑名单（★ 调用粒度，不是模块粒度）。见 README §八①/④。
#
# 为什么保留（砍了 exe 也不删）：用户最终还是在自己机器上跑这个脚本，而且统一按
# "可复用工具"交付后运行次数只会更多。风险从"打包时静默执行"变成"用户主动执行、
# 且拿到可读源码"= 延后 + 可审阅，不是消失。一个删库脚本沙箱跑通 + 评审说符合需求
# + 交给用户双击，这条链必须被这里挡住。
#
# ★ 粒度差异是本表的关键：os 在 IMPORT_WHITELIST 里（脚本要 os.path），
#   但 os.system / os.remove 在这里。按【调用路径】查，不是按模块查。
DANGEROUS_CALL_PATHS = frozenset({
    # 进程 / 网络
    "subprocess", "socket", "requests", "urllib",
    # 文件毁灭性操作（os 整体可用，但这几个不行）
    "os.system", "os.popen", "os.remove", "os.unlink", "os.rmdir",
    "os.removedirs", "os.truncate", "os.rename", "os.replace",
    "shutil.rmtree", "shutil.move",
    "pathlib.Path.unlink", "pathlib.Path.rmdir",
    # 动态代码执行
    "compile", "ctypes", "importlib", "pickle.loads", "pickle.load",
    "marshal.loads", "os.execv", "os.execve", "os.spawnv", "os.fork",
})

# 裸名字调用的危险内置（ast.Name 分支，见 syntax_checker 的同款处理）。
# 与 DANGEROUS_CALL_PATHS 分开是因为匹配方式不同：这些要精确匹配裸名字，
# 避免误伤 df.eval() / model.eval() 这类对象方法调用。
DANGEROUS_BUILTINS = frozenset({
    "eval", "exec", "compile", "__import__", "breakpoint", "input",
})

# 静态检查的失败类别（进 static_errors 的分类标记，供 codegen 针对性修复）
STATIC_ERROR_KINDS = {
    "syntax",         # 语法错误（AST 解析失败）
    "dangerous",      # 命中危险调用黑名单 → ★ 硬终止依据，绝不交付
    "import",         # 命中 import 白名单之外的模块
    "main_guard",     # 缺 if __name__ == "__main__" 守卫 / 模块级有业务逻辑
    "argparse",       # 缺 argparse / sys.argv 兜底 / --out / --sheet
}

# 沙箱验证的三种输入变体（README §三，合成是确定性的，不调 LLM）
VERIFY_CASES = {
    "real",        # 用户上传的真实文件 —— 必须跑成功并产出合格的结果表（★ 唯一硬门槛）
    "missing_col", # 删掉 required_columns 首列 —— 应优雅报错（不阻断交付，只留痕）
    "empty",       # 只留表头 0 行 —— 同上
}

# ★ 2026-09-28 定位收窄：本子系统的产品是【一个结果 Excel】，前端把它的每个 sheet
#   插进用户当前打开的工作簿。脚本退居附带产物（给想自己重复跑的人）。
#   所以只有 real 那遍决定能不能交付；缺列/空表两遍只关乎"脚本复用时好不好用"，
#   它们不过不该烧重试预算、更不该挡住一张已经做对了的表。
BLOCKING_CASES = frozenset({"real"})

# 结果表的四种形状（与基座 skill「业务逻辑的四种形状」一一对应）+ other 兜底。
# intake 选定、写进 ScriptSpec.output_shape，sandbox_verify 据此做【确定性】行数核对。
# ★ 判据刻意保守（宁可漏报不误报）：误报会让一张做对了的表被打回、白烧重试。
#   只有 add_columns 能下强结论（行数必须不变、原有列必须都在）；其余只查"不超过源表"。
OUTPUT_SHAPES = {
    "split_sheets",   # ① 按组拆成多个 sheet（同一个文件里）
    "summary",        # ② 汇总成一张表
    "add_columns",    # ③ 原表加计算列
    "filter",         # ④ 过滤清洗 / 去重
    "other",          # 以上都不像（改列名、调列序等）→ 不做行数核对
}


# ============================================================
# 需求结构化（script_intake 输出，也是 confirm_requirement 中断给用户看的东西）
# ============================================================

class ScriptSpec(TypedDict):
    """需求理解的结构化形态。

    ★ 这个结构会原样摊给用户确认（README §四 的 interrupt summary 字段），
      所以每个字段都要是【用户看得懂的话】，不是内部术语。
    """
    task_summary: str                 # 一句话概括"你要我做什么"
    required_columns: list[str]       # 脚本依赖的输入列（真实列名，来自 data_profile）
    steps: list[str]                  # 处理步骤（人类可读，一步一句）
    output_desc: str                  # 输出形态描述（"每个部门一个 sheet 的 xlsx"）
    output_files: list[str]           # 预期产出的文件名（★ 恰好一个 .xlsx）
    output_shape: str                 # OUTPUT_SHAPES 之一（沙箱行数核对用）
    deps: list[str]                   # 需要的第三方库（必须是 IMPORT_WHITELIST 子集）
    script_name: str                  # 脚本文件名（不含 .py，用于 zip 内命名）
    notes: str                        # 补充说明 / 边界（注入后续 prompt）


# ============================================================
# 规划（script_plan 输出）
# ============================================================

class ScriptPlan(TypedDict):
    """输入输出规格 + 实现要点。比 ScriptSpec 更贴近实现，不给用户看。"""
    input_spec: str                   # 输入约定（argparse 参数名、拖拽兜底行为）
    output_spec: str                  # 输出约定（写到哪、命名规则、覆盖策略）
    impl_steps: list[str]             # 实现步骤（对应到代码结构）
    error_handling: list[str]         # 要显式处理的异常情形（缺列/空表/编码/类型）
    deps: list[str]                   # 最终依赖清单（进说明.txt 的 pip install 那行）
    planner_reasoning: str            # 规划理由


# ============================================================
# 静态检查（static_review 输出，确定性）
# ============================================================

class StaticIssue(TypedDict):
    """单条静态检查问题。"""
    kind: str                         # STATIC_ERROR_KINDS 之一
    message: str                      # 可读说明（进 codegen 的修复提示）
    lineno: int                       # 行号（0=无法定位）
    detail: str                       # 命中的具体符号（如 "os.system"、"shutil"）


class StaticResult(TypedDict):
    """静态检查总结果。"""
    valid: bool
    issues: list[StaticIssue]
    # ★ 单独拎出来：命中危险调用是【硬终止】依据（README §六），
    #   与"缺 argparse"这类可修问题必须区分开，不能合并成一个 valid 布尔值。
    has_dangerous: bool


# ============================================================
# 沙箱验证（sandbox_verify 输出）
# ============================================================

class VerifyCaseResult(TypedDict):
    """单遍沙箱执行的结果。"""
    case: str                         # VERIFY_CASES 之一
    exit_code: int                    # 0=正常退出；非 0=报错退出
    stdout: str
    stderr: str
    timed_out: bool
    output_files: list[str]           # 沙箱里产出的文件名
    # 判定（★ 三种 case 的合格标准不同，见 README §三）：
    #   real        → passed = 跑成功(exit 0) 且产出了结果文件
    #   missing_col → passed = 优雅报错（非零退出码 + 可读中文提示 + 无裸 traceback）
    #   empty       → 同上
    passed: bool
    verdict_reason: str               # 判定理由（不合格时进 codegen 的修复信息）


class VerifyResult(TypedDict):
    """三遍验证的汇总。"""
    cases: list[VerifyCaseResult]
    all_passed: bool                  # 三遍全过（信息性）
    result_ok: bool                   # ★ real 那遍产出了合格结果表 = 能不能交付的唯一依据
    result_xlsx: str                  # 结果表在 result_files 里的相对路径
    result_sheets: list[dict]         # [{name, rows, cols}]，前端插 sheet 用
    # 真实文件那遍产出的结果（base64，从沙箱取回；deliver 打进 zip 的 result/）
    result_files: dict                # {文件名: base64 字符串}
    summary: str                      # 三遍结论的可读汇总（进评审；说明.txt 只提一句）


# ============================================================
# 评审（script_review 输出）
# ============================================================

class ScriptReviewVerdict(TypedDict):
    """评审结论。三个维度都要看（鲁健性原为 tool 模式独有，现统一必查）。"""
    passed: bool
    correctness: str                  # 结果对不对（看真实那遍的 stdout + 产物）
    fulfillment: str                  # 合不合需求（对 ScriptSpec 逐条核）
    robustness: str                   # 够不够鲁健（看缺列/空表两遍是否优雅报错）
    issues: list[str]                 # 具体问题清单（进 codegen 的修复信息）
    suggestion: str                   # 改进建议（打回时给 codegen / skill_gen）
    reasoning: str                    # 复盘思路（think 素材：观察 → 反思 → 决策）


# ============================================================
# 交付（deliver 输出，确定性组装不调 LLM）
# ============================================================

class DeliverResult(TypedDict):
    """交付产物清单。统一一个 zip（README §七），落 output/{tid}/script/。"""
    zip_path: str                     # 压缩包（结果 + 脚本 + 说明）
    script_path: str                  # 脚本单文件（zip 打不出来时的降级交付）
    result_paths: list[str]            # 结果文件（真实那遍产出的）
    result_xlsx: str                  # ★ 主交付物：结果表（前端按 sheet 插进工作簿）
    result_sheets: list[dict]         # [{name, rows, cols}]
    readme_path: str                  # 说明.txt
    # ★ 降级留痕（README §六）：评审没过但脚本能跑时仍交付，但必须看得出有问题
    #   —— 对齐预测侧 invalid_input 的 force 分支决策（允许继续，但产物里留痕）。
    degraded: bool
    degraded_note: str                # 未通过评审的已知问题（写进说明.txt 开头）
    zip_failed: bool                  # zip 打包失败（已降级为单文件交付）

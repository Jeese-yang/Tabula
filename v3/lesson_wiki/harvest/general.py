"""通用助手：工具调用 失败 → 换写法成功 的经历（T13）。确定性，不调 LLM。

事件来源是闸的账本 `record["calls"]`（gates.build_record，按调用顺序）。
· 失败 = ok=False 且非 rejected，且不是闸自己拦下的（预算 / 重复 / 子智能体 —— 是闸不是工具错）。
· 同一任务按 (工具, 错误类别) 聚合成一条事件；之后同一工具成功过 → fixed=True。
· ★ 带上"失败写法 / 成功写法"的参数摘要（第五轮 mining 教训：只给模板句等于没给），
  先脱敏：工作目录 → {WORK_DIR}，用户主目录 → ~，每个值截断 80 字。不存工具返回原文。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ...tools.lesson_meta import build_lesson_meta

GENERAL_INTENT = "general"
TOOL_DP = "tool_use"
TOOL_STAGE = "tool_fix"
BUILTIN = "builtin"
VALUE_MAX = 80

# 不是"用工具干活"的调用：闸工具、计划、子智能体、记忆（同 gates.NOT_EVIDENCE）
SKIP_TOOLS = ("record_verification", "submit_deliverable", "write_todos", "task", "remember")
# 闸拦下的（GateMiddleware._deny 的 why）：不是工具错
_GATE_DENY = ("工具调用已达", "已运行超过", "同样的调用已做过", "只允许 reviewer", "系统拦下")

# 类别 → 下次怎么做（模板句，不含路径 / 用户数据）
TOOL_ERROR_RULES: dict[str, str] = {
    "path_outside": "只能操作工作目录里的文件，路径用工作目录内的相对路径或 / 开头的虚拟路径",
    "path_missing": "先用列目录 / 搜索确认文件或目录真实存在、拼写一致，再读写",
    "permission": "目标没有读写权限或是只读的，换到工作目录里有权限的位置",
    "bad_args": "调用前对照工具说明核对参数名、必填项和类型",
    "encoding": "文件不是 UTF-8 时先确认编码（如 gbk）再读，或换能识别编码的读取方式",
    "timeout": "这类操作容易超时：缩小范围（更具体的路径 / 更少的数据）或拆成几步",
    "cmd_not_found": "命令在这台机器上不存在：先确认可用的命令（Windows 下注意 PowerShell / cmd 的差别）",
    "edit_no_match": "改文件前先读回原文，old_string 要和文件内容逐字一致（含空白和换行）",
    "mcp_down": "该 MCP 服务连接断开或不可用：不要反复重试，换别的工具或在总结里说明",
    # 2026-11-10 真机补的五类
    "not_git_repo": "repo_path 必须是已存在的 git 仓库（目录里有 .git）：先确认，不是仓库就直接告诉用户，"
                    "不要挨个目录去试",
    "file_exists": "文件已存在时不能用 write_file 覆盖：先 read_file 读回，再用 edit_file 改，或写到新文件名",
    "binary_file": "PDF / Excel / Word / 图片这类二进制文件不能当文本读：用能解析该格式的库（如 PDF 用 fitz，"
                   "Excel 用 openpyxl）写脚本读取",
    "console_encoding": "Windows 控制台默认 gbk，打印特殊字符会报错：运行 Python 前设 PYTHONIOENCODING=utf-8，"
                        "或把结果写进 UTF-8 文件再读",
    "module_missing": "这台机器的 Python 缺这个包：先确认能否安装（pip 安装需用户确认），或改用已装的库 / 标准库",
    "other": "这个工具调用失败过{exc}，调用前先核对参数和前置条件",
}

# 不记的类别：脚本自身的 bug（Traceback 且归不进上面任何一类）是代码错，不是工具用法错
SKIP_CATS = ("script_bug",)
BINARY_EXT = (".pdf", ".xlsx", ".xls", ".xlsm", ".docx", ".doc", ".pptx", ".ppt", ".png", ".jpg", ".jpeg",
              ".gif", ".bmp", ".zip", ".rar", ".7z", ".exe", ".dll", ".pyc", ".db", ".sqlite")

# (类别, 正则) —— 按顺序匹配，先到先得
_RULES: list[tuple[str, re.Pattern]] = [(c, re.compile(p, re.I)) for c, p in [
    ("console_encoding", r"UnicodeEncodeError: '(gbk|cp\d+|ascii)' codec can't encode"),
    ("module_missing", r"ModuleNotFoundError|No module named"),
    ("file_exists", r"already exists|已存在"),
    # mcp-server-git 在非仓库 / 不存在的目录上：异常 str 只有路径（InvalidGitRepositoryError / NoSuchPathError）
    ("not_git_repo", r"not a git repository|InvalidGitRepositoryError|NoSuchPathError|"
                     r"^Error executing tool git_\w+: (?:[A-Za-z]:)?[\\/][^\n]*$"),
    ("encoding", r"UnicodeDecodeError|UnicodeEncodeError|codec can't|invalid start byte|编码"),
    ("path_outside", r"不在工作目录|outside (of )?(the )?allowed|not allowed director|Access denied - path outside"),
    ("timeout", r"timed? ?out|TimeoutError|超时|超过 \d+(\.\d+)?s"),
    ("cmd_not_found", r"command not found|不是内部或外部命令|is not recognized as|CommandNotFoundException"),
    ("mcp_down", r"ClosedResourceError|BrokenResourceError|Connection closed|Connection refused|"
                 r"ConnectionError|ConnectError|连接已断开"),
    ("permission", r"Permission denied|PermissionError|Access is denied|EACCES|EPERM|权限|只读"),
    ("edit_no_match", r"String not found in file|appears \d+ times|appears multiple times"),
    ("path_missing", r"not found|No such file|FileNotFoundError|ENOENT|does not exist|不存在|找不到"),
    ("bad_args", r"Invalid parameter|validation error|Field required|missing \d* ?required|"
                 r"required (argument|property|parameter)|unexpected keyword|TypeError|参数"),
]]
_EXC_RE = re.compile(r"([A-Z][A-Za-z]*(?:Error|Exception))(?=:|\s|$)")


def _binary_target(args) -> bool:
    if not isinstance(args, dict):
        return False
    return any(isinstance(v, str) and v.lower().rstrip().endswith(BINARY_EXT) for v in args.values())


def classify_tool_error(text: str, args=None) -> tuple[str, str]:
    """工具失败的返回摘要 → (类别, 异常类型)。异常类型只在 other 时有意义。
    args 只用来区分"二进制文件当文本读"和真的编码问题。"""
    s = str(text or "").strip()
    for cat, rx in _RULES:
        if rx.search(s):
            if cat == "encoding" and "decode" in s.lower() and _binary_target(args):
                return "binary_file", ""
            return cat, ""
    if "Traceback (most recent call last)" in s:
        return "script_bug", ""
    m = _EXC_RE.findall(s)
    if m:
        return "other", m[-1]
    if "exit code" in s:
        return "other", "exit_code"
    return "other", ""


def is_gate_deny(rec: dict) -> bool:
    return str(rec.get("digest") or "").startswith(_GATE_DENY)


def split_tool(name: str, servers: list[str] | tuple[str, ...]) -> tuple[str, str]:
    """前缀名 → (server, 原工具名)。MCP 工具名是 `<server>_<tool>`（tool_name_prefix=True），
    取最长匹配的 server；对不上的是内置工具 → (builtin, name)。"""
    for s in sorted((x for x in servers or [] if x), key=len, reverse=True):
        if name.startswith(f"{s}_") and len(name) > len(s) + 1:
            return s, name[len(s) + 1:]
    return BUILTIN, name


def full_tool(server: str, tool: str) -> str:
    return tool if server == BUILTIN else f"{server}_{tool}"


# ------------------------------------------------------------------ 脱敏

def _path_forms(p: str) -> list[str]:
    p = str(p or "").rstrip("/\\")
    if len(p) < 3:
        return []
    return sorted({p, p.replace("\\", "/"), p.replace("/", "\\")}, key=len, reverse=True)


# 盘符开头的绝对路径，到空白 / 引号 / 中英文标点为止
_ABS_RE = re.compile(r"(?<![A-Za-z0-9{])[A-Za-z]:[\\/][^\s\"'`,，;；)）\]]*")


def _tail_only(m: re.Match) -> str:
    """D:/桌面/bate → …/bate；只有盘符（D:/）→ …/"""
    parts = [x for x in re.split(r"[\\/]", m.group(0)) if x]
    return "…/" + (parts[-1] if len(parts) > 1 else "")


def scrub_text(s: str, *, work_dir: str = "", home: str | None = None) -> str:
    home = str(Path.home()) if home is None else home
    out = str(s)
    for src, dst in [(work_dir, "{WORK_DIR}"), (home, "~")]:   # 工作目录常在主目录下：先换长的
        for form in _path_forms(src):
            out = re.sub(re.escape(form), lambda _m, d=dst: d, out, flags=re.I)
    # 工作目录 / 主目录之外的盘符绝对路径（如 D:/桌面、C:\Windows\win.ini）：只留最后一级
    out = _ABS_RE.sub(_tail_only, out)
    user = Path(home).name if home else ""
    if len(user) >= 3:                     # 主目录换完还残留的用户名（如 /Users/xxx 的别种写法）
        out = re.sub(rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", "<user>", out, flags=re.I)
    return out


def scrub_args(args, *, work_dir: str = "", home: str | None = None) -> dict:
    """参数 → {键: 脱敏后的短值}。非 dict 整体当一个值。"""
    if not isinstance(args, dict):
        args = {"_": args}
    out = {}
    for k, v in args.items():
        sv = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
        sv = scrub_text(sv, work_dir=work_dir, home=home)
        out[str(k)[:40]] = sv if len(sv) <= VALUE_MAX else sv[:VALUE_MAX - 1] + "…"
    return out


# ------------------------------------------------------------------ 提取

def harvest_tool_events(record: dict, *, servers: list[str] | tuple[str, ...] = (),
                        home: str | None = None) -> list[dict]:
    """交付记录 → tool_fix 事件列表（每个 (工具, 错误类别) 一条）。"""
    calls = [c for c in (record.get("calls") or {}).values() if isinstance(c, dict) and c.get("tool")]
    work_dir = str(record.get("work_dir") or "")
    tid = str(record.get("thread_id") or "")
    groups: dict[tuple, dict] = {}
    for i, c in enumerate(calls):
        name = str(c["tool"])
        if c.get("ok") or c.get("rejected") or name in SKIP_TOOLS or is_gate_deny(c):
            continue
        cat, exc = classify_tool_error(c.get("digest"), c.get("args"))
        if cat in SKIP_CATS:
            continue
        g = groups.setdefault((name, cat, exc), {"times": 0, "first": i, "fail_args": c.get("args")})
        g["times"] += 1
        g["last"] = i
    events = []
    for (name, cat, exc), g in sorted(groups.items(), key=lambda kv: kv[1]["first"]):
        ok_call = next((c for c in calls[g["first"] + 1:] if c["tool"] == name and c.get("ok")), None)
        fixed = ok_call is not None
        server, tool = split_tool(name, servers)
        rule = TOOL_ERROR_RULES.get(cat, TOOL_ERROR_RULES["other"]).format(exc=f"（{exc}）" if exc else "")
        done = "之后换写法成功了" if fixed else "当时没有换成功"
        detail = {"times": g["times"], "fixed": fixed, "exc": exc,
                  "fail_args": scrub_args(g["fail_args"], work_dir=work_dir, home=home)}
        if fixed:
            detail["ok_args"] = scrub_args(ok_call.get("args"), work_dir=work_dir, home=home)
        err = f"{cat}:{exc}" if cat == "other" and exc else cat
        # ★ 用"当时"不用"本次 / 本任务"：这句话会原样注入到**以后的**任务里，"本次"会被读成说的是当前任务
        lesson = f"调用 {tool}（{server}）：{rule}（当时失败 {g['times']} 次，{done}）"
        if fixed:
            # 规则文字取首个实例的 lesson（compiler.template_text）→ 成功写法直接写进正文
            lesson += "；成功时的参数：" + json.dumps(detail["ok_args"], ensure_ascii=False)
        events.append({
            "skill": f"tool_{server}",
            "lesson": lesson,
            "thread_id": tid,
            **build_lesson_meta(
                intent=GENERAL_INTENT, profile=None,
                user_intent=scrub_text(str(record.get("task") or ""), work_dir=work_dir, home=home),
                stage=TOOL_STAGE, decision_point=TOOL_DP, kind="pitfall",
                scene={"server": server, "tool": tool, "err": err},
                action={"category": f"toolfix:{err}", "detail": detail},
                evidence={"source": "general_gate_ledger", "thread_id": tid}),
        })
    return events

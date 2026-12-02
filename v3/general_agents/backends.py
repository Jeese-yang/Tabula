"""文件系统与命令（10-16 改：选定目录模式，见 10.16遗留优化_讨论通用智能体.md 问题3结论）。

只有一个真实工作目录 root（用户选的本机文件夹；没选就用任务自己的 output/<tid>/general/workspace）：
  CompositeBackend(default=WorkDirBackend(root), routes={"/.skills/": 只读, deepagents 内部路径: 任务目录})
- 内置文件工具的虚拟路径 "/" 就是 root："/报告/a.txt" = root/报告/a.txt；跳不出 root（virtual_mode）。
  模型写真实路径（D:/x/报告/a.txt）也认，由 WorkDirMiddleware 换成虚拟路径；root 外的一律拒。
- execute 在本机 root 里跑 PowerShell（Windows 都自带；客户机不一定有 Python）。
- 沙箱（Daytona）已去掉：用户 10-16 决定，命令在本机选定目录里执行，每次确认。

确认规则不在这里（agent.py）：文件工具都不确认，execute 每次确认。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import base64
import os
import re
import subprocess
from pathlib import Path

from deepagents.backends import CompositeBackend, FilesystemBackend
from deepagents.backends.protocol import (
    BackendProtocol, EditResult, ExecuteResponse, FileUploadResponse, SandboxBackendProtocol, WriteResult,
)
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

from .._paths import get_base_dir, get_skills_dir
from .config import exec_timeout, task_dir

SKILLS_PREFIX = "/.skills/"
# deepagents 自己往这两个路径写（任务内压缩的原文、超长工具结果），路径写死在库里 → 路由到任务目录，不落进用户文件夹
INTERNAL_PREFIXES = ("/conversation_history/", "/large_tool_results/")
MAX_OUTPUT = 30000
# 命令的环境变量里不带凭证：.env 已经 load 进 os.environ，`echo $env:API_KEY` 就能读到
_SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)


# ------------------------------------------------------------------ 工作目录校验

def _protected_dirs() -> list[Path]:
    """不能选的目录：系统目录 + 本程序自己的目录（里面有 .env、记忆库、skills）。"""
    out = []
    for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        v = os.environ.get(k)
        if v:
            out.append(Path(v))
    return out


def _app_dirs() -> list[Path]:
    env = Path(os.getenv("V3_ENV_FILE") or ".env").resolve()
    return [Path.cwd().resolve(), env.parent]


def _within(a: Path, b: Path) -> bool:
    """a 在 b 里面（或就是 b）。Windows 不分大小写。"""
    try:
        Path(os.path.normcase(a)).relative_to(os.path.normcase(b))
        return True
    except ValueError:
        return False


def check_work_dir(raw: str) -> tuple[Path | None, str]:
    """用户选的目录 → (真实路径, "")；不能用 → (None, 原因)。"""
    s = (raw or "").strip().strip('"')
    if not s:
        return None, _t('general.backends.no_folder_selected')
    p = Path(s)
    if not p.is_absolute():
        return None, _t('general.backends.v_is_not_an_absolute_path_use_a_path_such', v1=s)
    try:
        p = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, _t('general.backends.v_does_not_exist', v1=s)
    if not p.is_dir():
        return None, _t('general.backends.v_is_not_a_folder', v1=s)
    if p == Path(p.anchor):
        return None, _t('general.backends.cannot_select_an_entire_drive_v_select_a_specific_folder', v1=p.anchor)
    home = Path.home().resolve()
    if os.path.normcase(p) in (os.path.normcase(home), os.path.normcase(home.parent)):
        return None, _t('general.backends.cannot_select_the_entire_user_directory_select_a_folder_inside')
    for d in _protected_dirs():
        if _within(p, d.resolve()):
            return None, _t('general.backends.v_is_a_system_directory_and_cannot_be_selected', v1=p)
    for d in _app_dirs():
        if _within(p, d) or _within(d, p):
            return None, _t('general.backends.v_contains_or_is_inside_this_application_s_directory_which', v1=p)
    return p, ""


# ------------------------------------------------------------------ 只读包装

class ReadOnlyBackend(BackendProtocol):
    """/.skills/：读、列、搜照常，写一律报错。"""

    def __init__(self, inner: BackendProtocol, label: str = SKILLS_PREFIX):
        self._inner, self._label = inner, label

    def _deny(self) -> str:
        return _t('general.backends.error_v_is_read_only_usage_instructions_are_maintained_by', v1=self._label)

    def ls_info(self, path):
        return self._inner.ls_info(path)

    def read(self, file_path, offset=0, limit=2000):
        return self._inner.read(file_path, offset, limit)

    def grep_raw(self, pattern, path=None, glob=None):
        return self._inner.grep_raw(pattern, path, glob)

    def glob_info(self, pattern, path="/"):
        return self._inner.glob_info(pattern, path)

    def download_files(self, paths):
        return self._inner.download_files(paths)

    def write(self, file_path, content):
        return WriteResult(error=self._deny())

    def edit(self, file_path, old_string, new_string, replace_all=False):
        return EditResult(error=self._deny())

    def upload_files(self, files):
        return [FileUploadResponse(path=p, error="permission_denied") for p, _ in files]


# ------------------------------------------------------------------ 工作目录 + 命令

def _command_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    # 10-18 真机（发票任务）：中文 Windows 下 Python 输出是 GBK、读回全是乱码 → 统一 UTF-8
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _kill_tree(pid: int) -> None:
    try:
        import psutil
        p = psutil.Process(pid)
        for c in p.children(recursive=True) + [p]:
            try:
                c.kill()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass


def _ps_argv(command: str) -> list[str]:
    """PowerShell 走 -EncodedCommand：命令原样传，不经 cmd 的引号规则（-Command 会吃掉双引号）。
    输出统一 UTF-8（中文 Windows 默认 GBK），进度条关掉（否则 stderr 里一堆 CLIXML）。"""
    # ★ PSDefaultParameterValues：Windows PowerShell 5 的 `>` / Out-File 默认写 UTF-16（带 BOM），
    #   10-18 真机：`python … > _dump.txt` 之后 read_file 读不出来，模型只好重跑一遍
    script = ("$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "$OutputEncoding=[Text.Encoding]::UTF8; "
              "$PSDefaultParameterValues['Out-File:Encoding']='utf8'; "
              "$PSDefaultParameterValues['Set-Content:Encoding']='utf8'; "
              "$PSDefaultParameterValues['Add-Content:Encoding']='utf8'\n" + command)
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]


class WorkDirBackend(FilesystemBackend, SandboxBackendProtocol):
    """root 下的文件操作（继承 FilesystemBackend，virtual_mode 跳不出 root）+ 在 root 里执行命令。"""

    def __init__(self, root: Path):
        super().__init__(root_dir=str(root), virtual_mode=True)

    @property
    def id(self) -> str:
        return "local"

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        if not command or not isinstance(command, str):
            return ExecuteResponse(output=_t('general.backends.error_command_is_empty'), exit_code=1)
        t = timeout or exec_timeout()
        if os.name == "nt":
            argv, shell = _ps_argv(command), False
            flags = subprocess.CREATE_NO_WINDOW
        else:                                   # 非 Windows（开发机）：sh
            argv, shell, flags = command, True, 0
        try:
            proc = subprocess.Popen(argv, shell=shell, cwd=str(self.cwd), env=_command_env(),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                    creationflags=flags)
        except OSError as e:
            return ExecuteResponse(output=_t('general.backends.error_could_not_start_command_v', v1=e), exit_code=1)
        try:
            out, err = proc.communicate(timeout=t)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            proc.communicate()
            return ExecuteResponse(output=_t('general.backends.error_command_exceeded_v_s_and_was_stopped', v1=t), exit_code=124)
        text = out.decode("utf-8", "replace")
        if err:
            text += "".join(f"\n[stderr] {ln}" for ln in err.decode("utf-8", "replace").strip().splitlines())
        text = text.strip() or "<no output>"
        truncated = len(text) > MAX_OUTPUT
        if truncated:
            text = text[:MAX_OUTPUT] + _t('general.backends.output_exceeded_v_characters_and_was_truncated', v1=MAX_OUTPUT)
        return ExecuteResponse(output=text, exit_code=proc.returncode, truncated=truncated)


class WorkDirFiles(FilesystemBackend):
    """不允许执行命令（GENERAL_SHELL_BACKEND=off）：只有文件操作，execute 工具如实报不支持。"""

    def __init__(self, root: Path):
        super().__init__(root_dir=str(root), virtual_mode=True)


# ------------------------------------------------------------------ 真实路径 → 虚拟路径

_PATH_ARGS = {"ls": "path", "read_file": "file_path", "write_file": "file_path", "edit_file": "file_path",
              "glob": "path", "grep": "path", "read_document": "file_path", "check_code": "file_path"}


def to_virtual(p: str, root: Path) -> tuple[str | None, str]:
    """D:/x/报告/a.txt（root=D:/x）→ /报告/a.txt。虚拟路径原样返回；root 外的真实路径 → (None, 原因)。"""
    s = str(p or "").strip()
    if not re.match(r"^[a-zA-Z]:", s) and not s.startswith("\\\\"):
        return s, ""
    try:
        rel = Path(os.path.normcase(Path(s).resolve())).relative_to(os.path.normcase(root))
    except (ValueError, OSError):
        return None, _t('general.backends.error_v_is_outside_the_working_directory_v_only_files', v1=s, v2=root.as_posix())
    s = rel.as_posix()
    return "/" if s == "." else "/" + s, ""


class WorkDirMiddleware(AgentMiddleware):
    """模型照用户原话写真实路径时，换成虚拟路径（deepagents 的文件工具拒收 D:/... 且报错里叫它改用 /workspace/）。"""

    def __init__(self, root: Path):
        super().__init__()
        self.root = Path(root).resolve()

    async def awrap_tool_call(self, request, handler):
        tc = request.tool_call
        key = _PATH_ARGS.get(tc["name"])
        args = tc.get("args") or {}
        if key and isinstance(args.get(key), str):
            v, err = to_virtual(args[key], self.root)
            if err:
                return ToolMessage(content=err, name=tc["name"], tool_call_id=tc.get("id") or "", status="error")
            if v != args[key]:
                request = request.override(tool_call={**tc, "args": {**args, key: v}})
        return await handler(request)


# ------------------------------------------------------------------ 组装

def build_backend(shell: str, root: Path, *, thread_id: str) -> CompositeBackend:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    default = WorkDirBackend(root) if shell == "local" else WorkDirFiles(root)
    # general/ 是随语言走的基座；mcp/ 是 MCP 工坊的产物，留在 skills 根上两种语言共用（长前缀优先匹配）
    routes: dict = {
        SKILLS_PREFIX: ReadOnlyBackend(FilesystemBackend(root_dir=str(get_base_dir()), virtual_mode=True)),
        f"{SKILLS_PREFIX}mcp/": ReadOnlyBackend(FilesystemBackend(root_dir=str(get_skills_dir() / "mcp"), virtual_mode=True)),
    }
    for p in INTERNAL_PREFIXES:
        routes[p] = FilesystemBackend(root_dir=str(task_dir(thread_id) / p.strip("/")), virtual_mode=True)
    return CompositeBackend(default=default, routes=routes)


def cleanup_backend(backend: CompositeBackend) -> None:
    """本机模式没有要清的（沙箱去掉后保留这个口，handle.close 照调）。"""
    fn = getattr(backend.default, "cleanup", None)
    if callable(fn):
        fn()

"""读写 .env —— 只改动到的那几行，注释、顺序、换行符原样保留。

为什么不用 dotenv.set_key：它会把值统一加引号、不保留行尾注释，
而交付的 .env 里每项后面的中文说明正是给人看的。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import threading
from pathlib import Path

from dotenv import dotenv_values

_lock = threading.RLock()


def backend_port() -> int:
    port = int(os.environ.get("BACKEND_PORT") or "38471")
    if not 1 <= port <= 65535:
        raise ValueError("BACKEND_PORT must be between 1 and 65535")
    return port


def env_path() -> Path:
    """后端实际加载的那份 .env。

    与 main.py 的 load_dotenv() 找到的是同一份：
      V3_ENV_FILE（测试用）> 冻结态 exe 同级 > 开发态仓库根（v3 的上一级）。
    """
    raw = (os.getenv("V3_ENV_FILE") or "").strip()
    if raw:
        return Path(raw).resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / ".env"
    return Path(__file__).resolve().parents[2] / ".env"


def read_env(path: Path | None = None) -> dict[str, str]:
    """文件里写了的键（不含系统环境变量）。文件不存在 → 空。"""
    p = path or env_path()
    if not p.is_file():
        return {}
    return {k: (v or "") for k, v in dotenv_values(p, encoding="utf-8-sig").items()}


def _quote(value: str) -> str:
    """需要时加双引号。含空格/#/引号/反斜杠的值不加引号会被 dotenv 截断或误读。"""
    if value == "" or re.fullmatch(r"[A-Za-z0-9_\-./:@+,=%~]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _line_re(key: str) -> re.Pattern:
    # val：双引号串 / 单引号串 / 裸值（到「空白+#」或行尾为止）；post：行尾注释
    return re.compile(
        r"^(?P<pre>\s*(?:export\s+)?" + re.escape(key) + r"\s*=\s*)"
        r"(?P<val>\"(?:\\.|[^\"\\])*\"|'[^']*'|.*?)"
        r"(?P<post>\s+#.*)?\s*$"
    )


def update_env(changes: dict[str, str | None], path: Path | None = None) -> None:
    """写入改动。value=None → 删掉这一行（回到代码默认值）。

    - 已有的键原地替换值，行尾注释保留；重复出现的同名键只留第一行（免得前后打架）
    - 没有的键追加到文件末尾
    - 换行符（CRLF/LF）、UTF-8 BOM 跟随原文件
    - 先写临时文件再 os.replace，写一半断电也不会留下半截 .env
    - 同步更新 os.environ，写完即生效
    """
    for k, v in changes.items():
        if v is not None and ("\n" in v or "\r" in v):
            raise ValueError(f"{k} 的值不能包含换行")

    p = path or env_path()
    with _lock:
        if p.is_file():
            data = p.read_bytes()
            bom = data.startswith(b"\xef\xbb\xbf")
            text = data.decode("utf-8-sig")
        else:
            bom, text = False, ""
        eol = "\r\n" if "\r\n" in text else "\n"
        lines = text.splitlines()

        pending = dict(changes)
        out: list[str] = []
        seen: set[str] = set()
        for line in lines:
            hit = None
            if not line.lstrip().startswith("#"):
                for key in changes:
                    m = _line_re(key).match(line)
                    if m:
                        hit = (key, m)
                        break
            if hit is None:
                out.append(line)
                continue
            key, m = hit
            if key in seen:            # 重复定义：丢掉后面的
                continue
            seen.add(key)
            pending.pop(key, None)
            value = changes[key]
            if value is None:
                continue               # 恢复默认 = 删行
            out.append(m.group("pre") + _quote(value) + (m.group("post") or ""))

        adds = [(k, v) for k, v in pending.items() if v is not None]
        if adds:
            if out and out[-1].strip():
                out.append("")
            out.append("# ===== 以下由设置页写入 =====")
            out.extend(f"{k}={_quote(v)}" for k, v in adds)

        new_text = eol.join(out) + (eol if out else "")
        payload = (b"\xef\xbb\xbf" if bom else b"") + new_text.encode("utf-8")
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".env.", dir=str(p.parent))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            os.replace(tmp, p)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

        for k, v in changes.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

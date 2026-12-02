"""check_code：写完代码文件后的语法检查（10-20）。只查写法、不运行，所以不用用户确认、也不依赖客户机环境。

验证分三层（prompts 里写给模型）：
  ① check_code 语法检查 —— 每次都做（本工具）
  ② 看本机有没有运行环境（python --version 等）—— 执行命令，要确认
  ③ 真跑一遍 —— 有环境才跑，要确认
后端查得了的：Python（compile，不执行）、JSON、YAML、XML、TOML。PowerShell / bat / js 等查不了，如实说跳过。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import json
from pathlib import Path
from typing import Callable

from langchain_core.tools import tool

CHECKABLE = (".py", ".pyw", ".json", ".yaml", ".yml", ".xml", ".toml")


def _read(p: Path) -> str:
    raw = p.read_bytes()
    for e in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(e)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def check_text(text: str, ext: str, name: str = "<file>") -> tuple[bool | None, str]:
    """(True 通过 / False 有错 / None 查不了, 说明)。"""
    ext = ext.lower()
    try:
        if ext in (".py", ".pyw"):
            # compile 只做语法分析，不执行任何代码（不会 import、不会跑顶层语句）
            compile(text, name, "exec", dont_inherit=True)
            return True, _t('general.code_check.python_syntax_is_valid_syntax_check_only_the_code_was')
        if ext == ".json":
            json.loads(text)
            return True, _t('general.code_check.json_format_is_valid')
        if ext in (".yaml", ".yml"):
            import yaml
            list(yaml.safe_load_all(text))
            return True, _t('general.code_check.yaml_format_is_valid')
        if ext == ".xml":
            import xml.etree.ElementTree as ET
            ET.fromstring(text)
            return True, _t('general.code_check.xml_format_is_valid')
        if ext == ".toml":
            import tomllib
            tomllib.loads(text)
            return True, _t('general.code_check.toml_format_is_valid')
    except SyntaxError as e:
        line = (e.text or "").rstrip("\n")
        return False, _t('general.code_check.syntax_error_line_v_v', v1=e.lineno, v2=e.msg) + (f"\n    {line}" if line else "")
    except Exception as e:  # noqa: BLE001 —— json / yaml / xml / toml 的报错类型各不相同
        return False, _t('general.code_check.format_error_v_v', v1=type(e).__name__, v2=str(e)[:300])
    return None, _t('general.code_check.the_backend_cannot_check_syntax_for_v_files_skipped_run', v1=ext or _t('general.code_check.this_type_of'))


def make_check_code_tool(root: Path, resolve: Callable[[Path, str], tuple[Path | None, str]]):
    root = Path(root)

    @tool(description=_t('general.code_check.check_syntax_of_code_configuration_files_in_the_working_directory'))
    def check_code(file_path: str) -> str:
        """检查工作目录里代码 / 配置文件的语法（只检查写法，不运行），不用用户确认。
        支持 .py / .json / .yaml / .xml / .toml；其他类型会说明查不了。
        写完代码文件后先用它查一遍；有错就改文件再查，不要原样交付。"""
        p, err = resolve(root, file_path)
        if err:
            return f"Error: {err}"
        if not p.is_file():
            return _t('general.code_check.error_file_does_not_exist_v', v1=file_path)
        ok, msg = check_text(_read(p), p.suffix, p.name)
        if ok is False:
            return f"Error: {file_path} {msg}"
        return _t('script.sandbox_verify.v_v', v1=file_path, v2=msg)

    return check_code

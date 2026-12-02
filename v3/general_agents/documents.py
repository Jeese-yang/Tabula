"""read_document：把工作目录里的常见文件转成文字（10-18，发票任务真机后加）。

为什么要有：内置 read_file 只认 UTF-8 文本，pdf / xlsx / docx 一律读不了 →
  主助手只能用 `python -c` 去读（每次都要用户确认、还依赖客户机装着 Python 和库）；
  评审员不能执行命令 → 二进制交付物完全看不到，评审形同虚设（10-18：发票汇总.xlsx 评审"均未逐项核实"）。
所以用后端自己的 Python 读，只读、不用确认，主助手和评审员都挂。

只能读工作目录里的文件（路径规则同 gates._ws_file）。输出过长就截断，并说明怎么分段读。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import json
import re
from pathlib import Path
from typing import Callable

from langchain_core.tools import tool

MAX_CHARS = 20000          # 一次最多回多少字（DeepSeek 64K 上下文，一个工具结果别吃太多）
DEFAULT_ROWS = 200         # 表格默认每个 sheet 读多少行
MAX_FILE_MB = 50

TEXT_EXT = {".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xml", ".html", ".htm", ".yaml", ".yml",
            ".ini", ".cfg", ".conf", ".py", ".js", ".ts", ".sql", ".bat", ".ps1", ".sh"}
SUPPORTED = sorted({".pdf", ".xlsx", ".xlsm", ".xls", ".docx", ".pptx"} | TEXT_EXT)


def _cut(text: str, hint: str) -> str:
    if len(text) <= MAX_CHARS:
        return text
    return text[:MAX_CHARS] + _t('general.documents.content_exceeded_v_characters_and_was_truncated_v', v1=MAX_CHARS, v2=hint)


def _squeeze(text: str) -> str:
    """版面排序后的 pdf 文字里有大段空格（发票实测一行几百个）：压成 3 个，空行最多留 1 行。省 token，不丢分栏感。"""
    lines = [re.sub(r" {4,}", "   ", ln.rstrip()) for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln.strip() or (out and out[-1].strip()):
            out.append(ln)
    return "\n".join(out).strip()


def _pages(spec: str, n: int) -> tuple[list[int], str]:
    """"1-3,5" → [0,1,2,4]（0 起）；空 = 全部。"""
    if not (spec or "").strip():
        return list(range(n)), ""
    out: list[int] = []
    try:
        for part in str(spec).replace("，", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = part.split("-", 1)
                out.extend(range(int(a) - 1, min(int(b), n)))
            else:
                out.append(int(part) - 1)
    except ValueError:
        return [], _t('general.documents.invalid_pages_syntax_v_use_a_value_such_as', v1=spec)
    out = [i for i in dict.fromkeys(out) if 0 <= i < n]
    return (out, "") if out else ([], _t('general.documents.pages_v_is_out_of_range_v_pages_total', v1=spec, v2=n))


# ------------------------------------------------------------------ 各格式

def read_pdf(p: Path, pages: str = "") -> str:
    import fitz  # PyMuPDF
    with fitz.open(p) as doc:
        idx, err = _pages(pages, doc.page_count)
        if err:
            return f"Error: {err}"
        parts = [_t('general.documents.pdf_v_pages_total_showing_pages_v_v', v1=doc.page_count, v2=', '.join(str(i + 1) for i in idx[:20]), v3=' …' if len(idx) > 20 else '')]
        empty = 0
        for i in idx:
            # sort=True：按版面从上到下、从左到右排，发票这类表格版式读出来顺序才对
            t = _squeeze(doc[i].get_text("text", sort=True))
            if not t:
                empty += 1
            parts.append(_t('general.documents.page_v_v', v1=i + 1, v2=t or _t('general.documents.this_page_has_no_text_layer')))
    if empty == len(idx):
        parts.append(_t('general.documents.all_pages_have_no_text_layer_this_is_probably_a'))
    return _cut("\n".join(parts), _t('general.documents.read_page_ranges_using_pages_e_g_pages'))


def _fmt_cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).replace("\n", " ").replace("|", "／")


def _table(rows: list[list], total: int, title: str, limit: int) -> str:
    lines = [_t('general.documents.v_v_rows_total_showing_the_first_v_columns_separated', v1=title, v2=total, v3=min(limit, total))]
    for r in rows[:limit]:
        lines.append(" | ".join(_fmt_cell(v) for v in r).rstrip(" |"))
    if total > limit:
        lines.append(_t('general.documents.v_more_rows_are_not_shown_increase_max_rows_or', v1=total - limit))
    return "\n".join(lines)


def read_xlsx(p: Path, sheet: str = "", max_rows: int = DEFAULT_ROWS) -> str:
    from openpyxl import load_workbook
    # data_only：读公式的计算结果（没在 Excel 里存过的新文件，公式格会是空，说明一下）
    wb = load_workbook(p, read_only=True, data_only=True)
    try:
        names = wb.sheetnames
        if sheet and sheet not in names:
            return _t('general.documents.error_no_sheet_named_v_available_sheets_v', v1=sheet, v2=', '.join(names))
        out = [_t('general.documents.excel_v_sheets_v', v1=len(names), v2=', '.join(names))]
        for n in ([sheet] if sheet else names):
            ws = wb[n]
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            while rows and all(v is None for v in rows[-1]):
                rows.pop()
            out.append(_table(rows, len(rows), _t('general.documents.sheet_v', v1=n), max_rows))
    finally:
        wb.close()
    return _cut("\n\n".join(out), _t('general.documents.read_one_sheet_at_a_time_using_sheet_or_decrease'))


def read_xls(p: Path, sheet: str = "", max_rows: int = DEFAULT_ROWS) -> str:
    import xlrd
    book = xlrd.open_workbook(str(p))
    names = book.sheet_names()
    if sheet and sheet not in names:
        return _t('general.documents.error_no_sheet_named_v_available_sheets_v', v1=sheet, v2=', '.join(names))
    out = [_t('general.documents.excel_legacy_xls_format_v_sheets_v', v1=len(names), v2=', '.join(names))]
    for n in ([sheet] if sheet else names):
        sh = book.sheet_by_name(n)
        rows = [sh.row_values(i) for i in range(min(sh.nrows, max_rows))]
        out.append(_table(rows, sh.nrows, _t('general.documents.sheet_v', v1=n), max_rows))
    return _cut("\n\n".join(out), _t('general.documents.read_one_sheet_at_a_time_using_sheet_or_decrease'))


def read_docx(p: Path) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(str(p))
    out = [_t('general.documents.word_document')]
    n_tab = 0
    # 按正文顺序：段落和表格穿插（d.paragraphs / d.tables 分开取会丢顺序）
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(el, d)
            t = para.text.strip()
            if t:
                style = (para.style.name or "") if para.style is not None else ""
                out.append(f"{'#' * min(int(style[-1]), 6)} {t}" if style.startswith("Heading") and style[-1:].isdigit()
                           else t)
        elif tag == "tbl":
            n_tab += 1
            tb = Table(el, d)
            rows = [[c.text.strip() for c in r.cells] for r in tb.rows]
            out.append(_table(rows, len(rows), _t('general.documents.table_v', v1=n_tab), DEFAULT_ROWS))
    return _cut("\n".join(out), _t('general.documents.the_document_is_too_long_only_the_beginning_is_shown'))


def read_pptx(p: Path) -> str:
    from pptx import Presentation
    prs = Presentation(str(p))
    out = [_t('general.documents.ppt_v_slides_total', v1=len(prs.slides))]
    for i, s in enumerate(prs.slides, 1):
        texts = []
        for sh in s.shapes:
            if sh.has_text_frame:
                t = sh.text_frame.text.strip()
                if t:
                    texts.append(t)
            elif getattr(sh, "has_table", False) and sh.has_table:
                rows = [[c.text.strip() for c in r.cells] for r in sh.table.rows]
                texts.append(_table(rows, len(rows), _t('general.documents.table'), DEFAULT_ROWS))
        notes = s.notes_slide.notes_text_frame.text.strip() if s.has_notes_slide else ""
        out.append(_t('general.documents.slide_v', v1=i) + ("\n".join(texts) or _t('general.documents.no_text'))
                   + (_t('general.documents.notes_v', v1=notes) if notes else ""))
    return _cut("\n".join(out), _t('general.documents.the_ppt_is_too_long_only_the_beginning_is_shown'))


def read_text(p: Path) -> str:
    """文本类：自动识别编码（中文 Windows 上的 csv / txt 常是 GBK，read_file 读不了）。"""
    raw = p.read_bytes()
    if not raw:
        return _t('general.documents.empty_file')
    # ★ 先按 UTF-8 → GB18030（GBK 的超集）严格解：客户机是中文 Windows，这两种占绝大多数。
    #   直接交给 charset_normalizer 的话，短的 GBK 文件常被认成韩文 cp949（verify 实测），读出来全是乱码。
    text, enc = "", ""
    for e in ("utf-8-sig", "gb18030"):
        try:
            text, enc = raw.decode(e), e
            break
        except UnicodeDecodeError:
            continue
    if not enc:
        from charset_normalizer import from_bytes
        best = from_bytes(raw).best()
        if best is None:
            return _t('general.documents.error_this_does_not_appear_to_be_a_text_file_2')
        text, enc = str(best), best.encoding
    if "\x00" in text[:2000]:
        return _t('general.documents.error_this_does_not_appear_to_be_a_text_file')
    if p.suffix.lower() == ".json":
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=1)
        except ValueError:
            pass
    return _cut(_t('general.documents.text_encoding_v_v_characters_v', v1=enc, v2=len(text), v3=text), _t('general.documents.text_is_too_long_use_read_file_offset_limit_for'))


def read_any(p: Path, *, pages: str = "", sheet: str = "", max_rows: int = DEFAULT_ROWS) -> str:
    ext = p.suffix.lower()
    if p.stat().st_size > MAX_FILE_MB * 1024 * 1024:
        return _t('general.documents.error_file_exceeds_v_mb_and_cannot_be_read_here', v1=MAX_FILE_MB)
    max_rows = max(1, min(int(max_rows or DEFAULT_ROWS), 2000))
    if ext == ".pdf":
        return read_pdf(p, pages)
    if ext in (".xlsx", ".xlsm"):
        return read_xlsx(p, sheet, max_rows)
    if ext == ".xls":
        return read_xls(p, sheet, max_rows)
    if ext == ".docx":
        return read_docx(p)
    if ext == ".pptx":
        return read_pptx(p)
    if ext in TEXT_EXT or not ext:
        return read_text(p)
    if ext in (".doc", ".ppt"):
        return _t('general.documents.error_v_is_a_legacy_office_format_that_cannot_be', v1=ext, v2=ext)
    return _t('general.documents.error_unsupported_format_v_supported_v', v1=ext, v2=', '.join(SUPPORTED))


# ------------------------------------------------------------------ 工具

def make_read_document_tool(root: Path, resolve: Callable[[Path, str], tuple[Path | None, str]]):
    """resolve = gates._ws_file：只认工作目录里的路径。"""
    root = Path(root)

    @tool(description=_t('general.documents.read_files_in_the_working_directory_as_text_supports_pdf'))
    def read_document(file_path: str, pages: str = "", sheet: str = "", max_rows: int = DEFAULT_ROWS) -> str:
        """读工作目录里的文件内容，转成文字。支持 pdf、Excel（xlsx/xlsm/xls）、Word（docx）、PPT（pptx），
        以及 GBK 等非 UTF-8 编码的 txt/csv。只读，不用用户确认。

        file_path：工作目录里的文件，如 /发票/a.pdf。
        pages：只给 pdf 用，如 "1-3,5"；不填 = 全部页。
        sheet：只给 Excel 用，sheet 名；不填 = 全部 sheet。
        max_rows：Excel 每个 sheet 最多读几行，默认 200。
        """
        p, err = resolve(root, file_path)
        if err:
            return f"Error: {err}"
        if not p.is_file():
            return _t('general.documents.error_file_does_not_exist_v_use_ls_glob_to', v1=file_path)
        try:
            return read_any(p, pages=pages, sheet=sheet, max_rows=max_rows)
        except Exception as e:  # noqa: BLE001  坏文件 / 加密 pdf 等：如实报，不打崩 agent
            return _t('general.documents.error_could_not_read_v_v_v_the_file_may', v1=file_path, v2=type(e).__name__, v3=str(e)[:200])

    return read_document

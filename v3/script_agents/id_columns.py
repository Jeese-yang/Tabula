"""ID 类列识别 —— 确定性规则，供 plan / codegen / verify 三处复用。

★ 为什么需要这个模块（2026-08-03 真机暴露的真 bug）：

真机跑出的脚本用裸 `pd.read_excel(path)` 读表，于是纯数字的 ID 列被 pandas
读成 int64/float64：

    输入 110101199003078888  →  输出 110101199003078896   ← 末位被 float 精度改掉
    输入 0012345             →  输出 12345                ← 前导零丢失

**三道关卡全都放过了它**：
  · static_review 只查语法/安全/契约，不查语义
  · 三遍验证判"跑不跑通、报错优不优雅"，**不判数据保真**
  · LLM 评审看 stdout 和文件清单，看不见单元格里的值变了
而用户拿到脚本就直接跑 —— 身份证号错一位、订单号丢前导零，都是**静默**的严重错误
（比崩掉坏得多：崩了会重来，静默错会一路流到下游系统）。

基座 skill 里其实写了 `dtype=str`，但措辞是"**只在**需要保留原样时用"——
那是在**警告别乱用**，没说**什么时候必须用**。提示词层面的"大概率遵守"不够，
所以这里做成确定性识别 + 确定性检查。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.script_agents.prompts import load_prompt

import re

# 列名里出现这些词 → 极可能是"标识符"而非"数值"。
# 判据是【语义】：这些东西从不参与算术运算，只用来标识/匹配，所以精度损失是纯损失。
_ID_NAME_PATTERNS = (
    "身份证", "证号", "编号", "编码", "代码", "卡号", "账号", "帐号",
    "手机", "电话", "邮编", "税号", "工号", "学号", "订单号", "单号",
    "流水号", "序列号", "条码", "条形码", "sku", "id", "no.", "code",
    "number", "phone", "tel", "zip", "serial", "barcode",
)

# 这些词出现在列名里 → 是真数值，别误判成 ID（"金额编号"这种混合名以 ID 为准，
# 所以本表只用于"列名没命中 ID 词"时的兜底判断，不覆盖 ID 判定）
_NUMERIC_NAME_HINTS = (
    "金额", "价格", "单价", "总额", "销售额", "成本", "利润", "数量", "重量",
    "面积", "年龄", "评分", "占比", "比率", "百分比", "次数", "时长", "温度",
)


def looks_like_id_column(name: str, col_info: dict | None = None) -> bool:
    """判断一列是否该按【字符串】读入（保原样），而不是按数值。

    两条判据，任一成立即算 ID 列：
      1. 列名命中标识符词表（"客户身份证号"→ 命中"身份证"）
      2. 样例值全是纯数字、且**长得超出安全整数范围或带前导零**
         —— 这两种是真正会被写坏的形态，与列名无关（列名可能是英文缩写）

    宁可多判（多加个 dtype=str 只是让列变成文本，无害）也不漏判
    （漏判 = 静默数据损坏）。这个不对称是本函数存在的理由。
    """
    lower = (name or "").lower()

    for pat in _ID_NAME_PATTERNS:
        if pat in lower:
            return True

    if not col_info:
        return False

    samples = [str(v) for v in (col_info.get("sample_values") or []) if v is not None]
    if not samples:
        return False

    pure_digits = [s for s in samples if re.fullmatch(r"\d+", s.strip())]
    if len(pure_digits) < max(1, len(samples) // 2):
        return False

    # 列名明确是数值语义 → 不当 ID（"数量" 就算全是数字也是数值）
    if any(h in lower for h in _NUMERIC_NAME_HINTS):
        return False

    for s in pure_digits:
        t = s.strip()
        # 前导零：一转数值必丢
        if len(t) > 1 and t.startswith("0"):
            return True
        # 超过 15 位：float64 尾数只有 53 位，18 位身份证必然被改位
        if len(t) >= 16:
            return True
    return False


def detect_id_columns(profile: dict) -> list[str]:
    """从数据画像里挑出所有该按字符串读的列。"""
    out = []
    for c in (profile or {}).get("columns", []):
        name = c.get("name", "")
        if name and looks_like_id_column(name, c):
            out.append(name)
    return out


def dtype_directive(id_cols: list[str]) -> str:
    """生成给 codegen 的硬性指令片段（注入 prompt）。"""
    if not id_cols:
        return ""
    listed = _t('analysis.text.list_separator').join(id_cols)
    quoted = ", ".join(f'"{c}"' for c in id_cols)
    return (
        load_prompt('id_columns', 'directive').format(v1=listed, v2=quoted)
    )


def fidelity_check_snippet(id_cols: list[str]) -> str:
    """生成"数据保真检查"代码片段，嵌进沙箱 harness 里跑。

    思路：读回脚本产出的每个 xlsx，把 ID 列的值与**输入文件**里的值比对
    （两边都用 dtype=str 读，比的是"字面值有没有变"）。
    输出里出现源数据里没有的值 → 说明这一列被转换过了。
    比"检查 dtype"更本质 —— dtype 是 object 也可能已经被改过再转回字符串。

    ★ 必须产出【模块级、零缩进】的代码：harness 在模块级插入这个片段。
      第一版写成了函数体内的缩进形态，插进去直接 IndentationError，
      而调用处的 try/except 把它当"检查本身出错"吞掉了 ——
      于是检查看着在跑、实际永远返回 ok=True（等于没有这道关卡）。
      这正是本项目反复栽的那类坑：**兜底 except 会把"功能根本没生效"伪装成"没问题"**。
      所以 _verify_selftest 里必须有一条"保真检查真的抓到坏脚本"的负向用例，
      而不是只测"好脚本能过"。
    """
    if not id_cols:
        return ("def _check_fidelity(src_path, out_dir):\n"
                "    return {'checked': False, 'ok': True, 'detail': 'no id columns'}\n")
    # ★ 2026-09-28：源表按选定 sheet 读（harness 里的 SRC_SHEET），产出按【全部 sheet】读 ——
    #   产物契约改成"一个 xlsx、多组写多个 sheet"之后，只读第一个 sheet 会漏查其余各组。
    return (
        f"ID_COLS = {id_cols!r}\n"
        "def _check_fidelity(src_path, out_dir):\n"
        "    import glob as _g\n"
        "    _sheet = globals().get('SRC_SHEET') or 0\n"
        "    try:\n"
        "        src = pd.read_excel(src_path, sheet_name=_sheet, dtype=str)\n"
        "    except Exception as e:\n"
        "        return {'checked': False, 'ok': True,\n"
        "                'detail': 'src read fail: ' + str(e)}\n"
        "    cols = [c for c in ID_COLS if c in src.columns]\n"
        "    if not cols:\n"
        "        return {'checked': False, 'ok': True, 'detail': 'no id col in src'}\n"
        "    bad = []\n"
        "    outs = [p for p in _g.glob(os.path.join(out_dir, '**', '*.xlsx'),\n"
        "                               recursive=True)\n"
        "            if os.path.abspath(p) != os.path.abspath(src_path)]\n"
        "    for p in outs:\n"
        "        try:\n"
        "            books = pd.read_excel(p, sheet_name=None, dtype=str)\n"
        "        except Exception:\n"
        "            continue\n"
        "        for sname, got in books.items():\n"
        "            for c in cols:\n"
        "                if c not in got.columns:\n"
        "                    continue\n"
        "                want = set(src[c].dropna().astype(str))\n"
        "                have = set(got[c].dropna().astype(str))\n"
        "                lost = [v for v in (have - want)][:3]\n"
        "                if lost:\n"
        "                    bad.append(os.path.basename(p) + '[' + str(sname) + ']" + _t('script.id_columns.fidelity_column') + "' + c +\n"
        "                               '" + _t('script.id_columns.fidelity_values') + "' + str(lost))\n"
        "    return {'checked': True, 'ok': not bad, 'detail': '; '.join(bad[:5]),\n"
        "            'columns': cols}\n"
    )

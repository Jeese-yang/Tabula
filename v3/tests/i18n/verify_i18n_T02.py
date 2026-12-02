"""T02 离线验收：19 份基座翻译、中文基线及参考代码行为。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.i18n.verify_i18n_T02
只读基座；样例用合成数据、Streamlit 替身和模拟 read_excel，不读写 registry / memory。
T12 后标题和选列/方案注释按公共契约翻译，中文原件仍受哈希保护。
用户明确允许翻译示例列名、标题和提示文本，Python 计算逻辑及非文案常量须不变。
"""
from __future__ import annotations

import ast
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import warnings
from unittest.mock import patch
from v3.tests.i18n.verify_i18n_T12 import expected_headings, actual_headings, english_contract, skill_baseline_bytes

SKILLS = Path(__file__).resolve().parents[2] / "skills"
# 2026-11-16，任何 T02 修改发生前记录的原文件字节哈希。
ZH_SHA256 = {
    "viz_area.md": "9310b181f910af547e85bfa7de17aa7a2860114d9cd1b7d0861787f8d5067d2e",
    "viz_bar_dot.md": "e5f48c9298b965a409e55fe4e1e6efda8fba6a7351d20d12fdb1ada39c10a825",
    "viz_boxplot.md": "af70b13a1cf221e2c09c8f54a6c2c94f5abb66566edd41d97822ef18ccf65074",
    "viz_bubble.md": "1bd7fadf2c17dc7552d98639fb9fea36bfe1508e7a8469c2354e93d5f45ceb82",
    "viz_bullet.md": "76d39e9146eb971077e9b993547a0b1087d45a44ddc82fcd971b4a7a5c44d776",
    "viz_category.md": "2b163e4cd4389554c77c2f2fa94a1ecdcdb7a05339fc5b02811a42cea2b2a15a",
    "viz_combo.md": "8f35f0345740c42c90089523d376f46932a3150025b3a7e8624bec4ec4d0c20f",
    "viz_correlation.md": "ecbdd8e7aae9cdb2d293d4668e785ce40d25babba1c4c37bf9f0dc6b32f86170",
    "viz_distribution.md": "c0f5fd25277388a6cce5d13caff7de1773841f902ecfd5a6b6478e142650c77c",
    "viz_grouped_bar.md": "c467c212e3d869b79980f0ec1430b96c4c58821796170d77e9b1f31b6af06ee9",
    "viz_radar.md": "5938a26606a5aeda3d4cae4b3f190607241afc64fdc72f76ae47d93512a3fac7",
    "viz_sankey.md": "046fd23af49cf2009b82a7767de865409744183d4abb35ee1392880e03a5e141",
    "viz_treemap.md": "1a8398c749c67025c79b0c44cb32c0382d9185c7cd491899b122939f92023539",
    "viz_trend.md": "4005da90b12d8cbaa81cb0172e16f0aa013a10e347955f1198905f8eb3fbb10e",
    "viz_waterfall.md": "8a72e35d8ddd9a1fd73b0d2f70740ff53b156a037482445dba6829ed205a55e4",
    "data_loading.md": "e17f23014be7c9783c29304142d38979529bb51cc80abad8fe67a2638bdc2b98",
    "data_cleaning.md": "24bcabc445fb6c5ece7611ef0ae8e242f5c65a1bb05650cfe5d63a167f379c31",
    "statistical_analysis.md": "a8ffe29d02fb0267530aaba8eb6b7d3b3fcd8939a6a4e49eee5f036d816a9418",
    "dashboard_layout.md": "b30b8972080ba186590adc03ebc96dd4324e7dc51f53a42043f5a8f41be96378",
}
CJK = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0002fa1f]"
)
HEADING = re.compile(r"^#{1,6}\s")
CONTRACT = re.compile(r"^\s*# (?:选定列|选定方案|Selected columns|Selected plan):")
# 命名聚合的中文关键字是输出列名，同示例列名一起翻译；不是更改计算函数或 API 参数。
COLUMNS = {
    "累计交易金额": "cumulative_transaction_amount",
    "客户编号": "customer_number", "交易日期": "transaction_date",
    "调单银行": "retrieval_bank", "收付标志": "payment_direction",
    "交易金额": "transaction_amount", "交易余额": "transaction_balance",
    "交易时间": "transaction_time", "交易笔数": "transaction_count",
    "审批阶段": "approval_stage", "笔数": "transaction_count",
    "方向金额": "signed_amount", "台阶": "step", "净额": "Net amount",
    "记录总数": "total_records", "记录数": "record_count",
    "唯一值数": "unique_count", "唯一日期数": "unique_dates",
    "姓名": "name", "编号": "number", "日期": "date", "时间": "time",
}
FIXED_LITERALS = {**COLUMNS, "未知": "Unknown", "万": " x10k", "亿": " x100M"}


def sections(text: str):
    """分开标题、契约、正文、代码；前两类按 T12 对照其英文译文。"""
    headings, contracts, prose, code = [], [], [], []
    blocks, fences, current = [], [], []
    inside = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fences.append(line)
            if inside:
                blocks.append("\n".join(current))
                current = []
            inside = not inside
            continue
        if inside:
            current.append(line)
        if CONTRACT.match(line):
            contracts.append(line)
        elif not inside and HEADING.match(line):
            headings.append(line)
        elif inside:
            code.append((number, line))
        else:
            prose.append((number, line))
    if inside:
        raise AssertionError("unclosed Markdown code fence")
    return headings, contracts, prose, code, blocks, fences


def compare_python(source, translated, location="root") -> None:
    """比较每个 AST 字段，仅放行中文文案/列名翻译，保留控制流、数字、配色及 API。"""
    if isinstance(source, ast.Constant) and isinstance(source.value, str):
        assert isinstance(translated, ast.Constant), location
        assert isinstance(translated.value, str), location
        original, english = source.value, translated.value
        if original in FIXED_LITERALS:
            assert english == FIXED_LITERALS[original], (location, original, english)
        elif CJK.search(original):
            assert english and not CJK.search(english), (location, english)
            # 特别保护 hovertemplate 的 Plotly 插值表达式。
            assert re.findall(r"\{[^{}]*\}", original) == re.findall(r"\{[^{}]*\}", english), location
        else:
            assert original == english, (location, original, english)
        return
    assert type(source) is type(translated), (location, type(source), type(translated))
    if isinstance(source, ast.AST):
        for key, value in ast.iter_fields(source):
            other = getattr(translated, key)
            if isinstance(source, ast.keyword) and key == "arg" and value in COLUMNS:
                assert other == COLUMNS[value], (location, value, other)
            else:
                compare_python(value, other, f"{location}.{key}")
    elif isinstance(source, list):
        assert len(source) == len(translated), (location, len(source), len(translated))
        for index, (left, right) in enumerate(zip(source, translated)):
            compare_python(left, right, f"{location}[{index}]")
    else:
        assert source == translated, (location, source, translated)


class StreamlitStub:
    """只收集真实 Plotly 图和 UI 文案，不启动 Streamlit 服务。"""
    def __init__(self):
        self.sidebar = self
        self.figures = []
        self.texts = []

    def plotly_chart(self, figure, **kwargs):
        self.figures.append(figure)

    def title(self, value):
        self.texts.append(value)

    header = subheader = markdown = title

    def columns(self, count):
        return [self] * count

    def multiselect(self, label, *, options, default):
        self.texts.append(label)
        return default

    def date_input(self, label, *, value, **kwargs):
        self.texts.append(label)
        return value

    def metric(self, label, value):
        self.texts.extend([label, value])


def english_columns(value: str) -> str:
    for original in sorted(COLUMNS, key=len, reverse=True):
        value = value.replace(original, COLUMNS[original])
    return value


def trace_values(figure):
    # 直接比较图表承载的数据、分组、大小及流向，不把翻译后的标题当成数值差异。
    fields = {"type", "x", "y", "z", "r", "theta", "values", "labels", "customdata", "measure", "link", "node", "marker"}

    def normalize(value):
        if isinstance(value, str):
            return english_columns(value)
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items()}
        return value

    return [normalize({k: v for k, v in trace.items() if k in fields})
            for trace in json.loads(figure.to_json())["data"]]


def run_example(code, frame, pd, px, go):
    st = StreamlitStub()
    env = {"df": frame.copy(deep=True), "pd": pd, "px": px, "go": go, "st": st}
    output = io.StringIO()
    # read_excel 只允许样例固定路径，但不给它访问实际文件的机会。
    def read_excel(path):
        assert path == "/home/daytona/data/input.xlsx", path
        return frame.copy(deep=True)
    with patch.object(pd, "read_excel", side_effect=read_excel), \
            patch("socket.create_connection", side_effect=AssertionError("offline verification")), \
            warnings.catch_warnings(), redirect_stdout(output):
        warnings.simplefilter("ignore", FutureWarning)
        exec(compile(code, "<T02 synthetic example>", "exec"), env)
    return env, st, output.getvalue()


def verify_examples(name, source_blocks, english_blocks, pd, px, go):
    dates = pd.date_range("2026-01-01", periods=60, freq="2D")
    fixture = pd.DataFrame({
        "调单银行": [f"Bank {i % 5}" for i in range(60)],
        "收付标志": ["Incoming" if i % 2 else "Outgoing" for i in range(60)],
        "交易金额": [float(100 + i * 13) for i in range(60)],
        "交易余额": [float(50000 + i * 29) for i in range(60)],
        "交易时间": dates,
        "审批阶段": [f"Stage {i % 4}" for i in range(60)],
        "客户编号": [1000 + i // 2 for i in range(60)],
        "姓名": [f"Customer {i // 2}" for i in range(60)],
        "日期": dates,
    })
    if name == "data_cleaning.md":
        fixture.loc[0, "交易余额"] = float("nan")
        fixture.loc[1, "姓名"] = None
        fixture = pd.concat([fixture, fixture.iloc[[2]]], ignore_index=True)
    count = 0
    for source, english in zip(source_blocks, english_blocks):
        if not ast.parse(source).body:
            continue  # 只有契约注释的代码块，不算可执行案例。
        left, zh_st, _ = run_example(source, fixture, pd, px, go)
        right, en_st, stdout = run_example(english, fixture.rename(columns=english_columns), pd, px, go)
        assert len(zh_st.figures) == len(en_st.figures) == (1 if name.startswith("viz_") else 0), name
        for zh_fig, en_fig in zip(zh_st.figures, en_st.figures):
            assert trace_values(zh_fig) == trace_values(en_fig), f"{name}: chart data changed"
            assert not CJK.search(json.dumps(json.loads(en_fig.to_json()), ensure_ascii=False)), name
        assert not CJK.search(stdout + "\n".join(map(str, en_st.texts))), f"{name}: non-English runtime output"
        # 缺失值占位也是本次获准翻译的文字，不是清洗数值/行数的差异。
        expected_frame = left["df"].rename(columns=english_columns).replace({"未知": "Unknown"})
        pd.testing.assert_frame_equal(expected_frame, right["df"])
        if name == "dashboard_layout.md":
            assert right["_short"](12000) == "1.20 x10k"
            assert right["_short"](340000000) == "3.40 x100M"
        count += 1
    return count


def main() -> int:
    passed = failed = examples = 0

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

    check("scope: 15 viz bases + 4 data/dashboard bases", lambda: require(
        {p.name for p in SKILLS.glob("viz_*.md")} == {n for n in ZH_SHA256 if n.startswith("viz_")}
        and len(ZH_SHA256) == 19))
    import pandas as pd
    import plotly.express as px
    import plotly.graph_objects as go

    for name, digest in ZH_SHA256.items():
        source_path, english_path = SKILLS / name, SKILLS / "en" / name
        check(f"{name}: paired files", lambda: require(source_path.is_file() and english_path.is_file()))
        if not source_path.is_file() or not english_path.is_file():
            continue
        source, english = source_path.read_text(encoding="utf-8"), english_path.read_text(encoding="utf-8")
        check(f"{name}: Chinese baseline preserved", lambda: require(sha256(skill_baseline_bytes(source_path, 'zh')).hexdigest() == digest))
        zh, en = sections(source), sections(english)
        check(f"{name}: all Markdown headings translated in order", lambda: require(expected_headings(source) == actual_headings(english)))
        check(f"{name}: complete contract lines translated", lambda: require([english_contract(line) for line in zh[1]] == en[1]))
        check(f"{name}: English prose", lambda: require(
            not [(n, line) for n, line in en[2] if CJK.search(line)], str([(n, line) for n, line in en[2] if CJK.search(line)])))
        check(f"{name}: English code/comments except contracts", lambda: require(
            not [(n, line) for n, line in en[3] if CJK.search(line)], str([(n, line) for n, line in en[3] if CJK.search(line)])))
        check(f"{name}: code fences unchanged", lambda: require(zh[5] == en[5]))

        def code_structure():
            require(len(zh[4]) == len(en[4]))
            for index, (left, right) in enumerate(zip(zh[4], en[4]), 1):
                compare_python(ast.parse(left), ast.parse(right), f"{name} block {index}")

        check(f"{name}: Python syntax and computation unchanged", code_structure)

        def smoke():
            nonlocal examples
            examples += verify_examples(name, zh[4], en[4], pd, px, go)

        check(f"{name}: synthetic examples match source results", smoke)
    print(f"\nT02: {passed} passed, {failed} failed; {examples} executable examples compared.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

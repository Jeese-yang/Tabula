"""插入端离线验收 —— 纯决策 + 子图 interrupt。不调 LLM、不碰生产 yaml。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.tests.studios.verify_viz_studio

也由 `v3.tests.verify_sub_agents.layer2_viz_insert` 调用。
"""
from __future__ import annotations

from pathlib import Path

from v3.viz_studio.models import ClassifyResult, decide_action, normalize_skill_name, resolve_compare_choice
from v3.agents.viz_bases import sanitize_display_title


_PASS: list[str] = []
_FAIL: list[str] = []


def _ck(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        _PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        _FAIL.append(name)
        print(f"  [FAIL] {name}  — {detail}")


def _bases():
    from v3.agents.viz_bases import VizBase
    return [
        VizBase("viz_trend", ("line_chart",), "viz_trend.md",
                when_to_use="趋势", simple_when="time_metric", simple_title="趋势走势"),
        VizBase("viz_distribution", ("pie_chart",), "viz_distribution.md",
                when_to_use="占比", simple_when="cat_metric", simple_title="分布占比",
                simple_position="top_right"),
        VizBase("viz_category", ("bar_chart",), "viz_category.md"),
    ]


def test_normalize_and_choice() -> None:
    _ck("饼图.md 无法 ASCII 改写 → 空（交给 LLM 起名）",
        normalize_skill_name("饼图.md") == "")
    _ck("Viz-Pie → viz_pie",
        normalize_skill_name("Viz-Pie") == "viz_pie")
    _ck("viz_trend_v7 直接非法",
        normalize_skill_name("viz_trend_v7.md") == "")
    _ck("空 resume / confirm → 保留原版（覆盖要明确点头）",
        resolve_compare_choice(None) == "original"
        and resolve_compare_choice({"action": "confirm"}) == "original"
        and resolve_compare_choice("") == "original")
    _ck("pick new / 裸串「新版」→ 覆盖",
        resolve_compare_choice({"action": "pick", "value": "new"}) == "new"
        and resolve_compare_choice("新版") == "new")
    _ck("裸意见不改方向 → 仍原版",
        resolve_compare_choice("我觉得饼图颜色不好看") == "original")


def test_decide_action() -> None:
    bases = _bases()

    d = decide_action(
        source_name="坏模板.md",
        content_errors=["缺少必要章节: '## 描述'", "缺少 st.plotly_chart"],
        classify={"chart_types": ["pie_chart"]},
        bases=bases,
    )
    _ck("内容坏 → reject，不进入归类结果",
        d.action == "reject" and "内容未过闸" in d.reason, d.reason)

    d = decide_action(
        source_name="第二个饼.md",
        content_errors=[],
        classify=ClassifyResult(
            chart_types=["pie_chart"],
            match_slot="viz_distribution",
            match_kind="similar",
            proposed_name="viz_pie2",
            reason="又一个占比图",
        ),
        bases=bases,
    )
    _ck("第二个饼图 → confirm，对比槽是 viz_distribution 不是来稿名",
        d.action == "confirm" and d.compare_slot == "viz_distribution"
        and d.name == "viz_distribution",
        f"action={d.action} slot={d.compare_slot}")

    d = decide_action(
        source_name="第二个饼.md",
        content_errors=[],
        classify={"chart_types": ["pie_chart"], "match_slot": "viz_distribution",
                  "proposed_name": "viz_pie2"},
        bases=bases,
        user_choice="original",
    )
    _ck("人选原版 → reject，yaml 不动",
        d.action == "reject" and "保留原版" in d.reason, d.reason)

    d = decide_action(
        source_name="第二个饼.md",
        content_errors=[],
        classify={"chart_types": ["pie_chart"], "match_slot": "viz_distribution"},
        bases=bases,
        user_choice="new",
    )
    _ck("人选新版 → overwrite 身份是 viz_distribution",
        d.action == "overwrite" and d.name == "viz_distribution"
        and d.chart_types == ["pie_chart"],
        f"{d.action} {d.name} {d.chart_types}")

    d = decide_action(
        source_name="viz_trend.md",
        content_errors=[],
        classify=ClassifyResult(
            chart_types=["pie_chart"],
            match_slot="viz_trend",     # 文件名骗 LLM 填了趋势槽
            proposed_name="viz_trend",
        ),
        bases=bases,
    )
    _ck("反例：来稿名 viz_trend 实为饼 → 不得覆盖趋势，对比占比槽",
        d.action == "confirm" and d.compare_slot == "viz_distribution"
        and d.name != "viz_trend",
        f"action={d.action} slot={d.compare_slot} name={d.name}")

    d = decide_action(
        source_name="雷达图.md",
        content_errors=[],
        classify=ClassifyResult(
            chart_types=["radar_chart"],
            match_slot="",
            proposed_name="viz_radar",
            simple_when="never",
            when_to_use="多维对比",
        ),
        bases=bases,
    )
    _ck("真正新图型 → insert viz_radar",
        d.action == "insert" and d.name == "viz_radar"
        and d.chart_types == ["radar_chart"] and d.simple_when == "never",
        f"{d.action} {d.name} {d.chart_types}")

    # ★ 2026-09-24：waterfall 已解禁为用户基座（viz_waterfall），不再是保留位。
    #   这条断言要守的规则是「保留图型不得当用户基座」，载体换成仍然保留的
    #   custom_chart / kpi_cards —— 规则没变，别跟着解禁一起删掉。
    for _reserved in ("custom_chart", "kpi_cards"):
        d = decide_action(
            source_name=f"{_reserved}.md",
            content_errors=[],
            classify={"chart_types": [_reserved], "proposed_name": f"viz_{_reserved}"},
            bases=bases,
        )
        _ck(f"{_reserved} 不得当用户基座",
            d.action == "reject", d.reason)

    d = decide_action(
        source_name="品牌新触发.md",
        content_errors=[],
        classify={"chart_types": ["radar_chart"], "proposed_name": "viz_radar",
                  "simple_when": "brand_new_trigger"},
        bases=bases,
    )
    _ck("未知 simple.when → never，不扩展枚举",
        d.action == "insert" and d.simple_when == "never")

    # ★ 2026-09-26 真机：用户要气泡图，归类把它说成 viz_correlation 的同类，
    #   对比卡给出热力图。气泡无槽；归类顺手加的 scatter/heatmap 不是主图型。
    from v3.agents.viz_bases import VizBase
    bases_corr = list(bases) + [
        VizBase("viz_correlation", ("heatmap", "scatter"), "viz_correlation.md",
                when_to_use="相关", simple_when="two_numeric", simple_title="维度关联"),
    ]
    d = decide_action(
        source_name="generated.md",
        content_errors=[],
        classify=ClassifyResult(
            chart_types=["bubble_chart", "scatter"],
            match_slot="viz_correlation",
            match_kind="similar",
            proposed_name="viz_correlation",
            simple_title="📈 viz 气泡图",
            reason="气泡是散点的扩展",
        ),
        bases=bases_corr,
    )
    _ck("气泡稿被说成 correlation 同类 → insert viz_bubble，不进对比",
        d.action == "insert" and d.name == "viz_bubble"
        and d.chart_types == ["bubble_chart"] and d.compare_slot == "",
        f"action={d.action} name={d.name} types={d.chart_types} slot={d.compare_slot}")
    _ck("散点二字仍走 correlation（主图型自己有槽）",
        decide_action(
            source_name="散点.md", content_errors=[],
            classify={"chart_types": ["scatter"], "match_slot": "viz_correlation"},
            bases=bases_corr,
        ).compare_slot == "viz_correlation")

    # 归类把顺序倒过来也要拦住：chart_hint 来自用户原话，提到主图型位置。
    d = decide_action(
        source_name="generated.md",
        content_errors=[],
        classify=ClassifyResult(
            chart_types=["heatmap", "scatter"],
            match_slot="viz_correlation",
            match_kind="same",
            proposed_name="viz_correlation",
        ),
        bases=bases_corr,
        chart_hint="bubble_chart",
    )
    _ck("原话是气泡、归类整份报成热力 → 仍 insert viz_bubble",
        d.action == "insert" and d.name == "viz_bubble"
        and d.chart_types == ["bubble_chart"] and d.compare_slot == "",
        f"action={d.action} name={d.name} types={d.chart_types} slot={d.compare_slot}")
    _ck("原话是散点 → chart_hint 有槽，照旧走对比",
        decide_action(
            source_name="generated.md", content_errors=[],
            classify={"chart_types": ["bubble_chart"], "match_slot": ""},
            bases=bases_corr, chart_hint="scatter",
        ).compare_slot == "viz_correlation")
    _ck("没有原话（手动上传）→ 不改归类，饼仍对比占比槽",
        decide_action(
            source_name="饼.md", content_errors=[],
            classify={"chart_types": ["pie_chart"], "match_slot": "viz_distribution"},
            bases=bases, chart_hint="",
        ).compare_slot == "viz_distribution")

    _ck("标题图标剥掉、中文留下",
        sanitize_display_title("📈 累计走势（面积图）") == "累计走势（面积图）")
    _ck("中英混写标题整段丢掉",
        sanitize_display_title("viz 气泡图") == ""
        and sanitize_display_title("Bubble气泡") == "")
    _ck("纯中文 / 纯英文标题保留",
        sanitize_display_title("气泡图") == "气泡图"
        and sanitize_display_title("KPI") == "KPI")


def test_insert_graph() -> None:
    """子图：坏内容直拒；第二饼 interrupt；人选原版不写盘。"""
    import shutil
    import tempfile

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command

    import v3.agents.viz_bases as VB
    from v3.viz_studio.graph.insert_graph import create_viz_insert_graph

    bad = "# 坏\nprint(1)\n"
    pie_md = Path("v3/skills/viz_distribution.md")
    pie_body = pie_md.read_text(encoding="utf-8") if pie_md.is_file() else ""
    if not pie_body:
        _ck("生产 viz_distribution.md 可读（图测试夹具）", False)
        return
    _ck("生产 viz_distribution.md 可读（图测试夹具）", True)

    app = create_viz_insert_graph("", "", checkpointer=MemorySaver())

    # 坏内容：不中断、reject、apply 被跳过
    cfg = {"configurable": {"thread_id": "viz_ins_bad"}}
    hit = False
    for ch in app.stream(
        {"thread_id": "viz_ins_bad", "source_name": "坏.md", "draft_md": bad,
         "apply": False},
        config=cfg, stream_mode=["updates"],
    ):
        d = ch[1] if isinstance(ch, tuple) else ch
        if isinstance(d, dict) and "__interrupt__" in d:
            hit = True
    st = app.get_state(cfg).values
    cmd = st.get("command") or {}
    _ck("坏模板走完图：不中断、command=reject",
        not hit and cmd.get("action") == "reject" and (st.get("content_errors") or []),
        f"hit={hit} action={cmd.get('action')} errs={st.get('content_errors')}")

    # 第二饼：forced_classify，应 interrupt；人选原版 → reject
    cfg2 = {"configurable": {"thread_id": "viz_ins_pie"}}
    payload = {}
    hit = False
    for ch in app.stream(
        {"thread_id": "viz_ins_pie", "source_name": "第二个饼.md",
         "draft_md": pie_body, "apply": False,
         "forced_classify": {
             "chart_types": ["pie_chart"],
             "match_slot": "viz_distribution",
             "match_kind": "similar",
             "proposed_name": "viz_pie2",
             "reason": "又一个占比图",
         }},
        config=cfg2, stream_mode=["updates"],
    ):
        d = ch[1] if isinstance(ch, tuple) else ch
        if isinstance(d, dict) and "__interrupt__" in d:
            hit = True
            payload = d["__interrupt__"][0].value
    _ck("第二饼 interrupt kind=viz_skill_compare，槽是 viz_distribution",
        hit and payload.get("kind") == "viz_skill_compare"
        and payload.get("slot") == "viz_distribution",
        f"hit={hit} kind={payload.get('kind')} slot={payload.get('slot')}")

    if hit:
        for _ in app.stream(Command(resume={"action": "confirm"}),
                            config=cfg2, stream_mode=["updates"]):
            pass
        st2 = app.get_state(cfg2).values
        cmd2 = st2.get("command") or {}
        _ck("人选原版 resume → reject，apply_result.skipped",
            cmd2.get("action") == "reject"
            and (st2.get("apply_result") or {}).get("skipped") is True,
            f"action={cmd2.get('action')} apply={st2.get('apply_result')}")

    # 新图型 + apply=True 写到临时清单
    orig = VB.viz_bases_path
    td = tempfile.mkdtemp(prefix="viz_ins_")
    try:
        ypath = Path(td) / "_viz_bases.yaml"
        ypath.write_text(
            "- name: viz_trend\n  file: viz_trend.md\n  chart_types: [line_chart]\n",
            encoding="utf-8",
        )
        (Path(td) / "viz_trend.md").write_text("# viz_trend\n", encoding="utf-8")
        VB.viz_bases_path = lambda: ypath
        VB._reset_for_test()
        app3 = create_viz_insert_graph("", "", checkpointer=MemorySaver())
        cfg3 = {"configurable": {"thread_id": "viz_ins_new"}}
        # ★ 夹具名必须是**生产清单里永远不会有**的图型：这条断言用
        #   「生产 yaml 里没有这个名字」证明「没写生产文件」，拿一个真实基座
        #   （原来是 viz_radar，2026-09-24 已入库）当夹具会让判据恒假。
        for ch in app3.stream(
            {"thread_id": "viz_ins_new", "source_name": "夹具图.md",
             "draft_md": pie_body, "apply": True,
             "forced_classify": {
                 "chart_types": ["fixture_only_chart"],
                 "match_slot": "",
                 "proposed_name": "viz_fixture_only",
                 "simple_when": "never",
                 "when_to_use": "夹具专用，不入生产清单",
             }},
            config=cfg3, stream_mode=["updates"],
        ):
            d = ch[1] if isinstance(ch, tuple) else ch
            if isinstance(d, dict) and "__interrupt__" in d:
                _ck("新图型不应 interrupt", False, "意外中断")
                return
        st3 = app3.get_state(cfg3).values
        names = VB.viz_base_names()
        mapping = VB.build_chart_to_skill()
        fixture_md = Path(td) / "viz_fixture_only.md"
        ar = st3.get("apply_result") or {}
        _ck("新图型 insert 写临时清单，生产 yaml 不在这条路径上",
            ar.get("ok") and "viz_fixture_only" in names
            and mapping.get("fixture_only_chart") == "viz_fixture_only"
            and fixture_md.is_file()
            and "viz_fixture_only" not in Path(
                "v3/skills/_viz_bases.yaml").read_text(encoding="utf-8"),
            f"apply={ar} names={names}")
    except Exception as e:  # noqa: BLE001
        _ck("新图型 insert 写临时清单，生产 yaml 不在这条路径上", False, repr(e))
    finally:
        VB.viz_bases_path = orig
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def test_http_and_skills_dir() -> None:
    """SKILLS_DIR 覆盖路径；管理接口列表/删/插入不碰生产 yaml。"""
    import os
    import shutil
    import tempfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import v3.agents.viz_bases as VB
    from v3._paths import get_skills_dir
    from v3.viz_studio.http import init_viz_insert_agent, viz_skills_router

    td = tempfile.mkdtemp(prefix="viz_http_")
    orig_env = os.environ.get("SKILLS_DIR")
    prod_yaml = Path("v3/skills/_viz_bases.yaml").read_text(encoding="utf-8")
    try:
        os.environ["SKILLS_DIR"] = td
        ypath = Path(td) / "_viz_bases.yaml"
        ypath.write_text(
            "- name: viz_trend\n  file: viz_trend.md\n  chart_types: [line_chart]\n",
            encoding="utf-8",
        )
        (Path(td) / "viz_trend.md").write_text("# viz_trend\n", encoding="utf-8")
        VB._reset_for_test()
        _ck("SKILLS_DIR 覆盖 get_skills_dir",
            get_skills_dir() == Path(td).resolve(),
            f"got={get_skills_dir()}")

        init_viz_insert_agent("", "")
        app = FastAPI()
        app.include_router(viz_skills_router)
        with TestClient(app) as c:
            r = c.get("/viz-skills")
            bases = r.json().get("bases") or []
            names = [b["name"] for b in bases]
            item = bases[0] if bases else {}
            _ck("GET /viz-skills 读覆盖目录",
                r.status_code == 200 and names == ["viz_trend"]
                and "viz_radar" not in names, f"{r.status_code} {names}")
            _ck("GET /viz-skills 带 label，无 png 时 preview 为空",
                item.get("label") and not item.get("preview"),
                f"item={item}")

            r = c.get("/viz-skills/viz_trend/preview")
            _ck("无 png 时 GET preview → 404",
                r.status_code == 404, f"{r.status_code} {r.text[:80]}")

            from v3.viz_studio.preview import preview_dir, preview_path
            preview_dir().mkdir(parents=True, exist_ok=True)
            png = preview_path("viz_trend")
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
            r = c.get("/viz-skills")
            prev = (r.json().get("bases") or [{}])[0].get("preview")
            _ck("有 png 时列表 preview 指向 /viz-skills/{name}/preview",
                prev == "/viz-skills/viz_trend/preview", f"preview={prev!r}")
            r = c.get("/viz-skills/viz_trend/preview")
            _ck("有 png 时 GET preview → 200 image/png",
                r.status_code == 200 and "png" in (r.headers.get("content-type") or ""),
                f"{r.status_code} {r.headers.get('content-type')}")

            r = c.delete("/viz-skills/viz_trend")
            _ck("DELETE 成功顺带清 png",
                r.status_code == 200 and r.json().get("ok") and not png.is_file(),
                f"{r.status_code} exists={png.is_file()} {r.text[:80]}")

            r = c.delete("/viz-skills/viz_nope")
            _ck("DELETE 不存在的槽 → 404",
                r.status_code == 404 and r.json().get("error") == "slot_missing",
                f"{r.status_code} {r.text[:80]}")

            r = c.post("/viz-skills")
            _ck("POST 无文件 → 400", r.status_code == 400)

            r = c.post("/viz-skills", files={"file": ("bad.md", b"# bad\nprint(1)\n", "text/markdown")})
            body = r.text
            _ck("POST 坏模板 SSE 200、reject、生产 yaml 不动",
                r.status_code == 200 and "reject" in body
                and Path("v3/skills/_viz_bases.yaml").read_text(encoding="utf-8") == prod_yaml,
                f"status={r.status_code} snippet={body[:160]!r}")
    except Exception as e:  # noqa: BLE001
        _ck("管理 HTTP + SKILLS_DIR", False, repr(e))
    finally:
        if orig_env is None:
            os.environ.pop("SKILLS_DIR", None)
        else:
            os.environ["SKILLS_DIR"] = orig_env
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def test_shot_review_derivation() -> None:
    """截图评审的结论必须由确定性规则推导，不取 LLM 自报好坏。"""
    from v3.viz_studio.agents.shot_review import ShotObservation, derive_quality

    good = ShotObservation(chart_rendered=True, chart_type="pie", comment="环形饼图")
    vis = {"charts_total": 1, "charts_visible": 1}

    _ck("图在 + 图型对上 → ok",
        derive_quality(good, shot_stats=vis, expected_types=["pie_chart"])["quality"] == "ok")
    _ck("画的是饼但清单声明折线 → warn",
        derive_quality(good, shot_stats=vis, expected_types=["line_chart"])["quality"] == "warn")
    _ck("清单声明的图型我们不认识 → 不误判，仍 ok",
        derive_quality(good, shot_stats=vis, expected_types=["radar_chart"])["quality"] == "ok")
    _ck("页面报错 → bad",
        derive_quality(good, page_error="NameError: df")["quality"] == "bad")
    _ck("DOM 有图但可见 0 张 → bad",
        derive_quality(good, shot_stats={"charts_total": 1, "charts_visible": 0})["quality"] == "bad")
    _ck("没拍到 png → bad",
        derive_quality(None, png_ok=False)["quality"] == "bad")
    # ★ 证据不足 ≠ 有问题：视觉模型没看过必须是 unchecked，不能记成 ok
    _ck("视觉模型未参与 → unchecked（不是 ok）",
        derive_quality(None, shot_stats=vis)["quality"] == "unchecked")
    _ck("白图 → bad",
        derive_quality(ShotObservation(chart_rendered=True, is_blank=True),
                       shot_stats=vis)["quality"] == "bad")
    _ck("中文乱码 → warn",
        derive_quality(ShotObservation(chart_rendered=True, chart_type="pie",
                                       has_garbled_text=True),
                       shot_stats=vis, expected_types=["pie_chart"])["quality"] == "warn")
    # 字段兜底：LLM 把 bool 填成字符串、comment 填成 None
    coerced = ShotObservation(chart_rendered="true", chart_type=["pie"],
                              has_garbled_text="yes", comment=None)
    _ck("字段类型兜底（str→bool / list→str / None→空串）",
        coerced.chart_rendered is True and coerced.chart_type == "pie"
        and coerced.has_garbled_text is True and coerced.comment == "",
        f"{coerced!r}")


class _FakeShotMgr:
    """假沙箱：只实现预览图用到的六个方法，返回 2 元组（同真 manager）。"""

    def __init__(self, *, png: bytes = b"\x89PNG\r\n\x1a\nfake", page_error: str = "",
                 boom_at: str = "", visible: int = 1, poster: bool = True):
        self.png, self.page_error, self.boom_at = png, page_error, boom_at
        self.calls: list = []
        self.cleaned = False
        self.last_shot_stats = {"charts_total": 1, "charts_visible": visible}
        if not poster:
            # 模拟老沙箱镜像：没有海报专用方法，必须能回退
            self.take_chart_poster = None

    def take_chart_poster(self, stage, width=960, height=720):
        self.calls.append(("poster", stage, width, height))
        self._maybe_boom("shot")
        return self.png, self.page_error

    def _maybe_boom(self, where: str) -> None:
        if self.boom_at == where:
            raise RuntimeError(f"fake failure at {where}")

    def create_sandbox(self, thread_id, with_ml=False):
        self.calls.append("create")
        self._maybe_boom("create")
        return "fake-sb"

    def upload_file(self, local, remote):
        self.calls.append("upload")

    def write_streamlit_app(self, code, plan=None):
        self.calls.append(("write", sorted(code), list(plan or [])))

    def ensure_streamlit_started(self):
        self.calls.append("start")
        self._maybe_boom("start")

    def take_streamlit_screenshot(self, stage, expected_charts=0):
        self.calls.append(("shot", stage))
        self._maybe_boom("shot")
        return self.png, self.page_error

    def cleanup(self):
        self.cleaned = True


def test_preview_graph() -> None:
    """预览图：拍到就写 png；拍不到必须保住原海报、不动 yaml。"""
    import os
    import shutil
    import tempfile

    import v3.agents.viz_bases as VB
    from v3.viz_studio.graph.preview_graph import create_viz_preview_graph
    from v3.viz_studio.preview import preview_dir, preview_path

    td = tempfile.mkdtemp(prefix="viz_prev_verify_")
    orig_env = os.environ.get("SKILLS_DIR")
    try:
        shutil.copy("v3/skills/_viz_bases.yaml", os.path.join(td, "_viz_bases.yaml"))
        shutil.copy("v3/skills/viz_distribution.md", os.path.join(td, "viz_distribution.md"))
        os.environ["SKILLS_DIR"] = td
        VB._reset_for_test()

        # ---- ① 正常路径 ----
        mgr = _FakeShotMgr()
        app = create_viz_preview_graph(sandbox_mgr=mgr)
        st = app.invoke({"thread_id": "v1", "name": "viz_distribution"})
        png = preview_path("viz_distribution")
        _ck("拍到图 → 写入 previews/{name}.png",
            bool(st.get("saved_path")) and png.is_file(), f"st={st.get('error')!r}")
        # ★ 必须走海报专用截图（4:3 视口 + 只截图表元素）。
        #   2026-09-21 真机拿分析那套整页方法拍出来是 1920×1080，比例不对被卡片裁边。
        _ck("走海报专用截图（960×720），不是分析的整页截图",
            ("poster", "viz_distribution", 960, 720) in mgr.calls, f"calls={mgr.calls}")
        _ck("只喂该槽一段代码（一张海报=一类图）",
            any(c[0] == "write" and c[1] == ["viz_distribution"] for c in mgr.calls
                if isinstance(c, tuple)), f"calls={mgr.calls}")
        _ck("参考案例列名被造成合成表（不读用户表）",
            len(st.get("synth_cols") or []) >= 2, f"cols={st.get('synth_cols')}")
        _ck("yaml 声明的 chart_types 进了 state 供评审比对",
            st.get("expected_types") == ["pie_chart"], f"{st.get('expected_types')}")
        _ck("正常路径也要清沙箱", mgr.cleaned)

        # ---- ①b 写出来的 png 必须是 4:3 画幅（哪怕沙箱给的是 16:9）----
        try:
            import io

            from PIL import Image

            big = io.BytesIO()
            Image.new("RGB", (1920, 1080), "white").save(big, format="PNG")
            wide = _FakeShotMgr(png=big.getvalue())
            create_viz_preview_graph(sandbox_mgr=wide).invoke(
                {"thread_id": "v1b", "name": "viz_distribution"})
            _ck("沙箱给 1920×1080 也要规整成 960×720 落盘（不裁内容，补白）",
                Image.open(png).size == (960, 720), f"size={Image.open(png).size}")
        except ImportError:
            _ck("画幅规整（Pillow 不可用，跳过）", True)

        # ---- ①c 老沙箱镜像没有海报方法 → 必须回退，不能整条断掉 ----
        legacy = _FakeShotMgr(poster=False)
        st1c = create_viz_preview_graph(sandbox_mgr=legacy).invoke(
            {"thread_id": "v1c", "name": "viz_distribution"})
        _ck("沙箱没有 take_chart_poster 时回退到整页截图，仍能出海报",
            bool(st1c.get("saved_path"))
            and any(isinstance(c, tuple) and c[0] == "shot" for c in legacy.calls),
            f"calls={legacy.calls} err={st1c.get('error')!r}")

        # ---- ② 截图失败：原海报必须留着 ----
        png.write_bytes(b"OLDPOSTER")
        boom = _FakeShotMgr(boom_at="start")
        app2 = create_viz_preview_graph(sandbox_mgr=boom)
        st2 = app2.invoke({"thread_id": "v3", "name": "viz_distribution"})
        yaml_text = (preview_dir().parent / "_viz_bases.yaml").read_text(encoding="utf-8")
        _ck("拍失败 → 不写 png、保留原海报、yaml 不动",
            not st2.get("saved_path") and png.read_bytes() == b"OLDPOSTER"
            and "viz_distribution" in yaml_text, f"st2={st2}")
        _ck("异常路径也要清沙箱（按时长计费）", boom.cleaned)

        # ---- ③ 页面报错：图还是留下，但评审判 bad ----
        err = _FakeShotMgr(page_error="NameError: name 'df' is not defined")
        st3 = create_viz_preview_graph(sandbox_mgr=err).invoke(
            {"thread_id": "v3", "name": "viz_distribution"})
        _ck("页面报错 → quality=bad",
            (st3.get("review") or {}).get("quality") == "bad", f"review={st3.get('review')}")

        # ---- ③b 不写死列名的 skill（select_dtypes 自动筛）要用演示表 ----
        #   ★ 不能拿"按列名现造"的表凑：兜底列只有 1 个数值列 → corr() 1×1，
        #     热力图只剩一个恒为 1 的格子（2026-09-21 真机就是这样）。
        shutil.copy("v3/skills/viz_correlation.md", os.path.join(td, "viz_correlation.md"))
        from v3.viz_studio.preview import demo_xlsx_path
        from v3.viz_studio.tools.gen_demo_xlsx import write_demo_xlsx
        write_demo_xlsx()
        VB._reset_for_test()
        auto = _FakeShotMgr()
        st3b = create_viz_preview_graph(sandbox_mgr=auto).invoke(
            {"thread_id": "v3b", "name": "viz_correlation"})
        _ck("参考案例按 dtype 自动筛列 → 用演示表，不拒拍",
            not st3b.get("error") and bool(st3b.get("saved_path"))
            and demo_xlsx_path().is_file(),
            f"err={st3b.get('error')!r} cols={st3b.get('synth_cols')}")

        import pandas as _pd
        _demo = _pd.read_excel(demo_xlsx_path())
        _num = _demo.select_dtypes(include="number")
        # 销售目标按渠道定额，每列只有 3 个值，和销售额本来就几乎不相关。
        # 它是子弹图的目标，不是热力图要展示层次的那一列。
        _num = _num.drop(columns=["销售目标"], errors="ignore")
        _num = _num.loc[:, _num.nunique() > 1]
        _ck("演示表有 ≥3 个数值列（热力图才不是 1×1 单格）",
            _num.shape[1] >= 3, f"numeric={list(_num.columns)}")
        _corr = _num.corr().abs()
        _off = [_corr.iloc[i, j] for i in range(len(_corr)) for j in range(len(_corr)) if i != j]
        _ck("演示表列间相关性有层次（非共线、非零相关）",
            _off and max(_off) < 0.97 and min(_off) > 0.2,
            f"|r| 范围={min(_off):.2f}~{max(_off):.2f}" if _off else "无非对角项")
        _ck("演示表有 ≥2 个低基数分类列（分组柱/树图/桑基要两层）",
            sum(1 for c in _demo.columns
                if not _pd.api.types.is_numeric_dtype(_demo[c])
                and not _pd.api.types.is_datetime64_any_dtype(_demo[c])
                and 2 <= _demo[c].nunique() <= 10) >= 2,
            f"cols={list(_demo.columns)}")
        _ck("演示表有时间列（趋势图要）",
            any(_pd.api.types.is_datetime64_any_dtype(_demo[c]) for c in _demo.columns),
            f"dtypes={dict(_demo.dtypes.astype(str))}")

        # ---- ④ 槽不存在：不建沙箱 ----
        never = _FakeShotMgr()
        st4 = create_viz_preview_graph(sandbox_mgr=never).invoke(
            {"thread_id": "v4", "name": "viz_not_there"})
        _ck("槽不存在 → 直接短路，不建沙箱",
            bool(st4.get("error")) and not never.calls, f"calls={never.calls}")
    except Exception as e:  # noqa: BLE001
        _ck("预览图套件跑通", False, repr(e))
    finally:
        if orig_env is None:
            os.environ.pop("SKILLS_DIR", None)
        else:
            os.environ["SKILLS_DIR"] = orig_env
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def test_reference_code_picks_example() -> None:
    """参考案例抽取：必须跳过含 <占位符> 的策略模板块。"""
    from pathlib import Path

    from v3.viz_studio.preview import reference_code

    md = Path("v3/skills/viz_category.md").read_text(encoding="utf-8")
    code = reference_code(md)
    _ck("抽到的是参考案例而非策略模板",
        bool(code.strip()) and "<列名>" not in code and "px.bar" in code,
        f"code[:60]={code[:60]!r}")

    missing = [p.name for p in Path("v3/skills").glob("viz_*.md")
               if not reference_code(p.read_text(encoding="utf-8")).strip()]
    _ck("8 个基座都能抽出参考案例", not missing, f"抽不出: {missing}")

    # ★ 判据不能按裸 `<` 走：treemap 注释里有「占比 < 1%」、correlation 有
    #   `nunique() > 1`，那一版会把真正的参考案例整块跳掉。
    tm = reference_code(Path("v3/skills/viz_treemap.md").read_text(encoding="utf-8"))
    _ck("代码里的比较符号不被当成占位符（viz_treemap 的「< 1%」注释）",
        "px.treemap" in tm, f"tm[:80]={tm[:80]!r}")


def test_preview_http() -> None:
    """补拍接口：非法名 400 / 槽不存在 404 / 图未就绪 501。"""
    import os
    import shutil
    import tempfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import v3.agents.viz_bases as VB
    from v3.viz_studio.http import viz_skills_router

    td = tempfile.mkdtemp(prefix="viz_prev_http_")
    orig_env = os.environ.get("SKILLS_DIR")
    try:
        shutil.copy("v3/skills/_viz_bases.yaml", os.path.join(td, "_viz_bases.yaml"))
        os.environ["SKILLS_DIR"] = td
        VB._reset_for_test()

        app = FastAPI()
        app.include_router(viz_skills_router)
        with TestClient(app) as c:
            r = c.post("/viz-skills/not-a-viz-name/preview")
            _ck("POST preview 非法名 → 400", r.status_code == 400, str(r.status_code))
            r = c.post("/viz-skills/viz_not_there/preview")
            _ck("POST preview 槽不存在 → 404", r.status_code == 404, str(r.status_code))
    except Exception as e:  # noqa: BLE001
        _ck("补拍接口套件跑通", False, repr(e))
    finally:
        if orig_env is None:
            os.environ.pop("SKILLS_DIR", None)
        else:
            os.environ["SKILLS_DIR"] = orig_env
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def test_demo_table_http() -> None:
    """演示表可上传覆盖：路径固定，坏表不能冲掉能用的那份。"""
    import io
    import os
    import shutil
    import tempfile

    import pandas as pd
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import v3.agents.viz_bases as VB
    from v3.viz_studio.http import viz_skills_router
    from v3.viz_studio.preview import demo_xlsx_path
    from v3.viz_studio.tools.gen_demo_xlsx import write_demo_xlsx

    td = tempfile.mkdtemp(prefix="viz_demo_http_")
    orig_env = os.environ.get("SKILLS_DIR")
    try:
        shutil.copy("v3/skills/_viz_bases.yaml", os.path.join(td, "_viz_bases.yaml"))
        os.environ["SKILLS_DIR"] = td
        VB._reset_for_test()

        app = FastAPI()
        app.include_router(viz_skills_router)
        with TestClient(app) as c:
            # ★ demo-table 必须注册在 /{name} 之前，否则被当成基座名 → 400
            r = c.get("/viz-skills/demo-table")
            _ck("GET demo-table 不被 /{name} 抢走（无表时报不存在，不是非法名）",
                r.status_code == 200 and r.json().get("ok") is False,
                f"{r.status_code} {r.text[:80]}")

            write_demo_xlsx()
            j = c.get("/viz-skills/demo-table").json()
            _ck("内置演示表形状达标且无警告",
                j["ok"] and len(j["numeric"]) >= 3 and len(j["category"]) >= 2
                and j["time"] and not j["warnings"] and j["is_builtin"],
                f"{j}")

            buf = io.BytesIO()
            pd.DataFrame({"城市": ["a", "b"] * 6, "金额": range(12)}).to_excel(buf, index=False)
            r = c.post("/viz-skills/demo-table",
                       files={"file": ("thin.xlsx", buf.getvalue(), "application/vnd.ms-excel")})
            j = r.json()
            _ck("上传形状不足的表：收下但给出警告（不硬拦）",
                r.status_code == 200 and not j["is_builtin"] and len(j["warnings"]) >= 2,
                f"{r.status_code} {j}")

            r = c.post("/viz-skills/demo-table",
                       files={"file": ("bad.xlsx", b"not an excel", "application/vnd.ms-excel")})
            _ck("坏 xlsx → 400，且**不能**冲掉已有的演示表",
                r.status_code == 400
                and len(pd.read_excel(demo_xlsx_path()).columns) == 2,
                f"{r.status_code} {r.text[:60]}")
            _ck("临时文件不残留", not demo_xlsx_path().with_name(
                demo_xlsx_path().name + ".tmp").exists())

            r = c.post("/viz-skills/demo-table",
                       files={"file": ("x.csv", b"a,b", "text/csv")})
            _ck("非 xlsx 扩展名 → 400", r.status_code == 400, str(r.status_code))

            j = c.delete("/viz-skills/demo-table").json()
            _ck("复位 → 回到内置表（重新生成，不是删掉不管）",
                j.get("is_builtin") and len(j.get("numeric") or []) >= 3, f"{j}")
    except Exception as e:  # noqa: BLE001
        _ck("演示表接口套件跑通", False, repr(e))
    finally:
        if orig_env is None:
            os.environ.pop("SKILLS_DIR", None)
        else:
            os.environ["SKILLS_DIR"] = orig_env
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def test_gen_pick_and_prompt() -> None:
    """样板挑选是纯函数；提示词禁止再要求占位符。"""
    import inspect

    from v3.viz_studio.agents import gen_agents as GA

    bases = _bases()
    _ck("饼图 → viz_distribution",
        GA.pick_exemplar_name("要一张饼图", bases) == "viz_distribution")
    _ck("环形饼 / doughnut → 占比槽，不被默认柱图抢走",
        GA.pick_exemplar_name("doughnut 环形图", bases) == "viz_distribution")
    _ck("趋势折线 → viz_trend",
        GA.pick_exemplar_name("画趋势折线", bases) == "viz_trend")
    _ck("雷达无同类 → 不拿柱图凑（空 = skeleton）",
        GA.pick_exemplar_name("雷达图", bases) == "")
    from v3.agents.viz_bases import VizBase
    bases_with_corr = list(bases) + [
        VizBase("viz_correlation", ("heatmap", "scatter"), "viz_correlation.md"),
    ]
    long = (
        "气泡图是散点图的扩展。横轴和纵轴分别表示两个指标，气泡大小再表示第三个指标。"
        "例如，分析产品表现时，可以设置：横轴：销售额；纵轴：毛利率；气泡大小：库存金额。"
    )
    _ck("长文「气泡图是散点图的扩展」→ 气泡无槽，不拿 correlation 全文仿",
        GA.pick_exemplar_name(long, bases_with_corr) == "",
        f"got={GA.pick_exemplar_name(long, bases_with_corr)}")
    _ck("只说「气泡图」三个字也走 skeleton（不仿写现有基座）",
        GA.pick_exemplar_name("气泡图", bases_with_corr) == "")
    _ck("散点二字仍命中 correlation（清单有 scatter 槽）",
        GA.pick_exemplar_name("散点图", bases_with_corr) == "viz_correlation")
    _ck("提示词写明仿写底是系统基座、用户话只当意图",
        "不是用户的话" in GA._IMITATE_SYSTEM
        and "只告诉你" in GA._IMITATE_SYSTEM)
    _ck("无槽模式明确禁止仿写现有 skill 全文",
        "不要仿写任何现有 skill 全文" in GA._SKELETON_SYSTEM)
    _ck("user prompt 把用户输入标成意图不是仿写底",
        "不是仿写底" in GA._IMITATE_USER)
    from v3.viz_studio.agents.see_chart import ChartIntent, intent_from_observation
    _ck("看图 chart_type=bubble → 意图「气泡图」",
        intent_from_observation(ChartIntent(chart_type="bubble", intent="")) == "气泡图")
    _ck("看图 intent 有业务废话时仍以 chart_type 为准",
        intent_from_observation(ChartIntent(
            chart_type="pie", intent="这是销售额占比")) == "饼图")
    _ck("看图 both 空 → 空意图",
        intent_from_observation(ChartIntent()) == "")
    from v3.viz_studio.agents.see_chart import (
        intent_from_observation as _ifo,
        slotted_names_for,
        yaml_types_from_observation,
    )
    combo = ChartIntent(chart_types=["line", "treemap"], chart_type="line",
                        is_composite=True, intent="折线图")
    _ck("复合图（折线+树图）意图是组合图，不是折线图",
        _ifo(combo) == "组合图")
    _ck("复合图抽出 line_chart + treemap",
        yaml_types_from_observation(combo) == ["line_chart", "treemap"])
    from v3.agents.viz_bases import VizBase
    fake = [
        VizBase("viz_trend", ("line_chart",), "viz_trend.md"),
        VizBase("viz_treemap", ("treemap",), "viz_treemap.md"),
    ]
    hit = slotted_names_for(["line_chart", "treemap"], fake)
    _ck("折线+树图在清单里都有槽",
        hit.get("line_chart") == "viz_trend" and hit.get("treemap") == "viz_treemap",
        f"{hit}")
    from v3.viz_studio.agents.see_chart import decide_from_observation
    stop = decide_from_observation(combo, existing="趋势类图表……", bases=fake)
    _ck("复合图且槽都在 → 停，不拿 trend 仿写",
        bool(stop.get("error")) and "只能画一种图" in (stop.get("error") or ""),
        f"{stop}")
    _ck("unwrap 只剥外层围栏，正文 # 还在",
        GA.unwrap_md_fence("```markdown\n# 标题\n\n## 描述\n```") == "# 标题\n\n## 描述")
    src = inspect.getsource(GA)
    _ck("生成器源码不调 apply_viz_command（写盘闸只有插入图）",
        "apply_viz_command" not in src)
    _ck("提示词禁止『必须使用占位符』（那是 skill_gen 的遗漏，刀 3 不能照抄）",
        "必须使用占位符" not in GA._GATE
        and "列引用必须使用占位符" not in GA._GATE
        and "{{CATEGORY_COL}}" in GA._GATE)


def test_gen_graph() -> None:
    """生成图只产 md：空描述报错；forced_draft 不写 yaml。"""
    import os
    import shutil
    import tempfile

    import v3.agents.viz_bases as VB
    from v3.viz_studio.graph.gen_graph import create_viz_gen_graph

    td = tempfile.mkdtemp(prefix="viz_gen_verify_")
    orig_env = os.environ.get("SKILLS_DIR")
    prod_yaml = Path("v3/skills/_viz_bases.yaml").read_text(encoding="utf-8")
    try:
        shutil.copy("v3/skills/_viz_bases.yaml", os.path.join(td, "_viz_bases.yaml"))
        shutil.copy("v3/skills/viz_category.md", os.path.join(td, "viz_category.md"))
        shutil.copy("v3/skills/viz_distribution.md", os.path.join(td, "viz_distribution.md"))
        os.environ["SKILLS_DIR"] = td
        VB._reset_for_test()

        app = create_viz_gen_graph("", "")
        st = app.invoke({"thread_id": "g0", "user_request": ""})
        _ck("空描述 → error、没有草稿",
            bool(st.get("error")) and not (st.get("draft_md") or "").strip(),
            f"st={st}")

        pie = Path("v3/skills/viz_distribution.md").read_text(encoding="utf-8")
        wrapped = "```markdown\n" + pie + "\n```"
        st2 = app.invoke({"thread_id": "g1", "user_request": "要一张饼图",
                          "forced_draft": wrapped})
        seed_yaml = Path(td, "_viz_bases.yaml").read_text(encoding="utf-8")
        _ck("饼图请求选中 viz_distribution 当样板",
            st2.get("exemplar_name") == "viz_distribution"
            and st2.get("mode") == "imitate",
            f"exemplar={st2.get('exemplar_name')} mode={st2.get('mode')}")
        _ck("喂的是样板全文不是摘要",
            (st2.get("exemplar_md") or "") == pie, f"len={len(st2.get('exemplar_md') or '')}")
        _ck("forced_draft 剥围栏后就是成品 md",
            (st2.get("draft_md") or "").startswith("#") and "st.plotly_chart" in (st2.get("draft_md") or ""),
            f"head={(st2.get('draft_md') or '')[:40]!r}")
        _ck("生成图自己不写 yaml",
            Path(td, "_viz_bases.yaml").read_text(encoding="utf-8") == seed_yaml)
        _ck("生产 yaml 字节级未动",
            Path("v3/skills/_viz_bases.yaml").read_text(encoding="utf-8") == prod_yaml)
        # ★ 夹具要的是「清单里**真的没有**同类槽」。原来用「雷达图」，
        #   2026-09-24 viz_radar 入库后它有槽了，于是正确地走了 imitate，
        #   把这两条断言判红 —— 是前提失效，不是回归。换一个仍然无槽的图型。
        st3 = app.invoke({"thread_id": "g2", "user_request": "要一张甘特图"})
        _ck("未配 LLM 且无 forced_draft → 有 error、draft 空、yaml 仍不动",
            bool(st3.get("error")) and not (st3.get("draft_md") or "").strip()
            and "viz_gantt" not in Path(td, "_viz_bases.yaml").read_text(encoding="utf-8"),
            f"err={st3.get('error')!r} draft={(st3.get('draft_md') or '')[:40]!r}")
        _ck("无同类槽仍走 skeleton，不读 viz_category 全文",
            st3.get("mode") == "skeleton" and not (st3.get("exemplar_md") or ""),
            f"mode={st3.get('mode')} exemplar={st3.get('exemplar_name')}")

        # 看图：forced_intent 当视觉模型结果，不调真 VISION
        st4 = app.invoke({"thread_id": "g3", "user_request": "",
                          "image_b64": "xxxx", "forced_intent": "气泡图"})
        _ck("看图 forced_intent 写进 user_request",
            st4.get("user_request") == "气泡图",
            f"req={st4.get('user_request')!r} err={st4.get('error')!r}")
        st5 = app.invoke({"thread_id": "g4", "user_request": "饼图",
                          "image_b64": "xxxx"})
        _ck("有文字也有图但未配视觉模型 → 按文字兜底（饼图 imitate）",
            st5.get("user_request") == "饼图" and st5.get("mode") == "imitate"
            and st5.get("exemplar_name") == "viz_distribution",
            f"req={st5.get('user_request')!r} mode={st5.get('mode')} ex={st5.get('exemplar_name')}")
        st6 = app.invoke({"thread_id": "g5", "user_request": "", "image_b64": "xxxx"})
        _ck("有图无文字且未配视觉模型 → error、不写 yaml",
            bool(st6.get("error")) and "视觉" in (st6.get("error") or "")
            and not (st6.get("draft_md") or "").strip(),
            f"err={st6.get('error')!r}")
    except Exception as e:  # noqa: BLE001
        _ck("生成图套件跑通", False, repr(e))
    finally:
        if orig_env is None:
            os.environ.pop("SKILLS_DIR", None)
        else:
            os.environ["SKILLS_DIR"] = orig_env
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def test_gen_http() -> None:
    """生成接口同步路径 + 接线。SSE astream 不在这里跑。

    前一个 SSE TestClient 会把 event loop 留给后续请求，再 astream
    就报「Event bound to a different event loop」。图行为由
    test_gen_graph 覆盖；这里只测 400/501、路由顺序、以及 HTTP 层
    「无草稿不 invoke 插入图 / resume 仍是 viz_insert」。
    """
    import inspect
    import os
    import shutil
    import tempfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import v3.agents.viz_bases as VB
    import v3.viz_studio.http as H
    from v3.viz_studio.http import viz_skills_router

    src = inspect.getsource(H.generate_viz_skill)
    _ck("无草稿就 done（generated=false），不 invoke 插入图",
        "if not draft:" in src and '_insert_agent.astream' in src
        and src.find("if not draft:") < src.find("_insert_agent.astream"))
    _ck("原话和 chart_hint 传进插入图（归类不再只看正文）",
        '"user_request": req' in src and '"chart_hint": chart_hint' in src)
    _ck("草稿从 astream updates 收，不 get_state（会绑错 event loop）",
        ".get_state(" not in src and 'chunk.get("type") == "updates"' in src)
    _ck("interrupt 登记 intent=viz_insert（resume 仍打 /route）",
        '_register_thread(thread_id, "viz_insert")' in src)
    init_src = inspect.getsource(H.init_viz_gen_agent)
    _ck("生成图编译不挂 checkpointer（不跟插入图抢 MemorySaver）",
        "create_viz_gen_graph(" in init_src
        and "checkpointer=" not in init_src)

    td = tempfile.mkdtemp(prefix="viz_gen_http_")
    orig_env = os.environ.get("SKILLS_DIR")
    orig_gen, orig_gen_err = H._gen_agent, H._gen_error
    try:
        shutil.copy("v3/skills/_viz_bases.yaml", os.path.join(td, "_viz_bases.yaml"))
        os.environ["SKILLS_DIR"] = td
        VB._reset_for_test()

        paths = [getattr(r, "path", "") for r in viz_skills_router.routes]
        gen_i = next((i for i, p in enumerate(paths) if p == "/viz-skills/generate"), -1)
        name_i = next((i for i, p in enumerate(paths) if p == "/viz-skills/{name}"), -1)
        _ck("POST /viz-skills/generate 注册在 GET /{name} 之前",
            0 <= gen_i < name_i, f"generate={gen_i} name={name_i} paths={paths}")

        app = FastAPI()
        app.include_router(viz_skills_router)
        with TestClient(app) as c:
            r = c.post("/viz-skills/generate")
            _ck("POST generate 空描述且无图 → 400",
                r.status_code == 400 and "描述" in (r.json().get("error") or ""),
                f"{r.status_code} {r.text[:80]}")
            r = c.post("/viz-skills/generate",
                       files={"image": ("x.txt", b"not-an-image", "text/plain")})
            _ck("非图片扩展 → 400", r.status_code == 400, str(r.status_code))

            H._gen_agent, H._gen_error = None, "生成图未就绪"
            r = c.post("/viz-skills/generate", data={"user_request": "雷达"})
            _ck("生成图未就绪 → 501", r.status_code == 501, str(r.status_code))

            r = c.get("/viz-skills/generate")
            _ck("GET generate 走 {name} → 400 非法名（静态名留给 POST）",
                r.status_code == 400, f"{r.status_code} {r.text[:80]}")
    except Exception as e:  # noqa: BLE001
        _ck("生成接口套件跑通", False, repr(e))
    finally:
        H._gen_agent, H._gen_error = orig_gen, orig_gen_err
        if orig_env is None:
            os.environ.pop("SKILLS_DIR", None)
        else:
            os.environ["SKILLS_DIR"] = orig_env
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def run() -> tuple[int, int]:
    _PASS.clear()
    _FAIL.clear()
    print("\n=== viz_studio 插入端 ===")
    test_normalize_and_choice()
    test_decide_action()
    test_insert_graph()
    test_http_and_skills_dir()
    print("\n=== viz_studio 预览截图 ===")
    test_reference_code_picks_example()
    test_shot_review_derivation()
    test_preview_graph()
    test_preview_http()
    test_demo_table_http()
    print("\n=== viz_studio 生成 skill ===")
    test_gen_pick_and_prompt()
    test_gen_graph()
    test_gen_http()
    return len(_PASS), len(_FAIL)


if __name__ == "__main__":
    p, f = run()
    print(f"\n汇总：PASS {p}  FAIL {f}")
    raise SystemExit(1 if f else 0)

"""预览截图节点 —— 读槽 → 合成表 → 沙箱跑 Streamlit → Playwright 截图 → 写 png。

★ 为什么必须自己建沙箱、不复用分析那个 manager：
  `DaytonaSandboxManager` 是**单槽位**的（`self._sandbox` 一个句柄），
  `create_sandbox()` 开头会 `_cleanup_stale()` 把上一个沙箱 delete 掉。
  拿分析正在用的 manager 来拍海报 ⇒ 正在跑的分析沙箱当场被删。
  各子系统（analysis / mining / script）都是建图时各自 new 一个，这里照办。

★ 拍失败不回滚：槽已经在 yaml 里了，海报只是展示层。
  拍不到就保留原来那张（或继续留白），**绝不** unlink 已有 png、绝不动 yaml。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import base64
import os
import tempfile

from loguru import logger

from .._util import safe_stream_writer
from ..preview import demo_xlsx_path, preview_path, reference_code
from ..._paths import get_base_dir, get_skills_dir
from ...agents.viz_bases import load_viz_bases


# 兜底列名：按 `_guess_kind` 能分别猜成 number / category / category / time，
# 覆盖"分类对比""交叉""层级""趋势"四类图最少需要的列。
# 用基座参考案例里的惯用名（而不是"列A""列B"）：它们本就是"另一份数据"的真实列名，
# 造出来的图看着像回事，海报才有展示价值。
_FALLBACK_COLS: tuple[str, ...] = (_t('vizstudio.preview_agents.transaction_amount'), _t('vizstudio.preview_agents.retrieval_bank'), _t('vizstudio.preview_agents.payment_direction'), _t('vizstudio.preview_agents.transaction_time'))


def prepare_node(state: dict) -> dict:
    """读槽 md 的参考案例，按它引用的列名现造一份合成表。

    skill 没有数据源：列名来自参考案例（故意写的是"另一份数据"的真实列名），
    所以只能现造，不能拿用户表去跑 —— 那必然全部报"列不存在"。
    """
    writer = safe_stream_writer()
    name = (state.get("name") or "").strip()

    slot = next((b for b in load_viz_bases() if b.name == name), None)
    if slot is None:
        return {"error": _t('vizstudio.preview_agents.no_slot_named_in_the_catalog', p0=name)}

    md_path = get_base_dir() / (slot.file or f"{name}.md")
    if not md_path.is_file():
        return {"error": _t('vizstudio.preview_agents.markdown_file_for_is_missing', p0=name, p1=md_path.name)}

    writer({"type": "progress", "message": _t('vizstudio.preview_agents.reading_the_reference_example_for', p0=name)})
    code = reference_code(md_path.read_text(encoding="utf-8"))
    if not code.strip():
        return {"error": _t('vizstudio.preview_agents.no_usable_reference_code_block_in', p0=name)}

    from ...tools.skill_dry_run import build_synthetic_xlsx, extract_referenced_columns
    cols = extract_referenced_columns(code)

    tmpdir = tempfile.mkdtemp(prefix="viz_preview_")
    xlsx = os.path.join(tmpdir, "input.xlsx")

    # ★ 解析不出列 ≠ 这份 skill 有问题：viz_correlation 的参考案例故意用
    #   `df.select_dtypes(include='number')` **自动筛列**、一个列名都不写死
    #   （那是它的正确写法）。这时不能拒拍。
    #   ⚠ 也不能拿"按列名现造"的表凑：兜底列表只有 1 个数值列，
    #     corr() 会是 1×1 矩阵 —— 热力图只剩一个恒为 1 的格子
    #     （2026-09-21 真机 viz_correlation.png 就是这样）。
    #   ⇒ 用演示表：3 个数值列（强正/弱/负相关各一对）+ 2 分类 + 1 时间。
    if not cols:
        demo = demo_xlsx_path()
        if demo.is_file():
            import shutil as _sh
            _sh.copy(demo, xlsx)
            writer({"type": "progress", "message": _t('vizstudio.preview_agents.this_template_selects_columns_by_type_using_the_demo_table')})
            logger.info(f"viz_preview.prepare: {name} 未写死列名，用演示表 {demo.name}")
            import pandas as _pd
            try:
                used = [str(c) for c in _pd.read_excel(xlsx, nrows=0).columns]
            except Exception:  # noqa: BLE001
                used = []
            return {"code": code, "synth_cols": used, "data_path": xlsx,
                    "expected_types": list(slot.chart_types)}
        # 演示表还没生成 → 退回现造（图会单调，但有东西看）
        cols = list(_FALLBACK_COLS)
        logger.info(f"viz_preview.prepare: {name} 未写死列名且无演示表，按兜底列现造")
    else:
        # 只有一两列时补齐到能画出交叉/层级图的最小规模，避免 groupby 两个同名列
        for extra in _FALLBACK_COLS:
            if len(cols) >= 4:
                break
            if extra not in cols:
                cols.append(extra)

    try:
        kinds = build_synthetic_xlsx(cols, xlsx)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"viz_preview.prepare: 造合成表失败: {e}")
        return {"error": _t('vizstudio.preview_agents.failed_to_create_synthetic_data', p0=e)}

    writer({"type": "progress",
            "message": _t('vizstudio.preview_agents.synthetic_data_created_columns_your_table_was_not_read', p0=len(cols))})
    logger.info(f"viz_preview.prepare: {name} 合成列 {kinds}")
    return {
        "code": code,
        "synth_cols": cols,
        "data_path": xlsx,
        "expected_types": list(slot.chart_types),
    }


def create_shoot_node(sandbox_mgr):
    """建沙箱 → 上传合成表 → 起 Streamlit → Playwright 截图。

    sandbox_mgr 必须是**本子系统专属**的 DaytonaSandboxManager（见模块 docstring）。
    """
    def shoot_node(state: dict) -> dict:
        writer = safe_stream_writer()
        if state.get("error"):
            return {}

        name = state.get("name") or ""
        code = state.get("code") or ""
        data_path = state.get("data_path") or ""
        thread_id = state.get("thread_id") or f"viz_preview_{name}"
        # 槽名本身已是 viz_*，不要再加前缀（会拼出 viz_viz_distribution：
        # 沙箱段名、截图文件名都跟着多一层，_assemble_sections 认 viz_ 前缀判网格，
        # 双前缀虽然仍匹配，但文件名与日志会误导排查）。
        stage = name if name.startswith("viz_") else f"viz_{name}"

        from ...infra.sandbox import SANDBOX_DATA_DIR

        try:
            writer({"type": "progress", "message": _t('vizstudio.preview_agents.creating_a_screenshot_sandbox_separate_from_analysis')})
            sandbox_mgr.create_sandbox(thread_id, with_ml=False)

            writer({"type": "progress", "message": _t('vizstudio.preview_agents.uploading_synthetic_data')})
            sandbox_mgr.upload_file(data_path, f"{SANDBOX_DATA_DIR}/input.xlsx")

            writer({"type": "progress", "message": _t('vizstudio.preview_agents.assembling_a_single_chart_page_and_starting_streamlit')})
            # 只放这一段 viz：一张海报 = 这一类图，不要拼成仪表盘
            sandbox_mgr.write_streamlit_app({stage: code}, [stage])
            sandbox_mgr.ensure_streamlit_started()

            writer({"type": "progress", "message": _t('vizstudio.preview_agents.taking_a_playwright_screenshot')})
            png, page_error = _shoot_with_retry(sandbox_mgr, stage, writer)
            stats = dict(getattr(sandbox_mgr, "last_shot_stats", {}) or {})

            if page_error:
                logger.warning(f"viz_preview.shoot: {name} 页面报错: {page_error[:200]}")
            # 可见性核对：DOM 里有图但用户看不见，也算没拍到（同分析侧守门）
            if stats.get("charts_total") and not stats.get("charts_visible"):
                logger.warning(f"viz_preview.shoot: {name} 图在 DOM 里但不可见 {stats}")

            return {
                "png_b64": base64.b64encode(png).decode() if png else "",
                "page_error": page_error or "",
                "shot_stats": stats,
            }
        except Exception as e:  # noqa: BLE001
            logger.warning(f"viz_preview.shoot: {name} 截图失败: {e}")
            writer({"type": "progress", "message": _t('vizstudio.preview_agents.screenshot_failed', p0=e)})
            return {"error": _t('vizstudio.preview_agents.screenshot_failed', p0=e)}
        finally:
            # 沙箱按时长计费，异常路径也必须清
            try:
                sandbox_mgr.cleanup()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"viz_preview.shoot: 清理沙箱失败: {e}")
            if data_path and os.path.isfile(data_path):
                import shutil
                shutil.rmtree(os.path.dirname(data_path), ignore_errors=True)

    return shoot_node


# ★ 截图重试（判据与分析侧同源）：`keepalive ping timeout (close code 1011)`
#   是沙箱 WebSocket 瞬时断连。一次失败就放弃的后果不是"少一张海报"，
#   而是评审在看不到图的情况下下结论。
_SHOT_MAX_RETRY, _SHOT_BACKOFF = 3, 3.0

# 海报画幅 4:3，对齐前端 .vz-poster 的 aspect-ratio。960×720 是高 DPI 不糊的下限。
_POSTER_W, _POSTER_H = 960, 720


def _shoot_once(sandbox_mgr, stage: str) -> tuple[bytes | None, str]:
    """优先用海报专用截图（4:3 视口 + 只截图表元素）。

    ★ 2026-09-21 真机：直接用 `take_streamlit_screenshot` 拍出来是 1920×1080
      整页图（那个方法是给分析仪表盘用的），比例不对、页头空白被卡片 cover 裁掉。
      海报走 `take_chart_poster`。
    ⚠ 保留回退：verify 里的假管理器只实现了 take_streamlit_screenshot，
      老沙箱镜像也可能没有新方法 —— 缺了就退回去，别让截图整条路断掉。
    """
    poster = getattr(sandbox_mgr, "take_chart_poster", None)
    if callable(poster):
        return poster(stage, width=_POSTER_W, height=_POSTER_H)
    return sandbox_mgr.take_streamlit_screenshot(stage, expected_charts=1)


def _shoot_with_retry(sandbox_mgr, stage: str, writer) -> tuple[bytes | None, str]:
    import time

    from ...script_agents._util import is_transient_api_error

    last_err: Exception | None = None
    for attempt in range(1, _SHOT_MAX_RETRY + 1):
        try:
            return _shoot_once(sandbox_mgr, stage)
        except Exception as e:  # noqa: BLE001
            last_err = e
            if not is_transient_api_error(e) or attempt == _SHOT_MAX_RETRY:
                break
            sleep = _SHOT_BACKOFF * (2 ** (attempt - 1))  # 3s → 6s
            logger.warning(f"viz_preview: 截图瞬时失败（第 {attempt} 次，{sleep:.0f}s 后重试）: {e}")
            writer({"type": "progress",
                    "message": _t('vizstudio.preview_agents.screenshot_connection_interrupted_retrying_in_seconds', p0=sleep)})
            time.sleep(sleep)
    if last_err is not None:
        raise last_err
    return None, ""


def _to_poster_frame(png: bytes) -> bytes:
    """把截图规整成 960×720（4:3）白底画幅，等比缩放后居中，不裁内容。

    为什么还要这一步：元素截图的尺寸由 plotly 容器决定（图例、标题长度都会影响），
    未必正好 4:3。前端卡片是 `aspect-ratio: 4/3` + `object-fit: cover`，
    源图比例偏了就会被裁掉边（标题或图例先没）。这里补白而不是裁，
    宁可留一点白边，也不要把图的内容切掉。

    Pillow 不可用或解码失败 → 原样返回。海报比例不完美 ≠ 值得丢掉这张图。
    """
    try:
        import io

        from PIL import Image

        im = Image.open(io.BytesIO(png)).convert("RGB")
        if im.size == (_POSTER_W, _POSTER_H):
            return png
        scale = min(_POSTER_W / im.width, _POSTER_H / im.height)
        new_size = (max(1, int(im.width * scale)), max(1, int(im.height * scale)))
        canvas = Image.new("RGB", (_POSTER_W, _POSTER_H), "white")
        canvas.paste(im.resize(new_size, Image.LANCZOS),
                     ((_POSTER_W - new_size[0]) // 2, (_POSTER_H - new_size[1]) // 2))
        buf = io.BytesIO()
        canvas.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"viz_preview.save: 规整画幅失败，按原图保存: {e}")
        return png


def save_node(state: dict) -> dict:
    """png 落盘。没拍到就什么都不做 —— 保留原海报，不动 yaml。"""
    writer = safe_stream_writer()
    name = (state.get("name") or "").strip()
    png_b64 = state.get("png_b64") or ""
    review = state.get("review") or {}
    err = state.get("error") or ""

    if not png_b64:
        msg = err or _t('vizstudio.preview_agents.no_screenshot_captured')
        writer({"type": "progress", "message": _t('vizstudio.preview_agents.poster_unchanged_existing_poster_and_catalog_preserved', p0=msg)})
        return {"saved_path": ""}

    out = preview_path(name)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_bytes(_to_poster_frame(base64.b64decode(png_b64)))
        os.replace(tmp, out)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"viz_preview.save: 写 {out} 失败: {e}")
        writer({"type": "progress", "message": _t('vizstudio.preview_agents.failed_to_save_poster', p0=e)})
        return {"saved_path": ""}

    quality = review.get("quality") or "unchecked"
    comment = (review.get("comment") or "").strip()
    # 精简评价只进 SSE，不落盘（yaml 是规划白名单的事实源，不混质量评价）
    tail = f" · {comment}" if comment else ""
    if quality == "bad":
        writer({"type": "progress", "message": _t('vizstudio.preview_agents.poster_updated_but_this_skill_appears_problematic', p0=tail)})
    elif quality == "warn":
        writer({"type": "progress", "message": _t('vizstudio.preview_agents.poster_updated_with_minor_issues', p0=tail)})
    elif quality == "unchecked":
        writer({"type": "progress", "message": _t('vizstudio.preview_agents.poster_updated_quality_not_evaluated', p0=tail)})
    else:
        writer({"type": "progress", "message": _t('vizstudio.preview_agents.poster_updated', p0=tail)})

    logger.info(f"viz_preview.save: {out} quality={quality}")
    return {"saved_path": str(out)}

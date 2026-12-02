"""viz 基座管理 HTTP —— 列表 / 删除同步；插入 / 预览 / 生成 SSE。

对比续跑不是第二条接口：interrupt 之后走 POST /route（thread_id + resume_value），
与 review_choice / confirm_requirement 同一套。见对接文档第九节。
生成只产 md，再 invoke 插入图；写盘闸只有插入图一个。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import json
import os
import uuid

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from loguru import logger
from sse_starlette.sse import EventSourceResponse

from ..agents.viz_bases import apply_viz_command, is_valid_root_name, lineage_pointing_at, load_viz_bases
from .._paths import get_base_dir, get_skills_dir
from .graph.insert_graph import create_viz_insert_graph
from .preview import (
    demo_xlsx_path,
    inspect_demo_table,
    label_for,
    preview_path,
    preview_url,
)


viz_skills_router = APIRouter(tags=["viz-skills"])

# 进程级图 + checkpointer：resume 必须打到同一份 MemorySaver。
_insert_agent = None
_insert_error = ""
# 预览截图图（无 interrupt，不进 resume 表）
_preview_agent = None
_preview_error = ""
# 生成 skill 图（只产 md；同类对比发生在插入图里，resume 仍是 viz_insert）
_gen_agent = None
_gen_error = ""
# /route resume 用的 thread→intent 登记。由 main 注入，避免 http 反向 import main。
_register_thread = None


def set_thread_intent_hook(fn) -> None:
    global _register_thread
    _register_thread = fn


def _demo_is_builtin() -> bool:
    """当前演示表是不是内置那份（按列名判，不存标记文件、不算哈希）。

    只影响前端显示「内置 / 已自定义」，判错的代价仅是标签不准。
    用列名而不是 mtime/大小：重新生成一次 mtime 就变了，但它仍是内置表。
    """
    try:
        import pandas as pd

        from .tools.gen_demo_xlsx import build_demo_frame
        cols = list(pd.read_excel(demo_xlsx_path(), nrows=0).columns)
        return cols == list(build_demo_frame().columns)
    except Exception:  # noqa: BLE001
        return False

_SSE_EVENTS = {
    "progress", "think", "think_done", "interrupt", "error", "status", "done",
}


def init_viz_insert_agent(base_url: str = "", api_key: str = "", model: str = "gpt-4.1") -> None:
    """启动时编译一次。失败不阻塞 FastAPI（接口返回 501）。"""
    global _insert_agent, _insert_error
    try:
        _insert_agent = create_viz_insert_graph(base_url, api_key, model)
        _insert_error = ""
        logger.info(f"viz_insert HTTP: 图已编译，skills_dir={get_skills_dir()}")
    except Exception as e:  # noqa: BLE001
        _insert_agent = None
        _insert_error = _t('vizstudio.http.failed_to_build_the_insertion_graph', p0=e)
        logger.warning(_insert_error)


def get_viz_insert_agent():
    """供 /route resume 驱动同一份插入图（必须共用 checkpointer）。"""
    return _insert_agent


def init_viz_preview_agent(
    base_url: str = "", api_key: str = "", model: str = "gpt-4.1",
    *, daytona_api_key: str = "",
    vision_base_url: str = "", vision_api_key: str = "", vision_model_name: str = "",
) -> None:
    """编译预览截图图。失败不阻塞 FastAPI（补拍接口返回 501）。

    ★ 不传 sandbox_mgr：预览图自建专属 manager。共用分析那个会把
      正在跑的分析沙箱删掉（manager 单槽位，create 前先 _cleanup_stale）。
    """
    global _preview_agent, _preview_error
    try:
        from .graph.preview_graph import create_viz_preview_graph
        _preview_agent = create_viz_preview_graph(
            base_url, api_key, model,
            daytona_api_key=daytona_api_key,
            vision_base_url=vision_base_url,
            vision_api_key=vision_api_key,
            vision_model_name=vision_model_name,
        )
        _preview_error = ""
        has_vision = bool(vision_base_url and vision_api_key and vision_model_name)
        logger.info(f"viz_preview HTTP: 图已编译，截图评审={'开' if has_vision else '关'}")
    except Exception as e:  # noqa: BLE001
        _preview_agent = None
        _preview_error = _t('vizstudio.http.failed_to_build_the_preview_graph', p0=e)
        logger.warning(_preview_error)


def init_viz_gen_agent(
    base_url: str = "", api_key: str = "", model: str = "gpt-4.1",
    *, vision_base_url: str = "", vision_api_key: str = "", vision_model_name: str = "",
) -> None:
    """编译生成图。失败不阻塞 FastAPI（生成接口返回 501）。

    本图只产 md。HTTP 拿到草稿再 invoke 插入图，绝不在这里写 yaml。
    vision_* 留空 → 纯文字仍可用；只传图会报未配置视觉模型。
    """
    global _gen_agent, _gen_error
    try:
        from .graph.gen_graph import create_viz_gen_graph
        # 无 interrupt，不挂 checkpointer。挂了还跟插入图共用 thread_id
        # 会把生成态写进 resume 要用的那份 MemorySaver。
        _gen_agent = create_viz_gen_graph(
            base_url, api_key, model,
            vision_base_url=vision_base_url,
            vision_api_key=vision_api_key,
            vision_model_name=vision_model_name,
        )
        _gen_error = ""
        has_vision = bool(vision_base_url and vision_api_key and vision_model_name)
        logger.info(f"viz_gen HTTP: 图已编译（只产 md，看图={'开' if has_vision else '关'}）")
    except Exception as e:  # noqa: BLE001
        _gen_agent = None
        _gen_error = _t('vizstudio.http.failed_to_build_the_generation_graph', p0=e)
        logger.warning(_gen_error)


def _stream_chunk(chunk):
    if isinstance(chunk, tuple):
        return {"type": chunk[-2], "data": chunk[-1]}
    return chunk


def _chunk_to_sse(chunk: dict, thread_id: str = ""):
    chunk = _stream_chunk(chunk)
    mode, data = chunk["type"], chunk["data"]
    if mode == "custom":
        et = data.get("type", "progress")
        return (et if et in _SSE_EVENTS else "progress"), data
    if mode == "updates":
        if isinstance(data, dict) and "__interrupt__" in data:
            intr = data["__interrupt__"]
            payload = intr[0].value if intr else {}
            body = {
                "type": "interrupt",
                "resumable": True,
                "intent": "viz_insert",
                "kind": "viz_skill_compare",
                "thread_id": thread_id,
            }
            if isinstance(payload, dict):
                body.update(payload)
                body.setdefault("kind", "viz_skill_compare")
                body["thread_id"] = thread_id or body.get("thread_id") or ""
                body["intent"] = "viz_insert"
            else:
                body["value"] = payload
            return "interrupt", body
        node = next(iter(data)) if data else ""
        return "status", {"node": node, "status": _t('general.routes.completed')}
    return "progress", {"message": ""}


@viz_skills_router.get("/viz-skills")
async def list_viz_skills():
    """管理页列表。只读清单，不含变体正文。"""
    root = get_skills_dir()
    items = []
    for b in load_viz_bases():
        md = get_base_dir() / (b.file or f"{b.name}.md")
        lineage = lineage_pointing_at(b.name)
        url = preview_url(b.name)
        items.append({
            "name": b.name,
            "file": b.file,
            "chart_types": list(b.chart_types),
            "when_to_use": b.when_to_use,
            "simple_when": b.simple_when,
            "has_md": md.is_file(),
            "lineage": lineage,
            "label": label_for(b),
            "kind": b.kind,
            "depth_role": b.depth_role,
            "preview": url,
        })
    return {"skills_dir": str(root), "bases": items}


# ★★ 必须注册在 GET /viz-skills/{name} **之前**：
#   "demo-table" 会匹配 {name} 那条路由（FastAPI 按注册顺序匹配同段路径），
#   写在后面就永远进不来，表现为 400「非法基座名」。
@viz_skills_router.get("/viz-skills/demo-table")
async def get_demo_table_info():
    """看当前演示表的形状。前端「上传 excel 模板」按钮旁边显示。"""
    info = inspect_demo_table()
    info["path"] = str(demo_xlsx_path())
    info["is_builtin"] = not demo_xlsx_path().is_file() or _demo_is_builtin()
    return info


@viz_skills_router.post("/viz-skills/demo-table")
async def upload_demo_table(file: UploadFile = File(None)):
    """上传覆盖演示表。路径固定 {SKILLS_DIR}/previews/_demo.xlsx。

    这份表只在「参考案例没写死列名」时用来拍海报（如 viz_correlation 按 dtype
    自动筛列）。写死了列名的基座仍按列名现造 —— 那样列才对得上代码。

    形状不达标**只警告不拒收**：能画出几类图是用户自己的选择，
    我们把"哪几类图会画不好"说清楚就够了。
    """
    if file is None or not file.filename:
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.upload_an_xlsx_file')})
    if not file.filename.lower().endswith((".xlsx", ".xls")):
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.only_xlsx_xls_files_are_accepted')})
    raw = await file.read()
    if not raw:
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.the_file_is_empty')})
    if len(raw) > 10 * 1024 * 1024:
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.demo_table_exceeds_10_mb')})

    out = demo_xlsx_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    # 先写临时文件体检，通过再换正式文件：坏表不能把能用的演示表冲掉
    tmp = out.with_name(out.name + ".tmp")
    try:
        tmp.write_bytes(raw)
        info = inspect_demo_table(tmp)
        if not info.get("ok"):
            tmp.unlink(missing_ok=True)
            return JSONResponse(status_code=400,
                                content={"error": info.get("error") or _t('vizstudio.http.cannot_read_this_xlsx_file')})
        os.replace(tmp, out)
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        logger.warning(f"viz_studio: 演示表写入失败: {e}")
        return JSONResponse(status_code=500, content={"error": _t('vizstudio.http.write_failed', p0=e)})

    logger.info(f"viz_studio: 演示表已更新 {out}（{info['rows']} 行，"
                f"数值 {len(info['numeric'])} / 分类 {len(info['category'])}）")
    info["path"] = str(out)
    info["is_builtin"] = False
    info["ok"] = True
    return info


@viz_skills_router.delete("/viz-skills/demo-table")
async def reset_demo_table():
    """复位成内置演示表（重新生成，不是删掉不管）。"""
    try:
        from .tools.gen_demo_xlsx import write_demo_xlsx
        out = write_demo_xlsx()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"viz_studio: 复位演示表失败: {e}")
        return JSONResponse(status_code=500, content={"error": _t('vizstudio.http.reset_failed', p0=e)})
    info = inspect_demo_table()
    info["path"] = str(out)
    info["is_builtin"] = True
    return info


# ★ 必须注册在 GET /viz-skills/{name} **之前**：
#   "generate" 会匹配 {name}（GET 会 400 非法名，但 POST 若写在后面就进不去）。
@viz_skills_router.post("/viz-skills/generate")
async def generate_viz_skill(
    user_request: str = Form(""),
    source_name: str = Form(""),
    image: UploadFile = File(None),
):
    """「AI 生成图表」：文字和/或一张图 → md → invoke 插入图。SSE。

    有文字按文字走（不看图）。只有图时视觉模型看成一句意图再生成。
    写盘 / 同类对比 / interrupt 全部是插入图的事。
    """
    req = (user_request or "").strip()
    img_b64 = ""
    img_mime = ""
    if image is not None and image.filename:
        mime = (image.content_type or "").split(";")[0].strip().lower()
        if mime not in ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"):
            return JSONResponse(status_code=400,
                                content={"error": _t('vizstudio.http.only_png_jpg_webp_gif_files_are_accepted')})
        raw = await image.read()
        if not raw:
            return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.the_image_is_empty')})
        if len(raw) > 8 * 1024 * 1024:
            return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.image_exceeds_8_mb')})
        import base64
        img_b64 = base64.b64encode(raw).decode("ascii")
        img_mime = "image/jpeg" if mime in ("image/jpeg", "image/jpg") else mime

    if not req and not img_b64:
        return JSONResponse(status_code=400,
                            content={"error": _t('vizstudio.see_chart.describe_the_chart_to_generate_or_upload_an_image')})
    if _gen_agent is None:
        return JSONResponse(status_code=501,
                            content={"error": _gen_error or _t('vizstudio.http.generation_graph_is_not_ready')})
    if _insert_agent is None:
        return JSONResponse(status_code=501,
                            content={"error": _insert_error or _t('vizstudio.http.insertion_graph_is_not_ready')})

    thread_id = str(uuid.uuid4())
    src = (source_name or "generated.md").strip() or "generated.md"
    gen_init = {"thread_id": thread_id, "user_request": req}
    if img_b64:
        gen_init["image_b64"] = img_b64
        gen_init["image_mime"] = img_mime
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator():
        # resume 身份是插入图。via 只给前端区分「这轮从生成进来」。
        yield {"event": "metadata",
               "data": json.dumps({"thread_id": thread_id, "intent": "viz_insert",
                                   "via": "viz_gen"}, ensure_ascii=False)}
        # 草稿从 astream 的 updates 里收，不要 get_state：
        # TestClient / SSE 结束后 get_state 会绑到已经关掉的 event loop。
        draft = ""
        gen_err = ""
        chart_hint = ""
        try:
            async for chunk in _gen_agent.astream(
                gen_init, config=config,
                stream_mode=["updates", "custom"], version="v2",
            ):
                event, data = _chunk_to_sse(chunk, thread_id)
                yield {"event": event, "data": json.dumps(data, ensure_ascii=False)}
                chunk = _stream_chunk(chunk)
                if chunk.get("type") == "updates" and isinstance(chunk.get("data"), dict):
                    for payload in chunk["data"].values():
                        if not isinstance(payload, dict):
                            continue
                        if payload.get("draft_md"):
                            draft = payload["draft_md"]
                        if payload.get("error"):
                            gen_err = payload["error"]
                        if payload.get("chart_hint"):
                            chart_hint = payload["chart_hint"]
        except Exception as e:  # noqa: BLE001
            yield {"event": "error",
                   "data": json.dumps({"error": str(e)}, ensure_ascii=False)}
            yield {"event": "done", "data": json.dumps({"thread_id": thread_id})}
            return

        draft = (draft or "").strip()
        gen_err = (gen_err or "").strip()
        if not draft:
            msg = gen_err or _t('vizstudio.http.no_template_generated_nothing_written')
            yield {"event": "progress",
                   "data": json.dumps({"message": msg}, ensure_ascii=False)}
            yield {"event": "done",
                   "data": json.dumps({"thread_id": thread_id, "via": "viz_gen",
                                       "generated": False}, ensure_ascii=False)}
            return

        insert_init = {
            "thread_id": thread_id,
            "source_name": src,
            "draft_md": draft,
            "apply": True,
            "user_request": req,
            "chart_hint": chart_hint,
        }
        try:
            async for chunk in _insert_agent.astream(
                insert_init, config=config,
                stream_mode=["updates", "custom"], version="v2",
            ):
                event, data = _chunk_to_sse(chunk, thread_id)
                if event == "interrupt" and _register_thread is not None:
                    _register_thread(thread_id, "viz_insert")
                yield {"event": event, "data": json.dumps(data, ensure_ascii=False)}
        except Exception as e:  # noqa: BLE001
            yield {"event": "error",
                   "data": json.dumps({"error": str(e)}, ensure_ascii=False)}
        yield {"event": "done",
               "data": json.dumps({"thread_id": thread_id, "via": "viz_gen",
                                   "generated": True}, ensure_ascii=False)}

    return EventSourceResponse(event_generator())


@viz_skills_router.get("/viz-skills/{name}")
async def get_viz_skill(name: str):
    if not is_valid_root_name(name):
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.invalid_base_name')})
    slot = next((b for b in load_viz_bases() if b.name == name), None)
    if slot is None:
        return JSONResponse(status_code=404, content={"error": _t('vizstudio.http.no_in_the_catalog', p0=name)})
    path = get_base_dir() / (slot.file or f"{name}.md")
    body = ""
    if path.is_file():
        body = path.read_text(encoding="utf-8")
    return {
        "name": slot.name,
        "file": slot.file,
        "chart_types": list(slot.chart_types),
        "when_to_use": slot.when_to_use,
        "simple_when": slot.simple_when,
        "simple_title": slot.simple_title,
        "simple_position": slot.simple_position,
        "lineage": lineage_pointing_at(name),
        "label": label_for(slot),
        "preview": preview_url(name),
        "content": body,
    }


@viz_skills_router.get("/viz-skills/{name}/preview")
async def get_viz_skill_preview(name: str):
    """海报 png。404 = 还没拍。必须写在 GET /{name} 之后，避免被正文接口抢走。"""
    if not is_valid_root_name(name):
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.invalid_base_name')})
    path = preview_path(name)
    if not path.is_file():
        return JSONResponse(status_code=404, content={"error": _t('vizstudio.http.no_poster_available_yet')})
    return FileResponse(path, media_type="image/png", filename=f"{name}.png")


@viz_skills_router.post("/viz-skills/{name}/preview")
async def shoot_viz_skill_preview(name: str):
    """「生成海报」按钮：在沙箱里真跑一遍这份 skill 再截图，SSE。

    独立按钮，**不**由插入自动触发（用户只想插 md 时不该被截图拖 30-60 秒）。
    无 interrupt，所以不登记 thread→intent、不进 /route resume。
    """
    if not is_valid_root_name(name):
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.invalid_base_name')})
    if next((b for b in load_viz_bases() if b.name == name), None) is None:
        return JSONResponse(status_code=404, content={"error": _t('vizstudio.http.no_in_the_catalog', p0=name)})
    if _preview_agent is None:
        return JSONResponse(status_code=501,
                            content={"error": _preview_error or _t('vizstudio.http.preview_graph_is_not_ready')})

    thread_id = str(uuid.uuid4())
    init = {"thread_id": thread_id, "name": name}
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator():
        yield {"event": "metadata",
               "data": json.dumps({"thread_id": thread_id, "intent": "viz_preview",
                                   "name": name}, ensure_ascii=False)}
        try:
            async for chunk in _preview_agent.astream(
                init, config=config,
                stream_mode=["updates", "custom"], version="v2",
            ):
                event, data = _chunk_to_sse(chunk, thread_id)
                yield {"event": event, "data": json.dumps(data, ensure_ascii=False)}
        except Exception as e:  # noqa: BLE001
            yield {"event": "error",
                   "data": json.dumps({"error": str(e)}, ensure_ascii=False)}
        # 拍完把最新 preview 地址给前端，免得它自己猜要不要刷新
        yield {"event": "done",
               "data": json.dumps({"thread_id": thread_id, "name": name,
                                   "preview": preview_url(name)}, ensure_ascii=False)}

    return EventSourceResponse(event_generator())


@viz_skills_router.delete("/viz-skills/{name}")
async def delete_viz_skill(name: str):
    """删除基座。有 upgraded_from 指向则 409，yaml 不动。"""
    result = apply_viz_command({"action": "delete", "name": name, "reason": _t('vizstudio.http.deleted_from_management_page')})
    if result.get("ok"):
        return result
    code = 400
    if result.get("error") == "has_lineage":
        code = 409
    elif result.get("error") == "slot_missing":
        code = 404
    return JSONResponse(status_code=code, content=result)


@viz_skills_router.post("/viz-skills")
async def insert_viz_skill(
    file: UploadFile = File(None),
    source_name: str = Form(""),
):
    """插入按钮首程：上传 .md，SSE。同类则 interrupt，resume 打 POST /route。"""
    if _insert_agent is None:
        return JSONResponse(status_code=501,
                            content={"error": _insert_error or _t('vizstudio.http.insertion_graph_is_not_ready')})
    if file is None or not file.filename:
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.upload_a_md_skill_template')})
    raw_name = file.filename or ""
    if not raw_name.lower().endswith(".md"):
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.only_md_files_are_accepted')})
    body_bytes = await file.read()
    if len(body_bytes) > 256_000:
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.template_exceeds_256_kb')})
    try:
        draft = body_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.markdown_must_use_utf_8')})
    if not draft.strip():
        return JSONResponse(status_code=400, content={"error": _t('vizstudio.http.markdown_is_empty')})

    thread_id = str(uuid.uuid4())
    src = (source_name or raw_name).strip()
    init = {
        "thread_id": thread_id,
        "source_name": src,
        "draft_md": draft,
        "apply": True,
    }
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator():
        yield {"event": "metadata",
               "data": json.dumps({"thread_id": thread_id, "intent": "viz_insert"},
                                  ensure_ascii=False)}
        try:
            async for chunk in _insert_agent.astream(
                init, config=config,
                stream_mode=["updates", "custom"], version="v2",
            ):
                event, data = _chunk_to_sse(chunk, thread_id)
                if event == "interrupt" and _register_thread is not None:
                    _register_thread(thread_id, "viz_insert")
                yield {"event": event, "data": json.dumps(data, ensure_ascii=False)}
        except Exception as e:  # noqa: BLE001
            yield {"event": "error",
                   "data": json.dumps({"error": str(e)}, ensure_ascii=False)}
        yield {"event": "done", "data": json.dumps({"thread_id": thread_id})}

    return EventSourceResponse(event_generator())

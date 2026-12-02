"""历史聊天记录存取（9.27 第二节）：给用户看的，不是智能体的记忆。

- 一条任务（首程 + 所有 resume 续程）= 一个 threadId = 一个 `history/<threadId>.json`
- 后端**原样存**前端发来的 JSON，不理解 messages 的内容；列表只读头部字段
- 与 memory/、教训、Skill 注册表完全隔离，互不读写
- `history/` 与 `output/` 平级，相对进程工作目录（开发态 = 仓库根，冻结态 = exe 同级），
  可用 HISTORY_DIR 覆盖
"""
import json
import os
import threading
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from loguru import logger

from .local_dashboard import is_valid_thread_id

# 列表接口返回的头部字段；其余字段（messages 等）只在取整条时返回
HEADER_FIELDS = ("threadId", "sessionId", "intent", "question", "createdAt", "status")


def _max_bytes() -> int:
    try:
        return int(float(os.getenv("HISTORY_MAX_MB", "") or 5) * 1024 * 1024)
    except ValueError:
        return 5 * 1024 * 1024


class HistoryStore:
    def __init__(self, root: str | None = None):
        self.root = Path(root or os.getenv("HISTORY_DIR", "") or "history")
        self._lock = threading.Lock()
        # 列表缓存：path -> (mtime_ns, size, header)。单条可到几 MB，每次列表都整份解析太浪费
        self._headers: dict[str, tuple[int, int, dict]] = {}

    def _path(self, tid: str) -> Path:
        # 调用方已校验 uuid 形态；这里再兜一次，路径只能落在 root 下
        if not is_valid_thread_id(tid):
            raise ValueError(f"非法 thread_id: {tid!r}")
        return self.root / f"{tid.lower()}.json"

    def put(self, tid: str, raw: bytes) -> dict:
        """校验后原样写入（先写临时文件再 replace，中途崩了不会留下半截 JSON）。返回头部。"""
        record = json.loads(raw)
        if not isinstance(record, dict):
            raise ValueError("记录必须是 JSON 对象")
        body_tid = record.get("threadId")
        if body_tid is not None and str(body_tid).lower() != tid.lower():
            raise ValueError(f"body 里的 threadId={body_tid!r} 与路径不一致")
        path = self._path(tid)
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".json.{threading.get_ident()}.tmp")
        with self._lock:
            tmp.write_bytes(raw)
            os.replace(tmp, path)
        return self._header(record, tid)

    def get(self, tid: str) -> bytes | None:
        path = self._path(tid)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def delete(self, tid: str) -> bool:
        path = self._path(tid)
        with self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                return False
            self._headers.pop(str(path), None)
        return True

    def list(self, session_id: str | None = None) -> list[dict]:
        """头部列表，按 createdAt 倒序。坏文件跳过并告警，不让一条坏记录拖垮整个历史页。"""
        if not self.root.is_dir():
            return []
        out: list[dict] = []
        seen: set[str] = set()
        for path in self.root.glob("*.json"):
            tid = path.stem
            if not is_valid_thread_id(tid):
                continue
            key = str(path)
            seen.add(key)
            try:
                st = path.stat()
                cached = self._headers.get(key)
                if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                    header = cached[2]
                else:
                    record = json.loads(path.read_bytes())
                    if not isinstance(record, dict):
                        raise ValueError("不是 JSON 对象")
                    header = self._header(record, tid)
                    self._headers[key] = (st.st_mtime_ns, st.st_size, header)
            except (OSError, ValueError) as e:
                logger.warning(f"历史记录读取失败，列表里跳过: {path.name}: {e}")
                continue
            if session_id is not None and header.get("sessionId") != session_id:
                continue
            out.append(header)
        # 被删掉的文件从缓存里清掉
        for key in set(self._headers) - seen:
            self._headers.pop(key, None)
        out.sort(key=lambda h: h.get("createdAt") if isinstance(h.get("createdAt"), (int, float)) else 0,
                 reverse=True)
        return out

    @staticmethod
    def _header(record: dict, tid: str) -> dict:
        # ★ sessionId 前端还没确认，缺了就是 None，不能报错
        header = {f: record.get(f) for f in HEADER_FIELDS}
        header["threadId"] = header["threadId"] or tid
        return header


_store = HistoryStore()


def get_history_store() -> HistoryStore:
    return _store


history_router = APIRouter()


def _bad_tid(tid: str) -> JSONResponse | None:
    if not is_valid_thread_id(tid):
        return JSONResponse(status_code=400, content={"error": "thread_id 格式不对（只接受 uuid）"})
    return None


@history_router.get("/history")
def list_history(session_id: str | None = None):
    """历史列表（只有头部字段，不带 messages）。session_id 给了就只返回该会话的。"""
    return {"items": get_history_store().list(session_id)}


@history_router.get("/history/{thread_id}")
def get_history(thread_id: str):
    if (bad := _bad_tid(thread_id)):
        return bad
    raw = get_history_store().get(thread_id)
    if raw is None:
        return JSONResponse(status_code=404, content={"error": "历史记录不存在"})
    # 原样返回，不解析再序列化
    return Response(content=raw, media_type="application/json")


@history_router.put("/history/{thread_id}")
async def put_history(thread_id: str, request: Request):
    """写入或覆盖一条历史。前端开始时写 unfinished，结束时覆盖成最终状态。"""
    if (bad := _bad_tid(thread_id)):
        return bad
    limit = _max_bytes()
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        return JSONResponse(status_code=413, content={"error": f"单条历史超过 {limit // 1024 // 1024}MB 上限"})
    # 按块读、边读边数：没带 Content-Length（chunked）也不会被撑爆内存
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > limit:
            return JSONResponse(status_code=413, content={"error": f"单条历史超过 {limit // 1024 // 1024}MB 上限"})
    try:
        header = get_history_store().put(thread_id, bytes(buf))
    except ValueError as e:        # json.JSONDecodeError 也是 ValueError
        return JSONResponse(status_code=400, content={"error": f"记录格式不对: {str(e)[:200]}"})
    return {"saved": True, **header}


@history_router.delete("/history/{thread_id}")
def delete_history(thread_id: str):
    """只删历史记录，不删 output/<tid>/ 下的产物。"""
    if (bad := _bad_tid(thread_id)):
        return bad
    if not get_history_store().delete(thread_id):
        return JSONResponse(status_code=404, content={"error": "历史记录不存在"})
    return {"thread_id": thread_id, "deleted": True}

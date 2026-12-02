"""沙箱训练执行节点 —— 跑预处理+训练脚本，取回模型资产与诊断图。

职责（见 docs_开发日志/模型训练智能体.md §6）：
1. 确保沙箱装好 torch/scikit-learn（共享镜像只有数据分析依赖，这里按需补装）。
2. 上传 Excel 到沙箱，建输出目录。
3. 依次执行 预处理代码（如有）→ 训练脚本，超时用 mining_config.train_timeout。
4. 取回 metrics.json（→ train_metrics）、诊断图 PNG（→ diagnostic_charts base64）、
   model.pth 等资产到本地 output/{thread_id}/model/。
5. 运行报错 → 写 train_error，回 codegen 带 traceback 重生成。

复用 v3/infra/sandbox.DaytonaSandboxManager（create/upload/run_code），
不修改共享 sandbox.py，训练特有的补装依赖/取回文件在本节点内用 run_code 完成。
"""
from __future__ import annotations

from v3.infra.i18n import t

import base64
import json
import os
from datetime import date
from pathlib import Path
from tempfile import mkdtemp

from langgraph.config import get_stream_writer
from loguru import logger

from ..config import mining_config
from ..trajectory import file_digest, record_round
from .train_codegen import config_header_for, SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR

# 沙箱内路径（复用 train_codegen 的单一事实源，保证 codegen 与执行路径一致）
_SANDBOX_DATA = SANDBOX_DATA_PATH
_SANDBOX_MODEL_DIR = SANDBOX_MODEL_DIR

# 训练脚本产物文件名（与 skill .md 里落盘约定一致）
# split_data.npz：预处理落盘的切分后数组（已标准化，= 模型实际吃进去的形态）。
# 交付前的本地冒烟测试与基线对比都靠它（见 ann_predict/README.md §六）——
# 没有它，"本地重算指标与 metrics.json 比对"根本无从下手（训练数据只存在于沙箱里）。
_ARTIFACT_FILES = [
    "model.pth", "scaler.pkl", "target_scaler.pkl", "feature_cols.json",
    "label_map.json", "metrics.json", "split_data.npz", "leakage_rank.json",
    # 10-21：线性 / 随机森林（joblib）。和 model.pth 共用 model_path 这个 key，
    # 所以 .best 冻结 / 恢复、交付检查都不用另加分支。
    "model.joblib", "feature_importance.json",
]

# 产物文件名 → model_artifacts 的 key。
# ★ 关键修复(2026-07-30)：过去这张表只有 model/scaler/metrics 三项，导致
# target_scaler.pkl / feature_cols.json / label_map.json 虽已下载到本地，却没有句柄
# 传给下游 —— 其中 target_scaler_path 更是让 optimize_dispatch._backup_best_artifacts
# 的备份彻底空转（它备份这个 key，而这个 key 永远不存在）。
# 后果：特征工程轮重跑预处理换掉 target_scaler.pkl 后，若交付的最优模型来自更早的
# plan 轮，回归预测就会用错 scaler 反标准化 —— 预测值量级整体偏掉。
_ARTIFACT_KEYS = {
    "model.pth": "model_path",
    "scaler.pkl": "scaler_path",
    "target_scaler.pkl": "target_scaler_path",
    "feature_cols.json": "feature_cols_path",
    "label_map.json": "label_map_path",
    "metrics.json": "metrics_path",
    "split_data.npz": "split_data_path",
    "leakage_rank.json": "leakage_rank_path",
    "model.joblib": "model_path",
    "feature_importance.json": "feature_importance_path",
}
_CHART_FILES = [
    "loss_curve.png", "metric_curve.png", "confusion_matrix.png", "pred_residual.png",
    "feature_importance.png",   # 10-21：线性 / 随机森林
]

# The saved NPZ can contain only the first 20,000 rows. Fingerprint the complete
# evaluated inputs in the sandbox before they disappear. Missing evidence stays unknown.
_VALIDATION_DIGEST = """
def _ming_validation_digest():
    import hashlib, json, numpy as np
    from pathlib import Path
    digest = hashlib.sha256()
    for values in (X_val, y_val):
        array = np.ascontiguousarray(values)
        if array.dtype.hasobject or not array.size:
            return
        digest.update(json.dumps([array.dtype.str, array.shape]).encode())
        digest.update(array.tobytes())
    (Path(OUTPUT_DIR) / 'validation_id.txt').write_text(digest.hexdigest())
try:
    _ming_validation_digest()
except Exception:
    pass
"""


class SandboxUnresponsive(RuntimeError):
    """沙箱解释器没有响应（连"检查依赖"这种一行代码都拿不到输出）。

    ★ 10-22 真机：以前把它当成"缺 torch"去 pip 安装，装也拿不到输出 → 判"安装失败" →
      train_error → 重生成代码 → 触发 skill 修复，修出一堆其实没问题的 skill 变体。
      根因是沙箱卡了，不是代码错了，所以单独报出来、不进代码重试。
    """


def _ensure_torch(sandbox_mgr, need_torch: bool = True) -> bool:
    """确保沙箱内有 torch/sklearn，缺则 pip 安装。返回是否可用。

    正常情况下 ANN 沙箱建镜像时已预装（create_sandbox(with_ml=True)），此处
    仅作运行期兜底。安装失败时打印 returncode + stdout 尾部 + stderr 尾部，
    避免只截到 pip 的 root-user 无害警告而丢失真正的失败原因。
    need_torch=False（线性 / 随机森林，10-22）：只查 sklearn。
    沙箱没响应时抛 SandboxUnresponsive（不是"缺依赖"，见类说明）。
    """
    mods = "torch, sklearn" if need_torch else "sklearn"
    check = sandbox_mgr.run_code(
        f"try:\n    import {mods}; print('DEPS_OK')\n"
        "except ImportError:\n    print('DEPS_MISSING')",
        timeout=60,
    )
    if "DEPS_OK" in (check.stdout or ""):
        return True
    if "DEPS_MISSING" not in (check.stdout or ""):
        raise SandboxUnresponsive(t('mining.sandbox_train.sandbox_is_unresponsive_no_output_from_dependency', v1=(check.stderr or '')[:120]))
    logger.info("sandbox_train: 沙箱缺 torch/sklearn，开始安装（CPU 版）...")
    install = sandbox_mgr.run_code(
        "import subprocess\n"
        "r = subprocess.run(['pip','install','-q','--root-user-action=ignore',"
        "'torch','--index-url','https://download.pytorch.org/whl/cpu'],"
        " capture_output=True, text=True)\n"
        "r2 = subprocess.run(['pip','install','-q','--root-user-action=ignore','scikit-learn==1.5.2','joblib==1.5.3'],"
        " capture_output=True, text=True)\n"
        "ok = r.returncode==0 and r2.returncode==0\n"
        "print('INSTALL_DONE' if ok else 'INSTALL_FAIL')\n"
        "if not ok:\n"
        "    print(f'torch rc={r.returncode}, sklearn rc={r2.returncode}')\n"
        "    print('--- torch stdout ---'); print(r.stdout[-800:])\n"
        "    print('--- torch stderr ---'); print(r.stderr[-800:])\n"
        "    print('--- sklearn stderr ---'); print(r2.stderr[-500:])",
        timeout=600,
    )
    ok = "INSTALL_DONE" in install.stdout
    if not ok:
        # 打印完整诊断输出（不再只取尾部 300 字符，避免丢失真正的报错）
        logger.error(f"sandbox_train: torch/sklearn 安装失败:\n{install.stdout}")
    return ok


def _fetch_file_b64(sandbox_mgr, remote_path: str) -> bytes | None:
    """从沙箱取回单个文件。不存在返回 None。

    先走 SDK 文件接口（sandbox_mgr.download_file，HTTP 直传，大文件不卡解释器）；
    它不可用 / 出错才退回老办法（沙箱里 print base64 读 stdout）。
    ★ 10-22 真机：随机森林 model.joblib 几十 MB，老办法 120s 超时后解释器卡死，
      后续依赖检查、取回全部返回空 —— 所以老办法只当兜底，而且只给小文件用。
    """
    dl = getattr(sandbox_mgr, "download_file", None)
    if callable(dl):
        try:
            # ★ 11-08：几 MB 的文件正常几秒就下完；120s 还没下完就是卡住了，别再干等 300s
            return dl(remote_path, timeout=_FS_DOWNLOAD_TIMEOUT)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"sandbox_train: 文件接口取回 {remote_path} 失败，退回 base64 中转: {e}")
    data = _fetch_file_stdout(sandbox_mgr, remote_path)
    if data is _TOO_BIG:
        return _fetch_file_chunked(sandbox_mgr, remote_path)
    return data


_FS_DOWNLOAD_TIMEOUT = 120
_TOO_BIG = object()          # _fetch_file_stdout 的哨兵：文件存在但超过单次中转上限 → 走分块
_CHUNK_RAW = 1024 * 1024     # 分块中转每块原始字节数（base64 后约 1.4 MB，单次 run_code 稳定）


def _fetch_file_chunked(sandbox_mgr, remote_path: str) -> bytes | None:
    """大文件兜底：沙箱里先 gzip，再按 1 MB 分块 print base64，本地拼回并解压。

    ★ 11-08 真机：随机森林回归的 model.joblib 4–8 MB，SDK 文件接口三轮实验里每次都超时，
      老办法又拒收 >4 MB 的文件 → "模型文件取回失败"，任务直接作废。
      分块后每次 run_code 只传约 1.4 MB，不会出现 10-22 那种一次传太大把解释器卡死的情况。
    """
    import gzip
    import hashlib
    tmp = "/tmp/_fetch_" + hashlib.md5(remote_path.encode()).hexdigest()[:8] + ".gz"
    prep = sandbox_mgr.run_code(
        "import gzip, hashlib, os, shutil\n"
        f"src, dst = {remote_path!r}, {tmp!r}\n"
        "with open(src, 'rb') as f, gzip.open(dst, 'wb', compresslevel=6) as g:\n"
        "    shutil.copyfileobj(f, g)\n"
        "print('GZ', os.path.getsize(dst), hashlib.md5(open(dst, 'rb').read()).hexdigest())",
        timeout=120)
    head = [x for x in (prep.stdout or "").split() if x]
    if len(head) < 3 or head[0] != "GZ":
        logger.warning(f"sandbox_train: 分块取回 {remote_path} 失败（压缩无输出：{(prep.stderr or '')[:120]}）")
        return None
    size, md5 = int(head[1]), head[2]
    parts: list[bytes] = []
    for off in range(0, size, _CHUNK_RAW):
        r = sandbox_mgr.run_code(
            "import base64\n"
            f"f = open({tmp!r}, 'rb'); f.seek({off}); "
            f"print(base64.b64encode(f.read({_CHUNK_RAW})).decode())",
            timeout=120, truncate_stdout=False)
        out = (r.stdout or "").strip()
        try:
            parts.append(base64.b64decode(out.splitlines()[-1]) if out else b"")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"sandbox_train: 分块取回 {remote_path} 第 {off // _CHUNK_RAW} 块解码失败: {e}")
            return None
    blob = b"".join(parts)
    if len(blob) != size or hashlib.md5(blob).hexdigest() != md5:
        logger.warning(f"sandbox_train: 分块取回 {remote_path} 校验不一致（{len(blob)}/{size} 字节）")
        return None
    data = gzip.decompress(blob)
    logger.info(f"sandbox_train: 分块取回 {remote_path} 成功（{len(data)} 字节，压缩后 {size}，"
                f"{len(parts)} 块）")
    return data


# base64 中转只给小文件用：再大就可能超时，超时会把 code_interpreter 卡死（见 _fetch_file_b64）
_STDOUT_FETCH_MAX = 4 * 1024 * 1024


def _fetch_file_stdout(sandbox_mgr, remote_path: str) -> bytes | None:
    """老办法：沙箱里 print base64，读 stdout。超过 _STDOUT_FETCH_MAX 的文件不取（返回 None 并告警）。"""
    code = (
        "import base64, os\n"
        f"p = {remote_path!r}\n"
        "if not os.path.exists(p):\n"
        "    print('__MISSING__')\n"
        f"elif os.path.getsize(p) > {_STDOUT_FETCH_MAX}:\n"
        "    print('__TOO_BIG__', os.path.getsize(p))\n"
        "else:\n"
        "    print(base64.b64encode(open(p,'rb').read()).decode())"
    )
    # truncate_stdout=False：base64 输出可能远超 8000 字符（PNG/pkl），
    # 截断后追加的中文标记会让 b64decode 报 "only ASCII characters"。
    # timeout=120：大模型文件 base64 传输可能较慢。
    r = sandbox_mgr.run_code(code, timeout=120, truncate_stdout=False)
    out = (r.stdout or "").strip()
    if not out or out == "__MISSING__":
        return None
    if out.startswith("__TOO_BIG__"):
        logger.warning(f"sandbox_train: {remote_path} 太大（{out.split()[-1]} 字节），改走分块中转")
        return _TOO_BIG
    try:
        return base64.b64decode(out.splitlines()[-1])
    except Exception as e:
        logger.warning(f"sandbox_train: 取回 {remote_path} 解码失败: {e}")
        return None


def create_sandbox_train_node(sandbox_mgr):
    """返回沙箱训练执行节点。

    节点签名：(state: dict) -> dict
    读取：preprocessing_code / training_code / thread_id / file_path / sandbox_id
    写入：train_metrics / diagnostic_charts / model_artifacts / train_error
    依赖注入 sandbox_mgr（DaytonaSandboxManager 实例，与主图共用）。
    """
    def execute_attempt(state: dict, run_training) -> dict:
        writer = get_stream_writer()
        thread_id = state.get("thread_id", "default")
        prep_code = state.get("preprocessing_code", "")
        train_code = state.get("training_code", "")
        if state.get("model_kind") == "catboost":
            from .catboost_sandbox import execute
            return execute(sandbox_mgr, state, writer, run_training=run_training)

        from ..sk_models import is_sklearn
        _sk = is_sklearn(state.get("model_kind"))
        writer({"type": "progress", "message": t('mining.sandbox_train.preparing_the_training_environment_checking_dependencies')})
        try:
            if not _ensure_torch(sandbox_mgr, need_torch=not _sk):
                return {"train_error": t('mining.sandbox_train.sandbox_torch_sklearn_installation_failed_unable_to'),
                        "code_retry": state.get("code_retry", 0) + 1}
        except SandboxUnresponsive as e:
            # 沙箱卡了 —— 重生成代码 / 修 skill 都没用，直接交付已有最优（router 读 sandbox_dead）
            logger.error(f"sandbox_train: {e}，停止训练，交付已有最优")
            writer({"type": "error", "message": t('mining.sandbox_train.the_training_sandbox_is_unresponsive_stopping_training')})
            return {"train_error": str(e), "sandbox_dead": True}
        except Exception as e:
            logger.error(f"sandbox_train: 环境准备异常: {e}")
            return {"train_error": t('mining.sandbox_train.failed_to_prepare_the_training_environment', v1=e),
                    "code_retry": state.get("code_retry", 0) + 1}

        # 建输出目录 + 确保数据已上传
        sandbox_mgr.run_code(
            f"import os; os.makedirs({_SANDBOX_MODEL_DIR!r}, exist_ok=True); print('ok')", timeout=30)
        # 数据若未上传则补传（独立测试子系统时主图 profiling 未跑）
        exists = sandbox_mgr.run_code(
            f"import os; print('YES' if os.path.exists({_SANDBOX_DATA!r}) else 'NO')", timeout=30)
        if "NO" in exists.stdout and state.get("file_path"):
            sandbox_mgr.upload_file(state["file_path"], _SANDBOX_DATA)

        # 拼装完整脚本：配置头（所有 UPPER_CASE 超参常量，用沙箱内真实路径重建）
        # + 预处理（如有）+ 训练。生成代码只引用这些常量不重新定义，故必须由此处提供。
        # 共享命名空间：预处理产出的 X_train 等直接被训练代码使用。
        config_header = config_header_for(state, _SANDBOX_DATA, _SANDBOX_MODEL_DIR)
        # The remote directory is shared across attempts. A file omitted by this
        # execution must never be downloaded as a result of this round.
        outputs = _ARTIFACT_FILES + _CHART_FILES + ["validation_id.txt"]
        ensure_dir = ("\nfrom pathlib import Path as _MingPath\n"
                      f"_MingPath(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)\n"
                      "globals().pop('X_val', None)\nglobals().pop('y_val', None)\n"
                      f"for _name in {outputs!r}:\n"
                      "    (_MingPath(OUTPUT_DIR) / _name).unlink(missing_ok=True)\n")
        # ★ 10-24 真机 adfeb5cf：预处理代码抄了一遍旧超参，盖掉配置头 → plan 覆写全部不生效。
        #   内评审会打回这种代码，但重试超限会强制放行；训练代码前再放一遍配置头，
        #   保证训练时用的一定是本轮 plan 的值（配置头只有常量赋值，重复执行无副作用）。
        full_script = config_header + ensure_dir + "\n".join(filter(None, [
            prep_code, ("\n" + config_header + "\n") if prep_code else "", train_code, _VALIDATION_DIGEST]))

        # 留一份本轮实际执行的脚本，真机出问题时能直接看到跑的是什么（之前只能靠 stdout 推测）
        try:
            _dbg_dir = os.path.join("output", thread_id, "training_scripts")
            os.makedirs(_dbg_dir, exist_ok=True)
            script_path = os.path.join(_dbg_dir, f"train_script_r{state.get('global_iteration', 0)}.py")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write(full_script)
        except OSError as e:
            script_path = None
            logger.warning(f"sandbox_train: 训练脚本留档失败: {e}")

        writer({"type": "progress", "message": t('mining.sandbox_train.training_the_model_in_the_sandbox_this')})
        logger.info(f"sandbox_train: 开始训练，超时 {mining_config.train_timeout}s")
        result = run_training(full_script, timeout=mining_config.train_timeout)

        # 过滤无害 stderr 警告（matplotlib 字体/缓存、各类 Warning），只留真正的错误。
        # 注意：不能再用 result.success 判失败 —— sandbox.run_code 里 success=not stderr，
        # 而 raw stderr 会含 findfont 等无害警告，导致刚 import matplotlib 打个警告就被判
        # "训练失败"（实测 4s 就失败，训练根本没跑）。这里以"过滤后仍非空"为唯一失败信号：
        # 超时("执行超时")、NameError/ValueError traceback 等真错误都不含下列警告词，会保留。
        _HARMLESS = ("findfont:", "UserWarning", "FutureWarning", "DeprecationWarning",
                     "building the font cache", "Matplotlib is building")
        stderr_raw = result.stderr or ""
        stderr_filtered = "\n".join(
            line for line in stderr_raw.splitlines()
            if line.strip() and not any(w in line for w in _HARMLESS)
        ).strip()

        if stderr_filtered:
            err = (stderr_filtered or stderr_raw or t('mining.sandbox_train.training_script_execution_failed'))[-1500:]
            logger.warning(f"sandbox_train: 训练失败: {err[:200]}")
            writer({"type": "error", "message": t('mining.sandbox_train.training_execution_failed', v1=err[:100])})
            # 递增 code_retry：训练运行时失败也算一次代码尝试，否则 after_train_router
            # 的 code_retry >= max_code_retry 永远不触发，失败回 codegen 会无限重试
            # （inner_review 只在静态检查不过时才加，训练失败这条路径此前从不计数）。
            return {"train_error": err, "code_retry": state.get("code_retry", 0) + 1}

        logger.info(f"sandbox_train: 训练完成，stdout 尾部: {result.stdout[-300:]}")
        writer({"type": "progress", "message": t('mining.sandbox_train.training_complete_retrieving_model_assets_and_diagnostic')})

        # 取回产物到本地
        parent = Path("output") / thread_id / "training_rounds"
        parent.mkdir(parents=True, exist_ok=True)
        local_dir = mkdtemp(prefix=f"r{state.get('optimize_iteration', 0)}-", dir=parent)

        train_metrics: dict = {}
        # model_def_path 不再硬置空。过去这里写死 "" 是个隐性阻塞缺陷：
        # model.pth 只是 state_dict，网络类只存在于沙箱那段生成脚本里，cleanup 即失
        # —— 交付给用户的"模型资产包"实际上无法 load_state_dict、不可推理。
        # 现在改为交付时（mining_memory）由 state_dict 反演出 model_arch.json，
        # 本地固定 builder 按 mlp_v1 契约重建（见 ann_predict/README.md §四）。
        model_artifacts: dict = {}
        for fname in _ARTIFACT_FILES:
            data = _fetch_file_b64(sandbox_mgr, f"{_SANDBOX_MODEL_DIR}/{fname}")
            if data is None:
                continue
            local_path = os.path.join(local_dir, fname)
            with open(local_path, "wb") as f:
                f.write(data)
            if fname == "metrics.json":
                try:
                    train_metrics = json.loads(data.decode("utf-8"))
                except Exception as e:
                    logger.warning(f"sandbox_train: metrics.json 解析失败: {e}")
            # 记录资产路径（单一事实源见 _ARTIFACT_KEYS）
            key = _ARTIFACT_KEYS.get(fname)
            if key:
                model_artifacts[key] = local_path

        # 取回诊断图（base64 保留在 state 供外评审多模态读图）
        diagnostic_charts: dict = {}
        for fname in _CHART_FILES:
            data = _fetch_file_b64(sandbox_mgr, f"{_SANDBOX_MODEL_DIR}/{fname}")
            if data is None:
                continue
            with open(os.path.join(local_dir, fname), "wb") as f:
                f.write(data)
            diagnostic_charts[fname.replace(".png", "")] = base64.b64encode(data).decode()

        if train_metrics and not model_artifacts.get("model_path"):
            # ★ 10-22 真机：metrics 取回了、模型文件没取回 → 以前照样进评审、刷新 global_best，
            #   最后交付一个"有指标没模型"的结果，推理复核才发现。模型取不回多半是沙箱传输问题，
            #   不是代码错 → 标 sandbox_dead 直接交付已有最优（有的话）。
            logger.error("sandbox_train: 训练完成但模型文件取回失败")
            writer({"type": "error", "message": t('mining.sandbox_train.the_model_file_could_not_be_retrieved')})
            return {"train_error": t('mining.sandbox_train.failed_to_retrieve_the_model_file'), "sandbox_dead": True,
                    "diagnostic_charts": diagnostic_charts}

        if not train_metrics:
            logger.warning("sandbox_train: 未取回 metrics.json，训练可能未正常产出")
            return {"train_error": t('mining.sandbox_train.training_ended_but_metrics_json_was_not'),
                    "diagnostic_charts": diagnostic_charts,
                    "code_retry": state.get("code_retry", 0) + 1}

        model_artifacts["round_dir"] = local_dir
        if script_path:
            model_artifacts["training_script_path"] = script_path
        signature = _fetch_file_b64(sandbox_mgr, f"{_SANDBOX_MODEL_DIR}/validation_id.txt")
        validation_id = None
        if signature and len(signature) == 64 and all(byte in b"0123456789abcdef" for byte in signature):
            validation_id = signature.decode("ascii")
        writer({"type": "train_done",
                "metrics": {k: v for k, v in train_metrics.items()
                            if not isinstance(v, list)},
                "charts": list(diagnostic_charts.keys())})
        logger.info(f"sandbox_train: 取回 {len(model_artifacts)} 资产, "
                    f"{len(diagnostic_charts)} 张诊断图")

        return {
            "train_metrics": train_metrics,
            "diagnostic_charts": diagnostic_charts,
            "model_artifacts": model_artifacts,
            "train_error": None,
            "validation_id": validation_id,
        }

    def sandbox_train_node(state: dict) -> dict:
        started = False

        def run_training(script, *, timeout):
            nonlocal started
            started = True
            return sandbox_mgr.run_code(script, timeout=timeout)

        try:
            out = execute_attempt(state, run_training)
        except Exception as error:
            logger.exception("sandbox_train: training attempt could not finish")
            out = {"train_error": str(error), "code_retry": state.get("code_retry", 0) + 1}
        if out.get("train_error"):
            # LangGraph merges node updates: explicitly discard a previous round's outputs.
            out.update(train_metrics={}, model_artifacts={}, diagnostic_charts={})
        validation_id = out.pop("validation_id", None)
        if started:
            content_hash = (out.get("training_data_sha256") or state.get("training_data_sha256")
                            or file_digest(state.get("file_path")))
            if state.get("model_kind") != "catboost" and validation_id and content_hash:
                validation_id = f"{content_hash}:{validation_id}"
            out["training_data_sha256"] = content_hash
            out["training_started_on"] = state.get("training_started_on") or date.today().isoformat()
            out["training_rounds"] = record_round(state, out, validation_id)
        return out

    return sandbox_train_node

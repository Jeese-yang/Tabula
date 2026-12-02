"""前端可管理的 .env 配置清单 —— 唯一来源（2026-09-29）。

三类：
  必填（交付时一定为空）      BASE_URL / API_KEY / MODEL_NAME / DAYTONA_API_KEY
  可选（交付时为空，不填=关功能） 视觉模型、联网搜索、经验检索
  系统自带（交付时走代码默认值）  各子智能体的重试上限 / 阈值 / 超时

★ default 必须与读取处（v3/config.py、ann_agents/config.py 等）的代码默认值一致。
  两边各写一份是没办法的事（读取处在各子系统里，不能反向依赖这里），
  所以 verify_settings 会清空环境、逐项调真实的读取函数比对 —— 改一边漏一边会立刻红。

★ 不在清单里的键前端既看不到也改不了：
  SKILLS_DIR / HISTORY_DIR / BACKEND_HOST / BACKEND_PORT 是部署项，
  改错了后端找不到 skill 或起不来，而设置页恰恰依赖后端活着才能改回去。

apply（改完怎么生效）：
  live       每次用到时重读环境变量，写完就生效
  rebuild    启动时被各智能体捕获（模型地址/密钥），写完要重建智能体
  embedding  经验检索客户端有进程级缓存，写完要清缓存
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .i18n import t as _translate


@dataclass(frozen=True)
class _I18nKey:
    """延迟翻译标记：避免 GROUPS/SETTINGS 在 import 期写死启动时的语言。"""
    key: str


def _resolve(v: Any) -> Any:
    return _translate(v.key) if isinstance(v, _I18nKey) else v


# 定义 _GROUP_SPECS / SETTINGS 期间用延迟标记，声明结束后恢复为真实的 _translate
def t(key: str, **kwargs: Any) -> Any:
    return _translate(key, **kwargs) if kwargs else _I18nKey(key)


_GROUP_SPECS: list[dict] = [
    {"id": "model", "label": t('settings.group.model.label'), "desc": t('settings.group.model.desc')},
    {"id": "vision", "label": t('settings.group.vision.label'),
     "desc": t('settings.group.vision.desc')},
    {"id": "services", "label": t('settings.group.services.label'),
     "desc": t('settings.group.services.desc')},
    {"id": "embedding", "label": t('settings.group.embedding.label'),
     "desc": t('settings.group.embedding.desc')},
    {"id": "lesson", "label": t('settings.group.lesson.label'),
     "desc": t('settings.group.lesson.desc')},
    {"id": "analysis", "label": t('wiki.intent.analysis'), "desc": t('settings.group.analysis.desc')},
    {"id": "mining", "label": t('wiki.intent.mining'), "desc": t('settings.group.mining.desc')},
    {"id": "predict", "label": t('settings.group.predict.label'), "desc": t('settings.group.predict.desc')},
    {"id": "script", "label": t('wiki.intent.script'), "desc": t('settings.group.script.desc')},
    {"id": "mcp", "label": t('settings.group.mcp.label'),
     "desc": t('settings.group.mcp.desc')},
    {"id": "sandbox", "label": t('settings.group.sandbox.label'), "desc": t('settings.group.sandbox.desc')},
    {"id": "local", "label": t('settings.group.local.label'), "desc": t('settings.group.local.desc')},
]


def get_groups() -> list[dict[str, str]]:
    """按当前 APP_LANG 动态生成分组清单。"""
    return [{"id": g["id"], "label": _resolve(g["label"]), "desc": _resolve(g["desc"])}
            for g in _GROUP_SPECS]


# 兼容只检查 group id 的旧调用方；HTTP/模板渲染一律走 get_groups()
GROUPS: list[dict] = get_groups()


_OPTION_LABELS = {
    "classic": "settings.option.classic", "wiki": "settings.group.lesson.label",
    "f1_macro": "settings.option.f1_macro", "recall_macro": "settings.option.recall_macro",
    "accuracy": "settings.option.accuracy", "local": "settings.option.local",
    "off": "settings.option.off", "zh": "settings.option.zh", "en": "settings.option.en",
}


@dataclass(frozen=True)
class Setting:
    key: str
    group: str
    label: str
    desc: str
    type: str                       # str | secret | int | float | bool | enum
    default: Any = ""               # 代码里的默认值；"" = 没有默认（交付时为空）
    required: bool = False
    advanced: bool = False          # 前端默认折叠
    apply: str = "live"             # live | rebuild | embedding
    min: float | None = None
    max: float | None = None
    options: list[str] = field(default_factory=list)
    unit: str = ""

    def __getattribute__(self, name: str) -> Any:
        val = object.__getattribute__(self, name)
        if isinstance(val, _I18nKey):
            return _translate(val.key)
        return val

    def to_dict(self) -> dict:
        d = asdict(self)
        if not self.options:
            d.pop("options")
        else:
            d["option_labels"] = {v: _translate(_OPTION_LABELS[v]) if v in _OPTION_LABELS else v for v in self.options}
        return d


def _i(key, group, label, desc, default, *, min=0, max=None, unit="", advanced=False):
    return Setting(key, group, label, desc, "int", default, min=min, max=max,
                   unit=unit, advanced=advanced)


def _f(key, group, label, desc, default, *, min=0.0, max=None, unit="", advanced=False):
    return Setting(key, group, label, desc, "float", default, min=min, max=max,
                   unit=unit, advanced=advanced)


SETTINGS: list[Setting] = [
    # ---------------- 对话模型（必填） ----------------
    Setting("BASE_URL", "model", t('settings.base_url.label'),
            t('settings.base_url.desc'),
            "str", required=True, apply="rebuild"),
    Setting("API_KEY", "model", "API Key", t('settings.api_key.desc'),
            "secret", required=True, apply="rebuild"),
    Setting("MODEL_NAME", "model", t('settings.model_name.label'),
            t('settings.model_name.desc'),
            "str", required=True, apply="rebuild"),

    # ---------------- 视觉模型（可选） ----------------
    Setting("VISION_BASE_URL", "vision", t('settings.base_url.label'),
            t('settings.vision_base_url.desc'), "str", apply="rebuild"),
    Setting("VISION_API_KEY", "vision", "API Key", t('settings.vision_api_key.desc'), "secret", apply="rebuild"),
    Setting("VISION_MODEL_NAME", "vision", t('settings.model_name.label'),
            t('settings.vision_model_name.desc'), "str", apply="rebuild"),

    # ---------------- 云服务 ----------------
    Setting("DAYTONA_API_KEY", "services", "Daytona API Key",
            t('settings.daytona_api_key.desc'), "secret", required=True, apply="rebuild"),
    Setting("TAVILY_API_KEY", "services", "Tavily API Key",
            t('settings.tavily_api_key.desc'),
            "secret", apply="rebuild"),

    # ---------------- 经验检索（可选，默认关） ----------------
    Setting("EMBEDDING_ENABLED", "embedding", t('settings.embedding_enabled.label'),
            t('settings.embedding_enabled.desc'),
            "bool", False, apply="embedding"),
    Setting("EMBEDDING_BASE_URL", "embedding", t('settings.base_url.label'),
            t('settings.embedding_base_url.desc'), "str", apply="embedding"),
    Setting("EMBEDDING_API_KEY", "embedding", "API Key",
            t('settings.embedding_api_key.desc'), "secret", apply="embedding"),
    Setting("EMBEDDING_MODEL_NAME", "embedding", t('settings.model_name.label'),
            t('settings.embedding_model_name.desc'),
            "str", apply="embedding"),
    Setting("EMBEDDING_MIN_SCORE", "embedding", t('settings.embedding_min_score.label'),
            t('settings.embedding_min_score.desc'),
            "float", 0.45, min=0.0, max=1.0, apply="embedding", advanced=True),
    Setting("EMBEDDING_TOP_K", "embedding", t('settings.embedding_top_k.label'), t('settings.embedding_top_k.desc'),
            "int", 30, min=1, max=200, apply="embedding", advanced=True),

    # ---------------- 经验知识库（教训 wiki） ----------------
    Setting("LESSON_ENGINE", "lesson", t('settings.lesson_engine.label'),
            t('settings.lesson_engine.desc'),
            "enum", "wiki", options=["classic", "wiki"]),
    _i("LESSON_PER_DECISION_LIMIT", "lesson", t('settings.lesson_per_decision_limit.label'),
       t('settings.lesson_per_decision_limit.desc'), 5, min=1, max=20),
    _f("LESSON_DEDUP_THRESHOLD", "lesson", t('settings.lesson_dedup_threshold.label'),
       t('settings.lesson_dedup_threshold.desc'),
       0.68, min=0.3, max=0.99, advanced=True),
    _i("LESSON_DEDUP_TOP_K", "lesson", t('settings.lesson_dedup_top_k.label'),
       t('settings.lesson_dedup_top_k.desc'), 8, min=1, max=50, advanced=True),
    Setting("LESSON_REVIEW_CHECKLIST", "lesson", t('settings.lesson_review_checklist.label'),
            t('settings.lesson_review_checklist.desc'),
            "bool", False, advanced=True),

    # ---------------- 数据分析 ----------------
    _i("MAX_CODE_RETRY", "analysis", t('settings.max_code_retry.label'),
       t('settings.max_code_retry.desc'), 2, max=10),
    _i("MAX_VISUAL_RETRY", "analysis", t('settings.max_visual_retry.label'),
       t('settings.max_visual_retry.desc'), 2, max=10),
    _i("MAX_REVIEW_RETRY", "analysis", t('settings.max_review_retry.label'),
       t('settings.max_review_retry.desc'), 1, max=5),
    _i("MAX_UI_DESIGN_RETRY", "analysis", t('settings.max_ui_design_retry.label'),
       t('settings.max_ui_design_retry.desc'), 2, max=10),
    _i("MAX_CLEANING_RETRY", "analysis", t('settings.max_cleaning_retry.label'),
       t('settings.max_cleaning_retry.desc'), 2, max=10),
    _i("MAX_GLOBAL_ITERATION", "analysis", t('settings.max_global_iteration.label'),
       t('settings.max_global_iteration.desc'), 3, min=1, max=10),
    _i("MIN_CHARTS", "analysis", t('settings.min_charts.label'), t('settings.min_charts.desc'), 4, min=1, max=12),
    _i("RICHER_MIN", "analysis", t('settings.richer_min.label'),
       t('settings.richer_min.desc'), 1, max=6),
    _i("RICHER_MAX", "analysis", t('settings.richer_max.label'),
       t('settings.richer_max.desc'), 2, max=12),
    _f("REVIEW_PASS_SCORE", "analysis", t('settings.review_pass_score.label'),
       t('settings.review_pass_score.desc'),
       9, min=1.0, max=10.0),
    _i("MERGE_MIN_FINGERPRINTS", "analysis", t('settings.merge_min_fingerprints.label'),
       t('settings.merge_min_fingerprints.desc'), 2, min=1, max=10, advanced=True),
    Setting("SKILL_AUTO_MERGE", "analysis", t('settings.skill_auto_merge.label'),
            t('settings.skill_auto_merge.desc'),
            "bool", False, advanced=True),

    # ---------------- 模型训练 ----------------
    Setting("MINING_PASS_METRIC", "mining", t('settings.mining_pass_metric.label'),
            t('settings.mining_pass_metric.desc'),
            "enum", "f1_macro", options=["f1_macro", "recall_macro", "accuracy"]),
    _f("MINING_PASS_THRESHOLD", "mining", t('settings.mining_pass_threshold.label'),
       t('settings.mining_pass_threshold.desc'), 0.80, max=1.0),
    _f("TEST_SPLIT", "mining", t('settings.test_split.label'),
       t('settings.test_split.desc'), 0.15, max=0.5, advanced=True),
    _i("MAX_TRAIN_CODE_RETRY", "mining", t('settings.max_train_code_retry.label'),
       t('settings.max_train_code_retry.desc'), 2, max=10),
    _i("MAX_OPTIMIZE_ITERATION", "mining", t('settings.max_optimize_iteration.label'),
       t('settings.max_optimize_iteration.desc'), 3, max=10),
    _i("MAX_MINING_GLOBAL_ITERATION", "mining", t('settings.max_global_iteration.label'),
       t('settings.max_mining_global_iteration.desc'), 4, min=1, max=20),
    _i("TRAIN_TIMEOUT", "mining", t('settings.train_timeout.label'),
       t('settings.train_timeout.desc'), 1800, min=60, unit=t('settings.unit.seconds')),
    _i("EARLY_STOP_PATIENCE", "mining", t('settings.early_stop_patience.label'),
       t('settings.early_stop_patience.desc'), 10, min=1, max=200, advanced=True),
    _f("IMBALANCE_RATIO", "mining", t('settings.imbalance_ratio.label'),
       t('settings.imbalance_ratio.desc'), 3.0, min=1.0,
       advanced=True),
    _i("MIN_SAMPLES_TO_MODEL", "mining", t('settings.min_samples_to_model.label'),
       t('settings.min_samples_to_model.desc'), 50, min=1),
    _i("DEFAULT_NUM_EPOCHS", "mining", t('settings.default_num_epochs.label'), t('settings.default_num_epochs.desc'), 20,
       min=1, max=2000),
    _i("DEFAULT_BATCH_SIZE", "mining", t('settings.default_batch_size.label'), t('settings.default_batch_size.desc'), 32,
       min=1, max=4096, advanced=True),
    _f("DEFAULT_LEARNING_RATE", "mining", t('settings.default_learning_rate.label'), t('settings.default_learning_rate.desc'), 0.001,
       min=0.0, max=1.0, advanced=True),
    _f("OPTIMIZE_MIN_DELTA", "mining", t('settings.optimize_min_delta.label'),
       t('settings.optimize_min_delta.desc'), 0.01, max=1.0, advanced=True),
    _i("OPTIMIZE_STALL_PATIENCE", "mining", t('settings.optimize_stall_patience.label'),
       t('settings.optimize_stall_patience.desc'), 2, min=1, max=10, advanced=True),
    _i("MAX_FEATURE_ATTEMPTS", "mining", t('settings.max_feature_attempts.label'),
       t('settings.max_feature_attempts.desc'), 2, max=10, advanced=True),
    _i("MODEL_ANN_MIN_ROWS", "mining", t('settings.model_ann_min_rows.label'),
       t('settings.model_ann_min_rows.desc'), 5000,
       min=0, max=10000000, advanced=True),

    # ---------------- 模型预测 ----------------
    _f("PREDICT_MATCH_THRESHOLD", "predict", t('settings.predict_match_threshold.label'),
       t('settings.predict_match_threshold.desc'), 0.70, max=1.0),
    _f("PREDICT_MATCH_MARGIN", "predict", t('settings.predict_match_margin.label'),
       t('settings.predict_match_margin.desc'), 0.15, max=1.0),
    _f("PREDICT_UNSEEN_CAT_RATIO", "predict", t('settings.predict_unseen_cat_ratio.label'),
       t('settings.predict_unseen_cat_ratio.desc'),
       0.30, max=1.0, advanced=True),
    _f("PREDICT_DRIFT_STD", "predict", t('settings.predict_drift_std.label'),
       t('settings.predict_drift_std.desc'), 3.0, advanced=True),
    _f("PREDICT_MISSING_RATIO_DELTA", "predict", t('settings.predict_missing_ratio_delta.label'),
       t('settings.predict_missing_ratio_delta.desc'), 0.20, max=1.0, advanced=True),
    _f("SMOKE_TEST_TOLERANCE", "predict", t('settings.smoke_test_tolerance.label'),
       t('settings.smoke_test_tolerance.desc'), 0.05, max=1.0,
       advanced=True),
    _i("SMOKE_TEST_MAX_ROWS", "predict", t('settings.smoke_test_max_rows.label'),
       t('settings.smoke_test_max_rows.desc'), 0, advanced=True),
    _i("SPLIT_DUMP_MAX_TRAIN", "predict", t('settings.split_dump_max_train.label'),
       t('settings.split_dump_max_train.desc'), 20000, advanced=True),
    _i("SPLIT_DUMP_MAX_VAL", "predict", t('settings.split_dump_max_val.label'),
       t('settings.split_dump_max_val.desc'), 20000, advanced=True),

    # ---------------- 脚本生成 ----------------
    _i("SCRIPT_MAX_CODE_RETRY", "script", t('settings.script_max_code_retry.label'),
       t('settings.script_max_code_retry.desc'), 3, max=10),
    _i("SCRIPT_MAX_REVIEW_RETRY", "script", t('settings.script_max_review_retry.label'),
       t('settings.script_max_review_retry.desc'), 2, max=10),
    _i("SCRIPT_MAX_GLOBAL_ITER", "script", t('settings.max_global_iteration.label'),
       t('settings.script_max_global_iter.desc'), 3, min=1, max=10),
    _i("SCRIPT_VERIFY_TIMEOUT", "script", t('settings.script_verify_timeout.label'),
       t('settings.script_verify_timeout.desc'), 120, min=10, unit=t('settings.unit.seconds')),
    _i("SCRIPT_MAX_CONFIRM_ROUNDS", "script", t('settings.script_max_confirm_rounds.label'),
       t('settings.script_max_confirm_rounds.desc'), 3, min=1, max=10),

    # ---------------- MCP 工坊 / 通用助手 ----------------
    Setting("MCP_ALLOW_STDIO", "mcp", t('settings.mcp_allow_stdio.label'),
            t('settings.mcp_allow_stdio.desc'),
            "bool", True),
    Setting("MCP_FS_DIRS", "mcp", t('settings.mcp_fs_dirs.label'),
            t('settings.mcp_fs_dirs.desc'),
            "str", ""),
    _f("MCP_CONNECT_TIMEOUT", "mcp", t('settings.mcp_connect_timeout.label'),
       t('settings.mcp_connect_timeout.desc'), 60.0, min=5, unit=t('settings.unit.seconds')),
    _f("MCP_TRIAL_TIMEOUT", "mcp", t('settings.mcp_trial_timeout.label'),
       t('settings.mcp_trial_timeout.desc'), 15.0, min=1, unit=t('settings.unit.seconds'), advanced=True),
    _i("MCP_MAX_TRIALS", "mcp", t('settings.mcp_max_trials.label'),
       t('settings.mcp_max_trials.desc'), 12, min=1, max=100, advanced=True),
    Setting("GENERAL_SHELL_BACKEND", "mcp", t('settings.general_shell_backend.label'),
            t('settings.general_shell_backend.desc'),
            "enum", "local", options=["local", "off"]),
    _i("GENERAL_MAX_APPROVALS", "mcp", t('settings.general_max_approvals.label'),
       t('settings.general_max_approvals.desc'), 20, min=1, max=200, advanced=True),
    _i("GENERAL_MAX_REPEAT", "mcp", t('settings.general_max_repeat.label'),
       t('settings.general_max_repeat.desc'),
       3, min=1, max=20, advanced=True),
    _i("GENERAL_MAX_TOOL_CALLS", "mcp", t('settings.general_max_tool_calls.label'),
       t('settings.general_max_tool_calls.desc'), 60, min=5, max=500),
    _i("GENERAL_MAX_SECONDS", "mcp", t('settings.general_max_seconds.label'),
       t('settings.general_max_seconds.desc'), 900, min=60, unit=t('settings.unit.seconds')),
    _i("GENERAL_REVIEW_TIMEOUT", "mcp", t('settings.general_review_timeout.label'),
       t('settings.general_review_timeout.desc'), 180, min=10, unit=t('settings.unit.seconds'), advanced=True),
    _i("GENERAL_EXEC_TIMEOUT", "mcp", t('settings.general_exec_timeout.label'),
       t('settings.general_exec_timeout.desc'), 120, min=5, unit=t('settings.unit.seconds'), advanced=True),
    _i("GENERAL_SESSION_TTL", "mcp", t('settings.general_session_ttl.label'),
       t('settings.general_session_ttl.desc'), 1800, min=60, unit=t('settings.unit.seconds')),
    Setting("GENERAL_MEMORY", "mcp", t('settings.general_memory.label'),
            t('settings.general_memory.desc'), "bool", True),
    _i("GENERAL_MODEL_CONTEXT", "mcp", t('settings.general_model_context.label'),
       t('settings.general_model_context.desc'), 64000, min=8000, unit="token", advanced=True),
    _i("GENERAL_MAX_SESSIONS", "mcp", t('settings.general_max_sessions.label'),
       t('settings.general_max_sessions.desc'), 3, min=1, max=20, advanced=True),

    # ---------------- 云沙箱 ----------------
    _i("SANDBOX_AUTO_STOP_INTERVAL", "sandbox", t('settings.sandbox_auto_stop_interval.label'),
       t('settings.sandbox_auto_stop_interval.desc'),
       30, unit=t('settings.unit.minutes')),
    Setting("SANDBOX_AUTO_DELETE_INTERVAL", "sandbox", t('settings.sandbox_auto_delete_interval.label'),
            t('settings.sandbox_auto_delete_interval.desc'),
            "int", 0, min=-1, unit=t('settings.unit.minutes'), advanced=True),
    _i("SANDBOX_CREATE_TIMEOUT", "sandbox", t('settings.sandbox_create_timeout.label'),
       t('settings.sandbox_create_timeout.desc'), 180, min=10, unit=t('settings.unit.seconds'), advanced=True),
    _i("SANDBOX_START_TIMEOUT", "sandbox", t('settings.sandbox_start_timeout.label'),
       t('settings.sandbox_start_timeout.desc'), 180, min=10, unit=t('settings.unit.seconds'), advanced=True),
    _i("SANDBOX_INIT_TIMEOUT", "sandbox", t('settings.sandbox_init_timeout.label'),
       t('settings.sandbox_init_timeout.desc'), 180, min=10, unit=t('settings.unit.seconds'), advanced=True),

    # ---------------- 本机 ----------------
    _f("DASHBOARD_IDLE_MINUTES", "local", t('settings.dashboard_idle_minutes.label'),
       t('settings.dashboard_idle_minutes.desc'), 10, min=0.1, unit=t('settings.unit.minutes')),
    _i("DASHBOARD_MAX_RUNNING", "local", t('settings.dashboard_max_running.label'),
       t('settings.dashboard_max_running.desc'), 3, min=1, max=20),
    _f("HISTORY_MAX_MB", "local", t('settings.history_max_mb.label'),
       t('settings.history_max_mb.desc'), 5, min=0.1, unit="MB",
       advanced=True),
    Setting("APP_LANG", "local", t('settings.app_lang.label'),
            t('settings.app_lang.desc'),
            "enum", "zh", options=["zh", "en"], apply="rebuild"),
]

# 声明结束：恢复为真实的运行时翻译函数
t = _translate

BY_KEY: dict[str, Setting] = {s.key: s for s in SETTINGS}
REQUIRED_KEYS: list[str] = [s.key for s in SETTINGS if s.required]
# /route 起步就要的三项（Daytona 缺了还能聊天/搜索，不拦 /route）
MODEL_KEYS: tuple[str, ...] = ("BASE_URL", "API_KEY", "MODEL_NAME")


def render_env_template() -> str:
    """生成一份交付用的干净 .env：必填/可选项留空，其余按默认值写出并附说明。

    用法：python -m v3.infra.settings_schema > dist/AnalysisBackend/.env
    ★ 交付包不能直接拷开发机的 .env —— 里面是真实密钥。
    """
    lines = [_translate('settings.template.header'), ""]
    for g in get_groups():
        items = [s for s in SETTINGS if s.group == g["id"]]
        lines.append(_translate('settings.template.group', label=g['label'], desc=g['desc']))
        for s in items:
            tag = _translate('settings.template.required') if s.required else ""
            lines.append(_translate('settings.template.item', tag=tag, label=s.label, desc=s.desc))
            if s.type == "bool":
                val = "true" if s.default else "false"
            else:
                val = "" if s.default == "" else str(s.default)
            lines.append(f"{s.key}={val}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(render_env_template())

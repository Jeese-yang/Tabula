"""基础设施层 — 沙箱、数据画像、本地仪表盘部署、视觉评审 LLM。

与业务编排解耦：只提供确定性能力，不做智能决策。
"""
from .data_profiler import profile_excel
from .sandbox import (
    DaytonaSandboxManager,
    SANDBOX_DATA_DIR,
    SANDBOX_CHART_DIR,
    SANDBOX_APP_DIR,
    SANDBOX_SCREENSHOT_DIR,
    STREAMLIT_PORT,
)
from .local_dashboard import (
    deploy_local_dashboard,
    wait_dashboard_ready,
    get_dashboard_manager,
    dry_run_app_code,
)
from .visual_reviewer import (
    create_visual_reviewer,
    review_screenshot,
    static_chart_precheck,
)

__all__ = [
    "profile_excel",
    "DaytonaSandboxManager",
    "SANDBOX_DATA_DIR",
    "SANDBOX_CHART_DIR",
    "SANDBOX_APP_DIR",
    "SANDBOX_SCREENSHOT_DIR",
    "STREAMLIT_PORT",
    "deploy_local_dashboard",
    "wait_dashboard_ready",
    "get_dashboard_manager",
    "dry_run_app_code",
    "create_visual_reviewer",
    "review_screenshot",
    "static_chart_precheck",
]

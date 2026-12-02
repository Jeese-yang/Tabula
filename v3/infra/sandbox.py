"""Daytona 沙箱生命周期管理"""
import os
import time
import base64
from dataclasses import dataclass, field
from loguru import logger
from daytona_sdk import (
    Daytona,
    DaytonaConfig,
    CreateSandboxFromImageParams,
    Image,
)

# 建沙箱重试配置：Daytona 联网建沙箱偶发瞬时断连，重试+指数退避兜底。
_CREATE_MAX_RETRY = 3
_CREATE_BACKOFF_BASE = 2.0  # 退避基数（秒）：2s → 4s → 8s

# 建沙箱链路各步的超时（秒）。可用 .env 覆盖。
# ★ 2026-08-06 真机：analysis 日志停在"开始数据感知..."就再无下一行 ——
#   create_sandbox 里的 wait_for_sandbox_start() 与两个初始化 run_code() 都是
#   **裸 SDK 调用、没有任何超时**，网络层卡住时会无限等，用户看到的是"卡死"、
#   前端不报错也不结束。run_code() 方法自己有线程+超时保护，唯独建沙箱这段没有。
#   宁可如实报"建沙箱超时，请重试"，也不要静默挂着。
def _call_with_timeout(fn, timeout: float, what: str):
    """在独立线程里跑 fn()，超时抛 TimeoutError。

    ★ 只用于建沙箱链路上那些【裸 SDK 调用】。daemon 线程超时后不强杀（Python
      没法安全杀线程），但它是 daemon，不会阻止进程退出；而调用方能立刻拿到
      TimeoutError 去走重试/报错，不再无限挂着。
    """
    import threading

    box: dict = {}

    def _run():
        try:
            box["ok"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["err"] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=timeout)
    if t.is_alive():
        raise TimeoutError(f"{what} 超过 {timeout:g}s 未返回（网络或服务异常）")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


def _env_int(key: str, default: int) -> int:
    """读整型环境变量，非法/空回退默认。infra 层直接读 env（不反向依赖 ann_agents.config），
    但用与 ann_agents/config.py 相同的 key，同一套 .env 生效。"""
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default

SANDBOX_CHART_DIR = "/home/daytona/data/charts"
SANDBOX_DATA_DIR = "/home/daytona/data"
SANDBOX_APP_DIR = "/home/daytona/data/app"
SANDBOX_SCREENSHOT_DIR = "/home/daytona/data/screenshots"
STREAMLIT_PORT = 8501

# 沙箱内 matplotlib 初始化脚本
_MATPLOTLIB_INIT = """\
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import fontManager
import warnings, os, glob
warnings.filterwarnings('ignore')

# 注册已安装的中文字体
for _d in ['/usr/share/fonts/truetype/wqy']:
    if os.path.isdir(_d):
        for _f in glob.glob(os.path.join(_d, '*')):
            fontManager.addfont(_f)

# 清除 matplotlib 字体缓存，确保新字体生效
matplotlib.font_manager._load_fontmanager(try_read_cache=False)

plt.rcParams['font.sans-serif'] = ['WenQuanYi Zen Hei', 'SimHei', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

os.makedirs('{chart_dir}', exist_ok=True)
print('sandbox ready')
""".format(chart_dir=SANDBOX_CHART_DIR)


@dataclass
class CodeResult:
    """沙箱代码执行结果"""
    stdout: str = ""
    stderr: str = ""
    success: bool = True
    charts: list[str] = field(default_factory=list)


class DaytonaSandboxManager:
    """管理 Daytona 沙箱的创建、代码执行、文件传输和清理"""

    def __init__(self, api_key: str):
        self._api_key = api_key
        self._daytona = None
        self._sandbox = None
        # ★★ 2026-09-08 真机（用户报"截图老是失败"）修：这个标记原来放在
        # `analysis_gen_code_subagent.create_analysis_subgraph` 的闭包里
        # （`_streamlit_started = {"value": False}`）——那个工厂函数只在
        # **进程启动时**调一次，闭包变量的生命周期是**跨全部真机请求共享**的。
        # 而 Streamlit 服务的生命周期是**跟沙箱绑定**的：每一轮新任务都会
        # `create_sandbox()` 建一个全新的沙箱，新沙箱里必然没有任何服务在跑。
        # ⇒ 第一轮请求把闭包里的标记设成 True 后，**从第二轮开始永远不会
        #   再调 `start_streamlit()`**，截图直接对着没人监听的端口连接，
        #   稳定复现 `Page.goto: net::ERR_CONNECTION_REFUSED`——这不是
        #   网络抖动，是逻辑必然会错，只要进程不重启就每次都错。
        # 改法：把这个状态挪到跟沙箱同生命周期的实例属性上，
        # `create_sandbox()` 建新沙箱时顺手重置（见下）。
        self._streamlit_started = False

    def _get_client(self) -> Daytona:
        """延迟初始化 Daytona 客户端"""
        if self._daytona is None:
            if not self._api_key:
                raise RuntimeError("DAYTONA_API_KEY 未配置")
            self._daytona = Daytona(DaytonaConfig(api_key=self._api_key))
        return self._daytona

    @property
    def sandbox(self):
        if self._sandbox is None:
            raise RuntimeError("沙箱未创建，请先调用 create_sandbox()")
        return self._sandbox

    def create_sandbox(self, thread_id: str, with_ml: bool = False) -> str:
        """创建 ephemeral 沙箱，预装数据分析依赖，返回 sandbox id。

        with_ml=True 时额外在建镜像阶段预装 torch(CPU 版)+scikit-learn，
        供 ANN 训练子系统使用。建镜像在 Daytona 侧联网执行且按层缓存，比在
        临时沙箱里运行时 pip 安装可靠得多，可避免 sandbox_train._ensure_torch
        运行期安装失败导致的重试死循环。分析路径不传此参数，镜像不变。
        """
        image = (
            Image.debian_slim(python_version="3.12")
            .pip_install("pandas", "matplotlib", "seaborn", "openpyxl",
                         "streamlit", "plotly", "kaleido", "playwright")
            .run_commands(
                "playwright install chromium",
                "playwright install-deps chromium"
            )
        )
        if with_ml:
            # torch CPU 轮子走官方 CPU 源，避免默认源拉到 CUDA 版（体积大且沙箱无 GPU）
            image = image.pip_install(
                "torch", index_url="https://download.pytorch.org/whl/cpu"
            # ★ 10-21 钉版本：线性 / 随机森林在沙箱里训练、joblib 落盘，本机加载。
            #   sklearn 跨版本 unpickle 会告警甚至报错（树模型内部结构会变），必须和本机 / 打包环境一致。
            ).pip_install("scikit-learn==1.5.2", "joblib==1.5.3")

        # Daytona 建沙箱是联网操作，实测会遇到瞬时断连（RemoteDisconnected /
        # Connection aborted）。一次失败就抛异常会让整个子图挂掉，故加重试+指数退避。
        # 每次重试前清掉可能半成功的沙箱句柄，避免单槽位泄漏（旧句柄被覆盖后无法 delete）。
        # 各步超时（见 _call_with_timeout 的说明）。这里读而不是模块级常量：
        # .env 在 import 之后才被加载的场景也能生效。
        t_create = _env_int("SANDBOX_CREATE_TIMEOUT", 180)
        t_start = _env_int("SANDBOX_START_TIMEOUT", 180)
        t_init = _env_int("SANDBOX_INIT_TIMEOUT", 180)

        last_err = None
        for attempt in range(1, _CREATE_MAX_RETRY + 1):
            self._cleanup_stale()  # 建新沙箱前先清掉残留（上次中断/半成功遗留）
            try:
                self._sandbox = _call_with_timeout(lambda: self._get_client().create(
                    CreateSandboxFromImageParams(
                        ephemeral=True,
                        # 空闲自动停 + 停止后自动删（可 .env 调，见 ann_agents/config.py 同名 key）。
                        # auto_stop_interval：计【无活动时长】，跑代码就重置，长训练不误停。
                        # ★ 2026-08-04 从 10 → 30min。10min 在含 interrupt 的流程里不够：
                        #   script/mining/predict 都会停下来等用户确认，用户去开个会回来
                        #   沙箱已被 Daytona 停掉并删除（auto_delete=0），后续 run_code 报
                        #   "server rejected WebSocket connection: HTTP 404" ——
                        #   即"连的那个沙箱已经不存在了"。这个报错看不出是超时导致的，
                        #   script 侧会把它判成环境故障然后硬终止，用户白等一场。
                        # auto_delete_interval=0：停止即删，兜底孤儿沙箱（用户中断后关页面永不
                        #   resume 时也被 Daytona 云端清，不依赖本进程/前端/resume）。
                        auto_stop_interval=_env_int("SANDBOX_AUTO_STOP_INTERVAL", 30),
                        auto_delete_interval=_env_int("SANDBOX_AUTO_DELETE_INTERVAL", 0),
                        language="python",
                        image=image,
                        labels={"thread_id": thread_id},
                    )
                ), t_create, "创建沙箱")
                _call_with_timeout(self._sandbox.wait_for_sandbox_start,
                                   t_start, "等待沙箱启动")
                # 安装中文字体
                _call_with_timeout(lambda: self._sandbox.code_interpreter.run_code(
                    "import subprocess; subprocess.run(['apt-get','update','-qq'], capture_output=True);"
                    "subprocess.run(['apt-get','install','-y','-qq','fonts-wqy-zenhei'], capture_output=True);"
                    "subprocess.run(['fc-cache','-fv'], capture_output=True);"
                    "print('fonts installed')"
                ), t_init, "安装中文字体")
                # 初始化 matplotlib + 创建图表目录
                _call_with_timeout(
                    lambda: self._sandbox.code_interpreter.run_code(_MATPLOTLIB_INIT),
                    t_init, "初始化 matplotlib")
                logger.info(f"沙箱已创建: {self._sandbox.id}（第 {attempt} 次尝试）")
                # 新沙箱必然没有任何服务在跑，重置 Streamlit 启动标记
                # （见 __init__ 里的长注释——这是修复"截图老是失败"的关键一步）
                self._streamlit_started = False
                return self._sandbox.id
            except (Exception, TimeoutError) as e:  # noqa: BLE001
                last_err = e
                logger.warning(f"创建沙箱失败（第 {attempt}/{_CREATE_MAX_RETRY} 次）: {e}")
                if attempt < _CREATE_MAX_RETRY:
                    time.sleep(_CREATE_BACKOFF_BASE * (2 ** (attempt - 1)))  # 2s,4s,8s...

        # 重试用尽仍失败：清残留后抛出，交由上层（_drive_subgraph）转 error 事件
        self._cleanup_stale()
        raise RuntimeError(f"创建沙箱重试 {_CREATE_MAX_RETRY} 次仍失败: {last_err}")

    def _cleanup_stale(self):
        """建新沙箱前清掉残留句柄，防单槽位被覆盖导致的沙箱泄漏。静默失败。"""
        if self._sandbox is not None:
            try:
                self._sandbox.delete()
                logger.info("清理残留沙箱（建新沙箱前）")
            except Exception:  # noqa: BLE001
                pass
            self._sandbox = None

    def upload_file(self, local_path: str, remote_path: str):
        """通过 code_interpreter 将本地文件上传到沙箱"""
        with open(local_path, "rb") as f:
            content_b64 = base64.b64encode(f.read()).decode()
        # 在沙箱内解码并写入文件
        upload_code = (
            "import base64, os\n"
            f"os.makedirs(os.path.dirname('{remote_path}'), exist_ok=True)\n"
            f"data = base64.b64decode('{content_b64}')\n"
            f"with open('{remote_path}', 'wb') as f:\n"
            f"    f.write(data)\n"
            f"print(f'uploaded {{len(data)}} bytes to {remote_path}')"
        )
        # ★ 2026-09-08 铁律16排查（B12 同一坏模式）：原来裸调 SDK，
        #   既无超时（卡住=永久挂起，比截图失败更隐蔽——用户会看到
        #   "数据感知"阶段直接无响应）也不检查是否失败
        #   （`result.stdout.strip()` 在失败时可能是 None，直接崩）。
        result = self.run_code(upload_code, timeout=60)
        if not result.success:
            raise RuntimeError(f"文件上传失败: {result.stderr[:300]}")
        logger.info(f"文件上传: {result.stdout.strip()}")

    def download_file(self, remote_path: str, timeout: int = 300) -> bytes | None:
        """用 SDK 文件接口（HTTP 直传）取回沙箱文件；文件不存在返回 None，其余失败抛异常。

        ★ 10-22 真机：大文件不能走"沙箱里 print base64 → 读 stdout"。随机森林回归的 model.joblib
          有几十 MB，stdout 中转 120s 超时；超时后 code_interpreter 一直卡着，后面所有 run_code
          都拿到空输出（依赖检查误判"缺 torch"、取回全空、连环触发 skill 修复）。
          文件接口不经过 code_interpreter，不会把解释器卡死。
        """
        def _dl():
            return self.sandbox.fs.download_file(remote_path, timeout)
        try:
            return _call_with_timeout(_dl, timeout + 10, f"下载 {remote_path}")
        except TimeoutError:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if "not found" in msg or "no such file" in msg or "404" in msg:
                return None
            raise

    def run_code(self, code: str, timeout: int = 60, truncate_stdout: bool = True) -> CodeResult:
        """在沙箱中执行 Python 代码（带超时保护）

        Args:
            truncate_stdout: 是否截断 stdout 到 8000 字符。取回文件(base64)时
                设 False，否则截断标记含中文会让 b64decode 报 "only ASCII"。
        """
        import threading

        result_holder = [None]
        error_holder = [None]

        def _run():
            try:
                result_holder[0] = self.sandbox.code_interpreter.run_code(code)
            except Exception as e:
                error_holder[0] = e

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        thread.join(timeout=timeout)

        if thread.is_alive():
            logger.warning(f"代码执行超时 ({timeout}s)，强制终止")
            return CodeResult(stdout="", stderr=f"执行超时（{timeout}秒），可能存在死循环", success=False)

        if error_holder[0] is not None:
            return CodeResult(stdout="", stderr=str(error_holder[0]), success=False)

        result = result_holder[0]
        try:
            stdout = result.stdout or ""
            stderr = getattr(result, "stderr", "") or ""
            # 新版 Daytona SDK：运行时异常（NameError/ValueError/RuntimeError 等）
            # 不进 stderr，而是放在独立的 error 字段（ExecutionError，含 traceback）。
            # 必须把它并入 stderr 并据此判失败，否则脚本崩了也会被当成功、stdout 为空
            # 却查不到原因（表现为“训练完成但无产出”）。
            err = getattr(result, "error", None)
            if err is not None:
                tb = getattr(err, "traceback", "") or ""
                name = getattr(err, "name", "") or ""
                value = getattr(err, "value", "") or ""
                detail = tb or f"{name}: {value}".strip(": ")
                stderr = (stderr + "\n" + detail).strip() if stderr else detail
            success = not stderr
            if truncate_stdout and len(stdout) > 8000:
                stdout = stdout[:8000] + "\n... [输出已截断]"
            return CodeResult(stdout=stdout, stderr=stderr, success=success)
        except Exception as e:
            return CodeResult(stdout="", stderr=str(e), success=False)

    def list_charts(self) -> list[str]:
        """列出沙箱中生成的图表文件"""
        code = (
            "import os\n"
            f"d = '{SANDBOX_CHART_DIR}'\n"
            "files = [f for f in os.listdir(d) if f.endswith(('.png','.jpg','.svg'))] if os.path.isdir(d) else []\n"
            "print('\\n'.join(files))"
        )
        # ★ 2026-09-08 铁律16排查：同一坏模式（裸调 SDK、无超时、
        #   异常内容丢失）不止 take_screenshot 一处，这里也一样，见 B12。
        result = self.run_code(code, timeout=30)
        stdout = (result.stdout or "").strip()
        return [f for f in stdout.split("\n") if f] if stdout else []

    def download_chart(self, filename: str) -> bytes:
        """从沙箱下载单个图表文件（base64 中转）"""
        code = (
            "import base64\n"
            f"with open('{SANDBOX_CHART_DIR}/{filename}', 'rb') as f:\n"
            "    print(base64.b64encode(f.read()).decode())"
        )
        # truncate_stdout=False：内容是 base64，截断会让 b64decode 报错（同 B12）
        result = self.run_code(code, timeout=30, truncate_stdout=False)
        return base64.b64decode(result.stdout.strip())

    def download_all_charts(self, local_dir: str) -> list[str]:
        """下载所有图表到本地目录，返回本地路径列表"""
        os.makedirs(local_dir, exist_ok=True)
        chart_files = self.list_charts()
        local_paths = []
        for fname in chart_files:
            try:
                data = self.download_chart(fname)
                local_path = os.path.join(local_dir, fname)
                with open(local_path, "wb") as f:
                    f.write(data)
                local_paths.append(local_path)
                logger.info(f"图表已下载: {fname}")
            except Exception as e:
                logger.warning(f"下载图表失败 {fname}: {e}")
        return local_paths

    def cleanup(self):
        """清理沙箱"""
        if self._sandbox:
            self.stop_streamlit()
            try:
                self._sandbox.delete()
                logger.info("沙箱已清理")
            except Exception as e:
                logger.warning(f"沙箱清理失败: {e}")
            self._sandbox = None

    # ==================== Streamlit 相关 ====================

    def write_streamlit_app(self, streamlit_code: dict,
                            analysis_plan: list[str] | None = None) -> None:
        """将各阶段 Streamlit 代码片段组装为 app.py 并写入沙箱"""
        # 与 local_dashboard 共用组装逻辑：data_cleaning/dashboard_layout 整宽置顶，
        # viz_* 段包进 st.columns(2) 两列网格（源头解决"一行一图导致截图截不全"）
        from .local_dashboard import _KPI_CSS, _assemble_sections
        body = _assemble_sections(streamlit_code, analysis_plan)

        # _KPI_CSS 两边都要加：截图评审看的必须和交付给用户的是同一个样子
        app_code = (
            "import streamlit as st\n"
            "import plotly.express as px\n"
            "import plotly.graph_objects as go\n"
            "import pandas as pd\n"
            "import os\n\n"
            "st.set_page_config(page_title='数据分析仪表盘', layout='wide')\n\n"
            + _KPI_CSS +
            "# 加载数据\n"
            f"DATA_PATH = '{SANDBOX_DATA_DIR}/input.xlsx'\n"
            "if os.path.exists(DATA_PATH):\n"
            "    df = pd.read_excel(DATA_PATH, engine='openpyxl')\n"
            "else:\n"
            "    st.error('数据文件未找到')\n"
            "    st.stop()\n\n"
            + body
        )

        # base64 编码安全传输
        app_b64 = base64.b64encode(app_code.encode("utf-8")).decode()
        write_code = (
            "import base64, os\n"
            f"os.makedirs('{SANDBOX_APP_DIR}', exist_ok=True)\n"
            f"code = base64.b64decode('{app_b64}').decode('utf-8')\n"
            f"with open('{SANDBOX_APP_DIR}/app.py', 'w', encoding='utf-8') as f:\n"
            "    f.write(code)\n"
            "print('app.py written')"
        )
        # 同 B12：走统一封装，避免卡死无超时、失败原因丢失
        result = self.run_code(write_code, timeout=30)
        if not result.success:
            raise RuntimeError(f"Streamlit app 写入失败: {result.stderr[:300]}")
        logger.info(f"Streamlit app 写入: {result.stdout.strip()}")

    def start_streamlit(self) -> str:
        """后台启动 Streamlit 服务，返回预览 URL"""
        # 用 nohup 后台启动，避免阻塞
        start_code = (
            "import subprocess, time\n"
            f"proc = subprocess.Popen(\n"
            f"    ['streamlit', 'run', '{SANDBOX_APP_DIR}/app.py',\n"
            f"     '--server.port={STREAMLIT_PORT}',\n"
            f"     '--server.headless=true',\n"
            f"     '--server.address=0.0.0.0',\n"
            f"     '--browser.gatherUsageStats=false'],\n"
            f"    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL\n"
            f")\n"
            f"time.sleep(5)\n"
            f"print(f'streamlit started pid={{proc.pid}}')"
        )
        # 同 B12：走统一封装（沙箱端已 sleep(5)，这里的超时只是安全网）
        result = self.run_code(start_code, timeout=30)
        logger.info(f"Streamlit 启动: {result.stdout.strip()}")
        self._streamlit_started = True

    def ensure_streamlit_started(self) -> None:
        """确保当前沙箱里的 Streamlit 服务已启动（幂等，调用方不用自己维护状态）。

        ★★ 这个方法存在的理由：把"要不要启动"的判断收进本类、跟着
        `self._streamlit_started` 走（该状态在 `create_sandbox()` 建新沙箱时
        重置），调用方不用再自己维护一个进程级的闭包变量——那正是"截图老是
        失败"这个 bug 的根源：闭包变量跨全部真机请求共享，Streamlit 服务
        却是跟沙箱绑定的，第二轮请求开始永远认为"已经启动过了"，实际新沙箱
        里什么都没有。见 __init__ 里的详细注释。
        """
        if self._streamlit_started:
            time.sleep(6)  # 已启动过，只是等前一次写入的新代码生效
            return
        self.start_streamlit()

        # 获取预览链接
        try:
            preview = self.sandbox.get_preview_link(STREAMLIT_PORT)
            url = preview.url if hasattr(preview, 'url') else str(preview)
            logger.info(f"Streamlit 预览 URL: {url}")
            return url
        except Exception as e:
            logger.warning(f"获取预览链接失败: {e}")
            return f"http://localhost:{STREAMLIT_PORT}"

    def stop_streamlit(self) -> None:
        """停止 Streamlit 后台服务"""
        try:
            # 同 B12：走统一封装（这里已有 try/except 兜底，风险本来就低，
            # 改掉是为了一致性——鉴于 B12 的教训是"同一坏模式不止一处"，
            # 排查时索性把这个类里全部裸调用点都过一遍，见铁律16）
            self.run_code(
                "import subprocess\n"
                "subprocess.run(['pkill', '-f', 'streamlit'], capture_output=True)\n"
                "print('streamlit stopped')",
                timeout=15,
            )
            logger.info("Streamlit 已停止")
        except Exception as e:
            logger.warning(f"停止 Streamlit 失败: {e}")

    # ==================== Playwright 截图 ====================

    def take_screenshot(self, url: str, output_path: str,
                        wait_seconds: int = 5, full_page: bool = True,
                        expected_charts: int = 0) -> tuple[bytes, str]:
        """使用 Playwright 对指定 URL 截图，返回 (PNG bytes, page_error_text)。

        Args:
            expected_charts: 期望至少出现的 plotly 图表数；> 0 时会等 plotly canvas 渲染齐
            page_error_text: 页面上检测到的 Streamlit 异常文本（无则为空字符串）
        """
        screenshot_code = (
            "import asyncio\n"
            "from playwright.async_api import async_playwright\n"
            "import os, base64, json\n\n"
            "async def _screenshot():\n"
            "    async with async_playwright() as p:\n"
            "        browser = await p.chromium.launch(headless=True)\n"
            "        page = await browser.new_page(viewport={'width': 1920, 'height': 1080})\n"
            f"        await page.goto('{url}', wait_until='networkidle', timeout=30000)\n"
            # 等待 streamlit 加载完成 + plotly 图表渲染
            f"        await asyncio.sleep({wait_seconds})\n"
            # 显式等 plotly 容器出现（最多 15s，超时则跳过）
            f"        if {expected_charts} > 0:\n"
            "            try:\n"
            f"                await page.wait_for_function(\n"
            f"                    'document.querySelectorAll(\\'.js-plotly-plot\\').length >= {expected_charts}',\n"
            f"                    timeout=15000\n"
            "                )\n"
            "            except Exception as e:\n"
            "                print(f'WARN: plotly wait timeout: {e}', flush=True)\n"
            # 额外缓冲 — 让 plotly 完成内部 transition
            "            await asyncio.sleep(2)\n"
            # ---- 关键修复：Streamlit 内容在固定高度的内部滚动容器里，
            # document body 只有一个视口高，full_page 只能截到首屏（第一个图）。
            # 量内容真实高度，把视口撑高，让所有图进可见区后再 full_page 截图。----
            "        try:\n"
            "            content_h = await page.evaluate("
            "\"() => {"
            " const el = document.querySelector('[data-testid=\\\"stMainBlockContainer\\\"]')"
            "          || document.querySelector('section.main')"
            "          || document.querySelector('[data-testid=\\\"stMain\\\"]');"
            " const h = el ? el.scrollHeight : document.body.scrollHeight;"
            " return Math.min(h + 200, 20000); }\")\n"
            "            if content_h and content_h > 1080:\n"
            "                await page.set_viewport_size({'width': 1920, 'height': int(content_h)})\n"
            "                await asyncio.sleep(2)\n"
            "        except Exception as e:\n"
            "            print(f'WARN: viewport resize failed: {e}', flush=True)\n"
            # ---- ★★ 可见性核对（2026-09-14，真机 32519bc8）----
            # 数两个数：DOM 里有几张图 vs **用户真能看见**几张图。
            # 背景：Streamlit 的 st.tabs 把非当前面板留在 DOM 里、只用 CSS 隐藏，
            # 而上面那段"撑高视口 + full_page"会把隐藏面板一起截进来。
            # 后果：截图里 6 张图全在，多模态评审据此打 9 分，
            # 而用户打开只看到当前 tab 的 4 张 —— **评审对象 ≠ 交付对象**。
            # ⇒ 这里不猜是哪个控件藏了图（tabs/expander/任何 CSS 隐藏都算），
            #   只做一件确定性的事：数出可见数与总数，不一致就报给上层。
            #   判据用 offsetParent+尺寸+visibility/opacity，而不是"有没有 tabs"——
            #   按控件名列黑名单会漏掉下一种藏法。
            "        vis = {}\n"
            "        try:\n"
            "            vis = await page.evaluate("
            "\"() => {"
            " const all = Array.from(document.querySelectorAll('.js-plotly-plot'));"
            " const visible = all.filter(el => {"
            "   if (!el.offsetParent && getComputedStyle(el).position !== 'fixed') return false;"
            "   const r = el.getBoundingClientRect();"
            "   if (r.width < 2 || r.height < 2) return false;"
            "   let n = el;"
            "   while (n && n !== document.body) {"
            "     const s = getComputedStyle(n);"
            "     if (s.display === 'none' || s.visibility === 'hidden'"
            "         || parseFloat(s.opacity || '1') < 0.05) return false;"
            "     n = n.parentElement;"
            "   }"
            "   return true; });"
            " return {total: all.length, visible: visible.length}; }\")\n"
            "        except Exception as e:\n"
            "            print(f'WARN: visibility probe failed: {e}', flush=True)\n"
            # 抓页面上的 Streamlit 异常文本（如有）
            "        err_text = ''\n"
            "        try:\n"
            "            err_elems = await page.locator('[data-testid=\"stException\"], [data-testid=\"stAlert\"]').all()\n"
            "            for el in err_elems:\n"
            "                t = await el.inner_text()\n"
            "                if t and ('Error' in t or 'error' in t or 'Exception' in t or 'Traceback' in t):\n"
            "                    err_text += t + '\\n'\n"
            "        except Exception:\n"
            "            pass\n"
            f"        os.makedirs(os.path.dirname('{output_path}'), exist_ok=True)\n"
            f"        await page.screenshot(path='{output_path}', full_page={full_page})\n"
            "        await browser.close()\n"
            f"        with open('{output_path}', 'rb') as f:\n"
            "            png_b64 = base64.b64encode(f.read()).decode()\n"
            # 用 sentinel 把 png 和 err 分开传出来
            "        print('__SCREENSHOT_RESULT__' + json.dumps("
            "{'png': png_b64, 'err': err_text[:1000],"
            " 'charts_total': vis.get('total', 0) if isinstance(vis, dict) else 0,"
            " 'charts_visible': vis.get('visible', 0) if isinstance(vis, dict) else 0}))\n\n"
            "asyncio.run(_screenshot())"
        )
        # ★★ 2026-09-08 真机 f9fafffe 修：这里原来直接调裸 SDK 的
        #   `code_interpreter.run_code(...)`，绕开了本类自己的 `run_code()`
        #   （232 行）——那个方法专门做了两件事这里全没有：
        #   ① 60 秒超时保护（线程+join），裸调用挂住就是**无限等**；
        #   ② 把新版 Daytona SDK 的 `result.error`（运行时异常走独立字段，
        #      不进 stderr）并进 stderr。少了②的后果就是这次的现象：
        #      Playwright 脚本内部真崩了，但 `result.stdout`/`result.stderr`
        #      两个都空，异常内容全部丢失——外层看到的只有
        #      "截图失败，无输出。stderr:"，**连排查线索都没留下**。
        #   而且这个空字符串完全不含 `is_transient_api_error` 认得的任何
        #   关键词/异常类型，于是被判"非瞬时"、一次重试都没走，直接放弃——
        #   六项验收信号里"截图连续失败时用户看不出是外部故障"（B-新5）
        #   在这里又找到一个新的漏判入口，根因是**调用点绕过了统一封装**，
        #   不是判据本身又漏了什么关键词。
        #   改法：换成 `self.run_code(...)`，超时给够（截图+页面渲染比一般
        #   代码执行慢，60s 用类默认值）。
        result = self.run_code(screenshot_code, timeout=60, truncate_stdout=False)
        stderr = result.stderr or ""
        if stderr:
            logger.warning(f"截图可能有问题: {stderr[:200]}")
        stdout = (result.stdout or "").strip()
        if not stdout:
            raise RuntimeError(f"截图失败，无输出。stderr: {stderr[:300]}")

        # 解析 sentinel 之后的 JSON
        import json as _json
        sentinel = "__SCREENSHOT_RESULT__"
        idx = stdout.rfind(sentinel)
        if idx < 0:
            # 兼容旧返回（仅 base64）
            return base64.b64decode(stdout), ""
        try:
            payload = _json.loads(stdout[idx + len(sentinel):].strip())
            png_bytes = base64.b64decode(payload["png"])
            err_text = payload.get("err", "")
            # ★ 可见性统计走**独立属性**而不是塞进 err_text（2026-09-14）：
            #   err_text 的语义是"页面上的 Streamlit 异常"，上层会原样贴到
            #   check_errors 里当"代码报错"处理。把"图被藏起来了"混进去，
            #   会让一个布局问题被当成运行期错误去重试代码 —— 修错方向。
            #   也不改本方法的返回元数（call site 与 verify 里的假管理器都在
            #   解 2 元组，动 arity 会连带改一片；上层用 getattr 读，缺了也不炸）。
            self.last_shot_stats = {
                "charts_total": int(payload.get("charts_total", 0) or 0),
                "charts_visible": int(payload.get("charts_visible", 0) or 0),
            }
            return png_bytes, err_text
        except Exception as e:
            logger.warning(f"截图结果解析失败: {e}")
            return base64.b64decode(stdout[idx + len(sentinel):].strip()), ""

    def take_streamlit_screenshot(self, stage: str = "full",
                                  expected_charts: int = 0) -> tuple[bytes, str]:
        """对当前运行的 Streamlit 应用截图，返回 (PNG bytes, page_error_text)。

        ★ 截图的可见性统计另放在 `self.last_shot_stats`
          （{"charts_total", "charts_visible"}），见 take_screenshot 里的说明。
        """
        url = f"http://localhost:{STREAMLIT_PORT}"
        output_path = f"{SANDBOX_SCREENSHOT_DIR}/{stage}.png"
        return self.take_screenshot(url, output_path, expected_charts=expected_charts)

    def take_chart_poster(self, stage: str, width: int = 960, height: int = 720,
                          wait_seconds: int = 5) -> tuple[bytes, str]:
        """截**单张图表元素**当海报，返回 (PNG bytes, page_error_text)。

        与 `take_streamlit_screenshot` 的区别，以及为什么必须单开一个方法：
          那个方法是给**整页仪表盘**用的 —— 1920×1080 视口 + 撑高视口 + full_page。
          海报要的是**一张图铺满 4:3 画幅**（工坊卡用 object-fit: cover 当卡底）。
          2026-09-21 真机拿那个方法拍出来的 viz_correlation / viz_grouped_bar
          就是 1920×1080，比例不对、页头和空白被 cover 裁得更难看 ——
          正是 9.20 文档里自己列的"打回标准"。
          ⚠ 不能改 take_screenshot 的默认视口：分析侧整页截图依赖 1920 宽
            （两列网格按它排版，改窄会让评审看到与交付不一致的排版）。

        做法：`element.screenshot()` 只截 `.js-plotly-plot` 这一个元素，
        不走 full_page；视口按 4:3 设定，让 plotly 在这个画幅里自适应排版。
        """
        url = f"http://localhost:{STREAMLIT_PORT}"
        output_path = f"{SANDBOX_SCREENSHOT_DIR}/{stage}.png"
        code = (
            "import asyncio, os, base64, json\n"
            "from playwright.async_api import async_playwright\n\n"
            "async def _shot():\n"
            "    async with async_playwright() as p:\n"
            "        browser = await p.chromium.launch(headless=True)\n"
            f"        page = await browser.new_page(viewport={{'width': {width}, 'height': {height}}})\n"
            f"        await page.goto('{url}', wait_until='networkidle', timeout=30000)\n"
            f"        await asyncio.sleep({wait_seconds})\n"
            "        err_text = ''\n"
            "        try:\n"
            "            for el in await page.locator('[data-testid=\"stException\"],"
            " [data-testid=\"stAlert\"]').all():\n"
            "                t = await el.inner_text()\n"
            "                if t and ('Error' in t or 'error' in t or 'Exception' in t"
            " or 'Traceback' in t):\n"
            "                    err_text += t + '\\n'\n"
            "        except Exception:\n"
            "            pass\n"
            # 等这张图渲染出来；等不到就退回整页截（至少有东西看，err 里会说明）
            "        target = None\n"
            "        try:\n"
            "            await page.wait_for_function("
            "'document.querySelectorAll(\\'.js-plotly-plot\\').length >= 1',"
            " timeout=15000)\n"
            "            await asyncio.sleep(2)\n"
            "            target = page.locator('.js-plotly-plot').first\n"
            "        except Exception as e:\n"
            "            print(f'WARN: plotly not found: {e}', flush=True)\n"
            f"        os.makedirs(os.path.dirname('{output_path}'), exist_ok=True)\n"
            "        n_charts = 0\n"
            "        try:\n"
            "            n_charts = await page.evaluate("
            "\"() => document.querySelectorAll('.js-plotly-plot').length\")\n"
            "        except Exception:\n"
            "            pass\n"
            "        if target is not None:\n"
            f"            await target.screenshot(path='{output_path}')\n"
            "        else:\n"
            f"            await page.screenshot(path='{output_path}', full_page=False)\n"
            "        await browser.close()\n"
            f"        with open('{output_path}', 'rb') as f:\n"
            "            png_b64 = base64.b64encode(f.read()).decode()\n"
            "        print('__SCREENSHOT_RESULT__' + json.dumps("
            "{'png': png_b64, 'err': err_text[:1000],"
            " 'charts_total': n_charts, 'charts_visible': n_charts if target is not None else 0}))\n\n"
            "asyncio.run(_shot())\n"
        )
        import json as _json

        result = self.run_code(code, timeout=120, truncate_stdout=False)
        if not result.success:
            raise RuntimeError(f"海报截图失败: {result.stderr[:300]}")
        stdout = result.stdout or ""
        sentinel = "__SCREENSHOT_RESULT__"
        idx = stdout.find(sentinel)
        if idx < 0:
            raise RuntimeError(f"海报截图没有返回结果: {stdout[-300:]}")
        payload = _json.loads(stdout[idx + len(sentinel):].strip())
        self.last_shot_stats = {
            "charts_total": int(payload.get("charts_total", 0) or 0),
            "charts_visible": int(payload.get("charts_visible", 0) or 0),
        }
        return base64.b64decode(payload["png"]), payload.get("err", "")

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using ExcelDna.Integration.CustomUI;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ExcelAddin
{
    /// <summary>
    /// 任务窗格宿主：仅做壳 —— 用 WebView2 加载前端 dist（经本机 HttpListener 发布为
    /// http://127.0.0.1:{port}/，而不是 file://，避免部分资源在 WebView2 下的加载限制）。
    /// 当前阶段不注入 Bridge，前端完全通过 HTTP fetch 直连分析后端（127.0.0.1:38471）。
    /// </summary>
    [ComVisible(true)]
    public class WebViewTaskPane : UserControl
    {
        internal CustomTaskPane TaskPane { get; private set; }

        private IntPtr _excelWindow;
        private WebView2 _webView;
        private Label _statusLabel;
        private static HttpListener _server;
        private const int ServerPort = 33448;
        /// <summary>分析后端端口。产物下载都从这里来，导航兜底必须放行（见 NavigationStarting）。</summary>
        // streamlit 仪表盘端口区间，与后端 _find_free_port(start=8510, end=8600) 保持一致
        private const int DashboardPortMin = 8510;
        private const int DashboardPortMax = 8600;
        private const int LoadTimeoutMs = 15000;
        private bool _pageReady;
        private string _pendingView;

        public WebViewTaskPane()
        {
            InitializeComponent();
        }

        internal void AttachTaskPane(CustomTaskPane pane, IntPtr excelWindow)
        {
            TaskPane = pane;
            _excelWindow = excelWindow;
        }

        internal void SetTaskPaneSizeRatio(double ratio)
        {
            if (TaskPane == null) return;
            if (!(ratio > 0 && ratio <= 1)) ratio = 0.5;
            // 功能区宿主的 Application.Width 以点计。以窗格所属 Excel 窗口的实际客户区为基准。
            if (!GetClientRect(_excelWindow, out var bounds)) return;
            var width = bounds.Right - bounds.Left;
            if (width <= 0) return;
            try { TaskPane.Width = (int)Math.Round(width * ratio); }
            catch (COMException ex) { Debug.WriteLine("设置任务窗格宽度失败：" + ex.Message); }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ClientRect
        {
            public int Left;
            public int Top;
            public int Right;
            public int Bottom;
        }

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GetClientRect(IntPtr window, out ClientRect bounds);

        /// <summary>由 Ribbon 调用，跳转前端到指定视图。若页面未就绪则暂存，加载完成后执行。</summary>
        public void TriggerView(string viewId)
        {
            if (string.IsNullOrEmpty(viewId)) return;
            try
            {
                if (_pageReady && _webView?.CoreWebView2 != null)
                {
                    var escaped = viewId.Replace("\\", "\\\\").Replace("'", "\\'");
                    var js = $@"(function(v){{var t=0;function r(){{if(typeof window.__triggerView==='function'){{window.__triggerView(v);return}}t++;if(t<80)setTimeout(r,100)}}r()}})('{escaped}');";
                    _webView.CoreWebView2.ExecuteScriptAsync(js);
                }
                else
                {
                    _pendingView = viewId;
                }
            }
            catch (Exception ex)
            {
                System.Diagnostics.Debug.WriteLine("TriggerView failed: " + ex.Message);
            }
        }

        /// <summary>
        /// 面板重新打开时调用：若页面已被导航到别处（不在本机前端服务上），拉回前端。
        /// 关闭面板只是隐藏、WebView 不销毁，被顶掉的页面会一直留着，不自愈。
        /// </summary>
        public void EnsureAppLoaded()
        {
            try
            {
                var core = _webView?.CoreWebView2;
                if (core == null || !_pageReady) return;
                if (IsLocalOrigin(core.Source ?? string.Empty, ServerPort)) return;
                // 置回未就绪：紧接着的 TriggerView 会暂存视图，等 NavigationCompleted 再执行，
                // 否则脚本会注入到正在卸载的旧页面里丢掉
                _pageReady = false;
                core.Navigate($"http://127.0.0.1:{ServerPort}/index.html");
            }
            catch (Exception ex)
            {
                System.Diagnostics.Debug.WriteLine("EnsureAppLoaded failed: " + ex.Message);
            }
        }

        private static string FindWebContentPath()
        {
            var asmDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location) ?? "";
            var baseDir = AppDomain.CurrentDomain.BaseDirectory ?? "";
            var candidates = new[]
            {
                Path.Combine(asmDir, "WebContent"),
                Path.Combine(baseDir, "WebContent"),
                Path.Combine(Directory.GetCurrentDirectory(), "WebContent"),
            };
            foreach (var dir in candidates)
            {
                var full = Path.GetFullPath(dir);
                if (File.Exists(Path.Combine(full, "index.html")))
                    return full;
            }
            return null;
        }

        private static void StartHttpServer(string webRoot)
        {
            if (_server != null) return;
            _server = new HttpListener();
            _server.Prefixes.Add($"http://127.0.0.1:{ServerPort}/");
            _server.Prefixes.Add($"http://localhost:{ServerPort}/");
            _server.Start();

            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    while (_server != null && _server.IsListening)
                    {
                        var ctx = _server.GetContext();
                        try
                        {
                            var pathRaw = ctx.Request.Url?.LocalPath?.TrimStart('/') ?? "index.html";
                            if (string.IsNullOrEmpty(pathRaw)) pathRaw = "index.html";
                            if (string.Equals(pathRaw, "favicon.ico", StringComparison.OrdinalIgnoreCase))
                            {
                                ctx.Response.StatusCode = 204;
                                ctx.Response.Close();
                                continue;
                            }

                            var relPath = pathRaw.Replace("/", Path.DirectorySeparatorChar.ToString());
                            var webRootFull = Path.GetFullPath(webRoot);
                            var filePath = Path.GetFullPath(Path.Combine(webRootFull, relPath));

                            if (File.Exists(filePath) && filePath.StartsWith(webRootFull, StringComparison.OrdinalIgnoreCase))
                            {
                                var ext = Path.GetExtension(filePath).ToLowerInvariant();
                                ctx.Response.ContentType = ext switch
                                {
                                    ".html" => "text/html",
                                    ".js" => "application/javascript",
                                    ".css" => "text/css",
                                    ".json" => "application/json",
                                    ".png" => "image/png",
                                    ".svg" => "image/svg+xml",
                                    ".ico" => "image/x-icon",
                                    _ => "application/octet-stream",
                                };
                                // 所有静态资源都禁用缓存：WebView2 会把旧的 css/js 强缓存在
                                // userDataFolder，导致重新 build 后前端改动不生效（表现为"编译了但界面没变"）。
                                ctx.Response.AddHeader("Cache-Control", "no-store, no-cache, must-revalidate");
                                var bytes = File.ReadAllBytes(filePath);
                                ctx.Response.OutputStream.Write(bytes, 0, bytes.Length);
                            }
                            else
                            {
                                ctx.Response.StatusCode = 404;
                            }
                        }
                        catch { /* 单个请求失败不影响服务继续 */ }
                        finally
                        {
                            ctx.Response.Close();
                        }
                    }
                }
                catch (HttpListenerException) { }
                catch (ObjectDisposedException) { }
            });
        }

        private void InitializeComponent()
        {
            BackColor = Color.White;
            MinimumSize = new Size(280, 300);

            _statusLabel = new Label
            {
                Dock = DockStyle.Fill,
                TextAlign = ContentAlignment.MiddleCenter,
                Font = new Font("Microsoft YaHei UI", 9.5f),
                ForeColor = Color.FromArgb(100, 116, 139),
                Text = "正在载入…",
            };

            _webView = new WebView2 { Dock = DockStyle.Fill, Visible = false };
            Controls.Add(_webView);
            Controls.Add(_statusLabel);

            _ = InitializeAsync();
        }

        private async Task InitializeAsync()
        {
            try
            {
                var userDataFolder = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "AnalysisAgentAddin", "WebView2");
                Directory.CreateDirectory(userDataFolder);

                var env = await CoreWebView2Environment.CreateAsync(null, userDataFolder, null);
                await _webView.EnsureCoreWebView2Async(env);
                var core = _webView.CoreWebView2;

                var webContentPath = FindWebContentPath();
                if (webContentPath == null)
                {
                    ShowError("未找到 WebContent（前端产物）。请先在 frontend/ 执行 npm run build，再重新编译插件。");
                    return;
                }

                try
                {
                    StartHttpServer(webContentPath);
                }
                catch (HttpListenerException hex)
                {
                    ShowError($"本地服务启动失败（端口 {ServerPort} 可能被占用）：{hex.Message}");
                    return;
                }

                // ── 不让任何东西弹出系统浏览器 ──────────────────────────
                // 默认行为下，前端的 target="_blank" 链接和下载都会被 WebView2 甩给
                // 系统浏览器（用户看到的现象："点下载没反应，却弹出了浏览器"）。
                // 两个处理器把这两条路都收回插件内部。

                // 下载：自己决定存哪，并把进度/结果用 postMessage 告诉前端渲染提示条
                core.DownloadStarting += (s, e) =>
                {
                    try
                    {
                        // 关掉 WebView2 自带的下载气泡（那个 UI 在窄面板里会挡住内容）
                        e.Handled = true;

                        var op = e.DownloadOperation;
                        // 建议名取自 op（只读），改存哪要写事件参数 e.ResultFilePath（op 上那个不可写）
                        var fileName = SafeFileName(op.ResultFilePath);
                        var target = UniquePath(Path.Combine(EnsureDownloadDir(), fileName));
                        e.ResultFilePath = target;

                        PostToPage(new
                        {
                            type = "download",
                            phase = "start",
                            name = Path.GetFileName(target),
                            path = target,
                        });

                        op.StateChanged += (s2, e2) =>
                        {
                            try
                            {
                                switch (op.State)
                                {
                                    case CoreWebView2DownloadState.Completed:
                                        PostToPage(new
                                        {
                                            type = "download",
                                            phase = "done",
                                            name = Path.GetFileName(op.ResultFilePath),
                                            path = op.ResultFilePath,
                                        });
                                        break;
                                    case CoreWebView2DownloadState.Interrupted:
                                        PostToPage(new
                                        {
                                            type = "download",
                                            phase = "failed",
                                            name = Path.GetFileName(op.ResultFilePath),
                                            path = op.ResultFilePath,
                                            reason = op.InterruptReason.ToString(),
                                        });
                                        break;
                                }
                            }
                            catch { /* 通知失败不影响下载本身 */ }
                        };
                    }
                    catch
                    {
                        // 兜底：接管失败就放它走默认流程，至少文件还能下来
                    }
                };

                // 新窗口请求（target="_blank" / window.open）：一律取消，不弹浏览器。
                // 需要真正外开的场合（如仪表盘）走 PaneControlBridge.OpenExternal 显式调用。
                core.NewWindowRequested += (s, e) =>
                {
                    e.Handled = true;
                    PostToPage(new { type = "blocked_popup", url = e.Uri ?? string.Empty });
                };

                // ── 兜底：不让任何【同页导航】把 SPA 顶掉 ────────────────
                // 上面两个处理器只覆盖新窗口和下载。同页导航（Markdown 里的裸链接、
                // 页面里漏改的 <a href>）两者都不经过：点一下整个前端就被外部页面替换，
                // window.__triggerView 一起消失，用户没有任何返回入口。
                //   现象：打开 streamlit 仪表盘后回不了对话工作区。
                //
                // 策略：只允许导航到本机前端服务（33448）自己的地址；其它 http(s) 一律
                // 取消并改用系统浏览器打开。前端渲染层已经接管了 Markdown 链接，
                // 这里是第二道防线——渲染层将来漏一处，也不会把界面弄死。
                core.NavigationStarting += (s, e) =>
                {
                    try
                    {
                        var uri = e.Uri ?? string.Empty;

                        // 首屏加载和 SPA 内部导航：放行
                        if (IsLocalOrigin(uri, ServerPort)) return;

                        // 本机仪表盘（streamlit，端口动态分配 8510-8600）：现在嵌在插件内的
                        // iframe 里展示，所以它的**框架内导航必须放行**，否则仪表盘一片空白。
                        // 端口不能写死：后端 _find_free_port(8510, 8600) 会随占用情况上移。
                        if (IsLocalDashboard(uri)) return;

                        // ★★ 后端 38471 的整页导航：取消，交给前端用 blob 下载 ★★
                        // 页面(33448)与产物(38471)跨源，Chromium 无视跨源 <a download>，点击变成整页导航：
                        // zip 之类导航后才转下载（以前靠放行这里才能下）；json/png/txt 能直接显示，
                        // 整个 SPA 被那个文件顶掉、没有返回入口（实测：模型文件 .json）。
                        // 现在前端全局接管了 <a download>（services/download.ts，fetch→blob 同源下载，
                        // 照样走下面的 DownloadStarting），正常走不到这里；漏网的导航在这里拦下转交，
                        // 不能直接放行。这个事件只管主框架，仪表盘 iframe 不受影响。
                        if (IsLocalOrigin(uri, BackendHost.Port))
                        {
                            e.Cancel = true;
                            PostToPage(new { type = "download_request", url = uri });
                            return;
                        }

                        // about:/blob:/data: 等内部 scheme 不动（Lightbox、下载都可能用到）
                        if (!uri.StartsWith("http://", StringComparison.OrdinalIgnoreCase) &&
                            !uri.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
                            return;

                        // 走到这里就是要离开插件页面的外部地址（streamlit 仪表盘、检索结果链接…）
                        e.Cancel = true;
                        System.Diagnostics.Process.Start(new ProcessStartInfo(uri) { UseShellExecute = true });
                        PostToPage(new { type = "external_opened", url = uri });
                    }
                    catch
                    {
                        // 兜底逻辑本身不该让插件炸掉；放行总比崩了好
                    }
                };

                core.NavigationCompleted += async (s, e) =>
                {
                    if (!e.IsSuccess)
                    {
                        // ★ 页面已经加载成功后，导航失败一律忽略，绝不动 UI。
                        //
                        // 为什么：<a download> 在 WebView2 里是一次【导航】。DownloadStarting
                        // 里 e.Handled=true 接管下载会让那次导航被中止，于是这里以
                        // IsSuccess=false / WebErrorStatus=ConnectionAborted 触发。
                        // 早先这里无条件 ShowError，而 ShowError 会 _webView.Visible=false
                        // ——结果点一次下载，整个界面被换成一个没有返回入口的错误标签（卡死）。
                        //
                        // 只有【首屏还没加载出来】时的失败才值得报错。
                        if (!_pageReady)
                        {
                            ShowError("加载失败：" + e.WebErrorStatus);
                        }
                        return;
                    }
                    try
                    {
                        core.AddHostObjectToScript("PaneControlBridge", new PaneControlBridge(this));
                        await core.ExecuteScriptAsync(
                            "window.PaneControlBridge = (window.chrome && window.chrome.webview && window.chrome.webview.hostObjects && window.chrome.webview.hostObjects.sync && window.chrome.webview.hostObjects.sync.PaneControlBridge) ? window.chrome.webview.hostObjects.sync.PaneControlBridge : null;");
                    }
                    catch { /* Bridge 注入失败不影响页面展示 */ }

                    _pageReady = true;
                    _statusLabel.Visible = false;
                    _webView.Visible = true;

                    if (!string.IsNullOrEmpty(_pendingView))
                    {
                        var v = _pendingView;
                        _pendingView = null;
                        TriggerView(v);
                    }
                };

                await core.AddScriptToExecuteOnDocumentCreatedAsync($"window.tabulaBackendPort = {BackendHost.Port};");
                core.Navigate($"http://127.0.0.1:{ServerPort}/index.html");

                _ = Task.Run(async () =>
                {
                    await Task.Delay(LoadTimeoutMs);
                    if (_pageReady) return;
                    try
                    {
                        BeginInvoke(new Action(() => ShowError("加载超时，请检查 WebView2 运行时是否已安装。")));
                    }
                    catch { }
                });
            }
            catch (Exception ex)
            {
                ShowError("WebView2 启动失败，请确认已安装 WebView2 运行时。\n" + ex.Message);
            }
        }

        private void ShowError(string message)
        {
            try
            {
                _statusLabel.ForeColor = Color.FromArgb(220, 38, 38);
                _statusLabel.Text = message;
                _statusLabel.Visible = true;
                _webView.Visible = false;
            }
            catch { }
        }

        // ── 下载支持 ────────────────────────────────────────────────

        /// <summary>
        /// 判断 uri 是否指向本机某端口（127.0.0.1 与 localhost 两种写法都算）。
        /// 用 Uri 解析而不是字符串前缀比较：`http://127.0.0.1:38471x.evil.com` 这类
        /// 前缀能匹配上但主机根本不是本机的地址，字符串比较会误放行。
        /// </summary>
        private static bool IsLocalOrigin(string uri, int port)
        {
            if (!Uri.TryCreate(uri, UriKind.Absolute, out var u)) return false;
            if (u.Port != port) return false;
            return u.Host.Equals("127.0.0.1", StringComparison.OrdinalIgnoreCase)
                || u.Host.Equals("localhost", StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>
        /// 是否是本机 streamlit 仪表盘地址（端口由后端 _find_free_port 在 8510-8600 动态分配）。
        /// 仪表盘现在嵌在插件内的 iframe 里，它的导航必须放行，否则框架内一片空白。
        /// </summary>
        private static bool IsLocalDashboard(string uri)
        {
            if (!Uri.TryCreate(uri, UriKind.Absolute, out var u)) return false;
            if (u.Port < DashboardPortMin || u.Port > DashboardPortMax) return false;
            return u.Host.Equals("127.0.0.1", StringComparison.OrdinalIgnoreCase)
                || u.Host.Equals("localhost", StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>下载落地目录：文档\数据分析助手\。供 Bridge 的「打开文件夹」复用。</summary>
        public static string EnsureDownloadDir()
        {
            var dir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments),
                "数据分析助手");
            Directory.CreateDirectory(dir);
            return dir;
        }

        /// <summary>剥掉路径里的非法字符，只留文件名；拿不到就给个带时间戳的兜底名。</summary>
        private static string SafeFileName(string suggested)
        {
            var name = string.IsNullOrEmpty(suggested) ? null : Path.GetFileName(suggested);
            if (string.IsNullOrEmpty(name))
                return "下载文件_" + DateTime.Now.ToString("yyyyMMdd_HHmmss");
            foreach (var c in Path.GetInvalidFileNameChars())
                name = name.Replace(c, '_');
            return name;
        }

        /// <summary>同名文件不覆盖：a.zip 已存在则给 a (2).zip。</summary>
        private static string UniquePath(string path)
        {
            if (!File.Exists(path)) return path;
            var dir = Path.GetDirectoryName(path) ?? EnsureDownloadDir();
            var stem = Path.GetFileNameWithoutExtension(path);
            var ext = Path.GetExtension(path);
            for (var i = 2; i < 1000; i++)
            {
                var candidate = Path.Combine(dir, $"{stem} ({i}){ext}");
                if (!File.Exists(candidate)) return candidate;
            }
            return Path.Combine(dir, $"{stem}_{DateTime.Now:HHmmss}{ext}");
        }

        /// <summary>
        /// 给页面发一条 JSON 消息（前端用 window.chrome.webview 的 message 事件收）。
        /// 手写 JSON 而不引 Newtonsoft：字段就这么几个，不值得加个依赖。
        /// </summary>
        private void PostToPage(object payload)
        {
            try
            {
                var core = _webView?.CoreWebView2;
                if (core == null) return;
                core.PostWebMessageAsJson(ToJson(payload));
            }
            catch { /* 通知只是辅助，失败不影响主流程 */ }
        }

        /// <summary>极简对象→JSON。只处理 string / bool / 数字，够本文件用。</summary>
        private static string ToJson(object o)
        {
            var sb = new System.Text.StringBuilder("{");
            var first = true;
            foreach (var p in o.GetType().GetProperties())
            {
                if (!first) sb.Append(',');
                first = false;
                sb.Append('"').Append(p.Name).Append("\":");
                var v = p.GetValue(o, null);
                if (v == null) sb.Append("null");
                else if (v is bool b) sb.Append(b ? "true" : "false");
                else if (v is string s) sb.Append('"').Append(EscapeJson(s)).Append('"');
                else if (v is int || v is long || v is double || v is float) sb.Append(v.ToString());
                else sb.Append('"').Append(EscapeJson(v.ToString())).Append('"');
            }
            return sb.Append('}').ToString();
        }

        internal static string EscapeJson(string s)
        {
            var sb = new System.Text.StringBuilder(s.Length + 8);
            foreach (var c in s)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        // 控制字符转 \uXXXX，其余原样（含中文，JSON 允许非转义 UTF-8）
                        if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            return sb.ToString();
        }
    }
}

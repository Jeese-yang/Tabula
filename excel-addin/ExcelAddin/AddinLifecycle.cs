using System;
using System.Net;
using System.Threading;
using ExcelDna.Integration;

namespace ExcelAddin
{
    /// <summary>
    /// 插件生命周期：Excel 退出（或插件被卸载）时通知后端停掉所有仪表盘进程。
    ///
    /// 为什么要壳层来发：streamlit 仪表盘是后端拉起的独立进程，前端页面关掉时
    /// 发不出可靠的请求（WebView2 随 Excel 一起销毁）。后端虽有闲置回收兜底，
    /// 但要等 N 分钟；正常退出 Excel 时由这里立即收掉。
    /// Excel 崩溃、被强杀时这里也跑不到，那种情况只能靠后端兜底。
    ///
    /// ★ 只在退出时发，窗格隐藏时不发：用户可能正在系统浏览器里看仪表盘（「用浏览器打开」），
    ///   隐藏窗格就把它停掉会很突兀。窗格隐藏后没人看的仪表盘交给后端闲置回收。
    /// </summary>
    public class AddinLifecycle : IExcelAddIn
    {
        private static string CleanupUrl => BackendHost.BaseUrl + "/analysis/dashboard/cleanup-all";
        // 退出路径上不能久等：后端没开时连接会立刻被拒，开着时 cleanup 本身很快
        private const int TimeoutMs = 1500;
        private static int _sent;

        public void AutoOpen()
        {
            // 随 Excel 拉起后端（后台线程，不拖慢 Excel 启动）。见 BackendHost 注释。
            BackendHost.StartAsync();

            // AutoClose 只在插件被手动卸载时调用，Excel 正常退出走的是 AppDomain 卸载
            AppDomain.CurrentDomain.DomainUnload += (s, e) => Shutdown();
            AppDomain.CurrentDomain.ProcessExit += (s, e) => Shutdown();
        }

        public void AutoClose() => Shutdown();

        /// <summary>先让后端收掉仪表盘，再结束本实例拉起的后端（复用来的后端不动）。</summary>
        private static void Shutdown()
        {
            CleanupDashboards();
            BackendHost.Stop();
        }

        /// <summary>发一次 cleanup-all。多个退出事件可能先后触发，只发一次；任何失败都吞掉。</summary>
        internal static void CleanupDashboards()
        {
            if (Interlocked.Exchange(ref _sent, 1) == 1) return;
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(CleanupUrl);
                req.Method = "POST";
                req.ContentLength = 0;
                req.Timeout = TimeoutMs;
                req.ReadWriteTimeout = TimeoutMs;
                req.Proxy = null; // 本机地址不走系统代理，否则可能被代理拖到超时
                using (req.GetResponse()) { }
            }
            catch { /* 后端没开 / 超时：交给后端的闲置回收 */ }
        }
    }
}

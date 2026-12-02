using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using ExcelDna.Integration;
using ExcelDna.Integration.CustomUI;
using ExcelDna.Integration.Extensibility;

namespace ExcelAddin
{
    [ComVisible(true)]
    public class Ribbon : ExcelRibbon
    {
        private const string TabLabel = "Tabula";
        private const string WelcomeView = "welcome";
        private const double DefaultPaneSizeRatio = 0.5;
        private readonly Dictionary<int, WebViewTaskPane> _panes = new Dictionary<int, WebViewTaskPane>();
        private RibbonTabClickListener _tabClickListener;

        public override string GetCustomUI(string ribbonId)
        {
            return $@"<customUI xmlns=""http://schemas.microsoft.com/office/2009/07/customui"" onLoad=""OnRibbonLoad"">
  <ribbon><tabs>
    <tab id=""AnalysisAgentTab"" label=""{TabLabel}""/>
  </tabs></ribbon>
</customUI>";
        }

        /// <summary>监听 Tabula 选项卡点击，由用户打开欢迎页。</summary>
        public void OnRibbonLoad(IRibbonUI ribbonUI)
        {
            if (_tabClickListener == null)
                _tabClickListener = new RibbonTabClickListener(TabLabel, OpenWelcome);
        }

        public override void OnDisconnection(ext_DisconnectMode removeMode, ref Array custom)
        {
            _tabClickListener?.Dispose();
            _tabClickListener = null;
            _panes.Clear();
            base.OnDisconnection(removeMode, ref custom);
        }

        private void OpenWelcome()
        {
            try
            {
                dynamic app = ExcelDnaUtil.Application;
                dynamic window = app?.ActiveWindow;
                if (window == null) return;

                int windowHandle = window.Hwnd;
                if (!_panes.TryGetValue(windowHandle, out var host) || host.IsDisposed)
                {
                    // Excel 的任务窗格属于工作簿窗口。打开另一个工作簿时需为该窗口创建窗格。
                    var pane = CustomTaskPaneFactory.CreateCustomTaskPane(
                        typeof(WebViewTaskPane), TabLabel, (object)window);
                    host = (WebViewTaskPane)pane.ContentControl;
                    host.AttachTaskPane(pane, new IntPtr(windowHandle));
                    _panes[windowHandle] = host;
                    host.Disposed += (s, e) => _panes.Remove(windowHandle);
                }
                host.TaskPane.Visible = true;
                host.SetTaskPaneSizeRatio(DefaultPaneSizeRatio);
                // 页面若被顶掉（导航到了后端文件等），先拉回前端；TriggerView 的重试会等它重新就绪
                host.EnsureAppLoaded();
                host.TriggerView(WelcomeView);
            }
            catch (Exception ex)
            {
                ShowOpenPaneError(ex);
            }
        }

        private static void ShowOpenPaneError(Exception ex)
        {
            var msg = ex.Message;
            var inner = ex.InnerException;
            while (inner != null)
            {
                msg += "\n\n内部: " + inner.Message;
                inner = inner.InnerException;
            }
            try
            {
                var logDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "AnalysisAgentAddin");
                Directory.CreateDirectory(logDir);
                var logPath = Path.Combine(logDir, "OpenPane_error.txt");
                File.WriteAllText(logPath, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss}\n{ex}\n\nStackTrace:\n{ex.StackTrace}", System.Text.Encoding.UTF8);
                msg += $"\n\n详细日志已保存: {logPath}";
            }
            catch { }
            MessageBox.Show("打开侧边栏失败: " + msg + "\n\n常见原因: 未安装 WebView2 运行时。请从 https://developer.microsoft.com/microsoft-edge/webview2/ 下载安装。",
                "数据分析助手", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}

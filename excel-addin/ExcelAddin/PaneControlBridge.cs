using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using ExcelDna.Integration;

namespace ExcelAddin
{
    /// <summary>
    /// Excel 工作簿和面板操作的 WebView2 宿主桥接。
    /// </summary>
    [ComVisible(true)]
    public class PaneControlBridge
    {
        private readonly WebViewTaskPane _host;

        internal PaneControlBridge(WebViewTaskPane host) => _host = host;

        /// <summary>ratio: 1 = 全屏，0.5 = 半屏，0.33 = 1/3 屏（相对 Excel 主窗口宽度）。</summary>
        public void SetPaneSizeRatio(double ratio) => _host.SetTaskPaneSizeRatio(ratio);

        /// <summary>供前端关闭按钮调用：隐藏任务窗格。</summary>
        public void ClosePane()
        {
            try
            {
                if (_host.TaskPane != null) _host.TaskPane.Visible = false;
            }
            catch
            {
                // 关闭失败静默忽略
            }
        }

        /// <summary>
        /// 在资源管理器里打开图基工坊的基座目录（图基工坊的「浏览 skill」）。
        /// 只接受前端传进来的目录本身，不做 /select 定位文件，也不接受任意路径。
        /// </summary>
        public void OpenSkillsFolder(string path)
        {
            try
            {
                if (string.IsNullOrEmpty(path)) return;
                var full = Path.GetFullPath(path);
                // 只开目录，不开文件。目录不存在就什么都不做，不退化到别的位置。
                if (!Directory.Exists(full)) return;
                Process.Start("explorer.exe", $"\"{full}\"");
            }
            catch
            {
                // 打开失败静默忽略
            }
        }

        /// <summary>
        /// 在资源管理器里定位刚下载的文件（下载提示条的「打开所在文件夹」）。
        /// 只接受下载目录内的路径——避免页面侧传任意路径把 explorer 当通用启动器用。
        /// </summary>
        public void OpenContainingFolder(string path)
        {
            try
            {
                var root = WebViewTaskPane.EnsureDownloadDir();
                if (string.IsNullOrEmpty(path))
                {
                    Process.Start("explorer.exe", $"\"{root}\"");
                    return;
                }

                var full = Path.GetFullPath(path);
                // 越界就退化成只开下载根目录，不按传入路径走
                if (!full.StartsWith(Path.GetFullPath(root), StringComparison.OrdinalIgnoreCase))
                {
                    Process.Start("explorer.exe", $"\"{root}\"");
                    return;
                }

                if (File.Exists(full))
                    Process.Start("explorer.exe", $"/select,\"{full}\"");
                else
                    Process.Start("explorer.exe", $"\"{root}\"");
            }
            catch
            {
                // 打开失败静默忽略
            }
        }

        // ── 通用助手：选工作文件夹 ─────────────────────────────────────
        //
        // 网页的 <input webkitdirectory> 只给文件列表、拿不到真实路径，而后端要的是
        // 本机绝对路径（它在这个目录里读写、执行命令），所以只能由宿主弹系统选目录框。
        // 这里只负责"让用户选"，能不能用（系统目录、盘符根、本程序目录）由后端校验，
        // 不在两边各写一份规则。

        /// <summary>
        /// 弹系统的选文件夹对话框。返回约定同 ExportActiveWorkbook：
        ///   "OK|&lt;绝对路径&gt;"   选好了
        ///   "CANCEL|"             用户取消
        ///   "ERR|&lt;原因&gt;"       失败
        /// initial：上次选的目录，存在就从它开始。
        /// </summary>
        public string PickFolder(string initial)
        {
            try
            {
                string picked = null;
                Action show = () =>
                {
                    using (var dlg = new System.Windows.Forms.FolderBrowserDialog())
                    {
                        dlg.Description = "选择通用助手的工作文件夹（它只能在这个文件夹里读写）";
                        dlg.ShowNewFolderButton = true;
                        if (!string.IsNullOrEmpty(initial) && Directory.Exists(initial))
                            dlg.SelectedPath = initial;
                        if (dlg.ShowDialog(new ExcelWindow()) == System.Windows.Forms.DialogResult.OK)
                            picked = dlg.SelectedPath;
                    }
                };
                // FolderBrowserDialog 要 STA。hostObjects 的调用正常落在 WebView2 所在的 UI 线程
                // （就是 Excel 主线程，本来就是 STA），直接在这里弹。
                // ★ 不无条件另开线程再 Join：对话框以 Excel 主窗口为父，父窗口线程在 Join 里
                //   只部分抽消息，跨线程父子窗口有互等卡住的风险（禁用父窗口等要发消息给它）。
                //   另开线程只留给万一不在 STA 上的情况。
                if (System.Threading.Thread.CurrentThread.GetApartmentState() == System.Threading.ApartmentState.STA)
                {
                    show();
                }
                else
                {
                    var t = new System.Threading.Thread(() => show());
                    t.SetApartmentState(System.Threading.ApartmentState.STA);
                    t.Start();
                    t.Join();
                }
                return string.IsNullOrEmpty(picked) ? "CANCEL|" : "OK|" + picked;
            }
            catch (Exception ex)
            {
                return "ERR|打开选择文件夹窗口失败：" + ex.Message;
            }
        }

        /// <summary>让对话框以 Excel 主窗口为父窗口，弹在 Excel 前面而不是被盖在后面。</summary>
        private sealed class ExcelWindow : System.Windows.Forms.IWin32Window
        {
            public IntPtr Handle
            {
                get
                {
                    try { return ExcelDnaUtil.WindowHandle; } catch { return IntPtr.Zero; }
                }
            }
        }

        // ── 系统语音输入（Win+H）────────────────────────────────────
        // 为什么放在 C#：浏览器不允许页面模拟系统级快捷键（否则任意网页都能拉起系统 UI），
        // 所以 Win+H 只能从宿主侧发。用系统听写而不是自建 ASR：零密钥、零权限弹窗、
        // 零后端改动，中文识别质量也是系统级的。
        //
        // 文字落在哪里取决于【焦点在哪里】——前端必须先 textarea.focus() 再调这里，
        // 顺序反了听写面板不知道往哪写。

        private const int KEYEVENTF_KEYUP = 0x0002;
        private const byte VK_LWIN = 0x5B;
        private const byte VK_H = 0x48;
        private const byte VK_ESCAPE = 0x1B;

        // SendKeys 的转义序列里没有 Win 键（只有 ^ % + 对应 Ctrl/Alt/Shift），
        // 所以必须走 keybd_event 这层。
        [DllImport("user32.dll", SetLastError = true)]
        private static extern void keybd_event(byte bVk, byte bScan, int dwFlags, IntPtr dwExtraInfo);

        /*
         * ★★ 为什么这里没有"浮窗是否开着"的检测 ★★
         *
         * 试过，做不到。实测（全量枚举 671 个窗口，含隐藏窗口和所有子窗口）：
         *   - 浮窗开着 vs 关着，TextInputHost.exe 的窗口列表【完全一样】
         *   - 那个 Windows.UI.Core.CoreWindow 始终 IsWindowVisible=1、始终占满全屏
         *     (0,0,2560,1440)、DWMWA_CLOAKED 始终是 2（DWM_CLOAKED_SHELL）
         *   - 开着时没有任何新 HWND 出现，也没有任何窗口的 cloaked 值变化
         *
         * 结论：语音浮窗【没有独立的 HWND】，是经 DWM 合成层画在那个全屏 CoreWindow 里的。
         * 所以枚举窗口这条路根本不通 —— 之前按"找到可见的 TextInputHost CoreWindow
         * 就算开着"来判断，条件恒为真，导致点一次被当成"已经开着"直接 return
         * （现象：第一次点按钮变红但没有浮窗，要点两次）。
         *
         * 改为不检测：开就是发 Win+H，关就是发 Esc。两个动作都不依赖状态判断。
         */

        /// <summary>发一次 Win+H。Win+H 是切换键：没开就开，开着就关。</summary>
        private static void SendWinH()
        {
            keybd_event(VK_LWIN, 0, 0, IntPtr.Zero);
            keybd_event(VK_H, 0, 0, IntPtr.Zero);
            // 抬键顺序要和按下相反，否则系统可能认为 Win 键仍被按住（后续按键都变快捷键）
            keybd_event(VK_H, 0, KEYEVENTF_KEYUP, IntPtr.Zero);
            keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, IntPtr.Zero);
        }

        /// <summary>
        /// 打开语音输入浮窗：直接发 Win+H，不做任何前置判断。
        /// 前端只在自己认为浮窗没开时才调这里，所以这一下就是"开"。
        /// </summary>
        public void ToggleVoiceInput()
        {
            try
            {
                SendWinH();
            }
            catch
            {
                // 发按键失败不影响输入本身，用户仍可手动按 Win+H
            }
        }

        /// <summary>
        /// 关闭语音输入浮窗。发送消息时调用。
        ///
        /// ★ 用 Esc 而不是"再发一次 Win+H"：Win+H 是【切换】，浮窗要是已经被用户
        ///   自己关掉了，再发一次等于把它打开 —— 正好和意图相反。Esc 对这个浮窗是
        ///   单向的"收起"，没开时也不会误开，所以可以无条件发，不需要知道当前状态。
        /// </summary>
        public void CloseVoiceInput()
        {
            try
            {
                keybd_event(VK_ESCAPE, 0, 0, IntPtr.Zero);
                keybd_event(VK_ESCAPE, 0, KEYEVENTF_KEYUP, IntPtr.Zero);
            }
            catch
            {
                // 关不掉不影响消息已发出，用户可自己按 Esc
            }
        }

        // ── 导出当前打开的工作簿为副本 ──────────────────────────────
        //
        // 为什么必须放在 C#：前端跑在 WebView2 里，只有一个 <input type="file">，
        // 它拿不到 Excel 的对象模型。要"直接分析当前这张表"就必须由宿主侧
        // 经 COM 读工作簿，落成一个临时 .xlsx，再把内容交给页面。
        //
        // ★ 为什么是【副本】而不是直接传原文件路径：
        //   ① 用户改了没保存时，原文件是【旧内容】—— 分析的不是他眼前看到的数据，
        //      这种错法用户几乎不可能发现（图表都能正常出，只是数字是上一版的）。
        //   ② 工作簿可能压根没存过盘（新建未保存），此时没有路径可传。
        //   ③ 原文件被 Excel 独占锁着，直接读容易撞 IOException。
        //   所以走 SaveCopyAs：它把【内存里的当前状态】另存到临时文件，
        //   不动原文件、不改它的保存状态、不影响用户的撤销栈。

        /// <summary>
        /// 把当前活动工作簿另存为一份临时 .xlsx，返回 base64 内容供前端当文件上传。
        ///
        /// 返回值刻意用「带前缀的字符串」而不是抛异常：跨 COM 边界抛异常在
        /// hostObjects.sync 调用下前端只能拿到一句语焉不详的报错，分不清是
        /// "没开工作簿"还是"导出失败"。约定：
        ///   "OK|&lt;文件名&gt;|&lt;base64&gt;"  成功
        ///   "ERR|&lt;可直接展示给用户的原因&gt;"  失败
        /// </summary>
        public string ExportActiveWorkbook()
        {
            string tmp = null;
            try
            {
                dynamic app = ExcelDnaUtil.Application;
                if (app == null) return "ERR|拿不到 Excel 实例";

                dynamic wb = null;
                try { wb = app.ActiveWorkbook; } catch { }
                if (wb == null) return "ERR|当前没有打开的工作簿";

                // 取个干净的基名：Excel 的 Name 带扩展名（新建未保存的没有）
                string baseName;
                try { baseName = (string)wb.Name; } catch { baseName = "当前工作簿"; }
                if (string.IsNullOrEmpty(baseName)) baseName = "当前工作簿";
                var stem = Path.GetFileNameWithoutExtension(baseName);
                if (string.IsNullOrEmpty(stem)) stem = "当前工作簿";
                foreach (var c in Path.GetInvalidFileNameChars())
                    stem = stem.Replace(c, '_');

                // ★ 强制 .xlsx：后端只收 .xlsx/.xls（main.py 里按扩展名校验），
                //   而当前工作簿可能是 .csv/.xlsm/.xlsb 甚至未命名。
                //   SaveCopyAs 按目标扩展名决定格式，给 .xlsx 就得到标准 xlsx。
                tmp = Path.Combine(Path.GetTempPath(),
                    $"{stem}_副本_{DateTime.Now:yyyyMMdd_HHmmss}.xlsx");

                wb.SaveCopyAs(tmp);

                if (!File.Exists(tmp)) return "ERR|导出失败：没有生成副本文件";
                var bytes = File.ReadAllBytes(tmp);
                if (bytes.Length == 0) return "ERR|导出的副本是空文件";

                return "OK|" + Path.GetFileName(tmp) + "|" + Convert.ToBase64String(bytes);
            }
            catch (Exception ex)
            {
                // COMException 的 Message 往往是"来自 HRESULT 的异常"这类天书，
                // 但仍比无信息好；前端会原样展示，至少能据此判断是哪一步崩的。
                return "ERR|导出当前工作簿失败：" + ex.Message;
            }
            finally
            {
                // 内容已经读进内存了，临时文件不留在磁盘上（里面是用户的业务数据）。
                // 删不掉也不影响功能，交给系统的临时目录清理。
                try { if (tmp != null && File.Exists(tmp)) File.Delete(tmp); } catch { }
            }
        }

        private const int XlOpenXmlWorkbook = 51;
        private const int XlWorksheetTemplate = -4167;
        private const int XlExcelLinks = 1;
        private const int AutomationSecurityForceDisable = 3;
        private const int PredictionWorkbookTargetLimit = 32;
        private object _listedActiveWorkbook;
        private string _listedActiveWorkbookId;
        private readonly Dictionary<string, PredictionWorkbookTarget> _predictionWorkbookTargets =
            new Dictionary<string, PredictionWorkbookTarget>();
        private readonly Queue<string> _predictionWorkbookTargetOrder = new Queue<string>();

        private sealed class PredictionWorkbookTarget
        {
            public object Workbook { get; }
            public string Path { get; }
            public byte[] FileHash { get; }

            public PredictionWorkbookTarget(object workbook, string path = null, byte[] fileHash = null)
            {
                Workbook = workbook;
                Path = path;
                FileHash = fileHash;
            }
        }

        private string RememberPredictionWorkbook(PredictionWorkbookTarget target)
        {
            var id = Guid.NewGuid().ToString("N");
            _predictionWorkbookTargets.Add(id, target);
            _predictionWorkbookTargetOrder.Enqueue(id);
            if (_predictionWorkbookTargetOrder.Count > PredictionWorkbookTargetLimit)
                _predictionWorkbookTargets.Remove(_predictionWorkbookTargetOrder.Dequeue());
            return id;
        }

        /// <summary>
        /// 用系统对话框选待预测文件，给前端文件内容和工作簿标识。实际文件路径只留在宿主。
        /// 返回 OK|{name,workbookId,base64}、CANCEL| 或 ERR|原因。
        /// </summary>
        public string PickPredictionWorkbook()
        {
            try
            {
                string path;
                using (var picker = new System.Windows.Forms.OpenFileDialog
                {
                    Filter = "Excel (*.xlsx; *.xls)|*.xlsx;*.xls",
                    CheckFileExists = true,
                    Multiselect = false,
                    RestoreDirectory = true,
                })
                {
                    if (picker.ShowDialog(new ExcelWindow()) != System.Windows.Forms.DialogResult.OK)
                        return "CANCEL|";
                    path = Path.GetFullPath(picker.FileName);
                }
                var extension = Path.GetExtension(path);
                if (!string.Equals(extension, ".xlsx", StringComparison.OrdinalIgnoreCase) &&
                    !string.Equals(extension, ".xls", StringComparison.OrdinalIgnoreCase))
                    return "ERR|仅支持 .xlsx/.xls";

                using (var stream = OpenPredictionFile(path))
                using (var buffer = new MemoryStream())
                using (var sha = SHA256.Create())
                {
                    stream.CopyTo(buffer);
                    var length = checked((int)buffer.Length);
                    if (length == 0) return "ERR|所选工作簿为空。";
                    var bytes = buffer.GetBuffer();
                    // 保留当时上传的内容指纹，避免同一路径被替换后把结果写进不同文件。
                    var hash = sha.ComputeHash(bytes, 0, length);
                    var id = RememberPredictionWorkbook(new PredictionWorkbookTarget(null, path, hash));
                    return $"OK|{{\"name\":{QuoteJson(Path.GetFileName(path))},\"workbookId\":{QuoteJson(id)}," +
                        $"\"base64\":\"{Convert.ToBase64String(bytes, 0, length)}\"}}";
                }
            }
            catch (Exception ex)
            {
                return "ERR|读取所选工作簿失败：" + ex.Message;
            }
        }

        private static FileStream OpenPredictionFile(string path) =>
            new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);

        /// <summary>
        /// 读取当前工作簿的可选工作表。
        /// 返回 OK|{name,workbookId,sheets,activeSheet} 或 ERR|原因。
        /// </summary>
        public string GetActiveWorkbookWorksheets()
        {
            try
            {
                dynamic app = ExcelDnaUtil.Application;
                if (app == null) return "ERR|拿不到 Excel 实例";
                dynamic workbook = app.ActiveWorkbook;
                if (workbook == null) return "ERR|当前没有打开的工作簿";

                var sheets = new List<string>();
                dynamic worksheets = workbook.Worksheets;
                var count = (int)worksheets.Count;
                for (var i = 1; i <= count; i++)
                    sheets.Add((string)worksheets[i].Name);
                if (sheets.Count == 0) return "ERR|工作簿中没有可上传的工作表。";

                var activeSheet = (string)workbook.ActiveSheet?.Name;
                var name = (string)workbook.Name;
                _listedActiveWorkbook = workbook;
                _listedActiveWorkbookId = RememberPredictionWorkbook(new PredictionWorkbookTarget((object)workbook));
                return $"OK|{{\"name\":{QuoteJson(name)},\"workbookId\":{QuoteJson(_listedActiveWorkbookId)}," +
                    $"\"sheets\":[{string.Join(",", sheets.Select(QuoteJson))}]," +
                    $"\"activeSheet\":{QuoteJson(sheets.Contains(activeSheet) ? activeSheet : "")}}}";
            }
            catch (COMException ex) when (ex.HResult == VbaErrEditMode)
            {
                return EditModeError();
            }
            catch (Exception ex)
            {
                return "ERR|读取工作表清单失败：" + ex.Message;
            }
        }

        /// <summary>复制单张工作表到独立的 .xlsx，返回 OK|文件名|base64 或 ERR|原因。</summary>
        public string ExportActiveWorkbookWorksheet(string workbookId, string sheetName)
        {
            if (string.IsNullOrEmpty(sheetName)) return "ERR|请选择一张工作表。";
            dynamic app = null, previousWindow = null, copy = null;
            bool? screen = null, alerts = null, events = null;
            string path = null;
            try
            {
                app = ExcelDnaUtil.Application;
                if (app == null) return "ERR|拿不到 Excel 实例";
                dynamic workbook = app.ActiveWorkbook;
                if (workbook == null) return "ERR|当前没有打开的工作簿";
                if (workbookId != _listedActiveWorkbookId ||
                    !ReferenceEquals((object)workbook, _listedActiveWorkbook))
                    return "ERR|当前工作簿已切换，请重新选择工作表。";
                dynamic worksheet = workbook.Worksheets[sheetName];

                previousWindow = app.ActiveWindow;
                screen = (bool)app.ScreenUpdating;
                alerts = (bool)app.DisplayAlerts;
                events = (bool)app.EnableEvents;
                app.ScreenUpdating = false;
                app.DisplayAlerts = false;
                app.EnableEvents = false;

                // 先建一张可见的占位表，隐藏的源工作表也能复制进来。
                copy = app.Workbooks.Add(XlWorksheetTemplate);
                copy.Date1904 = (bool)workbook.Date1904;
                dynamic placeholder = copy.Worksheets[1];
                worksheet.Copy(System.Reflection.Missing.Value, placeholder);
                dynamic selected = copy.Worksheets[2];
                selected.Visible = XlSheetVisible;
                placeholder.Delete();
                selected.Name = (string)worksheet.Name;
                selected.Activate();

                // 跨 sheet 公式由 Excel 转成对原工作簿的链接。保留公式值，让副本可以独立使用。
                if ((object)copy.LinkSources(XlExcelLinks) is Array links)
                    foreach (string link in links)
                        copy.BreakLink(link, XlExcelLinks);

                path = Path.Combine(Path.GetTempPath(), $"tabula_sheet_{Guid.NewGuid():N}.xlsx");
                copy.SaveAs(path, XlOpenXmlWorkbook, AddToMru: false);
                copy.Close(false);
                copy = null;
                var bytes = File.ReadAllBytes(path);
                if (bytes.Length == 0) return "ERR|导出的工作表是空文件。";

                var outputName = $"{sheetName}.xlsx";
                foreach (var c in Path.GetInvalidFileNameChars())
                    outputName = outputName.Replace(c, '_');
                return "OK|" + outputName + "|" + Convert.ToBase64String(bytes);
            }
            catch (COMException ex) when (ex.HResult == VbaErrEditMode)
            {
                return EditModeError();
            }
            catch (Exception ex)
            {
                return "ERR|导出工作表失败：" + ex.Message;
            }
            finally
            {
                try { if (copy != null) copy.Close(false); } catch { }
                try { if (previousWindow != null) previousWindow.Activate(); } catch { }
                try { if (events.HasValue) app.EnableEvents = events.Value; } catch { }
                try { if (alerts.HasValue) app.DisplayAlerts = alerts.Value; } catch { }
                try { if (screen.HasValue) app.ScreenUpdating = screen.Value; } catch { }
                try { if (path != null && File.Exists(path)) File.Delete(path); } catch { }
            }
        }

        private static string QuoteJson(string value) => "\"" + WebViewTaskPane.EscapeJson(value) + "\"";

        // ── 把后端产出的结果表插进当前工作簿 ────────────────────────────
        //
        // 脚本子智能体的结果文件（xlsx）有几个 sheet 就插几个，追加到用户【眼前这个】
        // 工作簿的最后。不替用户保存：插完存不存由用户决定。
        //
        // ★ 为什么由 C# 自己下载、而不是前端把文件内容传过来：结果表可能几 MB，
        //   走 base64 过桥接要在两边各复制一遍；C# 直接从后端拉更省事。
        //   代价是这里要自己校验地址——只放行本机后端 /output/ 下的 Excel 文件，
        //   不能让页面借这个方法去拉任意网址或读本机任意文件。

        private const int XlSheetVisible = -1;
        // Excel 正在编辑单元格（光标停在格子里）时，所有对象模型调用都会被拒
        private const int VbaErrEditMode = unchecked((int)0x800AC472);

        /// <summary>
        /// 下载 url 指向的结果表，把它的每个 sheet 复制到当前活动工作簿的最后。
        /// 返回约定同 ExportActiveWorkbook：
        ///   "OK|&lt;sheet名1&gt;\t&lt;sheet名2&gt;..."   成功（名字用制表符分隔；是插入后的实际名字，重名时 Excel 会自动改名）
        ///   "ERR|&lt;可直接展示的原因&gt;"               失败
        /// </summary>
        public string InsertWorkbookSheets(string url) => InsertWorkbookSheetsCore(url, null);

        /// <summary>把预测结果追加到取数时指定的工作簿，不能识别原工作簿时返回错误。</summary>
        public string InsertPredictionWorkbookSheets(string url, string workbookId)
        {
            if (string.IsNullOrEmpty(workbookId) ||
                !_predictionWorkbookTargets.TryGetValue(workbookId, out var target))
                return "ERR|无法识别原工作簿，请重新选择数据源。";
            return InsertWorkbookSheetsCore(url, target);
        }

        private string InsertWorkbookSheetsCore(string url, PredictionWorkbookTarget predictionTarget)
        {
            if (!IsBackendResultUrl(url, out var uri))
                return "ERR|只能插入分析后端产出的 Excel 结果文件";

            string tmp = null;
            dynamic app = null;
            dynamic target = null;
            dynamic src = null;
            bool? oldScreen = null, oldAlerts = null, oldEvents = null;
            bool openedPredictionWorkbook = false, predictionInserted = false;
            int? predictionSheetCount = null;
            try
            {
                app = ExcelDnaUtil.Application;
                if (app == null) return "ERR|拿不到 Excel 实例";

                if (predictionTarget == null)
                {
                    target = app.ActiveWorkbook;
                    if (target == null) return "ERR|当前没有打开的工作簿，请先打开要插入的表格";
                    if ((bool)target.ProtectStructure) return "ERR|当前工作簿的结构受保护，不能新增 sheet";
                }

                // 下载到临时文件。扩展名跟原文件一致：Workbooks.Open 靠它判格式
                var ext = Path.GetExtension(uri.AbsolutePath).ToLowerInvariant();
                tmp = Path.Combine(Path.GetTempPath(), $"agent_result_{Guid.NewGuid():N}{ext}");
                using (var wc = new System.Net.WebClient())
                {
                    wc.Proxy = null; // 本机地址不走系统代理
                    wc.DownloadFile(uri, tmp);
                }
                if (!File.Exists(tmp) || new FileInfo(tmp).Length == 0) return "ERR|结果文件下载失败或为空";

                if (predictionTarget != null)
                {
                    // 打开用户所选文件时保留 Excel 的提示，链接更新和工作簿事件不参与预测。
                    oldEvents = (bool)app.EnableEvents;
                    app.EnableEvents = false;
                    target = ResolvePredictionWorkbook(app, predictionTarget, out openedPredictionWorkbook);
                    if ((bool)target.ReadOnly) return "ERR|原工作簿为只读，无法新增工作表。";
                    if ((bool)target.ProtectStructure) return "ERR|原工作簿的结构受保护，无法新增工作表。";
                    predictionSheetCount = (int)target.Sheets.Count;
                }

                // 关掉刷新和提示：打开/复制过程不闪屏；跨工作簿复制时的名称冲突等对话框一律按默认处理
                oldScreen = (bool)app.ScreenUpdating;
                oldAlerts = (bool)app.DisplayAlerts;
                app.ScreenUpdating = false;
                app.DisplayAlerts = false;

                // Open(Filename, UpdateLinks=0 不更新外部链接, ReadOnly=true)
                src = predictionTarget == null
                    ? app.Workbooks.Open(tmp, 0, true)
                    : OpenWorkbookWithMacrosDisabled(app, tmp, true);
                int count = (int)src.Sheets.Count;
                if (count == 0) return "ERR|结果文件里没有 sheet";

                var names = new System.Collections.Generic.List<string>();
                dynamic first = null;
                for (int i = 1; i <= count; i++)
                {
                    dynamic sh = src.Sheets[i];
                    // 隐藏的 sheet 复制会报错；源文件只是临时副本，改它的可见性无妨
                    try { if ((int)sh.Visible != XlSheetVisible) sh.Visible = XlSheetVisible; } catch { }
                    int before = (int)target.Sheets.Count;
                    sh.Copy(System.Reflection.Missing.Value, target.Sheets[before]);
                    // 放在最后一张之后，所以新 sheet 的下标就是 before+1。
                    // 不用 ActiveSheet：它依赖 Excel 的激活时序，按下标取更确定
                    dynamic added = target.Sheets[before + 1];
                    if (first == null) first = added;
                    names.Add((string)added.Name);
                }

                src.Close(false);
                src = null;
                // 切到插入的第一张，用户一眼能看到插了什么
                try { target.Activate(); first?.Activate(); } catch { }

                predictionInserted = true;
                return "OK|" + string.Join("\t", names);
            }
            catch (COMException ce) when (ce.HResult == VbaErrEditMode)
            {
                return EditModeError();
            }
            catch (System.Net.WebException wex)
            {
                return "ERR|结果文件下载失败：" + wex.Message;
            }
            catch (Exception ex)
            {
                return "ERR|插入 sheet 失败：" + ex.Message;
            }
            finally
            {
                try { if (src != null) src.Close(false); } catch { }
                if (predictionTarget != null && !predictionInserted && target != null)
                {
                    // 只回收本次新增的工作表，绝不替用户关闭此前已打开的工作簿。
                    try
                    {
                        if (openedPredictionWorkbook) target.Close(false);
                        else if (predictionSheetCount.HasValue)
                            for (var i = (int)target.Sheets.Count; i > predictionSheetCount.Value; i--)
                                target.Sheets[i].Delete();
                    }
                    catch { }
                }
                try { if (oldAlerts.HasValue) app.DisplayAlerts = oldAlerts.Value; } catch { }
                try { if (oldScreen.HasValue) app.ScreenUpdating = oldScreen.Value; } catch { }
                try { if (oldEvents.HasValue) app.EnableEvents = oldEvents.Value; } catch { }
                // 临时文件里是用户的业务数据，不留在磁盘上
                try { if (tmp != null && File.Exists(tmp)) File.Delete(tmp); } catch { }
            }
        }

        private static object ResolvePredictionWorkbook(dynamic app, PredictionWorkbookTarget source, out bool opened)
        {
            opened = false;
            if (source.Path != null)
            {
                if (!File.Exists(source.Path))
                    throw new InvalidOperationException("找不到原工作簿，请重新选择文件。");
                using (var stream = OpenPredictionFile(source.Path))
                using (var sha = SHA256.Create())
                    if (!sha.ComputeHash(stream).SequenceEqual(source.FileHash))
                        throw new InvalidOperationException("所选工作簿已更改，请重新选择文件。");
            }

            dynamic workbooks = app.Workbooks;
            var count = (int)workbooks.Count;
            for (var i = 1; i <= count; i++)
            {
                dynamic workbook = workbooks[i];
                if (source.Workbook != null)
                {
                    if (ReferenceEquals((object)workbook, source.Workbook)) return workbook;
                }
                else if (string.Equals((string)workbook.FullName, source.Path, StringComparison.OrdinalIgnoreCase))
                {
                    return workbook;
                }
            }

            if (source.Path == null)
                throw new InvalidOperationException("原工作簿已关闭，请重新选择数据源。");
            var target = OpenWorkbookWithMacrosDisabled(app, source.Path, false);
            opened = true;
            return target;
        }

        private static object OpenWorkbookWithMacrosDisabled(dynamic app, string path, bool readOnly)
        {
            var automationSecurity = (int)app.AutomationSecurity;
            try
            {
                app.AutomationSecurity = AutomationSecurityForceDisable;
                return app.Workbooks.Open(path, UpdateLinks: 0, ReadOnly: readOnly, Notify: false, AddToMru: false);
            }
            finally
            {
                app.AutomationSecurity = automationSecurity;
            }
        }

        private static string EditModeError() => "ERR|Excel 正在编辑单元格，请先按回车或 Esc 退出编辑再试";

        /// <summary>只认本机后端（127.0.0.1/localhost:38471）/output/ 下的 .xlsx/.xls/.xlsm</summary>
        private static bool IsBackendResultUrl(string url, out Uri uri)
        {
            uri = null;
            if (string.IsNullOrEmpty(url) || !Uri.TryCreate(url, UriKind.Absolute, out var u)) return false;
            if (u.Scheme != Uri.UriSchemeHttp) return false;
            if (u.Host != "127.0.0.1" && !string.Equals(u.Host, "localhost", StringComparison.OrdinalIgnoreCase)) return false;
            if (u.Port != BackendHost.Port) return false;
            // AbsolutePath 已经把 ../ 规范化掉了，前缀校验不会被绕过
            if (!u.AbsolutePath.StartsWith("/output/", StringComparison.Ordinal)) return false;
            var ext = Path.GetExtension(Uri.UnescapeDataString(u.AbsolutePath)).ToLowerInvariant();
            if (ext != ".xlsx" && ext != ".xls" && ext != ".xlsm") return false;
            uri = u;
            return true;
        }

        /// <summary>
        /// 当前活动工作簿的显示名，供前端在按钮上提示"要传哪张表"。
        /// 没有打开的工作簿时返回空串（前端据此禁用按钮）。
        /// </summary>
        public string GetActiveWorkbookName()
        {
            try
            {
                dynamic app = ExcelDnaUtil.Application;
                dynamic wb = app?.ActiveWorkbook;
                if (wb == null) return string.Empty;
                return (string)wb.Name ?? string.Empty;
            }
            catch
            {
                return string.Empty;
            }
        }

        /// <summary>当前活动工作簿的本机目录。未保存、没有工作簿或只有云端地址时返回空串。</summary>
        public string GetActiveWorkbookDirectory()
        {
            try
            {
                dynamic app = ExcelDnaUtil.Application;
                dynamic wb = app?.ActiveWorkbook;
                if (wb == null) return string.Empty;

                string directory = wb.Path;
                return !string.IsNullOrEmpty(directory) && Path.IsPathRooted(directory)
                    ? directory
                    : string.Empty;
            }
            catch
            {
                return string.Empty;
            }
        }

        /// <summary>
        /// 显式在系统浏览器打开一个网址。
        /// WebView2 的 NewWindowRequested 已被全局取消（不让下载/链接弹浏览器），
        /// 少数确实需要外开的场合（仪表盘）走这里，属于用户主动选择。
        /// 只放行 http/https，防止 file:// 之类被当启动器用。
        /// </summary>
        /// <summary>
        /// 后端托管状态（JSON）：status、error_code、error。
        /// 前端连不上 38471 时可以据此区分"还在冷启动"和"真的没起来"。
        /// </summary>
        public string GetBackendStatus()
        {
            var state = BackendHost.GetStatus();
            return $"{{\"status\":{QuoteJson(state.Status)},\"error_code\":{QuoteJson(state.ErrorCode)},\"error\":{QuoteJson(state.Error)}}}";
        }

        /// <summary>异步冷重启安装版后端，完成状态经 GetBackendStatus 返回。</summary>
        public string RestartBackend() => BackendHost.RestartAsync();

        public void OpenExternal(string url)
        {
            try
            {
                if (string.IsNullOrEmpty(url)) return;
                if (!Uri.TryCreate(url, UriKind.Absolute, out var uri)) return;
                if (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps) return;
                Process.Start(new ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true });
            }
            catch
            {
                // 打开失败静默忽略
            }
        }
    }
}

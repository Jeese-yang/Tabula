using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace ExcelAddin
{
    /// <summary>
    /// 随 Excel 拉起 / 关闭分析后端（AnalysisBackend.exe）。
    ///
    /// 生命周期：
    ///   · 插件加载（AutoOpen）→ 后台线程 Start()：38471 已有后端在应答就直接复用（开发时手动跑的
    ///     python -m v2.main、或第二个 Excel 实例已经拉起的那个），否则按安装布局找 exe 拉起。
    ///   · Excel 退出 → 后端被一起结束。
    ///
    /// ★ 为什么用 Job Object 而不是只在 ProcessExit 里 Kill：
    ///   Excel 崩溃、被任务管理器结束时任何托管退出事件都跑不到，后端会变成孤儿进程攥着 38471
    ///   （下次打开 Excel 连得上却不 accept —— 吃过这个亏，见 backend_zombie_listener）。
    ///   把后端放进 KILL_ON_JOB_CLOSE 的 Job，Job 句柄只有本进程（Excel）持有，Excel 无论怎么死
    ///   内核都会关句柄 → 结束 Job 里所有进程，包括后端拉起的 Streamlit 子进程（子进程默认继承 Job）。
    ///
    /// ★ 退出时只关闭本实例拉起的后端。用户请求重启时，用端口和完整路径确认复用的是安装版后端。
    /// </summary>
    internal static class BackendHost
    {
        public static readonly int Port = ResolvePort();
        public static string BaseUrl => $"http://127.0.0.1:{Port}";
        public static string HealthUrl => BaseUrl + "/health";
        private const string ExeName = "AnalysisBackend.exe";
        // 冷启动：PyInstaller onedir 解包 + import langchain/torch 等，实测十几秒，慢盘更久
        private const int StartupTimeoutMs = 90_000;
        private const int StopTimeoutMs = 3000;
        private static readonly object StateLock = new object();
        private static readonly object ProcessLock = new object();

        private static Process _proc;
        private static IntPtr _job = IntPtr.Zero;
        private static bool _started;
        private static bool _working;
        private static volatile bool _stopping;

        /// <summary>当前状态，供前端查询（PaneControlBridge.GetBackendStatus）。</summary>
        internal sealed class StatusSnapshot
        {
            public string Status { get; }
            public string ErrorCode { get; }
            public string Error { get; }

            public StatusSnapshot(string status, string errorCode = "", string error = "")
            {
                Status = status;
                ErrorCode = errorCode;
                Error = error;
            }
        }

        private static volatile StatusSnapshot _status = new StatusSnapshot("idle");
        public static StatusSnapshot GetStatus() => _status;

        /// <summary>异步启动，不阻塞 Excel 启动。重复调用只生效一次。</summary>
        public static void StartAsync()
        {
            lock (StateLock)
            {
                if (_started || _stopping) return;
                QueueOperation(false);
            }
        }

        public static string RestartAsync()
        {
            lock (StateLock)
            {
                if (_stopping) return "ERR|backend_stopping";
                if (_working) return "BUSY|";
                return QueueOperation(true) ? "OK|" : "ERR|backend_start_failed";
            }
        }

        // 调用方持有 StateLock。先发布状态，再启动后台线程。
        private static bool QueueOperation(bool restart)
        {
            _started = true;
            _working = true;
            _status = new StatusSnapshot(restart ? "restarting" : "starting");
            try
            {
                new Thread(() => RunOperation(restart)) { IsBackground = true, Name = "BackendHost" }.Start();
                return true;
            }
            catch (Exception ex)
            {
                _working = false;
                _status = new StatusSnapshot("failed", "backend_start_failed", ex.Message);
                return false;
            }
        }

        private static void RunOperation(bool restart)
        {
            var next = new StatusSnapshot("failed", "backend_start_failed");
            try
            {
                if (!restart && IsHealthy(1500))
                {
                    next = new StatusSnapshot("reused");
                    return;
                }

                var exe = FindBackendExe();
                if (exe == null)
                {
                    next = new StatusSnapshot(restart ? "failed" : "not_found", "backend_not_found");
                    return;
                }

                Process proc;
                lock (ProcessLock)
                {
                    if (_stopping) return;
                    if (restart)
                    {
                        var failure = StopForRestart(exe);
                        if (failure != null)
                        {
                            next = failure;
                            return;
                        }
                    }
                    if (_stopping) return;
                    proc = LaunchBackend(exe);
                }

                next = WaitForBackend(proc, exe, restart);
            }
            catch (Exception ex)
            {
                next = new StatusSnapshot("failed", "backend_start_failed", ex.Message);
            }
            finally
            {
                lock (StateLock)
                {
                    if (!_stopping) _status = next;
                    _working = false;
                }
            }
        }

        private static Process LaunchBackend(string exe)
        {
            var psi = new ProcessStartInfo(exe)
            {
                WorkingDirectory = Path.GetDirectoryName(exe),
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            psi.EnvironmentVariables["BACKEND_PORT"] = Port.ToString(System.Globalization.CultureInfo.InvariantCulture);
            _proc = Process.Start(psi) ?? throw new InvalidOperationException("未能启动后端进程。");
            AttachToJob(_proc);
            return _proc;
        }

        private static StatusSnapshot WaitForBackend(Process proc, string exe, bool verifyOwner)
        {
            var sw = Stopwatch.StartNew();
            while (!_stopping && sw.ElapsedMilliseconds < StartupTimeoutMs)
            {
                if (proc.HasExited)
                {
                    var logs = Path.Combine(Path.GetDirectoryName(exe), "logs");
                    return new StatusSnapshot("failed", "backend_start_failed",
                        $"后端进程退出（exit code {proc.ExitCode}），详见 {logs}");
                }
                if (IsHealthy(1500) && (!verifyOwner || GetListenerProcessId() == proc.Id))
                    return new StatusSnapshot("running");
                Thread.Sleep(500);
            }
            return new StatusSnapshot("failed", "backend_start_timeout", $"后端 {StartupTimeoutMs / 1000} 秒内未就绪");
        }

        /// <summary>Excel 正常退出时关闭本实例的后端和它拉起的仪表盘进程。</summary>
        public static void Stop()
        {
            lock (StateLock) _stopping = true;
            try
            {
                lock (ProcessLock) StopOwnedBackend();
            }
            catch { /* 不阻塞 Excel 的退出路径 */ }
        }

        // ---------------- 查找 exe ----------------

        private static int ResolvePort()
        {
            var raw = Environment.GetEnvironmentVariable("BACKEND_PORT");
            if (string.IsNullOrEmpty(raw))
            {
                var envFile = Environment.GetEnvironmentVariable("V3_ENV_FILE");
                var exe = FindBackendExe();
                if (string.IsNullOrEmpty(envFile) && exe != null)
                    envFile = Path.Combine(Path.GetDirectoryName(exe), ".env");
                if (string.IsNullOrEmpty(envFile))
                {
                    // An unpackaged add-in can share the repository .env with python -m v3.main.
                    var location = Assembly.GetExecutingAssembly().Location;
                    var dir = string.IsNullOrEmpty(location) ? null : new FileInfo(location).Directory;
                    while (dir != null && !File.Exists(Path.Combine(dir.FullName, "v3", "main.py")))
                        dir = dir.Parent;
                    if (dir != null) envFile = Path.Combine(dir.FullName, ".env");
                }
                if (File.Exists(envFile))
                {
                    foreach (var line in File.ReadLines(envFile))
                    {
                        var match = System.Text.RegularExpressions.Regex.Match(line,
                            @"^\s*(?:export\s+)?BACKEND_PORT\s*=\s*['""]?(\d+)['""]?\s*(?:#.*)?$");
                        if (match.Success) raw = match.Groups[1].Value;
                    }
                }
            }
            return int.TryParse(raw, out var port) && port > 0 && port <= 65535 ? port : 38471;
        }

        /// <summary>
        /// 安装布局：{app}\addin\ExcelAddin64.xll  与  {app}\backend\AnalysisBackend.exe 并列。
        /// 也认 xll 同级的 backend\（方便手工部署）。
        /// </summary>
        private static string FindBackendExe()
        {
            var location = Assembly.GetExecutingAssembly().Location;
            var dirs = new[]
            {
                string.IsNullOrEmpty(location) ? "" : Path.GetDirectoryName(location),
                AppDomain.CurrentDomain.BaseDirectory ?? "",
            };
            foreach (var d in dirs)
            {
                if (string.IsNullOrEmpty(d)) continue;
                foreach (var rel in new[] { Path.Combine("..", "backend", ExeName), Path.Combine("backend", ExeName) })
                {
                    var p = Path.GetFullPath(Path.Combine(d, rel));
                    if (File.Exists(p)) return p;
                }
            }
            return null;
        }

        // ---------------- 健康检查 ----------------

        public static bool IsHealthy(int timeoutMs)
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(HealthUrl);
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.Proxy = null;
                using (var resp = (HttpWebResponse)req.GetResponse())
                    return resp.StatusCode == HttpStatusCode.OK;
            }
            catch
            {
                return false;
            }
        }

        // ---------------- 进程树结束 ----------------

        // 只有端口监听者确实是这套安装目录的 exe，才允许停止复用的服务。
        // HTTP 健康检查失败也可以识别卡住的安装版进程。
        private static StatusSnapshot StopForRestart(string exe)
        {
            if (!StopOwnedBackend())
                return new StatusSnapshot("failed", "backend_stop_failed", "未能结束当前后端进程。");

            try
            {
                var pid = GetListenerProcessId();
                if (pid == 0 || _stopping) return null;
                using (var listener = Process.GetProcessById(pid))
                {
                    // 保持进程句柄，确认路径与端口归属，避免在终止前 PID 被复用。
                    var capacity = 32768;
                    var path = new StringBuilder(capacity);
                    if (!QueryFullProcessImageName(listener.Handle, 0, path, ref capacity) ||
                        !string.Equals(Path.GetFullPath(path.ToString()), exe, StringComparison.OrdinalIgnoreCase) ||
                        GetListenerProcessId() != pid)
                    {
                        return new StatusSnapshot("failed", "backend_external", $"端口 {Port} 由其他进程占用。");
                    }

                    if (!_stopping && !StopProcessTree(listener))
                        return new StatusSnapshot("failed", "backend_stop_failed", "未能结束安装版后端进程。");
                    return null;
                }
            }
            catch (Exception ex)
            {
                return new StatusSnapshot("failed", "backend_external", ex.Message);
            }
        }

        // 调用方持有 ProcessLock。
        private static bool StopOwnedBackend()
        {
            var proc = _proc;
            if (_job != IntPtr.Zero)
            {
                CloseHandle(_job);
                _job = IntPtr.Zero;
                proc?.WaitForExit(StopTimeoutMs);
            }

            if (proc == null) return true;
            if (!StopProcessTree(proc)) return false;
            _proc = null;
            proc.Dispose();
            return true;
        }

        private static bool StopProcessTree(Process process)
        {
            if (process.HasExited) return true;
            var psi = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "taskkill.exe"), $"/F /T /PID {process.Id}")
            {
                CreateNoWindow = true,
                UseShellExecute = false,
            };
            using (var command = Process.Start(psi)) command?.WaitForExit(StopTimeoutMs);
            return process.WaitForExit(StopTimeoutMs);
        }

        private const int AddressFamilyIpv4 = 2;
        private const int TcpTableOwnerPidListener = 3;
        private const uint InsufficientBuffer = 122;
        private const uint Ipv4Loopback = 0x0100007F; // 127.0.0.1 的网络字节序

        private static int GetListenerProcessId()
        {
            var size = 0;
            var result = GetExtendedTcpTable(IntPtr.Zero, ref size, false, AddressFamilyIpv4, TcpTableOwnerPidListener, 0);
            for (var attempt = 0; result == InsufficientBuffer && attempt < 3; attempt++)
            {
                var table = Marshal.AllocHGlobal(size);
                try
                {
                    result = GetExtendedTcpTable(table, ref size, false, AddressFamilyIpv4, TcpTableOwnerPidListener, 0);
                    if (result != 0) continue;

                    var count = Marshal.ReadInt32(table);
                    var rowSize = Marshal.SizeOf(typeof(TcpListenerRow));
                    var listener = 0;
                    for (var i = 0; i < count; i++)
                    {
                        var row = Marshal.PtrToStructure<TcpListenerRow>(IntPtr.Add(table, sizeof(uint) + i * rowSize));
                        if ((row.LocalAddress != Ipv4Loopback && row.LocalAddress != 0) ||
                            (ushort)IPAddress.NetworkToHostOrder((short)row.LocalPort) != Port)
                            continue;
                        if (listener != 0 && listener != row.ProcessId)
                            throw new InvalidOperationException($"无法唯一确认端口 {Port} 的监听者。");
                        listener = row.ProcessId;
                    }
                    return listener;
                }
                finally
                {
                    Marshal.FreeHGlobal(table);
                }
            }
            throw new Win32Exception((int)result);
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct TcpListenerRow
        {
            public uint State;
            public uint LocalAddress;
            public uint LocalPort;
            public uint RemoteAddress;
            public uint RemotePort;
            public int ProcessId;
        }

        [DllImport("iphlpapi.dll")]
        private static extern uint GetExtendedTcpTable(IntPtr table, ref int size, bool order,
            int addressFamily, int tableClass, uint reserved);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder fileName, ref int size);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr handle);

        // ---------------- Job Object ----------------

        private static void AttachToJob(Process p)
        {
            try
            {
                if (_job == IntPtr.Zero)
                {
                    _job = CreateJobObject(IntPtr.Zero, null);
                    if (_job == IntPtr.Zero) throw new Win32Exception();

                    var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
                    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                    int len = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
                    IntPtr ptr = Marshal.AllocHGlobal(len);
                    try
                    {
                        Marshal.StructureToPtr(info, ptr, false);
                        if (!SetInformationJobObject(_job, JobObjectExtendedLimitInformation, ptr, (uint)len))
                            throw new Win32Exception();
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(ptr);
                    }
                }
                if (!AssignProcessToJobObject(_job, p.Handle))
                    throw new Win32Exception();
            }
            catch (Exception ex)
            {
                // Job 失败不阻断启动：正常退出仍有 Stop() 兜底，只是崩溃场景会留孤儿
                Debug.WriteLine("BackendHost: AttachToJob failed: " + ex.Message);
            }
        }

        private const int JobObjectExtendedLimitInformation = 9;
        private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
        {
            public long PerProcessUserTimeLimit;
            public long PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize;
            public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass;
            public uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct IO_COUNTERS
        {
            public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
            public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
            public IO_COUNTERS IoInfo;
            public UIntPtr ProcessMemoryLimit;
            public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed;
            public UIntPtr PeakJobMemoryUsed;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr CreateJobObject(IntPtr lpJobAttributes, string lpName);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(IntPtr hJob, int infoType, IntPtr lpInfo, uint cbInfoLength);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);
    }
}

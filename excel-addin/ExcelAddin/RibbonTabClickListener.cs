using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using Accessibility;
using ExcelDna.Integration;

namespace ExcelAddin
{
    // Office 的 Ribbon XML 没有选项卡点击回调。仅在 Excel 功能区线程上识别 Tabula 标签的点击。
    internal sealed class RibbonTabClickListener : IDisposable
    {
        private const int WhMouse = 7;
        private const int HcAction = 0;
        private const int WmLButtonUp = 0x0202;
        private const int RoleSystemPageTab = 0x25;

        private readonly string _tabLabel;
        private readonly Action _onClick;
        private readonly MouseHookProc _mouseHookProc;
        private IntPtr _hook;

        internal RibbonTabClickListener(string tabLabel, Action onClick)
        {
            _tabLabel = tabLabel;
            _onClick = onClick;
            _mouseHookProc = OnMouse;
            _hook = SetWindowsHookEx(WhMouse, _mouseHookProc, IntPtr.Zero, GetCurrentThreadId());
            if (_hook == IntPtr.Zero)
                Debug.WriteLine($"无法监听 Tabula 功能区点击（Win32 {Marshal.GetLastWin32Error()}）。");
        }

        public void Dispose()
        {
            if (_hook == IntPtr.Zero) return;
            UnhookWindowsHookEx(_hook);
            _hook = IntPtr.Zero;
        }

        private IntPtr OnMouse(int code, IntPtr message, IntPtr data)
        {
            if (code == HcAction && message == (IntPtr)WmLButtonUp)
            {
                try
                {
                    var mouse = Marshal.PtrToStructure<MouseHookData>(data);
                    if (IsRibbonTab(mouse))
                    {
                        // 等原生功能区处理完本次点击，再打开任务窗格。
                        ExcelAsyncUtil.QueueAsMacro(() =>
                        {
                            if (_hook != IntPtr.Zero) _onClick();
                        });
                    }
                }
                catch (Exception ex)
                {
                    Debug.WriteLine($"读取 Tabula 功能区点击失败：{ex.Message}");
                }
            }

            return CallNextHookEx(IntPtr.Zero, code, message, data);
        }

        private bool IsRibbonTab(MouseHookData mouse)
        {
            var className = new StringBuilder(64);
            GetClassName(mouse.Window, className, className.Capacity);
            var windowClass = className.ToString();
            if (windowClass != "NetUIHWND" && windowClass != "MsoCommandBar") return false;

            return AccessibleObjectFromPoint(mouse.Position, out var element, out var childId) == 0
                && element?.get_accRole(childId) is int role
                && role == RoleSystemPageTab
                && string.Equals(element.get_accName(childId), _tabLabel, StringComparison.Ordinal);
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ScreenPoint
        {
            public int X;
            public int Y;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MouseHookData
        {
            public ScreenPoint Position;
            public IntPtr Window;
            public uint HitTestCode;
            public UIntPtr ExtraInfo;
        }

        private delegate IntPtr MouseHookProc(int code, IntPtr message, IntPtr data);

        [DllImport("kernel32.dll")]
        private static extern uint GetCurrentThreadId();

        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr SetWindowsHookEx(int hookType, MouseHookProc callback, IntPtr module, uint threadId);

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool UnhookWindowsHookEx(IntPtr hook);

        [DllImport("user32.dll")]
        private static extern IntPtr CallNextHookEx(IntPtr hook, int code, IntPtr message, IntPtr data);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetClassName(IntPtr window, StringBuilder className, int maxCount);

        [DllImport("oleacc.dll")]
        private static extern int AccessibleObjectFromPoint(
            ScreenPoint point,
            [MarshalAs(UnmanagedType.Interface)] out IAccessible accessible,
            [MarshalAs(UnmanagedType.Struct)] out object childId);
    }
}

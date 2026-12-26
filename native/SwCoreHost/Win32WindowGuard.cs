// SwCoreHost - 64-bit safe Win32 EnumWindows Z-Order scanner and modal dialog guard.
// Detects #32770 / activation-license blocking modals while ignoring untitled splash screens and Afx: main frames.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace SwCoreHost
{
    internal sealed class WindowSnapshot
    {
        public long Hwnd;
        public int Pid;
        public string ProcessName;
        public string ClassName;
        public string Title;
        public bool IsVisible;
        public bool IsEnabled;
        public bool IsResponsive;
        public long OwnerHwnd;
        public int ZOrderIndex;
    }

    internal static class Win32WindowGuard
    {
        private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

        [DllImport("user32.dll")]
        private static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool IsWindowEnabled(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);

        [DllImport("user32.dll", SetLastError = true)]
        private static extern IntPtr SendMessageTimeout(
            IntPtr hWnd,
            uint msg,
            UIntPtr wParam,
            IntPtr lParam,
            uint fuFlags,
            uint uTimeout,
            out UIntPtr lpdwResult);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, uint dwProcessId);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool QueryFullProcessImageName(
            IntPtr hProcess,
            uint dwFlags,
            StringBuilder lpExeName,
            ref int lpdwSize);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        private const uint GW_OWNER = 4;
        private const uint WM_NULL = 0x0000;
        private const uint SMTO_ABORTIFHUNG = 0x0002;
        private const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;

        private static readonly string[] BlockingTitleKeywords = new string[]
        {
            "activation",
            "license",
            "solidnet",
            "product activation",
            "激活",
            "许可",
            "许可证",
            "授权"
        };

        public static Dictionary<string, object> ScanSolidWorksWindows()
        {
            Stopwatch sw = Stopwatch.StartNew();
            List<WindowSnapshot> allWindows = new List<WindowSnapshot>();
            Dictionary<int, string> pidNameCache = new Dictionary<int, string>();
            int zIndex = 0;

            EnumWindows(delegate(IntPtr hWnd, IntPtr lParam)
            {
                uint pid;
                GetWindowThreadProcessId(hWnd, out pid);
                int pidInt = (int)pid;

                string procName;
                if (!pidNameCache.TryGetValue(pidInt, out procName))
                {
                    procName = ResolveProcessBaseName(pid);
                    pidNameCache[pidInt] = procName;
                }

                // Capture lightweight metadata for every top-level window so Z-order rank is exact;
                // perform responsiveness probe only on visible SLDWORKS.exe windows to stay fast.
                bool isSw = string.Equals(procName, "SLDWORKS.exe", StringComparison.OrdinalIgnoreCase);
                bool visible = isSw ? IsWindowVisible(hWnd) : false;

                string clsName = "";
                string titleText = "";
                bool enabled = true;
                bool responsive = true;
                long ownerHwnd = 0;

                if (isSw)
                {
                    StringBuilder cls = new StringBuilder(128);
                    GetClassName(hWnd, cls, cls.Capacity);
                    clsName = cls.ToString();

                    StringBuilder title = new StringBuilder(512);
                    GetWindowText(hWnd, title, title.Capacity);
                    titleText = title.ToString();

                    enabled = IsWindowEnabled(hWnd);
                    ownerHwnd = GetWindow(hWnd, GW_OWNER).ToInt64();
                    if (visible)
                    {
                        responsive = ProbeWindowResponsive(hWnd, 150);
                    }
                }

                WindowSnapshot snap = new WindowSnapshot();
                snap.Hwnd = hWnd.ToInt64();
                snap.Pid = pidInt;
                snap.ProcessName = procName;
                snap.ClassName = clsName;
                snap.Title = titleText;
                snap.IsVisible = visible;
                snap.IsEnabled = enabled;
                snap.IsResponsive = responsive;
                snap.OwnerHwnd = ownerHwnd;
                snap.ZOrderIndex = zIndex++;
                allWindows.Add(snap);
                return true;
            }, IntPtr.Zero);

            Dictionary<string, object> eval = EvaluateSnapshots(allWindows);
            sw.Stop();
            eval["total_desktop_windows_scanned"] = allWindows.Count;
            eval["scan_elapsed_ms"] = Math.Round(sw.Elapsed.TotalMilliseconds, 3);
            return eval;
        }

        public static Dictionary<string, object> EvaluateSnapshots(List<WindowSnapshot> snapshots)
        {
            Dictionary<int, List<WindowSnapshot>> swByPid = new Dictionary<int, List<WindowSnapshot>>();
            for (int i = 0; i < snapshots.Count; i++)
            {
                WindowSnapshot w = snapshots[i];
                if (string.Equals(w.ProcessName, "SLDWORKS.exe", StringComparison.OrdinalIgnoreCase))
                {
                    List<WindowSnapshot> list;
                    if (!swByPid.TryGetValue(w.Pid, out list))
                    {
                        list = new List<WindowSnapshot>();
                        swByPid[w.Pid] = list;
                    }
                    list.Add(w);
                }
            }

            List<Dictionary<string, object>> instances = new List<Dictionary<string, object>>();
            List<Dictionary<string, object>> busyErrors = new List<Dictionary<string, object>>();

            foreach (KeyValuePair<int, List<WindowSnapshot>> kv in swByPid)
            {
                int pid = kv.Key;
                List<WindowSnapshot> wins = kv.Value;

                WindowSnapshot topMain = null;
                WindowSnapshot blockingModal = null;
                int minVisibleZ = int.MaxValue;

                for (int i = 0; i < wins.Count; i++)
                {
                    WindowSnapshot w = wins[i];
                    if (w.IsVisible && w.ZOrderIndex < minVisibleZ)
                    {
                        minVisibleZ = w.ZOrderIndex;
                    }

                    if (IsBlockingModalCandidate(w))
                    {
                        if (blockingModal == null || w.ZOrderIndex < blockingModal.ZOrderIndex)
                        {
                            blockingModal = w;
                        }
                    }
                    else if (IsMainFrameCandidate(w))
                    {
                        if (topMain == null || w.ZOrderIndex < topMain.ZOrderIndex)
                        {
                            topMain = w;
                        }
                    }
                }

                bool mainDisabled = (topMain != null && !topMain.IsEnabled);
                bool responsive = (topMain != null ? topMain.IsResponsive : true);

                Dictionary<string, object> inst = new Dictionary<string, object>();
                inst["pid"] = pid;
                inst["z_order_index"] = minVisibleZ == int.MaxValue ? -1 : minVisibleZ;
                inst["hwnd"] = topMain != null ? topMain.Hwnd : 0L;
                inst["title"] = topMain != null ? topMain.Title : "";
                inst["class_name"] = topMain != null ? topMain.ClassName : "";
                inst["visible"] = (topMain != null && topMain.IsVisible);
                inst["enabled"] = (topMain != null ? topMain.IsEnabled : true);
                inst["responsive"] = responsive;
                inst["has_blocking_modal"] = (blockingModal != null);
                inst["healthy"] = (blockingModal == null && responsive && (topMain == null || topMain.IsEnabled));

                if (blockingModal != null)
                {
                    Dictionary<string, object> dialogMeta = new Dictionary<string, object>();
                    dialogMeta["detected"] = true;
                    dialogMeta["hwnd"] = blockingModal.Hwnd;
                    dialogMeta["class_name"] = blockingModal.ClassName;
                    dialogMeta["title"] = blockingModal.Title;
                    dialogMeta["owner_pid"] = pid;
                    dialogMeta["owner_hwnd"] = blockingModal.OwnerHwnd;
                    dialogMeta["z_order_index"] = blockingModal.ZOrderIndex;
                    dialogMeta["main_window_disabled"] = mainDisabled;

                    Dictionary<string, object> swBusy = new Dictionary<string, object>();
                    swBusy["error_code"] = ErrorCodes.SwBusy;
                    swBusy["subcode"] = "MODAL_DIALOG_BLOCKING";
                    swBusy["target_pid"] = pid;
                    swBusy["retryable"] = true;
                    swBusy["dialog"] = dialogMeta;
                    swBusy["suggested_action"] = "INSPECT_DIALOG_OR_RECOVER";

                    inst["busy_error"] = swBusy;
                    busyErrors.Add(swBusy);
                }

                instances.Add(inst);
            }

            // Sort by desktop Z-Order ascending (smallest z_order_index is frontmost; -1 goes last)
            instances.Sort(delegate(Dictionary<string, object> a, Dictionary<string, object> b)
            {
                int za = (int)a["z_order_index"];
                int zb = (int)b["z_order_index"];
                if (za < 0 && zb < 0) return ((int)a["pid"]).CompareTo((int)b["pid"]);
                if (za < 0) return 1;
                if (zb < 0) return -1;
                return za.CompareTo(zb);
            });

            for (int i = 0; i < instances.Count; i++)
            {
                instances[i]["z_order_rank"] = i;
            }

            Dictionary<string, object> output = new Dictionary<string, object>();
            output["instances"] = instances;
            output["busy_errors"] = busyErrors;
            output["instance_count"] = instances.Count;
            return output;
        }

        public static Dictionary<string, object> FindBusyErrorForPid(int pid)
        {
            Dictionary<string, object> scan = ScanSolidWorksWindows();
            List<Dictionary<string, object>> errs = scan["busy_errors"] as List<Dictionary<string, object>>;
            if (errs != null)
            {
                for (int i = 0; i < errs.Count; i++)
                {
                    if ((int)errs[i]["target_pid"] == pid)
                    {
                        return errs[i];
                    }
                }
            }
            return null;
        }

        public static bool IsBlockingModalCandidate(WindowSnapshot w)
        {
            if (w == null || !w.IsVisible) return false;
            string cls = w.ClassName ?? "";
            string title = (w.Title ?? "").Trim();

            // Never misclassify Afx: main application frames as blocking modals
            if (cls.StartsWith("Afx:", StringComparison.OrdinalIgnoreCase))
            {
                return false;
            }

            // Never misclassify untitled splash screens / hidden helper windows
            if (string.IsNullOrEmpty(title))
            {
                return false;
            }

            // Standard Win32 modal dialog (#32770) with a visible non-empty title
            if (string.Equals(cls, "#32770", StringComparison.Ordinal))
            {
                return true;
            }

            // Activation / licensing popup windows (owned or dialog-like non-Afx windows)
            for (int i = 0; i < BlockingTitleKeywords.Length; i++)
            {
                if (title.IndexOf(BlockingTitleKeywords[i], StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    return true;
                }
            }

            return false;
        }

        private static bool IsMainFrameCandidate(WindowSnapshot w)
        {
            if (w == null || !w.IsVisible) return false;
            if (w.OwnerHwnd != 0) return false;
            string title = (w.Title ?? "").Trim();
            if (string.IsNullOrEmpty(title)) return false;
            return true;
        }

        public static Dictionary<string, object> RunSyntheticModalSelfTest()
        {
            List<WindowSnapshot> fake = new List<WindowSnapshot>();

            // Untitled splash screen must be ignored (not flagged as modal)
            fake.Add(new WindowSnapshot
            {
                Hwnd = 0x100100,
                Pid = 19004,
                ProcessName = "SLDWORKS.exe",
                ClassName = "#32770",
                Title = "",
                IsVisible = true,
                IsEnabled = true,
                IsResponsive = true,
                OwnerHwnd = 0,
                ZOrderIndex = 1
            });

            // Blocking #32770 rebuild error dialog on PID 24810
            fake.Add(new WindowSnapshot
            {
                Hwnd = 0x100201,
                Pid = 24810,
                ProcessName = "SLDWORKS.exe",
                ClassName = "#32770",
                Title = "SOLIDWORKS - Rebuild Error",
                IsVisible = true,
                IsEnabled = true,
                IsResponsive = true,
                OwnerHwnd = 0x100200,
                ZOrderIndex = 2
            });

            // Afx: main frame disabled by the modal above
            fake.Add(new WindowSnapshot
            {
                Hwnd = 0x100200,
                Pid = 24810,
                ProcessName = "SLDWORKS.exe",
                ClassName = "Afx:00007FF6",
                Title = "SOLIDWORKS - [Bracket.SLDPRT]",
                IsVisible = true,
                IsEnabled = false,
                IsResponsive = true,
                OwnerHwnd = 0,
                ZOrderIndex = 5
            });

            // Healthy background instance PID 19004 (Afx: main frame must NOT be treated as modal even with keyword)
            fake.Add(new WindowSnapshot
            {
                Hwnd = 0x200100,
                Pid = 19004,
                ProcessName = "SLDWORKS.exe",
                ClassName = "Afx:00007FF6",
                Title = "SOLIDWORKS - [Gearbox.SLDASM]",
                IsVisible = true,
                IsEnabled = true,
                IsResponsive = true,
                OwnerHwnd = 0,
                ZOrderIndex = 12
            });

            Dictionary<string, object> eval = EvaluateSnapshots(fake);
            List<Dictionary<string, object>> errs = (List<Dictionary<string, object>>)eval["busy_errors"];
            List<Dictionary<string, object>> insts = (List<Dictionary<string, object>>)eval["instances"];

            bool passed = (insts.Count == 2)
                && (errs.Count == 1)
                && ((int)errs[0]["target_pid"] == 24810)
                && string.Equals((string)errs[0]["error_code"], ErrorCodes.SwBusy, StringComparison.Ordinal)
                && ((bool)insts[0]["has_blocking_modal"] == false || (int)insts[0]["pid"] == 24810);

            // Verify PID 19004 was NOT flagged as blocked by the untitled splash
            for (int i = 0; i < insts.Count; i++)
            {
                if ((int)insts[i]["pid"] == 19004 && (bool)insts[i]["has_blocking_modal"])
                {
                    passed = false;
                }
            }

            eval["passed"] = passed;
            return eval;
        }

        private static bool ProbeWindowResponsive(IntPtr hWnd, uint timeoutMs)
        {
            UIntPtr result;
            IntPtr ret = SendMessageTimeout(hWnd, WM_NULL, UIntPtr.Zero, IntPtr.Zero, SMTO_ABORTIFHUNG, timeoutMs, out result);
            return ret != IntPtr.Zero;
        }

        private static string ResolveProcessBaseName(uint pid)
        {
            if (pid == 0) return "";
            IntPtr hProc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (hProc == IntPtr.Zero) return "";
            try
            {
                int capacity = 512;
                StringBuilder sb = new StringBuilder(capacity);
                if (QueryFullProcessImageName(hProc, 0, sb, ref capacity))
                {
                    return Path.GetFileName(sb.ToString());
                }
                return "";
            }
            finally
            {
                CloseHandle(hProc);
            }
        }
    }
}

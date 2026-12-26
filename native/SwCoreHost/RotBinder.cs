// SwCoreHost - ole32.dll ROT binder + Z-Order healthy instance selector + NoPIA/IDispatch dual path.
// Follows PoC-1 iron laws: namespace alias (no CS0104) & pure interfaces (no *Class / CS1752).

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text.RegularExpressions;

#if NOPIA
using SldWorksApi = SolidWorks.Interop.sldworks;
#endif

namespace SwCoreHost
{
    internal static class ComDispatch
    {
        public static object InvokeMethod(object target, string methodName, params object[] args)
        {
            if (target == null) return null;
            return target.GetType().InvokeMember(
                methodName,
                BindingFlags.InvokeMethod | BindingFlags.Public | BindingFlags.Instance,
                null,
                target,
                args);
        }

        public static object GetProperty(object target, string propName)
        {
            if (target == null) return null;
            return target.GetType().InvokeMember(
                propName,
                BindingFlags.GetProperty | BindingFlags.Public | BindingFlags.Instance,
                null,
                target,
                null);
        }

        public static void SetProperty(object target, string propName, object value)
        {
            if (target == null) return;
            target.GetType().InvokeMember(
                propName,
                BindingFlags.SetProperty | BindingFlags.Public | BindingFlags.Instance,
                null,
                target,
                new object[] { value });
        }

        public static void SafeRelease(object comObj)
        {
            if (comObj == null) return;
            try
            {
                if (Marshal.IsComObject(comObj))
                {
                    Marshal.ReleaseComObject(comObj);
                }
            }
            catch
            {
            }
        }
    }

    internal sealed class BoundSolidWorksHandle : IDisposable
    {
        public int Pid;
        public long Hwnd;
        public int ZOrderRank;
        public string RotMoniker;
        public string BindingMode;
        public string DispatchPath;
        public object RawComObject;
#if NOPIA
        public SldWorksApi.ISldWorks TypedApp;
#endif

        public bool IsTyped
        {
            get
            {
#if NOPIA
                return TypedApp != null;
#else
                return false;
#endif
            }
        }

        public int GetProcessId()
        {
#if NOPIA
            if (TypedApp != null)
            {
                return TypedApp.GetProcessID();
            }
#endif
            object raw = ComDispatch.InvokeMethod(RawComObject, "GetProcessID");
            return raw != null ? Convert.ToInt32(raw, CultureInfo.InvariantCulture) : -1;
        }

        public string GetRevisionNumber()
        {
#if NOPIA
            if (TypedApp != null)
            {
                return TypedApp.RevisionNumber() ?? "";
            }
#endif
            object raw = ComDispatch.InvokeMethod(RawComObject, "RevisionNumber");
            return raw != null ? raw.ToString() : "";
        }

        public void Dispose()
        {
#if NOPIA
            TypedApp = null;
#endif
            if (RawComObject != null)
            {
                ComDispatch.SafeRelease(RawComObject);
                RawComObject = null;
            }
        }
    }

    internal static class RotBinder
    {
        private static readonly Regex SwMonikerRegex = new Regex(
            @"^!?SolidWorks_PID_(\d+)$",
            RegexOptions.IgnoreCase | RegexOptions.Compiled);

        [DllImport("ole32.dll")]
        private static extern int GetRunningObjectTable(int reserved, out IRunningObjectTable prot);

        [DllImport("ole32.dll")]
        private static extern int CreateBindCtx(int reserved, out IBindCtx ppbc);

        public static List<Dictionary<string, object>> EnumerateRotSummary()
        {
            List<Dictionary<string, object>> entries = new List<Dictionary<string, object>>();
            IRunningObjectTable rot = null;
            IEnumMoniker enumMoniker = null;
            IBindCtx bindCtx = null;

            try
            {
                int hrRot = GetRunningObjectTable(0, out rot);
                int hrCtx = CreateBindCtx(0, out bindCtx);
                if (hrRot != 0 || hrCtx != 0 || rot == null || bindCtx == null)
                {
                    return entries;
                }

                rot.EnumRunning(out enumMoniker);
                if (enumMoniker == null) return entries;

                IMoniker[] monikers = new IMoniker[1];
                while (enumMoniker.Next(1, monikers, IntPtr.Zero) == 0)
                {
                    IMoniker moniker = monikers[0];
                    if (moniker == null) continue;
                    try
                    {
                        string displayName;
                        moniker.GetDisplayName(bindCtx, null, out displayName);
                        if (string.IsNullOrEmpty(displayName)) continue;

                        Match m = SwMonikerRegex.Match(displayName.Trim());
                        if (!m.Success) continue;

                        int pid = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
                        Dictionary<string, object> row = new Dictionary<string, object>();
                        row["pid"] = pid;
                        row["moniker"] = displayName.Trim();
                        entries.Add(row);
                    }
                    catch
                    {
                    }
                    finally
                    {
                        ComDispatch.SafeRelease(moniker);
                    }
                }
            }
            finally
            {
                ComDispatch.SafeRelease(enumMoniker);
                ComDispatch.SafeRelease(bindCtx);
                ComDispatch.SafeRelease(rot);
            }

            return entries;
        }

        public static BoundSolidWorksHandle BindInstance(int? requestedPid)
        {
            Dictionary<string, object> winScan = Win32WindowGuard.ScanSolidWorksWindows();
            List<Dictionary<string, object>> winInstances = winScan["instances"] as List<Dictionary<string, object>>;
            if (winInstances == null)
            {
                winInstances = new List<Dictionary<string, object>>();
            }

            int targetPid = -1;
            long targetHwnd = 0;
            int targetRank = -1;

            if (requestedPid.HasValue && requestedPid.Value > 0)
            {
                targetPid = requestedPid.Value;
                for (int i = 0; i < winInstances.Count; i++)
                {
                    if ((int)winInstances[i]["pid"] == targetPid)
                    {
                        targetHwnd = (long)winInstances[i]["hwnd"];
                        targetRank = (int)winInstances[i]["z_order_rank"];
                        if ((bool)winInstances[i]["has_blocking_modal"])
                        {
                            Dictionary<string, object> busyErr = winInstances[i]["busy_error"] as Dictionary<string, object>;
                            throw new RpcException(
                                ErrorCodes.RpcSwBusy,
                                ErrorCodes.SwBusy,
                                "SolidWorks PID " + targetPid + " is blocked by an active modal dialog.",
                                busyErr);
                        }
                        if (!(bool)winInstances[i]["healthy"])
                        {
                            Dictionary<string, object> diag = new Dictionary<string, object>();
                            diag["target_pid"] = targetPid;
                            diag["responsive"] = winInstances[i]["responsive"];
                            diag["enabled"] = winInstances[i]["enabled"];
                            diag["has_blocking_modal"] = winInstances[i]["has_blocking_modal"];
                            diag["retryable"] = true;
                            throw new RpcException(
                                ErrorCodes.RpcSwBusy,
                                ErrorCodes.SwBusy,
                                "SolidWorks PID " + targetPid + " is unhealthy (responsive=" + winInstances[i]["responsive"] + ", enabled=" + winInstances[i]["enabled"] + ").",
                                diag);
                        }
                        break;
                    }
                }
            }
            else
            {
                // Auto-select frontmost healthy Z-Order instance
                Dictionary<string, object> firstBlocked = null;
                for (int i = 0; i < winInstances.Count; i++)
                {
                    Dictionary<string, object> inst = winInstances[i];
                    if ((bool)inst["healthy"])
                    {
                        targetPid = (int)inst["pid"];
                        targetHwnd = (long)inst["hwnd"];
                        targetRank = (int)inst["z_order_rank"];
                        break;
                    }
                    if (firstBlocked == null && (bool)inst["has_blocking_modal"])
                    {
                        firstBlocked = inst;
                    }
                }

                if (targetPid <= 0 && firstBlocked != null)
                {
                    Dictionary<string, object> busyErr = firstBlocked["busy_error"] as Dictionary<string, object>;
                    throw new RpcException(
                        ErrorCodes.RpcSwBusy,
                        ErrorCodes.SwBusy,
                        "All detected SolidWorks instances are blocked by active modal dialogs.",
                        busyErr);
                }

                if (targetPid <= 0)
                {
                    List<Dictionary<string, object>> rotList = EnumerateRotSummary();
                    if (rotList.Count > 0)
                    {
                        targetPid = (int)rotList[0]["pid"];
                    }
                }
            }

            if (targetPid <= 0)
            {
                throw new RpcException(
                    ErrorCodes.RpcSwNotRunning,
                    ErrorCodes.SwNotRunning,
                    "No running SolidWorks instance was found via Win32 Z-Order or ROT.");
            }

            // Try ROT exact PID binding first
            string matchedMoniker = null;
            object comObj = TryGetFromRot(targetPid, out matchedMoniker);
            string bindingMode = "rot_pid_exact";

            // Fallback: standard SldWorks.Application active object ONLY if GetProcessID() matches targetPid
            if (comObj == null)
            {
                try
                {
                    object active = Marshal.GetActiveObject("SldWorks.Application");
                    if (active != null)
                    {
                        comObj = active;
                        matchedMoniker = "SldWorks.Application(verified)";
                        bindingMode = "active_object_pid_verified";
                    }
                }
                catch (COMException)
                {
                    comObj = null;
                }
            }

            if (comObj == null)
            {
                Dictionary<string, object> data = new Dictionary<string, object>();
                data["requested_pid"] = targetPid;
                throw new RpcException(
                    ErrorCodes.RpcSwNotRunning,
                    ErrorCodes.SwNotRunning,
                    "SolidWorks PID " + targetPid + " is not registered in the COM Running Object Table.",
                    data);
            }

            BoundSolidWorksHandle handle = new BoundSolidWorksHandle();
            handle.Pid = targetPid;
            handle.Hwnd = targetHwnd;
            handle.ZOrderRank = targetRank;
            handle.RotMoniker = matchedMoniker;
            handle.BindingMode = bindingMode;
            handle.RawComObject = comObj;

#if NOPIA
            SldWorksApi.ISldWorks typed = comObj as SldWorksApi.ISldWorks;
            if (typed != null)
            {
                handle.TypedApp = typed;
                handle.DispatchPath = "nopia_strong_typed";
            }
            else
            {
                handle.DispatchPath = "idispatch_fallback";
            }
#else
            handle.DispatchPath = "pure_idispatch";
#endif

            // Mandatory GetProcessID() verification
            int actualPid;
            try
            {
                actualPid = handle.GetProcessId();
            }
            catch (COMException ex)
            {
                handle.Dispose();
                Dictionary<string, object> errData = new Dictionary<string, object>();
                errData["com_hresult"] = "0x" + ex.ErrorCode.ToString("X8", CultureInfo.InvariantCulture);
                errData["requested_pid"] = targetPid;
                uint hr = unchecked((uint)ex.ErrorCode);
                if (hr == 0x80010001u || hr == 0x8001010Au)
                {
                    throw new RpcException(
                        ErrorCodes.RpcSwBusy,
                        ErrorCodes.SwBusy,
                        "GetProcessID() COM call rejected or busy: " + ex.Message,
                        errData);
                }
                throw new RpcException(
                    ErrorCodes.RpcComError,
                    ErrorCodes.ComError,
                    "GetProcessID() COM call failed: " + ex.Message,
                    errData);
            }

            if (actualPid != targetPid)
            {
                handle.Dispose();
                Dictionary<string, object> mismatch = new Dictionary<string, object>();
                mismatch["expected_pid"] = targetPid;
                mismatch["actual_pid"] = actualPid;
                mismatch["rot_moniker"] = matchedMoniker;
                throw new RpcException(
                    ErrorCodes.RpcSwTargetPidMismatch,
                    ErrorCodes.SwTargetPidMismatch,
                    "Bound SolidWorks COM object PID (" + actualPid + ") does not match requested PID (" + targetPid + ").",
                    mismatch);
            }

            return handle;
        }

        private static object TryGetFromRot(int targetPid, out string matchedMoniker)
        {
            matchedMoniker = null;
            IRunningObjectTable rot = null;
            IEnumMoniker enumMoniker = null;
            IBindCtx bindCtx = null;

            string expectedA = "SolidWorks_PID_" + targetPid.ToString(CultureInfo.InvariantCulture);
            string expectedB = "!SolidWorks_PID_" + targetPid.ToString(CultureInfo.InvariantCulture);

            try
            {
                int hrRot = GetRunningObjectTable(0, out rot);
                int hrCtx = CreateBindCtx(0, out bindCtx);
                if (hrRot != 0 || hrCtx != 0 || rot == null || bindCtx == null)
                {
                    return null;
                }

                rot.EnumRunning(out enumMoniker);
                if (enumMoniker == null) return null;

                IMoniker[] monikers = new IMoniker[1];
                while (enumMoniker.Next(1, monikers, IntPtr.Zero) == 0)
                {
                    IMoniker moniker = monikers[0];
                    if (moniker == null) continue;
                    try
                    {
                        string displayName;
                        moniker.GetDisplayName(bindCtx, null, out displayName);
                        if (string.IsNullOrEmpty(displayName)) continue;

                        string trimmed = displayName.Trim();
                        if (!string.Equals(trimmed, expectedA, StringComparison.OrdinalIgnoreCase) &&
                            !string.Equals(trimmed, expectedB, StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }

                        object comObj;
                        int hrGet = rot.GetObject(moniker, out comObj);
                        if (hrGet == 0 && comObj != null)
                        {
                            matchedMoniker = trimmed;
                            return comObj;
                        }
                    }
                    catch
                    {
                    }
                    finally
                    {
                        ComDispatch.SafeRelease(moniker);
                    }
                }
            }
            finally
            {
                ComDispatch.SafeRelease(enumMoniker);
                ComDispatch.SafeRelease(bindCtx);
                ComDispatch.SafeRelease(rot);
            }

            return null;
        }
    }
}

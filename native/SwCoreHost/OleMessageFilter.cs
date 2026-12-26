// SwCoreHost - Native OLE COM IMessageFilter for STA call retry and busy detection.
// Handles SERVERCALL_RETRYLATER / SERVERCALL_REJECTED and PENDINGMSG_WAITDEFPROCESS.

using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Threading;

namespace SwCoreHost
{
    [ComImport]
    [Guid("00000016-0000-0000-C000-000000000046")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IOleMessageFilter
    {
        [PreserveSig]
        int HandleInComingCall(
            int dwCallType,
            IntPtr hTaskCaller,
            int dwTickCount,
            IntPtr lpInterfaceInfo);

        [PreserveSig]
        int RetryRejectedCall(
            IntPtr hTaskCallee,
            int dwTickCount,
            int dwRejectType);

        [PreserveSig]
        int MessagePending(
            IntPtr hTaskCallee,
            int dwTickCount,
            int dwPendingType);
    }

    internal sealed class OleMessageFilter : IOleMessageFilter
    {
        public const int SERVERCALL_ISHANDLED = 0;
        public const int SERVERCALL_REJECTED = 1;
        public const int SERVERCALL_RETRYLATER = 2;
        public const int PENDINGMSG_WAITDEFPROCESS = 2;

        private const int DefaultRetryBudgetMs = 8000;
        private const int MaxRetriesPerCall = 16;
        private readonly int _retryBudgetMs;
        private int _retryCount;
        private int _rejectedCount;
        private int _pendingCount;
        private int _currentCallRetries;
        private int _lastTickCount = -1;

        public int RetryCount { get { return _retryCount; } }
        public int RejectedCount { get { return _rejectedCount; } }
        public int PendingCount { get { return _pendingCount; } }

        public OleMessageFilter()
            : this(DefaultRetryBudgetMs)
        {
        }

        public OleMessageFilter(int retryBudgetMs)
        {
            _retryBudgetMs = retryBudgetMs > 0 ? retryBudgetMs : DefaultRetryBudgetMs;
        }

        [DllImport("ole32.dll")]
        private static extern int CoRegisterMessageFilter(
            IOleMessageFilter newFilter,
            out IOleMessageFilter oldFilter);

        public static int Register(OleMessageFilter filter, out IOleMessageFilter previousFilter)
        {
            return CoRegisterMessageFilter(filter, out previousFilter);
        }

        public static int Revoke(IOleMessageFilter previousFilter)
        {
            IOleMessageFilter ignored;
            return CoRegisterMessageFilter(previousFilter, out ignored);
        }

        int IOleMessageFilter.HandleInComingCall(
            int dwCallType,
            IntPtr hTaskCaller,
            int dwTickCount,
            IntPtr lpInterfaceInfo)
        {
            return SERVERCALL_ISHANDLED;
        }

        int IOleMessageFilter.RetryRejectedCall(
            IntPtr hTaskCallee,
            int dwTickCount,
            int dwRejectType)
        {
            if (dwRejectType == SERVERCALL_RETRYLATER)
            {
                if (dwTickCount > _retryBudgetMs)
                {
                    _currentCallRetries = 0;
                    _lastTickCount = -1;
                    return -1;
                }
                if (dwTickCount == 0 || dwTickCount < _lastTickCount)
                {
                    _currentCallRetries = 0;
                }
                _lastTickCount = dwTickCount;

                _currentCallRetries++;
                if (_currentCallRetries > MaxRetriesPerCall)
                {
                    return -1;
                }

                Interlocked.Increment(ref _retryCount);
                // Exponential backoff per call: 100ms, 200ms, 400ms, 800ms (capped at 1000ms)
                int delayMs = 100 << Math.Min(_currentCallRetries - 1, 3);
                if (delayMs > 1000) delayMs = 1000;
                return delayMs;
            }
            if (dwRejectType == SERVERCALL_REJECTED)
            {
                _currentCallRetries = 0;
                _lastTickCount = -1;
                Interlocked.Increment(ref _rejectedCount);
                return -1;
            }
            return -1;
        }

        int IOleMessageFilter.MessagePending(
            IntPtr hTaskCallee,
            int dwTickCount,
            int dwPendingType)
        {
            Interlocked.Increment(ref _pendingCount);
            return PENDINGMSG_WAITDEFPROCESS;
        }

        public Dictionary<string, object> RunBackoffSelfTest()
        {
            OleMessageFilter probe = new OleMessageFilter(_retryBudgetMs);
            IOleMessageFilter mf = probe;
            int d1 = mf.RetryRejectedCall(IntPtr.Zero, 0, SERVERCALL_RETRYLATER);
            int d2 = mf.RetryRejectedCall(IntPtr.Zero, 100, SERVERCALL_RETRYLATER);
            int d3 = mf.RetryRejectedCall(IntPtr.Zero, 300, SERVERCALL_RETRYLATER);
            // Verify per-call retry reset when a new call begins (dwTickCount == 0 or < lastTickCount)
            int dReset = mf.RetryRejectedCall(IntPtr.Zero, 0, SERVERCALL_RETRYLATER);
            int dReset2 = mf.RetryRejectedCall(IntPtr.Zero, 100, SERVERCALL_RETRYLATER);
            int dExpired = mf.RetryRejectedCall(IntPtr.Zero, _retryBudgetMs + 500, SERVERCALL_RETRYLATER);
            int dRejected = mf.RetryRejectedCall(IntPtr.Zero, 50, SERVERCALL_REJECTED);
            int pendingRes = mf.MessagePending(IntPtr.Zero, 50, 0);

            // Verify MaxRetriesPerCall cap
            OleMessageFilter capProbe = new OleMessageFilter(_retryBudgetMs);
            IOleMessageFilter capMf = capProbe;
            int lastCapResult = 0;
            for (int i = 0; i <= MaxRetriesPerCall; i++)
            {
                lastCapResult = capMf.RetryRejectedCall(IntPtr.Zero, i * 10, SERVERCALL_RETRYLATER);
            }

            Dictionary<string, object> res = new Dictionary<string, object>();
            res["retry_backoff_ms"] = new int[] { d1, d2, d3 };
            res["reset_backoff_ms"] = new int[] { dReset, dReset2 };
            res["max_retries_exceeded_result"] = lastCapResult;
            res["budget_exceeded_result"] = dExpired;
            res["rejected_result"] = dRejected;
            res["pending_result"] = pendingRes;
            res["passed"] = (d1 == 100 && d2 == 200 && d3 == 400
                && dReset == 100 && dReset2 == 200
                && lastCapResult == -1
                && dExpired == -1 && dRejected == -1
                && pendingRes == PENDINGMSG_WAITDEFPROCESS);
            return res;
        }
    }
}

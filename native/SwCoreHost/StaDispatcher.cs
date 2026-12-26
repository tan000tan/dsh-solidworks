// SwCoreHost - Dedicated STA worker thread with blocking queue and Win32 message pump.
// Guarantees all COM operations execute strictly serially on one STA thread.

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Threading;

namespace SwCoreHost
{
    internal sealed class StaDispatcher : IDisposable
    {
        private sealed class WorkItem
        {
            public Action Action;
            public Exception Error;
            public ManualResetEventSlim Done;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct NativeMsg
        {
            public IntPtr hwnd;
            public uint message;
            public IntPtr wParam;
            public IntPtr lParam;
            public uint time;
            public int ptX;
            public int ptY;
        }

        [DllImport("user32.dll")]
        private static extern uint MsgWaitForMultipleObjects(
            uint nCount,
            IntPtr[] pHandles,
            bool bWaitAll,
            uint dwMilliseconds,
            uint dwWakeMask);

        [DllImport("user32.dll")]
        private static extern bool PeekMessage(
            out NativeMsg lpMsg,
            IntPtr hWnd,
            uint wMsgFilterMin,
            uint wMsgFilterMax,
            uint wRemoveMsg);

        [DllImport("user32.dll")]
        private static extern bool TranslateMessage(ref NativeMsg lpMsg);

        [DllImport("user32.dll")]
        private static extern IntPtr DispatchMessage(ref NativeMsg lpMsg);

        private const uint QS_ALLINPUT = 0x04FF;
        private const uint PM_REMOVE = 0x0001;

        private readonly ConcurrentQueue<WorkItem> _queue = new ConcurrentQueue<WorkItem>();
        private readonly object _queueLock = new object();
        private readonly AutoResetEvent _signal = new AutoResetEvent(false);
        private readonly ManualResetEventSlim _ready = new ManualResetEventSlim(false);
        private readonly Thread _thread;
        private volatile bool _stopping;
        private bool _disposed;

        private OleMessageFilter _messageFilter;
        private IOleMessageFilter _previousFilter;

        public int StaThreadId { get; private set; }
        public bool IsStaApartment { get; private set; }
        public bool MessageFilterRegistered { get; private set; }
        public int MessageFilterRegisterHResult { get; private set; }
        public int MessageFilterRetryCount { get { return _messageFilter != null ? _messageFilter.RetryCount : 0; } }
        public int MessageFilterRejectedCount { get { return _messageFilter != null ? _messageFilter.RejectedCount : 0; } }
        public int MessageFilterPendingCount { get { return _messageFilter != null ? _messageFilter.PendingCount : 0; } }

        public StaDispatcher()
        {
            _thread = new Thread(ThreadLoop);
            _thread.Name = "SwCoreHost-STA-Dispatcher";
            _thread.IsBackground = true;
            _thread.SetApartmentState(ApartmentState.STA);
            _thread.Start();
            _ready.Wait();
        }

        private void ThreadLoop()
        {
            StaThreadId = Thread.CurrentThread.ManagedThreadId;
            IsStaApartment = (Thread.CurrentThread.GetApartmentState() == ApartmentState.STA);

            _messageFilter = new OleMessageFilter();
            MessageFilterRegisterHResult = OleMessageFilter.Register(_messageFilter, out _previousFilter);
            MessageFilterRegistered = (MessageFilterRegisterHResult == 0);
            _ready.Set();

            bool addedRef = false;
            Microsoft.Win32.SafeHandles.SafeWaitHandle waitHandle = _signal.SafeWaitHandle;

            try
            {
                waitHandle.DangerousAddRef(ref addedRef);
                IntPtr[] handles = new IntPtr[] { waitHandle.DangerousGetHandle() };

                while (!_stopping)
                {
                    DrainQueue();
                    if (_stopping) break;

                    MsgWaitForMultipleObjects(1, handles, false, 50, QS_ALLINPUT);
                    PumpDoEvents();
                }

                // Graceful final drain before revoking COM message filter
                DrainQueue();
                PumpDoEvents();
            }
            finally
            {
                FailRemainingQueue(new ObjectDisposedException("StaDispatcher"));
                if (addedRef)
                {
                    waitHandle.DangerousRelease();
                }
                if (MessageFilterRegistered)
                {
                    try
                    {
                        OleMessageFilter.Revoke(_previousFilter);
                    }
                    catch
                    {
                    }
                }
            }
        }

        private void DrainQueue()
        {
            WorkItem item;
            while (_queue.TryDequeue(out item))
            {
                try
                {
                    item.Action();
                }
                catch (Exception ex)
                {
                    item.Error = ex;
                }
                finally
                {
                    item.Done.Set();
                }
                PumpDoEvents();
            }
        }

        private void FailRemainingQueue(Exception error)
        {
            WorkItem item;
            while (_queue.TryDequeue(out item))
            {
                item.Error = error;
                try
                {
                    item.Done.Set();
                }
                catch
                {
                }
            }
        }

        public static void PumpDoEvents()
        {
            NativeMsg msg;
            while (PeekMessage(out msg, IntPtr.Zero, 0, 0, PM_REMOVE))
            {
                TranslateMessage(ref msg);
                DispatchMessage(ref msg);
            }
        }

        public T Invoke<T>(Func<T> func)
        {
            if (_stopping || _disposed)
            {
                throw new ObjectDisposedException("StaDispatcher");
            }

            // Re-entrant execution on the STA thread itself
            if (Thread.CurrentThread.ManagedThreadId == StaThreadId)
            {
                return func();
            }

            T result = default(T);
            using (ManualResetEventSlim done = new ManualResetEventSlim(false))
            {
                WorkItem item = new WorkItem();
                item.Action = delegate { result = func(); };
                item.Done = done;

                lock (_queueLock)
                {
                    if (_stopping || _disposed)
                    {
                        throw new ObjectDisposedException("StaDispatcher");
                    }
                    _queue.Enqueue(item);
                }

                try
                {
                    _signal.Set();
                }
                catch (ObjectDisposedException)
                {
                }

                done.Wait();

                if (item.Error != null)
                {
                    throw item.Error;
                }
            }
            return result;
        }

        public void Invoke(Action action)
        {
            Invoke<int>(delegate
            {
                action();
                return 0;
            });
        }

        public Dictionary<string, object> RunMessageFilterSelfTest()
        {
            return Invoke(delegate
            {
                return _messageFilter.RunBackoffSelfTest();
            });
        }

        public void Dispose()
        {
            lock (_queueLock)
            {
                if (_disposed) return;
                _disposed = true;
                _stopping = true;
            }

            try
            {
                _signal.Set();
            }
            catch
            {
            }

            bool threadExited = true;
            if (_thread != null && _thread.IsAlive && Thread.CurrentThread.ManagedThreadId != StaThreadId)
            {
                threadExited = _thread.Join(2500);
            }

            FailRemainingQueue(new ObjectDisposedException("StaDispatcher"));

            if (threadExited)
            {
                try { _signal.Dispose(); } catch { }
            }
            try { _ready.Dispose(); } catch { }
        }
    }
}

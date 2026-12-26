// SwCoreHost - Production entry point (.NET Framework 4.8, NoPIA / pure IDispatch).
// CLI options:
//   --pipe <pipe_name>     Named pipe identifier (default: dsh_sw_core)
//   --parent-pid <pid>     Parent process watchdog (polls every 250ms, exits <= 1s after parent death)
//   --self-check           Zero-SolidWorks offline self-check (STA, IMessageFilter, Win32 probe, loopback ping)

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

#if NOPIA
using SldWorksApi = SolidWorks.Interop.sldworks;
#endif

namespace SwCoreHost
{
    internal sealed class SingleInstanceGuard : IDisposable
    {
        private Mutex _mutex;
        public bool Acquired { get; private set; }

        public SingleInstanceGuard(string pipeName)
        {
            bool createdNew;
            _mutex = new Mutex(true, "Local\\SwCoreHost_Mutex_" + pipeName, out createdNew);
            Acquired = createdNew;
        }

        public void Dispose()
        {
            if (_mutex != null)
            {
                if (Acquired)
                {
                    try { _mutex.ReleaseMutex(); } catch { }
                }
                try { _mutex.Dispose(); } catch { }
                _mutex = null;
            }
        }
    }

    internal static class ParentProcessWatchdog
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, uint dwProcessId);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        private const uint SYNCHRONIZE = 0x00100000;
        private const uint WAIT_TIMEOUT = 0x00000102;

        public static bool IsProcessAlive(int pid)
        {
            if (pid <= 0) return false;
            IntPtr hProc = OpenProcess(SYNCHRONIZE, false, (uint)pid);
            if (hProc != IntPtr.Zero)
            {
                try
                {
                    uint state = WaitForSingleObject(hProc, 0);
                    return state == WAIT_TIMEOUT;
                }
                finally
                {
                    CloseHandle(hProc);
                }
            }

            try
            {
                using (Process p = Process.GetProcessById(pid))
                {
                    return !p.HasExited;
                }
            }
            catch
            {
                return false;
            }
        }

        public static Thread StartMonitor(int parentPid, ManualResetEventSlim exitEvent, CancellationToken stopToken)
        {
            Thread t = new Thread(delegate()
            {
                while (!stopToken.IsCancellationRequested)
                {
                    if (!IsProcessAlive(parentPid))
                    {
                        exitEvent.Set();
                        return;
                    }
                    stopToken.WaitHandle.WaitOne(250);
                }
            });
            t.Name = "SwCoreHost-ParentWatchdog";
            t.IsBackground = true;
            t.Start();
            return t;
        }
    }

    internal static class Program
    {
        public static string HostBuildMode
        {
            get
            {
#if NOPIA
                return "nopia";
#else
                return "idispatch";
#endif
            }
        }

        [STAThread]
        private static int Main(string[] args)
        {
            try { Console.OutputEncoding = new UTF8Encoding(false); } catch { }

            string pipeName = "dsh_sw_core";
            int parentPid = 0;
            bool selfCheck = false;

            for (int i = 0; i < args.Length; i++)
            {
                string arg = args[i];
                if (string.Equals(arg, "--self-check", StringComparison.OrdinalIgnoreCase))
                {
                    selfCheck = true;
                }
                else if (string.Equals(arg, "--pipe", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                {
                    pipeName = args[++i];
                }
                else if (string.Equals(arg, "--parent-pid", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                {
                    int parsed;
                    if (int.TryParse(args[++i], out parsed) && parsed > 0)
                    {
                        parentPid = parsed;
                    }
                }
            }

            if (selfCheck)
            {
                return RunSelfCheck();
            }

            return RunServer(pipeName, parentPid);
        }

        private static int RunServer(string pipeName, int parentPid)
        {
            JavaScriptSerializer serializer = ProtocolSerializer.CreateSerializer();

            using (SingleInstanceGuard guard = new SingleInstanceGuard(pipeName))
            {
                if (!guard.Acquired)
                {
                    Dictionary<string, object> err = new Dictionary<string, object>();
                    err["ok"] = false;
                    err["error"] = "INSTANCE_ALREADY_RUNNING";
                    err["pipe"] = pipeName;
                    Console.Error.WriteLine(ProtocolSerializer.SerializeSingleLine(serializer, err));
                    Console.Error.Flush();
                    return 2;
                }

                ManualResetEventSlim exitEvent = new ManualResetEventSlim(false);
                CancellationTokenSource watchdogCts = new CancellationTokenSource();

                try
                {
                    Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e)
                    {
                        e.Cancel = true;
                        exitEvent.Set();
                    };
                }
                catch
                {
                    // Headless/detached process without an attached Win32 console
                }

                try
                {
                    using (StaDispatcher sta = new StaDispatcher())
                    using (PipeServer server = new PipeServer(pipeName, sta, delegate { exitEvent.Set(); }))
                    {
                        server.Start();

                        if (parentPid > 0)
                        {
                            ParentProcessWatchdog.StartMonitor(parentPid, exitEvent, watchdogCts.Token);
                        }

                        Dictionary<string, object> readyPayload = new Dictionary<string, object>();
                        readyPayload["status"] = "ready";
                        readyPayload["pipe"] = pipeName;
                        readyPayload["pid"] = Process.GetCurrentProcess().Id;
                        readyPayload["parent_pid"] = parentPid > 0 ? (object)parentPid : null;
                        readyPayload["host_mode"] = HostBuildMode;
                        readyPayload["sta_thread_id"] = sta.StaThreadId;
                        readyPayload["message_filter_registered"] = sta.MessageFilterRegistered;
                        readyPayload["acl"] = server.AclSummary;

                        Console.WriteLine("READY " + ProtocolSerializer.SerializeSingleLine(serializer, readyPayload));
                        Console.Out.Flush();

                        exitEvent.Wait();
                    }
                }
                finally
                {
                    watchdogCts.Cancel();
                    watchdogCts.Dispose();
                    exitEvent.Dispose();
                }
            }

            return 0;
        }

        private static int RunSelfCheck()
        {
            Stopwatch totalWatch = Stopwatch.StartNew();
            JavaScriptSerializer serializer = ProtocolSerializer.CreateSerializer();
            string checkPipe = "dsh_sw_core_selfcheck_" + Process.GetCurrentProcess().Id + "_" + Guid.NewGuid().ToString("N").Substring(0, 8);

            Dictionary<string, object> report = new Dictionary<string, object>();
            report["host_mode"] = HostBuildMode;
            report["pid"] = Process.GetCurrentProcess().Id;
            report["is_64bit"] = System.Environment.Is64BitProcess;
            report["clr_version"] = System.Environment.Version.ToString();

            // 1. Verify zero external SolidWorks.Interop assembly references
            AssemblyName[] refs = Assembly.GetExecutingAssembly().GetReferencedAssemblies();
            List<string> refNames = new List<string>();
            int externalSwInteropCount = 0;
            for (int i = 0; i < refs.Length; i++)
            {
                string name = refs[i].Name;
                refNames.Add(name);
                if (name.IndexOf("SolidWorks.Interop", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    externalSwInteropCount++;
                }
            }
            report["referenced_assemblies"] = refNames;
            report["external_sw_interop_refs"] = externalSwInteropCount;

#if NOPIA
            bool embeddedInHost = string.Equals(
                typeof(SldWorksApi.ISldWorks).Assembly.GetName().Name,
                Assembly.GetExecutingAssembly().GetName().Name,
                StringComparison.OrdinalIgnoreCase);
            report["nopia_embedded"] = embeddedInHost;
#else
            report["nopia_embedded"] = false;
#endif

            bool staOk = false;
            bool mfOk = false;
            bool mfSelfTestOk = false;
            bool winProbeOk = false;
            bool loopbackPingOk = false;
            double loopbackPingMs = 0.0;

            using (StaDispatcher sta = new StaDispatcher())
            {
                staOk = sta.IsStaApartment;
                mfOk = sta.MessageFilterRegistered;
                Dictionary<string, object> mfTest = sta.RunMessageFilterSelfTest();
                mfSelfTestOk = (bool)mfTest["passed"];
                report["sta_thread"] = staOk;
                report["sta_thread_id"] = sta.StaThreadId;
                report["message_filter_registered"] = mfOk;
                report["message_filter_hr"] = sta.MessageFilterRegisterHResult;
                report["message_filter_self_test"] = mfTest;

                Dictionary<string, object> winScan = sta.Invoke(delegate
                {
                    return Win32WindowGuard.ScanSolidWorksWindows();
                });
                Dictionary<string, object> modalSynthetic = Win32WindowGuard.RunSyntheticModalSelfTest();
                winProbeOk = (bool)modalSynthetic["passed"];
                report["win32_probe"] = winScan;
                report["modal_guard_self_test"] = modalSynthetic;

                using (PipeServer server = new PipeServer(checkPipe, sta, null))
                {
                    server.Start();
                    report["acl"] = server.AclSummary;

                    UTF8Encoding utf8NoBom = new UTF8Encoding(false);
                    using (NamedPipeClientStream client = new NamedPipeClientStream(".", checkPipe, PipeDirection.InOut, PipeOptions.None))
                    {
                        client.Connect(3000);
                        using (StreamReader reader = new StreamReader(client, utf8NoBom, false, 4096, true))
                        using (StreamWriter writer = new StreamWriter(client, utf8NoBom, 4096, true))
                        {
                            writer.AutoFlush = true;
                            Stopwatch pingWatch = Stopwatch.StartNew();
                            writer.WriteLine("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"ping\"}");
                            string respLine = reader.ReadLine();
                            pingWatch.Stop();
                            loopbackPingMs = Math.Round(pingWatch.Elapsed.TotalMilliseconds, 4);

                            if (!string.IsNullOrEmpty(respLine))
                            {
                                Dictionary<string, object> resp = serializer.Deserialize<Dictionary<string, object>>(respLine);
                                Dictionary<string, object> res = resp != null && resp.ContainsKey("result")
                                    ? resp["result"] as Dictionary<string, object>
                                    : null;
                                loopbackPingOk = (res != null && res.ContainsKey("pong") && (bool)res["pong"]);
                            }
                        }
                    }
                }
            }

            totalWatch.Stop();
            bool allOk = (externalSwInteropCount == 0) && staOk && mfOk && mfSelfTestOk && winProbeOk && loopbackPingOk;
            report["loopback_ping_ok"] = loopbackPingOk;
            report["loopback_ping_ms"] = loopbackPingMs;
            report["elapsed_ms"] = Math.Round(totalWatch.Elapsed.TotalMilliseconds, 3);
            report["status"] = allOk ? "ok" : "error";

            Console.WriteLine(ProtocolSerializer.SerializeSingleLine(serializer, report));
            Console.Out.Flush();
            return allOk ? 0 : 1;
        }
    }
}

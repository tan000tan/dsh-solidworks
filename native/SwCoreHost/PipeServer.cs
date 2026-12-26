// SwCoreHost - Persistent ACL-hardened Named Pipe JSON-RPC 2.0 server.
// ACL iron law: Disable inheritance -> Allow CurrentUserSID (FullControl) + Deny NetworkSid ONLY (NEVER Deny Everyone).

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace SwCoreHost
{
    internal sealed class PipeServer : IDisposable
    {
        private const int MaxLineBytes = 32 * 1024 * 1024;

        private readonly string _pipeName;
        private readonly StaDispatcher _sta;
        private readonly Action _onShutdownRequested;
        private readonly Stopwatch _uptime = Stopwatch.StartNew();
        private readonly CancellationTokenSource _cts = new CancellationTokenSource();
        private readonly PipeSecurity _pipeSecurity;
        private volatile NamedPipeServerStream _activePipe;
        private Thread _acceptThread;
        private long _requestCount;
        private bool _disposed;

        public string PipeName { get { return _pipeName; } }
        public Dictionary<string, object> AclSummary { get; private set; }

        public PipeServer(string pipeName, StaDispatcher sta, Action onShutdownRequested)
        {
            _pipeName = pipeName;
            _sta = sta;
            _onShutdownRequested = onShutdownRequested;
            _pipeSecurity = BuildStrictCurrentUserAcl();
        }

        private PipeSecurity BuildStrictCurrentUserAcl()
        {
            PipeSecurity ps = new PipeSecurity();
            WindowsIdentity current = WindowsIdentity.GetCurrent();
            SecurityIdentifier currentUserSid = current.User;
            SecurityIdentifier networkSid = new SecurityIdentifier(WellKnownSidType.NetworkSid, null);

            // Disable DACL inheritance; allow only CurrentUser and deny NetworkSid (never Deny Everyone).
            ps.SetAccessRuleProtection(true, false);
            ps.AddAccessRule(new PipeAccessRule(currentUserSid, PipeAccessRights.FullControl, AccessControlType.Allow));
            ps.AddAccessRule(new PipeAccessRule(networkSid, PipeAccessRights.FullControl, AccessControlType.Deny));

            AclSummary = new Dictionary<string, object>();
            AclSummary["inheritance_disabled"] = true;
            AclSummary["allowed_sid"] = currentUserSid.Value;
            AclSummary["denied_sids"] = new string[] { networkSid.Value };
            return ps;
        }

        public void Start()
        {
            _acceptThread = new Thread(AcceptLoop);
            _acceptThread.Name = "SwCoreHost-PipeAccept";
            _acceptThread.IsBackground = true;
            _acceptThread.Start();
        }

        private void AcceptLoop()
        {
            while (!_cts.IsCancellationRequested)
            {
                NamedPipeServerStream server = null;
                try
                {
                    server = new NamedPipeServerStream(
                        _pipeName,
                        PipeDirection.InOut,
                        4,
                        PipeTransmissionMode.Byte,
                        PipeOptions.Asynchronous,
                        65536,
                        65536,
                        _pipeSecurity);
                    _activePipe = server;

                    IAsyncResult ar = server.BeginWaitForConnection(null, null);
                    int signaled = WaitHandle.WaitAny(new WaitHandle[] { ar.AsyncWaitHandle, _cts.Token.WaitHandle });
                    if (signaled != 0)
                    {
                        server.Dispose();
                        break;
                    }
                    server.EndWaitForConnection(ar);
                    HandleClient(server);
                }
                catch (ObjectDisposedException)
                {
                    if (_cts.IsCancellationRequested) break;
                }
                catch (IOException)
                {
                    // Client disconnected; loop back to accept next connection
                }
                catch (Exception)
                {
                    if (_cts.IsCancellationRequested) break;
                    Thread.Sleep(100);
                }
                finally
                {
                    _activePipe = null;
                    if (server != null)
                    {
                        try { server.Dispose(); } catch { }
                    }
                }
            }
        }

        private sealed class BoundedUtf8LineReader
        {
            private readonly Stream _stream;
            private readonly UTF8Encoding _encoding;
            private readonly int _maxBytes;
            private readonly byte[] _buf = new byte[65536];
            private int _pos;
            private int _len;

            public BoundedUtf8LineReader(Stream stream, UTF8Encoding encoding, int maxBytes)
            {
                _stream = stream;
                _encoding = encoding;
                _maxBytes = maxBytes;
            }

            public string ReadLine(out bool lineTooLong)
            {
                lineTooLong = false;
                using (MemoryStream ms = new MemoryStream())
                {
                    while (true)
                    {
                        if (_pos >= _len)
                        {
                            _pos = 0;
                            _len = _stream.Read(_buf, 0, _buf.Length);
                            if (_len == 0)
                            {
                                if (ms.Length == 0) return null;
                                return DecodeTrimmedCr(ms);
                            }
                        }

                        int nlIdx = -1;
                        for (int i = _pos; i < _len; i++)
                        {
                            if (_buf[i] == (byte)'\n')
                            {
                                nlIdx = i;
                                break;
                            }
                        }

                        if (nlIdx >= 0)
                        {
                            int count = nlIdx - _pos;
                            if (ms.Length + count > _maxBytes)
                            {
                                _pos = nlIdx + 1;
                                lineTooLong = true;
                                return null;
                            }
                            if (count > 0)
                            {
                                ms.Write(_buf, _pos, count);
                            }
                            _pos = nlIdx + 1;
                            return DecodeTrimmedCr(ms);
                        }
                        else
                        {
                            int count = _len - _pos;
                            if (ms.Length + count > _maxBytes)
                            {
                                _pos = _len;
                                lineTooLong = true;
                                return null;
                            }
                            ms.Write(_buf, _pos, count);
                            _pos = _len;
                        }
                    }
                }
            }

            private string DecodeTrimmedCr(MemoryStream ms)
            {
                byte[] raw = ms.GetBuffer();
                int len = (int)ms.Length;
                if (len > 0 && raw[len - 1] == (byte)'\r')
                {
                    len--;
                }
                return len == 0 ? "" : _encoding.GetString(raw, 0, len);
            }
        }

        private void HandleClient(NamedPipeServerStream pipe)
        {
            JavaScriptSerializer serializer = ProtocolSerializer.CreateSerializer();
            UTF8Encoding utf8NoBom = new UTF8Encoding(false);
            BoundedUtf8LineReader reader = new BoundedUtf8LineReader(pipe, utf8NoBom, MaxLineBytes);

            using (StreamWriter writer = new StreamWriter(pipe, utf8NoBom, 65536, true))
            {
                writer.AutoFlush = true;

                while (!_cts.IsCancellationRequested && pipe.IsConnected)
                {
                    string line;
                    bool lineTooLong;
                    try
                    {
                        line = reader.ReadLine(out lineTooLong);
                    }
                    catch (IOException)
                    {
                        break;
                    }
                    catch (ObjectDisposedException)
                    {
                        break;
                    }

                    if (lineTooLong)
                    {
                        Dictionary<string, object> errResp = ProtocolSerializer.BuildError(
                            null,
                            ErrorCodes.RpcInvalidRequest,
                            ErrorCodes.InvalidParams,
                            "Request line exceeds maximum allowed size of 32 MB.",
                            null);
                        try
                        {
                            writer.WriteLine(ProtocolSerializer.SerializeSingleLine(serializer, errResp));
                            writer.Flush();
                        }
                        catch (IOException)
                        {
                        }
                        catch (ObjectDisposedException)
                        {
                        }
                        break;
                    }

                    if (line == null) break;
                    if (line.Length == 0) continue;

                    Interlocked.Increment(ref _requestCount);

                    bool shutdownAfterReply = false;
                    Dictionary<string, object> response = DispatchLine(serializer, line, out shutdownAfterReply);
                    string payload = ProtocolSerializer.SerializeSingleLine(serializer, response);

                    try
                    {
                        writer.WriteLine(payload);
                        writer.Flush();
                    }
                    catch (IOException)
                    {
                        break;
                    }
                    catch (ObjectDisposedException)
                    {
                        break;
                    }

                    if (shutdownAfterReply)
                    {
                        if (_onShutdownRequested != null)
                        {
                            _onShutdownRequested();
                        }
                        break;
                    }
                }
            }
        }

        private Dictionary<string, object> DispatchLine(
            JavaScriptSerializer serializer,
            string rawLine,
            out bool shutdownAfterReply)
        {
            shutdownAfterReply = false;
            object reqId = null;

            try
            {
                RpcRequest req = ProtocolSerializer.ParseRequest(serializer, rawLine);
                reqId = req.Id;
                string method = req.Method;

                if (string.Equals(method, "ping", StringComparison.Ordinal) ||
                    string.Equals(method, "host.ping", StringComparison.Ordinal))
                {
                    Dictionary<string, object> res = new Dictionary<string, object>();
                    res["ok"] = true;
                    res["pong"] = true;
                    res["pid"] = Process.GetCurrentProcess().Id;
                    res["sta_thread_id"] = _sta.StaThreadId;
                    res["host_mode"] = Program.HostBuildMode;
                    res["ticks"] = Stopwatch.GetTimestamp();
                    return ProtocolSerializer.BuildSuccess(reqId, res);
                }

                if (string.Equals(method, "health", StringComparison.Ordinal) ||
                    string.Equals(method, "host.health", StringComparison.Ordinal))
                {
                    Dictionary<string, object> res = new Dictionary<string, object>();
                    res["ok"] = true;
                    res["status"] = "ok";
                    res["pid"] = Process.GetCurrentProcess().Id;
                    res["host_mode"] = Program.HostBuildMode;
                    res["is_64bit"] = System.Environment.Is64BitProcess;
                    res["uptime_ms"] = Math.Round(_uptime.Elapsed.TotalMilliseconds, 3);
                    res["requests_served"] = Interlocked.Read(ref _requestCount);
                    res["sta_thread_id"] = _sta.StaThreadId;
                    res["sta_apartment"] = _sta.IsStaApartment;
                    res["message_filter_registered"] = _sta.MessageFilterRegistered;
                    res["message_filter_retry_count"] = _sta.MessageFilterRetryCount;
                    res["message_filter_rejected_count"] = _sta.MessageFilterRejectedCount;
                    res["message_filter_pending_count"] = _sta.MessageFilterPendingCount;
                    res["acl"] = AclSummary;
                    return ProtocolSerializer.BuildSuccess(reqId, res);
                }

                if (string.Equals(method, "shutdown", StringComparison.Ordinal) ||
                    string.Equals(method, "host.shutdown", StringComparison.Ordinal))
                {
                    shutdownAfterReply = true;
                    Dictionary<string, object> res = new Dictionary<string, object>();
                    res["ok"] = true;
                    res["shutting_down"] = true;
                    res["pid"] = Process.GetCurrentProcess().Id;
                    return ProtocolSerializer.BuildSuccess(reqId, res);
                }

                if (string.Equals(method, "probe_instances", StringComparison.Ordinal) ||
                    string.Equals(method, "host.listInstances", StringComparison.Ordinal))
                {
                    Dictionary<string, object> result = _sta.Invoke(delegate
                    {
                        return ComOperations.ProbeInstances(req.Params);
                    });
                    return ProtocolSerializer.BuildSuccess(reqId, result);
                }

                if (string.Equals(method, "bind_instance", StringComparison.Ordinal) ||
                    string.Equals(method, "host.bindInstance", StringComparison.Ordinal))
                {
                    Dictionary<string, object> result = _sta.Invoke(delegate
                    {
                        return ComOperations.BindInstance(req.Params);
                    });
                    return ProtocolSerializer.BuildSuccess(reqId, result);
                }

                if (string.Equals(method, "document_units", StringComparison.Ordinal))
                {
                    Dictionary<string, object> result = _sta.Invoke(delegate
                    {
                        return ComOperations.DocumentUnits(req.Params);
                    });
                    return ProtocolSerializer.BuildSuccess(reqId, result);
                }

                if (string.Equals(method, "query_brep_edges", StringComparison.Ordinal))
                {
                    Dictionary<string, object> result = _sta.Invoke(delegate
                    {
                        return ComOperations.QueryBrepEdges(req.Params);
                    });
                    return ProtocolSerializer.BuildSuccess(reqId, result);
                }

                if (string.Equals(method, "edge_flange", StringComparison.Ordinal))
                {
                    Dictionary<string, object> result = _sta.Invoke(delegate
                    {
                        return ComOperations.EdgeFlange(req.Params);
                    });
                    return ProtocolSerializer.BuildSuccess(reqId, result);
                }

                if (string.Equals(method, "export_tessellation", StringComparison.Ordinal))
                {
                    Dictionary<string, object> result = _sta.Invoke(delegate
                    {
                        return ComOperations.ExportTessellation(req.Params);
                    });
                    return ProtocolSerializer.BuildSuccess(reqId, result);
                }

                return ProtocolSerializer.BuildError(
                    reqId,
                    ErrorCodes.RpcMethodNotFound,
                    ErrorCodes.MethodNotFound,
                    "Method not found: " + method,
                    null);
            }
            catch (RpcException rpcEx)
            {
                return ProtocolSerializer.BuildError(reqId, rpcEx.RpcCode, rpcEx.ErrorCode, rpcEx.Message, rpcEx.ErrorData);
            }
            catch (COMException comEx)
            {
                Dictionary<string, object> data = new Dictionary<string, object>();
                data["com_hresult"] = "0x" + comEx.ErrorCode.ToString("X8", CultureInfo.InvariantCulture);
                bool isBusyHr = (unchecked((uint)comEx.ErrorCode) == 0x80010001u || unchecked((uint)comEx.ErrorCode) == 0x8001010Au);
                if (isBusyHr)
                {
                    return ProtocolSerializer.BuildError(
                        reqId,
                        ErrorCodes.RpcSwBusy,
                        ErrorCodes.SwBusy,
                        "SolidWorks COM call rejected or busy: " + comEx.Message,
                        data);
                }
                return ProtocolSerializer.BuildError(
                    reqId,
                    ErrorCodes.RpcComError,
                    ErrorCodes.ComError,
                    "COM error: " + comEx.Message,
                    data);
            }
            catch (Exception ex)
            {
                Dictionary<string, object> data = new Dictionary<string, object>();
                data["exception_type"] = ex.GetType().FullName;
                return ProtocolSerializer.BuildError(
                    reqId,
                    ErrorCodes.RpcInternalError,
                    ErrorCodes.InternalError,
                    ex.Message,
                    data);
            }
        }

        public void Dispose()
        {
            if (_disposed) return;
            _disposed = true;
            try { _cts.Cancel(); } catch { }
            NamedPipeServerStream active = _activePipe;
            if (active != null)
            {
                try { active.Dispose(); } catch { }
            }
            if (_acceptThread != null && _acceptThread.IsAlive)
            {
                _acceptThread.Join(1200);
            }
            try { _cts.Dispose(); } catch { }
        }
    }
}

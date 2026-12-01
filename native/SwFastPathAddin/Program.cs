using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using SolidWorks.Interop.sldworks;

namespace SwFastPathAddin;

public static class Program
{
    public const string PipeName = "dsh_sw_fastpath";

    public static int Main(string[] args)
    {
        using var cts = new CancellationTokenSource();
        Console.CancelKeyPress += (_, e) => { e.Cancel = true; cts.Cancel(); };

        // 仅限本机当前用户 ACL 访问命名管道，严禁监听任何外部网络端口
        var pipeSecurity = new PipeSecurity();
        var currentUser = WindowsIdentity.GetCurrent().User;
        if (currentUser != null)
        {
            pipeSecurity.AddAccessRule(new PipeAccessRule(
                currentUser,
                PipeAccessRights.FullControl,
                AccessControlType.Allow));
        }

        while (!cts.IsCancellationRequested)
        {
            using var server = NamedPipeServerStreamAcl.Create(
                PipeName,
                PipeDirection.InOut,
                1,
                PipeTransmissionMode.Byte,
                PipeOptions.Asynchronous,
                65536,
                65536,
                pipeSecurity);

            try
            {
                server.WaitForConnectionAsync(cts.Token).GetAwaiter().GetResult();
            }
            catch (OperationCanceledException)
            {
                break;
            }

            using var reader = new StreamReader(server, Encoding.UTF8, leaveOpen: true);
            using var writer = new StreamWriter(server, new UTF8Encoding(false), leaveOpen: true) { AutoFlush = true };

            var line = reader.ReadLine();
            if (string.IsNullOrWhiteSpace(line))
            {
                continue;
            }

            var response = HandleRequest(line);
            writer.WriteLine(response);
        }

        return 0;
    }

    private static string HandleRequest(string jsonLine)
    {
        try
        {
            using var doc = JsonDocument.Parse(jsonLine);
            var root = doc.RootElement;
            var method = root.TryGetProperty("method", out var mProp) ? mProp.GetString() ?? "" : "";

            if (method == "ping")
            {
                return JsonSerializer.Serialize(new { status = "ok", backend = "csharp-pipe", pipe = PipeName });
            }

            if (method == "query_edges")
            {
                var sw = GetActiveSolidWorks();
                if (sw == null)
                {
                    return JsonSerializer.Serialize(new { status = "error", message = "SolidWorks not running" });
                }
                var model = sw.ActiveDoc as IModelDoc2;
                if (model == null)
                {
                    return JsonSerializer.Serialize(new { status = "error", message = "No active document" });
                }
                var part = model as IPartDoc;
                if (part == null)
                {
                    return JsonSerializer.Serialize(new { status = "error", message = "Active document is not a part" });
                }

                var bodiesObj = part.GetBodies2(0, false) as object[];
                var edgesOut = new List<object>();
                if (bodiesObj != null)
                {
                    for (int bIdx = 0; bIdx < bodiesObj.Length; bIdx++)
                    {
                        if (bodiesObj[bIdx] is not IBody2 body) continue;
                        var edgesObj = body.GetEdges() as object[];
                        if (edgesObj == null) continue;
                        for (int eIdx = 0; eIdx < edgesObj.Length; eIdx++)
                        {
                            if (edgesObj[eIdx] is not IEdge edge) continue;
                            var cp = edge.GetCurveParams2() as double[];
                            double lenMm = 0.0;
                            if (edge.GetCurve() is ICurve curve && cp != null && cp.Length >= 8)
                            {
                                lenMm = Math.Round(curve.GetLength3(cp[6], cp[7]) * 1000.0, 6);
                            }
                            edgesOut.Add(new
                            {
                                index = edgesOut.Count,
                                body_index = bIdx,
                                edge_index = eIdx,
                                length_mm = lenMm
                            });
                        }
                    }
                }
                return JsonSerializer.Serialize(new { status = "ok", edge_count = edgesOut.Count, edges = edgesOut });
            }

            return JsonSerializer.Serialize(new { status = "error", message = $"Unknown method: {method}" });
        }
        catch (Exception ex)
        {
            return JsonSerializer.Serialize(new { status = "error", message = ex.Message });
        }
    }

    private static ISldWorks? GetActiveSolidWorks()
    {
        try
        {
            var t = Type.GetTypeFromProgID("SldWorks.Application");
            if (t == null) return null;
            return Marshal.GetActiveObject("SldWorks.Application") as ISldWorks;
        }
        catch
        {
            return null;
        }
    }
}

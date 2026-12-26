// SwCoreHost - JSON-RPC 2.0 protocol serialization and structured error definitions.
// Compatible with .NET Framework 4.8 (C# 5, zero external NuGet dependencies).

using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Web.Script.Serialization;

namespace SwCoreHost
{
    internal static class ErrorCodes
    {
        public const string SwBusy = "SW_BUSY";
        public const string SwNotRunning = "SW_NOT_RUNNING";
        public const string SwTargetPidMismatch = "SW_TARGET_PID_MISMATCH";
        public const string ComError = "COM_ERROR";
        public const string InvalidParams = "INVALID_PARAMS";
        public const string PathOutsideAllowedRoots = "PATH_OUTSIDE_ALLOWED_ROOTS";
        public const string MethodNotFound = "METHOD_NOT_FOUND";
        public const string ParseError = "PARSE_ERROR";
        public const string InternalError = "INTERNAL_ERROR";

        public const int RpcParseError = -32700;
        public const int RpcInvalidRequest = -32600;
        public const int RpcMethodNotFound = -32601;
        public const int RpcInvalidParams = -32602;
        public const int RpcInternalError = -32603;

        public const int RpcSwBusy = -32010;
        public const int RpcSwNotRunning = -32011;
        public const int RpcSwTargetPidMismatch = -32012;
        public const int RpcComError = -32020;
    }

    internal sealed class RpcException : Exception
    {
        public int RpcCode { get; private set; }
        public string ErrorCode { get; private set; }
        public Dictionary<string, object> ErrorData { get; private set; }

        public RpcException(int rpcCode, string errorCode, string message, Dictionary<string, object> data)
            : base(message)
        {
            RpcCode = rpcCode;
            ErrorCode = errorCode;
            ErrorData = data;
        }

        public RpcException(int rpcCode, string errorCode, string message)
            : this(rpcCode, errorCode, message, null)
        {
        }
    }

    internal sealed class RpcRequest
    {
        public object Id;
        public string Method;
        public Dictionary<string, object> Params;
    }

    internal static class ProtocolSerializer
    {
        public static JavaScriptSerializer CreateSerializer()
        {
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            serializer.MaxJsonLength = 32 * 1024 * 1024;
            return serializer;
        }

        public static RpcRequest ParseRequest(JavaScriptSerializer serializer, string rawLine)
        {
            if (string.IsNullOrWhiteSpace(rawLine))
            {
                throw new RpcException(ErrorCodes.RpcParseError, ErrorCodes.ParseError, "Empty JSON-RPC request line.");
            }

            object parsed;
            try
            {
                parsed = serializer.DeserializeObject(rawLine);
            }
            catch (Exception ex)
            {
                throw new RpcException(ErrorCodes.RpcParseError, ErrorCodes.ParseError, "Malformed JSON: " + ex.Message);
            }

            Dictionary<string, object> dict = parsed as Dictionary<string, object>;
            if (dict == null)
            {
                throw new RpcException(ErrorCodes.RpcInvalidRequest, ErrorCodes.InvalidParams, "JSON-RPC request must be a JSON object.");
            }

            object idObj = null;
            dict.TryGetValue("id", out idObj);

            object methodObj;
            if (!dict.TryGetValue("method", out methodObj) || methodObj == null || !(methodObj is string) || string.IsNullOrWhiteSpace((string)methodObj))
            {
                Dictionary<string, object> errData = new Dictionary<string, object>();
                errData["id"] = idObj;
                throw new RpcException(ErrorCodes.RpcInvalidRequest, ErrorCodes.InvalidParams, "Missing or invalid 'method' field.", errData);
            }

            Dictionary<string, object> paramsDict = new Dictionary<string, object>(StringComparer.Ordinal);
            object rawParams;
            if (dict.TryGetValue("params", out rawParams) && rawParams != null)
            {
                Dictionary<string, object> asDict = rawParams as Dictionary<string, object>;
                if (asDict == null)
                {
                    throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "'params' must be a JSON object when provided.");
                }
                paramsDict = asDict;
            }

            RpcRequest req = new RpcRequest();
            req.Id = idObj;
            req.Method = ((string)methodObj).Trim();
            req.Params = paramsDict;
            return req;
        }

        public static Dictionary<string, object> BuildSuccess(object id, object result)
        {
            Dictionary<string, object> resp = new Dictionary<string, object>();
            resp["jsonrpc"] = "2.0";
            resp["id"] = id;
            resp["result"] = result;
            return resp;
        }

        public static Dictionary<string, object> BuildError(
            object id,
            int rpcCode,
            string errorCode,
            string message,
            Dictionary<string, object> extraData)
        {
            Dictionary<string, object> data = new Dictionary<string, object>();
            if (extraData != null)
            {
                foreach (KeyValuePair<string, object> kv in extraData)
                {
                    data[kv.Key] = kv.Value;
                }
            }
            data["error_code"] = errorCode;

            Dictionary<string, object> err = new Dictionary<string, object>();
            err["code"] = rpcCode;
            err["message"] = message;
            err["data"] = data;

            Dictionary<string, object> resp = new Dictionary<string, object>();
            resp["jsonrpc"] = "2.0";
            resp["id"] = id;
            resp["error"] = err;
            return resp;
        }

        public static string SerializeSingleLine(JavaScriptSerializer serializer, object value)
        {
            string raw = serializer.Serialize(value);
            if (raw.IndexOf('\n') >= 0 || raw.IndexOf('\r') >= 0)
            {
                raw = raw.Replace("\r", "\\r").Replace("\n", "\\n");
            }
            return raw;
        }

        public static string GetOptionalString(Dictionary<string, object> dict, string key, string fallback)
        {
            if (dict == null) return fallback;
            object val;
            if (!dict.TryGetValue(key, out val) || val == null) return fallback;
            string s = val as string;
            if (s != null) return s;
            throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter '" + key + "' must be a string.");
        }

        public static int? GetOptionalInt(Dictionary<string, object> dict, string key)
        {
            if (dict == null) return null;
            object val;
            if (!dict.TryGetValue(key, out val) || val == null) return null;
            if (val is int) return (int)val;
            if (val is long) return Convert.ToInt32((long)val);
            if (val is double)
            {
                double d = (double)val;
                if (Math.Abs(d - Math.Round(d)) < 1e-9)
                {
                    return (int)Math.Round(d);
                }
            }
            if (val is decimal)
            {
                decimal m = (decimal)val;
                if (m == Math.Truncate(m))
                {
                    return Convert.ToInt32(m);
                }
            }
            throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter '" + key + "' must be an integer.");
        }

        public static double? GetOptionalDouble(Dictionary<string, object> dict, string key)
        {
            if (dict == null) return null;
            object val;
            if (!dict.TryGetValue(key, out val) || val == null) return null;
            if (val is double) return (double)val;
            if (val is float) return (double)(float)val;
            if (val is int) return (double)(int)val;
            if (val is long) return (double)(long)val;
            if (val is decimal) return Convert.ToDouble((decimal)val, CultureInfo.InvariantCulture);
            throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter '" + key + "' must be a number.");
        }

        public static bool? GetOptionalBool(Dictionary<string, object> dict, string key)
        {
            if (dict == null) return null;
            object val;
            if (!dict.TryGetValue(key, out val) || val == null) return null;
            if (val is bool) return (bool)val;
            throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter '" + key + "' must be a boolean.");
        }

        public static Dictionary<string, object> GetOptionalDict(Dictionary<string, object> dict, string key)
        {
            if (dict == null) return null;
            object val;
            if (!dict.TryGetValue(key, out val) || val == null) return null;
            Dictionary<string, object> sub = val as Dictionary<string, object>;
            if (sub != null) return sub;
            throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter '" + key + "' must be an object.");
        }

        public static double[] GetOptionalDoubleArray(Dictionary<string, object> dict, string key)
        {
            if (dict == null) return null;
            object val;
            if (!dict.TryGetValue(key, out val) || val == null) return null;
            object[] arr = val as object[];
            if (arr == null)
            {
                ArrayList list = val as ArrayList;
                if (list != null)
                {
                    arr = list.ToArray();
                }
            }
            if (arr == null)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter '" + key + "' must be a numeric array.");
            }
            double[] result = new double[arr.Length];
            for (int i = 0; i < arr.Length; i++)
            {
                if (arr[i] is double) result[i] = (double)arr[i];
                else if (arr[i] is int) result[i] = (double)(int)arr[i];
                else if (arr[i] is long) result[i] = (double)(long)arr[i];
                else if (arr[i] is decimal) result[i] = Convert.ToDouble((decimal)arr[i], CultureInfo.InvariantCulture);
                else
                {
                    throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter '" + key + "' contains non-numeric element at index " + i + ".");
                }
            }
            return result;
        }
    }
}

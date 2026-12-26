// SwCoreHost - 6 high-value SolidWorks native COM primitives with strict RCW lifetime cleanup.
// 1. probe_instances (zero-COM Win32 Z-Order + modal detection)
// 2. bind_instance (ROT + Z-Order + coordinate_system + unit_system)
// 3. document_units (authoritative swconst 263/47/49/51, rad=3, Custom=4 + readback verification)
// 4. query_brep_edges (PlaneParams[0:3] + FaceInSurfaceSense, straight end-start, CircleParams[0:3], ICoEdge.Evaluate2 [3:6] triple-product convexity + IFace2.IsSame)
// 5. edge_flange (strong-typed 13-arg InsertSheetMetalEdgeFlange2 + CreateCustomBendAllowance Type=2, KFactor=0.5)
// 6. export_tessellation (ITessellation explicit chord/angle tolerances or high-precision binary STL)

using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Web.Script.Serialization;

#if NOPIA
using SldWorksApi = SolidWorks.Interop.sldworks;
#endif

namespace SwCoreHost
{
    internal static class ComOperations
    {
        // Authoritative SolidWorks.Interop.swconst.dll reflection constants
        private const int SW_PREF_UNIT_SYSTEM = 263;            // swUserPreferenceIntegerValue_e.swUnitSystem
        private const int SW_UNIT_SYSTEM_CUSTOM = 4;            // swUnitSystem_e.swUnitSystem_Custom
        private const int SW_PREF_UNITS_LINEAR = 47;            // swUserPreferenceIntegerValue_e.swUnitsLinear
        private const int SW_PREF_UNITS_LINEAR_DECIMALS = 49;   // swUserPreferenceIntegerValue_e.swUnitsLinearDecimalPlaces
        private const int SW_PREF_UNITS_ANGULAR = 51;           // swUserPreferenceIntegerValue_e.swUnitsAngular
        private const int SW_DETAILING_NO_OPTION = 0;           // swUserPreferenceOption_e.swDetailingNoOptionSpecified

        // Authoritative STL export system preference constants (SolidWorks.Interop.swconst.dll reflection)
        private const int SW_STL_BINARY_FORMAT_TOGGLE = 69;     // swUserPreferenceToggle_e.swSTLBinaryFormat
        private const int SW_STL_QUALITY_INT = 78;              // swUserPreferenceIntegerValue_e.swSTLQuality (2 = fine)

        private const int SW_DOC_PART = 1;
        private const int SW_DOC_ASSEMBLY = 2;
        private const int SW_DOC_DRAWING = 3;
        private const int SW_SOLID_BODY = 0;
        private const int SW_BEND_ALLOWANCE_KFACTOR = 2;

        private const double MM_PER_M = 1000.0;

        private static readonly Dictionary<string, int> LinearUnitToEnum = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase)
        {
            { "mm", 0 },
            { "cm", 1 },
            { "m", 2 },
            { "in", 3 },
            { "ft", 4 },
            { "mil", 9 },
            { "in_micro", 10 }
        };

        private static readonly Dictionary<int, string> LinearEnumToUnit = new Dictionary<int, string>
        {
            { 0, "mm" },
            { 1, "cm" },
            { 2, "m" },
            { 3, "in" },
            { 4, "ft" },
            { 9, "mil" },
            { 10, "in_micro" }
        };

        private static readonly Dictionary<string, int> AngularUnitToEnum = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase)
        {
            { "deg", 0 },
            { "rad", 3 }
        };

        private static readonly Dictionary<int, string> AngularEnumToUnit = new Dictionary<int, string>
        {
            { 0, "deg" },
            { 3, "rad" }
        };

        // =====================================================================
        // 1. probe_instances (Zero-COM Win32 Z-Order + modal dialog guard)
        // =====================================================================
        public static Dictionary<string, object> ProbeInstances(Dictionary<string, object> parameters)
        {
            bool includeRot = ProtocolSerializer.GetOptionalBool(parameters, "include_rot") ?? false;
            Dictionary<string, object> scan = Win32WindowGuard.ScanSolidWorksWindows();
            scan["zero_com"] = !includeRot;
            if (includeRot)
            {
                scan["rot_instances"] = RotBinder.EnumerateRotSummary();
            }
            return scan;
        }

        // =====================================================================
        // 2. bind_instance (ROT + Z-Order + coordinate_system + unit_system)
        // =====================================================================
        public static Dictionary<string, object> BindInstance(Dictionary<string, object> parameters)
        {
            int? targetPid = ProtocolSerializer.GetOptionalInt(parameters, "target_pid");
            using (BoundSolidWorksHandle sw = RotBinder.BindInstance(targetPid))
            {
                Dictionary<string, object> res = new Dictionary<string, object>();
                res["ok"] = true;
                res["pid"] = sw.Pid;
                res["hwnd"] = sw.Hwnd;
                res["z_order_rank"] = sw.ZOrderRank;
                res["rot_moniker"] = sw.RotMoniker;
                res["binding_mode"] = sw.BindingMode;
                res["dispatch_path"] = sw.DispatchPath;
                res["sw_version"] = sw.GetRevisionNumber();

                object activeDocObj = GetActiveDocRaw(sw);
                if (activeDocObj == null)
                {
                    res["has_active_doc"] = false;
                    res["coordinate_system"] = "unknown";
                    res["unit_system"] = null;
                    return res;
                }

                try
                {
                    res["has_active_doc"] = true;
                    res["doc_title"] = GetDocTitle(activeDocObj);
                    res["doc_path"] = GetDocPath(activeDocObj);
                    int docType = GetDocType(activeDocObj);
                    res["doc_type"] = DocTypeToName(docType);
                    res["coordinate_system"] = DetectCoordinateSystem(activeDocObj);
                    res["unit_system"] = ReadDocumentUnits(activeDocObj);
                }
                finally
                {
                    ComDispatch.SafeRelease(activeDocObj);
                }

                return res;
            }
        }

        // =====================================================================
        // 3. document_units (authoritative 263/47/49/51, rad=3, Custom=4)
        // =====================================================================
        public static Dictionary<string, object> DocumentUnits(Dictionary<string, object> parameters)
        {
            int? targetPid = ProtocolSerializer.GetOptionalInt(parameters, "target_pid");
            string linearUnit = ProtocolSerializer.GetOptionalString(parameters, "linear_unit", null);
            string angularUnit = ProtocolSerializer.GetOptionalString(parameters, "angular_unit", null);
            int? decimals = ProtocolSerializer.GetOptionalInt(parameters, "decimals");

            int? linearEnum = null;
            if (linearUnit != null)
            {
                int mapped;
                if (!LinearUnitToEnum.TryGetValue(linearUnit, out mapped))
                {
                    throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Unsupported linear_unit: " + linearUnit);
                }
                linearEnum = mapped;
            }

            int? angularEnum = null;
            if (angularUnit != null)
            {
                int mapped;
                if (!AngularUnitToEnum.TryGetValue(angularUnit, out mapped))
                {
                    throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Unsupported angular_unit: " + angularUnit);
                }
                angularEnum = mapped;
            }

            if (decimals.HasValue && (decimals.Value < 0 || decimals.Value > 8))
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'decimals' must be in range 0..8.");
            }

            using (BoundSolidWorksHandle sw = RotBinder.BindInstance(targetPid))
            {
                object activeDocObj = GetActiveDocRaw(sw);
                if (activeDocObj == null)
                {
                    throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "No active SolidWorks document.");
                }

                try
                {
                    Dictionary<string, object> before = ReadDocumentUnits(activeDocObj);
                    bool hasWrite = linearEnum.HasValue || angularEnum.HasValue || decimals.HasValue;
                    List<Dictionary<string, object>> writeResults = new List<Dictionary<string, object>>();
                    List<Dictionary<string, object>> mismatches = new List<Dictionary<string, object>>();

                    if (hasWrite)
                    {
                        // Always switch document to swUnitSystem_Custom (4) first so individual overrides apply
                        bool okCustom = SetDocPrefInt(activeDocObj, SW_PREF_UNIT_SYSTEM, SW_UNIT_SYSTEM_CUSTOM);
                        writeResults.Add(MakeWriteRecord("unit_system", SW_PREF_UNIT_SYSTEM, SW_UNIT_SYSTEM_CUSTOM, okCustom));

                        if (linearEnum.HasValue)
                        {
                            bool okLin = SetDocPrefInt(activeDocObj, SW_PREF_UNITS_LINEAR, linearEnum.Value);
                            writeResults.Add(MakeWriteRecord("linear_unit", SW_PREF_UNITS_LINEAR, linearEnum.Value, okLin));
                        }
                        if (angularEnum.HasValue)
                        {
                            bool okAng = SetDocPrefInt(activeDocObj, SW_PREF_UNITS_ANGULAR, angularEnum.Value);
                            writeResults.Add(MakeWriteRecord("angular_unit", SW_PREF_UNITS_ANGULAR, angularEnum.Value, okAng));
                        }
                        if (decimals.HasValue)
                        {
                            bool okDec = SetDocPrefInt(activeDocObj, SW_PREF_UNITS_LINEAR_DECIMALS, decimals.Value);
                            writeResults.Add(MakeWriteRecord("decimals", SW_PREF_UNITS_LINEAR_DECIMALS, decimals.Value, okDec));
                        }
                    }

                    Dictionary<string, object> after = hasWrite ? ReadDocumentUnits(activeDocObj) : before;

                    if (hasWrite)
                    {
                        if (linearEnum.HasValue && (int)after["linear_unit_enum"] != linearEnum.Value)
                        {
                            mismatches.Add(MakeMismatch("linear_unit", linearEnum.Value, after["linear_unit_enum"]));
                        }
                        if (angularEnum.HasValue && (int)after["angular_unit_enum"] != angularEnum.Value)
                        {
                            mismatches.Add(MakeMismatch("angular_unit", angularEnum.Value, after["angular_unit_enum"]));
                        }
                        if (decimals.HasValue && (int)after["decimals"] != decimals.Value)
                        {
                            mismatches.Add(MakeMismatch("decimals", decimals.Value, after["decimals"]));
                        }
                    }

                    bool allWritesTrue = true;
                    for (int i = 0; i < writeResults.Count; i++)
                    {
                        if (!(bool)writeResults[i]["returned_true"])
                        {
                            allWritesTrue = false;
                            break;
                        }
                    }

                    Dictionary<string, object> res = new Dictionary<string, object>();
                    res["ok"] = allWritesTrue && mismatches.Count == 0;
                    res["pid"] = sw.Pid;
                    res["has_write"] = hasWrite;
                    res["before"] = before;
                    res["after"] = after;
                    res["write_results"] = writeResults;
                    res["mismatches"] = mismatches;
                    return res;
                }
                finally
                {
                    ComDispatch.SafeRelease(activeDocObj);
                }
            }
        }

        // =====================================================================
        // 4. query_brep_edges (NoPIA high-speed B-Rep + exact convexity)
        // =====================================================================
        public static Dictionary<string, object> QueryBrepEdges(Dictionary<string, object> parameters)
        {
            int? targetPid = ProtocolSerializer.GetOptionalInt(parameters, "target_pid");
            int? filterBodyIndex = ProtocolSerializer.GetOptionalInt(parameters, "body_index");
            bool visibleOnly = ProtocolSerializer.GetOptionalBool(parameters, "visible_only") ?? true;

            using (BoundSolidWorksHandle sw = RotBinder.BindInstance(targetPid))
            {
                object activeDocObj = GetActiveDocRaw(sw);
                if (activeDocObj == null)
                {
                    throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "No active SolidWorks document.");
                }

                try
                {
                    if (GetDocType(activeDocObj) != SW_DOC_PART)
                    {
                        throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "query_brep_edges requires an active Part document.");
                    }

                    object[] bodies = GetPartBodies(activeDocObj, SW_SOLID_BODY, visibleOnly);
                    List<Dictionary<string, object>> edgesOut = new List<Dictionary<string, object>>();
                    List<Dictionary<string, object>> facesOut = new List<Dictionary<string, object>>();

                    try
                    {
                        int globalEdgeIdx = 0;
                        int globalFaceIdx = 0;

                        for (int bIdx = 0; bIdx < bodies.Length; bIdx++)
                        {
                            if (filterBodyIndex.HasValue && filterBodyIndex.Value != bIdx) continue;
                            object bodyObj = bodies[bIdx];
                            if (bodyObj == null) continue;

                            object[] rawFaces = GetBodyFaces(bodyObj);
                            try
                            {
                                for (int fIdx = 0; fIdx < rawFaces.Length; fIdx++)
                                {
                                    object faceObj = rawFaces[fIdx];
                                    if (faceObj == null) continue;
                                    Dictionary<string, object> fRow = DescribeFace(faceObj, bIdx, fIdx, globalFaceIdx++);
                                    facesOut.Add(fRow);
                                }
                            }
                            finally
                            {
                                ReleaseObjectArray(rawFaces);
                            }

                            object[] rawEdges = GetBodyEdges(bodyObj);
                            try
                            {
                                for (int eIdx = 0; eIdx < rawEdges.Length; eIdx++)
                                {
                                    object edgeObj = rawEdges[eIdx];
                                    if (edgeObj == null) continue;
                                    Dictionary<string, object> eRow = DescribeEdge(edgeObj, bIdx, eIdx, globalEdgeIdx++);
                                    edgesOut.Add(eRow);
                                }
                            }
                            finally
                            {
                                ReleaseObjectArray(rawEdges);
                            }
                        }
                    }
                    finally
                    {
                        ReleaseObjectArray(bodies);
                    }

                    Dictionary<string, object> res = new Dictionary<string, object>();
                    res["ok"] = true;
                    res["pid"] = sw.Pid;
                    res["dispatch_path"] = sw.DispatchPath;
                    res["body_count"] = bodies.Length;
                    res["face_count"] = facesOut.Count;
                    res["edge_count"] = edgesOut.Count;
                    res["faces"] = facesOut;
                    res["edges"] = edgesOut;
                    return res;
                }
                finally
                {
                    ComDispatch.SafeRelease(activeDocObj);
                }
            }
        }

        // =====================================================================
        // 5. edge_flange (Strong-typed 13-arg InsertSheetMetalEdgeFlange2)
        // =====================================================================
        public static Dictionary<string, object> EdgeFlange(Dictionary<string, object> parameters)
        {
            int? targetPid = ProtocolSerializer.GetOptionalInt(parameters, "target_pid");
            int edgeIndex = ProtocolSerializer.GetOptionalInt(parameters, "edge_index") ?? 0;
            double lengthMm = ProtocolSerializer.GetOptionalDouble(parameters, "length_mm") ?? 20.0;
            double angleDeg = ProtocolSerializer.GetOptionalDouble(parameters, "angle_deg") ?? 90.0;
            double? radiusMmParam = ProtocolSerializer.GetOptionalDouble(parameters, "radius_mm");
            double radiusMm = radiusMmParam ?? 2.0;
            double kFactor = ProtocolSerializer.GetOptionalDouble(parameters, "k_factor") ?? 0.5;
            int bendPosition = ProtocolSerializer.GetOptionalInt(parameters, "bend_position") ?? 1;
            int reliefType = ProtocolSerializer.GetOptionalInt(parameters, "relief_type") ?? 1;
            double reliefRatio = ProtocolSerializer.GetOptionalDouble(parameters, "relief_ratio") ?? 0.5;
            double reliefWidthMm = ProtocolSerializer.GetOptionalDouble(parameters, "relief_width_mm") ?? 1.0;
            double reliefDepthMm = ProtocolSerializer.GetOptionalDouble(parameters, "relief_depth_mm") ?? 1.0;
            int sharpType = ProtocolSerializer.GetOptionalInt(parameters, "sharp_type") ?? 0;
            int? booleanOptionsParam = ProtocolSerializer.GetOptionalInt(parameters, "boolean_options");
            // When caller explicitly sets radius_mm without boolean_options, clear bit 1 (swInsertEdgeFlangeUseDefaultRadius)
            int booleanOptions = booleanOptionsParam ?? (radiusMmParam.HasValue ? 2 : (1 | 2));

            if (lengthMm <= 0.0)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'length_mm' must be > 0.");
            }
            if (angleDeg <= 0.0 || angleDeg >= 180.0)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'angle_deg' must be in (0, 180).");
            }
            if (kFactor <= 0.0 || kFactor >= 1.0)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'k_factor' must be in (0, 1).");
            }

            using (BoundSolidWorksHandle sw = RotBinder.BindInstance(targetPid))
            {
                object activeDocObj = GetActiveDocRaw(sw);
                if (activeDocObj == null)
                {
                    throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "No active SolidWorks document.");
                }

                try
                {
                    if (GetDocType(activeDocObj) != SW_DOC_PART)
                    {
                        throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "edge_flange requires an active Part document.");
                    }

                    object[] bodies = GetPartBodies(activeDocObj, SW_SOLID_BODY, true);
                    List<object> allEdges = new List<object>();
                    try
                    {
                        for (int b = 0; b < bodies.Length; b++)
                        {
                            object[] bEdges = GetBodyEdges(bodies[b]);
                            for (int e = 0; e < bEdges.Length; e++)
                            {
                                allEdges.Add(bEdges[e]);
                            }
                        }

                        if (edgeIndex < 0 || edgeIndex >= allEdges.Count)
                        {
                            throw new RpcException(
                                ErrorCodes.RpcInvalidParams,
                                ErrorCodes.InvalidParams,
                                "edge_index " + edgeIndex + " out of range (total solid edges: " + allEdges.Count + ").");
                        }

                        object targetEdge = allEdges[edgeIndex];
                        double angleRad = angleDeg * Math.PI / 180.0;
                        string createdName = ExecuteEdgeFlange(
                            activeDocObj,
                            targetEdge,
                            booleanOptions,
                            angleRad,
                            radiusMm / MM_PER_M,
                            bendPosition,
                            lengthMm / MM_PER_M,
                            reliefType,
                            reliefRatio,
                            reliefWidthMm / MM_PER_M,
                            reliefDepthMm / MM_PER_M,
                            sharpType,
                            kFactor);

                        Dictionary<string, object> res = new Dictionary<string, object>();
                        res["ok"] = true;
                        res["pid"] = sw.Pid;
                        res["dispatch_path"] = sw.DispatchPath;
                        res["feature_name"] = createdName;
                        res["edge_index"] = edgeIndex;
                        res["length_mm"] = lengthMm;
                        res["angle_deg"] = angleDeg;
                        res["k_factor"] = kFactor;
                        res["bend_allowance_type"] = SW_BEND_ALLOWANCE_KFACTOR;
                        return res;
                    }
                    finally
                    {
                        for (int i = 0; i < allEdges.Count; i++)
                        {
                            ComDispatch.SafeRelease(allEdges[i]);
                        }
                        ReleaseObjectArray(bodies);
                    }
                }
                finally
                {
                    ComDispatch.SafeRelease(activeDocObj);
                }
            }
        }

        // =====================================================================
        // 6. export_tessellation (ITessellation explicit tolerance or binary STL)
        // =====================================================================
        public static Dictionary<string, object> ExportTessellation(Dictionary<string, object> parameters)
        {
            int? targetPid = ProtocolSerializer.GetOptionalInt(parameters, "target_pid");
            string mode = ProtocolSerializer.GetOptionalString(parameters, "mode", "itessellation");
            double chordTolMm = ProtocolSerializer.GetOptionalDouble(parameters, "chord_tolerance_mm") ?? 0.05;
            double angleTolDeg = ProtocolSerializer.GetOptionalDouble(parameters, "angle_tolerance_deg") ?? 5.0;
            string outputPath = ProtocolSerializer.GetOptionalString(parameters, "output_path", null);
            bool forceRebuild = ProtocolSerializer.GetOptionalBool(parameters, "force_rebuild") ?? true;

            bool isBinaryStl = string.Equals(mode, "binary_stl", StringComparison.OrdinalIgnoreCase);
            if (!string.Equals(mode, "itessellation", StringComparison.OrdinalIgnoreCase) && !isBinaryStl)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'mode' must be 'itessellation' or 'binary_stl'.");
            }

            string validatedStlPath = null;
            if (isBinaryStl)
            {
                // Fail-closed path validation MUST run before any COM binding or directory creation
                validatedStlPath = ValidateBinaryStlOutputPath(outputPath, parameters);
            }

            using (BoundSolidWorksHandle sw = RotBinder.BindInstance(targetPid))
            {
                object activeDocObj = GetActiveDocRaw(sw);
                if (activeDocObj == null)
                {
                    throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "No active SolidWorks document.");
                }

                try
                {
                    if (forceRebuild)
                    {
                        ForceRebuildDoc(activeDocObj);
                    }

                    if (isBinaryStl)
                    {
                        return ExportBinaryStl(sw, activeDocObj, validatedStlPath, parameters);
                    }

                    return ExportDirectTessellation(sw, activeDocObj, chordTolMm, angleTolDeg);
                }
                finally
                {
                    ComDispatch.SafeRelease(activeDocObj);
                }
            }
        }

        // =====================================================================
        // Internal Helpers — Strict NoPIA / IDispatch Parity + RCW Cleanup
        // =====================================================================
        private static object GetActiveDocRaw(BoundSolidWorksHandle sw)
        {
#if NOPIA
            if (sw.TypedApp != null)
            {
                return sw.TypedApp.ActiveDoc;
            }
#endif
            return ComDispatch.GetProperty(sw.RawComObject, "ActiveDoc");
        }

        private static string GetDocTitle(object docObj)
        {
#if NOPIA
            SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
            if (doc != null) return doc.GetTitle() ?? "";
#endif
            object val = ComDispatch.InvokeMethod(docObj, "GetTitle");
            return val != null ? val.ToString() : "";
        }

        private static string GetDocPath(object docObj)
        {
#if NOPIA
            SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
            if (doc != null) return doc.GetPathName() ?? "";
#endif
            object val = ComDispatch.InvokeMethod(docObj, "GetPathName");
            return val != null ? val.ToString() : "";
        }

        private static int GetDocType(object docObj)
        {
#if NOPIA
            SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
            if (doc != null) return doc.GetType();
#endif
            object val = ComDispatch.InvokeMethod(docObj, "GetType");
            return val != null ? Convert.ToInt32(val, CultureInfo.InvariantCulture) : 0;
        }

        private static string DocTypeToName(int docType)
        {
            if (docType == SW_DOC_PART) return "part";
            if (docType == SW_DOC_ASSEMBLY) return "assembly";
            if (docType == SW_DOC_DRAWING) return "drawing";
            return "unknown";
        }

        private static void ForceRebuildDoc(object docObj)
        {
#if NOPIA
            SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
            if (doc != null)
            {
                doc.ForceRebuild3(false);
                return;
            }
#endif
            ComDispatch.InvokeMethod(docObj, "ForceRebuild3", false);
        }

        private static int GetDocPrefInt(object docObj, int pref)
        {
#if NOPIA
            SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
            if (doc != null)
            {
                SldWorksApi.IModelDocExtension ext = doc.Extension;
                try
                {
                    return ext.GetUserPreferenceInteger(pref, SW_DETAILING_NO_OPTION);
                }
                finally
                {
                    ComDispatch.SafeRelease(ext);
                }
            }
#endif
            object rawExt = ComDispatch.GetProperty(docObj, "Extension");
            try
            {
                object val = ComDispatch.InvokeMethod(rawExt, "GetUserPreferenceInteger", pref, SW_DETAILING_NO_OPTION);
                return val != null ? Convert.ToInt32(val, CultureInfo.InvariantCulture) : -1;
            }
            finally
            {
                ComDispatch.SafeRelease(rawExt);
            }
        }

        private static bool SetDocPrefInt(object docObj, int pref, int value)
        {
#if NOPIA
            SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
            if (doc != null)
            {
                SldWorksApi.IModelDocExtension ext = doc.Extension;
                try
                {
                    return ext.SetUserPreferenceInteger(pref, SW_DETAILING_NO_OPTION, value);
                }
                finally
                {
                    ComDispatch.SafeRelease(ext);
                }
            }
#endif
            object rawExt = ComDispatch.GetProperty(docObj, "Extension");
            try
            {
                object val = ComDispatch.InvokeMethod(rawExt, "SetUserPreferenceInteger", pref, SW_DETAILING_NO_OPTION, value);
                return val != null && Convert.ToBoolean(val, CultureInfo.InvariantCulture);
            }
            finally
            {
                ComDispatch.SafeRelease(rawExt);
            }
        }

        private static Dictionary<string, object> ReadDocumentUnits(object docObj)
        {
            int sysEnum = GetDocPrefInt(docObj, SW_PREF_UNIT_SYSTEM);
            int linEnum = GetDocPrefInt(docObj, SW_PREF_UNITS_LINEAR);
            int angEnum = GetDocPrefInt(docObj, SW_PREF_UNITS_ANGULAR);
            int decimals = GetDocPrefInt(docObj, SW_PREF_UNITS_LINEAR_DECIMALS);

            string linName;
            if (!LinearEnumToUnit.TryGetValue(linEnum, out linName)) linName = "unknown";
            string angName;
            if (!AngularEnumToUnit.TryGetValue(angEnum, out angName)) angName = "unknown";

            Dictionary<string, object> d = new Dictionary<string, object>();
            d["unit_system_enum"] = sysEnum;
            d["linear_unit_enum"] = linEnum;
            d["linear_unit"] = linName;
            d["angular_unit_enum"] = angEnum;
            d["angular_unit"] = angName;
            d["decimals"] = decimals;
            return d;
        }

        private static Dictionary<string, object> MakeWriteRecord(string field, int pref, int val, bool ok)
        {
            Dictionary<string, object> r = new Dictionary<string, object>();
            r["field"] = field;
            r["preference"] = pref;
            r["requested_value"] = val;
            r["returned_true"] = ok;
            return r;
        }

        private static Dictionary<string, object> MakeMismatch(string field, int expected, object actual)
        {
            Dictionary<string, object> m = new Dictionary<string, object>();
            m["field"] = field;
            m["expected"] = expected;
            m["actual"] = actual;
            return m;
        }

        private static string DetectCoordinateSystem(object docObj)
        {
            // Inspect first three RefPlane features to detect Y-up (Top Plane normal = [0,1,0]) vs Z-up ([0,0,1])
            object featObj = null;
            int inspected = 0;
            try
            {
#if NOPIA
                SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
                featObj = doc != null ? doc.FirstFeature() : ComDispatch.InvokeMethod(docObj, "FirstFeature");
#else
                featObj = ComDispatch.InvokeMethod(docObj, "FirstFeature");
#endif
                int refPlanes = 0;
                while (featObj != null && inspected < 40 && refPlanes < 3)
                {
                    inspected++;
                    string typeName = "";
                    string featName = "";
                    object nextFeat = null;
                    try
                    {
#if NOPIA
                        SldWorksApi.IFeature feat = featObj as SldWorksApi.IFeature;
                        if (feat != null)
                        {
                            typeName = feat.GetTypeName2() ?? "";
                            featName = feat.Name ?? "";
                            if (string.Equals(typeName, "RefPlane", StringComparison.OrdinalIgnoreCase))
                            {
                                refPlanes++;
                                if (refPlanes == 2 || featName.IndexOf("Top", StringComparison.OrdinalIgnoreCase) >= 0 || featName.IndexOf("上视", StringComparison.Ordinal) >= 0)
                                {
                                    object specific = feat.GetSpecificFeature2();
                                    try
                                    {
                                        SldWorksApi.IRefPlane rp = specific as SldWorksApi.IRefPlane;
                                        if (rp != null)
                                        {
                                            double[] p = rp.GetRefPlaneParams() as double[];
                                            if (p != null && p.Length >= 9)
                                            {
                                                double ny = Math.Abs(p[7]);
                                                double nz = Math.Abs(p[8]);
                                                if (ny > 0.9) return "y_up";
                                                if (nz > 0.9) return "z_up";
                                            }
                                        }
                                    }
                                    finally
                                    {
                                        ComDispatch.SafeRelease(specific);
                                    }
                                }
                            }
                            nextFeat = feat.GetNextFeature();
                        }
                        else
                        {
                            nextFeat = ComDispatch.InvokeMethod(featObj, "GetNextFeature");
                        }
#else
                        object tn = ComDispatch.InvokeMethod(featObj, "GetTypeName2");
                        typeName = tn != null ? tn.ToString() : "";
                        object fn = ComDispatch.GetProperty(featObj, "Name");
                        featName = fn != null ? fn.ToString() : "";
                        if (string.Equals(typeName, "RefPlane", StringComparison.OrdinalIgnoreCase))
                        {
                            refPlanes++;
                            if (refPlanes == 2 || featName.IndexOf("Top", StringComparison.OrdinalIgnoreCase) >= 0 || featName.IndexOf("上视", StringComparison.Ordinal) >= 0)
                            {
                                object specific = ComDispatch.InvokeMethod(featObj, "GetSpecificFeature2");
                                try
                                {
                                    double[] p = ComDispatch.InvokeMethod(specific, "GetRefPlaneParams") as double[];
                                    if (p != null && p.Length >= 9)
                                    {
                                        double ny = Math.Abs(p[7]);
                                        double nz = Math.Abs(p[8]);
                                        if (ny > 0.9) return "y_up";
                                        if (nz > 0.9) return "z_up";
                                    }
                                }
                                finally
                                {
                                    ComDispatch.SafeRelease(specific);
                                }
                            }
                        }
                        nextFeat = ComDispatch.InvokeMethod(featObj, "GetNextFeature");
#endif
                    }
                    finally
                    {
                        ComDispatch.SafeRelease(featObj);
                        featObj = null;
                    }
                    featObj = nextFeat;
                }
            }
            catch
            {
            }
            finally
            {
                ComDispatch.SafeRelease(featObj);
            }
            return "y_up";
        }

        private static object[] GetPartBodies(object docObj, int bodyType, bool visibleOnly)
        {
#if NOPIA
            SldWorksApi.IPartDoc part = docObj as SldWorksApi.IPartDoc;
            if (part != null)
            {
                object raw = part.GetBodies2(bodyType, visibleOnly);
                return raw as object[] ?? new object[0];
            }
#endif
            object res = ComDispatch.InvokeMethod(docObj, "GetBodies2", bodyType, visibleOnly);
            return res as object[] ?? new object[0];
        }

        private static object[] GetBodyFaces(object bodyObj)
        {
#if NOPIA
            SldWorksApi.IBody2 body = bodyObj as SldWorksApi.IBody2;
            if (body != null) return body.GetFaces() as object[] ?? new object[0];
#endif
            object res = ComDispatch.InvokeMethod(bodyObj, "GetFaces");
            return res as object[] ?? new object[0];
        }

        private static object[] GetBodyEdges(object bodyObj)
        {
#if NOPIA
            SldWorksApi.IBody2 body = bodyObj as SldWorksApi.IBody2;
            if (body != null) return body.GetEdges() as object[] ?? new object[0];
#endif
            object res = ComDispatch.InvokeMethod(bodyObj, "GetEdges");
            return res as object[] ?? new object[0];
        }

        private static Dictionary<string, object> DescribeFace(object faceObj, int bodyIdx, int faceIdx, int globalFaceId)
        {
            object surfObj = null;
            try
            {
                double areaMm2 = 0.0;
                bool isPlane = false;
                bool isCyl = false;
                double[] normal = null;

#if NOPIA
                SldWorksApi.IFace2 face = faceObj as SldWorksApi.IFace2;
                if (face != null)
                {
                    areaMm2 = Math.Round(face.GetArea() * 1e6, 6);
                    surfObj = face.GetSurface();
                    SldWorksApi.ISurface surf = surfObj as SldWorksApi.ISurface;
                    if (surf != null)
                    {
                        isPlane = surf.IsPlane();
                        isCyl = surf.IsCylinder();
                    }
                    normal = ExtractFaceOutwardNormal(faceObj, surfObj, null);
                }
                else
#endif
                {
                    object aObj = ComDispatch.InvokeMethod(faceObj, "GetArea");
                    if (aObj != null) areaMm2 = Math.Round(Convert.ToDouble(aObj, CultureInfo.InvariantCulture) * 1e6, 6);
                    surfObj = ComDispatch.InvokeMethod(faceObj, "GetSurface");
                    if (surfObj != null)
                    {
                        object ip = ComDispatch.InvokeMethod(surfObj, "IsPlane");
                        object ic = ComDispatch.InvokeMethod(surfObj, "IsCylinder");
                        isPlane = ip != null && Convert.ToBoolean(ip, CultureInfo.InvariantCulture);
                        isCyl = ic != null && Convert.ToBoolean(ic, CultureInfo.InvariantCulture);
                    }
                    normal = ExtractFaceOutwardNormal(faceObj, surfObj, null);
                }

                Dictionary<string, object> row = new Dictionary<string, object>();
                row["face_id"] = globalFaceId;
                row["body_index"] = bodyIdx;
                row["face_index"] = faceIdx;
                row["surface_type"] = isPlane ? "plane" : (isCyl ? "cylinder" : "other");
                row["area_mm2"] = areaMm2;
                row["normal"] = normal;
                return row;
            }
            finally
            {
                ComDispatch.SafeRelease(surfObj);
            }
        }

        private static double[] ExtractFaceOutwardNormal(object faceObj, object surfObj, double[] samplePointM)
        {
            bool ownsSurface = false;
            if (surfObj == null)
            {
#if NOPIA
                SldWorksApi.IFace2 f = faceObj as SldWorksApi.IFace2;
                surfObj = f != null ? f.GetSurface() : ComDispatch.InvokeMethod(faceObj, "GetSurface");
#else
                surfObj = ComDispatch.InvokeMethod(faceObj, "GetSurface");
#endif
                ownsSurface = true;
            }

            try
            {
                double[] rawNormal = null;
                bool isPlane = false;

                if (surfObj != null)
                {
#if NOPIA
                    SldWorksApi.ISurface surf = surfObj as SldWorksApi.ISurface;
                    if (surf != null)
                    {
                        if (samplePointM != null && samplePointM.Length >= 3)
                        {
                            double[] ev = surf.EvaluateAtPoint(samplePointM[0], samplePointM[1], samplePointM[2]) as double[];
                            if (ev != null && ev.Length >= 3)
                            {
                                rawNormal = NormalizeVec3(ev[0], ev[1], ev[2]);
                            }
                        }
                        isPlane = surf.IsPlane();
                        if (rawNormal == null && isPlane)
                        {
                            // SolidWorks API: PlaneParams = [nx, ny, nz, rootX, rootY, rootZ] -> strictly [0:3]
                            double[] pp = surf.PlaneParams as double[];
                            if (pp != null && pp.Length >= 6)
                            {
                                rawNormal = NormalizeVec3(pp[0], pp[1], pp[2]);
                            }
                        }
                    }
                    else
#endif
                    {
                        if (samplePointM != null && samplePointM.Length >= 3)
                        {
                            double[] ev = ComDispatch.InvokeMethod(surfObj, "EvaluateAtPoint", samplePointM[0], samplePointM[1], samplePointM[2]) as double[];
                            if (ev != null && ev.Length >= 3)
                            {
                                rawNormal = NormalizeVec3(ev[0], ev[1], ev[2]);
                            }
                        }
                        object ip = ComDispatch.InvokeMethod(surfObj, "IsPlane");
                        isPlane = ip != null && Convert.ToBoolean(ip, CultureInfo.InvariantCulture);
                        if (rawNormal == null && isPlane)
                        {
                            double[] pp = ComDispatch.GetProperty(surfObj, "PlaneParams") as double[];
                            if (pp != null && pp.Length >= 6)
                            {
                                rawNormal = NormalizeVec3(pp[0], pp[1], pp[2]);
                            }
                        }
                    }
                }

                if (rawNormal != null)
                {
                    bool sense = false;
#if NOPIA
                    SldWorksApi.IFace2 face = faceObj as SldWorksApi.IFace2;
                    if (face != null) sense = face.FaceInSurfaceSense();
                    else
#endif
                    {
                        object sObj = ComDispatch.InvokeMethod(faceObj, "FaceInSurfaceSense");
                        if (sObj != null) sense = Convert.ToBoolean(sObj, CultureInfo.InvariantCulture);
                    }

                    if (sense)
                    {
                        return new double[] { Round6(-rawNormal[0]), Round6(-rawNormal[1]), Round6(-rawNormal[2]) };
                    }
                    return new double[] { Round6(rawNormal[0]), Round6(rawNormal[1]), Round6(rawNormal[2]) };
                }

                if (isPlane)
                {
                    double[] fn = null;
#if NOPIA
                    SldWorksApi.IFace2 face = faceObj as SldWorksApi.IFace2;
                    fn = face != null ? (face.Normal as double[]) : (ComDispatch.GetProperty(faceObj, "Normal") as double[]);
#else
                    fn = ComDispatch.GetProperty(faceObj, "Normal") as double[];
#endif
                    if (fn != null && fn.Length >= 3)
                    {
                        double[] norm = NormalizeVec3(fn[0], fn[1], fn[2]);
                        if (norm != null) return new double[] { Round6(norm[0]), Round6(norm[1]), Round6(norm[2]) };
                    }
                }
                return null;
            }
            finally
            {
                if (ownsSurface) ComDispatch.SafeRelease(surfObj);
            }
        }

        private static Dictionary<string, object> DescribeEdge(object edgeObj, int bodyIdx, int edgeIdx, int globalEdgeId)
        {
            object curveObj = null;
            object startVtx = null;
            object endVtx = null;

            try
            {
                bool isLine = false;
                bool isCircle = false;
                double? lengthMm = null;
                double? diameterMm = null;
                double[] midPointMm = null;
                double[] direction = null;
                double[] axisDirection = null;
                double[] curveParams2 = null;

#if NOPIA
                SldWorksApi.IEdge edge = edgeObj as SldWorksApi.IEdge;
                if (edge != null)
                {
                    curveObj = edge.GetCurve();
                    curveParams2 = edge.GetCurveParams2() as double[];
                    startVtx = edge.GetStartVertex();
                    endVtx = edge.GetEndVertex();
                }
                else
#endif
                {
                    curveObj = ComDispatch.InvokeMethod(edgeObj, "GetCurve");
                    curveParams2 = ComDispatch.InvokeMethod(edgeObj, "GetCurveParams2") as double[];
                    startVtx = ComDispatch.InvokeMethod(edgeObj, "GetStartVertex");
                    endVtx = ComDispatch.InvokeMethod(edgeObj, "GetEndVertex");
                }

                if (curveObj != null)
                {
#if NOPIA
                    SldWorksApi.ICurve curve = curveObj as SldWorksApi.ICurve;
                    if (curve != null)
                    {
                        isLine = curve.IsLine();
                        isCircle = curve.IsCircle();
                        double pStart, pEnd;
                        bool isClosed, isPeriodic;
                        if (curve.GetEndParams(out pStart, out pEnd, out isClosed, out isPeriodic))
                        {
                            double lenM = curve.GetLength3(pStart, pEnd);
                            if (lenM > 0.0) lengthMm = Round6(lenM * MM_PER_M);
                        }
                        if (isCircle)
                        {
                            double[] cp = curve.CircleParams as double[];
                            if (cp != null && cp.Length >= 7)
                            {
                                midPointMm = new double[] { Round6(cp[0] * MM_PER_M), Round6(cp[1] * MM_PER_M), Round6(cp[2] * MM_PER_M) };
                                axisDirection = NormalizeVec3(cp[3], cp[4], cp[5]);
                                double r = Math.Abs(cp[6]);
                                if (r > 1e-9)
                                {
                                    double radiusMm = r * MM_PER_M;
                                    diameterMm = Round6(radiusMm * 2.0);
                                    if (!lengthMm.HasValue)
                                    {
                                        lengthMm = Round6(2.0 * Math.PI * radiusMm);
                                    }
                                }
                            }
                        }
                    }
                    else
#endif
                    {
                        object il = ComDispatch.InvokeMethod(curveObj, "IsLine");
                        object ic = ComDispatch.InvokeMethod(curveObj, "IsCircle");
                        isLine = il != null && Convert.ToBoolean(il, CultureInfo.InvariantCulture);
                        isCircle = ic != null && Convert.ToBoolean(ic, CultureInfo.InvariantCulture);
                        try
                        {
                            object[] epArgs = new object[] { 0.0, 0.0, false, false };
                            System.Reflection.ParameterModifier pm = new System.Reflection.ParameterModifier(4);
                            pm[0] = true;
                            pm[1] = true;
                            pm[2] = true;
                            pm[3] = true;
                            object epRet = curveObj.GetType().InvokeMember(
                                "GetEndParams",
                                System.Reflection.BindingFlags.InvokeMethod | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Instance,
                                null,
                                curveObj,
                                epArgs,
                                new System.Reflection.ParameterModifier[] { pm },
                                CultureInfo.InvariantCulture,
                                null);
                            if (epRet != null && Convert.ToBoolean(epRet, CultureInfo.InvariantCulture))
                            {
                                double pStart = Convert.ToDouble(epArgs[0], CultureInfo.InvariantCulture);
                                double pEnd = Convert.ToDouble(epArgs[1], CultureInfo.InvariantCulture);
                                object lenObj = ComDispatch.InvokeMethod(curveObj, "GetLength3", pStart, pEnd);
                                if (lenObj != null)
                                {
                                    double lenM = Convert.ToDouble(lenObj, CultureInfo.InvariantCulture);
                                    if (lenM > 0.0) lengthMm = Round6(lenM * MM_PER_M);
                                }
                            }
                        }
                        catch
                        {
                        }
                        if (isCircle)
                        {
                            double[] cp = ComDispatch.GetProperty(curveObj, "CircleParams") as double[];
                            if (cp != null && cp.Length >= 7)
                            {
                                midPointMm = new double[] { Round6(cp[0] * MM_PER_M), Round6(cp[1] * MM_PER_M), Round6(cp[2] * MM_PER_M) };
                                axisDirection = NormalizeVec3(cp[3], cp[4], cp[5]);
                                double r = Math.Abs(cp[6]);
                                if (r > 1e-9)
                                {
                                    double radiusMm = r * MM_PER_M;
                                    diameterMm = Round6(radiusMm * 2.0);
                                    if (!lengthMm.HasValue)
                                    {
                                        lengthMm = Round6(2.0 * Math.PI * radiusMm);
                                    }
                                }
                            }
                        }
                    }
                }

                // Start/End vertices for straight edges (closed circles have null vertices)
                double[] p0 = GetVertexPoint(startVtx);
                double[] p1 = GetVertexPoint(endVtx);
                if (p0 != null && p1 != null)
                {
                    if (!isCircle)
                    {
                        midPointMm = new double[]
                        {
                            Round6(0.5 * (p0[0] + p1[0]) * MM_PER_M),
                            Round6(0.5 * (p0[1] + p1[1]) * MM_PER_M),
                            Round6(0.5 * (p0[2] + p1[2]) * MM_PER_M)
                        };
                        direction = NormalizeVec3(p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]);
                        if (!lengthMm.HasValue)
                        {
                            double d = Math.Sqrt(Sq(p1[0] - p0[0]) + Sq(p1[1] - p0[1]) + Sq(p1[2] - p0[2]));
                            if (d > 1e-9) lengthMm = Round6(d * MM_PER_M);
                        }
                    }
                }
                else if (!isCircle && curveParams2 != null && curveParams2.Length >= 6)
                {
                    // GetCurveParams2 = [startX, startY, startZ, endX, endY, endZ, ...] -> strictly end - start
                    midPointMm = new double[]
                    {
                        Round6(0.5 * (curveParams2[0] + curveParams2[3]) * MM_PER_M),
                        Round6(0.5 * (curveParams2[1] + curveParams2[4]) * MM_PER_M),
                        Round6(0.5 * (curveParams2[2] + curveParams2[5]) * MM_PER_M)
                    };
                    direction = NormalizeVec3(
                        curveParams2[3] - curveParams2[0],
                        curveParams2[4] - curveParams2[1],
                        curveParams2[5] - curveParams2[2]);
                    if (!lengthMm.HasValue)
                    {
                        double d = Math.Sqrt(
                            Sq(curveParams2[3] - curveParams2[0]) +
                            Sq(curveParams2[4] - curveParams2[1]) +
                            Sq(curveParams2[5] - curveParams2[2]));
                        if (d > 1e-9) lengthMm = Round6(d * MM_PER_M);
                    }
                }

                string convexity = ComputeEdgeConvexity(edgeObj);

                Dictionary<string, object> row = new Dictionary<string, object>();
                row["edge_id"] = globalEdgeId;
                row["body_index"] = bodyIdx;
                row["edge_index"] = edgeIdx;
                row["is_line"] = isLine;
                row["is_circle"] = isCircle;
                row["length_mm"] = lengthMm;
                row["diameter_mm"] = diameterMm;
                row["mid_point_mm"] = midPointMm;
                row["direction"] = direction;
                row["axis_direction"] = axisDirection;
                row["convexity"] = convexity;
                return row;
            }
            finally
            {
                ComDispatch.SafeRelease(endVtx);
                ComDispatch.SafeRelease(startVtx);
                ComDispatch.SafeRelease(curveObj);
            }
        }

        private static string ComputeEdgeConvexity(object edgeObj)
        {
            // Strict differential geometry criterion:
            // s = (n0 x t0) . n1  =>  s < -1e-4 => "convex", s > +1e-4 => "concave"
            object[] adjFaces = null;
            object[] coedges = null;
            try
            {
#if NOPIA
                SldWorksApi.IEdge edge = edgeObj as SldWorksApi.IEdge;
                if (edge != null)
                {
                    adjFaces = edge.GetTwoAdjacentFaces2() as object[];
                    coedges = edge.GetCoEdges() as object[];
                }
                else
#endif
                {
                    adjFaces = ComDispatch.InvokeMethod(edgeObj, "GetTwoAdjacentFaces2") as object[];
                    coedges = ComDispatch.InvokeMethod(edgeObj, "GetCoEdges") as object[];
                }

                if (adjFaces == null || adjFaces.Length < 2 || coedges == null || coedges.Length == 0)
                {
                    return null;
                }

                object f0 = adjFaces[0];
                object f1 = adjFaces[1];
                if (f0 == null || f1 == null) return null;

                object coedge0 = null;
                for (int i = 0; i < coedges.Length; i++)
                {
                    object ce = coedges[i];
                    if (ce == null) continue;
                    object loopObj = null;
                    object ceFace = null;
                    try
                    {
#if NOPIA
                        SldWorksApi.ICoEdge typedCe = ce as SldWorksApi.ICoEdge;
                        if (typedCe != null)
                        {
                            loopObj = typedCe.GetLoop();
                            SldWorksApi.ILoop2 loop2 = loopObj as SldWorksApi.ILoop2;
                            if (loop2 != null) ceFace = loop2.GetFace();
                            else if (loopObj != null) ceFace = ComDispatch.InvokeMethod(loopObj, "GetFace");
                        }
                        else
#endif
                        {
                            loopObj = ComDispatch.InvokeMethod(ce, "GetLoop");
                            if (loopObj != null) ceFace = ComDispatch.InvokeMethod(loopObj, "GetFace");
                        }

                        if (ceFace != null && AreFacesSame(f0, ceFace))
                        {
                            coedge0 = ce;
                            break;
                        }
                    }
                    finally
                    {
                        ComDispatch.SafeRelease(ceFace);
                        ComDispatch.SafeRelease(loopObj);
                    }
                }

                if (coedge0 == null) return null;

                double[] ceParams = null;
#if NOPIA
                SldWorksApi.ICoEdge ce0Typed = coedge0 as SldWorksApi.ICoEdge;
                ceParams = ce0Typed != null ? (ce0Typed.GetCurveParams() as double[]) : (ComDispatch.InvokeMethod(coedge0, "GetCurveParams") as double[]);
#else
                ceParams = ComDispatch.InvokeMethod(coedge0, "GetCurveParams") as double[];
#endif
                if (ceParams == null || ceParams.Length < 8) return null;

                double tMid = 0.5 * (ceParams[6] + ceParams[7]);
                double[] eval = null;
#if NOPIA
                eval = ce0Typed != null ? (ce0Typed.Evaluate2(tMid, 1) as double[]) : (ComDispatch.InvokeMethod(coedge0, "Evaluate2", tMid, 1) as double[]);
#else
                eval = ComDispatch.InvokeMethod(coedge0, "Evaluate2", tMid, 1) as double[];
#endif
                if (eval == null || eval.Length < 6) return null;

                double[] samplePtM = new double[] { eval[0], eval[1], eval[2] };
                double[] t0 = NormalizeVec3(eval[3], eval[4], eval[5]);
                if (t0 == null) return null;

                double[] n0 = ExtractFaceOutwardNormal(f0, null, samplePtM);
                double[] n1 = ExtractFaceOutwardNormal(f1, null, samplePtM);
                if (n0 == null || n1 == null) return null;

                double[] cross = new double[]
                {
                    n0[1] * t0[2] - n0[2] * t0[1],
                    n0[2] * t0[0] - n0[0] * t0[2],
                    n0[0] * t0[1] - n0[1] * t0[0]
                };
                double triple = cross[0] * n1[0] + cross[1] * n1[1] + cross[2] * n1[2];
                if (triple < -1e-4) return "convex";
                if (triple > 1e-4) return "concave";
                return null;
            }
            catch
            {
                return null;
            }
            finally
            {
                ReleaseObjectArray(coedges);
                ReleaseObjectArray(adjFaces);
            }
        }

        private static bool AreFacesSame(object faceA, object faceB)
        {
            if (object.ReferenceEquals(faceA, faceB)) return true;
#if NOPIA
            SldWorksApi.IFace2 fA = faceA as SldWorksApi.IFace2;
            if (fA != null)
            {
                return fA.IsSame(faceB);
            }
#endif
            object res = ComDispatch.InvokeMethod(faceA, "IsSame", faceB);
            return res != null && Convert.ToBoolean(res, CultureInfo.InvariantCulture);
        }

        private static string ExecuteEdgeFlange(
            object docObj,
            object targetEdge,
            int booleanOptions,
            double angleRad,
            double flangeRadiusM,
            int bendPosition,
            double flangeOffsetM,
            int reliefType,
            double reliefRatio,
            double reliefWidthM,
            double reliefDepthM,
            int sharpType,
            double kFactor)
        {
#if NOPIA
            SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
            if (doc != null)
            {
                SldWorksApi.IFeatureManager fm = doc.FeatureManager;
                SldWorksApi.CustomBendAllowance cba = null;
                SldWorksApi.IFeature feat = null;
                try
                {
                    doc.ClearSelection2(true);
                    cba = fm.CreateCustomBendAllowance();
                    if (cba == null)
                    {
                        throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "CreateCustomBendAllowance returned null.");
                    }
                    cba.Type = SW_BEND_ALLOWANCE_KFACTOR;
                    cba.KFactor = kFactor;
                    if (cba.Type != SW_BEND_ALLOWANCE_KFACTOR)
                    {
                        throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "CustomBendAllowance.Type readback mismatch.");
                    }

                    DispatchWrapper[] edgeArr = new DispatchWrapper[] { new DispatchWrapper(targetEdge) };
                    feat = fm.InsertSheetMetalEdgeFlange2(
                        edgeArr,
                        null,
                        booleanOptions,
                        angleRad,
                        flangeRadiusM,
                        bendPosition,
                        flangeOffsetM,
                        reliefType,
                        reliefRatio,
                        reliefWidthM,
                        reliefDepthM,
                        sharpType,
                        cba);

                    if (feat == null)
                    {
                        throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "InsertSheetMetalEdgeFlange2 returned null.");
                    }

                    string featName = feat.Name ?? "";
                    doc.EditRebuild3();
                    return featName;
                }
                finally
                {
                    ComDispatch.SafeRelease(feat);
                    ComDispatch.SafeRelease(cba);
                    ComDispatch.SafeRelease(fm);
                }
            }
#endif
            // Pure IDispatch fallback path
            object fmRaw = ComDispatch.GetProperty(docObj, "FeatureManager");
            object cbaRaw = null;
            object featRaw = null;
            try
            {
                ComDispatch.InvokeMethod(docObj, "ClearSelection2", true);
                cbaRaw = ComDispatch.InvokeMethod(fmRaw, "CreateCustomBendAllowance");
                if (cbaRaw == null)
                {
                    throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "CreateCustomBendAllowance returned null.");
                }
                ComDispatch.SetProperty(cbaRaw, "Type", SW_BEND_ALLOWANCE_KFACTOR);
                ComDispatch.SetProperty(cbaRaw, "KFactor", kFactor);
                object typeReadback = ComDispatch.GetProperty(cbaRaw, "Type");
                if (typeReadback == null || Convert.ToInt32(typeReadback, CultureInfo.InvariantCulture) != SW_BEND_ALLOWANCE_KFACTOR)
                {
                    throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "CustomBendAllowance.Type readback mismatch.");
                }

                DispatchWrapper[] edgeArr = new DispatchWrapper[] { new DispatchWrapper(targetEdge) };
                featRaw = ComDispatch.InvokeMethod(
                    fmRaw,
                    "InsertSheetMetalEdgeFlange2",
                    edgeArr,
                    null,
                    booleanOptions,
                    angleRad,
                    flangeRadiusM,
                    bendPosition,
                    flangeOffsetM,
                    reliefType,
                    reliefRatio,
                    reliefWidthM,
                    reliefDepthM,
                    sharpType,
                    cbaRaw);

                if (featRaw == null)
                {
                    throw new RpcException(ErrorCodes.RpcComError, ErrorCodes.ComError, "InsertSheetMetalEdgeFlange2 returned null.");
                }
                object nm = ComDispatch.GetProperty(featRaw, "Name");
                ComDispatch.InvokeMethod(docObj, "EditRebuild3");
                return nm != null ? nm.ToString() : "";
            }
            finally
            {
                ComDispatch.SafeRelease(featRaw);
                ComDispatch.SafeRelease(cbaRaw);
                ComDispatch.SafeRelease(fmRaw);
            }
        }

        private static Dictionary<string, object> ExportDirectTessellation(
            BoundSolidWorksHandle sw,
            object docObj,
            double chordTolMm,
            double angleTolDeg)
        {
            if (GetDocType(docObj) != SW_DOC_PART)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Direct ITessellation export requires an active Part document.");
            }

            // Include all body types (-1) so caller gets IBody2.GetType() for solid vs sheet routing
            object[] bodies = GetPartBodies(docObj, -1, true);
            List<Dictionary<string, object>> bodyMeshes = new List<Dictionary<string, object>>();
            double chordTolM = chordTolMm / MM_PER_M;
            double angleTolRad = angleTolDeg * Math.PI / 180.0;

            try
            {
                for (int b = 0; b < bodies.Length; b++)
                {
                    object bodyObj = bodies[b];
                    if (bodyObj == null) continue;
                    object tessObj = null;
                    try
                    {
                        int bodyType = 0;
                        string bodyName = "";
                        List<double[]> verticesMm = new List<double[]>();
                        List<int[]> triangles = new List<int[]>();

#if NOPIA
                        SldWorksApi.IBody2 body = bodyObj as SldWorksApi.IBody2;
                        if (body != null)
                        {
                            bodyType = body.GetType();
                            bodyName = body.Name ?? "";
                            tessObj = body.GetTessellation(null);
                            SldWorksApi.ITessellation tess = tessObj as SldWorksApi.ITessellation;
                            if (tess != null)
                            {
                                tess.NeedFaceFacetMap = false;
                                tess.ImprovedQuality = true;
                                tess.MatchType = 0; // swTesselationMatchFacetTopology = 0
                                tess.CurveChordTolerance = chordTolM;
                                tess.CurveChordAngleTolerance = angleTolRad;
                                tess.SurfacePlaneTolerance = chordTolM;
                                tess.SurfacePlaneAngleTolerance = angleTolRad;
                                if (tess.Tessellate())
                                {
                                    int vCount = tess.GetVertexCount();
                                    int[] oldToNew = new int[vCount > 0 ? vCount : 0];
                                    for (int v = 0; v < vCount; v++)
                                    {
                                        oldToNew[v] = -1;
                                        double[] pt = tess.GetVertexPoint(v) as double[];
                                        if (pt != null && pt.Length >= 3)
                                        {
                                            oldToNew[v] = verticesMm.Count;
                                            verticesMm.Add(new double[]
                                            {
                                                Round6(pt[0] * MM_PER_M),
                                                Round6(pt[1] * MM_PER_M),
                                                Round6(pt[2] * MM_PER_M)
                                            });
                                        }
                                    }

                                    int fCount = tess.GetFacetCount();
                                    for (int f = 0; f < fCount; f++)
                                    {
                                        int[] fins = tess.GetFacetFins(f) as int[];
                                        if (fins == null || fins.Length < 3) continue;
                                        List<int[]> finPairs = new List<int[]>(fins.Length);
                                        for (int k = 0; k < fins.Length; k++)
                                        {
                                            int[] fv = tess.GetFinVertices(fins[k]) as int[];
                                            if (fv != null && fv.Length >= 2)
                                            {
                                                finPairs.Add(new int[] { fv[0], fv[1] });
                                            }
                                        }
                                        AppendFacetTriangles(finPairs, oldToNew, verticesMm.Count, triangles);
                                    }
                                }
                            }
                        }
                        else
#endif
                        {
                            object bt = ComDispatch.InvokeMethod(bodyObj, "GetType");
                            if (bt != null) bodyType = Convert.ToInt32(bt, CultureInfo.InvariantCulture);
                            object bn = ComDispatch.GetProperty(bodyObj, "Name");
                            bodyName = bn != null ? bn.ToString() : "";
                            tessObj = ComDispatch.InvokeMethod(bodyObj, "GetTessellation", new object[] { null });
                            if (tessObj != null)
                            {
                                ComDispatch.SetProperty(tessObj, "NeedFaceFacetMap", false);
                                ComDispatch.SetProperty(tessObj, "ImprovedQuality", true);
                                ComDispatch.SetProperty(tessObj, "MatchType", 0); // swTesselationMatchFacetTopology = 0
                                ComDispatch.SetProperty(tessObj, "CurveChordTolerance", chordTolM);
                                ComDispatch.SetProperty(tessObj, "CurveChordAngleTolerance", angleTolRad);
                                ComDispatch.SetProperty(tessObj, "SurfacePlaneTolerance", chordTolM);
                                ComDispatch.SetProperty(tessObj, "SurfacePlaneAngleTolerance", angleTolRad);
                                object okTess = ComDispatch.InvokeMethod(tessObj, "Tessellate");
                                if (okTess != null && Convert.ToBoolean(okTess, CultureInfo.InvariantCulture))
                                {
                                    int vCount = Convert.ToInt32(ComDispatch.InvokeMethod(tessObj, "GetVertexCount"), CultureInfo.InvariantCulture);
                                    int[] oldToNew = new int[vCount > 0 ? vCount : 0];
                                    for (int v = 0; v < vCount; v++)
                                    {
                                        oldToNew[v] = -1;
                                        double[] pt = ComDispatch.InvokeMethod(tessObj, "GetVertexPoint", v) as double[];
                                        if (pt != null && pt.Length >= 3)
                                        {
                                            oldToNew[v] = verticesMm.Count;
                                            verticesMm.Add(new double[]
                                            {
                                                Round6(pt[0] * MM_PER_M),
                                                Round6(pt[1] * MM_PER_M),
                                                Round6(pt[2] * MM_PER_M)
                                            });
                                        }
                                    }
                                    int fCount = Convert.ToInt32(ComDispatch.InvokeMethod(tessObj, "GetFacetCount"), CultureInfo.InvariantCulture);
                                    for (int f = 0; f < fCount; f++)
                                    {
                                        int[] fins = ComDispatch.InvokeMethod(tessObj, "GetFacetFins", f) as int[];
                                        if (fins == null || fins.Length < 3) continue;
                                        List<int[]> finPairs = new List<int[]>(fins.Length);
                                        for (int k = 0; k < fins.Length; k++)
                                        {
                                            int[] fv = ComDispatch.InvokeMethod(tessObj, "GetFinVertices", fins[k]) as int[];
                                            if (fv != null && fv.Length >= 2)
                                            {
                                                finPairs.Add(new int[] { fv[0], fv[1] });
                                            }
                                        }
                                        AppendFacetTriangles(finPairs, oldToNew, verticesMm.Count, triangles);
                                    }
                                }
                            }
                        }

                        Dictionary<string, object> bRow = new Dictionary<string, object>();
                        bRow["body_index"] = b;
                        bRow["body_name"] = bodyName;
                        bRow["body_type"] = bodyType;
                        bRow["vertex_count"] = verticesMm.Count;
                        bRow["triangle_count"] = triangles.Count;
                        bRow["vertices_mm"] = verticesMm;
                        bRow["triangles"] = triangles;
                        bodyMeshes.Add(bRow);
                    }
                    finally
                    {
                        ComDispatch.SafeRelease(tessObj);
                    }
                }
            }
            finally
            {
                ReleaseObjectArray(bodies);
            }

            Dictionary<string, object> res = new Dictionary<string, object>();
            res["ok"] = true;
            res["pid"] = sw.Pid;
            res["mode"] = "itessellation";
            res["chord_tolerance_mm"] = chordTolMm;
            res["angle_tolerance_deg"] = angleTolDeg;
            res["body_count"] = bodyMeshes.Count;
            res["bodies"] = bodyMeshes;
            return res;
        }

        internal static void AppendFacetTriangles(
            List<int[]> finPairs,
            int[] oldToNew,
            int vertexCount,
            List<int[]> triangles)
        {
            if (finPairs == null || finPairs.Count < 3 || oldToNew == null || vertexCount < 3)
            {
                return;
            }

            List<int[]> edges = new List<int[]>(finPairs.Count);
            for (int i = 0; i < finPairs.Count; i++)
            {
                int[] pair = finPairs[i];
                if (pair == null || pair.Length < 2) continue;
                int rawA = pair[0];
                int rawB = pair[1];
                if (rawA < 0 || rawA >= oldToNew.Length || rawB < 0 || rawB >= oldToNew.Length) continue;
                int a = oldToNew[rawA];
                int b = oldToNew[rawB];
                if (a < 0 || a >= vertexCount || b < 0 || b >= vertexCount || a == b) continue;
                edges.Add(new int[] { a, b });
            }

            if (edges.Count < 3) return;

            // Chain undirected fin endpoints into a closed polygon loop (handles reversed shared fins)
            bool[] used = new bool[edges.Count];
            List<int> loop = new List<int>(edges.Count);
            used[0] = true;
            int startV = edges[0][0];
            int prevV = startV;
            int currV = edges[0][1];
            loop.Add(startV);
            loop.Add(currV);

            for (int step = 1; step < edges.Count; step++)
            {
                int nextEdgeIdx = -1;
                int nextV = -1;
                for (int e = 0; e < edges.Count; e++)
                {
                    if (used[e]) continue;
                    int u = edges[e][0];
                    int v = edges[e][1];
                    if (u == currV && v != prevV)
                    {
                        nextEdgeIdx = e;
                        nextV = v;
                        break;
                    }
                    if (v == currV && u != prevV)
                    {
                        nextEdgeIdx = e;
                        nextV = u;
                        break;
                    }
                }

                if (nextEdgeIdx < 0) break;
                used[nextEdgeIdx] = true;
                if (nextV == startV) break;
                if (!loop.Contains(nextV))
                {
                    loop.Add(nextV);
                }
                prevV = currV;
                currV = nextV;
            }

            if (loop.Count < 3) return;

            if (loop.Count == 3)
            {
                triangles.Add(new int[] { loop[0], loop[1], loop[2] });
                return;
            }

            // Fan-triangulate >3-vertex facet loops in perimeter order
            for (int i = 1; i < loop.Count - 1; i++)
            {
                int v0 = loop[0];
                int v1 = loop[i];
                int v2 = loop[i + 1];
                if (v0 != v1 && v1 != v2 && v0 != v2)
                {
                    triangles.Add(new int[] { v0, v1, v2 });
                }
            }
        }

        public static Dictionary<string, object> RunTessellationLoopSelfTest()
        {
            // Simulated vertices with index 1 null/skipped -> oldToNew = [0, -1, 1, 2, 3]
            int[] oldToNew = new int[] { 0, -1, 1, 2, 3 };
            int vertexCount = 4;

            // 1. Triangle with reversed middle fin: (0,2), (3,2) [reversed], (3,0) -> new indices [0, 1, 2]
            List<int[]> triOut = new List<int[]>();
            List<int[]> triFins = new List<int[]>
            {
                new int[] { 0, 2 },
                new int[] { 3, 2 },
                new int[] { 3, 0 }
            };
            AppendFacetTriangles(triFins, oldToNew, vertexCount, triOut);
            bool triOk = (triOut.Count == 1
                && triOut[0][0] == 0 && triOut[0][1] == 1 && triOut[0][2] == 2);

            // 2. Quad with reversed fins: (0,2), (3,2), (3,4), (0,4) -> loop [0, 1, 2, 3] -> 2 fan triangles
            List<int[]> quadOut = new List<int[]>();
            List<int[]> quadFins = new List<int[]>
            {
                new int[] { 0, 2 },
                new int[] { 3, 2 },
                new int[] { 3, 4 },
                new int[] { 0, 4 }
            };
            AppendFacetTriangles(quadFins, oldToNew, vertexCount, quadOut);
            bool quadOk = (quadOut.Count == 2
                && quadOut[0][0] == 0 && quadOut[0][1] == 1 && quadOut[0][2] == 2
                && quadOut[1][0] == 0 && quadOut[1][1] == 2 && quadOut[1][2] == 3);

            // 3. Out-of-range / null-mapped vertex indices must be safely ignored
            List<int[]> badOut = new List<int[]>();
            List<int[]> badFins = new List<int[]>
            {
                new int[] { 0, 1 },
                new int[] { 1, 99 },
                new int[] { 99, 0 }
            };
            AppendFacetTriangles(badFins, oldToNew, vertexCount, badOut);
            bool badOk = (badOut.Count == 0);

            Dictionary<string, object> res = new Dictionary<string, object>();
            res["reversed_fin_triangle_ok"] = triOk;
            res["reversed_fin_quad_fan_ok"] = quadOk;
            res["invalid_index_filtered_ok"] = badOk;
            res["passed"] = triOk && quadOk && badOk;
            return res;
        }

        public static string ValidateBinaryStlOutputPath(string outputPath, Dictionary<string, object> parameters)
        {
            string envRootsRaw = Environment.GetEnvironmentVariable("DSH_ALLOWED_ROOTS");
            object requestedRoots = null;
            if (parameters != null)
            {
                parameters.TryGetValue("allowed_roots", out requestedRoots);
            }
            return ValidateBinaryStlOutputPathCore(outputPath, envRootsRaw, requestedRoots);
        }

        internal static string ValidateBinaryStlOutputPathCore(string outputPath, string envRootsRaw, object requestedRootsObj)
        {
            if (string.IsNullOrWhiteSpace(outputPath))
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'output_path' is required for binary_stl mode.");
            }
            if (outputPath.IndexOf('\0') >= 0)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'output_path' contains an illegal NUL character.");
            }

            string fullPath;
            try
            {
                fullPath = Path.GetFullPath(outputPath);
            }
            catch (Exception ex)
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Invalid 'output_path': " + ex.Message);
            }

            string ext = Path.GetExtension(fullPath);
            if (!string.Equals(ext, ".stl", StringComparison.OrdinalIgnoreCase))
            {
                throw new RpcException(ErrorCodes.RpcInvalidParams, ErrorCodes.InvalidParams, "Parameter 'output_path' must have a '.stl' extension.");
            }

            List<string> rawRoots;
            bool envEnforced = !string.IsNullOrWhiteSpace(envRootsRaw);
            if (envEnforced)
            {
                // Hard security boundary: when DSH_ALLOWED_ROOTS is configured, caller parameters can NEVER widen it.
                rawRoots = ParseAllowedRootsString(envRootsRaw);
            }
            else
            {
                rawRoots = ParseAllowedRootsObject(requestedRootsObj);
            }

            List<string> normalizedPrefixes = new List<string>();
            for (int i = 0; i < rawRoots.Count; i++)
            {
                string cand = rawRoots[i];
                if (string.IsNullOrWhiteSpace(cand) || cand.IndexOf('\0') >= 0) continue;
                try
                {
                    string norm = Path.GetFullPath(cand.Trim());
                    string trimmed = norm.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                    if (trimmed.Length == 2 && trimmed[1] == ':')
                    {
                        trimmed = trimmed + "\\";
                    }
                    string prefix = trimmed.EndsWith("\\", StringComparison.Ordinal) ? trimmed : (trimmed + "\\");
                    normalizedPrefixes.Add(prefix);
                }
                catch
                {
                }
            }

            if (normalizedPrefixes.Count == 0)
            {
                Dictionary<string, object> failClosedData = new Dictionary<string, object>();
                failClosedData["output_path"] = fullPath;
                failClosedData["env_enforced"] = envEnforced;
                throw new RpcException(
                    ErrorCodes.RpcInvalidParams,
                    ErrorCodes.PathOutsideAllowedRoots,
                    "Binary STL export is denied (fail-closed): no allowed output root is configured via DSH_ALLOWED_ROOTS.",
                    failClosedData);
            }

            for (int i = 0; i < normalizedPrefixes.Count; i++)
            {
                if (fullPath.StartsWith(normalizedPrefixes[i], StringComparison.OrdinalIgnoreCase))
                {
                    return fullPath;
                }
            }

            Dictionary<string, object> outsideData = new Dictionary<string, object>();
            outsideData["output_path"] = fullPath;
            outsideData["env_enforced"] = envEnforced;
            throw new RpcException(
                ErrorCodes.RpcInvalidParams,
                ErrorCodes.PathOutsideAllowedRoots,
                "Binary STL output_path is outside allowed roots.",
                outsideData);
        }

        private static List<string> ParseAllowedRootsString(string raw)
        {
            List<string> result = new List<string>();
            if (string.IsNullOrWhiteSpace(raw)) return result;

            string trimmed = raw.Trim();
            if (trimmed.StartsWith("[", StringComparison.Ordinal))
            {
                try
                {
                    JavaScriptSerializer js = ProtocolSerializer.CreateSerializer();
                    object parsed = js.DeserializeObject(trimmed);
                    return ParseAllowedRootsObject(parsed);
                }
                catch
                {
                    return result;
                }
            }

            string[] parts = trimmed.Split(new char[] { ';' }, StringSplitOptions.RemoveEmptyEntries);
            for (int i = 0; i < parts.Length; i++)
            {
                string item = parts[i].Trim().Trim('"');
                if (!string.IsNullOrEmpty(item)) result.Add(item);
            }
            return result;
        }

        private static List<string> ParseAllowedRootsObject(object rawObj)
        {
            List<string> result = new List<string>();
            if (rawObj == null) return result;

            string asString = rawObj as string;
            if (asString != null)
            {
                return ParseAllowedRootsString(asString);
            }

            object[] asArray = rawObj as object[];
            if (asArray != null)
            {
                for (int i = 0; i < asArray.Length; i++)
                {
                    string s = asArray[i] as string;
                    if (!string.IsNullOrWhiteSpace(s)) result.Add(s.Trim());
                }
                return result;
            }

            ArrayList asList = rawObj as ArrayList;
            if (asList != null)
            {
                for (int i = 0; i < asList.Count; i++)
                {
                    string s = asList[i] as string;
                    if (!string.IsNullOrWhiteSpace(s)) result.Add(s.Trim());
                }
            }
            return result;
        }

        public static Dictionary<string, object> RunBinaryStlPathGuardSelfTest()
        {
            string baseRoot = Path.Combine(Path.GetTempPath(), "dsh_stl_guard_root");
            string evilSibling = Path.Combine(Path.GetTempPath(), "dsh_stl_guard_root_evil");
            string validStl = Path.Combine(baseRoot, "sub", "part.stl");
            string badExt = Path.Combine(baseRoot, "part.txt");
            string nulPath = baseRoot + "\\part\0.stl";
            string prefixBypass = Path.Combine(evilSibling, "a.stl");
            string traversalBypass = Path.Combine(baseRoot, "..", "dsh_stl_guard_root_evil", "a.stl");

            bool failClosedOk = ExpectPathGuardError(validStl, null, null, ErrorCodes.PathOutsideAllowedRoots);
            bool badExtOk = ExpectPathGuardError(badExt, baseRoot, null, ErrorCodes.InvalidParams);
            bool nulBlockedOk = ExpectPathGuardError(nulPath, baseRoot, null, ErrorCodes.InvalidParams);
            bool prefixBlockedOk = ExpectPathGuardError(prefixBypass, baseRoot, null, ErrorCodes.PathOutsideAllowedRoots);
            bool traversalBlockedOk = ExpectPathGuardError(traversalBypass, baseRoot, null, ErrorCodes.PathOutsideAllowedRoots);
            bool envHardBoundaryOk = ExpectPathGuardError(prefixBypass, baseRoot, new object[] { evilSibling }, ErrorCodes.PathOutsideAllowedRoots);

            bool jsonRootOk = false;
            bool semiRootOk = false;
            try
            {
                JavaScriptSerializer js = ProtocolSerializer.CreateSerializer();
                string jsonRoots = js.Serialize(new string[] { baseRoot });
                string resolvedJson = ValidateBinaryStlOutputPathCore(validStl, jsonRoots, null);
                jsonRootOk = string.Equals(resolvedJson, Path.GetFullPath(validStl), StringComparison.OrdinalIgnoreCase);

                string semiRoots = baseRoot + ";" + Path.Combine(Path.GetTempPath(), "dsh_stl_other");
                string resolvedSemi = ValidateBinaryStlOutputPathCore(validStl, semiRoots, null);
                semiRootOk = string.Equals(resolvedSemi, Path.GetFullPath(validStl), StringComparison.OrdinalIgnoreCase);
            }
            catch
            {
            }

            Dictionary<string, object> res = new Dictionary<string, object>();
            res["fail_closed_ok"] = failClosedOk;
            res["non_stl_rejected_ok"] = badExtOk;
            res["nul_rejected_ok"] = nulBlockedOk;
            res["prefix_bypass_blocked_ok"] = prefixBlockedOk;
            res["traversal_bypass_blocked_ok"] = traversalBlockedOk;
            res["env_hard_boundary_ok"] = envHardBoundaryOk;
            res["json_roots_allowed_ok"] = jsonRootOk;
            res["semicolon_roots_allowed_ok"] = semiRootOk;
            res["passed"] = failClosedOk && badExtOk && nulBlockedOk && prefixBlockedOk && traversalBlockedOk && envHardBoundaryOk && jsonRootOk && semiRootOk;
            return res;
        }

        private static bool ExpectPathGuardError(string outputPath, string envRootsRaw, object requestedRootsObj, string expectedErrorCode)
        {
            try
            {
                ValidateBinaryStlOutputPathCore(outputPath, envRootsRaw, requestedRootsObj);
                return false;
            }
            catch (RpcException ex)
            {
                return string.Equals(ex.ErrorCode, expectedErrorCode, StringComparison.Ordinal);
            }
        }

        private static Dictionary<string, object> ExportBinaryStl(
            BoundSolidWorksHandle sw,
            object docObj,
            string outputPath,
            Dictionary<string, object> parameters)
        {
            string fullPath = ValidateBinaryStlOutputPath(outputPath, parameters);
            string dir = Path.GetDirectoryName(fullPath);
            if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
            {
                Directory.CreateDirectory(dir);
            }

            bool prevBinary = true;
            int prevQuality = 2;
            bool savedPrefs = false;
            try
            {
#if NOPIA
                if (sw.TypedApp != null)
                {
                    prevBinary = sw.TypedApp.GetUserPreferenceToggle(SW_STL_BINARY_FORMAT_TOGGLE);
                    prevQuality = sw.TypedApp.GetUserPreferenceIntegerValue(SW_STL_QUALITY_INT);
                    savedPrefs = true;
                    sw.TypedApp.SetUserPreferenceToggle(SW_STL_BINARY_FORMAT_TOGGLE, true);
                    sw.TypedApp.SetUserPreferenceIntegerValue(SW_STL_QUALITY_INT, 2);
                }
                else
#endif
                {
                    prevBinary = Convert.ToBoolean(ComDispatch.InvokeMethod(sw.RawComObject, "GetUserPreferenceToggle", SW_STL_BINARY_FORMAT_TOGGLE), CultureInfo.InvariantCulture);
                    prevQuality = Convert.ToInt32(ComDispatch.InvokeMethod(sw.RawComObject, "GetUserPreferenceIntegerValue", SW_STL_QUALITY_INT), CultureInfo.InvariantCulture);
                    savedPrefs = true;
                    ComDispatch.InvokeMethod(sw.RawComObject, "SetUserPreferenceToggle", SW_STL_BINARY_FORMAT_TOGGLE, true);
                    ComDispatch.InvokeMethod(sw.RawComObject, "SetUserPreferenceIntegerValue", SW_STL_QUALITY_INT, 2);
                }

                int errors = 0;
                int warnings = 0;
                bool okSave = false;
#if NOPIA
                SldWorksApi.IModelDoc2 doc = docObj as SldWorksApi.IModelDoc2;
                if (doc != null)
                {
                    SldWorksApi.IModelDocExtension ext = doc.Extension;
                    try
                    {
                        okSave = ext.SaveAs3(fullPath, 0, 1, null, null, ref errors, ref warnings);
                    }
                    finally
                    {
                        ComDispatch.SafeRelease(ext);
                    }
                }
                else
#endif
                {
                    object ext = ComDispatch.GetProperty(docObj, "Extension");
                    try
                    {
                        object[] args = new object[] { fullPath, 0, 1, null, null, errors, warnings };
                        System.Reflection.ParameterModifier pm = new System.Reflection.ParameterModifier(7);
                        pm[5] = true;
                        pm[6] = true;
                        object ret = ext.GetType().InvokeMember(
                            "SaveAs3",
                            System.Reflection.BindingFlags.InvokeMethod | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Instance,
                            null,
                            ext,
                            args,
                            new System.Reflection.ParameterModifier[] { pm },
                            CultureInfo.InvariantCulture,
                            null);
                        okSave = ret != null && Convert.ToBoolean(ret, CultureInfo.InvariantCulture);
                        errors = Convert.ToInt32(args[5], CultureInfo.InvariantCulture);
                        warnings = Convert.ToInt32(args[6], CultureInfo.InvariantCulture);
                    }
                    finally
                    {
                        ComDispatch.SafeRelease(ext);
                    }
                }

                long fileSize = File.Exists(fullPath) ? new FileInfo(fullPath).Length : 0L;
                Dictionary<string, object> res = new Dictionary<string, object>();
                res["ok"] = okSave && errors == 0 && fileSize > 0;
                res["pid"] = sw.Pid;
                res["mode"] = "binary_stl";
                res["output_path"] = fullPath;
                res["bytes"] = fileSize;
                res["errors"] = errors;
                res["warnings"] = warnings;
                return res;
            }
            finally
            {
                if (savedPrefs)
                {
                    try
                    {
#if NOPIA
                        if (sw.TypedApp != null)
                        {
                            sw.TypedApp.SetUserPreferenceToggle(SW_STL_BINARY_FORMAT_TOGGLE, prevBinary);
                            sw.TypedApp.SetUserPreferenceIntegerValue(SW_STL_QUALITY_INT, prevQuality);
                        }
                        else
#endif
                        {
                            ComDispatch.InvokeMethod(sw.RawComObject, "SetUserPreferenceToggle", SW_STL_BINARY_FORMAT_TOGGLE, prevBinary);
                            ComDispatch.InvokeMethod(sw.RawComObject, "SetUserPreferenceIntegerValue", SW_STL_QUALITY_INT, prevQuality);
                        }
                    }
                    catch
                    {
                    }
                }
            }
        }

        private static double[] GetVertexPoint(object vtxObj)
        {
            if (vtxObj == null) return null;
#if NOPIA
            SldWorksApi.IVertex vtx = vtxObj as SldWorksApi.IVertex;
            double[] pt = vtx != null ? (vtx.GetPoint() as double[]) : (ComDispatch.InvokeMethod(vtxObj, "GetPoint") as double[]);
#else
            double[] pt = ComDispatch.InvokeMethod(vtxObj, "GetPoint") as double[];
#endif
            return (pt != null && pt.Length >= 3) ? pt : null;
        }

        private static double[] NormalizeVec3(double x, double y, double z)
        {
            double mag = Math.Sqrt(x * x + y * y + z * z);
            if (mag < 1e-12) return null;
            return new double[] { Round6(x / mag), Round6(y / mag), Round6(z / mag) };
        }

        private static double Sq(double v) { return v * v; }

        private static double Round6(double v)
        {
            double r = Math.Round(v, 6);
            return r == 0.0 ? 0.0 : r;
        }

        private static void ReleaseObjectArray(object[] items)
        {
            if (items == null) return;
            for (int i = 0; i < items.Length; i++)
            {
                ComDispatch.SafeRelease(items[i]);
            }
        }
    }
}

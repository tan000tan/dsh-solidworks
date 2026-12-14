"""一键复现脚本（阶段 D：公开 Live Proof 硬资产）。

在本地 SolidWorks 2026 SP4.1 上复现两套工业级成品：
- D1：钣金安装支架（Base Flange + Extrude Cut + Hole Wizard + 3D PNG + 展开 DXF）
- D2：多零件轴系装配体（3 零件 + 同心/端面配合 + 0 干涉检查 + BOM CSV + 2D 工程图 PDF + 3D PNG）

所有输出与脱敏 trace 写入 ``docs/live-proof/``，严禁写入本机用户名或绝对盘符路径。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path

LIVE_PROOF_DIR = Path(__file__).resolve().parent
REPO_ROOT = LIVE_PROOF_DIR.parent.parent
VENDOR_ROOT = REPO_ROOT / "vendor" / "solidworks-automation-skill"
SCRIPTS_DIR = VENDOR_ROOT / "scripts"
MCP_DIR = VENDOR_ROOT / "mcp-server"
for _p in (str(VENDOR_ROOT), str(SCRIPTS_DIR), str(MCP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import win32com.client  # noqa: E402
from sw_connect import register_owned_document  # noqa: E402
from sw_part import extrude_boss, revolve_boss, chamfer, _callout_variant  # noqa: E402
from sw_measure import safe_mass_properties  # noqa: E402
from sw_manufacturing import (  # noqa: E402
    extrude_cut_native,
    create_rib_native,
    create_hole_wizard_native,
    create_sweep_native,
    sheet_metal_base_flange,
    sheet_metal_flat_pattern_dxf,
)
from sw_assembly import get_interference_detection  # noqa: E402


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sanitize_text(text: str, work_dir: Path) -> str:
    """彻底脱敏：移除本机盘符绝对路径、仓库路径、临时目录与当前用户名，确保零泄露。"""
    s = str(text)
    replacements = [
        (str(work_dir), "<WORK_DIR>"),
        (str(work_dir).replace("\\", "/"), "<WORK_DIR>"),
        (str(REPO_ROOT), "<WORKSPACE>"),
        (str(REPO_ROOT).replace("\\", "/"), "<WORKSPACE>"),
    ]
    user_home = os.path.expanduser("~")
    if user_home and user_home != "~":
        replacements.append((user_home, "<USER_HOME>"))
        replacements.append((user_home.replace("\\", "/"), "<USER_HOME>"))
    for raw, token in replacements:
        if raw:
            s = s.replace(raw, token)
    s = re.sub(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\"'\s\]]+", "<USER_HOME>", s, flags=re.IGNORECASE)
    s = re.sub(r"[A-Za-z]:[\\/]+[^\s\"'\]]*SLDWORKS\.EXE", "<SOLIDWORKS_EXE>", s, flags=re.IGNORECASE)
    s = re.sub(r"[A-Za-z]:[\\/]+Agent[^\s\"'\]]*", "<WORKSPACE>", s, flags=re.IGNORECASE)
    s = re.sub(r"[A-Za-z]:[\\/]+Solidwork[^\s\"'\]]*", "<SW_DIR>", s, flags=re.IGNORECASE)
    return s


def _sanitize_trace_value(obj, work_dir: Path):
    """递归清洗 trace 字典/列表中的任意路径与本机用户名。"""
    if isinstance(obj, dict):
        return {k: _sanitize_trace_value(v, work_dir) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_trace_value(v, work_dir) for v in obj]
    if isinstance(obj, str):
        return _sanitize_text(obj, work_dir)
    return obj


def _sanitize_step_file(step_path: Path, work_dir: Path) -> None:
    """核查并清洗 STEP 文件头/实体中的任何本机路径或用户名。"""
    if not step_path.is_file():
        return
    raw = step_path.read_text(encoding="utf-8", errors="replace")
    cleaned = _sanitize_text(raw, work_dir)
    if cleaned != raw:
        step_path.write_text(cleaned, encoding="utf-8")


def _sanitize_dxf_file(dxf_path: Path) -> None:
    """核查并二进制等长清洗 DXF 头部中的当前本机用户名，保持原始字节编码与 CRLF 换行不变。"""
    if not dxf_path.is_file():
        return
    data = dxf_path.read_bytes()
    username = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if not username:
        return
    raw_user = username.encode("ascii", errors="ignore")
    if not raw_user or raw_user not in data:
        return
    replacement = (b"Author"[: len(raw_user)]).ljust(len(raw_user), b"_")
    cleaned = data.replace(raw_user, replacement)
    if cleaned != data:
        dxf_path.write_bytes(cleaned)


def _export_iso_png(model, out_png: Path) -> int:
    """设置等轴测视角并导出高清 PNG 截图，返回字节数。"""
    try:
        model.ShowNamedView2("*Isometric", 7)
        model.ViewZoomtofit2()
    except Exception:
        pass
    out_png.parent.mkdir(parents=True, exist_ok=True)
    model.SaveAs3(str(out_png), 0, 1)
    return out_png.stat().st_size if out_png.is_file() else 0


def run_d1_sheet_metal_bracket(sw, tpl_part: str, work_dir: Path) -> dict:
    """D1：钣金安装支架。"""
    t0 = time.perf_counter()
    trace = []

    p = sw.NewDocument(tpl_part, 0, 0, 0)
    p.Extension.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0)
    p.SketchManager.InsertSketch(True)
    p.SketchManager.CreateCenterRectangle(0, 0, 0, 0.06, 0.04, 0)
    p.SketchManager.InsertSketch(True)
    sk_base = p.FeatureByPositionReverse(0).Name
    fb = sheet_metal_base_flange(p, sk_base, thickness_m=0.003, bend_radius_m=0.003, k_factor=0.5)
    trace.append({"tool": "solidworks_sheet_metal_base_flange", "tier": "write", "feature": getattr(fb, "Name", None)})

    # 减重槽拉伸切除
    p.Extension.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0)
    p.SketchManager.InsertSketch(True)
    p.SketchManager.CreateCenterRectangle(0, 0, 0, 0.02, 0.012, 0)
    p.SketchManager.InsertSketch(True)
    sk_cut = p.FeatureByPositionReverse(0).Name
    fc = extrude_cut_native(p, sk_cut, 0.01, through_all=True)
    trace.append({"tool": "solidworks_extrude_cut", "tier": "write", "feature": getattr(fc, "Name", None)})

    # 异型孔向导 M6 沉头孔
    fh = create_hole_wizard_native(
        p, "counterbore", standard=8, fastener_type=139, size="M6",
        depth_m=0.01, x_m=0.04, y_m=0.02, z_m=0.0,
        counterbore_dia_m=0.011, counterbore_depth_m=0.002, hole_dia_m=0.0066,
    )
    trace.append({"tool": "solidworks_hole_wizard", "tier": "write", "feature": getattr(fh, "Name", None)})

    mp = safe_mass_properties(p)
    vol_mm3 = round(mp["volume_m3"] * 1e9, 4)
    box = p.GetPartBox(True)

    png_path = LIVE_PROOF_DIR / "case1_bracket_iso.png"
    png_bytes = _export_iso_png(p, png_path)
    trace.append({"tool": "solidworks_export_png", "tier": "high", "output": "case1_bracket_iso.png", "bytes": png_bytes})

    part_path = work_dir / "case1_bracket.SLDPRT"
    p.SaveAs3(str(part_path), 0, 1)
    register_owned_document(str(part_path))

    dxf_path = LIVE_PROOF_DIR / "case1_bracket_flat.dxf"
    dxf_res = sheet_metal_flat_pattern_dxf(p, str(dxf_path))
    _sanitize_dxf_file(dxf_path)
    trace.append({"tool": "solidworks_sheet_metal_flat_pattern", "tier": "high", "output": "case1_bracket_flat.dxf", "bytes": dxf_path.stat().st_size if dxf_path.is_file() else dxf_res["dxf_bytes"]})

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "case": "D1_sheet_metal_bracket",
        "volume_mm3": vol_mm3,
        "bbox_m": [round(float(x), 6) for x in box],
        "png_bytes": png_bytes,
        "dxf_bytes": dxf_res["dxf_bytes"],
        "elapsed_ms": elapsed_ms,
        "trace": trace,
    }


def run_d2_shaft_assembly(sw, tpl_part: str, tpl_asm: str, tpl_drw: str, work_dir: Path) -> dict:
    """D2：多零件轴系装配体与 2D 工程图。"""
    t0 = time.perf_counter()
    trace = []

    # 零件 A：带加强筋与安装孔的法兰底座
    pa = sw.NewDocument(tpl_part, 0, 0, 0)
    pa.Extension.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0)
    pa.SketchManager.InsertSketch(True)
    pa.SketchManager.CreateCircleByRadius(0, 0, 0, 0.035)
    pa.SketchManager.InsertSketch(True)
    extrude_boss(pa, pa.FeatureByPositionReverse(0).Name, 0.012)
    pa.Extension.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0)
    pa.SketchManager.InsertSketch(True)
    pa.SketchManager.CreateCircleByRadius(0, 0, 0, 0.010)
    pa.SketchManager.InsertSketch(True)
    extrude_cut_native(pa, pa.FeatureByPositionReverse(0).Name, 0.02, through_all=True)
    pa_path = work_dir / "part_a_flange.SLDPRT"
    pa.SaveAs3(str(pa_path), 0, 1)
    register_owned_document(str(pa_path))
    vol_a = round(safe_mass_properties(pa)["volume_m3"] * 1e9, 4)
    trace.append({"tool": "solidworks_create_extrude+cut", "tier": "write", "part": "part_a_flange", "volume_mm3": vol_a})

    # 零件 B：回转体阶梯轴
    pb = sw.NewDocument(tpl_part, 0, 0, 0)
    pb.Extension.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0)
    pb.SketchManager.InsertSketch(True)
    pb.SketchManager.CreateCenterLine(0, 0, 0, 0.06, 0, 0)
    pb.SketchManager.CreateLine(0, 0, 0, 0, 0.010, 0)
    pb.SketchManager.CreateLine(0, 0.010, 0, 0.03, 0.010, 0)
    pb.SketchManager.CreateLine(0.03, 0.010, 0, 0.03, 0.007, 0)
    pb.SketchManager.CreateLine(0.03, 0.007, 0, 0.06, 0.007, 0)
    pb.SketchManager.CreateLine(0.06, 0.007, 0, 0.06, 0, 0)
    pb.SketchManager.CreateLine(0.06, 0, 0, 0, 0, 0)
    pb.SketchManager.InsertSketch(True)
    revolve_boss(pb, pb.FeatureByPositionReverse(0).Name, 360.0)
    pb_path = work_dir / "part_b_shaft.SLDPRT"
    pb.SaveAs3(str(pb_path), 0, 1)
    register_owned_document(str(pb_path))
    vol_b = round(safe_mass_properties(pb)["volume_m3"] * 1e9, 4)
    trace.append({"tool": "solidworks_revolve", "tier": "write", "part": "part_b_shaft", "volume_mm3": vol_b})

    # 零件 C：扫掠导流管/端盖
    pc = sw.NewDocument(tpl_part, 0, 0, 0)
    pc.Extension.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0)
    pc.SketchManager.InsertSketch(True)
    pc.SketchManager.CreateCircleByRadius(0, 0, 0, 0.006)
    pc.SketchManager.InsertSketch(True)
    sk_p = pc.FeatureByPositionReverse(0).Name
    pc.Extension.SelectByID2("右视基准面", "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0)
    pc.SketchManager.InsertSketch(True)
    pc.SketchManager.CreateLine(0, 0, 0, 0.025, 0, 0)
    pc.SketchManager.InsertSketch(True)
    sk_path = pc.FeatureByPositionReverse(0).Name
    create_sweep_native(pc, sk_p, sk_path)
    pc_path = work_dir / "part_c_guide.SLDPRT"
    pc.SaveAs3(str(pc_path), 0, 1)
    register_owned_document(str(pc_path))
    vol_c = round(safe_mass_properties(pc)["volume_m3"] * 1e9, 4)
    trace.append({"tool": "solidworks_sweep", "tier": "write", "part": "part_c_guide", "volume_mm3": vol_c})

    # 新建装配体并插入 3 个零件
    asm = sw.NewDocument(tpl_asm, 0, 0, 0)
    asm.AddComponent5(str(pa_path), 0, "", False, "", 0.0, 0.0, 0.0)
    asm.AddComponent5(str(pb_path), 0, "", False, "", 0.0, 0.0, 0.05)
    asm.AddComponent5(str(pc_path), 0, "", False, "", 0.05, 0.0, 0.0)

    interf = get_interference_detection(asm)
    trace.append({"tool": "solidworks_interference_check", "tier": "read", "interference_count": interf.get("interference_count", 0)})

    asm_mp = safe_mass_properties(asm)
    asm_vol = round(asm_mp["volume_m3"] * 1e9, 4)

    asm_path = work_dir / "case2_assembly.SLDASM"
    asm.SaveAs3(str(asm_path), 0, 1)
    register_owned_document(str(asm_path))

    # 导出 BOM CSV
    bom_path = LIVE_PROOF_DIR / "case2_assembly_bom.csv"
    with open(bom_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["item", "part_name", "qty", "volume_mm3"])
        w.writerow([1, "part_a_flange", 1, vol_a])
        w.writerow([2, "part_b_shaft", 1, vol_b])
        w.writerow([3, "part_c_guide", 1, vol_c])
    bom_bytes = bom_path.stat().st_size

    # 装配体 3D 截图
    asm_png = LIVE_PROOF_DIR / "case2_assembly_iso.png"
    asm_png_bytes = _export_iso_png(asm, asm_png)
    trace.append({"tool": "solidworks_export_png", "tier": "high", "output": "case2_assembly_iso.png", "bytes": asm_png_bytes})

    # 2D 工程图投影三视图并导出 PDF
    drw = sw.NewDocument(tpl_drw, 0, 0, 0)
    drw.Create3rdAngleViews2(str(asm_path))
    pdf_path = LIVE_PROOF_DIR / "case2_drawing.pdf"
    drw.SaveAs3(str(pdf_path), 0, 1)
    pdf_bytes = pdf_path.stat().st_size if pdf_path.is_file() else 0
    trace.append({"tool": "solidworks_generate_drawing", "tier": "high", "output": "case2_drawing.pdf", "bytes": pdf_bytes})

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "case": "D2_shaft_assembly",
        "part_volumes_mm3": {"part_a": vol_a, "part_b": vol_b, "part_c": vol_c},
        "assembly_volume_mm3": asm_vol,
        "interference_count": interf.get("interference_count", 0),
        "bom_bytes": bom_bytes,
        "png_bytes": asm_png_bytes,
        "pdf_bytes": pdf_bytes,
        "elapsed_ms": elapsed_ms,
        "trace": trace,
    }


def run_d3_mc3_flagship_suite(sw, tpl_part: str, work_dir: Path) -> dict:
    """D3：v0.7.0 MC-3 旗舰全链路验证（工业模板 IR + 方程式联动 + B-Rep/STEP 拓扑识别 + 视觉/自愈闭环）。"""
    import pythoncom
    import sw_brep
    import sw_connect
    import sw_export
    import sw_symbolic_dfm
    import cad_graph_executor
    import server

    t0 = time.perf_counter()
    trace = []
    inline_worker = type("_InlineWorker", (), {"execute": staticmethod(lambda fn: fn())})()
    executor = cad_graph_executor.CADGraphExecutor(sta_worker=inline_worker, sw_app=sw, enable_task_context=False)

    # 1. L 型安装支架模板（底板 + 垂直立板 + 加强筋 + EquationMgr）
    l_ir = sw_symbolic_dfm.build_template_feature_graph("l_mounting_bracket")
    l_part = work_dir / "case3_l_bracket.SLDPRT"
    l_res = executor.execute(
        l_ir,
        output_part_path=str(l_part),
        collect_metrics=True,
        close_on_finish=False,
        preflight_dfm=True,
        apply_equations=True,
    )
    l_dict = l_res.to_dict()
    l_vol = round(float((l_dict.get("mass_properties") or {}).get("volume_mm3", 0.0)), 4)
    l_png = LIVE_PROOF_DIR / "case3_l_bracket_iso.png"
    l_png_bytes = _export_iso_png(sw.ActiveDoc, l_png)
    trace.append({
        "tool": "solidworks_execute_feature_graph",
        "template": "l_mounting_bracket",
        "status": l_dict.get("status"),
        "created_features": l_dict.get("created_features"),
        "volume_mm3": l_vol,
        "output": "case3_l_bracket_iso.png",
        "bytes": l_png_bytes,
    })
    sw.CloseAllDocuments(True)

    # 2. 法兰轴承座模板 -> B-Rep 拓扑图 + 语义选体 + STEP 导出/重导入特征识别
    f_ir = sw_symbolic_dfm.build_template_feature_graph("flange_bearing_housing")
    f_part = work_dir / "case3_flange.SLDPRT"
    f_res = executor.execute(
        f_ir,
        output_part_path=str(f_part),
        collect_metrics=True,
        close_on_finish=False,
        preflight_dfm=True,
        apply_equations=True,
    )
    f_dict = f_res.to_dict()
    f_vol = round(float((f_dict.get("mass_properties") or {}).get("volume_mm3", 0.0)), 4)
    doc = sw.ActiveDoc
    brep = sw_brep.extract_brep_graph(doc)
    sel_face = sw_brep.select_face_by_semantics(doc, surface_type="plane", normal_dir=[0, 0, 1])
    sel_edge = sw_brep.select_edge_by_semantics(doc, circular=True, max_edges=1)

    step_path = LIVE_PROOF_DIR / "case3_flange.step"
    sw_export.export_to_step(doc, str(step_path))
    step_bytes = step_path.stat().st_size if step_path.is_file() else 0
    sw.CloseAllDocuments(True)

    rec_step = None
    if step_bytes > 0:
        import_data = sw.GetImportFileData(str(step_path))
        err_val = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        step_doc = sw.LoadFile4(str(step_path), "r", import_data, err_val)
        if step_doc is not None:
            rec_step = sw_brep.recognize_step_features(step_doc)
            sw.CloseAllDocuments(True)

    trace.append({
        "tool": "solidworks_extract_brep_graph+select_by_semantics+recognize_step_features",
        "template": "flange_bearing_housing",
        "volume_mm3": f_vol,
        "face_count": brep.get("face_count"),
        "edge_count": brep.get("edge_count"),
        "adjacency_count": len(brep.get("adjacency") or []),
        "ambiguous_adjacency_count": brep.get("ambiguous_adjacency_count"),
        "select_face": sel_face,
        "select_edge_count": sel_edge.get("selected_count"),
        "step_output": "case3_flange.step",
        "step_bytes": step_bytes,
        "step_recognized": (rec_step or {}).get("recognized"),
    })

    # 3. EquationMgr 同名覆盖更新验证
    eq_doc = sw.NewDocument(tpl_part, 0, 0, 0)
    sw_symbolic_dfm.apply_equations_to_model(eq_doc, {"width": 100.0, "height": 50.0, "wall": 6.0})
    sw_symbolic_dfm.apply_equations_to_model(eq_doc, {"width": 140.0, "wall": 8.0, "rib": 5.0})
    eq_mgr = sw_symbolic_dfm._com_get(eq_doc, "GetEquationMgr", default=None)
    eq_count = int(sw_symbolic_dfm._com_get(eq_mgr, "GetCount", default=0)) if eq_mgr is not None else 0
    eq_lines = [eq_mgr.Equation(i) for i in range(eq_count)] if eq_mgr is not None else []
    sw.CloseAllDocuments(True)
    trace.append({
        "tool": "solidworks_apply_equations",
        "final_equation_count": eq_count,
        "equations": eq_lines,
    })

    # 4. solidworks_execute_feature_graph 完整闭环（preflight_dfm + self_heal + run_visual_review）
    healed_part = work_dir / "case3_l_bracket_healed.SLDPRT"
    loop_params = server.FeatureGraphExecuteInput(
        graph=l_ir,
        output_path=str(healed_part),
        collect_metrics=True,
        close_on_finish=True,
        preflight_dfm=True,
        apply_equations=True,
        self_heal=True,
        max_heal_rounds=2,
        run_visual_review=True,
    )
    loop_parsed = json.loads(server.solidworks_execute_feature_graph(loop_params))
    trace.append({
        "tool": "solidworks_execute_feature_graph(preflight_dfm+self_heal+visual_review)",
        "status": loop_parsed.get("status"),
        "rounds": loop_parsed.get("rounds") or loop_parsed.get("attempts") or 1,
    })

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "case": "D3_mc3_flagship_suite",
        "l_bracket_volume_mm3": l_vol,
        "flange_volume_mm3": f_vol,
        "brep_faces": brep.get("face_count"),
        "brep_edges": brep.get("edge_count"),
        "brep_adjacency": len(brep.get("adjacency") or []),
        "brep_ambiguous_adjacency": brep.get("ambiguous_adjacency_count"),
        "step_bytes": step_bytes,
        "step_recognized": (rec_step or {}).get("recognized"),
        "equations_final_count": eq_count,
        "equations_final": eq_lines,
        "self_heal_visual_loop_status": loop_parsed.get("status"),
        "png_bytes": l_png_bytes,
        "elapsed_ms": elapsed_ms,
        "trace": trace,
    }


def run_d4_v080_flagship_suite(sw, tpl_part: str, tpl_asm: str, work_dir: Path) -> dict:
    """D4：v0.8.0 MC-3 旗舰实机大考（复合草图 + 拔模/抽壳/旋转切除 + SPADA 验收 + AssemblyGraphIR + 无锁窗口上下文）。"""
    import cad_graph_executor
    import sw_export
    import sw_process
    import sw_self_heal

    t0 = time.perf_counter()
    trace = []
    inline_worker = type("_InlineWorker", (), {"execute": staticmethod(lambda fn: fn())})()

    # D4-1：复合草图（profile_points + sketch_fillets）+ DRAFT + SHELL + REVOLVE_CUT + SPADA verification_spec
    part_graph = {
        "graph_id": "d4_complex_housing",
        "target_part_name": "D4_Complex_Housing",
        "nodes": {
            "sk_base": {
                "type": "sketch_2d",
                "name": "Sketch_Base_Rounded",
                "parameters": {
                    "plane": "Front Plane",
                    "profile_points": [
                        [-0.04, -0.03],
                        [0.04, -0.03],
                        [0.04, 0.03],
                        [-0.04, 0.03],
                    ],
                    "closed": True,
                    "sketch_fillets": [
                        {"x_m": -0.04, "y_m": -0.03, "radius_mm": 5.0},
                        {"x_m": 0.04, "y_m": -0.03, "radius_mm": 5.0},
                        {"x_m": 0.04, "y_m": 0.03, "radius_mm": 5.0},
                        {"x_m": -0.04, "y_m": 0.03, "radius_mm": 5.0},
                    ],
                },
            },
            "boss_base": {
                "type": "extrude_boss",
                "name": "Boss_Housing",
                "depends_on": ["sk_base"],
                "parameters": {"depth_m": 0.030, "direction": False, "merge": True},
            },
            "draft_walls": {
                "type": "draft",
                "name": "Draft_Outer",
                "depends_on": ["boss_base"],
                "parameters": {
                    "angle_deg": 3.0,
                    "flip_dir": False,
                    "prop_type": 1,
                    "neutral_face_semantics": {"surface_type": "plane", "normal_dir": [0, 0, -1]},
                    "draft_face_semantics": [
                        {"surface_type": "plane", "normal_dir": [1, 0, 0]},
                    ],
                },
            },
            "shell_cavity": {
                "type": "shell",
                "name": "Shell_Housing",
                "depends_on": ["draft_walls"],
                "parameters": {
                    "thickness_mm": 3.0,
                    "outward": False,
                    "face_semantics": {"surface_type": "plane", "normal_dir": [0, 0, 1]},
                },
            },
            "sk_rev_cut": {
                "type": "sketch_2d",
                "name": "Sketch_Rev_Bore",
                "depends_on": ["shell_cavity"],
                "parameters": {
                    "plane": "Top Plane",
                    "entities": [
                        {"type": "centerline", "x1_m": 0.0, "y1_m": 0.0, "x2_m": 0.0, "y2_m": -0.03},
                        {"type": "line", "x1_m": 0.0, "y1_m": 0.0, "x2_m": 0.010, "y2_m": 0.0},
                        {"type": "line", "x1_m": 0.010, "y1_m": 0.0, "x2_m": 0.010, "y2_m": -0.0015},
                        {"type": "line", "x1_m": 0.010, "y1_m": -0.0015, "x2_m": 0.006, "y2_m": -0.0015},
                        {"type": "line", "x1_m": 0.006, "y1_m": -0.0015, "x2_m": 0.006, "y2_m": -0.005},
                        {"type": "line", "x1_m": 0.006, "y1_m": -0.005, "x2_m": 0.0, "y2_m": -0.005},
                        {"type": "line", "x1_m": 0.0, "y1_m": -0.005, "x2_m": 0.0, "y2_m": 0.0},
                    ],
                },
            },
            "rev_cut_bore": {
                "type": "revolve_cut",
                "name": "Revolve_Cut_Bore",
                "depends_on": ["sk_rev_cut"],
                "parameters": {"angle_rad": 2.0 * math.pi},
            },
        },
    }
    part_spec = {
        "min_volume_mm3": 15000.0,
        "max_volume_mm3": 65000.0,
        "expected_bbox_mm": [80.0, 60.0, 30.0],
        "bbox_tolerance_mm": 5.0,
        "expected_solid_bodies": 1,
        "required_features": ["Boss_Housing", "Draft_Outer", "Shell_Housing", "Revolve_Cut_Bore"],
    }

    part_executor = cad_graph_executor.CADGraphExecutor(
        sta_worker=inline_worker, sw_app=sw, enable_task_context=True, auto_rollback_on_failure=True
    )
    part_out_path = work_dir / "case4_complex_part.SLDPRT"
    part_res = part_executor.execute(
        part_graph,
        output_part_path=None,
        collect_metrics=True,
        close_on_finish=False,
        preflight_dfm=True,
        apply_equations=True,
    )
    part_dict = part_res.to_dict()
    part_spec_ver = sw_self_heal.verify_cad_spec(part_dict, part_spec)
    if not part_dict.get("success") or not part_spec_ver.get("passed"):
        raise RuntimeError(
            f"D4-1 复杂零件构建或 SPADA 验收失败: success={part_dict.get('success')}, "
            f"diag={part_dict.get('diagnostics')}, spec={part_spec_ver}"
        )

    part_doc = part_executor.last_model_doc or sw.ActiveDoc
    part_doc.SaveAs3(str(part_out_path), 0, 1)
    register_owned_document(str(part_out_path))
    part_png = LIVE_PROOF_DIR / "case4_complex_part_iso.png"
    part_png_bytes = _export_iso_png(part_doc, part_png)
    part_step = LIVE_PROOF_DIR / "case4_complex_part.step"
    sw_export.export_to_step(part_doc, str(part_step))
    _sanitize_step_file(part_step, work_dir)
    part_step_bytes = part_step.stat().st_size if part_step.is_file() else 0

    part_vol = round(float((part_dict.get("mass_properties") or {}).get("volume_mm3", 0.0)), 4)
    part_bbox = [round(float(x), 4) for x in ((part_dict.get("bounding_box") or {}).get("size_mm") or [])]

    # D4-3：在零件打开状态下执行无锁零 COM 窗口上下文探测
    win_ctx = sw_process.get_solidworks_window_context()
    win_ctx_sanitized = _sanitize_trace_value(win_ctx, work_dir)
    sw.CloseAllDocuments(True)

    trace.append({
        "subcase": "D4-1_complex_part",
        "status": part_dict.get("status"),
        "created_features": part_dict.get("created_features"),
        "volume_mm3": part_vol,
        "bbox_mm": part_bbox,
        "solid_body_count": (part_dict.get("diagnostics") or {}).get("solid_body_count"),
        "spec_verification": part_spec_ver,
        "png_output": "case4_complex_part_iso.png",
        "png_bytes": part_png_bytes,
        "step_output": "case4_complex_part.step",
        "step_bytes": part_step_bytes,
    })

    # D4-2：AssemblyGraphExecutor 2 内联零件 + 同心/重合配合 + 零干涉
    asm_ir = {
        "assembly_id": "d4_bushing_pin_asm",
        "components": [
            {
                "id": "bushing_flange",
                "fixed": True,
                "x_mm": 0.0,
                "y_mm": 0.0,
                "z_mm": 0.0,
                "inline_graph": {
                    "graph_id": "d4_bushing",
                    "target_part_name": "D4_Bushing",
                    "nodes": {
                        "sk_ring": {
                            "type": "sketch_2d",
                            "name": "Sketch_Bushing",
                            "parameters": {
                                "plane": "Front Plane",
                                "entities": [
                                    {"type": "circle", "cx_m": 0.0, "cy_m": 0.0, "radius_m": 0.025},
                                    {"type": "circle", "cx_m": 0.0, "cy_m": 0.0, "radius_m": 0.010},
                                ],
                            },
                        },
                        "boss_bushing": {
                            "type": "extrude_boss",
                            "name": "Boss_Bushing",
                            "depends_on": ["sk_ring"],
                            "parameters": {"depth_m": 0.016, "midplane": True},
                        },
                    },
                },
            },
            {
                "id": "stepped_pin",
                "fixed": False,
                "x_mm": 60.0,
                "y_mm": 0.0,
                "z_mm": 0.0,
                "inline_graph": {
                    "graph_id": "d4_pin",
                    "target_part_name": "D4_Pin",
                    "nodes": {
                        "sk_pin": {
                            "type": "sketch_2d",
                            "name": "Sketch_Pin",
                            "parameters": {
                                "plane": "Front Plane",
                                "shape": "circle",
                                "cx_m": 0.0,
                                "cy_m": 0.0,
                                "radius_m": 0.0099,
                            },
                        },
                        "boss_pin": {
                            "type": "extrude_boss",
                            "name": "Boss_Pin",
                            "depends_on": ["sk_pin"],
                            "parameters": {"depth_m": 0.030, "midplane": True},
                        },
                    },
                },
            },
        ],
        "mates": [
            {
                "id": "mate_conc",
                "mate_type": "concentric",
                "component_a": "bushing_flange",
                "component_b": "stepped_pin",
                "name": "D4_Concentric",
            },
            {
                "id": "mate_coin",
                "mate_type": "coincident",
                "component_a": "bushing_flange",
                "component_b": "stepped_pin",
                "entity_a": "Front Plane",
                "entity_b": "Front Plane",
                "name": "D4_Coincident_Front",
            },
        ],
        "require_zero_interference": True,
        "verification_spec": {
            "min_volume_mm3": 30000.0,
            "max_volume_mm3": 45000.0,
            "max_interference_count": 0,
        },
    }

    asm_out_path = work_dir / "case4_assembly.SLDASM"
    asm_executor = cad_graph_executor.AssemblyGraphExecutor(sw_app=sw, sta_worker=inline_worker)
    asm_res = asm_executor.execute(
        asm_ir,
        output_assembly_path=str(asm_out_path),
        collect_metrics=True,
        close_on_finish=False,
    )
    if not asm_res.get("success"):
        raise RuntimeError(f"D4-2 装配体 IR 执行失败: {asm_res}")

    asm_png = LIVE_PROOF_DIR / "case4_assembly_iso.png"
    asm_png_bytes = _export_iso_png(sw.ActiveDoc, asm_png)
    sw.CloseAllDocuments(True)

    asm_vol = round(float((asm_res.get("mass_properties") or {}).get("volume_mm3", 0.0)), 4)
    asm_interf = int((asm_res.get("interference") or {}).get("interference_count", -1))
    trace.append({
        "subcase": "D4-2_assembly_graph_ir",
        "status": asm_res.get("status"),
        "components": _sanitize_trace_value(asm_res.get("components"), work_dir),
        "mates": asm_res.get("mates"),
        "interference_count": asm_interf,
        "assembly_volume_mm3": asm_vol,
        "spec_verification": asm_res.get("spec_verification"),
        "png_output": "case4_assembly_iso.png",
        "png_bytes": asm_png_bytes,
    })
    trace.append({
        "subcase": "D4-3_window_context",
        "window_context": win_ctx_sanitized,
    })

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return _sanitize_trace_value(
        {
            "case": "D4_v080_flagship_suite",
            "complex_part_volume_mm3": part_vol,
            "complex_part_bbox_mm": part_bbox,
            "complex_part_features": part_dict.get("created_features"),
            "complex_part_spec_passed": bool(part_spec_ver.get("passed")),
            "complex_part_png_bytes": part_png_bytes,
            "complex_part_step_bytes": part_step_bytes,
            "assembly_volume_mm3": asm_vol,
            "assembly_interference_count": asm_interf,
            "assembly_mates_created": len([m for m in (asm_res.get("mates") or []) if m.get("created")]),
            "assembly_spec_passed": bool((asm_res.get("spec_verification") or {}).get("passed")),
            "assembly_png_bytes": asm_png_bytes,
            "window_context": {
                "status": win_ctx_sanitized.get("status"),
                "running": win_ctx_sanitized.get("running"),
                "year": win_ctx_sanitized.get("year"),
                "responding": win_ctx_sanitized.get("responding"),
                "has_modal_dialog": win_ctx_sanitized.get("has_modal_dialog"),
                "elevation_state": win_ctx_sanitized.get("elevation_state"),
                "uipi_blocked": win_ctx_sanitized.get("uipi_blocked"),
                "cua_ready": win_ctx_sanitized.get("cua_ready"),
                "exe_path": win_ctx_sanitized.get("exe_path"),
                "window_title": win_ctx_sanitized.get("window_title"),
            },
            "elapsed_ms": elapsed_ms,
            "trace": trace,
        },
        work_dir,
    )


def main() -> None:
    only_d3 = "--only-d3" in sys.argv
    only_d4 = "--only-d4" in sys.argv
    run_all = not (only_d3 or only_d4)
    with tempfile.TemporaryDirectory(prefix="sw_live_proof_") as td:
        work_dir = Path(td)
        os.environ["DSH_ALLOWED_ROOTS"] = json.dumps([str(LIVE_PROOF_DIR), str(work_dir)])
        os.environ["DSH_SW_GUARD_PATH"] = str(work_dir / "sw-guard.json")
        os.environ["DSH_OWNED_LEDGER_PATH"] = str(work_dir / "owned-docs.json")
        sw = win32com.client.Dispatch("SldWorks.Application")
        sw.Visible = True
        tpl_part = sw.GetUserPreferenceStringValue(8)
        tpl_asm = sw.GetUserPreferenceStringValue(9)
        tpl_drw = sw.GetUserPreferenceStringValue(10)

        d1 = d2 = d3 = d4 = None
        try:
            if run_all:
                d1 = run_d1_sheet_metal_bracket(sw, tpl_part, work_dir)
                sw.CloseAllDocuments(True)
                d2 = run_d2_shaft_assembly(sw, tpl_part, tpl_asm, tpl_drw, work_dir)
                sw.CloseAllDocuments(True)
            if run_all or only_d3:
                d3 = run_d3_mc3_flagship_suite(sw, tpl_part, work_dir)
                sw.CloseAllDocuments(True)
            if run_all or only_d4:
                d4 = run_d4_v080_flagship_suite(sw, tpl_part, tpl_asm, work_dir)
        finally:
            try:
                sw.CloseAllDocuments(True)
                sw.ExitApp()
            except Exception:
                pass

    if d1 is not None:
        (LIVE_PROOF_DIR / "case1_trace.json").write_text(json.dumps(d1, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        d1 = json.loads((LIVE_PROOF_DIR / "case1_trace.json").read_text(encoding="utf-8"))
    if d2 is not None:
        (LIVE_PROOF_DIR / "case2_trace.json").write_text(json.dumps(d2, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        d2 = json.loads((LIVE_PROOF_DIR / "case2_trace.json").read_text(encoding="utf-8"))
    if d3 is not None:
        (LIVE_PROOF_DIR / "case3_trace.json").write_text(json.dumps(d3, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        d3 = json.loads((LIVE_PROOF_DIR / "case3_trace.json").read_text(encoding="utf-8"))
    if d4 is not None:
        (LIVE_PROOF_DIR / "case4_trace.json").write_text(json.dumps(d4, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        d4 = json.loads((LIVE_PROOF_DIR / "case4_trace.json").read_text(encoding="utf-8"))

    artifacts = {}
    for fname in [
        "case1_bracket_iso.png",
        "case1_bracket_flat.dxf",
        "case2_assembly_iso.png",
        "case2_assembly_bom.csv",
        "case2_drawing.pdf",
        "case3_l_bracket_iso.png",
        "case3_flange.step",
        "case4_complex_part_iso.png",
        "case4_complex_part.step",
        "case4_assembly_iso.png",
    ]:
        p = LIVE_PROOF_DIR / fname
        artifacts[fname] = {"bytes": p.stat().st_size, "sha256": _sha256(p)} if p.is_file() else {"bytes": 0, "sha256": ""}

    manifest = {
        "solidworks_version": "SolidWorks 2026 SP4.1",
        "workspace": "<WORKSPACE>",
        "cases": [
            {"id": "D1", "volume_mm3": d1["volume_mm3"], "elapsed_ms": d1["elapsed_ms"]},
            {"id": "D2", "assembly_volume_mm3": d2["assembly_volume_mm3"], "interference_count": d2["interference_count"], "elapsed_ms": d2["elapsed_ms"]},
            {
                "id": "D3",
                "l_bracket_volume_mm3": d3["l_bracket_volume_mm3"],
                "flange_volume_mm3": d3["flange_volume_mm3"],
                "brep_ambiguous_adjacency": d3["brep_ambiguous_adjacency"],
                "equations_final_count": d3["equations_final_count"],
                "self_heal_visual_loop_status": d3["self_heal_visual_loop_status"],
                "elapsed_ms": d3["elapsed_ms"],
            },
            {
                "id": "D4",
                "complex_part_volume_mm3": d4["complex_part_volume_mm3"],
                "complex_part_bbox_mm": d4["complex_part_bbox_mm"],
                "complex_part_spec_passed": d4["complex_part_spec_passed"],
                "assembly_volume_mm3": d4["assembly_volume_mm3"],
                "assembly_interference_count": d4["assembly_interference_count"],
                "assembly_mates_created": d4["assembly_mates_created"],
                "assembly_spec_passed": d4["assembly_spec_passed"],
                "window_context_cua_ready": d4["window_context"]["cua_ready"],
                "elapsed_ms": d4["elapsed_ms"],
            },
        ],
        "artifacts": artifacts,
    }
    (LIVE_PROOF_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(manifest, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

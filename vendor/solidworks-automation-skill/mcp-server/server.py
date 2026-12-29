"""

SolidWorks MCP Server.



This MCP server wraps the existing solidworks-automation skill scripts so MCP

clients can operate a local Windows SolidWorks desktop session through Python

COM. It intentionally serializes all tool calls because SolidWorks COM is a

single-user desktop automation surface.



It speaks MCP over ``stdio`` by default. Pass ``--transport streamable-http`` to

serve the same tools over HTTP instead, so a client running on another machine

can connect without spawning a local child process.

"""

from __future__ import annotations



import argparse

import base64

import importlib

import importlib.util

import json

import math

import os

import platform

import sys

import threading

import time

import uuid

from contextlib import redirect_stdout

from enum import Enum

from pathlib import Path

from typing import Annotated, Any, Dict, Literal, Optional, Union, get_args, get_origin



try:
    from mcp.server.fastmcp import FastMCP, Image as _McpImage
    import mcp.server.fastmcp.server as _fmcp_srv_mod
except ModuleNotFoundError:
    from mcp.server.mcpserver import MCPServer as FastMCP, Image as _McpImage
    import mcp.server.mcpserver.server as _fmcp_srv_mod

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator





_MCP_STDOUT = sys.stdout

for _stream in (_MCP_STDOUT, sys.stderr):

    if hasattr(_stream, "reconfigure"):

        _stream.reconfigure(encoding="utf-8", errors="replace")

class _ExtrudeCutInput(BaseModel):
    sketch_name: str = Field(description="Closed sketch name to cut.")
    depth_mm: float = Field(default=10.0, gt=0)
    through_all: bool = Field(default=False)
    response_format: str = Field(default="json")


class _RibInput(BaseModel):
    sketch_name: str = Field(description="Open rib profile sketch name.")
    thickness_mm: float = Field(default=5.0, gt=0)
    extrude_dir: int = Field(default=0)
    flip_material: bool = Field(default=False)
    response_format: str = Field(default="json")


class _HoleWizardInput(BaseModel):
    hole_type: str = Field(default="counterbore")
    size: str = Field(default="M6")
    depth_mm: float = Field(default=20.0, gt=0)
    x_mm: float = Field(default=0.0)
    y_mm: float = Field(default=0.0)
    z_mm: float = Field(default=0.0)
    counterbore_dia_mm: float = Field(default=11.0, gt=0)
    counterbore_depth_mm: float = Field(default=6.0, gt=0)
    hole_dia_mm: float = Field(default=6.6, gt=0)
    response_format: str = Field(default="json")


class _SweepInput(BaseModel):
    profile_sketch_name: str
    path_sketch_name: str
    response_format: str = Field(default="json")


class _LoftInput(BaseModel):
    profile_sketch_names: list[str]
    response_format: str = Field(default="json")


class _SheetMetalBaseFlangeInput(BaseModel):
    sketch_name: str
    thickness_mm: float = Field(default=2.0, gt=0)
    bend_radius_mm: float = Field(default=2.0, gt=0)
    k_factor: float = Field(default=0.5, gt=0, lt=1)
    response_format: str = Field(default="json")


class _SheetMetalEdgeFlangeInput(BaseModel):
    length_mm: float = Field(default=20.0, gt=0)
    angle_deg: float = Field(default=90.0)
    edge_index: int = Field(default=0, ge=0)
    response_format: str = Field(default="json")


class _SheetMetalFlatPatternInput(BaseModel):
    output_dxf_path: str
    response_format: str = Field(default="json")


if __name__ == "__main__":

    sys.stdout = sys.stderr





SERVER_DIR = Path(__file__).resolve().parent

if str(SERVER_DIR) not in sys.path:

    sys.path.insert(0, str(SERVER_DIR))

REPO_DIR = SERVER_DIR.parent

SCRIPTS_DIR = REPO_DIR / "scripts"

if str(REPO_DIR) not in sys.path:

    sys.path.insert(0, str(REPO_DIR))

if str(SCRIPTS_DIR) not in sys.path:

    sys.path.insert(0, str(SCRIPTS_DIR))



from scripts.sw_preflight import missing_com_dependencies, solidworks_installed  # noqa: E402

from scripts.sw_guard import SessionHealthMonitor  # noqa: E402

from scripts.core.execution import normalize_tool_payload  # noqa: E402

from artifact_access import ArtifactAccess, MAX_INLINE  # noqa: E402

_SESSION_HEALTH = SessionHealthMonitor()
_LAST_SW_INSTANCE_KEY: Optional[tuple] = None





pythoncom = None

_automation_loaded = False





def _load_automation_modules() -> None:

    """Lazy-load COM modules so the health tool can start without pywin32/comtypes."""

    global pythoncom, _automation_loaded

    if _automation_loaded:

        return

    from scripts.sw_preflight import import_com_dependencies

    import_com_dependencies(allow_install=False)



    connect = importlib.import_module("scripts.sw_connect")

    part = importlib.import_module("scripts.sw_part")

    appearance = importlib.import_module("scripts.sw_appearance")

    export = importlib.import_module("scripts.sw_export")

    review = importlib.import_module("scripts.sw_review")

    assembly = importlib.import_module("scripts.sw_assembly")

    motion = importlib.import_module("scripts.sw_motion")

    holes = importlib.import_module("scripts.sw_hole_features")

    document_data = importlib.import_module("scripts.sw_document_data")

    delivery = importlib.import_module("scripts.sw_delivery")

    drawing = importlib.import_module("scripts.sw_drawing")

    drawing_review = importlib.import_module("scripts.sw_drawing_review")

    drawing_spec = importlib.import_module("scripts.drawing_spec")

    edge_select = importlib.import_module("scripts.sw_edge_select")

    measure = importlib.import_module("scripts.sw_measure")

    design_spec = importlib.import_module("scripts.design_spec")

    build_spec = importlib.import_module("scripts.build_from_spec")



    exports = {

        "connect_solidworks": connect.connect_solidworks,

        "is_document_owned": connect.is_document_owned,

        "register_owned_document": connect.register_owned_document,

        "validate_path_against_allowed_roots": connect.validate_path_against_allowed_roots,

        "_expand_path": connect._expand_path,

        "create_empty_dispatch_variant": connect.create_empty_dispatch_variant,

        "get_com_member": connect.get_com_member,

        "mm": connect.mm,

        "new_document": connect.new_document,

        "open_document": connect.open_document,

        "activate_document": connect.activate_document,

        "save_document": connect.save_document,

        "extrude_boss": part.extrude_boss,

        "extrude_cut": part.extrude_cut,

        "extrude_midplane": part.extrude_midplane,

        "revolve_boss": part.revolve_boss,

        "fillet": part.fillet,

        "chamfer": part.chamfer,

        "shell": part.shell,

        "linear_pattern": part.linear_pattern,

        "circular_pattern": part.circular_pattern,

        "mirror_feature": part.mirror_feature,

        "rib": part.rib,

        "sketch": part.sketch,

        "sketch_circle": part.sketch_circle,

        "sketch_rectangle": part.sketch_rectangle,

        "sketch_corner_rectangle": part.sketch_corner_rectangle,

        "sketch_line": part.sketch_line,

        "sketch_slot": part.sketch_slot,

        "sketch_polygon": part.sketch_polygon,

        "sketch_spline": part.sketch_spline,

        "auto_dimension_sketch": part.auto_dimension_sketch,

        "clear_sketch_selection_cache": part.clear_sketch_selection_cache,

        "SketchSelectionRef": part.SketchSelectionRef,

        "iter_model_edges": edge_select.iter_model_edges,

        "filter_edges": edge_select.filter_edges,

        "select_edges": edge_select.select_edges,

        "describe_convexity": edge_select.describe_convexity,

        "collect_mass_properties": measure.collect_mass_properties,

        "collect_bounding_box": measure.collect_bounding_box,

        "inspect_interference": measure.inspect_interference,

        "load_design_spec": design_spec.load_design_spec,

        "validate_design_spec": design_spec.validate_design_spec,

        "build_from_spec": build_spec.build_from_spec,

        "expand_hole_patterns": build_spec.expand_hole_patterns,

        "set_component_appearance": appearance.set_component_appearance,

        "set_document_appearance": appearance.set_document_appearance,

        "export_to_dxf": export.export_to_dxf,

        "export_to_iges": export.export_to_iges,

        "export_to_parasolid": export.export_to_parasolid,

        "export_to_pdf": export.export_to_pdf,

        "export_to_step": export.export_to_step,

        "export_to_stl": export.export_to_stl,

        "batch_export_formats": export.batch_export_formats,

        "inspect_configurations": document_data.inspect_configurations,

        "activate_configuration": document_data.activate_configuration,

        "create_configuration": document_data.create_configuration,

        "update_dimension_mm": document_data.update_dimension_mm,

        "set_custom_properties": document_data.set_custom_properties,

        "export_assembly_bom_csv": delivery.export_assembly_bom_csv,

        "pack_and_go": delivery.pack_and_go,

        "run_review": review.run_review,

        "collect_geometry_measurements": review.collect_geometry_measurements,

        "validate_hole_positions": review.validate_hole_positions,

        "drawing_generate_from_spec": drawing.generate_drawing_from_spec,

        "drawing_export_sheet_to_pdf": drawing.export_sheet_to_pdf,

        "drawing_save_review_previews": review.save_review_previews,

        "drawing_inspect_bmp_preview": review.inspect_bmp_preview,

        "drawing_inspect_structure": drawing.inspect_drawing_structure,

        "drawing_review_artifacts": drawing_review.review_drawing_artifacts,

        "drawing_load_spec": drawing_spec.load_drawing_spec,

        "drawing_validate_spec": drawing_spec.validate_drawing_spec,

        "SW_MATE_COINCIDENT": assembly.SW_MATE_COINCIDENT,

        "SW_MATE_DISTANCE": assembly.SW_MATE_DISTANCE,

        "assembly_add_component": assembly.add_component,

        "add_concentric_mate_by_cylinders": assembly.add_concentric_mate_by_cylinders,

        "add_mate5_checked": assembly.add_mate5_checked,

        "collect_mate_feature_summary": assembly.collect_mate_feature_summary,

        "find_component_by_name": assembly.find_component_by_name,

        "get_component_feature_entity": assembly.get_component_feature_entity,

        "get_components": assembly.get_components,

        "resolve_component": assembly.resolve_component,

        "select_entities_for_mate": assembly.select_entities_for_mate,

        "add_constant_speed_rotary_motor_by_cylinders": motion.add_constant_speed_rotary_motor_by_cylinders,

        "calculate_and_play": motion.calculate_and_play,

        "create_motion_study": motion.create_motion_study,

        "collect_motion_study_summary": motion.collect_motion_study_summary,

        "ensure_motion_type_library": motion.ensure_motion_type_library,

        "validate_motion_studies": motion.validate_motion_studies,

        "create_blind_hole": holes.create_blind_hole,

        "create_through_hole": holes.create_through_hole,

        "create_counterbore_hole": holes.create_counterbore_hole,

        "create_countersink_hole": holes.create_countersink_hole,

        "create_semicircular_slot": holes.create_semicircular_slot,

    }

    existing_initial = globals().setdefault("_INITIAL_AUTOMATION_EXPORTS", {})
    for _exp_name, _exp_val in exports.items():
        if _exp_name not in globals() or (
            _exp_name in existing_initial and globals().get(_exp_name) is existing_initial[_exp_name]
        ):
            globals()[_exp_name] = _exp_val
        existing_initial.setdefault(_exp_name, _exp_val)

    pythoncom = importlib.import_module("pythoncom")

    _automation_loaded = True


def _safe_mcp_path(raw_path: Any, label: str = "path") -> Path:
    """Resolve and strictly enforce DSH_ALLOWED_ROOTS / DSH_DEFAULT_CWD without env or tilde expansion."""
    if isinstance(raw_path, str) and len(raw_path) > 1024:
        raise ValueError(f"{label} exceeds maximum path length (1024 chars)")
    from scripts.path_security import require_allowed_path

    return Path(require_allowed_path(raw_path, label=label))


def _safe_validator_path(raw_path: Any, label: str = "path") -> Path:
    """Fail-closed path resolution for Pydantic field_validators before any filesystem probe."""
    try:
        return _safe_mcp_path(raw_path, label=label)
    except PermissionError as exc:
        raise ValueError(str(exc)) from exc





mcp = FastMCP(

    "solidworks_mcp",

    instructions=(

        "Local SolidWorks automation over Windows COM. Tools operate on the "

        "currently running SolidWorks desktop session and should be called "

        "serially."

    ),

)


# Global fail-closed path boundary & MCP wire isError wrapper across ALL 71 @mcp.tool registrations (BUG-0016 / BUG-004 / BUG-B-02).
_orig_mcp_tool = mcp.tool


def _is_error_tool_payload(res: Any) -> bool:
    if not isinstance(res, str):
        return False
    stripped = res.strip()
    if stripped.lower().startswith("# error"):
        return True
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except Exception:
            return False
        if isinstance(parsed, dict):
            status_val = str(parsed.get("status", "")).strip().lower()
            if status_val in {"error", "failed", "fail", "blocked"}:
                return True
            if parsed.get("isError") is True or bool(parsed.get("error")):
                return True
    return False


def _to_mcp_wire_result(res: Any) -> Any:
    if _is_error_tool_payload(res):
        from mcp.types import CallToolResult, TextContent

        return CallToolResult(
            content=[TextContent(type="text", text=str(res))],
            isError=True,
        )
    return res


def _guarded_mcp_tool(*t_args, **t_kwargs):
    t_kwargs.setdefault("structured_output", False)
    decorator = _orig_mcp_tool(*t_args, **t_kwargs)

    def _wrap(fn):
        import functools
        import inspect
        from scripts.path_security import validate_nested_tool_paths

        def _extract_fmt(f_args, f_kwargs):
            for candidate in list(f_kwargs.values()) + list(f_args):
                if isinstance(candidate, ResponseFormat):
                    return candidate
                fmt = getattr(candidate, "response_format", None)
                if isinstance(fmt, ResponseFormat):
                    return fmt
            return ResponseFormat.JSON

        def _register_without_return_annotation(wrapper):
            orig_fn_ann = dict(getattr(fn, "__annotations__", {}) or {})
            stripped_ann = dict(orig_fn_ann)
            stripped_ann.pop("return", None)
            try:
                fn.__annotations__ = stripped_ann
                wrapper.__annotations__ = dict(stripped_ann)
                decorator(wrapper)
            finally:
                fn.__annotations__ = orig_fn_ann

        tool_name = str(t_kwargs.get("name") or getattr(fn, "__name__", "") or "")
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def _async_direct(*f_args, **f_kwargs):
                try:
                    validate_nested_tool_paths(f_args, tool_name=tool_name)
                    validate_nested_tool_paths(f_kwargs, tool_name=tool_name)
                except PermissionError as exc:
                    return _tool_error(exc, _extract_fmt(f_args, f_kwargs))
                return await fn(*f_args, **f_kwargs)

            @functools.wraps(fn)
            async def _async_mcp_entry(*f_args, **f_kwargs):
                res = await _async_direct(*f_args, **f_kwargs)
                return _to_mcp_wire_result(res)

            _register_without_return_annotation(_async_mcp_entry)
            return _async_direct

        @functools.wraps(fn)
        def _sync_direct(*f_args, **f_kwargs):
            try:
                validate_nested_tool_paths(f_args, tool_name=tool_name)
                validate_nested_tool_paths(f_kwargs, tool_name=tool_name)
            except PermissionError as exc:
                return _tool_error(exc, _extract_fmt(f_args, f_kwargs))
            return fn(*f_args, **f_kwargs)

        @functools.wraps(fn)
        def _sync_mcp_entry(*f_args, **f_kwargs):
            res = _sync_direct(*f_args, **f_kwargs)
            return _to_mcp_wire_result(res)

        _register_without_return_annotation(_sync_mcp_entry)
        return _sync_direct

    return _wrap


mcp.tool = _guarded_mcp_tool



_sw_lock = threading.RLock()



# 单个 SolidWorks 操作的持锁上限。超时意味着上一个操作被模态对话框阻塞，

# 必须让出控制权给调用方，而不是让整个 server 永久挂起。

DEFAULT_LOCK_TIMEOUT_SECONDS = 300.0

try:
    _env_lock_wait = float(os.environ.get("SW_LOCK_WAIT_TIMEOUT_SECONDS", "10.0"))
except Exception:
    _env_lock_wait = 10.0
DEFAULT_LOCK_WAIT_TIMEOUT_SECONDS = max(1.0, min(300.0, _env_lock_wait))



# swUserPreferenceIntegerValue_e：文档单位相关偏好项（按 SolidWorks.Interop.swconst.dll 反射值校准）。

SW_UNIT_SYSTEM_PREF = 263            # swUnitSystem

SW_UNIT_SYSTEM_CUSTOM = 4            # swUnitSystem_Custom

SW_UNITS_LINEAR_PREF = 47            # swUnitsLinear

SW_UNITS_LINEAR_DECIMALS_PREF = 49   # swUnitsLinearDecimalPlaces

SW_UNITS_DECIMALS_PREF = SW_UNITS_LINEAR_DECIMALS_PREF

SW_UNITS_ANGULAR_PREF = 51           # swUnitsAngular



# swLengthUnit_e / swAngleUnit_e 枚举值（按 SolidWorks.Interop.swconst.dll 反射值校准）。

_LINEAR_UNIT_ENUM = {

    "mm": 0, "cm": 1, "m": 2, "in": 3, "ft": 4, "mil": 9, "in_micro": 10,

}

_LINEAR_UNIT_BY_ENUM = {value: key for key, value in _LINEAR_UNIT_ENUM.items()}

_ANGULAR_UNIT_ENUM = {"deg": 0, "rad": 3}

_ANGULAR_UNIT_BY_ENUM = {value: key for key, value in _ANGULAR_UNIT_ENUM.items()}



# 供超时诊断使用的锁持有者信息。诊断工具把它原样返回给用户，让工程师能判断

# 到底是哪个操作卡住了，而不是只看到一句"超时"。

_lock_state: Dict[str, Any] = {

    "acquired_at": None,

    "thread": None,

    "operation": None,

}





class ResponseFormat(str, Enum):

    """Tool response format."""



    JSON = "json"

    MARKDOWN = "markdown"





class DocType(str, Enum):

    """Supported SolidWorks document types."""



    PART = "part"

    ASSEMBLY = "assembly"

    DRAWING = "drawing"





class ExportFormat(str, Enum):

    """Supported export formats."""



    STEP = "step"

    STL = "stl"

    IGES = "iges"

    PARASOLID = "parasolid"

    PDF = "pdf"

    DXF = "dxf"





HEADLESS_OPEN_FORMATS = {"cadstudio", "step", "iges", "brep", "stl", "obj", "glb", "dxf", "svg", "pdf", "png"}

DFM_PROCESSES = {"auto", "machining", "sheet_metal", "laser_cutting", "3d_printing", "injection_molding", "injection", "注塑", "CNC", "FDM", "SLA"}

FEA_SOLVERS = {"auto", "calculix", "elmer"}





class BasicPartShape(str, Enum):

    """Low-risk basic part primitives exposed over MCP."""



    CYLINDER = "cylinder"

    BOX = "box"





class AppearanceTarget(str, Enum):

    """Supported appearance targets."""



    DOCUMENT = "document"

    COMPONENT = "component"





class HoleFeatureKind(str, Enum):

    """Supported hole and slot feature kinds."""



    BLIND = "blind"

    THROUGH = "through"

    COUNTERBORE = "counterbore"

    COUNTERSINK = "countersink"

    SEMICIRCULAR_SLOT = "semicircular_slot"





class BaseInput(BaseModel):

    """Common Pydantic config."""



    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", str_max_length=4096, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _enforce_strict_booleans(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        for fname, finfo in cls.model_fields.items():
            if fname not in data:
                continue
            ann = finfo.annotation
            is_bool = ann is bool
            is_opt_bool = (get_origin(ann) is Union and bool in get_args(ann))
            if is_bool:
                if not isinstance(data[fname], bool):
                    raise ValueError(
                        f"Field '{fname}' must be a strict JSON boolean (true/false), got {type(data[fname]).__name__}"
                    )
            elif is_opt_bool:
                if data[fname] is not None and not isinstance(data[fname], bool):
                    raise ValueError(
                        f"Field '{fname}' must be a strict JSON boolean or null, got {type(data[fname]).__name__}"
                    )
        return data

    @model_validator(mode="after")
    def _enforce_path_field_max_length(self):
        for fname in type(self).model_fields:
            if any(tok in fname.lower() for tok in ("path", "dir", "folder", "file", "template", "model")):
                val = getattr(self, fname, None)
                if isinstance(val, str) and len(val) > 1024:
                    raise ValueError(f"{fname} exceeds maximum path length (1024 chars)")
        return self





class SolidWorksConnectInput(BaseInput):

    """Input for connecting to SolidWorks."""



    visible: bool = Field(default=True, description="Whether a newly started SolidWorks instance should be visible.")

    wait_seconds: int = Field(default=5, ge=0, le=120, description="Seconds to wait after starting SolidWorks.")

    start_if_needed: bool = Field(default=True, description="Whether to launch SolidWorks if not already running (ignored/forced False in read-only mode).")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class CadStudioBackendRouteInput(BaseInput):

    """Input for resolving a language/runtime backend from the capability matrix."""



    operation_id: str = Field(..., min_length=1, max_length=160, pattern=r"^[A-Za-z0-9._:-]+$")

    available_backends: list[str] = Field(default_factory=list, max_length=50)

    available_requirements: list[str] = Field(default_factory=list, max_length=50)

    solidworks_revision: Optional[str] = Field(default=None, max_length=40)

    exact_api: bool = Field(default=False)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class CadStudioOpenFormatInput(BaseInput):

    """Input for no-CAD open-format export from a NeutralCadDocument."""



    input_path: str = Field(..., min_length=1, description="Absolute .cadstudio.json NeutralCadDocument path.")

    output_dir: str = Field(..., min_length=1, description="Absolute output directory for open-format artifacts.")

    formats: list[str] = Field(default_factory=lambda: ["cadstudio", "step", "iges", "brep", "stl", "obj", "glb", "dxf", "svg", "pdf", "png"], min_length=1, max_length=12)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"Input must be an existing .cadstudio.json file: {value}")

        return value



    @field_validator("formats")

    @classmethod

    def formats_must_be_whitelisted(cls, values: list[str]) -> list[str]:

        normalized = [value.lower().lstrip(".") for value in values]

        unsupported = [value for value in normalized if value not in HEADLESS_OPEN_FORMATS]

        if unsupported:

            raise ValueError("Unsupported open formats: " + ", ".join(unsupported))

        return normalized





class CadStudioDxfPreviewInput(BaseInput):

    """Input for read-only DXF to PreviewScene conversion."""



    source_path: str = Field(..., min_length=1, description="Absolute existing DXF path.")

    output_path: str = Field(..., min_length=1, description="Absolute non-existing .scene.json output path.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("source_path")

    @classmethod

    def source_must_be_existing_dxf(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".dxf" or not path.is_file():

            raise ValueError(f"Source must be an existing DXF file: {value}")

        return value



    @field_validator("output_path")

    @classmethod

    def output_must_be_new_scene_json(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if not path.name.lower().endswith(".scene.json"):

            raise ValueError("Output must use the .scene.json suffix")

        if path.exists():

            raise ValueError(f"Refusing to overwrite existing PreviewScene: {path.name}")

        return value





class CadStudioDfmReviewInput(BaseInput):

    """Input for NeutralCadDocument DFM review."""



    input_path: str = Field(..., min_length=1, description="Absolute .cadstudio.json NeutralCadDocument path.")

    output_path: str = Field(..., min_length=1, description="Absolute JSON report path; existing files are versioned instead of overwritten.")

    process: str = Field(default="auto", description="auto, machining, sheet_metal, laser_cutting, 3d_printing, CNC, FDM, or SLA.")

    profile_paths: list[str] = Field(default_factory=list, max_length=8, description="Optional DFM profile JSON paths; merged as supplier capability intersection.")

    brep_evidence_path: Optional[str] = Field(default=None, description="Optional SolidWorks/OCCT B-Rep evidence JSON path.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"Input must be an existing .cadstudio.json file: {value}")

        return value



    @field_validator("output_path")

    @classmethod

    def output_path_must_be_json(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json":

            raise ValueError(f"Output must be a JSON report path: {value}")

        return value



    @field_validator("process")

    @classmethod

    def process_must_be_whitelisted(cls, value: str) -> str:

        if value not in DFM_PROCESSES:

            raise ValueError("Unsupported DFM process: " + value)

        return value



    @field_validator("profile_paths")

    @classmethod

    def profile_paths_must_exist(cls, values: list[str]) -> list[str]:

        missing = [value for value in values if not _safe_validator_path(value).is_file()]

        if missing:

            raise ValueError("DFM profile files do not exist: " + ", ".join(missing[:5]))

        return values



    @field_validator("brep_evidence_path")

    @classmethod

    def brep_evidence_must_exist(cls, value: Optional[str]) -> Optional[str]:

        if value is None:

            return value

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"B-Rep evidence must be an existing JSON file: {value}")

        return value





class CadStudioRoutingReviewInput(BaseInput):

    """Input for neutral Routing review."""



    input_path: str = Field(..., min_length=1, description="Absolute Routing JSON path.")

    output_path: str = Field(..., min_length=1, description="Absolute JSON report path; existing files are versioned instead of overwritten.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"Routing input must be an existing JSON file: {value}")

        return value



    @field_validator("output_path")

    @classmethod

    def output_path_must_be_json(cls, value: str) -> str:

        if _safe_validator_path(value).suffix.lower() != ".json":

            raise ValueError(f"Output must be a JSON report path: {value}")

        return value





class CadStudioRoutingPreflightInput(BaseInput):

    """Input for SolidWorks Routing preflight."""



    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class CadStudioFeaPreflightInput(BaseInput):

    """Input for open solver FEA preflight."""



    solver: str = Field(default="auto", description="auto, calculix, or elmer.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("solver")

    @classmethod

    def solver_must_be_whitelisted(cls, value: str) -> str:

        if value not in FEA_SOLVERS:

            raise ValueError("Unsupported FEA solver: " + value)

        return value





class CadStudioFeaPrepareInput(BaseInput):

    """Input for preparing a whitelisted CalculiX FEA deck."""



    input_path: str = Field(..., min_length=1, description="Absolute FEA 1.0 request JSON path.")

    output_dir: str = Field(..., min_length=1, description="Output directory for versioned CalculiX .inp artifacts.")

    solver: str = Field(default="auto", description="auto, calculix, or elmer.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"FEA input must be an existing JSON file: {value}")

        return value



    @field_validator("solver")

    @classmethod

    def solver_must_be_whitelisted(cls, value: str) -> str:

        if value not in FEA_SOLVERS:

            raise ValueError("Unsupported FEA solver: " + value)

        return value





class CadStudioFeaRunInput(BaseInput):

    """Input for running an approved local FEA solver."""



    input_path: str = Field(..., min_length=1, description="Absolute FEA 1.0 request JSON path.")

    output_dir: str = Field(..., min_length=1, description="Output directory for versioned solver artifacts.")

    timeout_seconds: int = Field(default=600, ge=1, le=86400, description="Solver timeout in seconds.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"FEA input must be an existing JSON file: {value}")

        return value





class CadStudioFeaConvergenceInput(BaseInput):

    """Input for running a whitelisted CalculiX mesh convergence sequence."""



    input_path: str = Field(..., min_length=1, description="Absolute FEA convergence 1.0 request JSON path.")

    output_dir: str = Field(..., min_length=1, description="Output directory for versioned convergence artifacts.")

    timeout_seconds_per_case: int = Field(default=600, ge=1, le=86400, description="Timeout for each mesh case.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"FEA convergence input must be an existing JSON file: {value}")

        return value





class CadStudioAdvancedGeometryInput(BaseInput):

    """Input for advanced surface/mold plan preflight."""



    input_path: str = Field(..., min_length=1, description="Absolute advanced geometry plan JSON path.")

    output_path: str = Field(..., min_length=1, description="Absolute JSON report path; existing files are versioned instead of overwritten.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"Advanced geometry input must be an existing JSON file: {value}")

        return value



    @field_validator("output_path")

    @classmethod

    def output_path_must_be_json(cls, value: str) -> str:

        if _safe_validator_path(value).suffix.lower() != ".json":

            raise ValueError(f"Output must be a JSON report path: {value}")

        return value





class CadStudioOcpLoftInput(BaseInput):

    """Input for creating a restricted OCP parametric loft."""



    input_path: str = Field(..., min_length=1, description="Absolute OCP Loft 1.0 JSON request path.")

    output_dir: str = Field(..., min_length=1, description="Output directory for versioned STEP/BREP/STL artifacts.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"OCP Loft input must be an existing JSON file: {value}")

        return value





class CadStudioOcpSurfaceInput(BaseInput):

    """Input for restricted OCP smooth loft, sweep, knit, or thicken."""



    input_path: str = Field(..., min_length=1, description="Absolute OCP advanced surface 1.0 JSON request path.")

    output_dir: str = Field(..., min_length=1, description="Output directory for versioned STEP/BREP/STL artifacts.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("input_path")

    @classmethod

    def input_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"OCP surface input must be an existing JSON file: {value}")

        return value





class SolidWorksHealthCheckInput(BaseInput):

    """Input for checking the local SolidWorks automation environment."""



    start_solidworks: bool = Field(default=False, description="Start/connect SolidWorks for a live COM check.")

    check_motion_type_library: bool = Field(default=True, description="Check for swmotionstudy.tlb availability.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksSketchOnPlaneInput(BaseInput):

    """Input for sketching on a plane and creating a boss extrude."""



    plane_name: str = Field(default="Front Plane", description="Sketch plane, English or Chinese name.")

    shape: Literal["circle", "rectangle", "corner_rectangle", "slot", "polygon"] = Field(

        default="circle", description="Profile shape to draw."

    )

    center_x_mm: float = Field(ge=-1000000.0, le=1000000.0, default=0.0, description="Profile center X on the sketch plane, mm.")

    center_y_mm: float = Field(ge=-1000000.0, le=1000000.0, default=0.0, description="Profile center Y on the sketch plane, mm.")

    radius_mm: Optional[float] = Field(default=None, gt=0.0, le=2500.0, description="Circle radius, mm.")

    width_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Rectangle width, mm.")

    height_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Rectangle height, mm.")

    corner_x2_mm: Optional[float] = Field(default=None, description="Corner rectangle second corner X, mm.")

    corner_y2_mm: Optional[float] = Field(default=None, description="Corner rectangle second corner Y, mm.")

    slot_end_x_mm: Optional[float] = Field(default=None, description="Slot end X in sketch coordinates, mm.")

    slot_end_y_mm: Optional[float] = Field(default=None, description="Slot end Y in sketch coordinates, mm.")

    sides: int = Field(default=6, ge=3, le=64, description="Polygon side count.")

    depth_mm: float = Field(..., gt=0.0, le=5000.0, description="Extrude depth, mm.")

    midplane: bool = Field(default=False, description="Extrude symmetrically about the sketch plane.")

    cut: bool = Field(default=False, description="Create a cut instead of a boss.")

    feature_name: Optional[str] = Field(default=None, max_length=120)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksRevolveInput(BaseInput):

    """Input for a revolve boss from a sketch profile."""



    sketch_name: str = Field(..., min_length=1, description="Profile sketch name.")

    angle_deg: float = Field(default=360.0, gt=0.0, le=360.0, description="Revolve angle, degrees.")

    axis_sketch_name: Optional[str] = Field(default=None, max_length=240, description="Optional axis sketch name.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksFilletInput(BaseInput):

    """Input for a constant-radius fillet on semantically selected edges."""



    radius_mm: float = Field(..., gt=0.0, le=2500.0, description="Fillet radius, mm.")

    axis: Literal["x", "y", "z", "vertical", "all"] = Field(

        default="z", description="Only fillet edges parallel to this axis. 'all' skips direction filtering."

    )

    min_length_mm: Optional[float] = Field(default=None, gt=0.0, description="Only edges at least this long, mm.")

    max_length_mm: Optional[float] = Field(default=None, gt=0.0, description="Only edges at most this long, mm.")

    convex_only: bool = Field(default=False, description="Only convex edges (outer corners).")

    concave_only: bool = Field(default=False, description="Only concave edges (inner corners).")

    dry_run: bool = Field(

        default=False,

        description="Only report which edges match; do not create the fillet. Use this to verify edge selection first.",

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksChamferInput(BaseInput):

    """Input for a chamfer on semantically selected edges."""



    distance_mm: float = Field(..., gt=0.0, le=2500.0, description="Chamfer distance, mm.")

    angle_deg: float = Field(default=45.0, gt=0.0, lt=90.0, description="Chamfer angle, degrees.")

    axis: Literal["x", "y", "z", "vertical", "all"] = Field(default="all", description="Edge direction filter.")

    convex_only: bool = Field(default=False)

    concave_only: bool = Field(default=False)

    dry_run: bool = Field(default=False, description="Only report matching edges; do not create the chamfer.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksShellInput(BaseInput):

    """Input for a shell feature."""



    thickness_mm: float = Field(..., gt=0.0, le=2500.0, description="Wall thickness, mm.")

    face_to_remove: Optional[str] = Field(

        default=None, max_length=240, description="Name of the face to remove (open face). Omit for a closed shell."

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksPatternInput(BaseInput):

    """Input for a linear or circular pattern of an existing feature."""



    feature_name: str = Field(..., min_length=1, max_length=240, description="Name of the feature to pattern.")

    pattern_type: Literal["linear", "circular"] = Field(default="linear")

    count: int = Field(default=2, ge=2, le=1000, description="Total instance count including the seed.")

    spacing_mm: float = Field(default=10.0, gt=0.0, description="Linear spacing between instances, mm.")

    direction: Literal["x", "y", "z"] = Field(default="x", description="Linear pattern direction.")

    axis_name: Optional[str] = Field(

        default=None, max_length=240, description="Circular pattern axis: a reference axis name or edge."

    )

    angle_deg: float = Field(default=360.0, gt=0.0, le=360.0, description="Circular pattern total angle, degrees.")

    equal_spacing: bool = Field(default=True, description="Circular pattern equal spacing.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksMirrorInput(BaseInput):

    """Input for mirroring a feature about a plane."""



    feature_name: str = Field(..., min_length=1, max_length=240, description="Feature to mirror.")

    mirror_plane_name: str = Field(default="Right Plane", max_length=240, description="Mirror plane name.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksEdgeInspectionInput(BaseInput):

    """Input for listing model edges with optional geometric filters."""



    axis: Literal["x", "y", "z", "vertical", "all"] = Field(default="all")

    circular: Optional[bool] = Field(default=None, description="True = only circular edges, False = only straight.")

    diameter_mm: Optional[float] = Field(default=None, gt=0.0, description="Filter circular edges by diameter, mm.")

    diameter_tolerance_mm: float = Field(default=0.05, ge=0.0, le=10.0)

    min_length_mm: Optional[float] = Field(default=None, gt=0.0)

    max_length_mm: Optional[float] = Field(default=None, gt=0.0)

    limit: int = Field(default=100, ge=1, le=2000, description="Maximum edges to return.")

    include_convexity: bool = Field(

        default=True, description="Compute convex/concave for each edge. Costs extra B-Rep reads."

    )

    max_inline_bytes: int = Field(

        default=16384,

        ge=0,

        le=1048576,

        description="Soft inline JSON byte budget (0 disables trimming).",

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksMassPropertiesInput(BaseInput):

    """Input for reading mass properties of the active document."""



    density_kg_m3: Optional[float] = Field(

        default=None, gt=0.0, le=30000.0,

        description="Override material density. Omit to use the material assigned in the document.",

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksBoundingBoxInput(BaseInput):

    """Input for reading the active document bounding box."""



    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksInterferenceInput(BaseInput):

    """Input for running interference detection on the active assembly."""



    treat_subassemblies_as_components: bool = Field(default=False)

    treat_coincidence_as_interference: bool = Field(

        default=False,

        description="Off by default: mating faces of bolted joints are coincident and would flood the report.",

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksUnitsInput(BaseInput):

    """Input for reading or setting document units."""



    linear_unit: Optional[str] = Field(

        default=None, pattern="^(mm|cm|m|in|ft|in_micro|mil)$",

        description="Set the linear unit. Omit to only read current units.",

    )

    angular_unit: Optional[str] = Field(

        default=None, pattern="^(deg|rad)$", description="Set the angular unit."

    )

    decimals: Optional[int] = Field(default=None, ge=0, le=8, description="Decimal places for display.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class DesignSpecValidateInput(BaseInput):

    """Input for validating a design spec file without building anything."""



    spec_path: str = Field(..., min_length=1, description="Absolute path to a design spec .json file.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class DesignSpecBuildInput(BaseInput):

    """Input for building a part from a design spec."""



    spec_path: str = Field(..., min_length=1, description="Absolute path to a design spec .json file.")

    output_path: Optional[str] = Field(

        default=None, description="Absolute .SLDPRT save path. Omit to leave the document unsaved."

    )

    template_path: Optional[str] = Field(default=None, description="Optional part template path.")

    apply_fillets: bool = Field(default=True, description="Apply the fillets section.")

    verify_geometry: bool = Field(default=True, description="Read back geometry and compare against the verify section.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class FeatureGraphCompileInput(BaseInput):

    """Input for compiling and validating a Feature Graph IR DAG."""



    graph: Dict[str, Any] = Field(..., description="Feature Graph IR dictionary representation.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class FeatureGraphExecuteInput(BaseInput):

    """Input for executing a Feature Graph IR DAG in live SolidWorks."""



    graph: Dict[str, Any] = Field(..., description="Feature Graph IR dictionary representation.")

    output_path: Optional[str] = Field(default=None, description="Optional target file path to save the generated part (.SLDPRT).")

    auto_rollback: bool = Field(default=True, description="Whether to safely roll back on modeling failure.")

    collect_metrics: bool = Field(default=True, description="Whether to collect mass properties and bounding box on success.")

    close_on_finish: bool = Field(default=False, description="Whether to close the document upon completion.")

    preflight_dfm: bool = Field(default=True, description="Run symbolic expression resolution and DFM static preflight before modeling.")

    apply_equations: bool = Field(default=True, description="Apply graph.equations to SolidWorks EquationMgr when present.")

    self_heal: bool = Field(default=False, description="Enable multi-round rollback and parameter adjustment self-healing loop.")

    max_heal_rounds: int = Field(default=3, ge=1, le=5, description="Maximum self-healing rounds when self_heal=True.")

    run_visual_review: bool = Field(default=False, description="Run multi-view visual review after successful geometry execution.")

    review_output_dir: Optional[str] = Field(default=None, description="Optional allowed directory for visual review artifacts.")

    verification_spec: Optional[Dict[str, Any]] = Field(default=None, description="Optional SPADA deterministic geometry verification spec.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class AssemblyGraphExecuteInput(BaseInput):
    """Input for executing an Assembly Graph IR in live SolidWorks."""

    assembly: Dict[str, Any] = Field(..., description="Assembly Graph IR dictionary (components + mates + optional verification_spec).")
    output_assembly_path: Optional[str] = Field(default=None, description="Optional target file path to save the assembly (.SLDASM).")
    collect_metrics: bool = Field(default=True, description="Whether to collect assembly mass properties and bounding box.")
    close_on_finish: bool = Field(default=False, description="Whether to close the generated assembly document upon completion.")
    overwrite_existing: Optional[bool] = Field(default=None, description="Allow overwriting existing files at explicit component save_path or output_assembly_path (None defers to IR assembly.overwrite_existing).")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class _SelectBySemanticsInput(BaseInput):
    """Input for semantic face or edge selection without fragile index guessing."""

    target: Literal["face", "edge"] = Field(default="face", description="Entity kind to select: 'face' or 'edge'.")
    normal_dir: Optional[list[float]] = Field(default=None, description="Optional target normal vector [x, y, z].")
    surface_type: Optional[str] = Field(default=None, description="Optional surface type filter: 'plane' or 'cylinder'.")
    min_area_mm2: Optional[float] = Field(default=None, description="Minimum face area in mm^2 (target='face').")
    axis: str = Field(default="all", description="Edge axis filter (target='edge'): 'x', 'y', 'z', 'vertical', or 'all'.")
    min_length_mm: Optional[float] = Field(default=None, description="Minimum edge length in mm (target='edge').")
    max_length_mm: Optional[float] = Field(default=None, description="Maximum edge length in mm (target='edge').")
    circular: Optional[bool] = Field(default=None, description="Filter circular edges (target='edge').")
    diameter_mm: Optional[float] = Field(default=None, description="Target circular edge diameter in mm (target='edge').")
    convex_only: bool = Field(default=False, description="Select only convex edges (target='edge').")
    concave_only: bool = Field(default=False, description="Select only concave edges (target='edge').")
    body_index: Optional[int] = Field(default=None, description="Optional body index filter (target='edge').")
    max_edges: int = Field(default=1, ge=1, le=100, description="Maximum edges to select (target='edge').")
    clear_first: bool = Field(default=True, description="Clear current selection before selecting.")
    mark: int = Field(default=0, description="Selection mark for edge selection (target='edge').")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class _RecognizeStepFeaturesInput(BaseInput):
    """Input for recognizing geometric features on imported STEP/neutral bodies."""

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class _ApplyEquationsInput(BaseInput):
    """Input for applying symbolic equations to active SolidWorks EquationMgr."""

    equations: Dict[str, Any] = Field(..., description="Mapping of global variable names to numeric values or expressions.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class _ListIndustrialTemplatesInput(BaseInput):
    """Input for listing industrial templates or instantiating a template FeatureGraphIR."""

    template_id: Optional[str] = Field(default=None, description="Optional template ID to build a runnable FeatureGraphIR dict.")
    overrides: Optional[Dict[str, Any]] = Field(default=None, description="Optional parameter overrides when template_id is provided.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksRecoverInput(BaseInput):

    """Input for diagnosing and recovering a blocked SolidWorks session."""



    dismiss_dialogs: bool = Field(

        default=False,

        description=(

            "Send WM_CLOSE to detected SolidWorks modal dialogs. Off by default because "

            "dismissing a template/overwrite prompt can discard unsaved user changes."

        ),

    )

    probe_timeout_seconds: float = Field(

        default=15.0, gt=0.0, le=120.0,

        description="Seconds to wait for the operation lock while probing COM responsiveness.",

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksNewDocumentInput(BaseInput):

    """Input for creating a new document."""



    doc_type: DocType = Field(default=DocType.PART, description="Document type to create.")

    template_path: Optional[str] = Field(default=None, max_length=1024, description="Optional explicit SolidWorks template path.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksCreateBasicPartInput(BaseInput):

    """Input for creating a simple box or cylinder part."""



    shape: BasicPartShape = Field(default=BasicPartShape.CYLINDER, description="Part primitive to create.")

    output_path: Optional[str] = Field(default=None, max_length=1024, description="Optional absolute .SLDPRT Save As path.")

    plane_name: str = Field(default="Front Plane", min_length=1, description="Sketch plane name, English or Chinese.")

    width_mm: float = Field(default=80.0, gt=0.0, le=5000.0, description="Box width in mm.")

    height_mm: float = Field(default=60.0, gt=0.0, le=5000.0, description="Box height in mm.")

    radius_mm: float = Field(default=25.0, gt=0.0, le=2500.0, description="Cylinder radius in mm.")

    depth_mm: float = Field(default=50.0, gt=0.0, le=5000.0, description="Extrusion depth in mm.")

    color: Optional[str] = Field(default=None, description="Optional document appearance color, e.g. #BFC4C8.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksOpenDocumentInput(BaseInput):

    """Input for opening an existing document."""



    path: str = Field(..., min_length=1, description="Absolute path to .SLDPRT/.SLDASM/.SLDDRW or importable file.")

    read_only: bool = Field(default=False, description="Open document read-only.")

    silent: bool = Field(default=True, description="Use SolidWorks silent open option.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("path")

    @classmethod

    def path_must_exist(cls, value: str) -> str:

        if not _safe_validator_path(value).exists():

            raise ValueError(f"File does not exist: {value}")

        return value





class SolidWorksSaveDocumentInput(BaseInput):

    """Input for saving the active document."""



    path: Optional[str] = Field(default=None, description="Optional Save As path. Omit to save current document.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksCloseDocumentsInput(BaseInput):

    """Input for closing SolidWorks documents safely within sandbox boundaries."""

    model_config = ConfigDict(
        str_strip_whitespace=True,
        extra="forbid",
        str_max_length=4096,
        allow_inf_nan=False,
        json_schema_extra={"anyOf": [{"required": ["document_path"]}, {"required": ["title"]}]},
    )

    close_all: bool = Field(

        default=False,

        description="[PERMANENTLY FORBIDDEN] Bulk closing all documents is disabled for user data safety. Must remain False.",

    )

    document_path: Optional[str] = Field(

        default=None,

        description="Path of the owned sandbox document to close. (Recommended)",

    )

    title: Optional[str] = Field(

        default=None,

        description="Title of the owned sandbox document to close.",

    )

    save_changes: bool = Field(

        default=False,

        description="Whether to save the document before closing.",

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksAddComponentInput(BaseInput):

    """Input for adding a component to the active assembly."""



    path: str = Field(..., min_length=1, description="Absolute path to .SLDPRT or .SLDASM component.")

    x_mm: float = Field(ge=-1000000.0, le=1000000.0, default=0.0, description="Insertion X coordinate in mm.")

    y_mm: float = Field(ge=-1000000.0, le=1000000.0, default=0.0, description="Insertion Y coordinate in mm.")

    z_mm: float = Field(ge=-1000000.0, le=1000000.0, default=0.0, description="Insertion Z coordinate in mm.")

    config_name: str = Field(default="", description="Optional component configuration name.")

    fix_component: bool = Field(default=False, description="Fix the inserted component in the assembly.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("path")

    @classmethod

    def component_path_must_exist(cls, value: str) -> str:

        if not _safe_validator_path(value).exists():

            raise ValueError(f"File does not exist: {value}")

        return value





class SolidWorksSetComponentFixedInput(BaseInput):

    """Input for fixing or floating a component in the active assembly."""



    component_keyword: str = Field(..., min_length=1, description="Keyword in the component name.")

    fixed: bool = Field(default=True, description="True=fix component, False=float component.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksExportInput(BaseInput):

    """Input for exporting the active document."""



    output_path: str = Field(..., min_length=1, description="Absolute output file path.")

    export_format: ExportFormat = Field(..., description="Export format.")

    stl_quality: str = Field(default="fine", description="STL quality: coarse or fine.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksIdentifyDimensionsInput(BaseInput):

    """Input for enumerating all dimensions in the active model."""



    feature_name: Optional[str] = Field(default=None, description="Optional feature name filter.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksDimensionImpactInput(BaseInput):

    """Input for inspecting downstream impact of a dimension modification."""



    dimension_name: str = Field(..., min_length=1, description="Dimension full name, e.g. D1@Sketch1.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksSafeDimensionUpdateInput(BaseInput):

    """Input for safely updating model dimensions with automatic shadow backup and rollback."""



    updates: Dict[str, float] = Field(..., description="Mapping of dimension names to new values in mm, e.g. {'D1@Sketch1': 80.0}.")

    auto_rollback: bool = Field(default=True, description="Automatically rollback from shadow backup if rebuild fails.")

    rebuild: bool = Field(default=True, description="Rebuild the model after setting dimensions.")

    save: bool = Field(default=False, description="Save document if modification succeeds.")

    configuration_mode: str = Field(default="current", pattern="^(current|all|specific)$", description="Configuration scope.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksDimensionUpdateInput(BaseInput):

    """Input for updating a named model dimension in millimeters."""



    dimension_name: str = Field(..., min_length=1, max_length=240, description="Exact dimension name, e.g. D1@Boss-Extrude1.")

    value_mm: float = Field(..., gt=0.0, le=100000.0, description="New dimension value in millimeters.")

    configuration_mode: str = Field(default="current", pattern="^(current|all|specific)$")

    configuration_names: list[str] = Field(default_factory=list, max_length=200)

    rebuild: bool = Field(default=True)

    save: bool = Field(default=False, description="Save the current document after a verified rebuild.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksAddinHostStatusInput(BaseInput):

    """Input for read-only C# Add-in host deployment and runtime diagnostics."""



    assembly_path: Optional[str] = Field(default=None, description="Optional absolute Add-in assembly path.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksConfigurationCreateInput(BaseInput):

    """Input for creating and optionally activating a SolidWorks configuration."""



    configuration_name: str = Field(..., min_length=1, max_length=240)

    comment: str = Field(default="", max_length=1024)

    alternate_name: str = Field(default="", max_length=240)

    options: int = Field(default=0, ge=0, description="swConfigurationOptions2_e bitmask; default 0.")

    if_exists: str = Field(default="reuse", pattern="^(reuse|error)$")

    activate: bool = Field(default=True)

    rebuild: bool = Field(default=True)

    save: bool = Field(default=False)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksConfigurationInspectInput(BaseInput):

    """Input for inspecting the active document configuration family."""



    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksConfigurationActivateInput(BaseInput):

    """Input for activating and verifying an existing SolidWorks configuration."""



    configuration_name: str = Field(..., min_length=1, max_length=240)

    rebuild: bool = Field(default=True)

    save: bool = Field(default=False)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksCustomPropertiesInput(BaseInput):

    """Input for setting file-level or configuration-level custom properties."""



    properties: Dict[str, str] = Field(..., min_length=1, max_length=100)

    configuration_name: str = Field(default="", max_length=240)

    property_type: str = Field(default="text", pattern="^(text|number|double|yes_no|date)$")

    save: bool = Field(default=False)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksBatchExportInput(BaseInput):

    """Input for exporting multiple SolidWorks files to multiple formats."""



    file_paths: list[str] = Field(..., min_length=1, max_length=200)

    output_dir: str = Field(..., min_length=1)

    formats: list[str] = Field(default_factory=lambda: ["step"], min_length=1, max_length=10)

    overwrite: bool = Field(default=False)

    close_documents: bool = Field(default=True)

    stl_quality: str = Field(default="fine", pattern="^(coarse|fine)$")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("file_paths")

    @classmethod

    def source_files_must_exist(cls, values: list[str]) -> list[str]:

        missing = [value for value in values if not _safe_validator_path(value).is_file()]

        if missing:

            raise ValueError("Source files do not exist: " + ", ".join(missing[:5]))

        return values





class SolidWorksBomExportInput(BaseInput):

    """Input for exporting a reviewed assembly component BOM CSV."""



    output_path: str = Field(..., min_length=1)

    include_excluded: bool = Field(default=False)

    overwrite: bool = Field(default=False)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksPackAndGoInput(BaseInput):

    """Input for native Pack and Go plus the explicit dependency staging fallback."""



    output_dir: str = Field(..., min_length=1)

    include_drawings: bool = Field(default=True)

    include_simulation_results: bool = Field(default=False)

    include_toolbox_components: bool = Field(default=True)

    include_suppressed: bool = Field(default=False)

    flatten: bool = Field(default=False)

    overwrite: bool = Field(default=False)

    fallback_policy: Literal["stage_dependencies", "blocked"] = Field(

        default="stage_dependencies",

        description="原生依赖枚举缺失时生成可审计暂存包，或严格阻断",

    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksReviewInput(BaseInput):

    """Input for exporting previews and a review report."""



    output_dir: str = Field(..., min_length=1, description="Directory for BMP previews and JSON report.")

    basename: str = Field(default="mcp_review", min_length=1, max_length=80, description="Output filename prefix.")

    return_image_preview: bool = Field(
        default=False,
        description="Whether to stitch up to 4 view BMPs into a <=256 KB 2x2 PNG grid and return it as an MCP image block.",
    )

    max_preview_bytes: int = Field(
        default=262144,
        ge=32768,
        le=262144,
        description="Maximum byte size for the inline 2x2 PNG preview (32768..262144, default 262144).",
    )

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksGenerateDrawingInput(BaseInput):

    """Input for the structured SolidWorks engineering drawing workflow."""



    spec_path: str = Field(..., min_length=1, description="Existing DrawingSpec v1 JSON path.")

    output_dir: str = Field(..., min_length=1, description="Directory for SLDDRW, PDF, previews, and reports.")

    drawing_filename: str = Field(default="drawing.slddrw", min_length=1, max_length=120)

    overwrite: bool = Field(default=False, description="Allow replacing this run's requested drawing output.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("spec_path")

    @classmethod

    def drawing_spec_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"DrawingSpec must be an existing JSON file: {value}")

        return value



    @field_validator("drawing_filename")

    @classmethod

    def drawing_filename_must_be_slddrw(cls, value: str) -> str:

        if Path(value).name != value or Path(value).suffix.lower() != ".slddrw":

            raise ValueError("drawing_filename must be a filename ending in .slddrw")

        return value





class SolidWorksReviewDrawingInput(BaseInput):

    """Input for the full engineering drawing review gate."""



    drawing_path: str = Field(..., min_length=1, description="Existing .SLDDRW drawing path.")

    spec_path: str = Field(..., min_length=1, description="Existing DrawingSpec v1 JSON path.")

    output_dir: str = Field(..., min_length=1, description="Directory for review reports and previews.")

    pdf_path: Optional[str] = Field(default=None, description="Optional exported PDF for vector text evidence.")

    basename: str = Field(default="drawing_review", min_length=1, max_length=80)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("drawing_path")

    @classmethod

    def drawing_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".slddrw" or not path.is_file():

            raise ValueError(f"Drawing must be an existing .SLDDRW file: {value}")

        return value



    @field_validator("spec_path")

    @classmethod

    def review_spec_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".json" or not path.is_file():

            raise ValueError(f"DrawingSpec must be an existing JSON file: {value}")

        return value



    @field_validator("pdf_path")

    @classmethod

    def review_pdf_must_exist(cls, value: Optional[str]) -> Optional[str]:

        if value is None:

            return value

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".pdf" or not path.is_file():

            raise ValueError(f"PDF must be an existing file: {value}")

        return value





class SolidWorksInspectDrawingInput(BaseInput):

    """Input for read-only structural drawing inspection."""



    drawing_path: str = Field(..., min_length=1, description="Existing .SLDDRW drawing path.")

    output_dir: str = Field(..., min_length=1, description="Directory for structural report and previews.")

    basename: str = Field(default="drawing_inspect", min_length=1, max_length=80)

    paper_size_hint: Optional[str] = Field(default=None, pattern="^(A4|A3|A2|A1|A0)$")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("drawing_path")

    @classmethod

    def inspect_drawing_path_must_exist(cls, value: str) -> str:

        path = _safe_validator_path(value)

        if path.suffix.lower() != ".slddrw" or not path.is_file():

            raise ValueError(f"Drawing must be an existing .SLDDRW file: {value}")

        return value





class SolidWorksHoleFeatureInput(BaseInput):

    """Input for creating a constrained hole or semicircular slot on the active part."""



    feature_kind: HoleFeatureKind = Field(..., description="Hole or slot kind.")

    center_x_mm: float = Field(ge=-1000000.0, le=1000000.0, default=0.0, description="Hole center X on the sketch plane, mm.")

    center_y_mm: float = Field(ge=-1000000.0, le=1000000.0, default=0.0, description="Hole center Y on the sketch plane, mm.")

    diameter_mm: float = Field(default=5.0, gt=0.0, le=1000.0, description="Main hole diameter, mm.")

    depth_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Blind depth, mm.")

    secondary_diameter_mm: Optional[float] = Field(default=None, gt=0.0, le=2000.0, description="Counterbore/countersink diameter, mm.")

    secondary_depth_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Counterbore depth, mm.")

    included_angle_deg: float = Field(default=90.0, ge=10.0, lt=170.0, description="Countersink included angle, degrees.")

    slot_end_x_mm: Optional[float] = Field(default=None, description="Slot end X on the sketch plane, mm.")

    slot_end_y_mm: Optional[float] = Field(default=None, description="Slot end Y on the sketch plane, mm.")

    plane_name: str = Field(default="Front Plane", min_length=1, max_length=120, description="Standard sketch plane.")

    feature_name: str = Field(default="MCP_孔槽", min_length=1, max_length=120, description="Feature tree name.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class HoleExpectationInput(BaseInput):

    """Expected B-Rep hole diameter and axis position in millimeters."""



    id: str = Field(..., min_length=1, max_length=80)

    diameter_mm: float = Field(..., gt=0.0, le=2000.0)

    position_mm: tuple[float, float, float]





class SolidWorksHoleInspectionInput(BaseInput):

    """Input for inspecting B-Rep holes and optional expected positions."""



    expected_holes: list[HoleExpectationInput] = Field(default_factory=list)

    position_tolerance_mm: float = Field(default=0.1, gt=0.0, le=10.0)

    diameter_tolerance_mm: float = Field(default=0.05, gt=0.0, le=10.0)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksPlaneCoincidentMateInput(BaseInput):

    """Input for adding a coincident mate between two component planes/features."""



    component_a_keyword: str = Field(..., min_length=1, description="Keyword in the first component name.")

    component_b_keyword: str = Field(..., min_length=1, description="Keyword in the second component name.")

    feature_a_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component A.")

    feature_b_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component B.")

    mate_name: Optional[str] = Field(default=None, max_length=120, description="Optional mate feature name.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksPlaneDistanceMateInput(BaseInput):

    """Input for adding a distance mate between two component planes/features."""



    component_a_keyword: str = Field(..., min_length=1, description="Keyword in the first component name.")

    component_b_keyword: str = Field(..., min_length=1, description="Keyword in the second component name.")

    feature_a_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component A.")

    feature_b_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component B.")

    distance_mm: float = Field(default=0.0, ge=0.0, le=5000.0, description="Mate distance in mm.")

    mate_name: Optional[str] = Field(default=None, max_length=120, description="Optional mate feature name.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksConcentricMateInput(BaseInput):

    """Input for adding a concentric mate by largest matching cylinder faces."""



    component_a_keyword: str = Field(..., min_length=1, description="Keyword in the first component name.")

    component_b_keyword: str = Field(..., min_length=1, description="Keyword in the second component name.")

    radius_a_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum cylinder radius in component A, mm.")

    radius_a_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum cylinder radius in component A, mm.")

    radius_b_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum cylinder radius in component B, mm.")

    radius_b_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum cylinder radius in component B, mm.")

    lock_rotation: bool = Field(default=False, description="Whether to lock concentric rotation. Keep false for motors.")

    mate_name: Optional[str] = Field(default=None, max_length=120, description="Optional mate feature name.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("radius_a_max_mm")

    @classmethod

    def radius_a_range_valid(cls, value: Optional[float], info):

        if value is not None and value < info.data.get("radius_a_min_mm", 0.0):

            raise ValueError("radius_a_max_mm must be >= radius_a_min_mm")

        return value



    @field_validator("radius_b_max_mm")

    @classmethod

    def radius_b_range_valid(cls, value: Optional[float], info):

        if value is not None and value < info.data.get("radius_b_min_mm", 0.0):

            raise ValueError("radius_b_max_mm must be >= radius_b_min_mm")

        return value





class SolidWorksSetAppearanceInput(BaseInput):

    """Input for setting document or component appearance color."""



    target: AppearanceTarget = Field(default=AppearanceTarget.DOCUMENT, description="Appearance target.")

    color: str = Field(..., min_length=1, description="Preset name or #RRGGBB color.")

    component_keyword: Optional[str] = Field(default=None, description="Required when target=component.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksRotaryMotorInput(BaseInput):

    """Input for adding a constant-speed rotary motor to the active assembly."""



    shaft_component_keyword: str = Field(..., min_length=1, description="Keyword in the stationary shaft/support component name.")

    rotor_component_keyword: str = Field(..., min_length=1, description="Keyword in the rotating component name.")

    shaft_radius_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum shaft cylinder radius in mm.")

    shaft_radius_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum shaft cylinder radius in mm.")

    rotor_radius_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum rotor cylinder radius in mm.")

    rotor_radius_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum rotor cylinder radius in mm.")

    rpm: float = Field(ge=0.0, le=1000000.0, default=60.0, description="Constant motor speed in RPM.")

    study_name: str = Field(default="MCP_旋转马达算例", min_length=1, max_length=120, description="Motion Study name.")

    motor_name: str = Field(default="MCP_匀速旋转马达", min_length=1, max_length=120, description="Motor feature name.")

    duration_seconds: float = Field(default=4.0, gt=0.0, le=120.0, description="Motion Study duration in seconds.")

    calculate: bool = Field(default=True, description="Calculate the Motion Study after creating the motor.")

    play: bool = Field(default=False, description="Play the animation after calculation.")

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")



    @field_validator("shaft_radius_max_mm")

    @classmethod

    def shaft_radius_range_valid(cls, value: Optional[float], info):

        if value is not None and value < info.data.get("shaft_radius_min_mm", 0.0):

            raise ValueError("shaft_radius_max_mm must be >= shaft_radius_min_mm")

        return value



    @field_validator("rotor_radius_max_mm")

    @classmethod

    def rotor_radius_range_valid(cls, value: Optional[float], info):

        if value is not None and value < info.data.get("rotor_radius_min_mm", 0.0):

            raise ValueError("rotor_radius_max_mm must be >= rotor_radius_min_mm")

        return value





class SolidWorksMotionAuditInput(BaseInput):

    """Input for auditing Motion Study definitions and result freshness."""



    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





class SolidWorksMotionValidationInput(BaseInput):

    """Input for enforcing Motion Study delivery requirements."""



    study_name: Optional[str] = Field(default=None, max_length=120)

    expected_study_type: Optional[int] = Field(default=None, ge=0, le=10)

    minimum_duration_seconds: float = Field(default=0.001, gt=0.0, le=3600.0)

    minimum_motor_count: int = Field(default=1, ge=0, le=1000)

    require_results: bool = Field(default=True)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





def _coinitialize() -> bool:

    """Initialize COM for the current MCP worker thread; returns True if initialized."""

    if pythoncom is not None:

        pythoncom.CoInitialize()
        return True
    return False


from contextlib import contextmanager as _contextmanager


@_contextmanager
def _com_initialized():
    """AUD-COM-001 / BUG-B-04: Pair CoInitialize with CoUninitialize on non-STA caller threads."""
    did_init = False
    try:
        did_init = _coinitialize()
        yield
    finally:
        if did_init and pythoncom is not None:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def _couninitialize() -> None:

    """Pair COM initialization with CoUninitialize on thread/process teardown (BUG-B-04)."""

    if pythoncom is not None:
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    try:
        from scripts.sw_connect import _global_sta_worker
        if _global_sta_worker is not None:
            _global_sta_worker.stop()
    except Exception:
        pass


import atexit as _atexit
_atexit.register(_couninitialize)





def _backend_connect(**kwargs):
    """经 SolidWorksBackend 抽象建立连接（阶段 C1）。

    支持 ``bind_connector`` 的后端（如 ``LocalComBackend`` 与 ``CSharpPipeBackend``）
    会绑定本模块命名空间里的 ``connect_solidworks``（保持既有行为与可 patch 性）；
    注入其他后端（Mock / 远程）时直接走 ``backend.connect``。
    """
    from scripts.sw_backend import get_backend
    backend = get_backend()
    if hasattr(backend, "bind_connector"):
        backend.bind_connector(lambda **kw: connect_solidworks(**kw))
    return backend.connect(**kwargs)


def _active_model_required(doc_path: Optional[str] = None, title: Optional[str] = None, must_be_owned: bool = True, allow_launch: bool = False):
    _load_automation_modules()

    """Return the specified or active SolidWorks document with strict session ownership verification.



    Security Invariants (DEF-SEC-01):

    1. Operating on unowned active documents is strictly forbidden to protect user data.

    2. If must_be_owned is True, the document must be registered in _SESSION_OWNED_DOCUMENTS

       and reside within allowed sandbox roots (DSH_ALLOWED_ROOTS).

    3. Fails closed immediately if ownership cannot be proven.

    """

    sw, model = _backend_connect(wait_seconds=0.25 if not allow_launch else 1, allow_launch=allow_launch)

    target = None

    if doc_path:

        target = sw.GetOpenDocumentByName(doc_path)

    elif title:

        target = sw.GetOpenDocumentByName(title)



    if target is None:

        if hasattr(sw, "ActiveDoc"):

            target = getattr(sw, "ActiveDoc", None)

        else:

            target = model



    if target is None:

        raise RuntimeError("No active SolidWorks document. Use solidworks_open_document or solidworks_new_document first.")



    from scripts.sw_connect import get_com_member

    docs = get_com_member(sw, "GetDocuments", default=None)

    if isinstance(docs, (list, tuple)):

        target_path_raw = get_com_member(target, "GetPathName", default=None)

        target_path = target_path_raw.strip() if isinstance(target_path_raw, str) and target_path_raw.strip() else ""

        target_title_raw = get_com_member(target, "GetTitle", default=None)

        target_title = target_title_raw.strip() if isinstance(target_title_raw, str) and target_title_raw.strip() else ""

        target_norm = os.path.normcase(os.path.abspath(target_path)) if target_path else ""

        still_open = False

        for d in docs:

            if d is target:

                still_open = True

                break

            dp_raw = get_com_member(d, "GetPathName", default=None)

            dp = dp_raw.strip() if isinstance(dp_raw, str) and dp_raw.strip() else ""

            dt_raw = get_com_member(d, "GetTitle", default=None)

            dt = dt_raw.strip() if isinstance(dt_raw, str) and dt_raw.strip() else ""

            if target_norm and dp and os.path.normcase(os.path.abspath(dp)) == target_norm:

                still_open = True

                break

            if target_title and dt and dt.lower() == target_title.lower():

                still_open = True

                break

        if not still_open:

            raise RuntimeError(

                f"Active document snapshot is stale: '{target_title or target_path or 'unknown'}' is no longer open in GetDocuments()."

            )



    if must_be_owned:

        from scripts.sw_connect import is_document_owned

        if not is_document_owned(target):

            doc_title = get_com_member(target, "GetTitle", default="Unknown")

            raise PermissionError(

                f"DEF-SEC-01: Document '{doc_title}' is not owned by the current automation session "

                "or resides outside allowed sandbox roots. Direct operations on unowned user documents "

                "are strictly prohibited to prevent data loss or unauthorized modifications."

            )

    return sw, target





def _active_assembly_required(doc_path: Optional[str] = None, title: Optional[str] = None, must_be_owned: bool = True):

    """Return the active or specified SolidWorks assembly document with ownership verification."""

    sw, model = _active_model_required(doc_path=doc_path, title=title, must_be_owned=must_be_owned)

    if int(get_com_member(model, "GetType")) != 2:

        raise RuntimeError("Active document must be an assembly (.SLDASM).")

    return sw, model





def _active_part_required(doc_path: Optional[str] = None, title: Optional[str] = None, must_be_owned: bool = True):

    """Return the active or specified SolidWorks part document with ownership verification."""

    sw, model = _active_model_required(doc_path=doc_path, title=title, must_be_owned=must_be_owned)

    if int(get_com_member(model, "GetType")) != 1:

        raise RuntimeError("Active document must be a part (.SLDPRT).")

    return sw, model





def _model_summary(model) -> Dict[str, Any]:

    """Return a compact active document summary (including non-intrusive coordinate_system and unit_system)."""

    summary: Dict[str, Any] = {

        "title": get_com_member(model, "GetTitle"),

        "path": get_com_member(model, "GetPathName"),

        "type": get_com_member(model, "GetType"),

    }
    try:
        try:
            from scripts.sw_connect import _detect_coordinate_system, inspect_document_unit_system
        except ImportError:
            from sw_connect import _detect_coordinate_system, inspect_document_unit_system
        coord_info = _detect_coordinate_system(model)
        unit_info = inspect_document_unit_system(model)
        summary["coordinate_system"] = coord_info.get("coordinate_system", "unknown")
        summary["up_axis"] = coord_info.get("up_axis")
        summary["unit_system"] = unit_info.get("unit_system", "unknown")
        if unit_info.get("linear_unit") is not None:
            summary["linear_unit"] = unit_info["linear_unit"]
    except Exception:
        summary["coordinate_system"] = "unknown"
        summary["unit_system"] = "unknown"
    return summary





def _component_summary(component) -> Dict[str, Any]:

    """Return a compact component summary."""

    return {

        "name": get_com_member(component, "Name2"),

        "path": get_com_member(component, "GetPathName"),

        "suppressed": bool(get_com_member(component, "IsSuppressed")),

        "visible": get_com_member(component, "Visible"),

    }





def _set_component_fixed(asm_model, component, fixed: bool = True) -> bool:
    """Fix or float an assembly component (delegates to sw_assembly.set_component_fixed)."""
    from scripts.sw_assembly import set_component_fixed

    return set_component_fixed(asm_model, component, fixed=fixed)





def _result(payload: Dict[str, Any], response_format: ResponseFormat) -> str:

    """Format a tool response as JSON or Markdown."""

    payload = normalize_tool_payload(payload)

    if response_format == ResponseFormat.JSON:

        return json.dumps(payload, ensure_ascii=False, indent=2, default=str)

    lines = [f"# {payload.get('status', 'result')}"]

    for key, value in payload.items():

        if key == "status":

            continue

        if isinstance(value, (dict, list)):

            rendered = json.dumps(value, ensure_ascii=False, indent=2, default=str)

            lines.append(f"- **{key}**:\n```json\n{rendered}\n```")

        else:

            lines.append(f"- **{key}**: {value}")

    return "\n".join(lines)





def _artifact_access():

    """@brief 使用既有 CAD Studio 工作目录存账本；输出根由操作员配置。"""

    import tempfile

    from apps.desktop.cad_workbench.queue_worker import default_tauri_queue_dir

    root = os.environ.get("SW_MCP_OUTPUT_ROOT") or str(Path(tempfile.gettempdir()) / "solidworks-automation-artifacts")

    queue = os.environ.get("SW_MCP_QUEUE_DIR") or str(default_tauri_queue_dir())

    return ArtifactAccess(root, queue)





def _tool_error(exc: Exception, response_format: ResponseFormat = ResponseFormat.JSON) -> str:

    """Return actionable tool error content."""

    payload = {

        "status": "error",

        "error_type": type(exc).__name__,

        "message": str(exc),

        "suggestion": (

            "Confirm SolidWorks is installed/running, the active document is correct, "

            "components are resolved, and file paths are absolute Windows paths."

        ),

    }

    code = getattr(exc, "code", None)

    if code:

        payload["error_code"] = str(code)

        payload["retryable"] = False

        if hasattr(exc, "warnings") and hasattr(exc, "error_code"):

            payload["file_load_errors"] = exc.error_code

            payload["file_load_warnings"] = exc.warnings

        diagnostics = getattr(exc, "diagnostics", None)
        if isinstance(diagnostics, dict) and diagnostics:
            payload["diagnostics"] = diagnostics

        if str(code) in {"SW_DOCUMENT_BUDGET", "SW_DOCUMENT_STATE_UNAVAILABLE", "SW_INSTANCE_NOT_READY", "SW_PROCESS_STATE_UNAVAILABLE", "SW_VERSION_MISMATCH", "SW_INSTANCE_MISMATCH", "SW_PACK_AND_GO_TIMEOUT", "SW_PACK_AND_GO_WORKER_PROTOCOL", "SW_BLOCKING_MODAL_DIALOG"}:

            payload["status"] = "blocked"

    return _result(payload, response_format)





_CONNECTION_PRECHECK_ERROR_CODES = frozenset({
    "SW_LAUNCH_PROHIBITED",
    "SW_LAUNCH_FAILED",
    "SW_BLOCKING_MODAL_DIALOG",
    "SW_INSTANCE_NOT_READY",
    "SW_PROCESS_STATE_UNAVAILABLE",
    "SW_TARGET_PID_MISMATCH",
    "SW_INVALID_TARGET_PID",
    "SW_VERSION_MISMATCH",
    "SW_NO_INSTANCE",
    "SW_MUTEX",
    "SW_MUTEX_TIMEOUT",
    "SW_MUTEX_BUSY",
})


def _is_connection_precheck_error_payload(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    err_type = payload.get("error_type")
    err_code = str(payload.get("error_code") or "")
    return err_type == "SolidWorksConnectionError" or err_code in _CONNECTION_PRECHECK_ERROR_CODES


def _sync_session_health_instance() -> None:
    global _LAST_SW_INSTANCE_KEY
    sw_connect_mod = sys.modules.get("scripts.sw_connect") or sys.modules.get("sw_connect")
    if sw_connect_mod is None:
        return
    inst = getattr(sw_connect_mod, "_LAST_CONNECTED_INSTANCE", None)
    if not isinstance(inst, dict):
        return
    pid = inst.get("pid")
    if not pid:
        return
    current_key = (pid, inst.get("create_time"))
    if _LAST_SW_INSTANCE_KEY is not None and current_key != _LAST_SW_INSTANCE_KEY:
        _SESSION_HEALTH.reset()
    _LAST_SW_INSTANCE_KEY = current_key


def _run_locked(operation, response_format: ResponseFormat, load_automation: bool = True,

                timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS,

                operation_name: Optional[str] = None,

                use_lock: bool = True):

    """

    Run one SolidWorks COM operation under the global lock and route it to the STA worker thread.



    锁带超时：SolidWorks 弹出模态对话框（模板选择、许可证提示、文件覆盖确认）

    时 COM 调用会永久阻塞，若无超时的锁会让整个 MCP server 变成砖头——所有后

    续调用都排队等一个永远不会释放的锁。超时后返回结构化错误并提示调用

    solidworks_recover。



    防死锁机制：若当前调用已在 STA worker 线程内部执行（递归嵌套），则自动旁路获取

    _sw_lock，防止跨线程重入死锁。

    """

    worker = None

    if load_automation:

        _load_automation_modules()

        from scripts.sw_connect import get_sta_worker

        worker = get_sta_worker()



    is_on_worker_thread = worker is not None and threading.current_thread() == worker._thread

    # D-11 修复：显式声明 use_lock=False 的非 COM/恢复工具不参与 _sw_lock 互斥，避免队头阻塞。
    requires_lock = bool(use_lock) and (not is_on_worker_thread)

    if requires_lock:

        wait_timeout = max(1.0, min(float(timeout_seconds), float(DEFAULT_LOCK_WAIT_TIMEOUT_SECONDS)))

        if not _sw_lock.acquire(timeout=wait_timeout):

            payload = {

                "status": "error",

                "error_type": "SolidWorksBusyTimeout",

                "message": (

                    f"等待 SolidWorks 操作锁超过 {wait_timeout:.1f} 秒仍未获得。"

                    f"上一个 COM 操作可能被模态对话框或未激活弹窗阻塞。"

                ),

                "holder": dict(_lock_state),

                "suggestion": (

                    "检查 SolidWorks 主窗口是否有等待确认的对话框（模板选择/许可证/文件覆盖），"

                    "手动关闭后调用 solidworks_recover 复检；必要时重启 SolidWorks。"

                ),

            }

            return _result(payload, response_format)



    try:

        if requires_lock:
            resolved_op_name = operation_name or getattr(operation, "__name__", None)
            if not resolved_op_name or resolved_op_name in {"op", "<lambda>"}:
                import inspect
                caller = inspect.currentframe()
                if caller is not None and caller.f_back is not None:
                    caller_name = caller.f_back.f_code.co_name
                    if caller_name and caller_name != "<module>":
                        resolved_op_name = caller_name
            _lock_state["acquired_at"] = time.time()

            _lock_state["thread"] = threading.current_thread().name

            _lock_state["operation"] = resolved_op_name or "solidworks_operation"



        track_health = bool(load_automation and requires_lock)
        com_t0 = time.perf_counter() if track_health else 0.0

        if load_automation and worker is not None and not is_on_worker_thread:

            with redirect_stdout(sys.stderr):

                payload = worker.execute(operation, timeout=timeout_seconds)

        else:

            if sys.stdout is sys.stderr:
                payload = operation()
            else:
                with redirect_stdout(sys.stderr):
                    payload = operation()

        payload = normalize_tool_payload(payload)

        if track_health and not _is_connection_precheck_error_payload(payload):
            _sync_session_health_instance()
            _SESSION_HEALTH.record((time.perf_counter() - com_t0) * 1000.0)
            if isinstance(payload, dict) and "session_health" in payload:
                payload["session_health"] = _SESSION_HEALTH.status()

        if payload.get("status") not in {"error", "failed", "fail", "blocked"}:

            refs = _artifact_access().publish(payload)

            if refs:

                payload["artifact_refs"] = refs

        return _result(payload, response_format)

    except Exception as exc:

        return _tool_error(exc, response_format)

    finally:

        if requires_lock:

            _lock_state["acquired_at"] = None

            _lock_state["thread"] = None

            _lock_state["operation"] = None

            _sw_lock.release()





@mcp.tool(

    name="cadstudio_resolve_backend",

    title="Resolve CAD Language Backend",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def cadstudio_resolve_backend(params: CadStudioBackendRouteInput) -> str:

    """Select Python, C#, C++, SWBasic, OCCT, AutoCAD .NET, or an external solver."""



    def op():

        from scripts.capabilities import resolve_operation_backend



        return resolve_operation_backend(

            params.operation_id,

            available_backends=params.available_backends or None,

            available_requirements=params.available_requirements,

            solidworks_revision=params.solidworks_revision,

            exact_api=params.exact_api,

        )



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_write_open_format",

    title="Write No-CAD Open Format Artifacts",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def cadstudio_write_open_format(params: CadStudioOpenFormatInput) -> str:

    """Write STEP/IGES/BREP/STL/OBJ/GLB/DXF/SVG/PDF/PNG without SolidWorks or AutoCAD."""



    def op():

        from scripts.headless_cad_writer import export_headless



        input_path = _safe_mcp_path(params.input_path)

        output_dir = _safe_mcp_path(params.output_dir)

        return export_headless(input_path, output_dir, params.formats)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_build_dxf_preview_scene",

    title="Build Safe DXF Preview Scene",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_build_dxf_preview_scene(params: CadStudioDxfPreviewInput) -> str:

    """Convert an existing DXF into a whitelisted PreviewScene JSON without running scripts."""



    def op():

        from scripts.dxf_preview_scene import dxf_to_preview_scene



        source = _safe_mcp_path(params.source_path)

        output = _safe_mcp_path(params.output_path)

        scene = dxf_to_preview_scene(source, output)

        return {

            "status": "pass",

            "backend": "ezdxf-preview-scene",

            "source": source.name,

            "output": str(output),

            "entityCount": len(scene["entities"]),

            "layerCount": len(scene["layers"]),

            "limitations": scene["limitations"],

        }



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_check_dfm",

    title="Review Neutral CAD DFM Risks",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_check_dfm(params: CadStudioDfmReviewInput) -> str:

    """Run whitelisted DFM checks for machining, sheet metal, laser cutting, or 3D printing."""



    def op():

        from scripts.dfm_review import write_dfm_report



        input_path = _safe_mcp_path(params.input_path)

        output_path = _safe_mcp_path(params.output_path)

        profile_paths = [_safe_mcp_path(value) for value in params.profile_paths]

        brep_evidence = _safe_mcp_path(params.brep_evidence_path) if params.brep_evidence_path else None

        return write_dfm_report(input_path, output_path, process=params.process, profiles=profile_paths, brep_evidence=brep_evidence)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_check_routing",

    title="Review Neutral Routing",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_check_routing(params: CadStudioRoutingReviewInput) -> str:

    """Review neutral routing topology, bend radius, clearance, supports, and BOM evidence."""



    def op():

        from scripts.routing_review import review_routing_file



        input_path = _safe_mcp_path(params.input_path)

        output_path = _safe_mcp_path(params.output_path)

        return review_routing_file(input_path, output_path)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_routing_preflight",

    title="Probe SolidWorks Routing Backend",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def cadstudio_routing_preflight(params: CadStudioRoutingPreflightInput = CadStudioRoutingPreflightInput()) -> str:

    """Probe SolidWorks Routing type library, add-in registration, and license evidence."""



    def op():

        from scripts.routing_review import probe_solidworks_routing



        return probe_solidworks_routing()



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="solidworks_addin_host_status",

    title="Probe SolidWorks C# Add-in Host",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_addin_host_status(

    params: SolidWorksAddinHostStatusInput = SolidWorksAddinHostStatusInput(),

) -> str:

    """Inspect the Add-in assembly, exact registration scopes, diagnostics, and blockers."""



    def op():

        from scripts.sw_addin_host import probe_addin_host



        return probe_addin_host(params.assembly_path)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_fea_preflight",

    title="Probe Open FEA Solver",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def cadstudio_fea_preflight(params: CadStudioFeaPreflightInput = CadStudioFeaPreflightInput()) -> str:

    """Discover approved CalculiX or Elmer solver executables without running arbitrary commands."""



    def op():

        from scripts.fea_analysis import discover_solver



        return discover_solver(params.solver)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_prepare_fea",

    title="Prepare Whitelisted FEA Input",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_prepare_fea(params: CadStudioFeaPrepareInput) -> str:

    """Generate a versioned CalculiX .inp file from a structured FEA 1.0 request."""



    def op():

        from scripts.fea_analysis import build_calculix_input, validate_analysis



        input_path = _safe_mcp_path(params.input_path)

        output_dir = _safe_mcp_path(params.output_dir)

        request = validate_analysis(input_path)

        if params.solver != "auto":

            request["solver"] = params.solver

        if request["solver"] == "elmer":

            return {

                "schemaVersion": "1.0",

                "status": "blocked",

                "stage": "generate_input",

                "checks": [],

                "artifacts": [],

                "manual_review_required": True,

                "retryable": False,

                "error_code": "fea_elmer_adapter_not_implemented",

                "message": "Elmer 安全输入适配器尚未实现；当前 prepare_fea 只生成 CalculiX .inp。",

            }

        output_dir.mkdir(parents=True, exist_ok=True)

        return build_calculix_input(request, output_dir / f"{request['analysisId']}.inp")



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_run_fea",

    title="Run Approved Local FEA Solver",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_run_fea(params: CadStudioFeaRunInput) -> str:

    """Run a structured FEA 1.0 request through an approved local solver without arbitrary command execution."""



    def op():

        from scripts.fea_analysis import run_analysis



        input_path = _safe_mcp_path(params.input_path)

        output_dir = _safe_mcp_path(params.output_dir)

        return run_analysis(input_path, output_dir, timeout_seconds=params.timeout_seconds)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_run_fea_convergence",

    title="Run FEA Mesh Convergence Sequence",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_run_fea_convergence(params: CadStudioFeaConvergenceInput) -> str:

    """Run 3-8 approved CalculiX meshes and compare displacement/stress convergence."""



    def op():

        from scripts.fea_convergence import run_convergence_study



        input_path = _safe_mcp_path(params.input_path)

        output_dir = _safe_mcp_path(params.output_dir)

        return run_convergence_study(

            input_path,

            output_dir,

            timeout_seconds_per_case=params.timeout_seconds_per_case,

        )



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_review_advanced_geometry",

    title="Review Advanced Geometry Plan",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_review_advanced_geometry(params: CadStudioAdvancedGeometryInput) -> str:

    """Validate advanced surface/mold plans and return pilot/blocked preflight evidence."""



    def op():

        from scripts.advanced_geometry import write_preflight_report



        input_path = _safe_mcp_path(params.input_path)

        output_path = _safe_mcp_path(params.output_path)

        return write_preflight_report(input_path, output_path)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_create_ocp_loft",

    title="Create Restricted OCP Loft",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_create_ocp_loft(params: CadStudioOcpLoftInput) -> str:

    """Create and reopen a real parameterized OCP loft without arbitrary geometry code execution."""



    def op():

        from scripts.advanced_geometry_ocp import execute_ocp_loft



        input_path = _safe_mcp_path(params.input_path)

        output_dir = _safe_mcp_path(params.output_dir)

        return execute_ocp_loft(input_path, output_dir)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="cadstudio_create_ocp_surface",

    title="Create Restricted OCP Advanced Surface",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def cadstudio_create_ocp_surface(params: CadStudioOcpSurfaceInput) -> str:

    """Create smooth loft, sweep, knit, or thicken geometry through a strict structured whitelist."""



    def op():

        from scripts.advanced_surface_ocp import execute_advanced_surface



        input_path = _safe_mcp_path(params.input_path)

        output_dir = _safe_mcp_path(params.output_dir)

        return execute_advanced_surface(input_path, output_dir)



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)





@mcp.tool(

    name="solidworks_connect",

    title="Connect to SolidWorks",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_connect(params: SolidWorksConnectInput = SolidWorksConnectInput()) -> str:

    """Connect to a running SolidWorks instance or start one, then return active document status."""



    def op():

        policy_mode = os.environ.get("DSH_POLICY_MODE", "").strip().lower()
        env_launch = os.environ.get("DSH_ALLOW_LAUNCH_SW", "0").strip().lower()
        if policy_mode == "read-only" or env_launch == "0":
            allow_launch = False
        else:
            launch_allowed_by_env = env_launch in {"1", "true", "yes"}
            allow_launch = bool(params.start_if_needed) and launch_allowed_by_env

        sw, model = _backend_connect(
            wait_seconds=params.wait_seconds,
            visible=params.visible,
            allow_launch=allow_launch,
        )

        return {

            "status": "ok",

            "revision": get_com_member(sw, "RevisionNumber"),

            "active_document": _model_summary(model) if model else None,

            "session_health": _SESSION_HEALTH.status(),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_health_check",

    title="Check SolidWorks Automation Health",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_health_check(params: SolidWorksHealthCheckInput = SolidWorksHealthCheckInput()) -> str:

    """Check Python dependencies, SolidWorks COM registration, optional live connection, and Motion typelib."""



    def op():

        missing = missing_com_dependencies()

        checks: Dict[str, Any] = {

            "python_executable": sys.executable,

            "python_version": sys.version.split()[0],

            "platform": platform.platform(),

            "missing_com_dependencies": missing,

            "solidworks_detected": solidworks_installed(),

            "server_path": str(SERVER_DIR / "server.py"),

        }

        if params.check_motion_type_library and not missing:

            _load_automation_modules()

            motion_tlb = ensure_motion_type_library(raise_on_error=False)

            checks["motion_type_library"] = motion_tlb

            checks["motion_type_library_ready"] = bool(motion_tlb)

        elif params.check_motion_type_library:

            checks["motion_type_library"] = None

            checks["motion_type_library_ready"] = False

        if params.start_solidworks and not missing:

            if os.environ.get("DSH_POLICY_MODE", "").strip().lower() == "read-only" or os.environ.get("DSH_ALLOW_LAUNCH_SW", "0").strip().lower() not in {"1", "true", "yes"}:
                raise PermissionError("POLICY_MODE: start_solidworks=True is prohibited (read-only mode or DSH_ALLOW_LAUNCH_SW!=1).")

            _load_automation_modules()

            sw, model = _backend_connect(wait_seconds=15, allow_launch=True)

            checks["solidworks_revision"] = get_com_member(sw, "RevisionNumber")

            checks["active_document"] = _model_summary(model) if model else None

        issues = []

        if checks["missing_com_dependencies"]:

            issues.append("Missing Python COM dependencies.")

        if not checks["solidworks_detected"]:

            issues.append("SolidWorks COM registration or installation was not detected.")

        if params.check_motion_type_library and not checks.get("motion_type_library_ready"):

            issues.append("Motion Study type library was not found; rotary motor tools may fail.")

        return {

            "status": "ok" if not issues else "warning",

            "checks": checks,

            "issues": issues,

            "session_health": _SESSION_HEALTH.status(),

        }



    return _run_locked(op, params.response_format, load_automation=bool(params.start_solidworks), use_lock=bool(params.start_solidworks))





PROTECTED_WINDOW_KEYWORDS = (

    "另存为", "Save As",

    "打开", "Open",

    "系统选项", "System Options",

    "方程式", "Equations",

    "自定义", "Customize",

    "文档属性", "Document Properties",

    "配置属性", "Configuration Properties",

    "特征编辑", "Edit Feature",

    "草图", "Sketch",

    "外观", "Appearances",

    "配合", "Mate",

)



BLOCKING_MODAL_KEYWORDS = (

    "错误", "Error",

    "警告", "Warning",

    "未找到默认模板", "Default Template",

    "重建模型错误", "Rebuild Error",

    "几何体自相交", "Zero-thickness",

    "无法解算", "Cannot solve",

    "覆盖", "Overwrite",

    "提示", "Notice",

    "终止", "Abort",

)





def is_safe_to_dismiss(title: str, class_name: str = "#32770") -> Tuple[bool, str]:

    """

    精确判断弹出的模态对话框是否可以被 solidworks_recover 安全发送 WM_CLOSE。



    返回: (is_safe: bool, reason: str)

    - 严禁误关闭用户正在编辑的系统选项、方程式、另存为等关键界面；

    - 仅对阻断自动化运行的错误、警告、覆盖提示、模板缺失对话框放行关闭；

    - 未知类别默认 Fail-Closed，安全保留不强关。

    """

    if class_name != "#32770":

        return False, f"非标准对话框窗口类 ({class_name})，禁止关闭"



    title_clean = title.strip()

    if not title_clean:

        return False, "无标题窗口，安全保留"



    # 1. 用户关键工作窗口保护白名单（绝对禁止关闭）

    for protected in PROTECTED_WINDOW_KEYWORDS:

        if protected.lower() in title_clean.lower():

            return False, f"命中用户编辑与设置保护白名单 ('{protected}')，禁止关闭"



    # 2. 阻断自动化模态错误提示识别（允许发送 WM_CLOSE 解除阻塞）

    for blocking in BLOCKING_MODAL_KEYWORDS:

        if blocking.lower() in title_clean.lower():

            return True, f"命中阻断错误提示特征 ('{blocking}')，允许安全关闭"



    # 3. 默认安全防线：未识别的弹窗默认不关闭，避免误操作

    return False, "未明确识别为阻塞错误弹窗，默认安全保留"





def _enumerate_solidworks_windows():

    """

    枚举 SolidWorks 顶层窗口，找出疑似模态对话框。



    返回 (main_window, dialogs)。模态对话框是 COM 调用永久阻塞的根因：SolidWorks

    在等待用户点击时不会响应 Automation 调用，而且不会超时。这里只枚举和报告，

    默认不代为点击——自动关闭对话框可能丢弃用户尚未保存的更改或接受错误的模板。

    """

    try:

        import win32gui  # type: ignore

    except Exception:

        return None, [], "win32gui 不可用，无法枚举窗口（pywin32 未安装或不完整）"



    dialogs = []

    main_window = None



    def visit(handle, _param):

        """@brief EnumWindows 回调，按窗口标题归类。"""

        nonlocal main_window

        if not win32gui.IsWindowVisible(handle):

            return True

        title = win32gui.GetWindowText(handle)

        if not title:

            return True

        class_name = win32gui.GetClassName(handle)

        if "SolidWorks" in class_name and "SldWorks" in class_name:

            main_window = {"handle": handle, "title": title, "class": class_name}

            return True

        # SolidWorks 的模态提示多为 #32770 标准对话框，标题常含版本号或功能名。

        if class_name == "#32770" and (

            "SolidWorks" in title or "SOLIDWORKS" in title

        ):

            dialogs.append({"handle": handle, "title": title, "class": class_name})

        return True



    try:

        win32gui.EnumWindows(visit, None)

    except Exception as exc:

        return main_window, dialogs, f"枚举窗口失败: {exc}"



    return main_window, dialogs, None





@mcp.tool(

    name="solidworks_recover",

    title="Diagnose and Recover a Blocked SolidWorks Session",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_recover(params: SolidWorksRecoverInput = SolidWorksRecoverInput()) -> str:

    """Diagnose a blocked SolidWorks session and optionally dismiss blocking modal dialogs."""



    def op():

        probe: Dict[str, Any] = {

            "lock": {

                "acquired_at": _lock_state["acquired_at"],

                "held_seconds": (

                    round(time.time() - _lock_state["acquired_at"], 1)

                    if _lock_state["acquired_at"]

                    else None

                ),

                "thread": _lock_state["thread"],

            },

            "server_alive": True,

        }



        main_window, dialogs, window_error = _enumerate_solidworks_windows()

        probe["main_window"] = main_window

        probe["blocking_dialogs"] = dialogs

        if window_error:

            probe["window_probe_error"] = window_error



        dismissed = []

        protected = []

        retained = []

        if params.dismiss_dialogs and dialogs:

            try:

                import win32con  # type: ignore

                import win32gui  # type: ignore

            except Exception as exc:

                probe["dismiss_error"] = f"无法发送关闭消息: {exc}"

            else:

                for dialog in dialogs:

                    d_title = dialog.get("title", "")

                    d_class = dialog.get("class", "#32770")

                    safe, reason = is_safe_to_dismiss(d_title, d_class)

                    if safe:

                        try:

                            # 仅对阻断自动化的错误提示弹窗发送 WM_CLOSE

                            win32gui.PostMessage(dialog["handle"], win32con.WM_CLOSE, 0, 0)

                            dismissed.append({"title": d_title, "reason": reason})

                        except Exception as exc:

                            probe["dismiss_error"] = f"{d_title}: {exc}"

                    else:

                        retained.append({"title": d_title, "reason": reason})

                        if "保护白名单" in reason:

                            protected.append(d_title)

        probe["dismissed_dialogs"] = [d["title"] if isinstance(d, dict) else d for d in dismissed]

        probe["dismissed_details"] = dismissed

        probe["protected_dialogs"] = protected

        probe["retained_dialogs"] = retained



        # 探测 COM 是否恢复响应。

        com_status = "not_checked"

        com_detail = None

        try:

            if not missing_com_dependencies():

                if _sw_lock.acquire(timeout=params.probe_timeout_seconds):

                    try:

                        _load_automation_modules()

                        with _com_initialized():
                            sw, model = _backend_connect(wait_seconds=1)

                            com_detail = {

                                "revision": get_com_member(sw, "RevisionNumber"),

                                "active_document": _model_summary(model) if model else None,

                            }

                            com_status = "responsive"

                    finally:

                        _sw_lock.release()

                else:

                    com_status = "locked"

                    com_detail = "操作锁仍被占用，说明上一个操作尚未返回。"

        except Exception as exc:

            com_status = "error"

            com_detail = f"{type(exc).__name__}: {exc}"

        probe["com_status"] = com_status

        probe["com_detail"] = com_detail



        if com_status == "responsive":

            next_step = "会话正常，可以继续调用建模工具。"

        elif com_status == "locked":

            next_step = (

                "会话仍被占用。请切到 SolidWorks 窗口手动关闭对话框；若窗口无响应，"

                "在任务管理器中结束 SolidWorks 进程后重新调用 solidworks_connect。"

            )

        else:

            next_step = "COM 未恢复，建议重启 SolidWorks 后重新连接。"



        _sync_session_health_instance()

        return {

            "status": com_status,

            "probe": probe,

            "next_step": next_step,

            "session_health": _SESSION_HEALTH.status(),

        }



    return _run_locked(op, params.response_format, load_automation=False, use_lock=False,

                       timeout_seconds=params.probe_timeout_seconds)





@mcp.tool(

    name="solidworks_compile_feature_graph",

    title="Compile Feature Graph IR",

    description="Compile and validate a SolidWorks Feature Graph IR DAG into a deterministic execution plan.",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_compile_feature_graph(params: FeatureGraphCompileInput) -> str:

    """Compile and validate a Feature Graph IR DAG."""

    try:

        from scripts.feature_graph_ir import (

            compile_feature_graph_from_dict,

            CyclicDependencyError,

            UndefinedDependencyError,

        )

        graph = compile_feature_graph_from_dict(params.graph)

        plan = graph.compile_execution_plan()

        from scripts.sw_symbolic_dfm import preflight_dfm_and_constraints
        node_dicts = [
            {
                "id": nid,
                "type": n.type.value if hasattr(n.type, "value") else str(n.type),
                "name": n.name,
                "parameters": dict(n.parameters or {}),
                "depends_on": list(n.depends_on or []),
            }
            for nid, n in graph.nodes.items()
        ]
        dfm_preflight = preflight_dfm_and_constraints(
            node_dicts,
            equations=graph.equations or None,
        )

        result = {

            "status": "success",

            "graph_id": graph.graph_id,

            "target_part_name": graph.target_part_name,

            "node_count": len(graph.nodes),

            "execution_plan": plan,

            "equations": dict(graph.equations or {}),

            "dfm_preflight": dfm_preflight,

        }

        return _result(result, params.response_format)

    except Exception as e:

        return _result({

            "status": "error",

            "error_type": type(e).__name__,

            "message": str(e),

        }, params.response_format)





@mcp.tool(

    name="solidworks_execute_feature_graph",

    title="Execute Feature Graph IR",

    description="Execute a validated Feature Graph IR DAG in live SolidWorks to generate a parametric 3D part with full lifecycle rollback protection.",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_execute_feature_graph(params: FeatureGraphExecuteInput) -> str:

    """Execute a Feature Graph IR DAG in live SolidWorks."""

    if params.verification_spec is not None:
        from scripts.sw_self_heal import validate_verification_spec
        pre_spec = validate_verification_spec(params.verification_spec)
        if not pre_spec.get("passed"):
            return _result(
                {
                    "status": "verification_failed",
                    "spec_verification": pre_spec,
                    "error_codes": pre_spec["error_codes"],
                    "failures": pre_spec["failures"],
                    "pre_com_rejected": True,
                },
                params.response_format,
            )

    def _resolve_safe_review_dir() -> str:
        from scripts.sw_connect import validate_path_against_allowed_roots

        if params.review_output_dir:
            candidate = str(params.review_output_dir)
        elif params.output_path:
            out_p = Path(params.output_path)
            candidate = str(out_p.parent / f"{out_p.stem}_review")
        else:
            default_root = os.environ.get("DSH_DEFAULT_CWD", "").strip()
            if not default_root:
                raw_roots = os.environ.get("DSH_ALLOWED_ROOTS", "").strip()
                if raw_roots:
                    try:
                        parsed_roots = json.loads(raw_roots)
                        if isinstance(parsed_roots, list) and parsed_roots:
                            default_root = str(parsed_roots[0])
                    except Exception:
                        default_root = raw_roots.split(os.pathsep)[0].strip()
            if not default_root:
                raise PermissionError(
                    "Access denied: run_visual_review=True requires review_output_dir, output_path, "
                    "DSH_DEFAULT_CWD, or DSH_ALLOWED_ROOTS (refusing to write into repository/vendor root)."
                )
            candidate = str(Path(default_root) / "_review")

        if not validate_path_against_allowed_roots(candidate):
            raise PermissionError(
                f"Access denied: review_output_dir '{candidate}' is outside allowed roots (DSH_ALLOWED_ROOTS)"
            )
        return candidate

    def op():

        from scripts.cad_graph_executor import CADGraphExecutor

        review_dir: Optional[str] = None
        if params.run_visual_review:
            review_dir = _resolve_safe_review_dir()

        executor = CADGraphExecutor(

            enable_task_context=True,

            auto_rollback_on_failure=params.auto_rollback,

        )

        if params.self_heal:
            from scripts.sw_self_heal import _cleanup_residual_features, execute_graph_with_self_healing

            def _get_active_model():
                try:
                    _sw, active_model = _active_model_required()
                    return active_model
                except Exception:
                    return None

            def _rollback_failed_round(target_model, exec_dict):
                if bool((exec_dict or {}).get("rollback_occurred")):
                    return
                created_doc_info = (exec_dict or {}).get("created_document") or {}
                if bool(created_doc_info.get("is_newly_created")):
                    doc_title = str(created_doc_info.get("title") or "")
                    try:
                        sw_app, active_doc = _active_model_required()
                        close_target = target_model if target_model is not None else active_doc
                        if not doc_title and active_doc is not None and callable(getattr(active_doc, "GetTitle", None)):
                            doc_title = str(active_doc.GetTitle() or "")
                        if sw_app is not None and (close_target is not None or doc_title):
                            from scripts.sw_connect import close_document_verified
                            close_res = close_document_verified(
                                sw_app,
                                model=close_target,
                                fallback_title=doc_title,
                            )
                            if close_res.get("attempted"):
                                if isinstance(exec_dict, dict):
                                    exec_dict["rollback_occurred"] = True
                                return
                    except Exception:
                        pass
                created_features = list((exec_dict or {}).get("created_features") or [])
                if target_model is not None and created_features:
                    _cleanup_residual_features(target_model, created_features)

            return execute_graph_with_self_healing(
                executor=executor,
                graph_dict=params.graph,
                max_rounds=params.max_heal_rounds,
                output_part_path=params.output_path,
                model_doc=None,
                preflight_dfm=params.preflight_dfm,
                apply_equations=params.apply_equations,
                review_output_dir=review_dir,
                active_model_getter=_get_active_model,
                rollback_fn=_rollback_failed_round,
                verification_spec=params.verification_spec,
                close_on_finish=params.close_on_finish,
            )

        defer_save = bool(params.verification_spec is not None and params.output_path)
        keep_open_for_post = bool(defer_save or review_dir)
        out: Optional[Dict[str, Any]] = None
        try:
            result = executor.execute(

                graph_input=params.graph,

                output_part_path=None if defer_save else params.output_path,

                collect_metrics=params.collect_metrics,

                close_on_finish=False if keep_open_for_post else params.close_on_finish,

                preflight_dfm=params.preflight_dfm,

                apply_equations=params.apply_equations,

            )

            out = result.to_dict()
            if params.verification_spec is not None:
                from scripts.sw_self_heal import verify_cad_spec
                spec_ver = verify_cad_spec(out, params.verification_spec)
                out["spec_verification"] = spec_ver
                if not spec_ver.get("passed"):
                    out["status"] = "verification_failed"

            spec_passed = (params.verification_spec is None) or bool((out.get("spec_verification") or {}).get("passed"))
            if out.get("success") and spec_passed:
                target_model = getattr(executor, "last_model_doc", None)
                if target_model is None and (defer_save or review_dir):
                    try:
                        _sw, target_model = _active_model_required()
                    except Exception:
                        target_model = None

                if defer_save and params.output_path:
                    if target_model is None:
                        out.setdefault("diagnostics", {})["save_error"] = "no_active_model_handle"
                    else:
                        from scripts.sw_connect import save_document
                        saved = save_document(target_model, params.output_path)
                        if saved is False:
                            out.setdefault("diagnostics", {})["save_error"] = "save_document returned False"
                        else:
                            out["saved_file_path"] = params.output_path

                if review_dir:
                    out["review_output_dir"] = review_dir
                    try:
                        from scripts.sw_review import run_review
                        if target_model is None:
                            _sw, target_model = _active_model_required()
                        basename = str(out.get("target_part_name") or out.get("graph_id") or "review")
                        report, report_path = run_review(target_model, review_dir, basename=basename)
                        evaluation = (report or {}).get("evaluation")
                        if isinstance(evaluation, dict) and "status" in evaluation:
                            eval_status = str(evaluation.get("status") or "").lower()
                            if eval_status in {"fail", "failed", "error"}:
                                visual_status = "failed"
                            elif evaluation.get("manual_review_required"):
                                visual_status = "review_required"
                            else:
                                visual_status = "ok"
                        else:
                            visual_status = str((report or {}).get("status", "ok"))
                        out["visual_review"] = {"status": visual_status, "report_path": str(report_path), "report": report}
                    except Exception as rev_err:
                        out["visual_review"] = {"status": "error", "error": str(rev_err)}
            return out
        finally:
            should_close_post = bool(params.close_on_finish and keep_open_for_post)
            should_reclaim_failed_draft = bool(
                isinstance(out, dict)
                and out.get("status") == "verification_failed"
                and out.get("saved_file_path") is None
            )
            already_closed = bool(
                isinstance(out, dict)
                and isinstance(out.get("diagnostics"), dict)
                and isinstance(out["diagnostics"].get("close_verified"), dict)
                and out["diagnostics"]["close_verified"].get("closed")
            )
            if (should_close_post or should_reclaim_failed_draft) and isinstance(out, dict) and not already_closed:
                created_doc_info = out.get("created_document") or {}
                if bool(created_doc_info.get("is_newly_created")) and not bool(out.get("rollback_occurred")):
                    target_model = getattr(executor, "last_model_doc", None)
                    sw_app = getattr(executor, "_sw_app", None) or getattr(executor, "_last_sw_app", None)
                    fallback_title = created_doc_info.get("title")
                    fallback_title = fallback_title.strip() if isinstance(fallback_title, str) and fallback_title.strip() else ""
                    try:
                        if sw_app is None:
                            try:
                                sw_app, _ = _active_model_required()
                            except Exception:
                                sw_app = None
                        if sw_app is not None and (target_model is not None or fallback_title):
                            from scripts.sw_connect import close_document_verified
                            close_info = close_document_verified(sw_app, model=target_model, fallback_title=fallback_title)
                            out.setdefault("diagnostics", {})["close_verified"] = close_info
                    except Exception:
                        pass
                    if hasattr(executor, "last_model_doc"):
                        try:
                            executor.last_model_doc = None
                        except Exception:
                            pass



    return _run_locked(op, params.response_format, load_automation=True)


@mcp.tool(
    name="solidworks_execute_assembly_graph",
    title="Execute Assembly Graph IR",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_execute_assembly_graph_tool(params: AssemblyGraphExecuteInput) -> str:
    """Execute a declarative Assembly Graph IR (components, inline parts, entity mates, interference & spec checks)."""
    from scripts.path_security import validate_nested_tool_paths

    validate_nested_tool_paths(params)

    def op():
        from scripts.cad_graph_executor import AssemblyGraphExecutor

        executor = AssemblyGraphExecutor()
        return executor.execute(
            assembly_input=params.assembly,
            output_assembly_path=params.output_assembly_path,
            collect_metrics=params.collect_metrics,
            close_on_finish=params.close_on_finish,
            overwrite_existing=params.overwrite_existing,
        )

    return _run_locked(op, params.response_format, load_automation=True, use_lock=True)





@mcp.tool(

    name="solidworks_new_document",

    title="Create SolidWorks Document",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_new_document(params: SolidWorksNewDocumentInput) -> str:

    """Create a new part, assembly, or drawing document from a SolidWorks template."""



    def op():

        if params.template_path:
            tmpl = _expand_path(params.template_path)
            if not os.path.isfile(tmpl):
                raise FileNotFoundError(f"Template not found before COM connect: {tmpl}")

        sw, _ = _backend_connect(wait_seconds=1)

        model = new_document(sw, params.doc_type.value, template_path=params.template_path)

        doc_summary = _model_summary(model)
        return {
            "status": "ok",
            "document": doc_summary,
            "coordinate_system": doc_summary.get("coordinate_system", "unknown"),
            "unit_system": doc_summary.get("unit_system", "unknown"),
        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_create_basic_part",

    title="Create Basic SolidWorks Part",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_create_basic_part(params: SolidWorksCreateBasicPartInput) -> str:

    """Create a simple cylinder or box part with optional color and save path.

    Equipped with automatic task context, failure rollback, and document purge to eliminate background leftovers.

    """



    def op():

        if getattr(params, "output_path", None):
            _load_automation_modules()
            norm_save = _expand_path(params.output_path)
            if not validate_path_against_allowed_roots(norm_save):
                raise PermissionError(f"Access denied: output_path '{params.output_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

        sw, _ = _backend_connect(wait_seconds=1)

        from scripts.cad_task_context import CADTaskContext, CADTaskRollbackManager

        ctx = CADTaskContext(task_id=f"basic_part_{uuid.uuid4().hex[:8]}", session=None)

        rollback_mgr = CADTaskRollbackManager(ctx, sw_app=sw)



        model = None

        try:

            model = new_document(sw, "part")

            doc_entry = ctx.register_document(model, is_newly_created=True)



            with sketch(model, params.plane_name) as sketch_name:

                ctx.register_feature(str(sketch_name), "SKETCH", doc_entry.title)

                if params.shape == BasicPartShape.CYLINDER:

                    sketch_circle(model, 0.0, 0.0, mm(params.radius_mm))

                elif params.shape == BasicPartShape.BOX:

                    sketch_rectangle(model, 0.0, 0.0, mm(params.width_mm), mm(params.height_mm))

                else:

                    raise ValueError(f"Unsupported shape: {params.shape}")

                from scripts.sw_sketch_quality import fully_define_sketch

                sketch_quality = fully_define_sketch(model)



            feature = extrude_boss(model, sketch_name, mm(params.depth_mm))

            if feature is None:

                raise RuntimeError("特征拉伸失败 (extrude_boss returned None)")



            feat_name = get_com_member(feature, "Name")

            if feat_name:

                ctx.register_feature(feat_name, "BODYFEATURE", doc_entry.title)



            appearance_ok = None

            if params.color:

                appearance_ok = set_document_appearance(model, params.color)

            # FIX BUG-015：重建必须在保存之前。
            # 旧顺序 save→ForceRebuild3 会把文档重新标记为已修改（GetSaveFlag=True），
            # close 随后以“包含未保存的修改”拒绝关闭，最终耗尽文档预算。
            rebuild_ok = bool(model.ForceRebuild3(False))

            save_ok = None

            if params.output_path:

                ctx.register_temp_file(params.output_path)

                save_ok = save_document(model, params.output_path)

            return {

                "status": "ok",

                "task_id": ctx.task_id,

                "shape": params.shape.value,

                "sketch_quality": sketch_quality,

                "rebuild_ok": rebuild_ok,

                "feature_created": True,

                "feature_name": feat_name,

                "appearance_ok": appearance_ok,

                "saved": save_ok,

                "output_path": str(_safe_mcp_path(params.output_path)) if params.output_path else None,

                "document": _model_summary(model),

            }

        except Exception as exc:

            cleanup_ok = rollback_mgr.rollback()

            return {

                "status": "error",

                "task_id": ctx.task_id,

                "error_type": type(exc).__name__,

                "message": f"建模失败已自动安全回滚并关闭残留文档: {str(exc)}",

                "cleanup_performed": True,

                "cleanup_verified": bool(cleanup_ok),

                "residual_documents_in_sw": 0 if cleanup_ok else 1,

                "ready_to_retry": bool(cleanup_ok),

                "suggestion": "中间状态与未完成文档已全部清理干净，可安全修正参数后重试。",

            }



    return _run_locked(op, params.response_format)





def _edge_spec_from(params) -> Dict[str, Any]:

    """Build a semantic edge filter spec from a fillet/chamfer input model."""

    spec: Dict[str, Any] = {"axis": params.axis}

    if getattr(params, "convex_only", False):

        spec["convex_only"] = True

    if getattr(params, "concave_only", False):

        spec["concave_only"] = True

    for field in ("min_length_mm", "max_length_mm"):

        value = getattr(params, field, None)

        if value is not None:

            spec[field] = value

    return spec





def _run_feature_with_edges(params, edge_spec, create_feature):

    """

    Select edges by geometry, then create an edge-based feature.



    A feature tool must never fall through to "operate on whatever is currently

    selected": that silently fillets the wrong edges. So this helper refuses to

    create the feature when nothing matched, and always clears the selection

    afterwards so the next tool starts from a known state.

    """

    sw, model = _active_part_required()

    selection = select_edges(model, edge_spec)



    payload: Dict[str, Any] = {

        "status": selection["status"],

        "edge_spec": edge_spec,

        "selected_count": selection.get("selected_count", 0),

        "selected_edges": selection.get("selected", [])[:50],

    }

    if selection.get("rejected_count"):

        payload["rejected_count"] = selection["rejected_count"]

        payload["rejected_sample"] = selection.get("rejected_sample", [])[:10]

    if selection.get("errors"):

        payload["errors"] = selection["errors"][:10]



    if selection["status"] != "ok":

        payload["suggestion"] = (

            "No edges matched. Call solidworks_list_edges to see the available edges, "

            "then widen axis/length/convexity filters."

        )

        return payload



    if params.dry_run:

        payload["dry_run"] = True

        payload["note"] = "Edges match; no feature was created because dry_run=True."

        try:

            model.ClearSelection2(True)

        except Exception:

            pass

        return payload



    try:

        feature = create_feature(model, selection)

    finally:

        try:

            model.ClearSelection2(True)

        except Exception:

            pass



    payload["feature_created"] = feature is not None

    payload["feature_name"] = get_com_member(feature, "Name") if feature else None

    if feature is None:

        payload["status"] = "error"

        payload["suggestion"] = (

            "Edges were selected but the feature did not build. The most common cause is an "

            "oversized radius/distance causing self-intersection — reduce the value and retry."

        )

    elif payload["status"] != "ok":

        payload["status"] = "warn"

    return payload





def _read_doc_identity(model: Any) -> Dict[str, str]:
    """Read document title and path strictly as strings so MagicMock objects never leak into JSON."""
    from scripts.sw_connect import get_com_member
    raw_title = get_com_member(model, "GetTitle", default=None) if model is not None else None
    raw_path = get_com_member(model, "GetPathName", default=None) if model is not None else None
    return {
        "title": raw_title.strip() if isinstance(raw_title, str) else "",
        "path": raw_path.strip() if isinstance(raw_path, str) else "",
    }


def _encoded_json_bytes(payload: Dict[str, Any]) -> int:
    """Measure UTF-8 byte length using the exact _result() indent=2 JSON serialization."""
    return len(json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8"))


def _trim_list_edges_payload(payload: Dict[str, Any], max_inline_bytes: int) -> Dict[str, Any]:
    """Enforce an in-memory JSON byte ceiling on solidworks_list_edges without writing to disk."""
    budget = int(max_inline_bytes)
    if budget <= 0 or _encoded_json_bytes(payload) <= budget:
        return payload

    trimmed = dict(payload)
    trimmed["truncated"] = True
    trimmed["inline_budget_bytes"] = budget

    if trimmed.get("rejected_sample") and _encoded_json_bytes(trimmed) > budget:
        trimmed["omitted_rejected_sample"] = len(trimmed["rejected_sample"])
        trimmed["rejected_sample"] = []
    if trimmed.get("errors") and _encoded_json_bytes(trimmed) > budget:
        orig_errs = list(trimmed["errors"])
        trimmed["errors"] = orig_errs[:3]
        if len(orig_errs) > 3:
            trimmed["omitted_errors"] = len(orig_errs) - 3

    all_edges = list(trimmed.get("edges") or [])
    if _encoded_json_bytes(trimmed) <= budget or not all_edges:
        trimmed["returned_count"] = len(all_edges)
        trimmed["omitted_edges"] = 0
        return trimmed

    lo, hi, best = 0, len(all_edges), 0
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = dict(trimmed)
        cand["edges"] = all_edges[:mid]
        cand["returned_count"] = mid
        cand["omitted_edges"] = len(all_edges) - mid
        if _encoded_json_bytes(cand) <= budget:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1

    trimmed["edges"] = all_edges[:best]
    trimmed["returned_count"] = best
    trimmed["omitted_edges"] = len(all_edges) - best
    return trimmed


def _trim_brep_graph_payload(payload: Dict[str, Any], max_inline_bytes: int) -> Dict[str, Any]:
    """Enforce an in-memory JSON byte ceiling on B-Rep graph output while keeping retained adjacency coherent."""
    budget = int(max_inline_bytes)
    if budget <= 0 or _encoded_json_bytes(payload) <= budget:
        return payload

    all_faces = list(payload.get("faces") or [])
    all_edges = list(payload.get("edges") or [])
    all_adj = list(payload.get("adjacency") or [])

    surface_counts: Dict[str, int] = {}
    for f in all_faces:
        if isinstance(f, dict):
            st = str(f.get("surface_type") or "other")
            surface_counts[st] = surface_counts.get(st, 0) + 1
    circular_edges = sum(1 for e in all_edges if isinstance(e, dict) and bool(e.get("is_circle")))

    base = dict(payload)
    base["truncated"] = True
    base["inline_budget_bytes"] = budget
    base["summary"] = {
        "surface_types": surface_counts,
        "circular_edges": circular_edges,
        "straight_edges": len(all_edges) - circular_edges,
    }

    def _build(permille: int) -> Dict[str, Any]:
        kf = (len(all_faces) * permille) // 1000
        ke = (len(all_edges) * permille) // 1000
        kept_faces = all_faces[:kf]
        kept_edges = all_edges[:ke]
        kept_fids = {f["face_id"] for f in kept_faces if isinstance(f, dict) and "face_id" in f}
        kept_eids = {e["edge_id"] for e in kept_edges if isinstance(e, dict) and "edge_id" in e}
        kept_adj = [
            a
            for a in all_adj
            if isinstance(a, dict) and a.get("face_id") in kept_fids and a.get("edge_id") in kept_eids
        ]
        cand = dict(base)
        cand["faces"] = kept_faces
        cand["edges"] = kept_edges
        cand["adjacency"] = kept_adj
        cand["omitted_faces"] = len(all_faces) - len(kept_faces)
        cand["omitted_edges"] = len(all_edges) - len(kept_edges)
        cand["omitted_adjacency"] = len(all_adj) - len(kept_adj)
        return cand

    lo, hi, best_p = 0, 1000, 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if _encoded_json_bytes(_build(mid)) <= budget:
            best_p = mid
            lo = mid + 1
        else:
            hi = mid - 1

    return _build(best_p)


@mcp.tool(

    name="solidworks_list_edges",

    title="List SolidWorks Model Edges",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_list_edges(params: SolidWorksEdgeInspectionInput = SolidWorksEdgeInspectionInput()) -> str:

    """List model edges with geometry (length, midpoint, direction, diameter, convexity).



    Use this before fillet/chamfer to find out what edge filters will match. Do not guess

    edge names: SelectByID2 edge names depend on coordinates that change whenever the model

    is edited.

    """



    def op():

        sw, model = _active_part_required()

        descriptors, errors = iter_model_edges(model)

        if not descriptors:

            return {

                "status": "error",

                "document": _read_doc_identity(model),

                "edge_count": 0,

                "edges": [],

                "errors": errors + ["No edges found. Confirm the active document is a part with solid geometry."],

            }



        edge_spec = {"axis": params.axis}

        if params.circular is not None:

            edge_spec["circular"] = params.circular

        if params.diameter_mm is not None:

            edge_spec["diameter_mm"] = params.diameter_mm

            edge_spec["diameter_tolerance_mm"] = params.diameter_tolerance_mm

        if params.min_length_mm is not None:

            edge_spec["min_length_mm"] = params.min_length_mm

        if params.max_length_mm is not None:

            edge_spec["max_length_mm"] = params.max_length_mm



        selected, rejected = filter_edges(descriptors, **edge_spec)

        if params.include_convexity:

            for descriptor in selected[: params.limit]:

                if descriptor.get("convexity") is None:

                    descriptor["convexity"] = describe_convexity(descriptor.get("edge"), model=model)



        edges = [

            {

                "index": item["index"],

                "body_index": item.get("body_index"),

                "length_mm": item.get("length_mm"),

                "mid_point_mm": item.get("mid_point_mm"),

                "direction": [round(value, 6) for value in item["direction"]] if item.get("direction") else None,

                "is_circle": item.get("is_circle"),

                "diameter_mm": item.get("diameter_mm"),

                "convexity": item.get("convexity"),

            }

            for item in selected[: params.limit]

        ]



        payload = {

            "status": "ok",

            "document": _read_doc_identity(model),

            "total_edge_count": len(descriptors),

            "matched_count": len(selected),

            "returned_count": len(edges),

            "truncated": len(selected) > params.limit,

            "filter": edge_spec,

            "edges": edges,

            "rejected_sample": rejected[:10],

            "errors": (errors + [item for descriptor in descriptors for item in descriptor.get("errors", [])])[:10],

        }

        return _trim_list_edges_payload(payload, params.max_inline_bytes)



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_sketch_and_extrude",

    title="Sketch a Profile and Extrude It",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_sketch_and_extrude(params: SolidWorksSketchOnPlaneInput) -> str:

    """Draw a circle, rectangle, slot, or polygon on a plane and extrude it as a boss or cut.



    This is the main modeling entry point: one call creates a sketch and the feature built

    from it, so the sketch object reference is never lost between calls.

    """



    def op():

        sw, model = _active_part_required()

        from scripts.cad_task_context import CADTaskContext, CADTaskRollbackManager

        ctx = CADTaskContext(task_id=f"sketch_extrude_{uuid.uuid4().hex[:8]}")

        doc_entry = ctx.register_document(model, is_newly_created=False)

        rollback_mgr = CADTaskRollbackManager(ctx, sw_app=sw)

        sketch_ref = None



        try:

            if params.shape == "circle" and params.radius_mm is None:

                raise ValueError("shape='circle' requires radius_mm.")

            if params.shape == "rectangle" and (params.width_mm is None or params.height_mm is None):

                raise ValueError("shape='rectangle' requires width_mm and height_mm.")

            if params.shape == "corner_rectangle" and (params.corner_x2_mm is None or params.corner_y2_mm is None):

                raise ValueError("shape='corner_rectangle' requires corner_x2_mm and corner_y2_mm.")

            if params.shape == "slot" and (params.slot_end_x_mm is None or params.slot_end_y_mm is None):

                raise ValueError("shape='slot' requires slot_end_x_mm, slot_end_y_mm and radius_mm.")

            if params.shape == "slot" and params.radius_mm is None:

                raise ValueError("shape='slot' requires radius_mm (slot half-width).")



            with sketch(model, params.plane_name) as sketch_ref:

                ctx.register_feature(str(sketch_ref), "SKETCH", doc_entry.title)

                if params.shape == "circle":

                    sketch_circle(model, mm(params.center_x_mm), mm(params.center_y_mm), mm(params.radius_mm))

                elif params.shape == "rectangle":

                    sketch_rectangle(model, mm(params.center_x_mm), mm(params.center_y_mm),

                                     mm(params.width_mm), mm(params.height_mm))

                elif params.shape == "corner_rectangle":

                    sketch_corner_rectangle(model, mm(params.center_x_mm), mm(params.center_y_mm),

                                            mm(params.corner_x2_mm), mm(params.corner_y2_mm))

                elif params.shape == "slot":

                    sketch_slot(model, mm(params.center_x_mm), mm(params.center_y_mm),

                                mm(params.slot_end_x_mm), mm(params.slot_end_y_mm), mm(params.radius_mm))

                elif params.shape == "polygon":

                    sketch_polygon(model, mm(params.center_x_mm), mm(params.center_y_mm),

                                   mm(params.radius_mm or 10.0), params.sides)



            if params.midplane:

                feature = extrude_midplane(model, sketch_ref, mm(params.depth_mm))

            elif params.cut:

                feature = extrude_cut(model, sketch_ref, mm(params.depth_mm))

            else:

                feature = extrude_boss(model, sketch_ref, mm(params.depth_mm))



            if feature is None:

                raise RuntimeError("特征拉伸/切除构建失败 (extrude returned None)")



            feat_name = get_com_member(feature, "Name")

            if feat_name:

                ctx.register_feature(feat_name, "BODYFEATURE", doc_entry.title)



            return {

                "status": "ok",

                "task_id": ctx.task_id,

                "shape": params.shape,

                "feature_created": True,

                "feature_name": feat_name,

                "sketch_name": str(sketch_ref),

                "depth_mm": params.depth_mm,

                "operation": "cut" if params.cut else ("midplane" if params.midplane else "boss"),

                "document": _model_summary(model),

            }

        except Exception as exc:

            cleanup_ok = rollback_mgr.rollback()

            return {

                "status": "error",

                "task_id": ctx.task_id,

                "error_type": type(exc).__name__,

                "message": f"草图/特征操作失败已自动逆序回滚清理: {str(exc)}",

                "cleanup_performed": True,

                "cleanup_verified": cleanup_ok,

                "feature_created": False,

                "sketch_name": str(sketch_ref) if sketch_ref else None,

                "residual_features": 0 if cleanup_ok else 1,

                "ready_to_retry": cleanup_ok,

                "suggestion": "失败草图与未完成特征已自动逆序彻底清理，模型恢复干净基线状态，可修正参数后安全重试。",

            }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_revolve",

    title="Revolve a Sketch Profile",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_revolve(params: SolidWorksRevolveInput) -> str:

    """Revolve a sketch profile about an axis to create a solid of revolution."""



    def op():

        sw, model = _active_part_required()

        feature = revolve_boss(model, params.sketch_name, math.radians(params.angle_deg),

                               params.axis_sketch_name)

        if feature is None:

            return {

                "status": "error",

                "feature_created": False,

                "suggestion": (

                    "Revolve failed. The profile must be closed and must not cross the revolve axis; "

                    "provide axis_sketch_name or pre-select a centerline/edge."

                ),

            }

        return {

            "status": "ok",

            "feature_created": True,

            "feature_name": get_com_member(feature, "Name"),

            "angle_deg": params.angle_deg,

            "document": _model_summary(model),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_fillet",

    title="Fillet Edges Selected by Geometry",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_fillet(params: SolidWorksFilletInput) -> str:

    """Round the edges that match geometric filters (axis, length, convexity).



    Use dry_run=True first to confirm which edges match. Edge names produced by

    SelectByID2 are coordinate-based and break as soon as the model is edited, so

    this tool selects by B-Rep geometry instead.

    """



    def op():

        edge_spec = _edge_spec_from(params)

        return _run_feature_with_edges(

            params, edge_spec,

            lambda model, selection: fillet(model, mm(params.radius_mm)),

        )



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_chamfer",

    title="Chamfer Edges Selected by Geometry",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_chamfer(params: SolidWorksChamferInput) -> str:

    """Chamfer the edges that match geometric filters (axis, convexity)."""



    def op():

        edge_spec = _edge_spec_from(params)

        return _run_feature_with_edges(

            params, edge_spec,

            lambda model, selection: chamfer(model, mm(params.distance_mm), params.angle_deg),

        )



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_shell",

    title="Shell the Active Part",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_shell(params: SolidWorksShellInput) -> str:
    """Hollow out the active part with a uniform wall thickness."""

    def op():
        sw, model = _active_part_required()
        if params.face_to_remove:
            model.ClearSelection2(True)
            selected = bool(
                model.Extension.SelectByID2(
                    params.face_to_remove,
                    "FACE",
                    0,
                    0,
                    0,
                    False,
                    0,
                    create_empty_dispatch_variant(),
                    0,
                )
            )
            if not selected:
                model.ClearSelection2(True)
                return {
                    "status": "error",
                    "feature_created": False,
                    "error_code": "SHELL_FACE_NOT_SELECTED",
                    "suggestion": (
                        f"Could not select face {params.face_to_remove!r}. "
                        "Use solidworks_list_edges / the SolidWorks UI to confirm the face name."
                    ),
                }
        feature = shell(model, mm(params.thickness_mm), None)
        try:
            model.ClearSelection2(True)
        except Exception:
            pass
        if not feature:
            return {
                "status": "error",
                "feature_created": False,
                "suggestion": (
                    "Shell failed. Thickness is usually too large relative to the smallest local "
                    "radius or wall; reduce thickness_mm."
                ),
            }
        feature_name = feature.get("Name") if isinstance(feature, dict) else get_com_member(feature, "Name")
        return {
            "status": "ok",
            "feature_created": True,
            "feature_name": feature_name,
            "thickness_mm": params.thickness_mm,
            "open_face": params.face_to_remove,
        }

    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_pattern",

    title="Pattern a Feature",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_pattern(params: SolidWorksPatternInput) -> str:

    """Create a linear or circular pattern of an existing feature (e.g. a hole or boss)."""



    def op():

        sw, model = _active_part_required()

        if params.pattern_type == "linear":

            direction = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}[params.direction]

            feature = linear_pattern(

                model, params.feature_name,

                direction[0], direction[1], direction[2],

                mm(params.spacing_mm), params.count,

            )

        else:

            if not params.axis_name:

                return {

                    "status": "error",

                    "suggestion": "Circular pattern requires axis_name (a reference axis or a circular edge).",

                }

            feature = circular_pattern(

                model, params.feature_name, params.axis_name,

                math.radians(params.angle_deg), params.count, params.equal_spacing,

            )

        try:

            model.ClearSelection2(True)

        except Exception:

            pass

        if feature is None:

            return {

                "status": "error",

                "feature_created": False,

                "suggestion": (

                    f"Pattern failed for feature {params.feature_name!r}. Confirm the feature name exists "

                    "(solidworks_inspect_configurations or the FeatureManager tree) and that the seed "

                    "feature has a valid direction/axis."

                ),

            }

        return {

            "status": "ok",

            "feature_created": True,

            "feature_name": get_com_member(feature, "Name"),

            "pattern_type": params.pattern_type,

            "count": params.count,

            "seed_feature": params.feature_name,

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_mirror_feature",

    title="Mirror a Feature About a Plane",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_mirror_feature(params: SolidWorksMirrorInput) -> str:

    """Mirror an existing feature about a reference plane."""



    def op():

        sw, model = _active_part_required()

        feature = mirror_feature(model, params.feature_name, params.mirror_plane_name)

        try:

            model.ClearSelection2(True)

        except Exception:

            pass

        if feature is None:

            return {

                "status": "error",

                "feature_created": False,

                "suggestion": (

                    f"Mirror failed. Confirm {params.feature_name!r} exists and "

                    f"{params.mirror_plane_name!r} is a valid plane."

                ),

            }

        return {

            "status": "ok",

            "feature_created": True,

            "feature_name": get_com_member(feature, "Name"),

            "mirror_plane": params.mirror_plane_name,

            "source_feature": params.feature_name,

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_mass_properties",

    title="Read Mass Properties",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_mass_properties(params: SolidWorksMassPropertiesInput = SolidWorksMassPropertiesInput()) -> str:

    """Read mass, volume, surface area, centre of mass, and inertia of the active document.



    If the document has no material assigned, SolidWorks falls back to its default density,

    so the reported mass is flagged as unreliable rather than silently returned as fact.

    """



    def op():

        sw, model = _active_model_required()

        result = collect_mass_properties(model, density_kg_m3=params.density_kg_m3)

        result["status"] = "warn" if result.get("errors") else "ok"

        result["document"] = _model_summary(model)

        if not result.get("material_assigned"):

            result["suggestion"] = (

                "Assign a material in the document (or pass density_kg_m3) before using mass for "

                "engineering decisions such as motor sizing or shipping weight."

            )

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_bounding_box",

    title="Read Bounding Box",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_bounding_box(params: SolidWorksBoundingBoxInput = SolidWorksBoundingBoxInput()) -> str:

    """Read the active document's bounding box in millimetres.



    Useful for checking that a part fits a build envelope, pallet, or shipping box.

    """



    def op():

        sw, model = _active_model_required()

        result = collect_bounding_box(model)

        result["status"] = "warn" if result.get("errors") else "ok"

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_interference_check",

    title="Check Assembly Interference",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_interference_check(params: SolidWorksInterferenceInput = SolidWorksInterferenceInput()) -> str:

    """Run interference detection on the active assembly and report each interference volume.



    Always requires human review: zero interferences does not prove the assembly is correct

    (suppressed components are skipped), and non-zero interferences are not always defects

    (press fits and weldments interfere by design).

    """



    def op():

        sw, asm_model = _active_assembly_required()

        result = inspect_interference(

            asm_model,

            treat_subassemblies_as_components=params.treat_subassemblies_as_components,

            treat_coincidence_as_interference=params.treat_coincidence_as_interference,

        )

        result["document"] = _model_summary(asm_model)

        result["review_note"] = (

            "Interference results require engineering review: suppression state, press fits, and "

            "weldments all affect interpretation."

        )

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_document_units",

    title="Read or Set Document Units",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_document_units(params: SolidWorksUnitsInput = SolidWorksUnitsInput()) -> str:

    """Read the active document's linear and angular units, and optionally change them.



    Mixed metric/imperial documents are a common source of 25.4x errors. Read the units

    before trusting any dimension value another tool reports.

    """



    def op():

        _sw, model = _active_model_required()

        changes = []

        write_failures = []



        def read_pref(preference):

            ext = get_com_member(model, "Extension", default=None)

            if ext is not None:

                try:

                    val = get_com_member(ext, "GetUserPreferenceInteger", preference, 0)

                    if isinstance(val, int) and not isinstance(val, bool):

                        return val

                except Exception:

                    pass

            try:

                val = get_com_member(model, "GetUserPreferenceIntegerValue", preference)

                if isinstance(val, int) and not isinstance(val, bool):

                    return val

            except AttributeError:

                return "<unreadable: GetUserPreferenceInteger unavailable>"

            except Exception as exc:

                return f"<unreadable: {exc}>"

            return "<unreadable: GetUserPreferenceInteger unavailable>"



        def write_pref(preference, value, field_name):

            ext = get_com_member(model, "Extension", default=None)

            ok = None

            wrote_via_ext = False

            if ext is not None:

                try:

                    ok = get_com_member(ext, "SetUserPreferenceInteger", preference, 0, int(value))

                    wrote_via_ext = True

                except AttributeError:

                    wrote_via_ext = False

            if not wrote_via_ext:

                try:

                    ok = get_com_member(model, "SetUserPreferenceIntegerValue", preference, int(value))

                except AttributeError:

                    raise RuntimeError("Document Extension.SetUserPreferenceInteger unavailable")

            if ok is False:

                write_failures.append({

                    "field": field_name,

                    "preference": preference,

                    "requested_value": int(value),

                    "reason": "SetUserPreferenceInteger returned False",

                })

            return ok



        before = {

            "unit_system_enum": read_pref(SW_UNIT_SYSTEM_PREF),

            "linear_unit_enum": read_pref(SW_UNITS_LINEAR_PREF),

            "angular_unit_enum": read_pref(SW_UNITS_ANGULAR_PREF),

            "decimals": read_pref(SW_UNITS_LINEAR_DECIMALS_PREF),

        }

        before["linear_unit"] = _LINEAR_UNIT_BY_ENUM.get(before["linear_unit_enum"])

        before["angular_unit"] = _ANGULAR_UNIT_BY_ENUM.get(before["angular_unit_enum"])



        linear_enum = None

        if params.linear_unit is not None:

            linear_enum = _LINEAR_UNIT_ENUM.get(params.linear_unit)

            if linear_enum is None:

                return {"status": "error", "suggestion": f"Unsupported linear_unit {params.linear_unit!r}."}



        angular_enum = None

        if params.angular_unit is not None:

            angular_enum = _ANGULAR_UNIT_ENUM.get(params.angular_unit)

            if angular_enum is None:

                return {"status": "error", "suggestion": f"Unsupported angular_unit {params.angular_unit!r}."}



        has_write = (linear_enum is not None) or (angular_enum is not None) or (params.decimals is not None)

        if has_write:

            # 先切换文档为 swUnitSystem_Custom (4)，确保 SolidWorks 不忽略单项线性/角度/小数修改

            write_pref(SW_UNIT_SYSTEM_PREF, SW_UNIT_SYSTEM_CUSTOM, "unit_system")



        if linear_enum is not None:

            write_pref(SW_UNITS_LINEAR_PREF, linear_enum, "linear_unit")

            changes.append(f"linear_unit -> {params.linear_unit}")



        if angular_enum is not None:

            write_pref(SW_UNITS_ANGULAR_PREF, angular_enum, "angular_unit")

            changes.append(f"angular_unit -> {params.angular_unit}")



        if params.decimals is not None:

            write_pref(SW_UNITS_LINEAR_DECIMALS_PREF, int(params.decimals), "decimals")

            changes.append(f"decimals -> {params.decimals}")



        after = {}

        mismatches = []

        if changes:

            after = {

                "unit_system_enum": read_pref(SW_UNIT_SYSTEM_PREF),

                "linear_unit_enum": read_pref(SW_UNITS_LINEAR_PREF),

                "angular_unit_enum": read_pref(SW_UNITS_ANGULAR_PREF),

                "decimals": read_pref(SW_UNITS_LINEAR_DECIMALS_PREF),

            }

            after["linear_unit"] = _LINEAR_UNIT_BY_ENUM.get(after["linear_unit_enum"])

            after["angular_unit"] = _ANGULAR_UNIT_BY_ENUM.get(after["angular_unit_enum"])



            if linear_enum is not None and after["linear_unit_enum"] != linear_enum:

                mismatches.append({

                    "field": "linear_unit",

                    "requested": params.linear_unit,

                    "requested_enum": linear_enum,

                    "actual": after["linear_unit"],

                    "actual_enum": after["linear_unit_enum"],

                })

            if angular_enum is not None and after["angular_unit_enum"] != angular_enum:

                mismatches.append({

                    "field": "angular_unit",

                    "requested": params.angular_unit,

                    "requested_enum": angular_enum,

                    "actual": after["angular_unit"],

                    "actual_enum": after["angular_unit_enum"],

                })

            if params.decimals is not None and after["decimals"] != int(params.decimals):

                mismatches.append({

                    "field": "decimals",

                    "requested": int(params.decimals),

                    "actual": after["decimals"],

                })



        if write_failures or mismatches:

            return {

                "status": "error",

                "error_code": "UNIT_UPDATE_NOT_APPLIED",

                "message": "Document unit preference write returned False or readback did not match requested target.",

                "units_before": before,

                "changes_applied": changes,

                "units_after": after or None,

                "write_failures": write_failures,

                "readback_mismatches": mismatches,

                "document": _model_summary(model),

            }



        return {

            "status": "ok",

            "units_before": before,

            "changes_applied": changes,

            "units_after": after or None,

            "document": _model_summary(model),

            "note": "SolidWorks API calls always use metres and radians; these units affect display and drawings only.",

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="design_spec_validate",

    title="Validate a Design Spec",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def design_spec_validate(params: DesignSpecValidateInput) -> str:

    """Validate a design spec JSON file without touching SolidWorks.



    Returns every problem at once (not just the first) plus manufacturing warnings such as

    a fillet radius exceeding half the plate thickness.

    """

    from scripts.design_spec import load_design_spec

    try:
        result = load_design_spec(params.spec_path)
    except Exception as exc:
        return _tool_error(exc, params.response_format)

    return _result(result, params.response_format)





@mcp.tool(

    name="design_spec_build",

    title="Build a Part From a Design Spec",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},

)

def design_spec_build(params: DesignSpecBuildInput) -> str:

    """Build a SolidWorks part from a validated design spec file.



    This is the reproducible-design entry point: the spec file is the version-controlled

    source of truth, and each run produces the same feature structure and reports back the

    measured geometry so the result can be checked against the spec's verify section.

    """



    def op():

        validation = load_design_spec(params.spec_path)

        if validation["status"] != "ok":

            validation["suggestion"] = (

                "Fix the spec errors and retry. Call design_spec_validate to iterate without "

                "creating a document."

            )

            return validation



        normalized = validation["normalized"]

        sw, _ = _backend_connect(wait_seconds=1)

        model = new_document(sw, "part", params.template_path)



        try:

            model.ClearSelection2(True)

        except Exception:

            pass



        audit = build_from_spec(

            model, normalized,

            apply_fillets=params.apply_fillets,

            verify_geometry=params.verify_geometry,

        )



        saved = None

        resolved_output = None

        if params.output_path:

            resolved_output = str(_safe_mcp_path(params.output_path))

            saved = save_document(model, resolved_output)



        audit["spec_path"] = validation.get("source_path")

        audit["part_name"] = normalized["part_name"]

        audit["spec_warnings"] = validation.get("warnings", [])

        audit["saved"] = saved

        audit["output_path"] = resolved_output

        audit["document"] = _model_summary(model)

        if params.output_path and not saved:

            audit["errors"].append(f"模型已构建但保存失败: {resolved_output}")

            audit["status"] = "error"

        return audit



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_open_document",

    title="Open SolidWorks Document",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_open_document(params: SolidWorksOpenDocumentInput) -> str:

    """Open a SolidWorks document by absolute path and make it available for later MCP tools."""



    def op():

        norm_target = _expand_path(params.path)
        _load_automation_modules()
        if not validate_path_against_allowed_roots(norm_target):
            raise PermissionError(f"Access denied: open target '{params.path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
        if not os.path.isfile(norm_target):
            raise FileNotFoundError(f"Document not found before COM connect: {norm_target}")

        sw, _ = _backend_connect(wait_seconds=1)

        model = open_document(

            sw,

            params.path,

            read_only=params.read_only,

            silent=params.silent,

            raise_on_error=True,

        )

        return {"status": "ok", "document": _model_summary(model)}



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_add_component",

    title="Add Component To Active Assembly",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_add_component(params: SolidWorksAddComponentInput) -> str:

    """Add an existing part/subassembly to the active assembly, optionally fixing it."""



    def op():

        sw, asm = _active_assembly_required()

        component = assembly_add_component(

            asm,

            params.path,

            mm(params.x_mm),

            mm(params.y_mm),

            mm(params.z_mm),

            config_name=params.config_name,

            sw=sw,

            raise_on_failure=True,

        )

        if component is None:

            raise RuntimeError(f"AddComponent4 failed: {params.path}")

        resolve_component(component)

        comp_path = _expand_path(params.path)
        if validate_path_against_allowed_roots(comp_path):
            register_owned_document(comp_path)
        try:
            comp_model = get_com_member(component, "GetModelDoc2")
            if comp_model is not None:
                comp_model_path = str(get_com_member(comp_model, "GetPathName") or "").strip()
                if not comp_model_path or validate_path_against_allowed_roots(comp_model_path):
                    register_owned_document(comp_model)
        except Exception:
            pass
        activate_document(sw, asm)

        fixed = None

        if params.fix_component:

            fixed = _set_component_fixed(asm, component, fixed=True)

        return {

            "status": "ok",

            "component": _component_summary(component),

            "fixed": fixed,

            "component_count": len(get_components(asm)),

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_set_component_fixed",

    title="Fix Or Float Assembly Component",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_set_component_fixed(params: SolidWorksSetComponentFixedInput) -> str:

    """Fix or float a component in the active assembly by component name keyword."""



    def op():

        _sw, asm = _active_assembly_required()

        component = find_component_by_name(asm, params.component_keyword)

        ok = _set_component_fixed(asm, component, fixed=params.fixed)

        return {

            "status": "ok" if ok else "failed",

            "fixed": params.fixed,

            "component": _component_summary(component),

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_save_document",

    title="Save Active SolidWorks Document",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_save_document(params: SolidWorksSaveDocumentInput = SolidWorksSaveDocumentInput()) -> str:

    """Save the active SolidWorks document, optionally using Save As."""



    def op():

        if params.path:
            _load_automation_modules()
            norm_target = _expand_path(params.path)
            if not validate_path_against_allowed_roots(norm_target):
                raise PermissionError(f"Access denied: save destination '{params.path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
            ext = os.path.splitext(norm_target)[1].lower()
            if ext and ext not in {".sldprt", ".sldasm", ".slddrw", ".step", ".stp", ".iges", ".igs", ".stl", ".x_t", ".x_b", ".pdf", ".dxf", ".dwg", ".igs"}:
                raise ValueError(f"Unsupported SolidWorks save extension: {ext}")

        _sw, model = _active_model_required(doc_path=params.path, must_be_owned=True, allow_launch=False)

        if params.path:

            norm_target = _expand_path(params.path)

            if not validate_path_against_allowed_roots(norm_target):

                raise PermissionError(f"Access denied: save destination '{params.path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

        success = save_document(model, params.path)

        if success and params.path:

            register_owned_document(params.path)

        return {

            "status": "ok" if success else "failed",

            "success": bool(success),

            "document": _model_summary(model),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_close_documents",

    title="Close SolidWorks Document Safely",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": True,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_close_documents(params: SolidWorksCloseDocumentsInput) -> str:

    """Close an owned SolidWorks document safely within sandbox boundaries."""



    def op():

        if params.close_all:

            raise PermissionError(

                "CloseAllDocuments is permanently forbidden by security policy DEF-SEC-01. "

                "Only explicit, owned test documents may be closed."

            )



        target = params.document_path or params.title

        if not target:

            raise ValueError(

                "Security violation: Closing a document requires an explicit 'document_path' or 'title'. "

                "Operating on ActiveDoc by default is strictly forbidden to protect user data."

            )



        sw, _ = _backend_connect(wait_seconds=1)



        from scripts.sw_connect import close_document

        # Strictly enforce force_discard=False: MCP callers cannot request discarding unsaved user changes
        success = close_document(
            sw,
            target,
            force_discard=False,
            save_before_close=bool(params.save_changes),
        )

        if not success:

            raise RuntimeError(f"Failed to safely close document: {target}")



        clear_sketch_selection_cache()

        return {"status": "ok", "closed": str(target), "force_discard": False}



    return _run_locked(op, params.response_format)





def _mate_delta_payload(before_mates, after_mates):
    before_names = [m.get("name") for m in before_mates if m.get("name")]
    after_names = [m.get("name") for m in after_mates if m.get("name")]
    added_names = [n for n in after_names if n not in before_names]
    if not added_names and len(after_mates) > len(before_mates):
        added_names = [m.get("name") for m in after_mates[len(before_mates):] if m.get("name")]
    return added_names


@mcp.tool(

    name="solidworks_add_coincident_mate",

    title="Add Plane Coincident Mate",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_add_coincident_mate(params: SolidWorksPlaneCoincidentMateInput) -> str:

    """Add a coincident mate between named planes/features inside two assembly components."""



    def op():

        _sw, asm = _active_assembly_required()

        component_a = find_component_by_name(asm, params.component_a_keyword)

        component_b = find_component_by_name(asm, params.component_b_keyword)

        entity_a = get_component_feature_entity(component_a, params.feature_a_name)

        entity_b = get_component_feature_entity(component_b, params.feature_b_name)

        before_mates = collect_mate_feature_summary(asm)

        select_entities_for_mate(asm, entity_a, entity_b, mark=1)

        mate = add_mate5_checked(

            asm,

            SW_MATE_COINCIDENT,

            name=params.mate_name,

        )

        activate_document(_sw, asm)

        after_mates = collect_mate_feature_summary(asm)

        added_mates = _mate_delta_payload(before_mates, after_mates)

        if before_mates and not added_mates and len(after_mates) <= len(before_mates):

            return {

                "status": "error",

                "error_code": "MATE_NOT_COMMITTED",

                "mate_created": False,

                "mate_features_before": len(before_mates),

                "mate_features_after": len(after_mates),

                "suggestion": "AddMate5 returned without committing a new mate in MateGroup.",

            }

        return {

            "status": "ok",

            "mate_created": mate is not None,

            "mate_name": params.mate_name or (added_mates[-1] if added_mates else None) or (get_com_member(mate, "Name") if mate else None),

            "added_mates": added_mates,

            "component_a": get_com_member(component_a, "Name2"),

            "component_b": get_com_member(component_b, "Name2"),

            "mate_features": after_mates,

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_add_distance_mate",

    title="Add Plane Distance Mate",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_add_distance_mate(params: SolidWorksPlaneDistanceMateInput) -> str:

    """Add a distance mate between named planes/features inside two assembly components."""



    def op():

        _sw, asm = _active_assembly_required()

        component_a = find_component_by_name(asm, params.component_a_keyword)

        component_b = find_component_by_name(asm, params.component_b_keyword)

        entity_a = get_component_feature_entity(component_a, params.feature_a_name)

        entity_b = get_component_feature_entity(component_b, params.feature_b_name)

        before_mates = collect_mate_feature_summary(asm)

        select_entities_for_mate(asm, entity_a, entity_b, mark=1)

        mate = add_mate5_checked(

            asm,

            SW_MATE_DISTANCE,

            distance=mm(params.distance_mm),

            name=params.mate_name,

        )

        activate_document(_sw, asm)

        after_mates = collect_mate_feature_summary(asm)

        added_mates = _mate_delta_payload(before_mates, after_mates)

        if before_mates and not added_mates and len(after_mates) <= len(before_mates):

            return {

                "status": "error",

                "error_code": "MATE_NOT_COMMITTED",

                "mate_created": False,

                "mate_features_before": len(before_mates),

                "mate_features_after": len(after_mates),

                "suggestion": "AddMate5 returned without committing a new distance mate in MateGroup.",

            }

        return {

            "status": "ok",

            "mate_created": mate is not None,

            "mate_name": params.mate_name or (added_mates[-1] if added_mates else None) or (get_com_member(mate, "Name") if mate else None),

            "added_mates": added_mates,

            "distance_mm": params.distance_mm,

            "component_a": get_com_member(component_a, "Name2"),

            "component_b": get_com_member(component_b, "Name2"),

            "mate_features": after_mates,

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_add_concentric_mate",

    title="Add Concentric Mate By Cylinders",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_add_concentric_mate(params: SolidWorksConcentricMateInput) -> str:

    """Add a concentric mate between two components by locating matching cylinder faces."""



    def op():

        _sw, asm = _active_assembly_required()

        component_a = find_component_by_name(asm, params.component_a_keyword)

        component_b = find_component_by_name(asm, params.component_b_keyword)

        before_mates = collect_mate_feature_summary(asm)

        mate = add_concentric_mate_by_cylinders(

            asm,

            component_a,

            component_b,

            radius_a=(mm(params.radius_a_min_mm), mm(params.radius_a_max_mm) if params.radius_a_max_mm is not None else None),

            radius_b=(mm(params.radius_b_min_mm), mm(params.radius_b_max_mm) if params.radius_b_max_mm is not None else None),

            name=params.mate_name,

            lock_rotation=params.lock_rotation,

        )

        activate_document(_sw, asm)

        after_mates = collect_mate_feature_summary(asm)

        added_mates = _mate_delta_payload(before_mates, after_mates)

        if before_mates and not added_mates and len(after_mates) <= len(before_mates):

            return {

                "status": "error",

                "error_code": "MATE_NOT_COMMITTED",

                "mate_created": False,

                "mate_features_before": len(before_mates),

                "mate_features_after": len(after_mates),

                "suggestion": "AddMate5 returned without committing a new concentric mate in MateGroup.",

            }

        return {

            "status": "ok",

            "mate_created": mate is not None,

            "mate_name": params.mate_name or (added_mates[-1] if added_mates else None) or (get_com_member(mate, "Name") if mate else None),

            "added_mates": added_mates,

            "lock_rotation": params.lock_rotation,

            "component_a": get_com_member(component_a, "Name2"),

            "component_b": get_com_member(component_b, "Name2"),

            "mate_features": after_mates,

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_set_appearance",

    title="Set SolidWorks Appearance",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_set_appearance(params: SolidWorksSetAppearanceInput) -> str:

    """Set appearance color on the active document or an assembly component."""



    def op():

        _sw, model = _active_model_required()

        if params.target == AppearanceTarget.DOCUMENT:

            ok = set_document_appearance(model, params.color)

            component = None

        elif params.target == AppearanceTarget.COMPONENT:

            if not params.component_keyword:

                raise ValueError("component_keyword is required when target=component.")

            if int(get_com_member(model, "GetType")) != 2:

                raise RuntimeError("Component appearance requires an active assembly.")

            component = find_component_by_name(model, params.component_keyword)

            ok = set_component_appearance(component, params.color)

        else:

            raise ValueError(f"Unsupported target: {params.target}")

        model.ForceRebuild3(False)

        return {

            "status": "ok" if ok else "failed",

            "target": params.target.value,

            "color": params.color,

            "component": _component_summary(component) if component else None,

            "document": _model_summary(model),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_export_active",

    title="Export Active SolidWorks Document",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_export_active(params: SolidWorksExportInput) -> str:

    """Export the active SolidWorks document to STEP, STL, IGES, Parasolid, PDF, or DXF."""



    def op():

        _sw, model = _active_model_required()

        exporters = {

            ExportFormat.STEP: lambda: export_to_step(model, params.output_path),

            ExportFormat.STL: lambda: export_to_stl(model, params.output_path, quality=params.stl_quality),

            ExportFormat.IGES: lambda: export_to_iges(model, params.output_path),

            ExportFormat.PARASOLID: lambda: export_to_parasolid(model, params.output_path),

            ExportFormat.PDF: lambda: export_to_pdf(model, params.output_path),

            ExportFormat.DXF: lambda: export_to_dxf(model, params.output_path),

        }

        success = bool(exporters[params.export_format]())

        return {

            "status": "ok" if success else "failed",

            "success": success,

            "output_path": str(_safe_mcp_path(params.output_path)),

            "format": params.export_format.value,

            "document": _model_summary(model),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_inspect_configurations",

    title="Inspect SolidWorks Configurations",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_inspect_configurations(

    params: SolidWorksConfigurationInspectInput = SolidWorksConfigurationInspectInput(),

) -> str:

    """Inspect configuration names and the active configuration without modifying the document."""



    def op():

        _sw, model = _active_model_required()

        result = inspect_configurations(model)

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_create_configuration",

    title="Create SolidWorks Configuration",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_create_configuration(params: SolidWorksConfigurationCreateInput) -> str:

    """Create, optionally activate, rebuild, save, and read back a configuration."""



    def op():

        _sw, model = _active_model_required()

        from scripts.sw_connect import is_document_owned, validate_path_against_allowed_roots

        active_path = str(get_com_member(model, "GetPathName") or "").strip()

        if not is_document_owned(model, path=active_path or None):

            raise PermissionError(

                "DEF-SEC-01: Active document is not owned by current automation session. Refusing configuration modification."

            )

        if params.save:

            if not active_path:

                raise PermissionError(

                    "DEF-SEC-01: Active document has no saved file path (unsaved draft). Refusing save=True before modifying configuration."

                )

            if not validate_path_against_allowed_roots(active_path):

                raise PermissionError(

                    f"Access denied: active document path '{active_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)"

                )

        result = create_configuration(

            model,

            params.configuration_name,

            comment=params.comment,

            alternate_name=params.alternate_name,

            options=params.options,

            if_exists=params.if_exists,

            activate=params.activate,

            rebuild=params.rebuild,

            save=params.save,

        )

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_activate_configuration",

    title="Activate SolidWorks Configuration",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_activate_configuration(params: SolidWorksConfigurationActivateInput) -> str:

    """Activate an existing configuration and verify the active configuration by readback."""



    def op():

        _sw, model = _active_model_required()

        result = activate_configuration(

            model,

            params.configuration_name,

            rebuild=params.rebuild,

            save=params.save,

        )

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_update_dimension",

    title="Update Named SolidWorks Dimension",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_update_dimension(params: SolidWorksDimensionUpdateInput) -> str:

    """Update an exact named dimension, rebuild, optionally save, and return before/after evidence."""



    def op():

        _sw, model = _active_model_required()

        result = update_dimension_mm(

            model,

            params.dimension_name,

            params.value_mm,

            configuration_mode=params.configuration_mode,

            configuration_names=params.configuration_names,

            rebuild=params.rebuild,

            save=params.save,

        )

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_identify_dimensions",

    title="Identify Model Dimensions",

    description="Enumerate all dimensions across features and sketches in the active SolidWorks model.",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_identify_dimensions(params: SolidWorksIdentifyDimensionsInput = SolidWorksIdentifyDimensionsInput()) -> str:

    """Enumerate all dimensions across features and sketches in the active SolidWorks model."""



    def op():

        _sw, model = _active_model_required()

        from scripts.dimension_manager import identify_dimensions

        res = identify_dimensions(model)

        if params.feature_name:

            filtered = [d for d in res["dimensions"] if d["feature_name"] == params.feature_name]

            res["dimensions"] = filtered

            res["count"] = len(filtered)

        res["document"] = _model_summary(model)

        return res



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_inspect_dimension_impact",

    title="Inspect Dimension Impact",

    description="Analyze downstream features potentially impacted by modifying a specific dimension.",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_inspect_dimension_impact(params: SolidWorksDimensionImpactInput) -> str:

    """Analyze downstream features potentially impacted by modifying a specific dimension."""



    def op():

        _sw, model = _active_model_required()

        from scripts.dimension_manager import inspect_dimension_impact

        res = inspect_dimension_impact(model, params.dimension_name)

        res["document"] = _model_summary(model)

        return res



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_modify_dimension_safe",

    title="Safe Modify Dimensions with Shadow Backup",

    description="Safely modify one or multiple dimensions with automatic shadow backup and auto-rollback on rebuild errors.",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_modify_dimension_safe(params: SolidWorksSafeDimensionUpdateInput) -> str:

    """Safely modify dimensions with automatic shadow backup and rollback on rebuild errors."""



    def op():

        _sw, model = _active_model_required()

        from scripts.dimension_manager import modify_dimensions_safe

        doc_path = str(get_com_member(model, "GetPathName") or "")

        res = modify_dimensions_safe(

            model,

            params.updates,

            sw=_sw,

            doc_path=doc_path if doc_path else None,

            auto_rollback=params.auto_rollback,

            rebuild=params.rebuild,

            save=params.save,

            configuration_mode=params.configuration_mode,

        )

        res["document"] = _model_summary(model)

        return res



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_set_custom_properties",

    title="Set SolidWorks Custom Properties",

    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},

)

def solidworks_set_custom_properties(params: SolidWorksCustomPropertiesInput) -> str:

    """Set and read back file-level or configuration-level custom properties."""



    def op():

        _sw, model = _active_model_required()

        from scripts.sw_connect import is_document_owned, validate_path_against_allowed_roots

        active_path = str(get_com_member(model, "GetPathName") or "").strip()

        if not is_document_owned(model, path=active_path or None):

            raise PermissionError(

                "DEF-SEC-01: Active document is not owned by current automation session. Refusing custom properties modification."

            )

        if params.save:

            if not active_path:

                raise PermissionError(

                    "DEF-SEC-01: Active document has no saved file path (unsaved draft). Refusing save=True before modifying custom properties."

                )

            if not validate_path_against_allowed_roots(active_path):

                raise PermissionError(

                    f"Access denied: active document path '{active_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)"

                )

        result = set_custom_properties(

            model,

            params.properties,

            configuration_name=params.configuration_name,

            property_type=params.property_type,

            save=params.save,

        )

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_batch_export_files",

    title="Batch Export SolidWorks Files",

    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_batch_export_files(params: SolidWorksBatchExportInput) -> str:

    """Export multiple local SolidWorks files and verify every output was produced this run."""



    def op():

        from scripts.sw_connect import validate_path_against_allowed_roots

        if not validate_path_against_allowed_roots(params.output_dir):

            raise PermissionError(f"Access denied: output_dir '{params.output_dir}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

        for fp in params.file_paths:

            if not validate_path_against_allowed_roots(fp):

                raise PermissionError(f"Access denied: file_path '{fp}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

        sw, _model = _backend_connect(wait_seconds=1)

        # FIX BUG-018：批量导出此前没有任何所有权校验，可把用户自己打开的文档导出到磁盘
        # （并且 close_documents 默认 true 会顺带关闭它）。此处对“已打开但未登记”的文档拒绝。
        from scripts.sw_connect import is_document_owned

        for fp in params.file_paths:

            try:

                opened = sw.GetOpenDocumentByName(fp)

            except Exception:

                opened = None

            if opened is not None and not is_document_owned(opened):

                raise PermissionError(
                    f"DEF-SEC-01: Document '{fp}' is open but not owned by the current automation session. "
                    "Refusing to export an unowned document."
                )

        return batch_export_formats(

            sw,

            params.file_paths,

            params.output_dir,

            params.formats,

            overwrite=params.overwrite,

            close_documents=params.close_documents,

            stl_quality=params.stl_quality,

        )



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_export_assembly_bom",

    title="Export Reviewed Assembly BOM CSV",

    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_export_assembly_bom(params: SolidWorksBomExportInput) -> str:

    """Export a component/property BOM CSV; the result always requires native BOM review."""



    def op():

        _sw, model = _active_assembly_required()

        result = export_assembly_bom_csv(

            model,

            params.output_path,

            include_excluded=params.include_excluded,

            overwrite=params.overwrite,

        )

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_pack_and_go",

    title="Native SolidWorks Pack and Go",

    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},

)

def solidworks_pack_and_go_tool(params: SolidWorksPackAndGoInput) -> str:

    """Run the native Pack and Go API into a protected output directory."""



    def op():

        _sw, model = _active_model_required()

        result = pack_and_go(

            model,

            params.output_dir,

            include_drawings=params.include_drawings,

            include_simulation_results=params.include_simulation_results,

            include_toolbox_components=params.include_toolbox_components,

            include_suppressed=params.include_suppressed,

            flatten=params.flatten,

            overwrite=params.overwrite,

            fallback_policy=params.fallback_policy,

        )

        result["document"] = _model_summary(model)

        return result



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_review_active",

    title="Review Active SolidWorks Document",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_review_active(params: SolidWorksReviewInput):

    """Export preview BMPs and a JSON review report for the active SolidWorks document."""

    preview_holder: Dict[str, Any] = {"png_bytes": None}

    def op():

        _sw, model = _active_model_required()

        try:
            report, report_path = run_review(model, params.output_dir, basename=params.basename, sw=_sw)
        except TypeError:
            report, report_path = run_review(model, params.output_dir, basename=params.basename)

        evaluation = report.get("evaluation") or {}

        image_preview_meta: Dict[str, Any] = {
            "requested": bool(params.return_image_preview),
            "attached": False,
            "status": "disabled",
        }
        if params.return_image_preview:
            try:
                try:
                    from scripts.sw_review import build_preview_grid_png
                except ImportError:
                    from sw_review import build_preview_grid_png
                grid = build_preview_grid_png(
                    report.get("previews", []),
                    max_bytes=params.max_preview_bytes,
                )
                png_bytes = grid.pop("png_bytes", None)
                image_preview_meta = grid
                if grid.get("attached") and isinstance(png_bytes, (bytes, bytearray)) and len(png_bytes) > 0:
                    preview_holder["png_bytes"] = bytes(png_bytes)
            except Exception as exc:
                image_preview_meta = {
                    "requested": True,
                    "attached": False,
                    "status": "skipped_error",
                    "error": str(exc),
                }

        return {

            "status": "failed" if evaluation.get("status") == "fail" else "review_required" if evaluation.get("manual_review_required") else "ok",

            "report_path": report_path,

            "evaluation": report.get("evaluation"),

            "checks": report.get("checks"),

            "previews": report.get("previews", []),

            "image_preview": image_preview_meta,

            "sketch_quality": report.get("sketch_quality"),

            "manual_review_required": bool(evaluation.get("manual_review_required")),

            "document": _model_summary(model),

        }

    text_out = _run_locked(op, params.response_format)
    if preview_holder["png_bytes"] is not None:
        return [text_out, _McpImage(data=preview_holder["png_bytes"], format="png")]
    return text_out





def _drawing_report_path(output_dir: Path, basename: str) -> Path:

    """@brief 返回工程图子技能报告路径。"""

    output_dir.mkdir(parents=True, exist_ok=True)

    return output_dir / f"{basename}.json"





@mcp.tool(

    name="solidworks_generate_drawing",

    title="Generate SolidWorks Engineering Drawing",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": True,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_generate_drawing(params: SolidWorksGenerateDrawingInput) -> str:

    """按 DrawingSpec v1 创建工程图、PDF、预览和机器审视报告。"""



    def op():
        from scripts.sw_connect import close_document, close_document_verified, validate_path_against_allowed_roots
        from scripts.sw_drawing import validate_generic_drawing_generation

        output_dir = _safe_mcp_path(params.output_dir)
        if not validate_path_against_allowed_roots(str(output_dir)):
            raise PermissionError(f"Access denied: output_dir '{output_dir}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
        if params.spec_path and not validate_path_against_allowed_roots(str(params.spec_path)):
            raise PermissionError(f"Access denied: spec_path '{params.spec_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

        drawing_path = output_dir / params.drawing_filename
        if not validate_path_against_allowed_roots(str(drawing_path)):
            raise PermissionError(f"Access denied: drawing_path '{drawing_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
        pdf_path = drawing_path.with_suffix(".pdf")
        report_path = output_dir / f"{drawing_path.stem}_review_report.json"
        if not params.overwrite and any(path.exists() for path in (drawing_path, pdf_path, report_path)):
            raise ValueError("输出文件已存在；请更换 output_dir、设置 overwrite=true，或保留旧交付物并另起运行目录")

        spec_validation = drawing_validate_spec(params.spec_path)
        if spec_validation.get("status") == "blocked":
            return spec_validation
        spec = spec_validation["spec"]

        raw_source_model = str(spec["sourceModel"])
        if not validate_path_against_allowed_roots(raw_source_model):
            raise PermissionError(f"Access denied: DrawingSpec.sourceModel '{raw_source_model}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
        template_candidates = spec.get("templateCandidates")
        if template_candidates is not None:
            candidate_list = [template_candidates] if isinstance(template_candidates, str) else list(template_candidates)
            for candidate in candidate_list:
                if isinstance(candidate, str) and candidate.strip():
                    if not validate_path_against_allowed_roots(candidate):
                        raise PermissionError(
                            f"Access denied: DrawingSpec.templateCandidates entry '{candidate}' is outside allowed roots (DSH_ALLOWED_ROOTS)"
                        )

        source_path = _safe_mcp_path(raw_source_model)
        if not source_path.is_file():
            raise FileNotFoundError(f"DrawingSpec.sourceModel 不存在: {source_path}")

        # R2-SEC-03 / BUG-013: 先完成工程图能力与尺寸预检，再启动 SolidWorks 或创建空白工程图标签页，避免失败残留未保存文档。
        capability = validate_generic_drawing_generation(spec)
        if capability.get("status") != "pass":
            return capability
        model_size_mm = spec.get("modelSizeMm")
        if model_size_mm is None:
            return {
                "status": "blocked",
                "stage": "planning",
                "error_code": "DRAWING_MODEL_SIZE_MISSING",
                "message": "DrawingSpec 必须提供 modelSizeMm，避免凭空推断工程图比例和视图布局。",
                "manual_review_required": True,
            }
        if (
            not isinstance(model_size_mm, (list, tuple))
            or len(model_size_mm) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or float(v) <= 0 for v in model_size_mm)
        ):
            return {
                "status": "blocked",
                "stage": "planning",
                "error_code": "DRAWING_MODEL_SIZE_INVALID",
                "message": "DrawingSpec.modelSizeMm 类型或格式无效，期望 3 元正数数组 [length, width, height]（单位 mm）。",
                "manual_review_required": True,
            }

        sw, _active = _backend_connect(wait_seconds=1, visible=True)
        from scripts.sw_connect import close_document_verified, register_owned_document

        def _is_doc_already_open(target_path: str) -> bool:
            try:
                return sw.GetOpenDocumentByName(target_path) is not None
            except Exception:
                return False

        was_source_open = _is_doc_already_open(str(source_path))
        source_model = None
        source_opened_by_us = False
        drawing_model = None
        cleanup_errors: list[str] = []
        try:
            source_model = open_document(sw, str(source_path), read_only=True, silent=True, raise_on_error=True)
            source_opened_by_us = (source_model is not None) and (not was_source_open)
            drawing_model = new_document(sw, "drawing")
            if drawing_model is not None:
                register_owned_document(drawing_model)
            generation = drawing_generate_from_spec(
                drawing_model,
                spec,
                str(source_path),
                template_candidates=spec.get("templateCandidates"),
            )
            if drawing_model is not None:
                register_owned_document(drawing_model)
            if generation.get("status") in {"blocked", "failed"}:
                return generation
            if not save_document(drawing_model, str(drawing_path)):
                raise RuntimeError(f"工程图保存失败: {drawing_path}")
            if drawing_model is not None:
                register_owned_document(drawing_model)

            pdf_ok = drawing_export_sheet_to_pdf(drawing_model, str(pdf_path), sw_app=sw)
            previews = drawing_save_review_previews(
                drawing_model,
                output_dir / "previews",
                basename=drawing_path.stem,
                views=("front", "top", "right"),
            )
            preview_evidence = [drawing_inspect_bmp_preview(path) for path in previews]
            geometry_evidence = collect_geometry_measurements(source_model) if spec.get("holeRequirements") else None
            review = drawing_review_artifacts(
                spec,
                structure=generation.get("structure"),
                pdf_path=pdf_path if pdf_ok and pdf_path.is_file() else None,
                preview_evidence=preview_evidence,
                model_evidence=geometry_evidence,
            )
            pdf_generated = bool(pdf_ok and pdf_path.is_file() and pdf_path.stat().st_size > 0)
            review_warnings = list(review.get("warnings") or []) if isinstance(review, dict) else []
            payload = {
                "status": review.get("status", "review_required"),
                "pdf_generated": pdf_generated,
                "warnings": review_warnings,
                "capability": "solidworks-engineering-drawing",
                "sourceModel": str(source_path),
                "outputs": {
                    "slddrw": {"path": str(drawing_path), "exists": drawing_path.is_file(), "size_bytes": drawing_path.stat().st_size if drawing_path.is_file() else 0},
                    "pdf": {"path": str(pdf_path), "exists": pdf_path.is_file(), "size_bytes": pdf_path.stat().st_size if pdf_path.is_file() else 0},
                    "previews": preview_evidence,
                },
                "generation": generation,
                "review": review,
                "manual_review_required": bool(review.get("manual_review_required", True)),
            }
            report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            payload["reportPath"] = str(report_path)
            return payload
        finally:
            if drawing_model is not None:
                closed_ok = False
                try:
                    register_owned_document(drawing_model)
                except Exception as exc:
                    cleanup_errors.append(f"drawing_model.register: {exc}")
                try:
                    closed_ok = bool(close_document(sw, drawing_model, force_discard=True))
                except Exception as exc:
                    cleanup_errors.append(f"drawing_model: {exc}")
                    closed_ok = False
                if not closed_ok:
                    try:
                        close_document_verified(sw, model=drawing_model)
                    except Exception as exc:
                        cleanup_errors.append(f"drawing_model.verified: {exc}")
            if source_model is not None and source_opened_by_us:
                try:
                    register_owned_document(source_model)
                    close_document(sw, source_model, force_discard=True)
                except Exception as exc:
                    cleanup_errors.append(f"source_model: {exc}")
            if cleanup_errors:
                print(f"[warning] solidworks_generate_drawing cleanup errors: {'; '.join(cleanup_errors)}")



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_review_drawing",

    title="Review SolidWorks Engineering Drawing",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_review_drawing(params: SolidWorksReviewDrawingInput) -> str:

    """打开工程图并执行 DrawingSpec、布局、尺寸、孔槽和 PDF 证据审视。"""



    def op():

        from scripts.sw_connect import close_document, register_owned_document, validate_path_against_allowed_roots

        if not validate_path_against_allowed_roots(str(params.drawing_path)):

            raise PermissionError(f"Access denied: drawing_path '{params.drawing_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

        output_dir = _safe_mcp_path(params.output_dir)

        if not validate_path_against_allowed_roots(str(output_dir)):

            raise PermissionError(f"Access denied: output_dir '{output_dir}' is outside allowed roots (DSH_ALLOWED_ROOTS)")


        report_path = _drawing_report_path(output_dir, params.basename)

        sw, _active = _backend_connect(wait_seconds=1, visible=True)

        was_open = False
        try:
            was_open = sw.GetOpenDocumentByName(str(params.drawing_path)) is not None
        except Exception:
            was_open = False

        drawing_model = None
        try:
            drawing_model = open_document(sw, params.drawing_path, read_only=True, silent=True, raise_on_error=True)

            structure = drawing_inspect_structure(drawing_model)

            previews = drawing_save_review_previews(

                drawing_model,

                output_dir / "previews",

                basename=params.basename,

                views=("front", "top", "right"),

            )

            preview_evidence = [drawing_inspect_bmp_preview(path) for path in previews]

            review = drawing_review_artifacts(

                params.spec_path,

                structure=structure,

                pdf_path=params.pdf_path,

                preview_evidence=preview_evidence,

            )

            payload = {"status": review.get("status"), "drawingPath": str(Path(params.drawing_path).resolve()), "structure": structure, "previews": preview_evidence, "review": review, "manual_review_required": bool(review.get("manual_review_required", True))}

            report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

            payload["reportPath"] = str(report_path)

            return payload
        finally:
            if drawing_model is not None and not was_open:
                try:
                    register_owned_document(drawing_model)
                    close_document(sw, drawing_model, force_discard=True)
                except Exception as exc:
                    print(f"[warning] solidworks_review_drawing cleanup error: {exc}")



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_inspect_drawing",

    title="Inspect SolidWorks Drawing Structure",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_inspect_drawing(params: SolidWorksInspectDrawingInput) -> str:

    """只读读取工程图页、视图、尺寸、注释和表格结构，并生成预览证据。"""



    def op():

        from scripts.sw_connect import close_document, register_owned_document, validate_path_against_allowed_roots

        if not validate_path_against_allowed_roots(str(params.drawing_path)):

            raise PermissionError(f"Access denied: drawing_path '{params.drawing_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

        output_dir = _safe_mcp_path(params.output_dir)

        if not validate_path_against_allowed_roots(str(output_dir)):

            raise PermissionError(f"Access denied: output_dir '{output_dir}' is outside allowed roots (DSH_ALLOWED_ROOTS)")


        report_path = _drawing_report_path(output_dir, params.basename)

        sw, _active = _backend_connect(wait_seconds=1, visible=True)

        was_open = False
        try:
            was_open = sw.GetOpenDocumentByName(str(params.drawing_path)) is not None
        except Exception:
            was_open = False

        drawing_model = None
        try:
            drawing_model = open_document(sw, params.drawing_path, read_only=True, silent=True, raise_on_error=True)

            structure = drawing_inspect_structure(drawing_model, paper_size_hint=params.paper_size_hint)

            previews = drawing_save_review_previews(

                drawing_model,

                output_dir / "previews",

                basename=params.basename,

                views=("front", "top", "right"),

            )

            payload = {"status": structure.get("status"), "drawingPath": str(Path(params.drawing_path).resolve()), "structure": structure, "previews": [drawing_inspect_bmp_preview(path) for path in previews], "manual_review_required": True}

            report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

            payload["reportPath"] = str(report_path)

            return payload
        finally:
            if drawing_model is not None and not was_open:
                try:
                    register_owned_document(drawing_model)
                    close_document(sw, drawing_model, force_discard=True)
                except Exception as exc:
                    print(f"[warning] solidworks_inspect_drawing cleanup error: {exc}")



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_create_hole_feature",

    title="Create SolidWorks Hole or Semicircular Slot",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_create_hole_feature(params: SolidWorksHoleFeatureInput) -> str:

    """Create a constrained blind/through/compound hole or semicircular slot on the active part."""



    def op():

        _sw, model = _active_part_required()

        center = (mm(params.center_x_mm), mm(params.center_y_mm))

        common = {"plane_name": params.plane_name, "name": params.feature_name}

        if params.feature_kind == HoleFeatureKind.BLIND:

            if params.depth_mm is None:

                raise ValueError("depth_mm is required for a blind hole")

            evidence = create_blind_hole(model, center, mm(params.diameter_mm), mm(params.depth_mm), **common)

        elif params.feature_kind == HoleFeatureKind.THROUGH:

            evidence = create_through_hole(model, center, mm(params.diameter_mm), **common)

        elif params.feature_kind == HoleFeatureKind.COUNTERBORE:

            if params.secondary_diameter_mm is None or params.secondary_depth_mm is None:

                raise ValueError("secondary_diameter_mm and secondary_depth_mm are required for a counterbore")

            evidence = create_counterbore_hole(

                model,

                center,

                mm(params.diameter_mm),

                mm(params.secondary_diameter_mm),

                mm(params.secondary_depth_mm),

                **common,

            )

        elif params.feature_kind == HoleFeatureKind.COUNTERSINK:

            if params.secondary_diameter_mm is None:

                raise ValueError("secondary_diameter_mm is required for a countersink")

            evidence = create_countersink_hole(

                model,

                center,

                mm(params.diameter_mm),

                mm(params.secondary_diameter_mm),

                included_angle_deg=params.included_angle_deg,

                **common,

            )

        else:

            if params.slot_end_x_mm is None or params.slot_end_y_mm is None:

                raise ValueError("slot_end_x_mm and slot_end_y_mm are required for a semicircular slot")

            evidence = create_semicircular_slot(

                model,

                center,

                (mm(params.slot_end_x_mm), mm(params.slot_end_y_mm)),

                width=mm(params.diameter_mm),

                depth=mm(params.depth_mm) if params.depth_mm is not None else 0.0,

                **common,

            )

        get_com_member(model, "ForceRebuild3", False)

        return {"status": "ok", "feature_evidence": evidence, "document": _model_summary(model)}



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_inspect_hole_features",

    title="Inspect SolidWorks Hole Geometry",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_inspect_hole_features(params: SolidWorksHoleInspectionInput = SolidWorksHoleInspectionInput()) -> str:

    """Read B-Rep holes, compound segments, slot arcs, and optional hole-position acceptance."""



    def op():

        _sw, model = _active_part_required()

        measurements = collect_geometry_measurements(model)

        expected = [item.model_dump() for item in params.expected_holes]

        position_checks = None

        if expected:

            position_checks = validate_hole_positions(

                measurements,

                expected,

                position_tolerance_mm=params.position_tolerance_mm,

                diameter_tolerance_mm=params.diameter_tolerance_mm,

            )

        return {

            "status": "ok" if position_checks is None or position_checks["status"] == "pass" else "failed",

            "measurements": measurements,

            "position_checks": position_checks,

            "document": _model_summary(model),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_add_rotary_motor",

    title="Add Motion Study Rotary Motor",

    annotations={

        "readOnlyHint": False,

        "destructiveHint": False,

        "idempotentHint": False,

        "openWorldHint": False,

    },

)

def solidworks_add_rotary_motor(params: SolidWorksRotaryMotorInput) -> str:

    """Create a Motion Study on the active assembly and add a constant-speed rotary motor by cylinder faces."""



    def op():

        _sw, asm = _active_model_required()

        if int(get_com_member(asm, "GetType")) != 2:

            raise RuntimeError("Active document must be an assembly (.SLDASM) to add a Motion Study motor.")

        shaft_comp = find_component_by_name(asm, params.shaft_component_keyword)

        rotor_comp = find_component_by_name(asm, params.rotor_component_keyword)

        study = create_motion_study(

            asm,

            name=params.study_name,

            duration=params.duration_seconds,

        )

        feature = add_constant_speed_rotary_motor_by_cylinders(

            study,

            shaft_component=shaft_comp,

            rotor_component=rotor_comp,

            shaft_radius=(mm(params.shaft_radius_min_mm), mm(params.shaft_radius_max_mm) if params.shaft_radius_max_mm is not None else None),

            rotor_radius=(mm(params.rotor_radius_min_mm), mm(params.rotor_radius_max_mm) if params.rotor_radius_max_mm is not None else None),

            rpm=params.rpm,

            name=params.motor_name,

        )

        calculated = None

        if params.calculate:

            calculated = calculate_and_play(study, play=params.play)

        return {

            "status": "ok",

            "study_name": params.study_name,

            "motor_name": params.motor_name,

            "motor_feature_created": feature is not None,

            "calculated": calculated,

            "rpm": params.rpm,

            "shaft_component": get_com_member(shaft_comp, "Name2"),

            "rotor_component": get_com_member(rotor_comp, "Name2"),

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_inspect_motion_studies",

    title="Inspect Motion Studies",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_inspect_motion_studies(params: SolidWorksMotionAuditInput = SolidWorksMotionAuditInput()) -> str:

    """Inspect Motion Study definitions, motor/force counts, and whether results are stale."""



    def op():

        _sw, asm = _active_assembly_required()

        return {

            "status": "ok",

            "motion": collect_motion_study_summary(asm),

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





@mcp.tool(

    name="solidworks_validate_motion_study",

    title="Validate Motion Study Delivery Evidence",

    annotations={

        "readOnlyHint": True,

        "destructiveHint": False,

        "idempotentHint": True,

        "openWorldHint": False,

    },

)

def solidworks_validate_motion_study(params: SolidWorksMotionValidationInput = SolidWorksMotionValidationInput()) -> str:

    """Enforce Motion Study type, duration, motor count, result presence, and freshness requirements."""



    def op():

        _sw, asm = _active_assembly_required()

        audit = validate_motion_studies(

            asm,

            study_name=params.study_name,

            expected_study_type=params.expected_study_type,

            minimum_duration_seconds=params.minimum_duration_seconds,

            minimum_motor_count=params.minimum_motor_count,

            require_results=params.require_results,

        )

        return {

            "status": audit["validation"]["status"],

            "motion": audit,

            "document": _model_summary(asm),

        }



    return _run_locked(op, params.response_format)





class ArtifactReadInput(BaseInput):

    """@brief 使用交付 ID 取回图片或有界文件块，禁止传任意本地路径。"""

    artifact_id: str = Field(..., pattern=r"^mcp-[0-9a-f]{32}-[0-9]{1,5}$")

    offset: int = Field(default=0, ge=0)

    max_bytes: int = Field(default=1024 * 1024, ge=1, le=MAX_INLINE)

    as_preview: bool = Field(default=True)

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")





@mcp.tool(name="cadstudio_read_artifact", title="Read Verified CAD Artifact",

    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})

def cadstudio_read_artifact(params: ArtifactReadInput):

    """Return an in-protocol PNG preview or a hashed file chunk for an issued artifact ID."""

    try:

        path, data, metadata = _artifact_access().read(params.artifact_id, params.offset, params.max_bytes)

        if params.as_preview and params.offset == 0 and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}:

            path, data, metadata = _artifact_access().read(params.artifact_id, 0, MAX_INLINE)

            if metadata["next_offset"] is not None:

                raise ValueError("预览图片超过内联大小上限")

            import io

            try:
                from PIL import Image as PillowImage
            except ImportError as exc:
                raise RuntimeError(
                    "当前 Python 运行环境未安装 Pillow (PIL)，无法生成内联 PNG 预览；请传入 as_preview=false 读取 base64 原始块。"
                ) from exc

            Image = _McpImage

            with PillowImage.open(io.BytesIO(data)) as source:

                if source.width * source.height > 20_000_000:

                    raise ValueError("预览像素数超过上限")

                converted = io.BytesIO()

                source.convert("RGB").save(converted, format="PNG")

            encoded = converted.getvalue()

            if len(encoded) > MAX_INLINE:

                raise ValueError("转换后的 PNG 超过内联大小上限，请取回原始文件块")

            return Image(data=encoded, format="png")

        return _result({"status": "ok", **metadata, "encoding": "base64",

            "data": base64.b64encode(data).decode("ascii")}, params.response_format)

    except Exception as error:

        return _tool_error(error, params.response_format)





@mcp.resource("cad-artifact://delivery/{artifact_id}", mime_type="application/octet-stream")

def read_artifact_resource(artifact_id: str) -> bytes:

    """@brief 原始交付文件资源；超大文件通过有界块工具读取。"""

    _, data, metadata = _artifact_access().read(artifact_id)

    if metadata["next_offset"] is not None:

        raise ValueError("文件超过内联资源大小，请使用 cadstudio_read_artifact 分块读取")

    return data





from scripts.sw_native_wire import register_tools as _register_native_wire_tools

# @brief 连接函数由持锁入口延迟加载，注册时不能提前解析尚未存在的全局名称。

_register_native_wire_tools(

    mcp, lambda **kwargs: _backend_connect(**kwargs), _run_locked, ResponseFormat,

)





def _install_stdio_protocol_guard() -> None:
    """Install JSON-RPC framing guard over stdio (fixes BUG-0012, BUG-0013, BUG-0024, v0.8.2 stdout_lock + host.updateAllowedRoots)."""
    import hashlib
    import hmac
    import re
    from contextlib import asynccontextmanager
    from io import TextIOWrapper
    import anyio
    import anyio.lowlevel
    import mcp.types as _mcp_types
    from mcp.shared.message import SessionMessage
    import mcp.server.stdio as _stdio_mod
    try:
        from scripts import path_security as _ps_mod
    except ImportError:
        import path_security as _ps_mod
    _fmcp_srv = _fmcp_srv_mod

    _SUPPORTED_PROTOCOLS = {"2025-06-18", "2025-03-26", "2024-11-05"}
    _ID_RE = re.compile(r'"id"\s*:\s*(\d+|"[^"]*"|null)')
    # 启动时将控制通道防伪令牌移出 os.environ 存入私有闭包，避免被工具读出泄露
    _initial_control_nonce = os.environ.pop("DSH_CONTROL_NONCE", None)

    def _extract_id(raw_line: str):
        m = _ID_RE.search(raw_line)
        if not m:
            return None
        try:
            return json.loads(m.group(1))
        except Exception:
            return None

    @asynccontextmanager
    async def _guarded_stdio_server(stdin=None, stdout=None):
        if not stdin:
            stdin = anyio.wrap_file(TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace"))
        if not stdout:
            stdout = anyio.wrap_file(
                TextIOWrapper(_MCP_STDOUT.buffer, encoding="utf-8"),
                limiter=anyio.CapacityLimiter(1),
            )

        # 单写者锁：所有 stdout_writer、_send_raw_error 与 host.updateAllowedRoots 响应必须持锁原子 write+flush
        stdout_lock = anyio.Lock()
        env_nonce = os.environ.pop("DSH_CONTROL_NONCE", None)
        active_nonce = env_nonce if (isinstance(env_nonce, str) and env_nonce) else _initial_control_nonce

        read_stream_writer, read_stream = anyio.create_memory_object_stream(0)
        write_stream, write_stream_reader = anyio.create_memory_object_stream(0)
        initialized_state = {"done": False}

        async def _write_stdout_line(line: str) -> None:
            async with stdout_lock:
                await stdout.write(line + "\n")
                await stdout.flush()

        async def _send_raw_error(req_id, code: int, msg: str):
            err_payload = {
                "jsonrpc": "2.0",
                "id": req_id if req_id is not None else 0,
                "error": {"code": code, "message": msg},
            }
            await _write_stdout_line(json.dumps(err_payload))

        async def _send_raw_result(req_id, result_obj: dict):
            ok_payload = {
                "jsonrpc": "2.0",
                "id": req_id if req_id is not None else 0,
                "result": result_obj,
            }
            await _write_stdout_line(json.dumps(ok_payload))

        async def _handle_update_allowed_roots(req_id, params: Any) -> None:
            if not isinstance(params, dict):
                await _send_raw_error(req_id, -32602, "Invalid params: expected object")
                return
            provided_nonce = params.get("nonce")
            if (
                not active_nonce
                or not isinstance(provided_nonce, str)
                or not hmac.compare_digest(provided_nonce, active_nonce)
            ):
                await _send_raw_error(req_id, -32003, "Forbidden: invalid control nonce")
                return
            raw_roots = params.get("roots")
            raw_default_cwd = params.get("default_cwd", "")
            try:
                updated = _ps_mod.set_runtime_allowed_roots(raw_roots, raw_default_cwd or "")
            except Exception as exc:
                await _send_raw_error(req_id, -32602, f"Invalid params: {exc}")
                return
            sig_payload = json.dumps(
                {"roots": updated["roots"], "default_cwd": updated["default_cwd"]},
                sort_keys=True,
                ensure_ascii=False,
            )
            signature = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()[:16]
            await _send_raw_result(
                req_id,
                {
                    "ok": True,
                    "roots_count": len(updated["roots"]),
                    "default_cwd": updated["default_cwd"],
                    "signature": signature,
                },
            )

        async def stdin_reader():
            try:
                async with read_stream_writer:
                    async for line in stdin:
                        stripped = line.strip()
                        if not stripped:
                            continue
                        # BUG-0024: Reject NUL bytes in JSON-RPC frame immediately
                        if "\x00" in line:
                            await _send_raw_error(
                                _extract_id(line),
                                -32600,
                                "Invalid Request: NUL byte control character is not permitted",
                            )
                            continue
                        # BUG-0024: Reject JSON-RPC batch arrays immediately
                        if stripped.startswith("["):
                            req_id = None
                            try:
                                parsed_arr = json.loads(stripped)
                                if isinstance(parsed_arr, list) and parsed_arr and isinstance(parsed_arr[0], dict):
                                    req_id = parsed_arr[0].get("id")
                            except Exception:
                                req_id = _extract_id(stripped)
                            await _send_raw_error(
                                req_id,
                                -32600,
                                "Invalid Request: JSON-RPC batch requests are not supported",
                            )
                            continue
                        try:
                            raw_obj = json.loads(stripped)
                        except Exception as exc:
                            await read_stream_writer.send(exc)
                            continue

                        if isinstance(raw_obj, dict):
                            req_id = raw_obj.get("id")
                            method = raw_obj.get("method")
                            if isinstance(method, str) and "\x00" in method:
                                if req_id is not None:
                                    await _send_raw_error(req_id, -32601, "Method not found (invalid NUL byte)")
                                continue
                            # 宿主专属热更新控制帧（仅限 stdio，受 DSH_CONTROL_NONCE 鉴权，永不暴露给 FastMCP）
                            if method == "host.updateAllowedRoots":
                                if req_id is not None:
                                    await _handle_update_allowed_roots(req_id, raw_obj.get("params"))
                                continue
                            if not initialized_state["done"]:
                                if method == "initialize":
                                    params = raw_obj.get("params")
                                    if isinstance(params, dict) and isinstance(params.get("protocolVersion"), str):
                                        initialized_state["done"] = True
                                elif isinstance(method, str) and method != "ping" and not method.startswith("notifications/"):
                                    # BUG-0012: Return standard -32002 Server not initialized before handshake
                                    if req_id is not None:
                                        await _send_raw_error(req_id, -32002, "Server not initialized")
                                    continue
                            else:
                                if method == "initialize":
                                    params = raw_obj.get("params")
                                    proto = params.get("protocolVersion") if isinstance(params, dict) else None
                                    if not isinstance(proto, str) or proto not in _SUPPORTED_PROTOCOLS:
                                        if req_id is not None:
                                            await _send_raw_error(
                                                req_id,
                                                -32602,
                                                f"Unsupported protocolVersion: {proto}",
                                            )
                                        continue

                        try:
                            if hasattr(_mcp_types.JSONRPCMessage, "model_validate_json"):
                                message = _mcp_types.JSONRPCMessage.model_validate_json(line)
                            else:
                                message = _mcp_types.jsonrpc_message_adapter.validate_json(line)
                        except Exception as exc:
                            await read_stream_writer.send(exc)
                            continue
                        await read_stream_writer.send(SessionMessage(message))
            except anyio.ClosedResourceError:
                await anyio.lowlevel.checkpoint()

        async def stdout_writer():
            try:
                async with write_stream_reader:
                    async for session_message in write_stream_reader:
                        json_str = session_message.message.model_dump_json(by_alias=True, exclude_none=True)
                        await _write_stdout_line(json_str)
            except anyio.ClosedResourceError:
                await anyio.lowlevel.checkpoint()

        async with anyio.create_task_group() as tg:
            tg.start_soon(stdin_reader)
            tg.start_soon(stdout_writer)
            yield read_stream, write_stream

    _stdio_mod.stdio_server = _guarded_stdio_server
    _fmcp_srv.stdio_server = _guarded_stdio_server


def main() -> None:

    """Run the SolidWorks MCP server.



    ``stdio`` stays the default so existing MCP host configurations keep working

    unchanged. ``--transport streamable-http`` serves the same tool surface over

    HTTP for remote clients.

    """

    parser = argparse.ArgumentParser(description="SolidWorks MCP server")

    parser.add_argument(

        "--transport",

        choices=("stdio", "streamable-http"),

        default="stdio",

        help="MCP transport to serve (default: stdio)",

    )

    parser.add_argument(

        "--host",

        default=os.environ.get("SW_MCP_HOST", "127.0.0.1"),

        help="Bind address for streamable-http (default: 127.0.0.1)",

    )

    parser.add_argument(

        "--port",

        type=int,

        default=None,

        help="Bind port for streamable-http (default: 8000)",

    )

    parser.add_argument("--allow-host", action="append", default=[], help="允许的远端 Host，例如 cad.example:*，可重复")

    parser.add_argument("--allow-origin", action="append", default=[], help="允许的浏览器 Origin，可重复")

    parser.add_argument("--output-root", default=os.environ.get("SW_MCP_OUTPUT_ROOT"), help="允许客户端取回的产物目录")

    args = parser.parse_args()



    if sys.stdout is not _MCP_STDOUT:

        sys.stdout = _MCP_STDOUT

    if args.output_root:

        os.environ["SW_MCP_OUTPUT_ROOT"] = args.output_root



    if args.transport == "stdio":
        _install_stdio_protocol_guard()
        mcp.run(transport="stdio")
        return

    try:

        args.port = args.port if args.port is not None else int(os.environ.get("SW_MCP_PORT", "8000"))

    except ValueError:

        parser.error("SW_MCP_PORT 必须是整数")

    if not 1 <= args.port <= 65535:

        parser.error("port 必须在 1..65535")

    token = os.environ.get("SW_MCP_TOKEN")

    if args.host not in {"127.0.0.1", "localhost", "::1"} and (not token or not args.allow_host):

        parser.error("远端监听需设置 SW_MCP_TOKEN 并显式指定 --allow-host")



    # streamable-http is served by uvicorn, which FastMCP imports lazily.

    if importlib.util.find_spec("uvicorn") is None:

        raise SystemExit(

            "streamable-http transport requires uvicorn: "

            "python -m pip install uvicorn"

        )

    # FastMCP reads the bind address from its settings, so set them before run().
    if not hasattr(mcp, "settings"):
        raise SystemExit(
            "streamable-http transport requires FastMCP (mcp<2) with mcp.settings; "
            "current mcp 2.x MCPServer does not expose mcp.settings."
        )

    mcp.settings.host = args.host

    mcp.settings.port = args.port

    from mcp.server.transport_security import TransportSecuritySettings

    from http_transport import TokenAuthMiddleware

    import uvicorn

    mcp.settings.transport_security = TransportSecuritySettings(

        enable_dns_rebinding_protection=True,

        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *args.allow_host],

        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", *args.allow_origin],

    )

    uvicorn.run(TokenAuthMiddleware(mcp.streamable_http_app(), token), host=args.host, port=args.port)





class _Stage5RequirementsInput(BaseModel):
    requirements: Dict[str, Any] = Field(default_factory=dict, description="Part design requirements object.")
    response_format: str = Field(default="json")


class _Stage5FeatureGraphInput(BaseModel):
    feature_graph: Dict[str, Any] = Field(default_factory=dict, description="Feature graph or node list to optimize.")
    response_format: str = Field(default="json")


class _Stage5QualityInput(BaseModel):
    geometry_metrics: Dict[str, Any] = Field(default_factory=dict, description="Measured geometry and feature metrics.")
    response_format: str = Field(default="json")


@mcp.tool(
    name="solidworks_plan_multi_schemes",
    title="Plan Multi-Scheme CAD Strategies",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_plan_multi_schemes_tool(params: _Stage5RequirementsInput) -> str:
    """Compare and rank candidate parametric CAD modeling schemes offline."""
    from stage5_workflow import plan_multi_schemes

    return _run_locked(lambda: plan_multi_schemes(params.requirements), params.response_format, use_lock=False)


@mcp.tool(
    name="solidworks_optimize_feature_tree",
    title="Optimize Feature Tree Topology",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_optimize_feature_tree_tool(params: _Stage5FeatureGraphInput) -> str:
    """Reorder and optimize a feature tree so dress-up features follow base geometry."""
    from stage5_workflow import optimize_feature_tree

    return _run_locked(lambda: optimize_feature_tree(params.feature_graph), params.response_format, use_lock=False)


@mcp.tool(
    name="solidworks_inspect_cad_quality",
    title="Inspect 4D CAD Quality Metrics",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_inspect_cad_quality_tool(params: _Stage5QualityInput) -> str:
    """Evaluate volume accuracy, rebuild status, and quality metrics offline."""
    from stage5_workflow import inspect_cad_quality

    return _run_locked(lambda: inspect_cad_quality(params.geometry_metrics), params.response_format, use_lock=False)


class _ExtrudeCutInput(BaseModel):
    sketch_name: str = Field(description="Closed sketch name to cut.")
    depth_mm: float = Field(default=10.0, gt=0)
    through_all: bool = Field(default=False)
    response_format: str = Field(default="json")


class _RibInput(BaseModel):
    sketch_name: str = Field(description="Open rib profile sketch name.")
    thickness_mm: float = Field(default=5.0, gt=0)
    extrude_dir: int = Field(default=0)
    flip_material: bool = Field(default=False)
    response_format: str = Field(default="json")


class _HoleWizardInput(BaseModel):
    hole_type: str = Field(default="counterbore")
    size: str = Field(default="M6")
    depth_mm: float = Field(default=20.0, gt=0)
    x_mm: float = Field(default=0.0)
    y_mm: float = Field(default=0.0)
    z_mm: float = Field(default=0.0)
    counterbore_dia_mm: float = Field(default=11.0, gt=0)
    counterbore_depth_mm: float = Field(default=6.0, gt=0)
    hole_dia_mm: float = Field(default=6.6, gt=0)
    response_format: str = Field(default="json")


class _SweepInput(BaseModel):
    profile_sketch_name: str
    path_sketch_name: str
    response_format: str = Field(default="json")


class _LoftInput(BaseModel):
    profile_sketch_names: list[str]
    response_format: str = Field(default="json")


class _SheetMetalBaseFlangeInput(BaseModel):
    sketch_name: str
    thickness_mm: float = Field(default=2.0, gt=0)
    bend_radius_mm: float = Field(default=2.0, gt=0)
    k_factor: float = Field(default=0.5, gt=0, lt=1)
    response_format: str = Field(default="json")


class _SheetMetalEdgeFlangeInput(BaseModel):
    length_mm: float = Field(default=20.0, gt=0)
    angle_deg: float = Field(default=90.0)
    edge_index: int = Field(default=0, ge=0)
    response_format: str = Field(default="json")


class _SheetMetalFlatPatternInput(BaseModel):
    output_dxf_path: str
    response_format: str = Field(default="json")


@mcp.tool(name="solidworks_extrude_cut", title="Extrude Cut", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_extrude_cut_tool(params: _ExtrudeCutInput) -> str:
    """Create a native extrude cut feature via FeatureCut4."""
    from sw_manufacturing import extrude_cut_native
    def op():
        _sw, model = _active_model_required()
        feat = extrude_cut_native(model, params.sketch_name, params.depth_mm / 1000.0, through_all=params.through_all)
        return {"status": "ok" if feat is not None else "error", "feature_created": feat is not None, "feature_name": getattr(feat, "Name", None) if feat else None}
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_rib", title="Create Rib Feature", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_rib_tool(params: _RibInput) -> str:
    """Create a native structural rib feature via InsertRib."""
    from sw_manufacturing import create_rib_native
    def op():
        _sw, model = _active_model_required()
        feat = create_rib_native(model, params.sketch_name, params.thickness_mm / 1000.0, params.extrude_dir, params.flip_material)
        return {"status": "ok" if feat is not None else "error", "feature_created": feat is not None, "feature_name": getattr(feat, "Name", None) if feat else None}
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_hole_wizard", title="Hole Wizard Feature", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_hole_wizard_tool(params: _HoleWizardInput) -> str:
    """Create a standard Hole Wizard feature via HoleWizard5."""
    from sw_manufacturing import create_hole_wizard_native
    def op():
        _sw, model = _active_model_required()
        feat = create_hole_wizard_native(
            model, hole_type=params.hole_type, size=params.size, depth_m=params.depth_mm / 1000.0,
            x_m=params.x_mm / 1000.0, y_m=params.y_mm / 1000.0, z_m=params.z_mm / 1000.0,
            counterbore_dia_m=params.counterbore_dia_mm / 1000.0,
            counterbore_depth_m=params.counterbore_depth_mm / 1000.0,
            hole_dia_m=params.hole_dia_mm / 1000.0,
        )
        return {"status": "ok" if feat is not None else "error", "feature_created": feat is not None, "feature_name": getattr(feat, "Name", None) if feat else None}
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_sweep", title="Sweep Boss Feature", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_sweep_tool(params: _SweepInput) -> str:
    """Create a swept boss feature via InsertProtrusionSwept4."""
    from sw_manufacturing import create_sweep_native
    def op():
        _sw, model = _active_model_required()
        feat = create_sweep_native(model, params.profile_sketch_name, params.path_sketch_name)
        return {"status": "ok" if feat is not None else "error", "feature_created": feat is not None, "feature_name": getattr(feat, "Name", None) if feat else None}
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_loft", title="Loft Boss Feature", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_loft_tool(params: _LoftInput) -> str:
    """Create a lofted boss feature via InsertProtrusionBlend."""
    from sw_manufacturing import create_loft_native
    def op():
        _sw, model = _active_model_required()
        feat = create_loft_native(model, params.profile_sketch_names)
        return {"status": "ok" if feat is not None else "error", "feature_created": feat is not None, "feature_name": getattr(feat, "Name", None) if feat else None}
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_sheet_metal_base_flange", title="Sheet Metal Base Flange", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_sheet_metal_base_flange_tool(params: _SheetMetalBaseFlangeInput) -> str:
    """Create a sheet metal base flange via InsertSheetMetalBaseFlange2."""
    from sw_manufacturing import sheet_metal_base_flange
    def op():
        _sw, model = _active_model_required()
        feat = sheet_metal_base_flange(model, params.sketch_name, params.thickness_mm / 1000.0, params.bend_radius_mm / 1000.0, params.k_factor)
        return {"status": "ok" if feat is not None else "error", "feature_created": feat is not None, "feature_name": getattr(feat, "Name", None) if feat else None}
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_sheet_metal_edge_flange", title="Sheet Metal Edge Flange", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_sheet_metal_edge_flange_tool(params: _SheetMetalEdgeFlangeInput) -> str:
    """Create a sheet metal edge flange via InsertSheetMetalEdgeFlange2."""
    from sw_manufacturing import sheet_metal_edge_flange
    def op():
        _sw, model = _active_model_required()
        feat = sheet_metal_edge_flange(model, params.length_mm / 1000.0, params.angle_deg, params.edge_index)
        return {"status": "ok" if feat is not None else "error", "feature_created": feat is not None, "feature_name": getattr(feat, "Name", None) if feat else None}
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_sheet_metal_flat_pattern", title="Export Sheet Metal Flat Pattern DXF", annotations={"readOnlyHint": False, "destructiveHint": True})
def solidworks_sheet_metal_flat_pattern_tool(params: _SheetMetalFlatPatternInput) -> str:
    """Flatten sheet metal and export 2D DXF within allowed roots."""
    from sw_manufacturing import sheet_metal_flat_pattern_dxf
    def op():
        _sw, model = _active_model_required()
        return sheet_metal_flat_pattern_dxf(model, params.output_dxf_path)
    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_extract_brep_graph", title="Extract B-Rep Topology Graph", annotations={"readOnlyHint": True, "destructiveHint": False})
def solidworks_extract_brep_graph_tool(
    body_index: Optional[int] = None,
    response_format: str = "json",
    max_inline_bytes: Annotated[int, Field(default=16384, ge=0, le=1048576, description="Soft inline JSON byte budget (0 disables trimming).")] = 16384,
) -> str:
    """Extract face-edge B-Rep adjacency topology graph from active SolidWorks part."""
    from sw_brep import extract_brep_graph
    def op():
        if int(max_inline_bytes) < 0:
            raise ValueError("max_inline_bytes must be >= 0")
        _sw, model = _active_model_required()
        raw = extract_brep_graph(model, body_index=body_index)
        if isinstance(raw, dict):
            raw["document"] = _read_doc_identity(model)
        return _trim_brep_graph_payload(raw, int(max_inline_bytes))
    return _run_locked(op, response_format)


@mcp.tool(name="solidworks_select_by_semantics", title="Select Face or Edge by Semantics", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_select_by_semantics_tool(params: _SelectBySemanticsInput) -> str:
    """Select faces or edges in the active SolidWorks part using geometric semantics."""
    from sw_brep import select_edge_by_semantics, select_face_by_semantics

    def op():
        _sw, model = _active_model_required()
        if params.target == "edge":
            return select_edge_by_semantics(
                model,
                normal_dir=params.normal_dir,
                surface_type=params.surface_type,
                axis=params.axis,
                min_length_mm=params.min_length_mm,
                max_length_mm=params.max_length_mm,
                circular=params.circular,
                diameter_mm=params.diameter_mm,
                convex_only=params.convex_only,
                concave_only=params.concave_only,
                body_index=params.body_index,
                max_edges=params.max_edges,
                clear_first=params.clear_first,
                mark=params.mark,
            )
        meta = select_face_by_semantics(
            model,
            normal_dir=params.normal_dir,
            surface_type=params.surface_type,
            min_area_mm2=params.min_area_mm2,
            clear_first=params.clear_first,
        )
        if meta is None:
            return {"status": "not_found", "selected_count": 0, "selected": None}
        return {"status": "ok", "selected_count": 1, "selected": meta}

    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_recognize_step_features", title="Recognize STEP Geometric Features", annotations={"readOnlyHint": True, "destructiveHint": False})
def solidworks_recognize_step_features_tool(params: _RecognizeStepFeaturesInput) -> str:
    """Recognize planar/cylindrical faces and hole/boss candidates on imported STEP/neutral bodies."""
    from sw_brep import recognize_step_features

    def op():
        _sw, model = _active_model_required()
        return recognize_step_features(model)

    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_apply_equations", title="Apply Symbolic Equations", annotations={"readOnlyHint": False, "destructiveHint": False})
def solidworks_apply_equations_tool(params: _ApplyEquationsInput) -> str:
    """Write or update global variables/equations in SolidWorks EquationMgr and rebuild."""
    from sw_symbolic_dfm import apply_equations_to_model

    def op():
        _sw, model = _active_model_required()
        return apply_equations_to_model(model, params.equations)

    return _run_locked(op, params.response_format)


@mcp.tool(name="solidworks_list_industrial_templates", title="List Industrial Templates", annotations={"readOnlyHint": True, "destructiveHint": False})
def solidworks_list_industrial_templates_tool(params: _ListIndustrialTemplatesInput) -> str:
    """List built-in industrial part templates or build a runnable FeatureGraphIR dict for a template."""
    from scripts.sw_symbolic_dfm import build_template_feature_graph, load_industrial_templates

    def op():
        if params.template_id:
            return {
                "status": "ok",
                "template_id": params.template_id,
                "graph": build_template_feature_graph(params.template_id, overrides=params.overrides),
            }
        tpls = load_industrial_templates()
        return {"status": "ok", "count": len(tpls), "templates": tpls}

    return _run_locked(op, params.response_format, load_automation=False, use_lock=False)


@mcp.tool(
    name="solidworks_get_window_context",
    title="Get SolidWorks Window & CUA Context (Lock-Free, Zero-COM)",
    annotations={"readOnlyHint": True, "destructiveHint": False},
)
def solidworks_get_window_context_tool(target_pid: Optional[int] = None, response_format: str = "json") -> str:
    """Inspect SolidWorks Win32 window geometry, visible #32770 modal dialogs, and UIPI elevation state without COM or locks."""
    try:
        from scripts.sw_process import get_solidworks_window_context
    except ImportError:
        from sw_process import get_solidworks_window_context

    def op():
        return get_solidworks_window_context(target_pid=target_pid)

    return _run_locked(op, response_format, load_automation=False, use_lock=False)


if __name__ == "__main__":

    main()


"""统一零副作用 CLI 入口：python -m oracle.cli <command> --input <json_path_or_->。

支持子命令：
- mesh-check
- assembly-pair
- som-render
- pdf-audit
- pdf-solve-layout

输出规范：严格单行 JSON 至 stdout；异常时输出结构化错误 JSON 并返回非零退出码。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

sys.dont_write_bytecode = True

from .mesh_oracle import check_assembly_pair, evaluate_geometry_oracle
from .pdf_layout_oracle import audit_drawing_pdf, solve_annotation_layout
from .som_overlay import render_som_collage


def _emit_json(payload: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _load_input_json(input_arg: str) -> dict[str, Any]:
    if input_arg == "-":
        raw = sys.stdin.read()
    else:
        p = Path(input_arg)
        if not p.is_file():
            raise FileNotFoundError(f"Input JSON file not found: {p}")
        raw = p.read_text(encoding="utf-8")
    if not raw.strip():
        raise ValueError("Input JSON payload is empty")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Input JSON root must be an object")
    return data


def _handle_mesh_check(payload: Mapping[str, Any]) -> dict[str, Any]:
    mesh_src = payload.get("mesh")
    if mesh_src is None:
        if "vertices_mm" in payload or "bodies" in payload or "stl_path" in payload:
            mesh_src = payload
        else:
            raise ValueError("mesh-check requires 'mesh' (or top-level 'vertices_mm'/'bodies'/'stl_path')")
    expected_spec = payload.get("expected_spec")
    body_index = payload.get("body_index")
    wall_samples = int(payload.get("wall_samples", 256))
    seed = int(payload.get("seed", 42))
    res = evaluate_geometry_oracle(
        mesh_src,
        expected_spec=expected_spec,
        body_index=body_index,
        wall_samples=wall_samples,
        seed=seed,
    )
    return {"ok": True, "command": "mesh-check", "result": res}


def _handle_assembly_pair(payload: Mapping[str, Any]) -> dict[str, Any]:
    if "mesh_a" not in payload or "mesh_b" not in payload:
        raise ValueError("assembly-pair requires 'mesh_a' and 'mesh_b'")
    res = check_assembly_pair(
        payload["mesh_a"],
        payload["mesh_b"],
        margin_mm=float(payload.get("margin_mm", 5.0)),
        samples_per_mesh=int(payload.get("samples_per_mesh", 3000)),
        overlap_volume_grid_n=int(payload.get("overlap_volume_grid_n", 12)),
        grid_res=int(payload.get("grid_res", 64)),
        seed=int(payload.get("seed", 42)),
    )
    return {"ok": True, "command": "assembly-pair", "result": res}


def _handle_som_render(payload: Mapping[str, Any]) -> dict[str, Any]:
    views = payload.get("views")
    if not views:
        raise ValueError("som-render requires non-empty 'views'")
    res = render_som_collage(
        views,
        faces=payload.get("faces"),
        edges=payload.get("edges"),
        grid=payload.get("grid"),
        max_bytes=int(payload.get("max_bytes", 262144)),
        backface_dot_threshold=float(payload.get("backface_dot_threshold", 0.05)),
        output_path=payload.get("output_path"),
        include_base64=bool(payload.get("include_base64", False)),
    )
    return {"ok": True, "command": "som-render", "result": res}


def _handle_pdf_audit(payload: Mapping[str, Any]) -> dict[str, Any]:
    pdf_path = payload.get("pdf_path")
    if not pdf_path:
        raise ValueError("pdf-audit requires 'pdf_path'")
    res = audit_drawing_pdf(
        pdf_path,
        title_block_rect=payload.get("title_block_rect"),
        border_rect=payload.get("border_rect"),
        page_index=int(payload.get("page_index", 0)),
        min_overlap_area_pt2=float(payload.get("min_overlap_area_pt2", 2.0)),
    )
    return {"ok": True, "command": "pdf-audit", "result": res}


def _handle_pdf_solve_layout(payload: Mapping[str, Any]) -> dict[str, Any]:
    for key in ("annotations", "view_obstacles", "sheet_bounds"):
        if key not in payload:
            raise ValueError(f"pdf-solve-layout requires '{key}'")
    res = solve_annotation_layout(
        payload["annotations"],
        payload["view_obstacles"],
        payload["sheet_bounds"],
        margin_pt=float(payload.get("margin_pt", 6.0)),
    )
    return {"ok": True, "command": "pdf-solve-layout", "result": res}


_HANDLERS = {
    "mesh-check": _handle_mesh_check,
    "assembly-pair": _handle_assembly_pair,
    "som-render": _handle_som_render,
    "pdf-audit": _handle_pdf_audit,
    "pdf-solve-layout": _handle_pdf_solve_layout,
}


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise ValueError(message)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _JsonArgumentParser(
        prog="python -m oracle.cli",
        description="Offline geometry oracle, 3D->2D SoM overlay, and PyMuPDF layout solver CLI.",
    )
    parser.add_argument("command", choices=sorted(_HANDLERS.keys()))
    parser.add_argument(
        "--input",
        required=True,
        help="Path to JSON input file, or '-' to read JSON from stdin.",
    )

    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        payload = _load_input_json(args.input)
        handler = _HANDLERS[args.command]
        response = handler(payload)
        _emit_json(response)
        return 0
    except (ValueError, json.JSONDecodeError, FileNotFoundError, IndexError, TypeError) as exc:
        _emit_json(
            {
                "ok": False,
                "error": {
                    "code": "INVALID_INPUT",
                    "type": type(exc).__name__,
                    "message": str(exc),
                },
            }
        )
        return 2
    except Exception as exc:
        _emit_json(
            {
                "ok": False,
                "error": {
                    "code": "ORACLE_EXECUTION_ERROR",
                    "type": type(exc).__name__,
                    "message": str(exc),
                },
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

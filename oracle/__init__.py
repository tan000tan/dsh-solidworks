"""dsh-solidworks 离线几何预言机、3D->2D 投影 SoM 贴标与工程图 PDF 排版求解器包。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from .mesh_oracle import (
    MeshData,
    check_assembly_pair,
    compute_mesh_metrics,
    evaluate_geometry_oracle,
    load_mesh,
)
from .pdf_layout_oracle import (
    audit_drawing_pdf,
    solve_annotation_layout,
)
from .som_overlay import (
    render_som_collage,
)

__all__ = [
    "MeshData",
    "load_mesh",
    "compute_mesh_metrics",
    "check_assembly_pair",
    "evaluate_geometry_oracle",
    "render_som_collage",
    "audit_drawing_pdf",
    "solve_annotation_layout",
]

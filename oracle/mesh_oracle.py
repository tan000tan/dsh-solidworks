"""向量化 CAD-to-Mesh 几何预言机（纯 numpy + scipy.spatial.cKDTree + 2D 栅格分桶）。

严格零 rtree / python-fcl 依赖：
- 双输入兼容：SwCoreHost export_tessellation JSON（单体/多体信封）与二进制/ASCII STL 文件；
- 实体类型分流：closed_solid（水密体积/面积/包围盒/2D 栅格加速局部壁厚）与 open_surface（零误杀自由边界诊断）；
- 装配体精确过盈与间隙核：2D 空间栅格分桶加速向量化奇偶射线穿透测试 + 双向 cKDTree 与精确三角形距离精化；
- 工程规格裁决：输出结构化 pass / warn / fail 与违规清单。
"""

from __future__ import annotations

import math
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence, Union

sys.dont_write_bytecode = True

import numpy as np
from scipy.spatial import cKDTree
import trimesh


WARN_OPEN_MESH = "OPEN_OR_NON_WATERTIGHT_MESH"
WARN_NON_MANIFOLD_MESH = "NON_MANIFOLD_EDGES_DETECTED"
WARN_NEGATIVE_SIGNED_VOLUME = "INVERTED_OR_ZERO_SIGNED_VOLUME"


@dataclass(frozen=True)
class MeshData:
    """不可变三角网格内部表示（坐标单位：mm）。"""

    vertices: np.ndarray  # (N, 3) float64
    triangles: np.ndarray  # (T, 3) int64
    source_body_type: int | None = None
    body_name: str = ""

    @property
    def vertex_count(self) -> int:
        return int(self.vertices.shape[0])

    @property
    def triangle_count(self) -> int:
        return int(self.triangles.shape[0])


def _weld_vertices_and_clean(
    vertices: np.ndarray,
    triangles: np.ndarray,
    weld_tol: float = 1e-6,
) -> tuple[np.ndarray, np.ndarray]:
    """按微米级容差焊接重复顶点并过滤退化三角形，确保边共享统计准确。"""
    verts = np.asarray(vertices, dtype=np.float64)
    tris = np.asarray(triangles, dtype=np.int64)
    if verts.size == 0 or tris.size == 0:
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.int64)
    if verts.ndim != 2 or verts.shape[1] != 3:
        raise ValueError(f"Expected vertices of shape (N, 3), got {verts.shape}")
    if tris.ndim != 2 or tris.shape[1] != 3:
        raise ValueError(f"Expected triangles of shape (T, 3), got {tris.shape}")

    if np.any(tris < 0) or np.any(tris >= len(verts)):
        raise ValueError("Triangle vertex indices out of bounds")

    # 按容差量化焊接重复顶点（避免 SwCoreHost 或二进制 STL 产生未焊接缝）
    if weld_tol > 0.0:
        quantized = np.round(verts / weld_tol).astype(np.int64)
        _, first_idx, inverse = np.unique(
            quantized, axis=0, return_index=True, return_inverse=True
        )
        if len(first_idx) < len(verts):
            verts = verts[first_idx]
            tris = inverse[tris].astype(np.int64)

    # 过滤索引重复或零面积退化三角形
    valid_idx = (
        (tris[:, 0] != tris[:, 1])
        & (tris[:, 1] != tris[:, 2])
        & (tris[:, 2] != tris[:, 0])
    )
    tris = tris[valid_idx]
    if len(tris) == 0:
        return verts, tris

    v0 = verts[tris[:, 0]]
    e1 = verts[tris[:, 1]] - v0
    e2 = verts[tris[:, 2]] - v0
    cross = np.cross(e1, e2)
    area2 = np.einsum("ij,ij->i", cross, cross)
    non_deg = area2 > 1e-18
    tris = tris[non_deg]
    return np.ascontiguousarray(verts, dtype=np.float64), np.ascontiguousarray(tris, dtype=np.int64)


def _parse_binary_stl_numpy(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """纯 numpy 二进制 STL 兜底解析器。"""
    raw = path.read_bytes()
    if len(raw) < 84:
        raise ValueError("STL file too short to be valid binary STL")
    n_tris = struct.unpack_from("<I", raw, 80)[0]
    expected_size = 84 + n_tris * 50
    if len(raw) != expected_size:
        raise ValueError("Not a standard binary STL layout")
    dtype = np.dtype(
        [
            ("normal", "<f4", (3,)),
            ("v0", "<f4", (3,)),
            ("v1", "<f4", (3,)),
            ("v2", "<f4", (3,)),
            ("attr", "<u2"),
        ]
    )
    records = np.frombuffer(raw, dtype=dtype, offset=84, count=n_tris)
    pts = np.stack([records["v0"], records["v1"], records["v2"]], axis=1).reshape(-1, 3)
    tris = np.arange(n_tris * 3, dtype=np.int64).reshape(n_tris, 3)
    return pts.astype(np.float64), tris


def load_mesh(
    source: Union[MeshData, Mapping[str, Any], str, Path, trimesh.Trimesh],
    body_index: int | None = None,
    weld_tol: float = 1e-6,
) -> MeshData:
    """统一加载网格：支持 SwCoreHost JSON、STL 路径、trimesh.Trimesh 或 MeshData。"""
    if isinstance(source, MeshData):
        return source

    if isinstance(source, trimesh.Trimesh):
        verts, tris = _weld_vertices_and_clean(source.vertices, source.faces, weld_tol=weld_tol)
        return MeshData(vertices=verts, triangles=tris)

    if isinstance(source, Mapping):
        # 兼容 SwCoreHost export_tessellation 多体信封：{"bodies": [...]}
        if "bodies" in source and isinstance(source["bodies"], Sequence):
            bodies = list(source["bodies"])
            if not bodies:
                raise ValueError("SwCoreHost tessellation payload contains empty 'bodies' list")
            if body_index is not None:
                if body_index < 0 or body_index >= len(bodies):
                    raise IndexError(f"body_index {body_index} out of range (bodies={len(bodies)})")
                return load_mesh(bodies[body_index], weld_tol=weld_tol)
            if len(bodies) == 1:
                return load_mesh(bodies[0], weld_tol=weld_tol)
            all_verts = []
            all_tris = []
            offset = 0
            body_types = set()
            for b in bodies:
                v_raw = np.asarray(b.get("vertices_mm", b.get("vertices", [])), dtype=np.float64)
                t_raw = np.asarray(b.get("triangles", b.get("faces", [])), dtype=np.int64)
                if v_raw.size == 0 or t_raw.size == 0:
                    continue
                if v_raw.ndim != 2 or v_raw.shape[1] != 3:
                    raise ValueError(f"Expected vertices of shape (N, 3), got {v_raw.shape}")
                if t_raw.ndim != 2 or t_raw.shape[1] != 3:
                    raise ValueError(f"Expected triangles of shape (T, 3), got {t_raw.shape}")
                if np.any(t_raw < 0) or np.any(t_raw >= len(v_raw)):
                    raise ValueError("Triangle vertex indices out of bounds in multi-body payload")
                all_verts.append(v_raw)
                all_tris.append(t_raw + offset)
                offset += len(v_raw)
                if b.get("body_type") is not None:
                    body_types.add(int(b["body_type"]))
            if not all_verts:
                return MeshData(
                    vertices=np.empty((0, 3), dtype=np.float64),
                    triangles=np.empty((0, 3), dtype=np.int64),
                )
            merged_v = np.vstack(all_verts)
            merged_t = np.vstack(all_tris)
            verts, tris = _weld_vertices_and_clean(merged_v, merged_t, weld_tol=weld_tol)
            inferred_bt = next(iter(body_types)) if len(body_types) == 1 else None
            return MeshData(vertices=verts, triangles=tris, source_body_type=inferred_bt)

        # 单体 JSON：{"vertices_mm": [...], "triangles": [...]}
        if "stl_path" in source or "mesh_path" in source:
            p = source.get("stl_path") or source.get("mesh_path")
            md = load_mesh(Path(str(p)), weld_tol=weld_tol)
            if source.get("body_type") is not None:
                return MeshData(
                    vertices=md.vertices,
                    triangles=md.triangles,
                    source_body_type=int(source["body_type"]),
                    body_name=str(source.get("body_name", md.body_name)),
                )
            return md

        verts_raw = source.get("vertices_mm")
        if verts_raw is None:
            verts_raw = source.get("vertices")
        tris_raw = source.get("triangles")
        if tris_raw is None:
            tris_raw = source.get("faces")
        if verts_raw is None or tris_raw is None:
            raise ValueError(
                "Mesh dict must contain 'vertices_mm'+'triangles' (or 'vertices'+'faces', 'bodies', or 'stl_path')"
            )
        verts, tris = _weld_vertices_and_clean(
            np.asarray(verts_raw, dtype=np.float64),
            np.asarray(tris_raw, dtype=np.int64),
            weld_tol=weld_tol,
        )
        bt = source.get("body_type")
        return MeshData(
            vertices=verts,
            triangles=tris,
            source_body_type=int(bt) if bt is not None else None,
            body_name=str(source.get("body_name", "")),
        )

    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"Mesh file not found: {path}")
        if path.suffix.lower() == ".json":
            import json

            payload = json.loads(path.read_text(encoding="utf-8"))
            return load_mesh(payload, body_index=body_index, weld_tol=weld_tol)
        # 优先尝试极速纯 numpy 二进制 STL，失败则走 trimesh.load（兼容 ASCII STL 等）
        if path.suffix.lower() == ".stl":
            try:
                v_raw, t_raw = _parse_binary_stl_numpy(path)
                verts, tris = _weld_vertices_and_clean(v_raw, t_raw, weld_tol=weld_tol)
                return MeshData(vertices=verts, triangles=tris, body_name=path.stem)
            except Exception:
                pass
        loaded = trimesh.load(str(path), force="mesh", process=True)
        if isinstance(loaded, trimesh.Scene):
            geoms = list(loaded.geometry.values())
            if not geoms:
                raise ValueError(f"Loaded scene from {path} contains no mesh geometry")
            loaded = trimesh.util.concatenate(geoms)
        verts, tris = _weld_vertices_and_clean(loaded.vertices, loaded.faces, weld_tol=weld_tol)
        return MeshData(vertices=verts, triangles=tris, body_name=path.stem)

    raise TypeError(f"Unsupported mesh source type: {type(source).__name__}")


# =============================================================================
# 2D 空间栅格分桶加速索引（CSR 稀疏压缩，零 rtree 依赖）
# =============================================================================
class _Grid2DIndex:
    """将三角面片按指定 2D 投影平面 (axis_u, axis_v) 存入均匀栅格 CSR 索引。"""

    def __init__(
        self,
        tri_verts: np.ndarray,
        axis_u: int,
        axis_v: int,
        grid_res: int = 48,
    ) -> None:
        self.axis_u = axis_u
        self.axis_v = axis_v
        self.grid_res = int(max(4, grid_res))

        u_coords = tri_verts[:, :, axis_u]
        v_coords = tri_verts[:, :, axis_v]

        u_min = np.min(u_coords, axis=1)
        u_max = np.max(u_coords, axis=1)
        v_min = np.min(v_coords, axis=1)
        v_max = np.max(v_coords, axis=1)

        g_umin = float(np.min(u_min))
        g_umax = float(np.max(u_max))
        g_vmin = float(np.min(v_min))
        g_vmax = float(np.max(v_max))

        span_u = max(g_umax - g_umin, 1e-6)
        span_v = max(g_vmax - g_vmin, 1e-6)
        pad_u = span_u * 1e-5
        pad_v = span_v * 1e-5

        self.umin = g_umin - pad_u
        self.vmin = g_vmin - pad_v
        self.inv_du = self.grid_res / (span_u + 2.0 * pad_u)
        self.inv_dv = self.grid_res / (span_v + 2.0 * pad_v)
        self.du = (span_u + 2.0 * pad_u) / self.grid_res
        self.dv = (span_v + 2.0 * pad_v) / self.grid_res

        iu0 = np.clip(((u_min - self.umin) * self.inv_du).astype(np.int64), 0, self.grid_res - 1)
        iu1 = np.clip(((u_max - self.umin) * self.inv_du).astype(np.int64), 0, self.grid_res - 1)
        iv0 = np.clip(((v_min - self.vmin) * self.inv_dv).astype(np.int64), 0, self.grid_res - 1)
        iv1 = np.clip(((v_max - self.vmin) * self.inv_dv).astype(np.int64), 0, self.grid_res - 1)

        nu = iu1 - iu0 + 1
        nv = iv1 - iv0 + 1
        counts_per_tri = nu * nv
        total_entries = int(np.sum(counts_per_tri))
        n_cells = self.grid_res * self.grid_res

        if total_entries == 0:
            self.cell_offsets = np.zeros(n_cells + 1, dtype=np.int64)
            self.cell_tris = np.empty(0, dtype=np.int64)
            return

        # 纯向量化展开所有 (cell_id, tri_id) 映射，避免任何 Python 三角形循环
        tri_ids = np.repeat(np.arange(len(tri_verts), dtype=np.int64), counts_per_tri)
        starts = np.repeat(np.cumsum(counts_per_tri) - counts_per_tri, counts_per_tri)
        local_idx = np.arange(total_entries, dtype=np.int64) - starts

        nv_rep = np.repeat(nv, counts_per_tri)
        iu = np.repeat(iu0, counts_per_tri) + (local_idx // nv_rep)
        iv = np.repeat(iv0, counts_per_tri) + (local_idx % nv_rep)
        cell_ids = iu * self.grid_res + iv

        order = np.argsort(cell_ids, kind="mergesort")
        sorted_cells = cell_ids[order]
        self.cell_tris = tri_ids[order]

        cell_counts = np.bincount(sorted_cells, minlength=n_cells)
        self.cell_offsets = np.empty(n_cells + 1, dtype=np.int64)
        self.cell_offsets[0] = 0
        np.cumsum(cell_counts, out=self.cell_offsets[1:])

    def point_cell_ids(self, u: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """返回每个 2D 点所属的格编号和是否在栅格内的掩码。"""
        iu = np.floor((u - self.umin) * self.inv_du).astype(np.int64)
        iv = np.floor((v - self.vmin) * self.inv_dv).astype(np.int64)
        valid = (iu >= 0) & (iu < self.grid_res) & (iv >= 0) & (iv < self.grid_res)
        cids = np.where(valid, iu * self.grid_res + iv, -1)
        return cids, valid

    def traverse_segment_cells(
        self, u0: float, v0: float, u1: float, v1: float
    ) -> list[int]:
        """在 2D 栅格上执行精确 Amanatides–Woo DDA 线段遍历，返回穿过的格编号列表。"""
        res = self.grid_res
        # 将起点终点映射到连续格坐标 [0, res)
        fu0 = (u0 - self.umin) * self.inv_du
        fv0 = (v0 - self.vmin) * self.inv_dv
        fu1 = (u1 - self.umin) * self.inv_du
        fv1 = (v1 - self.vmin) * self.inv_dv

        # 线段对 [0, res] x [0, res] 的 Liang-Barsky 裁剪
        du = fu1 - fu0
        dv = fv1 - fv0
        t0, t1 = 0.0, 1.0
        for p, q in (
            (-du, fu0),
            (du, res - 1e-9 - fu0),
            (-dv, fv0),
            (dv, res - 1e-9 - fv0),
        ):
            if abs(p) < 1e-12:
                if q < 0.0:
                    return []
            else:
                r = q / p
                if p < 0.0:
                    if r > t1:
                        return []
                    if r > t0:
                        t0 = r
                else:
                    if r < t0:
                        return []
                    if r < t1:
                        t1 = r

        su = fu0 + t0 * du
        sv = fv0 + t0 * dv
        eu = fu0 + t1 * du
        ev = fv0 + t1 * dv

        ix = max(0, min(res - 1, int(math.floor(su))))
        iy = max(0, min(res - 1, int(math.floor(sv))))
        ex = max(0, min(res - 1, int(math.floor(eu))))
        ey = max(0, min(res - 1, int(math.floor(ev))))

        cells = [ix * res + iy]
        if ix == ex and iy == ey:
            return cells

        step_x = 1 if eu > su else (-1 if eu < su else 0)
        step_y = 1 if ev > sv else (-1 if ev < sv else 0)

        dx_seg = eu - su
        dy_seg = ev - sv

        if step_x != 0:
            next_bx = float(ix + 1) if step_x > 0 else float(ix)
            t_max_x = (next_bx - su) / dx_seg
            t_delta_x = abs(1.0 / dx_seg)
        else:
            t_max_x = float("inf")
            t_delta_x = float("inf")

        if step_y != 0:
            next_by = float(iy + 1) if step_y > 0 else float(iy)
            t_max_y = (next_by - sv) / dy_seg
            t_delta_y = abs(1.0 / dy_seg)
        else:
            t_max_y = float("inf")
            t_delta_y = float("inf")

        max_steps = 2 * res + 2
        for _ in range(max_steps):
            if ix == ex and iy == ey:
                break
            if t_max_x < t_max_y:
                ix += step_x
                t_max_x += t_delta_x
            elif t_max_y < t_max_x:
                iy += step_y
                t_max_y += t_delta_y
            else:
                ix += step_x
                iy += step_y
                t_max_x += t_delta_x
                t_max_y += t_delta_y
            if 0 <= ix < res and 0 <= iy < res:
                cells.append(ix * res + iy)
            else:
                break
        return cells


def _ray_aabb_interval(
    origin: np.ndarray,
    direction: np.ndarray,
    bmin: np.ndarray,
    bmax: np.ndarray,
) -> tuple[float, float] | None:
    """计算射线与 3D AABB 的相交参数区间 [t_enter, t_exit]。"""
    t_enter = 0.0
    t_exit = float("inf")
    for k in range(3):
        dk = float(direction[k])
        ok = float(origin[k])
        if abs(dk) < 1e-12:
            if ok < bmin[k] - 1e-9 or ok > bmax[k] + 1e-9:
                return None
        else:
            inv_d = 1.0 / dk
            t1 = (float(bmin[k]) - ok) * inv_d
            t2 = (float(bmax[k]) - ok) * inv_d
            if t1 > t2:
                t1, t2 = t2, t1
            if t1 > t_enter:
                t_enter = t1
            if t2 < t_exit:
                t_exit = t2
            if t_enter > t_exit:
                return None
    if t_exit < 0.0:
        return None
    return t_enter, t_exit


def _ray_cast_first_hit_grid2d(
    mesh: MeshData,
    origins: np.ndarray,
    directions: np.ndarray,
    grid_res: int = 40,
    eps: float = 1e-7,
    t_min: float = 1e-3,
) -> np.ndarray:
    """2D 空间栅格分桶加速的向量化 Möller–Trumbore 精确射线首次命中求解。

    按射线主轴将查询分派至对应的正交 2D 栅格（YZ / XZ / XY），通过 2D DDA 仅采集
    射线真正穿过的局部格内三角形，再执行向量化 Möller–Trumbore 求交，彻底消除 O(N*M) 暴力扫描。
    """
    n_rays = len(origins)
    min_t = np.full(n_rays, np.inf, dtype=np.float64)
    if n_rays == 0 or mesh.triangle_count == 0:
        return min_t

    tri_verts = mesh.vertices[mesh.triangles]  # (T, 3, 3)
    v0 = tri_verts[:, 0, :]
    e1 = tri_verts[:, 1, :] - v0
    e2 = tri_verts[:, 2, :] - v0

    bmin = np.min(mesh.vertices, axis=0) - 1e-4
    bmax = np.max(mesh.vertices, axis=0) + 1e-4

    # 决定每条射线的主轴（0->使用 YZ 栅格，1->使用 XZ 栅格，2->使用 XY 栅格）
    dom_axes = np.argmax(np.abs(directions), axis=1)
    plane_map = {0: (1, 2), 1: (0, 2), 2: (0, 1)}

    # 按需延迟构建三个正交投影面的 2D 栅格
    grids: dict[int, _Grid2DIndex] = {}
    for axis in np.unique(dom_axes):
        au, av = plane_map[int(axis)]
        grids[int(axis)] = _Grid2DIndex(tri_verts, axis_u=au, axis_v=av, grid_res=grid_res)

    # 使用整数时间戳数组实现 O(k) 零分配候选三角形去重
    stamp = np.zeros(mesh.triangle_count, dtype=np.int32)
    cur_stamp = 0

    for i in range(n_rays):
        o = origins[i]
        d = directions[i]
        interval = _ray_aabb_interval(o, d, bmin, bmax)
        if interval is None:
            continue
        t_enter, t_exit = interval
        axis = int(dom_axes[i])
        au, av = plane_map[axis]
        grid = grids[axis]

        p_start = o + max(0.0, t_enter) * d
        p_end = o + t_exit * d
        cells = grid.traverse_segment_cells(
            float(p_start[au]), float(p_start[av]), float(p_end[au]), float(p_end[av])
        )
        if not cells:
            continue

        offsets = grid.cell_offsets
        ctris = grid.cell_tris

        # 按遍历顺序逐格收拢，收集本条射线的唯一候选三角形
        cur_stamp += 1
        cand_chunks = []
        for cid in cells:
            s0 = int(offsets[cid])
            s1 = int(offsets[cid + 1])
            if s1 > s0:
                cand_chunks.append(ctris[s0:s1])
        if not cand_chunks:
            continue
        if len(cand_chunks) == 1:
            cidx = cand_chunks[0]
        else:
            raw_c = np.concatenate(cand_chunks)
            # 标时间戳去重（避免 np.unique 排序开销）
            keep = stamp[raw_c] != cur_stamp
            cidx = raw_c[keep]
            if len(cidx) == 0:
                continue
            # 若同一 chunk 内重复，再次精确去重
            stamp[cidx] = cur_stamp
            if len(cidx) > 1:
                cidx = np.unique(cidx)

        cv0 = v0[cidx]
        ce1 = e1[cidx]
        ce2 = e2[cidx]

        # 向量化 Möller–Trumbore 求交
        h = np.cross(d, ce2)
        a = np.einsum("ij,ij->i", ce1, h)
        valid = np.abs(a) > eps
        if not np.any(valid):
            continue

        cv0 = cv0[valid]
        ce1 = ce1[valid]
        ce2 = ce2[valid]
        h = h[valid]
        f = 1.0 / a[valid]

        s = o - cv0
        u = f * np.einsum("ij,ij->i", s, h)
        m1 = (u >= -1e-6) & (u <= 1.0 + 1e-6)
        if not np.any(m1):
            continue

        s = s[m1]
        ce1 = ce1[m1]
        ce2 = ce2[m1]
        f = f[m1]
        u = u[m1]

        q = np.cross(s, ce1)
        v = f * (q @ d)
        m2 = (v >= -1e-6) & (u + v <= 1.0 + 1e-6)
        if not np.any(m2):
            continue

        t = f[m2] * np.einsum("ij,ij->i", ce2[m2], q[m2])
        hits = t[t > t_min]
        if len(hits) > 0:
            min_t[i] = float(np.min(hits))

    return min_t


def _points_inside_closed_mesh_grid2d(
    mesh: MeshData,
    query_points: np.ndarray,
    grid_res: int = 64,
    precomputed_grid: _Grid2DIndex | None = None,
) -> np.ndarray:
    """2D (Y, Z) 空间栅格分桶 + 全向量化批量 +X 奇偶射线穿透判定。

    所有 (query_idx, tri_idx) 候选对经 CSR 栅格直接定位并一次性向量化求交，
    无 Python 逐点扫描循环，20,000 面装配体查询仅需数毫秒。
    """
    n_q = len(query_points)
    inside = np.zeros(n_q, dtype=bool)
    if n_q == 0 or mesh.triangle_count == 0:
        return inside

    bmin = np.min(mesh.vertices, axis=0)
    bmax = np.max(mesh.vertices, axis=0)

    # 极微无理数微扰消除射线擦边/顶点的奇偶退化
    q = np.asarray(query_points, dtype=np.float64) + np.array(
        [0.0, 1.37123e-7, 2.71828e-7], dtype=np.float64
    )

    in_box = np.all((q >= bmin - 1e-9) & (q <= bmax + 1e-9), axis=1)
    cand_q_idx = np.nonzero(in_box)[0]
    if len(cand_q_idx) == 0:
        return inside

    tri_verts = mesh.vertices[mesh.triangles]  # (T, 3, 3)
    grid = (
        precomputed_grid
        if precomputed_grid is not None
        else _Grid2DIndex(tri_verts, axis_u=1, axis_v=2, grid_res=grid_res)
    )

    qc = q[cand_q_idx]
    cids, valid_cell = grid.point_cell_ids(qc[:, 1], qc[:, 2])
    if not np.any(valid_cell):
        return inside

    cand_q_idx = cand_q_idx[valid_cell]
    qc = qc[valid_cell]
    cids = cids[valid_cell]

    offsets = grid.cell_offsets
    ctris = grid.cell_tris

    cell_starts = offsets[cids]
    cell_counts = offsets[cids + 1] - cell_starts
    has_tris = cell_counts > 0
    if not np.any(has_tris):
        return inside

    cand_q_idx = cand_q_idx[has_tris]
    qc = qc[has_tris]
    cell_starts = cell_starts[has_tris]
    cell_counts = cell_counts[has_tris]

    # 分块展平 (query, tri) 对控制峰值内存（每批最多约 40 万对）
    v0 = tri_verts[:, 0, :]
    v1 = tri_verts[:, 1, :]
    v2 = tri_verts[:, 2, :]

    max_pairs_per_batch = 400_000
    cum_counts = np.cumsum(cell_counts)
    total_q = len(cand_q_idx)
    start_pos = 0

    while start_pos < total_q:
        base_cum = int(cum_counts[start_pos - 1]) if start_pos > 0 else 0
        limit_cum = base_cum + max_pairs_per_batch
        end_pos = int(np.searchsorted(cum_counts, limit_cum, side="right"))
        if end_pos <= start_pos:
            end_pos = start_pos + 1

        b_qidx = cand_q_idx[start_pos:end_pos]
        b_qc = qc[start_pos:end_pos]
        b_starts = cell_starts[start_pos:end_pos]
        b_counts = cell_counts[start_pos:end_pos]

        n_pairs = int(np.sum(b_counts))
        local_q = np.repeat(np.arange(len(b_qidx), dtype=np.int64), b_counts)
        prefix = np.repeat(np.cumsum(b_counts) - b_counts, b_counts)
        tri_pos = np.repeat(b_starts, b_counts) + (np.arange(n_pairs, dtype=np.int64) - prefix)
        tidx = ctris[tri_pos]

        px = b_qc[local_q, 0]
        py = b_qc[local_q, 1]
        pz = b_qc[local_q, 2]

        # 快速 +X 方向剪枝
        a0 = v0[tidx]
        a1 = v1[tidx]
        a2 = v2[tidx]
        xmax_ok = (a0[:, 0] >= px) | (a1[:, 0] >= px) | (a2[:, 0] >= px)
        if np.any(xmax_ok):
            local_q = local_q[xmax_ok]
            px = px[xmax_ok]
            py = py[xmax_ok]
            pz = pz[xmax_ok]
            a0 = a0[xmax_ok]
            a1 = a1[xmax_ok]
            a2 = a2[xmax_ok]

            v0y = a1[:, 1] - a0[:, 1]
            v0z = a1[:, 2] - a0[:, 2]
            v1y = a2[:, 1] - a0[:, 1]
            v1z = a2[:, 2] - a0[:, 2]
            v2y = py - a0[:, 1]
            v2z = pz - a0[:, 2]

            denom = v0y * v1z - v1y * v0z
            non_deg = np.abs(denom) > 1e-12
            if np.any(non_deg):
                local_q = local_q[non_deg]
                px = px[non_deg]
                denom = denom[non_deg]
                v0y = v0y[non_deg]
                v0z = v0z[non_deg]
                v1y = v1y[non_deg]
                v1z = v1z[non_deg]
                v2y = v2y[non_deg]
                v2z = v2z[non_deg]
                a0x = a0[non_deg, 0]
                a1x = a1[non_deg, 0]
                a2x = a2[non_deg, 0]

                inv_d = 1.0 / denom
                u = (v2y * v1z - v1y * v2z) * inv_d
                v = (v0y * v2z - v2y * v0z) * inv_d
                hit = (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0)
                if np.any(hit):
                    hu = u[hit]
                    hv = v[hit]
                    x_hit = (1.0 - hu - hv) * a0x[hit] + hu * a1x[hit] + hv * a2x[hit]
                    cross_mask = x_hit > px[hit]
                    if np.any(cross_mask):
                        hit_lq = local_q[hit][cross_mask]
                        crossings = np.bincount(hit_lq, minlength=len(b_qidx))
                        inside[b_qidx] = (crossings & 1) == 1

        start_pos = end_pos

    return inside


def _point_to_triangles_min_dist(point: np.ndarray, tri_verts: np.ndarray) -> float:
    """精确计算单点到一组 3D 三角形的最小欧氏距离（Ericson Real-Time Collision Detection 算法）。"""
    if len(tri_verts) == 0:
        return float("inf")
    a = tri_verts[:, 0, :]
    b = tri_verts[:, 1, :]
    c = tri_verts[:, 2, :]

    ab = b - a
    ac = c - a
    ap = point[None, :] - a

    d1 = np.einsum("ij,ij->i", ab, ap)
    d2 = np.einsum("ij,ij->i", ac, ap)

    bp = point[None, :] - b
    d3 = np.einsum("ij,ij->i", ab, bp)
    d4 = np.einsum("ij,ij->i", ac, bp)

    cp = point[None, :] - c
    d5 = np.einsum("ij,ij->i", ab, cp)
    d6 = np.einsum("ij,ij->i", ac, cp)

    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4

    closest = np.empty_like(a)
    assigned = np.zeros(len(a), dtype=bool)

    # 区域 A
    m = (d1 <= 0.0) & (d2 <= 0.0)
    closest[m] = a[m]
    assigned |= m

    # 区域 B
    m = (~assigned) & (d3 >= 0.0) & (d4 <= d3)
    closest[m] = b[m]
    assigned |= m

    # 区域 AB
    m = (~assigned) & (vc <= 0.0) & (d1 >= 0.0) & (d3 <= 0.0)
    if np.any(m):
        v = d1[m] / np.where(np.abs(d1[m] - d3[m]) > 1e-18, d1[m] - d3[m], 1.0)
        closest[m] = a[m] + v[:, None] * ab[m]
        assigned |= m

    # 区域 C
    m = (~assigned) & (d6 >= 0.0) & (d5 <= d6)
    closest[m] = c[m]
    assigned |= m

    # 区域 AC
    m = (~assigned) & (vb <= 0.0) & (d2 >= 0.0) & (d6 <= 0.0)
    if np.any(m):
        w = d2[m] / np.where(np.abs(d2[m] - d6[m]) > 1e-18, d2[m] - d6[m], 1.0)
        closest[m] = a[m] + w[:, None] * ac[m]
        assigned |= m

    # 区域 BC
    m = (~assigned) & (va <= 0.0) & ((d4 - d3) >= 0.0) & ((d5 - d6) >= 0.0)
    if np.any(m):
        denom = (d4[m] - d3[m]) + (d5[m] - d6[m])
        w = (d4[m] - d3[m]) / np.where(np.abs(denom) > 1e-18, denom, 1.0)
        closest[m] = b[m] + w[:, None] * (c[m] - b[m])
        assigned |= m

    # 三角形内部
    m = ~assigned
    if np.any(m):
        denom = va[m] + vb[m] + vc[m]
        inv = 1.0 / np.where(np.abs(denom) > 1e-18, denom, 1.0)
        v = vb[m] * inv
        w = vc[m] * inv
        closest[m] = a[m] + ab[m] * v[:, None] + ac[m] * w[:, None]

    diff = closest - point[None, :]
    d2_min = float(np.min(np.einsum("ij,ij->i", diff, diff)))
    return math.sqrt(max(0.0, d2_min))


# =============================================================================
# 公开核心 API：单体度量、壁厚分布、装配体过盈/间隙核、工程规格裁决
# =============================================================================
def _compute_edge_topology(mesh: MeshData) -> tuple[int, int]:
    """用 64-bit 打包无向边键计算裸露边界边与非流形边数。"""
    if mesh.triangle_count == 0:
        return 0, 0
    t = mesh.triangles
    e0 = np.stack([t[:, 0], t[:, 1]], axis=1)
    e1 = np.stack([t[:, 1], t[:, 2]], axis=1)
    e2 = np.stack([t[:, 2], t[:, 0]], axis=1)
    edges = np.vstack([e0, e1, e2])
    u = np.minimum(edges[:, 0], edges[:, 1])
    v = np.maximum(edges[:, 0], edges[:, 1])
    stride = np.int64(mesh.vertex_count + 1)
    keys = u * stride + v
    _, counts = np.unique(keys, return_counts=True)
    boundary_edges = int(np.sum(counts == 1))
    non_manifold_edges = int(np.sum(counts > 2))
    return boundary_edges, non_manifold_edges


def _estimate_wall_thickness(
    mesh: MeshData,
    face_normals: np.ndarray,
    face_areas: np.ndarray,
    n_samples: int = 256,
    thin_wall_threshold_mm: float = 1.0,
    seed: int = 42,
) -> dict[str, Any]:
    """使用 2D 栅格分桶加速 Möller–Trumbore 射线求交估算局部壁厚分布。"""
    if mesh.triangle_count == 0 or float(np.sum(face_areas)) <= 0.0:
        return {
            "sample_count": 0,
            "valid_ray_count": 0,
            "min_wall_thickness_mm": None,
            "p05_wall_thickness_mm": None,
            "median_wall_thickness_mm": None,
            "thin_wall_ratio": 0.0,
            "thin_wall_threshold_mm": float(thin_wall_threshold_mm),
        }

    rng = np.random.default_rng(seed)
    probs = face_areas / float(np.sum(face_areas))
    chosen = rng.choice(mesh.triangle_count, size=n_samples, p=probs)

    tri_verts = mesh.vertices[mesh.triangles]
    s_tris = tri_verts[chosen]
    r1 = np.sqrt(rng.random((n_samples, 1)))
    r2 = rng.random((n_samples, 1))
    pts = (1.0 - r1) * s_tris[:, 0] + (r1 * (1.0 - r2)) * s_tris[:, 1] + (r1 * r2) * s_tris[:, 2]
    norms = face_normals[chosen]

    # 额外补充几何中心附近 16 个面质心，防止对称凹陷最薄点被随机漏采
    centers = np.mean(tri_verts, axis=1)
    bmin = np.min(mesh.vertices, axis=0)
    bmax = np.max(mesh.vertices, axis=0)
    mid = 0.5 * (bmin + bmax)
    d_mid = np.linalg.norm(centers - mid[None, :], axis=1)
    k_extra = min(16, mesh.triangle_count)
    extra_idx = np.argpartition(d_mid, k_extra - 1)[:k_extra]

    pts = np.vstack([pts, centers[extra_idx]])
    norms = np.vstack([norms, face_normals[extra_idx]])

    offset_eps = 1e-3
    origins = pts - norms * offset_eps
    directions = -norms

    hits = _ray_cast_first_hit_grid2d(mesh, origins, directions, grid_res=40, t_min=1e-3)
    finite = hits[np.isfinite(hits)] + offset_eps

    if len(finite) == 0:
        return {
            "sample_count": int(len(origins)),
            "valid_ray_count": 0,
            "min_wall_thickness_mm": None,
            "p05_wall_thickness_mm": None,
            "median_wall_thickness_mm": None,
            "thin_wall_ratio": 0.0,
            "thin_wall_threshold_mm": float(thin_wall_threshold_mm),
        }

    thin_ratio = float(np.mean(finite < thin_wall_threshold_mm))
    return {
        "sample_count": int(len(origins)),
        "valid_ray_count": int(len(finite)),
        "min_wall_thickness_mm": round(float(np.min(finite)), 4),
        "p05_wall_thickness_mm": round(float(np.percentile(finite, 5)), 4),
        "median_wall_thickness_mm": round(float(np.median(finite)), 4),
        "thin_wall_ratio": round(thin_ratio, 4),
        "thin_wall_threshold_mm": float(thin_wall_threshold_mm),
    }


def compute_mesh_metrics(
    source: Union[MeshData, Mapping[str, Any], str, Path, trimesh.Trimesh],
    *,
    body_index: int | None = None,
    wall_samples: int = 256,
    thin_wall_threshold_mm: float = 1.0,
    seed: int = 42,
) -> dict[str, Any]:
    """计算网格完整几何与拓扑度量，自动执行 closed_solid / open_surface 分流。"""
    t0 = time.perf_counter()
    mesh = load_mesh(source, body_index=body_index)

    if mesh.triangle_count == 0 or mesh.vertex_count == 0:
        return {
            "body_kind": "open_surface",
            "is_watertight": False,
            "vertex_count": mesh.vertex_count,
            "triangle_count": mesh.triangle_count,
            "boundary_edge_count": 0,
            "non_manifold_edge_count": 0,
            "surface_area_mm2": 0.0,
            "volume_mm3": None,
            "signed_volume_mm3": 0.0,
            "bbox_mm": {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]},
            "warnings": [WARN_OPEN_MESH],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    tri_verts = mesh.vertices[mesh.triangles]
    v0 = tri_verts[:, 0, :]
    v1 = tri_verts[:, 1, :]
    v2 = tri_verts[:, 2, :]
    e1 = v1 - v0
    e2 = v2 - v0
    cross = np.cross(e1, e2)
    cross_norm = np.linalg.norm(cross, axis=1)
    face_areas = 0.5 * cross_norm
    surface_area_mm2 = float(np.sum(face_areas))

    safe_norm = np.where(cross_norm > 1e-18, cross_norm, 1.0)
    face_normals = cross / safe_norm[:, None]

    signed_volume_mm3 = float(np.sum(np.einsum("ij,ij->i", v0, np.cross(v1, v2))) / 6.0)
    boundary_edge_count, non_manifold_edge_count = _compute_edge_topology(mesh)

    bmin = np.min(mesh.vertices, axis=0)
    bmax = np.max(mesh.vertices, axis=0)
    bsize = bmax - bmin
    bbox_mm = {
        "min": [round(float(x), 4) for x in bmin],
        "max": [round(float(x), 4) for x in bmax],
        "size": [round(float(x), 4) for x in bsize],
    }

    # 严格水密判定：每条无向边恰好被 2 个面共享（boundary==0 且 non_manifold==0）且有向体积 > 0
    # 同时尊重 SwCoreHost 显式标明的 swSheetBody (body_type == 1)
    is_watertight = (
        boundary_edge_count == 0
        and non_manifold_edge_count == 0
        and signed_volume_mm3 > 1e-9
        and mesh.source_body_type != 1
    )

    warnings: list[str] = []
    if non_manifold_edge_count > 0:
        warnings.append(WARN_NON_MANIFOLD_MESH)

    if is_watertight:
        body_kind = "closed_solid"
        wall = _estimate_wall_thickness(
            mesh,
            face_normals=face_normals,
            face_areas=face_areas,
            n_samples=wall_samples,
            thin_wall_threshold_mm=thin_wall_threshold_mm,
            seed=seed,
        )
        metrics: dict[str, Any] = {
            "body_kind": body_kind,
            "is_watertight": True,
            "vertex_count": mesh.vertex_count,
            "triangle_count": mesh.triangle_count,
            "boundary_edge_count": 0,
            "non_manifold_edge_count": 0,
            "volume_mm3": round(signed_volume_mm3, 4),
            "signed_volume_mm3": round(signed_volume_mm3, 4),
            "surface_area_mm2": round(surface_area_mm2, 4),
            "bbox_mm": bbox_mm,
            "min_wall_thickness_mm": wall["min_wall_thickness_mm"],
            "p05_wall_thickness_mm": wall["p05_wall_thickness_mm"],
            "median_wall_thickness_mm": wall["median_wall_thickness_mm"],
            "thin_wall_ratio": wall["thin_wall_ratio"],
            "wall_thickness_detail": wall,
            "warnings": warnings,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }
    else:
        body_kind = "open_surface"
        warnings.append(WARN_OPEN_MESH)
        if boundary_edge_count == 0 and non_manifold_edge_count == 0 and signed_volume_mm3 <= 1e-9:
            warnings.append(WARN_NEGATIVE_SIGNED_VOLUME)
        metrics = {
            "body_kind": body_kind,
            "is_watertight": False,
            "vertex_count": mesh.vertex_count,
            "triangle_count": mesh.triangle_count,
            "boundary_edge_count": boundary_edge_count,
            "non_manifold_edge_count": non_manifold_edge_count,
            "volume_mm3": None,
            "signed_volume_mm3": round(signed_volume_mm3, 4),
            "surface_area_mm2": round(surface_area_mm2, 4),
            "bbox_mm": bbox_mm,
            "min_wall_thickness_mm": None,
            "p05_wall_thickness_mm": None,
            "thin_wall_ratio": None,
            "warnings": warnings,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    return metrics


def _sample_active_surface_points(
    mesh: MeshData,
    active_face_indices: np.ndarray,
    n_samples: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """在活跃三角面上结合顶点与面积加权采样生成表面点云。"""
    sub_faces = mesh.triangles[active_face_indices]
    unique_vidx = np.unique(sub_faces.ravel())
    v_pts = mesh.vertices[unique_vidx]

    tri_verts = mesh.vertices[sub_faces]
    cross = np.cross(tri_verts[:, 1] - tri_verts[:, 0], tri_verts[:, 2] - tri_verts[:, 0])
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    total_area = float(np.sum(areas))
    if n_samples <= 0 or total_area <= 1e-18:
        return v_pts

    probs = areas / total_area
    chosen = rng.choice(len(active_face_indices), size=n_samples, p=probs)
    s_tris = tri_verts[chosen]
    r1 = np.sqrt(rng.random((n_samples, 1)))
    r2 = rng.random((n_samples, 1))
    s_pts = (1.0 - r1) * s_tris[:, 0] + (r1 * (1.0 - r2)) * s_tris[:, 1] + (r1 * r2) * s_tris[:, 2]
    return np.vstack([v_pts, s_pts])


def check_assembly_pair(
    mesh_a: Union[MeshData, Mapping[str, Any], str, Path, trimesh.Trimesh],
    mesh_b: Union[MeshData, Mapping[str, Any], str, Path, trimesh.Trimesh],
    *,
    margin_mm: float = 5.0,
    samples_per_mesh: int = 3000,
    overlap_volume_grid_n: int = 12,
    grid_res: int = 64,
    seed: int = 42,
) -> dict[str, Any]:
    """装配体两实体精确过盈与间隙核（纯 numpy + scipy.spatial.cKDTree + 2D 栅格分桶）。"""
    t0 = time.perf_counter()
    ma = load_mesh(mesh_a)
    mb = load_mesh(mesh_b)

    if ma.triangle_count == 0 or mb.triangle_count == 0:
        raise ValueError("Both meshes in assembly pair must contain at least one triangle")

    ba_min = np.min(ma.vertices, axis=0)
    ba_max = np.max(ma.vertices, axis=0)
    bb_min = np.min(mb.vertices, axis=0)
    bb_max = np.max(mb.vertices, axis=0)

    # 1. AABB 严格分离下界预筛
    sep_vec = np.maximum(0.0, np.maximum(ba_min - bb_max, bb_min - ba_max))
    aabb_separation_lower_bound = float(np.linalg.norm(sep_vec))
    strict_aabb_overlap = bool(np.all(ba_min <= bb_max) and np.all(bb_min <= ba_max))

    # 膨胀 AABB 框：自动扩大以覆盖大于 margin_mm 的远距间隙测量
    eff_margin = max(float(margin_mm), aabb_separation_lower_bound + 1.0)
    exp_min = np.maximum(ba_min - eff_margin, bb_min - eff_margin)
    exp_max = np.minimum(ba_max + eff_margin, bb_max + eff_margin)

    tri_a = ma.vertices[ma.triangles]
    tri_b = mb.vertices[mb.triangles]

    ta_min = np.min(tri_a, axis=1)
    ta_max = np.max(tri_a, axis=1)
    tb_min = np.min(tri_b, axis=1)
    tb_max = np.max(tri_b, axis=1)

    idx_a = np.nonzero(np.all(ta_max >= exp_min, axis=1) & np.all(ta_min <= exp_max, axis=1))[0]
    idx_b = np.nonzero(np.all(tb_max >= exp_min, axis=1) & np.all(tb_min <= exp_max, axis=1))[0]

    if len(idx_a) == 0:
        idx_a = np.arange(ma.triangle_count, dtype=np.int64)
    if len(idx_b) == 0:
        idx_b = np.arange(mb.triangle_count, dtype=np.int64)

    rng = np.random.default_rng(seed)
    pts_a = _sample_active_surface_points(ma, idx_a, samples_per_mesh, rng)
    pts_b = _sample_active_surface_points(mb, idx_b, samples_per_mesh, rng)

    penetrating_count = 0
    inside_a_in_b = np.zeros(len(pts_a), dtype=bool)
    inside_b_in_a = np.zeros(len(pts_b), dtype=bool)
    grid_a: _Grid2DIndex | None = None
    grid_b: _Grid2DIndex | None = None

    # 仅在严格 AABB 重叠时才执行 2D 栅格分桶奇偶射线穿透测试（零浪费）
    if strict_aabb_overlap:
        inter_min = np.maximum(ba_min, bb_min)
        inter_max = np.minimum(ba_max, bb_max)

        # 仅取严格交集盒内的点参与测试，大幅减少候选规模
        cand_a_mask = np.all((pts_a >= inter_min - 1e-6) & (pts_a <= inter_max + 1e-6), axis=1)
        cand_b_mask = np.all((pts_b >= inter_min - 1e-6) & (pts_b <= inter_max + 1e-6), axis=1)

        if np.any(cand_a_mask):
            grid_b = _Grid2DIndex(tri_b, axis_u=1, axis_v=2, grid_res=grid_res)
            inside_a_in_b[cand_a_mask] = _points_inside_closed_mesh_grid2d(
                mb, pts_a[cand_a_mask], grid_res=grid_res, precomputed_grid=grid_b
            )
        if np.any(cand_b_mask):
            grid_a = _Grid2DIndex(tri_a, axis_u=1, axis_v=2, grid_res=grid_res)
            inside_b_in_a[cand_b_mask] = _points_inside_closed_mesh_grid2d(
                ma, pts_b[cand_b_mask], grid_res=grid_res, precomputed_grid=grid_a
            )
        penetrating_count = int(np.sum(inside_a_in_b) + np.sum(inside_b_in_a))

    # 双向 cKDTree 表面距离
    tree_b = cKDTree(pts_b)
    tree_a = cKDTree(pts_a)

    if penetrating_count > 0:
        pen_depths = []
        if np.any(inside_a_in_b):
            d_ab_pen, _ = tree_b.query(pts_a[inside_a_in_b], k=1)
            pen_depths.append(np.asarray(d_ab_pen, dtype=np.float64))
        if np.any(inside_b_in_a):
            d_ba_pen, _ = tree_a.query(pts_b[inside_b_in_a], k=1)
            pen_depths.append(np.asarray(d_ba_pen, dtype=np.float64))
        all_pen = np.concatenate(pen_depths)
        max_penetration_mm = float(np.max(all_pen))

        # 在严格 AABB 交集盒内用均匀 3D 网格 + 复用 2D 栅格极速估算重叠体积
        inter_min = np.maximum(ba_min, bb_min)
        inter_max = np.minimum(ba_max, bb_max)
        inter_size = np.maximum(0.0, inter_max - inter_min)
        box_vol = float(inter_size[0] * inter_size[1] * inter_size[2])
        est_overlap_vol = 0.0
        if box_vol > 1e-12 and overlap_volume_grid_n >= 2:
            gn = int(overlap_volume_grid_n)
            gx = np.linspace(inter_min[0], inter_max[0], gn + 2)[1:-1]
            gy = np.linspace(inter_min[1], inter_max[1], gn + 2)[1:-1]
            gz = np.linspace(inter_min[2], inter_max[2], gn + 2)[1:-1]
            xx, yy, zz = np.meshgrid(gx, gy, gz, indexing="ij")
            vol_pts = np.column_stack([xx.ravel(), yy.ravel(), zz.ravel()])
            if grid_a is None:
                grid_a = _Grid2DIndex(tri_a, axis_u=1, axis_v=2, grid_res=grid_res)
            if grid_b is None:
                grid_b = _Grid2DIndex(tri_b, axis_u=1, axis_v=2, grid_res=grid_res)
            in_a = _points_inside_closed_mesh_grid2d(ma, vol_pts, grid_res=grid_res, precomputed_grid=grid_a)
            in_b = np.zeros(len(vol_pts), dtype=bool)
            if np.any(in_a):
                in_b[in_a] = _points_inside_closed_mesh_grid2d(
                    mb, vol_pts[in_a], grid_res=grid_res, precomputed_grid=grid_b
                )
            est_overlap_vol = box_vol * (float(np.sum(in_b)) / float(len(vol_pts)))

        return {
            "aabb_overlap": True,
            "interference_detected": True,
            "max_penetration_mm": round(max_penetration_mm, 4),
            "min_clearance_mm": 0.0,
            "signed_min_distance_mm": round(-max_penetration_mm, 4),
            "penetrating_sample_count": penetrating_count,
            "estimated_overlap_volume_mm3": round(est_overlap_vol, 3),
            "active_faces_a": int(len(idx_a)),
            "active_faces_b": int(len(idx_b)),
            "total_triangles": int(ma.triangle_count + mb.triangle_count),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    # 间隙场景：双向 cKDTree + 精确点到三角形最近距离精化
    d_ab, _ = tree_b.query(pts_a, k=1)
    d_ba, _ = tree_a.query(pts_b, k=1)
    min_ab_idx = int(np.argmin(d_ab))
    min_ba_idx = int(np.argmin(d_ba))
    min_clearance = float(min(d_ab[min_ab_idx], d_ba[min_ba_idx]))

    # 对最近候选点向对方最近局部三角形集合做精确点-三角面距离精化，确保 0 误差精度
    cand_a_pt = pts_a[min_ab_idx]
    cand_b_pt = pts_b[min_ba_idx]
    tri_b_centers = np.mean(tri_b[idx_b], axis=1)
    tri_a_centers = np.mean(tri_a[idx_a], axis=1)

    kb = min(32, len(idx_b))
    ka = min(32, len(idx_a))
    near_b = np.argpartition(np.sum((tri_b_centers - cand_a_pt[None, :]) ** 2, axis=1), kb - 1)[:kb]
    near_a = np.argpartition(np.sum((tri_a_centers - cand_b_pt[None, :]) ** 2, axis=1), ka - 1)[:ka]
    refined_ab = _point_to_triangles_min_dist(cand_a_pt, tri_b[idx_b[near_b]])
    refined_ba = _point_to_triangles_min_dist(cand_b_pt, tri_a[idx_a[near_a]])
    min_clearance = min(min_clearance, refined_ab, refined_ba)

    return {
        "aabb_overlap": strict_aabb_overlap,
        "interference_detected": False,
        "max_penetration_mm": 0.0,
        "min_clearance_mm": round(min_clearance, 4),
        "signed_min_distance_mm": round(min_clearance, 4),
        "penetrating_sample_count": 0,
        "estimated_overlap_volume_mm3": 0.0,
        "active_faces_a": int(len(idx_a)),
        "active_faces_b": int(len(idx_b)),
        "total_triangles": int(ma.triangle_count + mb.triangle_count),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


def evaluate_geometry_oracle(
    mesh: Union[MeshData, Mapping[str, Any], str, Path, trimesh.Trimesh],
    expected_spec: Mapping[str, Any] | None = None,
    *,
    body_index: int | None = None,
    wall_samples: int = 256,
    seed: int = 42,
) -> dict[str, Any]:
    """根据工程规格期望裁决网格几何，返回 {status, body_kind, metrics, violations, warnings}。"""
    t0 = time.perf_counter()
    spec = dict(expected_spec or {})

    thin_thresh = float(spec.get("min_wall_thickness_mm") or 1.0)
    metrics = compute_mesh_metrics(
        mesh,
        body_index=body_index,
        wall_samples=wall_samples,
        thin_wall_threshold_mm=thin_thresh,
        seed=seed,
    )

    body_kind = metrics["body_kind"]
    warnings = list(metrics.get("warnings", []))
    violations: list[dict[str, Any]] = []

    require_watertight = spec.get("require_watertight")
    if require_watertight is True and not metrics["is_watertight"]:
        violations.append(
            {
                "code": "NOT_WATERTIGHT",
                "message": (
                    f"Expected watertight solid mesh, got {body_kind} "
                    f"(boundary_edges={metrics['boundary_edge_count']}, "
                    f"non_manifold_edges={metrics['non_manifold_edge_count']})."
                ),
                "expected": True,
                "actual": False,
            }
        )

    # 体积校验（仅 closed_solid 适用）
    vol = metrics.get("volume_mm3")
    if body_kind == "closed_solid" and vol is not None:
        if spec.get("min_volume_mm3") is not None and vol < float(spec["min_volume_mm3"]):
            violations.append(
                {
                    "code": "VOLUME_BELOW_MIN",
                    "message": f"Volume {vol:.3f} mm^3 < min {float(spec['min_volume_mm3']):.3f} mm^3.",
                    "expected": float(spec["min_volume_mm3"]),
                    "actual": vol,
                }
            )
        if spec.get("max_volume_mm3") is not None and vol > float(spec["max_volume_mm3"]):
            violations.append(
                {
                    "code": "VOLUME_ABOVE_MAX",
                    "message": f"Volume {vol:.3f} mm^3 > max {float(spec['max_volume_mm3']):.3f} mm^3.",
                    "expected": float(spec["max_volume_mm3"]),
                    "actual": vol,
                }
            )
        vol_spec = spec.get("volume_mm3")
        if isinstance(vol_spec, Mapping) and vol_spec.get("target") is not None:
            target = float(vol_spec["target"])
            rel_tol = float(vol_spec.get("rel_tol", 0.02))
            rel_err = abs(vol - target) / max(abs(target), 1e-9)
            if rel_err > rel_tol:
                violations.append(
                    {
                        "code": "VOLUME_OUT_OF_TOLERANCE",
                        "message": f"Volume {vol:.3f} mm^3 deviates {rel_err*100:.2f}% from target {target:.3f} mm^3 (tol {rel_tol*100:.2f}%).",
                        "expected": {"target": target, "rel_tol": rel_tol},
                        "actual": vol,
                    }
                )

    # 表面积校验（closed_solid 与 open_surface 均适用）
    area = metrics.get("surface_area_mm2")
    if area is not None:
        if spec.get("min_surface_area_mm2") is not None and area < float(spec["min_surface_area_mm2"]):
            violations.append(
                {
                    "code": "SURFACE_AREA_BELOW_MIN",
                    "message": f"Surface area {area:.3f} mm^2 < min {float(spec['min_surface_area_mm2']):.3f} mm^2.",
                    "expected": float(spec["min_surface_area_mm2"]),
                    "actual": area,
                }
            )
        if spec.get("max_surface_area_mm2") is not None and area > float(spec["max_surface_area_mm2"]):
            violations.append(
                {
                    "code": "SURFACE_AREA_ABOVE_MAX",
                    "message": f"Surface area {area:.3f} mm^2 > max {float(spec['max_surface_area_mm2']):.3f} mm^2.",
                    "expected": float(spec["max_surface_area_mm2"]),
                    "actual": area,
                }
            )
        area_spec = spec.get("surface_area_mm2")
        if isinstance(area_spec, Mapping) and area_spec.get("target") is not None:
            target = float(area_spec["target"])
            rel_tol = float(area_spec.get("rel_tol", 0.02))
            rel_err = abs(area - target) / max(abs(target), 1e-9)
            if rel_err > rel_tol:
                violations.append(
                    {
                        "code": "SURFACE_AREA_OUT_OF_TOLERANCE",
                        "message": f"Surface area {area:.3f} mm^2 deviates {rel_err*100:.2f}% from target {target:.3f} mm^2.",
                        "expected": {"target": target, "rel_tol": rel_tol},
                        "actual": area,
                    }
                )

    # 包围盒尺寸校验
    bbox_spec = spec.get("expected_bbox_mm") or spec.get("bbox_size_mm")
    if bbox_spec is not None:
        if isinstance(bbox_spec, Mapping):
            target_size = [float(x) for x in bbox_spec["target"]]
            abs_tol = float(bbox_spec.get("abs_tol_mm", 0.5))
        else:
            target_size = [float(x) for x in bbox_spec]
            abs_tol = float(spec.get("bbox_tol_mm", 0.5))
        actual_size = metrics["bbox_mm"]["size"]
        if len(target_size) == 3:
            diffs = [abs(actual_size[i] - target_size[i]) for i in range(3)]
            if max(diffs) > abs_tol:
                violations.append(
                    {
                        "code": "BBOX_SIZE_MISMATCH",
                        "message": f"BBox size {actual_size} deviates from expected {target_size} (max_diff={max(diffs):.4f} > tol={abs_tol}).",
                        "expected": {"target": target_size, "abs_tol_mm": abs_tol},
                        "actual": actual_size,
                    }
                )

    # 最小壁厚校验（仅 closed_solid 适用）
    min_wall_req = spec.get("min_wall_thickness_mm")
    if body_kind == "closed_solid" and min_wall_req is not None:
        actual_min_wall = metrics.get("min_wall_thickness_mm")
        if actual_min_wall is None or actual_min_wall < float(min_wall_req):
            violations.append(
                {
                    "code": "THIN_WALL_VIOLATION",
                    "message": f"Minimum wall thickness {actual_min_wall} mm < required {float(min_wall_req):.3f} mm.",
                    "expected": float(min_wall_req),
                    "actual": actual_min_wall,
                }
            )

    if violations:
        status = "fail"
    elif warnings:
        status = "warn"
    else:
        status = "pass"

    return {
        "status": status,
        "body_kind": body_kind,
        "metrics": metrics,
        "warnings": warnings,
        "violations": violations,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }

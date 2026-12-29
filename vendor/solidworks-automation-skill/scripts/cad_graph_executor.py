# -*- coding: utf-8 -*-
"""
SolidWorks 生产级特征图执行引擎 (CADGraphExecutor)
vendor/solidworks-automation-skill/scripts/cad_graph_executor.py

设计定位：
1. 消费 Feature Graph IR，进行 DAG 结构校验与 Kahn 确定性拓扑时序执行；
2. 调度 STA Worker 执行线程，严格遵循 SolidWorks Out-of-Process COM 单线程单元（STA）规范；
3. 与 CADTaskContext / CADTaskRollbackManager 深度联动，建立严密的建模任务生命周期与回滚安全闭环；
4. 调度 sw_part.py 等原子 CAD 建模方法，支持草图几何、拉伸凸台/切除、旋转、圆角、倒角、孔向导与阵列；
5. 提供细粒度的节点执行状态转移（PENDING -> RUNNING -> SUCCEEDED / FAILED / SKIPPED / ROLLED_BACK）；
6. 智能实体名称继承：下游特征若未指定草图名，自动从已成功的父草图节点继承 CAD 实体句柄；
7. 故障捕获与局域隔离控制：节点执行失败时精确定位，自动跳过受其波及的下游依赖子图；
8. 结构化执行结果返回（包含每步耗时、节点状态、实体追踪、质量属性、包围盒与诊断报告）；
9. 支持依赖注入与 Adapter 模式，可在离线/Mock 环境与真实 SolidWorks 环境无缝运行。
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

# 引入本skill内模块，支持独立运行与包内导入
try:
    from .feature_graph_ir import (
        FeatureGraphIR,
        FeatureNode,
        FeatureType,
        NodeStatus,
        CyclicDependencyError,
        UndefinedDependencyError,
        compile_feature_graph_from_dict,
        AssemblyGraphIR,
        compile_assembly_graph_from_dict,
    )
    from .sw_connect import (
        activate_document,
        close_document_verified,
        connect_solidworks,
        get_com_member,
        new_document,
        save_document,
        get_sta_worker,
    )
    from .cad_task_context import (
        CADTaskContext,
        CADTaskRollbackManager,
        FeatureCleanupManager,
        DocumentLifecycleManager,
        TaskStatus,
        CleanupStatus,
        RollbackStatus,
        RollbackResult,
    )
    from .sw_part import (
        _callout_variant,
        start_sketch,
        end_sketch,
        sketch_line,
        sketch_rectangle,
        sketch_corner_rectangle,
        sketch_circle,
        sketch_arc,
        sketch_polygon,
        sketch_slot,
        sketch_spline,
        extrude_boss,
        extrude_cut,
        extrude_midplane,
        revolve_boss,
        revolve_cut,
        fillet,
        chamfer,
        shell,
        mirror_feature,
        draft,
        combine,
        linear_pattern,
        circular_pattern,
        hole_wizard,
        current_sketch_name,
    )
    from .sw_measure import (
        collect_mass_properties,
        collect_bounding_box,
    )
except ImportError:
    from feature_graph_ir import (
        FeatureGraphIR,
        FeatureNode,
        FeatureType,
        NodeStatus,
        CyclicDependencyError,
        UndefinedDependencyError,
        compile_feature_graph_from_dict,
        AssemblyGraphIR,
        compile_assembly_graph_from_dict,
    )
    from sw_connect import (
        activate_document,
        close_document_verified,
        connect_solidworks,
        get_com_member,
        new_document,
        save_document,
        get_sta_worker,
    )
    from cad_task_context import (
        CADTaskContext,
        CADTaskRollbackManager,
        FeatureCleanupManager,
        DocumentLifecycleManager,
        TaskStatus,
        CleanupStatus,
        RollbackStatus,
        RollbackResult,
    )
    from sw_part import (
        _callout_variant,
        start_sketch,
        end_sketch,
        sketch_line,
        sketch_rectangle,
        sketch_corner_rectangle,
        sketch_circle,
        sketch_arc,
        sketch_polygon,
        sketch_slot,
        sketch_spline,
        extrude_boss,
        extrude_cut,
        extrude_midplane,
        revolve_boss,
        revolve_cut,
        fillet,
        chamfer,
        shell,
        mirror_feature,
        draft,
        combine,
        linear_pattern,
        circular_pattern,
        hole_wizard,
        current_sketch_name,
    )
    from sw_measure import (
        collect_mass_properties,
        collect_bounding_box,
    )

logger = logging.getLogger("solidworks_cad_executor")


@dataclass
class NodeExecutionRecord:
    """单个节点的执行追踪记录。"""
    node_id: str
    feature_type: str
    feature_name: str
    status: NodeStatus
    start_time: float = 0.0
    end_time: float = 0.0
    duration_ms: float = 0.0
    created_cad_entity: Optional[str] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionResult:
    """完整特征图执行的结构化输出结果。"""
    success: bool
    graph_id: str
    target_part_name: str
    total_nodes: int
    executed_count: int
    status: str = "FAILED"  # COMPLETED, FAILED, ROLLED_BACK, PARTIAL_ROLLED_BACK
    execution_id: str = ""
    created_document: Optional[Dict[str, Any]] = None
    succeeded_nodes: List[str] = field(default_factory=list)
    failed_nodes: List[str] = field(default_factory=list)
    skipped_nodes: List[str] = field(default_factory=list)
    rolled_back_nodes: List[str] = field(default_factory=list)
    node_records: Dict[str, NodeExecutionRecord] = field(default_factory=dict)
    created_features: List[str] = field(default_factory=list)
    rollback_status: str = "NOT_NEEDED"  # NOT_NEEDED, SUCCESS, PARTIAL, FAILED
    rollback_errors: List[str] = field(default_factory=list)
    duration_ms: float = 0.0
    mass_properties: Optional[Dict[str, float]] = None
    bounding_box: Optional[Dict[str, float]] = None
    saved_file_path: Optional[str] = None
    task_id: Optional[str] = None
    rollback_occurred: bool = False
    diagnostics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """将执行结果序列化为普通字典，适配 MCP JSON-RPC 返回格式。"""
        records_dict = {}
        for nid, r in self.node_records.items():
            records_dict[nid] = {
                "node_id": r.node_id,
                "feature_type": r.feature_type,
                "feature_name": r.feature_name,
                "status": r.status.value if hasattr(r.status, "value") else str(r.status),
                "duration_ms": round(r.duration_ms, 2),
                "created_cad_entity": r.created_cad_entity,
                "error_type": r.error_type,
                "error_message": r.error_message,
                "details": r.details,
            }

        return {
            "success": self.success,
            "status": self.status,
            "execution_id": self.execution_id or self.task_id or "",
            "graph_id": self.graph_id,
            "target_part_name": self.target_part_name,
            "total_nodes": self.total_nodes,
            "executed_count": self.executed_count,
            "duration_ms": round(self.duration_ms, 2),
            "created_document": self.created_document,
            "succeeded_nodes": self.succeeded_nodes,
            "failed_nodes": self.failed_nodes,
            "skipped_nodes": self.skipped_nodes,
            "rolled_back_nodes": self.rolled_back_nodes,
            "node_records": records_dict,
            "node_results": records_dict,
            "created_features": self.created_features,
            "rollback_status": self.rollback_status,
            "rollback_errors": self.rollback_errors,
            "mass_properties": self.mass_properties,
            "bounding_box": self.bounding_box,
            "saved_file_path": self.saved_file_path,
            "task_id": self.task_id,
            "rollback_occurred": self.rollback_occurred,
            "diagnostics": self.diagnostics,
        }


def _dim_m(params: Dict[str, Any], key_m: str, key_mm: str, default: Optional[float] = None) -> Optional[float]:
    """统一兼容米键 (*_m) 与毫米键 (*_mm -> /1000.0)。"""
    if key_m in params and params[key_m] is not None:
        return float(params[key_m])
    if key_mm in params and params[key_mm] is not None:
        return float(params[key_mm]) / 1000.0
    return default


def _snapshot_feature_names(model: Any) -> Set[str]:
    """采样当前模型特征树中的特征名集合，用于回滚脏特征差集捕获。"""
    names: Set[str] = set()
    if model is None:
        return names
    try:
        feat = get_com_member(model, "FirstFeature", default=None)
        seen = 0
        while feat is not None and seen < 2000:
            seen += 1
            try:
                fname = getattr(feat, "Name", None)
                if isinstance(fname, str) and fname:
                    names.add(fname)
                next_fn = getattr(feat, "GetNextFeature", None)
                feat = next_fn() if callable(next_fn) else None
            except Exception:
                break
    except Exception:
        pass
    return names


class CADGraphExecutor:
    """
    生产级 CAD 特征图执行引擎。
    负责接收 FeatureGraphIR，调度 STA Worker 并在 SolidWorks 进程中安全执行。
    """

    def __init__(
        self,
        sta_worker=None,
        sw_app=None,
        enable_task_context: bool = True,
        auto_rollback_on_failure: bool = True,
    ):
        """
        初始化执行引擎。
        支持外部依赖注入（用于 Mock 测试与脱机验证）。
        """
        self._sta_worker = sta_worker
        self._sw_app = sw_app
        self._last_sw_app: Optional[Any] = None
        self._enable_task_context = enable_task_context
        self._auto_rollback = auto_rollback_on_failure
        self.last_model_doc: Optional[Any] = None

    def _get_worker(self):
        if self._sta_worker is not None:
            return self._sta_worker
        try:
            return get_sta_worker()
        except Exception as e:
            logger.warning(f"无法获取 STA Worker: {e}")
            return None

    def execute(
        self,
        graph_input: Any,
        output_part_path: Optional[str] = None,
        model_doc: Optional[Any] = None,
        collect_metrics: bool = True,
        close_on_finish: bool = False,
        preflight_dfm: bool = False,
        apply_equations: bool = True,
    ) -> ExecutionResult:
        """
        统一外部执行入口。
        1. 静态解析与 DAG 依赖校验；
        2. 调度 STA Worker 执行线程，确保遵循 COM 规范；
        3. 捕获全局异常并返回结构化执行报告。
        """
        # 1. 结构与 DAG 校验
        if isinstance(graph_input, dict):
            ir_graph = compile_feature_graph_from_dict(graph_input)
        elif isinstance(graph_input, FeatureGraphIR):
            ir_graph = graph_input
            ir_graph.validate_dag()
        else:
            raise TypeError(f"不支持的图输入类型: {type(graph_input)}")

        worker = self._get_worker()
        # 若存在 STA Worker 且当前线程不是 Worker 线程，通过 Worker 派发执行
        if worker is not None and hasattr(worker, "execute"):
            return worker.execute(
                lambda: self._execute_internal(
                    ir_graph=ir_graph,
                    output_part_path=output_part_path,
                    model_doc=model_doc,
                    collect_metrics=collect_metrics,
                    close_on_finish=close_on_finish,
                    preflight_dfm=preflight_dfm,
                    apply_equations=apply_equations,
                )
            )

        # 否则直接在当前线程执行（例如 Mock 测试环境或无 STA 模式）
        return self._execute_internal(
            ir_graph=ir_graph,
            output_part_path=output_part_path,
            model_doc=model_doc,
            collect_metrics=collect_metrics,
            close_on_finish=close_on_finish,
            preflight_dfm=preflight_dfm,
            apply_equations=apply_equations,
        )

    def _execute_internal(
        self,
        ir_graph: FeatureGraphIR,
        output_part_path: Optional[str],
        model_doc: Optional[Any],
        collect_metrics: bool,
        close_on_finish: bool,
        preflight_dfm: bool = False,
        apply_equations: bool = True,
    ) -> ExecutionResult:
        """实际在 STA 线程中运行的执行主循环。"""
        task_id = f"graph_task_{ir_graph.graph_id}_{int(time.time()*1000)}"
        task_ctx: Optional[CADTaskContext] = None
        rollback_mgr: Optional[CADTaskRollbackManager] = None

        if self._enable_task_context:
            task_ctx = CADTaskContext(task_id=task_id)
            task_ctx.status = TaskStatus.RUNNING

        sw = self._sw_app
        created_doc = False
        model = model_doc

        # 0. 节点状态隔离重置，防止同一 IR 图重入执行时携带历史状态污染
        self._current_graph = ir_graph
        for n in ir_graph.nodes.values():
            n.status = NodeStatus.PENDING
            n.created_cad_entity = None

        start_wall_time = time.time()
        # 初始化执行结果容器
        result = ExecutionResult(
            success=False,
            status="FAILED",
            execution_id=task_id,
            graph_id=ir_graph.graph_id,
            target_part_name=ir_graph.target_part_name,
            total_nodes=len(ir_graph.nodes),
            executed_count=0,
            task_id=task_id,
        )

        try:
            # 1.5 符号化表达式展开与可选 DFM 执行前静态预检
            try:
                from .sw_symbolic_dfm import (
                    apply_equations_to_model,
                    preflight_dfm_and_constraints,
                    resolve_symbolic_parameters,
                )
            except ImportError:
                from sw_symbolic_dfm import (
                    apply_equations_to_model,
                    preflight_dfm_and_constraints,
                    resolve_symbolic_parameters,
                )

            node_dicts = [
                {
                    "id": nid,
                    "type": n.type.value if hasattr(n.type, "value") else str(n.type),
                    "name": n.name,
                    "parameters": dict(n.parameters or {}),
                    "depends_on": list(n.depends_on or []),
                }
                for nid, n in ir_graph.nodes.items()
            ]
            resolved_list, _resolved_env, _sym_findings = resolve_symbolic_parameters(
                node_dicts,
                equations=ir_graph.equations or None,
            )
            resolved_params_map: Dict[str, Dict[str, Any]] = {
                item["id"]: dict(item.get("parameters") or {}) for item in resolved_list
            }
            self._resolved_params_map = resolved_params_map
            if preflight_dfm:
                dfm_res = preflight_dfm_and_constraints(
                    node_dicts,
                    equations=ir_graph.equations or None,
                )
                result.diagnostics["dfm_preflight"] = dfm_res
                if int(dfm_res.get("error_count", 0)) > 0:
                    result.status = "FAILED"
                    result.diagnostics["primary_failure"] = "DFM_PREFLIGHT_FAILED"
                    result.duration_ms = (time.time() - start_wall_time) * 1000.0
                    return result

            # 2. 如果未传入已有模型，则连接 SolidWorks 并创建新零件
            if model is None:
                if sw is None:
                    sw, active_doc = connect_solidworks(wait_seconds=15, visible=False)
                    if sw is None:
                        raise RuntimeError("无法连接到本地 SolidWorks COM 实例")
                    self._last_sw_app = sw
                model = new_document(sw, "part")
                if model is None:
                    raise RuntimeError("无法创建 SolidWorks 零件文档")
                created_doc = True

            self.last_model_doc = model

            if model is not None:
                doc_title = str(get_com_member(model, "GetTitle") or "Part1")
                doc_path = str(get_com_member(model, "GetPathName") or "")
                effective_path = doc_path or (output_part_path or f"{doc_title}.SLDPRT")
                result.created_document = {
                    "title": doc_title,
                    "path": effective_path,
                    "is_newly_created": created_doc,
                }
                if task_ctx is not None:
                    register_path = effective_path
                    if created_doc and doc_path == "" and output_part_path and os.path.exists(output_part_path):
                        register_path = ""
                    task_ctx.register_document(
                        model=model,
                        title=doc_title,
                        path=register_path,
                        is_newly_created=created_doc,
                    )
                if apply_equations and ir_graph.equations:
                    try:
                        eq_res = apply_equations_to_model(model, ir_graph.equations)
                        result.diagnostics["equations_applied"] = eq_res
                    except Exception as eq_err:
                        result.diagnostics["equations_error"] = str(eq_err)

            # 3. 获取 Kahn 拓扑排序时序计划
            ordered_nodes = ir_graph.topological_sort()

            # 节点执行追踪表与实体继承映射表 (node_id -> cad_entity_name)
            node_entity_map: Dict[str, str] = {}
            failed_node_ids: Set[str] = set()
            skipped_node_ids: Set[str] = set()

            for node in ordered_nodes:
                rec = NodeExecutionRecord(
                    node_id=node.id,
                    feature_type=node.type.value if hasattr(node.type, "value") else str(node.type),
                    feature_name=node.name,
                    status=NodeStatus.PENDING,
                )
                result.node_records[node.id] = rec

                # 4. 依赖满足性检查：若前置依赖中有任何一个失败或跳过，当前节点自动跳过
                unmet_deps = [dep for dep in node.depends_on if dep in failed_node_ids or dep in skipped_node_ids]
                if unmet_deps:
                    node.status = NodeStatus.SKIPPED
                    rec.status = NodeStatus.SKIPPED
                    rec.error_type = "DependencyFailedError"
                    rec.error_message = f"前置依赖节点未就绪: {unmet_deps}"
                    skipped_node_ids.add(node.id)
                    if node.id not in result.skipped_nodes:
                        result.skipped_nodes.append(node.id)
                    continue

                # 5. 执行当前节点
                node.status = NodeStatus.RUNNING
                rec.status = NodeStatus.RUNNING
                rec.start_time = time.time()
                result.executed_count += 1

                pre_feats = _snapshot_feature_names(model)
                self._last_dispatch_diagnostics = {}
                try:
                    cad_entity_name = self._dispatch_feature(
                        model=model,
                        node=node,
                        node_entity_map=node_entity_map,
                    )
                    if getattr(self, "_last_dispatch_diagnostics", None):
                        result.diagnostics.update(self._last_dispatch_diagnostics)
                    rec.end_time = time.time()
                    rec.duration_ms = (rec.end_time - rec.start_time) * 1000.0
                    rec.status = NodeStatus.SUCCEEDED
                    rec.created_cad_entity = cad_entity_name
                    node.status = NodeStatus.SUCCEEDED
                    node.created_cad_entity = cad_entity_name

                    if cad_entity_name:
                        node_entity_map[node.id] = cad_entity_name
                        result.created_features.append(cad_entity_name)
                        if task_ctx is not None:
                            task_ctx.register_feature(cad_entity_name, node.type.value)

                    result.succeeded_nodes.append(node.id)

                except Exception as ex:
                    # 修复脏特征回滚漏洞：捕获 _dispatch_feature 抛异常前已写入特征树的半成品特征
                    if task_ctx is not None:
                        post_feats = _snapshot_feature_names(model)
                        for dirty_name in sorted(post_feats - pre_feats):
                            task_ctx.register_feature(dirty_name, node.type.value)
                    rec.end_time = time.time()
                    rec.duration_ms = (rec.end_time - rec.start_time) * 1000.0
                    rec.status = NodeStatus.FAILED
                    rec.error_type = type(ex).__name__
                    rec.error_message = str(ex)
                    node.status = NodeStatus.FAILED

                    failed_node_ids.add(node.id)
                    result.failed_nodes.append(node.id)
                    logger.error(f"特征节点 [{node.id}:{node.name}] 执行失败: {ex}", exc_info=True)

                    # 触发局域波及分析：将受影响的下游依赖子图全部标记为 SKIPPED
                    downstream_affected = ir_graph.get_reverse_rollback_subgraph(node.id)
                    for down_id in downstream_affected:
                        if down_id != node.id and down_id not in failed_node_ids and down_id not in skipped_node_ids:
                            skipped_node_ids.add(down_id)
                            if down_id not in result.skipped_nodes:
                                result.skipped_nodes.append(down_id)
                            if down_id in ir_graph.nodes:
                                ir_graph.nodes[down_id].status = NodeStatus.SKIPPED
                            if down_id not in result.node_records:
                                down_node = ir_graph.nodes.get(down_id)
                                result.node_records[down_id] = NodeExecutionRecord(
                                    node_id=down_id,
                                    feature_type=down_node.type.value if down_node else "UNKNOWN",
                                    feature_name=down_node.name if down_node else down_id,
                                    status=NodeStatus.SKIPPED,
                                    error_type="DependencyFailedError",
                                    error_message=f"前置依赖节点 [{node.id}] 故障导致级联跳过",
                                )
                            else:
                                result.node_records[down_id].status = NodeStatus.SKIPPED
                                result.node_records[down_id].error_type = "DependencyFailedError"
                                result.node_records[down_id].error_message = f"前置依赖节点 [{node.id}] 故障导致级联跳过"

                    result.diagnostics[f"failure_{node.id}"] = {
                        "error_type": type(ex).__name__,
                        "error_message": str(ex),
                        "downstream_affected": downstream_affected,
                    }

                    # 若启用了自动回滚，对当前任务启动保护并中止后续执行
                    if self._auto_rollback and task_ctx is not None:
                        result.rollback_occurred = True
                        primary_err = f"节点 {node.id} 执行失败: {ex}"
                        task_ctx.errors.append(primary_err)
                        result.diagnostics["primary_failure"] = primary_err
                        try:
                            rollback_mgr = CADTaskRollbackManager(context=task_ctx, sw_app=sw)
                            rb_res = rollback_mgr.rollback()
                            result.rollback_status = rb_res.status.value
                            result.rollback_errors = list(rb_res.errors)

                            # 标注已创建的实体为回滚状态
                            for r_nid, r_rec in result.node_records.items():
                                if r_rec.status == NodeStatus.SUCCEEDED and r_rec.created_cad_entity:
                                    r_rec.status = NodeStatus.ROLLED_BACK
                                    result.rolled_back_nodes.append(r_nid)

                            if rb_res.status == RollbackStatus.SUCCESS:
                                result.status = "ROLLED_BACK"
                            elif rb_res.status == RollbackStatus.PARTIAL:
                                result.status = "PARTIAL_ROLLED_BACK"
                            else:
                                result.status = "FAILED"
                        except Exception as rb_err:
                            logger.error(f"任务回滚出现二次异常: {rb_err}")
                            result.rollback_status = "FAILED"
                            result.rollback_errors.append(f"二次异常: {str(rb_err)}")
                            result.diagnostics["rollback_error"] = str(rb_err)
                            result.status = "FAILED"
                        break
                    # 若未启用自动回滚，允许主循环继续处理其他不相关的并行独立分支

            # 6. 计算整体成功状态
            result.duration_ms = (time.time() - start_wall_time) * 1000.0
            if len(result.failed_nodes) == 0 and len(result.succeeded_nodes) == len(ordered_nodes):
                result.success = True
                result.status = "COMPLETED"
                result.rollback_status = "NOT_NEEDED"
                if task_ctx is not None:
                    task_ctx.status = TaskStatus.COMPLETED

                # 重建模型
                try:
                    rebuild_code = get_com_member(model, "EditRebuild3")
                    if rebuild_code is False:
                        result.diagnostics["rebuild_warning"] = "EditRebuild3 返回 False"
                except Exception as reb_err:
                    result.diagnostics["rebuild_warning"] = str(reb_err)

                # 落盘保存
                if output_part_path:
                    try:
                        saved = save_document(model, output_part_path)
                        if saved is False:
                            logger.warning("保存文档失败: save_document returned False")
                            result.diagnostics["save_error"] = "save_document returned False"
                        else:
                            result.saved_file_path = output_part_path
                    except Exception as save_err:
                        logger.warning(f"保存文档失败: {save_err}")
                        result.diagnostics["save_error"] = str(save_err)

                # 测量几何质量属性
                if collect_metrics:
                    try:
                        result.mass_properties = collect_mass_properties(model)
                    except Exception as m_err:
                        logger.debug(f"提取质量属性异常: {m_err}")
                    try:
                        result.bounding_box = collect_bounding_box(model)
                    except Exception as b_err:
                        logger.debug(f"提取包围盒异常: {b_err}")
                    try:
                        raw_bodies = get_com_member(model, "GetBodies2", 0, True, default=None)
                        if isinstance(raw_bodies, (list, tuple)):
                            result.diagnostics["solid_body_count"] = len(raw_bodies)
                    except Exception as body_err:
                        logger.debug(f"提取实体数量异常: {body_err}")

            return result

        finally:
            self._resolved_params_map = None
            # 7. 清理或关闭文档
            # 安全铁律：只有由本任务全新创建的文档 (created_doc=True) 才允许自动关闭，绝对不得误关用户已有文档！
            if close_on_finish and created_doc and sw is not None and model is not None:
                try:
                    # 检查是否此前回滚流程已经安全关闭过
                    already_closed = False
                    if task_ctx is not None:
                        for d in task_ctx.tracked_documents.values():
                            if d.is_newly_created and d.closed:
                                already_closed = True
                                break
                    if not already_closed:
                        close_info = close_document_verified(sw, model=model)
                        result.diagnostics["close_verified"] = close_info
                    self.last_model_doc = None
                except Exception as close_err:
                    # 清理异常只记录诊断，绝不覆盖建模原始错误
                    result.diagnostics["close_doc_error"] = str(close_err)

    def _dispatch_feature(
        self,
        model: Any,
        node: FeatureNode,
        node_entity_map: Dict[str, str],
        *args,
        diagnostics: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> Optional[str]:
        """
        根据节点特征类型分发执行底层的 CAD API。
        同时支持从前置节点自动继承实体名称句柄。
        """
        ftype = node.type
        params_override = kwargs.get("params_override")
        if params_override is None:
            rmap = getattr(self, "_resolved_params_map", None)
            if isinstance(rmap, dict) and node.id in rmap:
                params_override = rmap[node.id]
        args = dict(params_override if params_override is not None else node.parameters)

        # 辅助解析前置多个草图名称（按 depends_on 顺序）
        def resolve_parent_sketches() -> List[str]:
            cur_graph = getattr(self, "_current_graph", None)
            sketches: List[str] = []
            for dep_id in node.depends_on:
                dep_node = cur_graph.nodes.get(dep_id) if cur_graph else None
                if dep_node and dep_node.type == FeatureType.SKETCH_2D:
                    name = node_entity_map.get(dep_id) or dep_node.created_cad_entity or dep_node.name
                    if name:
                        sketches.append(name)
            return sketches

        # 辅助解析前置草图名称
        def resolve_parent_sketch() -> str:
            # 1. 显式指定的草图名优先级最高
            if "sketch_name" in args and args["sketch_name"]:
                return str(args["sketch_name"])

            # 2. 严格从依赖列表中逆序检索最近的有效草图类型节点
            cur_graph = getattr(self, "_current_graph", None)
            for dep_id in reversed(node.depends_on):
                dep_node = cur_graph.nodes.get(dep_id) if cur_graph else None
                # 只有草图节点才能被拉伸/旋转等实体特征作为轮廓消费
                if dep_node and dep_node.type == FeatureType.SKETCH_2D:
                    if dep_id in node_entity_map:
                        return node_entity_map[dep_id]
                    elif dep_node.created_cad_entity:
                        return dep_node.created_cad_entity
                    elif dep_node.name:
                        return dep_node.name

            # 3. 若依赖链未显式提供草图，且当前特征属于强依赖草图的特征，抛出确定性异常
            raise ValueError(
                f"特征节点 [{node.id}:{node.name}] (类型 {ftype}) 缺少必需的草图依赖引用。"
                f"未在 depends_on: {node.depends_on} 中解析到有效的已执行草图实体。"
            )

        # -------------------------------------------------------------
        # 1. 2D 草图 (SKETCH_2D)
        # -------------------------------------------------------------
        if ftype == FeatureType.SKETCH_2D:
            if args.get("offset_mm") is not None or args.get("offset_m") is not None:
                raise ValueError("SKETCH_2D 不支持直接指定 offset_mm/offset_m，请先通过 REFERENCE_PLANE 创建偏移基准面再引用。")

            def _req_dim_m(d: Dict[str, Any], key_m: str, key_mm: str, ctx: str) -> float:
                val = _dim_m(d, key_m, key_mm, default=None)
                if val is None:
                    raise ValueError(f"SKETCH_2D {ctx} 缺少必需尺寸/坐标 {key_m}/{key_mm}")
                return float(val)

            plane_name = args.get("plane", "Front Plane")
            start_sketch(model, plane_name=plane_name)
            if node.name:
                try:
                    act_sk = model.SketchManager.ActiveSketch
                    if act_sk:
                        act_sk.Name = node.name
                except Exception:
                    pass

            rect_lines = None
            circle_obj = None

            # 若定义了中心旋转轴，提前绘制构造线
            if "centerline" in args and isinstance(args["centerline"], dict):
                cl = args["centerline"]
                model.SketchManager.CreateCenterLine(
                    float(_dim_m(cl, "x1_m", "x1_mm", default=0.0)),
                    float(_dim_m(cl, "y1_m", "y1_mm", default=0.0)),
                    0.0,
                    float(_dim_m(cl, "x2_m", "x2_mm", default=0.0)),
                    float(_dim_m(cl, "y2_m", "y2_mm", default=0.0)),
                    0.0,
                )

            def _mark_construction(seg_or_list: Any) -> None:
                if seg_or_list is None:
                    return
                segs = seg_or_list if isinstance(seg_or_list, (list, tuple)) else [seg_or_list]
                for seg in segs:
                    if seg is not None:
                        try:
                            seg.ConstructionGeometry = True
                        except Exception:
                            pass

            def _draw_entity(etype: str, eargs: Dict[str, Any]) -> Any:
                nonlocal rect_lines, circle_obj
                if etype == "rectangle":
                    w = _req_dim_m(eargs, "width_m", "width_mm", "rectangle")
                    h = _req_dim_m(eargs, "height_m", "height_mm", "rectangle")
                    cx_v = float(_dim_m(eargs, "cx_m", "cx_mm", default=0.0))
                    cy_v = float(_dim_m(eargs, "cy_m", "cy_mm", default=0.0))
                    return sketch_rectangle(model, cx_v, cy_v, w, h)
                elif etype == "corner_rectangle":
                    x1_v = _req_dim_m(eargs, "x1_m", "x1_mm", "corner_rectangle")
                    y1_v = _req_dim_m(eargs, "y1_m", "y1_mm", "corner_rectangle")
                    x2_v = _req_dim_m(eargs, "x2_m", "x2_mm", "corner_rectangle")
                    y2_v = _req_dim_m(eargs, "y2_m", "y2_mm", "corner_rectangle")
                    res = sketch_corner_rectangle(model, x1_v, y1_v, x2_v, y2_v)
                    rect_lines = res
                    return res
                elif etype == "circle":
                    r_v = _dim_m(eargs, "radius_m", "radius_mm", default=None)
                    if r_v is None:
                        dia_v = _dim_m(eargs, "diameter_m", "diameter_mm", default=None)
                        if dia_v is not None:
                            r_v = float(dia_v) / 2.0
                    if r_v is None:
                        raise ValueError("SKETCH_2D circle 缺少必需尺寸 radius_m/radius_mm")
                    cx_v = float(_dim_m(eargs, "cx_m", "cx_mm", default=0.0))
                    cy_v = float(_dim_m(eargs, "cy_m", "cy_mm", default=0.0))
                    res = sketch_circle(model, cx_v, cy_v, float(r_v))
                    circle_obj = res
                    return res
                elif etype == "line":
                    return sketch_line(
                        model,
                        _req_dim_m(eargs, "x1_m", "x1_mm", "line"),
                        _req_dim_m(eargs, "y1_m", "y1_mm", "line"),
                        _req_dim_m(eargs, "x2_m", "x2_mm", "line"),
                        _req_dim_m(eargs, "y2_m", "y2_mm", "line"),
                    )
                elif etype == "centerline":
                    return model.SketchManager.CreateCenterLine(
                        float(_dim_m(eargs, "x1_m", "x1_mm", default=0.0)),
                        float(_dim_m(eargs, "y1_m", "y1_mm", default=0.0)),
                        0.0,
                        float(_dim_m(eargs, "x2_m", "x2_mm", default=0.0)),
                        float(_dim_m(eargs, "y2_m", "y2_mm", default=0.0)),
                        0.0,
                    )
                elif etype == "arc":
                    return sketch_arc(
                        model,
                        float(_dim_m(eargs, "cx_m", "cx_mm", default=0.0)),
                        float(_dim_m(eargs, "cy_m", "cy_mm", default=0.0)),
                        _req_dim_m(eargs, "x1_m", "x1_mm", "arc"),
                        _req_dim_m(eargs, "y1_m", "y1_mm", "arc"),
                        _req_dim_m(eargs, "x2_m", "x2_mm", "arc"),
                        _req_dim_m(eargs, "y2_m", "y2_mm", "arc"),
                        int(eargs.get("direction", 1)),
                    )
                elif etype == "polygon":
                    return sketch_polygon(
                        model,
                        float(_dim_m(eargs, "cx_m", "cx_mm", default=0.0)),
                        float(_dim_m(eargs, "cy_m", "cy_mm", default=0.0)),
                        _req_dim_m(eargs, "radius_m", "radius_mm", "polygon"),
                        int(eargs.get("sides", 6)),
                    )
                elif etype == "slot":
                    return sketch_slot(
                        model,
                        _req_dim_m(eargs, "x1_m", "x1_mm", "slot"),
                        _req_dim_m(eargs, "y1_m", "y1_mm", "slot"),
                        _req_dim_m(eargs, "x2_m", "x2_mm", "slot"),
                        _req_dim_m(eargs, "y2_m", "y2_mm", "slot"),
                        _req_dim_m(eargs, "radius_m", "radius_mm", "slot"),
                    )
                elif etype == "spline":
                    return sketch_spline(model, eargs.get("points", []))
                else:
                    raise ValueError(f"未知的草图几何图元类型: {etype}")

            has_entities = isinstance(args.get("entities"), list) and len(args["entities"]) > 0
            has_profile_points = isinstance(args.get("profile_points"), list) and len(args["profile_points"]) > 0
            shape = args.get("shape", "rectangle")

            if has_entities or has_profile_points:
                if has_entities:
                    for ent in args["entities"]:
                        if not isinstance(ent, dict):
                            raise ValueError(f"SKETCH_2D entities 项必须为 dict，当前: {ent!r}")
                        etype = str(ent.get("type") or ent.get("shape") or "").strip().lower()
                        if not etype:
                            raise ValueError(f"SKETCH_2D entities 项缺少 type/shape 字段: {ent!r}")
                        created = _draw_entity(etype, ent)
                        if bool(ent.get("construction", False)):
                            _mark_construction(created)

                if has_profile_points:
                    pts = args["profile_points"]
                    if len(pts) < 2:
                        raise ValueError("SKETCH_2D profile_points 至少需要 2 个点")
                    norm_pts = [(float(pt[0]), float(pt[1])) for pt in pts]
                    for idx in range(len(norm_pts) - 1):
                        p1, p2 = norm_pts[idx], norm_pts[idx + 1]
                        sketch_line(model, p1[0], p1[1], p2[0], p2[1])
                    closed = bool(args.get("closed", True))
                    if closed and len(norm_pts) >= 3:
                        p_last, p_first = norm_pts[-1], norm_pts[0]
                        if math.hypot(p_last[0] - p_first[0], p_last[1] - p_first[1]) > 1e-12:
                            sketch_line(model, p_last[0], p_last[1], p_first[0], p_first[1])
            else:
                _draw_entity(shape, args)

            # 可选草图圆角（在草图退出前施加）
            sketch_fillets = args.get("sketch_fillets")
            if isinstance(sketch_fillets, list) and sketch_fillets:
                for sf in sketch_fillets:
                    if not isinstance(sf, dict):
                        continue
                    r_val = _dim_m(sf, "radius_m", "radius_mm", default=None)
                    if r_val is None:
                        raise ValueError(f"sketch_fillets 项缺少 radius_m/radius_mm: {sf!r}")
                    r_m = float(r_val)
                    if r_m <= 0.0:
                        raise ValueError(f"sketch_fillets 半径必须大于 0: {r_m}")
                    fx_m = _dim_m(sf, "x_m", "x_mm", default=None)
                    fy_m = _dim_m(sf, "y_m", "y_mm", default=None)
                    if fx_m is not None and fy_m is not None:
                        try:
                            model.ClearSelection2(True)
                            sel_ok = bool(
                                model.Extension.SelectByID2(
                                    "", "SKETCHPOINT", float(fx_m), float(fy_m), 0.0, False, 0, _callout_variant(), 0
                                )
                            )
                            if not sel_ok:
                                logger.warning(f"sketch_fillets 选点未命中草图点: ({fx_m}, {fy_m})")
                        except Exception as sel_err:
                            logger.warning(f"sketch_fillets 选点异常: {sel_err}")
                    model.SketchManager.CreateFillet(r_m, 1)

            # 若请求自动标注尺寸，在草图退出前施加真实 DisplayDimension
            if bool(args.get("add_dimensions", False)) and not (has_entities or has_profile_points):
                try:
                    try:
                        from .sw_part import _empty_callout
                    except Exception:
                        from sw_part import _empty_callout
                    if shape == "corner_rectangle" and rect_lines:
                        x1 = _req_dim_m(args, "x1_m", "x1_mm", "add_dimensions")
                        y1 = _req_dim_m(args, "y1_m", "y1_mm", "add_dimensions")
                        x2 = _req_dim_m(args, "x2_m", "x2_mm", "add_dimensions")
                        y2 = _req_dim_m(args, "y2_m", "y2_mm", "add_dimensions")
                        model.ClearSelection2(True)
                        rect_lines[0].Select4(False, _empty_callout())
                        model.AddDimension2((x1 + x2) / 2.0, y1 - 0.015, 0)
                        model.ClearSelection2(True)
                        rect_lines[1].Select4(False, _empty_callout())
                        model.AddDimension2(x2 + 0.015, (y1 + y2) / 2.0, 0)
                    elif shape == "circle" and circle_obj:
                        r = _req_dim_m(args, "radius_m", "radius_mm", "add_dimensions")
                        cx = float(_dim_m(args, "cx_m", "cx_mm", default=0.0))
                        cy = float(_dim_m(args, "cy_m", "cy_mm", default=0.0))
                        model.ClearSelection2(True)
                        circle_obj.Select4(False, _empty_callout())
                        model.AddDimension2(cx + r * 1.5, cy + r * 1.5, 0)
                except Exception as dim_err:
                    logger.warning(f"草图自动标注尺寸异常: {dim_err}")

            sketch_name = current_sketch_name(model, fallback=node.name or "Sketch1")
            end_sketch(model)
            return sketch_name

        # -------------------------------------------------------------
        # 2. 拉伸凸台 (EXTRUDE_BOSS)
        # -------------------------------------------------------------
        elif ftype == FeatureType.EXTRUDE_BOSS:
            sk_name = resolve_parent_sketch()
            depth_m = _dim_m(args, "depth_m", "depth_mm", default=None)
            if depth_m is None:
                raise ValueError("EXTRUDE_BOSS 缺少 depth_m/depth_mm")
            direction = bool(args.get("direction", True))
            merge = bool(args.get("merge", True))
            midplane = bool(args.get("midplane", False))

            if midplane:
                feat = extrude_midplane(model, sk_name, depth_m)
            else:
                feat = extrude_boss(model, sk_name, depth_m, direction=direction, merge=merge)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 凸台拉伸求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "Boss-Extrude1"

        # -------------------------------------------------------------
        # 3. 拉伸切除 (EXTRUDE_CUT)
        # -------------------------------------------------------------
        elif ftype == FeatureType.EXTRUDE_CUT:
            sk_name = resolve_parent_sketch()
            depth_m = _dim_m(args, "depth_m", "depth_mm", default=0.01)
            direction = bool(args.get("direction", False))
            flip = bool(args.get("flip", False))
            feat = extrude_cut(model, sk_name, depth_m, direction=direction, flip=flip)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 拉伸切除求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "Cut-Extrude1"

        # -------------------------------------------------------------
        # 4. 旋转凸台 (REVOLVE_BOSS)
        # -------------------------------------------------------------
        elif ftype == FeatureType.REVOLVE_BOSS:
            sk_name = resolve_parent_sketch()
            angle_rad = float(args.get("angle_rad", 6.283185307179586))
            axis_name = args.get("axis_name", None)
            feat = revolve_boss(model, sk_name, angle_rad, axis_sketch_name=axis_name)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 旋转凸台求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "Revolve1"

        # -------------------------------------------------------------
        # 4b. 旋转切除 (REVOLVE_CUT)
        # -------------------------------------------------------------
        elif ftype == FeatureType.REVOLVE_CUT:
            sk_name = resolve_parent_sketch()
            angle_rad = float(args.get("angle_rad", 6.283185307179586))
            axis_name = args.get("axis_sketch_name") or args.get("axis_name")
            feat = revolve_cut(model, sk_name, angle_rad, axis_sketch_name=axis_name)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 旋转切除求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "Cut-Revolve1"

        # -------------------------------------------------------------
        # 5. 圆角 (FILLET)
        # -------------------------------------------------------------
        elif ftype == FeatureType.FILLET:
            radius_m = _dim_m(args, "radius_m", "radius_mm")
            if radius_m is None:
                raise ValueError(f"FILLET 节点缺少 radius_m/radius_mm: [{node.id}:{node.name}]")
            edges = args.get("edges", None)
            edge_sem = args.get("edge_semantics")
            if isinstance(edge_sem, dict) and edge_sem:
                try:
                    from .sw_brep import select_edge_by_semantics
                except ImportError:
                    from sw_brep import select_edge_by_semantics
                sel_kwargs = dict(edge_sem)
                sel_kwargs.setdefault("clear_first", True)
                res_sel = select_edge_by_semantics(model, **sel_kwargs)
                if int(res_sel.get("selected_count", 0)) < 1:
                    raise RuntimeError(
                        f"FILLET 节点 [{node.id}:{node.name}] 未找到匹配 edge_semantics={edge_sem!r} 的边"
                    )
            elif not edges:
                try:
                    sm = getattr(model, "SelectionManager", None)
                    sel_cnt = int(sm.GetSelectedObjectCount2(-1)) if sm is not None and callable(getattr(sm, "GetSelectedObjectCount2", None)) else 0
                except Exception:
                    sel_cnt = 0
                if sel_cnt <= 0:
                    raise ValueError(f"FILLET 节点缺少 edge_semantics/edges 且当前无已选边: [{node.id}:{node.name}]")

            feat = fillet(model, float(radius_m), edges=edges)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 倒圆角特征求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "Fillet1"

        # -------------------------------------------------------------
        # 6. 倒角 (CHAMFER)
        # -------------------------------------------------------------
        elif ftype == FeatureType.CHAMFER:
            raw_distance_m = _dim_m(args, "distance_m", "distance_mm")
            if raw_distance_m is None:
                raise KeyError("distance_m")
            distance_m = float(raw_distance_m)
            angle_deg = float(args.get("angle_deg", 45.0))
            edge_sem = args.get("edge_semantics")
            if isinstance(edge_sem, dict) and edge_sem:
                try:
                    from .sw_brep import select_edge_by_semantics
                except ImportError:
                    from sw_brep import select_edge_by_semantics
                sel_kwargs = dict(edge_sem)
                sel_kwargs.setdefault("clear_first", True)
                res_sel = select_edge_by_semantics(model, **sel_kwargs)
                if int(res_sel.get("selected_count", 0)) < 1:
                    raise RuntimeError(
                        f"CHAMFER 节点 [{node.id}:{node.name}] 未找到匹配 edge_semantics={edge_sem!r} 的边"
                    )
            else:
                try:
                    sm = getattr(model, "SelectionManager", None)
                    sel_cnt = int(sm.GetSelectedObjectCount2(-1)) if sm is not None and callable(getattr(sm, "GetSelectedObjectCount2", None)) else 0
                except Exception:
                    sel_cnt = 0
                if sel_cnt <= 0:
                    raise ValueError(f"CHAMFER 节点缺少 edge_semantics 且当前无已选边: [{node.id}:{node.name}]")

            feat = chamfer(model, distance_m, angle_deg=angle_deg)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 倒角特征求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "Chamfer1"

        # -------------------------------------------------------------
        # 7. 线性阵列 (LINEAR_PATTERN)
        # -------------------------------------------------------------
        elif ftype == FeatureType.LINEAR_PATTERN:
            seed_feature = args.get("seed_feature")
            if not seed_feature:
                for dep_id in reversed(node.depends_on):
                    if dep_id in node_entity_map:
                        seed_feature = node_entity_map[dep_id]
                        break
            if not seed_feature:
                raise ValueError(f"线性阵列节点 [{node.id}] 缺少 seed_feature 母特征引用")

            first_dir = tuple(args.get("first_direction", [1.0, 0.0, 0.0]))
            spacing_m = float(args.get("spacing_m", 0.020))
            count = int(args.get("count", 2))
            second_dir = tuple(args.get("second_direction", [0.0, 0.0, 0.0]))
            second_spacing_m = float(args.get("second_spacing_m", 0.0))
            second_count = int(args.get("second_count", 1))

            try:
                from .sw_pattern import linear_pattern
            except Exception:
                from sw_pattern import linear_pattern

            feat = linear_pattern(
                model=model,
                feature_name=seed_feature,
                first=first_dir,
                spacing=spacing_m,
                count=count,
                second=second_dir,
                second_spacing=second_spacing_m,
                second_count=second_count,
            )
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "LinearPattern1"

        # -------------------------------------------------------------
        # 8. 圆周阵列 (CIRCULAR_PATTERN)
        # -------------------------------------------------------------
        elif ftype == FeatureType.CIRCULAR_PATTERN:
            seed_feature = args.get("seed_feature")
            if not seed_feature:
                for dep_id in reversed(node.depends_on):
                    if dep_id in node_entity_map:
                        seed_feature = node_entity_map[dep_id]
                        break
            if not seed_feature:
                raise ValueError(f"圆周阵列节点 [{node.id}] 缺少 seed_feature 母特征引用")

            axis = args.get("axis", "axis")
            angle_rad = float(args.get("angle_rad", 6.283185307179586))
            count = int(args.get("count", 4))
            equal_spacing = bool(args.get("equal_spacing", True))

            try:
                from .sw_pattern import circular_pattern
            except Exception:
                from sw_pattern import circular_pattern

            feat = circular_pattern(
                model=model,
                feature_name=seed_feature,
                axis=axis,
                angle=angle_rad,
                count=count,
                equal_spacing=equal_spacing,
            )
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            feat_name = getattr(feat, "Name", None) if hasattr(feat, "Name") else None
            return feat_name or node.name or "CircularPattern1"

        # -------------------------------------------------------------
        # 9. 异型孔向导 (HOLE_WIZARD)
        # -------------------------------------------------------------
        elif ftype == FeatureType.HOLE_WIZARD:
            try:
                from .sw_manufacturing import create_hole_wizard_native
            except ImportError:
                from sw_manufacturing import create_hole_wizard_native

            raw_ht = args.get("hole_type", "counterbore")
            int_to_type = {0: "counterbore", 1: "countersink", 2: "simple", 3: "tap"}
            hole_type = (
                int_to_type.get(raw_ht, "counterbore")
                if isinstance(raw_ht, int)
                else str(raw_ht or "counterbore")
            )
            standard = int(args.get("standard", 8))
            fastener_type = int(args.get("fastener_type", 139))
            size = str(args.get("size", "M6"))
            depth_m = _dim_m(args, "depth_m", "depth_mm")
            if depth_m is None:
                depth_m = float(args["depth"]) if args.get("depth") is not None else 0.02
            hole_dia_m = _dim_m(args, "hole_dia_m", "hole_dia_mm")
            if hole_dia_m is None:
                hole_dia_m = _dim_m(args, "diameter_m", "diameter_mm")
            if hole_dia_m is None:
                hole_dia_m = float(args["diameter"]) if args.get("diameter") is not None else 0.0066
            cb_dia_m = float(_dim_m(args, "counterbore_dia_m", "counterbore_dia_mm", default=0.011))
            cb_depth_m = float(_dim_m(args, "counterbore_depth_m", "counterbore_depth_mm", default=0.006))

            x = float(_dim_m(args, "x_m", "x_mm", default=0.0))
            y = float(_dim_m(args, "y_m", "y_mm", default=0.0))
            z = float(_dim_m(args, "z_m", "z_mm", default=0.0))
            positions = args.get("positions")
            position_coords: List[Tuple[float, float, float]] = []
            if isinstance(positions, list) and positions:
                for pos_item in positions:
                    if isinstance(pos_item, dict):
                        px = float(_dim_m(pos_item, "x_m", "x_mm", default=x))
                        py = float(_dim_m(pos_item, "y_m", "y_mm", default=y))
                        pz = float(_dim_m(pos_item, "z_m", "z_mm", default=z))
                        position_coords.append((px, py, pz))
                    elif isinstance(pos_item, (list, tuple)) and len(pos_item) >= 2:
                        px = float(pos_item[0])
                        py = float(pos_item[1])
                        pz = float(pos_item[2]) if len(pos_item) >= 3 else z
                        position_coords.append((px, py, pz))
            if not position_coords:
                position_coords = [(x, y, z)]

            face_sem = args.get("face_semantics")
            created_hole_names: List[str] = []
            for pos_idx, (px, py, pz) in enumerate(position_coords):
                if isinstance(face_sem, dict) and face_sem:
                    try:
                        from .sw_brep import select_face_by_semantics
                    except ImportError:
                        from sw_brep import select_face_by_semantics
                    sem_kwargs = dict(face_sem)
                    sem_kwargs.setdefault("clear_first", True)
                    if select_face_by_semantics(model, **sem_kwargs) is None:
                        raise RuntimeError(
                            f"HOLE_WIZARD 节点 [{node.id}:{node.name}] 未找到匹配 face_semantics={face_sem!r} 的面"
                        )

                feat = create_hole_wizard_native(
                    model,
                    hole_type=hole_type,
                    standard=standard,
                    fastener_type=fastener_type,
                    size=size,
                    depth_m=float(depth_m),
                    x_m=px,
                    y_m=py,
                    z_m=pz,
                    counterbore_dia_m=cb_dia_m,
                    counterbore_depth_m=cb_depth_m,
                    hole_dia_m=float(hole_dia_m),
                )
                if feat is False or feat is None:
                    raise RuntimeError(f"SolidWorks 异型孔向导特征求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
                feat_name = getattr(feat, "Name", None) or get_com_member(feat, "Name", default=None)
                if not feat_name or not str(feat_name).strip():
                    raise RuntimeError(f"SolidWorks 异型孔向导特征未返回有效特征名: [{node.id}:{node.name}]")
                if node.name:
                    target_name = node.name if pos_idx == 0 else f"{node.name}_{pos_idx + 1}"
                    try:
                        feat.Name = target_name
                        feat_name = getattr(feat, "Name", None) or target_name
                    except Exception:
                        pass
                created_hole_names.append(str(feat_name))
            return created_hole_names[0]

        # -------------------------------------------------------------
        # 10. 偏移基准面 (REFERENCE_PLANE)
        # -------------------------------------------------------------
        elif ftype == FeatureType.REFERENCE_PLANE:
            base_plane = str(args.get("base_plane") or args.get("plane") or "Front Plane")
            offset_m = _dim_m(args, "offset_m", "offset_mm", default=0.0) or 0.0
            try:
                from .sw_part import _get_plane_name_candidates
            except ImportError:
                from sw_part import _get_plane_name_candidates

            selected = False
            model.ClearSelection2(True)
            for cand in _get_plane_name_candidates(base_plane):
                try:
                    if model.Extension.SelectByID2(cand, "PLANE", 0, 0, 0, False, 0, _callout_variant(), 0):
                        selected = True
                        break
                except Exception:
                    continue
            if not selected:
                raise RuntimeError(f"无法选中偏移基准面的基础参考面: {base_plane}")

            first_constraint = 8 if offset_m >= 0 else (8 | 256)
            feat = model.FeatureManager.InsertRefPlane(
                first_constraint, abs(float(offset_m)), 0, 0.0, 0, 0.0
            )
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 偏移基准面创建失败: [{node.id}:{node.name}]")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "Plane1"

        # -------------------------------------------------------------
        # 11. 加强筋 (RIB)
        # -------------------------------------------------------------
        elif ftype == FeatureType.RIB:
            sk_name = resolve_parent_sketch()
            thickness_m = _dim_m(args, "thickness_m", "thickness_mm", default=0.005)
            extrude_dir = int(args.get("extrude_dir", 0))
            flip_material = bool(args.get("flip_material", False))
            try:
                from .sw_manufacturing import create_rib_native
            except ImportError:
                from sw_manufacturing import create_rib_native
            feat = create_rib_native(
                model,
                sk_name,
                float(thickness_m),
                extrude_dir=extrude_dir,
                flip_material=flip_material,
            )
            if feat is False:
                raise RuntimeError(f"SolidWorks 加强筋创建失败: [{node.id}:{node.name}]")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return (getattr(feat, "Name", None) if feat is not None else None) or node.name or "Rib1"

        # -------------------------------------------------------------
        # 12. 扫掠凸台 (SWEEP)
        # -------------------------------------------------------------
        elif ftype == FeatureType.SWEEP:
            profile_sketch = args.get("profile_sketch_name")
            path_sketch = args.get("path_sketch_name")
            if not profile_sketch or not path_sketch:
                sk_list = resolve_parent_sketches()
                if not profile_sketch and len(sk_list) >= 1:
                    profile_sketch = sk_list[0]
                if not path_sketch and len(sk_list) >= 2:
                    path_sketch = sk_list[1]
            if not profile_sketch or not path_sketch:
                raise ValueError(f"扫掠节点 [{node.id}:{node.name}] 需要 profile_sketch_name 与 path_sketch_name（或 2 个前置草图依赖）")
            try:
                from .sw_manufacturing import create_sweep_native
            except ImportError:
                from sw_manufacturing import create_sweep_native
            feat = create_sweep_native(model, str(profile_sketch), str(path_sketch))
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 扫掠创建失败: [{node.id}:{node.name}]")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "Sweep1"

        # -------------------------------------------------------------
        # 13. 放样凸台 (LOFT)
        # -------------------------------------------------------------
        elif ftype == FeatureType.LOFT:
            profiles = args.get("profile_sketch_names")
            if not profiles:
                profiles = resolve_parent_sketches()
            profiles = [str(p) for p in (profiles or [])]
            if len(profiles) < 2:
                raise ValueError(f"放样节点 [{node.id}:{node.name}] 至少需要 2 个截面草图")
            try:
                from .sw_manufacturing import create_loft_native
            except ImportError:
                from sw_manufacturing import create_loft_native
            feat = create_loft_native(model, profiles)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 放样创建失败: [{node.id}:{node.name}]")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "Loft1"

        # -------------------------------------------------------------
        # 14. 钣金基体法兰 (SHEET_METAL_BASE_FLANGE)
        # -------------------------------------------------------------
        elif ftype == FeatureType.SHEET_METAL_BASE_FLANGE:
            sk_name = resolve_parent_sketch()
            thickness_m = _dim_m(args, "thickness_m", "thickness_mm", default=0.002)
            bend_radius_m = _dim_m(args, "bend_radius_m", "bend_radius_mm", default=0.002)
            k_factor = float(args.get("k_factor", 0.5))
            try:
                from .sw_manufacturing import sheet_metal_base_flange
            except ImportError:
                from sw_manufacturing import sheet_metal_base_flange
            feat = sheet_metal_base_flange(
                model,
                sk_name,
                thickness_m=float(thickness_m),
                bend_radius_m=float(bend_radius_m),
                k_factor=k_factor,
            )
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 钣金基体法兰创建失败: [{node.id}:{node.name}]")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "BaseFlange1"

        # -------------------------------------------------------------
        # 15. 钣金边线法兰 (SHEET_METAL_EDGE_FLANGE)
        # -------------------------------------------------------------
        elif ftype == FeatureType.SHEET_METAL_EDGE_FLANGE:
            length_m = _dim_m(args, "length_m", "length_mm", default=0.02)
            angle_deg = float(args.get("angle_deg", 90.0))
            edge_index = int(args.get("edge_index", 0))
            edge_semantics = args.get("edge_semantics")
            try:
                from .sw_manufacturing import sheet_metal_edge_flange
            except ImportError:
                from sw_manufacturing import sheet_metal_edge_flange
            feat = sheet_metal_edge_flange(
                model,
                length_m=float(length_m),
                angle_deg=angle_deg,
                edge_index=edge_index,
                edge_semantics=edge_semantics,
            )
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 钣金边线法兰创建失败: [{node.id}:{node.name}]")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "EdgeFlange1"

        # -------------------------------------------------------------
        # 16. 抽壳 (SHELL)
        # -------------------------------------------------------------
        elif ftype == FeatureType.SHELL:
            thickness_m = _dim_m(args, "thickness_m", "thickness_mm", default=0.002)
            outward = bool(args.get("outward", False))
            face_sem = args.get("face_semantics")
            if face_sem:
                try:
                    from .sw_brep import select_face_by_semantics
                except ImportError:
                    from sw_brep import select_face_by_semantics
                sem_list = [face_sem] if isinstance(face_sem, dict) else list(face_sem)
                for idx, sem in enumerate(sem_list):
                    if not isinstance(sem, dict):
                        raise ValueError(f"SHELL face_semantics 项必须为 dict: {sem!r}")
                    sel_kwargs = dict(sem)
                    sel_kwargs["clear_first"] = idx == 0
                    sel_kwargs.setdefault("mark", 1)
                    meta = select_face_by_semantics(model, **sel_kwargs)
                    if meta is None:
                        raise RuntimeError(f"SHELL 节点 [{node.id}:{node.name}] 未找到匹配 face_semantics={sem!r} 的面")
                feat = shell(model, float(thickness_m), faces_to_remove=None, outward=outward)
            else:
                faces_to_remove = args.get("faces_to_remove")
                if not faces_to_remove:
                    logger.warning(
                        f"SHELL 节点 [{node.id}:{node.name}] 未提供 face_semantics 或 faces_to_remove，将按封闭抽壳模式执行"
                    )
                    target_diag = diagnostics if isinstance(diagnostics, dict) else getattr(self, "_last_dispatch_diagnostics", None)
                    if isinstance(target_diag, dict):
                        target_diag["closed_shell_mode"] = True
                feat = shell(model, float(thickness_m), faces_to_remove=faces_to_remove, outward=outward)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 抽壳特征求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name and not isinstance(feat, dict):
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            if isinstance(feat, dict):
                return str(feat.get("Name") or node.name or "Shell1")
            return getattr(feat, "Name", None) or node.name or "Shell1"

        # -------------------------------------------------------------
        # 17. 镜像特征 (MIRROR)
        # -------------------------------------------------------------
        elif ftype == FeatureType.MIRROR:
            feature_name = args.get("feature_name")
            if not feature_name:
                for dep_id in reversed(node.depends_on):
                    if dep_id in node_entity_map:
                        feature_name = node_entity_map[dep_id]
                        break
            if not feature_name:
                raise ValueError(f"MIRROR 节点 [{node.id}] 缺少 feature_name 母特征引用")
            mirror_plane_name = args.get("mirror_plane_name") or args.get("mirror_plane")
            if not mirror_plane_name:
                raise ValueError(f"MIRROR 节点 [{node.id}] 缺少 mirror_plane_name 镜像基准面")
            feat = mirror_feature(model, str(feature_name), str(mirror_plane_name))
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 镜像特征求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "Mirror1"

        # -------------------------------------------------------------
        # 18. 拔模特征 (DRAFT)
        # -------------------------------------------------------------
        elif ftype == FeatureType.DRAFT:
            if "angle_rad" in args and args["angle_rad"] is not None:
                angle_rad = float(args["angle_rad"])
            elif "angle_deg" in args and args["angle_deg"] is not None:
                angle_rad = math.radians(float(args["angle_deg"]))
            else:
                raise ValueError(f"DRAFT 节点 [{node.id}] 缺少 angle_rad 或 angle_deg 参数")
            flip_dir = bool(args.get("flip_dir", False))
            edge_draft = bool(args.get("edge_draft", False))
            prop_type = int(args.get("prop_type", 0))
            is_step_draft = bool(args.get("is_step_draft", False))
            is_body_draft = bool(args.get("is_body_draft", False))
            if "draft_type" in args and args["draft_type"] is not None and "edge_draft" not in args:
                edge_draft = int(args["draft_type"]) != 0
            if "step_draft_type" in args and args["step_draft_type"] is not None and "is_step_draft" not in args:
                is_step_draft = int(args["step_draft_type"]) != 0

            neutral_sem = args.get("neutral_face_semantics")
            draft_sem = args.get("draft_face_semantics")
            if neutral_sem or draft_sem:
                try:
                    from .sw_brep import select_face_by_semantics
                except ImportError:
                    from sw_brep import select_face_by_semantics
                selected_any = False
                if neutral_sem:
                    sel_kwargs = dict(neutral_sem)
                    sel_kwargs["clear_first"] = True
                    sel_kwargs["mark"] = 1
                    meta = select_face_by_semantics(model, **sel_kwargs)
                    if meta is None:
                        raise RuntimeError(f"DRAFT 节点 [{node.id}:{node.name}] 未找到匹配 neutral_face_semantics 的中性面")
                    selected_any = True
                if draft_sem:
                    d_list = [draft_sem] if isinstance(draft_sem, dict) else list(draft_sem)
                    for idx, sem in enumerate(d_list):
                        sel_kwargs = dict(sem)
                        sel_kwargs["clear_first"] = (not selected_any) and (idx == 0)
                        sel_kwargs["mark"] = 2
                        meta = select_face_by_semantics(model, **sel_kwargs)
                        if meta is None:
                            raise RuntimeError(f"DRAFT 节点 [{node.id}:{node.name}] 未找到匹配 draft_face_semantics={sem!r} 的拔模面")
                        selected_any = True

            feat = draft(
                model,
                angle_rad,
                flip_dir=flip_dir,
                edge_draft=edge_draft,
                prop_type=prop_type,
                is_step_draft=is_step_draft,
                is_body_draft=is_body_draft,
            )
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 拔模特征求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "Draft1"

        # -------------------------------------------------------------
        # 19. 实体组合 (COMBINE)
        # -------------------------------------------------------------
        elif ftype == FeatureType.COMBINE:
            body_names = args.get("body_names")
            operation = str(args.get("operation", "add"))
            feat = combine(model, body_names=body_names, operation=operation)
            if feat is False or feat is None:
                raise RuntimeError(f"SolidWorks 实体组合特征求解失败: 特征 [{node.id}:{node.name}] 返回空对象")
            if feat and node.name:
                try:
                    feat.Name = node.name
                except Exception:
                    pass
            return getattr(feat, "Name", None) or node.name or "Combine1"

        # -------------------------------------------------------------
        # 其他或扩展特征类型
        # -------------------------------------------------------------
        else:
            raise NotImplementedError(f"FeatureGraph 尚未支持该特征类型分发: {ftype}")


class _AssemblyVerificationError(RuntimeError):
    """装配体几何验收或干涉检查未通过时触发严格回滚的内部异常。"""

    def __init__(self, message: str, spec_verification: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.spec_verification = spec_verification


def _extract_component_envelope_mm(comp_obj: Any) -> Optional[Dict[str, List[float]]]:
    """安全提取装配体组件在装配体坐标系下的包围盒（毫米），异常或极端值安全降级为 None。"""
    if comp_obj is None:
        return None
    try:
        try:
            from . import sw_assembly
        except ImportError:
            import sw_assembly
        sw_assembly.resolve_component(comp_obj)
    except Exception:
        pass
    try:
        raw = get_com_member(comp_obj, "GetBox", False, False, default=None)
    except Exception:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) < 6:
        return None
    try:
        vals = [float(raw[i]) for i in range(6)]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) and abs(v) <= 1e6 for v in vals):
        return None
    min_mm = [round(vals[0] * 1000.0, 4), round(vals[1] * 1000.0, 4), round(vals[2] * 1000.0, 4)]
    max_mm = [round(vals[3] * 1000.0, 4), round(vals[4] * 1000.0, 4), round(vals[5] * 1000.0, 4)]
    size_mm = [
        round(abs(max_mm[0] - min_mm[0]), 4),
        round(abs(max_mm[1] - min_mm[1]), 4),
        round(abs(max_mm[2] - min_mm[2]), 4),
    ]
    return {"min_mm": min_mm, "max_mm": max_mm, "size_mm": size_mm}


class AssemblyGraphExecutor:
    """
    装配体级 IR 执行引擎：
    - 受控内联子零件落盘（DSH_ALLOWED_ROOTS / DSH_DEFAULT_CWD / 同级 _asm_parts/）与文档预算控制（close_on_finish=True）；
    - 新建装配体 -> add_component（None 立即抛错）-> comp_map[comp.id] 精确映射 -> set_component_fixed -> 可选位姿变换；
    - add_mate_by_component_entities 实体映射配合 -> inspect_interference -> 可选 verify_cad_spec -> 通过后再保存；
    - 严格故障回滚顺序：① 关闭装配体文档 -> ② 关闭未关闭的内联子零件文档 -> ③ 仅删除 inline_created_files（绝不删外部既有 part_path）。
    """

    def __init__(self, sw_app: Optional[Any] = None, sta_worker: Optional[Any] = None) -> None:
        self._sw_app = sw_app
        self._sta_worker = sta_worker

    def _get_worker(self):
        if self._sta_worker is not None:
            return self._sta_worker
        try:
            return get_sta_worker()
        except Exception as exc:
            logger.warning(f"无法获取 STA Worker: {exc}")
            return None

    @staticmethod
    def _resolve_inline_part_path(
        comp: Any,
        output_assembly_path: Optional[str],
    ) -> str:
        try:
            from .path_security import require_allowed_path, validate_path_against_allowed_roots
        except ImportError:
            from path_security import require_allowed_path, validate_path_against_allowed_roots

        if getattr(comp, "save_path", None):
            candidate = str(comp.save_path).strip()
        elif output_assembly_path:
            out_p = Path(str(output_assembly_path))
            candidate = str(out_p.parent / "_asm_parts" / f"{comp.id}.SLDPRT")
        else:
            base_root = os.environ.get("DSH_DEFAULT_CWD", "").strip()
            if not base_root:
                raw_roots = os.environ.get("DSH_ALLOWED_ROOTS", "").strip()
                if raw_roots:
                    try:
                        parsed = json.loads(raw_roots)
                        if isinstance(parsed, list) and parsed and isinstance(parsed[0], str):
                            base_root = parsed[0].strip()
                    except Exception:
                        base_root = raw_roots.split(os.pathsep)[0].strip()
            if not base_root:
                raise PermissionError(
                    f"Access denied: inline component '{comp.id}' requires save_path, output_assembly_path, "
                    "DSH_DEFAULT_CWD, or DSH_ALLOWED_ROOTS (refusing %TEMP%/repo/vendor)."
                )
            candidate = str(Path(base_root) / "_asm_parts" / f"{comp.id}.SLDPRT")

        if not validate_path_against_allowed_roots(candidate):
            raise PermissionError(
                f"Access denied: inline component path '{candidate}' is outside allowed roots (DSH_ALLOWED_ROOTS)"
            )
        return require_allowed_path(candidate, label="save_path")

    def execute(
        self,
        assembly_input: Any,
        output_assembly_path: Optional[str] = None,
        collect_metrics: bool = True,
        close_on_finish: bool = False,
        overwrite_existing: Optional[bool] = None,
    ) -> Dict[str, Any]:
        ir_asm = compile_assembly_graph_from_dict(assembly_input)
        effective_overwrite = bool(
            ir_asm.overwrite_existing if overwrite_existing is None else overwrite_existing
        )
        try:
            from .path_security import require_allowed_path, validate_path_against_allowed_roots
        except ImportError:
            from path_security import require_allowed_path, validate_path_against_allowed_roots

        if output_assembly_path is not None:
            out_str = str(output_assembly_path).strip()
            if not out_str or not validate_path_against_allowed_roots(out_str):
                raise PermissionError(
                    f"Access denied: output_assembly_path '{output_assembly_path}' is outside allowed roots"
                )
            output_assembly_path = require_allowed_path(out_str, label="output_assembly_path")
            if os.path.exists(output_assembly_path) and not effective_overwrite:
                raise FileExistsError(
                    f"目标装配体文件已存在且 overwrite_existing=False: {output_assembly_path}"
                )

        # 前置校验所有路径是否为纯 ASCII（SolidWorks COM AddComponent5/4 不支持非 ASCII 路径）
        paths_to_check: List[str] = []
        if output_assembly_path:
            paths_to_check.append(output_assembly_path)
        for comp in ir_asm.components:
            if comp.part_path is not None and str(comp.part_path).strip():
                paths_to_check.append(require_allowed_path(str(comp.part_path), label="part_path"))
            else:
                paths_to_check.append(self._resolve_inline_part_path(comp, output_assembly_path))
        for p in paths_to_check:
            if not str(p).isascii():
                raise ValueError(
                    f"NON_ASCII_PATH_UNSUPPORTED: SolidWorks AddComponent5/4 不支持含非 ASCII（如中文）字符的路径 '{p}'，请改用纯 ASCII 目录（例如 C:\\Temp\\sw_work）。"
                )

        worker = self._get_worker()
        if worker is not None and hasattr(worker, "execute"):
            return worker.execute(
                lambda: self._execute_internal(
                    ir_asm=ir_asm,
                    output_assembly_path=output_assembly_path,
                    collect_metrics=collect_metrics,
                    close_on_finish=close_on_finish,
                    overwrite_existing=effective_overwrite,
                )
            )
        return self._execute_internal(
            ir_asm=ir_asm,
            output_assembly_path=output_assembly_path,
            collect_metrics=collect_metrics,
            close_on_finish=close_on_finish,
            overwrite_existing=effective_overwrite,
        )

    def _execute_internal(
        self,
        ir_asm: AssemblyGraphIR,
        output_assembly_path: Optional[str],
        collect_metrics: bool,
        close_on_finish: bool,
        overwrite_existing: bool = False,
    ) -> Dict[str, Any]:
        try:
            from . import sw_assembly
            from . import sw_measure
            from .path_security import require_allowed_path
            from .sw_self_heal import verify_cad_spec
        except ImportError:
            import sw_assembly
            import sw_measure
            from path_security import require_allowed_path
            from sw_self_heal import verify_cad_spec

        t0 = time.time()
        sw = self._sw_app
        asm_model: Optional[Any] = None
        asm_doc_title = ""
        inline_created_files: List[str] = []
        open_inline_docs: List[Tuple[Any, str]] = []
        resolved_part_paths: Dict[str, str] = {}
        inline_results: Dict[str, Any] = {}
        inserted_components: Dict[str, Any] = {}
        mate_results: List[Dict[str, Any]] = []
        interference_report: Optional[Dict[str, Any]] = None
        mass_properties: Optional[Dict[str, Any]] = None
        bounding_box: Optional[Dict[str, Any]] = None
        spec_verification: Optional[Dict[str, Any]] = None
        saved_file_path: Optional[str] = None
        rolled_back = False
        diagnostics: Dict[str, Any] = {}
        out_payload: Optional[Dict[str, Any]] = None

        try:
            if sw is None:
                sw, _active = connect_solidworks(wait_seconds=15, visible=False)
                if sw is None:
                    raise RuntimeError("无法连接到本地 SolidWorks COM 实例")

            # 1. 先创建装配体文档（确保后续内联件“建完即插即关”时峰值打开文档 <= 2）
            asm_model = new_document(sw, "assembly")
            if asm_model is None:
                raise RuntimeError("无法创建 SolidWorks 装配体文档")
            asm_doc_title = str(get_com_member(asm_model, "GetTitle", default="") or "")

            # 2. 逐组件执行：内联件保持打开 -> 激活装配体 -> 插入 -> 立即实证关闭内联件；并建立精确 comp_map
            comp_map: Dict[str, Any] = {}
            for comp in ir_asm.components:
                rem_doc = None
                rem_title = ""
                if comp.part_path is not None and str(comp.part_path).strip():
                    part_file = require_allowed_path(
                        str(comp.part_path), label="part_path"
                    )
                    resolved_part_paths[comp.id] = part_file
                else:
                    target_part = self._resolve_inline_part_path(comp, output_assembly_path)
                    if getattr(comp, "save_path", None) and os.path.exists(target_part) and not overwrite_existing:
                        raise FileExistsError(
                            f"组件 '{comp.id}' 的显式 save_path 已存在且 overwrite_existing=False: {target_part}"
                        )
                    Path(target_part).parent.mkdir(parents=True, exist_ok=True)
                    existed_before = os.path.exists(target_part)

                    same_thread_worker = type("_SameThreadWorker", (), {"execute": staticmethod(lambda fn: fn())})()
                    part_exec = CADGraphExecutor(
                        sta_worker=same_thread_worker,
                        sw_app=sw,
                        enable_task_context=True,
                        auto_rollback_on_failure=True,
                    )
                    part_res = part_exec.execute(
                        graph_input=comp.inline_graph,
                        output_part_path=target_part,
                        model_doc=None,
                        collect_metrics=collect_metrics,
                        close_on_finish=False,
                        preflight_dfm=True,
                        apply_equations=True,
                    )
                    if not existed_before and os.path.exists(target_part):
                        inline_created_files.append(target_part)

                    rem_doc = getattr(part_exec, "last_model_doc", None)
                    if rem_doc is not None:
                        created_info = getattr(part_res, "created_document", None) or {}
                        rem_title = str(created_info.get("title") or get_com_member(rem_doc, "GetTitle", default="") or "")
                        open_inline_docs.append((rem_doc, rem_title))

                    if not part_res.success:
                        diag = getattr(part_res, "diagnostics", {}) or {}
                        raise RuntimeError(
                            f"内联子零件 '{comp.id}' 构建失败: {diag.get('primary_failure') or part_res.failed_nodes}"
                        )
                    part_file = target_part
                    resolved_part_paths[comp.id] = target_part
                    inline_results[comp.id] = {
                        "part_path": target_part,
                        "succeeded_nodes": list(getattr(part_res, "succeeded_nodes", None) or []),
                    }

                if rem_doc is not None:
                    activate_document(sw, asm_model)

                x_m = float(comp.x_mm) / 1000.0
                y_m = float(comp.y_mm) / 1000.0
                z_m = float(comp.z_mm) / 1000.0
                comp_obj = sw_assembly.add_component(
                    asm_model,
                    part_file,
                    x=x_m,
                    y=y_m,
                    z=z_m,
                    config_name=comp.config_name,
                    sw=sw,
                    raise_on_failure=True,
                )
                if comp_obj is None:
                    raise RuntimeError(f"插入组件 '{comp.id}' ({part_file}) 失败: add_component 返回 None")

                if rem_doc is not None:
                    close_res = close_document_verified(
                        sw,
                        model=rem_doc,
                        fallback_title=rem_title,
                        allow_hidden_referenced=True,
                    )
                    if not close_res.get("closed") or not close_res.get("verified"):
                        logger.warning(
                            f"内联组件 '{comp.id}' 关闭未完全验证: {close_res}"
                        )
                        diagnostics.setdefault("inline_close_warnings", []).append(
                            {"component_id": comp.id, **close_res}
                        )
                    open_inline_docs = [(d, t) for d, t in open_inline_docs if d is not rem_doc]

                comp_map[comp.id] = comp_obj
                if float(comp.angle_x_deg) != 0.0:
                    sw_assembly.set_component_fixed(asm_model, comp_obj, fixed=False)
                    ok_xform = sw_assembly.apply_component_transform_x(
                        comp_obj,
                        x_m,
                        y_m,
                        z_m,
                        angle_rad=math.radians(float(comp.angle_x_deg)),
                        sw=sw,
                    )
                    if not ok_xform:
                        raise RuntimeError(
                            f"组件 '{comp.id}' 位姿变换 apply_component_transform_x 返回 False"
                        )
                    try:
                        get_com_member(asm_model, "EditRebuild3", default=None)
                    except Exception:
                        pass
                    if bool(comp.fixed):
                        sw_assembly.set_component_fixed(asm_model, comp_obj, fixed=True)
                else:
                    sw_assembly.set_component_fixed(asm_model, comp_obj, fixed=bool(comp.fixed))
                inserted_components[comp.id] = {
                    "name": get_com_member(comp_obj, "Name2", default=comp.id),
                    "part_path": part_file,
                    "fixed": bool(comp.fixed),
                    "envelope_in_asm_mm": _extract_component_envelope_mm(comp_obj),
                }

            # 4. 添加实体映射配合
            for m in ir_asm.mates:
                ca = comp_map[m.component_a]
                cb = comp_map[m.component_b]
                mate_obj = sw_assembly.add_mate_by_component_entities(
                    asm_model,
                    ca,
                    cb,
                    mate_type=m.mate_type,
                    entity_a=m.entity_a,
                    entity_b=m.entity_b,
                    distance_m=float(m.distance_mm) / 1000.0,
                    lock_rotation=bool(m.lock_rotation),
                    name=m.name,
                )
                mate_results.append({
                    "id": m.id,
                    "mate_type": m.mate_type,
                    "name": m.name or get_com_member(mate_obj, "Name", default=m.id),
                    "created": mate_obj is not None,
                })

            try:
                get_com_member(asm_model, "EditRebuild3")
            except Exception:
                pass

            # 5. 干涉检查
            interference_report = sw_measure.inspect_interference(asm_model)
            interf_count = interference_report.get("interference_count")
            interf_errors = interference_report.get("errors") or []
            if ir_asm.require_zero_interference and (
                interf_errors or interf_count is None or int(interf_count) > 0
            ):
                raise RuntimeError(
                    f"装配体零干涉校验失败: interference_count={interf_count}, errors={interf_errors}"
                )

            # 6. 可选度量采集与 SPADA 几何验收
            if collect_metrics:
                try:
                    mass_properties = collect_mass_properties(asm_model)
                except Exception as m_err:
                    logger.debug(f"装配体质量属性读取异常: {m_err}")
                try:
                    bounding_box = collect_bounding_box(asm_model)
                except Exception as b_err:
                    logger.debug(f"装配体包围盒读取异常: {b_err}")

            if ir_asm.verification_spec is not None:
                exec_summary = {
                    "success": True,
                    "mass_properties": mass_properties or {},
                    "bounding_box": bounding_box or {},
                    "diagnostics": diagnostics,
                    "interference": interference_report or {},
                    "created_features": [mr["name"] for mr in mate_results if mr.get("name")],
                    "succeeded_nodes": list(inserted_components.keys()) + [mr["id"] for mr in mate_results],
                }
                spec_verification = verify_cad_spec(exec_summary, ir_asm.verification_spec)
                if not spec_verification.get("passed"):
                    raise _AssemblyVerificationError(
                        f"装配体 SPADA 几何验收未通过: {spec_verification.get('failed_assertions')}",
                        spec_verification=spec_verification,
                    )

            # 7. 全部通过后落盘保存装配体
            if output_assembly_path:
                save_document(asm_model, output_assembly_path)
                saved_file_path = output_assembly_path

            out_payload = {
                "success": True,
                "status": "COMPLETED",
                "assembly_id": ir_asm.assembly_id,
                "components": inserted_components,
                "inline_parts": inline_results,
                "mates": mate_results,
                "interference": interference_report,
                "mass_properties": mass_properties,
                "bounding_box": bounding_box,
                "saved_file_path": saved_file_path,
                "duration_ms": (time.time() - t0) * 1000.0,
            }
            if spec_verification is not None:
                out_payload["spec_verification"] = spec_verification
            if diagnostics:
                out_payload["diagnostics"] = diagnostics
            return out_payload

        except Exception as exc:
            rolled_back = True
            rollback_actions: List[str] = []
            # 严格回滚顺序：① 关闭装配体文档 -> ② 关闭任何仍打开的内联子零件文档 -> ③ 仅删 inline_created_files
            if asm_model is not None and sw is not None:
                try:
                    close_asm = close_document_verified(sw, model=asm_model, fallback_title=asm_doc_title)
                    used_asm = close_asm.get("title_used") or asm_doc_title
                    if close_asm.get("attempted"):
                        rollback_actions.append(f"close_assembly:{used_asm}")
                except Exception as rb_asm_err:
                    rollback_actions.append(f"close_assembly_error:{rb_asm_err}")

            for p_doc, p_title in open_inline_docs:
                if sw is None:
                    break
                try:
                    close_part = close_document_verified(sw, model=p_doc, fallback_title=p_title)
                    used_part = close_part.get("title_used") or p_title
                    if close_part.get("attempted"):
                        rollback_actions.append(f"close_inline_part:{used_part}")
                except Exception as rb_part_err:
                    rollback_actions.append(f"close_inline_part_error:{rb_part_err}")

            for fp in inline_created_files:
                try:
                    if os.path.exists(fp):
                        os.remove(fp)
                        rollback_actions.append(f"delete_inline_file:{fp}")
                except Exception as rm_err:
                    rollback_actions.append(f"delete_inline_file_error:{fp}:{rm_err}")

            err_payload: Dict[str, Any] = {
                "success": False,
                "status": "ROLLED_BACK",
                "assembly_id": ir_asm.assembly_id,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "components": inserted_components,
                "mates": mate_results,
                "interference": interference_report,
                "rollback_occurred": True,
                "rollback_actions": rollback_actions,
                "duration_ms": (time.time() - t0) * 1000.0,
            }
            if isinstance(exc, _AssemblyVerificationError) and exc.spec_verification is not None:
                err_payload["spec_verification"] = exc.spec_verification
            elif spec_verification is not None:
                err_payload["spec_verification"] = spec_verification
            return err_payload

        finally:
            if close_on_finish and not rolled_back and asm_model is not None and sw is not None:
                try:
                    close_info = close_document_verified(sw, model=asm_model, fallback_title=asm_doc_title)
                    if isinstance(out_payload, dict):
                        out_payload.setdefault("diagnostics", {})["close_verified"] = close_info
                except Exception:
                    pass

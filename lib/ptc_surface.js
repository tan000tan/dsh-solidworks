/**
 * PTC 15 正交强类型原语表面、TypeScript SDK 生成器、零削弱策略守卫与统一执行路由器。
 *
 * 严格遵循 docs/plans/v1.0-next/{SCOPE,SCHEMA,ARCHITECTURE}.md 冻结契约：
 * - 互斥模式：toolSurface 仅允许 "legacy_89" | "ptc_15"，显式拒绝 "dual" 或未知值；
 * - 仅 TypeScript SDK：面向 DSH 0.3.0-rc.5 @deepseek-ai/dsh-tool-registry-ptc run_code；
 * - 单位铁律：全量采用世界毫米（mm）与角度（deg），运行时与策略层拒绝任何 *_m / *_rad 参数键；
 * - 零削弱安全边界：复用 lib/policy.js 核心判定（allowedRoots Fail-Closed、PROTECTED_FILENAMES、
 *   isPhysicalUnitText、禁止路径穿越与符号链接越界、NEVER_AUTO 永不免批）。
 */

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  PROTECTED_FILENAMES,
  canonicalArgs,
  digest,
  hasForbiddenPathSyntax,
  isPathInside,
  isPathLike,
  isPhysicalUnitText,
  normalizePathArgs,
} from './policy.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');

export const TOOL_SURFACE_MODES = Object.freeze(['legacy_89', 'ptc_15']);

export const PTC_RISK_LEVELS = Object.freeze({
  READ: 'READ',
  WRITE: 'WRITE',
  HIGH: 'HIGH',
  NEVER_AUTO: 'NEVER_AUTO',
});

export const PTC_ROUTES = Object.freeze({
  SW_CORE_HOST: 'sw_core_host',
  ORACLE: 'oracle',
  LEGACY_BRIDGE: 'legacy_bridge',
});

const FORBIDDEN_UNIT_KEY_RE = /(?:_m|_rad)$/i;
const MAX_ARG_DEPTH = 32;
const MAX_PAYLOAD_BYTES = 1024 * 1024;
const PTC_PATH_FIELDS_RE = /^(path|file_path|output_path|input_path|save_path|mesh_path|stl_path|pdf_path|drawing_path|step_path|document_path|output_dxf_path|output_dir|target_folder|reference_mesh_path|source_path|replacement_path|assembly_path|part_path)$/i;

/**
 * 校验 toolSurface 互斥配置：仅接受 "legacy_89"（默认）或 "ptc_15"，显式拒绝 "dual"。
 */
export function validateToolSurfaceConfig(cfg = {}) {
  const surface = cfg == null || cfg.toolSurface === undefined ? 'legacy_89' : cfg.toolSurface;
  if (typeof surface !== 'string' || !TOOL_SURFACE_MODES.includes(surface)) {
    const detail = surface === 'dual'
      ? 'Mode "dual" is explicitly prohibited to prevent 104+ tool context bloat; choose "legacy_89" or "ptc_15".'
      : `Unsupported toolSurface "${String(surface)}"; expected one of ${TOOL_SURFACE_MODES.join(' | ')}.`;
    const err = new Error(detail);
    err.code = 'INVALID_TOOL_SURFACE';
    err.surface = surface;
    throw err;
  }
  return {
    toolSurface: surface,
    valid: true,
    exclusive: true,
  };
}

/**
 * 权威 15 个正交原语注册表（严格 15 项，对齐 SCHEMA.md §2.2）。
 */
export const PTC_15_PRIMITIVES = Object.freeze([
  Object.freeze({
    name: 'sw_session',
    description: 'Enumerate SolidWorks instances via Win32 Z-Order, bind ROT by target_pid, probe health, or inspect read-only window context.',
    risk: PTC_RISK_LEVELS.READ,
    dynamicRisk: (args) => (args?.action === 'launch' ? PTC_RISK_LEVELS.WRITE : PTC_RISK_LEVELS.READ),
    route: PTC_ROUTES.SW_CORE_HOST,
    idempotent: true,
    isConcurrencySafe: () => false,
    pathFields: [],
    tsInputName: 'SwSessionInput',
    tsReturnType: 'SwSessionResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['probe', 'bind', 'health', 'window_context', 'launch'], default: 'probe' },
        target_pid: { type: 'integer', minimum: 1 },
        include_rot: { type: 'boolean', default: false },
      },
    },
  }),
  Object.freeze({
    name: 'sw_doc',
    description: 'Create, open, inspect, configure units, save, or safely close session-owned SolidWorks documents (DEF-SEC-01 enforced).',
    risk: PTC_RISK_LEVELS.WRITE,
    dynamicRisk: (args) => {
      const act = args?.action;
      if (act === 'close') return PTC_RISK_LEVELS.NEVER_AUTO;
      if (act === 'save') return PTC_RISK_LEVELS.HIGH;
      if (act === 'inspect') return PTC_RISK_LEVELS.READ;
      if (act === 'units' && !args?.linear_unit && !args?.angular_unit && args?.decimals === undefined) {
        return PTC_RISK_LEVELS.READ;
      }
      return PTC_RISK_LEVELS.WRITE;
    },
    route: PTC_ROUTES.SW_CORE_HOST,
    idempotent: false,
    isConcurrencySafe: () => false,
    pathFields: ['path', 'document_path', 'output_path'],
    tsInputName: 'SwDocInput',
    tsReturnType: 'SwDocResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['action'],
      properties: {
        action: { type: 'string', enum: ['new', 'open', 'inspect', 'units', 'save', 'close'] },
        doc_type: { type: 'string', enum: ['part', 'assembly', 'drawing'] },
        path: { type: 'string' },
        document_path: { type: 'string' },
        output_path: { type: 'string' },
        read_only: { type: 'boolean' },
        save_changes: { type: 'boolean' },
        linear_unit: { type: 'string', enum: ['mm', 'cm', 'm', 'in', 'ft'] },
        angular_unit: { type: 'string', enum: ['deg', 'rad'] },
        decimals: { type: 'integer', minimum: 0, maximum: 8 },
        target_pid: { type: 'integer', minimum: 1 },
      },
    },
  }),
  Object.freeze({
    name: 'sw_sketch',
    description: 'Atomically create and close a 2D or 3D sketch in world millimeters (mm) on a reference plane or selected face.',
    risk: PTC_RISK_LEVELS.WRITE,
    dynamicRisk: () => PTC_RISK_LEVELS.WRITE,
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: false,
    isConcurrencySafe: () => false,
    pathFields: [],
    tsInputName: 'SwSketchInput',
    tsReturnType: 'SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['plane_or_face', 'entities'],
      properties: {
        sketch_name: { type: 'string' },
        plane_or_face: { type: 'string' },
        is_3d: { type: 'boolean', default: false },
        entities: { type: 'array', items: { type: 'object' }, minItems: 1 },
        constraints: { type: 'array', items: { type: 'object' } },
      },
    },
  }),
  Object.freeze({
    name: 'sw_feature',
    description: 'Create a single parametric CAD or sheet-metal feature (all linear params in mm, angular params in deg).',
    risk: PTC_RISK_LEVELS.WRITE,
    dynamicRisk: () => PTC_RISK_LEVELS.WRITE,
    route: PTC_ROUTES.SW_CORE_HOST,
    idempotent: false,
    isConcurrencySafe: () => false,
    pathFields: [],
    tsInputName: 'SwFeatureInput',
    tsReturnType: 'SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['op'],
      properties: {
        op: {
          type: 'string',
          enum: [
            'extrude_boss', 'extrude_cut', 'revolve', 'revolve_cut',
            'fillet', 'chamfer', 'hole_wizard', 'shell', 'rib',
            'draft', 'sweep', 'loft', 'pattern', 'mirror', 'combine',
            'sheet_metal_base_flange', 'sheet_metal_edge_flange',
          ],
        },
        name: { type: 'string' },
        sketch_name: { type: 'string' },
        edge_index: { type: 'integer', minimum: 0 },
        targets: { type: 'array', items: { type: 'object' } },
        params: {
          type: 'object',
          additionalProperties: true,
          properties: {
            depth_mm: { type: 'number' },
            length_mm: { type: 'number' },
            radius_mm: { type: 'number' },
            distance_mm: { type: 'number' },
            thickness_mm: { type: 'number' },
            diameter_mm: { type: 'number' },
            angle_deg: { type: 'number' },
            draft_deg: { type: 'number' },
            k_factor: { type: 'number' },
            through_all: { type: 'boolean' },
            mid_plane: { type: 'boolean' },
          },
        },
        verify_after: { type: 'boolean', default: true },
        target_pid: { type: 'integer', minimum: 1 },
      },
    },
  }),
  Object.freeze({
    name: 'sw_build_graph',
    description: 'Compile and execute a declarative multi-feature DAG / industrial template IR with optional equations, preflight DFM, and atomic rollback.',
    risk: PTC_RISK_LEVELS.HIGH,
    dynamicRisk: () => PTC_RISK_LEVELS.HIGH,
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: false,
    isConcurrencySafe: () => false,
    pathFields: ['output_path'],
    tsInputName: 'SwBuildGraphInput',
    tsReturnType: 'SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['graph'],
      properties: {
        graph: { type: 'object' },
        output_path: { type: 'string' },
        verification_spec: { type: 'object' },
        self_heal: { type: 'boolean', default: false },
        max_heal_rounds: { type: 'integer', minimum: 0, maximum: 6 },
        auto_rollback: { type: 'boolean', default: true },
      },
    },
  }),
  Object.freeze({
    name: 'sw_modify',
    description: 'Modify dimensions, equations, configurations, custom properties, or roll back / delete session-owned features.',
    risk: PTC_RISK_LEVELS.WRITE,
    dynamicRisk: (args) => {
      if (args?.save === true || args?.action === 'delete_owned') return PTC_RISK_LEVELS.HIGH;
      return PTC_RISK_LEVELS.WRITE;
    },
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: false,
    isConcurrencySafe: () => false,
    pathFields: ['output_path'],
    tsInputName: 'SwModifyInput',
    tsReturnType: 'SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['action'],
      properties: {
        action: {
          type: 'string',
          enum: [
            'update_dimensions', 'apply_equations', 'create_configuration',
            'activate_configuration', 'set_custom_properties', 'rollback_to', 'delete_owned',
          ],
        },
        updates: { type: 'object' },
        equations: { type: 'array', items: { type: 'string' } },
        configuration_name: { type: 'string' },
        properties: { type: 'object' },
        feature_name: { type: 'string' },
        save: { type: 'boolean', default: false },
        auto_rollback: { type: 'boolean', default: true },
      },
    },
  }),
  Object.freeze({
    name: 'sw_assembly',
    description: 'Build or inspect assemblies: insert/replace components, set world-mm transforms, add mates, check interference/clearance, export BOM, or Pack & Go.',
    risk: PTC_RISK_LEVELS.WRITE,
    dynamicRisk: (args) => {
      const act = args?.action;
      if (act === 'pair_check' || act === 'interference_check') return PTC_RISK_LEVELS.READ;
      if (act === 'export_bom' || act === 'save' || act === 'pack_and_go' || act === 'replace_component') {
        return PTC_RISK_LEVELS.HIGH;
      }
      return PTC_RISK_LEVELS.WRITE;
    },
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: false,
    isConcurrencySafe: (args) => args?.action === 'pair_check',
    pathFields: ['assembly_path', 'part_path', 'output_path', 'replacement_path', 'target_folder'],
    tsInputName: 'SwAssemblyInput',
    tsReturnType: 'SwAssemblyResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['action'],
      properties: {
        action: {
          type: 'string',
          enum: [
            'execute_graph', 'add_component', 'set_transform', 'set_fixed',
            'add_mate', 'replace_component', 'interference_check', 'pair_check',
            'export_bom', 'pack_and_go', 'save',
          ],
        },
        assembly_path: { type: 'string' },
        part_path: { type: 'string' },
        output_path: { type: 'string' },
        replacement_path: { type: 'string' },
        target_folder: { type: 'string' },
        mesh_a: { type: 'object' },
        mesh_b: { type: 'object' },
        margin_mm: { type: 'number' },
        transform_mm_deg: { type: 'object' },
        mates: { type: 'array', items: { type: 'object' } },
      },
    },
  }),
  Object.freeze({
    name: 'sw_topology',
    description: 'Extract B-Rep topology graph, query faces/edges with exact PlaneParams[0:3] normals & ICoEdge convexity, or select entities by semantic fingerprint.',
    risk: PTC_RISK_LEVELS.READ,
    dynamicRisk: (args) => (args?.action === 'select' ? PTC_RISK_LEVELS.WRITE : PTC_RISK_LEVELS.READ),
    route: PTC_ROUTES.SW_CORE_HOST,
    idempotent: true,
    isConcurrencySafe: () => false,
    pathFields: [],
    tsInputName: 'SwTopologyInput',
    tsReturnType: 'BrepEdgeQueryResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['query_brep_edges', 'extract_brep', 'resolve_fingerprint', 'select'], default: 'query_brep_edges' },
        body_index: { type: 'integer', minimum: 0 },
        visible_only: { type: 'boolean', default: true },
        selector: { type: 'object' },
        target_pid: { type: 'integer', minimum: 1 },
      },
    },
  }),
  Object.freeze({
    name: 'sw_measure',
    description: 'Query SolidWorks mass properties (mm^3, mm^2, g), world-mm bounding box, hole features, and CAD quality metrics.',
    risk: PTC_RISK_LEVELS.READ,
    dynamicRisk: () => PTC_RISK_LEVELS.READ,
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: true,
    isConcurrencySafe: () => false,
    pathFields: [],
    tsInputName: 'SwMeasureInput',
    tsReturnType: 'SwMeasureResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['mass_properties', 'bounding_box', 'holes', 'cad_quality'], default: 'mass_properties' },
        density_kg_m3: { type: 'number', exclusiveMinimum: 0 },
      },
    },
  }),
  Object.freeze({
    name: 'sw_mesh_oracle',
    description: 'Run deterministic CAD-to-Mesh geometry oracle (watertightness, volume, 2D-grid wall thickness, 20k-tri interference/clearance) or export ITessellation.',
    risk: PTC_RISK_LEVELS.READ,
    dynamicRisk: (args) => (args?.action === 'export_tessellation' && args?.mode === 'binary_stl' ? PTC_RISK_LEVELS.HIGH : PTC_RISK_LEVELS.READ),
    route: PTC_ROUTES.ORACLE,
    idempotent: true,
    isConcurrencySafe: (args) => args?.action !== 'export_tessellation',
    pathFields: ['mesh_path', 'stl_path', 'output_path', 'reference_mesh_path'],
    tsInputName: 'SwMeshOracleInput',
    tsReturnType: 'GeometryOracleResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['mesh_check', 'assembly_pair', 'export_tessellation'], default: 'mesh_check' },
        source: { type: 'string', enum: ['mesh_payload', 'mesh_file', 'active_doc'], default: 'mesh_payload' },
        mode: { type: 'string', enum: ['itessellation', 'binary_stl'] },
        mesh: { type: 'object' },
        mesh_a: { type: 'object' },
        mesh_b: { type: 'object' },
        mesh_path: { type: 'string' },
        stl_path: { type: 'string' },
        output_path: { type: 'string' },
        expected_spec: { type: 'object' },
        chord_tolerance_mm: { type: 'number', exclusiveMinimum: 0 },
        angle_tolerance_deg: { type: 'number', exclusiveMinimum: 0 },
        margin_mm: { type: 'number' },
        wall_samples: { type: 'integer', minimum: 16, maximum: 2048 },
        target_pid: { type: 'integer', minimum: 1 },
      },
    },
  }),
  Object.freeze({
    name: 'sw_view_capture',
    description: 'Zero-contamination uncolored 2x2/2x3 multi-view capture and 3D->2D projected Set-of-Mark (SoM) Pillow overlay compressed <= 256 KB.',
    risk: PTC_RISK_LEVELS.READ,
    dynamicRisk: (args) => (args?.output_path ? PTC_RISK_LEVELS.WRITE : PTC_RISK_LEVELS.READ),
    route: PTC_ROUTES.ORACLE,
    idempotent: true,
    isConcurrencySafe: (args) => Array.isArray(args?.views) && args.views.length > 0,
    pathFields: ['output_path'],
    tsInputName: 'SwViewCaptureInput',
    tsReturnType: 'SomOverlayResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['som_render', 'capture_active'], default: 'som_render' },
        views: { type: 'array', items: { type: 'object' } },
        faces: { type: 'array', items: { type: 'object' } },
        edges: { type: 'array', items: { type: 'object' } },
        grid: { type: 'string', enum: ['2x2', '2x3'] },
        max_bytes: { type: 'integer', minimum: 16384, maximum: 524288, default: 262144 },
        output_path: { type: 'string' },
        include_base64: { type: 'boolean', default: false },
      },
    },
  }),
  Object.freeze({
    name: 'sw_visual_critic',
    description: 'Evaluate uncolored projected SoM collage + deterministic Mesh Oracle report against engineering intent via structured VisualCriticVerdict.',
    risk: PTC_RISK_LEVELS.READ,
    dynamicRisk: () => PTC_RISK_LEVELS.READ,
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: true,
    isConcurrencySafe: () => true,
    pathFields: ['image_path'],
    tsInputName: 'SwVisualCriticInput',
    tsReturnType: 'SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['intent_summary'],
      properties: {
        intent_summary: { type: 'string' },
        image_path: { type: 'string' },
        oracle_report: { type: 'object' },
        som_mappings: { type: 'array', items: { type: 'object' } },
      },
    },
  }),
  Object.freeze({
    name: 'sw_heal_step',
    description: 'Causal Self-Healing v2 step: apply minimal-perturbation patch to root-cause local feature without mutating locked primary dimensions.',
    risk: PTC_RISK_LEVELS.WRITE,
    dynamicRisk: () => PTC_RISK_LEVELS.WRITE,
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: false,
    isConcurrencySafe: () => false,
    pathFields: [],
    tsInputName: 'SwHealStepInput',
    tsReturnType: 'SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['graph', 'oracle_delta'],
      properties: {
        graph: { type: 'object' },
        oracle_delta: { type: 'object' },
        locked_dimensions: { type: 'array', items: { type: 'string' } },
        round_index: { type: 'integer', minimum: 1, maximum: 6 },
      },
    },
  }),
  Object.freeze({
    name: 'sw_drawing',
    description: 'Audit vector drawing PDFs with PyMuPDF Sweep-Line, solve 2D anti-collision annotation layout, or generate SolidWorks drawings (PDF/DXF/SLDDRW).',
    risk: PTC_RISK_LEVELS.HIGH,
    dynamicRisk: (args) => {
      const act = args?.action;
      if (act === 'audit_pdf' || act === 'solve_layout') return PTC_RISK_LEVELS.READ;
      return PTC_RISK_LEVELS.HIGH;
    },
    route: PTC_ROUTES.ORACLE,
    idempotent: false,
    isConcurrencySafe: (args) => args?.action === 'audit_pdf' || args?.action === 'solve_layout',
    pathFields: ['pdf_path', 'drawing_path', 'output_path', 'source_path'],
    tsInputName: 'SwDrawingInput',
    tsReturnType: 'PdfLayoutAuditResult | PdfLayoutSolveResult | SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['action'],
      properties: {
        action: { type: 'string', enum: ['audit_pdf', 'solve_layout', 'generate', 'export'] },
        pdf_path: { type: 'string' },
        drawing_path: { type: 'string' },
        output_path: { type: 'string' },
        source_path: { type: 'string' },
        title_block_rect: { type: 'array', items: { type: 'number' } },
        border_rect: { type: 'array', items: { type: 'number' } },
        annotations: { type: 'array', items: { type: 'object' } },
        view_obstacles: { type: 'array', items: { type: 'array' } },
        sheet_bounds: { type: 'array', items: { type: 'number' } },
        margin_pt: { type: 'number', default: 6.0 },
      },
    },
  }),
  Object.freeze({
    name: 'sw_export_recover',
    description: 'Export STEP/STL/3MF/DXF with SystemOptionGuard protection, import STEP dumb bodies, or perform controlled session/dialog recovery (recover is NEVER_AUTO).',
    risk: PTC_RISK_LEVELS.HIGH,
    dynamicRisk: (args) => (args?.action === 'recover' ? PTC_RISK_LEVELS.NEVER_AUTO : PTC_RISK_LEVELS.HIGH),
    route: PTC_ROUTES.LEGACY_BRIDGE,
    idempotent: false,
    isConcurrencySafe: () => false,
    pathFields: ['output_path', 'step_path', 'output_dxf_path', 'source_path'],
    tsInputName: 'SwExportRecoverInput',
    tsReturnType: 'SwGenericOperationResult',
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['action'],
      properties: {
        action: { type: 'string', enum: ['export_neutral', 'export_dxf_flat', 'export_tessellation', 'import_step', 'recover'] },
        format: { type: 'string', enum: ['step', 'stl', '3mf', 'dxf', 'pdf'] },
        mode: { type: 'string', enum: ['itessellation', 'binary_stl'] },
        output_path: { type: 'string' },
        step_path: { type: 'string' },
        output_dxf_path: { type: 'string' },
        source_path: { type: 'string' },
        target_pid: { type: 'integer', minimum: 1 },
      },
    },
  }),
]);

export const PTC_15_MAP = Object.freeze(
  Object.assign(
    Object.create(null),
    Object.fromEntries(PTC_15_PRIMITIVES.map((p) => [p.name, p])),
  ),
);

export const PTC_15_NAMES = Object.freeze(PTC_15_PRIMITIVES.map((p) => p.name));

// =============================================================================
// 纯 TypeScript SDK 生成器（严格零 Python SDK / 已废除接口）
// =============================================================================
function jsonSchemaPropToTsType(prop) {
  if (!prop || typeof prop !== 'object') return 'unknown';
  if (Array.isArray(prop.enum) && prop.enum.length > 0) {
    return prop.enum.map((v) => JSON.stringify(v)).join(' | ');
  }
  switch (prop.type) {
    case 'string':
      return 'string';
    case 'number':
    case 'integer':
      return 'number';
    case 'boolean':
      return 'boolean';
    case 'array': {
      const itemTs = jsonSchemaPropToTsType(prop.items);
      return itemTs.includes('|') ? `Array<${itemTs}>` : `${itemTs}[]`;
    }
    case 'object': {
      if (prop.properties && typeof prop.properties === 'object') {
        const inner = Object.entries(prop.properties)
          .map(([k, v]) => `${k}?: ${jsonSchemaPropToTsType(v)};`)
          .join(' ');
        return `{ ${inner} [key: string]: unknown }`;
      }
      return 'Record<string, unknown>';
    }
    default:
      return 'unknown';
  }
}

function renderInputInterfaceTs(prim) {
  const schema = prim.inputSchema || {};
  const requiredSet = new Set(Array.isArray(schema.required) ? schema.required : []);
  const props = schema.properties || {};
  const lines = [
    `/**`,
    ` * Input contract for \`${prim.name}\`.`,
    ` * Default risk: \`${prim.risk}\` | Primary route: \`${prim.route}\` | Idempotent: \`${prim.idempotent}\`.`,
    ` * All linear dimensions MUST use millimeters (\`*_mm\`) and angles MUST use degrees (\`*_deg\`).`,
    ` */`,
    `export interface ${prim.tsInputName} {`,
  ];
  for (const [key, prop] of Object.entries(props)) {
    const opt = requiredSet.has(key) ? '' : '?';
    const tsType = jsonSchemaPropToTsType(prop);
    const defaultNote = prop.default !== undefined ? ` (default: ${JSON.stringify(prop.default)})` : '';
    lines.push(`  /** Parameter \`${key}\`${defaultNote}. */`);
    lines.push(`  ${key}${opt}: ${tsType};`);
  }
  lines.push('}');
  return lines.join('\n');
}

/**
 * 基于 PTC_15_PRIMITIVES 自动生成完整 TypeScript SDK 声明与 SwPtcClient 接口。
 */
export function renderPtcToolsSdkTs() {
  const inputInterfaces = PTC_15_PRIMITIVES.map(renderInputInterfaceTs).join('\n\n');
  const clientMethods = PTC_15_PRIMITIVES.map((prim) => [
    `  /**`,
    `   * ${prim.description}`,
    `   * @risk ${prim.risk}`,
    `   * @route ${prim.route}`,
    `   */`,
    `  ${prim.name}(input: ${prim.tsInputName}): Promise<PtcCallEnvelope<${prim.tsReturnType}>>;`,
  ].join('\n')).join('\n\n');

  return `// Auto-generated TypeScript SDK for dsh-solidworks PTC 15 orthogonal surface.
// Target runtime: DSH 0.3.0-rc.5 @deepseek-ai/dsh-tool-registry-ptc (TypeScript only).
// Unit contract: world millimeters (mm) & degrees (deg). Any *_m / *_rad key is rejected.

export type ToolSurfaceMode = 'legacy_89' | 'ptc_15';

export type PtcRiskLevel = 'READ' | 'WRITE' | 'HIGH' | 'NEVER_AUTO';

export type PtcRouteTarget = 'sw_core_host' | 'oracle' | 'legacy_bridge';

export type PtcErrorCode =
  | 'INVALID_TOOL_SURFACE'
  | 'UNKNOWN_PTC_PRIMITIVE'
  | 'POLICY_MODE'
  | 'UNIT_CONTRACT_VIOLATION'
  | 'PROTECTED_FILE_REFUSED'
  | 'PATH_OUTSIDE_ALLOWED_ROOTS'
  | 'CONFIRMATION_REQUIRED'
  | 'ARGUMENT_DEPTH_EXCEEDED'
  | 'PAYLOAD_TOO_LARGE'
  | 'INVALID_ARGUMENTS'
  | 'REQUIRES_LIVE_SOLIDWORKS'
  | 'ORACLE_EXECUTION_ERROR'
  | 'SW_BUSY'
  | 'RPC_ERROR';

export interface PtcCallEnvelope<T> {
  ok: boolean;
  status: 'ok' | 'refused' | 'REQUIRES_LIVE_SOLIDWORKS' | 'error';
  primitive: string;
  route: PtcRouteTarget;
  risk: PtcRiskLevel;
  code?: PtcErrorCode;
  reason?: string;
  result?: T;
}

export interface SwSessionResult {
  ok?: boolean;
  zero_com?: boolean;
  instances?: Array<{ pid: number; hwnd: number; z_order_rank: number; title?: string }>;
  modal_dialogs?: Array<{ hwnd: number; owner_pid: number; title?: string; class_name?: string }>;
  pid?: number;
  sw_version?: string;
  coordinate_system?: 'y_up' | 'z_up' | 'unknown';
}

export interface SwDocResult {
  ok?: boolean;
  pid?: number;
  doc_title?: string;
  doc_path?: string | null;
  before?: Record<string, unknown>;
  after?: Record<string, unknown>;
  mismatches?: Array<{ field: string; expected: unknown; actual: unknown }>;
}

export interface BrepFaceRecord {
  face_id: number;
  body_index: number;
  face_index: number;
  surface_type: string;
  area_mm2: number;
  normal: [number, number, number] | null;
}

export interface BrepEdgeRecord {
  edge_id: number;
  body_index: number;
  edge_index: number;
  is_line: boolean;
  is_circle: boolean;
  length_mm: number | null;
  diameter_mm: number | null;
  mid_point_mm: [number, number, number] | null;
  direction: [number, number, number] | null;
  axis_direction: [number, number, number] | null;
  convexity: 'convex' | 'concave' | null;
}

export interface BrepEdgeQueryResult {
  ok: boolean;
  pid?: number;
  body_count: number;
  face_count: number;
  edge_count: number;
  faces: BrepFaceRecord[];
  edges: BrepEdgeRecord[];
}

export interface GeometryOracleViolation {
  code: string;
  message: string;
  expected: unknown;
  actual: unknown;
}

export interface GeometryOracleResult {
  status: 'pass' | 'warn' | 'fail';
  body_kind: 'closed_solid' | 'open_surface';
  metrics: {
    is_watertight: boolean;
    vertex_count: number;
    triangle_count: number;
    boundary_edge_count: number;
    non_manifold_edge_count: number;
    volume_mm3: number | null;
    surface_area_mm2: number;
    bbox_mm: { min: [number, number, number]; max: [number, number, number]; size: [number, number, number] };
    min_wall_thickness_mm: number | null;
    p05_wall_thickness_mm: number | null;
    thin_wall_ratio: number | null;
  };
  warnings: string[];
  violations: GeometryOracleViolation[];
  elapsed_ms: number;
}

export interface AssemblyPairOracleResult {
  aabb_overlap: boolean;
  interference_detected: boolean;
  max_penetration_mm: number;
  min_clearance_mm: number;
  signed_min_distance_mm: number;
  penetrating_sample_count: number;
  estimated_overlap_volume_mm3: number;
  total_triangles: number;
  elapsed_ms: number;
}

export interface SomOverlayMapping {
  label: string;
  entity_type: 'face' | 'edge';
  entity_id: string | number;
  view: string;
  anchor_px: [number, number];
  box_px: [number, number, number, number];
  world_mm: [number, number, number];
  signature: Record<string, unknown>;
}

export interface SomOverlayResult {
  grid: '2x2' | '2x3';
  coloring_applied: false;
  total_tags: number;
  backface_culled_count: number;
  overlap_pairs: number;
  overlap_rate: number;
  wcag_contrast: { face_tag: number; edge_tag: number };
  compression: {
    canvas_size: [number, number];
    png_bytes: number;
    palette_colors: number;
    under_max_bytes: boolean;
  };
  mappings: SomOverlayMapping[];
  output_path: string | null;
  elapsed_ms: number;
}

export interface PdfLayoutAuditResult {
  page_index: number;
  page_size_pt: [number, number];
  border_rect: [number, number, number, number];
  title_block_rect: [number, number, number, number];
  view_boxes: Array<[number, number, number, number]>;
  extracted_annotation_count: number;
  defects: {
    dim_dim_overlap: Array<Record<string, unknown>>;
    dim_view_overlap: Array<Record<string, unknown>>;
    out_of_border: Array<Record<string, unknown>>;
    cjk_or_encoding_defect: Array<Record<string, unknown>>;
  };
  summary: {
    total_defects: number;
    dim_dim_overlap_count: number;
    dim_view_overlap_count: number;
    out_of_border_count: number;
    cjk_or_encoding_defect_count: number;
    passed: boolean;
  };
  elapsed_ms: number;
}

export interface PdfLayoutSolveResult {
  solved: boolean;
  before_overlaps: number;
  after_overlaps: number;
  total_displacement_pt: number;
  max_displacement_pt: number;
  placements: Array<{
    id: string;
    dx: number;
    dy: number;
    new_bbox: [number, number, number, number];
    moved: boolean;
  }>;
  elapsed_ms: number;
}

export interface SwMeasureResult {
  volume_mm3?: number;
  surface_area_mm2?: number;
  mass_g?: number;
  bbox_size_mm?: [number, number, number];
  [key: string]: unknown;
}

export type SwAssemblyResult = AssemblyPairOracleResult | SwGenericOperationResult;

export interface SwGenericOperationResult {
  status?: string;
  [key: string]: unknown;
}

${inputInterfaces}

export interface SwPtcClient {
${clientMethods}
}
`;
}

// =============================================================================
// 零削弱策略守卫（完全继承 lib/policy.js 安全不变量）
// =============================================================================
function checkArgDepth(value, depth = 0) {
  if (depth > MAX_ARG_DEPTH) return false;
  if (value === null || typeof value !== 'object') return true;
  if (Array.isArray(value)) {
    return value.every((item) => checkArgDepth(item, depth + 1));
  }
  return Object.values(value).every((val) => checkArgDepth(val, depth + 1));
}

function findForbiddenUnitKey(value, depth = 0, trail = '') {
  if (depth > MAX_ARG_DEPTH || value === null || typeof value !== 'object') return null;
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      const hit = findForbiddenUnitKey(value[i], depth + 1, `${trail}[${i}]`);
      if (hit) return hit;
    }
    return null;
  }
  for (const [k, v] of Object.entries(value)) {
    if (FORBIDDEN_UNIT_KEY_RE.test(k)) {
      return trail ? `${trail}.${k}` : k;
    }
    const hit = findForbiddenUnitKey(v, depth + 1, trail ? `${trail}.${k}` : k);
    if (hit) return hit;
  }
  return null;
}

function collectPtcPaths(value, out = [], depth = 0, currentKey = '', inCustomProps = false) {
  if (depth > MAX_ARG_DEPTH || value === null || value === undefined) return out;
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed === '' && currentKey && PTC_PATH_FIELDS_RE.test(currentKey)) {
      out.push('');
      return out;
    }
    if (inCustomProps) {
      // 合法物理单位（如 "2700 kg/m3"）放行；任何含 .. / \ 盘符或非法语法的一律按路径拦审
      if (isPhysicalUnitText(currentKey, trimmed)) {
        return out;
      }
      if (
        trimmed.includes('..')
        || trimmed.includes('\\')
        || trimmed.startsWith('/')
        || /^[a-zA-Z]:/.test(trimmed)
        || /^file:/i.test(trimmed)
        || hasForbiddenPathSyntax(trimmed)
        || PTC_PATH_FIELDS_RE.test(currentKey)
      ) {
        out.push(trimmed);
      }
      return out;
    }
    if (PTC_PATH_FIELDS_RE.test(currentKey) || isPathLike(currentKey, trimmed, null)) {
      out.push(trimmed);
    }
    return out;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      collectPtcPaths(item, out, depth + 1, currentKey, inCustomProps);
    }
    return out;
  }
  if (typeof value === 'object') {
    for (const [k, v] of Object.entries(value)) {
      const nextCustom = inCustomProps || k === 'properties' || k === 'custom_properties';
      collectPtcPaths(v, out, depth + 1, k, nextCustom);
    }
  }
  return out;
}

/**
 * 零削弱 PTC 策略守卫：与 lib/policy.js 保持同等 Fail-Closed、路径穿越拦截、受保护文件拦截与 NEVER_AUTO 红线。
 */
export function evaluatePtcPolicy(primitiveName, args = {}, policyConfig = {}) {
  const safeName = typeof primitiveName === 'string' ? primitiveName : '<non-string>';
  const prim = (typeof primitiveName === 'string' && Object.hasOwn(PTC_15_MAP, primitiveName))
    ? PTC_15_MAP[primitiveName]
    : null;
  if (!prim) {
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'UNKNOWN_PTC_PRIMITIVE',
      risk: PTC_RISK_LEVELS.HIGH,
      reason: `Primitive "${safeName}" is not in the PTC 15 orthogonal registry.`,
    };
  }

  const mode = policyConfig.mode || 'read-only';
  if (!['read-only', 'standard', 'full'].includes(mode)) {
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'INVALID_ARGUMENTS',
      risk: prim.risk,
      reason: `Unknown policy mode "${mode}".`,
    };
  }

  const denySet = new Set(Array.isArray(policyConfig.deny) ? policyConfig.deny : []);
  if (denySet.has(primitiveName)) {
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'TOOL_DENIED',
      risk: prim.risk,
      reason: `Primitive "${primitiveName}" is explicitly denied by configuration.`,
    };
  }

  if (!checkArgDepth(args)) {
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'ARGUMENT_DEPTH_EXCEEDED',
      risk: prim.risk,
      reason: `Arguments for "${primitiveName}" exceed max depth (${MAX_ARG_DEPTH}).`,
    };
  }

  try {
    const serialized = JSON.stringify(args ?? {});
    if (Buffer.byteLength(serialized, 'utf8') > MAX_PAYLOAD_BYTES) {
      return {
        allowed: false,
        primitive: primitiveName,
        code: 'PAYLOAD_TOO_LARGE',
        risk: prim.risk,
        reason: `Arguments for "${primitiveName}" exceed max payload size (${MAX_PAYLOAD_BYTES} bytes).`,
      };
    }
  } catch {
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'INVALID_ARGUMENTS',
      risk: prim.risk,
      reason: `Arguments for "${primitiveName}" are not JSON-serializable.`,
    };
  }

  // 单位铁律：15 原语显式拒绝 *_m / *_rad 字段
  const badUnitKey = findForbiddenUnitKey(args);
  if (badUnitKey) {
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'UNIT_CONTRACT_VIOLATION',
      risk: prim.risk,
      reason: `PTC 15 primitives strictly require world mm/deg units; forbidden key "${badUnitKey}" rejected.`,
    };
  }

  const effectiveRisk = typeof prim.dynamicRisk === 'function' ? prim.dynamicRisk(args) : prim.risk;
  const allowSet = new Set(Array.isArray(policyConfig.allow) ? policyConfig.allow : []);
  const explicitlyAllowed = allowSet.has(primitiveName);

  const modeAllows = mode === 'full'
    || (mode === 'standard' && (effectiveRisk === PTC_RISK_LEVELS.READ || effectiveRisk === PTC_RISK_LEVELS.WRITE))
    || (mode === 'read-only' && effectiveRisk === PTC_RISK_LEVELS.READ);

  if (!modeAllows && !explicitlyAllowed) {
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'POLICY_MODE',
      risk: effectiveRisk,
      reason: `Primitive "${primitiveName}" has effective risk ${effectiveRisk}, disallowed in "${mode}" mode.`,
    };
  }

  const paths = collectPtcPaths(args, [], 0, '', false);

  // 受保护文件不可被非 READ 原语修改
  if (effectiveRisk !== PTC_RISK_LEVELS.READ) {
    for (const p of paths) {
      const base = path.basename(String(p)).toLowerCase();
      if (PROTECTED_FILENAMES.includes(base) || base.startsWith('.env')) {
        return {
          allowed: false,
          primitive: primitiveName,
          code: 'PROTECTED_FILE_REFUSED',
          risk: effectiveRisk,
          reason: `Target "${base}" is a permanently protected file and cannot be modified.`,
        };
      }
    }
  }

  // Fail-Closed allowedRoots / 路径穿越 / 符号链接越界核验
  const explicitRoots = Array.isArray(policyConfig.allowedRoots)
    ? policyConfig.allowedRoots.filter((r) => typeof r === 'string' && r.trim() !== '').map((r) => path.resolve(r.trim()))
    : [];
  const remoteHostRejected = policyConfig.remoteHostRejected === true;
  const sessionCwd = typeof policyConfig.sessionCwd === 'string' && policyConfig.sessionCwd.trim() !== ''
    ? path.resolve(policyConfig.sessionCwd.trim())
    : null;
  const sessionRoots = Array.isArray(policyConfig.sessionRoots)
    ? policyConfig.sessionRoots.filter((r) => typeof r === 'string' && r.trim() !== '').map((r) => path.resolve(r.trim()))
    : [];

  let activeRoots = [];
  if (explicitRoots.length > 0) {
    activeRoots = explicitRoots;
  } else if (!remoteHostRejected) {
    if (sessionRoots.length > 0) activeRoots = sessionRoots;
    else if (sessionCwd) activeRoots = [sessionCwd];
  }

  const baseDir = (!remoteHostRejected && sessionCwd) ? sessionCwd : (activeRoots[0] ?? null);

  if (paths.length > 0) {
    if (activeRoots.length === 0) {
      return {
        allowed: false,
        primitive: primitiveName,
        code: 'PATH_OUTSIDE_ALLOWED_ROOTS',
        risk: effectiveRisk,
        reason: `Fail-closed: "${primitiveName}" targets "${paths[0] || '<empty>'}" with no allowedRoots configured.`,
      };
    }
    for (const candidate of paths) {
      if (hasForbiddenPathSyntax(candidate)) {
        return {
          allowed: false,
          primitive: primitiveName,
          code: 'PATH_OUTSIDE_ALLOWED_ROOTS',
          risk: effectiveRisk,
          reason: `Forbidden path syntax in "${candidate || '<empty>'}" for "${primitiveName}".`,
        };
      }
      const isAbs = path.isAbsolute(candidate) || /^[a-zA-Z]:[\\/]/.test(candidate) || candidate.startsWith('\\\\');
      const resolved = isAbs ? path.resolve(candidate) : (baseDir ? path.resolve(baseDir, candidate) : null);
      if (!resolved || !activeRoots.some((root) => isPathInside(resolved, root))) {
        return {
          allowed: false,
          primitive: primitiveName,
          code: 'PATH_OUTSIDE_ALLOWED_ROOTS',
          risk: effectiveRisk,
          reason: `Target "${candidate}" resolves outside allowed roots for "${primitiveName}".`,
        };
      }
    }
  }

  const rewrittenArgs = normalizePathArgs(args, baseDir, 0, '', {
    toolName: primitiveName === 'sw_modify' ? 'solidworks_set_custom_properties' : primitiveName,
  });
  const argDigest = digest(canonicalArgs(rewrittenArgs));

  // NEVER_AUTO 红线：永不因 autoApproveHighInAllowedRoots 免批
  if (effectiveRisk === PTC_RISK_LEVELS.NEVER_AUTO) {
    if (policyConfig.approvedGrant === true) {
      return {
        allowed: true,
        primitive: primitiveName,
        risk: effectiveRisk,
        granted: true,
        neverAuto: true,
        digest: argDigest,
        rewrittenArgs,
      };
    }
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'CONFIRMATION_REQUIRED',
      risk: effectiveRisk,
      neverAuto: true,
      digest: argDigest,
      reason: `Primitive "${primitiveName}" (action="${String(args?.action ?? '')}") is NEVER_AUTO and always requires interactive human approval.`,
    };
  }

  // HIGH 风险审批判定（与 lib/policy.js 6 约束等价）
  if (effectiveRisk === PTC_RISK_LEVELS.HIGH) {
    if (policyConfig.approvedGrant === true) {
      return {
        allowed: true,
        primitive: primitiveName,
        risk: effectiveRisk,
        granted: true,
        digest: argDigest,
        rewrittenArgs,
      };
    }
    const autoApprove = policyConfig.autoApproveHighInAllowedRoots === true;
    const isDeleteOwned = primitiveName === 'sw_modify' && args?.action === 'delete_owned';
    const pathlessHighAllowed = primitiveName === 'sw_build_graph' || (primitiveName === 'sw_modify' && !isDeleteOwned);
    if (!isDeleteOwned && mode === 'full' && autoApprove && explicitRoots.length > 0 && (paths.length > 0 || pathlessHighAllowed)) {
      return {
        allowed: true,
        primitive: primitiveName,
        risk: effectiveRisk,
        granted: false,
        autoApproved: true,
        code: 'AUTO_APPROVED_IN_ALLOWED_ROOTS',
        digest: argDigest,
        rewrittenArgs,
      };
    }
    return {
      allowed: false,
      primitive: primitiveName,
      code: 'CONFIRMATION_REQUIRED',
      risk: effectiveRisk,
      digest: argDigest,
      reason: `Primitive "${primitiveName}" is HIGH risk and requires interactive human approval via DSH Host.`,
    };
  }

  return {
    allowed: true,
    primitive: primitiveName,
    risk: effectiveRisk,
    granted: false,
    digest: argDigest,
    rewrittenArgs,
  };
}

// =============================================================================
// 统一执行路由器（SwCoreHostClient / oracle/cli.py / legacyExecutor）
// =============================================================================
export function resolveDefaultOraclePython(repoRoot = REPO_ROOT) {
  if (process.env.DSH_SW_ORACLE_PYTHON && fs.existsSync(process.env.DSH_SW_ORACLE_PYTHON)) {
    return process.env.DSH_SW_ORACLE_PYTHON;
  }
  const candidates = [
    path.join(repoRoot, '.venv-dsh-sw', 'Scripts', 'python.exe'),
    path.join(path.dirname(repoRoot), '.venv-dsh-sw', 'Scripts', 'python.exe'),
    path.join(repoRoot, '.venv-dsh-sw', 'bin', 'python'),
    path.join(path.dirname(repoRoot), '.venv-dsh-sw', 'bin', 'python'),
  ];
  for (const cand of candidates) {
    if (fs.existsSync(cand)) return cand;
  }
  return null;
}

function invokeOracleCli(oraclePython, command, payload, { repoRoot = REPO_ROOT, timeoutMs = 60_000 } = {}) {
  if (!oraclePython || !fs.existsSync(oraclePython)) {
    const err = new Error(`Oracle Python interpreter not found: ${String(oraclePython)}`);
    err.code = 'ORACLE_EXECUTION_ERROR';
    throw err;
  }
  const env = {
    ...process.env,
    PYTHONDONTWRITEBYTECODE: '1',
    PYTHONUTF8: '1',
    PYTHONIOENCODING: 'utf-8',
  };
  const proc = spawnSync(
    oraclePython,
    ['-B', '-m', 'oracle.cli', command, '--input', '-'],
    {
      cwd: repoRoot,
      env,
      input: JSON.stringify(payload),
      encoding: 'utf8',
      windowsHide: true,
      timeout: timeoutMs,
      maxBuffer: 32 * 1024 * 1024,
    },
  );
  const rawOut = (proc.stdout || '').trim();
  let parsed = null;
  if (rawOut) {
    const lastLine = rawOut.split(/\r?\n/).filter(Boolean).pop();
    try {
      parsed = JSON.parse(lastLine);
    } catch {
      parsed = null;
    }
  }
  if (proc.status !== 0 || !parsed || parsed.ok !== true) {
    const msg = parsed?.error?.message || proc.stderr?.trim() || `oracle.cli ${command} exited with code ${proc.status}`;
    const err = new Error(msg);
    err.code = parsed?.error?.code || 'ORACLE_EXECUTION_ERROR';
    err.details = parsed || { status: proc.status, stderr: proc.stderr };
    throw err;
  }
  return parsed.result;
}

function resolveRoutePlan(primitiveName, args) {
  switch (primitiveName) {
    case 'sw_session': {
      const act = args?.action || 'probe';
      if (act === 'probe' || act === 'window_context') return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'probe_instances' };
      if (act === 'bind') return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'bind_instance' };
      if (act === 'health') return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'health' };
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    }
    case 'sw_doc':
      if (args?.action === 'units') return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'document_units' };
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    case 'sw_topology':
      if (!args?.action || args.action === 'query_brep_edges' || args.action === 'extract_brep') {
        return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'query_brep_edges' };
      }
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    case 'sw_feature':
      if (args?.op === 'sheet_metal_edge_flange') return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'edge_flange' };
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    case 'sw_mesh_oracle': {
      const act = args?.action || 'mesh_check';
      if (act === 'export_tessellation') return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'export_tessellation' };
      if (act === 'assembly_pair') return { target: PTC_ROUTES.ORACLE, cli: 'assembly-pair' };
      return { target: PTC_ROUTES.ORACLE, cli: 'mesh-check' };
    }
    case 'sw_assembly':
      if (args?.action === 'pair_check') return { target: PTC_ROUTES.ORACLE, cli: 'assembly-pair' };
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    case 'sw_view_capture':
      if (args?.action === 'som_render' || (Array.isArray(args?.views) && args.views.length > 0)) {
        return { target: PTC_ROUTES.ORACLE, cli: 'som-render' };
      }
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    case 'sw_drawing':
      if (args?.action === 'audit_pdf') return { target: PTC_ROUTES.ORACLE, cli: 'pdf-audit' };
      if (args?.action === 'solve_layout') return { target: PTC_ROUTES.ORACLE, cli: 'pdf-solve-layout' };
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    case 'sw_export_recover':
      if (args?.action === 'export_tessellation') return { target: PTC_ROUTES.SW_CORE_HOST, rpc: 'export_tessellation' };
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
    default:
      return { target: PTC_ROUTES.LEGACY_BRIDGE };
  }
}

/**
 * 创建统一 PTC 15 执行路由器。
 */
export function createPtcDispatcher({
  hostClient = null,
  oraclePython = null,
  policyConfig = {},
  legacyExecutor = null,
  toolSurface = 'ptc_15',
  repoRoot = REPO_ROOT,
} = {}) {
  const surfaceInfo = validateToolSurfaceConfig({ toolSurface });
  const resolvedOraclePython = oraclePython || resolveDefaultOraclePython(repoRoot);

  return {
    getSurfaceInfo() {
      return {
        ...surfaceInfo,
        primitiveCount: PTC_15_PRIMITIVES.length,
        oraclePythonAvailable: Boolean(resolvedOraclePython && fs.existsSync(resolvedOraclePython)),
        hostClientConnected: Boolean(hostClient && hostClient.isConnected),
      };
    },

    listPrimitives() {
      return PTC_15_PRIMITIVES.map((p) => ({
        name: p.name,
        risk: p.risk,
        route: p.route,
        idempotent: p.idempotent,
      }));
    },

    async dispatch(primitiveName, args = {}, callCtx = {}) {
      const mergedPolicy = { ...policyConfig, ...callCtx };
      const decision = evaluatePtcPolicy(primitiveName, args, mergedPolicy);
      const plan = resolveRoutePlan(primitiveName, args);

      if (!decision.allowed) {
        return {
          ok: false,
          status: 'refused',
          primitive: primitiveName,
          route: plan.target,
          risk: decision.risk,
          code: decision.code,
          neverAuto: decision.neverAuto === true,
          reason: decision.reason,
        };
      }

      const effectiveArgs = decision.rewrittenArgs ?? args;

      if (plan.target === PTC_ROUTES.SW_CORE_HOST) {
        if (!hostClient) {
          return {
            ok: false,
            status: 'REQUIRES_LIVE_SOLIDWORKS',
            primitive: primitiveName,
            route: PTC_ROUTES.SW_CORE_HOST,
            risk: decision.risk,
            code: 'REQUIRES_LIVE_SOLIDWORKS',
            reason: `SwCoreHostClient is not attached for RPC "${plan.rpc}".`,
          };
        }
        try {
          const rpcParams = { ...effectiveArgs };
          delete rpcParams.action;
          delete rpcParams.op;
          const result = await hostClient.call(plan.rpc, rpcParams);
          return {
            ok: true,
            status: 'ok',
            primitive: primitiveName,
            route: PTC_ROUTES.SW_CORE_HOST,
            rpc: plan.rpc,
            risk: decision.risk,
            result,
          };
        } catch (err) {
          return {
            ok: false,
            status: 'error',
            primitive: primitiveName,
            route: PTC_ROUTES.SW_CORE_HOST,
            rpc: plan.rpc,
            risk: decision.risk,
            code: err.errorCode || err.code || 'RPC_ERROR',
            reason: err.message,
            data: err.data ?? null,
          };
        }
      }

      if (plan.target === PTC_ROUTES.ORACLE) {
        try {
          const cliPayload = { ...effectiveArgs };
          if (plan.cli === 'mesh-check' && !cliPayload.mesh && (cliPayload.mesh_path || cliPayload.stl_path)) {
            cliPayload.mesh = { stl_path: cliPayload.mesh_path || cliPayload.stl_path };
          }
          const result = invokeOracleCli(resolvedOraclePython, plan.cli, cliPayload, { repoRoot });
          return {
            ok: true,
            status: 'ok',
            primitive: primitiveName,
            route: PTC_ROUTES.ORACLE,
            cli: plan.cli,
            risk: decision.risk,
            result,
          };
        } catch (err) {
          return {
            ok: false,
            status: 'error',
            primitive: primitiveName,
            route: PTC_ROUTES.ORACLE,
            cli: plan.cli,
            risk: decision.risk,
            code: err.code || 'ORACLE_EXECUTION_ERROR',
            reason: err.message,
          };
        }
      }

      if (typeof legacyExecutor === 'function') {
        const legacyRes = await legacyExecutor(primitiveName, effectiveArgs, { ...callCtx, policyDecision: decision });
        return {
          ok: true,
          status: 'ok',
          primitive: primitiveName,
          route: PTC_ROUTES.LEGACY_BRIDGE,
          risk: decision.risk,
          result: legacyRes,
        };
      }

      return {
        ok: false,
        status: 'REQUIRES_LIVE_SOLIDWORKS',
        primitive: primitiveName,
        route: PTC_ROUTES.LEGACY_BRIDGE,
        risk: decision.risk,
        code: 'REQUIRES_LIVE_SOLIDWORKS',
        reason: `Primitive "${primitiveName}" requires a live SolidWorks desktop session or injected legacyExecutor (no mock pass permitted).`,
      };
    },
  };
}

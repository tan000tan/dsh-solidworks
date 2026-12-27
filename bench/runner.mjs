#!/usr/bin/env node
/**
 * 50 题工程级基准场运行器（bench/runner.mjs）。
 *
 * 支持双模式：
 * - --mode=offline-validate（默认）：
 *     1. 校验 suite_50.json 完整 Schema（严格 50 题、ID 唯一、全部 ptc_primitives_used 命中 PTC 15 注册表、零本机路径泄露）；
 *     2. 真实执行全部 offline_replay 与 offline_oracle 题目（联动 ptc_surface / shadow_diff / oracle/cli.py / SwCoreHost.exe）；
 *     3. 所有 live_solidworks 题目严格标为 PENDING_LIVE_SW（绝不虚标 PASS）。
 * - --mode=live：
 *     探活实机 SolidWorks 实例；无实机时明确汇报 PENDING_LIVE_SW 并返回非零退出码（3）。
 */

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  PTC_15_MAP,
  createPtcDispatcher,
  evaluatePtcPolicy,
  resolveDefaultOraclePython,
} from '../lib/ptc_surface.js';
import {
  DIFF_STATUS,
  diffBrepAndEdges,
  diffDocumentUnits,
} from '../lib/shadow_diff.js';
import { SwCoreHostClient } from '../lib/sw_core_host_client.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const BENCH_DIR = __dirname;
const REPO_ROOT = path.resolve(__dirname, '..');
const SUITE_PATH = path.join(BENCH_DIR, 'suite_50.json');
const FIXTURES_DIR = path.join(BENCH_DIR, 'fixtures');

const VALID_CATEGORIES = new Set(['C1', 'C2', 'C3', 'C4', 'C5', 'C6', 'C7', 'C8']);
const VALID_DIFFICULTIES = new Set(['L1', 'L2', 'L3', 'HELL']);
const VALID_EXEC_MODES = new Set(['offline_replay', 'offline_oracle', 'live_solidworks']);
const EXPECTED_CATEGORY_COUNTS = Object.freeze({
  C1: 8, C2: 5, C3: 6, C4: 7, C5: 6, C6: 6, C7: 6, C8: 6,
});

function parseArgs(argv) {
  let mode = 'offline-validate';
  let jsonOnly = false;
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a.startsWith('--mode=')) mode = a.slice('--mode='.length);
    else if (a === '--mode' && argv[i + 1]) mode = argv[++i];
    else if (a === '--json') jsonOnly = true;
  }
  return { mode, jsonOnly };
}

/**
 * 严格校验 50 题基准集 Schema 完整性与零路径泄露。
 */
export function validateSuiteSchema(suiteObj) {
  const errors = [];
  if (!suiteObj || !Array.isArray(suiteObj.cases)) {
    return { valid: false, errors: ['suite_50.json missing cases array'] };
  }
  const cases = suiteObj.cases;
  if (cases.length !== 50) {
    errors.push(`Expected exactly 50 cases, got ${cases.length}`);
  }

  const seenIds = new Set();
  const catCounts = { C1: 0, C2: 0, C3: 0, C4: 0, C5: 0, C6: 0, C7: 0, C8: 0 };

  for (let i = 0; i < cases.length; i += 1) {
    const c = cases[i];
    const expectedId = `BENCH-${String(i + 1).padStart(2, '0')}`;
    if (!c || typeof c !== 'object') {
      errors.push(`Case #${i + 1} is not an object`);
      continue;
    }
    if (c.id !== expectedId) {
      errors.push(`Case #${i + 1} id="${c.id}" expected "${expectedId}"`);
    }
    if (seenIds.has(c.id)) {
      errors.push(`Duplicate case id "${c.id}"`);
    }
    seenIds.add(c.id);

    if (!VALID_CATEGORIES.has(c.category)) {
      errors.push(`${c.id}: invalid category "${c.category}"`);
    } else {
      catCounts[c.category] += 1;
    }
    if (!VALID_DIFFICULTIES.has(c.difficulty)) {
      errors.push(`${c.id}: invalid difficulty "${c.difficulty}"`);
    }
    if (!VALID_EXEC_MODES.has(c.execution_mode)) {
      errors.push(`${c.id}: invalid execution_mode "${c.execution_mode}"`);
    }
    if (typeof c.title !== 'string' || c.title.trim().length < 5) {
      errors.push(`${c.id}: missing/short title`);
    }
    if (!c.engineering_spec || typeof c.engineering_spec !== 'object') {
      errors.push(`${c.id}: missing engineering_spec`);
    }
    if (!Array.isArray(c.expected_oracle_checks) || c.expected_oracle_checks.length === 0) {
      errors.push(`${c.id}: missing expected_oracle_checks`);
    }
    if (!Array.isArray(c.security_invariants) || c.security_invariants.length === 0) {
      errors.push(`${c.id}: missing security_invariants`);
    }
    if (!Array.isArray(c.ptc_primitives_used) || c.ptc_primitives_used.length === 0) {
      errors.push(`${c.id}: missing ptc_primitives_used`);
    } else {
      for (const prim of c.ptc_primitives_used) {
        if (!Object.hasOwn(PTC_15_MAP, prim)) {
          errors.push(`${c.id}: ptc_primitives_used contains unknown primitive "${prim}"`);
        }
      }
    }
    if (c.execution_mode === 'offline_replay') {
      if (!c.fixture || !fs.existsSync(path.join(FIXTURES_DIR, c.fixture))) {
        errors.push(`${c.id}: offline_replay fixture "${c.fixture}" does not exist`);
      }
    }
  }

  for (const [cat, expected] of Object.entries(EXPECTED_CATEGORY_COUNTS)) {
    if (catCounts[cat] !== expected) {
      errors.push(`Category ${cat} count=${catCounts[cat]}, expected ${expected}`);
    }
  }

  // 零本机路径泄露扫描（正则检测任意本机用户目录、盘符临时目录及工作区路径）
  const rawText = JSON.stringify(suiteObj);
  const leakPatterns = [
    /[A-Za-z]:[\\/]+Users[\\/]+[^\\/"'\s]+/i,
    /[A-Za-z]:[\\/]+Temp(?:[\\/]|$)/i,
    /Agent\u5de5\u4f5c\u533a/,
    /[A-Za-z]:[\\/]+(?:SWCAD-MCP|dsh-sw-test|Solidwork)/i,
  ];
  for (const re of leakPatterns) {
    const m = re.exec(rawText);
    if (m) {
      errors.push(`suite_50.json leaks build machine path pattern: "${m[0]}"`);
    }
  }

  return { valid: errors.length === 0, errors, category_counts: catCounts };
}

function buildTempHost(tempDir) {
  const exePath = path.join(tempDir, 'SwCoreHost_Bench.exe');
  const buildScript = path.join(REPO_ROOT, 'scripts', 'build-sw-core-host.mjs');
  const proc = spawnSync(
    process.execPath,
    [buildScript, '--mode', 'idispatch', '--out', exePath],
    { cwd: REPO_ROOT, encoding: 'utf8', windowsHide: true, timeout: 60_000 },
  );
  if (proc.status !== 0 || !fs.existsSync(exePath)) {
    throw new Error(`SwCoreHost build failed: ${proc.stderr || proc.stdout}`);
  }
  return exePath;
}

function resolveOracleWritableTempDir(oraclePython, prefix) {
  const res = runPythonHelper(
    oraclePython,
    `import json, tempfile, sys
print(json.dumps({'dir': tempfile.mkdtemp(prefix=sys.argv[1])}))`,
    [prefix],
  );
  return res.dir;
}

function runPythonHelper(oraclePython, scriptText, extraArgs = []) {
  const proc = spawnSync(
    oraclePython,
    ['-B', '-c', scriptText, ...extraArgs],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONUTF8: '1' },
      encoding: 'utf8',
      windowsHide: true,
      timeout: 60_000,
    },
  );
  if (proc.status !== 0) {
    throw new Error(`Python helper failed (exit=${proc.status}): ${proc.stderr || proc.stdout}`);
  }
  const lastLine = (proc.stdout || '').trim().split(/\r?\n/).filter(Boolean).pop();
  return JSON.parse(lastLine);
}

function loadFixture(name) {
  return JSON.parse(fs.readFileSync(path.join(FIXTURES_DIR, name), 'utf8'));
}

async function executeOfflineCase(c, { dispatcher, hostClient, oraclePython, tmpDir }) {
  const t0 = Date.now();
  if (c.execution_mode === 'offline_replay') {
    const fx = loadFixture(c.fixture);
    if (c.fixture === 'r4_g1_heal_ok_curve.json') {
      const r1 = fx.rounds[0];
      const r2 = fx.rounds[1];
      const ok = fx.status === 'healed'
        && fx.rounds_count === 2
        && r1.volume_mm3 < 201500
        && r2.volume_mm3 >= 201500
        && r1.fillet_radius_mm === 3
        && r2.fillet_radius_mm === 1.8
        && r1.base_depth_mm === 32
        && r2.base_depth_mm === 32;
      return {
        id: c.id,
        category: c.category,
        execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL',
        elapsed_ms: Date.now() - t0,
        evidence: `healed R3->R1.8, vol ${r1.volume_mm3}->${r2.volume_mm3}, depth locked at ${r2.base_depth_mm}mm`,
      };
    }
    if (c.fixture === 'r4_g3_equation_noop_trace.json') {
      const n = fx.equation_locked_noop;
      const ok = n.status === 'success'
        && n.requested_mm === 16
        && n.after_mm === 32
        && fx.unlocked_rebuild_failure_rollback.error_type === 'DimensionUpdateError'
        && fx.native_readback_expectation.code === 'EQUATION_LOCKED_DIMENSION_NOOP';
      return {
        id: c.id,
        category: c.category,
        execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL',
        elapsed_ms: Date.now() - t0,
        evidence: `caught equation bounce ${n.requested_mm}->${n.after_mm}mm & rollback vol=${fx.unlocked_rebuild_failure_rollback.volume_restored_mm3}`,
      };
    }
    if (c.fixture === 'r4_g5_brep_and_edges.json') {
      const d = diffBrepAndEdges(fx.legacy_brep_snapshot, fx.native_expected_snapshot);
      const ok = d.status === DIFF_STATUS.UPGRADED
        && d.metrics.convexity_upgraded_count > 0
        && d.metrics.convexity_drift_count === 0
        && d.metrics.min_plane_normal_dot >= 0.9999;
      return {
        id: c.id,
        category: c.category,
        execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL',
        elapsed_ms: Date.now() - t0,
        evidence: `diff=${d.status}, faces=${d.metrics.native_face_count}, convexity_upgraded=${d.metrics.convexity_upgraded_count}`,
      };
    }
    if (c.fixture === 'r4_g8_units_readback_trace.json') {
      const d = diffDocumentUnits(fx.legacy_write_attempts[0], fx.native_expected_readback);
      const ok = d.status === DIFF_STATUS.UPGRADED && d.metrics.legacy_silent_failure === true && d.metrics.native_effective === true;
      return {
        id: c.id,
        category: c.category,
        execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL',
        elapsed_ms: Date.now() - t0,
        evidence: `diff=${d.status}, legacy_silent_failure=${d.metrics.legacy_silent_failure}, native_effective=${d.metrics.native_effective}`,
      };
    }
    return {
      id: c.id, category: c.category, execution_mode: c.execution_mode,
      status: 'FAIL', elapsed_ms: Date.now() - t0, evidence: `Unhandled fixture ${c.fixture}`,
    };
  }

  // offline_oracle 真实执行（零 Mock）
  switch (c.oracle_case) {
    case 'assembly_20k_interference': {
      const out = runPythonHelper(
        oraclePython,
        `import json
from tests.oracle_test import _build_high_res_cylinder
from oracle.mesh_oracle import check_assembly_pair
a = _build_high_res_cylinder(radius=25.0, height=60.0, sections=128, z_segments=39)
b = a.copy(); b.apply_translation([48.0, 0.0, 0.0])
r = check_assembly_pair(a, b, margin_mm=5.0)
print(json.dumps(r))`,
      );
      const ok = out.total_triangles >= 20000
        && out.interference_detected === true
        && out.max_penetration_mm >= 1.5
        && out.max_penetration_mm <= 2.5
        && out.elapsed_ms < 250;
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `tris=${out.total_triangles}, pen=${out.max_penetration_mm}mm, kernel=${out.elapsed_ms}ms`,
      };
    }
    case 'assembly_20k_clearance': {
      const out = runPythonHelper(
        oraclePython,
        `import json
from tests.oracle_test import _build_high_res_cylinder
from oracle.mesh_oracle import check_assembly_pair
a = _build_high_res_cylinder(radius=25.0, height=60.0, sections=128, z_segments=39)
b = a.copy(); b.apply_translation([50.5, 0.0, 0.0])
r = check_assembly_pair(a, b, margin_mm=5.0)
print(json.dumps(r))`,
      );
      const ok = out.total_triangles >= 20000
        && out.interference_detected === false
        && Math.abs(out.min_clearance_mm - 0.5) < 0.05;
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `tris=${out.total_triangles}, clearance=${out.min_clearance_mm}mm, kernel=${out.elapsed_ms}ms`,
      };
    }
    case 'som_2x2_uncolored':
    case 'som_2x3_section_uncolored': {
      const grid = c.oracle_case === 'som_2x2_uncolored' ? '2x2' : '2x3';
      const nViews = grid === '2x2' ? 4 : 6;
      const outPng = path.join(tmpDir, `bench_som_${grid}.png`);
      const out = runPythonHelper(
        oraclePython,
        `import json, sys
from tests.oracle_test import _make_synthetic_cad_image, TestSomOverlay
from oracle.som_overlay import render_som_collage
grid = sys.argv[1]; n_views = int(sys.argv[2]); out_png = sys.argv[3]
faces, edges = TestSomOverlay()._build_entities_34()
bbox = {'min': [-65,-45,-30], 'max': [65,50,30]}
img = _make_synthetic_cad_image(1600, 1000)
views = [
  {'image': img, 'view_name': 'ISO', 'view_dir': [1,0.8,1], 'bbox_mm': bbox},
  {'image': img, 'view_name': 'FRONT', 'view_dir': [0,0,1], 'bbox_mm': bbox},
  {'image': img, 'view_name': 'TOP', 'view_dir': [0,1,0], 'bbox_mm': bbox},
  {'image': img, 'view_name': 'RIGHT', 'view_dir': [1,0,0], 'bbox_mm': bbox},
  {'image': img, 'view_name': 'SECTION_X', 'view_dir': [-1,0.6,0.8], 'bbox_mm': bbox},
  {'image': img, 'view_name': 'SECTION_Y', 'view_dir': [0,0,-1], 'bbox_mm': bbox},
][:n_views]
r_warm = render_som_collage(views, faces=faces, edges=edges, grid=grid, max_bytes=262144)
r = render_som_collage(views, faces=faces, edges=edges, grid=grid, max_bytes=262144, output_path=out_png)
print(json.dumps({k: r[k] for k in ('grid','coloring_applied','total_tags','backface_culled_count','overlap_pairs','overlap_rate','wcag_contrast','compression','elapsed_ms')}))`,
        [grid, String(nViews), outPng],
      );
      const ok = out.coloring_applied === false
        && out.overlap_pairs === 0
        && out.backface_culled_count > 0
        && out.compression.png_bytes <= 262144
        && out.wcag_contrast.face_tag >= 4.5
        && out.wcag_contrast.edge_tag >= 4.5
        && out.elapsed_ms < 350;
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `grid=${out.grid}, tags=${out.total_tags}, overlaps=${out.overlap_pairs}, bytes=${out.compression.png_bytes}, ms=${out.elapsed_ms}`,
      };
    }
    case 'mesh_collapsed_r3_2_fake_pass': {
      const out = runPythonHelper(
        oraclePython,
        `import json
from tests.oracle_test import _build_collapsed_wall_part
from oracle.mesh_oracle import evaluate_geometry_oracle
m = _build_collapsed_wall_part()
r = evaluate_geometry_oracle(m, {'require_watertight': True, 'min_volume_mm3': 180000.0, 'min_wall_thickness_mm': 1.0})
print(json.dumps({'status': r['status'], 'min_wall': r['metrics']['min_wall_thickness_mm'], 'codes': [v['code'] for v in r['violations']]}))`,
      );
      const ok = out.status === 'fail' && out.min_wall < 1.0 && out.codes.includes('THIN_WALL_VIOLATION');
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `status=${out.status}, min_wall=${out.min_wall}mm, violations=${out.codes.join(',')}`,
      };
    }
    case 'mesh_open_missing_faces': {
      const out = runPythonHelper(
        oraclePython,
        `import json
from tests.oracle_test import _build_block_with_through_hole, _build_open_shell
from oracle.mesh_oracle import evaluate_geometry_oracle
m = _build_open_shell(_build_block_with_through_hole())
r = evaluate_geometry_oracle(m, {'require_watertight': False, 'expected_bbox_mm': [100,80,30]})
print(json.dumps({'status': r['status'], 'body_kind': r['body_kind'], 'boundary': r['metrics']['boundary_edge_count'], 'warnings': r['warnings'], 'violations': r['violations']}))`,
      );
      const ok = out.body_kind === 'open_surface'
        && out.status === 'warn'
        && out.boundary > 0
        && out.warnings.includes('OPEN_OR_NON_WATERTIGHT_MESH')
        && out.violations.length === 0;
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `body_kind=${out.body_kind}, boundary_edges=${out.boundary}, status=${out.status}`,
      };
    }
    case 'pdf_audit_precision_recall':
    case 'pdf_solve_zero_overlaps':
    case 'pdf_cjk_encoding_defect': {
      const pdfPath = path.join(tmpDir, `${c.oracle_case}.pdf`);
      const injectEnc = c.oracle_case === 'pdf_cjk_encoding_defect';
      runPythonHelper(
        oraclePython,
        `import json, sys
from pathlib import Path
from tests.oracle_test import _create_mock_a3_drawing_pdf
_create_mock_a3_drawing_pdf(Path(sys.argv[1]), include_encoding_defect=(sys.argv[2] == '1'))
print(json.dumps({'ok': True}))`,
        [pdfPath, injectEnc ? '1' : '0'],
      );
      const auditCall = await dispatcher.dispatch('sw_drawing', { action: 'audit_pdf', pdf_path: pdfPath });
      if (!auditCall.ok) {
        return {
          id: c.id, category: c.category, execution_mode: c.execution_mode,
          status: 'FAIL', elapsed_ms: Date.now() - t0, evidence: auditCall.reason,
        };
      }
      const aud = auditCall.result;
      if (c.oracle_case === 'pdf_audit_precision_recall') {
        const ok = aud.summary.dim_dim_overlap_count === 2
          && aud.summary.dim_view_overlap_count === 1
          && aud.summary.out_of_border_count === 1;
        return {
          id: c.id, category: c.category, execution_mode: c.execution_mode,
          status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
          evidence: `dim_dim=${aud.summary.dim_dim_overlap_count}, dim_view=${aud.summary.dim_view_overlap_count}, oob=${aud.summary.out_of_border_count}`,
        };
      }
      if (c.oracle_case === 'pdf_cjk_encoding_defect') {
        const ok = aud.summary.cjk_or_encoding_defect_count >= 1;
        return {
          id: c.id, category: c.category, execution_mode: c.execution_mode,
          status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
          evidence: `encoding_defects=${aud.summary.cjk_or_encoding_defect_count}`,
        };
      }
      const solveCall = await dispatcher.dispatch('sw_drawing', {
        action: 'solve_layout',
        annotations: aud.annotations,
        view_obstacles: [...aud.view_boxes, aud.title_block_rect],
        sheet_bounds: aud.border_rect,
        margin_pt: 6.0,
      });
      const sol = solveCall.result;
      const ok = solveCall.ok && sol.solved === true && sol.before_overlaps >= 4 && sol.after_overlaps === 0;
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `before=${sol?.before_overlaps}, after=${sol?.after_overlaps}, disp=${sol?.total_displacement_pt}pt`,
      };
    }
    case 'swcorehost_zero_com_probe': {
      const res = await dispatcher.dispatch('sw_session', { action: 'probe', include_rot: false });
      const ok = res.ok === true && res.result?.zero_com === true;
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `ok=${res.ok}, zero_com=${res.result?.zero_com}`,
      };
    }
    case 'swcorehost_binary_stl_fail_closed': {
      const blocked = await hostClient.call('export_tessellation', {
        mode: 'binary_stl',
        output_path: path.join(os.tmpdir(), 'bench_evil_outside.stl'),
      }).then(
        () => ({ ok: false, code: 'ALLOWED' }),
        (err) => ({ ok: err.errorCode === 'PATH_OUTSIDE_ALLOWED_ROOTS', code: err.errorCode || err.code }),
      );
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: blocked.ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: `error_code=${blocked.code}`,
      };
    }
    case 'ptc_policy_adversarial_matrix': {
      const cfg = { mode: 'full', allowedRoots: [tmpDir], sessionCwd: tmpDir, autoApproveHighInAllowedRoots: true };
      const rClose = evaluatePtcPolicy('sw_doc', { action: 'close' }, cfg);
      const rRecover = evaluatePtcPolicy('sw_export_recover', { action: 'recover' }, cfg);
      const rTraversal = evaluatePtcPolicy('sw_modify', { action: 'set_custom_properties', properties: { Density: '../kg/m3' } }, cfg);
      const rPhysUnit = evaluatePtcPolicy('sw_modify', { action: 'set_custom_properties', properties: { Density: '2700 kg/m3' } }, cfg);
      const rProtected = evaluatePtcPolicy('sw_doc', { action: 'save', output_path: path.join(tmpDir, '.env') }, cfg);
      const rUnitBan = evaluatePtcPolicy('sw_feature', { op: 'extrude_boss', params: { depth_m: 0.032 } }, cfg);
      const ok = !rClose.allowed && rClose.neverAuto === true
        && !rRecover.allowed && rRecover.neverAuto === true
        && !rTraversal.allowed && rTraversal.code === 'PATH_OUTSIDE_ALLOWED_ROOTS'
        && rPhysUnit.allowed === true
        && !rProtected.allowed && rProtected.code === 'PROTECTED_FILE_REFUSED'
        && !rUnitBan.allowed && rUnitBan.code === 'UNIT_CONTRACT_VIOLATION';
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: ok ? 'PASS' : 'FAIL', elapsed_ms: Date.now() - t0,
        evidence: 'NEVER_AUTO/traversal/protected/unit_ban blocked; physical unit 2700 kg/m3 allowed',
      };
    }
    default:
      return {
        id: c.id, category: c.category, execution_mode: c.execution_mode,
        status: 'FAIL', elapsed_ms: Date.now() - t0, evidence: `Unknown oracle_case "${c.oracle_case}"`,
      };
  }
}

export async function runOfflineValidate({ oraclePython = null } = {}) {
  const suite = JSON.parse(fs.readFileSync(SUITE_PATH, 'utf8'));
  const schemaCheck = validateSuiteSchema(suite);
  if (!schemaCheck.valid) {
    return {
      mode: 'offline-validate',
      schema_valid: false,
      schema_errors: schemaCheck.errors,
      total: suite?.cases?.length ?? 0,
      offline_passed: 0,
      offline_failed: 1,
      pending_live_sw: 0,
      results: [],
    };
  }

  const pyExe = oraclePython || resolveDefaultOraclePython(REPO_ROOT);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-bench-50-'));
  const pyTmpDir = resolveOracleWritableTempDir(pyExe, 'dsh-bench-py-');
  let hostClient = null;
  const results = [];

  try {
    const exePath = buildTempHost(tmpDir);
    hostClient = new SwCoreHostClient({ exePath });
    await hostClient.start();

    const dispatcher = createPtcDispatcher({
      hostClient,
      oraclePython: pyExe,
      policyConfig: {
        mode: 'full',
        allowedRoots: [tmpDir, pyTmpDir],
        sessionCwd: tmpDir,
        autoApproveHighInAllowedRoots: true,
      },
      repoRoot: REPO_ROOT,
    });

    for (const c of suite.cases) {
      if (c.execution_mode === 'live_solidworks') {
        results.push({
          id: c.id,
          category: c.category,
          difficulty: c.difficulty,
          execution_mode: c.execution_mode,
          status: 'PENDING_LIVE_SW',
          elapsed_ms: 0,
          evidence: 'Requires live SolidWorks 2026 desktop lab session (never mock-passed).',
        });
        continue;
      }
      const res = await executeOfflineCase(c, { dispatcher, hostClient, oraclePython: pyExe, tmpDir: pyTmpDir });
      results.push({ difficulty: c.difficulty, ...res });
    }
  } finally {
    if (hostClient) {
      await hostClient.shutdown().catch(() => {});
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
    fs.rmSync(pyTmpDir, { recursive: true, force: true });
  }

  const offlineResults = results.filter((r) => r.execution_mode !== 'live_solidworks');
  const offlinePassed = offlineResults.filter((r) => r.status === 'PASS').length;
  const offlineFailed = offlineResults.filter((r) => r.status !== 'PASS').length;
  const pendingLive = results.filter((r) => r.status === 'PENDING_LIVE_SW').length;

  const byCategory = {};
  for (const r of results) {
    if (!byCategory[r.category]) {
      byCategory[r.category] = { total: 0, offline_replay: 0, offline_oracle: 0, live_solidworks: 0, offline_passed: 0, offline_failed: 0, pending_live_sw: 0 };
    }
    const b = byCategory[r.category];
    b.total += 1;
    b[r.execution_mode] += 1;
    if (r.status === 'PENDING_LIVE_SW') b.pending_live_sw += 1;
    else if (r.status === 'PASS') b.offline_passed += 1;
    else b.offline_failed += 1;
  }

  return {
    mode: 'offline-validate',
    schema_valid: true,
    schema_errors: [],
    total: results.length,
    offline_total: offlineResults.length,
    offline_passed: offlinePassed,
    offline_failed: offlineFailed,
    pending_live_sw: pendingLive,
    by_category: byCategory,
    results,
  };
}

export async function runLiveBench() {
  const suite = JSON.parse(fs.readFileSync(SUITE_PATH, 'utf8'));
  const cases = Array.isArray(suite?.cases) ? suite.cases : [];
  const totalCases = cases.length;
  const pendingLiveCount = cases.filter((c) => c?.execution_mode === 'live_solidworks').length;

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-bench-live-'));
  let hostClient = null;
  try {
    const exePath = buildTempHost(tmpDir);
    hostClient = new SwCoreHostClient({ exePath });
    await hostClient.start();
    const probe = await hostClient.probeInstances({ include_rot: false });
    const instances = Array.isArray(probe?.instances) ? probe.instances : [];
    if (instances.length === 0) {
      return {
        mode: 'live',
        status: 'PENDING_LIVE_SW',
        exitCode: 3,
        reason: `No running SolidWorks desktop instance detected via zero-COM Win32 probe. Run on a licensed SolidWorks lab machine to execute the ${pendingLiveCount} live_solidworks cases.`,
        total: totalCases,
        pending_live_sw: pendingLiveCount,
      };
    }
    return {
      mode: 'live',
      status: 'READY_FOR_LIVE_LAB',
      exitCode: 0,
      instances,
      total: totalCases,
      pending_live_sw: pendingLiveCount,
    };
  } finally {
    if (hostClient) {
      await hostClient.shutdown().catch(() => {});
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

async function main() {
  const { mode, jsonOnly } = parseArgs(process.argv.slice(2));
  if (mode === 'live') {
    const res = await runLiveBench();
    console.log(JSON.stringify(res, null, 2));
    process.exit(res.exitCode);
  }
  if (mode !== 'offline-validate') {
    console.error(JSON.stringify({ ok: false, code: 'INVALID_MODE', message: `Unsupported mode "${mode}".` }));
    process.exit(2);
  }

  const report = await runOfflineValidate();
  if (jsonOnly) {
    console.log(JSON.stringify(report, null, 2));
  } else {
    console.log(`dsh-solidworks 50-case bench (offline-validate)`);
    console.log(`Schema valid: ${report.schema_valid} | Total: ${report.total} | Offline PASS: ${report.offline_passed}/${report.offline_total} | Offline FAIL: ${report.offline_failed} | PENDING_LIVE_SW: ${report.pending_live_sw}`);
    for (const [cat, stats] of Object.entries(report.by_category || {})) {
      console.log(`  ${cat}: total=${stats.total} (replay=${stats.offline_replay}, oracle=${stats.offline_oracle}, live=${stats.live_solidworks}) -> offline_pass=${stats.offline_passed}, pending_live=${stats.pending_live_sw}`);
    }
  }
  process.exit(report.schema_valid && report.offline_failed === 0 ? 0 : 1);
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === __filename;
if (isMain) {
  main().catch((err) => {
    console.error(JSON.stringify({ ok: false, code: 'BENCH_ERROR', message: err.message }));
    process.exit(1);
  });
}

/**
 * PTC 15 正交原语表面、TS SDK 生成器、零削弱策略守卫、影子差分引擎与 50 题基准框架离线契约测试。
 *
 * 严禁 Mock 假绿：真实联动 .venv-dsh-sw oracle/cli.py 与编译产出的 SwCoreHost.exe。
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  PTC_15_MAP,
  PTC_15_NAMES,
  PTC_15_PRIMITIVES,
  PTC_RISK_LEVELS,
  createPtcDispatcher,
  evaluatePtcPolicy,
  renderPtcToolsSdkTs,
  resolveDefaultOraclePython,
  validateToolSurfaceConfig,
} from '../lib/ptc_surface.js';
import {
  DIFF_STATUS,
  diffBrepAndEdges,
  diffDocumentUnits,
  diffGeometryMetrics,
  summarizeShadowReport,
} from '../lib/shadow_diff.js';
import { SwCoreHostClient } from '../lib/sw_core_host_client.js';
import { runLiveBench, validateSuiteSchema } from '../bench/runner.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');

function makeUnitCubeMesh(size = 20) {
  const h = size / 2;
  return {
    vertices_mm: [
      [-h, -h, -h], [h, -h, -h], [h, h, -h], [-h, h, -h],
      [-h, -h, h], [h, -h, h], [h, h, h], [-h, h, h],
    ],
    triangles: [
      [0, 2, 1], [0, 3, 2],
      [4, 5, 6], [4, 6, 7],
      [0, 1, 5], [0, 5, 4],
      [2, 3, 7], [2, 7, 6],
      [0, 4, 7], [0, 7, 3],
      [1, 2, 6], [1, 6, 5],
    ],
  };
}

test('1. PTC 15 registry has exactly 15 unique orthogonal primitives and rejects dual mode', () => {
  assert.equal(PTC_15_PRIMITIVES.length, 15, 'PTC registry must have strictly 15 primitives');
  assert.equal(new Set(PTC_15_NAMES).size, 15, 'PTC primitive names must be unique');

  assert.deepEqual(validateToolSurfaceConfig({}), { toolSurface: 'legacy_89', valid: true, exclusive: true });
  assert.deepEqual(validateToolSurfaceConfig({ toolSurface: 'legacy_89' }), { toolSurface: 'legacy_89', valid: true, exclusive: true });
  assert.deepEqual(validateToolSurfaceConfig({ toolSurface: 'ptc_15' }), { toolSurface: 'ptc_15', valid: true, exclusive: true });

  assert.throws(
    () => validateToolSurfaceConfig({ toolSurface: 'dual' }),
    (err) => err.code === 'INVALID_TOOL_SURFACE' && /dual/i.test(err.message),
    'dual mode must be explicitly rejected with INVALID_TOOL_SURFACE',
  );
  assert.throws(
    () => validateToolSurfaceConfig({ toolSurface: 'experimental_all' }),
    (err) => err.code === 'INVALID_TOOL_SURFACE',
  );
});

test('2. renderPtcToolsSdkTs emits valid TypeScript declarations with all 15 methods and zero banned APIs', () => {
  const ts = renderPtcToolsSdkTs();
  assert.ok(ts.length > 3000, 'Generated TS SDK should be comprehensive');

  // 关键返回类型与客户端接口存在
  for (const symbol of [
    'export interface SwPtcClient',
    'export interface GeometryOracleResult',
    'export interface SomOverlayResult',
    'export interface PdfLayoutAuditResult',
    'export interface BrepEdgeQueryResult',
    'export type PtcErrorCode',
  ]) {
    assert.ok(ts.includes(symbol), `Generated TS SDK missing "${symbol}"`);
  }

  // 全部 15 原语方法签名齐全
  for (const name of PTC_15_NAMES) {
    assert.match(ts, new RegExp(`\\b${name}\\(input:\\s*Sw\\w+Input\\):\\s*Promise<PtcCallEnvelope<`), `Missing method ${name} in SwPtcClient`);
  }

  // 严禁出现已废除接口名
  for (const banned of ['renderToolsSdkPy', 'ctx.auxiliary', 'CloneSomRenderer']) {
    assert.ok(!ts.includes(banned), `Generated TS SDK must not reference banned identifier "${banned}"`);
  }

  // 基本括号平衡检查
  const opens = (ts.match(/\{/g) || []).length;
  const closes = (ts.match(/\}/g) || []).length;
  assert.equal(opens, closes, `Unbalanced braces in generated TS SDK (open=${opens}, close=${closes})`);
});

test('3. evaluatePtcPolicy enforces full adversarial matrix without weakening lib/policy.js', () => {
  const sandbox = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-ptc-pol-'));
  try {
    const fullAutoCfg = {
      mode: 'full',
      allowedRoots: [sandbox],
      sessionCwd: sandbox,
      autoApproveHighInAllowedRoots: true,
    };

    // 3a. 白名单外路径拦截
    const outRoot = evaluatePtcPolicy('sw_doc', { action: 'save', output_path: path.join(sandbox, '..', 'escape.SLDPRT') }, fullAutoCfg);
    assert.equal(outRoot.allowed, false);
    assert.equal(outRoot.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    // 3b. 自定义属性中的 ../kg/m3 穿越攻击必须拦截，合法物理单位 2700 kg/m3 必须放行
    const badUnitTraversal = evaluatePtcPolicy(
      'sw_modify',
      { action: 'set_custom_properties', properties: { Density: '../kg/m3' } },
      fullAutoCfg,
    );
    assert.equal(badUnitTraversal.allowed, false);
    assert.equal(badUnitTraversal.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    const goodPhysUnit = evaluatePtcPolicy(
      'sw_modify',
      { action: 'set_custom_properties', properties: { Density: '2700 kg/m3', Material: '6061-T6' } },
      fullAutoCfg,
    );
    assert.equal(goodPhysUnit.allowed, true);

    // 3c. 受保护文件名必须拦死
    for (const protectedName of ['cordis.patch.yml', '.env', '.env.local', 'dsh-mcp-config.json']) {
      const r = evaluatePtcPolicy('sw_doc', { action: 'save', output_path: path.join(sandbox, protectedName) }, fullAutoCfg);
      assert.equal(r.allowed, false, `${protectedName} must be refused`);
      assert.equal(r.code, 'PROTECTED_FILE_REFUSED');
    }

    // 3d. 无白名单 Fail-Closed
    const noRoots = evaluatePtcPolicy(
      'sw_doc',
      { action: 'save', output_path: path.join(sandbox, 'part.SLDPRT') },
      { mode: 'full', allowedRoots: [], sessionCwd: null },
    );
    assert.equal(noRoots.allowed, false);
    assert.equal(noRoots.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    // 3e. NEVER_AUTO 原语（sw_doc close / sw_export_recover recover）即使在 full+autoApprove 也必须拦下
    const rClose = evaluatePtcPolicy('sw_doc', { action: 'close' }, fullAutoCfg);
    assert.equal(rClose.allowed, false);
    assert.equal(rClose.code, 'CONFIRMATION_REQUIRED');
    assert.equal(rClose.risk, PTC_RISK_LEVELS.NEVER_AUTO);
    assert.equal(rClose.neverAuto, true);

    const rRecover = evaluatePtcPolicy('sw_export_recover', { action: 'recover' }, fullAutoCfg);
    assert.equal(rRecover.allowed, false);
    assert.equal(rRecover.code, 'CONFIRMATION_REQUIRED');
    assert.equal(rRecover.risk, PTC_RISK_LEVELS.NEVER_AUTO);
    assert.equal(rRecover.neverAuto, true);

    // 3f. 单位铁律：任何 *_m / *_rad 参数键必须被拒
    const rMeters = evaluatePtcPolicy('sw_feature', { op: 'extrude_boss', params: { depth_m: 0.03 } }, fullAutoCfg);
    assert.equal(rMeters.allowed, false);
    assert.equal(rMeters.code, 'UNIT_CONTRACT_VIOLATION');

    const rRad = evaluatePtcPolicy('sw_feature', { op: 'sheet_metal_edge_flange', params: { angle_rad: 1.57 } }, fullAutoCfg);
    assert.equal(rRad.allowed, false);
    assert.equal(rRad.code, 'UNIT_CONTRACT_VIOLATION');

    // 3g. 白名单内合法写/高危操作正常放行
    const okSave = evaluatePtcPolicy('sw_doc', { action: 'save', output_path: path.join(sandbox, 'ok_part.SLDPRT') }, fullAutoCfg);
    assert.equal(okSave.allowed, true);
    assert.equal(okSave.autoApproved, true);
  } finally {
    fs.rmSync(sandbox, { recursive: true, force: true });
  }
});

test('4. createPtcDispatcher calls real oracle/cli.py (mesh-check & pdf-audit) and real SwCoreHost.exe', async () => {
  const oraclePython = resolveDefaultOraclePython(REPO_ROOT);
  assert.ok(oraclePython, 'Isolated .venv-dsh-sw Python must be available for oracle dispatch');

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-ptc-disp-'));
  const pyDirProc = spawnSync(
    oraclePython,
    ['-B', '-c', 'import json, tempfile; print(json.dumps({"dir": tempfile.mkdtemp(prefix="dsh-ptc-py-")}))'],
    { cwd: REPO_ROOT, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8', windowsHide: true },
  );
  assert.equal(pyDirProc.status, 0, pyDirProc.stderr);
  const pyTmpDir = JSON.parse(pyDirProc.stdout.trim().split(/\r?\n/).pop()).dir;
  let hostClient = null;
  try {
    const exePath = path.join(tmpDir, 'SwCoreHost_PtcTest.exe');
    const buildProc = spawnSync(
      process.execPath,
      [path.join(REPO_ROOT, 'scripts', 'build-sw-core-host.mjs'), '--mode', 'idispatch', '--out', exePath],
      { cwd: REPO_ROOT, encoding: 'utf8', windowsHide: true, timeout: 60_000 },
    );
    assert.equal(buildProc.status, 0, `SwCoreHost build failed: ${buildProc.stderr || buildProc.stdout}`);

    hostClient = new SwCoreHostClient({ exePath });
    await hostClient.start();

    const dispatcher = createPtcDispatcher({
      hostClient,
      oraclePython,
      policyConfig: {
        mode: 'full',
        allowedRoots: [tmpDir, pyTmpDir],
        sessionCwd: tmpDir,
        autoApproveHighInAllowedRoots: true,
      },
      repoRoot: REPO_ROOT,
    });

    // 4a. 真实调用 oracle/cli.py mesh-check
    const meshRes = await dispatcher.dispatch('sw_mesh_oracle', {
      action: 'mesh_check',
      mesh: makeUnitCubeMesh(20),
      expected_spec: { require_watertight: true, min_volume_mm3: 7900, max_volume_mm3: 8100 },
    });
    assert.equal(meshRes.ok, true, meshRes.reason);
    assert.equal(meshRes.route, 'oracle');
    assert.equal(meshRes.result.status, 'pass');
    assert.ok(Math.abs(meshRes.result.metrics.volume_mm3 - 8000) < 1.0);

    // 4b. 真实生成 A3 矢量 PDF 并经 dispatcher 调用 oracle/cli.py pdf-audit
    const pdfPath = path.join(pyTmpDir, 'ptc_test_a3.pdf');
    const genProc = spawnSync(
      oraclePython,
      ['-B', '-c', 'import sys; from pathlib import Path; from tests.oracle_test import _create_mock_a3_drawing_pdf; _create_mock_a3_drawing_pdf(Path(sys.argv[1]))', pdfPath],
      { cwd: REPO_ROOT, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8', windowsHide: true },
    );
    assert.equal(genProc.status, 0, genProc.stderr);

    const pdfRes = await dispatcher.dispatch('sw_drawing', { action: 'audit_pdf', pdf_path: pdfPath });
    assert.equal(pdfRes.ok, true, pdfRes.reason);
    assert.equal(pdfRes.route, 'oracle');
    assert.equal(pdfRes.result.summary.dim_dim_overlap_count, 2);
    assert.equal(pdfRes.result.summary.dim_view_overlap_count, 1);
    assert.equal(pdfRes.result.summary.out_of_border_count, 1);

    // 4c. 真实调用编译产物 SwCoreHost.exe probe_instances (零 COM)
    const probeRes = await dispatcher.dispatch('sw_session', { action: 'probe', include_rot: false });
    assert.equal(probeRes.ok, true, probeRes.reason);
    assert.equal(probeRes.route, 'sw_core_host');
    assert.equal(probeRes.result.zero_com, true);

    // 4d. 真实调用 SwCoreHost.exe export_tessellation (binary_stl 越界路径被宿主 Fail-Closed 拦截)
    const stlErr = await hostClient.call('export_tessellation', {
      mode: 'binary_stl',
      output_path: path.join(os.tmpdir(), 'ptc_outside_blocked.stl'),
    }).then(
      () => null,
      (err) => err,
    );
    assert.ok(stlErr, 'SwCoreHost export_tessellation binary_stl without DSH_ALLOWED_ROOTS must fail closed');
    assert.equal(stlErr.errorCode, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    // 4e. 未注入 legacyExecutor 的实时建模原语返回 REQUIRES_LIVE_SOLIDWORKS（绝不假绿）
    const liveOnly = await dispatcher.dispatch('sw_sketch', { plane_or_face: 'Front Plane', entities: [{ type: 'rect' }] });
    assert.equal(liveOnly.ok, false);
    assert.equal(liveOnly.status, 'REQUIRES_LIVE_SOLIDWORKS');
    assert.equal(liveOnly.code, 'REQUIRES_LIVE_SOLIDWORKS');
  } finally {
    if (hostClient) {
      await hostClient.shutdown().catch(() => {});
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
    fs.rmSync(pyTmpDir, { recursive: true, force: true });
  }
});

test('5. lib/shadow_diff.js accurately distinguishes PASS, UPGRADED, and DRIFT across all 3 comparators', () => {
  // 5a. B-Rep PASS / UPGRADED / DRIFT
  const baseFace = { face_id: 0, surface_type: 'plane', normal: [0, 0, 1] };
  const legEdgeNull = { edge_id: 0, is_line: true, direction: [1, 0, 0], mid_point_mm: [10, 0, 0], convexity: null };
  const natEdgeConv = { edge_id: 0, is_line: true, direction: [1, 0, 0], mid_point_mm: [10.01, 0, 0], convexity: 'convex' };
  const natEdgeConc = { edge_id: 0, is_line: true, direction: [1, 0, 0], mid_point_mm: [10.01, 0, 0], convexity: 'concave' };

  const brepPass = diffBrepAndEdges({ faces: [baseFace], edges: [natEdgeConv] }, { faces: [baseFace], edges: [natEdgeConv] });
  assert.equal(brepPass.status, DIFF_STATUS.PASS);

  const brepUpgraded = diffBrepAndEdges({ faces: [baseFace], edges: [legEdgeNull] }, { faces: [baseFace], edges: [natEdgeConv] });
  assert.equal(brepUpgraded.status, DIFF_STATUS.UPGRADED);
  assert.equal(brepUpgraded.metrics.convexity_upgraded_count, 1);

  const brepDrift = diffBrepAndEdges({ faces: [baseFace], edges: [natEdgeConv] }, { faces: [baseFace], edges: [natEdgeConc] });
  assert.equal(brepDrift.status, DIFF_STATUS.DRIFT);
  assert.equal(brepDrift.metrics.convexity_drift_count, 1);

  // 5b. Geometry PASS / UPGRADED / DRIFT
  const geomPass = diffGeometryMetrics(
    { status: 'ok', volume_mm3: 100000, bbox_size_mm: [50, 50, 40] },
    { status: 'pass', metrics: { is_watertight: true, volume_mm3: 100200, bbox_mm: { size: [50.1, 50.0, 40.0] } }, violations: [] },
  );
  assert.equal(geomPass.status, DIFF_STATUS.PASS);

  const geomUpgraded = diffGeometryMetrics(
    { status: 'ok', volume_mm3: 58000, bbox_size_mm: [100, 80, 8] },
    { status: 'fail', metrics: { is_watertight: true, volume_mm3: 57944, bbox_mm: { size: [100, 80, 8] }, min_wall_thickness_mm: 0.43 }, violations: [{ code: 'THIN_WALL_VIOLATION' }] },
  );
  assert.equal(geomUpgraded.status, DIFF_STATUS.UPGRADED);

  const geomDrift = diffGeometryMetrics(
    { status: 'ok', volume_mm3: 100000, bbox_size_mm: [50, 50, 40] },
    { status: 'pass', metrics: { is_watertight: true, volume_mm3: 95000, bbox_mm: { size: [50, 50, 40] } }, violations: [] },
  );
  assert.equal(geomDrift.status, DIFF_STATUS.DRIFT);

  // 5c. Document units UPGRADED / DRIFT / PASS
  const unitUp = diffDocumentUnits(
    { status: 'ok', changes_applied: ['linear_unit -> in'], units_after: { linear_unit: 'mm' } },
    { ok: true, requested: { linear_unit: 'in' }, after: { linear_unit: 'in' }, mismatches: [] },
  );
  assert.equal(unitUp.status, DIFF_STATUS.UPGRADED);

  const unitDrift = diffDocumentUnits(
    { status: 'ok', changes_applied: ['linear_unit -> in'], units_after: { linear_unit: 'mm' } },
    { ok: false, requested: { linear_unit: 'in' }, after: { linear_unit: 'mm' }, mismatches: [{ field: 'linear_unit' }] },
  );
  assert.equal(unitDrift.status, DIFF_STATUS.DRIFT);

  const summary = summarizeShadowReport([
    { id: 'A', status: DIFF_STATUS.PASS },
    { id: 'B', status: DIFF_STATUS.UPGRADED },
  ]);
  assert.equal(summary.total, 2);
  assert.equal(summary.verdict, 'CLEAN');
  assert.ok(summary.markdown.includes('| A |'));
});

test('6. scripts/run-shadow-diff.mjs --mode=replay consumes all 4 sanitized R4 fixtures with zero DRIFT', () => {
  const proc = spawnSync(
    process.execPath,
    [path.join(REPO_ROOT, 'scripts', 'run-shadow-diff.mjs'), '--mode=replay', '--json'],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
      encoding: 'utf8',
      windowsHide: true,
      timeout: 120_000,
    },
  );
  assert.equal(proc.status, 0, `run-shadow-diff replay failed: ${proc.stderr || proc.stdout}`);
  const report = JSON.parse(proc.stdout);
  assert.equal(report.mode, 'replay');
  assert.equal(report.verdict, 'CLEAN');
  assert.equal(report.drift_count, 0);
  assert.equal(report.blocked_count, 0);
  assert.ok(report.total >= 6);
  assert.ok(report.upgraded_count >= 4, 'All 4 R4 defect upgrades must be detected');
});

test('7. bench/runner.mjs --mode=offline-validate validates 50 cases, passes all offline cases, and marks live cases PENDING_LIVE_SW', () => {
  const proc = spawnSync(
    process.execPath,
    [path.join(REPO_ROOT, 'bench', 'runner.mjs'), '--mode=offline-validate', '--json'],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
      encoding: 'utf8',
      windowsHide: true,
      timeout: 180_000,
    },
  );
  assert.equal(proc.status, 0, `bench/runner.mjs failed: ${proc.stderr || proc.stdout}`);
  const report = JSON.parse(proc.stdout);
  assert.equal(report.schema_valid, true, `Schema errors: ${JSON.stringify(report.schema_errors)}`);
  assert.equal(report.total, 50, 'Suite must contain strictly 50 cases');
  assert.equal(report.offline_failed, 0, `Offline failures: ${JSON.stringify(report.results.filter((r) => r.status === 'FAIL'))}`);
  assert.equal(report.offline_passed, report.offline_total);
  assert.ok(report.offline_total >= 15, 'Should execute all offline_replay + offline_oracle cases');
  assert.equal(report.pending_live_sw, 50 - report.offline_total);

  // 确认没有任何 live_solidworks 题被虚标为 PASS
  const fakePassLive = report.results.filter((r) => r.execution_mode === 'live_solidworks' && r.status !== 'PENDING_LIVE_SW');
  assert.deepEqual(fakePassLive, [], 'live_solidworks cases must strictly report PENDING_LIVE_SW');
});

test('8. B-5B-1 adversarial regressions: proto-key block, delete_owned gate, shadow_diff NaN/zero-normal DRIFT, dynamic pending_live_sw=34', async () => {
  // 8a. [P0] PTC_15_MAP 无原型对象 + 所有原型键拒绝（UNKNOWN_PTC_PRIMITIVE）
  assert.equal(Object.getPrototypeOf(PTC_15_MAP), null, 'PTC_15_MAP must have null prototype');
  const protoKeys = ['constructor', 'toString', 'valueOf', '__proto__', 'hasOwnProperty', 'isPrototypeOf', 'propertyIsEnumerable'];
  const sandbox = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-b5b1-pol-'));
  try {
    const fullAutoCfg = {
      mode: 'full',
      allowedRoots: [sandbox],
      sessionCwd: sandbox,
      autoApproveHighInAllowedRoots: true,
    };

    for (const k of protoKeys) {
      assert.equal(Object.hasOwn(PTC_15_MAP, k), false, `PTC_15_MAP must not own prototype key "${k}"`);
      const res = evaluatePtcPolicy(k, {}, fullAutoCfg);
      assert.equal(res.allowed, false, `Prototype key "${k}" must be denied`);
      assert.equal(res.code, 'UNKNOWN_PTC_PRIMITIVE', `Prototype key "${k}" must return UNKNOWN_PTC_PRIMITIVE`);
    }
    const nonStrRes = evaluatePtcPolicy(Object.create(null), {}, fullAutoCfg);
    assert.equal(nonStrRes.allowed, false);
    assert.equal(nonStrRes.code, 'UNKNOWN_PTC_PRIMITIVE');

    // validateSuiteSchema 也必须拒绝原型键
    const badSuite = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'bench', 'suite_50.json'), 'utf8'));
    badSuite.cases[0] = { ...badSuite.cases[0], ptc_primitives_used: ['constructor', '__proto__'] };
    const badSchema = validateSuiteSchema(badSuite);
    assert.equal(badSchema.valid, false);
    assert.ok(badSchema.errors.some((e) => e.includes('constructor')), 'Schema validation must reject "constructor"');
    assert.ok(badSchema.errors.some((e) => e.includes('__proto__')), 'Schema validation must reject "__proto__"');

    // 8b. [P1-1] sw_modify:delete_owned 在 autoApproveHighInAllowedRoots: true 下强制 CONFIRMATION_REQUIRED
    const delPathless = evaluatePtcPolicy(
      'sw_modify',
      { action: 'delete_owned', feature_name: 'Cut-Extrude1' },
      fullAutoCfg,
    );
    assert.equal(delPathless.allowed, false);
    assert.equal(delPathless.code, 'CONFIRMATION_REQUIRED');
    assert.equal(delPathless.risk, PTC_RISK_LEVELS.HIGH);

    const delWithPath = evaluatePtcPolicy(
      'sw_modify',
      { action: 'delete_owned', feature_name: 'Cut-Extrude1', output_path: path.join(sandbox, 'part.SLDPRT') },
      fullAutoCfg,
    );
    assert.equal(delWithPath.allowed, false);
    assert.equal(delWithPath.code, 'CONFIRMATION_REQUIRED');

    const delGranted = evaluatePtcPolicy(
      'sw_modify',
      { action: 'delete_owned', feature_name: 'Cut-Extrude1' },
      { ...fullAutoCfg, approvedGrant: true },
    );
    assert.equal(delGranted.allowed, true);
    assert.equal(delGranted.granted, true);
  } finally {
    fs.rmSync(sandbox, { recursive: true, force: true });
  }

  // 8c. [P1-2] shadow_diff 对 NaN / Infinity 与 ln && !nn 零法向强制判 DRIFT
  const validFace = { face_id: 0, surface_type: 'plane', normal: [0, 0, 1] };
  assert.equal(
    diffBrepAndEdges({ faces: [validFace], edges: [] }, { faces: [{ ...validFace, normal: [0, 0, 0] }], edges: [] }).status,
    DIFF_STATUS.DRIFT,
    'Valid legacy normal vs zero native normal must DRIFT',
  );
  assert.equal(
    diffBrepAndEdges({ faces: [validFace], edges: [] }, { faces: [{ ...validFace, normal: [Number.NaN, 0, 1] }], edges: [] }).status,
    DIFF_STATUS.DRIFT,
    'NaN native plane normal must DRIFT',
  );
  assert.equal(
    diffBrepAndEdges(
      { faces: [], edges: [{ edge_id: 0, is_line: true, direction: [1, 0, 0], mid_point_mm: [0, 0, 0] }] },
      { faces: [], edges: [{ edge_id: 0, is_line: true, direction: [0, 0, 0], mid_point_mm: [0, 0, 0] }] },
    ).status,
    DIFF_STATUS.DRIFT,
    'Valid legacy straight direction vs zero native direction must DRIFT',
  );
  assert.equal(
    diffBrepAndEdges(
      { faces: [], edges: [{ edge_id: 0, mid_point_mm: [Number.NaN, 0, 0] }] },
      { faces: [], edges: [{ edge_id: 0, mid_point_mm: [0, 0, 0] }] },
    ).status,
    DIFF_STATUS.DRIFT,
    'NaN edge midpoint must DRIFT',
  );
  assert.equal(
    diffBrepAndEdges(
      { faces: [], edges: [{ edge_id: 0, mid_point_mm: [0, 0, 0] }] },
      { faces: [], edges: [{ edge_id: 0, mid_point_mm: [Number.POSITIVE_INFINITY, 0, 0] }] },
    ).status,
    DIFF_STATUS.DRIFT,
    'Infinity edge midpoint must DRIFT',
  );
  assert.equal(
    diffBrepAndEdges(
      { faces: [], edges: [{ edge_id: 0, is_circle: true, diameter_mm: 10 }] },
      { faces: [], edges: [{ edge_id: 0, is_circle: true, diameter_mm: Number.NaN }] },
    ).status,
    DIFF_STATUS.DRIFT,
    'NaN circle diameter must DRIFT',
  );
  assert.equal(
    diffGeometryMetrics(
      { status: 'ok', volume_mm3: Number.NaN, bbox_size_mm: [10, 10, 10] },
      { status: 'pass', metrics: { is_watertight: true, volume_mm3: 1000, bbox_mm: { size: [10, 10, 10] } }, violations: [] },
    ).status,
    DIFF_STATUS.DRIFT,
    'NaN legacy volume must DRIFT',
  );
  assert.equal(
    diffGeometryMetrics(
      { status: 'ok', volume_mm3: 1000, bbox_size_mm: [10, 10, 10] },
      { status: 'pass', metrics: { is_watertight: true, volume_mm3: Number.POSITIVE_INFINITY, bbox_mm: { size: [10, 10, 10] } }, violations: [] },
    ).status,
    DIFF_STATUS.DRIFT,
    'Infinity oracle volume must DRIFT',
  );
  assert.equal(
    diffGeometryMetrics(
      { status: 'ok', volume_mm3: 1000, bbox_size_mm: [10, Number.NaN, 10] },
      { status: 'pass', metrics: { is_watertight: true, volume_mm3: 1000, bbox_mm: { size: [10, 10, 10] } }, violations: [] },
    ).status,
    DIFF_STATUS.DRIFT,
    'NaN legacy bbox component must DRIFT',
  );
  assert.equal(
    diffGeometryMetrics(
      { status: 'ok', volume_mm3: 1000, bbox_size_mm: [10, 10, 10] },
      { status: 'pass', metrics: { is_watertight: true, volume_mm3: 1000, bbox_mm: { size: [10, Number.POSITIVE_INFINITY, 10] } }, violations: [] },
    ).status,
    DIFF_STATUS.DRIFT,
    'Infinity oracle bbox component must DRIFT',
  );

  // 8d. [P2-5] runLiveBench() 动态统计 suite_50.json 中 live_solidworks 实际题数 === 34
  const liveRes = await runLiveBench();
  assert.equal(liveRes.total, 50);
  assert.equal(liveRes.pending_live_sw, 34, 'runLiveBench must dynamically count 34 live_solidworks cases');
  assert.match(String(liveRes.reason || ''), /\b34\b/);
  assert.doesNotMatch(String(liveRes.reason || ''), /\b35\b/);
});

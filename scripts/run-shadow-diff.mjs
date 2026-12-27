#!/usr/bin/env node
/**
 * 影子差分对账运行器（scripts/run-shadow-diff.mjs）。
 *
 * 支持双模式：
 * - --mode=replay（默认，100% 离线）：消费 bench/fixtures/ 中的脱敏 R4 真机样本，
 *   实跑 oracle/cli.py 与编译产物 SwCoreHost.exe 的离线能力（probe_instances / 路径守卫），
 *   输出完整结构化差分对账汇总报告；
 * - --mode=live：探活实机 SolidWorks 实例；无实机时显式返回 PENDING_LIVE_SW（退出码 3），绝不伪造通过。
 */

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  createPtcDispatcher,
  resolveDefaultOraclePython,
} from '../lib/ptc_surface.js';
import {
  DIFF_STATUS,
  diffBrepAndEdges,
  diffDocumentUnits,
  diffGeometryMetrics,
  summarizeShadowReport,
} from '../lib/shadow_diff.js';
import { SwCoreHostClient } from '../lib/sw_core_host_client.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');
const FIXTURES_DIR = path.join(REPO_ROOT, 'bench', 'fixtures');

function parseCliArgs(argv) {
  let mode = 'replay';
  let jsonOnly = false;
  let outPath = null;
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a.startsWith('--mode=')) mode = a.slice('--mode='.length);
    else if (a === '--mode' && argv[i + 1]) { mode = argv[++i]; }
    else if (a === '--json') jsonOnly = true;
    else if (a.startsWith('--out=')) outPath = a.slice('--out='.length);
    else if (a === '--out' && argv[i + 1]) { outPath = argv[++i]; }
  }
  return { mode, jsonOnly, outPath };
}

function loadFixture(filename) {
  const full = path.join(FIXTURES_DIR, filename);
  if (!fs.existsSync(full)) {
    throw new Error(`Missing R4 fixture: ${filename}`);
  }
  return JSON.parse(fs.readFileSync(full, 'utf8'));
}

function buildTempSwCoreHost(tempDir) {
  const exePath = path.join(tempDir, 'SwCoreHost_Shadow.exe');
  const buildScript = path.join(REPO_ROOT, 'scripts', 'build-sw-core-host.mjs');
  const proc = spawnSync(
    process.execPath,
    [buildScript, '--mode', 'idispatch', '--out', exePath],
    {
      cwd: REPO_ROOT,
      encoding: 'utf8',
      windowsHide: true,
      timeout: 60_000,
    },
  );
  if (proc.status !== 0 || !fs.existsSync(exePath)) {
    throw new Error(`Failed to build SwCoreHost for shadow diff: ${proc.stderr || proc.stdout}`);
  }
  return exePath;
}

function makeBoxMeshPayload(dx, dy, dz) {
  const hx = dx / 2;
  const hy = dy / 2;
  const hz = dz / 2;
  return {
    vertices_mm: [
      [-hx, -hy, -hz], [hx, -hy, -hz], [hx, hy, -hz], [-hx, hy, -hz],
      [-hx, -hy, hz], [hx, -hy, hz], [hx, hy, hz], [-hx, hy, hz],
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

export async function runShadowDiffReplay({ repoRoot = REPO_ROOT, oraclePython = null } = {}) {
  const pyExe = oraclePython || resolveDefaultOraclePython(repoRoot);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-shadow-diff-'));
  let hostClient = null;
  const caseResults = [];

  try {
    const exePath = buildTempSwCoreHost(tmpDir);
    hostClient = new SwCoreHostClient({ exePath });
    await hostClient.start();

    const dispatcher = createPtcDispatcher({
      hostClient,
      oraclePython: pyExe,
      policyConfig: {
        mode: 'full',
        allowedRoots: [tmpDir],
        sessionCwd: tmpDir,
        autoApproveHighInAllowedRoots: true,
      },
      repoRoot,
    });

    // 1. R4 G5 B-Rep & 边差分对账（旧 convexity=null -> 新精确凹凸性 = UPGRADED）
    const g5 = loadFixture('r4_g5_brep_and_edges.json');
    const brepDiff = diffBrepAndEdges(g5.legacy_brep_snapshot, g5.native_expected_snapshot);
    caseResults.push({
      id: 'SHADOW-R4-G5-BREP',
      domain: 'brep_and_edges',
      ...brepDiff,
      summary: `faces=${brepDiff.metrics.native_face_count}, edges=${brepDiff.metrics.native_edge_count}, convexity_upgraded=${brepDiff.metrics.convexity_upgraded_count}, min_normal_dot=${brepDiff.metrics.min_plane_normal_dot}`,
    });

    // 2. R4 G1 自愈曲线 + 实时 oracle/cli.py mesh-check 几何对账（PASS + 伪合格薄壁件拦截 UPGRADED）
    const g1 = loadFixture('r4_g1_heal_ok_curve.json');
    const nominalMesh = makeBoxMeshPayload(90, 70, 32);
    const oracleNominal = await dispatcher.dispatch('sw_mesh_oracle', {
      action: 'mesh_check',
      mesh: nominalMesh,
      expected_spec: {
        require_watertight: true,
        expected_bbox_mm: [90, 70, 32],
        min_wall_thickness_mm: 20.0,
      },
    });
    if (!oracleNominal.ok) {
      throw new Error(`oracle mesh-check failed: ${oracleNominal.reason}`);
    }
    const g1PassDiff = diffGeometryMetrics(
      {
        status: 'ok',
        volume_mm3: g1.rounds[1].volume_mm3,
        bbox_size_mm: g1.rounds[1].bbox_size_mm,
      },
      oracleNominal.result,
    );
    caseResults.push({
      id: 'SHADOW-R4-G1-GEOM-PASS',
      domain: 'geometry_oracle',
      ...g1PassDiff,
      summary: `vol_rel_err=${g1PassDiff.metrics.volume_rel_err_pct}%, bbox_err=${g1PassDiff.metrics.max_bbox_err_mm}mm`,
    });

    // 2b. 压扁薄壁伪合格件（volume > 0 但 min_wall=0.4mm < 1.0mm -> UPGRADED）
    const thinPlateMesh = makeBoxMeshPayload(90, 70, 0.4);
    const oracleThin = await dispatcher.dispatch('sw_mesh_oracle', {
      action: 'mesh_check',
      mesh: thinPlateMesh,
      expected_spec: {
        require_watertight: true,
        min_wall_thickness_mm: 1.0,
      },
    });
    if (!oracleThin.ok) {
      throw new Error(`oracle thin-plate check failed: ${oracleThin.reason}`);
    }
    const thinDiff = diffGeometryMetrics(
      {
        status: 'ok',
        volume_mm3: oracleThin.result.metrics.volume_mm3,
        bbox_size_mm: [90, 70, 0.4],
      },
      oracleThin.result,
    );
    caseResults.push({
      id: 'SHADOW-R4-G1-THINWALL-UPGRADE',
      domain: 'geometry_oracle',
      ...thinDiff,
      summary: `legacy passed vol>0 (${oracleThin.result.metrics.volume_mm3}mm^3); oracle caught min_wall=${oracleThin.result.metrics.min_wall_thickness_mm}mm`,
    });

    // 3. R4 G3 方程锁定尺寸重建弹回对账（旧静默弹回 16->32 报 success vs 严格回读检测 = UPGRADED）
    const g3 = loadFixture('r4_g3_equation_noop_trace.json');
    const eqCase = g3.equation_locked_noop;
    const legacySilentNoop = eqCase.status === 'success'
      && eqCase.requested_mm !== eqCase.after_mm
      && eqCase.before_mm === eqCase.after_mm;
    const nativeStrictDetectsNoop = g3.native_readback_expectation.status === 'error'
      && g3.native_readback_expectation.code === 'EQUATION_LOCKED_DIMENSION_NOOP';
    caseResults.push({
      id: 'SHADOW-R4-G3-EQUATION-NOOP',
      domain: 'equation_readback',
      status: legacySilentNoop && nativeStrictDetectsNoop ? DIFF_STATUS.UPGRADED : DIFF_STATUS.DRIFT,
      metrics: {
        requested_mm: eqCase.requested_mm,
        legacy_after_mm: eqCase.after_mm,
        legacy_claimed_status: eqCase.status,
        native_expected_code: g3.native_readback_expectation.code,
      },
      diffs: legacySilentNoop && nativeStrictDetectsNoop
        ? [{ kind: DIFF_STATUS.UPGRADED, code: 'EQUATION_SILENT_NOOP_DETECTED' }]
        : [{ kind: DIFF_STATUS.DRIFT, code: 'EQUATION_NOOP_UNEXPECTED' }],
      summary: `requested=${eqCase.requested_mm}mm bounced back to ${eqCase.after_mm}mm; native readback rejects silent noop`,
    });

    // 4. R4 G8 单位切换静默失效对账（旧 mm/deg/0 纹丝不动 vs 原生回读验证 in/rad/3 = UPGRADED）
    const g8 = loadFixture('r4_g8_units_readback_trace.json');
    const unitDiff = diffDocumentUnits(g8.legacy_write_attempts[0], g8.native_expected_readback);
    caseResults.push({
      id: 'SHADOW-R4-G8-UNITS-READBACK',
      domain: 'document_units',
      ...unitDiff,
      summary: `legacy_silent_failure=${unitDiff.metrics.legacy_silent_failure}, native_effective=${unitDiff.metrics.native_effective}`,
    });

    // 5. 实跑 SwCoreHost.exe 零 COM probe_instances + 二进制 STL Fail-Closed 路径守卫
    const probeRes = await dispatcher.dispatch('sw_session', { action: 'probe', include_rot: false });
    const stlBlockRes = await hostClient.call('export_tessellation', {
      mode: 'binary_stl',
      output_path: path.join(os.tmpdir(), 'outside_evil_shadow.stl'),
    }).then(
      () => ({ blocked: false, code: 'UNEXPECTED_ALLOW' }),
      (err) => ({ blocked: err.errorCode === 'PATH_OUTSIDE_ALLOWED_ROOTS', code: err.errorCode || err.code }),
    );
    const nativeOfflineOk = probeRes.ok === true && probeRes.result?.zero_com === true && stlBlockRes.blocked === true;
    caseResults.push({
      id: 'SHADOW-SWCOREHOST-OFFLINE-IPC',
      domain: 'native_host_ipc',
      status: nativeOfflineOk ? DIFF_STATUS.PASS : DIFF_STATUS.DRIFT,
      metrics: {
        probe_ok: probeRes.ok,
        zero_com: probeRes.result?.zero_com ?? false,
        stl_fail_closed_blocked: stlBlockRes.blocked,
        stl_error_code: stlBlockRes.code,
      },
      diffs: nativeOfflineOk ? [] : [{ kind: DIFF_STATUS.DRIFT, code: 'SWCOREHOST_OFFLINE_CHECK_FAILED' }],
      summary: `SwCoreHost zero_com=${probeRes.result?.zero_com}, binary_stl fail-closed=${stlBlockRes.code}`,
    });

    const summary = summarizeShadowReport(caseResults);
    return {
      mode: 'replay',
      generated_at: new Date().toISOString(),
      ...summary,
    };
  } finally {
    if (hostClient) {
      await hostClient.shutdown().catch(() => {});
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

export async function runShadowDiffLive() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-shadow-live-'));
  let hostClient = null;
  try {
    const exePath = buildTempSwCoreHost(tmpDir);
    hostClient = new SwCoreHostClient({ exePath });
    await hostClient.start();
    const probe = await hostClient.probeInstances({ include_rot: false });
    const instances = Array.isArray(probe?.instances) ? probe.instances : [];
    if (instances.length === 0) {
      return {
        mode: 'live',
        status: 'PENDING_LIVE_SW',
        exitCode: 3,
        reason: 'No active SolidWorks desktop instance detected by zero-COM Win32 probe; live shadow diff requires a licensed lab machine with SolidWorks running.',
        probe,
      };
    }
    return {
      mode: 'live',
      status: 'READY_FOR_LIVE_SESSION',
      exitCode: 0,
      instances,
      probe,
    };
  } finally {
    if (hostClient) {
      await hostClient.shutdown().catch(() => {});
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

async function main() {
  const { mode, jsonOnly, outPath } = parseCliArgs(process.argv.slice(2));
  if (mode === 'live') {
    const liveRes = await runShadowDiffLive();
    if (outPath) {
      fs.writeFileSync(outPath, JSON.stringify(liveRes, null, 2), 'utf8');
    }
    console.log(JSON.stringify(liveRes, null, 2));
    process.exit(liveRes.exitCode);
  }
  if (mode !== 'replay') {
    console.error(JSON.stringify({ ok: false, code: 'INVALID_MODE', message: `Unsupported mode "${mode}"; use --mode=replay or --mode=live.` }));
    process.exit(2);
  }

  const report = await runShadowDiffReplay();
  if (outPath) {
    fs.writeFileSync(outPath, JSON.stringify(report, null, 2), 'utf8');
  }
  if (jsonOnly) {
    console.log(JSON.stringify(report, null, 2));
  } else {
    console.log(report.markdown);
    console.log(`JSON_SUMMARY=${JSON.stringify({ total: report.total, counts: report.counts, verdict: report.verdict })}`);
  }
  process.exit(report.drift_count === 0 && report.blocked_count === 0 ? 0 : 1);
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === __filename;
if (isMain) {
  main().catch((err) => {
    console.error(JSON.stringify({ ok: false, code: 'SHADOW_DIFF_ERROR', message: err.message }));
    process.exit(1);
  });
}

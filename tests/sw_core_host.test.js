// Offline contract test suite for native/SwCoreHost (.NET 4.8 NoPIA + IDispatch),
// scripts/build-sw-core-host.mjs, and lib/sw_core_host_client.js.
// Zero SolidWorks launches; leaves zero temp directories or lingering processes.

import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import net from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { performance } from 'node:perf_hooks';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import { SwCoreHostClient, SwCoreHostRpcError } from '../lib/sw_core_host_client.js';
import { discoverSolidWorksPiaDir } from '../scripts/build-sw-core-host.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, '..');
const BUILD_SCRIPT = join(ROOT, 'scripts', 'build-sw-core-host.mjs');

const workDirs = [];
function makeTempDir(prefix) {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  workDirs.push(dir);
  return dir;
}

function runBuildCli(mode, outPath) {
  const proc = spawnSync(
    process.execPath,
    [BUILD_SCRIPT, `--mode=${mode}`, `--out=${outPath}`, '--json'],
    {
      cwd: ROOT,
      encoding: 'utf8',
      windowsHide: true,
      timeout: 60_000,
    },
  );
  assert.equal(
    proc.status,
    0,
    `build-sw-core-host.mjs --mode=${mode} failed (exit=${proc.status}):\n${proc.stdout}\n${proc.stderr}`,
  );
  return JSON.parse(proc.stdout);
}

function isProcessAlive(pid) {
  if (!pid || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err.code === 'EPERM';
  }
}

function countSwCoreHostProcesses(expectedExeNames) {
  if (process.platform !== 'win32') return 0;
  const filterExpr = expectedExeNames
    .map((name) => `$_.ProcessName -eq '${name.replace(/\.exe$/i, '')}'`)
    .join(' -or ');
  const proc = spawnSync(
    'powershell.exe',
    [
      '-NoProfile',
      '-NonInteractive',
      '-Command',
      `@(Get-Process -ErrorAction SilentlyContinue | Where-Object { ${filterExpr} }).Count`,
    ],
    { encoding: 'utf8', windowsHide: true, timeout: 10_000 },
  );
  if (proc.status !== 0) return 0;
  const n = Number(proc.stdout.trim());
  return Number.isFinite(n) ? n : 0;
}

function percentile(sorted, p) {
  if (sorted.length === 0) return 0;
  const idx = p * (sorted.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  if (lo === hi) return sorted[lo];
  const frac = idx - lo;
  return sorted[lo] * (1 - frac) + sorted[hi] * frac;
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

// Shared built artifact paths across tests, cleaned up in the final teardown test
const state = {
  piaFound: false,
  nopiaBuild: null,
  idispatchBuild: null,
  primaryExePath: null,
  isolatedNopiaExe: null,
  isolatedIdispatchExe: null,
};

test('1. Dual-mode compilation (NoPIA + pure IDispatch) with zero external PIA references', () => {
  const piaInfo = discoverSolidWorksPiaDir();
  state.piaFound = Boolean(piaInfo.piaDir);

  const buildDir = makeTempDir('dsh_swcore_build_');

  // Always compile pure IDispatch mode (works on every Windows machine without SolidWorks)
  const idispatchOut = join(buildDir, 'SwCoreHost_idispatch.exe');
  const idispatchRes = runBuildCli('idispatch', idispatchOut);
  assert.equal(idispatchRes.ok, true);
  assert.equal(idispatchRes.effectiveMode, 'idispatch');
  assert.ok(idispatchRes.bytes > 0 && idispatchRes.bytes < 256 * 1024, `IDispatch binary too large: ${idispatchRes.bytes}B`);
  assert.equal(idispatchRes.externalSwInteropRefs, 0, 'IDispatch build must have 0 external SolidWorks.Interop refs');
  assert.equal(idispatchRes.warningsAndOutput, '', `Expected 0 warnings in IDispatch build, got: ${idispatchRes.warningsAndOutput}`);
  state.idispatchBuild = idispatchRes;

  // Compile NoPIA (/link:) mode whenever PIA is present on this machine
  if (state.piaFound) {
    const nopiaOut = join(buildDir, 'SwCoreHost_nopia.exe');
    const nopiaRes = runBuildCli('nopia', nopiaOut);
    assert.equal(nopiaRes.ok, true);
    assert.equal(nopiaRes.effectiveMode, 'nopia');
    assert.ok(nopiaRes.bytes > 0 && nopiaRes.bytes < 256 * 1024, `NoPIA binary too large: ${nopiaRes.bytes}B`);
    assert.equal(nopiaRes.externalSwInteropRefs, 0, 'NoPIA build must have 0 external SolidWorks.Interop refs');
    assert.equal(nopiaRes.warningsAndOutput, '', `Expected 0 warnings in NoPIA build, got: ${nopiaRes.warningsAndOutput}`);
    state.nopiaBuild = nopiaRes;
    state.primaryExePath = nopiaOut;
  } else {
    state.primaryExePath = idispatchOut;
  }

  console.log(
    `[build-metrics] idispatch=${idispatchRes.bytes}B (${idispatchRes.compileMs}ms, extRefs=${idispatchRes.externalSwInteropRefs})` +
    (state.nopiaBuild
      ? ` | nopia=${state.nopiaBuild.bytes}B (${state.nopiaBuild.compileMs}ms, extRefs=${state.nopiaBuild.externalSwInteropRefs}, piaSource=${state.nopiaBuild.piaSource})`
      : ' | nopia=not_present_on_host'),
  );
});

test('2. Isolated zero-PIA directory --self-check passes for built binaries', () => {
  const verifyIsolated = (srcExe, expectedMode, expectedEmbedded) => {
    const isoDir = makeTempDir(`dsh_swcore_iso_${expectedMode}_`);
    const isoExe = join(isoDir, 'SwCoreHost.exe');
    copyFileSync(srcExe, isoExe);

    const proc = spawnSync(isoExe, ['--self-check'], {
      cwd: isoDir,
      encoding: 'utf8',
      windowsHide: true,
      timeout: 20_000,
    });
    assert.equal(proc.status, 0, `${expectedMode} --self-check failed (exit=${proc.status}): ${proc.stdout}\n${proc.stderr}`);
    const report = JSON.parse(proc.stdout.trim());

    assert.equal(report.status, 'ok');
    assert.equal(report.host_mode, expectedMode);
    assert.equal(report.is_64bit, true);
    assert.equal(report.external_sw_interop_refs, 0);
    assert.equal(report.nopia_embedded, expectedEmbedded);
    assert.equal(report.sta_thread, true);
    assert.equal(report.message_filter_registered, true);
    assert.equal(report.message_filter_hr, 0);
    assert.equal(report.message_filter_self_test.passed, true);
    assert.equal(report.modal_guard_self_test.passed, true);
    assert.equal(report.stl_path_guard_self_test.passed, true);
    assert.equal(report.tessellation_loop_self_test.passed, true);
    assert.equal(report.loopback_ping_ok, true);
    assert.equal(report.acl.inheritance_disabled, true);
    assert.ok(report.acl.denied_sids.includes('S-1-5-2'), 'ACL must deny NetworkSid (S-1-5-2)');
    assert.ok(!report.acl.denied_sids.includes('S-1-1-0'), 'ACL must NEVER deny Everyone (S-1-1-0)');
    return isoExe;
  };

  state.isolatedIdispatchExe = verifyIsolated(state.idispatchBuild.outPath, 'idispatch', false);
  if (state.nopiaBuild) {
    state.isolatedNopiaExe = verifyIsolated(state.nopiaBuild.outPath, 'nopia', true);
    state.primaryExePath = state.isolatedNopiaExe;
  } else {
    state.primaryExePath = state.isolatedIdispatchExe;
  }
});

test('3. Persistent ACL named pipe: 100x ping latency (p50 < 2.0 ms), health & offline probe_instances', async () => {
  const client = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_core_bench_${process.pid}_${randomBytes(4).toString('hex')}`,
  });

  try {
    const ready = await client.start();
    assert.equal(ready.status, 'ready');
    assert.equal(ready.message_filter_registered, true);
    assert.equal(ready.acl.inheritance_disabled, true);

    // Warm up serializer + JIT (5 calls)
    for (let w = 0; w < 5; w++) {
      const warm = await client.ping();
      assert.equal(warm.pong, true);
    }

    // Benchmark 100 consecutive persistent-pipe pings
    const samplesMs = [];
    for (let i = 0; i < 100; i++) {
      const t0 = performance.now();
      const res = await client.ping();
      const dt = performance.now() - t0;
      assert.equal(res.ok, true);
      assert.equal(res.pong, true);
      assert.equal(res.pid, ready.pid);
      samplesMs.push(dt);
    }

    const sorted = [...samplesMs].sort((a, b) => a - b);
    const p50 = percentile(sorted, 0.50);
    const p95 = percentile(sorted, 0.95);
    const min = sorted[0];
    const max = sorted[sorted.length - 1];

    console.log(
      `[pipe-bench-100x-ping] min=${min.toFixed(4)}ms p50=${p50.toFixed(4)}ms p95=${p95.toFixed(4)}ms max=${max.toFixed(4)}ms`,
    );
    assert.ok(p50 < 2.0, `Expected 100x persistent ping p50 < 2.0 ms, got ${p50.toFixed(4)} ms`);

    // Verify health RPC
    const health = await client.health();
    assert.equal(health.ok, true);
    assert.equal(health.status, 'ok');
    assert.equal(health.sta_apartment, true);
    assert.equal(health.message_filter_registered, true);
    assert.ok(health.requests_served >= 106, `Expected >= 106 requests served, got ${health.requests_served}`);

    // Verify offline zero-COM probe_instances (no SolidWorks running)
    const probe = await client.probeInstances();
    assert.equal(probe.zero_com, true);
    assert.ok(Array.isArray(probe.instances), 'probe_instances.instances must be an array');
    assert.equal(probe.instances.length, 0, 'Offline test environment must have 0 SolidWorks instances');
    assert.equal(probe.instance_count, 0);
    assert.ok(probe.total_desktop_windows_scanned > 0, 'Expected real Win32 desktop windows to be scanned');
  } finally {
    await client.shutdown();
  }
});

test('4. Persistent pipe error recovery: malformed JSON, unknown method & invalid params keep connection alive', async () => {
  const client = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_core_err_${process.pid}_${randomBytes(4).toString('hex')}`,
  });

  try {
    await client.start();

    // 4a. Malformed JSON line
    const malformedEnv = await client.sendRawLine('{this is not valid json');
    assert.equal(malformedEnv.jsonrpc, '2.0');
    assert.ok(malformedEnv.error, 'Malformed JSON must return JSON-RPC error envelope');
    assert.equal(malformedEnv.error.code, -32700);
    assert.equal(malformedEnv.error.data.error_code, 'PARSE_ERROR');

    // Connection must stay alive
    const pingAfterMalformed = await client.ping();
    assert.equal(pingAfterMalformed.pong, true);

    // 4b. Unknown method name
    await assert.rejects(
      () => client.call('totally_unknown_method_abc', {}),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32601);
        assert.equal(err.errorCode, 'METHOD_NOT_FOUND');
        return true;
      },
    );

    // 4c. Invalid parameters on document_units & export_tessellation
    await assert.rejects(
      () => client.documentUnits({ linear_unit: 'parsec' }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32602);
        assert.equal(err.errorCode, 'INVALID_PARAMS');
        return true;
      },
    );

    await assert.rejects(
      () => client.exportTessellation({ mode: 'unsupported_mesh_mode' }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32602);
        assert.equal(err.errorCode, 'INVALID_PARAMS');
        return true;
      },
    );

    // 4d. Calling bind_instance offline returns SW_NOT_RUNNING cleanly without breaking pipe
    await assert.rejects(
      () => client.bindInstance({}),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32011);
        assert.equal(err.errorCode, 'SW_NOT_RUNNING');
        return true;
      },
    );

    // Persistent pipe must still serve pings cleanly after all 4 error scenarios
    const pingAfterAllErrors = await client.ping();
    assert.equal(pingAfterAllErrors.ok, true);
    assert.equal(pingAfterAllErrors.pong, true);
    assert.equal(client.isConnected, true);
  } finally {
    await client.shutdown();
  }
});

test('5. Parent-process death anti-orphan watchdog exits SwCoreHost within <= 3s', async () => {
  const orphanPipe = `dsh_sw_core_orphan_${process.pid}_${randomBytes(4).toString('hex')}`;
  const helperCode = [
    "const { spawn } = require('node:child_process');",
    'const exe = process.argv[1];',
    'const pipe = process.argv[2];',
    "const child = spawn(exe, ['--pipe', pipe, '--parent-pid', String(process.pid)], { stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true, detached: true });",
    "let buf = '';",
    "child.stderr.on('data', (c) => process.stderr.write(c));",
    "child.on('error', (e) => { process.stderr.write('CHILD_ERR:' + e.message + '\\n'); process.exit(3); });",
    "child.on('exit', (code, sig) => { process.stderr.write('CHILD_EXIT:' + code + ':' + sig + '\\n'); });",
    "child.stdout.on('data', (chunk) => {",
    "  buf += chunk.toString('utf8');",
    "  let idx = buf.indexOf('\\n');",
    '  while (idx >= 0) {',
    "    const line = buf.slice(0, idx).replace(/\\r$/, '');",
    '    buf = buf.slice(idx + 1);',
    "    if (line.startsWith('READY ')) {",
    '      console.log(JSON.stringify({ parentPid: process.pid, hostPid: child.pid }));',
    '    }',
    "    idx = buf.indexOf('\\n');",
    '  }',
    '});',
    'setInterval(() => {}, 10000);',
  ].join('\n');

  const middleParent = spawn(process.execPath, ['-e', helperCode, state.primaryExePath, orphanPipe], {
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });

  let hostPid = 0;
  try {
    const started = await new Promise((resolveStart, rejectStart) => {
      let out = '';
      let err = '';
      const timer = setTimeout(() => {
        rejectStart(new Error(`Timed out waiting for intermediate parent to launch SwCoreHost. stderr=${err}`));
      }, 10_000);

      middleParent.stderr.on('data', (c) => { err += c.toString('utf8'); });
      middleParent.stdout.on('data', (c) => {
        out += c.toString('utf8');
        const nl = out.indexOf('\n');
        if (nl >= 0) {
          clearTimeout(timer);
          try {
            resolveStart(JSON.parse(out.slice(0, nl).trim()));
          } catch (parseErr) {
            rejectStart(parseErr);
          }
        }
      });
      middleParent.once('exit', (code) => {
        clearTimeout(timer);
        rejectStart(new Error(`Intermediate parent exited prematurely (code=${code}). stderr=${err}`));
      });
    });

    hostPid = started.hostPid;
    assert.ok(hostPid > 0, 'Expected valid SwCoreHost PID');
    assert.equal(isProcessAlive(hostPid), true, 'SwCoreHost must be alive before killing parent');

    // Kill the intermediate parent abruptly (simulating parent crash)
    const killTime = performance.now();
    middleParent.kill('SIGKILL');

    // Poll until SwCoreHost exits automatically via --parent-pid watchdog
    const deadline = killTime + 3000;
    let exitLatencyMs = -1;
    while (performance.now() < deadline) {
      if (!isProcessAlive(hostPid)) {
        exitLatencyMs = performance.now() - killTime;
        break;
      }
      await sleep(50);
    }

    assert.ok(exitLatencyMs >= 0, `SwCoreHost (PID ${hostPid}) failed to auto-exit within 3000ms after parent death`);
    console.log(`[anti-orphan-watchdog] hostPid=${hostPid} exited in ${exitLatencyMs.toFixed(1)}ms after parent kill`);
  } finally {
    try { middleParent.kill('SIGKILL'); } catch {}
    if (hostPid > 0 && isProcessAlive(hostPid)) {
      spawnSync('taskkill', ['/PID', String(hostPid), '/T', '/F'], { windowsHide: true, timeout: 3000 });
    }
  }
});

test('6. Adversarial [P0-3]: late response from timed-out request #1 must not corrupt request #2', async () => {
  const mockPipeName = `dsh_sw_mock_p03_${process.pid}_${randomBytes(4).toString('hex')}`;
  const mockPipePath = `\\\\.\\pipe\\${mockPipeName}`;
  let firstReqId = null;

  const server = net.createServer((sock) => {
    let buf = '';
    sock.setEncoding('utf8');
    sock.on('data', (chunk) => {
      buf += chunk;
      let nl = buf.indexOf('\n');
      while (nl >= 0) {
        const line = buf.slice(0, nl).replace(/\r$/, '');
        buf = buf.slice(nl + 1);
        if (line.length > 0) {
          const req = JSON.parse(line);
          if (req.method === 'slow_op') {
            firstReqId = req.id;
            // Hold response #1 until after request #2 arrives
          } else if (req.method === 'fast_op') {
            assert.notEqual(firstReqId, null, 'Expected request #1 to arrive before request #2');
            // Deliberately emit stale response #1 BEFORE valid response #2
            sock.write(`${JSON.stringify({ jsonrpc: '2.0', id: firstReqId, result: { stale: true } })}\n`);
            setTimeout(() => {
              sock.write(`${JSON.stringify({ jsonrpc: '2.0', id: req.id, result: { ok: true, from: 'req2' } })}\n`);
            }, 15);
          }
        }
        nl = buf.indexOf('\n');
      }
    });
  });

  await new Promise((resolveListen, rejectListen) => {
    server.once('error', rejectListen);
    server.listen(mockPipePath, resolveListen);
  });

  const client = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: mockPipeName,
  });

  try {
    await client._connectPipe();

    await assert.rejects(
      () => client.call('slow_op', {}, { timeoutMs: 120 }),
      /timed out/i,
    );

    const res2 = await client.call('fast_op', {}, { timeoutMs: 2000 });
    assert.deepEqual(res2, { ok: true, from: 'req2' });
    assert.equal(client.isConnected, true);
  } finally {
    if (client.socket) {
      try { client.socket.destroy(); } catch {}
      client.socket = null;
    }
    await new Promise((r) => server.close(() => r()));
  }
});

test('7. Adversarial: > 2.5 MB large JSON payload round-trip between client and SwCoreHost', async () => {
  const client = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_core_large_${process.pid}_${randomBytes(4).toString('hex')}`,
  });

  try {
    await client.start();

    // Send a > 2.65 MB method name so both request AND SwCoreHost JSON-RPC error response exceed 2.5 MB
    const largeMethod = `${'X'.repeat(2_650_000)}_END_MARKER_265MB`;
    await assert.rejects(
      () => client.call(largeMethod, {}, { timeoutMs: 15_000 }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError, `Expected SwCoreHostRpcError, got ${err}`);
        assert.equal(err.code, -32601);
        assert.equal(err.errorCode, 'METHOD_NOT_FOUND');
        assert.ok(err.message.length > 2_650_000, `Expected > 2.65MB echoed response, got ${err.message.length}`);
        assert.ok(err.message.endsWith('_END_MARKER_265MB'), 'Large response payload was truncated');
        return true;
      },
    );

    // Pipe remains healthy after > 2.5 MB round-trip
    const pingRes = await client.ping();
    assert.equal(pingRes.ok, true);
    assert.equal(pingRes.pong, true);
  } finally {
    await client.shutdown();
  }
});

test('8. Adversarial: UTF-8 multi-byte characters split mid-character across socket chunks', async () => {
  const mockPipeName = `dsh_sw_mock_utf8_${process.pid}_${randomBytes(4).toString('hex')}`;
  const mockPipePath = `\\\\.\\pipe\\${mockPipeName}`;
  const expectedText = '中文折弯测试_钣金特征_基准面_🚀';

  const server = net.createServer((sock) => {
    let buf = '';
    sock.setEncoding('utf8');
    sock.on('data', (chunk) => {
      buf += chunk;
      const nl = buf.indexOf('\n');
      if (nl >= 0) {
        const line = buf.slice(0, nl).replace(/\r$/, '');
        buf = buf.slice(nl + 1);
        const req = JSON.parse(line);
        const rawBytes = Buffer.from(
          `${JSON.stringify({ jsonrpc: '2.0', id: req.id, result: { text: expectedText } })}\n`,
          'utf8',
        );

        // Locate the first 3-byte Chinese character ('中' = E4 B8 AD) and split inside it
        const targetOffset = rawBytes.indexOf(Buffer.from('中', 'utf8'));
        assert.ok(targetOffset > 0, 'Expected UTF-8 bytes for Chinese character');
        const emojiOffset = rawBytes.indexOf(Buffer.from('🚀', 'utf8'));
        assert.ok(emojiOffset > targetOffset, 'Expected UTF-8 bytes for 4-byte emoji');

        const c1 = rawBytes.subarray(0, targetOffset + 1);           // splits '中' after 1st byte
        const c2 = rawBytes.subarray(targetOffset + 1, targetOffset + 2); // 2nd byte of '中'
        const c3 = rawBytes.subarray(targetOffset + 2, emojiOffset + 2);  // splits '🚀' in middle
        const c4 = rawBytes.subarray(emojiOffset + 2);

        sock.write(c1);
        setTimeout(() => sock.write(c2), 10);
        setTimeout(() => sock.write(c3), 20);
        setTimeout(() => sock.write(c4), 30);
      }
    });
  });

  await new Promise((resolveListen, rejectListen) => {
    server.once('error', rejectListen);
    server.listen(mockPipePath, resolveListen);
  });

  const client = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: mockPipeName,
  });

  try {
    await client._connectPipe();
    const res = await client.call('utf8_chunk_test', {}, { timeoutMs: 3000 });
    assert.equal(res.text, expectedText);
  } finally {
    if (client.socket) {
      try { client.socket.destroy(); } catch {}
      client.socket = null;
    }
    await new Promise((r) => server.close(() => r()));
  }
});

test('9. Adversarial [P1-6]: start() failure immediately cleans up spawned child process (zero orphan)', async () => {
  // 9a. Connect-pipe failure after READY
  let spawnedPidA = 0;
  const clientA = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_fail_conn_${process.pid}_${randomBytes(4).toString('hex')}`,
    readyTimeoutMs: 2000,
  });
  Object.defineProperty(clientA, 'pipePath', {
    get() {
      if (clientA.child && clientA.child.pid) spawnedPidA = clientA.child.pid;
      return `\\\\.\\pipe\\dsh_sw_nonexistent_pipe_${process.pid}_${randomBytes(4).toString('hex')}`;
    },
  });

  await assert.rejects(
    () => clientA.start(),
    /Failed to connect to named pipe/i,
  );
  assert.ok(spawnedPidA > 0, 'Expected real SwCoreHost child to have spawned before pipe failure');
  assert.equal(clientA.child, null, 'client.child must be cleared after start() failure');
  await sleep(100);
  assert.equal(isProcessAlive(spawnedPidA), false, `Orphan child PID ${spawnedPidA} survived _connectPipe failure`);

  // 9b. Invalid READY JSON failure during _waitForReady
  let spawnedPidB = 0;
  const clientB = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_fail_ready_${process.pid}_${randomBytes(4).toString('hex')}`,
    readyTimeoutMs: 2000,
  });
  const origWaitForReady = clientB._waitForReady.bind(clientB);
  clientB._waitForReady = (child) => {
    spawnedPidB = child.pid;
    const p = origWaitForReady(child);
    // Inject malformed READY line into stdout stream before real READY arrives
    setImmediate(() => {
      child.stdout.emit('data', 'READY {invalid_json_payload\n');
    });
    return p;
  };

  await assert.rejects(
    () => clientB.start(),
    /Invalid READY JSON/i,
  );
  assert.ok(spawnedPidB > 0, 'Expected real SwCoreHost child to have spawned before READY parse failure');
  assert.equal(clientB.child, null, 'client.child must be cleared after invalid READY failure');
  await sleep(100);
  assert.equal(isProcessAlive(spawnedPidB), false, `Orphan child PID ${spawnedPidB} survived invalid READY failure`);
});

test('10. Adversarial [P0-5]: ExportBinaryStl fail-closed path guard blocks before COM without creating directories', async () => {
  const stlBaseDir = makeTempDir('dsh_swcore_stl_guard_');
  const allowedRoot = join(stlBaseDir, 'allowed_root');
  const evilPrefixDir = join(stlBaseDir, 'allowed_root_evil');
  mkdirSync(allowedRoot, { recursive: true });

  // 10a. Unset DSH_ALLOWED_ROOTS -> Fail-Closed before COM, zero directory creation
  const envWithoutRoots = { ...process.env };
  delete envWithoutRoots.DSH_ALLOWED_ROOTS;

  const clientFailClosed = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_stl_fc_${process.pid}_${randomBytes(4).toString('hex')}`,
    env: envWithoutRoots,
  });

  try {
    await clientFailClosed.start();
    const deniedDir = join(stlBaseDir, 'unconfigured_dir');
    await assert.rejects(
      () => clientFailClosed.exportTessellation({
        mode: 'binary_stl',
        output_path: join(deniedDir, 'part.stl'),
      }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32602);
        assert.equal(err.errorCode, 'PATH_OUTSIDE_ALLOWED_ROOTS');
        return true;
      },
    );
    assert.equal(existsSync(deniedDir), false, 'Denied fail-closed export must NOT create target directory');
  } finally {
    await clientFailClosed.shutdown();
  }

  // 10b. Configured DSH_ALLOWED_ROOTS -> reject non-.stl, prefix bypass & caller widening; allow valid .stl to reach COM
  const envWithRoots = {
    ...process.env,
    DSH_ALLOWED_ROOTS: JSON.stringify([allowedRoot]),
  };

  const clientWithRoots = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_stl_roots_${process.pid}_${randomBytes(4).toString('hex')}`,
    env: envWithRoots,
  });

  try {
    await clientWithRoots.start();

    // Non-.stl extension inside allowed root -> INVALID_PARAMS before COM
    const badExtDir = join(allowedRoot, 'bad_ext_sub');
    await assert.rejects(
      () => clientWithRoots.exportTessellation({
        mode: 'binary_stl',
        output_path: join(badExtDir, 'part.txt'),
      }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32602);
        assert.equal(err.errorCode, 'INVALID_PARAMS');
        return true;
      },
    );
    assert.equal(existsSync(badExtDir), false, 'Non-.stl path must NOT create target directory');

    // Sibling prefix bypass (allowed_root_evil vs allowed_root) -> PATH_OUTSIDE_ALLOWED_ROOTS before COM
    await assert.rejects(
      () => clientWithRoots.exportTessellation({
        mode: 'binary_stl',
        output_path: join(evilPrefixDir, 'a.stl'),
      }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32602);
        assert.equal(err.errorCode, 'PATH_OUTSIDE_ALLOWED_ROOTS');
        return true;
      },
    );
    assert.equal(existsSync(evilPrefixDir), false, 'Prefix-bypass path must NOT create evil directory');

    // Caller trying to widen DSH_ALLOWED_ROOTS via params.allowed_roots -> still blocked by env hard boundary
    await assert.rejects(
      () => clientWithRoots.exportTessellation({
        mode: 'binary_stl',
        output_path: join(evilPrefixDir, 'b.stl'),
        allowed_roots: [evilPrefixDir],
      }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32602);
        assert.equal(err.errorCode, 'PATH_OUTSIDE_ALLOWED_ROOTS');
        return true;
      },
    );
    assert.equal(existsSync(evilPrefixDir), false, 'Caller-widened bypass path must NOT create evil directory');

    // Valid .stl inside allowed root passes path guard and reaches COM binding (SW_NOT_RUNNING offline)
    const validSubDir = join(allowedRoot, 'valid_sub');
    await assert.rejects(
      () => clientWithRoots.exportTessellation({
        mode: 'binary_stl',
        output_path: join(validSubDir, 'ok.stl'),
      }),
      (err) => {
        assert.ok(err instanceof SwCoreHostRpcError);
        assert.equal(err.code, -32011);
        assert.equal(err.errorCode, 'SW_NOT_RUNNING');
        return true;
      },
    );
    assert.equal(existsSync(validSubDir), false, 'Directory must not be created when COM bind fails');
  } finally {
    await clientWithRoots.shutdown();
  }
});

test('11. Graceful shutdown() and complete temp directory / process cleanup', async () => {
  const client = new SwCoreHostClient({
    exePath: state.primaryExePath,
    pipeName: `dsh_sw_core_clean_${process.pid}_${randomBytes(4).toString('hex')}`,
  });

  await client.start();
  const hostPid = client.pid;
  assert.ok(hostPid > 0 && isProcessAlive(hostPid), 'SwCoreHost should be running before shutdown()');

  await client.shutdown();
  assert.equal(client.isConnected, false);
  assert.equal(isProcessAlive(hostPid), false, 'SwCoreHost process must have exited after shutdown()');

  // Remove all temporary build/isolation directories created during this test suite
  for (const dir of workDirs) {
    rmSync(dir, { recursive: true, force: true });
    assert.equal(existsSync(dir), false, `Temporary directory was not removed: ${dir}`);
  }

  // Confirm zero lingering SwCoreHost processes
  const remaining = countSwCoreHostProcesses(['SwCoreHost', 'SwCoreHost_nopia', 'SwCoreHost_idispatch']);
  assert.equal(remaining, 0, `Expected 0 lingering SwCoreHost processes, found ${remaining}`);
});

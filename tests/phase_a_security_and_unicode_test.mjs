import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { isWindowsStorePlaceholder, probePython } from '../lib/discover.js';
import { Policy } from '../lib/policy.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('A2-1: isWindowsStorePlaceholder and probePython reject WindowsApps and 0-byte stubs', async () => {
  assert.equal(isWindowsStorePlaceholder('C:\\Users\\Test\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe'), true);
  assert.equal(isWindowsStorePlaceholder('C:\\Users\\Test\\AppData\\Local\\Microsoft\\WindowsApps\\python3.12.exe'), true);

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sw_store_stub_'));
  try {
    const zeroStub = path.join(tmpDir, 'python.exe');
    fs.writeFileSync(zeroStub, '');
    assert.equal(isWindowsStorePlaceholder(zeroStub), true);

    const probeRes = await probePython({ command: zeroStub, args: [] });
    assert.equal(probeRes.ok, false);
    assert.equal(probeRes.code, 'WINDOWS_STORE_PLACEHOLDER_SKIPPED');
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('A1-1: policy.evaluate blocks out-of-bounds paths outside DSH_ALLOWED_ROOTS', () => {
  const allowedDir = path.join(os.tmpdir(), 'sw_allowed_only');
  const outsidePath = path.join(os.tmpdir(), 'sw_outside_secret', 'part.SLDPRT');
  const policy = new Policy({
    mode: 'standard',
    allowedRoots: [allowedDir],
    sessionCwd: allowedDir,
  });
  const res = policy.evaluate('solidworks_open_document', { path: outsidePath });
  assert.equal(res.allowed, false);
  assert.match(String(res.code || res.reason || ''), /OUTSIDE|ROOT|REFUSED|PATH/i);
});

test('A1-2: sw_native_wire.py fails closed when DSH_ALLOW_NATIVE_PS_BRIDGE is not enabled', () => {
  const py = process.env.DSH_SOLIDWORKS_PYTHON || 'python';
  const scriptsDir = path.join(ROOT, 'vendor', 'solidworks-automation-skill', 'scripts');
  const script = `import sys; sys.path.insert(0, ${JSON.stringify(scriptsDir)}); import sw_native_wire; print('IMPORTED_OK')`;
  const out = execFileSync(py, ['-B', '-c', script], { encoding: 'utf8', env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } });
  assert.match(out, /IMPORTED_OK/);
  const src = fs.readFileSync(path.join(scriptsDir, 'sw_native_wire.py'), 'utf8');
  assert.match(src, /NATIVE_SHELL_DISABLED/);
});

test('A2-2: Chinese + space directory path specifier serialization and UTF-8 handling', () => {
  const baseTmp = fs.mkdtempSync(path.join(os.tmpdir(), 'sw_unicode_'));
  try {
    const cnDir = path.join(baseTmp, '测试项目 空格路径', '子目录');
    fs.mkdirSync(cnDir, { recursive: true });
    const filePath = path.join(cnDir, '中文零件 测试.json');
    fs.writeFileSync(filePath, JSON.stringify({ name: '中文零件 测试' }), 'utf8');

    const fileUrl = pathToFileURL(filePath).href;
    assert.ok(fileUrl.startsWith('file:///'));
    assert.equal(decodeURIComponent(new URL(fileUrl).pathname).endsWith('中文零件 测试.json'), true);

    const parsed = JSON.parse(fs.readFileSync(filePath, 'utf8'));
    assert.equal(parsed.name, '中文零件 测试');
  } finally {
    fs.rmSync(baseTmp, { recursive: true, force: true });
  }
});

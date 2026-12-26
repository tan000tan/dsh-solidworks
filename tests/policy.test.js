import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

import {
  Policy,
  classify,
  canonicalArgs,
  READ,
  WRITE,
  HIGH,
  RISK_TABLE,
  isPathLike,
  isSymbolicDimExpr,
  normalizePathArgs,
  isPathInside,
  realpathWithAncestorWalk,
  AUTO_APPROVE_NEVER_TOOLS,
  AUTO_APPROVE_PATHLESS_ALLOWED_TOOLS,
} from '../lib/policy.js';
import { CORE_EAGER_TOOLS, DEFAULTS } from '../lib/index.js';

test('every shipped tool has an explicit risk tier', () => {
  const names = Object.keys(RISK_TABLE);
  assert.ok(names.length >= 60, `expected the full 66-tool table, got ${names.length}`);
  for (const name of names) assert.ok([READ, WRITE, HIGH].includes(RISK_TABLE[name]), name);
});

test('unknown tools are never classified as read (default to HIGH)', () => {
  assert.equal(classify('solidworks_delete_everything'), HIGH);
  assert.equal(classify('solidworks_add_widget'), WRITE);
  // Unknown tools without keywords default to HIGH, never READ
  assert.equal(classify('solidworks_something_new'), HIGH);
  assert.equal(classify('arbitrary_unknown_function'), HIGH);
  // Unknown casing variant without recognized verbs defaults to HIGH
  assert.equal(classify('SolidWorks_Custom_Inspection'), HIGH);
  // Casing variant with write verb is classified as WRITE, never READ
  assert.notEqual(classify('SolidWorks_Sketch_And_Extrude'), READ);
  // Fake stub_ prefix attempts never default to READ
  assert.equal(classify('stub_delete_database'), HIGH);
  assert.equal(classify('stub_arbitrary_name'), HIGH);
  assert.equal(classify('stub_fake_reader'), HIGH);
  assert.equal(classify('solidworks_mass_properties_v2'), HIGH);
});

test('unknown tools are refused by evaluate unless explicitly allowed', () => {
  const policy = new Policy({ mode: 'full' });
  const result = policy.evaluate('unrecognized_tool_xyz', {});
  assert.equal(result.allowed, false);
  assert.equal(result.code, 'TOOL_UNKNOWN');

  // Fake stub_ prefix tool is also rejected as TOOL_UNKNOWN
  const stubFake = policy.evaluate('stub_fake_tool', {});
  assert.equal(stubFake.allowed, false);
  assert.equal(stubFake.code, 'TOOL_UNKNOWN');

  // And registerable() rejects it across all modes
  assert.equal(policy.registerable('stub_fake_tool'), false);
  const readPolicy = new Policy({ mode: 'read-only' });
  assert.equal(readPolicy.registerable('stub_fake_tool'), false);
});

test('explicit customTiers allow explicit test binding without ambient prefix privileges', () => {
  const policy = new Policy({
    mode: 'standard',
    customTiers: { explicit_test_tool: WRITE, unknown_read_attempt: READ },
  });
  assert.equal(policy.registerable('explicit_test_tool'), true);
  assert.equal(policy.evaluate('explicit_test_tool', {}).allowed, true);

  // Unknown tools mapped to READ via customTiers or unlisted stub tools remain rejected (BUG-0006)
  assert.equal(policy.registerable('unknown_read_attempt'), false);
  assert.equal(policy.registerable('stub_unlisted'), false);
});

test('solidworks_health_check start_solidworks=true side-effect is gated by policy mode', () => {
  const readPolicy = new Policy({ mode: 'read-only' });
  // Default (start_solidworks false or omitted) is purely read-only inspection
  assert.equal(readPolicy.evaluate('solidworks_health_check', {}).allowed, true);
  assert.equal(readPolicy.evaluate('solidworks_health_check', { start_solidworks: false }).allowed, true);

  // start_solidworks=true spawns a heavy process, blocked in read-only mode
  const blockedFlat = readPolicy.evaluate('solidworks_health_check', { start_solidworks: true });
  assert.equal(blockedFlat.allowed, false);
  assert.equal(blockedFlat.code, 'POLICY_MODE');
  assert.ok(blockedFlat.reason.includes('start_solidworks=true'));

  // Nested in FastMCP params object is also caught
  const blockedNested = readPolicy.evaluate('solidworks_health_check', { params: { start_solidworks: true } });
  assert.equal(blockedNested.allowed, false);
  assert.equal(blockedNested.code, 'POLICY_MODE');

  // Allowed in standard and full modes
  const stdPolicy = new Policy({ mode: 'standard' });
  assert.equal(stdPolicy.evaluate('solidworks_health_check', { start_solidworks: true }).allowed, true);
});

test('read-only mode publishes reads and withholds writes and high-risk tools', () => {
  const policy = new Policy({ mode: 'read-only' });
  assert.equal(policy.registerable('solidworks_mass_properties'), true);
  assert.equal(policy.registerable('solidworks_sketch_and_extrude'), false);
  assert.equal(policy.registerable('solidworks_save_document'), false);
  assert.equal(policy.registerable('unknown_tool'), false);

  const denied = policy.evaluate('solidworks_sketch_and_extrude', {});
  assert.equal(denied.allowed, false);
  assert.equal(denied.code, 'POLICY_MODE');
});

test('standard mode allows edits but withholds persistence', () => {
  const policy = new Policy({ mode: 'standard' });
  assert.equal(policy.evaluate('solidworks_sketch_and_extrude', {}).allowed, true);

  // High-risk tools are not published in standard mode at all, so a stray call is
  // refused by mode before any grant is consulted.
  assert.equal(policy.registerable('solidworks_save_document'), false);
  const save = policy.evaluate('solidworks_save_document', { path: 'C:\\work\\a.sldprt' });
  assert.equal(save.allowed, false);
  assert.equal(save.code, 'POLICY_MODE');
});

test('full mode still needs a grant for high-risk calls', () => {
  const policy = new Policy({ mode: 'full', allowedRoots: ['C:\\work'] });
  assert.equal(policy.registerable('solidworks_save_document'), true);
  assert.equal(policy.evaluate('solidworks_save_document', { path: 'C:\\work\\a.sldprt' }).code, 'CONFIRMATION_REQUIRED');
});

test('an explicitly allowed high-risk tool escapes the mode ceiling but not the grant', () => {
  const policy = new Policy({ mode: 'read-only', allow: ['solidworks_save_document'], allowedRoots: ['C:\\work'] });
  assert.equal(policy.registerable('solidworks_save_document'), true);
  assert.equal(policy.evaluate('solidworks_save_document', { path: 'C:\\work\\a.sldprt' }).code, 'CONFIRMATION_REQUIRED');
  policy.grant('solidworks_save_document', { path: 'C:\\work\\a.sldprt' });
  assert.equal(policy.evaluate('solidworks_save_document', { path: 'C:\\work\\a.sldprt' }).allowed, true);
});

test('high-risk calls need a single-use grant bound to the exact arguments', () => {
  let now = 1_000;
  const policy = new Policy({ mode: 'full', grantTtlMs: 500, allowedRoots: ['C:\\work'], now: () => now });

  policy.grant('solidworks_save_document', { path: 'C:\\work\\a.sldprt' });
  assert.equal(policy.evaluate('solidworks_save_document', { path: 'C:\\work\\a.sldprt' }).allowed, true);
  // Consumed: the second identical call needs a fresh grant.
  assert.equal(policy.evaluate('solidworks_save_document', { path: 'C:\\work\\a.sldprt' }).code, 'CONFIRMATION_REQUIRED');

  policy.grant('solidworks_save_document', { path: 'C:\\work\\a.sldprt' });
  assert.equal(policy.evaluate('solidworks_save_document', { path: 'C:\\work\\b.sldprt' }).code, 'CONFIRMATION_REQUIRED');

  now += 10_000;
  policy.grant('solidworks_save_document', { path: 'C:\\work\\a.sldprt' });
  now += 600;
  assert.equal(policy.evaluate('solidworks_save_document', { path: 'C:\\work\\a.sldprt' }).code, 'CONFIRMATION_REQUIRED');
});

test('deny list always wins over mode and allow list', () => {
  const policy = new Policy({ mode: 'full', allow: ['solidworks_export_active'], deny: ['solidworks_export_active'], allowedRoots: ['C:\\work'] });
  assert.equal(policy.registerable('solidworks_export_active'), false);
  assert.equal(policy.evaluate('solidworks_export_active', {}).code, 'TOOL_DENIED');
});

test('write calls outside the allowed roots are refused', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  assert.equal(policy.evaluate('solidworks_open_document', { path: 'C:\\work\\part.sldprt' }).allowed, true);
  assert.equal(policy.evaluate('solidworks_open_document', { path: 'C:\\windows\\system32\\x.sldprt' }).code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  // READ tools with paths outside allowed roots are now strictly gated (Fail-Closed)
  assert.equal(policy.evaluate('solidworks_inspect_native_geometry', { expected_document_path: 'D:\\elsewhere\\part.sldprt' }).code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  assert.equal(policy.evaluate('solidworks_inspect_native_geometry', { expected_document_path: 'C:\\work\\part.sldprt' }).allowed, true);
});

test('path traversal attempts using .. are caught and blocked', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  // Traversal trying to escape C:\work to C:\windows
  const escape = policy.evaluate('solidworks_open_document', { path: 'C:\\work\\..\\windows\\system32\\calc.exe' });
  assert.equal(escape.allowed, false);
  assert.equal(escape.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

  // Prefix collision test: C:\workspace must not match C:\work
  const prefixCollision = policy.evaluate('solidworks_open_document', { path: 'C:\\workspace\\model.sldprt' });
  assert.equal(prefixCollision.allowed, false);
  assert.equal(prefixCollision.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('relative paths are resolved against session cwd or allowed roots', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  // Valid relative path inside C:\work
  assert.equal(policy.evaluate('solidworks_open_document', { path: 'part.sldprt' }).allowed, true);
  assert.equal(policy.evaluate('solidworks_open_document', { path: '.\\sub\\part.sldprt' }).allowed, true);

  // Relative traversal escaping C:\work
  const escape = policy.evaluate('solidworks_open_document', { path: '..\\other\\part.sldprt' });
  assert.equal(escape.allowed, false);
  assert.equal(escape.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('session cwd is the default write root when none is configured', () => {
  const policy = new Policy({ mode: 'standard' });
  assert.equal(policy.evaluate('solidworks_open_document', { path: 'C:\\session\\x.sldprt' }, { sessionCwd: 'C:\\session' }).allowed, true);
  assert.equal(policy.evaluate('solidworks_open_document', { path: 'C:\\other\\x.sldprt' }, { sessionCwd: 'C:\\session' }).code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('physical realpath with ancestor walk resolves uncreated targets correctly', () => {
  const resolved = realpathWithAncestorWalk('C:\\Users\\tester\\sub_uncreated_dir\\target.sldprt');
  assert.ok(resolved.toLowerCase().includes('sub_uncreated_dir'));
  assert.ok(resolved.toLowerCase().endsWith('target.sldprt'));

  // Cross drive isolation check
  assert.equal(isPathInside('D:\\other\\file.sldprt', 'C:\\work'), false);
});

test('DOS reserved device names and loopback UNC are refused (fail-closed)', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  assert.equal(policy.evaluate('solidworks_open_document', { path: 'C:\\work\\CON.sldprt' }).code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  assert.equal(policy.evaluate('solidworks_open_document', { path: 'C:\\work\\NUL' }).code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  assert.equal(policy.evaluate('solidworks_open_document', { path: '\\\\127.0.0.1\\c$\\work\\file.sldprt' }).code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('canonical args are order independent', () => {
  assert.equal(canonicalArgs({ b: 2, a: 1 }), canonicalArgs({ a: 1, b: 2 }));
  assert.notEqual(canonicalArgs({ a: 1 }), canonicalArgs({ a: '1' }));
});

test('Windows Junction pointing outside allowedRoots is blocked by physical realpath', () => {
  const tmpBase = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-fs-'));
  const sandbox = path.join(tmpBase, 'sandbox');
  const secretOutside = path.join(tmpBase, 'secret_outside');
  fs.mkdirSync(sandbox);
  fs.mkdirSync(secretOutside);

  const junctionPath = path.join(sandbox, 'junction_to_secret');
  try {
    fs.symlinkSync(secretOutside, junctionPath, 'junction');

    const targetInsideJunction = path.join(junctionPath, 'leak.sldprt');
    const isContained = isPathInside(targetInsideJunction, sandbox);
    assert.equal(isContained, false, 'Junction escaping sandbox must be detected as outside');

    const policy = new Policy({ mode: 'standard', allowedRoots: [sandbox] });
    const decision = policy.evaluate('solidworks_open_document', { path: targetInsideJunction });
    assert.equal(decision.allowed, false);
    assert.equal(decision.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  } finally {
    try { fs.unlinkSync(junctionPath); } catch {}
    try { fs.rmdirSync(sandbox); } catch {}
    try { fs.rmdirSync(secretOutside); } catch {}
    try { fs.rmdirSync(tmpBase); } catch {}
  }
});

test('Windows Junction pointing inside allowedRoots allows uncreated files', () => {
  const tmpBase = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-fs-'));
  const sandbox = path.join(tmpBase, 'sandbox');
  const realSub = path.join(sandbox, 'real_sub');
  fs.mkdirSync(sandbox);
  fs.mkdirSync(realSub);

  const junctionPath = path.join(sandbox, 'internal_junction');
  try {
    fs.symlinkSync(realSub, junctionPath, 'junction');

    const uncreatedTarget = path.join(junctionPath, 'new_model.sldprt');
    const isContained = isPathInside(uncreatedTarget, sandbox);
    assert.equal(isContained, true, 'Internal junction target must be recognized as inside sandbox');

    const policy = new Policy({ mode: 'standard', allowedRoots: [sandbox] });
    // RT-SEC-01 / BUG-020: without output_path, solidworks_create_basic_part stays WRITE; with output_path it persists to disk
    assert.equal(policy.evaluate('solidworks_create_basic_part', { shape: 'box' }).allowed, true);
    const stdPersist = policy.evaluate('solidworks_create_basic_part', { output_path: uncreatedTarget });
    assert.equal(stdPersist.allowed, false);
    assert.equal(stdPersist.code, 'POLICY_MODE');

    const fullPolicy = new Policy({ mode: 'full', allowedRoots: [sandbox] });
    const fullDecision = fullPolicy.evaluate('solidworks_create_basic_part', { output_path: uncreatedTarget });
    assert.equal(fullDecision.allowed, false);
    assert.equal(fullDecision.code, 'CONFIRMATION_REQUIRED', 'Internal junction target must pass root containment and ask for HIGH approval, not PATH_OUTSIDE_ALLOWED_ROOTS');
  } finally {
    try { fs.unlinkSync(junctionPath); } catch {}
    try { fs.rmdirSync(realSub); } catch {}
    try { fs.rmdirSync(sandbox); } catch {}
    try { fs.rmdirSync(tmpBase); } catch {}
  }
});

test('Multi-layer parameter extraction catches nested objects and arrays of paths', () => {
  const fullPolicy = new Policy({ mode: 'full', allowedRoots: ['C:\\work'] });
  // One file outside allowed roots in array
  const batchEscaping = fullPolicy.evaluate('solidworks_batch_export_files', {
    file_paths: ['C:\\work\\p1.sldprt', 'D:\\other\\p2.sldprt'],
    output_dir: 'C:\\work\\out',
  });
  assert.equal(batchEscaping.allowed, false);
  assert.equal(batchEscaping.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

  // Deeply nested custom spec_path parameter
  const nestedEscaping = fullPolicy.evaluate('design_spec_build', {
    nested: { spec_path: 'C:\\Windows\\System32\\calc.exe' },
  });
  assert.equal(nestedEscaping.allowed, false);
  assert.equal(nestedEscaping.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('calls with paths fail closed when allowedRoots and sessionCwd are missing', () => {
  const policy = new Policy({ mode: 'full' });
  const result = policy.evaluate('solidworks_open_document', { path: 'C:\\work\\part.sldprt' });
  assert.equal(result.allowed, false);
  assert.equal(result.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('read tool design_spec_validate cannot probe paths outside allowedRoots', () => {
  const policy = new Policy({ mode: 'read-only', allowedRoots: ['C:\\work'] });
  const result = policy.evaluate('design_spec_validate', { specPath: 'C:\\Windows\\System32\\config\\SAM' });
  assert.equal(result.allowed, false);
  assert.equal(result.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('evaluate returns normalized rewrittenArgs for relative paths', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  const result = policy.evaluate('solidworks_open_document', { path: 'part.sldprt' });
  assert.equal(result.allowed, true);
  assert.ok(result.rewrittenArgs);
  assert.equal(result.rewrittenArgs.path, path.resolve('C:\\work', 'part.sldprt'));
});

test('normalizePathArgs preserves bare filenames and business enums without path rewriting', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  const result = policy.evaluate('solidworks_create_drawing', {
    part_path: 'part.sldprt',
    drawing_filename: 'drawing.slddrw',
    template_type: 'A4',
    target: 'document',
    input: 'mm',
  });
  assert.equal(result.allowed, true);
  assert.ok(result.rewrittenArgs);
  // Real path is resolved to absolute
  assert.equal(result.rewrittenArgs.part_path, path.resolve('C:\\work', 'part.sldprt'));
  // Bare filename is preserved intact (NOT prepended with directory)
  assert.equal(result.rewrittenArgs.drawing_filename, 'drawing.slddrw');
  // Business enums are preserved intact
  assert.equal(result.rewrittenArgs.template_type, 'A4');
  assert.equal(result.rewrittenArgs.target, 'document');
  assert.equal(result.rewrittenArgs.input, 'mm');
});

test('bare filename with traversal attempts is blocked outside allowedRoots', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  const result = policy.evaluate('solidworks_create_drawing', {
    part_path: 'C:\\work\\part.sldprt',
    drawing_filename: '..\\secret\\leak.slddrw',
  });
  assert.equal(result.allowed, false);
  assert.equal(result.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('remote UNC paths are rejected fail-closed to prevent SMB NTLM hash leakage', () => {
  const policy = new Policy({ mode: 'standard', allowedRoots: ['C:\\work'] });
  const result = policy.evaluate('solidworks_open_document', {
    path: '\\\\evil.attacker.com\\share\\part.sldprt',
  });
  assert.equal(result.allowed, false);
  assert.equal(result.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

// --- Group C regression (C-05) ----------------------------------------------
test('an expired single-scope grant does not shadow a later session-scope grant', () => {
  // Sequence observed in the wild: the user approves one call (single scope),
  // then ticks "remember for this session". After the single grant expires, the
  // grant lookup found the expired entry first and gave up, instead of falling
  // through to the still-valid session grant — the user was re-prompted for a
  // grant they had already given.
  let now = 0;
  const policy = new Policy({ mode: 'full', grantTtlMs: 1000, allowedRoots: [os.tmpdir()], now: () => now });
  const tool = 'solidworks_export_active';
  const args = { output_path: path.join(os.tmpdir(), 'part.step') };

  policy.grant(tool, args, { scope: 'single', sessionId: 'S' });   // expires at t=1000
  now = 900;
  policy.grant(tool, args, { scope: 'session', sessionId: 'S' });  // expires at t=1900
  now = 1500;

  const decision = policy.evaluate(tool, args, { sessionCwd: os.tmpdir(), sessionId: 'S' });
  assert.equal(decision.allowed, true, 'the still-valid session grant must win over the expired single grant');
});

// --- Round 2 security regressions (RT-SEC-01 / BUG-020 / R2-SEC-02 / R2-SEC-03) ---
test('RT-SEC-01 / BUG-020: conditional persistence tools elevate to HIGH when writing to disk', () => {
  const sandbox = os.tmpdir();
  const outFile = path.join(sandbox, 'part.sldprt');
  const std = new Policy({ mode: 'standard', allowedRoots: [sandbox] });
  const full = new Policy({ mode: 'full', allowedRoots: [sandbox] });

  const cases = [
    ['solidworks_create_basic_part', { shape: 'box', output_path: outFile }, { shape: 'box' }],
    ['design_spec_build', { spec: {}, output_path: outFile }, { spec: {} }],
    ['solidworks_update_dimension', { dimension_name: 'D1', value: 10, save: true }, { dimension_name: 'D1', value: 10, save: false }],
    ['solidworks_create_configuration', { name: 'cfg', save: true }, { name: 'cfg', save: false }],
    ['solidworks_activate_configuration', { name: 'cfg', save: true }, { name: 'cfg', save: false }],
    ['solidworks_set_custom_properties', { properties: { k: 'v' }, save: true }, { properties: { k: 'v' }, save: false }],
  ];

  for (const [tool, persistArgs, memOnlyArgs] of cases) {
    assert.equal(std.evaluate(tool, memOnlyArgs).allowed, true, `${tool} without persistence should remain WRITE in standard`);
    const stdBlocked = std.evaluate(tool, persistArgs);
    assert.equal(stdBlocked.allowed, false, `${tool} with persistence must be blocked in standard`);
    assert.equal(stdBlocked.code, 'POLICY_MODE');
    const fullChallenge = full.evaluate(tool, persistArgs);
    assert.equal(fullChallenge.allowed, false);
    assert.equal(fullChallenge.code, 'CONFIRMATION_REQUIRED');
  }
});

test('R2-SEC-02 / R2-SEC-03: session-scoped grants isolate across sessions and extended path keys enforce roots', () => {
  const sandbox = os.tmpdir();
  const policy = new Policy({ mode: 'full', allowedRoots: [sandbox] });
  const argsA = { output_path: path.join(sandbox, 'a.step') };
  const argsB = { output_path: path.join(sandbox, 'b.step') };

  policy.grant('solidworks_export_step', argsA, { scope: 'session', sessionId: 'sess-A', channel: 'host-ui' });
  policy.grant('solidworks_export_step', argsB, { scope: 'session', sessionId: 'sess-B', channel: 'host-ui' });

  assert.equal(policy.evaluate('solidworks_export_step', argsA, { sessionId: 'sess-A', callId: 'c1' }).allowed, true);
  assert.equal(policy.evaluate('solidworks_export_step', argsB, { sessionId: 'sess-B', callId: 'c2' }).allowed, true);
  assert.equal(policy.evaluate('solidworks_export_step', argsA, { sessionId: 'sess-C', callId: 'c3' }).allowed, false);

  for (const key of ['pdf_path', 'drawing_path', 'document_path', 'template_path', 'assembly_path', 'backup_dir', 'log_path', 'scene_path']) {
    const emptyRes = policy.evaluate('solidworks_health_check', { [key]: '' });
    assert.equal(emptyRes.allowed, false, `empty ${key} must fail closed`);
    assert.equal(emptyRes.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  }

  const badBare = policy.evaluate('solidworks_generate_drawing', { drawing_filename: 'CON' });
  assert.equal(badBare.allowed, false);
  assert.equal(badBare.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

  const nestedSpec = policy.evaluate('solidworks_generate_drawing', {
    output_dir: sandbox,
    spec: { sourceModel: 'C:\\Windows\\System32\\outside.sldprt', templateCandidates: ['C:\\Windows\\outside.drwdot'] },
  });
  assert.equal(nestedSpec.allowed, false);
  assert.equal(nestedSpec.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('v0.8.0-MC1: JS symbolic dimension sandbox parity and solidworks_get_window_context tier', () => {
  assert.equal(RISK_TABLE.solidworks_get_window_context, READ);

  // 直接校验合法符号算术表达式放行
  const validExprs = [
    ['width_m', '"width" / 1000.0'],
    ['width_m', '"width" / 1e3'],
    ['radius_mm', '.5 / "n"'],
    ['radius_mm', '-(a + 2) * 0.5'],
    ['angle_deg', 'min(a, 10) / 2'],
    ['angle_rad', 'max(abs(-1.5), round(2.3)) ** 2'],
  ];
  for (const [k, expr] of validExprs) {
    assert.equal(isSymbolicDimExpr(k, expr), true, `expected valid symbolic expr for ${k}: ${expr}`);
    assert.equal(isPathLike(k, expr), false, `expected non-path for ${k}: ${expr}`);
  }

  // 直接校验必拦反例（含任意扩展名、隐藏目录、空格拼接、裸逗号、纯路径链、关键字与显式路径键）
  const blockedExprs = [
    ['width_m', 'a/.ssh/1'],
    ['width_m', 'foo/.env/1'],
    ['width_m', 'a/1.out'],
    ['width_m', 'dir/1.so'],
    ['width_m', 'dir name/1'],
    ['width_m', 'a/1,b/2'],
    ['width_m', 'a/b/c'],
    ['width_m', '"a"/b/c.py'],
    ['width_m', '../1'],
    ['width_m', '/etc/passwd + 1'],
    ['width_m', 'C:/1'],
    ['width_m', 'True / 1'],
    ['width_m', 'False / 1'],
    ['width_m', 'None / 1'],
    ['width_m', 'eval(1) / 2'],
    ['width_m', 'a.b / 1'],
    ['path_m', '"width" / 1000.0'],
    ['output_path', '"width" / 1000.0'],
    ['width_m', `${'('.repeat(26)}a/1${')'.repeat(26)}`],
    ['width_m', Array.from({ length: 70 }, () => 'a/1').join(' + ')],
  ];
  assert.equal(isSymbolicDimExpr('width_m', 'eval(1)'), false);
  assert.equal(isSymbolicDimExpr('width_m', `${'('.repeat(26)}1${')'.repeat(26)}`), false);
  assert.equal(isSymbolicDimExpr('width_m', Array.from({ length: 70 }, () => '1').join(' + ')), false);
  for (const [k, expr] of blockedExprs) {
    assert.equal(isSymbolicDimExpr(k, expr), false, `expected reject symbolic expr for ${k}: ${expr}`);
    assert.equal(isPathLike(k, expr), true, `expected path-like block for ${k}: ${expr}`);
  }

  // 无 allowedRoots 时：合法符号表达式放行且不被篡改；全部反例 fail-closed 拦截
  const policyNoRoots = new Policy({ mode: 'standard', allowedRoots: [] });
  const goodParams = {
    width_m: '"width" / 1000.0',
    step_m: '"width" / 1e3',
    offset_mm: '.5 / "n"',
    radius_mm: '-(a + 2) * 0.5',
    angle_deg: 'min(a, 10) / 2',
  };
  const goodArgs = { graph: { nodes: { sk1: { parameters: goodParams } } } };
  const okRes = policyNoRoots.evaluate('solidworks_compile_feature_graph', goodArgs);
  assert.equal(okRes.allowed, true);
  assert.deepEqual(okRes.rewrittenArgs.graph.nodes.sk1.parameters, goodParams);

  for (const [k, expr] of blockedExprs) {
    const res = policyNoRoots.evaluate('solidworks_compile_feature_graph', {
      graph: { nodes: { sk: { parameters: { [k]: expr } } } },
    });
    assert.equal(res.allowed, false, `expected block for ${k}=${expr}`);
    assert.equal(res.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  }

  // 非空 allowedRoots 下：合法公式不得被 normalizePathArgs 改写为磁盘路径；越界/遍历反例照常拦截，相对绕过反例不被豁免
  const sandbox = os.tmpdir();
  const policyScoped = new Policy({ mode: 'standard', allowedRoots: [sandbox] });
  const scopedOk = policyScoped.evaluate('solidworks_compile_feature_graph', goodArgs, { sessionCwd: sandbox });
  assert.equal(scopedOk.allowed, true);
  assert.deepEqual(scopedOk.rewrittenArgs.graph.nodes.sk1.parameters, goodParams);

  const normalizedGood = normalizePathArgs(goodParams, sandbox);
  assert.deepEqual(normalizedGood, goodParams);

  for (const badOutside of ['../1', '/etc/passwd + 1', 'C:/1']) {
    const res = policyScoped.evaluate(
      'solidworks_compile_feature_graph',
      { graph: { nodes: { sk: { parameters: { width_m: badOutside } } } } },
      { sessionCwd: sandbox },
    );
    assert.equal(res.allowed, false, `expected outside block under allowedRoots for ${badOutside}`);
    assert.equal(res.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  }

  for (const badRelative of ['a/.ssh/1', 'foo/.env/1', 'a/1.out', 'dir/1.so', 'dir name/1', 'a/1,b/2', 'a/b/c', '"a"/b/c.py', 'True / 1']) {
    const normalized = normalizePathArgs({ width_m: badRelative }, sandbox);
    assert.notEqual(normalized.width_m, badRelative, `expected normalizePathArgs not to exempt ${badRelative}`);
  }
});

test('v0.8.0-MC2: assembly graph HIGH tier, empty-string path sandbox, and CORE_EAGER_TOOLS integrity', () => {
  assert.equal(RISK_TABLE.solidworks_execute_assembly_graph, HIGH);
  assert.equal(classify('solidworks_execute_assembly_graph'), HIGH);

  const sandbox = os.tmpdir();
  const policy = new Policy({ mode: 'full', allowedRoots: [sandbox] });
  for (const badPayload of [
    { assembly: { components: [{ id: 'c1', part_path: '' }] } },
    { assembly: { components: [{ id: 'c1', save_path: '   ' }] } },
    { output_assembly_path: '   ' },
    { output_assembly_path: '' },
  ]) {
    const res = policy.evaluate('solidworks_execute_assembly_graph', badPayload, {
      sessionCwd: sandbox,
      grant: { singleUse: true, tool: 'solidworks_execute_assembly_graph', args: badPayload },
    });
    assert.equal(res.allowed, false, `expected block for empty path payload: ${JSON.stringify(badPayload)}`);
    assert.equal(res.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
  }

  assert.equal(CORE_EAGER_TOOLS.has('solidworks_confirm'), true);
  assert.equal(CORE_EAGER_TOOLS.has('solidworks_setup_runtime'), true);
  assert.equal(CORE_EAGER_TOOLS.has('solidworks_approve'), false);
  assert.equal(CORE_EAGER_TOOLS.has('solidworks_policy'), false);
});

test('v0.8.0-MC3: assembly inline_graph allows symbolic formulas and blocks traversal escapes', () => {
  const sandbox = os.tmpdir();
  const policy = new Policy({ mode: 'full', allowedRoots: [sandbox] });
  const asmOk = {
    assembly: {
      assembly_id: 'asm_sym',
      components: [
        {
          id: 'c1',
          inline_graph: {
            equations: { width: 80.0 },
            nodes: {
              sk: {
                type: 'sketch_2d',
                name: 'Sk1',
                parameters: { shape: 'rectangle', width_m: '"width" / 1000.0', height_m: '"width" * 0.5 / 1000.0' },
              },
            },
          },
        },
      ],
      mates: [],
    },
    output_assembly_path: path.join(sandbox, 'sym_asm.SLDASM'),
  };
  policy.grant('solidworks_execute_assembly_graph', asmOk);
  const okRes = policy.evaluate('solidworks_execute_assembly_graph', asmOk, { sessionCwd: sandbox });
  assert.equal(okRes.allowed, true);
  assert.equal(okRes.rewrittenArgs.assembly.components[0].inline_graph.nodes.sk.parameters.width_m, '"width" / 1000.0');

  const asmBad = {
    assembly: {
      assembly_id: 'asm_bad_sym',
      components: [
        {
          id: 'c1',
          inline_graph: {
            nodes: { sk: { type: 'sketch_2d', name: 'Sk1', parameters: { width_m: '../etc/passwd' } } },
          },
        },
      ],
      mates: [],
    },
  };
  const badRes = policy.evaluate('solidworks_execute_assembly_graph', asmBad, { sessionCwd: sandbox });
  assert.equal(badRes.allowed, false);
  assert.equal(badRes.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
});

test('v0.8.1-M1: autoApproveHighInAllowedRoots enforces all 6 bounded sandbox constraints', () => {
  const sandbox = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-m1-'));
  const outsideDir = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-m1-out-'));
  try {
    const insidePath = path.join(sandbox, 'part.SLDPRT');
    const outsidePath = path.join(outsideDir, 'escape.SLDPRT');
    const protectedPath = path.join(sandbox, '.env');

    // Default config & approvalMode remain safe
    assert.equal(DEFAULTS.autoApproveHighInAllowedRoots, false);
    const defaultPolicy = new Policy({ mode: 'full', allowedRoots: [sandbox] });
    assert.equal(defaultPolicy.approvalMode, 'balanced');
    // ① Default false still requires CONFIRMATION_REQUIRED
    const defRes = defaultPolicy.evaluate('solidworks_save_document', { file_path: insidePath }, { sessionCwd: sandbox });
    assert.equal(defRes.allowed, false);
    assert.equal(defRes.code, 'CONFIRMATION_REQUIRED');

    // ② full + autoApproveHighInAllowedRoots: true + non-empty allowedRoots + inside path -> auto-approved
    const autoPolicy = new Policy({
      mode: 'full',
      allowedRoots: [sandbox],
      autoApproveHighInAllowedRoots: true,
    });
    assert.equal(autoPolicy.approvalMode, 'balanced');
    const okSave = autoPolicy.evaluate('solidworks_save_document', { file_path: insidePath }, { sessionCwd: sandbox });
    assert.equal(okSave.allowed, true);
    assert.equal(okSave.granted, false);
    assert.equal(okSave.autoApproved, true);
    assert.equal(okSave.code, 'AUTO_APPROVED_IN_ALLOWED_ROOTS');

    // ③ Outside path and PROTECTED_FILENAMES are still blocked
    const outRes = autoPolicy.evaluate('solidworks_save_document', { file_path: outsidePath }, { sessionCwd: sandbox });
    assert.equal(outRes.allowed, false);
    assert.equal(outRes.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    const protRes = autoPolicy.evaluate('solidworks_save_document', { file_path: protectedPath }, { sessionCwd: sandbox });
    assert.equal(protRes.allowed, false);
    assert.equal(protRes.code, 'PROTECTED_FILE_REFUSED');

    // ④ Pathless solidworks_save_document & AUTO_APPROVE_NEVER_TOOLS still require CONFIRMATION_REQUIRED
    const pathlessSave = autoPolicy.evaluate('solidworks_save_document', {}, { sessionCwd: sandbox });
    assert.equal(pathlessSave.allowed, false);
    assert.equal(pathlessSave.code, 'CONFIRMATION_REQUIRED');

    for (const neverTool of ['solidworks_close_documents', 'solidworks_recover', 'solidworks_exclude_reviewed_bodies']) {
      assert.equal(AUTO_APPROVE_NEVER_TOOLS.has(neverTool), true);
      const neverRes = autoPolicy.evaluate(neverTool, { file_path: insidePath }, { sessionCwd: sandbox });
      assert.equal(neverRes.allowed, false, `expected CONFIRMATION_REQUIRED for ${neverTool}`);
      assert.equal(neverRes.code, 'CONFIRMATION_REQUIRED');
    }
    assert.equal(AUTO_APPROVE_NEVER_TOOLS.has('solidworks_setup_runtime'), true);
    const setupPolicy = new Policy({
      mode: 'full',
      allowedRoots: [sandbox],
      allow: ['solidworks_setup_runtime'],
      autoApproveHighInAllowedRoots: true,
    });
    const setupRes = setupPolicy.evaluate('solidworks_setup_runtime', { file_path: insidePath }, { sessionCwd: sandbox });
    assert.equal(setupRes.allowed, false);
    assert.equal(setupRes.code, 'CONFIRMATION_REQUIRED');

    // Unknown / customTiers tool not in RISK_TABLE is not auto-approved
    const customPolicy = new Policy({
      mode: 'full',
      allowedRoots: [sandbox],
      allow: ['custom_save_tool'],
      customTiers: { custom_save_tool: HIGH },
      autoApproveHighInAllowedRoots: true,
    });
    const customRes = customPolicy.evaluate('custom_save_tool', { file_path: insidePath }, { sessionCwd: sandbox });
    assert.equal(customRes.allowed, false);
    assert.equal(customRes.code, 'CONFIRMATION_REQUIRED');

    // ⑤ Pathless allowlisted tools are auto-approved
    for (const allowTool of ['solidworks_execute_feature_graph', 'solidworks_execute_assembly_graph', 'solidworks_modify_dimension_safe']) {
      assert.equal(AUTO_APPROVE_PATHLESS_ALLOWED_TOOLS.has(allowTool), true);
      const allowRes = autoPolicy.evaluate(allowTool, {}, { sessionCwd: sandbox });
      assert.equal(allowRes.allowed, true, `expected auto-approve for pathless ${allowTool}`);
      assert.equal(allowRes.autoApproved, true);
      assert.equal(allowRes.code, 'AUTO_APPROVED_IN_ALLOWED_ROOTS');
    }

    // ⑥ Empty allowedRoots (even with sessionCwd) refuses auto-approval
    const emptyRootsPolicy = new Policy({
      mode: 'full',
      allowedRoots: [],
      autoApproveHighInAllowedRoots: true,
    });
    const emptyRes = emptyRootsPolicy.evaluate('solidworks_save_document', { file_path: insidePath }, { sessionCwd: sandbox });
    assert.equal(emptyRes.allowed, false);
    assert.equal(emptyRes.code, 'CONFIRMATION_REQUIRED');

    // Non-full mode refuses auto-approval even if tool is in allow list
    const standardPolicy = new Policy({
      mode: 'standard',
      allowedRoots: [sandbox],
      allow: ['solidworks_save_document'],
      autoApproveHighInAllowedRoots: true,
    });
    const stdRes = standardPolicy.evaluate('solidworks_save_document', { file_path: insidePath }, { sessionCwd: sandbox });
    assert.equal(stdRes.allowed, false);
    assert.equal(stdRes.code, 'CONFIRMATION_REQUIRED');
  } finally {
    fs.rmSync(sandbox, { recursive: true, force: true });
    fs.rmSync(outsideDir, { recursive: true, force: true });
  }
});

test('v0.8.1-P1: strict boolean autoApproveHighInAllowedRoots & customTiers exclusion', () => {
  const sandbox = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-p1-'));
  try {
    const insidePath = path.join(sandbox, 'part.SLDPRT');

    // P1-1: string "false" (or any non-boolean truthy value) must NOT enable auto-approval
    const stringFalsePolicy = new Policy({
      mode: 'full',
      allowedRoots: [sandbox],
      autoApproveHighInAllowedRoots: 'false',
    });
    const strRes = stringFalsePolicy.evaluate(
      'solidworks_save_document',
      { file_path: insidePath },
      { sessionCwd: sandbox },
    );
    assert.equal(strRes.allowed, false);
    assert.equal(strRes.code, 'CONFIRMATION_REQUIRED');

    // P1-2: built-in tool escalated via customTiers must NOT be auto-approved
    const escalatedBuiltinPolicy = new Policy({
      mode: 'full',
      allowedRoots: [sandbox],
      customTiers: { solidworks_health_check: HIGH },
      autoApproveHighInAllowedRoots: true,
    });
    const escRes = escalatedBuiltinPolicy.evaluate(
      'solidworks_health_check',
      { file_path: insidePath },
      { sessionCwd: sandbox },
    );
    assert.equal(escRes.allowed, false);
    assert.equal(escRes.code, 'CONFIRMATION_REQUIRED');
  } finally {
    fs.rmSync(sandbox, { recursive: true, force: true });
  }
});

test('v0.8.2-mc1: multi-root sessionRoots, remoteHostRejected fail-closed, and host.updateAllowedRoots blocked', () => {
  const rootA = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-mc1-a-'));
  const rootB = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-mc1-b-'));
  const rootOutside = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-mc1-out-'));
  try {
    // 1. Multi-root sessionRoots accepted when allowedRoots is empty
    const dynamicPolicy = new Policy({ mode: 'standard', allowedRoots: [] });
    const allowB = dynamicPolicy.evaluate(
      'solidworks_open_document',
      { path: path.join(rootB, 'part.SLDPRT') },
      { sessionCwd: rootA, sessionRoots: [rootA, rootB] },
    );
    assert.equal(allowB.allowed, true);

    const denyOut = dynamicPolicy.evaluate(
      'solidworks_open_document',
      { path: path.join(rootOutside, 'part.SLDPRT') },
      { sessionCwd: rootA, sessionRoots: [rootA, rootB] },
    );
    assert.equal(denyOut.allowed, false);
    assert.equal(denyOut.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    // 2. Explicit allowedRoots must NOT be expanded by sessionRoots
    const explicitPolicy = new Policy({ mode: 'standard', allowedRoots: [rootA] });
    const denyExpanded = explicitPolicy.evaluate(
      'solidworks_open_document',
      { path: path.join(rootB, 'part.SLDPRT') },
      { sessionCwd: rootB, sessionRoots: [rootA, rootB] },
    );
    assert.equal(denyExpanded.allowed, false);
    assert.equal(denyExpanded.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    // 3. remoteHostRejected fails closed even if sessionCwd/sessionRoots are supplied
    const remoteDenied = dynamicPolicy.evaluate(
      'solidworks_open_document',
      { path: path.join(rootA, 'part.SLDPRT') },
      { sessionCwd: rootA, sessionRoots: [rootA], remoteHostRejected: true },
    );
    assert.equal(remoteDenied.allowed, false);
    assert.equal(remoteDenied.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');

    // 4. Internal host.updateAllowedRoots can never be registered or called even with allow
    const allowInternal = new Policy({ mode: 'full', allow: ['host.updateAllowedRoots'] });
    assert.equal(allowInternal.registerable('host.updateAllowedRoots'), false);
    const callInternal = allowInternal.evaluate('host.updateAllowedRoots', { roots: [rootA] }, { sessionCwd: rootA });
    assert.equal(callInternal.allowed, false);
    assert.equal(callInternal.code, 'TOOL_DENIED');
  } finally {
    fs.rmSync(rootA, { recursive: true, force: true });
    fs.rmSync(rootB, { recursive: true, force: true });
    fs.rmSync(rootOutside, { recursive: true, force: true });
  }
});

test('v0.8.2-r4-hell (DEF-10): physical unit strings are not misclassified as paths & controlled auto-approve for config/custom_properties keeps close_documents locked', () => {
  const sandbox = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-sw-r4-def10-'));
  try {
    // 1. Direct isPathLike must not flag physical unit values as file paths
    for (const unitVal of ['2700 kg/m3', '275 N/mm2', '9.81 m/s2', '12 m/s', '7.85 g/cm3', 'kg/m3']) {
      assert.equal(isPathLike('Density', unitVal), false, `unit string must not be path-like: ${unitVal}`);
    }
    // Real paths & traversal MUST still be flagged as path-like
    for (const realPath of ['C:\\Windows\\System32\\cmd.exe', '\\\\evil\\share\\a.sldprt', '/etc/passwd', '../secret/a.txt', 'dir name/1', 'a/b/c']) {
      assert.equal(isPathLike('Density', realPath), true, `real path must stay path-like: ${realPath}`);
    }

    // 2. solidworks_set_custom_properties with physical units & engineering slash text passes without path corruption
    const autoPolicy = new Policy({
      mode: 'full',
      allowedRoots: [sandbox],
      autoApproveHighInAllowedRoots: true,
    });
    const propArgs = {
      properties: {
        Density: '2700 kg/m3',
        YieldStrength: '275 N/mm2',
        Velocity: '12 m/s',
        Standard: 'GB/T 6170',
      },
      save: true,
    };
    const propRes = autoPolicy.evaluate('solidworks_set_custom_properties', propArgs, { sessionCwd: sandbox });
    assert.equal(propRes.allowed, true);
    assert.equal(propRes.autoApproved, true);
    assert.equal(propRes.code, 'AUTO_APPROVED_IN_ALLOWED_ROOTS');
    assert.deepEqual(propRes.rewrittenArgs.properties, propArgs.properties);

    // 3. Real paths / traversal injected inside solidworks_set_custom_properties.properties remain blocked
    for (const evil of ['C:\\Windows\\System32\\cmd.exe', '\\\\evil\\share\\x', '/etc/passwd', '../outside/leak.txt']) {
      const blocked = autoPolicy.evaluate(
        'solidworks_set_custom_properties',
        { properties: { Note: evil }, save: true },
        { sessionCwd: sandbox },
      );
      assert.equal(blocked.allowed, false, `must block path inside custom properties: ${evil}`);
      assert.equal(blocked.code, 'PATH_OUTSIDE_ALLOWED_ROOTS');
    }

    // 4. solidworks_create_configuration(save: true) auto-approves under full + autoApproveHighInAllowedRoots + allowedRoots
    assert.equal(AUTO_APPROVE_PATHLESS_ALLOWED_TOOLS.has('solidworks_create_configuration'), true);
    assert.equal(AUTO_APPROVE_PATHLESS_ALLOWED_TOOLS.has('solidworks_set_custom_properties'), true);
    const cfgRes = autoPolicy.evaluate(
      'solidworks_create_configuration',
      { configuration_name: 'Variant_B', save: true },
      { sessionCwd: sandbox },
    );
    assert.equal(cfgRes.allowed, true);
    assert.equal(cfgRes.autoApproved, true);
    assert.equal(cfgRes.code, 'AUTO_APPROVED_IN_ALLOWED_ROOTS');

    // 5. Default (autoApproveHighInAllowedRoots=false) and standard mode still gate save:true strictly
    const defaultFull = new Policy({ mode: 'full', allowedRoots: [sandbox] });
    assert.equal(defaultFull.evaluate('solidworks_create_configuration', { configuration_name: 'V', save: true }).code, 'CONFIRMATION_REQUIRED');
    assert.equal(defaultFull.evaluate('solidworks_set_custom_properties', propArgs).code, 'CONFIRMATION_REQUIRED');

    // 6. DEF-SEC-01 red line: solidworks_close_documents remains permanently in AUTO_APPROVE_NEVER_TOOLS
    assert.equal(AUTO_APPROVE_NEVER_TOOLS.has('solidworks_close_documents'), true);
    const closeRes = autoPolicy.evaluate(
      'solidworks_close_documents',
      { document_path: path.join(sandbox, 'part.SLDPRT') },
      { sessionCwd: sandbox },
    );
    assert.equal(closeRes.allowed, false);
    assert.equal(closeRes.code, 'CONFIRMATION_REQUIRED');
  } finally {
    fs.rmSync(sandbox, { recursive: true, force: true });
  }
});

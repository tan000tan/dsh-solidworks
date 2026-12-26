// End-to-end host-shape test: load the plugin the way the DSH host does
// (import the entry, call apply with a ctx that records registrations) and
// prove it publishes its tools against the REAL vendored MCP server.
//
// This is the test that answers "does the plugin actually work inside DSH?",
// as opposed to mcp.test.js which only exercises the client against a stub.
//
// Run: node tests/host.test.js            (uses the probe to find Python)
//      node tests/host.test.js --python 'D:\path\python.exe'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { dirname, join } from 'node:path'
import os from 'node:os'
import fs from 'node:fs'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')

const htmlArgs = process.argv.slice(2)
const pyIndex = htmlArgs.indexOf('--python')
const pythonPath = pyIndex >= 0 ? htmlArgs[pyIndex + 1] : (process.env.DSH_SOLIDWORKS_PYTHON || null)

const failures = []
// Set when the machine has no usable Python, so the exit code can say "environment", not "regression".
let environmentBlocked = false
const check = (value, label) => {
  if (value) console.log(`PASS  ${label}`)
  else { failures.push(label); console.log(`FAIL  ${label}`) }
}

/** Minimal stand-in for the DSH plugin context. */
function makeCtx() {
  const registered = new Map()
  const guards = []
  const logs = []
  return {
    tools: {
      register(definition) {
        if (!definition?.name) throw new Error('register() called without a name')
        if (!definition.parameters) throw new Error(`tool "${definition.name}" has no parameters`)
        if (!definition.output?.schema || typeof definition.output.render !== 'function') {
          throw new Error(`tool "${definition.name}" must declare output { schema, render }`)
        }
        registered.set(definition.name, definition)
        return () => registered.delete(definition.name)
      },
      guard(predicate) { guards.push(predicate); return () => {} },
    },
    logger: {
      info: (...a) => logs.push(['info', ...a]),
      warn: (...a) => logs.push(['warn', ...a]),
      error: (...a) => logs.push(['error', ...a]),
      debug: () => {},
    },
    get: () => undefined,
    on: () => () => {},
    effect: (fn) => { const dispose = fn(); return typeof dispose === 'function' ? dispose : () => {} },
    registered, guards, logs,
  }
}

const ctx = makeCtx()
const { apply, name } = await import(pathToFileURL(join(root, 'lib', 'index.js')).href)

check(typeof name === 'string' && name.length > 0, `entry exports a plugin name (${name})`)
check(typeof apply === 'function', 'entry exports apply()')

const config = { mode: 'read-only', pythonPath, toolTimeoutMs: 120000, startTimeoutMs: 60000 }

let thrown = null
const started = Date.now()
try {
  await apply(ctx, config)
} catch (error) {
  thrown = error
}
const startupMs = Date.now() - started

check(thrown === null, `apply() did not throw${thrown ? `: ${thrown.message}` : ''}`)
check(ctx.logs.length === 0 || !ctx.logs.some(([level]) => level === 'error'), 'apply() logged no errors')
console.log(`      (apply took ${startupMs} ms)`)

const names = [...ctx.registered.keys()].sort()
const metaToolNames = ['solidworks_status', 'solidworks_confirm', 'solidworks_setup_runtime']
const mapped = names.filter(n => !n.startsWith('solidworks_') || metaToolNames.includes(n))
const serverTools = names.filter(n => !metaToolNames.includes(n))

check(names.includes('solidworks_status'), 'solidworks_status is published')
check(names.includes('solidworks_confirm'), 'solidworks_confirm is published')
check(names.includes('solidworks_setup_runtime'), 'solidworks_setup_runtime is published')
check(serverTools.length > 0, `mapped server tools are published (${serverTools.length})`)
console.log(`      registered: ${names.length} tools = 3 meta + ${serverTools.length} server`)

// The read-only mode must not publish write/high tools.
const statusTool = ctx.registered.get('solidworks_status')
check(typeof statusTool.execute === 'function', 'meta tools carry execute()')

let statusValue = null
let statusError = null
try {
  statusValue = await statusTool.execute({}, {})
} catch (error) {
  statusError = error
}
check(statusError === null, `solidworks_status executed${statusError ? `: ${statusError.message}` : ''}`)
if (statusValue) {
  const parsed = JSON.parse(statusValue.text)
  console.log(`      status: mode=${parsed.policy?.mode} env=${parsed.environment?.state} running=${parsed.connection?.running} tools=${parsed.connection?.tools} python=${parsed.environment?.python?.command ?? "-"}`)
  if (parsed.environment?.state === "error") {
    environmentBlocked = true
    console.log(`      environment error: ${parsed.environment.code} — ${parsed.environment.message}`)
    console.log("      (pass --python <path>, or set config.pythonPath; without it only the 3 meta tools register)")
  }
  check(parsed.connection?.running === true, 'status reports the MCP server running')
  check(parsed.connection?.tools >= 60, `status reports the server's full tool count (${parsed.connection?.tools})`)
  check(parsed.policy?.mode === 'read-only', 'status reports the configured policy mode')
  check(parsed.policy?.registeredTools === names.length, 'status reports every registered tool')
}

// A real read-only call through the registered tool, exactly as the model calls it.
const probe = ctx.registered.get('solidworks_health_check')
if (probe) {
  const startedCall = Date.now()
  const value = await probe.execute({}, {})
  const ms = Date.now() - startedCall
  const payload = JSON.parse(value.text)
  console.log(`      solidworks_health_check (${ms} ms): ${JSON.stringify(payload).slice(0, 300)}`)
  check(payload && typeof payload === 'object', 'a mapped tool returns a JSON payload')
} else {
  failures.push('solidworks_health_check was not published')
  console.log('FAIL  solidworks_health_check was not published')
}

// Withholding must be real: a write tool must be absent in read-only mode.
check(!ctx.registered.has('solidworks_save_document'), 'write tools are withheld in read-only mode')

// The deny-list guard must be installed as defence in depth.
check(ctx.guards.length >= 1, 'ctx.tools.guard() is installed')

// --- argument shape --------------------------------------------------------
// Every FastMCP tool takes one `params` object. If the plugin passed that
// through, the DSH form would ask the user for "params" and every call written
// the obvious way would fail with "params: Field required".
const health = ctx.registered.get('solidworks_health_check')
if (health) {
  const props = Object.keys(health.parameters?.properties ?? {})
  check(!props.includes('params'), 'the FastMCP params wrapper is hoisted out of the DSH schema')
  check(props.includes('start_solidworks'), `the hoisted schema keeps the real inputs (${props.length}: ${props.join(', ')})`)
  check(health.parameters?.properties?.params === undefined, 'no leftover params property')
}

// --- the same wrapper, proven on the wire ---------------------------------
// A stub server shaped like FastMCP echoes back the arguments it received, so
// this distinguishes "the plugin wrapped them" from "the plugin sent them flat".
const stubCtx = makeCtx()
let stubThrown = null
try {
  await apply(stubCtx, {
    mode: 'read-only',
    allow: ['stub_wrapped', 'stub_plain'],
    customTiers: { stub_wrapped: 'write', stub_plain: 'write' },
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 20000,
    startTimeoutMs: 30000,
  })
} catch (error) {
  stubThrown = error
}
check(stubThrown === null, `apply() against the stub server did not throw${stubThrown ? `: ${stubThrown.message}` : ''}`)

const wrapped = stubCtx.registered.get('stub_wrapped')
check(wrapped !== undefined, 'a params-wrapped stub tool is published')
if (wrapped) {
  const wrappedProps = Object.keys(wrapped.parameters?.properties ?? {})
  check(!wrappedProps.includes('params') && wrappedProps.includes('width_mm'), `stub schema hoisted (${wrappedProps.join(', ')})`)
  let echoed = null
  try {
    const value = await wrapped.execute({ width_mm: 40, shape: 'box' }, {})
    echoed = value?.text ?? null
  } catch (error) {
    echoed = `threw: ${error.message}`
  }
  console.log(`      stub_wrapped received: ${String(echoed).slice(0, 120)}`)
  let parsed = null
  try { parsed = JSON.parse(echoed) } catch { /* leave null */ }
  check(parsed?.params?.width_mm === 40 && parsed?.params?.shape === 'box', 'arguments go back on the wire wrapped in params')
}

const plainStub = stubCtx.registered.get('stub_plain')
if (plainStub) {
  let echoed = null
  try {
    const value = await plainStub.execute({ id: 'abc' }, {})
    echoed = value?.text ?? null
  } catch (error) {
    echoed = `threw: ${error.message}`
  }
  let parsed = null
  try { parsed = JSON.parse(echoed) } catch { /* leave null */ }
  check(parsed?.id === 'abc' && parsed?.params === undefined, 'a flat-argument tool is not wrapped')
}

// A path argument outside the allowed roots must be refused before any call:
// this is what keeps an export from landing on top of a user's file tree.
const gateCtx = makeCtx()
await apply(gateCtx, {
  mode: 'full',
  pythonPath,
  serverScript: join(here, 'stub-server.py'),
  serverCwd: here,
  allowedRoots: [join(root, 'tests')],
  toolTimeoutMs: 20000,
  startTimeoutMs: 30000,
})
const exporter = gateCtx.registered.get('stub_export')
check(exporter !== undefined, 'a high-risk tool with a path argument is published in full mode')
if (exporter) {
  const refused = await exporter.execute({ output_path: 'C:\\Windows\\Temp\\evil.step' }, {})
  let payload = null
  try { payload = JSON.parse(refused?.text ?? '') } catch { /* leave null */ }
  console.log(`      outside-root call: ${String(refused?.text).slice(0, 140)}`)
  check(payload?.status === 'refused' && payload?.code === 'PATH_OUTSIDE_ALLOWED_ROOTS', 'a write outside allowedRoots is refused before it reaches the server')
  // The same tool inside the roots without ctx.approval must fail closed (BUG-0002).
  const insideNoChannel = await exporter.execute({ output_path: join(root, 'tests', 'ok.step') }, {})
  let insideNoChanPayload = null
  try { insideNoChanPayload = JSON.parse(insideNoChannel?.text ?? '') } catch { /* leave null */ }
  check(insideNoChanPayload?.code === 'APPROVAL_CHANNEL_UNAVAILABLE', 'a write inside the roots fails closed when host approval channel is unavailable')
}

// With a trusted host interactive approval channel (ctx.approval), rejection vs allowed-once works cleanly.
let nextOutcome = 'rejected'
const approvalCtx = {
  ...makeCtx(),
  get: (key) => key === 'approval' ? { request: async () => nextOutcome } : undefined,
}
await apply(approvalCtx, {
  mode: 'full',
  pythonPath,
  serverScript: join(here, 'stub-server.py'),
  serverCwd: here,
  allowedRoots: [join(root, 'tests')],
  toolTimeoutMs: 20000,
  startTimeoutMs: 30000,
})
const approvedExporter = approvalCtx.registered.get('stub_export')
if (approvedExporter) {
  nextOutcome = 'rejected'
  const rejected = JSON.parse((await approvedExporter.execute({ output_path: join(root, 'tests', 'ok.step') }, {})).text)
  check(rejected?.status === 'refused' && rejected?.code === 'APPROVAL_REJECTED', 'host rejection blocks execution')
  nextOutcome = 'allowed-once'
  const allowed = await approvedExporter.execute({ output_path: join(root, 'tests', 'ok.step') }, {})
  check(String(allowed?.text ?? '').includes('unknown tool'), 'host allowed-once approves and forwards once to the server')
}

// --- Group C regressions: shared-client lifecycle, error boundary, badge ----

// (C-LIFE-02) The MCP client is shared by every DSH session in the host. A call
// from session B used to re-sync (restart) the client while session A still had
// a call in flight — A's call then failed mid-flight with "MCP client closed"
// and unknown side effects on the open document. The swap must be deferred
// while any call is in flight.
{
  const slowCtx = makeCtx()
  await apply(slowCtx, {
    mode: 'read-only',
    allow: ['stub_slow', 'stub_plain'],
    customTiers: { stub_slow: 'write', stub_plain: 'write' },
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 20000,
    startTimeoutMs: 30000,
  })
  const slow = slowCtx.registered.get('stub_slow')
  check(slow !== undefined, 'C-LIFE-02: the slow stub tool is published')
  if (slow) {
    const execA = { callId: 'ca', session: { header: { id: 'sa', cwd: root } }, agent: { session: { header: { id: 'sa', cwd: root } } } }
    const execB = { callId: 'cb', session: { header: { id: 'sb', cwd: join(root, 'tests') } }, agent: { session: { header: { id: 'sb', cwd: join(root, 'tests') } } } }
    const aPromise = slow.execute({ ms: 1200 }, execA)
    await new Promise(r => setTimeout(r, 100)) // A is now in flight on the wire
    const bResult = await slowCtx.registered.get('stub_plain').execute({ id: 'from-b' }, execB)
    let bPayload = null
    try { bPayload = JSON.parse(bResult?.text ?? '') } catch { /* leave null */ }
    check(bPayload?.id === 'from-b', 'C-LIFE-02: session B is served while session A is in flight')
    let aText = null
    try { aText = String((await aPromise)?.text ?? '') } catch (error) { aText = `threw: ${error.message}` }
    console.log(`      C-LIFE-02 session A result: ${aText.slice(0, 90)}`)
    check(aText.includes('slept 1200'), 'C-LIFE-02: session A\'s in-flight call is not torn down by session B')
  }
}

// (C-EXEC-01) Startup and the cross-session re-sync can fail (spawn error,
// protocol mismatch, a server that cannot start twice). That failure used to
// escape execute() as a raw exception; the host then saw an unhandled tool
// error instead of the structured envelope this module promises.
{
  const dieTmp = fs.mkdtempSync(join(os.tmpdir(), 'dsh-host-die-'))
  const mark = join(dieTmp, 'starts.txt')
  fs.writeFileSync(mark, '')
  const prevMark = process.env.GC_STUB_MARK
  const prevDie = process.env.GC_STUB_DIE_ON_START
  process.env.GC_STUB_MARK = mark
  process.env.GC_STUB_DIE_ON_START = '1'
  const dieCtx = makeCtx()
  fs.mkdirSync(join(dieTmp, 'b'), { recursive: true })
  await apply(dieCtx, {
    mode: 'read-only',
    allow: ['solidworks_mass_properties'],
    customTiers: { solidworks_mass_properties: 'read' },
    pythonPath,
    serverScript: join(here, 'stub-die-on-restart.py'),
    serverCwd: here,
    allowedRoots: [dieTmp, join(dieTmp, 'b')],
    toolTimeoutMs: 20000,
    startTimeoutMs: 30000,
  })
  const echo = dieCtx.registered.get('solidworks_mass_properties')
  check(echo !== undefined, 'C-EXEC-01: the echo tool is published against the die-on-restart stub')
  if (echo) {
    const execA = { callId: 'c1', session: { header: { id: 's1', cwd: dieTmp } }, agent: { session: { header: { id: 's1', cwd: dieTmp } } } }
    const execB = { callId: 'c2', session: { header: { id: 's2', cwd: join(dieTmp, 'b') } }, agent: { session: { header: { id: 's2', cwd: join(dieTmp, 'b') } } } }
    const first = String((await echo.execute({ v: 'a' }, execA))?.text ?? '')
    check(first.includes('echo a'), 'C-EXEC-01: the first session is served by the first server start')
    let threw = null
    let envelope = null
    try { envelope = await echo.execute({ v: 'b' }, execB) } catch (error) { threw = error }
    check(threw === null, `C-EXEC-01: a failed re-sync never escapes execute()${threw ? `: ${threw.message}` : ''}`)
    let payload = null
    try { payload = JSON.parse(envelope?.text ?? '') } catch { /* leave null */ }
    console.log(`      C-EXEC-01 second-session envelope: ${JSON.stringify(payload).slice(0, 140)}`)
    check(payload?.status === 'unavailable', 'C-EXEC-01: the failure comes back as a structured unavailable envelope')
    check(typeof payload?.code === 'string' && payload.code.length > 0, 'C-EXEC-01: the envelope carries a machine-readable code')
  }
  if (prevMark === undefined) delete process.env.GC_STUB_MARK; else process.env.GC_STUB_MARK = prevMark
  if (prevDie === undefined) delete process.env.GC_STUB_DIE_ON_START; else process.env.GC_STUB_DIE_ON_START = prevDie
  try { fs.rmSync(dieTmp, { recursive: true, force: true }) } catch { /* best effort */ }
}

// (C-TIER-01) `customTiers` can escalate a tool beyond its static-table tier.
// The registration badge used to print the static table's tier, promising
// "risk: read" for a call that actually triggers an approval prompt.
{
  const badgeCtx = makeCtx()
  await apply(badgeCtx, {
    mode: 'read-only',
    allow: ['stub_plain'],
    customTiers: { stub_plain: 'high' },
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 20000,
    startTimeoutMs: 30000,
  })
  const badgeTool = badgeCtx.registered.get('stub_plain')
  check(badgeTool !== undefined, 'C-TIER-01: the escalated stub tool is published')
  if (badgeTool) {
    const description = String(badgeTool.description ?? '')
    console.log(`      C-TIER-01 badge: ${description.slice(-40)}`)
    check(description.includes('[risk: high]'), 'C-TIER-01: the badge advertises the tier that will actually be enforced')
  }
}

// (v0.8.0-MC1) deferNonCoreTools: false by default, attaches top-level deferLoading: true
// when enabled, and gracefully strips deferLoading on legacy hosts that reject it.
{
  const defaultCtx = makeCtx()
  await apply(defaultCtx, {
    mode: 'read-only',
    allow: ['stub_plain'],
    customTiers: { stub_plain: 'read' },
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 20000,
    startTimeoutMs: 30000,
  })
  const defaultTool = defaultCtx.registered.get('stub_plain')
  check(defaultTool !== undefined && !Object.prototype.hasOwnProperty.call(defaultTool, 'deferLoading'),
    'v0.8.0-MC1: deferNonCoreTools=false omits deferLoading by default')

  const deferCtx = makeCtx()
  await apply(deferCtx, {
    mode: 'read-only',
    allow: ['stub_plain'],
    customTiers: { stub_plain: 'read' },
    deferNonCoreTools: true,
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 20000,
    startTimeoutMs: 30000,
  })
  const deferredTool = deferCtx.registered.get('stub_plain')
  check(deferredTool?.deferLoading === true,
    'v0.8.0-MC1: deferNonCoreTools=true attaches top-level deferLoading=true to non-core tools')

  const legacyCtx = makeCtx()
  let rejectedOnce = false
  const origRegister = legacyCtx.tools.register
  legacyCtx.tools.register = (def) => {
    if (Object.prototype.hasOwnProperty.call(def, 'deferLoading')) {
      rejectedOnce = true
      throw new Error('Unknown ToolDefinition property: deferLoading')
    }
    return origRegister(def)
  }
  await apply(legacyCtx, {
    mode: 'read-only',
    allow: ['stub_plain'],
    customTiers: { stub_plain: 'read' },
    deferNonCoreTools: true,
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 20000,
    startTimeoutMs: 30000,
  })
  const fallbackTool = legacyCtx.registered.get('stub_plain')
  check(rejectedOnce && fallbackTool !== undefined && !Object.prototype.hasOwnProperty.call(fallbackTool, 'deferLoading'),
    'v0.8.0-MC1: legacy host rejection of deferLoading retries cleanly without fatal registration error')
}

// (v0.8.1-P2) Host-level E2E: with mode='full', autoApproveHighInAllowedRoots=true,
// and non-empty allowedRoots, a built-in HIGH tool targeting a path inside allowedRoots
// must bypass ctx.approval.request (0 calls even if host always rejects) and record
// event='auto_approved_in_allowed_roots' & channel='policy-auto-approve' to auditLog.
{
  const autoTmp = fs.mkdtempSync(join(os.tmpdir(), 'dsh-host-auto-'))
  const auditLogPath = join(autoTmp, 'audit.jsonl')
  try {
    let approvalCalls = 0
    const autoCtx = {
      ...makeCtx(),
      get: (key) => key === 'approval' ? {
        request: async () => {
          approvalCalls += 1
          return 'rejected'
        },
      } : undefined,
    }
    await apply(autoCtx, {
      mode: 'full',
      autoApproveHighInAllowedRoots: true,
      allowedRoots: [autoTmp],
      auditLog: auditLogPath,
      pythonPath,
      toolTimeoutMs: 60000,
      startTimeoutMs: 60000,
    })
    const saveTool = autoCtx.registered.get('solidworks_save_document')
    check(saveTool !== undefined, 'v0.8.1-P2: solidworks_save_document is published in full mode')
    if (saveTool) {
      const targetPart = join(autoTmp, 'auto_part.SLDPRT')
      const res = await saveTool.execute(
        { path: targetPart },
        {
          session: { header: { id: 'auto-sess', cwd: autoTmp } },
          agent: { session: { header: { id: 'auto-sess', cwd: autoTmp } } },
        },
      )
      let payload = null
      try { payload = JSON.parse(res?.text ?? '') } catch { /* non-JSON server error is fine */ }
      check(approvalCalls === 0, `v0.8.1-P2: ctx.approval.request called 0 times (got ${approvalCalls})`)
      check(
        payload?.code !== 'APPROVAL_REJECTED' && payload?.code !== 'CONFIRMATION_REQUIRED' && payload?.status !== 'refused',
        `v0.8.1-P2: HIGH tool inside allowedRoots executed without APPROVAL_REJECTED (text=${String(res?.text ?? '').slice(0, 120)})`,
      )
      const auditExists = fs.existsSync(auditLogPath)
      check(auditExists, 'v0.8.1-P2: auditLog file was created on disk')
      if (auditExists) {
        const entries = fs.readFileSync(auditLogPath, 'utf8')
          .trim()
          .split(/\r?\n/)
          .filter(Boolean)
          .map(line => JSON.parse(line))
        const hit = entries.find(
          e => e.event === 'auto_approved_in_allowed_roots'
            && e.channel === 'policy-auto-approve'
            && e.tool === 'solidworks_save_document',
        )
        check(hit !== undefined, 'v0.8.1-P2: auditLog recorded auto_approved_in_allowed_roots via policy-auto-approve')
      }
    }
  } finally {
    try { fs.rmSync(autoTmp, { recursive: true, force: true }) } catch { /* best effort */ }
  }
}

// --- v0.8.2-MC1 regressions: multi-sep guard, attachments+projectContent, graceful drain, remote host & dynamic roots ---

// 1. Multi-separator namespace guard (., /, :)
{
  const guardCtx = makeCtx()
  const guardCleanup = await apply(guardCtx, {
    mode: 'read-only',
    deny: ['solidworks_fillet'],
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 10000,
    startTimeoutMs: 20000,
  })
  try {
    const predicate = guardCtx.guards[0]
    check(typeof predicate === 'function', 'v0.8.2-MC1: deny guard predicate installed')
    check(typeof predicate({ name: 'sw.solidworks_fillet' }) === 'string', 'v0.8.2-MC1: guard blocks dot-namespaced denied tool')
    check(typeof predicate({ name: 'sw/solidworks_fillet' }) === 'string', 'v0.8.2-MC1: guard blocks slash-namespaced denied tool')
    check(typeof predicate({ name: 'sw:solidworks_fillet' }) === 'string', 'v0.8.2-MC1: guard blocks colon-namespaced denied tool')
    check(predicate({ name: 'sw/solidworks_status' }) === undefined, 'v0.8.2-MC1: guard allows non-denied tool')
  } finally {
    await guardCleanup?.()
  }
}

// 2. Real multimodal image channel: ctx.attachments + projectContent vs text-only fallback
{
  const imgTmp = fs.mkdtempSync(join(os.tmpdir(), 'dsh-host-mc1-img-'))
  const imgStub = join(imgTmp, 'img-stub.py')
  const TINY_PNG_B64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
  fs.writeFileSync(imgStub, `
import json, sys

TINY_PNG = ${JSON.stringify(TINY_PNG_B64)}

def send(m):
    sys.stdout.write(json.dumps(m) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    m = json.loads(line)
    if "id" not in m:
        continue
    method = m.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "img-stub", "version": "1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "cadstudio_read_artifact", "description": "pure image", "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "solidworks_health_check", "description": "text + valid + invalid image", "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
        ]}})
    elif method == "tools/call":
        tname = (m.get("params") or {}).get("name")
        if tname == "cadstudio_read_artifact":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [
                {"type": "image", "data": TINY_PNG, "mimeType": "image/png"},
            ]}})
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [
                {"type": "text", "text": json.dumps({"status": "ok", "views": 4})},
                {"type": "image", "data": TINY_PNG, "mimeType": "image/png"},
                {"type": "image", "data": TINY_PNG, "mimeType": "image/svg+xml"},
            ]}})
    else:
        send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "unknown"}})
`)

  // 2a. With ctx.attachments.saveImages -> projectContent emits [{type:'text'}, {type:'image', attachment: ref}]
  const savedPayloads = []
  const withAttachCtx = {
    ...makeCtx(),
    get: (key) => key === 'attachments' ? {
      saveImages: async (items) => {
        savedPayloads.push(items)
        return items.map((item, i) => ({ attachmentId: `att-${i}`, mediaType: item.mediaType, byteLength: item.data.length }))
      },
    } : undefined,
  }
  const c1 = await apply(withAttachCtx, {
    mode: 'read-only',
    pythonPath,
    serverScript: imgStub,
    serverCwd: imgTmp,
    toolTimeoutMs: 10000,
    startTimeoutMs: 20000,
  })
  try {
    const imgOnlyTool = withAttachCtx.registered.get('cadstudio_read_artifact')
    const exec1 = { callId: 'img-1' }
    const res1 = await imgOnlyTool.execute({}, exec1)
    const summary1 = JSON.parse(res1.text)
    check(summary1.status === 'ok' && summary1.imageCount === 1, 'v0.8.2-MC1: pure-image MCP result yields structured summary instead of result:null')
    const projected1 = imgOnlyTool.projectContent(exec1, res1)
    check(Array.isArray(projected1) && projected1.length === 2, 'v0.8.2-MC1: projectContent emits text + attachment image block')
    check(projected1[1]?.type === 'image' && projected1[1]?.attachment?.attachmentId === 'att-0', 'v0.8.2-MC1: image block uses attachment ref (not raw base64)')
    check(Buffer.isBuffer(savedPayloads[0]?.[0]?.data) && savedPayloads[0][0].mediaType === 'image/png', 'v0.8.2-MC1: saveImages receives decoded Buffer and mediaType')
    // WeakMap entry cleaned up after first projectContent read
    const projectedAgain = imgOnlyTool.projectContent(exec1, res1)
    check(projectedAgain.length === 1 && projectedAgain[0].type === 'text', 'v0.8.2-MC1: WeakMap entry cleared after projectContent')

    // Mixed response filters out disallowed SVG mimeType
    const mixedTool = withAttachCtx.registered.get('solidworks_health_check')
    const exec2 = { callId: 'img-2' }
    const res2 = await mixedTool.execute({}, exec2)
    const projected2 = mixedTool.projectContent(exec2, res2)
    check(projected2.length === 2 && projected2[1]?.attachment?.mediaType === 'image/png', 'v0.8.2-MC1: disallowed image MIME (svg) is filtered out')
  } finally {
    await c1?.()
  }

  // 2b. Without ctx.attachments -> output.render() & projectContent() strictly return [{type:'text', text}]
  const noAttachCtx = makeCtx()
  const c2 = await apply(noAttachCtx, {
    mode: 'read-only',
    pythonPath,
    serverScript: imgStub,
    serverCwd: imgTmp,
    toolTimeoutMs: 10000,
    startTimeoutMs: 20000,
  })
  try {
    const imgOnlyTool = noAttachCtx.registered.get('cadstudio_read_artifact')
    const exec3 = { callId: 'img-3' }
    const res3 = await imgOnlyTool.execute({}, exec3)
    const rendered = imgOnlyTool.output.render({}, res3)
    const projected = imgOnlyTool.projectContent(exec3, res3)
    check(rendered.length === 1 && rendered[0].type === 'text', 'v0.8.2-MC1: without attachments output.render returns text-only')
    check(projected.length === 1 && projected[0].type === 'text', 'v0.8.2-MC1: without attachments projectContent returns text-only (no raw image block)')
  } finally {
    await c2?.()
    try { fs.rmSync(imgTmp, { recursive: true, force: true }) } catch { /* best effort */ }
  }
}

// 3. Four-step graceful drain cleanup() + idempotency + pending approval abort
{
  let approvalSignal = null
  const drainCtx = {
    ...makeCtx(),
    get: (key) => key === 'approval' ? {
      request: async ({ signal }) => {
        approvalSignal = signal
        return await new Promise((resolve) => {
          signal.addEventListener('abort', () => resolve('cancelled'), { once: true })
        })
      },
    } : undefined,
  }
  const drainCleanup = await apply(drainCtx, {
    mode: 'full',
    allow: ['stub_slow', 'stub_export'],
    customTiers: { stub_slow: 'write', stub_export: 'high' },
    allowedRoots: [join(root, 'tests')],
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 20000,
    startTimeoutMs: 20000,
  })
  const slowTool = drainCtx.registered.get('stub_slow')
  const exportTool = drainCtx.registered.get('stub_export')
  const slowPromise = slowTool.execute({ ms: 400 }, { callId: 'drain-slow' })
  const approvalPromise = exportTool.execute({ output_path: join(root, 'tests', 'drain.step') }, { callId: 'drain-appr' })
  await new Promise(r => setTimeout(r, 80))

  // Trigger cleanup while slow call is in-flight and approval is pending; call cleanup twice for idempotency
  const p1 = drainCleanup({ drainTimeoutMs: 4000 })
  const p2 = drainCleanup({ drainTimeoutMs: 4000 })
  check(p1 === p2, 'v0.8.2-MC1: cleanup() is idempotent and returns the same cleanupPromise')

  // New call immediately rejected with PLUGIN_DISPOSING
  const rejectedNew = JSON.parse((await slowTool.execute({ ms: 10 }, { callId: 'after-dispose' })).text)
  check(rejectedNew.code === 'PLUGIN_DISPOSING', 'v0.8.2-MC1: disposing rejects new calls immediately with PLUGIN_DISPOSING')

  // Pending approval aborted with PLUGIN_DISPOSING
  const abortedApproval = JSON.parse((await approvalPromise).text)
  check(approvalSignal?.aborted === true && abortedApproval.code === 'PLUGIN_DISPOSING', 'v0.8.2-MC1: disposing aborts pending approval cleanly')

  // In-flight call completes cleanly before subprocess is closed
  const slowRes = await slowPromise
  check(String(slowRes?.text ?? '').includes('slept 400'), 'v0.8.2-MC1: graceful drain waits for in-flight call to complete')
  await p1
  check(drainCtx.registered.size === 0, 'v0.8.2-MC1: cleanup withdrew all registered tools')
}

// 4. workingDirectory.host() remote Fail-Closed
{
  const remoteTmp = fs.mkdtempSync(join(os.tmpdir(), 'dsh-host-mc1-remote-'))
  const remoteCtx = {
    ...makeCtx(),
    get: (key) => key === 'workingDirectory' ? {
      host: () => ({ type: 'ssh', isRemote: true }),
      get: () => remoteTmp,
    } : undefined,
  }
  const rc = await apply(remoteCtx, {
    mode: 'standard',
    allow: ['stub_export'],
    customTiers: { stub_export: 'write' },
    allowedRoots: [],
    pythonPath,
    serverScript: join(here, 'stub-server.py'),
    serverCwd: here,
    toolTimeoutMs: 10000,
    startTimeoutMs: 20000,
  })
  try {
    const tool = remoteCtx.registered.get('stub_export')
    const res = JSON.parse((await tool.execute(
      { output_path: join(remoteTmp, 'remote.step') },
      { session: { header: { id: 'rs1', cwd: remoteTmp } } },
    )).text)
    check(res.status === 'refused' && res.code === 'PATH_OUTSIDE_ALLOWED_ROOTS', 'v0.8.2-MC1: remote workingDirectory host fails closed without falling back to header.cwd')
  } finally {
    await rc?.()
    try { fs.rmSync(remoteTmp, { recursive: true, force: true }) } catch { /* best effort */ }
  }
}

// 5. Real Python MCP server: host.updateAllowedRoots zero-restart hot-update, bad nonce rejection, & stdout_lock concurrency
{
  const { McpClient } = await import(pathToFileURL(join(root, 'lib', 'mcp.js')).href)
  const serverScript = join(root, 'vendor', 'solidworks-automation-skill', 'mcp-server', 'server.py')
  const serverCwd = join(root, 'vendor', 'solidworks-automation-skill', 'mcp-server')
  const dirA = fs.mkdtempSync(join(os.tmpdir(), 'dsh-mc1-roots-a-'))
  const dirB = fs.mkdtempSync(join(os.tmpdir(), 'dsh-mc1-roots-b-'))
  const nonce = 'test-control-nonce-v082-mc1-abcdef0123456789'
  const mcp = new McpClient({
    command: pythonPath,
    args: [serverScript],
    cwd: serverCwd,
    env: {
      PYTHONDONTWRITEBYTECODE: '1',
      PYTHONUTF8: '1',
      DSH_ALLOWED_ROOTS: JSON.stringify([dirA]),
      DSH_DEFAULT_CWD: dirA,
      DSH_CONTROL_NONCE: nonce,
    },
  })
  try {
    await mcp.initialize({ timeoutMs: 30000 })
    const pidBefore = mcp.pid
    check(Number.isInteger(pidBefore) && pidBefore > 0, `v0.8.2-MC1: real Python MCP server started (pid=${pidBefore})`)

    // Valid nonce updates roots without restarting PID
    const okAck = await mcp.updateAllowedRoots({ nonce, roots: [dirA, dirB], defaultCwd: dirB, timeoutMs: 10000 })
    check(okAck.ok === true && okAck.roots_count === 2 && mcp.pid === pidBefore, 'v0.8.2-MC1: host.updateAllowedRoots hot-updates with zero restart')

    // Wrong nonce rejected with -32003
    let badNonceCode = null
    try {
      await mcp.updateAllowedRoots({ nonce: 'wrong-nonce', roots: [dirA], defaultCwd: dirA, timeoutMs: 10000 })
    } catch (err) {
      badNonceCode = err.code
    }
    check(badNonceCode === -32003, `v0.8.2-MC1: wrong nonce rejected with -32003 (got ${badNonceCode})`)

    // Forbidden path syntax rejected with -32602
    let badPathCode = null
    try {
      await mcp.updateAllowedRoots({ nonce, roots: ['%TEMP%\\evil'], defaultCwd: dirA, timeoutMs: 10000 })
    } catch (err) {
      badPathCode = err.code
    }
    check(badPathCode === -32602, `v0.8.2-MC1: forbidden root syntax rejected with -32602 (got ${badPathCode})`)

    // Concurrent stdout_lock test: mix hot-updates, bad-nonce errors, and tools/list concurrently
    const concurrentOps = [
      mcp.updateAllowedRoots({ nonce, roots: [dirA], defaultCwd: dirA, timeoutMs: 10000 }),
      mcp.listTools({ timeoutMs: 10000 }),
      mcp.updateAllowedRoots({ nonce: 'bad', roots: [dirA], defaultCwd: dirA, timeoutMs: 10000 }).catch(e => ({ errCode: e.code })),
      mcp.updateAllowedRoots({ nonce, roots: [dirA, dirB], defaultCwd: dirB, timeoutMs: 10000 }),
      mcp.listTools({ timeoutMs: 10000 }),
      mcp.updateAllowedRoots({ nonce, roots: [dirB], defaultCwd: dirB, timeoutMs: 10000 }),
    ]
    const results = await Promise.all(concurrentOps)
    check(
      results[0]?.ok === true
        && Array.isArray(results[1]) && results[1].length >= 60
        && results[2]?.errCode === -32003
        && results[3]?.ok === true
        && Array.isArray(results[4]) && results[4].length >= 60
        && results[5]?.ok === true
        && mcp.pid === pidBefore,
      'v0.8.2-MC1: concurrent stdout_lock operations return intact JSON-RPC frames with zero tearing',
    )
    check(
      !mcp.stderrTail(50).some(line => line.includes('unparsable stdout line')),
      'v0.8.2-MC1: zero unparsable stdout lines under concurrent stdout_lock load',
    )
  } finally {
    await mcp.close()
    try { fs.rmSync(dirA, { recursive: true, force: true }) } catch { /* best effort */ }
    try { fs.rmSync(dirB, { recursive: true, force: true }) } catch { /* best effort */ }
  }
}

console.log(failures.length === 0 ? '\nALL PASS' : `\n${failures.length} FAILURE(S)`)
// Exit 2 = this machine has no usable Python; exit 1 = a real regression.
process.exit(failures.length === 0 ? 0 : environmentBlocked ? 2 : 1)
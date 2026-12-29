/**
 * dsh-solidworks — DSH host plugin that exposes SolidWorks CAD tools.
 *
 * Shape of the plugin: the DSH host loads this module (cordis plugin), it
 * discovers a Python interpreter, starts the bundled SolidWorks MCP server as a
 * child process over stdio, lists its tools, and re-publishes them as DSH tools
 * behind a risk policy. Every call is audited; nothing is auto-approved.
 *
 * Failure philosophy: a broken environment must never take the DSH host down.
 * When discovery or startup fails the plugin logs, publishes a single
 * `solidworks_status` tool that explains exactly what is missing, and returns.
 */

import { randomBytes } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

import { discover, formatSetupCommand } from './discover.js';
import { McpClient, McpError } from './mcp.js';
import { Policy, auditTarget, classify, digest, canonicalArgs, isPathInside } from './policy.js';
import { unwrapParams, wrapArgs } from './schema.js';
import { validateSchema } from './validate.js';

export const name = 'dsh-solidworks';

/**
 * Cordis services this plugin consumes.
 */
export const inject = ['tools'];

/**
 * Cordis 4 refuses `ctx.solidworks = ...` unless the plugin declares the same
 * service in `provide`; without it `apply()` throws
 * `cannot set property "solidworks" without provide` and the whole entry fails
 * to activate (BUG-0001).
 */
export const provide = ['solidworks'];

/**
 * D-12: Declare native Schemastery Config when running inside DSH so GUI/schema
 * inspection recognizes plugin settings, while gracefully degrading to undefined
 * in standalone offline environments without @deepseek-ai/schemastery.
 */
let _schemasteryConfig;
try {
  const { default: z } = await import('@deepseek-ai/schemastery');
  if (z && typeof z.object === 'function') {
    _schemasteryConfig = z.object({
      mode: z.union(['read-only', 'standard', 'full']).default('read-only').description('Policy ceiling mode (read-only | standard | full)'),
      allow: z.array(z.string()).default([]).description('Explicitly allowed tool names'),
      deny: z.array(z.string()).default([]).description('Explicitly denied tool names'),
      allowedRoots: z.array(z.string()).default([]).description('Allowed workspace root directories for CAD file access'),
      toolTimeoutMs: z.number().default(300_000).description('Per-tool execution timeout (ms)'),
      startTimeoutMs: z.number().default(60_000).description('MCP subprocess startup timeout (ms)'),
      grantTtlMs: z.number().default(300_000).description('Human approval grant TTL (ms)'),
      challengeTtlMs: z.number().default(120_000).description('Human approval challenge TTL (ms)'),
      maxChallenges: z.number().default(512).description('Maximum in-memory pending approval challenges'),
      pythonPath: z.string().description('Optional explicit Python interpreter path'),
      serverScript: z.string().description('Optional custom SolidWorks MCP server.py path'),
      serverCwd: z.string().description('Optional custom server working directory'),
      toolPrefix: z.string().default('').description('Optional tool name prefix'),
      auditLog: z.string().description('Optional JSONL audit log file path'),
      deferNonCoreTools: z.boolean().default(false).description('Attach deferLoading: true to non-core tools for DSH 0.3.0+ hosts'),
      autoApproveHighInAllowedRoots: z.boolean().default(false).description('Auto-approve allowlisted HIGH-risk tools within explicit allowedRoots when mode is full'),
    });
  }
} catch {
  // Standalone Node execution without DSH @deepseek-ai/schemastery installed.
}
export const Config = _schemasteryConfig;

const PLUGIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
let pluginVersion = '0.3.1';
try {
  const pkg = JSON.parse(readFileSync(path.join(PLUGIN_ROOT, 'package.json'), 'utf8'));
  if (pkg?.version) pluginVersion = pkg.version;
} catch {
  // fallback to release baseline
}
export const version = pluginVersion;
const PLUGIN_VERSION = pluginVersion;

export const DEFAULTS = Object.freeze({
  mode: 'read-only',
  allow: [],
  deny: [],
  allowedRoots: [],
  grantTtlMs: 300_000,
  challengeTtlMs: 120_000,
  toolTimeoutMs: 300_000,
  startTimeoutMs: 60_000,
  auditLog: null,
  maxChallenges: 512,
  pythonPath: null,
  serverScript: null,
  serverCwd: null,
  toolPrefix: '',
  customTiers: {},
  deferNonCoreTools: false,
  autoApproveHighInAllowedRoots: false,
});

export const CORE_EAGER_TOOLS = Object.freeze(new Set([
  'solidworks_status',
  'solidworks_confirm',
  'solidworks_setup_runtime',
  'solidworks_health_check',
  'solidworks_connect',
  'solidworks_get_window_context',
  'solidworks_recover',
  'solidworks_execute_feature_graph',
  'solidworks_compile_feature_graph',
  'solidworks_list_industrial_templates',
  'solidworks_extract_brep_graph',
  'solidworks_review_active',
]));

function clampTimeout(value, defaultMs, minMs = 1_000, maxMs = 600_000) {
  const num = Number(value);
  if (!Number.isFinite(num)) return defaultMs;
  return Math.max(minMs, Math.min(maxMs, Math.floor(num)));
}

function normaliseConfig(raw) {
  const config = { ...DEFAULTS, ...(raw ?? {}) };
  config.allow = asStringArray(config.allow);
  config.deny = asStringArray(config.deny);
  config.allowedRoots = asStringArray(config.allowedRoots);
  config.customTiers = (raw?.customTiers && typeof raw.customTiers === 'object') ? raw.customTiers : {};
  if (!['read-only', 'standard', 'full'].includes(config.mode)) config.mode = DEFAULTS.mode;
  config.toolTimeoutMs = clampTimeout(config.toolTimeoutMs, DEFAULTS.toolTimeoutMs, 1_000, 600_000);
  config.startTimeoutMs = clampTimeout(config.startTimeoutMs, DEFAULTS.startTimeoutMs, 1_000, 300_000);
  const cap = Number(config.maxChallenges);
  config.maxChallenges = Number.isInteger(cap) && cap > 0 && cap <= 10_000 ? cap : DEFAULTS.maxChallenges;
  config.deferNonCoreTools = Boolean(config.deferNonCoreTools);
  config.autoApproveHighInAllowedRoots = config.autoApproveHighInAllowedRoots === true;
  return config;
}

function asStringArray(value) {
  if (Array.isArray(value)) return value.filter(item => typeof item === 'string' && item.trim() !== '').map(item => item.trim());
  if (typeof value === 'string' && value.trim() !== '') return value.split(',').map(item => item.trim()).filter(Boolean);
  return [];
}

export const auditState = { written: 0, failures: 0, preservedInMemory: 0, lastError: null };

function syncAuditState(policy) {
  auditState.written = policy.auditState.written;
  auditState.failures = policy.auditState.failures;
  auditState.preservedInMemory = policy.auditState.preservedInMemory;
  auditState.lastError = policy.auditState.lastError;
}

function audit(policy, row) {
  policy.recordAudit(row);
  syncAuditState(policy);
}

const MAX_RENDERED_IMAGES = 4;
const MAX_IMAGE_BASE64_BYTES = 512 * 1024;
const ALLOWED_IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp']);
const pendingContentBlocks = new WeakMap();

const OUTPUT = Object.freeze({
  schema: {
    type: 'object',
    additionalProperties: false,
    properties: { text: { type: 'string' } },
    required: ['text'],
  },
  render: (_args, value) => [{ type: 'text', text: String(value?.text ?? '') }],
});

/**
 * Business-level outcome for auditing.
 *
 * MCP's `isError` only reflects transport failures / uncaught exceptions. Business
 * failures (permission refused, partial success, saved=false) are returned as normal
 * text with `payload.status`. Auditing on `isError` alone therefore records every
 * business failure as success (BUG-009).
 */
export function businessOutcome(result) {
  if (result?.isError) return false;
  const texts = (result?.content ?? [])
    .filter(part => part?.type === 'text' && typeof part.text === 'string')
    .map(part => part.text);
  const text = texts.join('\n').trim();
  if (text === '') return true;
  try {
    const payload = JSON.parse(text);
    if (payload && typeof payload.status === 'string') {
      const status = payload.status.toLowerCase();
      if (status === 'ok' || status === 'success' || status === 'completed' || status === 'healed') {
        return true;
      }
      if (status === 'warn' || status === 'review_required') {
        return payload.success !== false;
      }
      return false;
    }
    if (payload && typeof payload.success === 'boolean') return payload.success;
  } catch {
    // Non-JSON payload (Markdown rendering): keep the transport-level verdict.
  }
  return true;
}

function out(payload) {
  return { text: typeof payload === 'string' ? payload : JSON.stringify(payload) };
}

export async function apply(ctx, rawConfig) {
  const config = normaliseConfig(rawConfig);
  const policy = new Policy({
    mode: config.mode,
    allow: config.allow,
    deny: config.deny,
    grantTtlMs: config.grantTtlMs,
    challengeTtlMs: config.challengeTtlMs,
    allowedRoots: config.allowedRoots,
    customTiers: config.customTiers,
    auditLog: config.auditLog,
    maxChallenges: config.maxChallenges,
    autoApproveHighInAllowedRoots: config.autoApproveHighInAllowedRoots,
    now: config.now ?? Date.now,
  });

  let client = null;
  let activeControlNonce = null;
  let supportsDynamicRoots = true;
  let ready = null;
  let discoveredEnv = null;
  let activeRootsSignature = null;
  let syncLock = Promise.resolve();
  /** Calls currently on the wire against `client` (C-LIFE-02). */
  let inflightCalls = 0;
  const inflightDrainResolvers = new Set();
  let disposing = false;
  let cleanupPromise = null;
  const teardownAbortController = new AbortController();
  let activeSetupChild = null;
  let providedSolidworksService = false;
  let environmentReport = { state: 'pending' };
  let startupError = null;
  let toolCount = 0;
  const inFlightCallIds = new Set();
  const registered = [];
  const publishedServerTools = new Set();
  let setupInFlight = false;
  const disposers = [];
  const toolWrapping = new Map();
  const toolParams = new Map();

  function notifyInflightDrained() {
    if (inflightCalls === 0 && inflightDrainResolvers.size > 0) {
      for (const resolve of inflightDrainResolvers) resolve();
      inflightDrainResolvers.clear();
    }
  }

  function resolveApprovalService() {
    try {
      const svc = typeof ctx?.get === 'function' ? ctx.get('approval') : ctx?.approval;
      return svc && typeof svc.request === 'function' ? svc : null;
    } catch {
      return null;
    }
  }

  function resolveAttachmentsService() {
    try {
      const svc = typeof ctx?.get === 'function' ? ctx.get('attachments') : ctx?.attachments;
      return svc && typeof svc.saveImages === 'function' ? svc : null;
    } catch {
      return null;
    }
  }

  async function modelSupportsImageInput(exec, sess) {
    try {
      const llmSvc = typeof ctx?.get === 'function' ? ctx.get('llm') : ctx?.llm;
      if (typeof llmSvc?.resolveModelInfo !== 'function') return true;
      const pickStr = (...vals) => {
        for (const v of vals) {
          if (typeof v === 'string' && v.trim() !== '') return v.trim();
        }
        return null;
      };
      const provider = pickStr(
        exec?.provider,
        exec?.model?.provider,
        exec?.agent?.provider,
        exec?.agent?.model?.provider,
        sess?.header?.provider,
        sess?.provider,
        sess?.model?.provider,
        ctx?.agent?.provider,
        ctx?.agent?.session?.header?.provider,
      );
      const model = pickStr(
        exec?.modelId,
        typeof exec?.model === 'string' ? exec.model : null,
        exec?.model?.id,
        exec?.model?.model,
        exec?.agent?.modelId,
        typeof exec?.agent?.model === 'string' ? exec.agent.model : null,
        exec?.agent?.model?.id,
        exec?.agent?.model?.model,
        sess?.header?.model,
        sess?.modelId,
        typeof sess?.model === 'string' ? sess.model : null,
        sess?.model?.id,
        sess?.model?.model,
        ctx?.agent?.session?.header?.model,
      );
      if (!provider || !model) return true;
      const info = await Promise.resolve(llmSvc.resolveModelInfo(provider, model));
      if (info && Array.isArray(info.inputModalities)) {
        return info.inputModalities.some(
          m => typeof m === 'string' && m.trim().toLowerCase() === 'image',
        );
      }
      return true;
    } catch {
      return true;
    }
  }

  function statusReport() {
    syncAuditState(policy);
    const hasApprovalSvc = Boolean(resolveApprovalService());
    return {
      plugin: { name, version: PLUGIN_VERSION, root: PLUGIN_ROOT },
      policy: {
        mode: policy.mode,
        registeredTools: registered.length,
        pendingGrants: policy.pendingGrants(),
        pendingChallenges: policy.pendingChallenges(),
        approvalChannel: hasApprovalSvc ? 'dsh-user-approval (interactive UI)' : 'unavailable (fail-closed)',
        autoApproveHighInAllowedRoots: config.autoApproveHighInAllowedRoots,
      },
      audit: {
        configured: Boolean(config.auditLog),
        written: auditState.written,
        failures: auditState.failures,
        preservedInMemory: auditState.preservedInMemory,
        lastError: auditState.lastError,
      },
      environment: environmentReport,
      connection: client?.running
        ? { running: true, tools: toolCount }
        : { running: false, error: startupError?.message ?? null, stderr: client?.stderrTail(10) ?? [] },
    };
  }

  const publish = async definition => {
    try {
      const dispose = await Promise.resolve(ctx?.tools?.register?.(definition));
      registered.push(definition.name);
      if (typeof dispose === 'function') disposers.push(dispose);
      return dispose;
    } catch (regErr) {
      if (Object.prototype.hasOwnProperty.call(definition, 'deferLoading')) {
        const { deferLoading: _stripped, ...fallbackDef } = definition;
        try {
          const dispose = await Promise.resolve(ctx?.tools?.register?.(fallbackDef));
          registered.push(fallbackDef.name);
          if (typeof dispose === 'function') disposers.push(dispose);
          ctx?.logger?.warn?.(`dsh-solidworks: host rejected deferLoading for ${definition.name}; retried without deferLoading`);
          return dispose;
        } catch (retryErr) {
          const err = retryErr instanceof Error ? retryErr : new Error(String(retryErr));
          err.code = err.code ?? 'TOOL_REGISTRATION_FAILED';
          err._fatalRegistration = true;
          throw err;
        }
      }
      const err = regErr instanceof Error ? regErr : new Error(String(regErr));
      err.code = err.code ?? 'TOOL_REGISTRATION_FAILED';
      err._fatalRegistration = true;
      throw err;
    }
  };

  const prefix = config.toolPrefix || '';
  const publicName = raw => `${prefix}${raw}`;

  const cleanup = ({ drainTimeoutMs = 5_000, killTimeoutMs = 2_500 } = {}) => {
    if (cleanupPromise) return cleanupPromise;
    cleanupPromise = (async () => {
      // Step 1: 停新请求并中止等待中的审批与 setup 子进程
      disposing = true;
      try { teardownAbortController.abort(new Error('PLUGIN_DISPOSING')); } catch { /* ignore */ }
      if (activeSetupChild && activeSetupChild.exitCode === null) {
        try { activeSetupChild.kill(); } catch { /* ignore */ }
      }
      activeSetupChild = null;

      // Step 2: 撤销已注册工具、护栏与 solidworks 服务
      for (const dispose of disposers.splice(0)) {
        try { dispose(); } catch { /* ignore */ }
      }
      registered.length = 0;
      publishedServerTools.clear();
      toolWrapping.clear();
      toolParams.clear();
      inFlightCallIds.clear();
      if (providedSolidworksService && ctx && typeof ctx === 'object') {
        providedSolidworksService = false;
        if (typeof ctx.set === 'function') {
          try { ctx.set('solidworks', undefined); } catch { /* ignore */ }
        } else if (typeof ctx.provide !== 'function') {
          try { delete ctx.solidworks; } catch { /* ignore */ }
        }
      }

      // Step 3: 带上限等待 ready、syncLock 与在途调用排空
      const deadline = Date.now() + Math.max(0, Number(drainTimeoutMs) || 0);
      const waitBounded = async (promise, maxMs) => {
        if (!promise || maxMs <= 0) return;
        await Promise.race([
          Promise.resolve(promise).catch(() => {}),
          new Promise(resolve => {
            const t = setTimeout(resolve, maxMs);
            t.unref?.();
          }),
        ]);
      };
      await waitBounded(ready, Math.min(2_000, Math.max(0, deadline - Date.now())));
      await waitBounded(syncLock, Math.max(0, deadline - Date.now()));

      let timedOut = false;
      if (inflightCalls > 0) {
        const remaining = Math.max(0, deadline - Date.now());
        if (remaining > 0) {
          await new Promise(resolve => {
            let done = false;
            const finish = () => {
              if (done) return;
              done = true;
              clearTimeout(timer);
              inflightDrainResolvers.delete(finish);
              resolve();
            };
            const timer = setTimeout(() => {
              timedOut = inflightCalls > 0;
              finish();
            }, remaining);
            timer.unref?.();
            inflightDrainResolvers.add(finish);
            if (inflightCalls === 0) finish();
          });
        } else {
          timedOut = inflightCalls > 0;
        }
      }

      // Step 4: 优雅关闭 MCP 子进程（超时才强杀）
      const activeClient = client;
      client = null;
      activeControlNonce = null;
      await activeClient?.close?.({ timeoutMs: killTimeoutMs, cancelPending: timedOut });
    })();
    return cleanupPromise;
  };

  // BUG-001: 先确保 `solidworks` 服务在宿主正确声明且无类型/跨Fiber冲突，再注册工具
  const serviceValue = Object.freeze({
    getPendingChallenge: (challengeId) => policy.getChallenge(challengeId),
    listPendingChallenges: () => policy.listChallenges(),
    status: () => statusReport(),
  });
  if (ctx && typeof ctx === 'object') {
    if (typeof ctx.provide === 'function') {
      const propDef = ctx.reflect?.props?.solidworks;
      if (propDef && propDef.type !== 'service') {
        throw new Error(`property "solidworks" is already declared as ${propDef.type}`);
      }
      const existing = typeof ctx.get === 'function'
        ? ctx.get('solidworks')
        : ctx.reflect?.get?.('solidworks');
      if (existing === undefined) {
        ctx.provide('solidworks', serviceValue);
        providedSolidworksService = true;
      }
    } else if (ctx.solidworks === undefined) {
      ctx.solidworks = serviceValue;
      providedSolidworksService = true;
    }
  }

  try {
  // ---- meta tools: always available, even when the server is down ---------
  await publish({
    name: publicName('solidworks_status'),
    description: '查看 SolidWorks 插件当前健康状态与连接诊断（包含运行环境、CAD 服务连接状态、安全策略模式与最后一次错误）。当 CAD 建模遇到问题时首选调用本工具排查。\n\n[risk: read]',
    parameters: { type: 'object', properties: {}, additionalProperties: false },
    output: OUTPUT,
    execute: async () => out(statusReport()),
  });

  await publish({
    name: publicName('solidworks_confirm'),
    description: '高危审批状态说明接口（已禁用 AI 自确认）。在 DSH 宿主中调用高危工具时，将直接触发宿主交互式人类审批弹窗 (ctx.approval)；AI 不可通过此工具自我签发或核销授权。\n\n[risk: read]',
    parameters: {
      type: 'object',
      properties: {
        challengeId: { type: 'string', description: '审批挑战标识符（仅用于诊断提示）。' },
        ticket: { type: 'string', description: '已废弃：不再接受命令行或磁盘自签凭证。' },
        tool: { type: 'string', description: '申请审批的工具名称。' },
        args: { type: 'object', description: '参数对象。', additionalProperties: true },
        reason: { type: 'string', description: '操作说明。' },
      },
      required: [],
      additionalProperties: false,
    },
    output: OUTPUT,
    execute: async (args = {}, exec) => {
      const tool = String(args?.tool ?? '').trim() || 'solidworks_confirm';
      const challengeId = String(args?.challengeId ?? '');
      const sessId = resolveSessionId(exec);
      audit(policy, {
        event: 'confirm_rejected',
        tool,
        challengeId: challengeId || null,
        code: 'SELF_APPROVAL_PROHIBITED',
        digest: digest(canonicalArgs(args)),
        message: 'AI self-confirmation via solidworks_confirm is disabled; human approval must come from DSH Host UI (ctx.approval).',
        session: sessId,
      });
      return out({
        status: 'refused',
        code: 'SELF_APPROVAL_PROHIBITED',
        tool: tool || null,
        challengeId: challengeId || null,
        message: '安全防护阻断：已禁用 solidworks_confirm 自确认与磁盘/CLI 伪审批流程。高危操作必须在受信任的 DSH 宿主人类审批界面 (ctx.approval) 逐次由人类点击允许。',
      });
    },
  });

  await publish({
    name: publicName('solidworks_setup_runtime'),
    description: '在 DSH 宿主内部一键配置或修复 Python 隔离虚拟环境 (.venv) 与运行时依赖。此操作受宿主交互式审批防护 (ctx.approval)，在用户批准后异步执行，绝不静默联网或修改系统 Python/PATH。\n\n[risk: high]',
    parameters: {
      type: 'object',
      properties: {
        timeoutMs: { type: 'integer', description: '安装最大超时毫秒数（范围 30000..300000，默认 180000）。' },
        mirror: { type: 'string', description: 'pip 镜像源策略：tsinghua（默认）、aliyun、official（禁用镜像加速）。' },
        optional: { type: 'boolean', description: '是否同时安装高级可选依赖（DFM/DXF 扩展）。' },
      },
      required: [],
      additionalProperties: false,
    },
    output: OUTPUT,
    execute: async (args = {}, exec) => {
      const sessId = resolveSessionId(exec);
      const sess = resolveSession(exec);
      const callId = exec?.callId ?? null;
      const started = Date.now();
      const rawName = 'solidworks_setup_runtime';
      const argDigest = digest(canonicalArgs(args));

      if (disposing) {
        return out({
          status: 'unavailable',
          code: 'PLUGIN_DISPOSING',
          tool: rawName,
          message: '插件正在卸载排空，已停止接受新的环境初始化请求。',
        });
      }

      if (setupInFlight) {
        audit(policy, {
          event: 'refused', tool: rawName, code: 'SETUP_ALREADY_RUNNING',
          digest: argDigest, session: sessId, challengeId: null,
        });
        return out({
          status: 'refused',
          code: 'SETUP_ALREADY_RUNNING',
          tool: rawName,
          message: '环境初始化或依赖安装正在后台执行中，请勿重复发起。',
        });
      }

      const approvalSvc = resolveApprovalService();
      if (!approvalSvc) {
        audit(policy, {
          event: 'refused', tool: rawName, code: 'APPROVAL_CHANNEL_UNAVAILABLE',
          digest: argDigest, session: sessId, challengeId: null,
        });
        const fallbackCmd = formatSetupCommand(PLUGIN_ROOT);
        return out({
          status: 'refused',
          code: 'APPROVAL_CHANNEL_UNAVAILABLE',
          tool: rawName,
          message: `solidworks_setup_runtime 为高危环境配置工具，必须在交互式 DSH 宿主审批通道 (ctx.approval) 确认。当前环境不可用。请在终端手动执行: ${fallbackCmd}`,
          fallbackCommand: fallbackCmd,
        });
      }

      const setupSignal = exec?.signal
        ? AbortSignal.any([exec.signal, teardownAbortController.signal])
        : teardownAbortController.signal;
      let outcome;
      try {
        outcome = await approvalSvc.request({
          agent: exec?.agent ?? (sess ? { session: sess } : undefined),
          toolName: publicName(rawName),
          callId: callId ?? `setup-${Date.now()}`,
          reason: '初始化或修复本插件隔离的 Python 依赖运行环境 (.venv)。仅修改本插件本地目录，不修改系统 Python。',
          displayReason: {
            en: 'Set up or repair the isolated Python virtual environment (.venv) and dependencies for dsh-solidworks.',
            zh: '初始化或修复 SolidWorks CAD 插件专用的 Python 隔离运行环境 (.venv) 与依赖。',
          },
          signal: setupSignal,
        });
      } catch (apprErr) {
        outcome = teardownAbortController.signal.aborted ? 'disposing' : 'error';
      }

      if (disposing || teardownAbortController.signal.aborted) {
        return out({
          status: 'unavailable',
          code: 'PLUGIN_DISPOSING',
          tool: rawName,
          message: '插件正在卸载，已中止等待中的环境初始化审批。',
        });
      }

      if (outcome !== 'allowed-once') {
        const code = outcome === 'rejected' ? 'APPROVAL_REJECTED' : 'APPROVAL_UNAVAILABLE';
        audit(policy, {
          event: 'refused', tool: rawName, code,
          digest: argDigest, session: sessId, challengeId: null,
        });
        const fallbackCmd = formatSetupCommand(PLUGIN_ROOT);
        return out({
          status: 'refused',
          code,
          tool: rawName,
          message: `环境初始化未获得人类操作员许可 (宿主状态: ${String(outcome)})。若需手动配置，请运行: ${fallbackCmd}`,
          fallbackCommand: fallbackCmd,
        });
      }

      setupInFlight = true;
      const timeoutMs = Math.max(30_000, Math.min(300_000, Number(args?.timeoutMs) || 180_000));
      const logDir = path.join(PLUGIN_ROOT, 'logs');
      try { mkdirSync(logDir, { recursive: true }); } catch {}
      const logFile = path.join(logDir, `setup-runtime-${Date.now()}.log`);

      const setupScript = path.join(PLUGIN_ROOT, 'scripts', 'setup.js');
      const childArgs = [setupScript, '--no-profile'];
      if (args?.optional) childArgs.push('--optional');
      if (args?.mirror === 'aliyun') childArgs.push('--aliyun');
      else if (args?.mirror === 'official') childArgs.push('--official');

      let runResult;
      const createdVenvDir = path.join(PLUGIN_ROOT, '.venv');
      const venvExistedBefore = existsSync(createdVenvDir);

      try {
        runResult = await new Promise((resolve) => {
          let stdout = '';
          let stderr = '';
          let settled = false;

          const child = spawn(process.execPath, childArgs, {
            cwd: PLUGIN_ROOT,
            shell: false,
            windowsHide: true,
            env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
          });
          activeSetupChild = child;
          if (disposing) {
            try { child.kill(); } catch {}
          }

          const timer = setTimeout(() => {
            if (!settled) {
              settled = true;
              if (activeSetupChild === child) activeSetupChild = null;
              try { child.kill(); } catch {}
              resolve({ code: 1, stdout, stderr: `${stderr}\n[TIMEOUT] solidworks_setup_runtime timed out after ${timeoutMs}ms` });
            }
          }, timeoutMs);
          timer.unref?.();

          child.stdout?.on('data', (d) => { stdout += d.toString(); });
          child.stderr?.on('data', (d) => { stderr += d.toString(); });
          child.on('close', (code) => {
            if (activeSetupChild === child) activeSetupChild = null;
            if (!settled) {
              settled = true;
              clearTimeout(timer);
              resolve({ code: code ?? 1, stdout, stderr });
            }
          });
          child.on('error', (err) => {
            if (activeSetupChild === child) activeSetupChild = null;
            if (!settled) {
              settled = true;
              clearTimeout(timer);
              resolve({ code: 1, stdout, stderr: `${stderr}\n${err.message}` });
            }
          });
        });

        const fullLog = `STDOUT:\n${runResult.stdout}\nSTDERR:\n${runResult.stderr}\n`;
        try { writeFileSync(logFile, fullLog, 'utf8'); } catch {}

        if (disposing) {
          return out({
            status: 'unavailable',
            tool: rawName,
            code: 'PLUGIN_DISPOSING',
            message: '插件正在卸载，已跳过环境初始化后续热加载与工具注册。',
            logFile,
          });
        }

        if (runResult.code !== 0) {
          if (!venvExistedBefore && existsSync(createdVenvDir)) {
            try { rmSync(createdVenvDir, { recursive: true, force: true }); } catch {}
          }
          const fallbackCmd = formatSetupCommand(PLUGIN_ROOT);
          audit(policy, {
            event: 'execution_failed_after_approval', tool: rawName, risk: 'high',
            code: 'SETUP_EXECUTION_FAILED', digest: argDigest, session: sessId,
            ms: Date.now() - started,
          });
          return out({
            status: 'failed',
            code: 'SETUP_EXECUTION_FAILED',
            tool: rawName,
            message: `环境初始化执行失败 (exit code: ${runResult.code})。日志已写入: ${logFile}。请在终端手动执行排查: ${fallbackCmd}`,
            fallbackCommand: fallbackCmd,
            logFile,
          });
        }

        // 成功：触发热加载与工具发现
        const hotReloadRes = await discoverAndPublishServerTools();
        audit(policy, {
          event: 'call', tool: rawName, risk: 'high', ok: true, granted: true,
          digest: argDigest, ms: Date.now() - started, session: sessId,
        });

        return out({
          status: 'ok',
          tool: rawName,
          message: 'Python 隔离环境及核心依赖安装成功！已热加载 CAD 工具。',
          toolsPublished: hotReloadRes?.serverPublished ?? 0,
          totalTools: toolCount,
          logFile,
        });
      } finally {
        setupInFlight = false;
      }
    },
  });

  function resolveSession(exec) {
    return exec?.agent?.session ?? exec?.session ?? null;
  }

  function resolveSessionId(exec) {
    try {
      const sess = resolveSession(exec);
      return sess?.header?.id ?? ctx?.agent?.session?.header?.id ?? null;
    } catch {
      return null;
    }
  }

  function isRemoteHostInfo(hostInfo) {
    if (hostInfo === null || hostInfo === undefined) return false;
    const isExplicitLocalLabel = (label) => {
      if (typeof label !== 'string') return false;
      const norm = label.trim().toLowerCase();
      return norm === 'local' || norm === 'localhost' || norm === '127.0.0.1' || norm === '::1';
    };
    if (typeof hostInfo === 'string') {
      const trimmed = hostInfo.trim();
      if (trimmed === '') return false;
      return !isExplicitLocalLabel(trimmed);
    }
    if (typeof hostInfo === 'object') {
      if (hostInfo.isRemote === true || hostInfo.remote === true) return true;
      const rawId = typeof hostInfo.id === 'string' ? hostInfo.id.trim() : '';
      const rawTags = [hostInfo.type, hostInfo.kind, hostInfo.mode, hostInfo.host]
        .filter(v => typeof v === 'string' && v.trim() !== '')
        .map(v => v.trim());

      const hasNonLocalId = rawId !== '' && !isExplicitLocalLabel(rawId);
      const hasNonLocalTag = rawTags.some(t => !isExplicitLocalLabel(t));

      if (hostInfo.isRemote === false || hostInfo.remote === false) {
        return hasNonLocalId || hasNonLocalTag;
      }
      if (hasNonLocalId) return true;
      if (hasNonLocalTag) return true;

      const hasExplicitLocalMarker =
        hostInfo.isLocal === true
        || hostInfo.local === true
        || (rawId !== '' && isExplicitLocalLabel(rawId))
        || (rawTags.length > 0 && rawTags.every(t => isExplicitLocalLabel(t)));
      if (hasExplicitLocalMarker) return false;

      // Fail-Closed：未知非空对象且不含显式本地标记 -> 视作远端宿主
      return true;
    }
    return true;
  }

  function dedupeResolvedPaths(items) {
    const outList = [];
    const seen = new Set();
    for (const item of items) {
      if (typeof item !== 'string' || item.trim() === '') continue;
      const resolved = path.resolve(item.trim());
      const key = process.platform === 'win32' ? resolved.toLowerCase() : resolved;
      if (!seen.has(key)) {
        seen.add(key);
        outList.push(resolved);
      }
    }
    return outList;
  }

  async function resolveSessionRoots(exec) {
    const sess = resolveSession(exec);
    let hostKind = null;
    try {
      const wdService = typeof ctx?.get === 'function' ? ctx.get('workingDirectory') : ctx?.workingDirectory;
      if (sess && typeof wdService?.host === 'function') {
        const hostInfo = await Promise.resolve(wdService.host(sess));
        if (hostInfo !== null && hostInfo !== undefined) {
          hostKind = typeof hostInfo === 'string'
            ? hostInfo
            : String(hostInfo?.type ?? hostInfo?.kind ?? hostInfo?.mode ?? hostInfo?.host ?? hostInfo?.id ?? (hostInfo?.isRemote ? 'remote' : 'unknown'));
          if (isRemoteHostInfo(hostInfo)) {
            // Fail-Closed：远端宿主路径严禁当作本地 Windows 路径放行，且不回退 sess.header.cwd
            return { primaryCwd: null, sessionRoots: [], remoteHostRejected: true, hostKind };
          }
        }
      }
      if (sess && typeof wdService?.get === 'function') {
        const rawDir = await Promise.resolve(wdService.get(sess));
        if (typeof rawDir === 'string' && rawDir.trim() !== '') {
          const resolved = path.resolve(rawDir.trim());
          return { primaryCwd: resolved, sessionRoots: [resolved], remoteHostRejected: false, hostKind };
        }
        if (Array.isArray(rawDir)) {
          const roots = dedupeResolvedPaths(rawDir);
          if (roots.length > 0) {
            return { primaryCwd: roots[0], sessionRoots: roots, remoteHostRejected: false, hostKind };
          }
        }
        if (rawDir && typeof rawDir === 'object') {
          const candidates = [];
          const primaryRaw = rawDir.primary ?? rawDir.cwd ?? null;
          if (typeof primaryRaw === 'string' && primaryRaw.trim() !== '') candidates.push(primaryRaw);
          for (const key of ['roots', 'directories', 'folders']) {
            if (Array.isArray(rawDir[key])) {
              for (const entry of rawDir[key]) {
                if (typeof entry === 'string') candidates.push(entry);
                else if (entry && typeof entry.path === 'string') candidates.push(entry.path);
              }
            }
          }
          const roots = dedupeResolvedPaths(candidates);
          if (roots.length > 0) {
            return { primaryCwd: roots[0], sessionRoots: roots, remoteHostRejected: false, hostKind };
          }
        }
      }
    } catch {
      // ignore and fall back to local session header cwd
    }
    try {
      const candidates = [];
      const rawCwd = sess?.header?.cwd ?? ctx?.agent?.session?.header?.cwd ?? null;
      if (typeof rawCwd === 'string' && rawCwd.trim() !== '') candidates.push(rawCwd);
      if (Array.isArray(sess?.header?.workspaceRoots)) {
        candidates.push(...sess.header.workspaceRoots);
      }
      const roots = dedupeResolvedPaths(candidates);
      return { primaryCwd: roots[0] ?? null, sessionRoots: roots, remoteHostRejected: false, hostKind };
    } catch {
      return { primaryCwd: null, sessionRoots: [], remoteHostRejected: false, hostKind };
    }
  }

  function sessionCwd() {
    try {
      const rawCwd = ctx?.agent?.session?.header?.cwd ?? null;
      return (typeof rawCwd === 'string' && rawCwd.trim() !== '') ? path.resolve(rawCwd.trim()) : null;
    } catch {
      return null;
    }
  }

  function computeEffectiveRootsAndCwd(resolvedRoots) {
    const primaryCwd = resolvedRoots?.primaryCwd ?? null;
    const sessionRoots = Array.isArray(resolvedRoots?.sessionRoots) ? resolvedRoots.sessionRoots : [];
    const remoteHostRejected = Boolean(resolvedRoots?.remoteHostRejected);

    if (config.allowedRoots.length > 0) {
      const effectiveRoots = [...config.allowedRoots];
      let defaultCwd = config.allowedRoots[0] || '';
      if (!remoteHostRejected && primaryCwd) {
        const insideConfigured = effectiveRoots.some(root => isPathInside(primaryCwd, root));
        if (insideConfigured) defaultCwd = primaryCwd;
      }
      return { effectiveRoots, defaultCwd };
    }
    if (remoteHostRejected) {
      return { effectiveRoots: [], defaultCwd: '' };
    }
    return {
      effectiveRoots: [...sessionRoots],
      defaultCwd: primaryCwd || '',
    };
  }

  async function startClientWithRoots(found, effectiveRoots, defaultCwd) {
    const controlNonce = randomBytes(32).toString('hex');
    const nextClient = new McpClient({
      command: found.python.command,
      args: [...found.python.args, found.serverScript],
      cwd: found.serverCwd,
      env: {
        PYTHONUTF8: '1',
        PYTHONDONTWRITEBYTECODE: '1',
        // 同步策略模式与禁止在只读模式下启动 SolidWorks 的标志给 Python 服务（BUG-004）。
        DSH_POLICY_MODE: config.mode,
        DSH_ALLOW_LAUNCH_SW: config.mode === 'read-only' ? '0' : '1',
        PYTHONIOENCODING: 'utf-8',
        // BUG-0016: Synchronize effective allowed roots and session CWD with Python.
        // Never fall back silently to host process.cwd() when unknown: use [] -> fail-closed.
        DSH_ALLOWED_ROOTS: JSON.stringify(effectiveRoots),
        DSH_DEFAULT_CWD: defaultCwd || '',
        DSH_CONTROL_NONCE: controlNonce,
      },
      logger: ctx?.logger,
    });
    await nextClient.initialize({ clientName: name, clientVersion: PLUGIN_VERSION, timeoutMs: config.startTimeoutMs });
    nextClient._dshControlNonce = controlNonce;
    return nextClient;
  }

  async function ensureClientSynced(resolvedRoots, { excludeSelf = false } = {}) {
    if (disposing || !discoveredEnv || !discoveredEnv.ok) return;
    const { effectiveRoots, defaultCwd } = computeEffectiveRootsAndCwd(resolvedRoots);
    // P1-1: 当某无目录或远端会话算出的 effectiveRoots 为空且已有活跃共享 client 时，
    // 严禁下发 host.updateAllowedRoots({ roots: [] }) 或重启共享子进程清空其他会话白名单；
    // 策略层已对该会话所有路径工具 Fail-Closed 拦截。
    if (effectiveRoots.length === 0 && client?.running) return;
    const nextSignature = JSON.stringify({ roots: effectiveRoots, cwd: defaultCwd });
    if (client?.running && nextSignature === activeRootsSignature) return;

    const prevLock = syncLock;
    let release;
    syncLock = new Promise(resolve => { release = resolve; });
    await prevLock;
    try {
      if (disposing) return;
      if (effectiveRoots.length === 0 && client?.running) return;
      if (client?.running && nextSignature === activeRootsSignature) return;

      // 优先经 host.updateAllowedRoots 热更新，零子进程重启（保留进程内账本与 STA 会话）
      if (client?.running && supportsDynamicRoots && activeControlNonce) {
        try {
          const ack = await client.updateAllowedRoots({
            nonce: activeControlNonce,
            roots: effectiveRoots,
            defaultCwd,
            timeoutMs: 5_000,
          });
          if (ack && ack.ok === true) {
            activeRootsSignature = nextSignature;
            return;
          }
        } catch (hotErr) {
          if (hotErr instanceof McpError && hotErr.code === -32601) {
            // 旧服务端或测试桩不支持 host.updateAllowedRoots，标记后回退至空闲重启
            supportsDynamicRoots = false;
            ctx?.logger?.debug?.('dsh-solidworks: server does not support host.updateAllowedRoots (-32601); falling back to idle restart');
          } else {
            throw hotErr;
          }
        }
      }

      if (disposing) return;

      // C-LIFE-02: the MCP client is shared by every DSH session in this host, so a
      // fallback restart triggered by session B must never tear down a call that
      // session A has in flight. Defer the swap instead.
      if (Math.max(0, inflightCalls - (excludeSelf ? 1 : 0)) > 0) {
        ctx?.logger?.debug?.('dsh-solidworks: deferring server re-sync, a call is in flight on the current client');
        return;
      }

      const oldClient = client;
      const nextClient = await startClientWithRoots(discoveredEnv, effectiveRoots, defaultCwd);
      if (disposing) {
        await nextClient.close().catch(() => {});
        return;
      }
      client = nextClient;
      activeControlNonce = nextClient._dshControlNonce ?? null;
      supportsDynamicRoots = true;
      activeRootsSignature = nextSignature;
      if (oldClient && oldClient !== nextClient) {
        try { await oldClient.close(); } catch { /* ignore */ }
      }
    } finally {
      release();
    }
  }

  async function discoverAndPublishServerTools() {
    if (disposing) return { ok: false, code: 'PLUGIN_DISPOSING', message: 'Plugin is disposing' };
    const found = await discover({ pluginRoot: PLUGIN_ROOT, config, env: process.env, logger: ctx?.logger });
    if (disposing) return { ok: false, code: 'PLUGIN_DISPOSING', message: 'Plugin is disposing' };
    if (!found.ok) {
      environmentReport = { state: 'error', code: found.code, message: found.message, notes: found.notes };
      startupError = new Error(found.message);
      ctx?.logger?.warn?.(`dsh-solidworks: ${found.message}`);
      return { ok: false, message: found.message };
    }
    discoveredEnv = found;
    const comDegraded = found.python?.comDeps === false;
    environmentReport = {
      state: 'ok',
      ...(comDegraded ? {
        degraded: true,
        degradedReason: 'Missing optional COM dependency (comtypes); basic pywin32 COM works, Motion typelib tools may degrade.',
      } : {}),
      python: found.python,
      serverScript: found.serverScript,
      serverCwd: found.serverCwd,
      notes: found.notes,
    };

    const bootCwd = sessionCwd();
    const effectiveRoots = config.allowedRoots.length > 0
      ? config.allowedRoots
      : (bootCwd ? [bootCwd] : []);
    const defaultCwd = bootCwd || config.allowedRoots[0] || '';
    activeRootsSignature = JSON.stringify({ roots: effectiveRoots, cwd: defaultCwd });

    try {
      if (disposing) return { ok: false, code: 'PLUGIN_DISPOSING', message: 'Plugin is disposing' };
      const oldClient = client;
      const nextClient = await startClientWithRoots(found, effectiveRoots, defaultCwd);
      if (disposing) {
        await nextClient.close().catch(() => {});
        return { ok: false, code: 'PLUGIN_DISPOSING', message: 'Plugin is disposing' };
      }
      client = nextClient;
      activeControlNonce = nextClient._dshControlNonce ?? null;
      supportsDynamicRoots = true;
      if (oldClient && oldClient !== client) {
        try { await oldClient.close(); } catch {}
      }
      startupError = null;
      const tools = await client.listTools({ timeoutMs: config.startTimeoutMs });
      if (disposing) {
        const orphanClient = client;
        client = null;
        activeControlNonce = null;
        await orphanClient?.close?.().catch(() => {});
        return { ok: false, code: 'PLUGIN_DISPOSING', message: 'Plugin is disposing' };
      }
      toolCount = tools.length;
      let serverPublished = 0;
      for (const tool of tools) {
        if (disposing) break;
        if (!tool?.name) continue;
        if (!policy.registerable(tool.name)) continue;
        const shape = unwrapParams(tool.inputSchema);
        toolWrapping.set(tool.name, shape.wrapped);
        toolParams.set(tool.name, shape.schema);
        if (!publishedServerTools.has(tool.name)) {
          const def = {
            name: publicName(tool.name),
            description: describe(tool, policy),
            parameters: normaliseSchema(shape.schema),
            output: OUTPUT,
            timeoutMs: config.toolTimeoutMs,
            execute: makeExecutor(tool.name),
            projectContent(exec, result) {
              let blocks;
              if (exec && typeof exec === 'object') {
                blocks = pendingContentBlocks.get(exec);
                if (blocks !== undefined) {
                  pendingContentBlocks.delete(exec);
                }
              }
              if (result?.isError === true) {
                return undefined;
              }
              if (Array.isArray(blocks) && blocks.length > 0) {
                return blocks;
              }
              return undefined;
            },
          };
          if (config.deferNonCoreTools === true && !CORE_EAGER_TOOLS.has(tool.name)) {
            def.deferLoading = true;
          }
          await publish(def);
          publishedServerTools.add(tool.name);
          serverPublished += 1;
        }
      }
      const withheld = tools.length - serverPublished;
      ctx?.logger?.info?.(`dsh-solidworks: ${toolCount} tools from server, ${serverPublished} published under "${policy.mode}" policy${withheld > 0 ? ` (${withheld} withheld)` : ''}`);
      return { ok: true, serverPublished, toolCount };
    } catch (error) {
      startupError = error;
      environmentReport = { ...environmentReport, state: 'error', code: error.code ?? 'STARTUP_FAILED', message: error.message };
      if (error?._fatalRegistration) {
        ctx?.logger?.error?.(`dsh-solidworks: tool registration failed: ${error.message}`);
        await cleanup();
        throw error;
      }
      ctx?.logger?.warn?.(`dsh-solidworks: server startup failed: ${error.message}`);
      const activeClient = client;
      client = null;
      await activeClient?.close?.();
      return { ok: false, error };
    }
  }

  // ---- discovery + server startup ----------------------------------------
  ready = (async () => {
    await discoverAndPublishServerTools();
  })();

  // ---- call path ---------------------------------------------------------
  function makeExecutor(rawName) {
    return async (args = {}, exec) => {
      if (disposing) {
        return out({
          status: 'unavailable',
          tool: rawName,
          code: 'PLUGIN_DISPOSING',
          message: `dsh-solidworks is disposing and no longer accepting calls to ${rawName}.`,
        });
      }
      const signal = exec?.signal;
      const started = Date.now();
      const sess = resolveSession(exec);
      const resolvedRoots = await resolveSessionRoots(exec);
      const sessCwd = resolvedRoots.primaryCwd;
      const sessId = resolveSessionId(exec);
      const callId = exec?.callId ?? null;
      const argDigest = digest(canonicalArgs(args));

      // BUG-003 / BUG-0023: 在进入策略、路径或 COM 前严格校验 Schema（未知键、必填、类型、范围、嵌套对象）。
      const paramSchema = toolParams.get(rawName);
      const validation = validateSchema(paramSchema, args);
      if (!validation.ok) {
        audit(policy, {
          event: 'refused', tool: rawName, code: validation.code,
          digest: argDigest, session: sessId, challengeId: null,
        });
        return out({
          status: 'refused',
          tool: rawName,
          code: validation.code,
          message: `Invalid parameter(s) for ${rawName} (${validation.message}). The call was not forwarded to the CAD server.`,
        });
      }

      let decision = policy.evaluate(rawName, args, {
        sessionCwd: sessCwd,
        sessionRoots: resolvedRoots.sessionRoots,
        remoteHostRejected: resolvedRoots.remoteHostRejected,
        sessionId: sessId,
        callId,
        skipAudit: true,
      });
      let approvedChallengeId = null;

      if (!decision.allowed && decision.code === 'CONFIRMATION_REQUIRED') {
        const approvalSvc = resolveApprovalService();
        const ch = decision.challenge;
        approvedChallengeId = ch?.challengeId ?? null;

        if (!approvalSvc) {
          if (approvedChallengeId) {
            policy.rejectChallenge(approvedChallengeId, {
              code: 'APPROVAL_CHANNEL_UNAVAILABLE',
              reason: 'No trusted interactive DSH host approval channel (ctx.approval)',
              sessionId: sessId,
            });
          }
          audit(policy, {
            event: 'refused', tool: rawName, code: 'APPROVAL_CHANNEL_UNAVAILABLE',
            digest: argDigest, session: sessId, challengeId: approvedChallengeId,
          });
          return out({
            status: 'refused',
            tool: rawName,
            code: 'APPROVAL_CHANNEL_UNAVAILABLE',
            challengeId: approvedChallengeId,
            message: `${rawName} is high-risk and requires interactive human UI approval (ctx.approval), which is unavailable in this execution environment. Failing closed.`,
          });
        }

        const flightKey = callId ? `${sessId ?? ''}\u0000${callId}` : null;
        if (flightKey && inFlightCallIds.has(flightKey)) {
          audit(policy, {
            event: 'refused', tool: rawName, code: 'APPROVAL_REPLAY',
            digest: argDigest, session: sessId, challengeId: approvedChallengeId,
          });
          return out({
            status: 'refused',
            tool: rawName,
            code: 'APPROVAL_REPLAY',
            message: `Concurrent or replayed approval request detected for callId "${callId}". Failing closed.`,
          });
        }
        if (flightKey) inFlightCallIds.add(flightKey);

        const targetLabel = auditTarget(args) || rawName;
        const ttlAbort = new AbortController();
        const ttlTimer = setTimeout(() => ttlAbort.abort(new Error('CHALLENGE_EXPIRED')), config.challengeTtlMs);
        ttlTimer.unref?.();
        const signalList = [ttlAbort.signal, teardownAbortController.signal];
        if (signal) signalList.push(signal);
        const combinedSignal = AbortSignal.any(signalList);

        let outcome = 'unavailable';
        try {
          audit(policy, {
            event: 'approval_requested',
            tool: rawName,
            challengeId: approvedChallengeId,
            channel: 'dsh-user-approval',
            target: targetLabel,
            digest: argDigest,
            session: sessId,
            callId,
          });
          outcome = await approvalSvc.request({
            agent: exec?.agent ?? (sess ? { session: sess } : undefined),
            toolName: publicName(rawName),
            callId: callId ?? approvedChallengeId,
            reason: `Allow high-risk CAD operation ${rawName} on ${targetLabel} (digest ${argDigest})`,
            displayReason: {
              en: `Allow high-risk SolidWorks operation "${rawName}" (target: ${targetLabel}, digest: ${argDigest})?`,
              zh: `是否允许执行高危 SolidWorks 操作 "${rawName}"（目标: ${targetLabel}，参数摘要: ${argDigest}）？`,
            },
            signal: combinedSignal,
          });
        } catch {
          outcome = teardownAbortController.signal.aborted
            ? 'disposing'
            : (ttlAbort.signal.aborted ? 'expired' : (signal?.aborted ? 'cancelled' : 'unavailable'));
        } finally {
          clearTimeout(ttlTimer);
          if (flightKey) inFlightCallIds.delete(flightKey);
        }

        if (disposing || teardownAbortController.signal.aborted) {
          policy.rejectChallenge(approvedChallengeId, { code: 'PLUGIN_DISPOSING', reason: 'Plugin is disposing', sessionId: sessId });
          audit(policy, {
            event: 'refused', tool: rawName, code: 'PLUGIN_DISPOSING',
            digest: argDigest, session: sessId, challengeId: approvedChallengeId,
          });
          return out({
            status: 'unavailable',
            tool: rawName,
            code: 'PLUGIN_DISPOSING',
            challengeId: approvedChallengeId,
            message: `Plugin is disposing; aborted pending approval for ${rawName}.`,
          });
        }

        if (ttlAbort.signal.aborted && outcome !== 'allowed-once') {
          policy.rejectChallenge(approvedChallengeId, { code: 'CHALLENGE_EXPIRED', reason: 'Approval timed out', sessionId: sessId });
          audit(policy, {
            event: 'refused', tool: rawName, code: 'CHALLENGE_EXPIRED',
            digest: argDigest, session: sessId, challengeId: approvedChallengeId,
          });
          return out({
            status: 'refused',
            tool: rawName,
            code: 'CHALLENGE_EXPIRED',
            challengeId: approvedChallengeId,
            message: `Approval request for ${rawName} expired before confirmation.`,
          });
        }

        if (outcome !== 'allowed-once') {
          const code = outcome === 'rejected'
            ? 'APPROVAL_REJECTED'
            : (outcome === 'cancelled' ? 'APPROVAL_CANCELLED' : 'APPROVAL_CHANNEL_UNAVAILABLE');
          policy.rejectChallenge(approvedChallengeId, {
            code,
            reason: `Host approval returned "${String(outcome)}"`,
            sessionId: sessId,
          });
          audit(policy, {
            event: 'refused', tool: rawName, code,
            channel: 'dsh-user-approval', outcome: String(outcome),
            digest: argDigest, session: sessId, challengeId: approvedChallengeId,
          });
          return out({
            status: 'refused',
            tool: rawName,
            code,
            challengeId: approvedChallengeId,
            message: `${rawName} was not approved by the human operator (host outcome: ${String(outcome)}).`,
          });
        }

        const currentRoots = await resolveSessionRoots(exec);
        const currentCwd = currentRoots.primaryCwd;
        const consumed = policy.consumeChallengeAndGrant(approvedChallengeId, rawName, args, {
          sessionId: resolveSessionId(exec),
          sessionCwd: currentCwd,
          callId,
          channel: 'dsh-user-approval',
          outcome,
        });
        if (!consumed.ok) {
          audit(policy, {
            event: 'refused', tool: rawName, code: consumed.code,
            digest: argDigest, session: sessId, challengeId: approvedChallengeId,
          });
          return out({
            status: 'refused',
            tool: rawName,
            code: consumed.code,
            challengeId: approvedChallengeId,
            message: consumed.message,
          });
        }

        audit(policy, {
          event: 'confirm_granted',
          tool: rawName,
          challengeId: approvedChallengeId,
          channel: 'dsh-user-approval',
          outcome: 'allowed-once',
          digest: consumed.digest,
          scope: consumed.grant.scope,
          session: sessId,
          callId,
        });

        decision = policy.evaluate(rawName, args, {
          sessionCwd: currentCwd,
          sessionRoots: currentRoots.sessionRoots,
          remoteHostRejected: currentRoots.remoteHostRejected,
          sessionId: sessId,
          callId,
          skipAudit: true,
        });
      }

      if (!decision.allowed) {
        audit(policy, {
          event: 'refused', tool: rawName, code: decision.code,
          digest: argDigest, session: sessId,
          challengeId: decision.challenge?.challengeId ?? approvedChallengeId ?? null,
        });
        return out({
          status: 'refused',
          tool: rawName,
          code: decision.code,
          message: decision.reason,
        });
      }

      if (decision.autoApproved === true) {
        audit(policy, {
          event: 'auto_approved_in_allowed_roots',
          tool: rawName,
          risk: decision.risk,
          code: decision.code ?? 'AUTO_APPROVED_IN_ALLOWED_ROOTS',
          channel: 'policy-auto-approve',
          target: auditTarget(args),
          digest: argDigest,
          session: sessId,
          callId,
        });
      }

      if (disposing) {
        return out({
          status: 'unavailable',
          tool: rawName,
          code: 'PLUGIN_DISPOSING',
          message: `dsh-solidworks is disposing and no longer accepting calls to ${rawName}.`,
        });
      }

      // C-EXEC-01: startup, the cross-session re-sync and the wire call share a
      // single error boundary. Before this, a spawn/initialize failure threw out
      // of execute() as a raw McpError and the host saw an unhandled tool
      // exception instead of a structured "unavailable" envelope - the exact
      // failure mode this module promises never to produce.
      inflightCalls += 1;
      try {
        try {
          await ready;
          if (!client && startupError) {
            if (decision.granted) {
              audit(policy, {
                event: 'execution_failed_after_approval',
                tool: rawName,
                risk: decision.risk,
                code: startupError?.code ?? 'SERVER_UNAVAILABLE',
                digest: argDigest,
                session: sessId,
              });
            }
            return out({
              status: 'unavailable',
              tool: rawName,
              code: startupError?.code ?? 'SERVER_UNAVAILABLE',
              message: startupError?.message ?? 'The SolidWorks MCP server is not running. Call solidworks_status for the diagnosis.',
              stderr: client?.stderrTail(10) ?? [],
            });
          }
          await ensureClientSynced(resolvedRoots, { excludeSelf: true });
          if (!client?.running) {
            if (decision.granted) {
              audit(policy, {
                event: 'execution_failed_after_approval',
                tool: rawName,
                risk: decision.risk,
                code: startupError?.code ?? 'SERVER_UNAVAILABLE',
                digest: argDigest,
                session: sessId,
              });
            }
            return out({
              status: 'unavailable',
              tool: rawName,
              code: startupError?.code ?? 'SERVER_UNAVAILABLE',
              message: startupError?.message ?? 'The SolidWorks MCP server is not running. Call solidworks_status for the diagnosis.',
              stderr: client?.stderrTail(10) ?? [],
            });
          }
        } catch (error) {
          if (error?._fatalRegistration) throw error;
          const code = error instanceof McpError ? error.code : (error?.code ?? 'CLIENT_SYNC_FAILED');
          if (decision.granted) {
            audit(policy, {
              event: 'execution_failed_after_approval',
              tool: rawName,
              risk: decision.risk,
              code,
              digest: argDigest,
              session: sessId,
            });
          }
          return out({
            status: 'unavailable',
            tool: rawName,
            code,
            message: `The SolidWorks MCP server could not be (re)started for this call: ${error?.message ?? String(error)}`,
            stderr: client?.stderrTail(10) ?? [],
          });
        }

        try {
          const effectiveArgs = decision.rewrittenArgs ?? args;
          const wireArgs = wrapArgs(toolWrapping.get(rawName) ?? false, effectiveArgs);
          const result = await client.callTool(rawName, wireArgs, { timeoutMs: config.toolTimeoutMs, signal });
          if (result.isError && decision.granted) {
            audit(policy, {
              event: 'execution_failed_after_approval',
              tool: rawName,
              risk: decision.risk,
              code: 'TOOL_REPORTED_ERROR',
              target: auditTarget(args),
              digest: digest(canonicalArgs(args)),
              ms: Date.now() - started,
              session: sessId,
            });
          } else {
            audit(policy, {
              event: 'call', tool: rawName, risk: decision.risk, ok: businessOutcome(result),
              granted: Boolean(decision.granted),
              target: auditTarget(args), digest: digest(canonicalArgs(args)), ms: Date.now() - started, session: sessId,
            });
          }
          const { textPayload, images } = extractResultMedia(result, rawName);
          const textOut = out(textPayload);
          if (images.length > 0 && exec && typeof exec === 'object') {
            const allowImages = await modelSupportsImageInput(exec, sess);
            const attachments = allowImages ? resolveAttachmentsService() : null;
            if (attachments) {
              try {
                const refs = await attachments.saveImages(
                  images.map(img => ({ data: Buffer.from(img.data, 'base64'), mediaType: img.mimeType })),
                );
                if (Array.isArray(refs) && refs.length > 0) {
                  const blocks = [
                    { type: 'text', text: textOut.text },
                    ...refs.filter(Boolean).map(ref => ({ type: 'image', attachment: ref })),
                  ];
                  pendingContentBlocks.set(exec, blocks);
                }
              } catch (attachErr) {
                ctx?.logger?.warn?.(`dsh-solidworks: attachments.saveImages failed for ${rawName}: ${attachErr?.message ?? String(attachErr)}`);
              }
            }
          }
          return textOut;
        } catch (error) {
          const code = error instanceof McpError ? error.code : 'TOOL_FAILED';
          audit(policy, {
            event: decision.granted ? 'execution_failed_after_approval' : 'error',
            tool: rawName, risk: decision.risk, code,
            digest: digest(canonicalArgs(args)), ms: Date.now() - started, session: sessId,
          });
          return out({
            status: 'failed', tool: rawName, code, message: error.message,
            sideEffects: 'unknown — the call may have started before the failure; inspect the document before retrying',
            stderr: client?.stderrTail(10) ?? [],
          });
        }
      } finally {
        // C-LIFE-02: held until the wire call settles, so a concurrent
        // cross-session sync can never close a client that still has work on it.
        inflightCalls -= 1;
        notifyInflightDrained();
      }
    };
  }

  // ---- defence in depth: refuse denied tools even if registered elsewhere --
  if (typeof ctx?.tools?.guard === 'function' && typeof ctx?.effect === 'function') {
    ctx.effect(() => ctx.tools.guard(exec => {
      const toolName = String(exec?.name ?? '');
      const withoutNs = toolName.split(/[./:]/).pop() || toolName;
      const bare = prefix && withoutNs.startsWith(prefix) ? withoutNs.slice(prefix.length) : withoutNs;
      if (config.deny.includes(bare)) return `dsh-solidworks: ${bare} is denied by the plugin configuration.`;
      return undefined;
    }), 'dsh-solidworks: deny guard');
  }

  if (typeof ctx?.effect === 'function') {
    ctx.effect(() => cleanup, 'dsh-solidworks: teardown');
  }

  try { await ready; } catch (error) {
    if (error?._fatalRegistration) throw error;
    ctx?.logger?.warn?.(`dsh-solidworks: startup task failed: ${error.message}`);
  }
  return cleanup;
  } catch (error) {
    await cleanup();
    throw error;
  }
}

function describe(tool, policy) {
  const base = String(tool.description ?? '').trim();
  // C-TIER-01: the badge must advertise the tier that will actually be enforced.
  // `customTiers` can escalate a known tool (e.g. treat a read as high-risk), and
  // the static table would then promise "risk: read" for a call that triggers an
  // approval prompt.
  const risk = policy ? policy.tierOf(tool.name) : classify(tool.name);
  const suffix = `[risk: ${risk}]`;
  return base ? `${base}\n\n${suffix}` : `${tool.name} ${suffix}`;
}

function normaliseSchema(schema) {
  if (!schema || typeof schema !== 'object') return { type: 'object', properties: {}, additionalProperties: false };
  const copy = JSON.parse(JSON.stringify(schema));
  if (!copy.type) copy.type = 'object';
  if (!copy.properties || typeof copy.properties !== 'object') copy.properties = {};

  function enforceStrictObjects(node) {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const item of node) enforceStrictObjects(item);
      return;
    }
    if ((node.type === 'object' || node.properties !== undefined) && node.additionalProperties === undefined) {
      node.additionalProperties = false;
    }
    if (node.properties && typeof node.properties === 'object') {
      for (const prop of Object.values(node.properties)) enforceStrictObjects(prop);
    }
    if (node.items && typeof node.items === 'object') enforceStrictObjects(node.items);
    if (node.$defs && typeof node.$defs === 'object') {
      for (const def of Object.values(node.$defs)) enforceStrictObjects(def);
    }
    if (node.definitions && typeof node.definitions === 'object') {
      for (const def of Object.values(node.definitions)) enforceStrictObjects(def);
    }
    for (const branchKey of ['anyOf', 'oneOf', 'allOf']) {
      if (Array.isArray(node[branchKey])) {
        for (const sub of node[branchKey]) enforceStrictObjects(sub);
      }
    }
  }

  enforceStrictObjects(copy);
  return copy;
}

function extractResultMedia(result, rawName) {
  if (result?.isError) {
    return { textPayload: renderResult(result, rawName), images: [] };
  }
  const content = Array.isArray(result?.content) ? result.content : [];
  const texts = content
    .filter(part => part?.type === 'text' && typeof part.text === 'string')
    .map(part => part.text);
  const text = texts.join('\n').trim();

  const images = [];
  for (const part of content) {
    if (images.length >= MAX_RENDERED_IMAGES) break;
    if (part?.type !== 'image' || typeof part.data !== 'string') continue;
    const mime = String(part.mimeType ?? '').trim().toLowerCase();
    if (!ALLOWED_IMAGE_MIMES.has(mime)) continue;
    if (part.data.length === 0 || part.data.length > MAX_IMAGE_BASE64_BYTES) continue;
    images.push({ data: part.data, mimeType: mime });
  }

  if (text === '' && images.length > 0) {
    return {
      textPayload: {
        status: 'ok',
        tool: rawName,
        imageCount: images.length,
        mimeTypes: images.map(img => img.mimeType),
      },
      images,
    };
  }
  return { textPayload: renderResult(result, rawName), images };
}

function renderResult(result, rawName) {
  const texts = (result.content ?? [])
    .filter(part => part?.type === 'text' && typeof part.text === 'string')
    .map(part => part.text);
  const text = texts.join('\n').trim();
  if (result.isError) {
    let extra = {};
    if (text.startsWith('{')) {
      try {
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === 'object' && typeof parsed.error_type === 'string') {
          extra = { error_type: parsed.error_type };
        }
      } catch {}
    }
    return { status: 'error', tool: rawName, message: text || 'The SolidWorks server reported an error with no message.', ...extra };
  }
  if (text === '') {
    return { status: 'ok', tool: rawName, result: result.structured ?? null };
  }
  return text;
}

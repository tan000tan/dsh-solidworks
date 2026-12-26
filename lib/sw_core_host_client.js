// Node.js persistent ACL Named Pipe client for native/SwCoreHost.
// Standalone module: does not alter lib/index.js default Python MCP path.

import { spawn, spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { existsSync } from 'node:fs';
import net from 'node:net';
import { resolve } from 'node:path';

const MAX_LINE_BYTES = 32 * 1024 * 1024;
const MAX_STDERR_BYTES = 64 * 1024;
const MAX_TIMED_OUT_IDS = 1024;

export class SwCoreHostRpcError extends Error {
  constructor(message, { code = -32000, errorCode = 'RPC_ERROR', data = null } = {}) {
    super(message);
    this.name = 'SwCoreHostRpcError';
    this.code = code;
    this.errorCode = errorCode;
    this.data = data;
  }
}

export class SwCoreHostClient {
  constructor(options = {}) {
    if (!options.exePath) {
      throw new Error('SwCoreHostClient requires options.exePath');
    }
    this.exePath = resolve(options.exePath);
    this.pipeName = options.pipeName || `dsh_sw_core_${process.pid}_${randomBytes(4).toString('hex')}`;
    this.parentPid = options.parentPid ?? process.pid;
    this.readyTimeoutMs = options.readyTimeoutMs ?? 10_000;
    this.requestTimeoutMs = options.requestTimeoutMs ?? 30_000;
    this.shutdownTimeoutMs = options.shutdownTimeoutMs ?? 2_500;
    this.env = options.env;

    this.child = null;
    this.socket = null;
    this.readyInfo = null;
    this.stderrChunks = [];
    this._stderrBytes = 0;

    this._nextId = 1;
    this._recvBuffer = '';
    this._queue = Promise.resolve();
    this._inFlight = null;
    this._timedOutIds = new Set();
    this._closed = false;
    this._started = false;
  }

  get pipePath() {
    return `\\\\.\\pipe\\${this.pipeName}`;
  }

  get pid() {
    return this.child ? this.child.pid : null;
  }

  get isConnected() {
    return Boolean(this.socket && !this.socket.destroyed && !this._closed);
  }

  async start() {
    if (this._started) return this.readyInfo;
    if (!existsSync(this.exePath)) {
      throw new Error(`SwCoreHost executable not found: ${this.exePath}`);
    }

    const args = ['--pipe', this.pipeName];
    if (this.parentPid && Number.isInteger(this.parentPid) && this.parentPid > 0) {
      args.push('--parent-pid', String(this.parentPid));
    }

    const spawnOpts = {
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    };
    if (this.env && typeof this.env === 'object') {
      spawnOpts.env = this.env;
    }

    const child = spawn(this.exePath, args, spawnOpts);
    if (child.stdout) child.stdout.setEncoding('utf8');
    if (child.stderr) child.stderr.setEncoding('utf8');
    this.child = child;
    this.stderrChunks = [];
    this._stderrBytes = 0;
    this._recvBuffer = '';
    this._timedOutIds.clear();
    this._closed = false;

    try {
      this.readyInfo = await this._waitForReady(child);
      await this._connectPipe();
      this._started = true;
      return this.readyInfo;
    } catch (err) {
      this._closed = true;
      this._started = false;
      if (this.socket) {
        try {
          this.socket.destroy();
        } catch {
        }
        this.socket = null;
      }
      this._forceKillChild();
      this.child = null;
      this.readyInfo = null;
      throw err;
    }
  }

  _appendStderr(text) {
    const str = typeof text === 'string' ? text : String(text ?? '');
    if (!str) return;
    let bytes = Buffer.byteLength(str, 'utf8');
    let chunk = str;
    if (bytes > MAX_STDERR_BYTES) {
      // Keep the tail bytes up to MAX_STDERR_BYTES
      chunk = Buffer.from(str, 'utf8').subarray(bytes - MAX_STDERR_BYTES).toString('utf8');
      this.stderrChunks = [chunk];
      this._stderrBytes = Buffer.byteLength(chunk, 'utf8');
      return;
    }
    this.stderrChunks.push(chunk);
    this._stderrBytes += bytes;
    while (this._stderrBytes > MAX_STDERR_BYTES && this.stderrChunks.length > 1) {
      const dropped = this.stderrChunks.shift();
      this._stderrBytes -= Buffer.byteLength(dropped, 'utf8');
    }
  }

  _recordTimedOutId(id) {
    if (this._timedOutIds.size >= MAX_TIMED_OUT_IDS) {
      const oldest = this._timedOutIds.values().next().value;
      this._timedOutIds.delete(oldest);
    }
    this._timedOutIds.add(id);
  }

  _waitForReady(child) {
    return new Promise((resolveReady, rejectReady) => {
      let settled = false;
      let stdoutBuf = '';

      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        this._forceKillChild();
        rejectReady(new Error(
          `Timed out waiting for SwCoreHost READY signal after ${this.readyTimeoutMs}ms. stderr=${this.stderrChunks.join('').trim()}`,
        ));
      }, this.readyTimeoutMs);

      const finishError = (err) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        rejectReady(err);
      };

      child.stderr.on('data', (chunk) => {
        this._appendStderr(typeof chunk === 'string' ? chunk : chunk.toString('utf8'));
      });

      child.stdout.on('data', (chunk) => {
        if (settled) return;
        stdoutBuf += typeof chunk === 'string' ? chunk : chunk.toString('utf8');
        let nlIdx = stdoutBuf.indexOf('\n');
        while (nlIdx >= 0) {
          const line = stdoutBuf.slice(0, nlIdx).replace(/\r$/, '');
          stdoutBuf = stdoutBuf.slice(nlIdx + 1);
          if (line.startsWith('READY ')) {
            settled = true;
            clearTimeout(timer);
            try {
              const info = JSON.parse(line.slice('READY '.length));
              resolveReady(info);
            } catch (parseErr) {
              rejectReady(new Error(`Invalid READY JSON from SwCoreHost: ${parseErr.message}`));
            }
            return;
          }
          nlIdx = stdoutBuf.indexOf('\n');
        }
      });

      child.once('error', (err) => finishError(new Error(`Failed to spawn SwCoreHost: ${err.message}`)));
      child.once('exit', (code, signal) => {
        if (!settled) {
          finishError(new Error(
            `SwCoreHost exited before READY (code=${code}, signal=${signal}). stderr=${this.stderrChunks.join('').trim()}`,
          ));
        }
        this._handleTransportClose(new Error(`SwCoreHost process exited (code=${code}, signal=${signal})`));
      });
    });
  }

  _connectPipe() {
    const deadline = Date.now() + this.readyTimeoutMs;

    const attempt = () => new Promise((resolveConn, rejectConn) => {
      const sock = net.createConnection(this.pipePath);
      sock.setEncoding('utf8');

      const onError = (err) => {
        sock.destroy();
        if (Date.now() < deadline && (err.code === 'ENOENT' || err.code === 'EPIPE' || err.code === 'EBUSY')) {
          setTimeout(() => {
            attempt().then(resolveConn, rejectConn);
          }, 25);
          return;
        }
        rejectConn(new Error(`Failed to connect to named pipe ${this.pipePath}: ${err.message}`));
      };

      sock.once('error', onError);
      sock.once('connect', () => {
        sock.removeListener('error', onError);
        this.socket = sock;
        this._attachSocketHandlers(sock);
        resolveConn();
      });
    });

    return attempt();
  }

  _attachSocketHandlers(sock) {
    const exceedsLineLimit = (str) => (
      str.length * 3 > MAX_LINE_BYTES && Buffer.byteLength(str, 'utf8') > MAX_LINE_BYTES
    );

    sock.on('data', (chunk) => {
      this._recvBuffer += chunk;
      let nlIdx = this._recvBuffer.indexOf('\n');
      while (nlIdx >= 0) {
        const line = this._recvBuffer.slice(0, nlIdx).replace(/\r$/, '');
        this._recvBuffer = this._recvBuffer.slice(nlIdx + 1);
        if (exceedsLineLimit(line)) {
          this._recvBuffer = '';
          const err = new Error(`SwCoreHost response line exceeded ${MAX_LINE_BYTES} byte limit`);
          this._handleTransportClose(err);
          sock.destroy(err);
          return;
        }
        if (line.length > 0) {
          this._handleResponseLine(line);
        }
        nlIdx = this._recvBuffer.indexOf('\n');
      }
      if (exceedsLineLimit(this._recvBuffer)) {
        this._recvBuffer = '';
        const err = new Error(`SwCoreHost response buffer exceeded ${MAX_LINE_BYTES} byte limit`);
        this._handleTransportClose(err);
        sock.destroy(err);
      }
    });

    sock.on('error', (err) => {
      this._handleTransportClose(new Error(`Named pipe socket error: ${err.message}`));
    });

    sock.on('close', () => {
      this._handleTransportClose(new Error('Named pipe closed'));
    });
  }

  _handleResponseLine(line) {
    let msg;
    try {
      msg = JSON.parse(line);
    } catch (err) {
      const active = this._inFlight;
      if (!active) return;
      this._inFlight = null;
      clearTimeout(active.timer);
      active.reject(new Error(`Invalid JSON response from SwCoreHost: ${err.message}`));
      return;
    }

    // Drop late responses from previously timed-out requests without disturbing the current in-flight request
    if (msg && msg.id !== undefined && msg.id !== null && this._timedOutIds.has(msg.id)) {
      this._timedOutIds.delete(msg.id);
      return;
    }

    const active = this._inFlight;
    if (!active) return;

    // For normal JSON-RPC requests, verify matching id; raw-line error tests accept id=null
    if (active.expectedId !== undefined && msg.id !== active.expectedId) {
      this._inFlight = null;
      clearTimeout(active.timer);
      active.reject(new Error(`Mismatched JSON-RPC response id: expected ${active.expectedId}, got ${msg.id}`));
      return;
    }

    this._inFlight = null;
    clearTimeout(active.timer);

    if (active.returnEnvelope) {
      active.resolve(msg);
      return;
    }

    if (msg.error) {
      const errObj = msg.error;
      const errCode = errObj.data && errObj.data.error_code ? errObj.data.error_code : 'RPC_ERROR';
      active.reject(new SwCoreHostRpcError(errObj.message || 'SwCoreHost RPC error', {
        code: errObj.code ?? -32000,
        errorCode: errCode,
        data: errObj.data ?? null,
      }));
      return;
    }

    active.resolve(msg.result);
  }

  _handleTransportClose(err) {
    this._recvBuffer = '';
    this._timedOutIds.clear();
    if (this._inFlight) {
      const active = this._inFlight;
      this._inFlight = null;
      clearTimeout(active.timer);
      active.reject(err);
    }
  }

  call(method, params = {}, options = {}) {
    if (typeof method !== 'string' || !method.trim()) {
      return Promise.reject(new Error('RPC method must be a non-empty string'));
    }
    const id = this._nextId++;
    const payload = JSON.stringify({
      jsonrpc: '2.0',
      id,
      method,
      params: params ?? {},
    });
    return this._enqueueRaw(payload, {
      expectedId: id,
      timeoutMs: options.timeoutMs ?? this.requestTimeoutMs,
      returnEnvelope: false,
    });
  }

  sendRawLine(rawLine, options = {}) {
    return this._enqueueRaw(String(rawLine), {
      expectedId: options.expectedId,
      timeoutMs: options.timeoutMs ?? this.requestTimeoutMs,
      returnEnvelope: true,
    });
  }

  _enqueueRaw(singleLine, { expectedId, timeoutMs, returnEnvelope }) {
    const task = () => this._sendNow(singleLine, { expectedId, timeoutMs, returnEnvelope });
    const next = this._queue.then(task, task);
    // Keep queue alive even when an individual RPC rejects
    this._queue = next.catch(() => {});
    return next;
  }

  _sendNow(singleLine, { expectedId, timeoutMs, returnEnvelope }) {
    if (!this.isConnected) {
      return Promise.reject(new Error('SwCoreHostClient is not connected'));
    }

    return new Promise((resolveReq, rejectReq) => {
      const timer = setTimeout(() => {
        if (this._inFlight && this._inFlight.reject === rejectReq) {
          if (expectedId !== undefined && expectedId !== null) {
            this._recordTimedOutId(expectedId);
          }
          this._inFlight = null;
        }
        rejectReq(new Error(`SwCoreHost RPC request timed out after ${timeoutMs}ms`));
      }, timeoutMs);

      this._inFlight = {
        expectedId,
        returnEnvelope,
        timer,
        resolve: resolveReq,
        reject: rejectReq,
      };

      try {
        this.socket.write(`${singleLine}\n`, 'utf8');
      } catch (err) {
        this._inFlight = null;
        clearTimeout(timer);
        rejectReq(err);
      }
    });
  }

  ping(options) {
    return this.call('ping', {}, options);
  }

  health(options) {
    return this.call('health', {}, options);
  }

  probeInstances(params = {}, options) {
    return this.call('probe_instances', params, options);
  }

  bindInstance(params = {}, options) {
    return this.call('bind_instance', params, options);
  }

  documentUnits(params = {}, options) {
    return this.call('document_units', params, options);
  }

  queryBrepEdges(params = {}, options) {
    return this.call('query_brep_edges', params, options);
  }

  edgeFlange(params = {}, options) {
    return this.call('edge_flange', params, options);
  }

  exportTessellation(params = {}, options) {
    return this.call('export_tessellation', params, options);
  }

  async shutdown() {
    if (this._closed && !this.child) return;
    const child = this.child;

    // 1. Try graceful RPC shutdown if connected
    if (this.isConnected) {
      try {
        await this.call('shutdown', {}, { timeoutMs: Math.min(1500, this.shutdownTimeoutMs) });
      } catch {
        // Ignore shutdown RPC failure; proceed to socket close & process wait
      }
    }

    this._closed = true;
    this._started = false;

    if (this.socket) {
      try {
        this.socket.end();
        this.socket.destroy();
      } catch {
      }
      this.socket = null;
    }

    if (!child) return;

    // 2. Wait for process exit up to shutdownTimeoutMs, then force-kill
    const exitedCleanly = await this._waitForExit(child, this.shutdownTimeoutMs);
    if (!exitedCleanly) {
      this._forceKillChild();
      await this._waitForExit(child, 1500);
    }
    this.child = null;
  }

  _waitForExit(child, timeoutMs) {
    if (child.exitCode !== null || child.signalCode !== null) {
      return Promise.resolve(true);
    }
    return new Promise((resolveExit) => {
      let done = false;
      const timer = setTimeout(() => {
        if (done) return;
        done = true;
        child.removeListener('exit', onExit);
        resolveExit(false);
      }, timeoutMs);

      const onExit = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolveExit(true);
      };

      child.once('exit', onExit);
    });
  }

  _forceKillChild() {
    const child = this.child;
    if (!child || child.exitCode !== null) return;
    try {
      child.kill('SIGKILL');
    } catch {
    }
    if (process.platform === 'win32' && child.pid) {
      try {
        spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], {
          windowsHide: true,
          timeout: 3000,
        });
      } catch {
      }
    }
  }
}

export default SwCoreHostClient;

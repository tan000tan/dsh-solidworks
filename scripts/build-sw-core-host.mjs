#!/usr/bin/env node
/**
 * Cross-machine adaptive build script for native/SwCoreHost (.NET Framework 4.8).
 *
 * - Locates Windows built-in Framework64 v4.0.30319 csc.exe (zero SDK installation).
 * - Dynamically discovers SolidWorks PIA directory via:
 *     1) process.env.SOLIDWORKS_API_DIR
 *     2) Windows Registry HKLM\SOFTWARE\SolidWorks installation paths
 *     3) Common installation directories across available local drives
 * - Supports --mode=auto|nopia|idispatch and --out=<path> and --json.
 * - Verifies via .NET reflection that external SolidWorks.Interop assembly references === 0.
 */
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { performance } from 'node:perf_hooks';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, '..');
const SOURCE_DIR = join(ROOT, 'native', 'SwCoreHost');
const DEFAULT_OUT = join(SOURCE_DIR, 'bin', 'SwCoreHost.exe');

const SOURCE_FILES = [
  'Protocol.cs',
  'OleMessageFilter.cs',
  'StaDispatcher.cs',
  'Win32WindowGuard.cs',
  'RotBinder.cs',
  'ComOperations.cs',
  'PipeServer.cs',
  'Program.cs',
];

const PIA_DLL_NAME = 'SolidWorks.Interop.sldworks.dll';

export function locateCscExe() {
  const windir = process.env.WINDIR || process.env.SystemRoot || 'C:\\Windows';
  const candidates = [
    join(windir, 'Microsoft.NET', 'Framework64', 'v4.0.30319', 'csc.exe'),
    join(windir, 'Microsoft.NET', 'Framework', 'v4.0.30319', 'csc.exe'),
  ];
  for (const cand of candidates) {
    if (existsSync(cand)) return cand;
  }
  return null;
}

function hasPiaDll(dirPath) {
  if (!dirPath || typeof dirPath !== 'string') return false;
  try {
    return existsSync(join(dirPath, PIA_DLL_NAME));
  } catch {
    return false;
  }
}

function resolvePiaFromInstallRoot(rootPath) {
  if (!rootPath || typeof rootPath !== 'string') return null;
  const cleaned = rootPath.trim().replace(/^["']|["']$/g, '');
  if (!cleaned) return null;
  const subCandidates = [
    cleaned,
    join(cleaned, 'api', 'redist'),
    join(cleaned, 'SOLIDWORKS', 'api', 'redist'),
  ];
  for (const cand of subCandidates) {
    if (hasPiaDll(cand)) return resolve(cand);
  }
  return null;
}

function probeRegistryInstallPaths() {
  if (process.platform !== 'win32') return [];
  const psScript = [
    '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8',
    '$ErrorActionPreference = "SilentlyContinue"',
    '$paths = New-Object System.Collections.Generic.List[string]',
    '$roots = @("HKLM:\\SOFTWARE\\SolidWorks", "HKLM:\\SOFTWARE\\WOW6432Node\\SolidWorks")',
    'foreach ($r in $roots) {',
    '  if (-not (Test-Path $r)) { continue }',
    '  $keys = @((Get-Item $r)) + @(Get-ChildItem -Path $r -Recurse)',
    '  foreach ($k in $keys) {',
    '    $props = Get-ItemProperty -Path $k.PSPath',
    '    if (-not $props) { continue }',
    '    foreach ($p in $props.PSObject.Properties) {',
    '      if ($p.Value -is [string] -and $p.Value.Length -gt 3 -and $p.Value -match "^[A-Za-z]:\\\\") {',
    '        $paths.Add($p.Value)',
    '      }',
    '    }',
    '  }',
    '}',
    '$paths | Select-Object -Unique | ForEach-Object { Write-Output $_ }',
  ].join('; ');

  const proc = spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', psScript], {
    encoding: 'utf8',
    windowsHide: true,
    timeout: 15_000,
  });
  if (proc.status !== 0 || !proc.stdout) return [];
  return proc.stdout
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function probeCommonDriveLocations() {
  if (process.platform !== 'win32') return [];
  const found = [];
  const driveLetters = 'CDEFGHIJKLMNOPQRSTUVWXYZ';

  for (const letter of driveLetters) {
    const driveRoot = `${letter}:\\`;
    let entries;
    try {
      if (!existsSync(driveRoot)) continue;
      entries = readdirSync(driveRoot, { withFileTypes: true });
    } catch {
      continue;
    }

    // Standard Program Files locations
    const stdCandidates = [
      join(driveRoot, 'Program Files', 'SOLIDWORKS Corp', 'SOLIDWORKS', 'api', 'redist'),
      join(driveRoot, 'Program Files', 'SOLIDWORKS Corp', 'api', 'redist'),
      join(driveRoot, 'SOLIDWORKS Corp', 'SOLIDWORKS', 'api', 'redist'),
      join(driveRoot, 'SOLIDWORKS', 'api', 'redist'),
    ];
    for (const cand of stdCandidates) {
      if (hasPiaDll(cand)) found.push(resolve(cand));
    }

    // Dynamic scan of top-level directories matching SolidWorks naming on any drive
    for (const entry of entries) {
      if (!entry.isDirectory()) continue;
      if (!/solidwork/i.test(entry.name)) continue;
      const topDir = join(driveRoot, entry.name);
      const resolved = resolvePiaFromInstallRoot(topDir);
      if (resolved) found.push(resolved);
    }
  }
  return found;
}

export function discoverSolidWorksPiaDir() {
  // Priority 1: Explicit environment variable SOLIDWORKS_API_DIR
  if (process.env.SOLIDWORKS_API_DIR) {
    const fromEnv = resolvePiaFromInstallRoot(process.env.SOLIDWORKS_API_DIR);
    if (fromEnv) {
      return { piaDir: fromEnv, source: 'env:SOLIDWORKS_API_DIR' };
    }
  }

  // Priority 2: Windows Registry HKLM\SOFTWARE\SolidWorks
  for (const regPath of probeRegistryInstallPaths()) {
    const fromReg = resolvePiaFromInstallRoot(regPath);
    if (fromReg) {
      return { piaDir: fromReg, source: 'registry:HKLM\\SOFTWARE\\SolidWorks' };
    }
  }

  // Priority 3: Common installation directory scan
  const driveHits = probeCommonDriveLocations();
  if (driveHits.length > 0) {
    return { piaDir: driveHits[0], source: 'scan:local_drives' };
  }

  return { piaDir: null, source: 'not_found' };
}

export function inspectAssemblyReferences(exePath) {
  const absExe = resolve(exePath);
  const psScript = [
    '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8',
    '$ErrorActionPreference = "Stop"',
    '$asm = [System.Reflection.Assembly]::ReflectionOnlyLoadFrom($env:SW_TARGET_EXE)',
    '$refs = @($asm.GetReferencedAssemblies() | ForEach-Object { $_.Name })',
    '$swRefs = @($refs | Where-Object { $_ -like "*SolidWorks.Interop*" })',
    '@{ referenced_assemblies = $refs; external_sw_interop_refs = $swRefs.Count; sw_interop_ref_names = $swRefs } | ConvertTo-Json -Compress',
  ].join('; ');

  const proc = spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', psScript], {
    encoding: 'utf8',
    windowsHide: true,
    timeout: 15_000,
    env: { ...process.env, SW_TARGET_EXE: absExe },
  });

  if (proc.status !== 0) {
    throw new Error(`Assembly reflection check failed: ${proc.stderr || proc.stdout}`);
  }

  const parsed = JSON.parse(proc.stdout.trim());
  const refs = Array.isArray(parsed.referenced_assemblies)
    ? parsed.referenced_assemblies
    : (parsed.referenced_assemblies ? [parsed.referenced_assemblies] : []);
  const swRefNames = Array.isArray(parsed.sw_interop_ref_names)
    ? parsed.sw_interop_ref_names
    : (parsed.sw_interop_ref_names ? [parsed.sw_interop_ref_names] : []);

  return {
    referencedAssemblies: refs,
    externalSwInteropRefs: Number(parsed.external_sw_interop_refs ?? 0),
    swInteropRefNames: swRefNames,
  };
}

export function buildSwCoreHost(options = {}) {
  const requestedMode = String(options.mode || 'auto').toLowerCase();
  if (!['auto', 'nopia', 'idispatch'].includes(requestedMode)) {
    throw new Error(`Invalid --mode "${requestedMode}". Expected auto|nopia|idispatch.`);
  }

  const cscExe = locateCscExe();
  if (!cscExe) {
    throw new Error('Could not locate .NET Framework 4.8 csc.exe (v4.0.30319).');
  }

  const outPath = resolve(options.out || DEFAULT_OUT);
  mkdirSync(dirname(outPath), { recursive: true });

  const sources = SOURCE_FILES.map((file) => join(SOURCE_DIR, file));
  for (const src of sources) {
    if (!existsSync(src)) {
      throw new Error(`Missing SwCoreHost source file: ${src}`);
    }
  }

  let effectiveMode = requestedMode;
  let piaInfo = { piaDir: null, source: 'skipped' };

  if (requestedMode === 'auto' || requestedMode === 'nopia') {
    piaInfo = discoverSolidWorksPiaDir();
    if (piaInfo.piaDir) {
      effectiveMode = 'nopia';
    } else if (requestedMode === 'nopia') {
      throw new Error(
        `--mode=nopia requested, but ${PIA_DLL_NAME} was not found via SOLIDWORKS_API_DIR, registry, or drive scan.`,
      );
    } else {
      effectiveMode = 'idispatch';
    }
  }

  const cscArgs = [
    '/nologo',
    '/platform:x64',
    '/target:exe',
    '/optimize+',
    '/warn:4',
    '/r:System.dll',
    '/r:System.Core.dll',
    '/r:System.Web.Extensions.dll',
  ];

  if (effectiveMode === 'nopia') {
    const sldworksDll = join(piaInfo.piaDir, PIA_DLL_NAME);
    cscArgs.push('/define:NOPIA');
    cscArgs.push(`/link:${sldworksDll}`);
  } else {
    cscArgs.push('/define:PURE_IDISPATCH');
  }

  cscArgs.push(`/out:${outPath}`);
  cscArgs.push(...sources);

  const t0 = performance.now();
  const proc = spawnSync(cscExe, cscArgs, {
    cwd: ROOT,
    encoding: 'utf8',
    windowsHide: true,
    timeout: 60_000,
  });
  const compileMs = Number((performance.now() - t0).toFixed(2));

  if (proc.status !== 0) {
    const details = [proc.stdout, proc.stderr].filter(Boolean).join('\n').trim();
    throw new Error(`csc.exe compilation failed (exit=${proc.status}):\n${details}`);
  }

  if (!existsSync(outPath)) {
    throw new Error(`csc.exe exited 0 but output binary is missing: ${outPath}`);
  }

  const bytes = statSync(outPath).size;
  const reflection = inspectAssemblyReferences(outPath);

  if (reflection.externalSwInteropRefs !== 0) {
    throw new Error(
      `NoPIA isolation violated: binary has ${reflection.externalSwInteropRefs} external SolidWorks.Interop reference(s): ${reflection.swInteropRefNames.join(', ')}`,
    );
  }

  return {
    ok: true,
    requestedMode,
    effectiveMode,
    compiler: cscExe,
    piaSource: piaInfo.source,
    piaFound: Boolean(piaInfo.piaDir),
    outPath,
    bytes,
    compileMs,
    warningsAndOutput: [proc.stdout, proc.stderr].filter(Boolean).join('\n').trim(),
    referencedAssemblies: reflection.referencedAssemblies,
    externalSwInteropRefs: reflection.externalSwInteropRefs,
  };
}

function parseCliArgs(argv) {
  const opts = { mode: 'auto', out: DEFAULT_OUT, json: false };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--json') {
      opts.json = true;
    } else if (arg.startsWith('--mode=')) {
      opts.mode = arg.slice('--mode='.length);
    } else if (arg === '--mode' && i + 1 < argv.length) {
      opts.mode = argv[++i];
    } else if (arg.startsWith('--out=')) {
      opts.out = arg.slice('--out='.length);
    } else if (arg === '--out' && i + 1 < argv.length) {
      opts.out = argv[++i];
    }
  }
  return opts;
}

const isMain = process.argv[1] && resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url));
if (isMain) {
  try {
    const opts = parseCliArgs(process.argv.slice(2));
    const result = buildSwCoreHost(opts);
    if (opts.json) {
      console.log(JSON.stringify(result, null, 2));
    } else {
      console.log(
        `[SwCoreHost build OK] mode=${result.effectiveMode} (requested=${result.requestedMode}) ` +
        `bytes=${result.bytes} compileMs=${result.compileMs} ` +
        `externalSwInteropRefs=${result.externalSwInteropRefs} ` +
        `piaSource=${result.piaSource} out=${result.outPath}`,
      );
      if (result.warningsAndOutput) {
        console.log(result.warningsAndOutput);
      }
    }
    process.exit(0);
  } catch (err) {
    console.error(`[SwCoreHost build FAILED] ${err.message}`);
    process.exit(1);
  }
}

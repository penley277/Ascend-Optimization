// DeepSeek Harness (dsh) bundle entry.
//
// The same package also ships the omp/Claude plugin (.claude-plugin/plugin.json,
// .mcp.json). This module only wires the existing Python MCP server and skill
// into a dsh Host; it contains no device logic and no candidate generation.
import { spawnSync } from 'node:child_process'
import { readFileSync, statSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = dirname(fileURLToPath(import.meta.url))
const ENV_PREFIXES = ['HGKDA_', 'KDA_']
const DASHBOARD_BASE = '/hgkda/dashboard'
// DSH route paths are absolute and carry no trailing slash. A prefix route
// matches the path itself and `<path>/...`, so '/hgkda' covers both the
// dashboard page and every nested API/static request.
const DASHBOARD_ROUTE = '/hgkda'

export const name = 'hgkda-kernel-design'
export const inject = ['mcpManager', 'skills']

function inheritedEnvironment() {
  const env = {}
  for (const [key, value] of Object.entries(process.env)) {
    if (value !== undefined && ENV_PREFIXES.some((prefix) => key.startsWith(prefix))) env[key] = value
  }
  return env
}

let pythonProbe = null

function runPython(launch, args, timeout) {
  try {
    const result = spawnSync(launch.command, [...launch.args, ...args], {
      encoding: 'utf8',
      timeout,
      windowsHide: true,
      maxBuffer: 1024 * 1024,
    })
    return {
      ok: !result.error && result.status === 0,
      status: result.status,
      stdout: result.stdout || '',
      stderr: result.stderr || '',
      error: result.error ? String(result.error.message || result.error) : '',
    }
  } catch (error) {
    return { ok: false, status: null, stdout: '', stderr: '', error: String((error && error.message) || error) }
  }
}

function probePython(launch) {
  const version = runPython(launch, ['-c', 'import sys; print("%d.%d" % sys.version_info[:2])'], 8000)
  if (!version.ok) {
    return {
      ok: false,
      command: launch.command,
      args: launch.args,
      error: (version.error || version.stderr || version.stdout || 'python did not start').trim().slice(-2000),
    }
  }
  const versionText = (version.stdout.trim().split(/\s+/).pop() || '').trim()
  const parts = versionText.split('.').map(Number)
  if (!(parts[0] > 3 || (parts[0] === 3 && parts[1] >= 10))) {
    return {
      ok: false,
      command: launch.command,
      args: launch.args,
      version: versionText,
      error: `Python 3.10+ is required; ${versionText || 'unknown'} was found`,
    }
  }
  // Probe the real MCP module so import, syntax, and path failures surface in
  // the panel instead of only as "Connection closed".
  const module = runPython(launch, [join(root, 'server', 'kda_mcp.py'), '--probe'], 15000)
  let detail = null
  try {
    detail = JSON.parse(module.stdout.trim().split(/\r?\n/).pop())
  } catch (error) {
    detail = null
  }
  if (!module.ok || !detail || detail.ok === false) {
    return {
      ok: false,
      stage: 'module',
      command: launch.command,
      args: launch.args,
      version: versionText,
      error: (detail && detail.error) || (module.error || module.stderr || module.stdout || 'MCP module import failed').trim().slice(-3000),
    }
  }
  return {
    ok: true,
    command: launch.command,
    args: launch.args,
    version: versionText,
    plugin: detail.version,
  }
}

function pythonLaunch() {
  const candidates = []
  if (process.env.HGKDA_PYTHON) candidates.push({ command: process.env.HGKDA_PYTHON, args: [] })
  if (process.platform === 'win32') {
    candidates.push(
      { command: 'py', args: ['-3'] },
      { command: 'python', args: [] },
      { command: 'python3', args: [] },
    )
  } else {
    candidates.push({ command: 'python3', args: [] }, { command: 'python', args: [] })
  }
  const now = Date.now()
  if (pythonProbe && (pythonProbe.ok || now - pythonProbe.at < 15000)) return pythonProbe
  let firstFailure = null
  for (const candidate of candidates) {
    const probe = probePython(candidate)
    if (!firstFailure) firstFailure = { ...probe, at: now }
    if (probe.ok) {
      pythonProbe = { ...probe, at: now }
      return pythonProbe
    }
    // A working interpreter that cannot import the MCP module is a real
    // configuration failure; trying another one would only repeat it.
    if (probe.stage === 'module') {
      pythonProbe = { ...probe, at: now }
      return pythonProbe
    }
  }
  pythonProbe = firstFailure
  return pythonProbe
}

function pythonHealth() {
  const probe = pythonLaunch()
  const value = {
    command: probe.command,
    args: probe.args,
    ok: Boolean(probe.ok),
  }
  if (probe.version) value.version = probe.version
  if (probe.plugin) value.plugin = probe.plugin
  if (probe.error) value.error = probe.error
  return value
}

function readSkill(file) {
  const raw = readFileSync(file, 'utf8')
  const front = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?/.exec(raw)
  if (!front) return { description: '', content: raw }
  const meta = {}
  for (const line of front[1].split(/\r?\n/)) {
    const index = line.indexOf(':')
    if (index <= 0) continue
    let value = line.slice(index + 1).trim()
    if (value.length >= 2 && ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'")))) {
      value = value.slice(1, -1)
    }
    meta[line.slice(0, index).trim()] = value
  }
  return { description: meta.description || '', content: raw.slice(front[0].length).replace(/^\s*\n/, '') }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character])
}

function dashboardStatePath() {
  const home = process.env.KDA_HOME || join(homedir(), '.local', 'share', 'hgkda-kernel-design')
  return join(home, 'dashboard.json')
}

function readDashboardState() {
  const state = JSON.parse(readFileSync(dashboardStatePath(), 'utf8'))
  if (!state || !Number.isInteger(Number(state.port)) || typeof state.token !== 'string' || !state.token) {
    throw new Error('dashboard state is incomplete')
  }
  return state
}

function dashboardUnavailable(message) {
  const text = escapeHtml(message || 'dashboard is not running')
  const page = `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="refresh" content="3"><title>HG-KDA · 通用算子优化平台</title>
<body style="margin:0;padding:32px;font:14px/1.6 system-ui,sans-serif;background:#f4f1ea;color:#201c17">
<div style="display:flex;align-items:center;gap:12px;margin-bottom:14px">
<svg width="34" height="34" viewBox="0 0 24 24" aria-hidden="true"><rect width="24" height="24" rx="6" fill="#1f4e79"/><path d="M12 2.5 20.4 7.25v9.5L12 21.5 3.6 16.75v-9.5Z" fill="none" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/><ellipse cx="12" cy="12" rx="8.2" ry="3.4" transform="rotate(-30 12 12)" fill="none" stroke="#fff" stroke-width="1.15" opacity=".92"/><rect x="8.6" y="8.6" width="6.8" height="6.8" rx="1.6" fill="#fff"/><circle cx="19.4" cy="7.7" r="1.2" fill="#fff"/></svg>
<div><h1 style="font-size:18px;margin:0">HG-KDA</h1><p style="margin:0;color:#6d655a;font-size:12px">通用算子优化平台</p></div>
</div>
<h2 style="font-size:16px;margin:0">dashboard 尚未运行</h2>
<p>MCP server 启动时会自动启动 dashboard，本页每 3 秒重试；也可以在会话中调用 <code>kda_dashboard</code>（action=ensure）。</p>
<p style="color:#6d655a">${text}</p></body></html>`
  return new Response(page, {
    status: 503,
    headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
  })
}

async function dashboardResource(request) {
  const url = new URL(request.url)
  if (url.pathname === DASHBOARD_ROUTE || url.pathname === DASHBOARD_ROUTE + '/') {
    return Response.redirect(url.origin + DASHBOARD_BASE + '/' + url.search, 308)
  }
  if (url.pathname === DASHBOARD_BASE) {
    return Response.redirect(url.origin + DASHBOARD_BASE + '/' + url.search, 308)
  }
  if (!url.pathname.startsWith(DASHBOARD_BASE + '/')) {
    return new Response('not found', { status: 404 })
  }
  let state
  try {
    state = readDashboardState()
  } catch (error) {
    return dashboardUnavailable(error.message)
  }
  const suffix = url.pathname.slice(DASHBOARD_BASE.length) || '/'
  const target = new URL(suffix, `http://127.0.0.1:${state.port}`)
  target.search = url.search
  target.searchParams.set('token', state.token)
  target.searchParams.set('base', DASHBOARD_BASE)
  if (typeof fetch !== 'function') return dashboardUnavailable('this Host has no fetch support')
  let upstream
  try {
    upstream = await fetch(target, {
      method: request.method === 'HEAD' ? 'GET' : request.method,
      headers: { 'x-kda-token': state.token },
    })
  } catch (error) {
    return dashboardUnavailable(error.message)
  }
  const headers = new Headers(upstream.headers)
  const policy = headers.get('content-security-policy')
  if (policy) {
    headers.set('content-security-policy', policy.replace("frame-ancestors 'none'", "frame-ancestors 'self'"))
  }
  headers.set('cache-control', 'no-store')
  const body = request.method === 'HEAD' ? null : upstream.body
  return new Response(body, { status: upstream.status, headers })
}

function jsonResponse(value, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  })
}

function mcpStatus(manager) {
  if (!manager || typeof manager.list !== 'function') return { name: 'hgkda', state: 'unknown' }
  try {
    const row = manager.list().find(item => item.name === 'hgkda')
    if (!row) return { name: 'hgkda', state: 'unregistered' }
    const status = row.status || {}
    return {
      name: 'hgkda',
      configured: row.configured,
      state: status.state || 'unknown',
      reason: status.reason,
      lastError: status.lastError,
    }
  } catch (error) {
    return { name: 'hgkda', state: 'unknown', error: String((error && error.message) || error) }
  }
}

function mcpStartupLog() {
  try {
    const path = join(tmpdir(), 'hgkda-mcp-startup.log')
    const stat = statSync(path)
    if (Date.now() - stat.mtimeMs > 10 * 60 * 1000) return null
    return readFileSync(path, 'utf8').slice(-4000)
  } catch (error) {
    return null
  }
}

function readKdaConfig() {
  try {
    const home = process.env.KDA_HOME || join(homedir(), '.local', 'share', 'hgkda-kernel-design')
    const value = JSON.parse(readFileSync(join(home, 'config.json'), 'utf8'))
    return value && typeof value === 'object' ? value : {}
  } catch (error) {
    return {}
  }
}

function hostEnvironment() {
  // /hgkda/healthz is reachable without the dashboard token; report only
  // whether each setting exists, never its absolute path.
  const config = readKdaConfig()
  return {
    distribution: Boolean(process.env.HGKDA_DISTRIBUTION || process.env.HGKDA_ROOT || config.distribution),
    environment: Boolean(process.env.HGKDA_ENVIRONMENT || config.environment),
    python: Boolean(process.env.HGKDA_PYTHON),
    stateHome: Boolean(process.env.KDA_HOME),
    persisted: Boolean(config.distribution || config.environment),
  }
}

async function hostHealth(manager) {
  const base = {
    status: 'ok',
    plugin: 'hgkda-kernel-design',
    mcp: { ...mcpStatus(manager), startupLog: mcpStartupLog() },
    python: pythonHealth(),
    config: hostEnvironment(),
  }
  let state
  try {
    state = readDashboardState()
  } catch (error) {
    return jsonResponse({ ...base, dashboard: { running: false, error: error.message } })
  }
  try {
    const response = await fetch(`http://127.0.0.1:${state.port}/healthz`, { method: 'GET' })
    if (!response.ok) throw new Error(`dashboard health HTTP ${response.status}`)
    const health = await response.json()
    return jsonResponse({
      ...base,
      dashboard: { running: true, port: Number(state.port), health },
    })
  } catch (error) {
    return jsonResponse({
      ...base,
      dashboard: { running: false, port: Number(state.port), error: error.message },
    })
  }
}

export function apply(ctx) {
  // Same-origin proxy for the sidebar iframe. In remote mode this Host runs
  // beside the MCP server, so 127.0.0.1 is the remote loopback and the panel
  // reaches it through the existing DSH connection instead of an SSH tunnel.
  // Register it before the MCP/skill halves so a service error there cannot
  // leave the client panel pointing at a missing route.
  ctx.inject(['webServer'], webCtx => {
    webCtx.effect(() => {
      const register = route => webCtx.webServer.register(route)
      const disposers = [
        register({ kind: 'exact', path: '/hgkda/healthz', resource: () => hostHealth(ctx.mcpManager) }),
        register({ kind: 'prefix', path: DASHBOARD_ROUTE, resource: dashboardResource }),
      ]
      if (webCtx.logger && typeof webCtx.logger.info === 'function') webCtx.logger.info('hgkda: dashboard proxy registered at /hgkda/')
      return () => { for (const dispose of disposers) dispose() }
    }, 'hgkda: dashboard proxy')
  })

  const launch = pythonLaunch()
  ctx.effect(() => ctx.mcpManager.register('hgkda', {
    transport: 'stdio',
    command: launch.command,
    args: [...launch.args, join(root, 'server', 'kda_mcp.py')],
    // The manager schema defaults cwd to ""; Node's spawn treats an empty
    // cwd as ENOENT, which surfaces as "Connection closed" in the panel.
    // Use the user's home rather than the plugin directory: pnpm replaces
    // the latter during upgrades, which would delete the running cwd.
    cwd: homedir(),
    env: { ...inheritedEnvironment(), KDA_PLUGIN_ROOT: root },
    startupTimeoutMs: 120000,
    toolCallTimeoutMs: 3600000,
  }), 'hgkda: mcp server')

  const skillDir = join(root, 'skills', 'kernel-design')
  const skillFile = join(skillDir, 'SKILL.md')
  const skill = readSkill(skillFile)
  ctx.effect(() => ctx.skills.register({
    name: 'kernel-design',
    description: skill.description,
    content: skill.content,
    source: 'bundled',
    path: skillFile,
    resourceBase: { kind: 'directory', path: skillDir },
  }), 'hgkda: skill')
}

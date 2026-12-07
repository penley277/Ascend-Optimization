// DeepSeek Harness (dsh) bundle entry.
//
// The same package also ships the omp/Claude plugin (.claude-plugin/plugin.json,
// .mcp.json). This module only wires the existing Python MCP server and skill
// into a dsh Host; it contains no device logic and no candidate generation.
import { readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = dirname(fileURLToPath(import.meta.url))
const ENV_PREFIXES = ['HGKDA_', 'KDA_']
const DASHBOARD_BASE = '/hgkda/dashboard'
const DASHBOARD_ROUTE = '/hgkda/'

export const name = 'hgkda-kernel-design'
export const inject = ['mcpManager', 'skills']

function inheritedEnvironment() {
  const env = {}
  for (const [key, value] of Object.entries(process.env)) {
    if (value !== undefined && ENV_PREFIXES.some((prefix) => key.startsWith(prefix))) env[key] = value
  }
  return env
}

function pythonCommand() {
  if (process.env.HGKDA_PYTHON) return process.env.HGKDA_PYTHON
  return process.platform === 'win32' ? 'python' : 'python3'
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
  const page = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>HG-KDA</title>
<body style="margin:0;padding:32px;font:14px/1.6 system-ui,sans-serif;background:#f4f1ea;color:#201c17">
<h1 style="font-size:18px">HG-KDA dashboard 尚未运行</h1>
<p>MCP server 启动时会自动启动 dashboard；也可以在会话中调用 <code>kda_dashboard</code>（action=ensure）后刷新。</p>
<p style="color:#6d655a">${text}</p></body></html>`
  return new Response(page, {
    status: 503,
    headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
  })
}

async function dashboardResource(request) {
  const url = new URL(request.url)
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

async function hostHealth() {
  let state
  try {
    state = readDashboardState()
  } catch (error) {
    return jsonResponse({ status: 'ok', plugin: 'hgkda-kernel-design', dashboard: { running: false, error: error.message } })
  }
  try {
    const response = await fetch(`http://127.0.0.1:${state.port}/healthz`, { method: 'GET' })
    if (!response.ok) throw new Error(`dashboard health HTTP ${response.status}`)
    const health = await response.json()
    return jsonResponse({
      status: 'ok',
      plugin: 'hgkda-kernel-design',
      dashboard: { running: true, port: Number(state.port), health },
    })
  } catch (error) {
    return jsonResponse({
      status: 'ok',
      plugin: 'hgkda-kernel-design',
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
        register({ kind: 'exact', path: '/hgkda/healthz', resource: hostHealth }),
        register({ kind: 'exact', path: DASHBOARD_BASE, resource: dashboardResource }),
        register({ kind: 'exact', path: DASHBOARD_BASE + '/', resource: dashboardResource }),
        register({ kind: 'exact', path: DASHBOARD_BASE + '/style.css', resource: dashboardResource }),
        register({ kind: 'exact', path: DASHBOARD_BASE + '/app.js', resource: dashboardResource }),
        register({ kind: 'prefix', path: DASHBOARD_ROUTE, resource: dashboardResource }),
      ]
      if (webCtx.logger && typeof webCtx.logger.info === 'function') webCtx.logger.info('hgkda: dashboard proxy registered at /hgkda/')
      return () => { for (const dispose of disposers) dispose() }
    }, 'hgkda: dashboard proxy')
  })

  ctx.mcpManager.register('hgkda', {
    transport: 'stdio',
    command: pythonCommand(),
    args: [join(root, 'server', 'kda_mcp.py')],
    env: { ...inheritedEnvironment(), KDA_PLUGIN_ROOT: root },
    startupTimeoutMs: 120000,
    toolCallTimeoutMs: 3600000,
  })

  const skillDir = join(root, 'skills', 'kernel-design')
  const skillFile = join(skillDir, 'SKILL.md')
  const skill = readSkill(skillFile)
  ctx.skills.register({
    name: 'kernel-design',
    description: skill.description,
    content: skill.content,
    source: 'bundled',
    path: skillFile,
    resourceBase: { kind: 'directory', path: skillDir },
  })


}

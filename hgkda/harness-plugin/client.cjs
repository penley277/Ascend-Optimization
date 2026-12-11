/* HG-KDA dashboard panel for the DSH web client / DSH Tauri desktop.
 *
 * Registers one global main panel and its sidebar entry. The panel embeds the
 * Host-proxied dashboard at /hgkda/dashboard/, so it works both for a local
 * Host and for a remote Host reached through the desktop's SSH tunnel: the
 * iframe is same-origin with the DSH Host and never needs the dashboard port.
 */
window.__ModuleLoader__.load({
  id: `hgkda-kernel-design`,
  factory: require => {
    var module = { exports: {} }
    var exports = module.exports
    Object.defineProperty(exports, Symbol.toStringTag, { value: `Module` })
    const react = require("react")
    const PANEL_ID = "hgkda"

    function PanelIcon({ size }) {
      const edge = size || 16
      return react.createElement(
        "svg",
        {
          width: edge,
          height: edge,
          viewBox: "0 0 24 24",
          "aria-hidden": "true",
          focusable: "false",
        },
        react.createElement("path", {
          d: "M12 2.5 20.4 7.25v9.5L12 21.5 3.6 16.75v-9.5Z",
          fill: "none",
          stroke: "currentColor",
          strokeWidth: 1.8,
          strokeLinejoin: "round",
        }),
        react.createElement("rect", { x: 8.2, y: 8.2, width: 7.6, height: 7.6, rx: 1.8, fill: "currentColor" }),
      )
    }

    function HgkdaDashboard() {
      const [status, setStatus] = react.useState("checking")
      const [detail, setDetail] = react.useState("")
      const [health, setHealth] = react.useState(null)
      const [attempt, setAttempt] = react.useState(0)
      react.useEffect(() => {
        let live = true
        let timer = null
        const schedule = delay => { timer = setTimeout(check, delay) }
        const check = () => {
          fetch("/hgkda/healthz", { cache: "no-store" })
            .then(response => {
              if (response.status === 404) throw new Error("Host 没有 /hgkda/healthz；代理路由未注册")
              if (!response.ok) throw new Error("HTTP " + response.status)
              return response.json()
            })
            .then(payload => {
              if (!live) return
              setHealth(payload)
              const dashboard = payload && payload.dashboard
              if (!dashboard || !dashboard.running) {
                setStatus("dashboard-missing")
                setDetail((dashboard && dashboard.error) || "dashboard 未运行")
                schedule(2500)
              } else {
                setStatus("ready")
                setDetail("")
              }
            })
            .catch(error => {
              if (!live) return
              setStatus("proxy-missing")
              setDetail(String((error && error.message) || error))
              schedule(5000)
            })
        }
        check()
        return () => { live = false; if (timer) clearTimeout(timer) }
      }, [attempt])

      if (status === "ready") {
        const src = typeof window !== "undefined"
          ? new URL("/hgkda/dashboard/", window.location.origin).href
          : "/hgkda/dashboard/"
        return react.createElement(
          "div",
          { style: { display: "flex", minHeight: "calc(100vh - 48px)", height: "100%" } },
          react.createElement("iframe", {
            src,
            title: "HG-KDA 通用算子优化平台",
            style: { flex: "1 1 auto", width: "100%", minHeight: "calc(100vh - 48px)", border: 0, display: "block", background: "transparent" },
          }),
        )
      }

      const mcp = (health && health.mcp) || null
      const mcpState = mcp && mcp.state
      const python = (health && health.python) || null
      const pythonError = python && !python.ok ? (python.error || "Python 3.10+ 不可用") : ""
      const config = (health && health.config) || {}
      const mcpError = mcp && (mcp.lastError || mcp.error || mcp.reason)
      const startupLog = mcp && (mcpState === "failed" || pythonError) ? mcp.startupLog : null
      let message
      if (status === "proxy-missing") {
        message = "当前 Host 没有 /hgkda 代理路由。确认插件已安装到当前 profile，并完全重启 DSH Host。"
      } else if (pythonError) {
        message = "无法启动 HG-KDA MCP server：没有找到可用的 Python 3.10+。"
      } else if (mcpState === "failed") {
        message = "HG-KDA MCP server 启动失败，因此 dashboard 也没有运行。"
      } else if (mcpState === "unregistered") {
        message = "当前 Host 尚未注册 hgkda MCP server。检查插件是否已启用。"
      } else if (status === "dashboard-missing") {
        message = "HG-KDA dashboard 尚未运行。MCP server 启动时会自动启动；也可以稍等片刻，或手动重试。"
      } else {
        message = "正在检查 HG-KDA dashboard…"
      }
      const children = [
        react.createElement("h2", { key: "title", style: { margin: 0, fontSize: 18 } }, "HG-KDA"),
        react.createElement("p", { key: "subtitle", style: { margin: "4px 0 0", opacity: 0.7, fontSize: 12 } }, "通用算子优化平台 · 多后端算子诊断与优化"),
        react.createElement("p", { key: "message", style: { margin: "8px 0 0", maxWidth: 760 } }, message),
      ]
      if (detail && !pythonError && mcpState !== "failed") {
        children.push(react.createElement("p", {
          key: "detail",
          style: { margin: "4px 0 0", opacity: 0.65, fontFamily: "monospace", fontSize: 12 },
        }, detail))
      }
      if (pythonError) {
        children.push(react.createElement("p", {
          key: "python-error",
          style: { margin: "4px 0 0", opacity: 0.75, fontFamily: "monospace", fontSize: 12, whiteSpace: "pre-wrap" },
        }, pythonError))
      }
      if (mcpError && !pythonError) {
        children.push(react.createElement("p", {
          key: "mcp",
          style: { margin: "4px 0 0", opacity: 0.65, fontFamily: "monospace", fontSize: 12, whiteSpace: "pre-wrap" },
        }, "MCP: " + mcpError))
      }
      if (startupLog) {
        children.push(react.createElement("pre", {
          key: "mcp-log",
          style: { margin: "8px 0 0", maxWidth: 900, padding: "8px 10px", background: "rgba(127,127,127,.12)", borderRadius: 6, whiteSpace: "pre-wrap", fontSize: 12, maxHeight: 240, overflow: "auto" },
        }, startupLog))
      }
      if (status !== "ready" && status !== "checking") {
        const configLines = []
        if (python) {
          const invocation = [python.command].concat(python.args || []).join(" ")
          configLines.push("Python: " + invocation + (python.ok ? (python.version ? " (" + python.version + ")" : "") : " — 未通过检查"))
        }
        if (config.distribution) configLines.push("HGKDA_DISTRIBUTION 已设置")
        if (config.environment) configLines.push("HGKDA_ENVIRONMENT 已设置")
        if (config.python) configLines.push("HGKDA_PYTHON 已设置")
        children.push(react.createElement("div", {
          key: "setup",
          style: { marginTop: 16, maxWidth: 760, opacity: 0.85 },
        },
          react.createElement("p", { style: { margin: 0, fontWeight: 600 } }, "首次使用检查"),
          react.createElement("ol", { style: { margin: "6px 0 0", paddingLeft: 20 } },
            react.createElement("li", null, "确认 DSH Host 所在的 Linux/Windows 环境有 Python 3.10+。Windows 上常用 python 或 py -3；可用 HGKDA_PYTHON 指定解释器路径。"),
            react.createElement("li", null, "在 Host 启动环境中设置 HGKDA_DISTRIBUTION（包含 hgkda/ 与 operators/ 的目录）和 HGKDA_ENVIRONMENT（设备环境 JSON），然后重启 Host。"),
            react.createElement("li", null, "在会话中调用 kda_doctor 查看具体失败项；调用 kda_dashboard（action=ensure）可单独启动 dashboard。"),
          ),
          configLines.length ? react.createElement("pre", {
            style: { margin: "8px 0 0", padding: "8px 10px", background: "rgba(127,127,127,.12)", borderRadius: 6, whiteSpace: "pre-wrap", fontSize: 12 },
          }, configLines.join("\n")) : null,
        ))
        children.push(react.createElement("button", {
          key: "retry",
          type: "button",
          onClick: () => setAttempt(value => value + 1),
          style: { marginTop: 14, padding: "6px 12px", borderRadius: 6, border: "1px solid currentColor", background: "transparent", color: "inherit", cursor: "pointer" },
        }, "立即重试"))
      }
      return react.createElement(
        "div",
        { style: { padding: 24, font: "14px/1.6 system-ui, sans-serif", color: "inherit" } },
        children,
      )
    }

    function apply(ctx) {
      ctx.slots.inject("main", () =>
        ctx.slots.register(
          { name: "main", key: PANEL_ID, registrant: PANEL_ID },
          HgkdaDashboard,
        ),
      )
      ctx.slots.inject("sidebar.panellist", () =>
        ctx.slots.register(
          { name: "sidebar.panellist", id: PANEL_ID, order: 20, label: () => "HG-KDA", registrant: PANEL_ID },
          PanelIcon,
        ),
      )
    }

    exports.apply = apply
    exports.inject = ["slots"]
    return module.exports
  },
})

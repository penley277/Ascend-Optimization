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
          viewBox: "0 0 16 16",
          fill: "currentColor",
          "aria-hidden": "true",
          focusable: "false",
        },
        react.createElement("rect", { x: 2, y: 8.5, width: 2.6, height: 5.5, rx: 0.8 }),
        react.createElement("rect", { x: 6.7, y: 5, width: 2.6, height: 9, rx: 0.8 }),
        react.createElement("rect", { x: 11.4, y: 2, width: 2.6, height: 12, rx: 0.8 }),
      )
    }

    function HgkdaDashboard() {
      const [status, setStatus] = react.useState("checking")
      const [detail, setDetail] = react.useState("")
      const [attempt, setAttempt] = react.useState(0)
      react.useEffect(() => {
        let live = true
        fetch("/hgkda/healthz", { cache: "no-store" })
          .then(response => {
            if (response.status === 404) throw new Error("Host 没有 /hgkda/healthz")
            if (!response.ok) throw new Error("HTTP " + response.status)
            return response.json()
          })
          .then(health => {
            if (!live) return
            const dashboard = health && health.dashboard
            if (!dashboard || !dashboard.running) {
              setStatus("dashboard-missing")
              setDetail((dashboard && dashboard.error) || "dashboard 未运行")
            } else {
              setStatus("ready")
              setDetail("")
            }
          })
          .catch(error => {
            if (!live) return
            setStatus("proxy-missing")
            setDetail(String((error && error.message) || error))
          })
        return () => { live = false }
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
            title: "HG-KDA 优化历史",
            style: { flex: "1 1 auto", width: "100%", minHeight: "calc(100vh - 48px)", border: 0, display: "block", background: "transparent" },
          }),
        )
      }

      const message = status === "dashboard-missing"
        ? "HG-KDA dashboard 尚未运行。MCP server 启动时会自动启动；也可以在会话中调用 kda_dashboard（action=ensure）。"
        : status === "proxy-missing"
          ? "当前 Host 没有 /hgkda/ 代理。确认当前 profile 安装的是 hgkda-kernel-design 0.3.1，并重启 Host。"
          : "正在检查 HG-KDA dashboard…"
      const children = [
        react.createElement("h2", { key: "title", style: { margin: 0, fontSize: 18 } }, "HG-KDA"),
        react.createElement("p", { key: "message", style: { margin: "8px 0 0", maxWidth: 760 } }, message),
      ]
      if (detail) {
        children.push(react.createElement("p", {
          key: "detail",
          style: { margin: "4px 0 0", opacity: 0.65, fontFamily: "monospace", fontSize: 12 },
        }, detail))
      }
      if (status !== "checking") {
        children.push(react.createElement("button", {
          key: "retry",
          type: "button",
          onClick: () => setAttempt(value => value + 1),
          style: { marginTop: 14, padding: "6px 12px", borderRadius: 6, border: "1px solid currentColor", background: "transparent", color: "inherit", cursor: "pointer" },
        }, "重试"))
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

/* HG-KDA dashboard：只读展示运行流程、轮次与优化历史。 */
(function () {
  "use strict";

  var TOKEN = (document.querySelector('meta[name="kda-token"]') || {}).content || "";
  var BASE = (document.querySelector('meta[name="kda-base"]') || {}).content || "";
  var state = {
    runs: [],
    operators: [],
    doctor: null,
    runId: null,
    roundId: null,
    run: null,
    history: null,
    historySeries: null,
    operatorView: null,
    groupCollapsed: {},
    runGroupCollapsed: {},
    overview: null,
    overviewActive: false,
    devicesData: null,
    devicesActive: false,
    deviceKey: null,
    diff: null,
    loading: false,
    timer: null,
    runsSignature: null,
    operatorsSignature: null,
    viewSignature: null,
    overviewSignature: null,
    devicesSignature: null,
    modalReturnFocus: null
  };

  function qs(name) {
    var params = new URLSearchParams(location.search);
    return params.get(name);
  }

  function el(tag, attrs) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        if (key === "text") node.textContent = attrs[key];
        else if (key === "class") node.className = attrs[key];
        else if (key === "dataset") Object.assign(node.dataset, attrs[key]);
        else if (key === "on") {
          Object.keys(attrs.on).forEach(function (event) {
            node.addEventListener(event, attrs.on[event]);
          });
        } else if (attrs[key] !== null && attrs[key] !== undefined) node.setAttribute(key, attrs[key]);
      });
    }
    for (var i = 2; i < arguments.length; i++) {
      var child = arguments[i];
      if (child === null || child === undefined) continue;
      if (Array.isArray(child)) child.forEach(function (item) { if (item) node.appendChild(item); });
      else if (typeof child === "string") node.appendChild(document.createTextNode(child));
      else node.appendChild(child);
    }
    return node;
  }

  function svgEl(tag, attrs) {
    var node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (attrs[key] !== null && attrs[key] !== undefined) node.setAttribute(key, attrs[key]);
    });
    return node;
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function stable(value) {
    if (Array.isArray(value)) return value.map(stable);
    if (value && typeof value === "object") {
      var out = {};
      Object.keys(value).sort().forEach(function (key) {
        if (key !== "generated_at") out[key] = stable(value[key]);
      });
      return out;
    }
    return value;
  }

  function signature(value) {
    try { return JSON.stringify(stable(value)); } catch (error) { return ""; }
  }

  function api(path, params) {
    var url = new URL(BASE + path, location.origin);
    url.searchParams.set("token", TOKEN);
    Object.keys(params || {}).forEach(function (key) {
      if (params[key] !== null && params[key] !== undefined && params[key] !== "") {
        url.searchParams.set(key, params[key]);
      }
    });
    return fetch(url.toString(), { headers: { "X-KDA-Token": TOKEN } }).then(function (response) {
      return response.json().catch(function () { return { error: "invalid_json" }; }).then(function (body) {
        if (!response.ok) throw new Error(body.message || body.error || ("HTTP " + response.status));
        return body;
      });
    });
  }

  function fmtScore(value) {
    if (value === null || value === undefined || value === "") return "—";
    var number = Number(value);
    if (!isFinite(number)) return String(value);
    if (Math.abs(number) >= 100) return number.toFixed(1);
    if (Math.abs(number) >= 10) return number.toFixed(2);
    return number.toFixed(4);
  }

  function fmtPct(value) {
    var number = Number(value);
    if (!isFinite(number)) return "—";
    return (number * 100).toFixed(1) + "%";
  }

  function shortSha(sha) {
    return sha ? String(sha).slice(0, 10) : "—";
  }

  function fmtTime(value) {
    if (!value) return "—";
    var date = new Date(value);
    if (isNaN(date.getTime())) return String(value);
    return date.toLocaleString("zh-CN", { hour12: false });
  }

  function fmtClock(value) {
    if (!value) return "—";
    var date = new Date(value);
    if (isNaN(date.getTime())) return String(value);
    return date.toLocaleTimeString("zh-CN", { hour12: false });
  }
  function fmtCount(value) {
    return typeof value === "number" && isFinite(value) ? Math.round(value).toLocaleString("zh-CN") : "—";
  }

  function renderCost() {
    var section = document.getElementById("cost-card");
    var summaryBox = document.getElementById("cost-summary");
    var body = document.getElementById("cost-body");
    var empty = document.getElementById("cost-empty");
    var caption = document.getElementById("cost-caption");
    clear(summaryBox);
    clear(body);
    if (state.operatorView || !state.run) { section.hidden = true; return; }
    section.hidden = false;
    var usage = state.run.usage || (state.run.summary || {}).usage || {};
    var rounds = state.run.rounds || [];
    var populated = rounds.filter(function (round) { return !!round.usage; });
    caption.textContent = usage.invocations
      ? usage.reported_invocations + "/" + usage.invocations + " 次调用有 usage 回执；缺失字段不计为零。"
      : "旧运行没有模型调用 usage 记录。";
    if (usage.invocations) {
      addSummary(summaryBox, "模型耗时", usage.duration_ms === undefined ? "—" : (usage.duration_ms / 1000).toFixed(1) + " s");
      addSummary(summaryBox, "模型轮数", fmtCount(usage.num_turns));
      addSummary(summaryBox, "费用", usage.total_cost_usd === undefined ? "—" : fmtScore(usage.total_cost_usd) + " USD");
      Object.keys(usage.tokens || {}).sort().forEach(function (key) { addSummary(summaryBox, key, fmtCount(usage.tokens[key])); });
    }
    rounds.forEach(function (round) {
      var item = round.usage;
      if (!item) return;
      var tokens = Object.values(item.modelUsage || {}).reduce(function (sum, model) {
        return sum + Object.keys(model || {}).filter(function (key) { return key.toLowerCase().includes("token"); })
          .reduce(function (part, key) { return part + (typeof model[key] === "number" ? model[key] : 0); }, 0);
      }, 0);
      body.appendChild(el("tr", null,
        el("td", { class: "mono", text: round.id }),
        el("td", { class: "num", text: fmtCount(item.num_turns) }),
        el("td", { class: "num", text: item.duration_ms === undefined ? "—" : (item.duration_ms / 1000).toFixed(1) + " s" }),
        el("td", { class: "num", text: tokens ? fmtCount(tokens) : "—" }),
        el("td", { class: "num", text: item.total_cost_usd === undefined ? "—" : fmtScore(item.total_cost_usd) + " USD" })
      ));
    });
    empty.hidden = populated.length > 0;
  }

  function statusBadge(status) {
    var text = status || "unknown";
    var klass = "badge";
    if (["passed", "done", "returned", "target_met", "accepted", "finished", "recorded", "reviewed", "completed", "evaluated"].indexOf(text) >= 0) klass += " ok";
    else if (["failed", "raised", "blocked", "requires_attention", "stale", "timeout"].indexOf(text) >= 0) klass += " bad";
    else if (["awaiting_source_review", "awaiting_preflight_source_review", "running", "no_change", "pending"].indexOf(text) >= 0) klass += " warn";
    else klass += " info";
    return el("span", { class: klass, text: text });
  }

  function evidenceReason(formal) {
    var evidence = (formal && formal.evidence) || {};
    return evidence.reason || "正式评测声明的源码与 candidate.py 字节不一致";
  }

  function evidenceBadge(formal) {
    if (!formal) return el("span", { class: "muted", text: "—" });
    if (formal.evidence_verified === false) {
      return el("span", { class: "badge bad", text: "证据不符", title: evidenceReason(formal) });
    }
    if (formal.evidence_verified === true) {
      return el("span", { class: "badge ok", text: "已校验" });
    }
    return el("span", { class: "badge", text: "未校验", title: "缺少 candidate.py 或声明的源码身份" });
  }

  function startSourceLabel(start) {
    if (!start) return "—";
    return (start.from_run || "来源") + " · " + shortSha(start.from_source_sha256);
  }

  function runStatusBadge(status) {
    if (!status) return el("span", { class: "badge", text: "—" });
    var tone = status.tone || "info";
    return el("span", {
      class: "badge " + tone,
      text: status.label || status.code,
      title: status.reason || status.detail || ""
    });
  }

  function showError(error) {
    var banner = document.getElementById("error");
    if (!error) { banner.hidden = true; banner.textContent = ""; return; }
    banner.hidden = false;
    banner.textContent = String(error.message || error);
  }

  function setConnection(text, klass) {
    var node = document.getElementById("connection");
    node.textContent = text;
    node.className = "pill " + (klass || "pill-muted");
  }

  function setLastUpdated() {
    var node = document.getElementById("last-updated");
    if (!node) return;
    var now = new Date();
    node.textContent = "更新 " + fmtClock(now.toISOString());
    node.title = "最近一次成功刷新：" + fmtTime(now.toISOString());
  }

  // ------------------------------------------------------------ 导航

  function updateUrl() {
    var params = new URLSearchParams();
    if (state.devicesActive) params.set("view", "devices");
    else if (state.overviewActive) params.set("view", "overview");
    if (state.devicesActive && state.deviceKey) params.set("device", state.deviceKey);
    if (state.runId) params.set("run", state.runId);
    if (state.roundId) params.set("round", state.roundId);
    if (TOKEN) params.set("token", TOKEN);
    history.replaceState(null, "", location.pathname + (params.toString() ? "?" + params.toString() : ""));
  }

  function loadRuns() {
    return Promise.all([api("/api/runs"), api("/api/operators")]).then(function (values) {
      state.runs = values[0].runs || [];
      state.operators = values[1].rows || [];
      var runsSignature = signature(state.runs);
      var operatorsSignature = signature(state.operators);
      if (runsSignature !== state.runsSignature || operatorsSignature !== state.operatorsSignature) {
        state.runsSignature = runsSignature;
        state.operatorsSignature = operatorsSignature;
        renderSidebar();
      }
      setConnection("已连接", "pill-ok");
      setLastUpdated();
    }).catch(function (error) {
      setConnection("连接失败", "pill-bad");
      showError(error);
      throw error;
    });
  }

  function loadDoctor() {
    return api("/api/doctor").then(function (doctor) {
      state.doctor = doctor;
      renderOnboarding();
    }).catch(function () {
      // 旧版 dashboard 没有 /api/doctor；保留可用界面。
    });
  }

  function selectRun(runId) {
    hideDevices();
    hideOverview();
    state.runId = runId;
    state.roundId = null;
    state.operatorView = null;
    state.diff = null;
    updateUrl();
    loadRun();
  }

  function loadRun() {
    if (!state.runId) return Promise.resolve();
    state.loading = true;
    return api("/api/state", { run: state.runId }).then(function (run) {
      state.run = run;
      var operator = run.run && run.run.operator;
      var historyRequest = operator ? api("/api/history", { operator: operator }) : Promise.resolve(null);
      return historyRequest.then(function (history) {
        state.history = history;
        var rounds = run.rounds || [];
        if (state.roundId) {
          var exists = rounds.some(function (round) { return round.id === state.roundId; });
          if (!exists) state.roundId = null;
        }
        if (!state.roundId && rounds.length) state.roundId = rounds[rounds.length - 1].id;
        updateUrl();
        state.viewSignature = signature({ run: state.run, history: state.history });
        renderAll();
      });
    }).catch(function (error) {
      showError(error);
    }).then(function () {
      state.loading = false;
    });
  }

  function refresh() {
    if (document.hidden || state.loading) return;
    loadRuns().catch(function () {});
    if (state.devicesActive) { loadDevices(); return; }
    if (state.overviewActive) { loadOverview(); return; }
    if (!state.runId) return;
    api("/api/state", { run: state.runId }).then(function (run) {
      var operator = run.run && run.run.operator;
      var currentRound = state.roundId;
      return api("/api/history", { operator: operator }).then(function (history) {
        var next = signature({ run: run, history: history });
        state.run = run;
        state.history = history;
        if (currentRound) state.roundId = currentRound;
        if (next === state.viewSignature) {
          setConnection("已连接", "pill-ok");
          return;
        }
        state.viewSignature = next;
        renderAll();
      });
    }).catch(function (error) {
      setConnection("刷新失败", "pill-bad");
      showError(error);
    });
  }

  function showOperator(name, seriesKey, deviceKey, machineKey) {
    hideDevices();
    hideOverview();
    state.operatorView = { name: name, detail: null, history: null };
    state.historySeries = seriesKey || null;
    state.runId = null;
    state.roundId = null;
    state.diff = null;
    updateUrl();
    Promise.all([api("/api/operator", { operator: name }), api("/api/history", { operator: name })])
      .then(function (values) {
        state.operatorView.detail = values[0];
        state.operatorView.history = values[1];
        state.history = values[1];
        if (!state.historySeries && (deviceKey || machineKey)) {
          var match = (values[1].series || []).filter(function (item) {
            return deviceKey ? item.device_key === deviceKey : item.machine_key === machineKey;
          }).sort(function (a, b) {
            return String(b.last_at || "").localeCompare(String(a.last_at || ""));
          })[0];
          if (match) state.historySeries = match.key;
        }
        if (state.historySeries && !(values[1].series || []).some(function (item) { return item.key === state.historySeries; })) {
          state.historySeries = null;
        }
        renderAll();
      }).catch(function (error) {
        showError(error);
      });
  }

  // ------------------------------------------------------------ 总览

  function showOverview() {
    hideDevices();
    state.overviewActive = true;
    state.runId = null;
    state.roundId = null;
    state.operatorView = null;
    state.diff = null;
    document.getElementById("run-view").classList.add("hidden");
    document.getElementById("overview").classList.remove("hidden");
    state.overviewSignature = null;
    updateUrl();
    loadOverview();
  }

  function hideOverview() {
    if (!state.overviewActive) return;
    state.overviewActive = false;
    document.getElementById("overview").classList.add("hidden");
    document.getElementById("run-view").classList.remove("hidden");
  }

  function loadOverview() {
    state.loading = true;
    return api("/api/overview").then(function (overview) {
      var next = signature(overview);
      state.overview = overview;
      if (next === state.overviewSignature) return;
      state.overviewSignature = next;
      renderAll();
    }).catch(function (error) {
      showError(error);
    }).then(function () {
      state.loading = false;
    });
  }

  // ------------------------------------------------------------ 设备视图

  function showDevices(deviceKey) {
    hideOverview();
    state.devicesActive = true;
    state.overviewActive = false;
    state.operatorView = null;
    state.runId = null;
    state.roundId = null;
    state.diff = null;
    state.deviceKey = deviceKey || null;
    document.getElementById("run-view").classList.add("hidden");
    document.getElementById("overview").classList.add("hidden");
    document.getElementById("devices").classList.remove("hidden");
    state.devicesSignature = null;
    updateUrl();
    loadDevices();
  }

  function hideDevices() {
    if (!state.devicesActive) return;
    state.devicesActive = false;
    state.deviceKey = null;
    document.getElementById("devices").classList.add("hidden");
    document.getElementById("run-view").classList.remove("hidden");
  }

  function loadDevices() {
    state.loading = true;
    return api("/api/devices").then(function (data) {
      var next = signature(data);
      state.devicesData = data;
      if (next === state.devicesSignature) return;
      state.devicesSignature = next;
      renderAll();
    }).catch(function (error) {
      showError(error);
    }).then(function () {
      state.loading = false;
    });
  }

  function renderDevices() {
    var data = state.devicesData || {};
    var devices = data.devices || [];
    var totals = data.totals || {};
    var header = document.getElementById("devices-header");
    clear(header);
    header.appendChild(el("div", { class: "title" },
      el("div", { class: "operator", text: "服务器与设备" }),
      el("div", { class: "sub" },
        el("span", { text: data.distribution || "未找到分发根" })
      )
    ));
    var cards = document.getElementById("device-cards");
    clear(cards);
    [
      ["服务器", totals.machines || 0],
      ["设备记录", totals.devices || 0],
      ["算子", totals.operators || 0],
      ["已登记运行", totals.runs || 0],
      ["正式评测点", totals.formal_points || 0]
    ].forEach(function (item) {
      cards.appendChild(el("div", { class: "overview-card" },
        el("span", { class: "label", text: item[0] }),
        el("span", { class: "value", text: String(item[1]) })
      ));
    });
    var body = document.getElementById("device-body");
    clear(body);
    document.getElementById("device-empty").hidden = devices.length > 0;
    devices = devices.slice().sort(function (a, b) {
      return String(a.machine_key || "").localeCompare(String(b.machine_key || ""))
        || String(a.device_label || "").localeCompare(String(b.device_label || ""));
    });
    devices.forEach(function (device, index) {
      var selected = state.deviceKey === device.key;
      var firstOnServer = index === 0 || devices[index - 1].machine_key !== device.machine_key;
      var serverRows = firstOnServer ? devices.filter(function (item) {
        return item.machine_key === device.machine_key;
      }).length : 0;
      body.appendChild(el("tr", {
        tabindex: "0",
        "aria-current": selected ? "true" : "false",
        on: {
          click: function () {
            state.deviceKey = device.key;
            updateUrl();
            renderDevices();
          },
          keydown: function (event) {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              state.deviceKey = device.key;
              updateUrl();
              renderDevices();
            }
          }
        }
      },
        firstOnServer ? el("td", { class: "server-cell", rowspan: String(serverRows),
          text: device.machine_label || device.machine || "未记录服务器" }) : null,
        el("td", null, el("strong", { text: deviceLabel(device.device_label) })),
        el("td", { text: device.backend || "—" }),
        el("td", { class: "muted", text: (device.reference_kinds || []).join(" · ") || "—" }),
        el("td", { class: "num", text: String(device.operator_count || 0) }),
        el("td", { class: "num", text: String((device.runs || []).length) }),
        el("td", { class: "num", text: String(device.formal_points || 0) }),
        el("td", { class: "muted", text: fmtTime(device.last_at) })
      ));
    });
    var detail = document.getElementById("device-detail");
    var chosen = devices.find(function (item) { return item.key === state.deviceKey; });
    if (!chosen) {
      detail.classList.add("hidden");
      return;
    }
    detail.classList.remove("hidden");
    document.getElementById("device-detail-title").textContent =
      [chosen.machine_label || chosen.machine, deviceLabel(chosen.device_label),
       chosen.backend || "backend"].filter(Boolean).join(" · ");
    var operatorBody = document.getElementById("device-operators-body");
    clear(operatorBody);
    (chosen.operators || []).forEach(function (row) {
      operatorBody.appendChild(el("tr", {
        tabindex: "0",
        on: {
          click: function () { showOperator(row.operator, row.series_key); },
          keydown: function (event) {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              showOperator(row.operator, row.series_key);
            }
          }
        }
      },
        el("td", null, el("span", { text: row.operator })),
        el("td", { class: "num", text: row.best_score === null || row.best_score === undefined ? "—" : fmtScore(row.best_score) }),
        el("td", { text: row.reference_kind || "—" }),
        el("td", { class: "num", text: String(row.formal_points || 0) }),
        el("td", { class: "num", text: String(row.runs || 0) })
      ));
    });
    var runBody = document.getElementById("device-runs-body");
    clear(runBody);
    (chosen.runs || []).forEach(function (run) {
      runBody.appendChild(el("tr", {
        tabindex: "0",
        on: {
          click: function () { selectRun(run.id); },
          keydown: function (event) {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              selectRun(run.id);
            }
          }
        }
      },
        el("td", { class: "mono", text: run.id || "—" }),
        el("td", { text: run.operator || "—" }),
        el("td", null, runStatusBadge(run.status)),
        el("td", { class: "muted", text: run.policy || "—" }),
        el("td", { class: "muted", text: fmtTime(run.created_at) })
      ));
    });
  }

  function renderOverview() {
    var overview = state.overview || {};
    var totals = overview.totals || {};
    var header = document.getElementById("overview-header");
    clear(header);
    header.appendChild(el("div", { class: "title" },
      el("div", { class: "operator", text: "总览" }),
      el("div", { class: "sub" },
        el("span", { text: overview.distribution || "未找到分发根" })
      )
    ));

    var cards = document.getElementById("overview-cards");
    clear(cards);
    [
      ["算子总数", totals.operators || 0],
      ["已接收", totals.accepted || 0],
      ["已登记运行", totals.runs || 0],
      ["正式评测点", totals.formal_points || 0],
      ["未计分尝试", totals.attempts || 0],
      ["证据未通过", totals.unverified_points || 0]
    ].forEach(function (item) {
      cards.appendChild(el("div", { class: "overview-card" + (item[0] === "证据未通过" && item[1] ? " warn" : "") },
        el("span", { class: "label", text: item[0] }),
        el("span", { class: "value", text: String(item[1]) })
      ));
    });

    renderOverviewChart();
    renderOverviewTable();
    renderOverviewRecent();
  }

  function overviewOperatorBest(row) {
    var best = row.best_score === null || row.best_score === undefined
      ? -Infinity : Number(row.best_score);
    (row.series || []).forEach(function (item) {
      if (item.best !== null && item.best !== undefined) {
        best = Math.max(best, Number(item.best));
      }
    });
    return best;
  }

  function overviewSortedOperators() {
    return ((state.overview && state.overview.operators) || []).slice().sort(function (a, b) {
      return overviewOperatorBest(b) - overviewOperatorBest(a);
    });
  }

  function overviewSeriesRows() {
    var rows = [];
    overviewSortedOperators().forEach(function (operatorRow) {
      var series = (operatorRow.series || []).slice().sort(function (a, b) {
        return (Number(b.best) || -Infinity) - (Number(a.best) || -Infinity);
      });
      series.forEach(function (item) {
        if (item.best === null || item.best === undefined) return;
        rows.push({
          operator: operatorRow.operator,
          seriesKey: item.key,
          machine: item.machine_label || item.machine || "",
          device: deviceLabel(item.device_label),
          best: item.best,
          fullPassed: !!(item.best_point && item.best_point.full_passed)
        });
      });
    });
    rows.sort(function (a, b) { return Number(b.best) - Number(a.best); });
    return rows;
  }

  function renderOverviewChart() {
    var box = document.getElementById("overview-chart");
    var empty = document.getElementById("overview-empty");
    var legend = document.getElementById("overview-legend");
    clear(box);
    clear(legend);
    legend.appendChild(el("span", null, el("i", { class: "swatch-ok" }), "最佳正式"));
    legend.appendChild(el("span", null, el("i", { class: "swatch-best" }), "1.0 参考"));
    var rows = overviewSeriesRows().slice(0, 24);
    if (!rows.length) {
      empty.hidden = false;
      box.hidden = true;
      return;
    }
    empty.hidden = true;
    box.hidden = false;

    var W = 940, rowH = 36, left = 192, right = 76, top = 26, bottom = 28;
    var H = top + bottom + rows.length * rowH;
    var values = rows.map(function (row) { return Number(row.best) || 0; });
    var max = Math.max.apply(null, values);
    max = Math.max(1, max * 1.08);
    var innerW = W - left - right;
    var x = function (value) { return left + (Math.max(0, Number(value) || 0) / max) * innerW; };

    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "分设备算子最佳正式分数" });
    for (var tick = 0; tick <= 4; tick++) {
      var value = (max * tick) / 4;
      var px = x(value);
      svg.appendChild(svgEl("line", { x1: px, y1: top - 6, x2: px, y2: H - bottom + 4, class: "grid-line" }));
      var label = svgEl("text", { x: px, y: H - 8, "text-anchor": "middle", class: "axis-label" });
      label.textContent = fmtScore(value);
      svg.appendChild(label);
    }
    svg.appendChild(svgEl("line", { x1: x(1), y1: top - 6, x2: x(1), y2: H - bottom + 4, class: "ref-line" }));

    rows.forEach(function (row, index) {
      var y = top + index * rowH;
      var place = [row.machine, row.device].filter(Boolean).join(" · ");
      var group = svgEl("g", {
        class: "ov-row", tabindex: "0", role: "button",
        "aria-label": row.operator + " " + place + " 最佳正式 " + fmtScore(row.best)
      });
      var name = svgEl("text", { x: left - 10, y: y + rowH / 2 - 2, "text-anchor": "end", class: "ov-name" });
      name.textContent = row.operator;
      group.appendChild(name);
      var sub = svgEl("text", { x: left - 10, y: y + rowH / 2 + 11, "text-anchor": "end", class: "ov-sub" });
      sub.textContent = place || "设备未知";
      group.appendChild(sub);
      group.appendChild(svgEl("rect", {
        x: left, y: y + 9, width: Math.max(2, x(row.best) - left), height: 18,
        rx: 2, class: row.fullPassed ? "ov-bar ok" : "ov-bar"
      }));
      var score = svgEl("text", { x: x(row.best) + 6, y: y + rowH / 2 + 4, class: "ov-score" });
      score.textContent = fmtScore(row.best);
      group.appendChild(score);
      group.addEventListener("click", function () { showOperator(row.operator, row.seriesKey); });
      group.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          showOperator(row.operator, row.seriesKey);
        }
      });
      svg.appendChild(group);
    });
    box.appendChild(svg);
  }

  function renderOverviewTable() {
    var body = document.getElementById("overview-body");
    var empty = document.getElementById("overview-table-empty");
    clear(body);
    var rows = [];
    overviewSortedOperators().forEach(function (row) {
      var series = (row.series || []).slice().sort(function (a, b) {
        return (Number(b.best) || -Infinity) - (Number(a.best) || -Infinity);
      });
      if (!series.length) rows.push({ row: row, item: null });
      else series.forEach(function (item) { rows.push({ row: row, item: item }); });
    });
    rows.sort(function (a, b) {
      var left = a.item ? a.item.best : a.row.best_score;
      var right = b.item ? b.item.best : b.row.best_score;
      return (right === null || right === undefined ? -Infinity : Number(right))
        - (left === null || left === undefined ? -Infinity : Number(left));
    });
    empty.hidden = rows.length > 0;
    rows.forEach(function (entry) {
      var row = entry.row;
      var item = entry.item;
      var bestScore = item ? item.best : row.best_score;
      var bestFull = item ? !!(item.best_point && item.best_point.full_passed) : row.best_full_passed;
      var bestClass = bestScore === null || bestScore === undefined ? "" : (bestFull ? "ok" : "bad");
      var deviceRuns = item ? state.runs.filter(function (run) {
        return run.operator === row.operator && run.device_key === item.device_key;
      }) : [];
      var runCount = item ? deviceRuns.length : (row.runs || 0);
      var latestStatus = item ? (deviceRuns[0] && deviceRuns[0].status) : row.latest_run_status;
      var machine = item
        ? (item.machine_label || item.machine || "")
        : (row.best_machine || "");
      var device = deviceLabel(item ? item.device_label : row.best_device);
      var formalPoints = item ? (item.points || 0) : (row.formal_points || 0);
      var lastAt = item ? item.last_at : row.last_at;
      body.appendChild(el("tr", {
        tabindex: "0",
        on: {
          click: function () { showOperator(row.operator, item ? item.key : null); },
          keydown: function (event) {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              showOperator(row.operator, item ? item.key : null);
            }
          }
        }
      },
        el("td", null, el("span", { class: row.accepted ? "ok" : "", text: row.operator })),
        el("td", null,
          statusBadge(row.status || "unknown"),
          row.unverified_points ? el("span", { class: "badge bad", text: "证据 " + row.unverified_points, title: "该算子的正式点中存在源码绑定失败" }) : null
        ),
        el("td", { class: "num", text: row.cann_score === null || row.cann_score === undefined ? "—" : fmtScore(row.cann_score) }),
        el("td", { class: "num " + bestClass, text: bestScore === null || bestScore === undefined ? "—" : fmtScore(bestScore) }),
        el("td", { class: "muted", title: item ? item.key : (row.best_series_key || "") },
          el("div", { class: "nowrap", text: machine || "—" }),
          device ? el("div", { class: "mono nowrap", text: device }) : null
        ),
        el("td", { class: "num", text: String(runCount) }),
        el("td", null, latestStatus ? runStatusBadge(latestStatus) : el("span", { class: "muted", text: "—" })),
        el("td", { class: "num", text: String(formalPoints) }),
        el("td", { class: "num", text: String(row.attempts || 0) }),
        el("td", { class: "muted", text: fmtTime(lastAt) })
      ));
    });
  }

  function renderOverviewRecent() {
    var body = document.getElementById("overview-recent");
    var empty = document.getElementById("overview-recent-empty");
    clear(body);
    var rows = (state.overview && state.overview.recent) || [];
    empty.hidden = rows.length > 0;
    rows.forEach(function (row) {
      body.appendChild(el("tr", {
        tabindex: "0",
        on: {
          click: function () { openOverviewPoint(row); },
          keydown: function (event) {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              openOverviewPoint(row);
            }
          }
        }
      },
        el("td", { class: "mono", text: fmtTime(row.timestamp) }),
        el("td", { text: row.operator }),
        el("td", { class: "muted", text: row.machine_label || row.machine || "—" }),
        el("td", { class: "muted", text: deviceLabel(row.device_label) }),
        el("td", { class: "mono", text: row.round || "—" }),
        el("td", { class: "num " + (row.evidence_verified === false ? "bad" : (row.full_passed ? "ok" : "bad")),
                   text: fmtScore(row.score),
                   title: row.evidence_verified === false ? "证据绑定失败：声明源码与 candidate.py 不一致" : null }),
        el("td", null,
          statusBadge(row.full_passed ? "passed" : (row.decision || "unknown")),
          row.evidence_verified === false ? el("span", { class: "badge bad", text: "证据不符" }) : null
        ),
        el("td", { class: "mono", text: shortSha(row.source_sha256) })
      ));
    });
  }

  function openOverviewPoint(row) {
    if (!row.run_id) return;
    hideOverview();
    state.runId = row.run_id;
    state.roundId = row.round || null;
    state.operatorView = null;
    state.diff = null;
    updateUrl();
    loadRun();
  }

  function deviceLabel(value) {
    if (!value || value === "未记录设备" || / device \?$/.test(value)) return "型号未记录";
    if (/^(?:(?:cuda|hip|npu):?)?\d+(?:,\d+)*$/.test(value)) return "型号未记录（" + value + "）";
    return value;
  }

  // ------------------------------------------------------------ 侧栏

  function renderSidebar() {
    var runFilter = (document.getElementById("run-filter").value || "").toLowerCase();
    var operatorFilter = (document.getElementById("operator-filter").value || "").toLowerCase();
    document.getElementById("overview-entry").setAttribute("aria-current", state.overviewActive ? "true" : "false");
    document.getElementById("devices-entry").setAttribute("aria-current", state.devicesActive ? "true" : "false");

    var runs = state.runs.filter(function (run) {
      var text = (String(run.id) + " " + String(run.operator) + " "
        + String(run.machine_label || run.machine || "") + " "
        + String(run.device_label || "")).toLowerCase();
      return !runFilter || text.indexOf(runFilter) >= 0;
    });
    var runCount = document.getElementById("run-count");
    if (runCount) runCount.textContent = runFilter ? runs.length + " / " + state.runs.length : String(state.runs.length);
    var runList = document.getElementById("run-list");
    clear(runList);
    if (!runs.length) runList.appendChild(el("li", { class: "empty", text: "尚无运行。" }));
    var groups = {};
    runs.forEach(function (run) {
      var key = run.machine_key || "unknown";
      if (!groups[key]) {
        groups[key] = {
          machine: run.machine_label || run.machine || "",
          runs: [],
          devices: {}
        };
      }
      groups[key].runs.push(run);
      var hardware = deviceLabel(run.device_label);
      if (hardware.indexOf("型号未记录") !== 0) {
        groups[key].devices[hardware] = true;
      }
    });
    Object.keys(groups).forEach(function (key) {
      var group = groups[key];
      var collapsed = Object.prototype.hasOwnProperty.call(state.runGroupCollapsed, key)
        ? state.runGroupCollapsed[key] : false;
      var head = el("button", {
        type: "button",
        class: "run-group-head",
        "aria-expanded": collapsed ? "false" : "true",
        on: {
          click: function () {
            state.runGroupCollapsed[key] = !collapsed;
            renderSidebar();
          }
        }
      },
        el("span", { class: "server-heading" },
          el("span", { class: "machine", text: "服务器 · " + (group.machine || "未记录") }),
          Object.keys(group.devices).length ? el("span", { class: "server-hardware",
            text: Object.keys(group.devices).join(" / ") }) : null
        ),
        el("span", { class: "count", text: String(group.runs.length) }),
        el("span", { class: "chevron", text: collapsed ? "\u25b8" : "\u25be" })
      );
      var item = el("li", { class: "run-group" }, head);
      if (!collapsed) {
        var sub = el("ul", { class: "run-group-list" });
        group.runs.forEach(function (run) {
          var selected = run.id === state.runId;
          sub.appendChild(el("li", null,
            el("button", {
              type: "button",
              "aria-current": selected ? "true" : "false",
              title: run.id,
              on: { click: function () { selectRun(run.id); } }
            },
              el("span", { class: "name", text: run.operator || run.id }),
              el("span", { class: "meta" },
                runStatusBadge(run.status),
                el("span", { text: fmtTime(run.created_at) })
              ),
              el("span", { class: "meta run-hardware",
                text: [run.backend || "后端未记录", deviceLabel(run.device_label)].join(" · ")
              })
            )
          ));
        });
        item.appendChild(sub);
      }
      runList.appendChild(item);
    });

    var operators = state.operators.filter(function (row) {
      return !operatorFilter || String(row.operator).toLowerCase().indexOf(operatorFilter) >= 0;
    });
    var operatorCount = document.getElementById("operator-count");
    if (operatorCount) operatorCount.textContent = operatorFilter ? operators.length + " / " + state.operators.length : String(state.operators.length);
    var operatorList = document.getElementById("operator-list");
    clear(operatorList);
    if (!operators.length) operatorList.appendChild(el("li", { class: "empty", text: "尚无算子索引。" }));

    var deviceGroups = {};
    state.runs.forEach(function (run) {
      if (!run.operator) return;
      var key = run.machine_key || "unknown";
      if (!deviceGroups[key]) {
        deviceGroups[key] = {
          key: key,
          machine: run.machine_label || run.machine || "",
          names: {}
        };
      }
      deviceGroups[key].names[run.operator] = true;
    });
    var assigned = {};
    var groups = Object.keys(deviceGroups).map(function (key) {
      var source = deviceGroups[key];
      var rows = operators.filter(function (row) { return source.names[row.operator]; });
      rows.forEach(function (row) { assigned[row.operator] = true; });
      return { key: key, machine: source.machine,
               rows: rows, defaultCollapsed: false };
    });
    var unassigned = operators.filter(function (row) { return !assigned[row.operator]; });
    if (unassigned.length) {
      groups.push({ key: "__unassigned__", machine: "未登记运行", device: "",
                    rows: unassigned, defaultCollapsed: true });
    }
    groups = groups.filter(function (group) { return group.rows.length > 0; });
    groups.forEach(function (group) {
      var focusedHere = !state.overviewActive && state.operatorView
        && group.rows.some(function (row) { return row.operator === state.operatorView.name; });
      var hasExplicit = Object.prototype.hasOwnProperty.call(state.groupCollapsed, group.key);
      var collapsed = hasExplicit
        ? state.groupCollapsed[group.key]
        : (focusedHere || operatorFilter ? false : group.defaultCollapsed);
      var head = el("button", {
        type: "button",
        class: "operator-group-head",
        "aria-expanded": collapsed ? "false" : "true",
        on: {
          click: function () {
            state.groupCollapsed[group.key] = !collapsed;
            renderSidebar();
          }
        }
      },
        el("span", { class: "machine", text: group.key === "__unassigned__"
          ? group.machine : "服务器 · " + (group.machine || "未记录") }),
        el("span", { class: "count", text: String(group.rows.length) }),
        el("span", { class: "chevron", text: collapsed ? "\u25b8" : "\u25be" })
      );
      var item = el("li", { class: "operator-group" }, head);
      if (!collapsed) {
        var sub = el("ul", { class: "operator-group-list" });
        group.rows.forEach(function (row) {
          var focused = !state.overviewActive && state.operatorView && state.operatorView.name === row.operator;
          sub.appendChild(el("li", null,
            el("button", {
              type: "button",
              "aria-current": focused ? "true" : "false",
              title: row.status || "",
              on: {
                click: function () {
                  showOperator(row.operator, null, null,
                               group.key === "__unassigned__" ? null : group.key);
                }
              }
            },
              el("span", { class: row.accepted ? "ok" : "", text: row.operator }),
              el("span", { class: "score", text: row.cann_score === null || row.cann_score === undefined ? "—" : fmtScore(row.cann_score) })
            )
          ));
        });
        item.appendChild(sub);
      }
      operatorList.appendChild(item);
    });
  }

  // ------------------------------------------------------------ 环境引导

  function renderOnboarding() {
    var box = document.getElementById("onboarding");
    clear(box);
    var doctor = state.doctor;
    if (!doctor) { box.hidden = true; return; }
    var checks = doctor.checks || {};
    var distribution = checks.distribution || {};
    var importCheck = checks.hgkda_import || {};
    var operators = checks.operators || {};
    var environment = checks.environment || {};
    var blockers = [];
    var warnings = [];
    if (!distribution.ok) {
      blockers.push(["分发根", distribution.detail || "未找到包含 hgkda/ 与 operators/ 的目录"]);
    }
    if (!importCheck.ok) {
      blockers.push(["hgkda 导入", importCheck.error || ("解释器 " + (importCheck.interpreter || "—"))]);
    }
    if (!operators.ok) {
      blockers.push(["算子交付", operators.path ? (operators.path + " 缺少 index.json") : "未找到 operators/index.json"]);
    }
    if (!environment.present) {
      warnings.push(["设备环境", environment.path ? "现有环境文件不是有效的 JSON 对象。" : "未保存设备环境；浏览交付与历史不受影响。"]);
    }
    if (!blockers.length && !warnings.length) { box.hidden = true; return; }
    box.hidden = false;

    box.appendChild(el("h2", { text: blockers.length ? "还需要配置 HG-KDA" : "设备环境尚未配置" }));
    var discovery = checks.discovery;
    if (discovery) {
      var draft = discovery.environment || {};
      var model = draft.device_identity && draft.device_identity.name;
      var backends = Object.keys(discovery.devices || {});
      var detected = [draft.machine_id, draft.backend, model].filter(Boolean).join(" · ");
      if (detected || backends.length) warnings.push(["探测结果", detected || backends.join(" / ")]);
      if ((discovery.missing || []).length) warnings.push(["待补充", discovery.missing.join("、")]);
    }
    var list = el("ul");
    blockers.concat(warnings).forEach(function (row) {
      list.appendChild(el("li", null,
        el("strong", { text: row[0] + "：" }),
        el("span", { text: row[1] })
      ));
    });
    box.appendChild(list);
    var commands = [];
    if (!distribution.ok) commands.push('kda_configure(distribution="/path/to/Ascend-Optimization")');
    if (!environment.present) commands.push('kda_configure(discover=true)');
    if (commands.length) {
      box.appendChild(el("p", { text: "请在 dsh 会话中让 agent 调用以下工具。插件会探测本机环境，只需补充未发现的配置；保存后可点击“重新检查”。" }));
      box.appendChild(el("pre", { text: commands.join("\n") }));
    }
    box.appendChild(el("div", { class: "onboarding-actions" },
      el("button", {
        class: "button", type: "button", text: "重新检查",
        on: { click: function () { reload(); } }
      })
    ));
  }

  // ------------------------------------------------------------ 顶部与流程

  function renderHeader() {
    var box = document.getElementById("run-header");
    clear(box);
    if (state.operatorView) {
      var detail = state.operatorView.detail || {};
      var index = detail.index || {};
      var manifest = detail.manifest || {};
      var source = detail.source || {};
      box.appendChild(el("div", { class: "title" },
        el("div", { class: "operator", text: detail.operator }),
        el("div", { class: "sub" },
          el("span", { text: index.status || "未收录" }),
          el("span", { text: "正式用例 " + (manifest.formal_cases || "—") }),
          el("span", { text: "已登记运行 " + ((detail.runs || []).length) })
        )
      ));
      box.appendChild(el("div", { class: "facts" },
        fact("交付分数", index.cann_score === null || index.cann_score === undefined ? "—" : fmtScore(index.cann_score), "big"),
        fact("源码 SHA", shortSha(source.sha256)),
        fact("清单一致", source.matches_manifest ? "是" : "否")
      ));
      return;
    }
    if (!state.run) {
      box.appendChild(el("div", { class: "title" },
        el("div", { class: "operator", text: "选择运行或算子" })
      ));
      box.appendChild(el("p", { class: "muted", text: "还没有运行：在会话中调用 kda_operators 选择算子，再调用 kda_start 建立运行。" }));
      return;
    }
    var run = state.run.run || {};
    var status = state.run.status || {};
    var summary = state.run.summary || {};
    var best = summary.best || null;
    var statusKlass = status.tone === "ok" ? "pill-ok"
      : status.tone === "bad" ? "pill-bad"
      : status.tone === "info" ? "pill-muted" : "pill-warn";
    box.appendChild(el("div", { class: "title" },
      el("div", { class: "operator", text: run.operator || "运行" }),
      el("div", { class: "sub" },
        el("span", { text: run.id }),
        el("span", { class: "pill " + statusKlass, text: status.label || status.code }),
        el("span", { text: "阶段：" + (status.stage || "—") }),
        summary.unverified_formals
          ? el("span", { class: "pill pill-bad", text: "证据校验失败 " + summary.unverified_formals, title: "这些正式点的声明源码与 candidate.py 字节不一致，不进入最佳/历史包络" })
          : null
      )
    ));
    box.appendChild(el("div", { class: "facts" },
      fact("最佳合格", best ? fmtScore(best.score) : "—", "big"),
      fact("当前源码", shortSha(run.source_sha256)),
      fact("参考", run.reference_kind || "—"),
      fact("服务器", run.machine_label || run.machine || "—"),
      fact("设备", deviceLabel(run.device_label)),
      fact("轮次", String(summary.rounds || 0)),
      fact("正式评测", String(summary.formals || 0)),
      fact("证据校验",
        summary.unverified_formals ? summary.unverified_formals + " 未通过"
          : (summary.formals ? "全部通过" : "尚无"),
        summary.unverified_formals ? "bad" : (summary.formals ? "ok" : ""))
    ));
    box.appendChild(el("div", { class: "actions" },
      el("button", {
        class: "button", type: "button", text: "查看当前源码",
        on: { click: function () { showSource(null, "当前源码"); } }
      })
    ));
  }

  function fact(label, value, klass) {
    return el("div", { class: "fact" },
      el("span", { class: "label", text: label }),
      el("span", { class: "value " + (klass || ""), text: value })
    );
  }

  function renderPipeline() {
    var box = document.getElementById("pipeline");
    clear(box);
    if (!state.run) { box.hidden = true; return; }
    box.hidden = false;
    (state.run.pipeline || []).forEach(function (stage) {
      box.appendChild(el("div", {
        class: "stage",
        "data-status": stage.status,
        title: stage.detail
      },
        el("div", { class: "stage-name", text: stage.label }),
        el("div", { class: "stage-detail", text: stage.detail }),
        el("div", { class: "stage-dot", text: stage.status })
      ));
    });
  }

  function renderSummary() {
    var box = document.getElementById("summary");
    var title = document.getElementById("summary-title");
    clear(box);
    var jobsBox = document.getElementById("jobs");
    clear(jobsBox);
    if (state.operatorView) {
      if (title) title.textContent = "算子信息";
      var detail = state.operatorView.detail || {};
      var history = state.operatorView.history || {};
      var operatorPoints = history.points || [];
      var operatorUnverified = operatorPoints.filter(function (point) { return point.evidence_verified === false; }).length;
      var operatorBest = history.best || null;
      addSummary(box, "历史最佳", operatorBest ? fmtScore(operatorBest.score) : "—", operatorBest ? "ok" : "");
      addSummary(box, "历史正式点", String(history.total_points || 0));
      addSummary(box, "未计分尝试", String((history.attempts || []).length));
      addSummary(box, "证据校验", operatorUnverified ? operatorUnverified + " 未通过" : (operatorPoints.length ? "全部通过" : "尚无"),
        operatorUnverified ? "bad" : (operatorPoints.length ? "ok" : ""));
      addSummary(box, "参考类别", (detail.manifest || {}).reference_kind || "—");
      return;
    }
    if (!state.run) {
      if (title) title.textContent = "当前状态";
      return;
    }
    if (title) title.textContent = "运行信息";
    var run = state.run.run || {};
    var summary = state.run.summary || {};
    addSummary(box, "已接受最佳", summary.accepted_best ? fmtScore(summary.accepted_best.score) : "—");
    addSummary(box, "合同用例", String(run.formal_cases || "—"));
    addSummary(box, "阈值", run.threshold === null || run.threshold === undefined ? "—" : fmtScore(run.threshold));
    addSummary(box, "策略", run.policy || "—");
    addSummary(box, "后端", run.backend || "ascend");
    addSummary(box, "服务器", run.machine_label || run.machine || "—");
    addSummary(box, "设备", deviceLabel(run.device_label));
    addSummary(box, "创建时间", fmtTime(run.created_at));
    if (run.start_source) addSummary(box, "起点来源", startSourceLabel(run.start_source));

    var jobs = state.run.jobs || [];
    if (jobs.length) {
      jobsBox.appendChild(el("h3", { class: "muted", text: "无头作业" }));
      jobs.forEach(function (job) {
        jobsBox.appendChild(el("div", { class: "job" },
          el("span", null, statusBadge(job.status), " ", el("span", { class: "mono", text: job.id })),
          el("button", { type: "button", on: { click: function () { showJobLog(job.id); } }, text: "日志" })
        ));
      });
    }
  }

  function addSummary(box, label, value, klass) {
    box.appendChild(el("div", null,
      el("dt", { text: label }),
      el("dd", { class: klass || "", text: value })
    ));
  }

  // ------------------------------------------------------------ 历史图

  function seriesLabel(item) {
    var machine = item && (item.machine_label || item.machine);
    var device = deviceLabel(item && item.device_label);
    var kind = (item && item.reference_kind) || "参考";
    return (machine ? machine + " · " : "") + device + " · " + kind;
  }

  function renderHistory() {
    var box = document.getElementById("history-chart");
    var empty = document.getElementById("history-empty");
    clear(box);
    var history = state.history;
    var points = (history && history.points) || [];
    var baseline = history && history.baseline;
    var series = (history && history.series) || [];
    var rows = points.slice().sort(function (a, b) {
      var left = String(a.series_key || a.reference_kind || "");
      var right = String(b.series_key || b.reference_kind || "");
      return left.localeCompare(right) || String(a.timestamp || "").localeCompare(String(b.timestamp || ""));
    });
    var filter = document.getElementById("history-series");
    var selectedSeries = state.historySeries || "";
    if (filter) {
      clear(filter);
      filter.appendChild(new Option("全部设备/参考（分段）", ""));
      series.forEach(function (item) { filter.appendChild(new Option(seriesLabel(item), item.key)); });
      if (!series.some(function (item) { return item.key === selectedSeries; })) {
        selectedSeries = "";
        state.historySeries = null;
      }
      filter.value = selectedSeries;
      filter.onchange = function () {
        state.historySeries = filter.value || null;
        renderHistory();
      };
    }
    if (selectedSeries) {
      rows = rows.filter(function (row) { return (row.series_key || "") === selectedSeries; });
    }
    var caption = document.getElementById("history-caption");
    var kinds = (history && history.reference_kinds) || [];
    var kindName = kinds.length === 1 ? kinds[0]
      : (kinds.length > 1 ? "各 reference_kind" : "参考");
    var captionText;
    if (selectedSeries) {
      var chosen = series.find(function (item) { return item.key === selectedSeries; });
      captionText = seriesLabel(chosen);
    } else if (series.length > 1) {
      captionText = "按机器 / 设备 / 参考分段";
    } else if (series.length === 1) {
      captionText = "相对 " + seriesLabel(series[0]) + " 的加速比";
    } else {
      captionText = kinds.length > 1 ? "按参考类别分段" : "相对 " + kindName + " 的加速比";
    }
    var unverifiedPoints = rows.filter(function (row) { return row.evidence_verified === false; }).length;
    if (unverifiedPoints) {
      captionText += " · 证据失败 " + unverifiedPoints;
    }
    caption.textContent = captionText;
    if (!rows.length) {
      empty.hidden = false;
      box.hidden = true;
      if (baseline && baseline.score !== null && baseline.score !== undefined) {
        empty.textContent = "尚无正式评测点 · 交付起点 " + fmtScore(baseline.score);
      } else {
        empty.textContent = "尚无正式评测点。";
      }
      renderLegend();
      return;
    }
    empty.hidden = true;
    box.hidden = false;

    var W = 900, H = 300;
    var left = 54, right = 18, top = 20, bottom = 46;
    var innerW = W - left - right, innerH = H - top - bottom;
    var values = rows.map(function (row) { return Number(row.score); });
    var min = Math.min.apply(null, values);
    var max = Math.max.apply(null, values);
    if (!isFinite(min) || !isFinite(max)) { min = 0; max = 1; }
    if (max === min) { max += Math.abs(max || 1) * 0.2; min -= Math.abs(min || 1) * 0.2; }
    var pad = (max - min) * 0.12;
    min -= pad; max += pad;
    if (min < 0) min = 0;

    var x = function (index) { return rows.length === 1 ? left + innerW / 2 : left + (innerW * index) / (rows.length - 1); };
    var y = function (value) { return top + innerH - ((Number(value) - min) / (max - min)) * innerH; };

    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "优化历史曲线" });

    for (var tick = 0; tick <= 4; tick++) {
      var value = min + ((max - min) * tick) / 4;
      var py = y(value);
      svg.appendChild(svgEl("line", { x1: left, y1: py, x2: W - right, y2: py, class: "grid-line" }));
      var label = svgEl("text", { x: left - 8, y: py + 3, "text-anchor": "end", class: "axis-label" });
      label.textContent = fmtScore(value);
      svg.appendChild(label);
    }

    // 设备/参考系列变化处断线：不同 GPU 或 reference_kind 的分数不连续比较。
    var segments = [];
    rows.forEach(function (row, index) {
      var kind = row.series_key || row.reference_kind || "unknown";
      var unverified = row.evidence_verified === false;
      var last = segments[segments.length - 1];
      if (!last || last.kind !== kind || last.unverified !== unverified) {
        last = { kind: kind, unverified: unverified, items: [] };
        segments.push(last);
      }
      last.items.push({ row: row, index: index });
    });
    function segmentPath(field) {
      var path = "";
      segments.forEach(function (segment) {
        if (segment.unverified || segment.items.length < 2) return;
        segment.items.forEach(function (item, position) {
          var value = field === "best" ? item.row.best_so_far : item.row.score;
          if (value === null || value === undefined) value = item.row.score;
          path += (position === 0 ? "M " : " L ") + x(item.index).toFixed(2) + " " + y(value).toFixed(2);
        });
      });
      return path;
    }

    // 最佳包络
    var bestPath = segmentPath("best");
    if (bestPath) svg.appendChild(svgEl("path", { d: bestPath, class: "series-best" }));

    // 正式评测线
    var line = segmentPath("score");
    if (line) svg.appendChild(svgEl("path", { d: line, class: "series" }));

    rows.forEach(function (row, index) {
      var isBaseline = row.kind === "delivered" || row.kind === "baseline";
      var unverified = row.evidence_verified === false;
      var group = svgEl("g", {
        class: "point",
        tabindex: "0",
        role: "button",
        "aria-label": (row.round || row.label || "点") + " 分数 " + fmtScore(row.score) +
          (unverified ? " 证据绑定失败" : "")
      });
      if (isBaseline) {
        group.appendChild(svgEl("rect", {
          x: x(index) - 4, y: y(row.score) - 4, width: 8, height: 8,
          fill: "var(--baseline)", rx: 1
        }));
      } else {
        group.appendChild(svgEl("circle", {
          cx: x(index), cy: y(row.score), r: unverified ? 5.2 : (row.retained ? 5.5 : 4.2),
          fill: unverified ? "var(--warn)" : (row.full_passed === false ? "var(--bad)" : (row.accepted ? "var(--ok)" : "var(--info)")),
          stroke: unverified ? "var(--bad)" : null,
          "stroke-dasharray": unverified ? "2 2" : null
        }));
      }
      group.addEventListener("click", function () {
        if (row.run_id) {
          state.runId = row.run_id;
          state.roundId = row.round || null;
          state.operatorView = null;
          state.diff = null;
          updateUrl();
          loadRun();
        }
      });
      group.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); group.click(); }
      });
      group.addEventListener("mousemove", function (event) { showTip(event, row); });
      group.addEventListener("mouseleave", hideTip);
      svg.appendChild(group);
    });

    // X 轴：显示首尾和稀疏中间点
    var step = Math.max(1, Math.ceil(rows.length / 8));
    rows.forEach(function (row, index) {
      if (index % step !== 0 && index !== rows.length - 1) return;
      var text = svgEl("text", { x: x(index), y: H - 20, "text-anchor": "middle", class: "axis-label" });
      text.textContent = row.round_index ? ("R" + row.round_index) : (row.round || row.label || String(index + 1));
      svg.appendChild(text);
    });

    // 未计分尝试：底部红色刻度，便于看到失败与未提交轮次
    var attempts = (history && history.attempts) || [];
    attempts.slice(-24).forEach(function (attempt, index, list) {
      var px = left + (innerW * index) / Math.max(1, list.length - 1);
      var group = svgEl("g", { class: "point", tabindex: "0", role: "img" });
      group.appendChild(svgEl("line", {
        x1: px, y1: H - bottom + 6, x2: px, y2: H - bottom + 14,
        stroke: "var(--bad)", "stroke-width": 2
      }));
      var title = svgEl("title");
      title.textContent = (attempt.round || "尝试") + " · " + (attempt.reason || attempt.status || "未计分");
      group.appendChild(title);
      group.addEventListener("mousemove", function (event) { showTip(event, {
        round: attempt.round, kind: "attempt", score: null,
        method: attempt.method, run_id: attempt.run_id, reason: attempt.reason || attempt.status
      }); });
      group.addEventListener("mouseleave", hideTip);
      svg.appendChild(group);
    });

    box.appendChild(svg);
    renderLegend();
  }

  function renderLegend() {
    var legend = document.getElementById("history-legend");
    clear(legend);
    legend.appendChild(el("span", null, el("i", { class: "swatch-ok" }), "正式评测"));
    legend.appendChild(el("span", null, el("i", { class: "swatch-best" }), "最佳包络"));
    legend.appendChild(el("span", null, el("span", { class: "dot swatch-baseline" }), "交付起点（独立）"));
    legend.appendChild(el("span", null, el("i", { class: "swatch-bad" }), "未计分尝试"));
    legend.appendChild(el("span", null, el("i", { class: "swatch-warn" }), "证据未通过"));
  }

  var tipNode = null;
  function showTip(event, row) {
    hideTip();
    var tip = el("div", { class: "chart-tip" });
    tip.appendChild(el("div", { class: "tip-title", text: (row.round || row.label || "点") + (row.kind === "attempt" ? " · 未计分" : "") }));
    var lines = [];
    if (row.score !== null && row.score !== undefined) lines.push("分数 " + fmtScore(row.score));
    if (row.method) lines.push(row.method.replace(/\n/g, " · "));
    if (row.hypothesis) lines.push(row.hypothesis.slice(0, 160));
    if (row.reference_kind) lines.push("参考 " + row.reference_kind);
    if (row.backend) lines.push("后端 " + row.backend);
    if (row.machine_label || row.machine) lines.push("服务器 " + (row.machine_label || row.machine));
    if (row.device_label) lines.push("设备 " + deviceLabel(row.device_label));
    if (row.series_key) lines.push("系列 " + row.series_key);
    if (row.source_sha256) lines.push("源码 " + shortSha(row.source_sha256));
    if (row.evidence_verified === false) lines.push("证据绑定失败：声明源码与 candidate.py 不一致");
    if (row.run_id) lines.push("运行 " + row.run_id);
    if (row.reason) lines.push("原因 " + row.reason);
    lines.forEach(function (line) { tip.appendChild(el("div", { class: "tip-row", text: line })); });
    document.body.appendChild(tip);
    tipNode = tip;
    var rect = tip.getBoundingClientRect();
    var x = Math.min(event.clientX + 14, window.innerWidth - rect.width - 8);
    var y = Math.min(event.clientY + 14, window.innerHeight - rect.height - 8);
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }

  function hideTip() {
    if (tipNode) { tipNode.remove(); tipNode = null; }
  }

  // ------------------------------------------------------------ 轮次表

  function renderRounds() {
    var body = document.getElementById("rounds-body");
    var empty = document.getElementById("rounds-empty");
    clear(body);
    var rounds = (state.run && state.run.rounds) || [];
    empty.hidden = rounds.length > 0 || !!state.operatorView;
    if (!rounds.length) return;
    rounds.forEach(function (round) {
      var selected = round.id === state.roundId;
      var formal = round.formal;
      var preflight = round.preflight;
      var shared = !round.source_changed && (round.status === "raised" || round.status === "failed");
      var reviewKnown = round.review && round.review.present !== null && round.review.present !== undefined;
      var preflightText = shared ? "同源码" : (preflight ? (preflight.status || "—") : (reviewKnown ? (round.review.present ? "待预检" : "缺审查") : "—"));
      var preflightKlass = shared ? "info" : (preflight && preflight.status === "passed" ? "ok" : (preflight && preflight.status === "failed" ? "bad" : (reviewKnown ? "warn" : "info")));
      var row = el("tr", {
        "aria-current": selected ? "true" : "false",
        tabindex: "0",
        on: {
          click: function () { selectRound(round.id); },
          keydown: function (event) {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              selectRound(round.id);
            }
          }
        }
      },
        el("td", { class: "num", text: String(round.index) }),
        el("td", { class: "mono", text: fmtTime(round.started_at) }),
        el("td", null, statusBadge(round.status)),
        el("td", { class: "method", title: round.method || "" },
          el("div", { text: round.method || "—" }),
          round.hypothesis ? el("div", { class: "hyp", text: round.hypothesis, title: round.hypothesis }) : null
        ),
        el("td", { class: "mono", text: shortSha(round.output_sha256) }),
        el("td", null, el("span", { class: "badge " + preflightKlass, text: preflightText })),
        el("td", { class: "num " + (formal ? (formal.evidence_verified === false ? "bad" : (formal.full_passed ? "ok" : "bad")) : "") },
          formal ? el("div", null,
            el("span", { text: fmtScore(formal.score) }),
            formal.evidence_verified === false ? el("div", null, evidenceBadge(formal)) : null
          ) : "—"),
        el("td", null, round.retained ? el("span", { class: "badge ok", text: "保留" }) : el("span", { class: "muted", text: "—" }))
      );
      body.appendChild(row);
    });
  }

  function selectRound(roundId) {
    state.roundId = roundId;
    state.diff = null;
    updateUrl();
    renderRounds();
    renderDetail();
  }

  // ------------------------------------------------------------ 轮次详情

  function currentRound() {
    var rounds = (state.run && state.run.rounds) || [];
    return rounds.filter(function (round) { return round.id === state.roundId; })[0] || null;
  }

  function renderDetail() {
    var box = document.getElementById("detail");
    var title = document.getElementById("detail-title");
    var actions = document.getElementById("detail-actions");
    clear(box);
    clear(actions);
    if (state.operatorView) {
      title.textContent = "算子交付";
      var detail = state.operatorView.detail || {};
      box.appendChild(el("div", { class: "kv" },
        el("dt", { text: "选中源码" }), el("dd", { class: "mono", text: (detail.source || {}).path || "—" }),
        el("dt", { text: "源码 SHA" }), el("dd", { class: "mono", text: (detail.source || {}).sha256 || "—" })
      ));
      box.appendChild(el("div", { class: "note" },
        "下一步：在会话中调用 kda_start(operator=\"" + (detail.operator || state.operatorView.name) + "\") 建立新运行；" +
        "随后按 kda_status → kda_advance → kda_record 的顺序推进。"
      ));
      if (detail.readme) {
        box.appendChild(el("h3", { text: "交付说明" }));
        box.appendChild(el("pre", { class: "diff", text: detail.readme }));
      }
      return;
    }
    var round = currentRound();
    if (!round) {
      title.textContent = "轮次详情";
      if (state.run) {
        var run = state.run.run || {};
        box.appendChild(el("div", { class: "kv" },
          el("dt", { text: "当前源码" }), el("dd", { class: "mono", text: run.source_sha256 || "—" }),
          el("dt", { text: "运行目录" }), el("dd", { class: "mono", text: run.directory || "—" })
        ));
        actions.appendChild(el("button", {
          class: "button", type: "button", text: "查看当前源码",
          on: { click: function () { showSource(null, "当前源码"); } }
        }));
      } else {
        box.appendChild(el("p", { class: "empty", text: "选择上方轮次查看记录。" }));
      }
      return;
    }
    title.textContent = "第 " + round.index + " 轮 · " + round.id;
    actions.appendChild(el("button", {
      class: "button", type: "button", text: "输出源码",
      on: { click: function () { showSource(round.output_sha256, "第 " + round.index + " 轮输出源码"); } }
    }));
    if (round.input_sha256 && round.input_sha256 !== round.output_sha256) {
      actions.appendChild(el("button", {
        class: "button", type: "button", text: "输入源码",
        on: { click: function () { showSource(round.input_sha256, "第 " + round.index + " 轮输入源码"); } }
      }));
    }
    if (round.diff_available === false) {
      actions.appendChild(el("span", { class: "muted", text: "无 trace diff" }));
    } else {
      actions.appendChild(el("button", {
        class: "button", type: "button", text: state.diff && state.diff.round === round.id ? "收起 diff" : "查看 diff",
        on: {
          click: function () {
            if (state.diff && state.diff.round === round.id) { state.diff = null; renderDetail(); }
            else loadDiff(round.id);
          }
        }
      }));
    }

    var sharedSource = !round.source_changed && (round.status === "raised" || round.status === "failed");
    box.appendChild(el("div", { class: "kv" },
      el("dt", { text: "状态" }), el("dd", null, statusBadge(round.status)),
      el("dt", { text: "时间" }), el("dd", { text: fmtTime(round.started_at) }),
      el("dt", { text: "输入源码" }), el("dd", { class: "mono", text: shortSha(round.input_sha256) }),
      el("dt", { text: "输出源码" }), el("dd", { class: "mono", text: shortSha(round.output_sha256) + (round.source_changed ? " · 已修改" : " · 未修改") }),
      el("dt", { text: "审查" }), el("dd", null, sharedSource ? el("span", { class: "badge", text: "同源码，未修改" }) : (round.review && round.review.present === null ? el("span", { class: "muted", text: "未记录" }) : (round.review && round.review.present ? statusBadge("reviewed") : statusBadge("missing")))),
      el("dt", { text: "预检" }), el("dd", null, sharedSource ? el("span", { class: "badge", text: "同源码，未修改" }) : (round.preflight
        ? statusBadge(round.preflight.status || "unknown")
        : el("span", { class: "muted", text: "尚无" })))
    ));

    if (round.method || round.hypothesis || round.expected || round.validation) {
      box.appendChild(el("div", null,
        el("h3", { text: "机制与预测" }),
        el("div", { class: "kv" },
          el("dt", { text: "改法" }), el("dd", { text: round.method || "—" }),
          el("dt", { text: "假设" }), el("dd", { text: round.hypothesis || "—" }),
          el("dt", { text: "预期" }), el("dd", { text: round.expected || "—" }),
          el("dt", { text: "验证" }), el("dd", { text: round.validation || "—" })
        )
      ));
    }

    if ((round.evidence || []).length) {
      box.appendChild(el("h3", { text: "修改前引用证据" }));
      var list = el("div", { class: "evidence" });
      round.evidence.forEach(function (item) {
        list.appendChild(el("div", { class: "evidence-item" },
          el("div", { class: "top" },
            el("span", { class: "badge info", text: categoryLabel(item.category) }),
            el("span", { class: "badge", text: item.role || "—" }),
            item.original ? el("span", { class: "mono muted", text: item.original }) : null
          ),
          el("p", { text: item.finding || "无说明" })
        ));
      });
      box.appendChild(list);
    }

    var preflight = sharedSource ? null : round.preflight;
    if (preflight) {
      var supplementary = preflight.supplementary || null;
      box.appendChild(el("div", null,
        el("h3", { text: "设备预检" }),
        el("div", { class: "kv" },
          el("dt", { text: "状态" }), el("dd", null, statusBadge(preflight.status || "unknown")),
          el("dt", { text: "源码绑定" }), el("dd", { class: "mono", text: preflight.source_sha256 === round.output_sha256 ? "一致" : "不一致" }),
          el("dt", { text: "补测" }), el("dd", { text: supplementary ? supplementary.passed + "/" + supplementary.total : "—" })
        )
      ));
    }

    var formal = round.formal;
    if (formal) {
      box.appendChild(el("div", null,
        el("h3", { text: "正式评测" }),
        el("div", { class: "kv" },
          el("dt", { text: "geo_mean" }), el("dd", { class: "num " + (formal.evidence_verified === false ? "bad" : (formal.full_passed ? "ok" : "bad")), text: fmtScore(formal.score) }),
          el("dt", { text: "决策" }), el("dd", null, statusBadge(formal.decision || "unknown")),
          el("dt", { text: "完整通过" }), el("dd", { text: formal.full_passed ? "是" : "否" }),
          el("dt", { text: "正式用例" }), el("dd", { text: String(formal.formal_cases || formal.case_count || "—") }),
          el("dt", { text: "证据绑定" }), el("dd", null, evidenceBadge(formal))
        )
      ));
      var evidence = formal.evidence || {};
      if (formal.evidence_verified === false) {
        var mismatches = (evidence.discrepancies || []).map(function (row) {
          return (row.path || "声明") + " · " + shortSha(row.sha256);
        });
        box.appendChild(el("div", { class: "note bad-note" },
          el("strong", { text: "证据绑定失败：" }),
          el("span", { text: evidence.reason || "正式评测声明的源码与 candidate.py 字节不一致。" }),
          mismatches.length ? el("ul", null, mismatches.map(function (line) {
            return el("li", { class: "mono", text: line });
          })) : null,
          evidence.candidate_sha256
            ? el("div", { class: "muted", text: "candidate.py SHA " + shortSha(evidence.candidate_sha256) })
            : null
        ));
      }
      var checks = formal.checks || {};
      var checkKeys = Object.keys(checks);
      if (checkKeys.length) {
        var checkTable = el("table", { class: "rounds" },
          el("thead", null, el("tr", null,
            el("th", { text: "补测" }), el("th", { text: "状态" }), el("th", { text: "通过/总数" })
          )),
          el("tbody", null, checkKeys.map(function (key) {
            var check = checks[key] || {};
            return el("tr", null,
              el("td", { text: key }),
              el("td", null, statusBadge(check.status || "unknown")),
              el("td", { class: "num", text: (check.passed || 0) + "/" + (check.total || 0) })
            );
          }))
        );
        box.appendChild(checkTable);
      }
      if ((formal.cases || []).length) {
        var cases = el("table", { class: "rounds" },
          el("thead", null, el("tr", null,
            el("th", { text: "代表用例" }), el("th", { text: "dtype" }), el("th", { text: "shape" }), el("th", { text: "加速比" })
          )),
          el("tbody", null, formal.cases.slice(0, 12).map(function (item) {
            var speedup = Number(item.speedup);
            var speedupClass = isFinite(speedup) ? (speedup >= 1 ? "ok" : "bad") : "";
            return el("tr", null,
              el("td", { class: "mono", text: item.case || "—" }),
              el("td", { text: item.dtype || "—" }),
              el("td", { class: "mono", text: JSON.stringify(item.shape || []) }),
              el("td", { class: "num " + speedupClass, text: isFinite(speedup) ? fmtScore(item.speedup) : "—" })
            );
          }))
        );
        box.appendChild(cases);
      }
    }


    if (state.diff && state.diff.round === round.id) {
      box.appendChild(el("h3", { text: "源码 diff" }));
      box.appendChild(renderDiff(state.diff));
    }
  }

  function categoryLabel(category) {
    var labels = {
      paired_profiling: "成对 profiling", simulator: "模拟器", source_ir: "源码/IR",
      roofline: "Roofline", knowledge: "知识库", evaluation: "正式评测",
      probe: "专项探针", other: "其他"
    };
    return labels[category] || category || "其他";
  }

  function renderDiff(diff) {
    var pre = el("pre", { class: "diff" });
    if (!diff) {
      pre.textContent = "缺少 diff 数据。";
      return pre;
    }
    if (diff.note) {
      pre.textContent = diff.note;
      return pre;
    }
    if (!diff.diff) {
      pre.textContent = diff.before_sha256 && diff.before_sha256 === diff.after_sha256
        ? "本轮未修改源码。"
        : "diff 为空。";
      return pre;
    }
    String(diff.diff).split("\n").forEach(function (line) {
      var span = el("span", { text: line + "\n" });
      if (line.indexOf("+++") === 0 || line.indexOf("---") === 0) span.className = "hunk";
      else if (line.indexOf("+") === 0) span.className = "add";
      else if (line.indexOf("-") === 0) span.className = "del";
      else if (line.indexOf("@@") === 0) span.className = "hunk";
      pre.appendChild(span);
    });
    if (diff.truncated) pre.appendChild(el("span", { text: "\n… diff 已截断" }));
    return pre;
  }

  function loadDiff(roundId) {
    api("/api/diff", { run: state.runId, round: roundId }).then(function (diff) {
      state.diff = diff;
      renderDetail();
    }).catch(function (error) { showError(error); });
  }

  function showSource(sha, title) {
    api("/api/source", { run: state.runId, sha: sha || "" }).then(function (source) {
      openModal(title || "源码", source.text || "");
    }).catch(function (error) { showError(error); });
  }

  // ------------------------------------------------------------ 事件与作业

  function renderEvents() {
    var list = document.getElementById("events");
    var empty = document.getElementById("events-empty");
    clear(list);
    var events = (state.run && state.run.events) || [];
    document.getElementById("events-count").textContent = events.length ? events.length + " 条" : "";
    empty.hidden = events.length > 0;
    events.slice().reverse().forEach(function (event) {
      var klass = "";
      if (event.status === "raised" || event.status === "failed") klass = "raised";
      else if (event.action === "restore") klass = "restore";
      list.appendChild(el("li", null,
        el("time", { text: fmtClock(event.recorded_at) }),
        el("div", { class: "event-text " + klass },
          el("div", { text: event.summary || event.kind || "—" }),
          el("div", { class: "event-meta" },
            event.round_id ? el("span", { text: event.round_id + " · " }) : null,
            event.source_sha256 ? el("span", { class: "mono", text: shortSha(event.source_sha256) }) : null
          )
        )
      ));
    });
  }

  function showJobLog(jobId) {
    api("/api/joblog", { run: state.runId, job: jobId }).then(function (payload) {
      openModal("作业 " + jobId + " · " + ((payload.job || {}).status || ""), payload.log_tail || "尚无日志。");
    }).catch(function (error) { showError(error); });
  }

  // ------------------------------------------------------------ 模态框

  function openModal(title, text) {
    state.modalReturnFocus = document.activeElement;
    document.getElementById("modal-title").textContent = title;
    document.getElementById("modal-body").textContent = text;
    document.getElementById("modal").hidden = false;
    document.getElementById("modal-close").focus();
  }

  function closeModal() {
    var modal = document.getElementById("modal");
    if (modal.hidden) return;
    modal.hidden = true;
    if (state.modalReturnFocus && typeof state.modalReturnFocus.focus === "function") {
      state.modalReturnFocus.focus();
    }
    state.modalReturnFocus = null;
  }

  // ------------------------------------------------------------ 渲染入口

  function renderAll() {
    renderOnboarding();
    if (state.devicesActive) {
      renderDevices();
      renderSidebar();
      showError(null);
      return;
    }
    if (state.overviewActive) {
      renderOverview();
      renderSidebar();
      showError(null);
      return;
    }
    renderHeader();
    renderPipeline();
    renderSummary();
    renderHistory();
    renderRounds();
    renderDetail();
    renderEvents();
    renderCost();
    renderSidebar();
    showError(null);
  }

  function reload() {
    return Promise.all([loadRuns(), loadDoctor()]).then(function () {
      if (state.devicesActive) return loadDevices();
      if (state.overviewActive) return loadOverview();
      if (state.runId) return loadRun();
      if (state.operatorView) return showOperator(state.operatorView.name, state.historySeries);
      renderAll();
    }).catch(function (error) {
      showError(error);
    });
  }

  function bind() {
    document.getElementById("refresh").addEventListener("click", function () {
      reload();
    });
    document.getElementById("overview-entry").addEventListener("click", showOverview);
    document.getElementById("devices-entry").addEventListener("click", showDevices);
    document.getElementById("open-dash").addEventListener("click", function () {
      window.open(location.href, "_blank", "noopener");
    });
    document.getElementById("modal-close").addEventListener("click", closeModal);
    document.getElementById("modal").addEventListener("click", function (event) {
      if (event.target.id === "modal") closeModal();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") closeModal();
      if (event.key === "Tab" && !document.getElementById("modal").hidden) {
        var box = document.querySelector("#modal .modal-box");
        var focusable = box ? box.querySelectorAll("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])") : [];
        if (!focusable.length) return;
        var first = focusable[0];
        var last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    });
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) refresh();
    });
    document.getElementById("run-filter").addEventListener("input", renderSidebar);
    document.getElementById("operator-filter").addEventListener("input", renderSidebar);
  }

  function start() {
    bind();
    var requestedRun = qs("run");
    var requestedOverview = qs("view") === "overview";
    var requestedDevices = qs("view") === "devices";
    state.roundId = qs("round") || null;
    loadRuns().then(function () {
      if (requestedDevices) {
        showDevices(qs("device") || null);
        return;
      }
      if (requestedOverview) {
        showOverview();
        return;
      }
      if (requestedRun) {
        state.runId = requestedRun;
      } else if (state.runs.length) {
        state.runId = state.runs[0].id;
      }
      if (state.runId) loadRun();
      else if (state.operators.length) showOverview();
      else renderAll();
    }).catch(function (error) {
      showError(error);
    });
    loadDoctor();
    state.timer = setInterval(refresh, 3000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

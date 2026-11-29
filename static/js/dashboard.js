(function () {
  "use strict";

  var root = document.getElementById("dash-app");
  if (!root || typeof ApexCharts === "undefined") return;

  var apiUrl = root.getAttribute("data-api-url");
  var analiseUrl = root.getAttribute("data-analise-url");
  var showEsp = root.getAttribute("data-show-especialista") === "1";
  var elDe = document.getElementById("dash-de");
  var elAte = document.getElementById("dash-ate");
  var elParceiro = document.getElementById("dash-parceiro");
  var elEsp = document.getElementById("dash-especialista");
  var elStatus = document.getElementById("dash-status");
  var elEscopo = document.getElementById("dash-escopo");
  var elPeriodo = document.getElementById("dash-periodo-label");
  var elGran = document.getElementById("dash-granularidade");
  var statusBar = document.getElementById("dash-status-bar");
  var statusMsg = document.getElementById("dash-status-msg");
  var equipeBody = document.getElementById("dash-equipe-body");
  var pager = document.getElementById("dash-equipe-pager");
  var pageLabel = document.getElementById("dash-equipe-page-label");

  var charts = {
    status: null,
    parceiros: null,
    evolucao: null,
    tipo: null,
    gargalos: null,
    tipificacao: null,
  };
  var equipeRows = [];
  var equipePage = 0;
  var PAGE_SIZE = 8;
  var debounceTimer = null;
  var abortCtrl = null;
  var filaAtiva = null;

  var COLORS = {
    brand: "#0f6b5c",
    brandSoft: "#148f7c",
    ok: "#16a34a",
    warn: "#ea580c",
    alert: "#dc2626",
    muted: "#94a3b8",
    ink: "#15202b",
    series: ["#0f6b5c", "#148f7c", "#0ea5e9", "#f59e0b", "#dc2626", "#8b5cf6", "#64748b", "#06b6d4"],
  };

  function isoToday() {
    var d = new Date();
    return d.toISOString().slice(0, 10);
  }

  function addDays(iso, days) {
    var d = new Date(iso + "T12:00:00");
    d.setDate(d.getDate() + days);
    return d.toISOString().slice(0, 10);
  }

  function startOfMonth(iso) {
    return iso.slice(0, 8) + "01";
  }

  function fmtBr(iso) {
    if (!iso) return "—";
    var p = iso.split("-");
    return p[2] + "/" + p[1] + "/" + p[0];
  }

  function setLoading(on, msg) {
    root.classList.toggle("is-loading", !!on);
    if (!statusBar) return;
    if (on || msg) {
      statusBar.hidden = false;
      statusMsg.textContent = msg || "Atualizando indicadores…";
    } else {
      statusBar.hidden = true;
      statusMsg.textContent = "";
    }
  }

  function paramsFromForm() {
    var q = new URLSearchParams();
    if (elDe && elDe.value) q.set("de", elDe.value);
    if (elAte && elAte.value) q.set("ate", elAte.value);
    if (elParceiro && elParceiro.value) q.set("parceiro", elParceiro.value);
    if (showEsp && elEsp && elEsp.value && escopoAtual() === "global") {
      q.set("especialista", elEsp.value);
    }
    if (elStatus && elStatus.value) q.set("status", elStatus.value);
    q.set("escopo", escopoAtual());
    return q;
  }

  function escopoAtual() {
    return (elEscopo && elEscopo.value) || root.getAttribute("data-escopo") || "meus";
  }

  function setEscopo(valor) {
    if (!elEscopo) return;
    elEscopo.value = valor === "global" ? "global" : "meus";
    root.setAttribute("data-escopo", elEscopo.value);
    document.querySelectorAll(".dash-v2-escopo-btn").forEach(function (btn) {
      btn.classList.toggle("is-on", btn.getAttribute("data-escopo") === elEscopo.value);
    });
    var wrap = document.getElementById("dash-esp-wrap");
    if (wrap) wrap.hidden = elEscopo.value !== "global";
    // Dispara HTMX nos KPIs + recarga dos gráficos.
    if (window.htmx) {
      htmx.trigger("#dash-filtros", "change");
    }
    scheduleLoad();
    if (filaAtiva) carregarAnalise(filaAtiva);
  }

  function fillSelect(el, items, keepValue, emptyLabel) {
    if (!el) return;
    var current = keepValue ? el.value : "";
    var html = '<option value="">' + emptyLabel + "</option>";
    (items || []).forEach(function (it) {
      html +=
        '<option value="' +
        it.id +
        '">' +
        String(it.label).replace(/</g, "&lt;") +
        "</option>";
    });
    el.innerHTML = html;
    if (current && Array.prototype.some.call(el.options, function (o) { return o.value === current; })) {
      el.value = current;
    }
  }

  function destroyChart(key) {
    if (charts[key]) {
      charts[key].destroy();
      charts[key] = null;
    }
  }

  function destroyAnaliseCharts() {
    destroyChart("gargalos");
    destroyChart("tipificacao");
  }

  function renderDonut(elId, rows, chartKey) {
    chartKey = chartKey || "status";
    destroyChart(chartKey);
    var el = document.getElementById(elId);
    if (!el) return;
    var labels = rows.map(function (r) { return r.label; });
    var series = rows.map(function (r) { return r.n; });
    if (!series.length) {
      el.innerHTML = '<p class="help dash-v2-empty">Sem dados neste recorte.</p>';
      return;
    }
    charts[chartKey] = new ApexCharts(el, {
      chart: { type: "donut", height: 320, animations: { enabled: true, speed: 700 }, toolbar: { show: false } },
      labels: labels,
      series: series,
      colors: COLORS.series,
      legend: { position: "bottom", fontSize: "12px" },
      dataLabels: { enabled: true },
      tooltip: { y: { formatter: function (v) { return v + " tickets"; } } },
      plotOptions: {
        pie: {
          donut: {
            size: "62%",
            labels: {
              show: true,
              total: {
                show: true,
                label: "Total",
                formatter: function (w) {
                  return w.globals.seriesTotals.reduce(function (a, b) { return a + b; }, 0);
                },
              },
            },
          },
        },
      },
    });
    charts[chartKey].render();
  }

  function renderParceiros(elId, rows, chartKey) {
    chartKey = chartKey || "parceiros";
    destroyChart(chartKey);
    var el = document.getElementById(elId);
    if (!el) return;
    var cats = rows.map(function (r) { return r.label; }).reverse();
    var data = rows.map(function (r) { return r.n; }).reverse();
    if (!data.length) {
      el.innerHTML = '<p class="help dash-v2-empty">Sem dados neste recorte.</p>';
      return;
    }
    charts[chartKey] = new ApexCharts(el, {
      chart: { type: "bar", height: 320, toolbar: { show: false }, animations: { speed: 650 } },
      plotOptions: { bar: { horizontal: true, borderRadius: 6, barHeight: "68%" } },
      series: [{ name: "Tickets", data: data }],
      colors: [COLORS.brand],
      dataLabels: { enabled: true, style: { fontSize: "11px" } },
      xaxis: { categories: cats, labels: { style: { fontSize: "11px" } } },
      yaxis: { labels: { maxWidth: 180, style: { fontSize: "11px" } } },
      grid: { borderColor: "#e7ebf0", strokeDashArray: 4 },
      tooltip: { y: { formatter: function (v) { return v + " tickets"; } } },
    });
    charts[chartKey].render();
  }

  function renderEvolucao(elId, rows) {
    destroyChart("evolucao");
    var el = document.getElementById(elId);
    if (!el) return;
    var cats = rows.map(function (r) { return r.label; });
    var data = rows.map(function (r) { return r.n; });
    if (!data.length) {
      el.innerHTML = '<p class="help dash-v2-empty">Sem dados neste recorte.</p>';
      return;
    }
    charts.evolucao = new ApexCharts(el, {
      chart: { type: "area", height: 340, toolbar: { show: false }, animations: { speed: 700 }, zoom: { enabled: false } },
      series: [{ name: "Tickets", data: data }],
      colors: [COLORS.brandSoft],
      fill: {
        type: "gradient",
        gradient: { shadeIntensity: 1, opacityFrom: 0.45, opacityTo: 0.05, stops: [0, 90, 100] },
      },
      stroke: { curve: "smooth", width: 3 },
      dataLabels: { enabled: false },
      xaxis: { categories: cats, labels: { rotate: -35, style: { fontSize: "10px" } } },
      yaxis: { min: 0, forceNiceScale: true },
      grid: { borderColor: "#e7ebf0", strokeDashArray: 4 },
      tooltip: { y: { formatter: function (v) { return v + " tickets"; } } },
    });
    charts.evolucao.render();
  }

  function renderTipoPrio(elId, rows) {
    destroyChart("tipo");
    var el = document.getElementById(elId);
    if (!el) return;
    if (!rows.length) {
      el.innerHTML = '<p class="help dash-v2-empty">Sem dados neste recorte.</p>';
      return;
    }
    var tipos = [];
    var tipoIndex = {};
    var prios = [];
    var prioIndex = {};
    rows.forEach(function (r) {
      if (!(r.tipo in tipoIndex)) {
        tipoIndex[r.tipo] = tipos.length;
        tipos.push(r.tipo_label || r.tipo || "—");
      }
      if (!(r.prioridade in prioIndex)) {
        prioIndex[r.prioridade] = prios.length;
        prios.push({ id: r.prioridade, label: r.prioridade_label || r.prioridade || "—" });
      }
    });
    var matrix = {};
    rows.forEach(function (r) {
      matrix[r.prioridade + "::" + r.tipo] = r.n;
    });
    var series = prios.map(function (p) {
      return {
        name: p.label,
        data: Object.keys(tipoIndex).map(function (tipoKey) {
          return matrix[p.id + "::" + tipoKey] || 0;
        }),
      };
    });
    charts.tipo = new ApexCharts(el, {
      chart: { type: "bar", height: 340, stacked: true, toolbar: { show: false }, animations: { speed: 700 } },
      series: series,
      colors: ["#94a3b8", "#0ea5e9", "#f59e0b", "#dc2626"],
      plotOptions: { bar: { columnWidth: "55%", borderRadius: 4 } },
      xaxis: {
        categories: tipos,
        labels: { rotate: -25, trim: true, style: { fontSize: "10px" } },
      },
      legend: { position: "top" },
      grid: { borderColor: "#e7ebf0", strokeDashArray: 4 },
      tooltip: { shared: true, intersect: false },
    });
    charts.tipo.render();
  }

  function renderEquipe(rows) {
    equipeRows = rows || [];
    equipePage = 0;
    if (pager) pager.hidden = equipeRows.length <= PAGE_SIZE;
    paintEquipePage();
  }

  function paintEquipePage() {
    if (!equipeBody) return;
    if (!equipeRows.length) {
      equipeBody.innerHTML = '<tr><td colspan="4" class="help">Nenhum especialista no recorte.</td></tr>';
      if (pageLabel) pageLabel.textContent = "0 / 0";
      return;
    }
    var pages = Math.max(1, Math.ceil(equipeRows.length / PAGE_SIZE));
    if (equipePage >= pages) equipePage = pages - 1;
    if (equipePage < 0) equipePage = 0;
    var start = equipePage * PAGE_SIZE;
    var slice = equipeRows.slice(start, start + PAGE_SIZE);
    equipeBody.innerHTML = slice
      .map(function (r) {
        var pendClass = r.pendentes > 0 ? "dash-v2-num-warn" : "";
        return (
          "<tr>" +
          "<td><strong>" +
          (r.especialista || "—") +
          "</strong></td>" +
          '<td class="num">' +
          r.total +
          "</td>" +
          '<td class="num ' +
          pendClass +
          '">' +
          r.pendentes +
          "</td>" +
          '<td class="num">' +
          (r.tempo_medio_label || "—") +
          "</td>" +
          "</tr>"
        );
      })
      .join("");
    if (pageLabel) pageLabel.textContent = equipePage + 1 + " / " + pages;
  }

  function updateKpis(kpis) {
    var elTotal = document.getElementById("kpi-total");
    var elPend = document.getElementById("kpi-pendentes");
    var elTempo = document.getElementById("kpi-tempo");
    var elSla = document.getElementById("kpi-sla");
    if (elTotal) elTotal.textContent = kpis.total != null ? kpis.total : "—";
    if (elPend) elPend.textContent = kpis.pendentes != null ? kpis.pendentes : "—";
    if (elTempo) elTempo.textContent = kpis.tempo_medio_label || "—";
    if (elSla) elSla.textContent = kpis.sla_violado != null ? kpis.sla_violado : "—";
  }

  function paintFilas(filas) {
    var host = document.getElementById("dash-filas");
    if (!host || !analiseUrl) return;
    if (!filas || !filas.length) {
      host.innerHTML = '<p class="help">Sem filas no recorte.</p>';
      return;
    }
    var ativa = filaAtiva || (filas[0] && filas[0].id);
    host.innerHTML = filas
      .map(function (f) {
        var on = f.id === ativa ? " is-on" : "";
        return (
          '<button type="button" class="dash-v2-fila-card' +
          on +
          '" role="tab" data-fila="' +
          f.id +
          '" hx-get="' +
          analiseUrl +
          "?fila=" +
          encodeURIComponent(f.id) +
          '" hx-include="#dash-filtros" hx-target="#analise-fila-container" hx-swap="innerHTML" hx-indicator="#dash-analise-indicator">' +
          '<span class="dash-v2-fila-label">' +
          String(f.label).replace(/</g, "&lt;") +
          "</span>" +
          '<strong class="dash-v2-fila-n">' +
          f.n +
          "</strong></button>"
        );
      })
      .join("");
    if (window.htmx) htmx.process(host);
    if (ativa) {
      filaAtiva = ativa;
      carregarAnalise(ativa);
    }
  }

  function applyPayload(data) {
    updateKpis(data.kpis || {});
    fillSelect(elParceiro, (data.opcoes || {}).parceiros, true, "Todos parceiros");
    if (showEsp) fillSelect(elEsp, (data.opcoes || {}).especialistas, true, "Todos especialistas");
    fillSelect(elStatus, (data.opcoes || {}).status, true, "Todas as filas");

    var meta = data.meta || {};
    if (elPeriodo) {
      var escopoLabel = meta.escopo === "global" ? "Visão Global" : "Meus Tickets";
      elPeriodo.textContent =
        escopoLabel +
        " · período " +
        fmtBr(meta.de) +
        " a " +
        fmtBr(meta.ate) +
        " · atualizado " +
        (meta.gerado_em ? new Date(meta.gerado_em).toLocaleString("pt-BR") : "agora");
    }
    if (elGran) {
      elGran.textContent =
        meta.granularidade === "semana" ? "Agrupado por semana" : "Agrupado por dia";
    }

    paintFilas(data.filas || data.por_status || []);
    renderDonut("chart-status", data.por_status || [], "status");
    renderParceiros("chart-parceiros", data.top_parceiros || [], "parceiros");
    renderEvolucao("chart-evolucao", data.evolucao || []);
    renderTipoPrio("chart-tipo-prio", data.tipo_prioridade || []);
    renderEquipe(data.equipe || []);
  }

  function renderAnaliseFromDom() {
    destroyAnaliseCharts();
    var dataEl = document.getElementById("dash-analise-data");
    if (!dataEl) return;
    var data;
    try {
      data = JSON.parse(dataEl.textContent);
    } catch (e) {
      return;
    }
    renderParceiros("chart-gargalos", data.gargalos || [], "gargalos");
    renderDonut("chart-tipificacao", data.tipificacao || [], "tipificacao");
  }

  function carregarAnalise(filaId) {
    if (!analiseUrl || !filaId || !window.htmx) return;
    filaAtiva = filaId;
    document.querySelectorAll(".dash-v2-fila-card").forEach(function (btn) {
      btn.classList.toggle("is-on", btn.getAttribute("data-fila") === filaId);
    });
    var q = paramsFromForm();
    q.set("fila", filaId);
    htmx.ajax("GET", analiseUrl + "?" + q.toString(), {
      target: "#analise-fila-container",
      swap: "innerHTML",
      indicator: "#dash-analise-indicator",
    });
  }

  function carregar() {
    if (abortCtrl) abortCtrl.abort();
    abortCtrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    setLoading(true);
    var url = apiUrl + "?" + paramsFromForm().toString();
    fetch(url, {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
      signal: abortCtrl ? abortCtrl.signal : undefined,
    })
      .then(function (r) {
        if (!r.ok) throw new Error("Falha ao carregar dashboard (" + r.status + ")");
        return r.json();
      })
      .then(function (data) {
        applyPayload(data);
        setLoading(false);
      })
      .catch(function (err) {
        if (err && err.name === "AbortError") return;
        setLoading(false, err.message || "Erro ao atualizar");
      });
  }

  function scheduleLoad() {
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(carregar, 400);
  }

  function setPreset(name) {
    var hoje = isoToday();
    var de = hoje;
    if (name === "mes") de = startOfMonth(hoje);
    else if (name === "7d") de = addDays(hoje, -6);
    else if (name === "30d") de = addDays(hoje, -29);
    else if (name === "90d") de = addDays(hoje, -89);
    if (elDe) elDe.value = de;
    if (elAte) elAte.value = hoje;
    document.querySelectorAll(".dash-v2-chip").forEach(function (btn) {
      btn.classList.toggle("is-on", btn.getAttribute("data-preset") === name);
    });
    if (window.htmx) htmx.trigger("#dash-filtros", "change");
    scheduleLoad();
  }

  function exportCharts() {
    var jobs = [];
    Object.keys(charts).forEach(function (key) {
      var ch = charts[key];
      if (!ch || typeof ch.dataURI !== "function") return;
      jobs.push(
        ch.dataURI().then(function (uri) {
          var a = document.createElement("a");
          a.href = uri.imgURI;
          a.download = "dashboard_" + key + ".png";
          document.body.appendChild(a);
          a.click();
          a.remove();
        })
      );
    });
    if (!jobs.length) {
      setLoading(false, "Nenhum gráfico disponível para exportar.");
      return;
    }
    Promise.all(jobs).then(function () {
      setLoading(false, "Gráficos exportados.");
      setTimeout(function () { setLoading(false); }, 1600);
    });
  }

  document.querySelectorAll(".dash-v2-chip").forEach(function (btn) {
    btn.addEventListener("click", function () {
      setPreset(btn.getAttribute("data-preset"));
    });
  });

  document.querySelectorAll(".dash-v2-escopo-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      setEscopo(btn.getAttribute("data-escopo"));
    });
  });

  document.body.addEventListener("htmx:afterSwap", function (ev) {
    var target = ev.detail && ev.detail.target;
    if (!target) return;
    if (target.id === "dash-kpis-wrap" || target.id === "dash-kpis") {
      document.querySelectorAll(".dash-v2-chip").forEach(function (b) {
        b.classList.remove("is-on");
      });
      scheduleLoad();
    }
    if (target.id === "analise-fila-container") {
      renderAnaliseFromDom();
      var on = document.querySelector(".dash-v2-fila-card.is-on");
      if (on) filaAtiva = on.getAttribute("data-fila");
    }
  });

  document.body.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest(".dash-v2-fila-card");
    if (!btn) return;
    filaAtiva = btn.getAttribute("data-fila");
    document.querySelectorAll(".dash-v2-fila-card").forEach(function (b) {
      b.classList.toggle("is-on", b === btn);
    });
  });

  document.body.addEventListener("dashChartReload", function () {
    scheduleLoad();
  });

  var btnLimpar = document.getElementById("dash-limpar");
  if (btnLimpar) {
    btnLimpar.addEventListener("click", function () {
      if (elParceiro) elParceiro.value = "";
      if (elEsp) elEsp.value = "";
      if (elStatus) elStatus.value = "";
      setPreset("mes");
    });
  }

  var btnExport = document.getElementById("dash-exportar");
  if (btnExport) btnExport.addEventListener("click", exportCharts);

  var btnPrev = document.getElementById("dash-equipe-prev");
  var btnNext = document.getElementById("dash-equipe-next");
  if (btnPrev) btnPrev.addEventListener("click", function () { equipePage -= 1; paintEquipePage(); });
  if (btnNext) btnNext.addEventListener("click", function () { equipePage += 1; paintEquipePage(); });

  if (!elDe.value) elDe.value = root.getAttribute("data-de") || startOfMonth(isoToday());
  if (!elAte.value) elAte.value = root.getAttribute("data-ate") || isoToday();
  if (elEscopo && !elEscopo.value) {
    elEscopo.value = root.getAttribute("data-escopo") || "meus";
  }
  var wrap = document.getElementById("dash-esp-wrap");
  if (wrap) wrap.hidden = escopoAtual() !== "global";
  carregar();
})();

(function () {
  function parseSchema() {
    const schemaEl = document.getElementById("demanda-schema");
    if (!schemaEl) return null;
    try {
      return JSON.parse(schemaEl.textContent);
    } catch (e) {
      return null;
    }
  }

  function fieldControl(row) {
    return row.querySelector("input, select, textarea");
  }

  function initDraft(form) {
    const key = form.getAttribute("data-demanda-draft-key") || "nio_demanda_draft_v1";
    let restoring = false;

    function collect() {
      const data = {};
      form.querySelectorAll("input, select, textarea").forEach(function (el) {
        if (!el.name || el.type === "file" || el.type === "hidden" || el.type === "submit" || el.type === "button") {
          return;
        }
        if (el.type === "checkbox" || el.type === "radio") {
          if (el.checked) data[el.name] = el.value;
          return;
        }
        data[el.name] = el.value;
      });
      return data;
    }

    function save() {
      if (restoring) return;
      try {
        localStorage.setItem(key, JSON.stringify(collect()));
      } catch (e) {
        /* quota / private mode */
      }
    }

    function restore() {
      let raw;
      try {
        raw = localStorage.getItem(key);
      } catch (e) {
        return;
      }
      if (!raw) return;
      let data;
      try {
        data = JSON.parse(raw);
      } catch (e) {
        return;
      }
      restoring = true;
      Object.keys(data).forEach(function (name) {
        const el = form.querySelector('[name="' + name + '"]');
        if (!el || el.type === "file") return;
        if (el.type === "checkbox" || el.type === "radio") {
          const match = form.querySelector('[name="' + name + '"][value="' + data[name] + '"]');
          if (match) match.checked = true;
          return;
        }
        if (!el.value) el.value = data[name];
      });
      restoring = false;
    }

    function clear() {
      try {
        localStorage.removeItem(key);
      } catch (e) {
        /* ignore */
      }
    }

    restore();
    form.addEventListener("input", save);
    form.addEventListener("change", save);
    return { save: save, clear: clear, restore: restore };
  }

  function initDropzone(form) {
    const zone = form.querySelector("[data-dropzone]");
    const inputHost = form.querySelector(".demanda-file-input-host");
    const input = inputHost ? inputHost.querySelector('input[type="file"]') : null;
    const chips = form.querySelector("[data-file-chips]");
    if (!zone || !input || !chips) return;

    if (!input.multiple) input.multiple = true;
    let selected = [];

    function fileKey(f) {
      return f.name + ":" + f.size + ":" + f.lastModified;
    }

    function commit() {
      const dt = new DataTransfer();
      selected.forEach(function (f) {
        dt.items.add(f);
      });
      input.files = dt.files;
      chips.innerHTML = "";
      selected.forEach(function (file, index) {
        const li = document.createElement("li");
        li.className = "demanda-file-chip";
        const name = document.createElement("span");
        name.className = "demanda-file-chip-name";
        name.textContent = file.name;
        const rm = document.createElement("button");
        rm.type = "button";
        rm.className = "demanda-file-chip-remove";
        rm.setAttribute("aria-label", "Remover " + file.name);
        rm.textContent = "×";
        rm.addEventListener("click", function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          selected.splice(index, 1);
          commit();
        });
        li.appendChild(name);
        li.appendChild(rm);
        chips.appendChild(li);
      });
      zone.classList.toggle("has-files", selected.length > 0);
    }

    function mergeFiles(incoming) {
      const map = new Map(selected.map(function (f) {
        return [fileKey(f), f];
      }));
      Array.from(incoming || []).forEach(function (f) {
        map.set(fileKey(f), f);
      });
      selected = Array.from(map.values());
      commit();
    }

    zone.addEventListener("click", function (ev) {
      if (ev.target.closest(".demanda-file-chip-remove")) return;
      input.click();
    });

    zone.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        input.click();
      }
    });

    ["dragenter", "dragover"].forEach(function (evt) {
      zone.addEventListener(evt, function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        zone.classList.add("is-dragover");
      });
    });

    ["dragleave", "drop"].forEach(function (evt) {
      zone.addEventListener(evt, function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        zone.classList.remove("is-dragover");
      });
    });

    zone.addEventListener("drop", function (ev) {
      const dropped = ev.dataTransfer && ev.dataTransfer.files;
      if (dropped && dropped.length) mergeFiles(dropped);
    });

    input.addEventListener("change", function () {
      mergeFiles(input.files);
    });

    commit();
  }

  function lockSubmit(form) {
    const btn = form.querySelector("[data-submit-btn]");
    if (!btn || btn.disabled) return false;
    btn.disabled = true;
    btn.classList.add("is-loading");
    btn.setAttribute("aria-busy", "true");
    const label = btn.querySelector(".demanda-submit-label");
    const spinner = btn.querySelector(".demanda-spinner");
    if (label) label.textContent = "Criando ticket...";
    if (spinner) spinner.hidden = false;
    return true;
  }

  function initDemandaForm(form) {
    if (!form || form.dataset.demandaBound) return;
    form.dataset.demandaBound = "1";

    const schema = parseSchema();
    if (!schema) return;

    const tipoSelect = form.querySelector('[name="tipo"]');
    // Hint fica fora do <form> (irmão no panel) — busca no painel pai.
    const panel = form.closest(".demanda-panel") || form.parentElement;
    const hint =
      (panel && panel.querySelector("[data-tipo-hint]")) ||
      document.querySelector("[data-tipo-hint]");
    const rows = Array.from(form.querySelectorAll("[data-field]"));
    const detalhesFs = form.querySelector('[data-section="detalhes"]');
    const draft = initDraft(form);
    initDropzone(form);

    let submitting = false;

    function apply() {
      const tipo = tipoSelect ? tipoSelect.value : "";
      const cfg = schema[tipo];
      const allowed = new Set(cfg ? cfg.campos : []);
      const required = new Set(cfg ? cfg.obrigatorios : []);
      const labels = Object.assign({}, (cfg && cfg.labels) || {});
      const visivelSe = (cfg && cfg.visivel_se) || {};
      const labelsSe = (cfg && cfg.labels_se) || {};

      Object.keys(labelsSe).forEach(function (triggerName) {
        const trigger = form.querySelector('[name="' + triggerName + '"]');
        const valor = trigger ? trigger.value : "";
        const overlay = (labelsSe[triggerName] || {})[valor] || {};
        Object.keys(overlay).forEach(function (campo) {
          labels[campo] = overlay[campo];
        });
      });

      if (hint) {
        hint.textContent = cfg
          ? cfg.titulo
          : "Selecione o tipo da demanda para ver só os campos necessários.";
      }

      let algumDetalhe = false;

      rows.forEach(function (row) {
        const name = row.getAttribute("data-field");
        if (name === "tipo" || name === "parceiro") {
          row.hidden = false;
          row.classList.add("demanda-field--visible");
          return;
        }
        let show = !!tipo && allowed.has(name);
        if (show && name === "descricao" && cfg && cfg.descricao_se) {
          const trigger = form.querySelector('[name="' + cfg.descricao_se.campo + '"]');
          show = !!(trigger && trigger.value === cfg.descricao_se.valor);
        }
        if (show && visivelSe[name]) {
          const regra = visivelSe[name];
          const trigger = form.querySelector('[name="' + regra.campo + '"]');
          show = !!(trigger && trigger.value === regra.valor);
        }

        const wasHidden = row.hidden;
        row.hidden = !show;
        row.classList.toggle("demanda-field--visible", show);
        if (show && wasHidden) {
          row.classList.remove("demanda-field--anim");
          void row.offsetWidth;
          row.classList.add("demanda-field--anim");
        }

        if (show && name !== "evidencias") algumDetalhe = true;

        const label = row.querySelector("label");
        if (label && show) {
          if (!label.getAttribute("data-base-label")) {
            label.setAttribute("data-base-label", label.textContent.replace(/\s*\*$/, "").trim());
          }
          const base = labels[name] || label.getAttribute("data-base-label");
          const extraReq = !!(visivelSe[name] && show);
          const req =
            required.has(name) ||
            extraReq ||
            (name === "descricao" && cfg && cfg.descricao_se && show);
          label.textContent = req ? base + " *" : base;
        }

        const control = fieldControl(row);
        if (control) {
          control.disabled = !show;
        }
      });

      if (detalhesFs) {
        detalhesFs.hidden = !algumDetalhe;
        detalhesFs.classList.toggle("demanda-fieldset--visible", algumDetalhe);
      }

      const guiaMobilidade = form.querySelector("[data-guia-mobilidade]");
      if (guiaMobilidade) {
        guiaMobilidade.hidden = tipo !== "mobilidade_5g_chip";
      }
    }

    function tipoAtual() {
      return tipoSelect ? tipoSelect.value : "";
    }

    function atualizarResumoOsSa() {
      const pedido = form.querySelector('[name="pedido"]');
      const sa = form.querySelector('[name="sa"]');
      const resumo = form.querySelector("[data-os-sa-resumo]");
      if (!resumo) return;
      const os = pedido ? pedido.value.trim() : "";
      const numeroSa = sa ? sa.value.trim() : "";
      if (tipoAtual() === "reparo" && os && numeroSa) {
        resumo.hidden = false;
        resumo.textContent = os + " - " + numeroSa;
      } else {
        resumo.hidden = true;
        resumo.textContent = "";
      }
    }

    let consultaSa = 0;
    function consultarSaOsab() {
      if (tipoAtual() !== "reparo") {
        const ajuda = form.querySelector("[data-sa-ajuda]");
        if (ajuda) ajuda.hidden = true;
        atualizarResumoOsSa();
        return;
      }
      const urlBase = form.getAttribute("data-sa-osab-url");
      const pedido = form.querySelector('[name="pedido"]');
      const sa = form.querySelector('[name="sa"]');
      const ajuda = form.querySelector("[data-sa-ajuda]");
      const parceiro = form.querySelector('[name="parceiro"]');
      const os = pedido ? pedido.value.trim() : "";
      if (!urlBase || !os || !sa) {
        if (ajuda) ajuda.hidden = true;
        atualizarResumoOsSa();
        return;
      }
      const seq = ++consultaSa;
      const url = new URL(urlBase, window.location.origin);
      url.searchParams.set("pedido", os);
      if (parceiro && parceiro.value) url.searchParams.set("parceiro", parceiro.value);
      fetch(url.toString(), { headers: { "X-Requested-With": "XMLHttpRequest" } })
        .then(function (resp) { return resp.ok ? resp.json() : null; })
        .then(function (data) {
          if (seq !== consultaSa || !data) return;
          if (data.encontrado && data.sa) {
            if (!sa.value.trim() || sa.dataset.saAuto === "1") {
              sa.value = data.sa;
              sa.dataset.saAuto = "1";
            }
            if (ajuda) ajuda.hidden = true;
          } else if (ajuda) {
            ajuda.hidden = false;
            if (sa.dataset.saAuto === "1") {
              sa.value = "";
              sa.dataset.saAuto = "";
            }
          }
          atualizarResumoOsSa();
        })
        .catch(function () {
          if (ajuda) ajuda.hidden = false;
        });
    }

    form.addEventListener("change", apply);
    form.addEventListener("change", function (ev) {
      const nome = ev.target && ev.target.name;
      if (nome === "tipo" || nome === "pedido" || nome === "parceiro" || nome === "sa") {
        consultarSaOsab();
      }
    });
    const pedidoCampo = form.querySelector('[name="pedido"]');
    if (pedidoCampo) {
      pedidoCampo.addEventListener("blur", consultarSaOsab);
    }
    const saCampo = form.querySelector('[name="sa"]');
    if (saCampo) {
      saCampo.addEventListener("input", function () {
        saCampo.dataset.saAuto = "";
        atualizarResumoOsSa();
      });
    }
    form.addEventListener("input", function (ev) {
      const t = ev.target;
      if (t && (t.name === "tipo" || (schema[tipoSelect && tipoSelect.value] || {}).visivel_se)) {
        /* visibility may depend on sibling selects */
      }
    });

    form.addEventListener("submit", function (ev) {
      if (submitting) {
        ev.preventDefault();
        return;
      }
      if (!form.checkValidity()) {
        return;
      }
      submitting = true;
      if (!lockSubmit(form)) {
        ev.preventDefault();
        return;
      }
      draft.clear();
      form.querySelectorAll("[data-field]").forEach(function (row) {
        if (row.hidden) {
          const control = fieldControl(row);
          if (control && control.type !== "file") control.disabled = true;
        }
      });
    });

    apply();
    consultarSaOsab();
  }

  function boot() {
    document.querySelectorAll("form[data-demanda-form]").forEach(initDemandaForm);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();

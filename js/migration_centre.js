/**
 * DATA IMPORT & MIGRATION CENTRE (UI Controller)
 * Connected to Desktop BackendBridge (migration_* @pyqtSlot endpoints) via QWebChannel.
 * Enforces explicit Destination Engine separation (Traditional Billing vs Fast Billing POS),
 * multi-file category tagging, field mapping + templates, validation preview, isolated
 * Dry Run verification, owner confirmation gate, and quantitative reconciliation reports.
 */
(function () {
  "use strict";

  const CATEGORY_OPTIONS = [
    { value: "company_config", label: "Company & Business Config" },
    { value: "branches_godowns", label: "Branches & Warehouses/Godowns" },
    { value: "tax_config", label: "GST & Tax Configuration" },
    { value: "chart_of_accounts", label: "Chart of Accounts & Ledgers" },
    { value: "customers", label: "Customers" },
    { value: "suppliers", label: "Suppliers" },
    { value: "products", label: "Products & Stock Items" },
    { value: "opening_balances", label: "Opening Ledger Balances" },
    { value: "opening_stock", label: "Opening Stock & Godown Stock" },
    { value: "purchase_vouchers", label: "Purchase Transactions" },
    { value: "sales_invoices", label: "Sales Transactions" },
    { value: "returns", label: "Sales & Purchase Returns" },
    { value: "receipts_payments", label: "Receipts & Payments (Allocations)" },
    { value: "journals", label: "Journal & Financial Vouchers" },
    { value: "other_historical", label: "Quotations / Other Historical" }
  ];

  let state = {
    initialized: false,
    activeBatchId: null,
    batch: null,
    overview: null,
    selectedFileId: null,
    activeStep: 1,
    companiesCache: { traditional: [], fast_billing: [] }
  };

  function _esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function _el(id) {
    return document.getElementById(id);
  }

  function _toast(msg, isError) {
    if (typeof window.showNotification === "function") {
      window.showNotification(msg, isError ? "error" : "info");
    } else if (isError) {
      alert(msg);
    }
  }

  function _callBackend(methodName, args, onSuccess, onError) {
    if (!window.backend || typeof window.backend[methodName] !== "function") {
      const err = `Backend IPC method '${methodName}' is not available.`;
      if (onError) onError(err);
      else _toast(err, true);
      return;
    }
    const cb = (respStr) => {
      try {
        const res = typeof respStr === "string" ? JSON.parse(respStr) : respStr;
        if (res && res.success) {
          if (onSuccess) onSuccess(res.data || res);
        } else {
          const msg = (res && (res.error || res.message)) || "Operation failed.";
          if (onError) onError(msg, res);
          else _toast(msg, true);
        }
      } catch (e) {
        if (onError) onError(e.message);
        else _toast(`Response parse error: ${e.message}`, true);
      }
    };
    window.backend[methodName](...args, cb);
  }

  function setActiveStep(stepNum) {
    state.activeStep = stepNum;
    document.querySelectorAll("#view-data-migration-centre .mig-step-pill").forEach((pill) => {
      const s = Number(pill.dataset.step || 0);
      pill.classList.toggle("active", s === stepNum);
    });
    document.querySelectorAll("#view-data-migration-centre .mig-step-panel").forEach((panel) => {
      const s = Number(panel.dataset.step || 0);
      panel.style.display = s === stepNum ? "block" : "none";
    });
  }

  function renderOverview() {
    const ov = state.overview || {};
    const active = state.batch || ov.active_batch || {};
    const counts = active.summary || {};

    const map = {
      "mig-ov-batch-id": active.batch_id || "No Active Batch",
      "mig-ov-source": active.source_software || "-",
      "mig-ov-dest-engine": active.destination_engine === "fast_billing" ? "Fast Billing POS" : (active.destination_engine === "traditional" ? "Traditional Billing" : "-"),
      "mig-ov-company": active.destination_company_name || active.destination_company_id || "-",
      "mig-ov-branch": active.destination_branch_id || "BR01",
      "mig-ov-fy": active.financial_year || "-",
      "mig-ov-status": active.status || "IDLE",
      "mig-ov-imported": String(counts.imported_records || 0),
      "mig-ov-rejected": String(counts.rejected_records || 0),
      "mig-ov-duplicate": String(counts.duplicate_records || 0),
      "mig-ov-errors": String(counts.validation_errors || 0),
      "mig-ov-recon": active.reconciliation_status || "PENDING"
    };
    Object.keys(map).forEach((id) => {
      const node = _el(id);
      if (node) node.textContent = map[id];
    });

    const histBody = _el("mig-history-tbody");
    if (histBody) {
      const history = Array.isArray(ov.previous_migrations) ? ov.previous_migrations : [];
      if (history.length === 0) {
        histBody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:#64748b;">No previous migration batches recorded yet.</td></tr>';
      } else {
        histBody.innerHTML = history.map((h) => `
          <tr>
            <td><code>${_esc(h.batch_id)}</code></td>
            <td>${_esc(h.source_software)}</td>
            <td>${_esc(h.destination_engine)}</td>
            <td>${_esc(h.destination_company_id)}</td>
            <td>${_esc(h.financial_year)}</td>
            <td><span class="mig-status-badge">${_esc(h.status)}</span></td>
            <td>${_esc((h.summary && h.summary.imported_records) || 0)}</td>
            <td>${_esc((h.summary && h.summary.rejected_records) || 0)}</td>
            <td><button type="button" class="btn-classic mig-open-batch-btn" data-batch="${_esc(h.batch_id)}">Open</button></td>
          </tr>
        `).join("");
        histBody.querySelectorAll(".mig-open-batch-btn").forEach((btn) => {
          btn.addEventListener("click", () => {
            loadBatchState(btn.dataset.batch);
          });
        });
      }
    }
  }

  function populateDestinationCompanies() {
    const engSel = _el("mig-destination-engine");
    const compSel = _el("mig-dest-company");
    if (!engSel || !compSel) return;
    const engine = engSel.value || "traditional";

    const fillSelect = (list) => {
      if (!list || list.length === 0) {
        compSel.innerHTML = '<option value="">-- No active companies found --</option>';
        return;
      }
      compSel.innerHTML = list.map((c) => {
        const cid = c.id || c.code || "";
        const label = `${c.name || c.code} (${c.code || cid})`;
        const fy = c.fin_year || "2026-2027";
        return `<option value="${_esc(cid)}" data-fy="${_esc(fy)}">${_esc(label)}</option>`;
      }).join("");
      const firstOpt = compSel.options[0];
      const fyInput = _el("mig-fin-year");
      if (firstOpt && fyInput && !fyInput.value) {
        fyInput.value = firstOpt.dataset.fy || "2026-2027";
      }
    };

    if (engine === "traditional" && window.backend && typeof window.backend.traditional_listCompanies === "function") {
      window.backend.traditional_listCompanies((respStr) => {
        try {
          const r = JSON.parse(respStr);
          fillSelect(r.success ? (r.data || []) : []);
        } catch (e) {
          fillSelect([]);
        }
      });
    } else if (window.backend && typeof window.backend.listCompanies === "function") {
      window.backend.listCompanies((respStr) => {
        try {
          const r = JSON.parse(respStr);
          fillSelect(r.success ? (r.data || []) : []);
        } catch (e) {
          fillSelect([]);
        }
      });
    }
  }

  function renderUploadedFiles() {
    const tbody = _el("mig-uploaded-files-tbody");
    const fileSel = _el("mig-mapping-file-select");
    const files = (state.batch && state.batch.files) ? state.batch.files : [];

    if (tbody) {
      if (files.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#64748b;">No source files uploaded for this batch yet.</td></tr>';
      } else {
        tbody.innerHTML = files.map((f) => `
          <tr>
            <td>${_esc(f.filename)}</td>
            <td><code>${_esc(f.format)}</code></td>
            <td>${_esc(f.category)}</td>
            <td>${_esc(f.selected_sheet || "-")}</td>
            <td>${_esc(f.row_count)}</td>
            <td>${_esc(f.duplicate_row_count || 0)}</td>
            <td><button type="button" class="btn-classic mig-select-file-btn" data-file-id="${_esc(f.file_id)}">Inspect / Map</button></td>
          </tr>
        `).join("");
        tbody.querySelectorAll(".mig-select-file-btn").forEach((btn) => {
          btn.addEventListener("click", () => {
            state.selectedFileId = btn.dataset.fileId;
            renderFileAnalysis();
            renderMappingTable();
            setActiveStep(3);
          });
        });
      }
    }

    if (fileSel) {
      fileSel.innerHTML = files.map((f) =>
        `<option value="${_esc(f.file_id)}">${_esc(f.filename)} [${_esc(f.category)}]</option>`
      ).join("");
      if (!state.selectedFileId && files.length > 0) {
        state.selectedFileId = files[0].file_id;
      }
      if (state.selectedFileId) {
        fileSel.value = state.selectedFileId;
      }
    }
    const sheetSel = _el("mig-sheet-select");
    if (sheetSel && sheetSel.tagName === "SELECT") {
      const activeFile = getSelectedFile();
      const sheets = (activeFile && Array.isArray(activeFile.sheets)) ? activeFile.sheets : [];
      if (sheets.length > 0) {
        sheetSel.innerHTML = '<option value="">-- Auto / First Sheet --</option>' + sheets.map((s) =>
          `<option value="${_esc(s.name)}"${activeFile.selected_sheet === s.name ? " selected" : ""}>${_esc(s.name)} (${_esc(s.row_count)} rows)</option>`
        ).join("");
      }
    }
    renderFileAnalysis();
    renderMappingTable();
    refreshMappingTemplates();
  }

  let _templatesCache = [];

  function refreshMappingTemplates() {
    const tplSel = _el("mig-template-select");
    if (!tplSel) return;
    const f = getSelectedFile();
    const cat = f ? f.category : "";
    _callBackend("migration_listMappingTemplates", [cat], (list) => {
      _templatesCache = Array.isArray(list) ? list : [];
      tplSel.innerHTML = '<option value="">-- Select Saved Template --</option>' + _templatesCache.map((t, idx) =>
        `<option value="${idx}">${_esc(t.name)} [${_esc(t.source_software)} / ${_esc(t.category)}]</option>`
      ).join("");
    }, () => {});
  }

  function getSelectedFile() {
    const files = (state.batch && state.batch.files) ? state.batch.files : [];
    return files.find((f) => f.file_id === state.selectedFileId) || files[0] || null;
  }

  function renderFileAnalysis() {
    const box = _el("mig-analysis-summary");
    if (!box) return;
    const f = getSelectedFile();
    if (!f) {
      box.innerHTML = '<div style="color:#64748b;">Upload a file in Step 2 to inspect detected columns, inferred types, duplicates, and adapter notes.</div>';
      return;
    }
    const warnings = (f.adapter_warnings || []).map((w) => `<div class="mig-warn-line">${_esc(w)}</div>`).join("");
    const colsHtml = (f.headers || []).map((h) => {
      const st = (f.column_stats && f.column_stats[h]) || {};
      const samples = Array.isArray(st.sample) ? st.sample.map(_esc).join(", ") : "";
      return `<tr>
        <td><b>${_esc(h)}</b></td>
        <td><code>${_esc(st.inferred_type || "text")}</code></td>
        <td>${_esc(st.non_empty_count ?? 0)}</td>
        <td>${_esc(st.empty_count ?? 0)}</td>
        <td>${_esc(st.distinct_count ?? 0)}</td>
        <td>${samples || "-"}</td>
      </tr>`;
    }).join("");

    box.innerHTML = `
      ${warnings}
      <div style="margin:8px 0;font-size:12px;">
        <strong>File:</strong> ${_esc(f.filename)} | <strong>Rows:</strong> ${_esc(f.row_count)} |
        <strong>Exact Duplicate Rows:</strong> ${_esc(f.duplicate_row_count || 0)}
      </div>
      <div style="max-height:220px;overflow:auto;">
        <table class="erp-data-table" style="width:100%;font-size:12px;">
          <thead><tr><th>Source Header</th><th>Inferred Type</th><th>Non-Empty</th><th>Empty</th><th>Distinct</th><th>Sample Values</th></tr></thead>
          <tbody>${colsHtml}</tbody>
        </table>
      </div>
    `;
  }

  function renderMappingTable() {
    const tbody = _el("mig-mapping-tbody");
    const warnBox = _el("mig-mapping-warnings");
    if (!tbody) return;
    const f = getSelectedFile();
    if (!f) {
      tbody.innerHTML = '<tr><td colspan="3" style="text-align:center;color:#64748b;">No file selected for field mapping.</td></tr>';
      if (warnBox) warnBox.innerHTML = "";
      return;
    }

    const targets = f.available_target_fields || [];
    const currentMapping = f.field_mapping || {};
    const requiredFields = new Set(f.required_target_fields || []);

    tbody.innerHTML = (f.headers || []).map((hdr) => {
      const mappedTarget = currentMapping[hdr] || "__IGNORE__";
      const opts = [
        '<option value="__IGNORE__">-- Ignore Column --</option>',
        ...targets.map((tf) => `<option value="${_esc(tf)}"${tf === mappedTarget ? " selected" : ""}>${_esc(tf)}${requiredFields.has(tf) ? " *" : ""}</option>`)
      ].join("");
      const st = (f.column_stats && f.column_stats[hdr]) || {};
      return `<tr>
        <td><b>${_esc(hdr)}</b></td>
        <td><code>${_esc(st.inferred_type || "text")}</code></td>
        <td><select class="select-box mig-map-select" data-source-col="${_esc(hdr)}">${opts}</select></td>
      </tr>`;
    }).join("");

    const updateReqWarnings = () => {
      if (!warnBox) return;
      const chosen = new Set();
      tbody.querySelectorAll(".mig-map-select").forEach((sel) => {
        if (sel.value && sel.value !== "__IGNORE__") chosen.add(sel.value);
      });
      const missing = Array.from(requiredFields).filter((r) => !chosen.has(r));
      warnBox.innerHTML = missing.length > 0
        ? `<div class="mig-err-line">Missing required mapped fields for ${_esc(f.category)}: <b>${_esc(missing.join(", "))}</b></div>`
        : `<div class="mig-ok-line">All required target fields for ${_esc(f.category)} are mapped.</div>`;
    };
    tbody.querySelectorAll(".mig-map-select").forEach((sel) => sel.addEventListener("change", updateReqWarnings));
    updateReqWarnings();
  }

  function collectCurrentFileMapping() {
    const f = getSelectedFile();
    if (!f) return null;
    const mapping = {};
    document.querySelectorAll("#mig-mapping-tbody .mig-map-select").forEach((sel) => {
      mapping[sel.dataset.sourceCol] = sel.value || "__IGNORE__";
    });
    return { file_id: f.file_id, field_mapping: mapping };
  }

  function renderValidationPreview() {
    const val = (state.batch && state.batch.validation_report) || null;
    const tbody = _el("mig-preview-tbody");
    const strip = _el("mig-val-strip");
    if (!val || !tbody) return;

    if (strip) {
      strip.innerHTML = `
        <span>Total: <b>${_esc(val.total_records || 0)}</b></span> |
        <span style="color:#166534;">Valid: <b>${_esc(val.valid_records || 0)}</b></span> |
        <span style="color:#b45309;">Warnings: <b>${_esc(val.warning_records || 0)}</b></span> |
        <span style="color:#b91c1c;">Rejected: <b>${_esc(val.rejected_records || 0)}</b></span> |
        <span style="color:#9a3412;">Duplicates: <b>${_esc(val.duplicate_records || 0)}</b></span>
      `;
    }

    const previewRows = val.preview_records || [];
    if (previewRows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:#64748b;">No validated records to preview yet.</td></tr>';
      return;
    }

    tbody.innerHTML = previewRows.slice(0, 100).map((r) => `
      <tr>
        <td>${_esc(r.category)}</td>
        <td>${_esc(r.row_num)}</td>
        <td><span class="mig-status-badge">${_esc(r.status)}</span></td>
        <td><code>${_esc(JSON.stringify(r.transformed || {}))}</code></td>
        <td style="color:#b91c1c;">${_esc((r.errors || []).join("; "))}</td>
        <td style="color:#b45309;">${_esc((r.warnings || []).join("; "))}</td>
      </tr>
    `).join("");
  }

  function renderDryRunAndConfirm() {
    const dryBox = _el("mig-dryrun-summary");
    const confBox = _el("mig-confirm-summary");
    const dry = state.batch && state.batch.dry_run_report;
    if (dryBox && dry) {
      dryBox.innerHTML = `
        <div class="${dry.success ? "mig-ok-line" : "mig-err-line"}">
          <b>Dry Run ${dry.success ? "PASSED" : "FAILED"}</b> — Executed against isolated disposable clone (0 production writes).
        </div>
        <div style="margin-top:8px;font-size:12px;">
          <b>Imported (Simulated):</b> ${_esc(dry.imported_records)} |
          <b>Rejected:</b> ${_esc(dry.rejected_records)} |
          <b>Duplicates:</b> ${_esc(dry.duplicate_records)} |
          <b>Unsupported Archived:</b> ${_esc(dry.unsupported_records || 0)}
        </div>
        <pre style="margin-top:8px;max-height:160px;overflow:auto;background:#f8fafc;padding:8px;border:1px solid #e2e8f0;font-size:11px;">${_esc(JSON.stringify(dry.reconciliation || {}, null, 2))}</pre>
      `;
    }
    if (confBox && state.batch) {
      const b = state.batch;
      confBox.innerHTML = `
        <div><b>Batch ID:</b> <code>${_esc(b.batch_id)}</code></div>
        <div><b>Destination Engine:</b> ${_esc(b.destination_engine)}</div>
        <div><b>Destination Company / Branch / FY:</b> ${_esc(b.destination_company_id)} / ${_esc(b.destination_branch_id || "BR01")} / ${_esc(b.financial_year)}</div>
        <div><b>Expected Records to Import:</b> ${_esc((dry && dry.imported_records) ?? ((b.validation_report && b.validation_report.valid_records) || 0))}</div>
      `;
    }
  }

  function renderReconciliation() {
    const tbody = _el("mig-recon-tbody");
    const unsupBody = _el("mig-unsupported-tbody");
    const recon = state.batch && state.batch.reconciliation_report;
    if (tbody) {
      if (!recon || !Array.isArray(recon.metrics)) {
        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:#64748b;">Run Dry Run or Execute Import to generate reconciliation metrics.</td></tr>';
      } else {
        tbody.innerHTML = recon.metrics.map((m) => `
          <tr>
            <td><b>${_esc(m.metric)}</b></td>
            <td>${_esc(m.source_value)}</td>
            <td>${_esc(m.destination_value)}</td>
            <td>${_esc(m.difference)}</td>
            <td><span class="mig-status-badge">${_esc(m.status)}</span></td>
          </tr>
        `).join("");
      }
    }
    if (unsupBody) {
      const unsup = (state.batch && state.batch.unsupported_records) || [];
      unsupBody.innerHTML = unsup.length === 0
        ? '<tr><td colspan="3" style="text-align:center;color:#64748b;">No unsupported records archived in this batch.</td></tr>'
        : unsup.slice(0, 100).map((u) => `<tr><td>${_esc(u.category)}</td><td>${_esc(u.reason)}</td><td><code>${_esc(JSON.stringify(u.raw || {}))}</code></td></tr>`).join("");
    }
  }

  function loadBatchState(batchId) {
    _callBackend("migration_getBatchState", [batchId], (data) => {
      state.activeBatchId = data.batch_id;
      state.batch = data;
      renderOverview();
      renderUploadedFiles();
      renderValidationPreview();
      renderDryRunAndConfirm();
      renderReconciliation();
    });
  }

  function refreshOverview() {
    _callBackend("migration_getOverview", [], (data) => {
      state.overview = data;
      renderOverview();
    }, () => {
      renderOverview();
    });
  }

  function bindEvents() {
    if (state.initialized) return;
    state.initialized = true;

    const openLegacyBtn = _el("btn-mig-open-legacy-modal");
    if (openLegacyBtn) {
      openLegacyBtn.addEventListener("click", () => {
        const modal = _el("modal-data-migration");
        if (modal) modal.style.display = "flex";
      });
    }

    document.querySelectorAll("#view-data-migration-centre .mig-step-pill").forEach((pill) => {
      pill.addEventListener("click", () => setActiveStep(Number(pill.dataset.step || 1)));
    });

    const engSel = _el("mig-destination-engine");
    if (engSel) engSel.addEventListener("change", populateDestinationCompanies);

    const fileCatSel = _el("mig-file-category");
    if (fileCatSel) {
      fileCatSel.innerHTML = CATEGORY_OPTIONS.map((o) =>
        `<option value="${_esc(o.value)}">${_esc(o.label)}</option>`
      ).join("");
    }

    const btnNew = _el("btn-mig-new");
    if (btnNew) {
      btnNew.addEventListener("click", () => {
        state.activeBatchId = null;
        state.batch = null;
        state.selectedFileId = null;
        setActiveStep(1);
        renderOverview();
        renderUploadedFiles();
      });
    }

    const btnCreate = _el("btn-mig-create-batch");
    if (btnCreate) {
      btnCreate.addEventListener("click", () => {
        const payload = {
          source_software: (_el("mig-source-software") && _el("mig-source-software").value) || "CSV",
          destination_engine: (_el("mig-destination-engine") && _el("mig-destination-engine").value) || "traditional",
          destination_company_id: (_el("mig-dest-company") && _el("mig-dest-company").value) || "",
          destination_branch_id: (_el("mig-dest-branch") && _el("mig-dest-branch").value) || "BR01",
          financial_year: (_el("mig-fin-year") && _el("mig-fin-year").value) || "2026-2027",
          cutoff_date: (_el("mig-cutoff-date") && _el("mig-cutoff-date").value) || "",
          closing_as_opening_confirmed: Boolean(_el("mig-closing-as-opening") && _el("mig-closing-as-opening").checked),
          config_conflict_policy: (_el("mig-config-conflict") && _el("mig-config-conflict").value) || "SKIP"
        };
        _callBackend("migration_createSession", [JSON.stringify(payload)], (data) => {
          state.activeBatchId = data.batch_id;
          state.batch = data;
          renderOverview();
          renderUploadedFiles();
          setActiveStep(2);
          refreshOverview();
          _toast(`Created migration batch ${data.batch_id}.`);
        });
      });
    }

    const btnUpload = _el("btn-mig-upload-file");
    if (btnUpload) {
      btnUpload.addEventListener("click", () => {
        if (!state.activeBatchId) {
          _toast("Create a migration batch in Step 1 first.", true);
          return;
        }
        const fileInp = _el("mig-file-input");
        const fileObj = fileInp && fileInp.files && fileInp.files[0];
        if (!fileObj) {
          _toast("Select a CSV, Excel (.xlsx), or XML file first.", true);
          return;
        }
        const category = (_el("mig-file-category") && _el("mig-file-category").value) || "products";
        const sheetName = (_el("mig-sheet-select") && _el("mig-sheet-select").value) || "";
        const reader = new FileReader();
        reader.onload = (evt) => {
          const buf = evt.target && evt.target.result;
          const bytes = new Uint8Array(buf);
          let binary = "";
          const chunk = 0x8000;
          for (let i = 0; i < bytes.length; i += chunk) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
          }
          const b64 = btoa(binary);
          _callBackend(
            "migration_uploadAndAnalyzeFile",
            [state.activeBatchId, fileObj.name, category, sheetName, b64],
            (data) => {
              state.batch = data;
              if (data.files && data.files.length > 0) {
                state.selectedFileId = data.files[data.files.length - 1].file_id;
              }
              renderOverview();
              renderUploadedFiles();
              setActiveStep(3);
              _toast(`Uploaded & analyzed '${fileObj.name}'.`);
            }
          );
        };
        reader.readAsArrayBuffer(fileObj);
      });
    }

    const mapFileSel = _el("mig-mapping-file-select");
    if (mapFileSel) {
      mapFileSel.addEventListener("change", () => {
        state.selectedFileId = mapFileSel.value;
        renderFileAnalysis();
        renderMappingTable();
      });
    }

    const btnSaveMap = _el("btn-mig-apply-mapping");
    if (btnSaveMap) {
      btnSaveMap.addEventListener("click", () => {
        if (!state.activeBatchId) return;
        const m = collectCurrentFileMapping();
        if (!m) return;
        const taxInclusive = Boolean(_el("mig-tax-inclusive") && _el("mig-tax-inclusive").checked);
        _callBackend(
          "migration_updateFieldMapping",
          [state.activeBatchId, m.file_id, JSON.stringify({ field_mapping: m.field_mapping, tax_inclusive: taxInclusive })],
          (data) => {
            state.batch = data;
            _toast("Field mapping & transform options saved.");
          }
        );
      });
    }

    const btnSaveTpl = _el("btn-mig-save-template");
    if (btnSaveTpl) {
      btnSaveTpl.addEventListener("click", () => {
        const m = collectCurrentFileMapping();
        const f = getSelectedFile();
        const tplName = (_el("mig-template-name") && _el("mig-template-name").value.trim()) || "";
        if (!f || !m || !tplName) {
          _toast("Select a mapped file and enter a template name.", true);
          return;
        }
        _callBackend(
          "migration_saveMappingTemplate",
          [tplName, (state.batch && state.batch.source_software) || "CSV", f.category, JSON.stringify(m.field_mapping)],
          () => {
            refreshMappingTemplates();
            _toast(`Saved mapping template '${tplName}'.`);
          }
        );
      });
    }

    const btnLoadTpl = _el("btn-mig-load-template");
    if (btnLoadTpl) {
      btnLoadTpl.addEventListener("click", () => {
        const tplSel = _el("mig-template-select");
        const idx = tplSel && tplSel.value !== "" ? Number(tplSel.value) : -1;
        const tpl = idx >= 0 ? _templatesCache[idx] : null;
        const f = getSelectedFile();
        if (!tpl || !f || !state.activeBatchId) {
          _toast("Select a saved template and an uploaded file first.", true);
          return;
        }
        _callBackend(
          "migration_updateFieldMapping",
          [state.activeBatchId, f.file_id, JSON.stringify({ field_mapping: tpl.field_mapping || {} })],
          (data) => {
            state.batch = data;
            renderMappingTable();
            _toast(`Loaded mapping template '${tpl.name}'.`);
          }
        );
      });
    }

    const btnVal = _el("btn-mig-validate-preview");
    if (btnVal) {
      btnVal.addEventListener("click", () => {
        if (!state.activeBatchId) {
          _toast("Create a migration batch first.", true);
          return;
        }
        _callBackend("migration_validateAndPreview", [state.activeBatchId], (data) => {
          state.batch = data;
          renderOverview();
          renderValidationPreview();
          renderDryRunAndConfirm();
          setActiveStep(5);
        });
      });
    }

    const btnDry = _el("btn-mig-run-dry-run");
    if (btnDry) {
      btnDry.addEventListener("click", () => {
        if (!state.activeBatchId) return;
        _callBackend("migration_runDryRun", [state.activeBatchId], (data) => {
          state.batch = data;
          renderOverview();
          renderDryRunAndConfirm();
          renderReconciliation();
          setActiveStep(6);
        });
      });
    }

    const btnExec = _el("btn-mig-execute-import");
    if (btnExec) {
      btnExec.addEventListener("click", () => {
        if (!state.activeBatchId) return;
        const confirmed = Boolean(_el("mig-confirm-chk") && _el("mig-confirm-chk").checked);
        if (!confirmed) {
          _toast("Tick explicit Owner Confirmation checkbox before executing live import.", true);
          return;
        }
        _callBackend("migration_executeImport", [state.activeBatchId, true], (data) => {
          state.batch = data;
          renderOverview();
          renderDryRunAndConfirm();
          renderReconciliation();
          refreshOverview();
          setActiveStep(7);
          _toast("Migration batch executed and reconciled.");
        });
      });
    }

    const btnExport = _el("btn-mig-export-report");
    if (btnExport) {
      btnExport.addEventListener("click", () => {
        if (!state.activeBatchId) return;
        _callBackend("migration_exportErrorReport", [state.activeBatchId], (data) => {
          _toast(`Report exported to ${data.export_path || "DATA_DIR/migration_centre"}`);
        });
      });
    }

    const btnCleanup = _el("btn-mig-cleanup");
    if (btnCleanup) {
      btnCleanup.addEventListener("click", () => {
        _callBackend("migration_cleanupTempArtifacts", [30], (data) => {
          _toast(`Cleaned up ${data.removed_count || 0} expired migration artifacts.`);
          refreshOverview();
        });
      });
    }
  }

  window.initDataMigrationCentre = function () {
    bindEvents();
    populateDestinationCompanies();
    refreshOverview();
  };
})();

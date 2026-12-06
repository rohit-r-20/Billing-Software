/**
 * ALPHA BILLING - Traditional Billing Collections Management UI (Phase 2F.2C-4.8 Gate B4)
 * Strictly operational receivables follow-up, activity logging, promise-to-pay lifecycle,
 * broken promise evaluation, receipt reconciliation, follow-ups, and case assignment.
 * Delegates all state and financial authority to BackendBridge Slots 71-87 and AR/Payment slots.
 */
(function () {
  "use strict";

  const MUTATION_ROLES = new Set(["administrator", "store manager", "manager"]);

  const ACTIVITY_TYPES = [
    { value: "CALL", label: "Phone Call" },
    { value: "VISIT", label: "Customer Visit" },
    { value: "EMAIL", label: "Email" },
    { value: "SMS", label: "SMS" },
    { value: "WHATSAPP", label: "WhatsApp" },
    { value: "NOTE", label: "Internal Note" },
    { value: "REMINDER_NOTICE", label: "Reminder Notice" },
    { value: "DEMAND_LETTER", label: "Demand Letter" }
  ];

  const CONTACT_METHODS = [
    { value: "PHONE", label: "Phone" },
    { value: "VISIT", label: "In-Person Visit" },
    { value: "EMAIL", label: "Email" },
    { value: "SMS", label: "SMS" },
    { value: "WHATSAPP", label: "WhatsApp" },
    { value: "LETTER", label: "Postal Letter" },
    { value: "PORTAL", label: "Customer Portal" },
    { value: "NOTE", label: "Internal Note" }
  ];

  const FOLLOWUP_OUTCOMES = [
    { value: "CALL_BACK", label: "Call Back Scheduled" },
    { value: "PROMISE_TO_PAY", label: "Promise to Pay" },
    { value: "DISPUTE", label: "Invoice Dispute" },
    { value: "NO_ANSWER", label: "No Answer / Unreachable" },
    { value: "ESCALATED", label: "Escalated" },
    { value: "RESOLVED", label: "Resolved" },
    { value: "REFUSED_PAYMENT", label: "Refused Payment" }
  ];

  const QUEUE_FILTERS = [
    { key: "ALL", label: "All Worklist" },
    { key: "OVERDUE", label: "Overdue Receivables" },
    { key: "FOLLOWUPS_DUE_TODAY", label: "Follow-ups Due Today" },
    { key: "OVERDUE_FOLLOWUPS", label: "Overdue Follow-ups" },
    { key: "PENDING_PROMISES", label: "Pending Promises" },
    { key: "BROKEN_PROMISES", label: "Broken Promises" },
    { key: "MY_ASSIGNMENTS", label: "My Assignments" }
  ];

  const BADGE_STYLES = {
    OVERDUE: { bg: "#fee2e2", fg: "#991b1b", border: "#fecaca", text: "Overdue" },
    DUE_TODAY: { bg: "#fef3c7", fg: "#92400e", border: "#fde68a", text: "Due Today" },
    UPCOMING: { bg: "#dbeafe", fg: "#1e40af", border: "#bfdbfe", text: "Scheduled" },
    NONE: { bg: "#f1f5f9", fg: "#475569", border: "#cbd5e1", text: "No Follow-up" },
    PENDING: { bg: "#dbeafe", fg: "#1e40af", border: "#bfdbfe", text: "Pending" },
    BROKEN: { bg: "#7f1d1d", fg: "#ffffff", border: "#7f1d1d", text: "Broken" },
    KEPT: { bg: "#dcfce7", fg: "#166534", border: "#86efac", text: "Kept" },
    RESCHEDULED: { bg: "#f3e8ff", fg: "#6b21a8", border: "#d8b4fe", text: "Rescheduled" },
    CANCELLED: { bg: "#f1f5f9", fg: "#475569", border: "#cbd5e1", text: "Cancelled" },
    RESOLVED: { bg: "#dcfce7", fg: "#166534", border: "#86efac", text: "Resolved" },
    NORMAL: { bg: "#dcfce7", fg: "#166534", border: "#86efac", text: "Normal" },
    WARNING: { bg: "#fef3c7", fg: "#92400e", border: "#fde68a", text: "Warning" },
    HIGH_RISK: { bg: "#fee2e2", fg: "#991b1b", border: "#fecaca", text: "High Risk" },
    BLOCKED: { bg: "#7f1d1d", fg: "#ffffff", border: "#7f1d1d", text: "Credit Blocked" }
  };

  const state = {
    initialized: false,
    activeTab: "worklist", // worklist | followups | promises | customer
    filterType: "ALL",
    asOfDate: "",
    search: "",
    limit: 20,
    offset: 0,
    totalRecords: 0,
    worklistRows: [],
    summary: null,
    followupSubMode: "DUE_TODAY", // DUE_TODAY | OVERDUE
    followupMineOnly: false,
    followupRows: [],
    brokenPreviewRows: [],
    selectedCustomerId: "",
    selectedCustomerName: "",
    selectedInvoiceFilterId: "",
    customerData: {
      outstanding: null,
      creditExposure: null,
      invoices: [],
      activities: [],
      promises: []
    },
    customerCatalog: [],
    usersCache: [],
    activePromiseDetail: null,
    activeReconcilePromise: null,
    reconcileReceipts: [],
    pendingCustomerOpenId: null,
    loadingWorklist: false,
    loadingCustomer: false,
    submitting: {
      activity: false,
      promise: false,
      reschedule: false,
      cancel: false,
      reconcile: false,
      evaluateBroken: false,
      syncReceipts: false,
      reassign: false
    }
  };

  function _todayIso() {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, "0");
    const d = String(now.getDate()).padStart(2, "0");
    return `${y}-${m}-${d}`;
  }

  function _esc(v) {
    return String(v === undefined || v === null ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function _fmtMoney(val) {
    if (typeof window.formatMoney === "function") {
      return window.formatMoney(val);
    }
    const n = parseFloat(val || 0);
    return `₹ ${isNaN(n) ? "0.00" : n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function _notify(msg, type) {
    if (typeof window.showNotification === "function") {
      window.showNotification(msg, type || "info");
    } else if (typeof window.showToast === "function") {
      window.showToast(msg);
    }
  }

  function _badgeHtml(key, customLabel) {
    const clean = String(key || "NONE").toUpperCase();
    const spec = BADGE_STYLES[clean] || { bg: "#f1f5f9", fg: "#334155", border: "#cbd5e1", text: clean };
    const label = customLabel || spec.text;
    return `<span class="col-status-badge" style="background:${spec.bg};color:${spec.fg};border:1px solid ${spec.border};">${_esc(label)}</span>`;
  }

  function _getCurrentUser() {
    if (window.BusinessContext && typeof window.BusinessContext.getCurrentUser === "function") {
      return window.BusinessContext.getCurrentUser();
    }
    return null;
  }

  function _canMutate() {
    const u = _getCurrentUser();
    if (!u || !u.role) return false;
    return MUTATION_ROLES.has(String(u.role).trim().toLowerCase());
  }

  function _callBridge(methodName, args, onOk, onErr) {
    const handleSuccess = (parsed) => {
      if (parsed && parsed.success) {
        if (typeof onOk === "function") onOk(parsed.data);
      } else {
        const errMsg = (parsed && parsed.error) ? parsed.error : `Operation '${methodName}' failed.`;
        if (typeof onErr === "function") onErr(errMsg);
      }
    };
    const handleFailure = (err) => {
      const msg = err && err.message ? err.message : String(err || "Communication error");
      if (typeof onErr === "function") onErr(msg);
    };

    if (typeof window.invokeBackendAsync === "function") {
      window.invokeBackendAsync(methodName, args, handleSuccess, handleFailure);
      return;
    }

    const bridge = window.backend;
    if (!bridge || typeof bridge[methodName] !== "function") {
      handleFailure(`Backend slot '${methodName}' unavailable.`);
      return;
    }
    try {
      bridge[methodName](...(Array.isArray(args) ? args : []), (raw) => {
        try {
          const parsed = typeof raw === "string" ? JSON.parse(raw) : raw;
          handleSuccess(parsed);
        } catch (e) {
          handleFailure(e);
        }
      });
    } catch (e) {
      handleFailure(e);
    }
  }

  function _openModal(id) {
    if (typeof window.openModal === "function") {
      window.openModal(id);
    } else {
      const el = document.getElementById(id);
      if (el) {
        el.classList.add("show");
        el.style.display = "flex";
      }
    }
  }

  function _closeModal(id) {
    if (typeof window.closeModal === "function") {
      window.closeModal(id);
    } else {
      const el = document.getElementById(id);
      if (el) {
        el.classList.remove("show");
        el.style.display = "none";
      }
    }
  }

  function _setBanner(bannerId, msg, kind) {
    const el = document.getElementById(bannerId);
    if (!el) return;
    if (!msg) {
      el.style.display = "none";
      el.textContent = "";
      return;
    }
    const palette = kind === "success"
      ? { bg: "#f0fdf4", border: "#86efac", fg: "#166534" }
      : kind === "warning"
        ? { bg: "#fffbeb", border: "#fde68a", fg: "#92400e" }
        : { bg: "#fef2f2", border: "#fecaca", fg: "#991b1b" };
    el.style.display = "block";
    el.style.background = palette.bg;
    el.style.borderColor = palette.border;
    el.style.color = palette.fg;
    el.textContent = msg;
  }

  function _syncRoleUI() {
    const canWrite = _canMutate();
    const readonlyBanner = document.getElementById("col-readonly-role-banner");
    if (readonlyBanner) {
      readonlyBanner.style.display = canWrite ? "none" : "flex";
    }
    document.querySelectorAll(".col-mutation-only").forEach((el) => {
      el.style.display = canWrite ? "" : "none";
      el.disabled = !canWrite;
    });
  }

  function _populateSelectOptions(selectId, items, defaultVal) {
    const sel = document.getElementById(selectId);
    if (!sel) return;
    sel.innerHTML = items.map((it) => `<option value="${_esc(it.value)}">${_esc(it.label)}</option>`).join("");
    if (defaultVal) sel.value = defaultVal;
  }

  // =========================================================================
  // INITIALIZATION & EVENT BINDING
  // =========================================================================
  function resetWorkspaceState() {
    state.filterType = "ALL";
    state.search = "";
    state.offset = 0;
    state.totalRecords = 0;
    state.worklistRows = [];
    state.summary = null;
    state.followupRows = [];
    state.brokenPreviewRows = [];
    state.selectedCustomerId = "";
    state.selectedCustomerName = "";
    state.selectedInvoiceFilterId = "";
    state.customerData = { outstanding: null, creditExposure: null, invoices: [], activities: [], promises: [] };
    state.customerCatalog = [];
    state.usersCache = [];
    const searchEl = document.getElementById("col-worklist-search");
    if (searchEl) searchEl.value = "";
    const placeholder = document.getElementById("col-customer-placeholder");
    const content = document.getElementById("col-customer-content");
    if (placeholder) placeholder.style.display = "block";
    if (content) content.style.display = "none";
  }

  function bindEventsOnce() {
    if (state.initialized) return;
    state.initialized = true;

    if (window.BusinessContext && typeof window.BusinessContext.on === "function") {
      window.BusinessContext.on("auth-state-changed", () => resetWorkspaceState());
      window.BusinessContext.on("context-changed", () => resetWorkspaceState());
    }

    const dateInp = document.getElementById("col-as-of-date");
    if (dateInp && !dateInp.value) {
      dateInp.value = _todayIso();
    }
    state.asOfDate = dateInp ? (dateInp.value || _todayIso()) : _todayIso();

    _populateSelectOptions("col-act-type", ACTIVITY_TYPES, "CALL");
    _populateSelectOptions("col-act-method", CONTACT_METHODS, "PHONE");
    _populateSelectOptions("col-act-outcome", FOLLOWUP_OUTCOMES, "CALL_BACK");

    // Top Navigation / Ribbon Back & Close
    const backBtn = document.getElementById("btn-collections-back");
    if (backBtn) backBtn.addEventListener("click", () => {
      if (typeof window.showScreen === "function") window.showScreen("view-dashboard");
    });
    const closeBtn = document.getElementById("btn-collections-close");
    if (closeBtn) closeBtn.addEventListener("click", () => {
      if (typeof window.closeActiveStandaloneWorkspace === "function") {
        window.closeActiveStandaloneWorkspace();
      } else if (typeof window.showScreen === "function") {
        window.showScreen("view-dashboard");
      }
    });

    // Sub-tabs
    document.querySelectorAll("[data-col-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchTab(btn.getAttribute("data-col-tab"));
      });
    });

    // Queue filter buttons
    const filterHost = document.getElementById("col-queue-filter-bar");
    if (filterHost) {
      filterHost.innerHTML = QUEUE_FILTERS.map((q) => (
        `<button type="button" class="btn-classic col-filter-pill${q.key === state.filterType ? " active" : ""}" data-col-filter="${q.key}">${_esc(q.label)}</button>`
      )).join("");
      filterHost.querySelectorAll("[data-col-filter]").forEach((b) => {
        b.addEventListener("click", () => {
          state.filterType = b.getAttribute("data-col-filter");
          state.offset = 0;
          _renderFilterPills();
          loadWorklist();
        });
      });
    }

    // Search, Date, Page size, Refresh
    const searchEl = document.getElementById("col-worklist-search");
    if (searchEl) {
      searchEl.addEventListener("input", () => {
        state.search = searchEl.value.trim().toLowerCase();
        renderWorklistTable();
      });
    }
    if (dateInp) {
      dateInp.addEventListener("change", () => {
        state.asOfDate = dateInp.value || _todayIso();
        state.offset = 0;
        refreshActiveView();
      });
    }
    const pageSizeEl = document.getElementById("col-page-size");
    if (pageSizeEl) {
      pageSizeEl.addEventListener("change", () => {
        state.limit = parseInt(pageSizeEl.value || "20", 10) || 20;
        state.offset = 0;
        loadWorklist();
      });
    }
    const refreshBtn = document.getElementById("btn-col-refresh");
    if (refreshBtn) refreshBtn.addEventListener("click", () => refreshActiveView());

    const prevBtn = document.getElementById("btn-col-prev-page");
    if (prevBtn) prevBtn.addEventListener("click", () => {
      if (state.offset > 0) {
        state.offset = Math.max(0, state.offset - state.limit);
        loadWorklist();
      }
    });
    const nextBtn = document.getElementById("btn-col-next-page");
    if (nextBtn) nextBtn.addEventListener("click", () => {
      if (state.offset + state.worklistRows.length < state.totalRecords) {
        state.offset += state.limit;
        loadWorklist();
      }
    });

    // Follow-up tab controls
    document.querySelectorAll("[data-col-fu-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.followupSubMode = btn.getAttribute("data-col-fu-mode");
        loadFollowupsTab();
      });
    });
    const fuMineChk = document.getElementById("col-fu-mine-only");
    if (fuMineChk) {
      fuMineChk.addEventListener("change", () => {
        state.followupMineOnly = !!fuMineChk.checked;
        loadFollowupsTab();
      });
    }

    // Broken Promises & Sync actions
    const evalBrokenBtn = document.getElementById("btn-col-evaluate-broken");
    if (evalBrokenBtn) evalBrokenBtn.addEventListener("click", handleEvaluateBrokenPromises);
    const syncReceiptsBtn = document.getElementById("btn-col-sync-receipts");
    if (syncReceiptsBtn) syncReceiptsBtn.addEventListener("click", () => handleSyncReceipts(""));

    // Customer Collections View controls
    const custPicker = document.getElementById("col-customer-picker");
    if (custPicker) {
      custPicker.addEventListener("change", () => {
        if (custPicker.value) {
          openCustomerView(custPicker.value, custPicker.options[custPicker.selectedIndex]?.text || "");
        }
      });
    }
    const custBackBtn = document.getElementById("btn-col-cust-back-worklist");
    if (custBackBtn) custBackBtn.addEventListener("click", () => switchTab("worklist"));
    const custLogActBtn = document.getElementById("btn-col-cust-log-activity");
    if (custLogActBtn) custLogActBtn.addEventListener("click", () => openActivityModal(state.selectedCustomerId, ""));
    const custCreatePtpBtn = document.getElementById("btn-col-cust-create-ptp");
    if (custCreatePtpBtn) custCreatePtpBtn.addEventListener("click", () => openCreatePromiseModal(state.selectedCustomerId, ""));
    const custReassignBtn = document.getElementById("btn-col-cust-reassign");
    if (custReassignBtn) custReassignBtn.addEventListener("click", () => openReassignModal(state.selectedCustomerId));
    const custSyncBtn = document.getElementById("btn-col-cust-sync");
    if (custSyncBtn) custSyncBtn.addEventListener("click", () => handleSyncReceipts(state.selectedCustomerId));
    const custReceiveBtn = document.getElementById("btn-col-cust-receive");
    if (custReceiveBtn) custReceiveBtn.addEventListener("click", () => {
      if (!state.selectedCustomerId) return;
      if (typeof window.showScreen === "function") window.showScreen("view-customer-receipt");
      if (typeof window.initCustomerReceiptScreen === "function") window.initCustomerReceiptScreen(state.selectedCustomerId);
    });
    const clearInvFilterBtn = document.getElementById("btn-col-cust-clear-inv-filter");
    if (clearInvFilterBtn) clearInvFilterBtn.addEventListener("click", () => {
      state.selectedInvoiceFilterId = "";
      loadCustomerActivitiesOnly();
    });

    // Activity Modal bindings
    const actOutcomeEl = document.getElementById("col-act-outcome");
    if (actOutcomeEl) {
      actOutcomeEl.addEventListener("change", () => {
        const box = document.getElementById("col-act-atomic-ptp-box");
        if (box) box.style.display = actOutcomeEl.value === "PROMISE_TO_PAY" ? "grid" : "none";
      });
    }
    const actSaveBtn = document.getElementById("btn-col-act-submit");
    if (actSaveBtn) actSaveBtn.addEventListener("click", submitActivityForm);
    ["btn-close-col-activity-modal", "btn-col-act-cancel"].forEach((id) => {
      const b = document.getElementById(id);
      if (b) b.addEventListener("click", () => _closeModal("modal-collection-activity"));
    });

    // Create Promise Modal bindings
    document.querySelectorAll('input[name="col-ptp-mode"]').forEach((r) => {
      r.addEventListener("change", togglePromiseAllocationMode);
    });
    const ptpInvSel = document.getElementById("col-ptp-invoice-select");
    if (ptpInvSel) {
      ptpInvSel.addEventListener("change", () => {
        const opt = ptpInvSel.options[ptpInvSel.selectedIndex];
        const outAmt = opt ? opt.getAttribute("data-outstanding") : "";
        const amtEl = document.getElementById("col-ptp-amount");
        if (outAmt && amtEl) amtEl.value = outAmt;
      });
    }
    const ptpSaveBtn = document.getElementById("btn-col-ptp-submit");
    if (ptpSaveBtn) ptpSaveBtn.addEventListener("click", submitCreatePromiseForm);
    ["btn-close-col-promise-modal", "btn-col-ptp-cancel"].forEach((id) => {
      const b = document.getElementById(id);
      if (b) b.addEventListener("click", () => _closeModal("modal-collection-promise"));
    });

    // Promise Detail / Reschedule / Cancel Modal bindings
    ["btn-close-col-promise-detail", "btn-col-pdet-close"].forEach((id) => {
      const b = document.getElementById(id);
      if (b) b.addEventListener("click", () => _closeModal("modal-collection-promise-detail"));
    });
    const showReschedBtn = document.getElementById("btn-col-pdet-show-reschedule");
    if (showReschedBtn) showReschedBtn.addEventListener("click", () => toggleDetailActionPanel("reschedule"));
    const showCancelBtn = document.getElementById("btn-col-pdet-show-cancel");
    if (showCancelBtn) showCancelBtn.addEventListener("click", () => toggleDetailActionPanel("cancel"));
    const openReconcileFromDetBtn = document.getElementById("btn-col-pdet-open-reconcile");
    if (openReconcileFromDetBtn) {
      openReconcileFromDetBtn.addEventListener("click", () => {
        if (!state.activePromiseDetail) return;
        _closeModal("modal-collection-promise-detail");
        openReconcileModal(state.activePromiseDetail.id);
      });
    }
    const reschedSubmitBtn = document.getElementById("btn-col-resched-submit");
    if (reschedSubmitBtn) reschedSubmitBtn.addEventListener("click", submitReschedulePromise);
    const cancelSubmitBtn = document.getElementById("btn-col-cancel-ptp-submit");
    if (cancelSubmitBtn) cancelSubmitBtn.addEventListener("click", submitCancelPromise);

    // Reconcile Modal bindings
    ["btn-close-col-reconcile-modal", "btn-col-rec-cancel"].forEach((id) => {
      const b = document.getElementById(id);
      if (b) b.addEventListener("click", () => _closeModal("modal-collection-reconcile"));
    });
    const recSubmitBtn = document.getElementById("btn-col-rec-submit");
    if (recSubmitBtn) recSubmitBtn.addEventListener("click", submitReconcilePromise);

    // Reassign Modal bindings
    ["btn-close-col-reassign-modal", "btn-col-reas-cancel"].forEach((id) => {
      const b = document.getElementById(id);
      if (b) b.addEventListener("click", () => _closeModal("modal-collection-reassign"));
    });
    const reasSubmitBtn = document.getElementById("btn-col-reas-submit");
    if (reasSubmitBtn) reasSubmitBtn.addEventListener("click", submitReassignCase);
  }

  function _renderFilterPills() {
    document.querySelectorAll("[data-col-filter]").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-col-filter") === state.filterType);
    });
  }

  function switchTab(tabName) {
    state.activeTab = tabName || "worklist";
    document.querySelectorAll("[data-col-tab]").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-col-tab") === state.activeTab);
    });
    const panels = {
      worklist: "col-panel-worklist",
      followups: "col-panel-followups",
      promises: "col-panel-promises",
      customer: "col-panel-customer"
    };
    Object.keys(panels).forEach((k) => {
      const el = document.getElementById(panels[k]);
      if (el) el.style.display = k === state.activeTab ? "flex" : "none";
    });
    refreshActiveView();
  }

  function initCollectionsWorkspace(customerIdOpt) {
    bindEventsOnce();
    _syncRoleUI();
    _renderFilterPills();
    loadSummaryKPIs();
    loadCustomerPickerCatalog();

    const targetCust = customerIdOpt || state.pendingCustomerOpenId;
    state.pendingCustomerOpenId = null;
    if (targetCust) {
      openCustomerView(targetCust, "");
    } else {
      switchTab(state.activeTab || "worklist");
    }
  }

  function openCustomerCollectionsView(customerId, customerName) {
    if (!customerId) return;
    state.pendingCustomerOpenId = customerId;
    state.selectedCustomerName = customerName || "";
    if (typeof window.showScreen === "function") {
      window.showScreen("view-collections");
    }
    if (state.pendingCustomerOpenId) {
      const cid = state.pendingCustomerOpenId;
      state.pendingCustomerOpenId = null;
      bindEventsOnce();
      _syncRoleUI();
      loadSummaryKPIs();
      loadCustomerPickerCatalog();
      openCustomerView(cid, customerName || "");
    }
  }

  function refreshActiveView() {
    _syncRoleUI();
    loadSummaryKPIs();
    if (state.activeTab === "worklist") {
      loadWorklist();
    } else if (state.activeTab === "followups") {
      loadFollowupsTab();
    } else if (state.activeTab === "promises") {
      loadBrokenPromisesTab();
    } else if (state.activeTab === "customer") {
      if (state.selectedCustomerId) {
        loadCustomerCollectionsData(state.selectedCustomerId);
      }
    }
  }

  // =========================================================================
  // 1. KPI SUMMARY & WORKLIST (SLOTS 72, 71)
  // =========================================================================
  function loadSummaryKPIs() {
    _callBridge("traditional_getCollectionsSummary", [state.asOfDate || "", ""], (d) => {
      state.summary = d;
      const setTxt = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.textContent = v;
      };
      setTxt("col-kpi-overdue-amt", _fmtMoney(d.total_overdue_amount));
      setTxt("col-kpi-overdue-custs", `${d.total_overdue_customers_count || 0} overdue customers`);
      setTxt("col-kpi-fu-due", String(d.followups_due_today_count || 0));
      setTxt("col-kpi-fu-overdue", `${d.overdue_followups_count || 0} overdue follow-ups`);
      setTxt("col-kpi-pending-ptp", _fmtMoney(d.pending_promises_amount));
      setTxt("col-kpi-pending-cnt", `${d.pending_promises_count || 0} active commitments`);
      setTxt("col-kpi-broken-ptp", _fmtMoney(d.broken_promises_amount));
      setTxt("col-kpi-broken-cnt", `${d.broken_promises_count || 0} broken commitments`);
      setTxt("col-kpi-kept-ptp", _fmtMoney(d.kept_promises_amount));
      setTxt("col-kpi-kept-rate", `${d.kept_promises_count || 0} kept (${d.ptp_success_rate_percent || 0}% rate)`);
    }, (errMsg) => {
      _setBanner("col-workspace-error-banner", `Failed to load KPI summary: ${errMsg}`, "error");
    });
  }

  function loadWorklist() {
    const tbody = document.getElementById("col-worklist-tbody");
    const emptyEl = document.getElementById("col-worklist-empty");
    if (!tbody) return;

    state.loadingWorklist = true;
    _setBanner("col-workspace-error-banner", "");
    tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;padding:24px;color:#64748b;">Loading collections worklist...</td></tr>';
    if (emptyEl) emptyEl.style.display = "none";

    const u = _getCurrentUser();
    const assignedFilter = state.filterType === "MY_ASSIGNMENTS" && u ? u.id : "";

    _callBridge(
      "traditional_getCollectionsWorklist",
      [state.filterType, state.asOfDate || "", "", assignedFilter, state.limit, state.offset],
      (d) => {
        state.loadingWorklist = false;
        state.totalRecords = d.total_records || 0;
        state.worklistRows = Array.isArray(d.rows) ? d.rows : [];
        renderWorklistTable();
      },
      (errMsg) => {
        state.loadingWorklist = false;
        state.worklistRows = [];
        tbody.innerHTML = "";
        _setBanner("col-workspace-error-banner", `Failed to load collections worklist: ${errMsg}`, "error");
      }
    );
  }

  function renderWorklistTable() {
    const tbody = document.getElementById("col-worklist-tbody");
    const emptyEl = document.getElementById("col-worklist-empty");
    const pageInfoEl = document.getElementById("col-pagination-info");
    const prevBtn = document.getElementById("btn-col-prev-page");
    const nextBtn = document.getElementById("btn-col-next-page");
    if (!tbody) return;

    const q = state.search;
    let rows = state.worklistRows;
    if (q) {
      rows = rows.filter((r) => {
        const invMatch = (r.invoices || []).some((inv) => String(inv.invoice_number || "").toLowerCase().includes(q));
        return (
          String(r.customer_name || "").toLowerCase().includes(q) ||
          String(r.customer_code || "").toLowerCase().includes(q) ||
          String(r.assigned_username || "").toLowerCase().includes(q) ||
          invMatch
        );
      });
    }

    tbody.innerHTML = "";
    if (rows.length === 0) {
      if (emptyEl) {
        emptyEl.style.display = "block";
        emptyEl.textContent = q
          ? `No collections entries matching "${state.search}".`
          : `No customers found in "${state.filterType}" queue.`;
      }
    } else if (emptyEl) {
      emptyEl.style.display = "none";
    }

    const canWrite = _canMutate();
    rows.forEach((r, idx) => {
      const tr = document.createElement("tr");
      const invRefs = (r.invoices || []).slice(0, 2).map((i) => i.invoice_number || i.voucher_number).filter(Boolean).join(", ");
      const extraInv = (r.overdue_invoice_count || 0) > 2 ? ` +${r.overdue_invoice_count - 2} more` : "";
      const ptpCell = r.active_promise
        ? `${_badgeHtml(r.active_promise.status)} <div style="font-size:11px;font-weight:700;margin-top:2px;">${_fmtMoney(r.active_promise.promised_amount)} (${_esc(r.active_promise.promise_date)})</div>`
        : (r.has_broken_promise ? _badgeHtml("BROKEN") : '<span style="color:#94a3b8;font-size:11px;">None</span>');
      const fuDateTxt = r.next_followup_date ? `<div style="font-size:11px;color:#334155;margin-top:2px;">${_esc(r.next_followup_date)}</div>` : "";
      const lastActTxt = r.last_activity_date
        ? `<div style="font-size:11px;font-weight:600;">${_esc(r.last_activity_type || "")} (${_esc(r.last_activity_outcome || "")})</div><div style="font-size:11px;color:#64748b;">${_esc(r.last_activity_date)}</div>`
        : '<span style="color:#94a3b8;font-size:11px;">No activity yet</span>';

      tr.innerHTML = `
        <td style="text-align:center;color:#64748b;">${state.offset + idx + 1}</td>
        <td>
          <div style="font-weight:700;color:#1e3a8a;">${_esc(r.customer_name || "Customer")}</div>
          <div style="font-size:11px;color:#64748b;">${_esc(r.customer_code || "")} ${r.risk_status ? _badgeHtml(r.risk_status) : ""}</div>
        </td>
        <td>
          <div style="font-weight:700;">${r.overdue_invoice_count || 0} inv</div>
          <div style="font-size:11px;color:#475569;">${_esc(invRefs + extraInv || "-")}</div>
        </td>
        <td style="text-align:right;">
          <div style="font-weight:800;color:${parseFloat(r.total_overdue || 0) > 0 ? "#b91c1c" : "#15803d"};">${_fmtMoney(r.total_overdue)}</div>
          <div style="font-size:11px;color:#64748b;">Max ${r.max_days_overdue || 0}d overdue</div>
        </td>
        <td style="text-align:center;">${_badgeHtml(r.followup_status)}${fuDateTxt}</td>
        <td>${lastActTxt}</td>
        <td>${ptpCell}</td>
        <td style="font-size:12px;">${_esc(r.assigned_username || "Unassigned")}</td>
        <td style="text-align:center;white-space:nowrap;">
          <button type="button" class="btn-classic btn-sm col-btn-manage" data-cid="${_esc(r.customer_id)}" data-cname="${_esc(r.customer_name || "")}">Manage</button>
          ${canWrite ? `<button type="button" class="btn-classic btn-sm col-btn-quick-log" data-cid="${_esc(r.customer_id)}" title="Log Activity">+Log</button>
          <button type="button" class="btn-classic btn-sm col-btn-quick-ptp" data-cid="${_esc(r.customer_id)}" title="Create Promise">+PTP</button>` : ""}
        </td>
      `;
      tbody.appendChild(tr);
    });

    tbody.querySelectorAll(".col-btn-manage").forEach((b) => {
      b.addEventListener("click", () => openCustomerView(b.dataset.cid, b.dataset.cname));
    });
    tbody.querySelectorAll(".col-btn-quick-log").forEach((b) => {
      b.addEventListener("click", () => openActivityModal(b.dataset.cid, ""));
    });
    tbody.querySelectorAll(".col-btn-quick-ptp").forEach((b) => {
      b.addEventListener("click", () => openCreatePromiseModal(b.dataset.cid, ""));
    });

    const startRec = state.totalRecords === 0 ? 0 : state.offset + 1;
    const endRec = Math.min(state.offset + state.worklistRows.length, state.totalRecords);
    if (pageInfoEl) {
      pageInfoEl.textContent = `Showing ${startRec}–${endRec} of ${state.totalRecords} records`;
    }
    if (prevBtn) prevBtn.disabled = state.offset <= 0;
    if (nextBtn) nextBtn.disabled = (state.offset + state.worklistRows.length) >= state.totalRecords;
  }

  // =========================================================================
  // 2. CUSTOMER COLLECTIONS VIEW (SLOT 74, 75, 78 + AR/CREDIT SLOTS)
  // =========================================================================
  function loadCustomerPickerCatalog() {
    const picker = document.getElementById("col-customer-picker");
    if (!picker) return;
    _callBridge("traditional_listCustomers", ["", true], (customers) => {
      state.customerCatalog = Array.isArray(customers) ? customers : [];
      const cur = state.selectedCustomerId;
      picker.innerHTML = '<option value="">-- Select Customer to Inspect --</option>' +
        state.customerCatalog.map((c) => `<option value="${_esc(c.id)}">${_esc(c.name)} (${_esc(c.code || "")})</option>`).join("");
      if (cur) picker.value = cur;
    }, () => {});
  }

  function openCustomerView(customerId, customerName) {
    state.selectedCustomerId = customerId;
    if (customerName) state.selectedCustomerName = customerName;
    state.selectedInvoiceFilterId = "";
    state.activeTab = "customer";
    document.querySelectorAll("[data-col-tab]").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-col-tab") === "customer");
    });
    ["worklist", "followups", "promises", "customer"].forEach((k) => {
      const el = document.getElementById(`col-panel-${k}`);
      if (el) el.style.display = k === "customer" ? "flex" : "none";
    });
    const picker = document.getElementById("col-customer-picker");
    if (picker && customerId) picker.value = customerId;

    loadCustomerCollectionsData(customerId);
  }

  function loadCustomerCollectionsData(customerId) {
    if (!customerId) return;
    state.loadingCustomer = true;
    _setBanner("col-customer-error-banner", "");

    const placeholder = document.getElementById("col-customer-placeholder");
    const content = document.getElementById("col-customer-content");
    if (placeholder) placeholder.style.display = "none";
    if (content) content.style.display = "flex";

    const titleEl = document.getElementById("col-cust-title");
    if (titleEl) titleEl.textContent = state.selectedCustomerName || "Loading Customer...";

    // 1. Authoritative Customer Outstanding
    _callBridge("traditional_getCustomerOutstanding", [customerId, state.asOfDate || ""], (out) => {
      state.customerData.outstanding = out;
      const netEl = document.getElementById("col-cust-net-ar");
      const unpEl = document.getElementById("col-cust-unpaid-inv");
      const advEl = document.getElementById("col-cust-advances");
      if (netEl) netEl.textContent = _fmtMoney(out.net_ledger_outstanding);
      if (unpEl) unpEl.textContent = _fmtMoney(out.total_unpaid_invoices_amount);
      if (advEl) advEl.textContent = _fmtMoney(out.total_unallocated_advances);
      if (out.customer_name) {
        state.selectedCustomerName = out.customer_name;
        if (titleEl) titleEl.textContent = `${out.customer_name}${out.customer_code ? ` (${out.customer_code})` : ""}`;
      }
    }, (err) => _setBanner("col-customer-error-banner", err, "error"));

    // 2. Authoritative Customer Credit Exposure
    _callBridge("traditional_getCustomerCreditExposure", [customerId, state.asOfDate || ""], (exp) => {
      state.customerData.creditExposure = exp;
      const limEl = document.getElementById("col-cust-credit-limit");
      const avEl = document.getElementById("col-cust-avail-credit");
      const riskEl = document.getElementById("col-cust-risk-badge");
      if (limEl) limEl.textContent = exp.credit_limit ? _fmtMoney(exp.credit_limit) : "Not Set";
      if (avEl) avEl.textContent = exp.available_credit !== null && exp.available_credit !== undefined ? _fmtMoney(exp.available_credit) : "Unlimited";
      if (riskEl) riskEl.innerHTML = _badgeHtml(exp.is_credit_hold ? "BLOCKED" : (exp.risk_status || "NORMAL"));
    }, () => {});

    // 3. Authoritative Customer Invoices with Ageing
    const invTbody = document.getElementById("col-cust-invoices-tbody");
    if (invTbody) invTbody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:12px;color:#64748b;">Loading invoices...</td></tr>';
    _callBridge("traditional_getInvoiceWiseAgeing", [state.asOfDate || "", "", customerId, 0, false], (ageRes) => {
      const invs = Array.isArray(ageRes && ageRes.invoices) ? ageRes.invoices : [];
      state.customerData.invoices = invs;
      renderCustomerInvoicesTable();
    }, (err) => {
      if (invTbody) invTbody.innerHTML = `<tr><td colspan="8" style="color:#b91c1c;padding:10px;">${_esc(err)}</td></tr>`;
    });

    // 4. Customer Promises (Slot 78)
    loadCustomerPromisesOnly();

    // 5. Customer Activities (Slot 74)
    loadCustomerActivitiesOnly();
  }

  function renderCustomerInvoicesTable() {
    const tbody = document.getElementById("col-cust-invoices-tbody");
    if (!tbody) return;
    const invs = state.customerData.invoices || [];
    if (invs.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:14px;color:#64748b;">No outstanding invoices for this customer.</td></tr>';
      return;
    }
    const canWrite = _canMutate();
    tbody.innerHTML = "";
    invs.forEach((inv) => {
      const invId = inv.invoice_id || inv.id || "";
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td style="font-weight:700;color:#1e3a8a;">${_esc(inv.invoice_number || inv.voucher_number || "")}</td>
        <td>${_esc(inv.vch_date || "")}</td>
        <td>${_esc(inv.due_date || "-")}</td>
        <td style="text-align:right;">${_fmtMoney(inv.total_amount)}</td>
        <td style="text-align:right;font-weight:800;color:#b91c1c;">${_fmtMoney(inv.outstanding_amount)}</td>
        <td style="text-align:center;font-weight:700;color:${(inv.days_overdue || 0) > 0 ? "#b91c1c" : "#15803d"};">${inv.days_overdue > 0 ? inv.days_overdue : 0}d</td>
        <td style="text-align:center;">${_badgeHtml(inv.bucket === "CURRENT" ? "KEPT" : "OVERDUE", inv.bucket || "OPEN")}</td>
        <td style="text-align:center;white-space:nowrap;">
          <button type="button" class="btn-classic btn-sm col-inv-filter-act" data-invid="${_esc(invId)}">Activities</button>
          ${canWrite ? `<button type="button" class="btn-classic btn-sm col-inv-log" data-invid="${_esc(invId)}">+Log</button>
          <button type="button" class="btn-classic btn-sm col-inv-ptp" data-invid="${_esc(invId)}">+PTP</button>` : ""}
        </td>
      `;
      tbody.appendChild(tr);
    });
    tbody.querySelectorAll(".col-inv-filter-act").forEach((b) => {
      b.addEventListener("click", () => {
        state.selectedInvoiceFilterId = b.dataset.invid;
        loadCustomerActivitiesOnly();
      });
    });
    tbody.querySelectorAll(".col-inv-log").forEach((b) => {
      b.addEventListener("click", () => openActivityModal(state.selectedCustomerId, b.dataset.invid));
    });
    tbody.querySelectorAll(".col-inv-ptp").forEach((b) => {
      b.addEventListener("click", () => openCreatePromiseModal(state.selectedCustomerId, b.dataset.invid));
    });
  }

  function loadCustomerPromisesOnly() {
    const tbody = document.getElementById("col-cust-promises-tbody");
    if (!tbody || !state.selectedCustomerId) return;
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:12px;color:#64748b;">Loading promises...</td></tr>';

    _callBridge("traditional_getCustomerPromises", [state.selectedCustomerId, "", 100, 0], (promises) => {
      state.customerData.promises = Array.isArray(promises) ? promises : [];
      renderCustomerPromisesTable();
    }, (err) => {
      tbody.innerHTML = `<tr><td colspan="7" style="color:#b91c1c;padding:10px;">${_esc(err)}</td></tr>`;
    });
  }

  function renderCustomerPromisesTable() {
    const tbody = document.getElementById("col-cust-promises-tbody");
    if (!tbody) return;
    const promises = state.customerData.promises || [];
    if (promises.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:14px;color:#64748b;">No promises to pay recorded for this customer.</td></tr>';
      return;
    }
    const canWrite = _canMutate();
    tbody.innerHTML = "";
    promises.forEach((p) => {
      const isActionable = (p.status === "PENDING" || p.status === "BROKEN");
      const invRef = p.invoice_voucher_number
        ? _esc(p.invoice_voucher_number)
        : ((p.promise_invoices && p.promise_invoices.length > 0) ? `${p.promise_invoices.length} invoices` : "Account-level");
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${_esc(p.promise_date)}</td>
        <td style="text-align:right;font-weight:800;">${_fmtMoney(p.promised_amount)}</td>
        <td style="text-align:center;">${_badgeHtml(p.status)}</td>
        <td>${invRef}${p.reschedule_count > 0 ? ` <span style="font-size:10px;color:#6b21a8;">(Resched #${p.reschedule_count})</span>` : ""}</td>
        <td>${_esc(p.assigned_username || "Unassigned")}</td>
        <td style="max-width:200px;font-size:11px;color:#475569;">${_esc(p.notes || p.cancelled_reason || p.rescheduled_reason || "-")}</td>
        <td style="text-align:center;white-space:nowrap;">
          <button type="button" class="btn-classic btn-sm col-ptp-det" data-pid="${_esc(p.id)}">Details</button>
          ${(canWrite && isActionable) ? `<button type="button" class="btn-classic btn-sm col-ptp-resched" data-pid="${_esc(p.id)}">Resched</button>
          <button type="button" class="btn-classic btn-sm col-ptp-recon" data-pid="${_esc(p.id)}">Reconcile</button>
          <button type="button" class="btn-classic btn-sm col-ptp-cancel" data-pid="${_esc(p.id)}" style="color:#b91c1c;">Cancel</button>` : ""}
        </td>
      `;
      tbody.appendChild(tr);
    });
    tbody.querySelectorAll(".col-ptp-det").forEach((b) => b.addEventListener("click", () => openPromiseDetailModal(b.dataset.pid, null)));
    tbody.querySelectorAll(".col-ptp-resched").forEach((b) => b.addEventListener("click", () => openPromiseDetailModal(b.dataset.pid, "reschedule")));
    tbody.querySelectorAll(".col-ptp-cancel").forEach((b) => b.addEventListener("click", () => openPromiseDetailModal(b.dataset.pid, "cancel")));
    tbody.querySelectorAll(".col-ptp-recon").forEach((b) => b.addEventListener("click", () => openReconcileModal(b.dataset.pid)));
  }

  function loadCustomerActivitiesOnly() {
    const tbody = document.getElementById("col-cust-activities-tbody");
    const clearBtn = document.getElementById("btn-col-cust-clear-inv-filter");
    if (!tbody || !state.selectedCustomerId) return;
    if (clearBtn) clearBtn.style.display = state.selectedInvoiceFilterId ? "inline-flex" : "none";
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:12px;color:#64748b;">Loading activity history...</td></tr>';

    const slot = state.selectedInvoiceFilterId ? "traditional_getInvoiceActivities" : "traditional_getCustomerActivities";
    const argId = state.selectedInvoiceFilterId || state.selectedCustomerId;
    _callBridge(slot, [argId, 100, 0], (acts) => {
      state.customerData.activities = Array.isArray(acts) ? acts : [];
      renderCustomerActivitiesTable();
    }, (err) => {
      tbody.innerHTML = `<tr><td colspan="7" style="color:#b91c1c;padding:10px;">${_esc(err)}</td></tr>`;
    });
  }

  function renderCustomerActivitiesTable() {
    const tbody = document.getElementById("col-cust-activities-tbody");
    if (!tbody) return;
    const acts = state.customerData.activities || [];
    if (acts.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:14px;color:#64748b;">No collection activities recorded yet.</td></tr>';
      return;
    }
    tbody.innerHTML = "";
    acts.forEach((a) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${_esc(a.activity_date)}</td>
        <td><strong>${_esc(a.activity_type)}</strong><div style="font-size:10px;color:#64748b;">${_esc(a.contact_method)}</div></td>
        <td>${_badgeHtml(a.outcome === "PROMISE_TO_PAY" ? "PENDING" : (a.outcome === "RESOLVED" ? "KEPT" : "UPCOMING"), a.outcome)}</td>
        <td>${_esc(a.invoice_reference || "-")}</td>
        <td>${_esc(a.next_followup_date || "-")}</td>
        <td style="font-size:11px;color:#334155;">${_esc(a.notes || "-")}</td>
        <td style="font-size:11px;">${_esc(a.recorded_by_username || "Staff")}</td>
      `;
      tbody.appendChild(tr);
    });
  }

  // =========================================================================
  // 3. FOLLOW-UPS TAB (SLOTS 85, 86) & BROKEN PROMISES TAB (SLOTS 81, 82, 84)
  // =========================================================================
  function loadFollowupsTab() {
    const tbody = document.getElementById("col-followups-tbody");
    const emptyEl = document.getElementById("col-followups-empty");
    if (!tbody) return;

    document.querySelectorAll("[data-col-fu-mode]").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-col-fu-mode") === state.followupSubMode);
    });

    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:18px;color:#64748b;">Loading scheduled follow-ups...</td></tr>';
    if (emptyEl) emptyEl.style.display = "none";

    const u = _getCurrentUser();
    const assignedUid = (state.followupMineOnly && u) ? u.id : "";
    const slot = state.followupSubMode === "OVERDUE" ? "traditional_getOverdueFollowups" : "traditional_getFollowupsDue";

    _callBridge(slot, [state.asOfDate || "", "", assignedUid], (rows) => {
      state.followupRows = Array.isArray(rows) ? rows : [];
      tbody.innerHTML = "";
      if (state.followupRows.length === 0) {
        if (emptyEl) {
          emptyEl.style.display = "block";
          emptyEl.textContent = state.followupSubMode === "OVERDUE"
            ? "No overdue follow-ups found as of selected date."
            : "No follow-ups due for the selected date.";
        }
        return;
      }
      const canWrite = _canMutate();
      state.followupRows.forEach((f) => {
        const statusKey = state.followupSubMode === "OVERDUE" ? "OVERDUE" : "DUE_TODAY";
        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td>${_badgeHtml(statusKey)} <strong style="margin-left:4px;">${_esc(f.next_followup_date)}</strong></td>
          <td style="font-weight:700;color:#1e3a8a;">${_esc(f.customer_name || f.customer_account_id)}</td>
          <td>${_esc(f.invoice_reference || "-")}</td>
          <td>${_esc(f.activity_type)} / ${_esc(f.outcome)}</td>
          <td style="font-size:11px;color:#334155;">${_esc(f.notes || "-")}</td>
          <td>${_esc(f.assigned_username || "Unassigned")}</td>
          <td style="text-align:center;white-space:nowrap;">
            <button type="button" class="btn-classic btn-sm col-fu-open-cust" data-cid="${_esc(f.customer_account_id)}" data-cname="${_esc(f.customer_name || "")}">Open Customer</button>
            ${canWrite ? `<button type="button" class="btn-classic btn-sm col-fu-log" data-cid="${_esc(f.customer_account_id)}">+Log</button>` : ""}
          </td>
        `;
        tbody.appendChild(tr);
      });
      tbody.querySelectorAll(".col-fu-open-cust").forEach((b) => b.addEventListener("click", () => openCustomerView(b.dataset.cid, b.dataset.cname)));
      tbody.querySelectorAll(".col-fu-log").forEach((b) => b.addEventListener("click", () => openActivityModal(b.dataset.cid, "")));
    }, (err) => {
      tbody.innerHTML = `<tr><td colspan="7" style="color:#b91c1c;padding:12px;">${_esc(err)}</td></tr>`;
    });
  }

  function loadBrokenPromisesTab() {
    const tbody = document.getElementById("col-broken-preview-tbody");
    const emptyEl = document.getElementById("col-broken-empty");
    if (!tbody) return;

    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:18px;color:#64748b;">Inspecting expired commitments (read-only)...</td></tr>';
    if (emptyEl) emptyEl.style.display = "none";

    _callBridge("traditional_detectBrokenPromises", [state.asOfDate || "", ""], (rows) => {
      state.brokenPreviewRows = Array.isArray(rows) ? rows : [];
      tbody.innerHTML = "";
      if (state.brokenPreviewRows.length === 0) {
        if (emptyEl) {
          emptyEl.style.display = "block";
          emptyEl.textContent = "Zero unflagged expired PENDING promises detected as of selected date.";
        }
        return;
      }
      const canWrite = _canMutate();
      state.brokenPreviewRows.forEach((p) => {
        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td style="font-weight:700;color:#1e3a8a;">${_esc(p.customer_name || p.customer_account_id)}</td>
          <td>${_esc(p.invoice_voucher_number || "Account-level")}</td>
          <td>${_esc(p.promise_date)}</td>
          <td style="text-align:center;">${_badgeHtml("BROKEN", `${p.days_overdue || 0}d overdue`)}</td>
          <td style="text-align:right;font-weight:800;color:#b91c1c;">${_fmtMoney(p.promised_amount)}</td>
          <td>${_esc(p.assigned_username || "Unassigned")}</td>
          <td style="text-align:center;white-space:nowrap;">
            <button type="button" class="btn-classic btn-sm col-brk-det" data-pid="${_esc(p.id)}">Details</button>
            ${canWrite ? `<button type="button" class="btn-classic btn-sm col-brk-rec" data-pid="${_esc(p.id)}">Reconcile</button>` : ""}
          </td>
        `;
        tbody.appendChild(tr);
      });
      tbody.querySelectorAll(".col-brk-det").forEach((b) => b.addEventListener("click", () => openPromiseDetailModal(b.dataset.pid, null)));
      tbody.querySelectorAll(".col-brk-rec").forEach((b) => b.addEventListener("click", () => openReconcileModal(b.dataset.pid)));
    }, (err) => {
      tbody.innerHTML = `<tr><td colspan="7" style="color:#b91c1c;padding:12px;">${_esc(err)}</td></tr>`;
    });
  }

  function handleEvaluateBrokenPromises() {
    if (!_canMutate() || state.submitting.evaluateBroken) return;
    if (typeof window.confirm === "function") {
      const ok = window.confirm("Evaluate expired PENDING commitments against posted receipts and mark defaulted promises as BROKEN?");
      if (!ok) return;
    }
    const btn = document.getElementById("btn-col-evaluate-broken");
    state.submitting.evaluateBroken = true;
    if (btn) { btn.disabled = true; btn.textContent = "Evaluating..."; }

    _callBridge("traditional_evaluateAndMarkBrokenPromises", [state.asOfDate || "", ""], (res) => {
      state.submitting.evaluateBroken = false;
      if (btn) { btn.disabled = false; btn.textContent = "Evaluate & Mark Broken Promises"; }
      const cnt = res.broken_promises_marked_count || 0;
      _notify(`Broken promise evaluation complete: ${cnt} commitment(s) marked BROKEN.`, "success");
      _setBanner("col-promises-status-banner", `Evaluation completed as of ${res.as_of_date}: ${cnt} promise(s) transitioned to BROKEN.`, "success");
      refreshActiveView();
    }, (err) => {
      state.submitting.evaluateBroken = false;
      if (btn) { btn.disabled = false; btn.textContent = "Evaluate & Mark Broken Promises"; }
      _setBanner("col-promises-status-banner", err, "error");
      _notify(err, "error");
    });
  }

  function handleSyncReceipts(customerIdOpt) {
    if (!_canMutate() || state.submitting.syncReceipts) return;
    state.submitting.syncReceipts = true;
    const btn = document.getElementById(customerIdOpt ? "btn-col-cust-sync" : "btn-col-sync-receipts");
    const origText = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = "Syncing..."; }

    _callBridge("traditional_syncPromisesOnReceiptLifecycle", [customerIdOpt || "", state.asOfDate || ""], (res) => {
      state.submitting.syncReceipts = false;
      if (btn) { btn.disabled = false; btn.textContent = origText; }
      const ful = res.fulfilled_promises_count || 0;
      const inv = res.invalidated_promises_count || 0;
      const msg = `Receipt sync complete: ${ful} fulfilled (KEPT), ${inv} invalidated due to reversal.`;
      _notify(msg, "success");
      _setBanner(customerIdOpt ? "col-customer-error-banner" : "col-promises-status-banner", msg, "success");
      refreshActiveView();
    }, (err) => {
      state.submitting.syncReceipts = false;
      if (btn) { btn.disabled = false; btn.textContent = origText; }
      _setBanner(customerIdOpt ? "col-customer-error-banner" : "col-promises-status-banner", err, "error");
      _notify(err, "error");
    });
  }

  // =========================================================================
  // 4. RECORD ACTIVITY MODAL (SLOT 73)
  // =========================================================================
  function openActivityModal(customerId, invoiceIdOpt) {
    if (!_canMutate()) {
      _notify("Access Denied: Only Managers or Administrators can record collection activities.", "warning");
      return;
    }
    _setBanner("col-act-error-banner", "");
    document.getElementById("col-act-customer-id").value = customerId;
    document.getElementById("col-act-date").value = state.asOfDate || _todayIso();
    document.getElementById("col-act-followup-date").value = "";
    document.getElementById("col-act-contact-person").value = "";
    document.getElementById("col-act-contact-phone").value = "";
    document.getElementById("col-act-notes").value = "";
    document.getElementById("col-act-type").value = "CALL";
    document.getElementById("col-act-method").value = "PHONE";
    document.getElementById("col-act-outcome").value = "CALL_BACK";
    document.getElementById("col-act-ptp-amount").value = "";
    document.getElementById("col-act-ptp-date").value = "";
    const ptpBox = document.getElementById("col-act-atomic-ptp-box");
    if (ptpBox) ptpBox.style.display = "none";

    const invSel = document.getElementById("col-act-invoice-select");
    if (invSel) {
      invSel.innerHTML = '<option value="">-- Account-Level (All Invoices) --</option>';
      const populateInvs = (invs) => {
        (invs || []).forEach((inv) => {
          const iid = inv.invoice_id || inv.id;
          const opt = document.createElement("option");
          opt.value = iid;
          opt.textContent = `${inv.invoice_number || inv.voucher_number} (Out: ${_fmtMoney(inv.outstanding_amount)})`;
          invSel.appendChild(opt);
        });
        if (invoiceIdOpt) invSel.value = invoiceIdOpt;
      };
      if (state.selectedCustomerId === customerId && state.customerData.invoices.length > 0) {
        populateInvs(state.customerData.invoices);
      } else {
        _callBridge("traditional_getCustomerInvoices", [customerId, state.asOfDate || ""], populateInvs, () => {});
      }
    }
    _openModal("modal-collection-activity");
  }

  function submitActivityForm() {
    if (state.submitting.activity) return;
    _setBanner("col-act-error-banner", "");

    const customerId = document.getElementById("col-act-customer-id").value;
    const actDate = document.getElementById("col-act-date").value;
    const fuDate = document.getElementById("col-act-followup-date").value;
    const outcome = document.getElementById("col-act-outcome").value;
    const invId = document.getElementById("col-act-invoice-select").value || null;

    if (!customerId) {
      _setBanner("col-act-error-banner", "Customer selection is required.", "error");
      return;
    }
    if (fuDate && actDate && fuDate < actDate) {
      _setBanner("col-act-error-banner", "Next follow-up date cannot precede activity date.", "error");
      return;
    }

    const payload = {
      customer_id: customerId,
      invoice_id: invId,
      activity_type: document.getElementById("col-act-type").value,
      contact_method: document.getElementById("col-act-method").value,
      outcome: outcome,
      activity_date: actDate || _todayIso(),
      next_followup_date: fuDate || null,
      contact_person: document.getElementById("col-act-contact-person").value.trim() || null,
      contact_phone: document.getElementById("col-act-contact-phone").value.trim() || null,
      notes: document.getElementById("col-act-notes").value.trim() || null
    };

    if (outcome === "PROMISE_TO_PAY") {
      const pAmt = document.getElementById("col-act-ptp-amount").value.trim();
      const pDate = document.getElementById("col-act-ptp-date").value.trim();
      if ((pAmt && !pDate) || (!pAmt && pDate)) {
        _setBanner("col-act-error-banner", "Provide both Promise Amount and Expected Payment Date, or leave both blank.", "error");
        return;
      }
      if (pAmt && pDate) {
        if (parseFloat(pAmt) <= 0 || isNaN(parseFloat(pAmt))) {
          _setBanner("col-act-error-banner", "Promise amount must be greater than zero.", "error");
          return;
        }
        payload.promise_payload = {
          promised_amount: pAmt,
          promise_date: pDate,
          invoice_id: invId
        };
      }
    }

    state.submitting.activity = true;
    const btn = document.getElementById("btn-col-act-submit");
    if (btn) { btn.disabled = true; btn.textContent = "Saving Activity..."; }

    _callBridge("traditional_recordCollectionActivity", [JSON.stringify(payload)], () => {
      state.submitting.activity = false;
      if (btn) { btn.disabled = false; btn.textContent = "Save Activity"; }
      _closeModal("modal-collection-activity");
      _notify("Collection activity recorded successfully.", "success");
      refreshActiveView();
    }, (err) => {
      state.submitting.activity = false;
      if (btn) { btn.disabled = false; btn.textContent = "Save Activity"; }
      _setBanner("col-act-error-banner", err, "error");
    });
  }

  // =========================================================================
  // 5. CREATE PROMISE TO PAY MODAL (SLOT 76)
  // =========================================================================
  function togglePromiseAllocationMode() {
    const mode = document.querySelector('input[name="col-ptp-mode"]:checked')?.value || "single";
    const singleBox = document.getElementById("col-ptp-single-box");
    const multiBox = document.getElementById("col-ptp-multi-box");
    if (singleBox) singleBox.style.display = mode === "single" ? "block" : "none";
    if (multiBox) multiBox.style.display = mode === "multi" ? "block" : "none";
  }

  function openCreatePromiseModal(customerId, invoiceIdOpt) {
    if (!_canMutate()) {
      _notify("Access Denied: Only Managers or Administrators can create promises.", "warning");
      return;
    }
    _setBanner("col-ptp-error-banner", "");
    document.getElementById("col-ptp-customer-id").value = customerId;
    document.getElementById("col-ptp-amount").value = "";
    document.getElementById("col-ptp-date").value = state.asOfDate || _todayIso();
    document.getElementById("col-ptp-notes").value = "";

    const singleRadio = document.querySelector('input[name="col-ptp-mode"][value="single"]');
    if (singleRadio) singleRadio.checked = true;
    togglePromiseAllocationMode();

    const invSel = document.getElementById("col-ptp-invoice-select");
    const multiTbody = document.getElementById("col-ptp-multi-tbody");
    if (invSel) invSel.innerHTML = '<option value="">-- Account-Level Promise --</option>';
    if (multiTbody) multiTbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#64748b;">Loading invoices...</td></tr>';

    const renderInvs = (invs) => {
      const list = invs || [];
      if (invSel) {
        list.forEach((inv) => {
          const iid = inv.invoice_id || inv.id;
          const outAmt = inv.outstanding_amount || "0.00";
          const opt = document.createElement("option");
          opt.value = iid;
          opt.setAttribute("data-outstanding", outAmt);
          opt.textContent = `${inv.invoice_number || inv.voucher_number} — Out: ${_fmtMoney(outAmt)}`;
          invSel.appendChild(opt);
        });
        if (invoiceIdOpt) {
          invSel.value = invoiceIdOpt;
          const selOpt = invSel.options[invSel.selectedIndex];
          if (selOpt && selOpt.getAttribute("data-outstanding")) {
            document.getElementById("col-ptp-amount").value = selOpt.getAttribute("data-outstanding");
          }
        }
      }
      if (multiTbody) {
        if (list.length === 0) {
          multiTbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#64748b;">No open invoices for multi-invoice allocation.</td></tr>';
        } else {
          multiTbody.innerHTML = list.map((inv) => {
            const iid = inv.invoice_id || inv.id;
            return `
              <tr>
                <td style="text-align:center;"><input type="checkbox" class="col-ptp-alloc-chk" data-invid="${_esc(iid)}" /></td>
                <td style="font-weight:700;">${_esc(inv.invoice_number || inv.voucher_number)}</td>
                <td style="text-align:right;color:#b91c1c;">${_fmtMoney(inv.outstanding_amount)}</td>
                <td><input type="number" step="0.01" min="0.01" class="input-meta-compact col-ptp-alloc-amt" data-invid="${_esc(iid)}" placeholder="0.00" style="width:110px;text-align:right;" /></td>
              </tr>
            `;
          }).join("");
        }
      }
    };

    if (state.selectedCustomerId === customerId && state.customerData.invoices.length > 0) {
      renderInvs(state.customerData.invoices);
    } else {
      _callBridge("traditional_getCustomerInvoices", [customerId, state.asOfDate || ""], renderInvs, () => {});
    }

    _openModal("modal-collection-promise");
  }

  function submitCreatePromiseForm() {
    if (state.submitting.promise) return;
    _setBanner("col-ptp-error-banner", "");

    const customerId = document.getElementById("col-ptp-customer-id").value;
    const pAmountStr = document.getElementById("col-ptp-amount").value.trim();
    const pDate = document.getElementById("col-ptp-date").value.trim();
    const mode = document.querySelector('input[name="col-ptp-mode"]:checked')?.value || "single";
    const notes = document.getElementById("col-ptp-notes").value.trim();

    const pAmountNum = parseFloat(pAmountStr);
    if (!pAmountStr || isNaN(pAmountNum) || pAmountNum <= 0) {
      _setBanner("col-ptp-error-banner", "Promised amount must be greater than zero.", "error");
      return;
    }
    if (!pDate) {
      _setBanner("col-ptp-error-banner", "Expected promise date is required.", "error");
      return;
    }

    const payload = {
      customer_id: customerId,
      promised_amount: pAmountStr,
      promise_date: pDate,
      notes: notes || null
    };

    if (mode === "single") {
      const invId = document.getElementById("col-ptp-invoice-select").value;
      if (invId) payload.invoice_id = invId;
    } else {
      const allocs = [];
      let sum = 0;
      document.querySelectorAll(".col-ptp-alloc-chk:checked").forEach((chk) => {
        const iid = chk.getAttribute("data-invid");
        const amtInp = document.querySelector(`.col-ptp-alloc-amt[data-invid="${iid}"]`);
        const val = parseFloat(amtInp ? amtInp.value : "0");
        if (!isNaN(val) && val > 0) {
          allocs.push({ invoice_id: iid, allocated_amount: val.toFixed(2) });
          sum += val;
        }
      });
      if (allocs.length === 0) {
        _setBanner("col-ptp-error-banner", "Select at least one invoice with a positive allocated amount.", "error");
        return;
      }
      if (Math.abs(sum - pAmountNum) > 0.01) {
        _setBanner("col-ptp-error-banner", `Allocated sum (${sum.toFixed(2)}) must equal Promised Amount (${pAmountNum.toFixed(2)}).`, "error");
        return;
      }
      payload.invoice_allocations = allocs;
    }

    state.submitting.promise = true;
    const btn = document.getElementById("btn-col-ptp-submit");
    if (btn) { btn.disabled = true; btn.textContent = "Creating Promise..."; }

    _callBridge("traditional_createPromiseToPay", [JSON.stringify(payload)], () => {
      state.submitting.promise = false;
      if (btn) { btn.disabled = false; btn.textContent = "Create Promise"; }
      _closeModal("modal-collection-promise");
      _notify("Promise to Pay created successfully.", "success");
      refreshActiveView();
    }, (err) => {
      state.submitting.promise = false;
      if (btn) { btn.disabled = false; btn.textContent = "Create Promise"; }
      _setBanner("col-ptp-error-banner", err, "error");
    });
  }

  // =========================================================================
  // 6. PROMISE DETAIL, RESCHEDULE & CANCEL MODAL (SLOTS 77, 79, 80)
  // =========================================================================
  function toggleDetailActionPanel(panel) {
    const rBox = document.getElementById("col-pdet-reschedule-panel");
    const cBox = document.getElementById("col-pdet-cancel-panel");
    if (rBox) rBox.style.display = panel === "reschedule" ? "block" : "none";
    if (cBox) cBox.style.display = panel === "cancel" ? "block" : "none";
    _setBanner("col-pdet-error-banner", "");
  }

  function openPromiseDetailModal(promiseId, initialPanelOpt) {
    _setBanner("col-pdet-error-banner", "");
    toggleDetailActionPanel(initialPanelOpt || null);
    _openModal("modal-collection-promise-detail");

    const histTbody = document.getElementById("col-pdet-history-tbody");
    if (histTbody) histTbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#64748b;">Loading promise history...</td></tr>';

    _callBridge("traditional_getPromiseDetails", [promiseId], (p) => {
      state.activePromiseDetail = p;
      const setTxt = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.textContent = v;
      };
      setTxt("col-pdet-customer", p.customer_name || p.customer_account_id);
      setTxt("col-pdet-amount", _fmtMoney(p.promised_amount));
      setTxt("col-pdet-date", p.promise_date);
      setTxt("col-pdet-resched-count", String(p.reschedule_count || 0));
      setTxt("col-pdet-notes", p.notes || "-");

      const stEl = document.getElementById("col-pdet-status");
      if (stEl) stEl.innerHTML = _badgeHtml(p.status);

      // Reschedule chain links
      const chainBox = document.getElementById("col-pdet-chain-links");
      if (chainBox) {
        const parts = [];
        if (p.rescheduled_from_promise_id) {
          parts.push(`<button type="button" class="btn-classic btn-sm col-jump-promise" data-pid="${_esc(p.rescheduled_from_promise_id)}">&larr; Original Commitment</button>`);
        }
        if (p.rescheduled_to_promise_id) {
          parts.push(`<button type="button" class="btn-classic btn-sm col-jump-promise" data-pid="${_esc(p.rescheduled_to_promise_id)}">New Rescheduled Commitment &rarr;</button>`);
        }
        if (p.resolved_receipt_id) {
          parts.push(`<span style="font-size:12px;color:#166534;font-weight:700;">Resolved: ${_fmtMoney(p.resolved_amount)} on ${_esc(p.resolved_date)}</span>`);
        }
        chainBox.innerHTML = parts.join(" ");
        chainBox.querySelectorAll(".col-jump-promise").forEach((b) => {
          b.addEventListener("click", () => openPromiseDetailModal(b.dataset.pid, null));
        });
      }

      // Allocations
      const allocBox = document.getElementById("col-pdet-allocations");
      if (allocBox) {
        if (p.promise_invoices && p.promise_invoices.length > 0) {
          allocBox.innerHTML = p.promise_invoices.map((pi) => `${_esc(pi.voucher_number || pi.invoice_id)}: <strong>${_fmtMoney(pi.allocated_amount)}</strong>`).join(" | ");
        } else if (p.invoice_voucher_number) {
          allocBox.textContent = `Linked Invoice: ${p.invoice_voucher_number}`;
        } else {
          allocBox.textContent = "Account-level commitment";
        }
      }

      // Action buttons visibility (strictly on PENDING or BROKEN + authorized role)
      const actionable = _canMutate() && (p.status === "PENDING" || p.status === "BROKEN");
      ["btn-col-pdet-show-reschedule", "btn-col-pdet-show-cancel", "btn-col-pdet-open-reconcile"].forEach((id) => {
        const btn = document.getElementById(id);
        if (btn) btn.style.display = actionable ? "inline-flex" : "none";
      });
      if (!actionable) toggleDetailActionPanel(null);

      // Clear reschedule/cancel fields
      document.getElementById("col-resched-new-date").value = "";
      document.getElementById("col-resched-reason").value = "";
      document.getElementById("col-cancel-ptp-reason").value = "";
      const cancelChk = document.getElementById("col-cancel-ptp-confirm-chk");
      if (cancelChk) cancelChk.checked = false;

      // History table
      const hist = Array.isArray(p.status_history) ? p.status_history : [];
      if (histTbody) {
        if (hist.length === 0) {
          histTbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#64748b;">No history records.</td></tr>';
        } else {
          histTbody.innerHTML = hist.map((h) => `
            <tr>
              <td><strong>${_esc(h.action)}</strong></td>
              <td>${_esc(h.from_status)} &rarr; <strong>${_esc(h.to_status)}</strong></td>
              <td>${_esc(h.action_username || "System")}</td>
              <td style="font-size:11px;">${_esc(h.notes || "-")}</td>
            </tr>
          `).join("");
        }
      }
    }, (err) => {
      _setBanner("col-pdet-error-banner", err, "error");
    });
  }

  function submitReschedulePromise() {
    if (!state.activePromiseDetail || state.submitting.reschedule) return;
    _setBanner("col-pdet-error-banner", "");

    const orig = state.activePromiseDetail;
    const newDate = document.getElementById("col-resched-new-date").value.trim();
    const reason = document.getElementById("col-resched-reason").value.trim();

    if (!newDate || newDate <= orig.promise_date) {
      _setBanner("col-pdet-error-banner", `New promise date must be after original date (${orig.promise_date}).`, "error");
      return;
    }
    if (!reason) {
      _setBanner("col-pdet-error-banner", "A reason is required to reschedule a commitment.", "error");
      return;
    }

    state.submitting.reschedule = true;
    const btn = document.getElementById("btn-col-resched-submit");
    if (btn) { btn.disabled = true; btn.textContent = "Rescheduling..."; }

    _callBridge("traditional_reschedulePromise", [orig.id, newDate, reason], (res) => {
      state.submitting.reschedule = false;
      if (btn) { btn.disabled = false; btn.textContent = "Confirm Reschedule"; }
      const childId = res && res.rescheduled_promise ? res.rescheduled_promise.id : orig.id;
      _notify("Promise rescheduled cleanly with full commitment history preserved.", "success");
      refreshActiveView();
      openPromiseDetailModal(childId, null);
    }, (err) => {
      state.submitting.reschedule = false;
      if (btn) { btn.disabled = false; btn.textContent = "Confirm Reschedule"; }
      _setBanner("col-pdet-error-banner", err, "error");
    });
  }

  function submitCancelPromise() {
    if (!state.activePromiseDetail || state.submitting.cancel) return;
    _setBanner("col-pdet-error-banner", "");

    const orig = state.activePromiseDetail;
    const reason = document.getElementById("col-cancel-ptp-reason").value.trim();
    const confirmed = document.getElementById("col-cancel-ptp-confirm-chk")?.checked;

    if (!reason) {
      _setBanner("col-pdet-error-banner", "Cancellation reason is mandatory.", "error");
      return;
    }
    if (!confirmed) {
      _setBanner("col-pdet-error-banner", "Please tick the cancellation confirmation checkbox.", "error");
      return;
    }

    state.submitting.cancel = true;
    const btn = document.getElementById("btn-col-cancel-ptp-submit");
    if (btn) { btn.disabled = true; btn.textContent = "Cancelling..."; }

    _callBridge("traditional_cancelPromise", [orig.id, reason], () => {
      state.submitting.cancel = false;
      if (btn) { btn.disabled = false; btn.textContent = "Confirm Cancel Promise"; }
      _notify("Promise cancelled and audit trail updated.", "success");
      refreshActiveView();
      openPromiseDetailModal(orig.id, null);
    }, (err) => {
      state.submitting.cancel = false;
      if (btn) { btn.disabled = false; btn.textContent = "Confirm Cancel Promise"; }
      _setBanner("col-pdet-error-banner", err, "error");
    });
  }

  // =========================================================================
  // 7. RECEIPT RECONCILIATION MODAL (SLOT 83)
  // =========================================================================
  function openReconcileModal(promiseId) {
    if (!_canMutate()) {
      _notify("Access Denied: Only Managers or Administrators can reconcile promises.", "warning");
      return;
    }
    _setBanner("col-rec-error-banner", "");
    const tbody = document.getElementById("col-rec-receipts-tbody");
    if (tbody) tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:#64748b;">Loading posted customer receipts...</td></tr>';
    _openModal("modal-collection-reconcile");

    _callBridge("traditional_getPromiseDetails", [promiseId], (ptp) => {
      state.activeReconcilePromise = ptp;
      document.getElementById("col-rec-ptp-amt").textContent = _fmtMoney(ptp.promised_amount);
      document.getElementById("col-rec-ptp-date").textContent = ptp.promise_date;
      document.getElementById("col-rec-ptp-inv").textContent = ptp.invoice_voucher_number || (ptp.promise_invoices?.length ? `${ptp.promise_invoices.length} invoices` : "Account-level");

      _callBridge("traditional_listCustomerReceipts", [ptp.customer_account_id, "", "", "POSTED", "", 50, 0], (res) => {
        const list = Array.isArray(res && res.receipts) ? res.receipts : [];
        state.reconcileReceipts = list;
        if (!tbody) return;
        if (list.length === 0) {
          tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;padding:14px;color:#64748b;">No POSTED receipts found for this customer.</td></tr>';
          return;
        }
        tbody.innerHTML = list.map((rcpt) => {
          const allocSummary = (rcpt.allocations || []).map((a) => `${a.invoice_number || a.invoice_id}: ${_fmtMoney(a.allocated_amount)}`).join(", ") || "Unallocated Advance";
          return `
            <tr>
              <td style="text-align:center;"><input type="radio" name="col-rec-receipt-radio" value="${_esc(rcpt.id)}" /></td>
              <td style="font-weight:700;color:#1e3a8a;">${_esc(rcpt.voucher_number)}</td>
              <td>${_esc(rcpt.receipt_date)}</td>
              <td style="text-align:right;font-weight:800;">${_fmtMoney(rcpt.total_amount)}</td>
              <td style="font-size:11px;color:#334155;">${_esc(allocSummary)}</td>
              <td style="text-align:center;">${_badgeHtml("KEPT", rcpt.status)}</td>
            </tr>
          `;
        }).join("");
      }, (err) => {
        if (tbody) tbody.innerHTML = `<tr><td colspan="6" style="color:#b91c1c;">${_esc(err)}</td></tr>`;
      });
    }, (err) => {
      _setBanner("col-rec-error-banner", err, "error");
    });
  }

  function submitReconcilePromise() {
    if (!state.activeReconcilePromise || state.submitting.reconcile) return;
    _setBanner("col-rec-error-banner", "");

    const selected = document.querySelector('input[name="col-rec-receipt-radio"]:checked');
    if (!selected || !selected.value) {
      _setBanner("col-rec-error-banner", "Please select a POSTED customer receipt to reconcile.", "error");
      return;
    }

    state.submitting.reconcile = true;
    const btn = document.getElementById("btn-col-rec-submit");
    if (btn) { btn.disabled = true; btn.textContent = "Reconciling..."; }

    _callBridge("traditional_reconcilePromiseWithReceipt", [state.activeReconcilePromise.id, selected.value], () => {
      state.submitting.reconcile = false;
      if (btn) { btn.disabled = false; btn.textContent = "Reconcile Promise"; }
      _closeModal("modal-collection-reconcile");
      _notify("Promise reconciled cleanly against posted receipt (KEPT).", "success");
      refreshActiveView();
    }, (err) => {
      state.submitting.reconcile = false;
      if (btn) { btn.disabled = false; btn.textContent = "Reconcile Promise"; }
      _setBanner("col-rec-error-banner", err, "error");
    });
  }

  // =========================================================================
  // 8. REASSIGN COLLECTION CASE MODAL (SLOT 87)
  // =========================================================================
  function openReassignModal(customerId) {
    if (!_canMutate()) {
      _notify("Access Denied: Only Managers or Administrators can reassign cases.", "warning");
      return;
    }
    _setBanner("col-reas-error-banner", "");
    document.getElementById("col-reas-customer-id").value = customerId;
    document.getElementById("col-reas-customer-name").textContent = state.selectedCustomerName || customerId;
    document.getElementById("col-reas-reason").value = "";
    const confirmChk = document.getElementById("col-reas-confirm-chk");
    if (confirmChk) confirmChk.checked = false;

    const userSel = document.getElementById("col-reas-user-select");
    if (userSel) userSel.innerHTML = '<option value="">Loading staff accounts...</option>';
    _openModal("modal-collection-reassign");

    _callBridge("traditional_listUsers", [], (users) => {
      const activeUsers = (Array.isArray(users) ? users : []).filter((u) => u.isActive !== false);
      state.usersCache = activeUsers;
      if (userSel) {
        if (activeUsers.length === 0) {
          userSel.innerHTML = '<option value="">No eligible active users found</option>';
        } else {
          userSel.innerHTML = '<option value="">-- Select Assigned Staff --</option>' +
            activeUsers.map((u) => `<option value="${_esc(u.id)}">${_esc(u.fullName || u.username)} (${_esc(u.role)})</option>`).join("");
        }
      }
    }, (err) => {
      _setBanner("col-reas-error-banner", err, "error");
    });
  }

  function submitReassignCase() {
    if (state.submitting.reassign) return;
    _setBanner("col-reas-error-banner", "");

    const customerId = document.getElementById("col-reas-customer-id").value;
    const newUserId = document.getElementById("col-reas-user-select").value;
    const reason = document.getElementById("col-reas-reason").value.trim();
    const confirmed = document.getElementById("col-reas-confirm-chk")?.checked;

    if (!newUserId) {
      _setBanner("col-reas-error-banner", "Please select an active staff member to assign.", "error");
      return;
    }
    if (!confirmed) {
      _setBanner("col-reas-error-banner", "Please confirm case reassignment before submitting.", "error");
      return;
    }

    state.submitting.reassign = true;
    const btn = document.getElementById("btn-col-reas-submit");
    if (btn) { btn.disabled = true; btn.textContent = "Reassigning..."; }

    _callBridge("traditional_reassignCollectionCase", [customerId, newUserId, reason], (res) => {
      state.submitting.reassign = false;
      if (btn) { btn.disabled = false; btn.textContent = "Confirm Reassignment"; }
      _closeModal("modal-collection-reassign");
      const msg = `Case reassigned to ${res.new_assigned_username || "selected staff"} (${res.promises_reassigned_count || 0} promises, ${res.activities_reassigned_count || 0} follow-ups updated).`;
      _notify(msg, "success");
      refreshActiveView();
    }, (err) => {
      state.submitting.reassign = false;
      if (btn) { btn.disabled = false; btn.textContent = "Confirm Reassignment"; }
      _setBanner("col-reas-error-banner", err, "error");
    });
  }

  window.CollectionsUI = {
    init: initCollectionsWorkspace,
    openCustomerView: openCustomerCollectionsView,
    switchTab: switchTab,
    refresh: refreshActiveView
  };
  window.initCollectionsWorkspace = initCollectionsWorkspace;
  window.openCustomerCollectionsView = openCustomerCollectionsView;
})();

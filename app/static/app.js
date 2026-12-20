(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const NUMBER_FIELDS = new Set(['product_price', 'shipping_cost', 'cod_amount']);
  const STATUS_LABELS = {
    draft: 'Draft',
    needs_review: 'Needs review',
    failed: 'Failed',
    submitting: 'Submitting',
    created: 'Created',
    rejected: 'Rejected',
  };
  const MODE_LABELS = { fill_only: 'Dry run', create: 'Create shipment' };

  const state = {
    config: {},
    status: {},
    messages: [],
    orders: [],
    current: null,
    dirty: false,
    active: null,
    sessionNotice: null,
    localAlert: null,
  };

  let modalResolve = null;
  let modalPreviousFocus = null;

  // ------------------------------------------------------------------ helpers

  function esc(value) {
    return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[ch]));
  }

  function statusLabel(status) {
    return STATUS_LABELS[status] || status || 'Draft';
  }

  function formatMoney(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value ?? '');
    return number.toLocaleString('en-US', { maximumFractionDigits: 2 });
  }

  function formatTime(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString('en-GB', {
      day: '2-digit',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  async function api(path, options = {}) {
    const init = { method: options.method || 'GET', headers: {} };
    if (options.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.body);
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw {
        code: 'network_error',
        message: 'Cannot reach the local server. Is the app still running?',
        detail: {},
        status: 0,
      };
    }
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok) {
      const serverError = (data && data.error) || {};
      throw {
        code: serverError.code || 'server_error',
        message: serverError.message || `Request failed (${response.status}).`,
        detail: serverError.detail || {},
        status: response.status,
      };
    }
    return data || {};
  }

  function toast(message, kind = 'info', duration = 5200) {
    const root = $('toast-root');
    const node = document.createElement('div');
    node.className = `toast ${kind}`;
    node.textContent = message;
    root.appendChild(node);
    requestAnimationFrame(() => node.classList.add('show'));
    setTimeout(() => {
      node.classList.remove('show');
      setTimeout(() => node.remove(), 280);
    }, duration);
  }

  // -------------------------------------------------------------------- modal

  function openModal({ title, body, confirmLabel = 'Confirm', cancelLabel = 'Cancel', danger = false }) {
    const root = $('modal-root');
    modalPreviousFocus = document.activeElement;
    $('modal-title').textContent = title;
    $('modal-body').innerHTML = body;
    const confirmBtn = $('modal-confirm');
    const cancelBtn = $('modal-cancel');
    confirmBtn.textContent = confirmLabel;
    confirmBtn.className = `btn ${danger ? 'btn-danger-solid' : 'btn-primary'}`;
    cancelBtn.textContent = cancelLabel || 'Cancel';
    cancelBtn.hidden = !cancelLabel;
    root.hidden = false;
    requestAnimationFrame(() => root.classList.add('open'));
    document.body.classList.add('modal-open');
    setTimeout(() => {
      (danger ? cancelBtn : confirmBtn).focus();
    }, 30);
    return new Promise((resolve) => {
      modalResolve = resolve;
    });
  }

  function closeModal(result) {
    const root = $('modal-root');
    if (root.hidden) return;
    root.classList.remove('open');
    root.hidden = true;
    document.body.classList.remove('modal-open');
    const resolve = modalResolve;
    modalResolve = null;
    if (modalPreviousFocus && typeof modalPreviousFocus.focus === 'function') {
      try {
        modalPreviousFocus.focus();
      } catch (error) {
        // ignore focus restore errors
      }
    }
    modalPreviousFocus = null;
    if (resolve) resolve(Boolean(result));
  }

  async function confirmDiscardIfDirty() {
    if (!state.dirty || !state.current) return true;
    return openModal({
      title: 'Discard unsaved changes?',
      body: `<p>You edited order #${state.current.id}. Those edits will be lost if you continue without saving them.</p>`,
      confirmLabel: 'Discard edits',
      cancelLabel: 'Keep editing',
      danger: true,
    });
  }

  // --------------------------------------------------------------- action lock

  function syncGlobalButtons(busy) {
    [
      'btn-open-login',
      'btn-open-login-2',
      'btn-check',
      'btn-check-2',
      'btn-inspect',
      'btn-fetch',
      'btn-empty-fetch',
      'btn-toggle-paste',
      'btn-paste-parse',
      'btn-empty-paste',
      'btn-copy-source',
    ].forEach((id) => {
      const el = $(id);
      if (el) el.disabled = busy;
    });
  }

  async function withAction(button, busyLabel, fn) {
    if (state.active) return;
    state.active = busyLabel || 'Working...';
    const isButton = Boolean(button && button.classList.contains('btn'));
    const originalText = isButton ? button.textContent : '';
    if (isButton) button.textContent = busyLabel || 'Working...';
    if (button) button.disabled = true;
    renderOrderControls();
    renderMessages();
    try {
      await fn();
    } finally {
      state.active = null;
      if (button && button.isConnected) {
        button.disabled = false;
        if (isButton) button.textContent = originalText;
      }
      renderOrderControls();
      renderMessages();
    }
  }

  // ------------------------------------------------------------------- status

  function setChip(id, label, text, cls) {
    const el = $(id);
    if (!el) return;
    el.className = `chip${cls ? ` ${cls}` : ''}`;
    const value = el.querySelector('b');
    const labelNode = el.querySelector('.chip-label');
    if (labelNode) labelNode.textContent = label;
    if (value) value.textContent = text;
  }

  function renderStatus() {
    const status = state.status || {};
    if (status.browser_busy) {
      setChip('chip-browser', 'Browser', 'Busy', 'busy');
    } else if (status.browser_open) {
      setChip('chip-browser', 'Browser', 'Open', 'on');
    } else {
      setChip('chip-browser', 'Browser', 'Not started', '');
    }

    const wa = status.whatsapp_logged_in;
    if (wa === true) setChip('chip-whatsapp', 'WhatsApp', 'Connected', 'on');
    else if (wa === false) setChip('chip-whatsapp', 'WhatsApp', 'Login needed', 'off');
    else setChip('chip-whatsapp', 'WhatsApp', 'Not checked', '');

    const shipping = status.shipping_logged_in;
    if (shipping === true) setChip('chip-shipping', 'Shipping', 'Signed in', 'on');
    else if (shipping === false) setChip('chip-shipping', 'Shipping', 'Sign-in needed', 'off');
    else setChip('chip-shipping', 'Shipping', 'Not checked', '');

    renderSessionNotice();
  }

  function renderSessionNotice() {
    const el = $('session-notice');
    const notice = state.sessionNotice;
    if (notice && notice.text) {
      el.hidden = false;
      el.className = `inline-alert ${notice.kind || ''}`;
      el.textContent = notice.text;
      return;
    }
    const lastError = state.status && state.status.last_error;
    if (lastError) {
      el.hidden = false;
      el.className = 'inline-alert error';
      el.textContent = lastError;
      return;
    }
    el.hidden = true;
    el.textContent = '';
  }

  function renderInspectSummary() {
    const el = $('inspect-summary');
    const info = state.status && state.status.form_inspection;
    if (!info) {
      el.hidden = true;
      el.innerHTML = '';
      return;
    }
    const matches = info.matches || {};
    const errors = info.match_errors || {};
    const selectorErrors = info.selector_errors || {};
    const matchKeys = Object.keys(matches);
    const errorKeys = Object.keys(errors);
    const submit = info.submit_button
      ? `"${info.submit_button.text || '(no text)'}"${info.submit_button.forced ? ' (configured selector)' : ' (auto-detected)'}`
      : 'not found';
    const lines = [];
    lines.push(
      `<div class="inspect-title"><span>Last inspection</span><span>${esc(formatTime(info.at))}</span></div>`
    );
    lines.push(
      `<div>${esc(String(info.controls_count || 0))} controls, ${esc(String(info.buttons_count || 0))} buttons, ` +
        `${esc(String(info.region_options_count || 0))} region option(s).</div>`
    );
    lines.push(`<div>Matched fields: ${esc(matchKeys.join(', ') || 'none')}</div>`);
    lines.push(`<div class="${info.submit_button ? 'ok-text' : 'warn-text'}">Submit button: ${esc(submit)}</div>`);
    if (errorKeys.length) {
      lines.push(
        `<div class="warn-text" style="margin-top:6px">Needs attention:</div><ul>${errorKeys
          .map((key) => `<li><b>${esc(key)}</b>: ${esc(errors[key])}</li>`)
          .join('')}</ul>`
      );
    }
    const selKeys = Object.keys(selectorErrors);
    if (selKeys.length) {
      lines.push(
        `<ul>${selKeys
          .map((key) => `<li><b>${esc(key)}</b>: ${esc(selectorErrors[key])}</li>`)
          .join('')}</ul>`
      );
    }
    el.innerHTML = lines.join('');
    el.hidden = false;
  }

  function renderRegionOptions() {
    const options = Array.isArray(state.status && state.status.region_options)
      ? state.status.region_options
      : [];
    $('region-options').innerHTML = options
      .map((option) => `<option value="${esc(option)}"></option>`)
      .join('');
    updateRegionHint();
  }

  function updateRegionHint() {
    const hint = $('region-hint');
    if (!hint) return;
    if (!state.current) {
      hint.textContent = '';
      return;
    }
    const raw = (state.current.draft && state.current.draft.region_raw) || '';
    const input = $('f-region_option');
    const typed = input ? input.value.trim() : '';
    const options = Array.isArray(state.status && state.status.region_options)
      ? state.status.region_options
      : [];
    const parts = [];
    if (raw) parts.push(`From message: ${raw}`);
    if (options.length) {
      if (typed && options.includes(typed)) {
        parts.push('Exact match with a loaded site option.');
      } else if (typed) {
        parts.push('Not an exact loaded option; it will be matched against the dropdown when filling.');
      } else {
        parts.push(`Loaded ${options.length} site option(s); leave empty to auto-match "${raw || 'region'}".`);
      }
    } else if (typed) {
      parts.push('No site region list loaded yet; it will be matched against the dropdown when filling.');
    } else {
      parts.push('No site region list loaded yet. Use "Inspect shipping form" or type the exact site option.');
    }
    hint.textContent = parts.join(' ');
  }

  // ----------------------------------------------------------------- messages

  function renderMessages() {
    const root = $('messages-list');
    const messages = state.messages || [];
    if (!messages.length) {
      root.innerHTML =
        '<div class="list-empty">No messages yet. Fetch recent messages from the group, or paste one instead.</div>';
      return;
    }
    const busy = Boolean(state.active);
    root.innerHTML = messages
      .map((message) => {
        const badges = [];
        if (message.likely_order) badges.push('<span class="mini-badge order-like">Likely order</span>');
        if (message.has_media) badges.push('<span class="mini-badge">Media</span>');
        if (message.order_id) {
          badges.push(
            `<span class="mini-badge created">Order #${esc(message.order_id)} · ${esc(statusLabel(message.order_status))}</span>`
          );
        }
        const origin = message.source === 'paste' ? 'Pasted' : (message.group_name || 'WhatsApp');
        const actionLabel = message.order_id
          ? 'Open order'
          : message.likely_order
            ? 'Review and parse'
            : 'Parse message';
        return `<button type="button" class="message-card${message.order_id ? ' has-order' : ''}" data-message-id="${esc(message.id)}"${busy ? ' disabled' : ''}>
          <div class="message-meta">
            <span class="message-sender">${esc(message.sender || 'Unknown sender')}</span>
            <span>${esc(formatTime(message.sent_at) || formatTime(message.fetched_at))}</span>
            <span>${esc(origin)}</span>
          </div>
          <div class="message-text">${esc(message.raw_text)}</div>
          <div class="message-foot">
            <span>${badges.join(' ')}</span>
            <span class="open-hint">${esc(actionLabel)}</span>
          </div>
        </button>`;
      })
      .join('');
  }

  function showImportError(message) {
    const el = $('import-error');
    el.hidden = false;
    el.textContent = message;
  }

  function hideImportError() {
    const el = $('import-error');
    el.hidden = true;
    el.textContent = '';
  }

  // ------------------------------------------------------------------- orders

  function setOrders(orders) {
    state.orders = Array.isArray(orders) ? orders : [];
    renderOrders();
  }

  function renderOrders() {
    const root = $('orders-list');
    const orders = state.orders || [];
    $('orders-count').textContent = String(orders.length);
    if (!orders.length) {
      root.innerHTML = '<div class="list-empty">Parsed orders will appear here for review.</div>';
      return;
    }
    root.innerHTML = orders
      .map((order) => {
        const active = state.current && state.current.id === order.id ? ' active' : '';
        const amount = order.cod_amount !== null && order.cod_amount !== undefined
          ? `${esc(formatMoney(order.cod_amount))} EGP`
          : '';
        return `<button type="button" class="order-row${active}" data-order-id="${esc(order.id)}">
          <span class="order-row-main">
            <span class="order-row-name">${esc(order.customer_name || 'Unnamed customer')}</span>
            <span class="status-badge small status-${esc(order.status)}">${esc(statusLabel(order.status))}</span>
          </span>
          <span class="order-row-sub">
            <span dir="ltr">${esc(order.phone1 || '—')}</span>
            <span>${amount}</span>
          </span>
        </button>`;
      })
      .join('');
  }

  function renderOrderMeta(order) {
    const parts = [];
    const message = order.message || {};
    if (message.source === 'paste') parts.push(['Source', 'Pasted text']);
    else parts.push(['Source', message.source === 'whatsapp' ? 'WhatsApp group' : message.group_name || 'Manual']);
    if (message.sender && message.sender !== 'manual') parts.push(['Sender', message.sender]);
    parts.push([
      'Confidence',
      `${order.confidence_label || 'low'} · ${Math.round((order.confidence || 0) * 100)}%`,
    ]);
    if (order.dry_run_ok) parts.push(['Dry run', 'Passed']);
    if (order.site_ref) parts.push(['Site reference', order.site_ref]);
    if (order.submitted_at) parts.push(['Submitted', formatTime(order.submitted_at)]);
    parts.push(['Updated', formatTime(order.updated_at)]);
    $('order-meta').innerHTML = parts
      .map(([key, value]) => `<span>${esc(key)}: <b dir="auto">${esc(value)}</b></span>`)
      .join('');
  }

  function renderAlertBlock(block) {
    const items = block.items || [];
    let body = '';
    if (items.length > 1) {
      body = `<ul>${items.map((item) => `<li>${esc(item)}</li>`).join('')}</ul>`;
    } else if (items.length === 1) {
      body = `<div>${esc(items[0])}</div>`;
    }
    return `<div class="alert ${esc(block.kind || 'info')}"><span class="alert-title">${esc(block.title || '')}</span>${body}</div>`;
  }

  function renderAlerts() {
    const root = $('order-alerts');
    const order = state.current;
    if (!order) {
      root.innerHTML = '';
      return;
    }
    const blocks = [];
    if (state.localAlert) blocks.push(renderAlertBlock(state.localAlert));
    if (order.status === 'created') {
      const ref = order.site_ref || order.site_shipment_id;
      blocks.push(
        `<div class="alert success"><span class="alert-title">Shipment created successfully</span>` +
          (ref ? `Site reference: <code>${esc(ref)}</code>. ` : '') +
          (order.submitted_at ? `Created ${esc(formatTime(order.submitted_at))}. ` : '') +
          'Verify the shipment in the shipping site if needed.</div>'
      );
    }
    if (order.status === 'failed' && order.last_error) {
      blocks.push(
        `<div class="alert error"><span class="alert-title">Last attempt failed</span>${esc(order.last_error)}</div>`
      );
    }
    if (order.status === 'rejected') {
      blocks.push(
        '<div class="alert info">This order was rejected and is read-only. You can still open the original message.</div>'
      );
    }
    const issues = order.issues || [];
    if (issues.length) {
      blocks.push(renderAlertBlock({ kind: 'warn', title: 'The parser could not find', items: issues }));
    }
    const warnings = order.warnings || [];
    if (warnings.length) {
      blocks.push(renderAlertBlock({ kind: 'warn', title: 'Review notes', items: warnings }));
    }
    const validationErrors = order.validation_errors || [];
    if (validationErrors.length) {
      blocks.push(renderAlertBlock({ kind: 'error', title: 'Fix before continuing', items: validationErrors }));
    }
    const validationWarnings = order.validation_warnings || [];
    if (validationWarnings.length) {
      blocks.push(renderAlertBlock({ kind: 'warn', title: 'Amount check', items: validationWarnings }));
    }
    const duplicates = order.duplicate_warnings || [];
    if (duplicates.length) {
      blocks.push(renderAlertBlock({ kind: 'warn', title: 'Duplicate check', items: duplicates }));
    }
    root.innerHTML = blocks.join('');
  }

  function renderSubmissions(order) {
    const submissions = order.submissions || [];
    const panel = $('submission-panel');
    panel.hidden = submissions.length === 0;
    $('submission-list').innerHTML = submissions
      .map((submission) => {
        const ok = Boolean(submission.ok);
        const inProgress = !submission.finished_at;
        const modeLabel = MODE_LABELS[submission.mode] || submission.mode;
        const badge = inProgress
          ? '<span class="status-badge small status-submitting">In progress</span>'
          : ok
            ? '<span class="status-badge small status-created">OK</span>'
            : '<span class="status-badge small status-failed">Failed</span>';
        const detail = submission.detail || {};
        const ref = submission.mode === 'create' && ok && detail.reference
          ? ` · Ref: ${esc(detail.reference)}`
          : '';
        const shot = submission.screenshot_url
          ? `<a href="${esc(submission.screenshot_url)}" target="_blank" rel="noopener">Screenshot</a>`
          : '';
        return `<div class="submission-item">
          <div class="submission-main">
            <div class="submission-title"><span>${esc(modeLabel)}</span>${badge}<span>${ref}</span></div>
            <div class="submission-message">${esc(submission.message || '')}</div>
          </div>
          <div class="submission-time">${esc(formatTime(submission.created_at))}${shot}</div>
        </div>`;
      })
      .join('');
  }

  function fillForm(draft) {
    document.querySelectorAll('#order-form [data-field]').forEach((el) => {
      const key = el.dataset.field;
      const value = draft ? draft[key] : '';
      if (el.type === 'checkbox') {
        el.checked = Boolean(value);
      } else {
        el.value = value === null || value === undefined ? '' : String(value);
      }
      el.classList.remove('invalid');
    });
  }

  function collectDraft() {
    const draft = {};
    document.querySelectorAll('#order-form [data-field]').forEach((el) => {
      const key = el.dataset.field;
      if (el.type === 'checkbox') {
        draft[key] = el.checked;
      } else if (NUMBER_FIELDS.has(key)) {
        const raw = el.value.trim();
        draft[key] = raw === '' ? null : Number(raw);
      } else {
        draft[key] = el.value;
      }
    });
    return draft;
  }

  function syncMessageForOrder(order) {
    const message = order.message;
    if (!message) return;
    const item = (state.messages || []).find((entry) => entry.id === message.id);
    if (!item) return;
    if (
      item.order_id !== order.id ||
      item.order_status !== order.status ||
      item.order_customer_name !== order.draft.customer_name
    ) {
      item.order_id = order.id;
      item.order_status = order.status;
      item.order_customer_name = order.draft.customer_name;
      renderMessages();
    }
  }

  function openOrder(order) {
    if (!order) return;
    const previousId = state.current ? state.current.id : null;
    state.current = order;
    state.dirty = false;
    state.localAlert = null;
    $('empty-state').hidden = true;
    $('order-view').hidden = false;
    $('order-id-label').textContent = `#${order.id}`;
    $('order-title').textContent = order.draft.customer_name || 'Unnamed customer';
    const badge = $('order-status-badge');
    badge.className = `status-badge status-${order.status}`;
    badge.textContent = statusLabel(order.status);
    renderOrderMeta(order);
    renderAlerts();
    renderSubmissions(order);
    $('order-source').textContent = order.source_text || '';
    const message = order.message || {};
    $('source-origin').textContent =
      message.source === 'paste'
        ? 'Pasted message'
        : [message.group_name ? `Group: ${message.group_name}` : 'WhatsApp', message.sender]
            .filter(Boolean)
            .join(' · ');
    $('source-details').open = false;
    fillForm(order.draft || {});
    updateRegionHint();
    renderOrderControls();
    renderOrders();
    syncMessageForOrder(order);
    if (previousId !== order.id) {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  }

  function renderOrderControls() {
    const busy = Boolean(state.active);
    syncGlobalButtons(busy);
    const order = state.current;
    if (!order) return;
    const canEdit = Boolean(order.can_edit);
    const lockForm = busy || !canEdit;
    document.querySelectorAll('#order-form [data-field]').forEach((el) => {
      el.disabled = lockForm;
    });
    $('btn-reject').disabled = busy || !canEdit;
    $('btn-save').disabled = busy || !canEdit;
    $('btn-fill').disabled = busy || !order.can_fill;
    $('btn-submit').disabled = busy || !order.can_submit;

    const note = $('action-note');
    let text = '';
    let dirty = false;
    if (state.active) {
      text = `${state.active}`;
      dirty = true;
    } else if (order.status === 'created') {
      text = 'Shipment created. This order is locked.';
    } else if (order.status === 'rejected') {
      text = 'This order was rejected and is read-only.';
    } else if (order.status === 'submitting') {
      text = 'This order is being processed...';
    } else if ((order.validation_errors || []).length) {
      text = 'Fix the highlighted fields before running a dry run or creating the shipment.';
    } else if (state.dirty) {
      text = 'Unsaved changes. They are saved automatically when you run a dry run or create the shipment.';
      dirty = true;
    } else if (order.dry_run_ok) {
      text = 'Dry run passed. Check the browser form, then create the shipment.';
    } else {
      text = 'Review the fields, then create the shipment. Use Fill form only to preview without submitting.';
    }
    note.textContent = text;
    note.className = `action-note${dirty ? ' dirty' : ''}`;
  }

  function markDirty() {
    if (!state.current || !state.current.can_edit) return;
    if (!state.dirty) {
      state.dirty = true;
      renderOrderControls();
    }
  }

  function handleOrderError(error, fallback) {
    const message = (error && error.message) || fallback;
    const detail = (error && error.detail) || {};
    const errors = Array.isArray(detail.errors) ? detail.errors : [];
    if (errors.length) {
      state.localAlert = { kind: 'error', title: 'Fix these fields', items: errors };
      renderAlerts();
      toast(`${message} ${errors[0]}`, 'error', 8000);
    } else {
      toast(message, 'error', 8000);
    }
  }

  // ------------------------------------------------------------------ actions

  async function handleOpenLogin(button) {
    if (state.active) return;
    await withAction(button, 'Opening browser...', async () => {
      try {
        const data = await api('/api/session/open', { method: 'POST' });
        state.status = data.status || state.status;
        renderStatus();
        renderInspectSummary();
        const both = state.status.whatsapp_logged_in === true && state.status.shipping_logged_in === true;
        let text = 'Login windows opened. In the browser window, scan the WhatsApp QR code and sign in to the shipping site, then click Check sessions.';
        if (both) text = 'Browser is open and both sessions are connected. You can fetch messages and inspect the shipping form.';
        else if (state.status.whatsapp_logged_in === true) {
          text = 'WhatsApp is already connected. Finish signing in to the shipping site in the browser window, then click Check sessions.';
        } else if (state.status.shipping_logged_in === true) {
          text = 'The shipping site is already signed in. Scan the WhatsApp QR code in the browser window, then click Check sessions.';
        }
        state.sessionNotice = { kind: both ? 'success' : 'warn', text };
        renderSessionNotice();
      } catch (error) {
        state.sessionNotice = {
          kind: 'error',
          text: error.message || 'Could not open the login windows.',
        };
        renderSessionNotice();
        toast(error.message || 'Could not open the login windows.', 'error', 8000);
      }
    });
  }

  async function handleCheckSessions(button) {
    if (state.active) return;
    await withAction(button, 'Checking...', async () => {
      try {
        const data = await api('/api/session/check', { method: 'POST' });
        state.status = data.status || state.status;
        renderStatus();
        renderInspectSummary();
        if (!state.status.browser_open) {
          state.sessionNotice = {
            kind: 'warn',
            text: 'The tool browser is not open yet. Click Open login windows first.',
          };
        } else {
          const wa = state.status.whatsapp_logged_in;
          const shipping = state.status.shipping_logged_in;
          if (wa === true && shipping === true) {
            state.sessionNotice = { kind: 'success', text: 'Both sessions are connected.' };
          } else {
            const missing = [];
            if (wa !== true) missing.push('WhatsApp (scan the QR code in the browser window)');
            if (shipping !== true) missing.push('the shipping site (sign in in the browser window)');
            state.sessionNotice = {
              kind: 'warn',
              text: `Still needed: ${missing.join(' and ')}. Then click Check sessions again.`,
            };
          }
        }
        renderSessionNotice();
      } catch (error) {
        state.sessionNotice = {
          kind: 'error',
          text: error.message || 'Could not check the sessions.',
        };
        renderSessionNotice();
        toast(error.message || 'Could not check the sessions.', 'error', 8000);
      }
    });
  }

  async function handleInspect(button) {
    if (state.active) return;
    await withAction(button, 'Inspecting form...', async () => {
      try {
        const data = await api('/api/shipping/inspect', { method: 'POST' });
        state.status = data.status || state.status;
        renderStatus();
        renderInspectSummary();
        renderRegionOptions();
        const info = data.inspection || {};
        const matchErrors = Object.keys(info.match_errors || {});
        const selectorErrors = Object.keys(info.selector_errors || {});
        const warningCount = matchErrors.length + selectorErrors.length;
        if (warningCount) {
          state.sessionNotice = {
            kind: 'warn',
            text: `Form inspected with ${warningCount} warning(s). Review the mapping summary below.`,
          };
          toast('Form inspected with warnings. Review the field mapping summary.', 'info', 6500);
        } else {
          state.sessionNotice = {
            kind: 'success',
            text: `Form inspected: ${info.region_options_count || 0} region option(s) loaded.`,
          };
          toast(`Form inspected: ${info.region_options_count || 0} region option(s) loaded.`, 'success');
        }
        renderSessionNotice();
        if (state.current && !state.dirty) {
          try {
            const orderData = await api(`/api/orders/${state.current.id}`);
            if (state.current && state.current.id === orderData.order.id) openOrder(orderData.order);
          } catch (error) {
            // Keep the current view; inspection itself succeeded.
          }
        } else if (state.current) {
          updateRegionHint();
        }
      } catch (error) {
        if (error.code === 'session_required') state.status.shipping_logged_in = false;
        renderStatus();
        state.sessionNotice = {
          kind: 'error',
          text: error.message || 'Could not inspect the shipping form.',
        };
        renderSessionNotice();
        toast(error.message || 'Could not inspect the shipping form.', 'error', 8000);
      }
    });
  }

  async function handleFetch(button) {
    if (state.active) return;
    hideImportError();
    await withAction(button, 'Fetching...', async () => {
      try {
        const data = await api('/api/whatsapp/fetch', { method: 'POST' });
        state.status = data.status || state.status;
        state.messages = data.messages || [];
        if (state.sessionNotice && state.sessionNotice.kind === 'error') state.sessionNotice = null;
        renderStatus();
        renderInspectSummary();
        renderMessages();
        if (!state.messages.length) {
          toast('No text messages were found in the group view. Paste the message instead.', 'info', 7000);
        } else {
          toast(`Loaded ${state.messages.length} recent message(s). Select the confirmed order to parse.`, 'success');
        }
      } catch (error) {
        if (error.code === 'session_required') {
          state.status.whatsapp_logged_in = false;
          renderStatus();
          showImportError(
            `${error.message || 'WhatsApp is not logged in.'} Then click Fetch recent messages again.`
          );
        } else {
          showImportError(error.message || 'Could not fetch WhatsApp messages.');
        }
        toast(error.message || 'Could not fetch WhatsApp messages.', 'error', 8000);
      }
    });
  }

  async function handleMessageClick(messageId, button) {
    if (state.active) return;
    if (!(await confirmDiscardIfDirty())) return;
    hideImportError();
    await withAction(button, 'Reading message...', async () => {
      try {
        const data = await api(`/api/messages/${messageId}/parse`, { method: 'POST' });
        state.messages = data.messages || state.messages;
        setOrders(data.orders || state.orders);
        renderMessages();
        const hadAttempts = ((data.order.submissions || []).length > 0);
        openOrder(data.order);
        toast(
          hadAttempts
            ? `Opened order #${data.order.id}.`
            : `Order #${data.order.id} parsed. Review the fields before creating the shipment.`,
          'success'
        );
      } catch (error) {
        showImportError(error.message || 'Could not parse this message.');
        toast(error.message || 'Could not parse this message.', 'error', 8000);
      }
    });
  }

  async function handleOrderRowClick(orderId, button) {
    if (state.active) return;
    if (state.current && state.current.id === orderId) return;
    if (!(await confirmDiscardIfDirty())) return;
    await withAction(button, 'Loading...', async () => {
      try {
        const data = await api(`/api/orders/${orderId}`);
        openOrder(data.order);
      } catch (error) {
        toast(error.message || 'Could not load the order.', 'error', 8000);
      }
    });
  }

  async function handlePasteParse(button) {
    if (state.active) return;
    const text = $('paste-text').value;
    if (!text.trim()) {
      showImportError('Paste a WhatsApp order message first.');
      $('paste-text').focus();
      return;
    }
    if (!(await confirmDiscardIfDirty())) return;
    hideImportError();
    await withAction(button, 'Parsing...', async () => {
      try {
        const data = await api('/api/messages/paste', { method: 'POST', body: { text } });
        state.messages = data.messages || state.messages;
        setOrders(data.orders || state.orders);
        renderMessages();
        openOrder(data.order);
        $('paste-text').value = '';
        $('paste-box').hidden = true;
        toast(`Order #${data.order.id} parsed from the pasted message. Review the fields.`, 'success');
      } catch (error) {
        showImportError(error.message || 'Could not parse the pasted message.');
        toast(error.message || 'Could not parse the pasted message.', 'error', 8000);
      }
    });
  }

  async function handleSave(button) {
    if (state.active || !state.current) return;
    const id = state.current.id;
    const draft = collectDraft();
    state.localAlert = null;
    renderAlerts();
    await withAction(button, 'Saving...', async () => {
      try {
        const data = await api(`/api/orders/${id}`, { method: 'PUT', body: { draft } });
        setOrders(data.orders || state.orders);
        openOrder(data.order);
        toast('Draft saved.', 'success');
      } catch (error) {
        handleOrderError(error, 'Could not save the draft.');
      }
    });
  }

  async function handleFill(button) {
    if (state.active || !state.current) return;
    const id = state.current.id;
    const draft = collectDraft();
    state.localAlert = null;
    renderAlerts();
    await withAction(button, 'Filling form...', async () => {
      try {
        const data = await api(`/api/orders/${id}/fill`, { method: 'POST', body: { draft } });
        setOrders(data.orders || state.orders);
        openOrder(data.order);
        const result = data.result || {};
        if (data.ok) {
          toast('Dry run passed. The shipping form was filled and NOT submitted.', 'success', 7000);
        } else {
          toast(result.message || 'Dry run failed. Check the browser form and the error above.', 'error', 9000);
        }
      } catch (error) {
        handleOrderError(error, 'Dry run failed.');
      }
    });
  }

  function basicDraftProblems(draft) {
    const problems = [];
    if (!String(draft.customer_name || '').trim()) problems.push('Customer name (الاسم) is required.');
    if (!String(draft.phone1 || '').trim()) problems.push('Mobile 1 (موبايل 1) is required.');
    if (!(String(draft.region_option || '').trim() || String(draft.region_raw || '').trim())) {
      problems.push('Region is required.');
    }
    if (!String(draft.address || '').trim()) problems.push('Address (العنوان) is required.');
    if (
      draft.cod_amount === null ||
      draft.cod_amount === undefined ||
      draft.cod_amount === '' ||
      Number(draft.cod_amount) <= 0
    ) {
      problems.push('Collection amount (مبلغ التحصيل) must be greater than zero.');
    }
    return problems;
  }

  function confirmBody(draft) {
    const region = draft.region_option
      ? draft.region_option
      : draft.region_raw
        ? `Auto-match from: ${draft.region_raw}`
        : '—';
    const rows = [
      ['Customer', draft.customer_name || '—'],
      ['Mobile 1', draft.phone1 || '—'],
      ['Mobile 2', draft.phone2 || '—'],
      ['Region', region],
      ['Address', draft.address || '—'],
      ['Collection amount', draft.cod_amount !== null ? `${formatMoney(draft.cod_amount)} EGP` : '—'],
      ['Service type', draft.service_type || state.config.service_type || '—'],
      ['Description', draft.description || '—'],
    ];
    return `<dl class="confirm-list">${rows
      .map(([key, value]) => `<div><dt>${esc(key)}</dt><dd dir="auto">${esc(value)}</dd></div>`)
      .join('')}</dl>
      <p class="modal-note">The browser will open the shipping add form, fill these values, and submit the shipment. On success this order becomes read-only.</p>`;
  }

  async function handleSubmitClick() {
    if (state.active || !state.current) return;
    const orderId = state.current.id;
    const draft = collectDraft();
    const problems = basicDraftProblems(draft);
    if (problems.length) {
      state.localAlert = { kind: 'error', title: 'Fix these fields', items: problems };
      renderAlerts();
      toast(problems[0], 'error', 6000);
      return;
    }
    const proceed = await openModal({
      title: `Create shipment for ${String(draft.customer_name).trim()}?`,
      body: confirmBody(draft),
      confirmLabel: 'Confirm and create',
      cancelLabel: 'Cancel',
      danger: false,
    });
    if (!proceed) return;
    await runSubmit(orderId, draft, false);
  }

  async function runSubmit(orderId, draft, confirmDuplicate) {
    if (state.active) return;
    let duplicate = null;
    await withAction(
      $('btn-submit'),
      confirmDuplicate ? 'Creating anyway...' : 'Creating shipment...',
      async () => {
        try {
          const data = await api(`/api/orders/${orderId}/submit`, {
            method: 'POST',
            body: { draft, confirm_duplicate: confirmDuplicate },
          });
          setOrders(data.orders || state.orders);
          openOrder(data.order);
          const result = data.result || {};
          if (data.ok) {
            const ref = result.reference || result.shipment_id || '';
            toast(
              `Shipment created${ref ? ` (ref: ${ref})` : ''}. Verify it on the shipping site.`,
              'success',
              8000
            );
          } else {
            toast(result.message || 'Submission failed. Verify the shipment site before retrying.', 'error', 9500);
          }
        } catch (error) {
          if (error.code === 'duplicate_warning') {
            duplicate = error;
            return;
          }
          handleOrderError(error, 'Submission failed.');
        }
      }
    );
    if (!duplicate) return;
    const detail = duplicate.detail || {};
    if (detail.order) openOrder(detail.order);
    const warnings =
      Array.isArray(detail.warnings) && detail.warnings.length ? detail.warnings : [duplicate.message];
    const body = `<div class="alert warn"><span class="alert-title">Possible duplicate</span><ul>${warnings
      .map((item) => `<li>${esc(item)}</li>`)
      .join('')}</ul></div>
      <p class="modal-note">Verify the shipment on the shipping site before creating another one. Continue only if you are sure this is a separate shipment.</p>`;
    const proceed = await openModal({
      title: 'Possible duplicate shipment',
      body,
      confirmLabel: 'Create anyway',
      cancelLabel: 'Cancel',
      danger: true,
    });
    if (!proceed) return;
    await runSubmit(orderId, collectDraft(), true);
  }

  async function handleRejectClick() {
    if (state.active || !state.current) return;
    const id = state.current.id;
    const proceed = await openModal({
      title: `Reject order #${id}?`,
      body: '<p>The order will be marked as rejected and become read-only. Nothing is submitted to the shipping site.</p>',
      confirmLabel: 'Reject order',
      cancelLabel: 'Cancel',
      danger: true,
    });
    if (!proceed) return;
    await withAction($('btn-reject'), 'Rejecting...', async () => {
      try {
        const data = await api(`/api/orders/${id}/reject`, { method: 'POST' });
        setOrders(data.orders || state.orders);
        openOrder(data.order);
        toast(`Order #${id} rejected.`, 'info');
      } catch (error) {
        handleOrderError(error, 'Could not reject the order.');
      }
    });
  }

  async function copySource() {
    if (!state.current) return;
    try {
      await navigator.clipboard.writeText(state.current.source_text || '');
      toast('Original message copied.', 'success', 3000);
    } catch (error) {
      toast('Could not copy the text. Select it manually instead.', 'error', 5000);
    }
  }

  function togglePaste(forceOpen = false) {
    const box = $('paste-box');
    box.hidden = forceOpen ? false : !box.hidden;
    if (!box.hidden) $('paste-text').focus();
  }

  // ---------------------------------------------------------------- bind events

  function bindEvents() {
    $('btn-open-login').addEventListener('click', (event) => handleOpenLogin(event.currentTarget));
    $('btn-open-login-2').addEventListener('click', (event) => handleOpenLogin(event.currentTarget));
    $('btn-check').addEventListener('click', (event) => handleCheckSessions(event.currentTarget));
    $('btn-check-2').addEventListener('click', (event) => handleCheckSessions(event.currentTarget));
    $('btn-inspect').addEventListener('click', (event) => handleInspect(event.currentTarget));
    $('btn-fetch').addEventListener('click', (event) => handleFetch(event.currentTarget));
    $('btn-empty-fetch').addEventListener('click', (event) => handleFetch(event.currentTarget));
    $('btn-toggle-paste').addEventListener('click', () => togglePaste());
    $('btn-empty-paste').addEventListener('click', () => togglePaste(true));
    $('btn-paste-parse').addEventListener('click', (event) => handlePasteParse(event.currentTarget));
    $('btn-save').addEventListener('click', (event) => handleSave(event.currentTarget));
    $('btn-fill').addEventListener('click', (event) => handleFill(event.currentTarget));
    $('btn-submit').addEventListener('click', handleSubmitClick);
    $('btn-reject').addEventListener('click', handleRejectClick);
    $('btn-copy-source').addEventListener('click', copySource);

    $('messages-list').addEventListener('click', (event) => {
      const card = event.target.closest('.message-card');
      if (!card || card.disabled) return;
      handleMessageClick(Number(card.dataset.messageId), card);
    });

    $('orders-list').addEventListener('click', (event) => {
      const row = event.target.closest('.order-row');
      if (!row || row.disabled) return;
      handleOrderRowClick(Number(row.dataset.orderId), row);
    });

    $('order-form').addEventListener('input', (event) => {
      const field = event.target.closest('[data-field]');
      if (!field || !state.current || !state.current.can_edit) return;
      field.classList.remove('invalid');
      if (field.dataset.field === 'region_option') updateRegionHint();
      markDirty();
    });

    $('paste-text').addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        handlePasteParse($('btn-paste-parse'));
      }
    });

    $('modal-confirm').addEventListener('click', () => closeModal(true));
    $('modal-cancel').addEventListener('click', () => closeModal(false));
    $('modal-root').addEventListener('mousedown', (event) => {
      if (event.target === $('modal-root')) closeModal(false);
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !$('modal-root').hidden) {
        event.preventDefault();
        closeModal(false);
      }
    });

    window.addEventListener('beforeunload', (event) => {
      if (!state.dirty) return;
      event.preventDefault();
      event.returnValue = '';
    });
  }

  async function init() {
    bindEvents();
    try {
      const data = await api('/api/bootstrap');
      state.config = data.config || {};
      state.status = data.status || {};
      state.orders = data.orders || [];
      state.messages = data.messages || [];
      const groupName = state.config.group_name || 'Group';
      $('group-name-label').textContent = groupName;
      $('group-name-label').title = groupName;
      $('group-pill').textContent = groupName;
      $('group-pill').title = groupName;
      $('f-service_type').value = state.config.service_type || '';
      $('f-print_label').checked = Boolean(state.config.print_label);
      renderStatus();
      renderInspectSummary();
      renderRegionOptions();
      renderMessages();
      renderOrders();
      renderOrderControls();
    } catch (error) {
      toast(error.message || 'Could not load the app.', 'error', 10000);
    }
  }

  init();
})();

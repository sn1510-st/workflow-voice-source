/* Rich editorial views for every adaptive business module */
window.WFV = window.WFV || {};

WFV.views = {
  sym() {
    return (WFV.state.activeBusiness && WFV.state.activeBusiness.currency_symbol) || '₹';
  },

  renderOverview(root, dash) {
    const biz = WFV.state.activeBusiness;
    const k = dash.kpis;
    const sym = this.sym();
    const prompts = (biz.module_config && biz.module_config.voice_prompts) || [];
    const features = (biz.module_config && biz.module_config.features) || {};

    root.innerHTML = `
      <section class="hero-banner">
        <div>
          <div class="hero-banner-kicker">
            <span class="pulse-dot lime"></span>
            ${WFV.esc(biz.name)} · Live Revenue
          </div>
          <div class="hero-banner-value">${WFV.money(k.today_sales, sym)}</div>
          <div class="hero-banner-sub">
            Today across <strong>${k.today_orders}</strong> orders · Total revenue <strong>${WFV.money(k.total_revenue, sym)}</strong> · Month est. net <strong>${WFV.money(k.month_profit_est, sym)}</strong>
          </div>
          <div class="hero-quick-prompts">
            ${prompts.slice(0, 4).map((p) => `<button class="prompt-chip" data-voice-run="${WFV.esc(p)}" type="button">🎙 "${WFV.esc(p)}"</button>`).join('')}
          </div>
        </div>
        <div>
          <div style="font-size:12px;opacity:0.72;margin-bottom:6px;font-weight:600;">14-Day Momentum</div>
          ${WFV.charts.renderMiniSparkline(dash.charts.daily_sales)}
          <div style="display:flex;justify-content:space-between;margin-top:10px;font-size:12px;opacity:0.8;">
            <span>7-day revenue: <strong>${WFV.money(k.week_revenue, sym)}</strong></span>
            <span>This month: <strong>${WFV.money(k.month_revenue, sym)}</strong></span>
          </div>
        </div>
      </section>

      <section class="kpi-grid">
        <div class="kpi-card surface-ivory">
          <div class="kpi-label">Total Revenue</div>
          <div class="kpi-val">${WFV.money(k.total_revenue, sym)}</div>
          <div class="kpi-foot">${k.month_growth_pct >= 0 ? '↗' : '↘'} Month ${WFV.money(k.month_revenue, sym)}</div>
        </div>
        <div class="kpi-card surface-coral">
          <div class="kpi-label">Outstanding Dues</div>
          <div class="kpi-val">${WFV.money(k.outstanding_balances, sym)}</div>
          <div class="kpi-foot">${k.pending_customers} customer account(s) pending</div>
        </div>
        <div class="kpi-card surface-lime">
          <div class="kpi-label">Payments Collected</div>
          <div class="kpi-val">${WFV.money(k.payments_received_month, sym)}</div>
          <div class="kpi-foot">Recorded this month · ${k.pending_payments_count} unpaid bills</div>
        </div>
        <div class="kpi-card surface-sage">
          <div class="kpi-label">${features.inventory ? 'Inventory Health' : 'Catalog Services'}</div>
          <div class="kpi-val">${k.total_products} items</div>
          <div class="kpi-foot">${k.low_stock_count > 0 ? `${k.low_stock_count} low-stock alert(s)` : 'Stock levels healthy'} · ${WFV.money(k.inventory_value, sym)}</div>
        </div>
      </section>

      <section class="grid-2-asym">
        <div class="panel ivory">
          <div class="panel-head">
            <h3>Daily Sales Curve</h3>
            <span class="pill pill-forest">Last 14 days</span>
          </div>
          <div id="chart-daily-sales"></div>
        </div>

        <div class="panel sage">
          <div class="panel-head">
            <h3>${features.batch_expiry ? 'Low Stock & Expiry' : 'Low-Stock Alerts'}</h3>
            <button class="btn btn-outline btn-sm" data-goto="${features.reordering ? 'reorder' : 'inventory'}" type="button">Manage</button>
          </div>
          ${dash.low_stock_items.length
            ? dash.low_stock_items.map((item) => {
                const pct = Math.min(100, Math.round((item.stock_qty / Math.max(1, item.reorder_level * 1.5)) * 100));
                return `<div class="stock-item">
                  <div class="stock-item-top">
                    <span>${WFV.esc(item.name)}</span>
                    <span class="pill pill-coral">${item.stock_qty} ${WFV.esc(item.unit)}</span>
                  </div>
                  <div class="meter"><div class="meter-fill" style="width:${pct}%"></div></div>
                  <div class="muted" style="font-size:11.5px;">Reorder level: ${item.reorder_level} ${WFV.esc(item.unit)}</div>
                </div>`;
              }).join('')
            : '<div class="empty-state"><div class="empty-icon">🌿</div><h4>All stocked up</h4><p>No items are below reorder level right now.</p></div>'}
        </div>
      </section>

      <section class="grid-2-asym">
        <div class="panel ivory">
          <div class="panel-head">
            <h3>Recent Transactions</h3>
            <div style="display:flex;gap:8px;">
              <button id="undo-last-btn" class="btn btn-outline btn-sm" type="button">↶ Undo Last</button>
              <button class="btn btn-forest btn-sm" data-goto="sales" type="button">View All</button>
            </div>
          </div>
          ${this._renderTxTable(dash.recent_transactions.slice(0, 7))}
        </div>

        <div class="panel ivory">
          <div class="panel-head">
            <h3>Business Activity</h3>
            <span class="pill pill-muted">Audit Trail</span>
          </div>
          <div class="timeline">
            ${dash.activity_timeline.slice(0, 6).map((ev) => `
              <div class="tl-row">
                <div class="tl-dot ${ev.source === 'voice' ? 'voice' : ''}">${ev.source === 'voice' ? '🎙' : '•'}</div>
                <div class="tl-body">
                  <div class="tl-title">${WFV.esc(ev.summary)}</div>
                  <div class="tl-meta">${WFV.esc(ev.source.toUpperCase())} · ${WFV.shortDate(ev.created_at)}</div>
                </div>
              </div>
            `).join('') || '<div class="muted">No activity yet.</div>'}
          </div>
        </div>
      </section>
    `;

    WFV.charts.renderAreaSalesChart(document.getElementById('chart-daily-sales'), dash.charts.daily_sales, sym, false);
    this._bindCommonLinks(root);
  },

  _renderTxTable(items) {
    const sym = this.sym();
    if (!items || !items.length) {
      return '<div class="empty-state"><div class="empty-icon">🧾</div><h4>No transactions yet</h4><p>Speak a sale or click Quick Entry to record your first transaction.</p></div>';
    }
    const badgeClass = (t) => ({
      sale: 'pill-lime',
      dairy_supply: 'pill-forest',
      payment: 'pill-success',
      purchase: 'pill-warn',
      expense: 'pill-coral',
      inventory_adjust: 'pill-forest',
      service_invoice: 'pill-lime',
    }[t] || 'pill-muted');

    return `<div class="table-wrap"><table class="ledger">
      <thead><tr><th>Date</th><th>Type</th><th>Description</th><th>Source</th><th style="text-align:right;">Amount</th></tr></thead>
      <tbody>
        ${items.map((tx) => `
          <tr class="${tx.status === 'voided' ? 'voided' : ''}">
            <td class="mono">${WFV.esc(tx.tx_date)}</td>
            <td><span class="pill ${badgeClass(tx.tx_type)}">${WFV.esc(tx.tx_type.replace('_', ' '))}</span></td>
            <td>
              <div style="font-weight:600;">${WFV.esc(tx.description)}</div>
              ${tx.customer_name ? `<div class="muted" style="font-size:11.5px;">${WFV.esc(tx.customer_name)} · ${WFV.esc(tx.payment_method)}</div>` : ''}
            </td>
            <td><span class="pill ${tx.source === 'voice' ? 'pill-coral' : 'pill-muted'}">${tx.source === 'voice' ? '🎙 voice' : WFV.esc(tx.source)}</span></td>
            <td class="mono" style="text-align:right;font-weight:700;">${WFV.money(tx.amount, sym)}</td>
          </tr>`).join('')}
      </tbody>
    </table></div>`;
  },

  renderSales(root, items) {
    const features = (WFV.state.activeBusiness && WFV.state.activeBusiness.module_config && WFV.state.activeBusiness.module_config.features) || {};
    const chips = ['all', 'sale', 'payment', 'expense'];
    if (features.inventory) chips.push('purchase', 'inventory_adjust');
    if (features.dairy_supply) chips.push('dairy_supply');
    root.innerHTML = `
      <div class="toolbar-row">
        <div class="filter-chips">
          ${chips
            .map((t) => `<button class="chip-btn ${(WFV.state.txFilter || 'all') === t ? 'active' : ''}" data-tx-filter="${t}" type="button">${t.replace('_', ' ')}</button>`)
            .join('')}
        </div>
        <div style="display:flex;gap:8px;">
          <button id="undo-last-btn" class="btn btn-outline btn-sm" type="button">↶ Undo Last</button>
          <button id="new-tx-btn" class="btn btn-coral btn-sm" type="button">+ Record Entry</button>
        </div>
      </div>
      <div class="panel ivory">
        ${this._renderTxTable(items)}
      </div>`;

    root.querySelectorAll('[data-tx-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        WFV.state.txFilter = btn.getAttribute('data-tx-filter');
        WFV.app.switchView('sales');
      });
    });
    const newBtn = root.querySelector('#new-tx-btn');
    if (newBtn) newBtn.addEventListener('click', () => WFV.app.openQuickEntryModal());
    this._bindCommonLinks(root);
  },

  renderInventory(root, items) {
    const sym = this.sym();
    const features = (WFV.state.activeBusiness.module_config && WFV.state.activeBusiness.module_config.features) || {};
    root.innerHTML = `
      <div class="toolbar-row">
        <div class="muted">Manage products, units, pricing, and automatic low-stock thresholds.</div>
        <button id="add-product-btn" class="btn btn-forest btn-sm" type="button">+ Add Product</button>
      </div>
      <div class="panel ivory">
        ${items.length ? `<div class="table-wrap"><table class="ledger">
          <thead><tr><th>Item</th><th>Category</th>${features.batch_expiry ? '<th>Batch / Expiry</th>' : ''}<th>Price</th><th>Stock Level</th><th>Status</th><th></th></tr></thead>
          <tbody>
            ${items.map((p) => {
              const low = !p.is_service && Number(p.stock_qty) <= Number(p.reorder_level);
              return `<tr>
                <td><div style="font-weight:700;">${WFV.esc(p.name)}</div><div class="muted" style="font-size:11.5px;">${WFV.esc(p.sku || '—')}</div></td>
                <td><span class="pill pill-forest">${WFV.esc(p.category)}</span></td>
                ${features.batch_expiry ? `<td class="mono" style="font-size:12px;">${WFV.esc(p.batch_number || '—')}<div class="muted">${WFV.esc(p.expiry_date || '')}</div></td>` : ''}
                <td class="mono">${WFV.money(p.unit_price, sym)} / ${WFV.esc(p.unit)}</td>
                <td class="mono" style="font-weight:700;">${p.is_service ? 'Service' : `${p.stock_qty} ${WFV.esc(p.unit)}`}</td>
                <td><span class="pill ${low ? 'pill-coral' : 'pill-lime'}">${low ? 'Low Stock' : 'Healthy'}</span></td>
                <td style="text-align:right;">
                  <div style="display:flex;gap:6px;justify-content:flex-end;flex-wrap:wrap;">
                    <button class="btn btn-outline btn-sm" data-restock-id="${p.id}" data-restock-name="${WFV.esc(p.name)}" type="button">+ Stock</button>
                    <button class="btn btn-danger btn-sm" data-archive-prod="${p.id}" data-archive-name="${WFV.esc(p.name)}" data-archive-stock="${WFV.esc(p.is_service ? 'service' : `${p.stock_qty} ${p.unit}`)}" type="button">Archive</button>
                  </div>
                </td>
              </tr>`;
            }).join('')}
          </tbody>
        </table></div>` : '<div class="empty-state"><div class="empty-icon">📦</div><h4>No products yet</h4><p>Add your first product or speak: "Add 20 boxes to inventory".</p></div>'}
      </div>`;

    root.querySelector('#add-product-btn').addEventListener('click', () => WFV.app.openProductModal());
    root.querySelectorAll('[data-restock-id]').forEach((b) => {
      b.addEventListener('click', () => WFV.app.openQuickEntryModal({
        tx_type: 'inventory_adjust',
        product_id: b.getAttribute('data-restock-id'),
      }));
    });
    root.querySelectorAll('[data-archive-prod]').forEach((b) => {
      b.addEventListener('click', async () => {
        const name = b.getAttribute('data-archive-name');
        const id = b.getAttribute('data-archive-prod');
        const stock = b.getAttribute('data-archive-stock');
        if (!confirm(`Archive "${name}" (remaining stock: ${stock})? Historical sales will be preserved.`)) return;
        try {
          await WFV.api.delete(`/api/businesses/${WFV.state.activeBusiness.id}/products/${id}?confirm=true`);
          WFV.toast(`Archived ${name}.`);
          WFV.app.switchView('inventory');
        } catch (err) {
          WFV.toast(err.message, 'error');
        }
      });
    });
  },

  renderCustomers(root, items) {
    const sym = this.sym();
    const isDairy = WFV.state.activeBusiness.business_type === 'dairy';
    root.innerHTML = `
      <div class="toolbar-row">
        <div class="muted">Customer accounts, live credit balances, and quick payment recording.</div>
        <button id="add-customer-btn" class="btn btn-forest btn-sm" type="button">+ Add Customer</button>
      </div>
      <div class="panel ivory">
        ${items.length ? `<div class="table-wrap"><table class="ledger">
          <thead><tr><th>Customer</th><th>Phone</th>${isDairy ? '<th>Daily Supply</th>' : ''}<th>Balance Due</th><th></th></tr></thead>
          <tbody>
            ${items.map((c) => `<tr>
              <td><div style="font-weight:700;">${WFV.esc(c.name)}</div><div class="muted" style="font-size:11.5px;">${WFV.esc(c.address || c.notes || '')}</div></td>
              <td class="mono">${WFV.esc(c.phone || '—')}</td>
              ${isDairy ? `<td>${c.daily_supply_item ? `${c.daily_supply_qty} L ${WFV.esc(c.daily_supply_item)}` : '—'}</td>` : ''}
              <td class="mono"><span class="pill ${c.balance_due > 0 ? 'pill-coral' : 'pill-success'}">${WFV.money(c.balance_due, sym)}</span></td>
              <td style="text-align:right;">
                <div style="display:flex;gap:6px;justify-content:flex-end;flex-wrap:wrap;">
                  ${c.balance_due > 0 ? `<button class="btn btn-lime btn-sm" data-pay-cust="${c.id}" type="button">Record Payment</button>` : ''}
                  <button class="btn btn-danger btn-sm" data-del-cust="${c.id}" data-del-name="${WFV.esc(c.name)}" type="button">Remove</button>
                </div>
              </td>
            </tr>`).join('')}
          </tbody>
        </table></div>` : '<div class="empty-state"><div class="empty-icon">👥</div><h4>No customers added</h4><p>Add customers to track credit balances and payments effortlessly.</p></div>'}
      </div>`;

    root.querySelector('#add-customer-btn').addEventListener('click', () => WFV.app.openCustomerModal());
    root.querySelectorAll('[data-pay-cust]').forEach((b) => {
      b.addEventListener('click', () => WFV.app.openQuickEntryModal({
        tx_type: 'payment',
        customer_id: b.getAttribute('data-pay-cust'),
      }));
    });
    root.querySelectorAll('[data-del-cust]').forEach((b) => {
      b.addEventListener('click', async () => {
        const name = b.getAttribute('data-del-name');
        const id = b.getAttribute('data-del-cust');
        if (!confirm(`Confirm deletion: remove ${name} from active customers?`)) return;
        try {
          await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/customers/${id}/delete`, { confirm: true });
          WFV.toast(`Removed ${name}.`);
          WFV.app.switchView('customers');
        } catch (err) {
          WFV.toast(err.message, 'error');
        }
      });
    });
  },

  renderDairy(root, data) {
    const sym = this.sym();
    root.innerHTML = `
      <div class="toolbar-row">
        <div>
          <strong>Billing Month: <span class="mono">${WFV.esc(data.month)}</span></strong>
          <div class="muted" style="font-size:12.5px;">Daily milk supply updates monthly bills and inventory automatically.</div>
        </div>
        <button id="log-supply-btn" class="btn btn-coral btn-sm" type="button">+ Log Daily Supply</button>
      </div>
      <section class="grid-2-even">
        <div class="panel sage">
          <div class="panel-head"><h3>Monthly Customer Accounts</h3></div>
          <div class="table-wrap"><table class="ledger">
            <thead><tr><th>Customer</th><th>Deliveries</th><th>Total Qty</th><th>Month Bill</th><th>Balance Due</th></tr></thead>
            <tbody>
              ${data.monthly_accounts.map((a) => `<tr>
                <td style="font-weight:700;">${WFV.esc(a.customer_name)}</td>
                <td class="mono">${a.deliveries}</td>
                <td class="mono">${Number(a.total_qty).toFixed(1)} L</td>
                <td class="mono">${WFV.money(a.monthly_bill, sym)}</td>
                <td><span class="pill ${a.balance_due > 0 ? 'pill-coral' : 'pill-success'}">${WFV.money(a.balance_due, sym)}</span></td>
              </tr>`).join('')}
            </tbody>
          </table></div>
        </div>
        <div class="panel ivory">
          <div class="panel-head"><h3>Recent Daily Deliveries</h3></div>
          <div class="table-wrap"><table class="ledger">
            <thead><tr><th>Date</th><th>Customer</th><th>Item</th><th>Amount</th></tr></thead>
            <tbody>
              ${data.supplies.slice(0, 14).map((s) => `<tr>
                <td class="mono">${WFV.esc(s.supply_date)}</td>
                <td style="font-weight:600;">${WFV.esc(s.customer_name)}</td>
                <td>${s.quantity} ${WFV.esc(s.unit)} ${WFV.esc(s.product_name)}</td>
                <td class="mono">${WFV.money(s.total_amount, sym)}</td>
              </tr>`).join('')}
            </tbody>
          </table></div>
        </div>
      </section>`;

    root.querySelector('#log-supply-btn').addEventListener('click', () => WFV.app.openDairySupplyModal());
  },

  renderBookings(root, items, tasks = null, taskError = '') {
    const sym = this.sym();
    root.innerHTML = `
      <div class="toolbar-row">
        <div class="muted">Schedule client appointments, tasks, and service invoices.</div>
        <button id="add-booking-btn" class="btn btn-coral btn-sm" type="button">+ New Booking</button>
      </div>
      <div class="panel ivory">
        ${items.length ? `<div class="table-wrap"><table class="ledger">
          <thead><tr><th>Date / Time</th><th>Client</th><th>Service</th><th>Amount</th><th>Status</th></tr></thead>
          <tbody>${items.map((b) => `<tr>
            <td class="mono">${WFV.esc(b.scheduled_date)} ${WFV.esc(b.scheduled_time)}</td>
            <td style="font-weight:700;">${WFV.esc(b.client_name)}</td>
            <td>${WFV.esc(b.service_name)}</td>
            <td class="mono">${WFV.money(b.amount, sym)}</td>
            <td><span class="pill pill-lime">${WFV.esc(b.status)}</span></td>
          </tr>`).join('')}</tbody>
        </table></div>` : '<div class="empty-state"><div class="empty-icon">📅</div><h4>No bookings scheduled</h4><p>Create your first client booking to get started.</p></div>'}
      </div>
      <div id="embedded-tasks-root" style="margin-top:18px;"></div>`;
    root.querySelector('#add-booking-btn').addEventListener('click', () => WFV.app.openBookingModal());
    if (Array.isArray(tasks) || taskError) {
      this.renderTasks(root.querySelector('#embedded-tasks-root'), tasks || [], { embedded: true, error: taskError });
    }
  },

  renderTasks(root, items, opts = {}) {
    if (!root) return;
    const filter = WFV.state.tasksFilter || 'all';
    const allItems = Array.isArray(items) ? items : [];
    const pendingItems = allItems.filter((t) => t.status === 'pending');
    const completedItems = allItems.filter((t) => t.status === 'completed');
    const visible = filter === 'pending' ? pendingItems : filter === 'completed' ? completedItems : allItems;

    root.innerHTML = `
      <div class="toolbar-row" style="flex-wrap:wrap;gap:10px;">
        <div class="filter-chips">
          ${[
            ['all', `All (${allItems.length})`],
            ['pending', `Pending (${pendingItems.length})`],
            ['completed', `Completed (${completedItems.length})`],
          ].map(([k, lbl]) => `<button class="chip-btn ${filter === k ? 'active' : ''}" data-task-filter="${k}" type="button">${WFV.esc(lbl)}</button>`).join('')}
        </div>
        <button id="refresh-tasks-btn" class="btn btn-outline btn-sm" type="button">↻ Refresh</button>
      </div>
      <div class="panel ivory" style="margin-bottom:14px;">
        <div class="panel-head"><h3>${opts.embedded ? 'Tasks' : 'Add Task'}</h3><span class="pill pill-forest">${pendingItems.length} pending</span></div>
        <form id="create-task-form" style="display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;">
          <label class="field" style="flex:2;min-width:190px;margin:0;">
            <span>Task Title</span>
            <input type="text" name="title" maxlength="200" required placeholder="e.g. Call supplier about Friday delivery" />
          </label>
          <label class="field" style="flex:2;min-width:190px;margin:0;">
            <span>Description (optional)</span>
            <input type="text" name="description" maxlength="1000" placeholder="Optional details" />
          </label>
          <button id="create-task-submit" class="btn btn-coral btn-sm" type="submit" style="height:40px;">+ Add Task</button>
        </form>
        <div id="tasks-form-error" class="form-error hidden" style="margin-top:8px;"></div>
      </div>
      <div class="panel ivory">
        ${opts.error ? `<div class="form-error" style="margin-bottom:10px;">${WFV.esc(opts.error)}</div>` : ''}
        ${visible.length ? `<div class="table-wrap"><table class="ledger">
          <thead><tr><th>Task</th><th>Status</th><th>Updated</th><th style="text-align:right;">Action</th></tr></thead>
          <tbody>
            ${visible.map((t) => `<tr>
              <td>
                <div style="font-weight:700;${t.status === 'completed' ? 'text-decoration:line-through;opacity:0.68;' : ''}">${WFV.esc(t.title)}</div>
                ${t.description ? `<div class="muted" style="font-size:12px;">${WFV.esc(t.description)}</div>` : ''}
              </td>
              <td><span class="pill ${t.status === 'completed' ? 'pill-success' : 'pill-warn'}">${WFV.esc(t.status)}</span></td>
              <td class="mono muted" style="font-size:12px;">${WFV.esc(WFV.shortDate(t.completed_at || t.updated_at || t.created_at))}</td>
              <td style="text-align:right;">
                ${t.status === 'pending'
                  ? `<button class="btn btn-lime btn-sm" data-task-complete="${t.id}" type="button">Mark Done</button>`
                  : `<button class="btn btn-outline btn-sm" data-task-reopen="${t.id}" type="button">Reopen</button>`}
              </td>
            </tr>`).join('')}
          </tbody>
        </table></div>` : `<div class="empty-state"><div class="empty-icon">✓</div><h4>No ${filter === 'all' ? '' : WFV.esc(filter) + ' '}tasks yet</h4><p>Add a task above or say "Create a task to call my supplier".</p></div>`}
      </div>`;

    const refreshCurrent = async () => {
      if (opts.embedded) {
        await WFV.app.switchView('bookings', true);
      } else {
        await WFV.app.switchView('tasks', true);
      }
    };

    root.querySelectorAll('[data-task-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        WFV.state.tasksFilter = btn.getAttribute('data-task-filter');
        this.renderTasks(root, allItems, opts);
      });
    });

    root.querySelector('#refresh-tasks-btn').addEventListener('click', async (e) => {
      e.currentTarget.disabled = true;
      await refreshCurrent();
    });

    const form = root.querySelector('#create-task-form');
    const errEl = root.querySelector('#tasks-form-error');
    const submitBtn = root.querySelector('#create-task-submit');
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      errEl.classList.add('hidden');
      const title = (form.title.value || '').trim();
      const description = (form.description.value || '').trim();
      if (!title) {
        errEl.textContent = 'Please enter a task title.';
        errEl.classList.remove('hidden');
        return;
      }
      submitBtn.disabled = true;
      try {
        await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/tasks`, { title, description });
        WFV.toast('Task added.');
        await refreshCurrent();
      } catch (err) {
        errEl.textContent = err.message || 'Could not create task.';
        errEl.classList.remove('hidden');
        WFV.toast(err.message || 'Could not create task.', 'error');
        submitBtn.disabled = false;
      }
    });

    root.querySelectorAll('[data-task-complete]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const tid = Number(btn.getAttribute('data-task-complete'));
        btn.disabled = true;
        try {
          await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/tasks/${tid}/complete`);
          WFV.toast('Task marked completed.');
          await refreshCurrent();
        } catch (err) {
          WFV.toast(err.message || 'Could not complete task.', 'error');
          btn.disabled = false;
        }
      });
    });

    root.querySelectorAll('[data-task-reopen]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const tid = Number(btn.getAttribute('data-task-reopen'));
        btn.disabled = true;
        try {
          await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/tasks/${tid}/reopen`);
          WFV.toast('Task reopened.');
          await refreshCurrent();
        } catch (err) {
          WFV.toast(err.message || 'Could not reopen task.', 'error');
          btn.disabled = false;
        }
      });
    });
  },

  renderReorder(root, items) {
    const sym = this.sym();
    const totalEst = items.filter((i) => i.status !== 'dismissed' && i.status !== 'received').reduce((s, i) => s + Number(i.estimated_cost || 0), 0);
    root.innerHTML = `
      <div class="toolbar-row">
        <div>
          <strong>Estimated Restock Budget: <span class="mono">${WFV.money(totalEst, sym)}</span></strong>
          <div class="muted" style="font-size:12.5px;">Automatically refreshed when inventory drops below reorder thresholds.</div>
        </div>
        <button id="gen-reorder-btn" class="btn btn-forest btn-sm" type="button">↻ Refresh Reorder List</button>
      </div>
      <div class="panel ivory">
        ${items.length ? `<div class="table-wrap"><table class="ledger">
          <thead><tr><th>Product</th><th>Current</th><th>Suggested</th><th>Est. Cost</th><th>Status</th><th>Action</th></tr></thead>
          <tbody>
            ${items.map((r) => `<tr>
              <td><div style="font-weight:700;">${WFV.esc(r.product_name)}</div><div class="muted" style="font-size:11.5px;">${WFV.esc(r.supplier_name || 'Preferred supplier')}</div></td>
              <td class="mono">${r.current_qty} ${WFV.esc(r.unit)}</td>
              <td class="mono" style="font-weight:700;">${r.suggested_qty} ${WFV.esc(r.unit)}</td>
              <td class="mono">${WFV.money(r.estimated_cost, sym)}</td>
              <td><span class="pill ${r.status === 'open' ? 'pill-coral' : r.status === 'ordered' ? 'pill-warn' : 'pill-success'}">${WFV.esc(r.status)}</span></td>
              <td>
                ${r.status === 'open' ? `<button class="btn btn-lime btn-sm" data-reorder-id="${r.id}" data-status="ordered" type="button">Mark Ordered</button>` : ''}
                ${r.status === 'ordered' ? `<button class="btn btn-outline btn-sm" data-reorder-id="${r.id}" data-status="received" type="button">Received</button>` : ''}
              </td>
            </tr>`).join('')}
          </tbody>
        </table></div>` : '<div class="empty-state"><div class="empty-icon">✅</div><h4>Nothing to reorder</h4><p>Say "Prepare my reorder list" or click refresh anytime.</p></div>'}
      </div>`;

    root.querySelector('#gen-reorder-btn').addEventListener('click', async () => {
      await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/reorder/generate`);
      WFV.toast('Reorder list refreshed.');
      WFV.app.switchView('reorder');
    });
    root.querySelectorAll('[data-reorder-id]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        await WFV.api.patch(`/api/businesses/${WFV.state.activeBusiness.id}/reorder/${btn.getAttribute('data-reorder-id')}`, {
          status: btn.getAttribute('data-status'),
        });
        WFV.toast('Reorder status updated.');
        WFV.app.switchView('reorder');
      });
    });
  },

  renderReports(root, dash) {
    const sym = this.sym();
    const k = dash.kpis;
    root.innerHTML = `
      <section class="grid-2-even">
        <div class="panel dark">
          <div class="panel-head"><h3>Daily Sales Trend</h3><span class="pill pill-lime">14 Days</span></div>
          <div id="rep-daily"></div>
        </div>
        <div class="panel ivory">
          <div class="panel-head"><h3>Weekly Revenue Comparison</h3><span class="pill pill-forest">4 Weeks</span></div>
          <div id="rep-weekly"></div>
        </div>
      </section>
      <section class="grid-2-even">
        <div class="panel ivory">
          <div class="panel-head"><h3>Inventory Distribution</h3><span class="pill pill-muted">By Category</span></div>
          <div id="rep-inv"></div>
        </div>
        <div class="panel ivory">
          <div class="panel-head"><h3>Expense &amp; Purchase Breakdown</h3><span class="pill pill-coral">${WFV.money(k.month_expenses, sym)} mo.</span></div>
          <div id="rep-exp"></div>
        </div>
      </section>
      <div class="panel sage">
        <div class="panel-head"><h3>Top Outstanding Customer Dues</h3></div>
        ${dash.charts.top_dues.length ? dash.charts.top_dues.map((c) => `
          <div class="stock-item">
            <div class="stock-item-top">
              <span>${WFV.esc(c.name)}</span>
              <span class="pill pill-coral mono">${WFV.money(c.balance_due, sym)}</span>
            </div>
            <div class="meter"><div class="meter-fill" style="width:${Math.min(100, (c.balance_due / Math.max(1, k.outstanding_balances)) * 100)}%"></div></div>
          </div>`).join('') : '<div class="muted">Zero outstanding dues right now!</div>'}
      </div>`;

    WFV.charts.renderAreaSalesChart(document.getElementById('rep-daily'), dash.charts.daily_sales, sym, true);
    WFV.charts.renderWeeklyBars(document.getElementById('rep-weekly'), dash.charts.weekly_revenue, sym);
    WFV.charts.renderDonut(document.getElementById('rep-inv'), dash.charts.inventory_distribution, 'value', 'category', sym);
    WFV.charts.renderDonut(document.getElementById('rep-exp'), dash.charts.expense_breakdown, 'amount', 'category', sym);
  },

  renderActivity(root, items) {
    root.innerHTML = `
      <div class="panel ivory">
        <div class="panel-head"><h3>Complete Audit Trail</h3><span class="pill pill-forest">${items.length} entries</span></div>
        <div class="timeline">
          ${items.map((ev) => `
            <div class="tl-row">
              <div class="tl-dot ${ev.source === 'voice' ? 'voice' : ''}">${ev.source === 'voice' ? '🎙' : '•'}</div>
              <div class="tl-body">
                <div class="tl-title">${WFV.esc(ev.summary)}</div>
                <div class="tl-meta">${WFV.esc(ev.action)} · ${WFV.esc(ev.entity_type)} #${ev.entity_id || '—'} · Source: ${WFV.esc(ev.source)} · ${WFV.esc(ev.created_at)}</div>
              </div>
            </div>`).join('') || '<div class="muted">No audit events recorded yet.</div>'}
        </div>
      </div>`;
  },

  _bindCommonLinks(root) {
    root.querySelectorAll('[data-goto]').forEach((b) => {
      b.addEventListener('click', () => WFV.app.switchView(b.getAttribute('data-goto')));
    });
    root.querySelectorAll('[data-voice-run]').forEach((b) => {
      b.addEventListener('click', () => {
        WFV.voice.togglePanel(true);
        WFV.voice.sendCommand(b.getAttribute('data-voice-run'), 'text');
      });
    });
    const undoBtn = root.querySelector('#undo-last-btn');
    if (undoBtn) {
      undoBtn.addEventListener('click', async () => {
        try {
          const res = await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/transactions/undo`);
          WFV.toast(`Undid: ${res.reverted.description}`);
          WFV.app.refreshActiveData();
        } catch (err) {
          WFV.toast(err.message, 'error');
        }
      });
    }
  },
};

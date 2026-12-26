/* Main WorkFlow Voice SPA controller: auth, wizard, navigation, modals, multi-business */
window.WFV = window.WFV || {};

WFV.state = {
  user: null,
  businesses: [],
  activeBusiness: null,
  catalog: null,
  currentView: 'overview',
  viewHistory: [],
  showWelcomeVoice: false,
  txFilter: 'all',
  tasksFilter: 'all',
  wizardStep: 1,
  wizardType: 'retail',
  wizardProducts: [],
  wizardCustomers: [],
  cachedProducts: [],
  cachedCustomers: [],
};

const NAV_ICONS = {
  grid: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></svg>',
  receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><path d="M8 7h8M8 11h8M8 15h5"/></svg>',
  box: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m7.5 4.27 9 5.15"/><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5M12 22V12"/></svg>',
  users: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
  refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M3 21v-5h5"/></svg>',
  chart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg>',
  history: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/></svg>',
  droplet: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/></svg>',
  calendar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>',
  check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>',
};

WFV.app = {
  async boot() {
    WFV.voice.init();
    this.bindAuthEvents();
    this.bindShellEvents();
    this.bindWizardEvents();
    this.bindModalEvents();

    try {
      const cat = await WFV.api.get('/api/businesses/catalog');
      WFV.state.catalog = cat;
    } catch {
      WFV.state.catalog = { modules: {}, currencies: { INR: '₹' } };
    }

    try {
      const me = await WFV.api.get('/api/auth/me');
      this.enterAuthenticated(me);
    } catch {
      this.showScreen('auth');
    }
  },

  showScreen(name) {
    document.getElementById('auth-screen').classList.toggle('hidden', name !== 'auth');
    document.getElementById('wizard-screen').classList.toggle('hidden', name !== 'wizard');
    document.getElementById('app-shell').classList.toggle('hidden', name !== 'app');
  },

  enterAuthenticated(payload) {
    WFV.state.user = payload.user;
    WFV.state.businesses = payload.businesses || [];
    const active = WFV.state.businesses.find((b) => b.id === payload.user.active_business_id) || WFV.state.businesses[0];
    WFV.state.activeBusiness = active || null;

    if (!active || !active.setup_completed || payload.needs_setup) {
      this.openWizardForBusiness(active);
      return;
    }

    this.showScreen('app');
    WFV.state.showWelcomeVoice = true;
    WFV.state.viewHistory = [];
    WFV.state.txFilter = 'all';
    WFV.state.tasksFilter = 'all';
    WFV.voice.stopContinuousMode(false);
    WFV.voice.resetSessionContext();
    this.renderSidebar();
    WFV.voice.loadProviderConfig();
    WFV.voice.loadHistory();
    this.switchView('overview', true);
  },

  bindAuthEvents() {
    document.querySelectorAll('.auth-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        const target = tab.getAttribute('data-auth-tab');
        document.querySelectorAll('.auth-tab').forEach((t) => t.classList.toggle('active', t === tab));
        document.getElementById('login-form').classList.toggle('hidden', target !== 'login');
        document.getElementById('signup-form').classList.toggle('hidden', target !== 'signup');
        document.getElementById('forgot-form').classList.add('hidden');
      });
    });

    document.getElementById('fill-demo-btn').addEventListener('click', () => {
      const f = document.getElementById('login-form');
      f.identifier.value = 'ananya@workflowvoice.in';
      f.password.value = 'Demo@2026';
      document.querySelector('[data-auth-tab="login"]').click();
      WFV.toast('Demo credentials filled — click Sign In!');
    });

    document.getElementById('open-forgot-btn').addEventListener('click', () => {
      document.getElementById('login-form').classList.add('hidden');
      document.getElementById('signup-form').classList.add('hidden');
      document.getElementById('forgot-form').classList.remove('hidden');
    });

    document.getElementById('back-login-btn').addEventListener('click', () => {
      document.getElementById('forgot-form').classList.add('hidden');
      document.getElementById('login-form').classList.remove('hidden');
    });

    document.getElementById('login-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const errEl = document.getElementById('login-error');
      errEl.classList.add('hidden');
      const fd = new FormData(e.target);
      try {
        const data = await WFV.api.post('/api/auth/login', {
          identifier: fd.get('identifier'),
          password: fd.get('password'),
          remember_me: Boolean(fd.get('remember_me')),
        });
        this.enterAuthenticated(data);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove('hidden');
      }
    });

    document.getElementById('signup-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const errEl = document.getElementById('signup-error');
      errEl.classList.add('hidden');
      const fd = new FormData(e.target);
      try {
        const data = await WFV.api.post('/api/auth/signup', {
          full_name: fd.get('full_name'),
          business_name: fd.get('business_name'),
          email: fd.get('email'),
          phone: fd.get('phone'),
          business_type: fd.get('business_type'),
          password: fd.get('password'),
          confirm_password: fd.get('confirm_password'),
        });
        this.enterAuthenticated(data);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove('hidden');
      }
    });

    document.getElementById('forgot-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const f = e.target;
      const msgEl = document.getElementById('forgot-message');
      const resetFields = document.getElementById('reset-fields');
      const submitBtn = document.getElementById('forgot-submit-btn');

      if (!resetFields.classList.contains('hidden')) {
        try {
          const res = await WFV.api.post('/api/auth/reset-password', {
            token: f.token.value.trim(),
            new_password: f.new_password.value,
            confirm_password: f.confirm_password.value,
          });
          WFV.toast(res.message);
          resetFields.classList.add('hidden');
          f.classList.add('hidden');
          document.getElementById('login-form').classList.remove('hidden');
        } catch (err) {
          msgEl.textContent = err.message;
          msgEl.classList.remove('hidden');
        }
        return;
      }

      try {
        const res = await WFV.api.post('/api/auth/forgot-password', { identifier: f.identifier.value.trim() });
        msgEl.textContent = res.prototype_reset_token
          ? `${res.message} Token: ${res.prototype_reset_token}`
          : res.message;
        msgEl.classList.remove('hidden');
        if (res.prototype_reset_token) {
          f.token.value = res.prototype_reset_token;
          resetFields.classList.remove('hidden');
          submitBtn.textContent = 'Update Password';
        }
      } catch (err) {
        msgEl.textContent = err.message;
        msgEl.classList.remove('hidden');
      }
    });
  },

  openWizardForBusiness(biz) {
    WFV.state.activeBusiness = biz;
    WFV.state.wizardStep = 1;
    WFV.state.wizardType = (biz && biz.business_type) || 'retail';
    const form = document.getElementById('wizard-form');
    form.name.value = (biz && biz.name) || '';
    form.currency.value = (biz && biz.currency) || 'INR';
    form.preferred_language.value = (biz && biz.preferred_language) || 'en-IN';
    form.address.value = (biz && biz.address) || '';
    this.renderWizardTypeGrid();
    this.seedWizardStarters(WFV.state.wizardType);
    this.updateWizardStepUI();
    this.showScreen('wizard');
  },

  renderWizardTypeGrid() {
    const grid = document.getElementById('wiz-type-grid');
    const mods = (WFV.state.catalog && WFV.state.catalog.modules) || {};
    grid.innerHTML = Object.entries(mods).map(([key, m]) => `
      <button type="button" class="wiz-type-card ${WFV.state.wizardType === key ? 'selected' : ''}" data-wtype="${key}">
        <div class="wt-title">${WFV.esc(m.label)}</div>
        <div class="wt-sub">${WFV.esc(m.subtitle.slice(0, 44))}…</div>
      </button>`).join('');
    grid.querySelectorAll('[data-wtype]').forEach((btn) => {
      btn.addEventListener('click', () => {
        WFV.state.wizardType = btn.getAttribute('data-wtype');
        this.renderWizardTypeGrid();
        this.seedWizardStarters(WFV.state.wizardType);
      });
    });
  },

  seedWizardStarters(type) {
    const mod = WFV.state.catalog && WFV.state.catalog.modules && WFV.state.catalog.modules[type];
    WFV.state.wizardProducts = mod ? mod.starter_products.map((p) => ({ ...p })) : [];
    WFV.state.wizardCustomers = [];
    this.renderWizardProducts();
    this.renderWizardCustomers();
  },

  renderWizardProducts() {
    const el = document.getElementById('wiz-products-list');
    el.innerHTML = WFV.state.wizardProducts.map((p, i) => `
      <div class="wiz-item-row">
        <input value="${WFV.esc(p.name)}" placeholder="Item name" data-wp="${i}" data-k="name" />
        <input value="${WFV.esc(p.unit)}" placeholder="Unit" data-wp="${i}" data-k="unit" />
        <input type="number" value="${p.unit_price}" placeholder="Price" data-wp="${i}" data-k="unit_price" />
        <input type="number" value="${p.stock_qty}" placeholder="Qty" data-wp="${i}" data-k="stock_qty" />
        <button type="button" class="icon-btn" data-wp-del="${i}">✕</button>
      </div>`).join('');
    el.querySelectorAll('[data-wp]').forEach((inp) => {
      inp.addEventListener('input', () => {
        const i = Number(inp.getAttribute('data-wp'));
        const k = inp.getAttribute('data-k');
        WFV.state.wizardProducts[i][k] = k === 'unit_price' || k === 'stock_qty' ? Number(inp.value || 0) : inp.value;
      });
    });
    el.querySelectorAll('[data-wp-del]').forEach((btn) => {
      btn.addEventListener('click', () => {
        WFV.state.wizardProducts.splice(Number(btn.getAttribute('data-wp-del')), 1);
        this.renderWizardProducts();
      });
    });
  },

  renderWizardCustomers() {
    const el = document.getElementById('wiz-customers-list');
    el.innerHTML = WFV.state.wizardCustomers.map((c, i) => `
      <div class="wiz-item-row">
        <input value="${WFV.esc(c.name)}" placeholder="Customer name" data-wc="${i}" data-k="name" />
        <input value="${WFV.esc(c.phone)}" placeholder="Phone" data-wc="${i}" data-k="phone" />
        <input type="number" value="${c.balance_due}" placeholder="Opening due" data-wc="${i}" data-k="balance_due" />
        <span class="muted" style="font-size:12px;">Optional</span>
        <button type="button" class="icon-btn" data-wc-del="${i}">✕</button>
      </div>`).join('');
    el.querySelectorAll('[data-wc]').forEach((inp) => {
      inp.addEventListener('input', () => {
        const i = Number(inp.getAttribute('data-wc'));
        const k = inp.getAttribute('data-k');
        WFV.state.wizardCustomers[i][k] = k === 'balance_due' ? Number(inp.value || 0) : inp.value;
      });
    });
    el.querySelectorAll('[data-wc-del]').forEach((btn) => {
      btn.addEventListener('click', () => {
        WFV.state.wizardCustomers.splice(Number(btn.getAttribute('data-wc-del')), 1);
        this.renderWizardCustomers();
      });
    });
  },

  updateWizardStepUI() {
    const s = WFV.state.wizardStep;
    document.querySelectorAll('[data-wiz-step]').forEach((sec) => {
      sec.classList.toggle('hidden', Number(sec.getAttribute('data-wiz-step')) !== s);
    });
    document.querySelectorAll('[data-step-dot]').forEach((dot) => {
      dot.classList.toggle('active', Number(dot.getAttribute('data-step-dot')) <= s);
    });
    document.getElementById('wiz-prev-btn').classList.toggle('hidden', s === 1);
    document.getElementById('wiz-next-btn').classList.toggle('hidden', s === 3);
    document.getElementById('wiz-finish-btn').classList.toggle('hidden', s !== 3);
  },

  bindWizardEvents() {
    document.getElementById('wiz-add-product-btn').addEventListener('click', () => {
      WFV.state.wizardProducts.push({ name: '', unit: 'unit', unit_price: 0, cost_price: 0, stock_qty: 10, reorder_level: 5, category: 'General', is_service: WFV.state.wizardType === 'services' });
      this.renderWizardProducts();
    });
    document.getElementById('wiz-add-customer-btn').addEventListener('click', () => {
      WFV.state.wizardCustomers.push({ name: '', phone: '', balance_due: 0 });
      this.renderWizardCustomers();
    });
    document.getElementById('wiz-prev-btn').addEventListener('click', () => {
      WFV.state.wizardStep = Math.max(1, WFV.state.wizardStep - 1);
      this.updateWizardStepUI();
    });
    document.getElementById('wiz-next-btn').addEventListener('click', () => {
      WFV.state.wizardStep = Math.min(3, WFV.state.wizardStep + 1);
      this.updateWizardStepUI();
    });
    document.getElementById('wizard-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const f = e.target;
      const biz = WFV.state.activeBusiness;
      if (!biz) return;
      try {
        const res = await WFV.api.post(`/api/businesses/${biz.id}/setup`, {
          business_type: WFV.state.wizardType,
          name: f.name.value.trim(),
          currency: f.currency.value,
          preferred_language: f.preferred_language.value,
          address: f.address.value.trim(),
          products: WFV.state.wizardProducts.filter((p) => p.name.trim()),
          customers: WFV.state.wizardCustomers.filter((c) => c.name.trim()),
        });
        const idx = WFV.state.businesses.findIndex((b) => b.id === res.business.id);
        if (idx >= 0) WFV.state.businesses[idx] = res.business;
        WFV.state.activeBusiness = res.business;
        this.showScreen('app');
        this.renderSidebar();
        WFV.voice.loadProviderConfig();
        WFV.voice.loadHistory();
        this.switchView('overview');
        WFV.toast('Workspace ready! Try speaking your first command.');
      } catch (err) {
        WFV.toast(err.message, 'error');
      }
    });
  },

  bindShellEvents() {
    document.getElementById('mobile-menu-btn').addEventListener('click', () => document.getElementById('sidebar').classList.add('open'));
    document.getElementById('mobile-close-sidebar').addEventListener('click', () => document.getElementById('sidebar').classList.remove('open'));
    document.getElementById('logout-btn').addEventListener('click', async () => {
      WFV.voice.stopContinuousMode(false);
      WFV.voice.resetSessionContext();
      await WFV.api.post('/api/auth/logout');
      WFV.state.user = null;
      WFV.state.activeBusiness = null;
      WFV.state.businesses = [];
      WFV.state.viewHistory = [];
      WFV.state.cachedProducts = [];
      WFV.state.cachedCustomers = [];
      WFV.state.txFilter = 'all';
      WFV.state.tasksFilter = 'all';
      this.showScreen('auth');
    });
    document.getElementById('business-select').addEventListener('change', async (e) => {
      const id = Number(e.target.value);
      try {
        WFV.voice.stopContinuousMode(false);
        WFV.voice.resetSessionContext();
        const res = await WFV.api.post(`/api/businesses/${id}/activate`);
        WFV.state.activeBusiness = res.active_business;
        WFV.state.viewHistory = [];
        WFV.state.cachedProducts = [];
        WFV.state.cachedCustomers = [];
        WFV.state.txFilter = 'all';
        WFV.state.tasksFilter = 'all';
        this.renderSidebar();
        await WFV.voice.loadHistory();
        this.switchView('overview', true);
        WFV.toast(`Switched to ${res.active_business.name}`);
      } catch (err) {
        WFV.toast(err.message || 'Could not switch business.', 'error');
      }
    });
    document.getElementById('add-business-btn').addEventListener('click', () => this.openNewBusinessModal());
    document.getElementById('quick-sale-btn').addEventListener('click', () => this.openQuickEntryModal());
    document.getElementById('open-voice-settings-btn').addEventListener('click', () => this.openSettingsModal());
  },

  renderSidebar() {
    const u = WFV.state.user;
    const biz = WFV.state.activeBusiness;
    document.getElementById('user-name').textContent = u.full_name;
    document.getElementById('user-email').textContent = u.email;
    document.getElementById('user-avatar').textContent = (u.full_name || 'U')[0].toUpperCase();

    const sel = document.getElementById('business-select');
    sel.innerHTML = WFV.state.businesses.map((b) => `<option value="${b.id}" ${b.id === biz.id ? 'selected' : ''}>${WFV.esc(b.name)}</option>`).join('');
    document.getElementById('biz-type-badge').textContent = `${biz.module_config.label} · ${biz.currency}`;

    const navItems = [...(biz.module_config.nav || [])];
    const hasBookingsOrTasks = navItems.some((item) => item.id === 'bookings' || item.id === 'tasks');
    if (!hasBookingsOrTasks) {
      const actIdx = navItems.findIndex((item) => item.id === 'activity');
      const taskItem = { id: 'tasks', label: 'Tasks', icon: 'check' };
      if (actIdx >= 0) navItems.splice(actIdx, 0, taskItem);
      else navItems.push(taskItem);
    }
    const nav = document.getElementById('sidebar-nav');
    nav.innerHTML = navItems.map((item) => `
      <button class="nav-item ${WFV.state.currentView === item.id ? 'active' : ''}" data-nav="${item.id}" type="button">
        ${NAV_ICONS[item.icon] || NAV_ICONS.grid}
        <span>${WFV.esc(item.label)}</span>
      </button>`).join('');
    nav.querySelectorAll('[data-nav]').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.getElementById('sidebar').classList.remove('open');
        this.switchView(btn.getAttribute('data-nav'));
      });
    });
  },

  getAllowedSections(biz = WFV.state.activeBusiness) {
    const allowed = new Set(['overview', 'tasks']);
    if (!biz || !biz.module_config) return allowed;
    const nav = biz.module_config.nav || [];
    nav.forEach((item) => {
      if (item && item.id) allowed.add(String(item.id));
    });
    return allowed;
  },

  navigateFromVoice(rawSection) {
    const section = String(rawSection || '').trim().toLowerCase();
    if (!section) return false;
    if (section === '__back__' || section === 'back') {
      this.goBackView();
      return true;
    }
    if (section === 'settings') {
      this.openSettingsModal();
      return true;
    }
    const biz = WFV.state.activeBusiness;
    const allowed = this.getAllowedSections(biz);
    if (!allowed.has(section)) {
      const label = (biz && biz.module_config && biz.module_config.label) || 'this business';
      WFV.toast(`Section "${section}" is not available for ${label}.`, 'error');
      return false;
    }
    if (WFV.state.currentView !== section) {
      this.switchView(section);
    }
    return true;
  },

  goBackView() {
    if (WFV.state.viewHistory.length > 0) {
      const prev = WFV.state.viewHistory.pop();
      this.switchView(prev, true);
    } else {
      this.switchView('overview', true);
    }
  },

  async switchView(viewId, skipHistory = false) {
    const biz = WFV.state.activeBusiness;
    if (!biz) return;
    const allowed = this.getAllowedSections(biz);
    if (!allowed.has(viewId)) {
      WFV.toast(`Section "${viewId}" is not available for ${biz.module_config.label}.`, 'error');
      return;
    }
    if (!skipHistory && WFV.state.currentView && WFV.state.currentView !== viewId) {
      WFV.state.viewHistory.push(WFV.state.currentView);
      if (WFV.state.viewHistory.length > 15) WFV.state.viewHistory.shift();
    }
    WFV.state.currentView = viewId;
    document.querySelectorAll('[data-nav]').forEach((b) => b.classList.toggle('active', b.getAttribute('data-nav') === viewId));

    const titles = {
      overview: ['Dashboard', biz.module_config.subtitle],
      sales: ['Sales & Ledger', 'Every sale, payment, purchase, and expense with audit integrity'],
      inventory: ['Inventory', 'Real-time quantities, pricing, and low-stock alerts'],
      customers: ['Customers & Credit', 'Accounts, dues, and instant payment tracking'],
      dairy: ['Daily Supply', 'Milk deliveries and monthly customer billing accounts'],
      bookings: ['Bookings & Tasks', 'Upcoming client visits, service schedule, and to-do items'],
      tasks: ['Tasks', 'Track pending and completed follow-ups for this business'],
      reorder: ['Reorder List', 'Smart restocking list based on low-stock thresholds'],
      reports: ['Reports & Analytics', 'Interactive revenue, inventory, and expense insights'],
      activity: ['Audit Trail', 'Chronological record of voice and manual changes'],
    };
    const [t, s] = titles[viewId] || titles.overview;
    const navMatch = (biz.module_config && biz.module_config.nav || []).find((n) => n.id === viewId);
    document.getElementById('page-title').textContent = (navMatch && navMatch.label) || t;
    document.getElementById('page-subtitle').textContent = s;
    window.scrollTo({ top: 0, behavior: 'instant' });

    const root = document.getElementById('view-root');
    try {
      if (viewId === 'overview' || viewId === 'reports') {
        const dash = await WFV.api.get(`/api/businesses/${biz.id}/dashboard`);
        if (viewId === 'overview') {
          WFV.views.renderOverview(root, dash);
          if (WFV.state.showWelcomeVoice) {
            const first = (WFV.state.user.full_name || 'there').split(' ')[0];
            const banner = document.createElement('section');
            banner.className = 'voice-welcome-banner';
            banner.innerHTML = `
              <div>
                <h4>Namaste, ${WFV.esc(first)}! Your Voice Assistant is ready.</h4>
                <p>Tap once to enable continuous hands-free mode in <strong>Hindi, English, or Hinglish</strong> — speak sales, payments, stock, or navigate anywhere. Mic stays off until you allow it.</p>
              </div>
              <div style="display:flex;gap:8px;align-items:center;">
                <button id="welcome-start-voice" class="btn btn-forest btn-sm" type="button">🎙 Activate Voice Mode</button>
                <button id="welcome-dismiss" class="btn btn-outline btn-sm" type="button">Later</button>
              </div>`;
            root.prepend(banner);
            banner.querySelector('#welcome-start-voice').addEventListener('click', () => {
              WFV.state.showWelcomeVoice = false;
              banner.remove();
              WFV.voice.togglePanel(true);
              WFV.voice.startContinuousMode();
            });
            banner.querySelector('#welcome-dismiss').addEventListener('click', () => {
              WFV.state.showWelcomeVoice = false;
              banner.remove();
            });
          }
        } else {
          WFV.views.renderReports(root, dash);
        }
      } else if (viewId === 'sales') {
        const f = WFV.state.txFilter && WFV.state.txFilter !== 'all' ? `?tx_type=${WFV.state.txFilter}` : '';
        const res = await WFV.api.get(`/api/businesses/${biz.id}/transactions${f}`);
        WFV.views.renderSales(root, res.items);
      } else if (viewId === 'inventory') {
        const res = await WFV.api.get(`/api/businesses/${biz.id}/products`);
        WFV.state.cachedProducts = res.items;
        WFV.views.renderInventory(root, res.items);
      } else if (viewId === 'customers') {
        const res = await WFV.api.get(`/api/businesses/${biz.id}/customers`);
        WFV.state.cachedCustomers = res.items;
        WFV.views.renderCustomers(root, res.items);
      } else if (viewId === 'dairy') {
        const res = await WFV.api.get(`/api/businesses/${biz.id}/dairy/supplies`);
        WFV.views.renderDairy(root, res);
      } else if (viewId === 'bookings') {
        root.innerHTML = '<div class="panel ivory"><div class="muted">Loading bookings and tasks…</div></div>';
        const [res, taskRes] = await Promise.all([
          WFV.api.get(`/api/businesses/${biz.id}/bookings`),
          WFV.api.get(`/api/businesses/${biz.id}/tasks`).then((d) => ({ items: d.items || [], error: '' })).catch((e) => ({ items: [], error: e.message || 'Could not load tasks.' })),
        ]);
        WFV.views.renderBookings(root, res.items, taskRes.items, taskRes.error);
      } else if (viewId === 'tasks') {
        root.innerHTML = '<div class="panel ivory"><div class="muted">Loading tasks…</div></div>';
        const res = await WFV.api.get(`/api/businesses/${biz.id}/tasks`);
        WFV.views.renderTasks(root, res.items || []);
      } else if (viewId === 'reorder') {
        const res = await WFV.api.get(`/api/businesses/${biz.id}/reorder`);
        WFV.views.renderReorder(root, res.items);
      } else if (viewId === 'activity') {
        const res = await WFV.api.get(`/api/businesses/${biz.id}/activity`);
        WFV.views.renderActivity(root, res.items);
      }
    } catch (err) {
      root.innerHTML = `<div class="panel ivory"><div class="form-error">${WFV.esc(err.message)}</div></div>`;
    }
  },

  async refreshActiveData() {
    await this.switchView(WFV.state.currentView || 'overview');
  },

  // Modal helpers
  bindModalEvents() {
    document.getElementById('modal-close').addEventListener('click', () => this.closeModal());
    document.getElementById('modal-backdrop').addEventListener('click', (e) => {
      if (e.target.id === 'modal-backdrop') this.closeModal();
    });
  },
  openModal(title, html) {
    document.getElementById('modal-title').textContent = title;
    const body = document.getElementById('modal-body');
    body.innerHTML = html;
    document.getElementById('modal-backdrop').classList.remove('hidden');
    return body;
  },
  closeModal() {
    document.getElementById('modal-backdrop').classList.add('hidden');
  },

  async _ensureEntities() {
    const biz = WFV.state.activeBusiness;
    const [p, c] = await Promise.all([
      WFV.api.get(`/api/businesses/${biz.id}/products`),
      WFV.api.get(`/api/businesses/${biz.id}/customers`),
    ]);
    WFV.state.cachedProducts = p.items;
    WFV.state.cachedCustomers = c.items;
  },

  async openQuickEntryModal(preset = {}) {
    await this._ensureEntities();
    const biz = WFV.state.activeBusiness;
    const features = (biz && biz.module_config && biz.module_config.features) || {};
    const allowInv = Boolean(features.inventory);
    const prods = WFV.state.cachedProducts;
    const custs = WFV.state.cachedCustomers;
    const body = this.openModal('Quick Business Entry', `
      <form id="qe-form" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-grid-2">
          <label class="field"><span>Transaction Type</span>
            <select name="tx_type">
              <option value="sale" ${preset.tx_type === 'sale' ? 'selected' : ''}>Sale</option>
              <option value="payment" ${preset.tx_type === 'payment' ? 'selected' : ''}>Customer Payment</option>
              ${allowInv ? `<option value="purchase" ${preset.tx_type === 'purchase' ? 'selected' : ''}>Purchase / Restock</option>` : ''}
              ${allowInv ? `<option value="inventory_adjust" ${preset.tx_type === 'inventory_adjust' ? 'selected' : ''}>Add Inventory</option>` : ''}
              <option value="expense" ${preset.tx_type === 'expense' ? 'selected' : ''}>Business Expense</option>
            </select>
          </label>
          <label class="field"><span>Payment Method</span>
            <select name="payment_method">
              <option value="cash">Cash</option>
              <option value="upi">UPI</option>
              <option value="credit">Credit / Udhaar</option>
              <option value="card">Card</option>
              <option value="bank">Bank Transfer</option>
            </select>
          </label>
        </div>
        <div class="form-grid-2">
          <label class="field"><span>Product (optional)</span>
            <select name="product_id"><option value="">— Select —</option>${prods.map((p) => `<option value="${p.id}" ${String(preset.product_id) === String(p.id) ? 'selected' : ''}>${WFV.esc(p.name)} (${p.stock_qty} ${WFV.esc(p.unit)})</option>`).join('')}</select>
          </label>
          <label class="field"><span>Customer (optional)</span>
            <select name="customer_id"><option value="">— Select —</option>${custs.map((c) => `<option value="${c.id}" ${String(preset.customer_id) === String(c.id) ? 'selected' : ''}>${WFV.esc(c.name)} (due: ${c.balance_due})</option>`).join('')}</select>
          </label>
        </div>
        <div class="form-grid-2">
          <label class="field"><span>Quantity</span><input type="number" step="any" min="0" name="quantity" value="1" /></label>
          <label class="field"><span>Amount (override / payment)</span><input type="number" step="any" min="0" name="amount" placeholder="Auto from product" /></label>
        </div>
        <label class="field"><span>Note / Description</span><input type="text" name="description" placeholder="Optional note" /></label>
        <button class="btn btn-coral btn-lg" type="submit">Save Transaction</button>
      </form>`);
    body.querySelector('#qe-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/transactions`, {
          tx_type: fd.get('tx_type'),
          payment_method: fd.get('payment_method'),
          product_id: fd.get('product_id') ? Number(fd.get('product_id')) : null,
          customer_id: fd.get('customer_id') ? Number(fd.get('customer_id')) : null,
          quantity: Number(fd.get('quantity') || 0),
          amount: fd.get('amount') ? Number(fd.get('amount')) : null,
          description: fd.get('description') || '',
          idempotency_key: WFV.uid('ui'),
        });
        this.closeModal();
        WFV.toast('Transaction recorded securely.');
        this.refreshActiveData();
      } catch (err) {
        WFV.toast(err.message, 'error');
      }
    });
  },

  openProductModal() {
    const features = (WFV.state.activeBusiness.module_config && WFV.state.activeBusiness.module_config.features) || {};
    const body = this.openModal('Add Product / Service', `
      <form id="prod-form" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-grid-2">
          <label class="field"><span>Name</span><input required name="name" placeholder="Basmati Rice" /></label>
          <label class="field"><span>Category</span><input name="category" value="General" /></label>
        </div>
        <div class="form-grid-2">
          <label class="field"><span>Unit</span><input name="unit" value="kg" /></label>
          <label class="field"><span>Selling Price</span><input type="number" step="any" min="0" name="unit_price" required /></label>
        </div>
        <div class="form-grid-2">
          <label class="field"><span>Cost Price</span><input type="number" step="any" min="0" name="cost_price" value="0" /></label>
          <label class="field"><span>Opening Stock</span><input type="number" step="any" min="0" name="stock_qty" value="10" /></label>
        </div>
        <label class="field"><span>Reorder Alert Level</span><input type="number" step="any" min="0" name="reorder_level" value="5" /></label>
        ${features.batch_expiry ? `<div class="form-grid-2"><label class="field"><span>Batch No.</span><input name="batch_number" /></label><label class="field"><span>Expiry Date</span><input type="date" name="expiry_date" /></label></div>` : ''}
        <button class="btn btn-forest btn-lg" type="submit">Add to Catalog</button>
      </form>`);
    body.querySelector('#prod-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/products`, {
          name: fd.get('name'),
          category: fd.get('category'),
          unit: fd.get('unit'),
          unit_price: Number(fd.get('unit_price') || 0),
          cost_price: Number(fd.get('cost_price') || 0),
          stock_qty: Number(fd.get('stock_qty') || 0),
          reorder_level: Number(fd.get('reorder_level') || 0),
          batch_number: fd.get('batch_number') || '',
          expiry_date: fd.get('expiry_date') || '',
        });
        this.closeModal();
        WFV.toast('Product added.');
        this.refreshActiveData();
      } catch (err) {
        WFV.toast(err.message, 'error');
      }
    });
  },

  openCustomerModal() {
    const isDairy = WFV.state.activeBusiness.business_type === 'dairy';
    const body = this.openModal('Add Customer', `
      <form id="cust-form" style="display:flex;flex-direction:column;gap:12px;">
        <div class="form-grid-2">
          <label class="field"><span>Full Name</span><input required name="name" placeholder="Ramesh Verma" /></label>
          <label class="field"><span>Phone</span><input name="phone" placeholder="9876543210" /></label>
        </div>
        <label class="field"><span>Address</span><input name="address" /></label>
        <div class="form-grid-2">
          <label class="field"><span>Opening Balance Due</span><input type="number" step="any" min="0" name="balance_due" value="0" /></label>
          ${isDairy ? '<label class="field"><span>Daily Supply Qty (L)</span><input type="number" step="any" min="0" name="daily_supply_qty" value="1" /></label>' : '<label class="field"><span>Notes</span><input name="notes" /></label>'}
        </div>
        ${isDairy ? '<label class="field"><span>Daily Supply Product</span><input name="daily_supply_item" value="Full Cream Milk" /></label>' : ''}
        <button class="btn btn-forest btn-lg" type="submit">Save Customer</button>
      </form>`);
    body.querySelector('#cust-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/customers`, {
          name: fd.get('name'),
          phone: fd.get('phone') || '',
          address: fd.get('address') || '',
          balance_due: Number(fd.get('balance_due') || 0),
          daily_supply_item: fd.get('daily_supply_item') || '',
          daily_supply_qty: Number(fd.get('daily_supply_qty') || 0),
          notes: fd.get('notes') || '',
        });
        this.closeModal();
        WFV.toast('Customer added.');
        this.refreshActiveData();
      } catch (err) {
        WFV.toast(err.message, 'error');
      }
    });
  },

  async openDairySupplyModal() {
    await this._ensureEntities();
    const body = this.openModal('Log Daily Dairy Supply', `
      <form id="ds-form" style="display:flex;flex-direction:column;gap:12px;">
        <label class="field"><span>Customer</span>
          <select name="customer_id" required>${WFV.state.cachedCustomers.map((c) => `<option value="${c.id}">${WFV.esc(c.name)}</option>`).join('')}</select>
        </label>
        <label class="field"><span>Dairy Product</span>
          <select name="product_id" required>${WFV.state.cachedProducts.map((p) => `<option value="${p.id}">${WFV.esc(p.name)} (${p.unit_price}/${WFV.esc(p.unit)})</option>`).join('')}</select>
        </label>
        <label class="field"><span>Quantity</span><input type="number" step="0.5" min="0.5" name="quantity" value="2" required /></label>
        <button class="btn btn-coral btn-lg" type="submit">Log Supply &amp; Update Monthly Bill</button>
      </form>`);
    body.querySelector('#ds-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/dairy/supplies`, {
          customer_id: Number(fd.get('customer_id')),
          product_id: Number(fd.get('product_id')),
          quantity: Number(fd.get('quantity')),
          idempotency_key: WFV.uid('dairy'),
        });
        this.closeModal();
        WFV.toast('Daily supply logged.');
        this.refreshActiveData();
      } catch (err) {
        WFV.toast(err.message, 'error');
      }
    });
  },

  openBookingModal() {
    const today = new Date().toISOString().slice(0, 10);
    const body = this.openModal('New Service Booking', `
      <form id="bk-form" style="display:flex;flex-direction:column;gap:12px;">
        <label class="field"><span>Client Name</span><input required name="client_name" /></label>
        <label class="field"><span>Service</span><input required name="service_name" /></label>
        <div class="form-grid-2">
          <label class="field"><span>Date</span><input type="date" name="scheduled_date" value="${today}" required /></label>
          <label class="field"><span>Amount</span><input type="number" step="any" min="0" name="amount" value="500" /></label>
        </div>
        <button class="btn btn-coral btn-lg" type="submit">Schedule Booking</button>
      </form>`);
    body.querySelector('#bk-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      await WFV.api.post(`/api/businesses/${WFV.state.activeBusiness.id}/bookings`, {
        client_name: fd.get('client_name'),
        service_name: fd.get('service_name'),
        scheduled_date: fd.get('scheduled_date'),
        amount: Number(fd.get('amount') || 0),
      });
      this.closeModal();
      WFV.toast('Booking scheduled.');
      this.refreshActiveData();
    });
  },

  openNewBusinessModal() {
    const body = this.openModal('Add Another Business', `
      <form id="nb-form" style="display:flex;flex-direction:column;gap:12px;">
        <label class="field"><span>Business Name</span><input required name="name" placeholder="My Second Branch" /></label>
        <label class="field"><span>Business Type</span>
          <select name="business_type">
            <option value="retail">Retail &amp; Kirana</option>
            <option value="dairy">Dairy &amp; Milk Supply</option>
            <option value="pharmacy">Pharmacy &amp; Medical</option>
            <option value="hardware">Hardware Store</option>
            <option value="wholesale">Wholesale &amp; Distribution</option>
            <option value="services">Services &amp; Studio</option>
            <option value="other">Other</option>
          </select>
        </label>
        <button class="btn btn-forest btn-lg" type="submit">Create &amp; Configure</button>
      </form>`);
    body.querySelector('#nb-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const created = await WFV.api.post('/api/businesses', {
        name: fd.get('name'),
        business_type: fd.get('business_type'),
      });
      WFV.state.businesses.push(created);
      this.closeModal();
      this.openWizardForBusiness(created);
    });
  },

  openInvoiceModal(data) {
    const cust = data.customer || {};
    const txs = data.transactions || [];
    const sym = WFV.views.sym();
    const body = this.openModal(`Invoice Summary — ${cust.name || 'Customer'}`, `
      <div class="form-info">
        <strong>${WFV.esc(WFV.state.activeBusiness.name)}</strong><br/>
        Customer: <strong>${WFV.esc(cust.name || '')}</strong> ${cust.phone ? `· ${WFV.esc(cust.phone)}` : ''}<br/>
        Total Outstanding Balance: <strong class="mono">${WFV.money(cust.balance_due || 0, sym)}</strong>
      </div>
      <div class="table-wrap"><table class="ledger">
        <thead><tr><th>Date</th><th>Description</th><th style="text-align:right;">Amount</th></tr></thead>
        <tbody>${txs.map((t) => `<tr><td class="mono">${WFV.esc(t.tx_date)}</td><td>${WFV.esc(t.description)}</td><td class="mono" style="text-align:right;">${WFV.money(t.amount, sym)}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">No recent transactions.</td></tr>'}</tbody>
      </table></div>
      <button class="btn btn-forest" onclick="window.print()" type="button">Print / Save PDF</button>`);
    return body;
  },

  async openSettingsModal() {
    const biz = WFV.state.activeBusiness;
    const [cfg, cat, bk] = await Promise.all([
      WFV.api.get('/api/voice/config'),
      WFV.api.get('/api/voice/catalog'),
      WFV.api.get(`/api/businesses/${biz.id}/backups`),
    ]);
    const sttOk = Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);
    const hiTtsOk = WFV.voice.hindiVoiceReady;
    const enTtsOk = WFV.voice.englishVoiceReady;
    const voicesPreview = (cat.voices || []).slice(0, 6).map((v) => `<span class="pill pill-forest">${WFV.esc(v.display)}</span>`).join(' ');

    const body = this.openModal('Voqalize Multilingual & Backups', `
      <div class="form-info">
        <strong>Voice Integration Status:</strong> ${WFV.esc(cfg.provider_mode)}<br/>
        <span class="muted">${WFV.esc(cfg.docs_note)}</span>
      </div>
      <div style="font-size:12.5px;display:flex;flex-direction:column;gap:6px;">
        <div><strong>Browser Continuous STT:</strong> ${sttOk ? '✅ Supported' : '⚠️ Use Chrome/Edge'}</div>
        <div><strong>Hindi Voice Synthesis (hi-IN):</strong> ${hiTtsOk ? '✅ Native Hindi voice ready' : 'ℹ️ System will fallback (install Hindi TTS pack or connect Voqalize hi-IN)'}</div>
        <div><strong>English Voice Synthesis (en-IN):</strong> ${enTtsOk ? '✅ Ready' : 'ℹ️ System default'}</div>
        <div><strong>Voqalize Verified hi-IN / en-IN Voices</strong> <span class="muted">(${WFV.esc(cat.source)})</span>:</div>
        <div style="display:flex;flex-wrap:wrap;gap:6px;">${voicesPreview}</div>
        <div><strong>Official Embed URL:</strong> <span class="mono">${WFV.esc(cfg.embed_script_url)}</span></div>
        <div><strong>API Key Configured (server-side):</strong> ${cfg.api_configured ? '✅ Yes' : 'Not set (optional)'}</div>
        <div><strong>Uses MCP:</strong> No</div>
      </div>
      <hr style="border:none;border-top:1px solid var(--ivory-200);width:100%;" />
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <strong>Database Backups</strong>
        <button id="create-backup-btn" class="btn btn-forest btn-sm" type="button">Create Backup Now</button>
      </div>
      <div style="font-size:12.5px;display:flex;flex-direction:column;gap:6px;">
        ${(bk.backups || []).map((b) => `<div style="display:flex;justify-content:space-between;padding:6px 10px;background:var(--ivory-100);border-radius:8px;">
          <span class="mono">${WFV.esc(b.filename)}</span>
          <span class="muted">${Math.round(b.size_bytes / 1024)} KB</span>
        </div>`).join('') || '<div class="muted">No backups created yet.</div>'}
      </div>`);
    body.querySelector('#create-backup-btn').addEventListener('click', async () => {
      const res = await WFV.api.post(`/api/businesses/${biz.id}/backups`);
      WFV.toast(`Backup created: ${res.backup.filename}`);
      this.openSettingsModal();
    });
  },
};

document.addEventListener('DOMContentLoaded', () => WFV.app.boot());

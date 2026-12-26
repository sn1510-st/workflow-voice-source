/* Continuous-listening, multilingual (Hindi / English / Hinglish) Voice Assistant */
window.WFV = window.WFV || {};

WFV.voice = {
  state: 'idle', // idle | listening | processing | speaking
  continuousMode: false, // TRUE once user taps mic once — stays ON across navigation
  manualStop: false,
  preferredLang: 'auto', // auto | en | hi | hinglish
  activeLang: 'en',
  sessionId: null,
  ttsEnabled: true,
  recognition: null,
  recStarting: false,
  recActive: false,
  startWatchdog: null,
  consecutiveErrors: 0,
  restartTimer: null,
  audioCtx: null,
  analyser: null,
  micStream: null,
  rafId: null,
  voqalizeConfig: null,
  embedLoaded: false,
  availableVoices: [],
  hindiVoiceReady: false,
  englishVoiceReady: false,
  pendingRetryCommand: null,
  activeTransport: 'local', // 'voqalize_webrtc' | 'local'
  rtcAudioLevel: 0,
  rtcConnecting: false,
  rtcCooldownUntil: 0,
  rtcErrorMessage: '',
  micMuted: false,

  init() {
    this.dock = document.getElementById('voice-dock');
    this.panel = document.getElementById('voice-panel');
    this.stateLabel = document.getElementById('voice-state-label');
    this.caption = document.getElementById('voice-live-caption');
    this.errBanner = document.getElementById('voice-error-banner');
    this.messagesEl = document.getElementById('voice-messages');
    this.suggestionsEl = document.getElementById('voice-suggestions');
    this.langBadge = document.getElementById('voice-lang-badge');
    this.powerBtn = document.getElementById('voice-power-btn');
    this.topMicBtn = document.getElementById('topbar-mic-toggle');
    this.topMicLbl = document.getElementById('topbar-mic-label');
    this.connPill = document.getElementById('conn-status-pill');
    this.connText = document.getElementById('conn-status-text');
    this.canvas = document.getElementById('voice-waveform');
    this.ctx = this.canvas ? this.canvas.getContext('2d') : null;

    document.getElementById('voice-fab').addEventListener('click', () => this.togglePanel(true));
    document.getElementById('voice-minimize-btn').addEventListener('click', () => this.togglePanel(false));
    document.getElementById('voice-big-mic').addEventListener('click', () => this.toggleContinuousMode());
    this.powerBtn.addEventListener('click', () => this.toggleContinuousMode());
    this.topMicBtn.addEventListener('click', () => {
      this.togglePanel(true);
      this.toggleContinuousMode();
    });

    document.getElementById('voice-tts-toggle').addEventListener('click', (e) => {
      this.ttsEnabled = !this.ttsEnabled;
      e.currentTarget.textContent = this.ttsEnabled ? '🔊' : '🔇';
      if (!this.ttsEnabled && window.speechSynthesis) speechSynthesis.cancel();
    });

    document.querySelectorAll('[data-vlang]').forEach((btn) => {
      btn.addEventListener('click', () => this.setPreferredLang(btn.getAttribute('data-vlang')));
    });

    document.getElementById('voice-text-form').addEventListener('submit', (e) => {
      e.preventDefault();
      const input = document.getElementById('voice-text-input');
      const val = input.value.trim();
      if (!val) return;
      input.value = '';
      const localCtrl = this._matchLocalControl(val);
      if (localCtrl) {
        this._handleLocalControl(localCtrl, val);
        return;
      }
      this.sendCommand(val, 'text');
    });

    // Discover browser voices independently for hi-IN and en-IN
    if ('speechSynthesis' in window) {
      const loadVoices = () => {
        this.availableVoices = speechSynthesis.getVoices() || [];
        this.hindiVoiceReady = this.availableVoices.some((v) => (v.lang || '').toLowerCase().startsWith('hi'));
        this.englishVoiceReady = this.availableVoices.some((v) => (v.lang || '').toLowerCase().startsWith('en'));
      };
      loadVoices();
      speechSynthesis.onvoiceschanged = loadVoices;
    }

    // Monitor network connectivity for graceful recovery & retry
    window.addEventListener('online', () => {
      this.setConnectionStatus('online');
      if (this.pendingRetryCommand) {
        const retry = this.pendingRetryCommand;
        this.pendingRetryCommand = null;
        WFV.toast('Connection restored — retrying pending command…');
        this.sendCommand(retry.text, retry.source, { idempotency_key: retry.idempotency_key });
      } else if (this.continuousMode && this.state === 'idle') {
        this._scheduleRestart(400);
      }
    });
    window.addEventListener('offline', () => {
      this.setConnectionStatus('offline');
      this.showError('You are offline. Voice commands will retry automatically when back online.');
    });

    this.startWaveLoop();
  },

  _isMobileBrowser() {
    const ua = String((navigator && navigator.userAgent) || '');
    return /Android|iPhone|iPad|iPod|Mobile/i.test(ua);
  },

  _clearStartWatchdog() {
    if (this.startWatchdog) {
      clearTimeout(this.startWatchdog);
      this.startWatchdog = null;
    }
  },

  _stopOnError(msg) {
    this._clearStartWatchdog();
    this.recStarting = false;
    this.recActive = false;
    this.continuousMode = false;
    this.manualStop = true;
    this._pauseRecognitionTemporarily();
    if (this.micStream) {
      this.micStream.getTracks().forEach((t) => t.stop());
      this.micStream = null;
    }
    this.setState('idle');
    this.showError(msg);
  },

  _isSecureVoiceContext() {
    if (window.isSecureContext === true) return true;
    const host = String((window.location && window.location.hostname) || '').toLowerCase();
    return host === 'localhost' || host === '127.0.0.1' || host === '::1';
  },

  _cancelSpeechOutput() {
    if ('speechSynthesis' in window) {
      try { speechSynthesis.cancel(); } catch {}
    }
  },

  resetSessionContext() {
    this._cancelSpeechOutput();
    this.sessionId = null;
    this.pendingRetryCommand = null;
    this.consecutiveErrors = 0;
    this.rtcErrorMessage = '';
    this.showError('');
    if (this.messagesEl) this.messagesEl.innerHTML = '';
    if (this.caption) this.caption.textContent = 'Microphone off · Tap once to start';
    if (this.langBadge && this.preferredLang === 'auto') this.langBadge.textContent = 'AUTO';
  },

  setConnectionStatus(mode) {
    if (!this.connPill || !this.connText) return;
    this.connPill.className = `conn-pill ${mode}`;
    this.connText.textContent = mode === 'online' ? 'Online' : mode === 'reconnecting' ? 'Reconnecting…' : 'Offline';
  },

  setPreferredLang(lang) {
    this.preferredLang = lang;
    document.querySelectorAll('[data-vlang]').forEach((b) => {
      b.classList.toggle('active', b.getAttribute('data-vlang') === lang);
    });
    const labels = { auto: 'AUTO', en: 'EN-IN', hi: 'हिन्दी', hinglish: 'HINGLISH' };
    if (this.langBadge) this.langBadge.textContent = labels[lang] || lang.toUpperCase();
    if (lang !== 'auto') this.activeLang = lang;

    // Restart active recognizer with updated locale so Hindi/English STT picks up accurately
    if (this.continuousMode && this.state === 'listening') {
      try { this.recognition && this.recognition.stop(); } catch {}
    }
    this.renderSuggestions();
  },

  _recognitionLocale() {
    // Only lock browser STT to hi-IN when the user explicitly chose Hindi.
    // Auto mode uses en-IN so English commands aren't transliterated into Devanagari.
    if (this.preferredLang === 'hi') return 'hi-IN';
    if (this.preferredLang === 'hinglish') return 'en-IN';
    if (this.preferredLang === 'en') return 'en-IN';
    return 'en-IN';
  },

  _matchLocalControl(rawText) {
    const t = String(rawText || '').trim().toLowerCase();
    if (!t) return null;
    // End entire voice session (EN + HI + Devanagari transliterations of English phrases)
    const endPatterns = [
      /\bturn\s+(?:the\s+)?mic(?:rophone)?\s+off\b/,
      /\bturn\s+off\s+(?:the\s+)?mic(?:rophone)?\b/,
      /\bstop\s+listening\b/,
      /\bend\s+(?:the\s+)?(?:voice\s+)?(?:session|call)\b/,
      /\bmic\s+off\b/,
      /माइक\s*बंद/,
      /माइक्रोफोन\s*बंद/,
      /सुनना\s*बंद/,
      /स्टॉप\s*लिसनिंग/,
      /टर्न\s*(?:द\s*)?माइक\s*ऑफ/,
    ];
    if (endPatterns.some((re) => re.test(t))) return 'end_session';

    // Mute microphone while keeping the session connected
    const mutePatterns = [
      /\bmute\s+(?:the\s+)?mic(?:rophone)?\b/,
      /\bmute\s+yourself\b/,
      /^\s*mute\s*[.!?।]*\s*$/,
      /\bpause\s+listening\b/,
      /माइक\s*म्यूट/,
      /म्यूट\s*करो/,
      /म्यूट/,
    ];
    if (mutePatterns.some((re) => re.test(t))) return 'mute_mic';

    // Resume / unmute microphone
    const resumePatterns = [
      /\bunmute\s*(?:the\s+)?(?:mic|microphone)?\b/,
      /\bstart\s+listening\b/,
      /\bresume\s+listening\b/,
      /\bturn\s+(?:the\s+)?mic(?:rophone)?\s+on\b/,
      /\bturn\s+on\s+(?:the\s+)?mic(?:rophone)?\b/,
      /सुनना\s*शुरू/,
      /माइक\s*चालू/,
      /अनम्यूट/,
      /रिज्यूम\s*लिसनिंग/,
    ];
    if (resumePatterns.some((re) => re.test(t))) return 'resume_mic';
    return null;
  },

  _handleLocalControl(action, rawText) {
    if (action === 'end_session') {
      this.appendBubble('user', rawText);
      const msg = this.activeLang === 'hi'
        ? 'माइक्रोफ़ोन और वॉइस सेशन बंद कर दिया गया है।'
        : 'Microphone turned off and voice session ended.';
      this.appendBubble('assistant', msg, { detected_language: this.activeLang });
      this.caption.textContent = msg;
      this.stopContinuousMode(false);
      if (this.ttsEnabled) this.speak(msg, this.activeLang === 'hi' ? 'hi-IN' : 'en-IN');
      return true;
    }
    if (action === 'mute_mic') {
      this.micMuted = true;
      this.appendBubble('user', rawText);
      if (this.activeTransport === 'voqalize_webrtc' && window.WFV.voqalizeRTC) {
        window.WFV.voqalizeRTC.setMicEnabled(false);
      } else {
        this._pauseRecognitionTemporarily();
      }
      const msg = this.activeLang === 'hi'
        ? 'माइक्रोफ़ोन म्यूट कर दिया है। सेशन अभी चालू है।'
        : 'Microphone muted. Your voice session stays connected — say or tap Resume to continue.';
      this.appendBubble('assistant', msg, { detected_language: this.activeLang });
      this.setState('idle', 'Muted · Session connected');
      this.caption.textContent = msg;
      return true;
    }
    if (action === 'resume_mic') {
      this.micMuted = false;
      this.appendBubble('user', rawText);
      if (this.activeTransport === 'voqalize_webrtc' && window.WFV.voqalizeRTC && window.WFV.voqalizeRTC.isConnected()) {
        window.WFV.voqalizeRTC.setMicEnabled(true);
        this.setState('listening', 'Voqalize Live · Listening resumed');
      } else if (this.continuousMode) {
        this._beginRecognitionCycle();
      } else {
        this.startContinuousMode();
      }
      const msg = this.activeLang === 'hi'
        ? 'माइक्रोफ़ोन चालू है। बोलिए।'
        : 'Listening resumed. Go ahead!';
      this.appendBubble('assistant', msg, { detected_language: this.activeLang });
      this.caption.textContent = msg;
      return true;
    }
    return false;
  },

  async loadProviderConfig() {
    try {
      const cfg = await WFV.api.get('/api/voice/config');
      this.voqalizeConfig = cfg;
      const badge = document.getElementById('voice-provider-badge');
      if (badge) {
        if (cfg.webrtc_connect_ready) {
          badge.innerHTML = '<span class="pulse-dot lime"></span><span>Voqalize WebRTC Ready</span>';
        } else if (cfg.embed_enabled && cfg.publishable_key) {
          badge.innerHTML = '<span class="pulse-dot lime"></span><span>Voqalize Managed + HI/EN</span>';
          this.injectOfficialVoqalizeEmbed(cfg.embed_script_url, cfg.publishable_key);
        } else {
          badge.innerHTML = '<span class="pulse-dot coral"></span><span>Voice Engine · HI / EN</span>';
        }
      }
    } catch {
      // Unauthenticated
    }
  },

  injectOfficialVoqalizeEmbed(scriptUrl, publishableKey) {
    if (this.embedLoaded || !publishableKey) return;
    const s = document.createElement('script');
    s.async = true;
    s.src = scriptUrl || 'https://cdn.voqalize.com/sites/site.js';
    s.setAttribute('data-key', publishableKey);
    document.body.appendChild(s);
    this.embedLoaded = true;
  },

  togglePanel(forceOpen) {
    const open = typeof forceOpen === 'boolean' ? forceOpen : this.panel.classList.contains('hidden');
    this.panel.classList.toggle('hidden', !open);
    if (open) this.renderSuggestions();
  },

  _syncMicControls() {
    const active = this.continuousMode;
    this.topMicBtn.classList.toggle('on', active);
    this.topMicBtn.classList.toggle('off', !active);
    this.topMicBtn.setAttribute('aria-pressed', String(active));
    this.topMicLbl.textContent = active ? (this.state === 'listening' ? 'Listening' : 'Mic On') : 'Mic Off';
    this.powerBtn.classList.toggle('active', active);
    this.powerBtn.textContent = active ? 'Mic OFF' : 'Mic ON';
  },

  setState(next, label) {
    this.state = next;
    this.dock.setAttribute('data-state', next);
    const defaults = {
      idle: this.continuousMode ? 'Continuous mode active · resuming…' : 'Mic Off · Tap once for continuous mode',
      listening: 'Listening continuously… say "Stop listening" to pause',
      processing: 'Checking & recording in database…',
      speaking: 'Speaking reply…',
    };
    this.stateLabel.textContent = label || defaults[next] || defaults.idle;
    this._syncMicControls();
  },

  showError(msg) {
    if (!msg) {
      this.errBanner.classList.add('hidden');
      this.errBanner.textContent = '';
      return;
    }
    this.errBanner.textContent = msg;
    this.errBanner.classList.remove('hidden');
  },

  renderSuggestions() {
    const biz = WFV.state.activeBusiness;
    let prompts = [];
    if (this.preferredLang === 'hi') {
      prompts = [
        'आज की कुल बिक्री कितनी हुई?',
        'रमेश ने दो हजार रुपये दिए।',
        'दस किलो चीनी स्टॉक में जोड़ दो।',
        'कौन से प्रोडक्ट का स्टॉक खत्म होने वाला है?',
        'मेरे आज के खर्चे दिखाओ।',
        'माइक बंद करो',
      ];
    } else if (this.preferredLang === 'hinglish') {
      prompts = [
        'Ramesh ne 2000 rupees pay kiye.',
        'Inventory mein 10 boxes add karo.',
        "Today's sales ka report batao.",
        'Stop listening',
      ];
    } else {
      prompts = (biz && biz.module_config && biz.module_config.voice_prompts) || [
        "Show me today's revenue",
        'Ramesh bought two bags of rice',
        'Open inventory',
        'Switch to Hindi',
      ];
      if (!prompts.includes('Switch to Hindi')) prompts = [...prompts.slice(0, 4), 'आज की कुल बिक्री कितनी हुई?', 'Switch to Hindi'];
    }
    this.suggestionsEl.innerHTML = prompts
      .map((p) => `<button type="button" class="vsug-chip" data-prompt="${WFV.esc(p)}">${WFV.esc(p)}</button>`)
      .join('');
    this.suggestionsEl.querySelectorAll('.vsug-chip').forEach((btn) => {
      btn.addEventListener('click', () => this.sendCommand(btn.getAttribute('data-prompt'), 'text'));
    });
  },

  async loadHistory() {
    const biz = WFV.state.activeBusiness;
    const user = WFV.state.user;
    if (!biz) return;
    try {
      const data = await WFV.api.get(`/api/businesses/${biz.id}/voice/history`);
      this.sessionId = data.session_id;
      this.messagesEl.innerHTML = '';
      if (!data.messages || !data.messages.length) {
        const firstName = user ? user.full_name.split(' ')[0] : 'there';
        this.appendBubble(
          'assistant',
          `Namaste ${firstName}! Tap the microphone once to start hands-free mode in Hindi, English, or Hinglish for ${biz.name}. Say "Stop listening" anytime to pause.`
        );
      } else {
        data.messages.forEach((m) => this.appendBubble(m.role, m.text, m.payload || {}));
      }
      this.renderSuggestions();
    } catch {
      this.messagesEl.innerHTML = '';
    }
  },

  appendBubble(role, text, meta = {}) {
    const div = document.createElement('div');
    div.className = `vmsg ${role}`;
    div.textContent = text;

    if (role === 'assistant' && meta.detected_language) {
      const tag = document.createElement('div');
      tag.style.cssText = 'font-size:10px;opacity:0.62;margin-top:4px;font-weight:700;letter-spacing:0.04em;';
      tag.textContent = meta.detected_language === 'hi' ? 'हिन्दी (hi-IN)' : meta.detected_language === 'hinglish' ? 'HINGLISH' : 'ENGLISH (en-IN)';
      div.appendChild(tag);
    }

    if (role === 'assistant' && meta.requires_confirmation && meta.confirmation_action) {
      const actions = document.createElement('div');
      actions.className = 'vmsg-actions';
      const confirmBtn = document.createElement('button');
      confirmBtn.className = 'btn btn-coral btn-sm';
      confirmBtn.type = 'button';
      confirmBtn.textContent = `Confirm: ${meta.confirmation_action.label || 'Proceed'}`;
      confirmBtn.addEventListener('click', () => {
        confirmBtn.disabled = true;
        this.sendCommand('confirmed', 'voice', {
          confirmed: true,
          confirmation_action: meta.confirmation_action,
        });
      });
      actions.appendChild(confirmBtn);
      div.appendChild(actions);
    }

    this.messagesEl.appendChild(div);
    this.messagesEl.scrollTop = this.messagesEl.scrollHeight;
  },

  async sendCommand(text, source = 'voice', extra = {}) {
    const biz = WFV.state.activeBusiness;
    if (!biz) return;
    const idemp = extra.idempotency_key || WFV.uid('voice');

    // Pause recognizer while processing so TTS doesn't collide
    this._pauseRecognitionTemporarily();
    this.showError('');
    if (!extra.confirmed && !extra.idempotency_key) this.appendBubble('user', text);
    this.caption.textContent = `"${text}"`;
    this.setState('processing');

    try {
      const res = await WFV.api.post(`/api/businesses/${biz.id}/voice/command`, {
        text,
        session_id: this.sessionId,
        idempotency_key: idemp,
        source,
        confirmed: Boolean(extra.confirmed),
        confirmation_action: extra.confirmation_action || null,
        preferred_lang: this.preferredLang,
      });
      this.setConnectionStatus('online');
      this.sessionId = res.session_id;
      if (res.detected_language) {
        this.activeLang = res.detected_language;
        if (this.langBadge && this.preferredLang === 'auto') {
          this.langBadge.textContent = res.detected_language === 'hi' ? 'AUTO · हिन्दी' : res.detected_language === 'hinglish' ? 'AUTO · HING' : 'AUTO · EN';
        }
      }

      this.appendBubble('assistant', res.reply, res);
      this.caption.textContent = res.reply;

      // Control actions
      if (res.control_action === 'stop_listening') {
        this.stopContinuousMode(false);
      } else if (res.control_action === 'open_settings') {
        WFV.app.openSettingsModal();
      } else if (res.control_action === 'logout') {
        this.stopContinuousMode(false);
        await WFV.api.post('/api/auth/logout');
        WFV.state.user = null;
        WFV.app.showScreen('auth');
        return;
      } else if (res.control_action && res.control_action.startsWith('set_lang:')) {
        const nextLang = res.control_action.split(':')[1];
        this.setPreferredLang(nextLang);
      } else if (res.control_action === 'show_invoice' && res.data) {
        WFV.app.openInvoiceModal(res.data);
      }

      if (res.refresh_dashboard) {
        await WFV.app.refreshActiveData();
      }
      if (res.navigate === '__back__' || res.navigate === 'back') {
        WFV.app.goBackView();
      } else if (res.navigate) {
        WFV.app.navigateFromVoice(res.navigate);
      }

      if (this.ttsEnabled) {
        this.speak(res.reply, res.reply_lang || 'en-IN');
      } else {
        this.setState('idle');
        if (this.continuousMode) this._scheduleRestart(250);
      }
    } catch (err) {
      if (!navigator.onLine || err.name === 'TypeError') {
        this.setConnectionStatus('reconnecting');
        this.pendingRetryCommand = { text, source, idempotency_key: idemp };
        this.showError('Connection lost temporarily. Will retry automatically with the same transaction ID (no duplicates).');
      } else {
        this.showError(err.message || 'Voice command failed.');
      }
      this.appendBubble('assistant', `Error: ${err.message}`);
      this.setState('idle');
      if (this.continuousMode) this._scheduleRestart(1000);
    }
  },

  _pickVoice(locale) {
    const wantHi = locale.toLowerCase().startsWith('hi');
    const voices = this.availableVoices || [];
    if (wantHi) {
      return voices.find((v) => v.lang.toLowerCase() === 'hi-in')
        || voices.find((v) => v.lang.toLowerCase().startsWith('hi'))
        || null;
    }
    return voices.find((v) => v.lang.toLowerCase() === 'en-in')
      || voices.find((v) => v.lang.toLowerCase().startsWith('en'))
      || null;
  },

  speak(text, locale = 'en-IN') {
    if (!('speechSynthesis' in window)) {
      this.setState('idle');
      if (this.continuousMode) this._scheduleRestart(300);
      return;
    }
    try {
      speechSynthesis.cancel();
      const cleaned = String(text || '').replace(/₹/g, locale.startsWith('hi') ? 'रुपये ' : 'rupees ');
      const utter = new SpeechSynthesisUtterance(cleaned);
      utter.lang = locale;
      const chosen = this._pickVoice(locale);
      if (chosen) utter.voice = chosen;
      utter.rate = locale.startsWith('hi') ? 0.98 : 1.02;

      utter.onstart = () => this.setState('speaking');
      utter.onend = () => {
        this.setState('idle');
        if (this.continuousMode && !this.manualStop) {
          this._scheduleRestart(250);
        }
      };
      utter.onerror = () => {
        this.setState('idle');
        if (this.continuousMode && !this.manualStop) {
          this._scheduleRestart(400);
        }
      };
      speechSynthesis.speak(utter);
    } catch {
      this.setState('idle');
      if (this.continuousMode) this._scheduleRestart(400);
    }
  },

  async toggleContinuousMode() {
    if (this.continuousMode || this.rtcConnecting) {
      this.stopContinuousMode(true);
    } else {
      await this.startContinuousMode();
    }
  },

  async startContinuousMode() {
    if (this.rtcConnecting) return;
    this.showError('');
    this.rtcErrorMessage = '';
    this.manualStop = false;

    if (!this._isSecureVoiceContext()) {
      this.setState('idle');
      this.showError('Live microphone access requires HTTPS (or localhost). Please open WorkFlow Voice over HTTPS or type commands below.');
      return;
    }

    const biz = WFV.state.activeBusiness;
    const canTryVoqalize = Boolean(
      biz
      && navigator.onLine
      && this.voqalizeConfig
      && this.voqalizeConfig.webrtc_connect_ready
      && window.WFV.voqalizeRTC
    );

    if (canTryVoqalize) {
      const now = Date.now();
      if (now < this.rtcCooldownUntil) {
        const waitSec = Math.max(1, Math.ceil((this.rtcCooldownUntil - now) / 1000));
        const cooldownMsg = this.rtcErrorMessage
          ? `${this.rtcErrorMessage} Waiting ${waitSec}s before retrying Voqalize.`
          : `Voqalize cooldown active (${waitSec}s remaining). Using Web Speech fallback.`;
        this.showError(cooldownMsg);
        WFV.toast(`Voqalize cooldown (${waitSec}s) — using Web Speech fallback.`);
      } else {
        const rtcOk = await this._startVoqalizeWebRTC(biz);
        if (rtcOk) return;
        if (this.manualStop) return;
        // Seamless automatic fallback to existing Web Speech API
        WFV.toast('Voqalize WebRTC unavailable — using browser Web Speech fallback.');
      }
    }

    await this._startWebSpeechFallback();
  },

  async _startVoqalizeWebRTC(biz) {
    this.rtcConnecting = true;
    this.activeTransport = 'voqalize_webrtc';
    this.setState('processing', 'Connecting to Voqalize live voice…');
    this.caption.textContent = 'Establishing encrypted WebRTC audio…';

    try {
      await window.WFV.voqalizeRTC.connect(biz.id, {
        onConnected: () => {
          this.rtcConnecting = false;
          this.rtcCooldownUntil = 0;
          this.rtcErrorMessage = '';
          this.continuousMode = true;
          this.activeTransport = 'voqalize_webrtc';
          this.setConnectionStatus('online');
          this.setState('listening', 'Voqalize Live · Speak naturally (interrupt anytime)');
          this.caption.textContent = 'Connected! Speak in Hindi, English, or Hinglish.';
          const badge = document.getElementById('voice-provider-badge');
          if (badge) badge.innerHTML = '<span class="pulse-dot lime"></span><span>Voqalize Live WebRTC</span>';
        },
        onBotReady: () => {
          this.setState('listening', 'Voqalize Live · Ready & listening');
        },
        onBotStartedSpeaking: () => {
          this.setState('speaking', 'Voqalize speaking… (speak anytime to interrupt)');
        },
        onBotStoppedSpeaking: () => {
          if (this.continuousMode) {
            this.setState('listening', 'Voqalize Live · Listening…');
          }
        },
        onUserStartedSpeaking: () => {
          if (this.continuousMode) {
            this.setState('listening', 'Listening…');
          }
        },
        onUserStoppedSpeaking: () => {
          if (this.continuousMode && this.state === 'listening') {
            this.setState('processing', 'Thinking…');
          }
        },
        onUserTranscript: (text, isFinal) => {
          this.caption.textContent = text;
          if (isFinal) {
            const localCtrl = this._matchLocalControl(text);
            if (localCtrl) {
              this._handleLocalControl(localCtrl, text);
              return;
            }
            this.appendBubble('user', text);
          }
        },
        onBotTranscript: (text) => {
          this.caption.textContent = text;
          this.appendBubble('assistant', text);
          // Refresh active view from real backend DB after Cortex replies so voice mutations appear immediately.
          if (WFV.state.activeBusiness && WFV.app && typeof WFV.app.refreshActiveData === 'function') {
            Promise.resolve(WFV.app.refreshActiveData()).catch(() => {});
          }
        },
        onLocalAudioLevel: (lvl) => {
          this.rtcAudioLevel = Math.max(0, Math.min(1, lvl));
        },
        onDeviceError: (msg) => {
          this.showError(msg);
        },
        onError: (msg) => {
          this.showError(msg);
        },
        onDisconnected: () => {
          this.rtcConnecting = false;
          this.rtcAudioLevel = 0;
          if (this.activeTransport === 'voqalize_webrtc') {
            this.continuousMode = false;
            this.activeTransport = 'local';
            this.setState('idle', 'Voqalize disconnected · Tap mic to reconnect');
          }
        },
      });
      this.rtcConnecting = false;
      if (this.manualStop) {
        await window.WFV.voqalizeRTC.disconnect();
        this.activeTransport = 'local';
        return false;
      }
      this.continuousMode = true;
      this._syncMicControls();
      return true;
    } catch (err) {
      this.rtcConnecting = false;
      this.rtcAudioLevel = 0;
      this.activeTransport = 'local';
      await window.WFV.voqalizeRTC.disconnect();
      const parsedRetry = parseInt(String(err.retryAfter || ''), 10);
      const waitSeconds = Number.isFinite(parsedRetry) && parsedRetry > 15 ? parsedRetry : 15;
      this.rtcCooldownUntil = Date.now() + waitSeconds * 1000;
      const reasonMsg = err.message || 'network/CDN error';
      this.rtcErrorMessage = `Voqalize WebRTC unavailable (${reasonMsg}). Cooldown: ${waitSeconds}s.`;
      this.showError(`${this.rtcErrorMessage} Using browser Web Speech fallback.`);
      return false;
    }
  },

  async _startWebSpeechFallback() {
    this.activeTransport = 'local';
    this.consecutiveErrors = 0;
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      this.showError('Live continuous speech recognition is unavailable in this browser. Please use Chrome or Edge, or type commands below.');
      this.setState('idle');
      return;
    }

    // On desktop browsers, request a mic stream for the live Web Audio waveform + permission check.
    // On mobile browsers (especially Android Chrome), calling getUserMedia before SpeechRecognition
    // can lock the mic hardware and prevent transcripts from arriving, so let SpeechRecognition own it.
    if (!this._isMobileBrowser()) {
      try {
        if (!this.micStream && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
          this.micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
          this.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
          const src = this.audioCtx.createMediaStreamSource(this.micStream);
          this.analyser = this.audioCtx.createAnalyser();
          this.analyser.fftSize = 64;
          src.connect(this.analyser);
        }
      } catch {
        this.continuousMode = false;
        this.setState('idle');
        this.showError('Microphone permission denied. Allow microphone access in your browser to enable continuous voice mode.');
        return;
      }
    }

    this.continuousMode = true;
    this._syncMicControls();
    this._beginRecognitionCycle();
  },

  _beginRecognitionCycle() {
    if (!this.continuousMode || this.manualStop || this.state === 'speaking' || this.state === 'processing') {
      return;
    }
    // Prevent duplicate overlapping recognition sessions
    if (this.recStarting || this.recActive) {
      return;
    }
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      this._stopOnError('Speech recognition is not supported in this browser. Please type commands below.');
      return;
    }

    this._pauseRecognitionTemporarily();
    const rec = new SpeechRec();
    const locale = this._recognitionLocale();
    this.recognition = rec;
    this.recStarting = true;
    this.recActive = false;
    rec.lang = locale;
    rec.interimResults = true;
    rec.continuous = false; // Restart cleanly after each utterance so we never echo TTS
    rec.maxAlternatives = 1;

    let finalText = '';
    let interimText = '';
    let hadFatalError = false;
    let errorCode = '';

    // Watchdog: if the browser never fires onstart within 5s (common on locked Android mics), stop cleanly
    this._clearStartWatchdog();
    this.startWatchdog = setTimeout(() => {
      if (this.recognition === rec && this.recStarting && !this.recActive && !this.manualStop) {
        this._stopOnError('Speech recognition did not start on this device. Check microphone permission and try again, or type below.');
      }
    }, 5000);

    rec.onstart = () => {
      if (this.recognition !== rec) return;
      this._clearStartWatchdog();
      this.recStarting = false;
      this.recActive = true;
      this.consecutiveErrors = 0;
      this.setState('listening');
      this.caption.textContent = locale === 'hi-IN'
        ? 'सुन रही हूँ… हिन्दी, English या Hinglish में बोलें'
        : 'Listening continuously… speak a command';
    };

    rec.onresult = (event) => {
      if (this.recognition !== rec) return;
      interimText = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const result = event.results[i];
        const piece = (result && result[0] && result[0].transcript) || '';
        if (result && result.isFinal) finalText += piece;
        else interimText += piece;
      }
      const liveText = (finalText || interimText || 'Listening…').trim();
      this.caption.textContent = liveText;
    };

    rec.onerror = (event) => {
      if (this.recognition !== rec) return;
      this._clearStartWatchdog();
      this.recStarting = false;
      errorCode = String((event && event.error) || 'unknown');
      if (errorCode === 'not-allowed' || errorCode === 'service-not-allowed') {
        hadFatalError = true;
        this._stopOnError('Microphone access was blocked or denied. Allow microphone access in browser settings and tap Mic ON to retry.');
      } else if (errorCode === 'audio-capture') {
        hadFatalError = true;
        this._stopOnError('No working microphone was detected on this device. Check your mic or type a command below.');
      } else if (errorCode === 'language-not-supported') {
        hadFatalError = true;
        this._stopOnError(`Speech language "${locale}" is not supported on this device. Try switching language or typing below.`);
      } else if (errorCode === 'network') {
        this.consecutiveErrors += 1;
        this.setConnectionStatus('reconnecting');
        if (this.consecutiveErrors >= 3) {
          hadFatalError = true;
          this._stopOnError('Speech recognition network error persisted. Please check your connection or type commands below.');
        } else if (!this.rtcErrorMessage) {
          this.showError('Speech recognition network hiccup — reconnecting automatically…');
        }
      } else if (errorCode === 'no-speech' || errorCode === 'aborted') {
        if (this._isMobileBrowser()) {
          this.consecutiveErrors += 1;
          if (errorCode === 'no-speech' && this.consecutiveErrors >= 3) {
            hadFatalError = true;
            this._stopOnError('No speech was detected. Tap the microphone to try again, or type a command below.');
          }
        }
      } else {
        this.consecutiveErrors += 1;
        if (this.consecutiveErrors >= 3) {
          hadFatalError = true;
          this._stopOnError(`Speech recognition error (${errorCode}). Tap the microphone to try again, or type below.`);
        }
      }
    };

    rec.onend = () => {
      if (this.recognition !== rec) return;
      this._clearStartWatchdog();
      this.recognition = null;
      this.recStarting = false;
      this.recActive = false;

      const spoken = (finalText || (this._isMobileBrowser() ? interimText : '')).trim();
      if (spoken) {
        this.consecutiveErrors = 0;
        const localCtrl = this._matchLocalControl(spoken);
        if (localCtrl) {
          this._handleLocalControl(localCtrl, spoken);
          return;
        }
        this.sendCommand(spoken, 'voice');
      } else if (this.continuousMode && !this.manualStop && !this.micMuted && !hadFatalError) {
        // Guard against infinite unexpected-stop restart loops on mobile browsers
        if (this._isMobileBrowser() && this.consecutiveErrors >= 3) {
          this._stopOnError('Speech recognition stopped unexpectedly. Tap the microphone to try again, or type below.');
          return;
        }
        this._scheduleRestart(this._isMobileBrowser() ? 450 : 350);
      } else if (!this.continuousMode) {
        this.setState('idle');
      }
    };

    try {
      rec.start();
    } catch (err) {
      this._clearStartWatchdog();
      this.recStarting = false;
      this.recActive = false;
      this.recognition = null;
      this.consecutiveErrors += 1;
      if (this.consecutiveErrors >= 3 || this._isMobileBrowser()) {
        const detail = err && err.message ? ` (${err.message})` : '';
        this._stopOnError(`Could not start microphone speech recognition${detail}. Tap the microphone to retry or type below.`);
      } else if (this.continuousMode && !this.manualStop) {
        this._scheduleRestart(700);
      }
    }
  },

  _pauseRecognitionTemporarily() {
    this._clearStartWatchdog();
    if (this.restartTimer) {
      clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
    this.recStarting = false;
    this.recActive = false;
    if (this.recognition) {
      const old = this.recognition;
      this.recognition = null;
      old.onstart = null;
      old.onresult = null;
      old.onerror = null;
      old.onend = null;
      try { old.stop(); } catch {}
    }
  },

  _scheduleRestart(delayMs = 300) {
    if (this.restartTimer) clearTimeout(this.restartTimer);
    this.restartTimer = setTimeout(() => {
      this.restartTimer = null;
      if (this.continuousMode && !this.manualStop && this.state !== 'speaking' && this.state !== 'processing') {
        this._beginRecognitionCycle();
      }
    }, delayMs);
  },

  stopContinuousMode(showNotice = true) {
    this._clearStartWatchdog();
    this._cancelSpeechOutput();
    this.manualStop = true;
    this.rtcConnecting = false;
    this.recStarting = false;
    this.recActive = false;
    this.continuousMode = false;
    this.micMuted = false;
    this.rtcAudioLevel = 0;
    this._pauseRecognitionTemporarily();
    if (window.WFV.voqalizeRTC && (window.WFV.voqalizeRTC.isConnected() || this.activeTransport === 'voqalize_webrtc')) {
      window.WFV.voqalizeRTC.disconnect();
    }
    this.activeTransport = 'local';
    if (this.micStream) {
      this.micStream.getTracks().forEach((t) => t.stop());
      this.micStream = null;
    }
    if (this.audioCtx) {
      try { this.audioCtx.close(); } catch {}
      this.audioCtx = null;
    }
    this.analyser = null;
    this.setState('idle');
    const badge = document.getElementById('voice-provider-badge');
    if (badge) {
      if (this.voqalizeConfig && this.voqalizeConfig.webrtc_connect_ready) {
        badge.innerHTML = '<span class="pulse-dot lime"></span><span>Voqalize WebRTC Ready</span>';
      } else if (this.voqalizeConfig && this.voqalizeConfig.embed_enabled && this.voqalizeConfig.publishable_key) {
        badge.innerHTML = '<span class="pulse-dot lime"></span><span>Voqalize Managed + HI/EN</span>';
      } else {
        badge.innerHTML = '<span class="pulse-dot coral"></span><span>Voice Engine · HI / EN</span>';
      }
    }
    if (showNotice) {
      WFV.toast('Voice listening turned off.');
      this.caption.textContent = 'Microphone off · Tap once to resume anytime';
    }
  },

  startWaveLoop() {
    let phase = 0;
    const draw = () => {
      if (this.ctx && this.canvas) {
        const w = this.canvas.width;
        const h = this.canvas.height;
        this.ctx.clearRect(0, 0, w, h);

        const bars = 32;
        const gap = w / bars;
        let data = null;
        if (this.analyser && this.state === 'listening') {
          data = new Uint8Array(this.analyser.frequencyBinCount);
          this.analyser.getByteFrequencyData(data);
        }

        const color =
          this.state === 'listening' ? '#F05A3E'
          : this.state === 'processing' ? '#FFD166'
          : '#C9F158';

        this.ctx.fillStyle = color;
        for (let i = 0; i < bars; i++) {
          let amp = 0.14;
          if (data) {
            amp = Math.max(0.14, (data[i % data.length] || 0) / 255);
          } else if (this.activeTransport === 'voqalize_webrtc' && this.state === 'listening' && this.rtcAudioLevel > 0.01) {
            const wave = 0.65 + 0.35 * Math.abs(Math.sin(phase * 3.1 + i * 0.42));
            amp = Math.max(0.14, Math.min(1, this.rtcAudioLevel * 2.2 * wave));
          } else if (this.state === 'speaking') {
            amp = 0.25 + Math.abs(Math.sin(phase * 3.4 + i * 0.48)) * 0.65;
          } else if (this.state === 'processing') {
            amp = 0.22 + Math.abs(Math.sin(phase * 4 + i * 0.35)) * 0.35;
          } else {
            amp = this.continuousMode
              ? 0.18 + Math.abs(Math.sin(phase * 1.6 + i * 0.28)) * 0.16
              : 0.10 + Math.abs(Math.sin(phase + i * 0.28)) * 0.08;
          }
          const bh = Math.max(5, amp * (h - 12));
          const x = i * gap + gap * 0.28;
          const y = (h - bh) / 2;
          this.ctx.beginPath();
          this.ctx.roundRect(x, y, Math.max(3, gap * 0.44), bh, 4);
          this.ctx.fill();
        }
        phase += 0.06;
      }
      this.rafId = requestAnimationFrame(draw);
    };
    draw();
  },
};

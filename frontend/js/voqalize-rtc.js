/* Browser-side Voqalize WebRTC client using native ES Modules + Import Map (no Node.js).
 *
 * Uses verified versions from esm.sh:
 *   - @pipecat-ai/client-js@1.20.0
 *   - @voqalize/client-transport@0.6.0
 *
 * Security:
 *   - Calls our authenticated FastAPI POST /api/businesses/{id}/voice/connect
 *     using the existing HttpOnly session cookie (credentials: 'same-origin').
 *   - Never handles API keys, agent secrets, or raw single-use connection tickets.
 *   - Gracefully reports CDN/network/connect failures so voice.js falls back to Web Speech API.
 */
window.WFV = window.WFV || {};

let _modulesPromise = null;
let _sdk = null;
let _client = null;
let _mediaManager = null;
let _connected = false;
let _activeBusinessId = null;

async function _loadModules() {
  if (_sdk) return _sdk;
  if (!_modulesPromise) {
    _modulesPromise = Promise.all([
      import('@pipecat-ai/client-js'),
      import('@voqalize/client-transport'),
    ])
      .then(([pipecatMod, transportMod]) => {
        if (!pipecatMod.PipecatClient || !transportMod.createVoqalizeTransport) {
          throw new Error('Voqalize WebRTC module exports are incomplete.');
        }
        _sdk = {
          PipecatClient: pipecatMod.PipecatClient,
          createVoqalizeTransport: transportMod.createVoqalizeTransport,
          VoqalizeMediaManager: transportMod.VoqalizeMediaManager,
        };
        return _sdk;
      })
      .catch((err) => {
        _modulesPromise = null;
        throw err;
      });
  }
  return _modulesPromise;
}

function _attachRemoteAudio(track, audioEl) {
  if (!track || !audioEl) return;
  try {
    const stream = new MediaStream([track]);
    audioEl.srcObject = stream;
    const playPromise = audioEl.play();
    if (playPromise && typeof playPromise.catch === 'function') {
      playPromise.catch(() => {
        // Browser autoplay policy blocked audio until user gesture
      });
    }
  } catch {
    // Ignore track attach errors safely
  }
}

window.WFV.voqalizeRTC = {
  isLoaded() {
    return Boolean(_sdk);
  },

  isConnected() {
    return _connected;
  },

  activeBusinessId() {
    return _activeBusinessId;
  },

  async ensureLoaded() {
    await _loadModules();
    return true;
  },

  async connect(businessId, handlers = {}) {
    if (!businessId) throw new Error('No active business selected.');

    console.info('[WFV-RTC] Loading official ES modules...');
    const { PipecatClient, createVoqalizeTransport, VoqalizeMediaManager } = await _loadModules();
    console.info('[WFV-RTC] Requesting session from /api/businesses/' + businessId + '/voice/connect');

    // 2. Request short-lived WebRTC connection params from authenticated FastAPI backend
    const res = await fetch(`/api/businesses/${businessId}/voice/connect`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
    });

    let serverData = null;
    try {
      serverData = await res.json();
    } catch {
      serverData = null;
    }

    if (!res.ok || !serverData) {
      const msg = (serverData && (serverData.detail || serverData.message)) || `Connection setup failed (${res.status}).`;
      const err = new Error(msg);
      err.status = res.status;
      err.retryAfter = (res.headers && res.headers.get('Retry-After')) || '';
      throw err;
    }

    if (!serverData.webrtc_request_params) {
      throw new Error('Server response is missing WebRTC request parameters.');
    }

    const sessionId = serverData.session_id || 'unknown';
    console.info('[WFV-RTC] Backend returned session_id=' + sessionId + ' (has_ice_config=' + Boolean(serverData.ice_config) + ')');

    // 3. Clean up any prior session
    if (_client) {
      await this.disconnect();
    }

    // 4. Bind dedicated speaker playback element
    const audioEl = document.getElementById('voqalize-remote-audio');
    _mediaManager = new VoqalizeMediaManager();
    if (audioEl && typeof _mediaManager.bindOutputElement === 'function') {
      _mediaManager.bindOutputElement(audioEl);
    }

    const transport = createVoqalizeTransport({
      mediaManager: _mediaManager,
      keepAcrossPageLoads: false,
    });

    let lastFinalUserText = '';
    let lastFinalBotText = '';

    _client = new PipecatClient({
      transport,
      enableMic: true,
      enableCam: false,
      callbacks: {
        onConnected: () => {
          _connected = true;
          _activeBusinessId = businessId;
          console.info('[WFV-RTC] WebRTC connected (session_id=' + sessionId + ').');
          handlers.onConnected && handlers.onConnected();
        },
        onDisconnected: () => {
          _connected = false;
          _activeBusinessId = null;
          console.info('[WFV-RTC] WebRTC disconnected (session_id=' + sessionId + ').');
          handlers.onDisconnected && handlers.onDisconnected();
        },
        onTransportStateChanged: (state) => {
          console.info('[WFV-RTC] transport_state=' + state + ' (session_id=' + sessionId + ')');
        },
        onBotReady: () => {
          console.info('[WFV-RTC] Bot pipeline ready (session_id=' + sessionId + ').');
          handlers.onBotReady && handlers.onBotReady();
        },
        onBotStartedSpeaking: () => {
          handlers.onBotStartedSpeaking && handlers.onBotStartedSpeaking();
        },
        onBotStoppedSpeaking: () => {
          handlers.onBotStoppedSpeaking && handlers.onBotStoppedSpeaking();
        },
        onUserStartedSpeaking: () => {
          handlers.onUserStartedSpeaking && handlers.onUserStartedSpeaking();
        },
        onUserStoppedSpeaking: () => {
          handlers.onUserStoppedSpeaking && handlers.onUserStoppedSpeaking();
        },
        onUserTranscript: (data) => {
          const text = (data && data.text ? String(data.text) : '').trim();
          if (!text) return;
          if (data.final) {
            if (text !== lastFinalUserText) {
              lastFinalUserText = text;
              handlers.onUserTranscript && handlers.onUserTranscript(text, true);
            }
          } else {
            handlers.onUserTranscript && handlers.onUserTranscript(text, false);
          }
        },
        onBotTranscript: (data) => {
          const text = (data && data.text ? String(data.text) : '').trim();
          if (!text) return;
          if (text !== lastFinalBotText) {
            lastFinalBotText = text;
            handlers.onBotTranscript && handlers.onBotTranscript(text);
          }
        },
        onTrackStarted: (track, participant) => {
          const kind = (track && track.kind) || 'unknown';
          const dir = participant && participant.local ? 'local' : 'remote';
          console.info('[WFV-RTC] track_started dir=' + dir + ' kind=' + kind + ' (session_id=' + sessionId + ')');
          if (track && track.kind === 'audio' && (!participant || !participant.local)) {
            _attachRemoteAudio(track, audioEl);
            handlers.onRemoteAudioStarted && handlers.onRemoteAudioStarted();
          }
        },
        onLocalAudioLevel: (level) => {
          handlers.onLocalAudioLevel && handlers.onLocalAudioLevel(Number(level || 0));
        },
        onDeviceError: (err) => {
          const message = (err && (err.message || err.type)) || 'Microphone permission or device error.';
          console.warn('[WFV-RTC] device_error (session_id=' + sessionId + '):', message);
          handlers.onDeviceError && handlers.onDeviceError(message);
        },
        onError: (err) => {
          const message = (err && (err.message || (err.data && err.data.error))) || 'Voqalize voice session error.';
          console.warn('[WFV-RTC] client_error (session_id=' + sessionId + '):', message);
          handlers.onError && handlers.onError(message);
        },
      },
    });

    // 5. Map snake_case FastAPI/Voqalize response -> camelCase SmallWebRTCTransportConnectionOptions.
    // Pass a browser Request object as `endpoint` so @pipecat-ai/client-js@1.20.0 does not crash
    // calling `.entries()` on a plain JSON headers object (and lodash.cloneDeep in negotiate()
    // cannot strip Headers prototype methods). Verified compatible with BOTH negotiate() (POST)
    // and flushIceCandidates() (PATCH) in @voqalize/client-transport@0.6.0.
    const rawParams = serverData.webrtc_request_params;
    const connectOptions = {};
    if (typeof rawParams === 'string') {
      connectOptions.webrtcRequestParams = { endpoint: rawParams };
    } else if (rawParams && typeof rawParams.endpoint === 'string') {
      const offerRequest = new Request(rawParams.endpoint, {
        method: 'POST',
        mode: 'cors',
        headers: new Headers({
          'Content-Type': 'application/json',
          ...(rawParams.headers || {}),
        }),
      });
      connectOptions.webrtcRequestParams = { endpoint: offerRequest };
    } else {
      connectOptions.webrtcRequestParams = rawParams;
    }
    if (serverData.ice_config) {
      connectOptions.iceConfig = serverData.ice_config;
    }

    // Safe, read-only observer for DataChannel & ICE/SDP state (never alters behavior or logs URLs/tokens)
    let diagTimer = null;
    try {
      diagTimer = setTimeout(() => {
        if (!_connected) {
          const pcState = transport && transport.pc ? transport.pc.connectionState : 'none';
          const iceState = transport && transport.pc ? transport.pc.iceConnectionState : 'none';
          const sigState = transport && transport.pc ? transport.pc.signalingState : 'none';
          const dcState = transport && transport.dc ? transport.dc.readyState : 'none';
          console.warn(
            '[WFV-RTC] Still not connected after 12s (session_id=' + sessionId +
            ', pc=' + pcState + ', ice=' + iceState + ', sig=' + sigState + ', dc=' + dcState + ')'
          );
        }
      }, 12000);

      console.info('[WFV-RTC] Starting WebRTC handshake (session_id=' + sessionId + ')...');
      await _client.connect(connectOptions);
      if (diagTimer) clearTimeout(diagTimer);
      const pcState = transport && transport.pc ? transport.pc.connectionState : 'unknown';
      const dcState = transport && transport.dc ? transport.dc.readyState : 'unknown';
      console.info('[WFV-RTC] connect() resolved (session_id=' + sessionId + ', pc=' + pcState + ', dc=' + dcState + ').');
    } catch (err) {
      if (diagTimer) clearTimeout(diagTimer);
      const status = err && typeof err.status !== 'undefined' ? String(err.status) : 'none';
      const causeMsg = err && err.cause ? (err.cause.message || err.cause.status || err.cause.name || '') : '';
      console.warn(
        '[WFV-RTC] connect() failed (session_id=' + sessionId + ', sdp_status=' + status + '):',
        (err && err.message) || err,
        causeMsg ? '| cause=' + String(causeMsg) : ''
      );
      _connected = false;
      _activeBusinessId = null;
      _client = null;
      throw err;
    }

    return {
      sessionId: serverData.session_id || null,
    };
  },

  setMicEnabled(enabled) {
    if (_client && typeof _client.enableMic === 'function') {
      try {
        _client.enableMic(Boolean(enabled));
        return true;
      } catch {
        return false;
      }
    }
    return false;
  },

  async disconnect() {
    const c = _client;
    _client = null;
    _connected = false;
    _activeBusinessId = null;
    if (c && typeof c.disconnect === 'function') {
      try {
        await c.disconnect();
      } catch {
        // Ignore teardown errors
      }
    }
    const audioEl = document.getElementById('voqalize-remote-audio');
    if (audioEl) {
      try {
        audioEl.pause();
        audioEl.srcObject = null;
      } catch {
        // Ignore cleanup errors
      }
    }
  },
};

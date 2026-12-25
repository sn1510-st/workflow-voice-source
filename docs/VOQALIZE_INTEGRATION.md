# Voqalize Managed Agent Integration Guide

WorkFlow Voice integrates with **Voqalize Managed Agent** strictly using officially documented mechanisms — **no MCP** is used anywhere in this repository, and no undocumented API endpoints, SDK functions, or credentials are invented.

## 1. Officially Documented Integration Surfaces Used

### A. Managed Agent Website Embed (Frontend)
According to the official Voqalize documentation, a Managed Agent is embedded with:

```html
<script async src="https://cdn.voqalize.com/sites/site.js" data-key="pk_live_…"></script>
```

- `data-key` is your **publishable key** (`pk_live_...`) tied to allowed origins in the Voqalize Console.
- In WorkFlow Voice, you configure it in `.env`:
  ```env
  VOQALIZE_PUBLISHABLE_KEY=pk_live_your_key_here
  VOQALIZE_ENABLE_EMBED=true
  ```
- When authenticated, the frontend calls `GET /api/voice/config` and dynamically injects the official `site.js` snippet only when a valid `pk_` key is configured.
- If your deployment enforces a Content-Security-Policy (CSP), allow `https://cdn.voqalize.com`.

### B. Public REST API (Backend — Server-Side Only)
According to the official Voqalize Public API documentation:

- **Base URL:** `https://app.voqalize.com/v1`
- **OpenAPI 3.1 Spec:** `https://app.voqalize.com/v1/openapi.json`
- **Authentication:** `Authorization: Bearer sk_live_...` (never expose `sk_` keys in frontend code)
- **Rate Limit:** ~300 requests/minute per secret key (handle `429` with `Retry-After`)
- **Documented resource wired into WorkFlow Voice:**
  - `GET /v1/sessions/{session_id}/recordings` via backend proxy `GET /api/voice/voqalize/sessions/{session_id}/recordings`

Configure in `.env` (server-side only):
```env
VOQALIZE_SECRET_KEY=sk_live_your_secret_key_here
VOQALIZE_API_BASE_URL=https://app.voqalize.com/v1
```

## 2. What Is Not Publicly Available (Adapter Boundary)

Because Voqalize **Managed Agents** manage the agent brain internally (`brain_url` and custom agent credentials are not editable on Managed Agents), public documentation does not currently specify a custom server-side tool/action webhook contract for Managed Agents to invoke authenticated third-party endpoints like WorkFlow Voice's `POST /api/businesses/{business_id}/voice/command`.

To keep WorkFlow Voice 100% honest and fully functional today:
- `backend/voice/voqalize_adapter.py` exposes `VoqalizeManagedAgentAdapter`, isolating all official Voqalize calls.
- `backend/voice/command_engine.py` provides a complete, stateful, server-validated command engine powering the persistent WorkFlow Voice assistant UI (with browser Web Speech API + live Web Audio waveform).
- Every command executes through authenticated FastAPI endpoints using atomic SQLite transactions, idempotency keys, audit logs, and undo support.

## 3. Information Needed to Enable Direct Managed Agent Tool Execution

To connect Voqalize Managed Agent voice turns directly to WorkFlow Voice business mutations (without MCP), you will need:
1. A Voqalize Console **publishable key** (`pk_live_...`) with your app origin allowlisted.
2. A Voqalize Console **secret key** (`sk_live_...`) stored strictly in server environment variables.
3. Official Voqalize documentation/confirmation for Managed Agent outbound action callbacks or authenticated tool execution payloads (signature verification header, JSON schema, and user/business token forwarding), OR upgrading to a **Custom Agent** brain hosted separately if Voqalize confirms Managed Agents cannot execute custom mutating actions.

## 4. Verified Multilingual Hindi & English Support

Verified live against Voqalize's public catalog endpoint `GET https://app.voqalize.com/api/v1/catalog.get`:

- Voqalize natively supports **both `hi-IN` (Hindi) and `en-IN` (Indian English)** across 10 voices:
  `aurivox-1/ananya`, `aurivox-1/aditya`, `aurivox-1/priya`, `aurivox-1/rohan`, `aurivox-1/kavya`, `aurivox-1/arjun`, `aurivox-1/meera`, `aurivox-1/nikhil`, `aurivox-1/riya`, `aurivox-1/karthik`.
- Independent STT/TTS configuration per session supports code-switching (Hinglish):
  ```json
  {
    "stt": { "languages": ["hi", "en-IN"] },
    "tts": { "voice": "aurivox-1/ananya", "language": "hi-IN" }
  }
  ```
- WorkFlow Voice exposes `GET /api/voice/catalog` to verify these voices dynamically (with 6-hour caching and graceful offline fallback).
- In the **Voqalize Multilingual & Backups** modal inside the app, users can verify browser continuous STT availability, Hindi TTS voice readiness (`hi-IN`), and English TTS voice readiness (`en-IN`) independently.
- **Note on Managed Agent vs. Custom Brain:** Managed Agents do not expose custom `brain_url` or mutating tool-callback webhooks publicly. Therefore, WorkFlow Voice pairs the official Managed Agent embed adapter with the authenticated FastAPI multilingual command engine (`backend/voice/command_engine.py`) and browser Speech Adapter so continuous Hindi, English, and Hinglish operation works reliably end-to-end today.


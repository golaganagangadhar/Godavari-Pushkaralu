# YatraVaani — Smart QR-Based Multilingual Voice Assistant for Pilgrim Information

A working hackathon prototype implementing **3 Doors, 1 Verified Brain** for low-literacy and non-local pilgrims (Telugu, Hindi, Odia, Tamil, and English).

## Project Deliverables Created
- **`backend/server.py`** — Zero-dependency Python server unifying QR Web, WhatsApp webhook, Phone IVR webhook, Official KB matching, and Human Helpdesk queue.
- **`backend/qr_svg.py`** — Pure-Python offline QR code SVG generator (no internet required).
- **`data/verified_kb.json`** — Official verified knowledge base with `source`, `approver`, `last_updated`, `expires_at`, and gate-specific directions.
- **`frontend/index.html`** — Mobile-first Pilgrim QR Voice Assistant with spoken language buttons, microphone voice input/output (Web Speech API), picture buttons, and Emergency SOS handover.
- **`frontend/dashboard.html`** — Live Human Helpdesk queue (showing Gate ID, language, translated summary, reason) + Official Control Room Gate Closure toggle + analytics.
- **`frontend/channels.html`** — Interactive **WhatsApp Voice/Text Bot** & **Basic Phone Call IVR** simulator hitting the exact same backend.
- **`poster/printable_qr_poster.html`** & **`poster/QR_Godavari_Ghat_Gate_2.svg`** — Printable A4 QR Poster with big helpline number and location tag.
- **`presentation/YatraVaani_Hackathon_Deck.pptx`** — Ready-to-present 10-slide hackathon pitch deck.

## How to Run the Demo
Double-click `run_demo.bat` or run:
```bash
python backend/server.py
```
Then open in Chrome/Edge (recommended for Web Speech API voice):
- **Pilgrim QR App (Gate 2):** `http://localhost:8000/?loc=ghat_gate_2`
- **Helpdesk & Admin Control Room:** `http://localhost:8000/dashboard` (keep open in a second tab/window!)
- **WhatsApp & Phone IVR Sim:** `http://localhost:8000/channels`
- **Printable A4 QR Poster:** `http://localhost:8000/poster`

## 90-Second Hackathon Demo Script
1. **Show the Printed A4 Poster** (`http://localhost:8000/poster`) — point out the Gate 2 QR, toll-free helpline number (`1800-425-2027`), and picture icons.
2. **Multilingual Voice Query** (`/?loc=ghat_gate_2`) — tap **ଓଡ଼ିଆ (Odia)** or **हिन्दी (Hindi)**, hear the welcome, ask or tap *Ghat Timings* or *Nearest Toilet*.
3. **Live Official Override** (`/dashboard`) — click **Simulate Crowd Closure (Close Gate 2)**, re-ask Ghat Timings on the Pilgrim screen, and show it immediately redirects to Gate 3.
4. **Zero-Hallucination & Emergency Handover** — ask about *"VIP helicopter passes"* or press the red **Emergency SOS** button, then show `/dashboard` instantly receiving the ticket with **Gate 2 Location + English Summary**.

"""
YatraVaani — FastAPI + WebSocket Real-Time Toll-Free IVR & Multilingual Backend.

Stack Implementation:
  - Backend           : Python + FastAPI + Uvicorn + WebSockets
  - Phone-call IVR    : WS /ws/ivr/call, WS /ws/exotel/voice, /api/exotel/*, /api/twilio/voice, /api/ivr/webhook
  - WhatsApp          : WhatsApp Business Cloud API (/api/whatsapp/webhook)
  - Speech-to-Text    : AI4Bharat / Bhashini or Whisper API (+ Browser Indic STT fallback)
  - Language NLP      : Verified 5-language engine (te, hi, or, ta, en) from server.py
  - Storage           : SQLite initially (data/yatravaani.db), PostgreSQL-ready (storage.py)
  - Voice Response    : Indic Neural TTS (edge-tts / AI4Bharat Indic-TTS / gTTS fallback)
  - Frontend          : QR Web App (/), Channels & Dialpad (/channels), Helpdesk Dashboard (/dashboard), Poster (/poster)
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import server as core  # noqa: E402
from qr_svg import generate_qr_svg  # noqa: E402
from speech_pipeline import (  # noqa: E402
    get_speech_capabilities,
    pcm16_rms,
    synthesize_indic_speech,
    transcribe_pcm_audio,
)
from storage import (  # noqa: E402
    get_recent_ivr_calls,
    get_storage_config,
    init_db,
    log_ivr_turn,
    start_call_session,
    update_call_session,
)

DTMF_LANG_MAP = {"1": "te", "2": "hi", "3": "or", "4": "ta", "5": "en"}
IVR_LANG_PROMPTS = {
    "te": "మీరు తెలుగు ఎంచుకున్నారు. మీకు ఏ సమాచారం లేదా సేవ కావాలి? ఖాళీ ఘాట్ కోసం 6, సమయాల కోసం 7, నీరు మరియు మరుగుదొడ్ల కోసం 8, వైద్యం లేదా అన్నదానం కోసం 9, అధికారితో మాట్లాడటానికి 0 నొక్కండి — లేదా మాట్లాడండి.",
    "hi": "आपने हिन्दी चुनी है। बताइए आपको क्या सेवा या जानकारी चाहिए? खाली घाट जानने के लिए 6, घाट समय के लिए 7, पानी और शौचालय के लिए 8, मेडिकल और भोजन के लिए 9, अधिकारी से बात करने के लिए 0 दबाएं — या बोलें।",
    "or": "ଆପଣ ଓଡ଼ିଆ ବାଛିଛନ୍ତି। ଆପଣଙ୍କୁ କେଉଁ ସେବା କିମ୍ବା ସୂଚନା ଦରକାର? ଖାଲି ଘାଟ ପାଇଁ 6, ସମୟ ପାଇଁ 7, ପାଣି ଓ ଶୌଚାଳୟ ପାଇଁ 8, ମେଡିକାଲ ଓ ଅନ୍ନଦାନ ପାଇଁ 9, ଅଧିକାରୀଙ୍କ ପାଇଁ 0 ଦବାନ୍ତୁ — କିମ୍ବା କୁହନ୍ତୁ।",
    "ta": "நீங்கள் தமிழ் தேர்ந்தெடுத்துள்ளீர்கள். உங்களுக்கு என்ன சேவை அல்லது தகவல் வேண்டும்? காலி படித்துறைக்கு 6, நேரத்திற்கு 7, தண்ணீர் மற்றும் கழிப்பறைக்கு 8, மருத்துவம் மற்றும் உணவுக்கு 9, அதிகாரியுடன் பேச 0 அழுத்தவும் — அல்லது பேசுங்கள்.",
    "en": "You selected English. What service or information do you need? Press 6 for least crowded ghat, 7 for timings, 8 for water and toilets, 9 for medical and food, 0 for live Helpdesk officer — or speak your question.",
}


def _public_base_for_fastapi(request: Request) -> str:
    if core.STATE["public_url"]:
        return core.STATE["public_url"].rstrip("/")
    proto = request.headers.get("x-forwarded-proto", "http")
    host = request.headers.get("host", "localhost:8000")
    return f"{proto}://{host}".rstrip("/")


async def _read_any_params(request: Request) -> dict[str, str]:
    merged: dict[str, str] = {k: v for k, v in request.query_params.items()}
    if request.method in ("POST", "PUT"):
        raw = (await request.body()).decode("utf-8", errors="ignore")
        ctype = request.headers.get("content-type", "")
        if "json" in ctype.lower() and raw.strip().startswith("{"):
            try:
                body_json = json.loads(raw)
                merged.update({str(k): str(v) for k, v in body_json.items()})
            except Exception:
                pass
        elif raw:
            merged.update({k: v[0] for k, v in urllib.parse.parse_qs(raw).items() if v})
    return merged


@asynccontextmanager
async def lifespan(_: FastAPI):
    core._load_runtime_state()
    init_db(core.KB)
    port = int(os.environ.get("PORT", "8000"))
    core._start_public_tunnel(port)
    yield
    core._save_runtime_state()
    core._stop_tunnel()


app = FastAPI(
    title="YatraVaani — Real-Time Multilingual Pilgrim Voice Assistant & Toll-Free IVR",
    version="2.0.0",
    description="FastAPI + WebSocket Streaming IVR, WhatsApp Cloud API, SQLite Storage, and Indic TTS.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# -------------------- HTML Pages --------------------

@app.get("/")
def page_index() -> FileResponse:
    return FileResponse(core.FRONTEND_DIR / "index.html")


@app.get("/demo")
def page_demo() -> FileResponse:
    return FileResponse(core.FRONTEND_DIR / "demo_frame.html")


@app.get("/map")
def page_map() -> FileResponse:
    return FileResponse(core.FRONTEND_DIR / "map.html")


@app.get("/dashboard")
def page_dashboard() -> FileResponse:
    return FileResponse(core.FRONTEND_DIR / "dashboard.html")


@app.get("/channels")
def page_channels() -> FileResponse:
    return FileResponse(core.FRONTEND_DIR / "channels.html")


@app.get("/poster")
def page_poster() -> FileResponse:
    return FileResponse(core.POSTER_DIR / "printable_qr_poster.html")


@app.get("/sw.js")
def page_sw() -> FileResponse:
    return FileResponse(core.FRONTEND_DIR / "sw.js", media_type="application/javascript; charset=utf-8")


@app.get("/api/offline-kb")
def api_offline_kb() -> dict[str, Any]:
    return core.get_offline_kb_bundle()


# -------------------- Config, Health, QR & Indic TTS --------------------

@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "YatraVaani",
        "framework": "FastAPI",
        "storage": get_storage_config(),
        "speech": get_speech_capabilities(),
        "ghat_gate_2_open": core.STATE["ghat_gate_2_open"],
    }


@app.get("/api/config")
def api_config(request: Request) -> dict[str, Any]:
    quick_buttons = [
        {"id": e["id"], "icon": e["icon"], "labels": e["quick_label"]}
        for e in core.KB["entries"]
        if e.get("show_quick", True)
    ]
    port = int(os.environ.get("PORT", "8000"))
    lan_ips = core._get_all_lan_ips()
    req_proto = request.headers.get("x-forwarded-proto", request.url.scheme or "http").split(",")[0].strip()
    req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    public_url = core.STATE["public_url"]
    tunnel_status = core.STATE["tunnel_status"]
    if not public_url and (os.environ.get("VERCEL") == "1" or req_proto == "https") and req_host:
        public_url = f"https://{req_host}".rstrip("/")
        tunnel_status = "connected"
    return {
        "metadata": core.KB["metadata"],
        "languages": core.KB["languages"],
        "locations": core.KB["locations"],
        "quick_buttons": quick_buttons,
        "ghat_gate_2_open": core.STATE["ghat_gate_2_open"],
        "lan_url": f"http://{lan_ips[0]}:{port}",
        "lan_urls": [f"http://{ip}:{port}" for ip in lan_ips],
        "offline_mode": os.environ.get("YATRA_OFFLINE_MODE") == "1",
        "rag": core.get_rag_stats(core.RAG_INDEX),
        "public_url": public_url,
        "tunnel_status": tunnel_status,
        "framework": "FastAPI",
        "storage": get_storage_config(),
        "speech": get_speech_capabilities(),
        "whatsapp_cloud_configured": bool(
            os.environ.get("WHATSAPP_ACCESS_TOKEN") and os.environ.get("WHATSAPP_PHONE_NUMBER_ID")
        ),
    }


@app.get("/api/qr")
def api_qr(request: Request, loc: str = "ghat_gate_2", base: str | None = None) -> Response:
    port = int(os.environ.get("PORT", "8000"))
    host_hdr = (request.headers.get("x-forwarded-host") or request.headers.get("host") or f"localhost:{port}").split(",")[0].strip()
    proto = request.headers.get("x-forwarded-proto", request.url.scheme or "http").split(",")[0].strip()
    if core.STATE["public_url"]:
        default_base = core.STATE["public_url"]
    elif os.environ.get("VERCEL") == "1" or proto == "https":
        default_base = f"https://{host_hdr}"
    elif host_hdr.startswith(("localhost", "127.0.0.1")):
        default_base = f"http://{core._get_lan_ip()}:{port}"
    else:
        default_base = f"http://{host_hdr}"
    chosen_base = (base or default_base).rstrip("/")
    target = f"{chosen_base}/?loc={urllib.parse.quote(loc)}"
    svg = generate_qr_svg(target, scale=8, border=4).encode("utf-8")
    return Response(content=svg, media_type="image/svg+xml; charset=utf-8")


@app.get("/api/tts")
def api_tts(text: str = "", lang: str = "en") -> Response:
    audio_bytes, engine = synthesize_indic_speech(text, lang=lang)
    if not audio_bytes:
        return Response(status_code=204)
    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "public, max-age=3600",
            "X-YatraVaani-TTS-Engine": engine,
        },
    )


# -------------------- Core Knowledge / Admin / Call Bridge --------------------

@app.post("/api/ask")
async def api_ask(request: Request) -> dict[str, Any]:
    payload = await request.json()
    alts = payload.get("alternatives")
    res = core.process_query(
        query=str(payload.get("query", "")),
        lang=str(payload.get("lang", "en")),
        location_id=str(payload.get("location_id", "ghat_gate_2")),
        channel=str(payload.get("channel", "qr_web")),
        quick_id=payload.get("quick_id"),
        failed_attempts=int(payload.get("failed_attempts", 0)),
        auto_lang=bool(payload.get("auto_lang", True)),
        alternatives=[str(a) for a in alts] if isinstance(alts, list) else None,
    )
    core._save_runtime_state()
    return res


@app.post("/api/handover")
async def api_handover(request: Request) -> dict[str, Any]:
    payload = await request.json()
    lang = str(payload.get("lang", "en"))
    if lang not in core.KB["languages"]:
        lang = "en"
    loc = str(payload.get("location_id", "ghat_gate_2"))
    channel = str(payload.get("channel", "qr_web"))
    query = str(payload.get("query", "Emergency SOS Button Pressed"))
    reason = str(payload.get("reason", "Direct Emergency SOS Button"))
    priority = str(payload.get("priority", "HIGH"))
    tkt = core._create_ticket(channel, lang, loc, query, reason, priority)
    core._save_runtime_state()
    return {
        "status": "handover",
        "ticket": tkt,
        "answer": core.KB["languages"][lang]["handover_message"],
    }


@app.get("/api/helpdesk/tickets")
def api_helpdesk_tickets() -> dict[str, Any]:
    return {
        "tickets": core.STATE["tickets"],
        "ghat_gate_2_open": core.STATE["ghat_gate_2_open"],
    }


@app.post("/api/helpdesk/resolve")
async def api_helpdesk_resolve(request: Request) -> Response:
    payload = await request.json()
    tid = payload.get("ticket_id")
    reply = str(payload.get("operator_reply", "Helpdesk volunteer dispatched."))
    for t in core.STATE["tickets"]:
        if t["id"] == tid:
            t["status"] = "resolved"
            t["operator_reply"] = reply
            core._save_runtime_state()
            return JSONResponse({"ok": True, "ticket": t})
    return JSONResponse({"error": "Ticket not found"}, status_code=404)


@app.get("/api/analytics")
def api_analytics() -> dict[str, Any]:
    return {
        "analytics": core.STATE["analytics"],
        "ghat_gate_2_open": core.STATE["ghat_gate_2_open"],
        "ghats": core.STATE["ghats"],
        "live_updates": core.STATE["live_updates"],
        "open_tickets": sum(1 for t in core.STATE["tickets"] if t["status"] == "open"),
    }


@app.get("/api/live-updates")
def api_live_updates(loc: str = "all") -> dict[str, Any]:
    updates = [u for u in core.STATE["live_updates"] if loc == "all" or u["location_id"] in ("all", loc)]
    return {"updates": updates}


@app.post("/api/admin/toggle-ghat")
async def api_admin_toggle_ghat(request: Request) -> dict[str, Any]:
    payload = await request.json()
    if "open" in payload:
        core.STATE["ghat_gate_2_open"] = bool(payload["open"])
    else:
        core.STATE["ghat_gate_2_open"] = not core.STATE["ghat_gate_2_open"]
    for g in core.STATE["ghats"]:
        if g["number"] == 2:
            g["open"] = core.STATE["ghat_gate_2_open"]
    core._save_runtime_state()
    return {"ok": True, "ghat_gate_2_open": core.STATE["ghat_gate_2_open"]}


@app.post("/api/admin/set-ghat-crowd")
async def api_admin_set_crowd(request: Request) -> Response:
    payload = await request.json()
    num = int(payload.get("number", 4))
    level = str(payload.get("crowd_level", "Low"))
    wait_map = {"Low": 5, "Moderate": 20, "Heavy": 40, "Closed": 999}
    for g in core.STATE["ghats"]:
        if g["number"] == num:
            g["crowd_level"] = level
            g["wait_mins"] = int(payload.get("wait_mins", wait_map.get(level, 10)))
            g["open"] = (level != "Closed")
            core._save_runtime_state()
            return JSONResponse({"ok": True, "ghat": g})
    return JSONResponse({"error": "Ghat not found"}, status_code=404)


@app.post("/api/admin/live-update")
async def api_admin_live_update(request: Request) -> Response:
    payload = await request.json()
    msg = str(payload.get("message", "")).strip()
    if not msg:
        return JSONResponse({"error": "Message cannot be empty"}, status_code=400)
    msgs = payload.get("messages")
    if not isinstance(msgs, dict) or "en" not in msgs:
        msgs = {k: msg for k in core.KB["languages"]}
    entry = {
        "id": f"UPD-{str(uuid.uuid4())[:3].upper()}",
        "created_at": time.strftime("%H:%M:%S"),
        "location_id": str(payload.get("location_id", "all")),
        "posted_by": str(payload.get("posted_by", "Field Volunteer")),
        "messages": msgs,
    }
    core.STATE["live_updates"].insert(0, entry)
    core.STATE["live_updates"] = core.STATE["live_updates"][:5]
    core._save_runtime_state()
    return JSONResponse({"ok": True, "update": entry})


@app.post("/api/admin/clear-live-updates")
def api_admin_clear_updates() -> dict[str, Any]:
    core.STATE["live_updates"].clear()
    core._save_runtime_state()
    return {"ok": True}


@app.get("/api/call/state")
def api_call_state(ticket_id: str = "") -> dict[str, Any]:
    if ticket_id:
        return {"call": core.STATE["calls"].get(ticket_id)}
    active = [c for c in core.STATE["calls"].values() if c["status"] in ("ringing", "connected")]
    active.sort(key=lambda c: c["created_at"], reverse=True)
    return {"active_call": active[0] if active else None}


@app.post("/api/call/signal")
async def api_call_signal(request: Request) -> Response:
    payload = await request.json()
    tid = str(payload.get("ticket_id", ""))
    call = core.STATE["calls"].get(tid)
    if not call:
        return JSONResponse({"error": "Call session not found"}, status_code=404)
    action = str(payload.get("action", ""))
    if action == "offer":
        call["offer"] = payload.get("sdp")
        if call["status"] == "ended":
            call["status"] = "ringing"
    elif action == "answer":
        call["answer"] = payload.get("sdp")
        call["status"] = "connected"
    elif action == "accept":
        call["status"] = "connected"
    elif action == "candidate":
        role = payload.get("role", "caller")
        cand = payload.get("candidate")
        if cand:
            if role == "callee":
                call["callee_candidates"].append(cand)
            else:
                call["caller_candidates"].append(cand)
    elif action == "say":
        txt = str(payload.get("text", "")).strip()
        if txt:
            call["live_messages"].append({
                "id": str(uuid.uuid4())[:6],
                "sender": str(payload.get("sender", "operator")),
                "text": txt,
                "time": time.strftime("%H:%M:%S"),
            })
    elif action == "end":
        call["status"] = "ended"
        if payload.get("resolve"):
            for t in core.STATE["tickets"]:
                if t["id"] == tid:
                    t["status"] = "resolved"
                    t["operator_reply"] = "Resolved via real-time Helpdesk voice call."
    return JSONResponse({"ok": True, "call": call})


# -------------------- WhatsApp Business Cloud API --------------------

@app.get("/api/whatsapp/webhook")
def api_whatsapp_verify(
    hub_mode: str = Query("", alias="hub.mode"),
    hub_verify_token: str = Query("", alias="hub.verify_token"),
    hub_challenge: str = Query("", alias="hub.challenge"),
) -> Response:
    expected = os.environ.get("WHATSAPP_VERIFY_TOKEN", "yatravaani-verify")
    if hub_mode == "subscribe" and hub_verify_token == expected and hub_challenge:
        return PlainTextResponse(hub_challenge, status_code=200)
    return PlainTextResponse("Webhook verification failed", status_code=403)


@app.post("/api/whatsapp/webhook")
async def api_whatsapp_webhook(request: Request) -> JSONResponse:
    payload = await request.json()
    query_text = str(payload.get("text", "")).strip()
    lang = str(payload.get("lang", "hi"))
    loc_id = str(payload.get("location_id", "bus_stand"))
    sender_from = str(payload.get("from", "simulator"))
    is_meta = "entry" in payload

    if is_meta:
        try:
            val = payload["entry"][0]["changes"][0]["value"]
            messages = val.get("messages") or []
            if not messages:
                return JSONResponse({"ok": True, "ignored": "non_message_event"})
            msg = messages[0]
            sender_from = str(msg.get("from", sender_from))
            mtype = msg.get("type", "text")
            if mtype == "text":
                query_text = msg.get("text", {}).get("body", "")
            elif mtype == "interactive":
                inter = msg.get("interactive", {})
                query_text = (inter.get("button_reply") or inter.get("list_reply") or {}).get("title", "")
            elif mtype == "location":
                loc_msg = msg.get("location", {})
                loc_id = core._nearest_location_id(float(loc_msg.get("latitude", 17.0005)), float(loc_msg.get("longitude", 81.7720)))
                query_text = query_text or "nearest toilet and drinking water"
            elif mtype == "audio":
                query_text = query_text or "[WhatsApp Voice Note]"
        except Exception:
            pass
    elif "lat" in payload and "lon" in payload:
        loc_id = core._nearest_location_id(float(payload["lat"]), float(payload["lon"]))
        if not query_text:
            query_text = "route to ghat"

    res = core.process_query(
        query=query_text,
        lang=lang,
        location_id=loc_id,
        channel="whatsapp",
        auto_lang=bool(payload.get("auto_lang", True)),
    )
    reply_lang = res.get("detected_lang", lang)
    tts_url = f"/api/tts?lang={urllib.parse.quote(reply_lang)}&text={urllib.parse.quote(res['answer'][:400])}"
    outbound = (
        core._send_whatsapp_cloud_reply(sender_from, res, tts_url)
        if (is_meta or payload.get("send_real_reply"))
        else {"sent": False, "reason": "simulator_only"}
    )
    core._save_runtime_state()
    return JSONResponse({
        "messaging_product": "whatsapp",
        "to": sender_from,
        "reply_type": "audio_and_text",
        "snapped_location_id": loc_id,
        "tts_audio_url": tts_url,
        "outbound_delivery": outbound,
        "result": res,
    })


# -------------------- Phone Call IVR (HTTP + Telephony + SQLite + WebSocket Streaming) --------------------

@app.post("/api/ivr/webhook")
async def api_ivr_webhook(request: Request) -> JSONResponse:
    payload = await request.json()
    call_id = str(payload.get("call_id") or f"CALL-{str(uuid.uuid4())[:6].upper()}")
    speech_text = str(payload.get("speech_text", ""))
    lang = str(payload.get("lang", "or"))
    loc_id = str(payload.get("location_id", "ghat_gate_2"))
    alts = payload.get("alternatives")

    res = core.process_query(
        query=speech_text,
        lang=lang,
        location_id=loc_id,
        channel="phone_ivr",
        auto_lang=bool(payload.get("auto_lang", True)),
        alternatives=[str(a) for a in alts] if isinstance(alts, list) else None,
    )
    ivr_action = "transfer_to_helpdesk" if res["status"] == "handover" else "play_tts"
    reply_lang = res.get("detected_lang", lang)

    start_call_session(call_id, channel="HTTP Phone IVR", location_id=loc_id, selected_lang=reply_lang)
    log_ivr_turn(
        call_id=call_id,
        input_mode="webhook",
        user_text=speech_text,
        detected_lang=reply_lang,
        answer_text=res["answer"],
        action=ivr_action,
        latency_ms=float(res.get("latency_ms", 0)),
    )
    core._save_runtime_state()

    return JSONResponse({
        "call_id": call_id,
        "ivr_action": ivr_action,
        "detected_lang": reply_lang,
        "wait_check_prompt": res.get("wait_check_prompt"),
        "say": res["answer"],
        "tts_audio_url": f"/api/tts?lang={urllib.parse.quote(reply_lang)}&text={urllib.parse.quote(res['answer'][:400])}",
        "result": res,
    })


@app.post("/api/ivr/audio")
async def api_ivr_audio(request: Request) -> JSONResponse:
    """Process uploaded PCM16/WAV caller audio via AI4Bharat/Whisper ASR + NLP + Indic TTS."""
    payload = await request.json()
    audio_b64 = str(payload.get("audio_b64", "")).strip()
    lang = str(payload.get("lang", "en"))
    loc_id = str(payload.get("location_id", "ghat_gate_2"))
    sample_rate = int(payload.get("sample_rate", 16000))
    call_id = str(payload.get("call_id") or f"AUD-{str(uuid.uuid4())[:6].upper()}")

    if not audio_b64:
        return JSONResponse({"error": "Missing audio_b64"}, status_code=400)
    raw_audio = base64.b64decode(audio_b64)
    asr = transcribe_pcm_audio(raw_audio, lang=lang, sample_rate=sample_rate)
    if not asr["ok"]:
        return JSONResponse({"ok": False, "asr": asr, "call_id": call_id}, status_code=200)

    res = core.process_query(
        query=asr["text"],
        lang=lang,
        location_id=loc_id,
        channel="phone_ivr",
        auto_lang=bool(payload.get("auto_lang", True)),
    )
    reply_lang = res.get("detected_lang", lang)
    action = "transfer_to_helpdesk" if res["status"] == "handover" else "play_tts"
    start_call_session(call_id, channel=f"Audio ASR ({asr['engine']})", location_id=loc_id, selected_lang=reply_lang)
    log_ivr_turn(call_id, asr["engine"], asr["text"], reply_lang, res["answer"], action, float(res.get("latency_ms", 0)))
    core._save_runtime_state()

    return JSONResponse({
        "ok": True,
        "call_id": call_id,
        "asr": asr,
        "ivr_action": action,
        "detected_lang": reply_lang,
        "wait_check_prompt": res.get("wait_check_prompt"),
        "say": res["answer"],
        "tts_audio_url": f"/api/tts?lang={urllib.parse.quote(reply_lang)}&text={urllib.parse.quote(res['answer'][:400])}",
        "result": res,
    })


@app.get("/api/ivr/calls")
def api_ivr_calls(limit: int = 20) -> dict[str, Any]:
    """Return SQLite call sessions + active speech pipeline capabilities."""
    data = get_recent_ivr_calls(limit=max(1, min(limit, 100)))
    data["speech"] = get_speech_capabilities()
    return data


@app.api_route("/api/exotel/greeting", methods=["GET", "POST", "HEAD"])
async def api_exotel_greeting(request: Request) -> Response:
    if request.method == "HEAD":
        return PlainTextResponse("", status_code=200)
    params = await _read_any_params(request)
    _, rlang, say = core._exotel_resolve_text(params)
    base_url = _public_base_for_fastapi(request)
    if params.get("mode") == "audio_url" and base_url.startswith("https://") and rlang in core._GTTS_LANG_MAP:
        return PlainTextResponse(f"{base_url}/api/tts?lang={urllib.parse.quote(rlang)}&text={urllib.parse.quote(say[:380])}", status_code=200)
    return PlainTextResponse(say, status_code=200)


@app.api_route("/api/exotel/passthru", methods=["GET", "POST", "HEAD"])
async def api_exotel_passthru(request: Request) -> Response:
    if request.method == "HEAD":
        return PlainTextResponse("", status_code=200)
    params = await _read_any_params(request)
    status_code, _, say = core._exotel_resolve_text(params)
    return PlainTextResponse(say, status_code=status_code)


@app.api_route("/api/exotel/connect", methods=["GET", "POST", "HEAD"])
def api_exotel_connect() -> PlainTextResponse:
    return PlainTextResponse(os.environ.get("HELPDESK_PHONE_NUMBER", "").strip(), status_code=200)


@app.api_route("/api/twilio/voice", methods=["GET", "POST", "HEAD"])
async def api_twilio_voice(request: Request) -> Response:
    if request.method == "HEAD":
        return PlainTextResponse("", status_code=200)
    params = await _read_any_params(request)
    xml_body = core._build_twilio_twiml(params, _public_base_for_fastapi(request))
    return Response(content=xml_body, media_type="application/xml; charset=utf-8")


# -------------------- Real-Time WebSocket Streaming IVR Endpoints --------------------

@app.websocket("/ws/ivr/call")
async def ws_ivr_call(websocket: WebSocket) -> None:
    """
    Real-Time Interactive Phone Call IVR over WebSocket.
    Handles DTMF (1..5 languages, 6..9 quick services, 0 helpdesk),
    live PCM16 audio streaming + RMS VAD (AI4Bharat / Whisper when configured),
    or live browser Indic speech transcripts -> verified KB -> SQLite logging -> Indic TTS.
    """
    await websocket.accept()
    call_id = f"IVR-{str(uuid.uuid4())[:6].upper()}"
    selected_lang = "en"
    lang_locked = False
    location_id = websocket.query_params.get("loc", "ghat_gate_2")
    pcm_buffer = bytearray()
    speech_detected = False
    silence_frames = 0

    start_call_session(call_id, channel="Real-Time Toll-Free WS", location_id=location_id, selected_lang=selected_lang)
    await websocket.send_json({
        "type": "call_ready",
        "call_id": call_id,
        "storage": get_storage_config(),
        "speech": get_speech_capabilities(),
    })

    try:
        while True:
            msg = await websocket.receive_json()
            mtype = msg.get("type", "")

            if mtype == "dtmf":
                digit = str(msg.get("digit", "")).strip()
                if digit in DTMF_LANG_MAP:
                    selected_lang = DTMF_LANG_MAP[digit]
                    lang_locked = True
                    update_call_session(call_id, selected_lang=selected_lang)
                    prompt = IVR_LANG_PROMPTS[selected_lang]
                    log_ivr_turn(call_id, "dtmf_lang", f"Pressed {digit}", selected_lang, prompt, "select_language", 1.0)
                    await websocket.send_json({
                        "type": "language_switched",
                        "call_id": call_id,
                        "digit": digit,
                        "lang": selected_lang,
                        "prompt": prompt,
                        "tts_audio_url": f"/api/tts?lang={urllib.parse.quote(selected_lang)}&text={urllib.parse.quote(prompt[:400])}",
                    })
                elif digit == "0":
                    tkt = core._create_ticket("phone_ivr", selected_lang, location_id, "Caller pressed 0 on Real-Time IVR", "Pressed 0 for Live Helpdesk", "HIGH")
                    update_call_session(call_id, status="transferred")
                    say = core.KB["languages"][selected_lang]["handover_message"]
                    log_ivr_turn(call_id, "dtmf_0", "Pressed 0", selected_lang, say, "transfer_to_helpdesk", 2.0)
                    core._save_runtime_state()
                    await websocket.send_json({
                        "type": "ivr_response",
                        "call_id": call_id,
                        "ivr_action": "transfer_to_helpdesk",
                        "detected_lang": selected_lang,
                        "say": say,
                        "ticket": tkt,
                        "tts_audio_url": f"/api/tts?lang={urllib.parse.quote(selected_lang)}&text={urllib.parse.quote(say[:400])}",
                    })

            elif mtype == "speech_text":
                speech_text = str(msg.get("text", "")).strip()
                if not speech_text:
                    continue
                req_lang = str(msg.get("lang") or selected_lang)
                req_loc = str(msg.get("location_id") or location_id)
                use_auto = bool(msg.get("auto_lang", not lang_locked))
                alts = msg.get("alternatives")

                res = core.process_query(
                    query=speech_text,
                    lang=req_lang,
                    location_id=req_loc,
                    channel="phone_ivr",
                    auto_lang=use_auto,
                    alternatives=[str(a) for a in alts] if isinstance(alts, list) else None,
                )
                reply_lang = req_lang if not use_auto else res.get("detected_lang", req_lang)
                selected_lang = reply_lang
                ivr_action = "transfer_to_helpdesk" if res["status"] == "handover" else "play_tts"
                log_ivr_turn(call_id, str(msg.get("input_mode", "ws_speech")), speech_text, reply_lang, res["answer"], ivr_action, float(res.get("latency_ms", 0)))
                core._save_runtime_state()

                await websocket.send_json({
                    "type": "ivr_response",
                    "call_id": call_id,
                    "query": speech_text,
                    "ivr_action": ivr_action,
                    "detected_lang": reply_lang,
                    "wait_check_prompt": res.get("wait_check_prompt"),
                    "say": res["answer"],
                    "ticket": res.get("ticket"),
                    "tts_audio_url": f"/api/tts?lang={urllib.parse.quote(reply_lang)}&text={urllib.parse.quote(res['answer'][:400])}",
                    "result": res,
                })

            elif mtype == "audio_pcm":
                b64 = msg.get("audio_b64", "")
                if b64:
                    chunk = base64.b64decode(b64)
                    pcm_buffer.extend(chunk)
                    rms = pcm16_rms(chunk)
                    if rms >= 380:
                        speech_detected = True
                        silence_frames = 0
                    elif speech_detected:
                        silence_frames += 1

                    await websocket.send_json({"type": "audio_level", "rms": round(rms, 1), "buffered_bytes": len(pcm_buffer)})

                should_flush = bool(msg.get("final")) or (speech_detected and silence_frames >= 6 and len(pcm_buffer) >= 9600)
                if should_flush and pcm_buffer:
                    audio_bytes = bytes(pcm_buffer)
                    pcm_buffer.clear()
                    speech_detected = False
                    silence_frames = 0
                    asr = transcribe_pcm_audio(audio_bytes, lang=selected_lang, sample_rate=int(msg.get("sample_rate", 16000)))
                    if asr["ok"]:
                        res = core.process_query(
                            query=asr["text"],
                            lang=selected_lang,
                            location_id=location_id,
                            channel="phone_ivr",
                            auto_lang=not lang_locked,
                        )
                        reply_lang = selected_lang if lang_locked else res.get("detected_lang", selected_lang)
                        ivr_action = "transfer_to_helpdesk" if res["status"] == "handover" else "play_tts"
                        log_ivr_turn(call_id, asr["engine"], asr["text"], reply_lang, res["answer"], ivr_action, float(res.get("latency_ms", 0)))
                        core._save_runtime_state()
                        await websocket.send_json({
                            "type": "ivr_response",
                            "call_id": call_id,
                            "query": asr["text"],
                            "asr_engine": asr["engine"],
                            "ivr_action": ivr_action,
                            "detected_lang": reply_lang,
                            "wait_check_prompt": res.get("wait_check_prompt"),
                            "say": res["answer"],
                            "ticket": res.get("ticket"),
                            "tts_audio_url": f"/api/tts?lang={urllib.parse.quote(reply_lang)}&text={urllib.parse.quote(res['answer'][:400])}",
                            "result": res,
                        })
                    else:
                        await websocket.send_json({"type": "asr_status", "asr": asr})

            elif mtype == "hangup":
                update_call_session(call_id, status="ended")
                break
    except WebSocketDisconnect:
        update_call_session(call_id, status="ended")


@app.websocket("/ws/exotel/voice")
async def ws_exotel_voicebot(websocket: WebSocket) -> None:
    """
    Exotel Voicebot Applet / AgentStream Bidirectional WebSocket Endpoint.
    Receives Exotel JSON events ('connected', 'start', 'media' PCM16 chunks, 'dtmf', 'stop'),
    runs real-time VAD + AI4Bharat/Whisper ASR + Verified KB NLP + logs to SQLite.
    """
    await websocket.accept()
    call_id = f"EXO-{str(uuid.uuid4())[:6].upper()}"
    stream_sid = ""
    selected_lang = "en"
    lang_locked = False
    sample_rate = 8000
    pcm_buffer = bytearray()
    speech_active = False
    silence_chunks = 0

    try:
        while True:
            msg = await websocket.receive_json()
            ev = msg.get("event", "")

            if ev == "connected":
                start_call_session(call_id, channel="Exotel Voicebot WS", location_id="ghat_gate_2", selected_lang=selected_lang)

            elif ev == "start":
                start_meta = msg.get("start", {})
                stream_sid = str(start_meta.get("stream_sid", call_id))
                call_id = str(start_meta.get("call_sid") or call_id)
                caller_from = str(start_meta.get("from") or "Exotel Caller")
                fmt = start_meta.get("media_format", {})
                if fmt.get("sample_rate"):
                    sample_rate = int(fmt["sample_rate"])
                start_call_session(call_id, channel="Exotel Voicebot WS", location_id="ghat_gate_2", caller_number=caller_from, selected_lang=selected_lang)

            elif ev == "dtmf":
                digit = str(msg.get("dtmf", {}).get("digit", "")).strip()
                if digit in DTMF_LANG_MAP:
                    selected_lang = DTMF_LANG_MAP[digit]
                    lang_locked = True
                    update_call_session(call_id, selected_lang=selected_lang)
                    log_ivr_turn(call_id, "exotel_dtmf", f"DTMF {digit}", selected_lang, IVR_LANG_PROMPTS[selected_lang], "select_language", 1.0)
                    await websocket.send_json({
                        "event": "yatravaani_prompt",
                        "stream_sid": stream_sid,
                        "lang": selected_lang,
                        "text": IVR_LANG_PROMPTS[selected_lang],
                    })

            elif ev == "media":
                payload_b64 = msg.get("media", {}).get("payload", "")
                if payload_b64:
                    chunk = base64.b64decode(payload_b64)
                    pcm_buffer.extend(chunk)
                    rms = pcm16_rms(chunk)
                    if rms >= 380:
                        speech_active = True
                        silence_chunks = 0
                    elif speech_active:
                        silence_chunks += 1

                    if speech_active and silence_chunks >= 7 and len(pcm_buffer) >= (sample_rate * 2 // 2):
                        audio_bytes = bytes(pcm_buffer)
                        pcm_buffer.clear()
                        speech_active = False
                        silence_chunks = 0
                        asr = transcribe_pcm_audio(audio_bytes, lang=selected_lang, sample_rate=sample_rate)
                        if asr["ok"]:
                            res = core.process_query(
                                query=asr["text"],
                                lang=selected_lang,
                                location_id="ghat_gate_2",
                                channel="phone_ivr",
                                auto_lang=not lang_locked,
                            )
                            reply_lang = selected_lang if lang_locked else res.get("detected_lang", selected_lang)
                            action = "transfer_to_helpdesk" if res["status"] == "handover" else "play_tts"
                            log_ivr_turn(call_id, f"exotel_{asr['engine']}", asr["text"], reply_lang, res["answer"], action, float(res.get("latency_ms", 0)))
                            await websocket.send_json({
                                "event": "yatravaani_reply",
                                "stream_sid": stream_sid,
                                "transcript": asr["text"],
                                "lang": reply_lang,
                                "ivr_action": action,
                                "text": res["answer"],
                            })

            elif ev == "stop":
                update_call_session(call_id, status="completed")
                break
    except WebSocketDisconnect:
        update_call_session(call_id, status="completed")


def main() -> None:
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    lan_ip = core._get_lan_ip()
    print(f"YatraVaani FastAPI + WebSocket IVR running at http://localhost:{port}", flush=True)
    print(f"  - FastAPI Swagger Docs : http://localhost:{port}/docs", flush=True)
    print(f"  - LAN PHONE QR URL     : http://{lan_ip}:{port}/?loc=ghat_gate_2", flush=True)
    print(f"  - ALL-IN-ONE DEMO FRAME: http://localhost:{port}/demo", flush=True)
    print(f"  - Pilgrim QR Voice App : http://localhost:{port}/?loc=ghat_gate_2", flush=True)
    print(f"  - Helpdesk & Admin UI  : http://localhost:{port}/dashboard", flush=True)
    print(f"  - Toll-Free IVR & WA   : http://localhost:{port}/channels", flush=True)
    print(f"  - Exotel Voicebot WS   : ws://localhost:{port}/ws/exotel/voice", flush=True)
    print(f"  - Real-Time Call WS    : ws://localhost:{port}/ws/ivr/call", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")


if __name__ == "__main__":
    main()

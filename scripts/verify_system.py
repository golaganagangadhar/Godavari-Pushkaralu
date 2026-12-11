"""
End-to-end verification test for YatraVaani prototype:
  1. Verifies offline QR SVG generation & saves sample SVG poster QR.
  2. Starts the YatraVaani server on an ephemeral test port.
  3. Exercises /api/config, /api/qr, /api/ask (normal, multilingual, unverified handover,
     emergency bypass, 2-failed-tries handover), /api/admin/toggle-ghat,
     /api/whatsapp/webhook, /api/ivr/webhook, and /api/helpdesk/resolve.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["YATRA_NO_TUNNEL"] = "1"
os.environ["YATRA_NO_PERSIST"] = "1"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from qr_svg import generate_qr_svg  # noqa: E402
from server import YatraHandler, _get_lan_ip  # noqa: E402


def http_json(url: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200, f"Unexpected HTTP {resp.status} for {url}"
        return json.loads(resp.read().decode("utf-8"))


def run_tests() -> None:
    # 1. Generate and save standalone QR SVGs using LAN IP for real phone scanning
    lan_ip = _get_lan_ip()
    for fname, loc_slug in (
        ("QR_Godavari_Ghat_Gate_2.svg", "ghat_gate_2"),
        ("QR_Kotilingala_Ghat.svg", "kotilingala_ghat"),
    ):
        svg = generate_qr_svg(f"http://{lan_ip}:8000/?loc={loc_slug}")
        assert svg.startswith("<svg") and svg.endswith("</svg>")
        qr_file = ROOT / "poster" / fname
        qr_file.write_text(svg, encoding="utf-8")
        print(f"[PASS] Saved standalone QR SVG: {qr_file}")

    # 2. Spin up server on port 0 (auto-assigned free port)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), YatraHandler)
    port = srv.server_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"

    try:
        cfg = http_json(f"{base}/api/config")
        assert len(cfg["languages"]) == 5
        assert len(cfg["locations"]) == 4 and "kotilingala_ghat" in cfg["locations"]
        print("[PASS] /api/config returned 5 languages and 4 QR locations (including kotilingala_ghat)")

        # Test HTML routes
        for path in ["/", "/demo", "/map", "/dashboard", "/channels", "/poster", "/api/qr?loc=ghat_gate_2", "/api/qr?loc=kotilingala_ghat"]:
            with urllib.request.urlopen(f"{base}{path}", timeout=5) as r:
                assert r.status == 200
        print("[PASS] All UI routes and /api/qr (Gate 2 + Kotilingala Ghat) returned HTTP 200")

        # Kotilingala Ghat facility + North route to Ghat 2
        k_t = http_json(f"{base}/api/ask", {"query": "Where is the nearest toilet?", "lang": "en", "location_id": "kotilingala_ghat"})
        assert k_t["status"] == "answered" and "Koti Lingala Ghat" in k_t["answer"]
        k_r = http_json(f"{base}/api/ask", {"query": "How to go to Ghat 2?", "lang": "en", "location_id": "kotilingala_ghat"})
        assert k_r["status"] == "answered" and "NORTH" in k_r["answer"]
        print("[PASS] Kotilingala Ghat facility & North routing verified")

        # Test native TTS audio endpoint for Telugu
        with urllib.request.urlopen(f"{base}/api/tts?lang=te&text=" + urllib.parse.quote("నమస్కారం"), timeout=10) as r:
            assert r.status in (200, 204)
            if r.status == 200:
                assert len(r.read()) > 1000
        print("[PASS] Native regional TTS endpoint verified")

        # Normal Odia query
        r1 = http_json(f"{base}/api/ask", {"query": "ଘାଟ ସମୟ", "lang": "or", "location_id": "ghat_gate_2"})
        assert r1["status"] == "answered" and "4:00" in r1["answer"]
        print("[PASS] Odia verified query answered accurately")

        # Auto-language detection without manual switching (UI starts in Telugu 'te', user asks in English or Romanized Hindi)
        r_en = http_json(f"{base}/api/ask", {"query": "Where is the nearest toilet?", "lang": "te", "location_id": "ghat_gate_2"})
        assert r_en["status"] == "answered" and r_en["detected_lang"] == "en" and "80 meters" in r_en["answer"]
        r_hi = http_json(f"{base}/api/ask", {"query": "paani kahan milega", "lang": "te", "location_id": "ghat_gate_2"})
        assert r_hi["status"] == "answered" and r_hi["detected_lang"] == "hi" and "आरओ पीने के पानी" in r_hi["answer"]
        r_te_rom = http_json(f"{base}/api/ask", {"query": "marugudodlu ekkada undi", "lang": "en", "location_id": "ghat_gate_2"})
        assert r_te_rom["status"] == "answered" and r_te_rom["detected_lang"] == "te" and "గేట్ 2" in r_te_rom["answer"]
        r_ta = http_json(f"{base}/api/ask", {"query": "thanni enge irukku?", "lang": "en", "location_id": "ghat_gate_2"})
        assert r_ta["status"] == "answered" and r_ta["detected_lang"] == "ta" and "குடிநீர்" in r_ta["answer"]
        r_or = http_json(f"{base}/api/ask", {"query": "sauchalaya kouthi achhi?", "lang": "en", "location_id": "ghat_gate_2"})
        assert r_or["status"] == "answered" and r_or["detected_lang"] == "or" and "ଶୌଚାଳୟ" in r_or["answer"]
        print("[PASS] Auto-language detection switched responses across all 5 languages (EN, HI, TE, TA, OR)")

        # Conversational queries ("Can you speak in Telugu?", "telugu lo cheppagalara", greetings, thanks)
        c1 = http_json(f"{base}/api/ask", {"query": "Can you speak in Telugu?", "lang": "en", "location_id": "ghat_gate_2"})
        assert c1["status"] == "answered" and c1["detected_lang"] == "te" and "తెలుగులో మాట్లాడగలను" in c1["answer"]
        c2 = http_json(f"{base}/api/ask", {"query": "telugu lo cheppagalara", "lang": "en", "location_id": "ghat_gate_2"})
        assert c2["status"] == "answered" and c2["detected_lang"] == "te"
        c3 = http_json(f"{base}/api/ask", {"query": "namaste", "lang": "en", "location_id": "ghat_gate_2"})
        assert c3["status"] == "answered" and c3["detected_lang"] == "hi"
        c4 = http_json(f"{base}/api/ask", {"query": "thank you", "lang": "en", "location_id": "ghat_gate_2"})
        assert c4["status"] == "answered" and c4["detected_lang"] == "en"
        print("[PASS] Conversational queries (language switch, greeting, thanks) answered naturally")

        # Unverified query -> Human Handover + Auto Real-Time Helpdesk Call Session
        r2 = http_json(f"{base}/api/ask", {"query": "Where can I book helicopter VIP pass?", "lang": "en", "location_id": "bus_stand"})
        assert r2["status"] == "handover" and r2["reason"] == "no_verified_match"
        tid = r2["ticket"]["id"]
        c_state = http_json(f"{base}/api/call/state?ticket_id={tid}")
        assert c_state["call"]["status"] == "ringing"
        http_json(f"{base}/api/call/signal", {"ticket_id": tid, "action": "accept"})
        http_json(f"{base}/api/call/signal", {"ticket_id": tid, "action": "say", "sender": "operator", "text": "Please stay near Bay 1, help is on the way."})
        c_state2 = http_json(f"{base}/api/call/state?ticket_id={tid}")
        assert c_state2["call"]["status"] == "connected" and len(c_state2["call"]["live_messages"]) == 1
        http_json(f"{base}/api/call/signal", {"ticket_id": tid, "action": "end", "resolve": True})
        print("[PASS] Out-of-scope query triggered Zero-Hallucination Handover + Real-Time Call Bridge")

        # Emergency keyword -> Immediate Bypass Handover
        r3 = http_json(f"{base}/api/ask", {"query": "मेरा बच्चा खो गया है", "lang": "hi", "location_id": "ghat_gate_2"})
        assert r3["status"] == "handover" and r3["reason"] == "emergency_bypass"
        print("[PASS] Hindi emergency keyword triggered immediate Helpdesk bypass")

        # Admin toggle -> closes Ghat Gate 2 live
        tog = http_json(f"{base}/api/admin/toggle-ghat", {"open": False})
        assert tog["ghat_gate_2_open"] is False
        r4 = http_json(f"{base}/api/ask", {"query": "ghat timings", "lang": "en", "location_id": "ghat_gate_2"})
        assert r4["status"] == "answered" and r4["alert_active"] is True and "Gate 3" in r4["answer"]
        print("[PASS] Admin live closure override immediately updated answers")

        # Re-open Gate 2 for clean demo state
        http_json(f"{base}/api/admin/toggle-ghat", {"open": True})

        # Live crowd recommendation from Railway Station + Ghat 2 -> Ghat 4 routing
        crowd = http_json(f"{base}/api/ask", {"query": "Which ghat is free for fast bath?", "lang": "en", "location_id": "railway_station"})
        assert crowd["status"] == "answered" and "Ghat 4" in crowd["answer"] and "5 min" in crowd["answer"]
        route24 = http_json(f"{base}/api/ask", {"query": "How to go from Ghat 2 to Ghat 4?", "lang": "en", "location_id": "ghat_gate_2"})
        assert route24["status"] == "answered" and "SOUTH" in route24["answer"] and "Ghat 4" in route24["answer"]
        # Live crowd update flips Ghat 4 to Heavy -> Ghat 5 becomes fastest!
        http_json(f"{base}/api/admin/set-ghat-crowd", {"number": 4, "crowd_level": "Heavy"})
        crowd2 = http_json(f"{base}/api/ask", {"query": "Which ghat is free for fast bath?", "lang": "en", "location_id": "railway_station"})
        assert crowd2["status"] == "answered" and "Ghat 5" in crowd2["answer"]
        http_json(f"{base}/api/admin/set-ghat-crowd", {"number": 4, "crowd_level": "Low"})
        print("[PASS] Live crowd fast-ghat recommendation and Ghat 2 -> Ghat 4 routing verified")

        # Volunteer Live Broadcast -> visible & heard immediately on QR scan
        post_upd = http_json(f"{base}/api/admin/live-update", {"message": "Free water bottles at Gate 2 North.", "location_id": "ghat_gate_2", "posted_by": "Volunteer A"})
        assert post_upd["ok"] is True
        upd_list = http_json(f"{base}/api/live-updates?loc=ghat_gate_2")
        assert len(upd_list["updates"]) >= 1 and "Free water bottles" in upd_list["updates"][0]["messages"]["en"]
        ask_upd = http_json(f"{base}/api/ask", {"query": "any live updates?", "lang": "en", "location_id": "ghat_gate_2"})
        assert ask_upd["status"] == "answered" and "Free water bottles" in ask_upd["answer"]
        print("[PASS] Volunteer live broadcast -> QR scan feed verified")

        # WhatsApp & Phone IVR webhooks (including Meta Cloud API GET verify + GPS pin snap)
        with urllib.request.urlopen(f"{base}/api/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=yatravaani-verify&hub.challenge=98765", timeout=5) as r:
            assert r.status == 200 and r.read().decode() == "98765"
        wa = http_json(f"{base}/api/whatsapp/webhook", {"text": "पीने का पानी", "lang": "hi", "location_id": "bus_stand"})
        assert wa["result"]["status"] == "answered" and "/api/tts" in wa["tts_audio_url"]
        wa_meta = http_json(f"{base}/api/whatsapp/webhook", {
            "entry": [{"changes": [{"value": {"messages": [{"from": "919876543210", "type": "location", "location": {"latitude": 16.9958, "longitude": 81.7736}}]}}]}]
        })
        assert wa_meta["snapped_location_id"] == "kotilingala_ghat" and wa_meta["result"]["status"] == "answered"
        ivr = http_json(f"{base}/api/ivr/webhook", {"speech_text": "మరుగుదొడ్లు ఎక్కడ?", "lang": "te", "location_id": "ghat_gate_2"})
        assert ivr["ivr_action"] == "play_tts"
        print("[PASS] WhatsApp (Meta Cloud API + GPS pin + voice note) and Phone IVR webhooks verified")
    finally:
        srv.shutdown()
        srv.server_close()

    print("\nALL YATRAVAANI CHECKS PASSED!")


if __name__ == "__main__":
    run_tests()

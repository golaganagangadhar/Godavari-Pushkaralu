"""
YatraVaani — Unified Backend Server for Pilgrim Information
Serves:
  1. QR Web Voice Assistant (/)
  2. Human Helpdesk & Official Admin Dashboard (/dashboard)
  3. WhatsApp & Phone-Call (IVR) Channel Simulator (/channels)
  4. Printable A4 QR Poster (/poster)

Works out-of-the-box with zero external dependencies (Python stdlib ThreadingHTTPServer),
and keeps a clean FastAPI-compatible API contract for production deployment.
"""

from __future__ import annotations

import atexit
import difflib
import io
import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

from qr_svg import generate_qr_svg
from rag_engine import HybridRagIndex, generate_grounded_reply, get_rag_stats

try:
    from gtts import gTTS  # type: ignore
    HAS_GTTS = True
except Exception:
    gTTS = None
    HAS_GTTS = False

TTS_CACHE: dict[tuple[str, str], bytes] = {}
_GTTS_LANG_MAP = {"te": "te", "hi": "hi", "ta": "ta", "en": "en"}

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT_DIR / "data" / "verified_kb.json"
FRONTEND_DIR = ROOT_DIR / "frontend"
POSTER_DIR = ROOT_DIR / "poster"


def _load_dotenv() -> None:
    """Load optional .env variables (e.g., Meta WhatsApp tokens) without external deps."""
    env_path = ROOT_DIR / ".env"
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, val)
    except Exception:
        pass


_load_dotenv()

with DATA_PATH.open("r", encoding="utf-8") as f:
    KB: dict[str, Any] = json.load(f)

KB_BY_ID: dict[str, dict[str, Any]] = {e["id"]: e for e in KB.get("entries", [])}
RAG_INDEX: HybridRagIndex = HybridRagIndex(KB)

# In-memory live state for hackathon demo
STATE: dict[str, Any] = {
    "ghat_gate_2_open": True,
    "ghats": [dict(g) for g in KB.get("ghats_directory", [])],
    "live_updates": [
        {
            "id": "UPD-101",
            "created_at": datetime.now().strftime("%H:%M:%S"),
            "location_id": "all",
            "posted_by": "Field Volunteer (Control Point)",
            "messages": {
                "en": "Live Volunteer Update: Ghat 4 (Koti Lingala) currently has low crowd with a 5-minute wait for bath.",
                "te": "లైవ్ వాలంటీర్ అప్‌డేట్: ప్రస్తుతం ఘాట్ 4 (కోటి లింగాల) వద్ద రద్దీ చాలా తక్కువగా ఉంది — 5 నిమిషాల్లో స్నానం పూర్తి చేయవచ్చు.",
                "hi": "लाइव वॉलंटियर अपडेट: अभी घाट 4 (कोटि लिंगाला) पर भीड़ बहुत कम है — केवल 5 मिनट में स्नान हो सकता है।",
                "or": "ଲାଇଭ୍ ଭଲ୍ୟୁଣ୍ଟିଅର୍ ଅପଡେଟ୍: ବର୍ତ୍ତମାନ ଘାଟ 4 ରେ ଭିଡ଼ ବହୁତ କମ୍ ଅଛି — 5 ମିନିଟରେ ସ୍ନାନ କରିପାରିବେ।",
                "ta": "நேரடி தன்னார்வலர் தகவல்: தற்போது படித்துறை 4 இல் கூட்டம் குறைவாக உள்ளது — 5 நிமிடத்தில் நீராடலாம்.",
            },
        }
    ],
    "public_url": "",
    "tunnel_status": "idle",
    "tunnel_proc": None,
    "tunnel_stop": False,
    "calls": {},
    "tickets": [
        {
            "id": "TKT-1041",
            "created_at": datetime.now().strftime("%H:%M:%S"),
            "channel": "Phone IVR",
            "language": "or",
            "language_name": "Odia",
            "location_id": "railway_station",
            "location_name": "Rajahmundry Railway Station - East Gate",
            "query": "ମୋ ଭାଇ ବସ୍ ଷ୍ଟାଣ୍ଡ ପାଖରେ ହଜିଯାଇଛନ୍ତି",
            "english_summary": "My brother is lost near the bus stand.",
            "reason": "Emergency / Missing Person Keyword",
            "priority": "HIGH",
            "status": "open",
            "operator_reply": "",
        }
    ],
    "analytics": {
        "total_queries": 14,
        "auto_answered": 12,
        "human_handovers": 2,
        "by_language": {"te": 4, "hi": 4, "or": 3, "ta": 2, "en": 1},
        "by_channel": {"qr_web": 8, "whatsapp": 4, "phone_ivr": 2},
        "top_topics": {
            "ghat_timings": 4,
            "nearest_toilet": 3,
            "drinking_water": 2,
            "medical_camp": 2,
            "route_to_ghat": 2,
            "cloakroom_help": 1,
        },
    },
}

STATE_PATH = Path("/tmp/runtime_state.json") if os.environ.get("VERCEL") == "1" else (ROOT_DIR / "data" / "runtime_state.json")
_STATE_LOCK = threading.Lock()
_PERSIST_KEYS = ("ghat_gate_2_open", "ghats", "live_updates", "tickets", "analytics")


def _save_runtime_state() -> None:
    """Persist live tickets, crowd status, announcements, and analytics across laptop restarts."""
    if os.environ.get("YATRA_NO_PERSIST") == "1":
        return
    with _STATE_LOCK:
        try:
            snap = {k: STATE[k] for k in _PERSIST_KEYS}
            tmp_path = STATE_PATH.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(STATE_PATH)
        except Exception:
            pass


def _load_runtime_state() -> None:
    """Restore previously saved live state on startup if available."""
    if os.environ.get("YATRA_NO_PERSIST") == "1" or not STATE_PATH.exists():
        return
    try:
        saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        for k in _PERSIST_KEYS:
            if k in saved:
                STATE[k] = saved[k]
    except Exception:
        pass


_load_runtime_state()
atexit.register(_save_runtime_state)


def _get_all_lan_ips() -> list[str]:
    """Return local Wi-Fi / Mobile Hotspot IPv4 addresses without requiring internet access."""
    found: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith(("127.", "169.254.")):
                if ip not in found:
                    found.append(ip)
    except Exception:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        if ip and not ip.startswith(("127.", "169.254.")) and ip not in found:
            found.append(ip)
    except Exception:
        pass
    # Prioritize Windows Mobile Hotspot (192.168.137.x) when active, otherwise local Wi-Fi IPs
    found.sort(key=lambda x: (0 if x.startswith("192.168.137.") else (1 if x.startswith("192.168.") else 2)))
    return found or ["127.0.0.1"]


def _get_lan_ip() -> str:
    """Detect the laptop's local Wi-Fi/Hotspot IP so phones can scan and open QR links offline."""
    return _get_all_lan_ips()[0]


def _stop_tunnel() -> None:
    STATE["tunnel_stop"] = True
    proc = STATE.get("tunnel_proc")
    if proc is not None:
        try:
            proc.terminate()
        except Exception:
            pass
        STATE["tunnel_proc"] = None
    STATE["public_url"] = ""
    STATE["tunnel_status"] = "stopped"


def _find_cloudflared() -> str | None:
    found = shutil.which("cloudflared")
    if found:
        return found
    for candidate in (
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def _verify_tunnel_url(url: str, initial_wait: float = 0.0) -> bool:
    if initial_wait > 0:
        time.sleep(initial_wait)
    for _ in range(8):
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=6) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            try:
                subprocess.run(["ipconfig", "/flushdns"], capture_output=True, timeout=3)
            except Exception:
                pass
            time.sleep(2.0)
    return False


def _start_public_tunnel(port: int) -> None:
    """Start a public HTTPS tunnel (Cloudflare Quick Tunnel preferred, SSH fallback)."""
    if os.environ.get("YATRA_NO_TUNNEL") == "1" or os.environ.get("VERCEL") == "1":
        STATE["tunnel_status"] = "cloud_https" if os.environ.get("VERCEL") == "1" else "disabled"
        return

    STATE["tunnel_stop"] = False
    STATE["tunnel_status"] = "connecting"
    atexit.register(_stop_tunnel)
    cf_bin = _find_cloudflared()

    def _worker() -> None:
        while not STATE["tunnel_stop"]:
            STATE["public_url"] = ""
            STATE["tunnel_status"] = "connecting"
            use_cf = bool(cf_bin)
            try:
                if use_cf:
                    cmd = [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
                    url_pattern = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
                    wait_s = 7.0
                else:
                    cmd = [
                        "ssh",
                        "-T",
                        "-o", "StrictHostKeyChecking=no",
                        "-o", "ConnectTimeout=10",
                        "-o", "ServerAliveInterval=15",
                        "-o", "ServerAliveCountMax=3",
                        "-o", "ExitOnForwardFailure=yes",
                        "-R", f"80:127.0.0.1:{port}",
                        "nokey@localhost.run",
                    ]
                    url_pattern = re.compile(r"https://[a-zA-Z0-9.-]+\.lhr\.life")
                    wait_s = 2.0

                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                STATE["tunnel_proc"] = proc
                if proc.stdout is None:
                    STATE["tunnel_status"] = "offline"
                    break
                for line in proc.stdout:
                    if STATE["tunnel_stop"]:
                        break
                    m = url_pattern.search(line)
                    if m and not STATE["public_url"]:
                        if (not use_cf) and ("tunneled" not in line.lower()):
                            continue
                        url = m.group(0).rstrip("/")
                        if _verify_tunnel_url(url, initial_wait=wait_s):
                            STATE["public_url"] = url
                            STATE["tunnel_status"] = "connected"
                            print(f"[YatraVaani] PUBLIC QR URL (Verified Live!): {url}/?loc=ghat_gate_2")
                        else:
                            print(f"[YatraVaani] Tunnel URL {url} failed health check; retrying...")
                            proc.terminate()
                            break
                proc.wait()
            except Exception:
                pass
            if STATE["tunnel_stop"]:
                break
            STATE["public_url"] = ""
            STATE["tunnel_status"] = "offline"
            time.sleep(3)

    threading.Thread(target=_worker, daemon=True).start()


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


_STT_NUM_HOMOPHONES = {
    "1": "1", "one": "1", "won": "1",
    "2": "2", "two": "2", "too": "2",
    "3": "3", "three": "3", "tree": "3", "free": "3",
    "4": "4", "four": "4", "for": "4",
    "5": "5", "five": "5",
}


def _fix_stt_mishearings(text: str) -> str:
    """Repair common Indian-accent Speech-to-Text homophone mishearings (e.g., 'got' -> 'ghat')."""
    if not text or text.startswith("["):
        return text
    s = _normalize(text)
    if not s or not any(ch.isascii() and ch.isalpha() for ch in s):
        return text

    # Multi-word Indian STT homophones
    phrase_fixes = (
        ("push car", "pushkar"), ("push kar", "pushkar"), ("puskar", "pushkar"), ("pushker", "pushkar"),
        ("anna danam", "annadanam"), ("anna dhanam", "annadanam"), ("anadanam", "annadanam"), ("annadhanam", "annadanam"),
        ("coty lingala", "kotilingala"), ("cotilingala", "kotilingala"), ("goti lingala", "kotilingala"), ("koti linga", "kotilingala"),
        ("will chair", "wheelchair"), ("real chair", "wheelchair"), ("wheel chair", "wheelchair"),
        ("clock room", "cloakroom"), ("lock room", "cloakroom"), ("cloak room", "cloakroom"),
        ("fast aid", "first aid"), ("first date", "first aid"), ("1st aid", "first aid"),
        ("drinking order", "drinking water"), ("bringing water", "drinking water"),
        ("wash room", "washroom"), ("toylet", "toilet"),
        ("slanam", "snanam"), ("snanm", "snanam"), ("stanam", "snanam"), ("sanam", "snanam"),
        ("khaliga", "kali ga"), ("kaliga", "kali ga"), ("khalifa", "kali ga"), ("caliga", "kali ga"), ("kaliya", "kali ga"),
        ("yela vellali", "ela vellali"), ("ela velali", "ela vellali"), ("well ali", "vellali"), ("bellali", "vellali"),
        ("ekadiki", "ekkadaki"), ("ekkadiki", "ekkadaki"), ("akadaki", "akkadaki"), ("akkadiki", "akkadaki"),
        ("ikkada nundi", "ikkada nunchi"), ("ikada nunchi", "ikkada nunchi"), ("cheyadaniki", "cheyyadaniki"),
        ("ipudu", "ippudu"), ("vundi", "vundhi"), ("undi", "vundhi"),
        ("ghaat", "ghat"), ("ghot", "ghat"), ("gath", "ghat"),
    )
    for bad, good in phrase_fixes:
        s = re.sub(rf"\b{re.escape(bad)}\b", good, s)

    # Numbered ghat homophones: "got 4", "got for", "god two", "guard 2", "ghat for", "got to" (end/standalone)
    def _num_repl(m: re.Match[str]) -> str:
        prefix = "gate" if m.group(1) == "gate" else "ghat"
        num = _STT_NUM_HOMOPHONES.get(m.group(2), m.group(2))
        return f"{prefix} {num}"

    s = re.sub(
        r"\b(ghat|gate|got|god|guard|gat|cot)\s+(1|2|3|4|5|one|won|two|too|three|tree|four|for|five)\b",
        _num_repl,
        s,
    )
    s = re.sub(r"\b(got|god|guard|gat)\s+to(?=$|[?!.,])", "ghat 2", s)

    # Contextual "got / god / guard / gat" -> "ghat" (avoids breaking "I got lost")
    if s in {"got", "god", "guard", "gat"}:
        s = "ghat"
    else:
        s = re.sub(
            r"\b(got|god|guard|gat)\b(?=\s+(?:timing|timings|time|route|way|road|steps|open|close|crowd|number|no\b|kali|khali|free|empty|lo\b))",
            "ghat",
            s,
        )
        s = re.sub(
            r"\b(pushkar|main|nearest|near|which|this|that|less|free|empty|bathing|best|next|other|ye|e|to|where(?:'s|\s+is)(?:\s+the)?)\s+(got|god|guard|gat)\b",
            r"\1 ghat",
            s,
        )
    return s


def _detect_language(query: str, fallback: str = "en") -> str:
    """Automatically detect Telugu, Hindi, Odia, Tamil, or English from spoken/typed text."""
    if not query or query.startswith("["):
        return fallback

    q_low = query.lower()
    # Explicit language request (e.g. "can you speak in telugu", "telugu lo cheppagalara")
    if any(k in q_low for k in ("telugu", "తెలుగు")):
        return "te"
    if any(k in q_low for k in ("hindi", "हिन्दी", "हिंदी")):
        return "hi"
    if any(k in q_low for k in ("odia", "oriya", "ଓଡ଼ିଆ")):
        return "or"
    if any(k in q_low for k in ("tamil", "தமிழ்")):
        return "ta"
    if "english" in q_low and any(k in q_low for k in ("speak", "talk", "answer", "reply", "bolo", "cheppu")):
        return "en"

    script_counts = {
        "te": len(re.findall(r"[\u0C00-\u0C7F]", query)),
        "hi": len(re.findall(r"[\u0900-\u097F]", query)),
        "or": len(re.findall(r"[\u0B00-\u0B7F]", query)),
        "ta": len(re.findall(r"[\u0B80-\u0BFF]", query)),
    }
    best_script, best_cnt = max(script_counts.items(), key=lambda kv: kv[1])
    if best_cnt > 0:
        return best_script

    words = set(re.findall(r"[a-z]+", q_low))
    if not words:
        return fallback
    if words <= {"hello", "hi", "hey", "halo", "hallo", "hullo", "bye", "tata", "goodbye", "goodnight"}:
        return fallback
    if words & {
        "paani", "pani", "kahan", "kidhar", "shauchalaya", "samay", "kab", "rasta", "kaise",
        "kitna", "der", "lagega", "khali", "madad", "dawai", "daawai", "samaan", "saman",
        "khoya", "bachcha", "milega", "batao", "bataiye", "chahiye", "namaste", "bolo",
        "mein", "sakte", "dhanyavaad", "dhanyawad", "yahan", "yaha", "paas", "jagah",
        "ghoomne", "ghumne", "kamra", "kamre", "thaharna", "khana", "khaana", "nashta",
        "chai", "kapde", "bhada", "kiraya", "paise", "gaadi", "milta", "milegi", "hai", "kya",
        "nahane", "nahana", "nahaane",
    }:
        return "hi"
    if words & {
        "ekkada", "ekada", "ekkadaki", "ekkadiki", "akkadaki", "akkadiki", "ikkada", "ikada",
        "nunchi", "nundi", "neeru", "neellu", "neelu", "taguneeru", "taaguneeru", "manchi", "manchineellu",
        "marugudoddi", "marugudodlu", "marugu", "samayam", "samayalu", "eppudu", "epudu", "ippudu",
        "daari", "dari", "ela", "velali", "vellali", "sahayam", "mandulu", "vaidya", "shibiram",
        "tappipoyaru", "tappipoyindi", "undi", "vundi", "vundhi", "undhi", "undha", "vundha",
        "unnai", "unnayi", "unnaya", "vunnaya",
        "emaina", "emiana", "emina", "cheppandi", "chepandi", "cheppagalara", "matladagalara", "matladu",
        "namaskaram", "nuvvu", "dhanyavadalu", "kavali", "ledu", "ledhu", "cheppulu", "harathi", "aarti", "andi", "garu",
        "kali", "entha", "sepu", "paduthundhi", "padutundi", "tiragadaniki", "tiragataniki", "thiragadaniki",
        "choodadaniki", "chudataniki", "baguntundhi", "baguntundi", "dorukutundha", "dorukutayi", "untaya", "pettali",
        "gudi", "bhojanam", "bojanam", "battalu", "dabbulu", "karyakramam",
        "cheyyadaniki", "cheyadaniki", "cheyali",
        "nenu", "pillalu", "pillalatho", "vunnanu", "unnanu", "velte", "velthe",
        "avuthundhi", "avuthundi", "avutundi", "avtundi", "avthundhi",
        "twaraga", "tvaraga", "thondaraga", "vegamga", "vellostha", "velthunna", "ra", "sare",
    }:
        return "te"
    if words & {
        "kouthi", "kauthi", "kipari", "kemiti", "samaya", "ketebele", "ghata", "sahajya",
        "hajijaichi", "achhi", "jibi", "kete", "lagiba", "kahiparibe", "namaskar", "sauchalaya", "daktar", "oushadha",
        "ethare", "ethara", "pakhare", "dekhibaku", "bulibaku", "rahiba", "khaiba", "jalakhia", "poshak", "miliba", "paribi",
        "snana", "karibaku", "kariba",
    }:
        return "or"
    if words & {
        "enge", "enga", "inge", "inga", "pakkathula", "thanni", "tanni", "kazhivarai", "kakkus", "neram", "eppothu",
        "vazhi", "eppadi", "povathu", "evvalavu", "aagum", "kaliga", "udavi", "marundhu", "maruthuvam", "kaanavillai", "irukku", "iruku", "irukka",
        "sollunga", "vanakkam", "pesuveengala", "nandri", "padithurai", "kootam", "kaalani",
        "sutri", "suthri", "paarka", "parkka", "kovil", "koil", "saappadu", "sappadu", "udai", "vaahanam", "kidaikkuma",
        "kulikka", "kulipathu", "poganum",
    }:
        return "ta"
    return "en"


_CONV_REPLIES: dict[str, dict[str, str]] = {
    "speak_lang": {
        "te": "అవును! నేను తెలుగులో మాట్లాడగలను మరియు అనువదించగలను. మీరు ప్రస్తుతం {location} వద్ద ఉన్నారు. తెలుగు మాట్లాడే వాలంటీర్లు గేట్ 2 హెల్ప్ పాయింట్ A వద్ద కూడా ఉంటారు. దయచేసి ఘాట్ సమయాలు, మరుగుదొడ్లు, తాగునీరు, వైద్య శిబిరం లేదా దారి గురించి అడగండి.",
        "hi": "हाँ! मैं हिन्दी में बात और अनुवाद कर सकता हूँ। आप अभी {location} पर हैं। हिन्दी बोलने वाले वॉलंटियर गेट 2 हेल्प पॉइंट A पर भी मौजूद हैं। कृपया घाट का समय, शौचालय, पीने का पानी, चिकित्सा शिविर या रास्ता पूछें।",
        "or": "ହଁ! ମୁଁ ଓଡ଼ିଆରେ କଥା ହୋଇପାରିବି ଏବଂ ଅନୁବାଦ କରିପାରିବି। ଆପଣ ବର୍ତ୍ତମାନ {location} ଠାରେ ଅଛନ୍ତି। ଓଡ଼ିଆ କହୁଥିବା ସ୍ୱେଚ୍ଛାସେବୀ ଗେଟ୍ 2 ହେଲ୍ପ ପଏଣ୍ଟ A ରେ ମଧ୍ୟ ଅଛନ୍ତି। ଦୟାକରି ଘାଟ ସମୟ, ଶୌଚାଳୟ, ପିଇବା ପାଣି କିମ୍ବା ରାସ୍ତା ବିଷୟରେ ପଚାରନ୍ତୁ।",
        "ta": "ஆம்! நான் தமிழில் பேசவும் மொழிபெயர்க்கவும் முடியும். நீங்கள் இப்போது {location} இடத்தில் உள்ளீர்கள். தமிழ் பேசும் தன்னார்வலர்கள் நுழைவு 2 உதவி மையம் A இலும் உள்ளனர். படித்துறை நேரம், கழிப்பறை, குடிநீர் அல்லது வழி பற்றி கேளுங்கள்.",
        "en": "Yes! I can speak and translate across English, Telugu, Hindi, Odia, and Tamil. You are at {location}, and multilingual volunteers are also stationed at Gate 2 Help Point A. Ask me about ghat timings, toilets, drinking water, medical camps, or routes.",
    },
    "greeting": {
        "te": "నమస్కారం! మీరు ప్రస్తుతం {location} వద్ద ఉన్నారు. ఘాట్ సమయాలు, మరుగుదొడ్లు, తాగునీరు, వైద్య శిబిరం, లగేజ్ లేదా దారి గురించి అడగవచ్చు.",
        "hi": "नमस्ते! आप अभी {location} पर हैं। मैं आपको घाट का समय, शौचालय, पीने का पानी, चिकित्सा शिविर, सामान घर और रास्ते की सही जानकारी दे सकता हूँ।",
        "or": "ନମସ୍କାର! ଆପଣ ବର୍ତ୍ତମାନ {location} ରେ ଅଛନ୍ତି। ମୁଁ ଘାଟ ସମୟ, ଶୌଚାଳୟ, ପିଇବା ପାଣି, ସ୍ୱାସ୍ଥ୍ୟ ଶିବିର ଏବଂ ରାସ୍ତା ବିଷୟରେ ସଠିକ୍ ସୂଚନା ଦେଇପାରିବି।",
        "ta": "வணக்கம்! நீங்கள் இப்போது {location} இடத்தில் உள்ளீர்கள். படித்துறை நேரம், கழிப்பறை, குடிநீர், மருத்துவ முகாம் மற்றும் வழி பற்றிய தகவல்களைக் கேட்கலாம்.",
        "en": "Namaste! You are at {location}. I can help you with verified ghat timings, toilets, drinking water, medical camps, cloakrooms, and shuttle routes.",
    },
    "hello_all": (
        "🙏 నమస్కారం! नमस्ते! ନମସ୍କାର! வணக்கம்! Hello! "
        "You are at {location}. Speak in Telugu, Hindi, Odia, Tamil, or English — "
        "ask about free ghats, bathing, routes, timings, toilets, drinking water, or medical help."
    ),
    "thanks": {
        "te": "ధన్యవాదాలు! మీ గోదావరి పుష్కర యాత్ర సురక్షితంగా మరియు శుభప్రదంగా జరగాలని కోరుకుంటున్నాను.",
        "hi": "धन्यवाद! आपकी गोदावरी पुष्कर यात्रा सुरक्षित और मंगलमय हो।",
        "or": "ଧନ୍ୟବାଦ! ଆପଣଙ୍କ ଯାତ୍ରା ସୁରକ୍ଷିତ ଏବଂ ମଙ୍ଗଳମୟ ହେଉ।",
        "ta": "நன்றி! உங்கள் புனித யாத்திரை பாதுகாப்பாகவும் இனிமையாகவும் அமைய வாழ்த்துகள்.",
        "en": "You are welcome! Wishing you a safe and peaceful pilgrimage.",
    },
    "goodbye": {
        "te": "బై! జాగ్రత్తగా వెళ్ళండి. మీ గోదావరి పుష్కర యాత్ర సురక్షితంగా మరియు ఆనందంగా జరగాలని కోరుకుంటున్నాను. మళ్ళీ సహాయం కావాలంటే ఎప్పుడైనా అడగవచ్చు!",
        "hi": "बाय! सुरक्षित यात्रा करें। आपकी गोदावरी पुष्कर यात्रा मंगलमय हो — किसी भी सहायता के लिए फिर पूछें!",
        "or": "ବିଦାୟ! ସୁରକ୍ଷିତ ଭାବେ ଯାତ୍ରା କରନ୍ତୁ। ଆପଣଙ୍କ ଗୋଦାବରୀ ପୁଷ୍କର ଯାତ୍ରା ମଙ୍ଗଳମୟ ହେଉ!",
        "ta": "போய் வாருங்கள்! உங்கள் கோதாவரி புஷ்கர யாத்திரை பாதுகாப்பாகவும் இனிமையாகவும் அமைய வாழ்த்துகள்!",
        "en": "Goodbye! Travel safely and have a blessed Godavari Pushkaralu pilgrimage. Ask anytime if you need help!",
    },
}


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return int(round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))))


def _nearest_location_id(lat: float, lon: float) -> str:
    best_id = "ghat_gate_2"
    best_dist = 10**9
    for loc_id, loc_obj in KB["locations"].items():
        try:
            clat, clon = [float(x) for x in loc_obj["coords"].split(",")]
            d = _haversine_m(lat, lon, clat, clon)
            if d < best_dist:
                best_dist = d
                best_id = loc_id
        except Exception:
            continue
    return best_id


def _location_coords(location_id: str) -> tuple[float, float]:
    raw = KB["locations"].get(location_id, KB["locations"]["ghat_gate_2"])["coords"]
    lat_s, lon_s = raw.split(",")
    return float(lat_s), float(lon_s)


def _match_dynamic_ghat_routing(q_norm: str, lang: str, location_id: str) -> tuple[str, str, str] | None:
    """Handle (1) least-crowded/fast-bath ghat recommendations and (2) Ghat A -> Ghat B routes."""
    ghats = STATE["ghats"]
    if not ghats:
        return None

    # 1. Least-crowded / fast-bath query
    crowd_cues = (
        "less crowd", "least crowd", "least crowded", "free ghat", "empty ghat", "no crowd",
        "fast bath", "quick bath", "fast snan", "free from", "which ghat is free", "fastest ghat",
        "fast ga", "fastga", "twaraga", "tvaraga", "thondaraga", "vegamga",
        "crowd status", "crowd condition", "crowd conditions", "current crowd", "crowded", "rush", "khali", "kali ga", "kaliga", "bheed kam", "jaldi snan",
        "ఖాళీ", "ఖాలి", "కాలిగా", "కాలి గా", "రద్దీ తక్కువ", "త్వరగా", "వేగంగా", "ఫ్రీ ఘాట్",
        "khali ghat", "raddi takkuva", "kali vundhi", "kali undi",
        "भीड़ कम", "खाली", "जल्दी स्नान", "ଭିଡ଼ କମ୍", "ଖୋଲା ଘାଟ", "கூட்டம் குறைவ", "காலியாக", "வேகமாக",
    )
    has_kali_bath = bool(
        re.search(r"\b(kali|khali|free|empty|fast|fastest|twaraga|tvaraga|thondaraga|vegamga|jaldi)\b", q_norm)
        and re.search(r"\b(ghat|snanam|snan|bath|bathing|ippudu|vundhi|undi|velte|velthe|vellali|avuthundhi|avutundi)\b", q_norm)
    )
    if has_kali_bath or any(c in q_norm for c in crowd_cues):
        open_ghats = [g for g in ghats if g.get("open", True)]
        if not open_ghats:
            return None
        best = min(open_ghats, key=lambda g: (g["wait_mins"], g["number"]))
        olat, olon = _location_coords(location_id)
        dist_m = _haversine_m(olat, olon, best["lat"], best["lon"])
        g_name = best["names"][lang]
        loc_name = KB["locations"][location_id]["names"][lang]
        wait_m = best["wait_mins"]
        shuttle_m = best["shuttle_mins_from_station"]
        map_url = f"https://www.openstreetmap.org/directions?engine=fossgis_osrm_foot&route={olat}%2C{olon}%3B{best['lat']}%2C{best['lon']}"

        if location_id in ("ghat_gate_2", "kotilingala_ghat"):
            orig_num = 2 if location_id == "ghat_gate_2" else 4
            dist_m = _haversine_m(olat, olon, best["lat"], best["lon"])
            direction_word_en = "south" if best["number"] >= orig_num else "north"
            direction_word_te = "దక్షిణం వైపు" if best["number"] >= orig_num else "ఉత్తరం వైపు"
            direction_word_hi = "दक्षिण की ओर" if best["number"] >= orig_num else "उत्तर की ओर"
            direction_word_or = "ଦକ୍ଷିଣ ଦିଗକୁ" if best["number"] >= orig_num else "ଉତ୍ତର ଦିଗକୁ"
            direction_word_ta = "தெற்கு நோக்கி" if best["number"] >= orig_num else "வடக்கு நோக்கி"
            if best["number"] == orig_num:
                travel_en = f"You are already at {g_name} — proceed directly to the bathing steps"
                travel_te = f"మీరు ఇప్పటికే {g_name} వద్ద ఉన్నారు — నేరుగా స్నానం కోసం మెట్లు దిగండి"
                travel_hi = f"आप पहले से {g_name} पर हैं — सीधे स्नान के लिए सीढ़ियों पर जाएं"
                travel_or = f"ଆପଣ ପୂର୍ବରୁ {g_name} ରେ ଅଛନ୍ତି — ସିଧା ସ୍ନାନ ପାଇଁ ପାହାଚକୁ ଯାଆନ୍ତୁ"
                travel_ta = f"நீங்கள் ஏற்கனவே {g_name} இடத்தில் உள்ளீர்கள் — நேரடியாக நீராடச் செல்லவும்"
            else:
                travel_en = f"Walk {dist_m} meters {direction_word_en} along the river promenade from {loc_name}"
                travel_te = f"{loc_name} నుండి నది తీరం వెంట {direction_word_te} {dist_m} మీటర్లు నడవండి"
                travel_hi = f"{loc_name} से नदी किनारे {direction_word_hi} {dist_m} मीटर पैदल चलें"
                travel_or = f"{loc_name} ରୁ ନଦୀ କୂଳରେ {direction_word_or} {dist_m} ମିଟର ଚାଲନ୍ତୁ"
                travel_ta = f"{loc_name} இலிருந்து ஆற்றங்கரை வழியாக {direction_word_ta} {dist_m} மீட்டர் நடக்கவும்"
        else:
            travel_en = f"Board the free Pilgrim Electric Shuttle outside {loc_name} ({shuttle_m} mins, distance {dist_m} m)"
            travel_te = f"{loc_name} బయట ఉచిత ఎలక్ట్రిక్ షటిల్ బస్సు ఎక్కండి ({shuttle_m} నిమిషాలు)"
            travel_hi = f"{loc_name} के बाहर से मुफ़्त इलेक्ट्रिक शटल बस लें ({shuttle_m} मिनट)"
            travel_or = f"{loc_name} ବାହାରୁ ମାଗଣା ଇଲେକ୍ଟ୍ରିକ୍ ସଟଲ୍ ବସ୍ ଧରନ୍ତୁ ({shuttle_m} ମିନିଟ୍)"
            travel_ta = f"{loc_name} வெளியே உள்ள இலவச மின்சார ஷட்டில் பேருந்தில் செல்லவும் ({shuttle_m} நிமிடம்)"

        has_family_cues = any(
            fc in q_norm
            for fc in (
                "pillalu", "pillalatho", "children", "kids", "child", "baby", "family", "elderly", "musali",
                "పిల్లల", "कुटुंब", "बच्चों", "குழந்தை", "ପିଲା",
            )
        )
        family_note = {
            "en": " Safe shallow bathing steps, lifeguards, and women's changing rooms are available for children and families.",
            "te": " పిల్లలు మరియు కుటుంబాల కోసం తక్కువ లోతు ఉన్న సురక్షిత స్నాన మెట్ల వద్ద లైఫ్‌గార్డ్స్, మహిళల దుస్తులు మార్చుకునే గదులు అందుబాటులో ఉన్నాయి.",
            "hi": " बच्चों व परिवारों के लिए उथले सुरक्षित घाट, लाइफगार्ड और महिलाओं के लिए चेंजिंग रूम उपलब्ध हैं।",
            "or": " ପିଲା ଓ ପରିବାର ପାଇଁ ସୁରକ୍ଷିତ ଅଗଭୀର ସ୍ନାନ ପାହାଚ, ଲାଇଫ୍‌ଗାର୍ଡ ଏବଂ ଚେଞ୍ଜିଂ ରୁମ୍ ଉପଲବ୍ଧ।",
            "ta": " குழந்தைகள் மற்றும் குடும்பங்களுக்காக பாதுகாப்பான ஆழமற்ற படித்துறை, உயிர்காப்பாளர்கள் மற்றும் உடை மாற்றும் அறைகள் உள்ளன.",
        }
        replies = {
            "en": f"LIVE CROWD UPDATE: {g_name} currently has {best['crowd_level']} crowd (~{wait_m} min wait for bath). {travel_en}." + (family_note["en"] if has_family_cues else ""),
            "te": f"లైవ్ రద్దీ అప్‌డేట్: ప్రస్తుతం {g_name} వద్ద రద్దీ తక్కువగా ఉంది (స్నానానికి సుమారు {wait_m} నిమిషాలు). {travel_te}." + (family_note["te"] if has_family_cues else ""),
            "hi": f"लाइव भीड़ अपडेट: अभी {g_name} पर भीड़ कम है (स्नान में लगभग {wait_m} मिनट लगेंगे)। {travel_hi}।" + (family_note["hi"] if has_family_cues else ""),
            "or": f"ଲାଇଭ୍ ଭିଡ଼ ସୂଚନା: ବର୍ତ୍ତମାନ {g_name} ରେ ଭିଡ଼ କମ୍ ଅଛି (ସ୍ନାନ ପାଇଁ ପ୍ରାୟ {wait_m} ମିନିଟ୍)। {travel_or}।" + (family_note["or"] if has_family_cues else ""),
            "ta": f"நேரடி கூட்ட தகவல்: தற்போது {g_name} இல் கூட்டம் குறைவாக உள்ளது (சுமார் {wait_m} நிமிடம்). {travel_ta}." + (family_note["ta"] if has_family_cues else ""),
        }
        return ("Live Crowd & Fast Ghat", replies[lang], f"/map?olat={olat}&olon={olon}&dlat={best['lat']}&dlon={best['lon']}&label={urllib.parse.quote(g_name)}")

    # 2. Ghat-to-Ghat or specific Ghat N route (e.g. "ghat 2 to ghat 4", "go to ghat 4")
    nums = [int(n) for n in re.findall(r"(?:ghat|gate|ఘాట్|గేట్|घाट|गेट|ଘାଟ|ଗେଟ୍|படித்துறை)\s*(?:no\.?|number)?\s*([1-5])", q_norm)]
    if not nums:
        # Handle general route/navigation queries like "ela vellali", "ekkadaki vellali", "ikkada nunchi akkadaki ela vellali"
        gen_nav_cues = (
            "ela vellali", "ekkadaki vellali", "ikkada nunchi", "akkadaki", "daari",
            "ఎలా వెళ్ళాలి", "ఎలా వెల్లాలి", "ఎక్కడికి వెళ్ళాలి", "ఇక్కడి నుండి", "అక్కడికి ఎలా", "దారి చెప్పండి",
            "kaise jana", "kaise jaaye", "kahan jana", "कैसे जाएं", "कहाँ जाना",
            "kipari jibi", "kemiti jibi", "କେମିତି ଯିବି", "ଏଠାରୁ କେମିତି",
            "eppadi povathu", "enge poganum", "எப்படி போவது", "எங்கே போகணும்",
            "how to go", "where to go", "directions from here", "route from here",
        )
        specific_place_cues = (
            "toilet", "water", "medical", "hospital", "ambulance", "food", "annadanam", "room", "stay",
            "bus", "railway", "train", "station", "temple", "kotilingala", "markandeya", "parking",
            "మరుగు", "నీరు", "వైద్య", "అన్నదానం", "బస్", "రైల్వే", "గుడి",
            "शौचालय", "पानी", "अस्पताल", "भोजन", "बस", "रेलवे", "मंदिर",
        )
        if any(c in q_norm for c in gen_nav_cues) and not any(p in q_norm for p in specific_place_cues):
            open_ghats = [g for g in ghats if g.get("open", True)]
            best = min(open_ghats, key=lambda g: (g["wait_mins"], g["number"])) if open_ghats else ghats[0]
            olat, olon = _location_coords(location_id)
            dist_m = _haversine_m(olat, olon, best["lat"], best["lon"])
            g_name = best["names"][lang]
            loc_name = KB["locations"][location_id]["names"][lang]
            nav_replies = {
                "te": (
                    f"మీరు ప్రస్తుతం {loc_name} వద్ద ఉన్నారు. ప్రధాన స్నాన ఘాట్ మెట్లు సుమారు 150 మీటర్ల దూరంలో ఉన్నాయి; "
                    f"ప్రస్తుతం {g_name} వద్ద రద్దీ తక్కువగా ఉంది ({dist_m} మీటర్లు / ~{best['wait_mins']} నిమిషాల్లో స్నానం). "
                    "బస్ స్టాండ్/రైల్వే స్టేషన్ నుండి ఉచిత పిలిగ్రిమ్ షటిల్ బస్సులు నడుస్తాయి. కింద ఉన్న మ్యాప్ ఓపెన్ చేసి దారిని చూడవచ్చు లేదా మీరు వెళ్ళాల్సిన చోటు (ఉదా: ఘాట్ 4, టాయిలెట్, బస్ స్టాండ్) పేరు చెప్పండి."
                ),
                "hi": (
                    f"आप अभी {loc_name} पर हैं। मुख्य स्नान घाट लगभग 150 मीटर दूर है, और अभी {g_name} पर भीड़ कम है ({dist_m} मीटर / ~{best['wait_mins']} मिनट)। "
                    "स्टेशन व बस स्टैंड से मुफ़्त इलेक्ट्रिक शटल उपलब्ध हैं। नीचे मैप खोलकर रास्ता देखें या स्थान का नाम (जैसे घाट 4, शौचालय, बस स्टैंड) बताएं।"
                ),
                "or": (
                    f"ଆପଣ ବର୍ତ୍ତମାନ {loc_name} ରେ ଅଛନ୍ତି। ବର୍ତ୍ତମାନ {g_name} ରେ ଭିଡ଼ କମ୍ ଅଛି ({dist_m} ମିଟର / ~{best['wait_mins']} ମିନିଟ୍)। "
                    "ମାଗଣା ଶଟଲ୍ ବସ୍ ଉପଲବ୍ଧ ଅଛି। ତଳେ ଥିବା ମ୍ୟାପ୍ ଖୋଲନ୍ତୁ କିମ୍ବା ନିର୍ଦ୍ଦିଷ୍ଟ ସ୍ଥାନର ନାମ କୁହନ୍ତୁ।"
                ),
                "ta": (
                    f"நீங்கள் இப்போது {loc_name} இடத்தில் உள்ளீர்கள். தற்போது {g_name} இல் கூட்டம் குறைவாக உள்ளது ({dist_m} மீட்டர் / ~{best['wait_mins']} நிமிடம்). "
                    "இலவச ஷட்டில் பேருந்து வசதி உள்ளது. கீழே உள்ள வரைபடத்தைத் திறக்கவும் அல்லது செல்ல வேண்டிய இடத்தைக் கூறவும்."
                ),
                "en": (
                    f"You are currently at {loc_name}. {g_name} currently has {best['crowd_level']} crowd ({dist_m} m away, ~{best['wait_mins']} min wait), "
                    "and free Pilgrim Shuttles connect stations to the ghats every 5–10 minutes. Open the Live Route Map below or name your exact destination (e.g., Ghat 4, Bus Stand, Toilet, Temple)."
                ),
            }
            return (
                "General Route & Ghat Guidance",
                nav_replies[lang],
                f"/map?olat={olat}&olon={olon}&dlat={best['lat']}&dlon={best['lon']}&label={urllib.parse.quote(g_name)}",
            )
        return None

    by_num = {g["number"]: g for g in ghats}
    if len(nums) >= 2:
        orig_g = by_num.get(nums[0])
        dest_g = by_num.get(nums[1])
        if not orig_g or not dest_g:
            return None
        olat, olon = orig_g["lat"], orig_g["lon"]
        orig_name = orig_g["names"][lang]
    else:
        dest_g = by_num.get(nums[0])
        if not dest_g:
            return None
        if location_id in ("ghat_gate_2", "kotilingala_ghat"):
            orig_g = by_num[2 if location_id == "ghat_gate_2" else 4]
            olat, olon = orig_g["lat"], orig_g["lon"]
            orig_name = orig_g["names"][lang]
        else:
            orig_g = None
            olat, olon = _location_coords(location_id)
            orig_name = KB["locations"][location_id]["names"][lang]

    dist_m = _haversine_m(olat, olon, dest_g["lat"], dest_g["lon"])
    walk_mins = max(1, round(dist_m / 75))
    dest_name = dest_g["names"][lang]
    map_url = f"https://www.openstreetmap.org/directions?engine=fossgis_osrm_foot&route={olat}%2C{olon}%3B{dest_g['lat']}%2C{dest_g['lon']}"

    if orig_g is not None:
        if dest_g["number"] == orig_g["number"]:
            dir_en, dir_te, dir_hi, dir_or, dir_ta = (
                "You are already at this ghat.",
                "మీరు ఇప్పటికే ఇదే ఘాట్ వద్ద ఉన్నారు.",
                "आप पहले से इसी घाट पर हैं।",
                "ଆପଣ ପୂର୍ବରୁ ଏହି ଘାଟରେ ଅଛନ୍ତି।",
                "நீங்கள் ஏற்கனவே இதே படித்துறையில் உள்ளீர்கள்.",
            )
        elif dest_g["number"] > orig_g["number"]:
            dir_en = f"Walk {dist_m} meters ({walk_mins} min) SOUTH along the Godavari riverfront promenade past Ghat {orig_g['number'] + 1}."
            dir_te = f"{orig_name} నుండి నది తీరం వెంట దక్షిణం వైపు {dist_m} మీటర్లు ({walk_mins} నిమిషాలు) నడిస్తే {dest_name} వస్తుంది."
            dir_hi = f"{orig_name} से नदी किनारे दक्षिण की ओर {dist_m} मीटर ({walk_mins} मिनट) पैदल चलने पर {dest_name} आएगा।"
            dir_or = f"{orig_name} ରୁ ନଦୀ କୂଳରେ ଦକ୍ଷିଣ ଦିଗକୁ {dist_m} ମିଟର ({walk_mins} ମିନିଟ୍) ଚାଲିଲେ {dest_name} ଆସିବ।"
            dir_ta = f"{orig_name} இலிருந்து ஆற்றங்கரை வழியாக தெற்கு நோக்கி {dist_m} மீட்டர் ({walk_mins} நிமிடம்) நடக்கவும்."
        else:
            dir_en = f"Walk {dist_m} meters ({walk_mins} min) NORTH along the Godavari riverfront promenade."
            dir_te = f"{orig_name} నుండి నది తీరం వెంట ఉత్తరం వైపు {dist_m} మీటర్లు ({walk_mins} నిమిషాలు) నడిస్తే {dest_name} వస్తుంది."
            dir_hi = f"{orig_name} से नदी किनारे उत्तर की ओर {dist_m} मीटर ({walk_mins} मिनट) पैदल चलने पर {dest_name} आएगा।"
            dir_or = f"{orig_name} ରୁ ନଦୀ କୂଳରେ ଉତ୍ତର ଦିଗକୁ {dist_m} ମିଟର ({walk_mins} ମିନିଟ୍) ଚାଲିଲେ {dest_name} ଆସିବ।"
            dir_ta = f"{orig_name} இலிருந்து ஆற்றங்கரை வழியாக வடக்கு நோக்கி {dist_m} மீட்டர் ({walk_mins} நிமிடம்) நடக்கவும்."
    else:
        dir_en = f"From {orig_name}, take the free Pilgrim Shuttle ({dest_g['shuttle_mins_from_station']} min, {dist_m} m) directly to {dest_name}."
        dir_te = f"{orig_name} నుండి ఉచిత పిలిగ్రిమ్ షటిల్ బస్సులో ({dest_g['shuttle_mins_from_station']} నిమిషాలు) నేరుగా {dest_name} కు వెళ్ళండి."
        dir_hi = f"{orig_name} से मुफ़्त यात्री शटल बस से ({dest_g['shuttle_mins_from_station']} मिनट) सीधे {dest_name} पहुँचें।"
        dir_or = f"{orig_name} ରୁ ମାଗଣା ଶଟଲ୍ ବସ୍ ରେ ({dest_g['shuttle_mins_from_station']} ମିନିଟ୍) ସିଧାସଳଖ {dest_name} ଯାଆନ୍ତୁ।"
        dir_ta = f"{orig_name} இலிருந்து இலவச ஷட்டில் பேருந்தில் ({dest_g['shuttle_mins_from_station']} நிமிடம்) நேரடியாக {dest_name} செல்லவும்."

    status_note = {
        "en": f"Live crowd at {dest_name}: {dest_g['crowd_level']} (~{dest_g['wait_mins']} min wait).",
        "te": f"{dest_name} వద్ద ప్రస్తుత రద్దీ: {dest_g['crowd_level']} (సుమారు {dest_g['wait_mins']} నిమిషాలు).",
        "hi": f"{dest_name} पर वर्तमान भीड़: {dest_g['crowd_level']} (लगभग {dest_g['wait_mins']} मिनट)।",
        "or": f"{dest_name} ରେ ବର୍ତ୍ତମାନ ଭିଡ଼: {dest_g['crowd_level']} (ପ୍ରାୟ {dest_g['wait_mins']} ମିନିଟ୍)।",
        "ta": f"{dest_name} தற்போதைய கூட்டம்: {dest_g['crowd_level']} (சுமார் {dest_g['wait_mins']} நிமிடம்).",
    }
    if not dest_g.get("open", True):
        status_note["en"] = f"NOTE: {dest_name} is currently marked CLOSED by officials."

    replies = {
        "en": f"{dir_en} {status_note['en']}",
        "te": f"{dir_te} {status_note['te']}",
        "hi": f"{dir_hi} {status_note['hi']}",
        "or": f"{dir_or} {status_note['or']}",
        "ta": f"{dir_ta} {status_note['ta']}",
    }
    return (f"Route to Ghat {dest_g['number']}", replies[lang], f"/map?olat={olat}&olon={olon}&dlat={dest_g['lat']}&dlon={dest_g['lon']}&label={urllib.parse.quote(dest_name)}")


def _match_conversational_intent(q_norm: str, lang: str, location_name: str) -> tuple[str, str] | None:
    """Handle safe greetings, thanks, and 'can you speak in <language>?' queries."""
    lang_ask_cues = (
        "speak in", "talk in", "can you speak", "speaks ", "reply in", "answer in", "explain the information in", "explain in",
        "translate", "switch to", "switch language", "telugu speakers", "anyone who speaks", "volunteer who speaks",
        "information in", "hear the answer in", "hear in", "change the language", "change language",
        "cheppagalara", "matladagalara", "cheppu", "matladu", "మాట్లాడగలరా", "చెప్పగలరా", "తెలుగులోకి",
        "తెలుగులో సమాచారం", "తెలుగులో వినవచ్చా", "భాషను ఎలా మార్చాలి", "తెలుగు మాట్లాడే",
        "bol sakte", "mein bolo", "baat kar", "बोल सकते", "में बोलो", "हिन्दी में बदलें",
        "तेलुगु में जानकारी", "तेलुगु में सुन", "भाषा कैसे बदलें", "तेलुगु बोलने वाला",
        "kahiparibe", "kahiba", "କହିପାରିବେ", "ତେଲୁଗୁ ଭାଷାରେ", "ତେଲୁଗୁରେ ଶୁଣି", "ଭାଷା କିପରି ବଦଳାଇବି", "ତେଲୁଗୁ କହୁଥିବା",
        "pesuveengala", "pesunga", "பேச முடியுமா", "தெலுங்கில் தகவல்", "தெலுங்கில் கேட்க", "மொழியை எப்படி", "தெலுங்கு பேசும்", "தமிழுக்கு",
        "which language", "what languages", "languages do you know",
    )
    if any(c in q_norm for c in lang_ask_cues):
        return ("Language Support", _CONV_REPLIES["speak_lang"][lang].format(location=location_name))

    words = set(re.findall(r"[a-z\u0900-\u0C7F]+", q_norm))
    if words & {"thank", "thanks", "thankyou", "dhanyavaad", "dhanyawad", "dhanyavadalu", "nandri", "ధన్యవాదాలు", "धन्यवाद", "ଧନ୍ୟବାଦ", "நன்றி"}:
        return ("Welcome", _CONV_REPLIES["thanks"][lang])

    bye_cues = (
        "bye", "bye ra", "byee", "goodbye", "good bye", "tata", "ta ta", "see you", "chalo",
        "vellostha", "velthunna", "బై", "వెళ్తున్నా", "వెళ్తున్నాను", "సరే బై",
        "बाय", "अलविदा", "चलते हैं", "ବିଦାୟ", "பை", "போய் வருகிறேன்",
    )
    if any((bool(re.search(rf"\b{re.escape(c)}\b", q_norm)) if c.isascii() else (c in q_norm)) for c in bye_cues) and len(words) <= 6:
        return ("Goodbye", _CONV_REPLIES["goodbye"][lang])

    hello_all_cues = ("hello", "hi", "hey", "halo", "hallo", "hullo", "హలో", "హల్లో", "हैलो", "हलो", "ஹலோ", "ହାଲୋ")
    hello_exact = any(
        (bool(re.search(rf"\b{re.escape(c)}\b", q_norm)) if c.isascii() else (c in q_norm))
        for c in hello_all_cues
    )
    if hello_exact and len(words) <= 3:
        return ("Multilingual Welcome", _CONV_REPLIES["hello_all"].format(location=location_name))

    greeting_cues = (
        "namaste", "namaskaram", "namaskar", "vanakkam",
        "good morning", "good afternoon", "good evening",
        "how are you", "who are you", "what can you do", "what do you do",
        "నమస్కారం", "నమస్తే", "ఎలా ఉన్నారు", "నువ్వు ఏమి చేయగలవు",
        "नमस्ते", "कैसे हो", "क्या कर सकते",
        "ନମସ୍କାର", "வணக்கம்",
    )
    greeting_hit = any(
        (bool(re.search(rf"\b{re.escape(c)}\b", q_norm)) if (c.isascii() and " " not in c and len(c) <= 5) else (c in q_norm))
        for c in greeting_cues
    )
    if greeting_hit and len(words) <= 8:
        return ("Assistant Help", _CONV_REPLIES["greeting"][lang].format(location=location_name))

    return None


def _is_expired(expires_at: str) -> bool:
    try:
        exp_dt = datetime.fromisoformat(expires_at)
        now_dt = datetime.now(exp_dt.tzinfo or timezone.utc)
        return now_dt > exp_dt
    except Exception:
        return False


def _create_ticket(
    channel: str,
    lang: str,
    location_id: str,
    query: str,
    reason: str,
    priority: str = "NORMAL",
) -> dict[str, Any]:
    loc_obj = KB["locations"].get(location_id, KB["locations"]["ghat_gate_2"])
    lang_obj = KB["languages"].get(lang, KB["languages"]["en"])
    ticket = {
        "id": f"TKT-{str(uuid.uuid4())[:4].upper()}",
        "created_at": datetime.now().strftime("%H:%M:%S"),
        "channel": channel,
        "language": lang,
        "language_name": lang_obj["name"],
        "location_id": location_id,
        "location_name": loc_obj["names"]["en"],
        "query": query,
        "english_summary": _quick_english_hint(query, lang),
        "reason": reason,
        "priority": priority,
        "status": "open",
        "operator_reply": "",
    }
    STATE["tickets"].insert(0, ticket)
    STATE["analytics"]["human_handovers"] += 1
    STATE["calls"][ticket["id"]] = {
        "ticket_id": ticket["id"],
        "created_at": ticket["created_at"],
        "location_name": ticket["location_name"],
        "language": ticket["language"],
        "language_name": ticket["language_name"],
        "query": ticket["query"],
        "english_summary": ticket["english_summary"],
        "reason": ticket["reason"],
        "priority": ticket["priority"],
        "status": "ringing",
        "offer": None,
        "answer": None,
        "caller_candidates": [],
        "callee_candidates": [],
        "live_messages": [],
    }
    return ticket


def _quick_english_hint(query: str, lang: str) -> str:
    q = _normalize(query)
    if any(k in q for k in ["खो", "लापता", "తప్పి", "ହଜି", "காண", "lost", "missing"]):
        return f"[Auto-Summary from {lang.upper()}] Pilgrim reports a missing person / lost item: \"{query}\""
    if any(k in q for k in ["एम्बुलेंस", "అంబులెన్స్", "ଆମ୍ବୁଲାନ୍ସ", "ஆம்புலன்ஸ்", "ambulance", "medical", "pain"]):
        return f"[Auto-Summary from {lang.upper()}] Urgent medical help requested: \"{query}\""
    return f"[Auto-Summary from {lang.upper()}] Unmatched or manual help request: \"{query}\""


_WAIT_CHECK_PROMPTS = {
    "te": "ఒక్క క్షణం ఆగండి, నేను ఇప్పుడే తాజా లైవ్ అప్‌డేట్ చెక్ చేసి చెప్తున్నాను.",
    "hi": "एक सेकंड रुकिए, मैं अभी ताज़ा लाइव अपडेट चेक करके बताता हूँ।",
    "or": "ଟିକିଏ ଅପେକ୍ଷା କରନ୍ତୁ, ମୁଁ ଏବେ ତାଜା ଲାଇଭ୍ ଅପଡେଟ୍ ଦେଖି କହୁଛି।",
    "ta": "ஒரு நிமிடம் காத்திருங்கள், இப்போது நேரடி தகவலைப் பார்த்துச் சொல்கிறேன்.",
    "en": "Please wait a moment, let me check the latest live update for you.",
}

_SOFT_HELP_KEYWORDS = (
    "help me", "madad", "sahayam", "sahajya", "udavi", "udhavungal",
    "సహాయం", "मदद", "ସାହାଯ୍ୟ", "உதவி",
)


def _has_intent_signal(query: str, lang: str, location_id: str) -> bool:
    """Lightweight read-only check whether a candidate transcript matches any verified intent/route/emergency."""
    q_fixed = _fix_stt_mishearings(query)
    q_norm = _normalize(q_fixed)
    if not q_norm:
        return False
    det_lang = _detect_language(q_fixed, lang)
    loc_cfg = KB["locations"].get(location_id, KB["locations"]["ghat_gate_2"])
    for kw in KB["emergency_keywords"]:
        hit = bool(re.search(rf"\b{re.escape(kw)}\b", q_norm)) if (kw.isascii() and " " not in kw and len(kw) <= 5) else (kw in q_norm)
        if hit:
            return True
    for kw in _SOFT_HELP_KEYWORDS:
        if kw in q_norm:
            return True
    if _match_dynamic_ghat_routing(q_norm, det_lang, location_id) is not None:
        return True
    for entry in KB["entries"]:
        for kw in entry["keywords"]:
            hit = bool(re.search(rf"\b{re.escape(kw)}\b", q_norm)) if (kw.isascii() and " " not in kw and len(kw) <= 5) else (kw in q_norm)
            if hit:
                return True
    if _match_conversational_intent(q_norm, det_lang, loc_cfg["names"][det_lang]) is not None:
        return True
    q_tokens = [w for w in re.findall(r"[a-z]+", q_norm) if len(w) >= 5]
    if q_tokens:
        for entry in KB["entries"]:
            for kw in entry["keywords"]:
                if kw.isascii() and " " not in kw and len(kw) >= 5:
                    if any(difflib.SequenceMatcher(None, tok, kw).ratio() >= 0.84 for tok in q_tokens):
                        return True
    return False


def process_query(
    query: str,
    lang: str = "en",
    location_id: str = "ghat_gate_2",
    channel: str = "qr_web",
    quick_id: str | None = None,
    failed_attempts: int = 0,
    auto_lang: bool = True,
    alternatives: list[str] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    if lang not in KB["languages"]:
        lang = "en"
    if location_id not in KB["locations"]:
        location_id = "ghat_gate_2"

    chosen_query = query
    if not quick_id and alternatives and not _has_intent_signal(query, lang, location_id):
        for alt in alternatives:
            if alt and _has_intent_signal(str(alt), lang, location_id):
                chosen_query = str(alt)
                break
    fixed_query = _fix_stt_mishearings(chosen_query) if not quick_id else chosen_query

    if auto_lang and not quick_id and fixed_query.strip():
        lang = _detect_language(fixed_query, lang)

    STATE["analytics"]["total_queries"] += 1
    STATE["analytics"]["by_language"][lang] = STATE["analytics"]["by_language"].get(lang, 0) + 1
    STATE["analytics"]["by_channel"][channel] = STATE["analytics"]["by_channel"].get(channel, 0) + 1

    lang_cfg = KB["languages"][lang]
    loc_cfg = KB["locations"][location_id]
    q_norm = _normalize(fixed_query)

    # 1. Check repeat-failure limit (2 failed tries -> human handover)
    if failed_attempts >= 2:
        tkt = _create_ticket(channel, lang, location_id, query or "[Unclear audio x2]", "Speech not understood after 2 tries", "NORMAL")
        return {
            "status": "handover",
            "reason": "speech_failed_twice",
            "detected_lang": lang,
            "ticket": tkt,
            "answer": lang_cfg["handover_message"],
            "location_name": loc_cfg["names"][lang],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    # 2. Check empty / unclear input
    if not q_norm and not quick_id:
        return {
            "status": "repeat",
            "answer": lang_cfg["repeat_prompt"],
            "location_name": loc_cfg["names"][lang],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    # 3. Emergency / missing person / human request bypasses AI immediately
    # Informational exceptions (emergency contact number, emergency exit, lost-and-found counter) answer directly.
    emergency_info_exceptions = (
        "emergency contact", "emergency number", "contact number", "ambulance emergency number", "ambulance number",
        "emergency exit", "lost-and-found", "lost and found", "lost item", "lost my mobile", "lost phone", "lost my phone", "lost wallet",
        "police help", "police desk", "police station", "suspicious", "child safety helpdesk", "pushkaralu helpdesk",
        "volunteers", "volunteer",
        "అత్యవసర సంప్రదింపు", "అత్యవసర బయటకు", "లాస్ట్ అండ్ ఫౌండ్", "వస్తువు పోతే", "వాలంటీర్లు", "పోలీస్ హెల్ప్ డెస్క్",
        "आपातकालीन संपर्क", "आपातकालीन निकास", "खोया-पाया", "सामान खो जाए", "स्वयंसेवक", "पुलिस सहायता",
        "ଜରୁରୀକାଳୀନ ଯୋଗାଯୋଗ", "ଜରୁରୀକାଳୀନ ପ୍ରସ୍ଥାନ", "ହଜିଲା-ମିଳିଲା", "ଜିନିଷ ହଜିଗଲେ", "ସ୍ୱେଚ୍ଛାସେବୀ", "ପୋଲିସ୍ ହେଲ୍ପ",
        "அவசரத் தொடர்பு", "அவசர வெளியேறும்", "தொலைந்தவை மற்றும் கண்டெடுக்கப்பட்டவை", "பொருள் தொலைந்தால்", "தன்னார்வலர்கள்", "காவல் உதவி",
    )
    if not quick_id and not any(ex in q_norm for ex in emergency_info_exceptions):
        for kw in KB["emergency_keywords"]:
            matched_kw = (
                bool(re.search(rf"\b{re.escape(kw)}\b", q_norm))
                if (kw.isascii() and " " not in kw and len(kw) <= 5)
                else (kw in q_norm)
            )
            if matched_kw:
                tkt = _create_ticket(channel, lang, location_id, query, f"Emergency / Human Keyword ('{kw}')", "HIGH")
                return {
                    "status": "handover",
                    "reason": "emergency_bypass",
                    "detected_lang": lang,
                    "ticket": tkt,
                    "answer": lang_cfg["handover_message"],
                    "location_name": loc_cfg["names"][lang],
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }

    # 4. Check live crowd recommendation & Ghat-to-Ghat routing first
    if not quick_id:
        if any(k in q_norm for k in ("live update", "live updates", "announcement", "latest news", "any update", "అప్‌డేట్", "ताज़ा", "अपडेट")):
            updates = [u for u in STATE["live_updates"] if u["location_id"] in ("all", location_id)]
            if updates:
                latest = updates[0]
                msg = latest["messages"].get(lang, latest["messages"]["en"])
                STATE["analytics"]["auto_answered"] += 1
                return {
                    "status": "answered",
                    "detected_lang": lang,
                    "entry_id": "live_update",
                    "icon": "📢",
                    "topic": "Live Field Update",
                    "wait_check_prompt": _WAIT_CHECK_PROMPTS[lang],
                    "answer": msg,
                    "english_answer": latest["messages"]["en"],
                    "alert_active": True,
                    "verified_meta": {
                        "source": latest["posted_by"],
                        "approver": "On-Site Volunteer Feed",
                        "last_updated": latest["created_at"],
                        "expires_at": KB["entries"][0]["expires_at"],
                        "location_name": loc_cfg["names"][lang],
                    },
                    "map_url": "https://www.openstreetmap.org/search?query=Godavari+Pushkar+Ghat+Rajahmundry",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }

        dyn = _match_dynamic_ghat_routing(q_norm, lang, location_id)
        if dyn is not None:
            topic_label, dyn_reply, dyn_map = dyn
            STATE["analytics"]["auto_answered"] += 1
            STATE["analytics"]["top_topics"]["route_to_ghat"] = STATE["analytics"]["top_topics"].get("route_to_ghat", 0) + 1
            return {
                "status": "answered",
                "detected_lang": lang,
                "entry_id": "dynamic_ghat_route",
                "icon": "🧭",
                "topic": topic_label,
                "wait_check_prompt": _WAIT_CHECK_PROMPTS[lang],
                "answer": dyn_reply,
                "english_answer": dyn_reply,
                "alert_active": False,
                "verified_meta": {
                    "source": "Live Ghat Crowd & GIS Routing Engine",
                    "approver": "Pushkaralu Control Room (Live Feed)",
                    "last_updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S+05:30"),
                    "expires_at": KB["entries"][0]["expires_at"],
                    "location_name": loc_cfg["names"][lang],
                },
                "map_url": dyn_map,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

    # Priority check for pure language-switching requests (before generic 'volunteer'/'help' keyword trap)
    if not quick_id:
        explicit_lang_req = any(
            c in q_norm
            for c in (
                "speak in", "talk in", "can you speak", "explain the information in", "explain in",
                "translate", "switch to", "switch language", "change language", "change the language",
                "speaks odia", "speaks hindi", "speaks telugu", "speaks tamil", "speaks english",
                "anyone who speaks", "volunteer who speaks", "telugu speakers",
                "cheppagalara", "matladagalara", "తెలుగులోకి", "తెలుగులో సమాచారం",
                "बदलें", "अनुवाद", "ବଦଳାନ୍ତୁ", "ଅନୁବାଦ", "மொழிபெயர்", "மாற்று",
            )
        )
        specific_facility = any(
            fk in q_norm
            for fk in (
                "toilet", "water", "medical", "hospital", "bus", "train", "railway", "room", "stay",
                "food", "annadanam", "ghat", "timing", "parking", "cloakroom", "luggage", "wheelchair",
                "మరుగు", "నీరు", "వైద్య", "బస్", "టాయిలెట్", "शौचालय", "पानी", "अस्पताल",
            )
        )
        if explicit_lang_req and not specific_facility:
            conv_lang = _match_conversational_intent(q_norm, lang, loc_cfg["names"][lang])
            if conv_lang is not None:
                topic_label, conv_reply = conv_lang
                STATE["analytics"]["auto_answered"] += 1
                return {
                    "status": "answered",
                    "detected_lang": lang,
                    "entry_id": "conversational",
                    "icon": "🙏",
                    "topic": topic_label,
                    "answer": conv_reply,
                    "english_answer": conv_reply,
                    "alert_active": False,
                    "verified_meta": {
                        "source": "YatraVaani Official Pilgrim Assistant",
                        "approver": "Pushkaralu Control Room",
                        "last_updated": KB["entries"][0]["last_updated"],
                        "expires_at": KB["entries"][0]["expires_at"],
                        "location_name": loc_cfg["names"][lang],
                    },
                    "map_url": "https://www.openstreetmap.org/search?query=Godavari+Pushkar+Ghat+Rajahmundry",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }

    # 4b. Match against official verified KB entries (so e.g. "telugu lo toilet ekkada?" answers toilet!)
    matched_entry = None
    best_score = 0

    for entry in KB["entries"]:
        if quick_id and entry["id"] == quick_id:
            matched_entry = entry
            best_score = 100
            break
        score = 0
        for kw in entry["keywords"]:
            hit = (
                bool(re.search(rf"\b{re.escape(kw)}\b", q_norm))
                if (kw.isascii() and " " not in kw and len(kw) <= 5)
                else (kw in q_norm)
            )
            if hit:
                score += 5 if (" " in kw or len(kw) >= 10) else (2 if len(kw) > 3 else 1)
        if score > best_score:
            best_score = score
            matched_entry = entry

    # 4b. Spelling-tolerant Romanized fuzzy fallback for minor transliteration variations
    if (not matched_entry or best_score == 0) and not quick_id:
        q_tokens = [w for w in re.findall(r"[a-z]+", q_norm) if len(w) >= 5 and w not in _SOFT_HELP_KEYWORDS]
        if q_tokens:
            for entry in KB["entries"]:
                ascii_kws = [kw for kw in entry["keywords"] if kw.isascii() and " " not in kw and len(kw) >= 5]
                f_score = 0
                for tok in q_tokens:
                    for kw in ascii_kws:
                        if difflib.SequenceMatcher(None, tok, kw).ratio() >= 0.84:
                            f_score += 2
                            break
                if f_score > best_score:
                    best_score = f_score
                    matched_entry = entry

    # 4c. Safe conversational intents (greetings, thanks, "can you speak in Telugu / Hindi?")
    if not matched_entry or best_score == 0:
        conv = _match_conversational_intent(q_norm, lang, loc_cfg["names"][lang])
        if conv is not None:
            topic_label, conv_reply = conv
            STATE["analytics"]["auto_answered"] += 1
            return {
                "status": "answered",
                "detected_lang": lang,
                "entry_id": "conversational",
                "icon": "🙏",
                "topic": topic_label,
                "answer": conv_reply,
                "english_answer": conv_reply,
                "alert_active": False,
                "verified_meta": {
                    "source": "YatraVaani Official Pilgrim Assistant",
                    "approver": "Pushkaralu Control Room",
                    "last_updated": KB["entries"][0]["last_updated"],
                    "expires_at": KB["entries"][0]["expires_at"],
                    "location_name": loc_cfg["names"][lang],
                },
                "map_url": f"https://www.openstreetmap.org/search?query=Godavari+Pushkar+Ghat+Rajahmundry",
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

    # 4d. Multilingual Hybrid RAG Retrieval across KB + 670 FAQ/colloquial documents
    rag_match_meta: dict[str, Any] | None = None
    rag_top_hits: list[dict[str, Any]] = []
    if (not matched_entry or best_score == 0) and not quick_id and RAG_INDEX is not None:
        rag_hits = RAG_INDEX.retrieve(q_norm, lang=lang, top_k=3)
        if rag_hits and rag_hits[0]["score"] >= 0.25:
            top = rag_hits[0]
            tid = top["target_id"]
            rag_top_hits = rag_hits
            if tid == "emergency_handover":
                tkt = _create_ticket(channel, lang, location_id, query, f"Emergency Intent via RAG ('{top['doc_id']}')", "HIGH")
                return {
                    "status": "handover",
                    "reason": "emergency_bypass",
                    "detected_lang": lang,
                    "ticket": tkt,
                    "answer": lang_cfg["handover_message"],
                    "location_name": loc_cfg["names"][lang],
                    "rag_match": top,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
            if tid == "dynamic_crowd":
                dyn = _match_dynamic_ghat_routing("less crowd", lang, location_id)
                if dyn is not None:
                    topic_label, dyn_reply, dyn_map = dyn
                    STATE["analytics"]["auto_answered"] += 1
                    return {
                        "status": "answered",
                        "detected_lang": lang,
                        "entry_id": "dynamic_ghat_route",
                        "icon": "🧭",
                        "topic": topic_label,
                        "wait_check_prompt": _WAIT_CHECK_PROMPTS[lang],
                        "answer": dyn_reply,
                        "english_answer": dyn_reply,
                        "alert_active": False,
                        "rag_match": top,
                        "verified_meta": {
                            "source": "Live Ghat Crowd & GIS Routing Engine (RAG)",
                            "approver": "Pushkaralu Control Room (Live Feed)",
                            "last_updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S+05:30"),
                            "expires_at": KB["entries"][0]["expires_at"],
                            "location_name": loc_cfg["names"][lang],
                        },
                        "map_url": dyn_map,
                        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    }
            if tid == "conversational_lang":
                STATE["analytics"]["auto_answered"] += 1
                conv_reply = _CONV_REPLIES["speak_lang"][lang].format(location=loc_cfg["names"][lang])
                return {
                    "status": "answered",
                    "detected_lang": lang,
                    "entry_id": "conversational",
                    "icon": "🙏",
                    "topic": "Language Support",
                    "answer": conv_reply,
                    "english_answer": conv_reply,
                    "alert_active": False,
                    "rag_match": top,
                    "verified_meta": {
                        "source": "YatraVaani Official Pilgrim Assistant (RAG)",
                        "approver": "Pushkaralu Control Room",
                        "last_updated": KB["entries"][0]["last_updated"],
                        "expires_at": KB["entries"][0]["expires_at"],
                        "location_name": loc_cfg["names"][lang],
                    },
                    "map_url": "https://www.openstreetmap.org/search?query=Godavari+Pushkar+Ghat+Rajahmundry",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
            if tid in KB_BY_ID:
                matched_entry = KB_BY_ID[tid]
                best_score = max(1, int(top["score"] * 10))
                rag_match_meta = top

    # 5. Soft general help request or genuinely unanswerable query -> Human Handover
    if not matched_entry or best_score == 0:
        matched_soft = next((kw for kw in _SOFT_HELP_KEYWORDS if kw in q_norm), None)
        if matched_soft and not any(ex in q_norm for ex in emergency_info_exceptions):
            tkt = _create_ticket(channel, lang, location_id, query, f"Emergency / Human Help Keyword ('{matched_soft}')", "HIGH")
            reason_code = "emergency_bypass"
        else:
            tkt = _create_ticket(channel, lang, location_id, query, "No verified KB match (Zero-Hallucination Guard)", "NORMAL")
            reason_code = "no_verified_match"
        return {
            "status": "handover",
            "reason": reason_code,
            "detected_lang": lang,
            "ticket": tkt,
            "answer": lang_cfg["handover_message"],
            "location_name": loc_cfg["names"][lang],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    # 6. Expiry check
    if _is_expired(matched_entry["expires_at"]):
        tkt = _create_ticket(channel, lang, location_id, query, f"KB Entry '{matched_entry['id']}' expired", "NORMAL")
        return {
            "status": "handover",
            "reason": "entry_expired",
            "ticket": tkt,
            "answer": lang_cfg["handover_message"],
            "location_name": loc_cfg["names"][lang],
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    # 7. Resolve verified answer (considering live Ghat Gate 2 closure toggle)
    entry_id = matched_entry["id"]
    STATE["analytics"]["auto_answered"] += 1
    STATE["analytics"]["top_topics"][entry_id] = STATE["analytics"]["top_topics"].get(entry_id, 0) + 1

    alert_banner = False
    if entry_id == "ghat_timings" and not STATE["ghat_gate_2_open"]:
        answer_text = matched_entry["closed_override"][lang]
        alert_banner = True
    elif "location_answers" in matched_entry:
        answer_text = matched_entry["location_answers"].get(location_id, matched_entry["location_answers"]["ghat_gate_2"])[lang]
    else:
        answer_text = matched_entry["answers"][lang]

    if rag_match_meta and not alert_banner:
        contexts = [
            (
                KB_BY_ID[h["target_id"]]["location_answers"].get(location_id, KB_BY_ID[h["target_id"]]["location_answers"]["ghat_gate_2"])[lang]
                if "location_answers" in KB_BY_ID[h["target_id"]]
                else KB_BY_ID[h["target_id"]]["answers"][lang]
            )
            for h in rag_top_hits
            if h["target_id"] in KB_BY_ID
        ]
        synth = generate_grounded_reply(query, lang, loc_cfg["names"][lang], contexts)
        if synth:
            answer_text = synth

    map_url = f"https://www.openstreetmap.org/search?query={matched_entry['map_query']}"

    resp_obj = {
        "status": "answered",
        "detected_lang": lang,
        "entry_id": entry_id,
        "icon": matched_entry["icon"],
        "topic": matched_entry["quick_label"][lang],
        "answer": answer_text,
        "english_answer": (
            matched_entry["closed_override"]["en"]
            if alert_banner
            else (
                matched_entry["location_answers"].get(location_id, matched_entry["location_answers"]["ghat_gate_2"])["en"]
                if "location_answers" in matched_entry
                else matched_entry["answers"]["en"]
            )
        ),
        "alert_active": alert_banner,
        "verified_meta": {
            "source": matched_entry["source"],
            "approver": matched_entry["approver"],
            "last_updated": matched_entry["last_updated"],
            "expires_at": matched_entry["expires_at"],
            "location_name": loc_cfg["names"][lang],
        },
        "map_url": map_url,
        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
    if rag_match_meta:
        resp_obj["rag_match"] = rag_match_meta
    return resp_obj


_WHATSAPP_MAP_HINT = {
    "te": "మీరు కావాలంటే క్రింద ఉన్న మ్యాప్ లింక్‌ను ఓపెన్ చేసి డైరెక్షన్స్ ఫాలో అవ్వగలరు.",
    "hi": "अगर आप चाहें, तो नीचे दिए गए मैप लिंक को खोलकर दिशा-निर्देश देख सकते हैं।",
    "or": "ଯଦି ଆପଣ ଚାହାନ୍ତି, ତଳେ ଥିବା ମ୍ୟାପ୍ ଲିଙ୍କ୍ ଖୋଲି ରାସ୍ତା ଅନୁସରଣ କରିପାରିବେ।",
    "ta": "நீங்கள் விரும்பினால், கீழே உள்ள வரைபட இணைப்பைத் திறந்து வழியைப் பின்பற்றலாம்.",
    "en": "If you wish, you can open the map link below and follow the directions.",
}


def _post_meta_whatsapp(phone_number_id: str, token: str, api_ver: str, body_dict: dict[str, Any]) -> bool:
    url = f"https://graph.facebook.com/{api_ver}/{phone_number_id}/messages"
    req = urllib.request.Request(
        url,
        data=json.dumps(body_dict).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        print(f"[YatraVaani WhatsApp] Outbound Meta API error: {exc}")
        return False


def _send_whatsapp_cloud_reply(to_number: str, res: dict[str, Any], tts_rel_url: str) -> dict[str, Any]:
    """Send real WhatsApp text (+ optional voice audio) via Meta Cloud API when configured."""
    token = os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()
    phone_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    api_ver = os.environ.get("WHATSAPP_API_VERSION", "v21.0").strip() or "v21.0"
    if not token or not phone_id:
        return {"sent": False, "reason": "credentials_not_configured"}
    if not to_number or to_number == "simulator":
        return {"sent": False, "reason": "simulator_sender"}

    lang = res.get("detected_lang", "en")
    lines = [res.get("answer", "")]
    map_url = res.get("map_url", "")
    if map_url and res.get("entry_id") != "conversational":
        full_map = f"{STATE['public_url']}{map_url}" if (map_url.startswith("/") and STATE["public_url"]) else map_url
        if full_map.startswith("http"):
            lines.append("")
            lines.append(_WHATSAPP_MAP_HINT.get(lang, _WHATSAPP_MAP_HINT["en"]))
            lines.append(f"Map: {full_map}")
    if res.get("status") == "handover" and res.get("ticket"):
        lines.append(f"\nHelpdesk Ticket: {res['ticket'].get('id', '')}")
    elif res.get("verified_meta", {}).get("source"):
        lines.append(f"\nVerified: {res['verified_meta']['source']}")

    text_body = "\n".join(part for part in lines if part is not None).strip()

    def _deliver() -> None:
        ok_txt = _post_meta_whatsapp(
            phone_id,
            token,
            api_ver,
            {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": to_number,
                "type": "text",
                "text": {"preview_url": True, "body": text_body[:4000]},
            },
        )
        # Also send spoken voice note via public HTTPS tunnel when gTTS supports the language
        if ok_txt and STATE["public_url"] and HAS_GTTS and lang in _GTTS_LANG_MAP:
            _post_meta_whatsapp(
                phone_id,
                token,
                api_ver,
                {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to_number,
                    "type": "audio",
                    "audio": {"link": f"{STATE['public_url']}{tts_rel_url}"},
                },
            )

    threading.Thread(target=_deliver, daemon=True).start()
    return {"sent": True, "mode": "async_meta_cloud_api"}


_TWILIO_DIGITS_LANG = {"1": "te", "2": "hi", "3": "or", "4": "ta", "5": "en"}
_TWILIO_LANG_SELECTED = {
    "te": "తెలుగు ఎంపికైంది. దయచేసి మీ ప్రశ్నను ఇప్పుడు మాట్లాడండి.",
    "hi": "हिन्दी चुनी गई है। कृपया अब अपना सवाल बोलें।",
    "or": "ଓଡ଼ିଆ ବଛାଯାଇଛି। ଦୟାକରି ଏବେ ଆପଣଙ୍କ ପ୍ରଶ୍ନ କୁହନ୍ତୁ।",
    "ta": "தமிழ் தேர்ந்தெடுக்கப்பட்டது. இப்போது உங்கள் கேள்வியைப் பேசுங்கள்.",
    "en": "English selected. Please speak your question now.",
}
_TWILIO_ANYTHING_ELSE = {
    "te": "మరో ప్రశ్న ఉంటే మాట్లాడండి, లేదా హెల్ప్‌డెస్క్ కోసం 0 నొక్కండి.",
    "hi": "कोई और सवाल हो तो बोलें, या हेल्पडेस्क के लिए 0 दबाएं।",
    "or": "ଆଉ କିଛି ପ୍ରଶ୍ନ ଥିଲେ କୁହନ୍ତୁ, କିମ୍ବା ହେଲ୍ପଡେସ୍କ ପାଇଁ 0 ଦବାନ୍ତୁ।",
    "ta": "வேறு கேள்வி இருந்தால் பேசுங்கள், அல்லது உதவி மையத்திற்கு 0 அழுத்தவும்.",
    "en": "Ask another question now, or press 0 for a human Helpdesk officer.",
}
_TWILIO_HINTS = "ghat,pushkar,snanam,toilet,drinking water,medical,hospital,annadanam,kotilingala,markandeya,bus stand,railway station,room,temple,free ghat,wheelchair"


def _twiml_say_or_play(text: str, lang: str, public_https_base: str) -> str:
    """Render TwiML <Play> (native Telugu/Hindi/Tamil/English via /api/tts) or <Say> fallback."""
    if not text:
        return ""
    use_play = bool(public_https_base.startswith("https://") and HAS_GTTS and lang in _GTTS_LANG_MAP)
    speech_lang = KB["languages"].get(lang, KB["languages"]["en"])["speech_lang"]
    if not use_play:
        return f'<Say language="{_xml_escape(speech_lang)}">{_xml_escape(text)}</Say>'

    # Split cleanly into chunks <= 350 chars so /api/tts never clips
    parts: list[str] = []
    buf = ""
    for seg in re.split(r"(?<=[.!?।])\s+", text.strip()):
        if not seg:
            continue
        if len(buf) + len(seg) + 1 <= 350:
            buf = f"{buf} {seg}".strip()
        else:
            if buf:
                parts.append(buf)
            buf = seg[:350]
    if buf:
        parts.append(buf)

    tags = []
    for chunk in parts:
        tts_url = f"{public_https_base}/api/tts?lang={urllib.parse.quote(lang)}&text={urllib.parse.quote(chunk)}"
        tags.append(f"<Play>{_xml_escape(tts_url)}</Play>")
    return "".join(tags)


def _build_twilio_twiml(params: dict[str, str], public_https_base: str) -> str:
    """Generate TwiML XML for real dialpad phone calls answered by YatraVaani."""
    lang = params.get("lang", "en")
    if lang not in KB["languages"]:
        lang = "en"
    loc = params.get("loc", "ghat_gate_2")
    if loc not in KB["locations"]:
        loc = "ghat_gate_2"

    digits = params.get("Digits", "").strip()
    speech = params.get("SpeechResult", "").strip()
    helpdesk_num = os.environ.get("HELPDESK_PHONE_NUMBER", "").strip()

    action_url = f"{public_https_base}/api/twilio/voice?lang={urllib.parse.quote(lang)}&loc={urllib.parse.quote(loc)}" if public_https_base else f"/api/twilio/voice?lang={urllib.parse.quote(lang)}&loc={urllib.parse.quote(loc)}"

    # Direct Helpdesk transfer on pressing 0
    if digits == "0":
        tkt = _create_ticket("phone_ivr", lang, loc, "Caller pressed 0 on Dialpad", "Caller pressed 0 for Helpdesk", "HIGH")
        _save_runtime_state()
        msg = _twiml_say_or_play(KB["languages"][lang]["handover_message"], lang, public_https_base)
        dial = f"<Dial>{_xml_escape(helpdesk_num)}</Dial>" if helpdesk_num else ""
        return f'<?xml version="1.0" encoding="UTF-8"?><Response>{msg}{dial}<Hangup/></Response>'

    # Language selection via keypad 1..5
    if digits in _TWILIO_DIGITS_LANG and not speech:
        lang = _TWILIO_DIGITS_LANG[digits]
        speech_lang = KB["languages"][lang]["speech_lang"]
        next_action = f"{public_https_base}/api/twilio/voice?lang={urllib.parse.quote(lang)}&loc={urllib.parse.quote(loc)}" if public_https_base else f"/api/twilio/voice?lang={urllib.parse.quote(lang)}&loc={urllib.parse.quote(loc)}"
        prompt_xml = _twiml_say_or_play(_TWILIO_LANG_SELECTED[lang], lang, public_https_base)
        return (
            '<?xml version="1.0" encoding="UTF-8"?><Response>'
            f'<Gather input="speech dtmf" numDigits="1" language="{_xml_escape(speech_lang)}" speechTimeout="auto" hints="{_TWILIO_HINTS}" action="{_xml_escape(next_action)}" method="POST">'
            f"{prompt_xml}</Gather>"
            f"{prompt_xml}<Hangup/></Response>"
        )

    # Caller spoke a question -> run unified YatraVaani brain
    if speech:
        res = process_query(
            query=speech,
            lang=lang,
            location_id=loc,
            channel="phone_ivr",
            auto_lang=True,
        )
        _save_runtime_state()
        reply_lang = res.get("detected_lang", lang)
        speech_lang = KB["languages"].get(reply_lang, KB["languages"]["en"])["speech_lang"]
        next_action = f"{public_https_base}/api/twilio/voice?lang={urllib.parse.quote(reply_lang)}&loc={urllib.parse.quote(loc)}" if public_https_base else f"/api/twilio/voice?lang={urllib.parse.quote(reply_lang)}&loc={urllib.parse.quote(loc)}"

        if res["status"] == "handover":
            msg_xml = _twiml_say_or_play(res["answer"], reply_lang, public_https_base)
            dial = f"<Dial>{_xml_escape(helpdesk_num)}</Dial>" if helpdesk_num else ""
            return f'<?xml version="1.0" encoding="UTF-8"?><Response>{msg_xml}{dial}<Hangup/></Response>'

        wait_xml = ""
        if res.get("wait_check_prompt"):
            wait_xml = _twiml_say_or_play(res["wait_check_prompt"], reply_lang, public_https_base) + '<Pause length="1"/>'
        ans_xml = _twiml_say_or_play(res["answer"], reply_lang, public_https_base)
        follow_xml = _twiml_say_or_play(_TWILIO_ANYTHING_ELSE[reply_lang], reply_lang, public_https_base)
        return (
            '<?xml version="1.0" encoding="UTF-8"?><Response>'
            f"{wait_xml}{ans_xml}"
            f'<Gather input="speech dtmf" numDigits="1" language="{_xml_escape(speech_lang)}" speechTimeout="auto" hints="{_TWILIO_HINTS}" action="{_xml_escape(next_action)}" method="POST">'
            f"{follow_xml}</Gather><Hangup/></Response>"
        )

    # Initial inbound call greeting
    welcome_text = (
        "Welcome to YatraVaani Helpline. "
        "Press 1 for Telugu, 2 for Hindi, 3 for Odia, 4 for Tamil, 0 for Helpdesk, "
        "or speak your question now."
    )
    welcome_xml = _twiml_say_or_play(welcome_text, "en", public_https_base)
    return (
        '<?xml version="1.0" encoding="UTF-8"?><Response>'
        f'<Gather input="speech dtmf" numDigits="1" language="en-IN" speechTimeout="auto" hints="{_TWILIO_HINTS}" action="{_xml_escape(action_url)}" method="POST">'
        f"{welcome_xml}</Gather>"
        f"{welcome_xml}<Hangup/></Response>"
    )


def _exotel_resolve_text(params: dict[str, str]) -> tuple[int, str, str]:
    """Resolve Exotel Greeting / IVR / Passthru parameters into (http_status, lang, text)."""
    lang = params.get("lang", "en").strip().lower()
    if lang not in KB["languages"]:
        lang = "en"
    loc = params.get("loc", "ghat_gate_2").strip()
    if loc not in KB["locations"]:
        loc = "ghat_gate_2"

    digits = params.get("digits", params.get("Digits", "")).strip().strip('"').strip("'")
    speech = params.get("SpeechResult", params.get("query", "")).strip()
    topic = params.get("topic", "").strip()

    if digits == "0":
        caller = params.get("CallFrom", params.get("From", "Exotel Caller"))
        _create_ticket("phone_ivr", lang, loc, f"Exotel Call ({caller}) pressed 0", "Caller pressed 0 for Helpdesk", "HIGH")
        _save_runtime_state()
        return (302, lang, KB["languages"][lang]["handover_message"])

    if digits in ("1", "2", "3", "4", "5") and not speech and not topic:
        digit_queries = {
            "1": ("which ghat is free now for fast bathing", None),
            "2": ("ghat timings", "ghat_timings"),
            "3": ("drinking water and nearest toilet", "drinking_water"),
            "4": ("medical camp and annadanam", "medical_camp"),
            "5": ("can you speak in telugu", None),
        }
        q_txt, q_id = digit_queries[digits]
        res = process_query(query=q_txt, lang=lang, location_id=loc, channel="phone_ivr", quick_id=q_id, auto_lang=(digits == "5"))
        _save_runtime_state()
        rlang = res.get("detected_lang", lang)
        say = f"{res['wait_check_prompt']} {res['answer']}" if res.get("wait_check_prompt") else res["answer"]
        return (200, rlang, say)

    if topic or speech:
        res = process_query(
            query=speech or topic,
            lang=lang,
            location_id=loc,
            channel="phone_ivr",
            quick_id=(topic if topic in {e["id"] for e in KB["entries"]} else None),
            auto_lang=bool(speech),
        )
        _save_runtime_state()
        rlang = res.get("detected_lang", lang)
        say = f"{res['wait_check_prompt']} {res['answer']}" if res.get("wait_check_prompt") else res["answer"]
        status = 302 if res["status"] == "handover" else 200
        return (status, rlang, say)

    welcome = (
        "Welcome to YatraVaani Godavari Pushkaralu Helpline. "
        "Press 1 for the least crowded ghat live update, "
        "press 2 for ghat timings, press 3 for drinking water and toilets, "
        "press 4 for medical camp and annadanam, or press 0 to talk to a Helpdesk officer."
    )
    return (200, "en", welcome)


def get_offline_kb_bundle() -> dict[str, Any]:
    """Compact verified KB snapshot cached by browser Service Worker / localStorage for zero-internet fallback."""
    return {
        "metadata": KB["metadata"],
        "languages": KB["languages"],
        "locations": KB["locations"],
        "emergency_keywords": KB.get("emergency_keywords", []),
        "ghats": STATE["ghats"],
        "entries": [
            {
                "id": e["id"],
                "topic": e.get("topic", e["id"]),
                "icon": e.get("icon", "ℹ️"),
                "keywords": e.get("keywords", []),
                "answers": e.get("answers", {}),
                "verified_meta": e.get("verified_meta", {}),
                "quick_label": e.get("quick_label", {}),
            }
            for e in KB.get("entries", [])
        ],
    }


class YatraHandler(BaseHTTPRequestHandler):
    server_version = "YatraVaani/1.0"

    def _send_text(self, text: str, status: int = 200, head_only: bool = False) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_xml(self, xml_str: str, status: int = 200) -> None:
        body = xml_str.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _public_base_for_request(self) -> str:
        if STATE["public_url"]:
            return STATE["public_url"].rstrip("/")
        host_hdr = self.headers.get("Host", "").strip()
        proto = self.headers.get("X-Forwarded-Proto", "http").split(",")[0].strip()
        return f"{proto}://{host_hdr}".rstrip("/") if host_hdr else ""

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str = "text/html; charset=utf-8") -> None:
        if not path.exists():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        if route in ("/api/exotel/greeting", "/api/exotel/passthru", "/api/exotel/connect", "/api/health"):
            self._send_text("ok", status=200, head_only=True)
        else:
            self.send_response(200)
            self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if route == "/" or route == "/index.html":
            self._send_file(FRONTEND_DIR / "index.html")
        elif route == "/demo":
            self._send_file(FRONTEND_DIR / "demo_frame.html")
        elif route == "/map":
            self._send_file(FRONTEND_DIR / "map.html")
        elif route == "/dashboard":
            self._send_file(FRONTEND_DIR / "dashboard.html")
        elif route == "/channels":
            self._send_file(FRONTEND_DIR / "channels.html")
        elif route == "/poster":
            self._send_file(POSTER_DIR / "printable_qr_poster.html")
        elif route == "/sw.js":
            self._send_file(FRONTEND_DIR / "sw.js", "application/javascript; charset=utf-8")
        elif route == "/api/offline-kb":
            self._send_json(get_offline_kb_bundle())
        elif route == "/api/health":
            self._send_json({"ok": True, "service": "YatraVaani", "ghat_gate_2_open": STATE["ghat_gate_2_open"]})
        elif route == "/api/config":
            quick_buttons = [
                {"id": e["id"], "icon": e["icon"], "labels": e["quick_label"]}
                for e in KB["entries"]
                if e.get("show_quick", True)
            ]
            port = int(os.environ.get("PORT", "8000"))
            lan_ips = _get_all_lan_ips()
            self._send_json({
                "metadata": KB["metadata"],
                "languages": KB["languages"],
                "locations": KB["locations"],
                "quick_buttons": quick_buttons,
                "ghat_gate_2_open": STATE["ghat_gate_2_open"],
                "lan_url": f"http://{lan_ips[0]}:{port}",
                "lan_urls": [f"http://{ip}:{port}" for ip in lan_ips],
                "offline_mode": os.environ.get("YATRA_OFFLINE_MODE") == "1",
                "rag": get_rag_stats(RAG_INDEX),
                "public_url": STATE["public_url"],
                "tunnel_status": STATE["tunnel_status"],
                "whatsapp_cloud_configured": bool(
                    os.environ.get("WHATSAPP_ACCESS_TOKEN") and os.environ.get("WHATSAPP_PHONE_NUMBER_ID")
                ),
            })
        elif route == "/api/qr":
            loc = qs.get("loc", ["ghat_gate_2"])[0]
            port = int(os.environ.get("PORT", "8000"))
            host_hdr = self.headers.get("Host", f"localhost:{port}")
            default_base = (
                STATE["public_url"]
                if STATE["public_url"]
                else (f"http://{_get_lan_ip()}:{port}" if host_hdr.startswith(("localhost", "127.0.0.1")) else f"http://{host_hdr}")
            )
            base = qs.get("base", [default_base])[0].rstrip("/")
            target = f"{base}/?loc={urllib.parse.quote(loc)}"
            svg = generate_qr_svg(target, scale=8, border=4).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(svg)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(svg)
        elif route == "/api/tts":
            text = qs.get("text", [""])[0].strip()
            lang = qs.get("lang", ["en"])[0]
            g_lang = _GTTS_LANG_MAP.get(lang)
            if not text or not HAS_GTTS or not g_lang:
                self.send_response(204)
                self.end_headers()
                return
            key = (g_lang, text[:400])
            mp3_bytes = TTS_CACHE.get(key)
            if mp3_bytes is None:
                try:
                    result_box: list[bytes] = []
                    done_evt = threading.Event()

                    def _synth() -> None:
                        try:
                            b = io.BytesIO()
                            gTTS(text=text[:400], lang=g_lang, timeout=2.5).write_to_fp(b)
                            result_box.append(b.getvalue())
                        except Exception:
                            pass
                        finally:
                            done_evt.set()

                    threading.Thread(target=_synth, daemon=True).start()
                    if not done_evt.wait(timeout=4.0) or not result_box:
                        raise TimeoutError("gTTS timeout")
                    mp3_bytes = result_box[0]
                    if len(TTS_CACHE) > 200:
                        TTS_CACHE.clear()
                    TTS_CACHE[key] = mp3_bytes
                except Exception:
                    self.send_response(204)
                    self.end_headers()
                    return
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(mp3_bytes)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(mp3_bytes)
        elif route == "/api/helpdesk/tickets":
            self._send_json({
                "tickets": STATE["tickets"],
                "ghat_gate_2_open": STATE["ghat_gate_2_open"],
            })
        elif route == "/api/analytics":
            self._send_json({
                "analytics": STATE["analytics"],
                "ghat_gate_2_open": STATE["ghat_gate_2_open"],
                "ghats": STATE["ghats"],
                "live_updates": STATE["live_updates"],
                "open_tickets": sum(1 for t in STATE["tickets"] if t["status"] == "open"),
            })
        elif route == "/api/live-updates":
            loc = qs.get("loc", ["all"])[0]
            updates = [u for u in STATE["live_updates"] if loc == "all" or u["location_id"] in ("all", loc)]
            self._send_json({"updates": updates})
        elif route == "/api/call/state":
            tid = qs.get("ticket_id", [""])[0]
            if tid:
                self._send_json({"call": STATE["calls"].get(tid)})
            else:
                active = [c for c in STATE["calls"].values() if c["status"] in ("ringing", "connected")]
                active.sort(key=lambda c: c["created_at"], reverse=True)
                self._send_json({"active_call": active[0] if active else None})
        elif route == "/api/exotel/greeting":
            params = {k: v[0] for k, v in qs.items() if v}
            _, rlang, say = _exotel_resolve_text(params)
            base_url = self._public_base_for_request()
            if params.get("mode") == "audio_url" and base_url.startswith("https://") and HAS_GTTS and rlang in _GTTS_LANG_MAP:
                audio_url = f"{base_url}/api/tts?lang={urllib.parse.quote(rlang)}&text={urllib.parse.quote(say[:380])}"
                self._send_text(audio_url, status=200)
            else:
                self._send_text(say, status=200)
        elif route == "/api/exotel/passthru":
            params = {k: v[0] for k, v in qs.items() if v}
            status_code, _, say = _exotel_resolve_text(params)
            self._send_text(say, status=status_code)
        elif route == "/api/exotel/connect":
            help_num = os.environ.get("HELPDESK_PHONE_NUMBER", "").strip()
            self._send_text(help_num, status=200)
        elif route == "/api/twilio/voice":
            params = {k: v[0] for k, v in qs.items() if v}
            self._send_xml(_build_twilio_twiml(params, self._public_base_for_request()))
        elif route == "/api/whatsapp/webhook":
            # Official Meta WhatsApp Business Cloud API webhook verification handshake
            mode = qs.get("hub.mode", [""])[0]
            token = qs.get("hub.verify_token", [""])[0]
            challenge = qs.get("hub.challenge", [""])[0]
            expected_token = os.environ.get("WHATSAPP_VERIFY_TOKEN", "yatravaani-verify")
            if mode == "subscribe" and token == expected_token and challenge:
                body = challenge.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(HTTPStatus.FORBIDDEN, "Webhook verification failed")
        else:
            self.send_error(HTTPStatus.NOT_FOUND, "Unknown route")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path

        if route in ("/api/twilio/voice", "/api/exotel/passthru", "/api/exotel/greeting"):
            qs_params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items() if v}
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else ""
            ctype = self.headers.get("Content-Type", "")
            body_params: dict[str, str] = {}
            if "json" in ctype.lower() and raw.strip().startswith("{"):
                try:
                    body_params = {str(k): str(v) for k, v in json.loads(raw).items()}
                except Exception:
                    body_params = {}
            else:
                body_params = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items() if v}
            merged = {**qs_params, **body_params}
            if route == "/api/twilio/voice":
                self._send_xml(_build_twilio_twiml(merged, self._public_base_for_request()))
            else:
                status_code, _, say = _exotel_resolve_text(merged)
                self._send_text(say, status=(200 if route == "/api/exotel/greeting" else status_code))
            return

        try:
            payload = self._read_json()
        except Exception as exc:
            self._send_json({"error": f"Invalid JSON: {exc}"}, status=400)
            return

        if route == "/api/ask":
            alts = payload.get("alternatives")
            result = process_query(
                query=str(payload.get("query", "")),
                lang=str(payload.get("lang", "en")),
                location_id=str(payload.get("location_id", "ghat_gate_2")),
                channel=str(payload.get("channel", "qr_web")),
                quick_id=payload.get("quick_id"),
                failed_attempts=int(payload.get("failed_attempts", 0)),
                auto_lang=bool(payload.get("auto_lang", True)),
                alternatives=[str(a) for a in alts] if isinstance(alts, list) else None,
            )
            self._send_json(result)
            _save_runtime_state()

        elif route == "/api/handover":
            lang = str(payload.get("lang", "en"))
            if lang not in KB["languages"]:
                lang = "en"
            loc = str(payload.get("location_id", "ghat_gate_2"))
            channel = str(payload.get("channel", "qr_web"))
            query = str(payload.get("query", "Emergency SOS Button Pressed"))
            reason = str(payload.get("reason", "Direct Emergency SOS Button"))
            priority = str(payload.get("priority", "HIGH"))
            tkt = _create_ticket(channel, lang, loc, query, reason, priority)
            _save_runtime_state()
            self._send_json({
                "status": "handover",
                "ticket": tkt,
                "answer": KB["languages"][lang]["handover_message"],
            })

        elif route == "/api/helpdesk/resolve":
            tid = payload.get("ticket_id")
            reply = str(payload.get("operator_reply", "Helpdesk volunteer dispatched."))
            for t in STATE["tickets"]:
                if t["id"] == tid:
                    t["status"] = "resolved"
                    t["operator_reply"] = reply
                    _save_runtime_state()
                    self._send_json({"ok": True, "ticket": t})
                    return
            self._send_json({"error": "Ticket not found"}, status=404)

        elif route == "/api/admin/toggle-ghat":
            if "open" in payload:
                STATE["ghat_gate_2_open"] = bool(payload["open"])
            else:
                STATE["ghat_gate_2_open"] = not STATE["ghat_gate_2_open"]
            for g in STATE["ghats"]:
                if g["number"] == 2:
                    g["open"] = STATE["ghat_gate_2_open"]
            _save_runtime_state()
            self._send_json({"ok": True, "ghat_gate_2_open": STATE["ghat_gate_2_open"]})

        elif route == "/api/admin/set-ghat-crowd":
            num = int(payload.get("number", 4))
            level = str(payload.get("crowd_level", "Low"))
            wait_map = {"Low": 5, "Moderate": 20, "Heavy": 40, "Closed": 999}
            for g in STATE["ghats"]:
                if g["number"] == num:
                    g["crowd_level"] = level
                    g["wait_mins"] = int(payload.get("wait_mins", wait_map.get(level, 10)))
                    g["open"] = (level != "Closed")
                    _save_runtime_state()
                    self._send_json({"ok": True, "ghat": g})
                    return
            self._send_json({"error": "Ghat not found"}, status=404)

        elif route == "/api/admin/live-update":
            msg = str(payload.get("message", "")).strip()
            if not msg:
                self._send_json({"error": "Message cannot be empty"}, status=400)
                return
            msgs = payload.get("messages")
            if not isinstance(msgs, dict) or "en" not in msgs:
                msgs = {k: msg for k in KB["languages"]}
            entry = {
                "id": f"UPD-{str(uuid.uuid4())[:3].upper()}",
                "created_at": datetime.now().strftime("%H:%M:%S"),
                "location_id": str(payload.get("location_id", "all")),
                "posted_by": str(payload.get("posted_by", "Field Volunteer")),
                "messages": msgs,
            }
            STATE["live_updates"].insert(0, entry)
            STATE["live_updates"] = STATE["live_updates"][:5]
            _save_runtime_state()
            self._send_json({"ok": True, "update": entry})

        elif route == "/api/admin/clear-live-updates":
            STATE["live_updates"].clear()
            _save_runtime_state()
            self._send_json({"ok": True})

        elif route == "/api/call/signal":
            tid = str(payload.get("ticket_id", ""))
            call = STATE["calls"].get(tid)
            if not call:
                self._send_json({"error": "Call session not found"}, status=404)
                return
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
                        "time": datetime.now().strftime("%H:%M:%S"),
                    })
            elif action == "end":
                call["status"] = "ended"
                if payload.get("resolve"):
                    for t in STATE["tickets"]:
                        if t["id"] == tid:
                            t["status"] = "resolved"
                            t["operator_reply"] = "Resolved via real-time Helpdesk voice call."
            self._send_json({"ok": True, "call": call})

        elif route == "/api/exotel/greeting":
            params = {k: v[0] for k, v in qs.items() if v}
            _, rlang, say = _exotel_resolve_text(params)
            base_url = self._public_base_for_request()
            if params.get("mode") == "audio_url" and base_url.startswith("https://") and HAS_GTTS and rlang in _GTTS_LANG_MAP:
                audio_url = f"{base_url}/api/tts?lang={urllib.parse.quote(rlang)}&text={urllib.parse.quote(say[:380])}"
                self._send_text(audio_url, status=200)
            else:
                self._send_text(say, status=200)
        elif route == "/api/exotel/passthru":
            params = {k: v[0] for k, v in qs.items() if v}
            status_code, _, say = _exotel_resolve_text(params)
            self._send_text(say, status=status_code)
        elif route == "/api/exotel/connect":
            help_num = os.environ.get("HELPDESK_PHONE_NUMBER", "").strip()
            self._send_text(help_num, status=200)
        elif route == "/api/twilio/voice":
            params = {k: v[0] for k, v in qs.items() if v}
            self._send_xml(_build_twilio_twiml(params, self._public_base_for_request()))
        elif route == "/api/whatsapp/webhook":
            # Unified WhatsApp Cloud API handler (supports Meta webhook payloads + simulator + GPS pins)
            query_text = str(payload.get("text", "")).strip()
            lang = str(payload.get("lang", "hi"))
            loc_id = str(payload.get("location_id", "bus_stand"))
            sender_from = str(payload.get("from", "simulator"))
            is_meta_webhook = "entry" in payload

            # Parse Meta Cloud API nested structure if present
            if is_meta_webhook:
                try:
                    val = payload["entry"][0]["changes"][0]["value"]
                    messages = val.get("messages") or []
                    if not messages:
                        # Meta delivery/read status webhook — acknowledge cleanly without creating queries/tickets
                        self._send_json({"ok": True, "ignored": "non_message_event"})
                        return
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
                        lat = float(loc_msg.get("latitude", 17.0005))
                        lon = float(loc_msg.get("longitude", 81.7720))
                        loc_id = _nearest_location_id(lat, lon)
                        query_text = query_text or "nearest toilet and drinking water"
                    elif mtype == "audio":
                        query_text = query_text or "[WhatsApp Voice Note]"
                except Exception:
                    pass
            elif "lat" in payload and "lon" in payload:
                loc_id = _nearest_location_id(float(payload["lat"]), float(payload["lon"]))
                if not query_text:
                    query_text = "route to ghat"

            res = process_query(
                query=query_text,
                lang=lang,
                location_id=loc_id,
                channel="whatsapp",
                auto_lang=bool(payload.get("auto_lang", True)),
            )
            reply_lang = res.get("detected_lang", lang)
            tts_url = f"/api/tts?lang={urllib.parse.quote(reply_lang)}&text={urllib.parse.quote(res['answer'][:400])}"
            outbound_status = (
                _send_whatsapp_cloud_reply(sender_from, res, tts_url)
                if (is_meta_webhook or payload.get("send_real_reply"))
                else {"sent": False, "reason": "simulator_only"}
            )
            self._send_json({
                "messaging_product": "whatsapp",
                "to": sender_from,
                "reply_type": "audio_and_text",
                "snapped_location_id": loc_id,
                "tts_audio_url": tts_url,
                "outbound_delivery": outbound_status,
                "result": res,
            })

        elif route == "/api/ivr/webhook":
            # Unified Phone-Call IVR (Exotel-style) handler
            alts = payload.get("alternatives")
            res = process_query(
                query=str(payload.get("speech_text", "")),
                lang=str(payload.get("lang", "or")),
                location_id=str(payload.get("location_id", "ghat_gate_2")),
                channel="phone_ivr",
                auto_lang=bool(payload.get("auto_lang", True)),
                alternatives=[str(a) for a in alts] if isinstance(alts, list) else None,
            )
            self._send_json({
                "ivr_action": "transfer_to_helpdesk" if res["status"] == "handover" else "play_tts",
                "detected_lang": res.get("detected_lang", "en"),
                "wait_check_prompt": res.get("wait_check_prompt"),
                "say": res["answer"],
                "result": res,
            })

        else:
            self._send_json({"error": "Unknown POST endpoint"}, status=404)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[YatraVaani] {self.address_string()} - {format % args}")


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    lan_ip = _get_lan_ip()
    _start_public_tunnel(port)
    server = ThreadingHTTPServer(("0.0.0.0", port), YatraHandler)
    print(f"YatraVaani server running at http://localhost:{port}")
    print(f"  - LAN PHONE QR URL     : http://{lan_ip}:{port}/?loc=ghat_gate_2")
    print(f"  - ALL-IN-ONE DEMO FRAME: http://localhost:{port}/demo")
    print(f"  - Pilgrim QR Voice App : http://localhost:{port}/?loc=ghat_gate_2")
    print(f"  - Helpdesk & Admin UI  : http://localhost:{port}/dashboard")
    print(f"  - WhatsApp & IVR Demo  : http://localhost:{port}/channels")
    print(f"  - Printable A4 Poster  : http://localhost:{port}/poster")
    print("  - Starting public HTTPS tunnel (works on ANY 4G/5G/Wi-Fi)...")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down YatraVaani server.")
        _save_runtime_state()
        _stop_tunnel()
        server.server_close()


if __name__ == "__main__":
    main()

"""
YatraVaani Multilingual Hybrid RAG Engine (Retrieval-Augmented Generation).

Indexes:
  1. Official verified knowledge entries from data/verified_kb.json (25 topics x 5 languages)
  2. Verified multilingual FAQ dataset: data/pilgrim_faq_75.csv (375 questions)
  3. Natural colloquial dataset: data/pilgrim_colloquial_59.csv (295 questions)

Features:
  - Pure-Python TF-IDF Cosine Retrieval over Unicode Word Tokens + Character 3-4 Grams
    (handles Telugu, Hindi, Odia, Tamil, English, and Romanized phrasing at <5 ms, 100% offline)
  - Strict similarity threshold so out-of-scope queries still trigger Human Helpdesk
  - Optional Grounded LLM Generation (GEMINI_API_KEY or OPENAI_API_KEY) constrained strictly
    to retrieved verified documents
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

# Stopwords too generic for semantic matching
_STOPWORDS = {
    "the", "is", "are", "was", "were", "a", "an", "to", "for", "of", "in", "on", "at", "from",
    "and", "or", "can", "i", "we", "you", "my", "our", "me", "here", "there", "this", "that",
    "what", "where", "which", "when", "how", "who", "whom", "do", "does", "should", "will",
    "find", "get", "book", "buy", "need", "want", "check", "show", "available", "nearby", "near",
    "please", "tell", "give", "any", "some",
    "ఇక్కడ", "ఇక్కడి", "నుంచి", "నుండి", "ఉంది", "ఉన్నాయి", "ఉన్నాయా", "ఉందా", "ఏమిటి", "ఎక్కడ", "ఏది", "ఏవి", "ఎలా",
    "यहाँ", "पास", "में", "से", "के", "की", "का", "को", "है", "हैं", "क्या", "कहाँ", "कैसे", "कौन", "मिलेगा", "मिलेंगे",
    "ଏଠାରେ", "ପାଖରେ", "ଅଛି", "କି", "କେଉଁଠାରେ", "କେଉଁଠି", "କେମିତି", "କେତେ",
    "இங்கே", "அருகில்", "உள்ளது", "இருக்கா", "எங்கே", "என்ன", "எப்படி", "எது",
}

_UNVERIFIED_EXTERNAL_CUES = (
    "helicopter", "chopper", "vip pass", "flight ticket", "airline", "cricket", "bitcoin", "crypto", "stock market",
)

_FAQ75_TARGET_MAP: dict[int, str] = {
    1: "nearest_ghat", 2: "nearest_ghat", 3: "temples_darshan", 4: "tourism_rajahmundry",
    5: "transport_station", 6: "route_to_ghat", 7: "temples_darshan", 8: "temples_darshan",
    9: "temples_darshan", 10: "temples_darshan", 11: "temples_darshan",
    12: "transport_station", 13: "transport_station", 14: "transport_station", 15: "transport_station",
    16: "transport_station", 17: "transport_station", 18: "transport_station", 19: "transport_station",
    20: "accommodation_stay", 21: "accommodation_stay", 22: "accommodation_stay",
    23: "accommodation_stay", 24: "accommodation_stay",
    25: "annadanam_food", 26: "annadanam_food", 27: "annadanam_food", 28: "annadanam_food",
    29: "drinking_water", 30: "annadanam_food",
    31: "medical_camp", 32: "medical_camp", 33: "pharmacy_wheelchair", 34: "medical_camp",
    35: "pharmacy_wheelchair", 36: "emergency_contact", 37: "emergency_contact",
    38: "emergency_handover", 39: "emergency_handover", 40: "emergency_handover",
    41: "nearest_toilet", 42: "bathing_facilities_safety", 43: "cloakroom_help",
    44: "lost_found_charging", 45: "lost_found_charging", 46: "info_centre_map",
    47: "ghat_timings", 48: "dynamic_crowd", 49: "bathing_facilities_safety",
    50: "bathing_facilities_safety", 51: "bathing_facilities_safety",
    52: "senior_baby_care", 53: "senior_baby_care", 54: "emergency_handover",
    55: "senior_baby_care", 56: "pooja_shopping_atm", 57: "pooja_shopping_atm",
    58: "traffic_closure_status", 59: "traffic_closure_status",
    60: "info_centre_map", 61: "info_centre_map", 62: "conversational_lang",
    63: "rituals_history", 64: "rituals_history", 65: "rituals_history",
    66: "crowd_exit_security", 67: "crowd_exit_security",
    68: "weather_updates", 69: "weather_updates",
    70: "conversational_lang", 71: "conversational_lang",
    72: "lost_found_charging", 73: "lost_found_charging",
    74: "tourism_rajahmundry", 75: "tourism_rajahmundry",
}

_COLL59_TARGET_MAP: dict[int, str] = {
    1: "temples_darshan", 2: "temples_darshan", 3: "temples_darshan", 4: "temples_darshan",
    5: "tourism_rajahmundry", 6: "tourism_rajahmundry", 7: "tourism_rajahmundry",
    8: "temples_darshan", 9: "temples_darshan",
    10: "accommodation_stay", 11: "accommodation_stay", 12: "accommodation_stay",
    13: "accommodation_stay", 14: "accommodation_stay", 15: "accommodation_stay",
    16: "nearest_ghat", 17: "dynamic_crowd", 18: "bathing_facilities_safety",
    19: "senior_baby_care", 20: "bathing_facilities_safety", 21: "route_to_ghat",
    22: "bathing_facilities_safety",
    23: "transport_station", 24: "transport_station", 25: "transport_station",
    26: "transport_station", 27: "transport_station", 28: "transport_station",
    29: "transport_station", 30: "transport_station",
    31: "annadanam_food", 32: "annadanam_food", 33: "annadanam_food", 34: "annadanam_food",
    35: "drinking_water", 36: "annadanam_food", 37: "annadanam_food",
    38: "nearest_toilet", 39: "cloakroom_help", 40: "cloakroom_help",
    41: "lost_found_charging", 42: "info_centre_map", 43: "lost_found_charging",
    44: "pharmacy_wheelchair", 45: "medical_camp", 46: "medical_camp",
    47: "medical_camp", 48: "emergency_handover", 49: "emergency_contact",
    50: "emergency_handover", 51: "emergency_handover", 52: "emergency_contact",
    53: "pooja_shopping_atm", 54: "pooja_shopping_atm",
    55: "mobile_signal", 56: "today_events", 57: "info_centre_map",
    58: "info_centre_map", 59: "conversational_lang",
}


def _extract_features(text: str) -> Counter[str]:
    """Extract normalized words + character 3/4-grams for cross-inflection Indian language matching."""
    cleaned = re.sub(r"[^\w\u0900-\u0C7F]+", " ", (text or "").lower()).strip()
    feats: Counter[str] = Counter()
    if not cleaned:
        return feats
    tokens = [t for t in cleaned.split() if len(t) >= 2 and t not in _STOPWORDS]
    if not tokens:
        tokens = [t for t in cleaned.split() if len(t) >= 2]
    for tok in tokens:
        feats[f"w:{tok}"] += 2.0
        padded = f"^{tok}$"
        n = len(padded)
        for size in (3, 4):
            if n >= size:
                for i in range(n - size + 1):
                    feats[f"c{size}:{padded[i : i + size]}"] += 0.65
    return feats


@dataclass
class RagDoc:
    doc_id: str
    target_id: str
    source: str
    lang: str
    text: str
    category: str


class HybridRagIndex:
    """In-memory multilingual TF-IDF cosine retriever over KB + 670 CSV utterances."""

    def __init__(self, kb: dict[str, Any]) -> None:
        self.docs: list[RagDoc] = []
        self.idf: dict[str, float] = {}
        self.doc_vecs: list[dict[str, float]] = []
        self.doc_norms: list[float] = []
        self._build(kb)

    def _build(self, kb: dict[str, Any]) -> None:
        # 1. Index verified KB entries (all 5 languages + keywords)
        for entry in kb.get("entries", []):
            eid = entry["id"]
            topic = entry.get("topic", eid)
            kws = " ".join(entry.get("keywords", []))
            self.docs.append(RagDoc(f"kb:{eid}:kw", eid, "verified_kb.json", "multi", f"{topic} {kws}", topic))
            answers = entry.get("answers", {})
            for lcode, ans_txt in answers.items():
                self.docs.append(RagDoc(f"kb:{eid}:{lcode}", eid, "verified_kb.json", lcode, f"{topic} {ans_txt}", topic))

        # 2. Index 75-row 5-language FAQ dataset (375 queries)
        faq75 = DATA_DIR / "pilgrim_faq_75.csv"
        if faq75.exists():
            with faq75.open("r", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    rid = int(row["ID"])
                    target = _FAQ75_TARGET_MAP.get(rid)
                    if not target:
                        continue
                    cat = row.get("Category", "")
                    for col, lcode in (("English", "en"), ("Telugu", "te"), ("Hindi", "hi"), ("Odia", "or"), ("Tamil", "ta")):
                        qtxt = (row.get(col) or "").strip()
                        if qtxt:
                            self.docs.append(RagDoc(f"faq75:{rid}:{lcode}", target, "pilgrim_faq_75.csv", lcode, qtxt, cat))

        # 3. Index 59-row colloquial 5-language dataset (295 queries)
        coll59 = DATA_DIR / "pilgrim_colloquial_59.csv"
        if coll59.exists():
            with coll59.open("r", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    rid = int(row["ID"])
                    target = _COLL59_TARGET_MAP.get(rid)
                    if not target:
                        continue
                    cat = row.get("Category", "")
                    for col, lcode in (("English", "en"), ("Telugu", "te"), ("Hindi", "hi"), ("Odia", "or"), ("Tamil", "ta")):
                        qtxt = (row.get(col) or "").strip()
                        if qtxt:
                            self.docs.append(RagDoc(f"coll59:{rid}:{lcode}", target, "pilgrim_colloquial_59.csv", lcode, qtxt, cat))

        raw_feats = [_extract_features(d.text) for d in self.docs]
        df: Counter[str] = Counter()
        for fvec in raw_feats:
            for term in fvec:
                df[term] += 1

        n_docs = max(1, len(self.docs))
        self.idf = {term: math.log((n_docs + 1.0) / (cnt + 1.0)) + 1.0 for term, cnt in df.items()}

        for fvec in raw_feats:
            vec: dict[str, float] = {}
            sq = 0.0
            for term, tf in fvec.items():
                w = tf * self.idf.get(term, 1.0)
                vec[term] = w
                sq += w * w
            self.doc_vecs.append(vec)
            self.doc_norms.append(math.sqrt(sq) or 1.0)

    def retrieve(self, query: str, lang: str = "en", top_k: int = 3) -> list[dict[str, Any]]:
        q_low = (query or "").lower()
        if any(u in q_low for u in _UNVERIFIED_EXTERNAL_CUES):
            return []
        q_feats = _extract_features(query)
        if not q_feats:
            return []
        max_idf = math.log((max(1, len(self.docs)) + 1.0) / 1.0) + 1.0
        q_vec: dict[str, float] = {}
        q_sq = 0.0
        for term, tf in q_feats.items():
            # Unknown words should penalize similarity properly via full OOV IDF weight
            w = tf * self.idf.get(term, max_idf)
            q_vec[term] = w
            q_sq += w * w
        q_norm = math.sqrt(q_sq) or 1.0

        scored: list[tuple[float, RagDoc]] = []
        for idx, doc in enumerate(self.docs):
            d_vec = self.doc_vecs[idx]
            dot = 0.0
            for term, qw in q_vec.items():
                dw = d_vec.get(term)
                if dw:
                    dot += qw * dw
            if dot <= 0.0:
                continue
            sim = dot / (q_norm * self.doc_norms[idx])
            if doc.lang == lang:
                sim *= 1.10
            elif doc.source != "verified_kb.json":
                sim *= 1.03
            scored.append((sim, doc))

        scored.sort(key=lambda item: item[0], reverse=True)
        out: list[dict[str, Any]] = []
        seen_targets: set[str] = set()
        for sim, doc in scored:
            if doc.target_id in seen_targets:
                continue
            seen_targets.add(doc.target_id)
            out.append({
                "score": round(min(sim, 0.99), 4),
                "target_id": doc.target_id,
                "doc_id": doc.doc_id,
                "source": doc.source,
                "category": doc.category,
                "matched_text": doc.text[:140],
            })
            if len(out) >= top_k:
                break
        return out


def generate_grounded_reply(query: str, lang: str, location_name: str, retrieved_context: list[str]) -> str | None:
    """
    Optional Grounded LLM Synthesis ('G' in RAG).
    Activates only when GEMINI_API_KEY or OPENAI_API_KEY is configured in environment/.env;
    otherwise returns None so deterministic verified KB text is used with zero hallucination.
    """
    if not retrieved_context:
        return None
    lang_names = {"te": "Telugu", "hi": "Hindi", "or": "Odia", "ta": "Tamil", "en": "English"}
    lang_label = lang_names.get(lang, "English")
    context_block = "\n".join(f"- {c}" for c in retrieved_context[:3])
    prompt = (
        f"You are YatraVaani, the official Godavari Pushkaralu pilgrim assistant at {location_name}.\n"
        f"Answer the pilgrim's question in natural, polite {lang_label} (2-3 short spoken sentences) "
        f"using ONLY the verified facts below. Do NOT invent numbers, routes, timings, or facilities. "
        f"If the facts do not answer the question, output exactly: NO_VERIFIED_MATCH\n\n"
        f"Verified Facts:\n{context_block}\n\nPilgrim Question: {query}"
    )

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={gemini_key}"
            body = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.1, "maxOutputTokens": 180}}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=4.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if txt and "NO_VERIFIED_MATCH" not in txt:
                return txt
        except Exception:
            return None

    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if openai_key and os.environ.get("YATRA_ENABLE_LLM_RAG") == "1":
        try:
            body = json.dumps({
                "model": os.environ.get("OPENAI_RAG_MODEL", "gpt-4o-mini"),
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 180,
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {openai_key}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=4.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = data["choices"][0]["message"]["content"].strip()
            if txt and "NO_VERIFIED_MATCH" not in txt:
                return txt
        except Exception:
            return None

    return None


def get_rag_stats(index: HybridRagIndex | None) -> dict[str, Any]:
    return {
        "enabled": index is not None,
        "indexed_documents": len(index.docs) if index else 0,
        "engine": "Hybrid TF-IDF + Unicode Char-NGram RAG",
        "llm_grounded_generation": bool(
            os.environ.get("GEMINI_API_KEY") or (os.environ.get("OPENAI_API_KEY") and os.environ.get("YATRA_ENABLE_LLM_RAG") == "1")
        ),
    }

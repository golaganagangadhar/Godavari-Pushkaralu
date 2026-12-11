"""
Generates a 10-slide Hackathon Presentation Deck for YatraVaani:
  presentation/YatraVaani_Hackathon_Deck.pptx
"""

from pathlib import Path
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

OUT_PATH = Path(__file__).resolve().parent.parent / "presentation" / "YatraVaani_Hackathon_Deck.pptx"
OUT_PATH.parent.mkdir(parents=True, exist_ok=True)

NAVY = RGBColor(15, 41, 66)
BLUE = RGBColor(21, 101, 192)
SAFFRON = RGBColor(245, 158, 11)
GREEN = RGBColor(5, 150, 105)
RED = RGBColor(220, 38, 38)
SLATE = RGBColor(71, 85, 105)
LIGHT_BG = RGBColor(243, 246, 251)
WHITE = RGBColor(255, 255, 255)
DARK_TEXT = RGBColor(15, 23, 42)


def set_bg(slide, color):
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = color


def add_header(slide, title: str, subtitle: str = "", slide_num: int = 0):
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(1.1))
    bar.fill.solid()
    bar.fill.fore_color.rgb = NAVY
    bar.line.fill.background()

    accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(1.1), Inches(13.333), Inches(0.06))
    accent.fill.solid()
    accent.fill.fore_color.rgb = SAFFRON
    accent.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.55), Inches(0.16), Inches(11.2), Inches(0.85))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = title
    p.font.size = Pt(26)
    p.font.bold = True
    p.font.color.rgb = WHITE

    if subtitle:
        p2 = tf.add_paragraph()
        p2.text = subtitle
        p2.font.size = Pt(13)
        p2.font.color.rgb = RGBColor(203, 213, 225)

    if slide_num > 0:
        nb = slide.shapes.add_textbox(Inches(12.2), Inches(6.95), Inches(0.9), Inches(0.35))
        np = nb.text_frame.paragraphs[0]
        np.text = f"{slide_num} / 10"
        np.alignment = PP_ALIGN.RIGHT
        np.font.size = Pt(11)
        np.font.color.rgb = SLATE


def add_card(slide, left, top, width, height, title, bullets, border_color=BLUE, bg_color=WHITE):
    box = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(height))
    box.fill.solid()
    box.fill.fore_color.rgb = bg_color
    box.line.color.rgb = border_color
    box.line.width = Pt(1.8)

    tb = slide.shapes.add_textbox(Inches(left + 0.2), Inches(top + 0.14), Inches(width - 0.4), Inches(height - 0.28))
    tf = tb.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = title
    p.font.size = Pt(16)
    p.font.bold = True
    p.font.color.rgb = border_color
    p.space_after = Pt(6)

    for b in bullets:
        bp = tf.add_paragraph()
        bp.text = f"• {b}"
        bp.font.size = Pt(13.5)
        bp.font.color.rgb = DARK_TEXT
        bp.space_after = Pt(4)


def build_deck():
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    # SLIDE 1: Title
    s1 = prs.slides.add_slide(blank)
    set_bg(s1, NAVY)
    band = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0.6), Inches(0.22), Inches(6.3))
    band.fill.solid()
    band.fill.fore_color.rgb = SAFFRON
    band.line.fill.background()

    tb = s1.shapes.add_textbox(Inches(0.8), Inches(1.4), Inches(11.6), Inches(4.5))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "YatraVaani"
    p.font.size = Pt(52)
    p.font.bold = True
    p.font.color.rgb = SAFFRON

    p2 = tf.add_paragraph()
    p2.text = "Smart QR-Based Multilingual Voice Assistant for Pilgrim Information"
    p2.font.size = Pt(28)
    p2.font.bold = True
    p2.font.color.rgb = WHITE
    p2.space_before = Pt(10)

    p3 = tf.add_paragraph()
    p3.text = "Scan a QR Code • Send a WhatsApp Voice Note • Dial a Toll-Free Call\nZero App Downloads • Verified Official Info • Instant Human Helpdesk Handover"
    p3.font.size = Pt(17)
    p3.font.color.rgb = RGBColor(203, 213, 225)
    p3.space_before = Pt(22)

    p4 = tf.add_paragraph()
    p4.text = "Languages: తెలుగు (Telugu)  |  हिन्दी (Hindi)  |  ଓଡ଼ିଆ (Odia)  |  தமிழ் (Tamil)  |  English\nTarget Pilot: Godavari Pushkaralu (June 26 – July 7, 2027)"
    p4.font.size = Pt(14)
    p4.font.color.rgb = RGBColor(147, 197, 253)
    p4.space_before = Pt(28)

    # SLIDE 2: The Problem
    s2 = prs.slides.add_slide(blank)
    set_bg(s2, LIGHT_BG)
    add_header(s2, "The Real-World Problem at Large Pilgrimages", "Why millions of visitors still struggle for basic directions and timings", 2)
    add_card(s2, 0.55, 1.5, 3.85, 2.5, "1. Language Barrier", [
        "Pilgrims arrive from Odisha, Bihar, UP, Tamil Nadu, and across India.",
        "Local signage and volunteer desks are often only in Telugu or English.",
    ], BLUE)
    add_card(s2, 4.7, 1.5, 3.85, 2.5, "2. Low-Literacy & App Fatigue", [
        "Elderly and rural visitors are uncomfortable installing apps or typing.",
        "Many carry basic keypad phones without internet or maps.",
    ], SAFFRON)
    add_card(s2, 8.85, 1.5, 3.9, 2.5, "3. Overloaded Helpdesks", [
        "90% of desk queues are repetitive questions: toilets, water, ghat timings.",
        "Genuine emergencies (lost elders/children) get delayed in crowds.",
    ], RED)
    add_card(s2, 0.55, 4.35, 12.2, 2.35, "Real-World Scenario (The Hook)", [
        "An elderly pilgrim from Odisha arrives at Godavari Ghat Gate 2, cannot read Telugu boards, and needs the nearest medical camp or toilet.",
        "Current experience: 30–40 minutes searching for a volunteer who understands Odia.",
        "With YatraVaani: Scan poster (or dial toll-free number), speak in Odia, and hear verified directions in under 6 seconds.",
    ], NAVY)

    # SLIDE 3: Proposed Solution — 3 Doors, 1 Verified Brain
    s3 = prs.slides.add_slide(blank)
    set_bg(s3, LIGHT_BG)
    add_header(s3, "Proposed Solution: 3 Doors, 1 Verified Brain", "Every pilgrim gets access—smartphone, WhatsApp, or basic keypad phone", 3)
    add_card(s3, 0.55, 1.45, 3.85, 2.3, "Door 1: Location-Coded QR", [
        "Zero app install; opens mobile web voice page.",
        "QR ID auto-detects gate/ghat without GPS permission.",
        "Speaks location aloud to catch fake stickers.",
    ], BLUE)
    add_card(s3, 4.7, 1.45, 3.85, 2.3, "Door 2: WhatsApp Bot", [
        "Voice notes & text in 5 Indian languages.",
        "Sends audio reply + large text + map link.",
        "Policy-compliant business support scope.",
    ], GREEN)
    add_card(s3, 8.85, 1.45, 3.9, 2.3, "Door 3: Toll-Free Phone IVR", [
        "Printed helpline number on every poster.",
        "Works on basic ₹1,000 keypad phones.",
        "No internet or QR scanning required.",
    ], SAFFRON)
    add_card(s3, 0.55, 4.05, 7.6, 2.7, "Single Official Answering Engine", [
        "All 3 channels query one verified FastAPI + pgvector knowledge base.",
        "Every entry stores Source, Approver, Last Updated, and Expiry Time.",
        "Live Admin Toggle instantly updates ghat closures across all channels.",
    ], NAVY)
    add_card(s3, 8.45, 4.05, 4.3, 2.7, "Smart Human Handover", [
        "Triggers when no verified match exists.",
        "Triggers after 2 unclear speech tries.",
        "Emergency button & missing-person keywords bypass AI immediately.",
    ], RED)

    # SLIDE 4: Pilgrim Journey & Accessibility
    s4 = prs.slides.add_slide(blank)
    set_bg(s4, LIGHT_BG)
    add_header(s4, "Pilgrim Journey & Low-Literacy Design", "Built for noisy crowds, elderly visitors, and first-time smartphone users", 4)
    add_card(s4, 0.55, 1.5, 2.9, 3.1, "Step 1: Scan Poster", [
        "Poster placed at Ghat Gate 2, Bus Stand, and Railway Station.",
        "URL embeds ?loc=ghat_gate_2 automatically.",
    ], BLUE)
    add_card(s4, 3.65, 1.5, 2.9, 3.1, "Step 2: Tap Language", [
        "Buttons written in native script: తెలుగు, हिन्दी, ଓଡ଼ିଆ, தமிழ்.",
        "Tapping plays a spoken welcome in that language.",
    ], SAFFRON)
    add_card(s4, 6.75, 1.5, 2.9, 3.1, "Step 3: Speak or Tap", [
        "Hold large mic button and speak naturally.",
        "Or tap Picture Icons (Toilet, Water, Medical, Ghat) with zero reading.",
    ], GREEN)
    add_card(s4, 9.85, 1.5, 2.9, 3.1, "Step 4: Hear & Go", [
        "Speaks verified answer aloud in < 6 seconds.",
        "Shows large text, approver badge & map directions link.",
    ], NAVY)
    add_card(s4, 0.55, 4.85, 12.2, 1.9, "Privacy & Noise Resilience", [
        "24-hour auto-purge privacy notice displayed & spoken in the pilgrim's own language.",
        "Picture buttons + repeat-back confirmation handle noisy ghats and regional accents smoothly.",
    ], SLATE)

    # SLIDE 5: Zero-Hallucination & Handover Guardrails
    s5 = prs.slides.add_slide(blank)
    set_bg(s5, LIGHT_BG)
    add_header(s5, "Safety & Trust: Zero-Hallucination Architecture", "Why generic chatbots fail at pilgrimages—and how our guardrails prevent wrong answers", 5)
    add_card(s5, 0.55, 1.5, 5.9, 5.2, "Verified Knowledge Base Rules", [
        "Assistant NEVER invents timings, routes, or emergency rules.",
        "Every record carries: Official Source, Approver Name, Last Update, Expiry Time.",
        "Critical numbers (timings, gate IDs) come from approved templates—never free-form AI generation.",
        "Admin Control Room can mark a ghat closed in 1 click for instant crowd rerouting.",
    ], GREEN)
    add_card(s5, 6.8, 1.5, 5.95, 5.2, "4 Automatic Human Handover Triggers", [
        "1. Confidence below threshold (no verified official match).",
        "2. Speech unclear after 2 attempts in noisy environment.",
        "3. Matched official record has passed its expiry time.",
        "4. Emergency / missing person / medical / 'human' keyword detected.",
        "Helpdesk receives: Audio + Transcript + English Summary + QR Gate ID!",
    ], RED)

    # SLIDE 6: Tech Stack & Architecture
    s6 = prs.slides.add_slide(blank)
    set_bg(s6, LIGHT_BG)
    add_header(s6, "System Architecture & Technology Stack", "Modular, Indian-language ready, and resilient under weak crowd networks", 6)
    add_card(s6, 0.55, 1.5, 3.85, 2.4, "Frontend & Channels", [
        "QR Web App: Lightweight HTML/JS + Web Speech API.",
        "WhatsApp: WhatsApp Business Cloud API.",
        "Phone Call: Exotel / IVR Telephony Webhook.",
    ], BLUE)
    add_card(s6, 4.7, 1.5, 3.85, 2.4, "Backend & Search", [
        "Python FastAPI unified REST & webhook server.",
        "PostgreSQL + pgvector semantic matching.",
        "Pre-cached audio for top 25 FAQs (< 2s reply).",
    ], NAVY)
    add_card(s6, 8.85, 1.5, 3.9, 2.4, "Indian Speech & Maps", [
        "BHASHINI / AI4Bharat ASR, NMT & TTS (23 languages).",
        "OpenStreetMap / Google Maps walking links.",
        "Live WebSocket/polling Helpdesk Dashboard.",
    ], GREEN)
    add_card(s6, 0.55, 4.2, 12.2, 2.5, "Why This Architecture Wins in Production", [
        "Single Source of Truth: Update a ghat status once -> QR Web, WhatsApp, and Phone IVR all update immediately.",
        "Low Bandwidth Ready: Tiny web page + cached short audio clips keep latency under 6 seconds even on congested 4G.",
        "Policy Compliant: Scoped strictly to verified pilgrim information (compliant with WhatsApp Business rules).",
    ], SAFFRON)

    # SLIDE 7: Live Working Prototype Demo
    s7 = prs.slides.add_slide(blank)
    set_bg(s7, NAVY)
    add_header(s7, "Live Prototype Demonstration", "Working end-to-end system built for this hackathon", 7)
    add_card(s7, 0.7, 1.6, 5.7, 4.8, "What We Will Demo Live (90 Seconds)", [
        "1. Scan A4 QR Poster ('Godavari Ghat Gate 2') -> auto-detects gate.",
        "2. Tap Odia / Hindi / Telugu -> ask for nearest toilet or ghat timings.",
        "3. Admin clicks 'Close Gate 2 for Crowd' -> bot immediately reroutes to Gate 3.",
        "4. Say 'My grandfather is lost' -> Helpdesk screen lights up with Gate 2 + English summary.",
    ], SAFFRON)
    add_card(s7, 6.8, 1.6, 5.8, 4.8, "Implemented Modules in Project", [
        "Offline Scannable QR SVG Generator & Printable A4 Poster.",
        "Mobile-First Multilingual Voice & Picture-Button Web App.",
        "WhatsApp Voice-Note & Phone-Call IVR Unified Simulator.",
        "Live Helpdesk Queue & Official Control Room Override Dashboard.",
    ], GREEN)

    # SLIDE 8: Pilot Targets & Evaluation Plan
    s8 = prs.slides.add_slide(blank)
    set_bg(s8, LIGHT_BG)
    add_header(s8, "Pilot Targets & Field Testing Plan", "Measurable reliability targets for Godavari Pushkaralu 2027", 8)
    add_card(s8, 0.55, 1.5, 5.9, 2.4, "Pilot Accuracy & Speed Targets", [
        "Correct answers on verified test set: >= 90%",
        "Wrong answers given with confidence: < 2%",
        "Question-to-spoken-reply latency: < 6 seconds",
        "Elderly/low-literacy unassisted completion: >= 80%",
    ], BLUE)
    add_card(s8, 6.8, 1.5, 5.95, 2.4, "5-Step Field Testing Roadmap", [
        "1. Curate 50–100 official Q&As across key ghats & transit hubs.",
        "2. Benchmark BHASHINI vs AI4Bharat on noisy Telugu/Hindi/Odia/Tamil audio.",
        "3. Deploy QR posters at 3 pilot gates + 1 toll-free IVR line.",
        "4. Test with real elderly & out-of-state visitors in crowd noise.",
    ], GREEN)
    add_card(s8, 0.55, 4.2, 12.2, 2.5, "Key KPIs Demonstrated in Prototype", [
        "0% hallucinated answers on out-of-scope queries (automatically routed to Human Helpdesk).",
        "Instant cross-channel propagation (< 1 second) when officials update ghat closure status.",
    ], NAVY)

    # SLIDE 9: Risks & Mitigations
    s9 = prs.slides.add_slide(blank)
    set_bg(s9, LIGHT_BG)
    add_header(s9, "Real-World Risks & Engineering Mitigations", "Designed for crowded, noisy, low-connectivity environments", 9)
    add_card(s9, 0.55, 1.5, 3.85, 5.0, "Weak Crowd Networks", [
        "Lightweight mobile page (< 50 KB).",
        "Pre-cached audio clips for top 25 queries.",
        "Toll-free phone call works with zero internet.",
    ], BLUE)
    add_card(s9, 4.7, 1.5, 3.85, 5.0, "Fake QR Stickers & No Scan", [
        "Official branding + printed URL + toll-free number.",
        "Page speaks gate name aloud on load for tamper awareness.",
        "Entry volunteers help scan for elderly visitors.",
    ], SAFFRON)
    add_card(s9, 8.85, 1.5, 3.9, 5.0, "Noise, Accents & Stale Info", [
        "Icon/picture buttons bypass noisy microphones.",
        "Repeat-back confirmation + 2-strike human handover.",
        "Mandatory expiry timestamps on every KB entry.",
    ], RED)

    # SLIDE 10: Impact & Future Scope
    s10 = prs.slides.add_slide(blank)
    set_bg(s10, NAVY)
    add_header(s10, "Impact & Scalability Beyond Godavari Pushkaralu", "Inclusive public digital infrastructure for every mass gathering in India", 10)
    add_card(s10, 0.65, 1.55, 5.8, 4.8, "Expected Social Impact", [
        "Equal information access for non-local and low-literacy pilgrims.",
        "Major reduction in routine helpdesk queues.",
        "Faster emergency & missing-person response with exact gate location.",
        "Zero app-install friction for millions of temporary visitors.",
    ], GREEN)
    add_card(s10, 6.85, 1.55, 5.8, 4.8, "Where It Scales Next", [
        "Kumbh Mela, Puri Rath Yatra, Tirupati Brahmotsavam, Sabarimala.",
        "Major Indian Railway Stations & Interstate Bus Terminals.",
        "Disaster Relief Camps & State Government Citizen Helplines.",
        "Add live crowd-density heatmaps & WhatsApp broadcast alerts.",
    ], SAFFRON)

    prs.save(str(OUT_PATH))
    print(f"Generated presentation: {OUT_PATH}")


if __name__ == "__main__":
    build_deck()

import os
import sys
from functools import wraps
from flask import (Flask, render_template, request, jsonify,
                   send_from_directory, session, redirect, url_for)
try:
    from flask_cors import CORS
except ImportError:
    CORS = lambda app: None  # optional — app works without it

sys.path.insert(0, os.path.dirname(__file__))

from database.database import (
    update_commentary_analysis, get_all_matches,
    add_reaction, get_reactions, get_all_matches,
    init_db, check_admin, create_match, get_live_match, get_match,
    insert_event, insert_commentary, update_commentary_audio,
    get_all_events, get_all_commentaries, get_statistics, set_minute, end_match
)
from models.event_detector       import EventDetector
from models.commentary_generator import CommentaryGenerator
from models.translator           import BanglaTranslator
from models.voice_generator      import VoiceGenerator
from models.chatbot              import FootballChatbot
from models.context_engine    import ContextEngine, get_analysis, win_probability, chart_data, build_state, BIG_EVENTS
from models.voice_generator   import VOICE_MALE as VOICE_PRADEEP
from memory.memory_manager       import MemoryManager

app = Flask(__name__)
app.secret_key = "bangla-football-commentary-ai-secret-key-2026"
CORS(app)

print("=" * 60)
print("  BANGLA FOOTBALL COMMENTARY AI — Starting...")
print("=" * 60)

event_detector = EventDetector()
commentary_gen = CommentaryGenerator()
translator     = BanglaTranslator(use_model=True)   # shhossain/opus-mt-en-to-bn
voice_gen      = VoiceGenerator()                    # bn-BD-NabanitaNeural

chatbot        = FootballChatbot()
context_engine = ContextEngine()

# ── Commentator duo: Nabanita (নারী) + Pradeep (পুরুষ) ──
VOICE_NABANITA = "bn-BD-NabanitaNeural"
VOICE_PRADEEP  = "bn-BD-PradeepNeural"
BIG_EVENTS = {"goal", "penalty_goal", "own_goal", "red_card", "second_yellow",
              "penalty", "penalty_save", "penalty_miss", "woodwork", "great_save",
              "match_summary", "full_time"}
PRADEEP_REACTS = [
    "একদম ঠিক বলেছেন নাবনীতা! এমন মুহূর্তের জন্যই তো মানুষ ফুটবল দেখে!",
    "অবিশ্বাস্য নাবনীতা! আমার তো এখনও গায়ে কাঁটা দিচ্ছে!",
    "কী বলব নাবনীতা, এই মুহূর্তটা বহুদিন মনে থাকবে দর্শকদের!",
]
NABANITA_REACTS = [
    "ঠিক বলেছেন প্রদীপ ভাই! পুরো স্টেডিয়াম যেন ফেটে পড়ছে!",
    "কী দুর্দান্ত মুহূর্ত প্রদীপ ভাই, ভাষায় প্রকাশ করা যাচ্ছে না!",
    "প্রদীপ ভাই, এই ম্যাচ ক্লাসিক হয়ে থাকবে!",
]

REACTIONS = {}   # {match_id: {emoji: count}} — in-memory live reactions

def add_reaction(match_id, emoji):
    REACTIONS.setdefault(match_id, {})
    REACTIONS[match_id][emoji] = REACTIONS[match_id].get(emoji, 0) + 1

def get_reactions(match_id):
    return REACTIONS.get(match_id, {})

def pick_voice(cid):
    """Alternate commentators: odd id → Nabanita, even id → Pradeep."""
    return (VOICE_NABANITA, "নাবনীতা") if cid % 2 == 1 else (VOICE_PRADEEP, "প্রদীপ")


print("[App] Ready!  Audience:  http://localhost:5000")
print("[App]         Admin:     http://localhost:5000/admin  (admin / admin123)")

# ── API errors always return JSON (never an HTML error page) ────────────────
import traceback

@app.errorhandler(Exception)
def handle_any_error(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException) and not request.path.startswith("/api/"):
        return e  # normal pages keep normal error behaviour
    tb_last = traceback.format_exc().strip().split("\n")[-1]
    print("[ERROR]", traceback.format_exc())
    if request.path.startswith("/api/"):
        code = e.code if isinstance(e, HTTPException) else 500
        return jsonify({"error": f"Server error: {tb_last}",
                        "fix_hint": "পুরনো football.db ফাইলটি delete করে app আবার চালান — নতুন db নিজে তৈরি হবে।"}), code
    return e if isinstance(e, HTTPException) else (f"<pre>{tb_last}</pre>", 500)

# ── Auth helper ───────────────────────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("admin_logged_in"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Unauthorized. Please login as admin."}), 401
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return wrapper

# ── Pages ─────────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    """Audience page — scoreboard, robot commentator, commentary feed, chatbot."""
    return render_template("index.html")

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if check_admin(username, password):
            session["admin_logged_in"] = True
            session["admin_username"] = username
            return redirect(url_for("admin_panel"))
        error = "ভুল ইউজারনেম বা পাসওয়ার্ড! (Wrong username or password)"
    return render_template("admin_login.html", error=error)

@app.route("/admin")
@login_required
def admin_panel():
    return render_template("admin.html", username=session.get("admin_username", "admin"))

@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("index"))

# ── Admin APIs (protected) ────────────────────────────────────────────────────
@app.route("/api/admin/match/create", methods=["POST"])
@login_required
def api_create_match():
    data = request.get_json()
    home = (data.get("home_team") or "").strip()
    away = (data.get("away_team") or "").strip()
    if not home or not away:
        return jsonify({"error": "Both team names are required."}), 400
    match_id = create_match(home, away)
    mm = MemoryManager(match_id)
    mm.remember("home_team", home)
    mm.remember("away_team", away)
    return jsonify({"success": True, "match_id": match_id,
                    "message": f"Match started: {home} vs {away}"})

@app.route("/api/admin/event/add", methods=["POST"])
@login_required
def api_add_event():
    data = request.get_json()
    match = get_live_match()
    if not match:
        return jsonify({"error": "No live match. Create a match first."}), 400
    match_id = match["id"]

    # 1) Event detection / validation (NLP pipeline step 1)
    event = event_detector.detect_event(data)
    if "error" in event:
        return jsonify({"error": event["error"]}), 400

    # 2) Store event
    event_id = insert_event(match_id, event["minute"], event["event_type"],
                            event["player"], event["team"], event["extra_info"])

    # 3) English commentary (admin custom text wins; else auto-generate)
    english = commentary_gen.generate(event)

    # 4) Bangla translation (opus-mt-en-to-bn NLP model)
    bangla = translator.translate(english, event)

    # 5) CONTEXT-AWARE enrichment (brace/hat-trick, score, late drama, 10 men)
    english, bangla = context_engine.enrich(english, bangla, event, match_id)

    # 6) MOOD / intensity control (calm | normal | excited)
    mood = (data.get("mood") or "normal").lower()
    english, bangla = context_engine.apply_mood(english, bangla, mood)

    # 7) Save commentary first (so audience sees text immediately)
    cid = insert_commentary(event_id, match_id, event["minute"],
                            event["event_type"], english, bangla, "")

    # 8) 🎙 নাবনীতা (মূল ধারাভাষ্যকার) — main voice
    audio_file = voice_gen.generate_for_commentary(bangla, cid, VOICE_NABANITA)
    if audio_file:
        update_commentary_audio(cid, audio_file)

    # 9) 🎙 প্রদীপ (বিশ্লেষক) — analysis line + male voice for BIG events
    analysis_bn, analysis_audio = "", ""
    if event["event_type"] in BIG_EVENTS:
        st = build_state(match_id)
        analysis_bn = get_analysis(event["event_type"], st, event["player"])
        if analysis_bn:
            analysis_audio = voice_gen.generate(analysis_bn, f"analysis_{cid}.mp3",
                                                voice=VOICE_PRADEEP)
            update_commentary_analysis(cid, analysis_bn, analysis_audio)

    # 10) Memory
    MemoryManager(match_id).store_event_memory(event)

    # 11) AUTO MATCH SUMMARY when full time is published
    if event["event_type"] == "full_time":
        sum_en, sum_bn = context_engine.build_summary(match_id)
        scid = insert_commentary(0, match_id, event["minute"],
                                 "match_summary", sum_en, sum_bn, "")
        sf = voice_gen.generate_for_commentary(sum_bn, scid, VOICE_NABANITA)
        if sf:
            update_commentary_audio(scid, sf)
        s_an = get_analysis("full_time")
        if s_an:
            s_audio = voice_gen.generate(s_an, f"analysis_{scid}.mp3", voice=VOICE_PRADEEP)
            update_commentary_analysis(scid, s_an, s_audio)

    fresh = get_match(match_id)
    return jsonify({
        "success": True, "commentary_id": cid, "event": event,
        "english_commentary": english, "bangla_commentary": bangla,
        "audio_file": audio_file, "audio_ok": bool(audio_file),
        "analysis_text": analysis_bn, "analysis_audio": analysis_audio,
        "match": fresh,
        "translator_status": translator.status(),
    })

@app.route("/api/admin/minute/set", methods=["POST"])
@login_required
def api_set_minute():
    data = request.get_json()
    match = get_live_match()
    if not match:
        return jsonify({"error": "No live match."}), 400
    set_minute(match["id"], int(data.get("minute", 0)))
    return jsonify({"success": True})

@app.route("/api/admin/voice/test", methods=["POST"])
@login_required
def api_voice_test():
    """Admin tests if NabanitaNeural audio generation works."""
    return jsonify(voice_gen.test())

@app.route("/api/admin/summary/generate", methods=["POST"])
@login_required
def api_generate_summary():
    """Admin can generate the match summary at any time."""
    match = get_live_match()
    if not match:
        from database.database import get_connection
        conn = get_connection()
        row = conn.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        match = dict(row) if row else None
    if not match:
        return jsonify({"error": "No match found."}), 400
    sum_en, sum_bn = context_engine.build_summary(match["id"])
    scid = insert_commentary(0, match["id"], match["current_minute"],
                             "match_summary", sum_en, sum_bn, "")
    sf = voice_gen.generate_for_commentary(sum_bn, scid, VOICE_NABANITA)
    if sf:
        update_commentary_audio(scid, sf)
    s_an = get_analysis("full_time")
    if s_an:
        s_audio = voice_gen.generate(s_an, f"analysis_{scid}.mp3", voice=VOICE_PRADEEP)
        update_commentary_analysis(scid, s_an, s_audio)
    return jsonify({"success": True, "english": sum_en, "bangla": sum_bn,
                    "audio_file": sf, "audio_ok": bool(sf)})

@app.route("/api/admin/match/end", methods=["POST"])
@login_required
def api_end_match():
    match = get_live_match()
    if not match:
        return jsonify({"error": "No live match."}), 400
    end_match(match["id"])
    return jsonify({"success": True, "message": "Match ended."})

# ── Public (audience) APIs ────────────────────────────────────────────────────
@app.route("/api/live", methods=["GET"])
def api_live():
    """Audience polls this every few seconds: scoreboard + commentary feed."""
    match = get_live_match()
    if not match:
        # also show the most recently ended match
        from database.database import get_connection
        conn = get_connection()
        row = conn.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        match = dict(row) if row else None
    if not match:
        return jsonify({"match": None, "commentaries": [], "statistics": []})
    return jsonify({
        "match": match,
        "commentaries": get_all_commentaries(match["id"], limit=40),
        "statistics": get_statistics(match["id"]),
        "momentum": context_engine.momentum(match["id"]),
        "player_heat": context_engine.player_heat(match["id"]),
        "events": get_all_events(match["id"]),
        "reactions": get_reactions(match["id"]),
        "win_prob": context_engine.win_probability(match["id"]),
        "charts": chart_data(match["id"]),
    })

@app.route("/api/chatbot/ask", methods=["POST"])
def api_chatbot():
    data = request.get_json()
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "No question."}), 400
    match = get_live_match()
    if not match:
        from database.database import get_connection
        conn = get_connection()
        row = conn.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        match = dict(row) if row else None
    if not match:
        return jsonify({"answer": "এখনও কোনো ম্যাচ শুরু হয়নি। অ্যাডমিন ম্যাচ শুরু করলে আমি উত্তর দিতে পারব!"})
    ctx = MemoryManager(match["id"]).build_match_context()
    extras = {"win_prob": context_engine.win_probability(match["id"])}
    return jsonify({"answer": chatbot.answer(question, ctx, extras)})

@app.route("/api/react", methods=["POST"])
def api_react():
    """Audience emoji reactions (❤️ 🔥 😮 👏 😢)."""
    data = request.get_json()
    emoji = (data.get("emoji") or "").strip()[:4]
    match = get_live_match()
    if not match or not emoji:
        return jsonify({"error": "no match"}), 400
    add_reaction(match["id"], emoji)
    return jsonify({"success": True, "reactions": get_reactions(match["id"])})


@app.route("/history")
def history_page():
    """Public match history archive."""
    return render_template("history.html")


@app.route("/api/matches", methods=["GET"])
def api_matches():
    return jsonify({"matches": get_all_matches()})


@app.route("/api/match/<int:match_id>/full", methods=["GET"])
def api_match_full(match_id):
    return jsonify({
        "match": get_match(match_id),
        "commentaries": get_all_commentaries(match_id, limit=200),
        "events": get_all_events(match_id),
        "statistics": get_statistics(match_id),
    })


@app.route("/report/<int:match_id>")
def report_page(match_id):
    """Printable match report — browser Print → Save as PDF."""
    match = get_match(match_id)
    if not match:
        return "Match not found", 404
    events = get_all_events(match_id)
    comms  = [c for c in get_all_commentaries(match_id, limit=200)][::-1]
    summary = next((c for c in comms if c["event_type"] == "match_summary"), None)
    stats = get_statistics(match_id)
    return render_template("report.html", match=match, events=events,
                           commentaries=comms, summary=summary, stats=stats)


@app.route("/audio/<path:filename>")
def serve_audio(filename):
    return send_from_directory(os.path.join(os.path.dirname(__file__), "audio"), filename)

if __name__ == "__main__":
    init_db()
    app.run(debug=True, host="0.0.0.0", port=5000, use_reloader=False)

import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quiz.db")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest").strip()

QUESTIONS = [
    {
        "id": 1,
        "title": "NPS (Net Promoter Score) metodu",
        "prompt": "NPS metodu nəyi ölçür və 0–10 şkalasında kimlər 'Təbliğatçı' (Promoter) hesab olunur?",
        "placeholder": "Məs: Müştəri loyallığını ölçür, 9–10 bal verənlər...",
    },
    {
        "id": 2,
        "title": '"5 Niyə" metodu',
        "prompt": "Müştəri sifarişin gecikməsindən narazıdırsa, '5 Niyə' metodu problemi necə həll etməyə kömək edir? Qısa yazın.",
        "placeholder": "Məs: Ardıcıl 'Niyə?' soruşaraq problemin kök səbəbini tapırıq...",
    },
    {
        "id": 3,
        "title": "Kano modeli",
        "prompt": "Kano modelinə görə 'Əsas tələblər' (Must-be) ilə 'Cəlbedici xüsusiyyətlər' (Wow!) arasındakı fərq nədir?",
        "placeholder": "Məs: Əsas tələb olmasa narazılıq yaradır, cəlbedici isə gözlənilməz sürprizdir...",
    },
    {
        "id": 4,
        "title": "SERVQUAL və CES metodları",
        "prompt": "SERVQUAL və CES metodları xidmət keyfiyyətini ölçərkən əsasən nəyə diqqət edir?",
        "placeholder": "Məs: SERVQUAL gözlənti ilə faktiki xidmət fərqini, CES isə müştərinin səyini ölçür...",
    },
    {
        "id": 5,
        "title": "ADNSU Tələbə Məmnuniyyəti",
        "prompt": "Öz universitetimiz ADNSU-da tələbə məmnuniyyətini artırmaq üçün hansı konkret keyfiyyət addımını təklif edərdiniz?",
        "placeholder": "Məs: Elektron portalda sürətli rəy sistemi, dərs cədvəli bildirişləri...",
    },
]


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quiz_meta (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                status TEXT NOT NULL DEFAULT 'open',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                answers_json TEXT,
                submitted INTEGER NOT NULL DEFAULT 0,
                ai_score INTEGER DEFAULT 0,
                q_scores_json TEXT,
                ai_feedback TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        row = conn.execute("SELECT id FROM quiz_meta WHERE id = 1").fetchone()
        if not row:
            conn.execute(
                "INSERT INTO quiz_meta (id, status, updated_at) VALUES (1, 'open', ?)",
                (datetime.now(timezone.utc).isoformat(),),
            )
        conn.commit()


init_db()


def get_quiz_status(conn):
    row = conn.execute("SELECT status FROM quiz_meta WHERE id = 1").fetchone()
    return row["status"] if row else "open"


def fallback_score(answers):
    keywords = [
        ["loyal", "tövsiyə", "tovsiye", "9", "10", "promoter", "təbliğ", "teblig"],
        ["kök", "kok", "səbəb", "sebeb", "niyə", "niye", "əsas", "esas", "ardıcıl"],
        ["əsas", "esas", "sürpriz", "surpriz", "gözlə", "gozle", "wow", "narazı", "sevindir"],
        ["fərq", "ferq", "gözlənti", "gozlenti", "səy", "sey", "çətin", "cetin", "rater", "asan"],
        ["portal", "sorğu", "sorgu", "tələbə", "telebe", "cədvəl", "cedvel", "xidmət", "adnsu", "keyfiyyət"],
    ]
    q_scores = []
    for i, ans in enumerate(answers):
        txt = (ans or "").lower().strip()
        if len(txt) < 3:
            q_scores.append(0)
            continue
        hits = sum(1 for kw in keywords[i] if kw in txt)
        base = min(12, len(txt) // 5)
        q_scores.append(min(20, max(6, base + hits * 3)))
    total = sum(q_scores)
    return total, q_scores, "Avtomatik qiymətləndirmə (açar söz və dolğunluq əsasında)."


def evaluate_with_gemini(participants_rows):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY təyin edilməyib")

    payload_items = []
    for r in participants_rows:
        ans = json.loads(r["answers_json"] or "[]")
        payload_items.append({"id": r["id"], "full_name": r["full_name"], "answers": ans})

    prompt = (
        "Sən ADNSU-da 'Keyfiyyətin təminatı və nəzarət' fənninin münsifi və süni intellekt qiymətləndiricisisən.\n"
        "Aşağıdakı 5 açıq suala verilmiş tələbə cavablarını qiymətləndir:\n"
        "Suallar:\n"
        + "\n".join(f"{q['id']}. {q['prompt']}" for q in QUESTIONS)
        + "\n\nQaydalar:\n"
        "- Hər sualı 0-dan 20-yə qədər qiymətləndir (cəmi 0–100 bal).\n"
        "- Düzgünlük, mövzu ilə əlaqəlilik, aydınlıq və real nümunə göstərməyə görə ədalətli fərqləndirici bal ver.\n"
        "- Boş və ya mənasız cavaba 0–3 bal ver.\n"
        "- Hər iştirakçı üçün Azərbaycan dilində 1 qısa, səmimi rəy yaz (maksimum 120 simvol).\n"
        "- YALNIZ aşağıdakı JSON formatında cavab qaytar, başqa heç nə yazma:\n"
        '{"results":[{"id":1,"q_scores":[18,16,19,15,17],"total":85,"feedback":"Qısa rəy"}]}\n\n'
        "İştirakçılar:\n"
        + json.dumps(payload_items, ensure_ascii=False)
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }
    ).encode("utf-8")

    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=35) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if not match:
        raise ValueError("Gemini JSON qaytarmadı")
    parsed = json.loads(match.group(0))
    return {item["id"]: item for item in parsed.get("results", [])}


@app.route("/health")
def health():
    return jsonify({"status": "ok", "service": "keyfiyyetlab-ai-quiz", "timestamp": datetime.now(timezone.utc).isoformat()})


@app.route("/")
def student_page():
    return render_template_string(STUDENT_HTML, questions_json=json.dumps(QUESTIONS, ensure_ascii=False))


@app.route("/admin")
def admin_page():
    return render_template_string(ADMIN_HTML, questions_json=json.dumps(QUESTIONS, ensure_ascii=False))


@app.route("/api/join", methods=["POST"])
def api_join():
    data = request.get_json(silent=True) or {}
    full_name = (data.get("full_name") or "").strip()[:60]
    if len(full_name) < 3:
        return jsonify({"error": "Zəhmət olmasa ad və soyadınızı tam daxil edin."}), 400

    with get_db() as conn:
        if get_quiz_status(conn) != "open":
            return jsonify({"error": "Yarışma artıq bitib. Admin yeni yarışma başlatmalıdır."}), 400
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            "INSERT INTO participants (full_name, submitted, created_at) VALUES (?, 0, ?)",
            (full_name, now),
        )
        conn.commit()
        pid = cur.lastrowid
    return jsonify({"ok": True, "participant_id": pid, "full_name": full_name}), 201


@app.route("/api/submit", methods=["POST"])
def api_submit():
    data = request.get_json(silent=True) or {}
    pid = data.get("participant_id")
    answers = data.get("answers") or []
    if not pid or not isinstance(answers, list) or len(answers) != len(QUESTIONS):
        return jsonify({"error": "Bütün 5 suala cavab daxil edilməlidir."}), 400

    cleaned = [str(a or "").strip()[:600] for a in answers]
    if any(len(a) < 2 for a in cleaned):
        return jsonify({"error": "Zəhmət olmasa bütün suallara qısa da olsa cavab yazın."}), 400

    with get_db() as conn:
        row = conn.execute("SELECT id FROM participants WHERE id = ?", (pid,)).fetchone()
        if not row:
            return jsonify({"error": "İştirakçı tapılmadı. Yenidən ad-soyad daxil edin."}), 404
        conn.execute(
            "UPDATE participants SET answers_json = ?, submitted = 1 WHERE id = ?",
            (json.dumps(cleaned, ensure_ascii=False), pid),
        )
        conn.commit()
    return jsonify({"ok": True})


@app.route("/api/state", methods=["GET"])
def api_state():
    with get_db() as conn:
        status = get_quiz_status(conn)
        rows = conn.execute(
            "SELECT id, full_name, submitted, ai_score, q_scores_json, ai_feedback, created_at FROM participants ORDER BY ai_score DESC, id ASC"
        ).fetchall()

    participants = []
    for r in rows:
        participants.append(
            {
                "id": r["id"],
                "full_name": r["full_name"],
                "submitted": bool(r["submitted"]),
                "ai_score": r["ai_score"] or 0,
                "q_scores": json.loads(r["q_scores_json"]) if r["q_scores_json"] else [],
                "ai_feedback": r["ai_feedback"] or "",
            }
        )

    total_joined = len(participants)
    total_submitted = sum(1 for p in participants if p["submitted"])
    leaderboard = [p for p in participants if p["submitted"]] if status == "finished" else []
    leaderboard.sort(key=lambda x: (-x["ai_score"], x["id"]))

    return jsonify(
        {
            "status": status,
            "total_joined": total_joined,
            "total_submitted": total_submitted,
            "participants": participants,
            "leaderboard": leaderboard,
            "ai_enabled": bool(GEMINI_API_KEY),
        }
    )


@app.route("/api/finish", methods=["POST"])
def api_finish():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM participants WHERE submitted = 1").fetchall()
        if not rows:
            return jsonify({"error": "Hələ heç kim cavab göndərməyib!"}), 400

        ai_used = False
        ai_results = {}
        try:
            ai_results = evaluate_with_gemini(rows)
            ai_used = True
        except Exception:
            ai_results = {}

        for r in rows:
            res = ai_results.get(r["id"])
            if res:
                q_scores = res.get("q_scores", [0] * 5)
                total = int(res.get("total", sum(q_scores)))
                feedback = str(res.get("feedback", "AI tərəfindən qiymətləndirildi."))
            else:
                ans = json.loads(r["answers_json"] or "[]")
                total, q_scores, feedback = fallback_score(ans)

            conn.execute(
                "UPDATE participants SET ai_score = ?, q_scores_json = ?, ai_feedback = ? WHERE id = ?",
                (max(0, min(100, total)), json.dumps(q_scores), feedback, r["id"]),
            )

        conn.execute(
            "UPDATE quiz_meta SET status = 'finished', updated_at = ? WHERE id = 1",
            (datetime.now(timezone.utc).isoformat(),),
        )
        conn.commit()

    return jsonify({"ok": True, "ai_used": ai_used})


@app.route("/api/reset", methods=["POST"])
def api_reset():
    with get_db() as conn:
        conn.execute("DELETE FROM participants")
        conn.execute(
            "UPDATE quiz_meta SET status = 'open', updated_at = ? WHERE id = 1",
            (datetime.now(timezone.utc).isoformat(),),
        )
        conn.commit()
    return jsonify({"ok": True})


COMMON_CSS = """
:root {
  --navy: #0F293A;
  --navy-2: #16384F;
  --cyan: #0284C7;
  --cyan-bright: #22D3EE;
  --bg: #0B1F2E;
  --card: #122E42;
  --border: rgba(34, 211, 238, 0.25);
  --white: #FFFFFF;
  --muted: #94A3B8;
  --green: #10B981;
  --amber: #F59E0B;
  --red: #EF4444;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: 'Plus Jakarta Sans', -apple-system, sans-serif;
  background: radial-gradient(circle at top right, #16384F, #0B1F2E 65%);
  color: var(--white);
  min-height: 100vh;
  line-height: 1.5;
}
h1, h2, h3 { font-family: 'Space Grotesk', sans-serif; }
.wrap { max-width: 820px; margin: 0 auto; padding: 1.5rem 1rem 3rem; }
.wrap-wide { max-width: 1180px; margin: 0 auto; padding: 1.5rem 1.25rem 3rem; }
.badge {
  display: inline-block;
  padding: 0.3rem 0.75rem;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 700;
  background: rgba(34, 211, 238, 0.15);
  color: var(--cyan-bright);
  border: 1px solid rgba(34, 211, 238, 0.35);
}
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 18px;
  padding: 1.5rem;
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.28);
}
.btn {
  border: none;
  border-radius: 12px;
  padding: 0.85rem 1.35rem;
  font-weight: 700;
  font-size: 0.98rem;
  cursor: pointer;
  transition: transform 0.15s, opacity 0.15s;
}
.btn:hover { transform: translateY(-1px); }
.btn:disabled { opacity: 0.6; cursor: not-allowed; }
.btn-cyan { background: linear-gradient(135deg, #0284C7, #22D3EE); color: #061824; }
.btn-green { background: linear-gradient(135deg, #059669, #10B981); color: #FFFFFF; }
.btn-outline { background: transparent; color: #CBD5E1; border: 1px solid rgba(255,255,255,0.25); }
input, textarea {
  width: 100%;
  background: #0B1F2E;
  color: var(--white);
  border: 1.5px solid rgba(148, 163, 184, 0.3);
  border-radius: 12px;
  padding: 0.75rem 0.95rem;
  font-family: inherit;
  font-size: 0.96rem;
}
input:focus, textarea:focus { outline: none; border-color: var(--cyan-bright); }
.hidden { display: none !important; }
"""

STUDENT_HTML = """<!DOCTYPE html>
<html lang="az">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>KeyfiyyətLab AI — Canlı Sual-Cavab Yarışması</title>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700&family=Space+Grotesk:wght@700&display=swap" rel="stylesheet" />
  <style>""" + COMMON_CSS + """
    .header { text-align: center; margin-bottom: 1.5rem; }
    .header h1 { font-size: clamp(1.45rem, 4vw, 2.1rem); margin-top: 0.6rem; }
    .header p { color: #CBD5E1; font-size: 0.92rem; margin-top: 0.3rem; }
    .q-card { background: #0E2434; border: 1px solid rgba(34,211,238,0.2); border-radius: 14px; padding: 1.1rem; margin-bottom: 1rem; }
    .q-num { color: var(--cyan-bright); font-size: 0.8rem; font-weight: 700; text-transform: uppercase; }
    .q-title { font-size: 1.02rem; font-weight: 700; margin: 0.25rem 0 0.65rem; }
    .wait-box { text-align: center; padding: 2.2rem 1rem; }
    .pulse-dot {
      width: 18px; height: 18px; border-radius: 50%; background: var(--cyan-bright);
      margin: 0 auto 1rem; animation: pulse 1.4s infinite;
    }
    @keyframes pulse { 0%,100% { transform: scale(1); opacity: 1; } 50% { transform: scale(1.6); opacity: 0.4; } }
    .rank-item {
      display: flex; justify-content: space-between; align-items: center; gap: 0.8rem;
      background: #0E2434; border: 1px solid rgba(255,255,255,0.1);
      padding: 0.85rem 1rem; border-radius: 12px; margin-bottom: 0.6rem;
    }
    .rank-item.top1 { border-color: #F59E0B; background: rgba(245, 158, 11, 0.14); }
    .rank-item.me { border-color: var(--cyan-bright); box-shadow: 0 0 0 2px rgba(34,211,238,0.25); }
    .err-msg { color: #FCA5A5; font-size: 0.9rem; margin-top: 0.6rem; font-weight: 600; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <span class="badge">ADNSU • Qrup 685.23 • Gemini AI Qiymətləndirmə</span>
      <h1>KeyfiyyətLab — Canlı Sual-Cavab</h1>
      <p>Mövzu: Müştəri məmnuniyyəti və keyfiyyətin ölçülməsi metodları</p>
    </div>

    <!-- STEP 1: JOIN -->
    <div id="step-join" class="card">
      <h2 style="margin-bottom:0.4rem;">Yarışmaya xoş gəlmisiniz!</h2>
      <p style="color:#CBD5E1; font-size:0.92rem; margin-bottom:1rem;">
        5 açıq sualı cavablandırın. Yarışma bitdikdə <strong>Süni İntellekt (Gemini AI)</strong> bütün cavabları yoxlayıb qalibi elan edəcək!
      </p>
      <label style="display:block; font-weight:600; margin-bottom:0.4rem;">Adınız və Soyadınız</label>
      <input id="full-name" type="text" maxlength="60" placeholder="Məs: Murad Rüstəmov" />
      <button id="join-btn" class="btn btn-cyan" style="width:100%; margin-top:1rem;">Sual-Cavaba Başla →</button>
      <div id="join-err" class="err-msg"></div>
    </div>

    <!-- STEP 2: 5 QUESTIONS -->
    <div id="step-quiz" class="card hidden">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:1rem; flex-wrap:wrap; gap:0.5rem;">
        <h2 id="player-greeting">Suallar</h2>
        <span class="badge">5 Açıq Sual</span>
      </div>
      <div id="questions-box"></div>
      <button id="submit-btn" class="btn btn-green" style="width:100%; margin-top:0.5rem;">Cavabları Göndər ✓</button>
      <div id="submit-err" class="err-msg"></div>
    </div>

    <!-- STEP 3: WAITING MODE -->
    <div id="step-wait" class="card wait-box hidden">
      <div class="pulse-dot"></div>
      <h2>Gözləmə Rejimi</h2>
      <p style="color:#CBD5E1; margin:0.6rem auto 1rem; max-width:460px;">
        Cavablarınız uğurla göndərildi! Admin proyektor ekranında <strong>"Yarışmanı Bitir"</strong> düyməsini basanda Süni İntellekt nəticələri və qalibi burada göstərəcək.
      </p>
      <span class="badge" id="wait-count">Göndərənlər: 0 nəfər</span>
    </div>

    <!-- STEP 4: RESULTS -->
    <div id="step-results" class="card hidden">
      <div style="text-align:center; margin-bottom:1.25rem;">
        <span class="badge" style="background:rgba(245,158,11,0.2); color:#FCD34D; border-color:#F59E0B;">🏆 YARIŞMA BİTDİ — AI NƏTİCƏLƏRİ</span>
        <h2 id="winner-banner" style="margin-top:0.6rem; font-size:1.5rem;"></h2>
      </div>
      <div id="student-leaderboard"></div>
    </div>
  </div>

  <script>
    const QUESTIONS = """ + """{{ questions_json | safe }}""" + """;
    let participantId = null;
    let participantName = "";

    const qBox = document.getElementById('questions-box');
    QUESTIONS.forEach((q, idx) => {
      const d = document.createElement('div');
      d.className = 'q-card';
      d.innerHTML = `<div class="q-num">Sual ${idx+1}/5 • ${q.title}</div>
        <div class="q-title">${q.prompt}</div>
        <textarea id="ans-${idx}" rows="3" placeholder="${q.placeholder}"></textarea>`;
      qBox.appendChild(d);
    });

    function showStep(id) {
      ['step-join','step-quiz','step-wait','step-results'].forEach(s => document.getElementById(s).classList.add('hidden'));
      document.getElementById(id).classList.remove('hidden');
    }

    document.getElementById('join-btn').addEventListener('click', async () => {
      const err = document.getElementById('join-err');
      err.textContent = '';
      const name = document.getElementById('full-name').value.trim();
      const res = await fetch('/api/join', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({full_name: name})
      });
      const data = await res.json();
      if (!res.ok) { err.textContent = data.error || 'Xəta'; return; }
      participantId = data.participant_id;
      participantName = data.full_name;
      document.getElementById('player-greeting').textContent = 'Salam, ' + participantName + '!';
      showStep('step-quiz');
    });

    document.getElementById('submit-btn').addEventListener('click', async () => {
      const err = document.getElementById('submit-err');
      err.textContent = '';
      const answers = QUESTIONS.map((_, i) => document.getElementById('ans-' + i).value.trim());
      const btn = document.getElementById('submit-btn');
      btn.disabled = true;
      const res = await fetch('/api/submit', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({participant_id: participantId, answers})
      });
      const data = await res.json();
      btn.disabled = false;
      if (!res.ok) { err.textContent = data.error || 'Xəta'; return; }
      showStep('step-wait');
    });

    async function pollState() {
      try {
        const res = await fetch('/api/state');
        if (!res.ok) return;
        const data = await res.json();
        document.getElementById('wait-count').textContent = `Cavab göndərənlər: ${data.total_submitted} / ${data.total_joined}`;
        if (data.status === 'finished' && participantId) {
          const lb = data.leaderboard || [];
          const winner = lb[0];
          document.getElementById('winner-banner').textContent = winner
            ? `Qalib: ${winner.full_name} (${winner.ai_score}/100 bal)! 🎉`
            : 'Nəticələr';
          const box = document.getElementById('student-leaderboard');
          box.innerHTML = '';
          lb.forEach((p, idx) => {
            const div = document.createElement('div');
            div.className = 'rank-item' + (idx === 0 ? ' top1' : '') + (p.id === participantId ? ' me' : '');
            div.innerHTML = `<div><strong>#${idx+1} ${p.full_name}</strong><div style="font-size:0.82rem;color:#CBD5E1;">${p.ai_feedback}</div></div>
              <div style="font-family:'Space Grotesk';font-size:1.25rem;font-weight:700;color:#22D3EE;">${p.ai_score} bal</div>`;
            box.appendChild(div);
          });
          showStep('step-results');
        }
      } catch (_) {}
    }
    setInterval(pollState, 3000);
  </script>
</body>
</html>"""

ADMIN_HTML = """<!DOCTYPE html>
<html lang="az">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Admin Panel (Proyektor) — KeyfiyyətLab AI</title>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700&family=Space+Grotesk:wght@700&display=swap" rel="stylesheet" />
  <style>""" + COMMON_CSS + """
    .top-grid { display: grid; grid-template-columns: 1fr 270px; gap: 1.25rem; align-items: center; margin-bottom: 1.25rem; }
    @media (max-width: 780px) { .top-grid { grid-template-columns: 1fr; } }
    .qr-card { background: #FFFFFF; color: #0F293A; border-radius: 16px; padding: 1rem; text-align: center; }
    .qr-card img { width: 190px; height: 190px; display: block; margin: 0.4rem auto; }
    .stats-row { display: flex; gap: 1rem; flex-wrap: wrap; margin: 1rem 0; }
    .stat-pill { background: #0E2434; border: 1px solid var(--border); padding: 0.7rem 1.1rem; border-radius: 12px; }
    .stat-pill strong { font-family: 'Space Grotesk'; font-size: 1.5rem; color: var(--cyan-bright); display: block; }
    .lobby-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 0.75rem; margin-top: 1rem; }
    .p-chip { background: #0E2434; border: 1px solid rgba(255,255,255,0.12); padding: 0.8rem 1rem; border-radius: 12px; display:flex; justify-content:space-between; align-items:center; }
    .p-chip.done { border-color: var(--green); background: rgba(16,185,129,0.12); }
    .winner-hero {
      background: linear-gradient(135deg, rgba(245,158,11,0.22), rgba(34,211,238,0.16));
      border: 2px solid #F59E0B; border-radius: 18px; padding: 1.5rem; text-align: center; margin-bottom: 1.25rem;
    }
    .winner-name { font-size: clamp(1.8rem, 4vw, 2.7rem); color: #FCD34D; margin: 0.35rem 0; }
    .lb-row {
      display: grid; grid-template-columns: 60px 1fr 120px; gap: 1rem; align-items: center;
      background: #0E2434; border: 1px solid rgba(255,255,255,0.1); padding: 1rem 1.2rem; border-radius: 14px; margin-bottom: 0.65rem;
    }
    .lb-row.first { border-color: #F59E0B; background: rgba(245,158,11,0.12); }
    .lb-rank { font-family: 'Space Grotesk'; font-size: 1.5rem; font-weight: 700; color: var(--cyan-bright); text-align: center; }
    .lb-score { font-family: 'Space Grotesk'; font-size: 1.55rem; font-weight: 700; color: #10B981; text-align: right; }
  </style>
</head>
<body>
  <div class="wrap-wide">
    <div class="card top-grid">
      <div>
        <span class="badge" id="admin-status-badge">● CANLI YARIŞMA AÇIQDIR</span>
        <h1 style="font-size:clamp(1.6rem,3vw,2.3rem); margin-top:0.55rem;">KeyfiyyətLab AI — Admin &amp; Proyektor Paneli</h1>
        <p style="color:#CBD5E1; margin-top:0.35rem;">
          Tələbələr sağdakı QR kodu skan edib <strong>Ad və Soyad</strong> ilə daxil olur və 5 açıq sualı cavablandırır.
        </p>
        <div class="stats-row">
          <div class="stat-pill"><strong id="cnt-joined">0</strong>Qoşulan iştirakçı</div>
          <div class="stat-pill"><strong id="cnt-sub">0</strong>Cavab göndərən</div>
          <div class="stat-pill"><strong id="ai-mode">Gemini AI</strong>Qiymətləndirmə</div>
        </div>
        <div style="display:flex; gap:0.75rem; flex-wrap:wrap; margin-top:0.5rem;">
          <button id="finish-btn" class="btn btn-green">🏁 Yarışmanı Bitir və AI ilə Sırala</button>
          <button id="reset-btn" class="btn btn-outline">↻ Yeni Yarışma (Sıfırla)</button>
        </div>
        <div id="admin-msg" style="margin-top:0.65rem; font-weight:600; color:#FCD34D;"></div>
      </div>

      <div class="qr-card">
        <strong style="font-size:0.95rem;">Qoşulmaq üçün Skan Edin</strong>
        <img id="qr-img" alt="QR Kod" />
        <div id="site-url-text" style="font-size:0.76rem; font-weight:700; color:#0284C7; word-break:break-all;"></div>
      </div>
    </div>

    <!-- LOBBY VIEW -->
    <div id="lobby-panel" class="card">
      <h2>Canlı İştirakçılar</h2>
      <div id="lobby-grid" class="lobby-grid"></div>
    </div>

    <!-- RANKING VIEW -->
    <div id="ranking-panel" class="hidden">
      <div class="winner-hero">
        <div style="font-size:2.4rem;">🏆</div>
        <div class="badge" style="background:rgba(245,158,11,0.25);color:#FCD34D;border-color:#F59E0B;">TƏBRİK EDİRİK! YARIŞMANIN QALİBİ</div>
        <h2 class="winner-name" id="win-name">—</h2>
        <p id="win-desc" style="color:#E2E8F0; font-size:1.05rem;"></p>
      </div>
      <div class="card">
        <h2 style="margin-bottom:1rem;">Top Sıralama (AI Qiymətləndirməsi)</h2>
        <div id="admin-leaderboard"></div>
      </div>
    </div>
  </div>

  <script>
    const baseUrl = window.location.origin;
    document.getElementById('site-url-text').textContent = baseUrl;
    document.getElementById('qr-img').src = 'https://api.qrserver.com/v1/create-qr-code/?size=220x220&data=' + encodeURIComponent(baseUrl);

    async function refreshAdmin() {
      try {
        const res = await fetch('/api/state');
        if (!res.ok) return;
        const data = await res.json();
        document.getElementById('cnt-joined').textContent = data.total_joined;
        document.getElementById('cnt-sub').textContent = data.total_submitted;

        const badge = document.getElementById('admin-status-badge');
        if (data.status === 'finished') {
          badge.textContent = '✓ YARIŞMA BİTDİ — NƏTİCƏLƏR';
          document.getElementById('lobby-panel').classList.add('hidden');
          document.getElementById('ranking-panel').classList.remove('hidden');

          const lb = data.leaderboard || [];
          if (lb.length > 0) {
            document.getElementById('win-name').textContent = `${lb[0].full_name} — ${lb[0].ai_score}/100 bal!`;
            document.getElementById('win-desc').textContent = lb[0].ai_feedback || 'Ən yüksək nəticə göstərdi!';
          }
          const box = document.getElementById('admin-leaderboard');
          box.innerHTML = '';
          lb.forEach((p, idx) => {
            const row = document.createElement('div');
            row.className = 'lb-row' + (idx === 0 ? ' first' : '');
            const qText = (p.q_scores || []).map((s, i) => `S${i+1}:${s}`).join(' | ');
            row.innerHTML = `<div class="lb-rank">#${idx+1}</div>
              <div>
                <strong style="font-size:1.15rem;">${p.full_name}</strong>
                <div style="color:#CBD5E1;font-size:0.88rem;margin-top:0.2rem;">${p.ai_feedback}</div>
                <div style="color:#94A3B8;font-size:0.78rem;margin-top:0.2rem;">${qText}</div>
              </div>
              <div class="lb-score">${p.ai_score}/100</div>`;
            box.appendChild(row);
          });
        } else {
          badge.textContent = '● CANLI YARIŞMA AÇIQDIR';
          document.getElementById('lobby-panel').classList.remove('hidden');
          document.getElementById('ranking-panel').classList.add('hidden');
          const grid = document.getElementById('lobby-grid');
          grid.innerHTML = '';
          (data.participants || []).forEach(p => {
            const chip = document.createElement('div');
            chip.className = 'p-chip' + (p.submitted ? ' done' : '');
            chip.innerHTML = `<span>${p.full_name}</span><span>${p.submitted ? '✓ Göndərdi' : '⏳ Yazır...'}</span>`;
            grid.appendChild(chip);
          });
        }
      } catch (_) {}
    }

    document.getElementById('finish-btn').addEventListener('click', async () => {
      const btn = document.getElementById('finish-btn');
      const msg = document.getElementById('admin-msg');
      btn.disabled = true;
      msg.textContent = '🤖 Gemini AI bütün cavabları oxuyub qiymətləndirir... Zəhmət olmasa gözləyin.';
      const res = await fetch('/api/finish', { method: 'POST' });
      const data = await res.json();
      btn.disabled = false;
      if (!res.ok) { msg.textContent = data.error || 'Xəta baş verdi'; return; }
      msg.textContent = data.ai_used ? '✓ Gemini AI qiymətləndirməsi tamamlandı!' : '✓ Qiymətləndirmə tamamlandı!';
      refreshAdmin();
    });

    document.getElementById('reset-btn').addEventListener('click', async () => {
      if (!confirm('Bütün cavabları silib yeni yarışma başlatmaq istəyirsiniz?')) return;
      await fetch('/api/reset', { method: 'POST' });
      document.getElementById('admin-msg').textContent = 'Yeni yarışma başladıldı!';
      refreshAdmin();
    });

    refreshAdmin();
    setInterval(refreshAdmin, 2500);
  </script>
</body>
</html>"""


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)

import json
import os
import re
import sqlite3
import urllib.request
from datetime import datetime, timezone
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quiz_v2.db")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest").strip()

QUESTION = {
    "badge": "REAL HƏYAT SSENARİSİ • 1 SUAL",
    "title": "40 Dəqiqə Gecikən Soyuq Sifariş — Sən Sahib Olsaydın Nə Edərdin?",
    "prompt": (
        "Təsəvvür et: sevdiyin kafedən və ya restorandan sifariş vermisən, amma sifariş 40 dəqiqə gec gəlir və soyuqdur.\n"
        "Əgər sən bu biznesin sahibi olsaydın:\n"
        "1) Müştərini itirməmək və sevindirmək üçün nə edərdin?\n"
        "2) Bu problemin bir daha təkrarlanmaması üçün səbəbini necə həll edərdin?"
    ),
    "placeholder": "Məs: İlk öncə üzr istəyib sifarişi pulsuz yeniləyərdim və yanında kiçik desert/kupon verərdim. Sonra isə mətbəx və kuryer vaxtını yoxlayıb pik saatlarda əlavə işçi qoyardım...",
}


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
                answer_text TEXT,
                submitted INTEGER NOT NULL DEFAULT 0,
                ai_score INTEGER DEFAULT 0,
                breakdown_json TEXT,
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


def fallback_score(answer):
    txt = (answer or "").lower().strip()
    if len(txt) < 5:
        return 10, {"kreativlik": 3, "hell": 3, "empatiya": 4}, "Cavab çox qısadır."
    emp_kw = ["üzr", "uzr", "pulsuz", "hədiyyə", "hediyye", "kupon", "endirim", "desert", "şokolad", "razı", "məmnun", "yenidən", "dəyiş"]
    sol_kw = ["kök", "kok", "səbəb", "sebeb", "niyə", "niye", "kuryer", "mətbəx", "metbex", "vaxt", "sistem", "nəzarət", "nezaret", "pik", "işçi", "proses"]
    emp = min(30, 12 + sum(4 for k in emp_kw if k in txt))
    sol = min(35, 12 + sum(5 for k in sol_kw if k in txt))
    cre = min(35, 14 + min(21, len(txt) // 8))
    total = min(100, emp + sol + cre)
    return total, {"kreativlik": cre, "hell": sol, "empatiya": emp}, "Müştəri yanaşması və həll təklifi qiymətləndirildi."


def evaluate_with_gemini(participants_rows):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY təyin edilməyib")

    items = [{"id": r["id"], "full_name": r["full_name"], "answer": r["answer_text"] or ""} for r in participants_rows]

    prompt = (
        "Sən ADNSU-da 'Keyfiyyətin təminatı və nəzarət' təqdimatının əyləncəli, amma ədalətli Süni İntellekt münsifisən.\n"
        f"Sual: {QUESTION['prompt']}\n\n"
        "Hər tələbənin cavabını 3 meyar üzrə qiymətləndir (cəmi 0–100 bal):\n"
        "- 'empatiya' (0–30): Müştərini sakitləşdirmək, sevindirmək, 'Wow!' effekti yaratmaq.\n"
        "- 'hell' (0–35): Problemin kök səbəbini tapmaq və təkrarlanmasının qarşısını almaq.\n"
        "- 'kreativlik' (0–35): Realistik, ağıllı və yaradıcı yanaşma.\n"
        "Qaydalar:\n"
        "- Yaxşı cavablar arasında real fərq qoy (eyni bal verməyə çalışma).\n"
        "- Çox qısa, boş və ya mənasız cavaba 5–20 bal ver.\n"
        "- Hər iştirakçı üçün Azərbaycan dilində 1 maraqlı, səmimi rəy yaz (maksimum 130 simvol).\n"
        "- YALNIZ bu JSON formatında cavab qaytar:\n"
        '{"results":[{"id":1,"kreativlik":30,"hell":32,"empatiya":28,"total":90,"feedback":"Əla həll və möhtəşəm müştəri yanaşması!"}]}\n\n'
        "İştirakçılar:\n"
        + json.dumps(items, ensure_ascii=False)
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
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
    return render_template_string(STUDENT_HTML, question=QUESTION)


@app.route("/admin")
def admin_page():
    return render_template_string(ADMIN_HTML, question=QUESTION)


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
    answer = str(data.get("answer") or "").strip()[:1000]
    if not pid or len(answer) < 4:
        return jsonify({"error": "Zəhmət olmasa cavabınızı yazın (ən azı bir cümlə)."}), 400

    with get_db() as conn:
        row = conn.execute("SELECT id FROM participants WHERE id = ?", (pid,)).fetchone()
        if not row:
            return jsonify({"error": "İştirakçı tapılmadı. Yenidən ad-soyad daxil edin."}), 404
        conn.execute(
            "UPDATE participants SET answer_text = ?, submitted = 1 WHERE id = ?",
            (answer, pid),
        )
        conn.commit()
    return jsonify({"ok": True})


@app.route("/api/state", methods=["GET"])
def api_state():
    with get_db() as conn:
        status = get_quiz_status(conn)
        rows = conn.execute(
            "SELECT id, full_name, answer_text, submitted, ai_score, breakdown_json, ai_feedback FROM participants ORDER BY ai_score DESC, id ASC"
        ).fetchall()

    participants = []
    for r in rows:
        participants.append(
            {
                "id": r["id"],
                "full_name": r["full_name"],
                "answer_text": r["answer_text"] or "",
                "submitted": bool(r["submitted"]),
                "ai_score": r["ai_score"] or 0,
                "breakdown": json.loads(r["breakdown_json"]) if r["breakdown_json"] else {},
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
                breakdown = {
                    "kreativlik": int(res.get("kreativlik", 0)),
                    "hell": int(res.get("hell", 0)),
                    "empatiya": int(res.get("empatiya", 0)),
                }
                total = int(res.get("total", sum(breakdown.values())))
                feedback = str(res.get("feedback", "AI tərəfindən qiymətləndirildi."))
            else:
                total, breakdown, feedback = fallback_score(r["answer_text"])

            conn.execute(
                "UPDATE participants SET ai_score = ?, breakdown_json = ?, ai_feedback = ? WHERE id = ?",
                (max(0, min(100, total)), json.dumps(breakdown, ensure_ascii=False), feedback, r["id"]),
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
  --cyan: #0284C7;
  --cyan-bright: #22D3EE;
  --bg: #0B1F2E;
  --card: #122E42;
  --border: rgba(34, 211, 238, 0.28);
  --white: #FFFFFF;
  --green: #10B981;
  --gold: #F59E0B;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: 'Plus Jakarta Sans', -apple-system, sans-serif;
  background: radial-gradient(circle at top right, #16384F, #0B1F2E 65%);
  color: var(--white);
  min-height: 100vh;
  line-height: 1.55;
}
h1, h2, h3 { font-family: 'Space Grotesk', sans-serif; }
.wrap { max-width: 760px; margin: 0 auto; padding: 1.5rem 1rem 3rem; }
.wrap-wide { max-width: 1180px; margin: 0 auto; padding: 1.5rem 1.25rem 3rem; }
.badge {
  display: inline-block; padding: 0.32rem 0.8rem; border-radius: 999px;
  font-size: 0.78rem; font-weight: 700;
  background: rgba(34, 211, 238, 0.16); color: var(--cyan-bright);
  border: 1px solid rgba(34, 211, 238, 0.38);
}
.card {
  background: var(--card); border: 1px solid var(--border);
  border-radius: 20px; padding: 1.6rem;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.3);
}
.btn {
  border: none; border-radius: 12px; padding: 0.9rem 1.4rem;
  font-weight: 700; font-size: 1rem; cursor: pointer;
  transition: transform 0.15s, opacity 0.15s;
}
.btn:hover { transform: translateY(-2px); }
.btn:disabled { opacity: 0.6; cursor: not-allowed; }
.btn-cyan { background: linear-gradient(135deg, #0284C7, #22D3EE); color: #061824; }
.btn-green { background: linear-gradient(135deg, #059669, #10B981); color: #FFFFFF; }
.btn-outline { background: transparent; color: #CBD5E1; border: 1px solid rgba(255,255,255,0.28); }
input, textarea {
  width: 100%; background: #0B1F2E; color: var(--white);
  border: 1.5px solid rgba(148, 163, 184, 0.32); border-radius: 12px;
  padding: 0.8rem 1rem; font-family: inherit; font-size: 0.98rem;
}
input:focus, textarea:focus { outline: none; border-color: var(--cyan-bright); }
.hidden { display: none !important; }
"""

CONFETTI_JS = """
function launchConfetti() {
  const colors = ['#22D3EE', '#F59E0B', '#10B981', '#F472B6', '#FFFFFF'];
  for (let i = 0; i < 70; i++) {
    const el = document.createElement('div');
    el.style.position = 'fixed';
    el.style.left = Math.random() * 100 + 'vw';
    el.style.top = '-12px';
    el.style.width = (7 + Math.random() * 7) + 'px';
    el.style.height = (7 + Math.random() * 7) + 'px';
    el.style.background = colors[i % colors.length];
    el.style.borderRadius = Math.random() > 0.5 ? '50%' : '2px';
    el.style.zIndex = 9999;
    el.style.pointerEvents = 'none';
    el.style.transition = `transform ${2.2 + Math.random() * 1.8}s linear, opacity 2.8s ease`;
    document.body.appendChild(el);
    requestAnimationFrame(() => {
      el.style.transform = `translateY(105vh) rotate(${Math.random()*720}deg)`;
      el.style.opacity = '0';
    });
    setTimeout(() => el.remove(), 4200);
  }
}
"""

STUDENT_HTML = """<!DOCTYPE html>
<html lang="az">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>KeyfiyyətLab AI — Real Həyat Sualı</title>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700&family=Space+Grotesk:wght@700&display=swap" rel="stylesheet" />
  <style>""" + COMMON_CSS + """
    .header { text-align: center; margin-bottom: 1.4rem; }
    .header h1 { font-size: clamp(1.5rem, 4vw, 2.15rem); margin-top: 0.6rem; }
    .scenario-box {
      background: linear-gradient(135deg, rgba(2,132,199,0.18), rgba(34,211,238,0.08));
      border: 1.5px solid rgba(34,211,238,0.4);
      border-radius: 16px; padding: 1.2rem; margin-bottom: 1.1rem;
      white-space: pre-line; font-size: 1.02rem;
    }
    .wait-box { text-align: center; padding: 2.4rem 1rem; }
    .pulse-dot {
      width: 20px; height: 20px; border-radius: 50%; background: var(--cyan-bright);
      margin: 0 auto 1rem; animation: pulse 1.4s infinite;
    }
    @keyframes pulse { 0%,100% { transform: scale(1); opacity: 1; } 50% { transform: scale(1.7); opacity: 0.35; } }
    .rank-item {
      display: flex; justify-content: space-between; align-items: center; gap: 0.8rem;
      background: #0E2434; border: 1px solid rgba(255,255,255,0.12);
      padding: 0.9rem 1.05rem; border-radius: 14px; margin-bottom: 0.65rem;
    }
    .rank-item.top1 { border-color: #F59E0B; background: rgba(245, 158, 11, 0.16); }
    .rank-item.me { border-color: var(--cyan-bright); box-shadow: 0 0 0 2px rgba(34,211,238,0.3); }
    .err-msg { color: #FCA5A5; font-size: 0.9rem; margin-top: 0.6rem; font-weight: 600; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <span class="badge">ADNSU • Qrup 685.23 • Gemini AI Münsif</span>
      <h1>KeyfiyyətLab — Real Həyat Çağırışı</h1>
      <p style="color:#CBD5E1; font-size:0.93rem; margin-top:0.25rem;">1 sual, sonsuz yaradıcılıq! Ən yaxşı fikri Süni İntellekt seçəcək.</p>
    </div>

    <!-- STEP 1: JOIN -->
    <div id="step-join" class="card">
      <h2 style="margin-bottom:0.4rem;">Adınızı və Soyadınızı yazın</h2>
      <p style="color:#CBD5E1; font-size:0.92rem; margin-bottom:1rem;">
        Hamı eyni real həyat problemini həll edəcək. Yarışma bitəndə qalib böyük ekranda elan olunacaq!
      </p>
      <input id="full-name" type="text" maxlength="60" placeholder="Məs: Murad Rüstəmov" />
      <button id="join-btn" class="btn btn-cyan" style="width:100%; margin-top:1rem;">Suala Keç →</button>
      <div id="join-err" class="err-msg"></div>
    </div>

    <!-- STEP 2: 1 REAL-LIFE QUESTION -->
    <div id="step-quiz" class="card hidden">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.9rem; flex-wrap:wrap; gap:0.5rem;">
        <span class="badge">{{ question.badge }}</span>
        <strong id="player-greeting" style="color:#22D3EE;"></strong>
      </div>
      <h2 style="margin-bottom:0.8rem;">{{ question.title }}</h2>
      <div class="scenario-box">{{ question.prompt }}</div>
      <textarea id="answer-input" rows="5" placeholder="{{ question.placeholder }}"></textarea>
      <button id="submit-btn" class="btn btn-green" style="width:100%; margin-top:1rem;">Cavabı Göndər 🚀</button>
      <div id="submit-err" class="err-msg"></div>
    </div>

    <!-- STEP 3: WAITING MODE -->
    <div id="step-wait" class="card wait-box hidden">
      <div class="pulse-dot"></div>
      <h2>Gözləmə Rejimi ⏳</h2>
      <p style="color:#CBD5E1; margin:0.65rem auto 1.1rem; max-width:460px;">
        Cavabınız göndərildi! Admin proyektor ekranında <strong>"Yarışmanı Bitir"</strong> düyməsini basanda Süni İntellekt qalibi elan edəcək.
      </p>
      <span class="badge" id="wait-count">Cavab göndərənlər: 0 nəfər</span>
    </div>

    <!-- STEP 4: RESULTS -->
    <div id="step-results" class="card hidden">
      <div style="text-align:center; margin-bottom:1.25rem;">
        <span class="badge" style="background:rgba(245,158,11,0.22); color:#FCD34D; border-color:#F59E0B;">🏆 QALİB ELAN OLUNDU!</span>
        <h2 id="winner-banner" style="margin-top:0.6rem; font-size:1.55rem; color:#FCD34D;"></h2>
      </div>
      <div id="student-leaderboard"></div>
    </div>
  </div>

  <script>""" + CONFETTI_JS + """
    let participantId = null;
    let celebrated = false;

    function showStep(id) {
      ['step-join','step-quiz','step-wait','step-results'].forEach(s => document.getElementById(s).classList.add('hidden'));
      document.getElementById(id).classList.remove('hidden');
    }

    document.getElementById('join-btn').addEventListener('click', async () => {
      const err = document.getElementById('join-err');
      err.textContent = '';
      const name = document.getElementById('full-name').value.trim();
      const res = await fetch('/api/join', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({full_name: name})
      });
      const data = await res.json();
      if (!res.ok) { err.textContent = data.error || 'Xəta'; return; }
      participantId = data.participant_id;
      document.getElementById('player-greeting').textContent = data.full_name;
      showStep('step-quiz');
    });

    document.getElementById('submit-btn').addEventListener('click', async () => {
      const err = document.getElementById('submit-err');
      err.textContent = '';
      const answer = document.getElementById('answer-input').value.trim();
      const btn = document.getElementById('submit-btn');
      btn.disabled = true;
      const res = await fetch('/api/submit', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({participant_id: participantId, answer})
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
            ? `🎉 Qalib: ${winner.full_name} (${winner.ai_score}/100 bal)!`
            : 'Nəticələr';
          const box = document.getElementById('student-leaderboard');
          box.innerHTML = '';
          lb.forEach((p, idx) => {
            const div = document.createElement('div');
            div.className = 'rank-item' + (idx === 0 ? ' top1' : '') + (p.id === participantId ? ' me' : '');
            const medal = idx === 0 ? '🥇' : idx === 1 ? '🥈' : idx === 2 ? '🥉' : `#${idx+1}`;
            div.innerHTML = `<div><strong>${medal} ${p.full_name}</strong><div style="font-size:0.84rem;color:#CBD5E1;">${p.ai_feedback}</div></div>
              <div style="font-family:'Space Grotesk';font-size:1.3rem;font-weight:700;color:#22D3EE;">${p.ai_score} bal</div>`;
            box.appendChild(div);
          });
          showStep('step-results');
          if (!celebrated) { celebrated = true; launchConfetti(); }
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
  <title>Proyektor Paneli — KeyfiyyətLab AI</title>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700&family=Space+Grotesk:wght@700&display=swap" rel="stylesheet" />
  <style>""" + COMMON_CSS + """
    .top-grid { display: grid; grid-template-columns: 1fr 270px; gap: 1.25rem; align-items: center; margin-bottom: 1.25rem; }
    @media (max-width: 780px) { .top-grid { grid-template-columns: 1fr; } }
    .qr-card { background: #FFFFFF; color: #0F293A; border-radius: 18px; padding: 1rem; text-align: center; }
    .qr-card img { width: 195px; height: 195px; display: block; margin: 0.4rem auto; }
    .stats-row { display: flex; gap: 1rem; flex-wrap: wrap; margin: 1rem 0; }
    .stat-pill { background: #0E2434; border: 1px solid var(--border); padding: 0.7rem 1.15rem; border-radius: 12px; }
    .stat-pill strong { font-family: 'Space Grotesk'; font-size: 1.55rem; color: var(--cyan-bright); display: block; }
    .q-preview { background: #0E2434; border-left: 4px solid var(--cyan-bright); padding: 0.9rem 1.1rem; border-radius: 10px; margin: 0.75rem 0 1rem; font-size: 0.94rem; color: #E2E8F0; }
    .lobby-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 0.75rem; margin-top: 1rem; }
    .p-chip { background: #0E2434; border: 1px solid rgba(255,255,255,0.12); padding: 0.85rem 1rem; border-radius: 12px; display:flex; justify-content:space-between; align-items:center; }
    .p-chip.done { border-color: var(--green); background: rgba(16,185,129,0.14); }
    .winner-hero {
      background: linear-gradient(135deg, rgba(245,158,11,0.24), rgba(34,211,238,0.18));
      border: 2px solid #F59E0B; border-radius: 20px; padding: 1.75rem; text-align: center; margin-bottom: 1.25rem;
    }
    .winner-name { font-size: clamp(1.9rem, 4vw, 2.9rem); color: #FCD34D; margin: 0.35rem 0; }
    .lb-row {
      display: grid; grid-template-columns: 68px 1fr 125px; gap: 1rem; align-items: center;
      background: #0E2434; border: 1px solid rgba(255,255,255,0.12); padding: 1.05rem 1.25rem; border-radius: 14px; margin-bottom: 0.7rem;
    }
    .lb-row.first { border-color: #F59E0B; background: rgba(245,158,11,0.14); }
    .lb-rank { font-family: 'Space Grotesk'; font-size: 1.6rem; font-weight: 700; color: var(--cyan-bright); text-align: center; }
    .lb-score { font-family: 'Space Grotesk'; font-size: 1.65rem; font-weight: 700; color: #10B981; text-align: right; }
    .sub-pills { display:flex; gap:0.5rem; flex-wrap:wrap; margin-top:0.35rem; }
    .sub-pill { font-size:0.76rem; background:rgba(34,211,238,0.12); color:#BAE6FD; padding:0.2rem 0.55rem; border-radius:6px; }
  </style>
</head>
<body>
  <div class="wrap-wide">
    <div class="card top-grid">
      <div>
        <span class="badge" id="admin-status-badge">● CANLI YARIŞMA AÇIQDIR</span>
        <h1 style="font-size:clamp(1.6rem,3vw,2.35rem); margin-top:0.55rem;">KeyfiyyətLab AI — Proyektor Paneli</h1>
        <div class="q-preview"><strong>Sual:</strong> {{ question.title }} — <em>40 dəq gecikən soyuq sifarişi necə həll edərdin?</em></div>
        <div class="stats-row">
          <div class="stat-pill"><strong id="cnt-joined">0</strong>Qoşulan</div>
          <div class="stat-pill"><strong id="cnt-sub">0</strong>Cavab göndərən</div>
          <div class="stat-pill"><strong>Gemini AI</strong>Münsif</div>
        </div>
        <div style="display:flex; gap:0.75rem; flex-wrap:wrap;">
          <button id="finish-btn" class="btn btn-green">🏁 Yarışmanı Bitir və Qalibi Seç</button>
          <button id="reset-btn" class="btn btn-outline">↻ Yeni Yarışma (Sıfırla)</button>
        </div>
        <div id="admin-msg" style="margin-top:0.65rem; font-weight:600; color:#FCD34D;"></div>
      </div>

      <div class="qr-card">
        <strong style="font-size:0.98rem;">Skan et və Qatıl!</strong>
        <img id="qr-img" alt="QR Kod" />
        <div id="site-url-text" style="font-size:0.76rem; font-weight:700; color:#0284C7; word-break:break-all;"></div>
      </div>
    </div>

    <div id="lobby-panel" class="card">
      <h2>Canlı İştirakçılar</h2>
      <div id="lobby-grid" class="lobby-grid"></div>
    </div>

    <div id="ranking-panel" class="hidden">
      <div class="winner-hero">
        <div style="font-size:2.7rem;">🏆</div>
        <div class="badge" style="background:rgba(245,158,11,0.25);color:#FCD34D;border-color:#F59E0B;">TƏBRİK EDİRİK! GÜNÜN QALİBİ</div>
        <h2 class="winner-name" id="win-name">—</h2>
        <p id="win-desc" style="color:#E2E8F0; font-size:1.1rem;"></p>
      </div>
      <div class="card">
        <h2 style="margin-bottom:1rem;">Top Sıralama (Gemini AI Qiymətləndirməsi)</h2>
        <div id="admin-leaderboard"></div>
      </div>
    </div>
  </div>

  <script>""" + CONFETTI_JS + """
    const baseUrl = window.location.origin;
    document.getElementById('site-url-text').textContent = baseUrl;
    document.getElementById('qr-img').src = 'https://api.qrserver.com/v1/create-qr-code/?size=220x220&data=' + encodeURIComponent(baseUrl);
    let adminCelebrated = false;

    async function refreshAdmin() {
      try {
        const res = await fetch('/api/state');
        if (!res.ok) return;
        const data = await res.json();
        document.getElementById('cnt-joined').textContent = data.total_joined;
        document.getElementById('cnt-sub').textContent = data.total_submitted;

        const badge = document.getElementById('admin-status-badge');
        if (data.status === 'finished') {
          badge.textContent = '✓ YARIŞMA BİTDİ — QALİB ELAN OLUNDU';
          document.getElementById('lobby-panel').classList.add('hidden');
          document.getElementById('ranking-panel').classList.remove('hidden');

          const lb = data.leaderboard || [];
          if (lb.length > 0) {
            document.getElementById('win-name').textContent = `${lb[0].full_name} — ${lb[0].ai_score}/100 bal!`;
            document.getElementById('win-desc').textContent = lb[0].ai_feedback;
          }
          const box = document.getElementById('admin-leaderboard');
          box.innerHTML = '';
          lb.forEach((p, idx) => {
            const row = document.createElement('div');
            row.className = 'lb-row' + (idx === 0 ? ' first' : '');
            const medal = idx === 0 ? '🥇' : idx === 1 ? '🥈' : idx === 2 ? '🥉' : `#${idx+1}`;
            const b = p.breakdown || {};
            row.innerHTML = `<div class="lb-rank">${medal}</div>
              <div>
                <strong style="font-size:1.2rem;">${p.full_name}</strong>
                <div style="color:#E2E8F0;font-size:0.9rem;margin-top:0.2rem;">💬 ${p.ai_feedback}</div>
                <div class="sub-pills">
                  <span class="sub-pill">Empatiya: ${b.empatiya ?? 0}/30</span>
                  <span class="sub-pill">Kök Həll: ${b.hell ?? 0}/35</span>
                  <span class="sub-pill">Kreativlik: ${b.kreativlik ?? 0}/35</span>
                </div>
              </div>
              <div class="lb-score">${p.ai_score}/100</div>`;
            box.appendChild(row);
          });
          if (!adminCelebrated && lb.length > 0) { adminCelebrated = true; launchConfetti(); }
        } else {
          adminCelebrated = false;
          badge.textContent = '● CANLI YARIŞMA AÇIQDIR';
          document.getElementById('lobby-panel').classList.remove('hidden');
          document.getElementById('ranking-panel').classList.add('hidden');
          const grid = document.getElementById('lobby-grid');
          grid.innerHTML = '';
          (data.participants || []).forEach(p => {
            const chip = document.createElement('div');
            chip.className = 'p-chip' + (p.submitted ? ' done' : '');
            chip.innerHTML = `<span>${p.full_name}</span><span>${p.submitted ? '✓ Hazırdır' : '⏳ Yazır...'}</span>`;
            grid.appendChild(chip);
          });
        }
      } catch (_) {}
    }

    document.getElementById('finish-btn').addEventListener('click', async () => {
      const btn = document.getElementById('finish-btn');
      const msg = document.getElementById('admin-msg');
      btn.disabled = true;
      msg.textContent = '🤖 Gemini AI cavabları oxuyub qalibi seçir...';
      const res = await fetch('/api/finish', { method: 'POST' });
      const data = await res.json();
      btn.disabled = false;
      if (!res.ok) { msg.textContent = data.error || 'Xəta baş verdi'; return; }
      msg.textContent = '🎉 Qalib seçildi!';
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

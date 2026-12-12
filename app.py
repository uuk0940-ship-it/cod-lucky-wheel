import os, re, json, sqlite3, hashlib, secrets, shutil
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, abort

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SEED_DB_PATH = os.path.join(APP_DIR, "contest.db")
DB_PATH = os.environ.get("DATABASE_PATH", SEED_DB_PATH)
if DB_PATH != SEED_DB_PATH and not os.path.exists(DB_PATH) and os.path.exists(SEED_DB_PATH):
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    shutil.copy2(SEED_DB_PATH, DB_PATH)

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "CHANGE-THIS-SECRET-BEFORE-PUBLISHING")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "ChangeMe-123!")
PHONE_SALT = os.environ.get("PHONE_HASH_SALT", app.secret_key)

DEFAULT_SETTINGS = {
    "site_title": "گردونه شانس کالاف",
    "subtitle": "شانس خودت را امتحان کن و جایزه ببر!",
    "name_label": "نام نمایشی",
    "phone_label": "شماره تلفن",
    "name_placeholder": "مثلاً Player_01",
    "phone_placeholder": "شماره تماس خود را وارد کنید",
    "register_button": "ثبت‌نام در مسابقه",
    "spin_button": "شروع چرخش گردونه",
    "waiting_text": "ثبت‌نامت انجام شد. منتظر تأیید مدیر باش.",
    "approved_text": "حساب مسابقه‌ات تأیید شد. می‌توانی گردونه را بچرخانی!",
    "win_text": "تبریک! جایزه‌ات:",
    "empty_text": "این بار پوچ شد! دفعه بعدی شاید شانس با تو باشد.",
    "rules_text": "هر شماره فقط یک بار می‌تواند در مسابقه شرکت کند. ۱۰ چرخش اول حتماً پوچ هستند.",
    "footer_text": "مسابقه سرگرمی مستقل، بدون وابستگی به Activision یا روبیکا"
}

DEFAULT_PRIZES = [
    {"name": "پوچ", "weight": 55},
    {"name": "۵۰۰ CP", "weight": 20},
    {"name": "اسکین ویژه", "weight": 12},
    {"name": "بتل پس", "weight": 8},
    {"name": "اپراتور ویژه", "weight": 5},
]

def db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            display_name TEXT NOT NULL,
            phone_hash TEXT NOT NULL UNIQUE,
            phone_masked TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )""")
        # Safe migration for databases created by earlier versions.
        participant_columns = {row[1] for row in con.execute("PRAGMA table_info(participants)")}
        if "extra_answers" not in participant_columns:
            con.execute("ALTER TABLE participants ADD COLUMN extra_answers TEXT NOT NULL DEFAULT '{}' ")
        if "waiting_answers" not in participant_columns:
            con.execute("ALTER TABLE participants ADD COLUMN waiting_answers TEXT NOT NULL DEFAULT '{}' ")
        con.execute("""CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            participant_id INTEGER NOT NULL,
            sender TEXT NOT NULL CHECK(sender IN ('user','admin')),
            body TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(participant_id) REFERENCES participants(id) ON DELETE CASCADE
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS spins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            participant_id INTEGER NOT NULL UNIQUE,
            prize_name TEXT NOT NULL,
            spin_number INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(participant_id) REFERENCES participants(id)
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS prizes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            weight INTEGER NOT NULL CHECK(weight >= 0),
            active INTEGER NOT NULL DEFAULT 1
        )""")
        count = con.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
        if count == 0:
            con.executemany("INSERT INTO settings(key,value) VALUES(?,?)", DEFAULT_SETTINGS.items())
        con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('registration_questions','[]')")
        con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('waiting_questions','[]')")
        count = con.execute("SELECT COUNT(*) FROM prizes").fetchone()[0]
        if count == 0:
            con.executemany("INSERT INTO prizes(name,weight) VALUES(?,?)",
                            [(p["name"], p["weight"]) for p in DEFAULT_PRIZES])

def get_settings():
    with db() as con:
        values = dict(DEFAULT_SETTINGS)
        values.update({r["key"]: r["value"] for r in con.execute("SELECT key,value FROM settings")})
        return values

def get_registration_questions():
    """Return normalized registration fields; also migrates old string-only questions in memory."""
    raw = get_settings().get("registration_questions", "[]")
    try:
        fields = json.loads(raw)
        if not isinstance(fields, list):
            return []
        normalized = []
        for i, item in enumerate(fields[:10]):
            if isinstance(item, str):  # compatibility with the earlier update
                label = item.strip()[:100]
                if label:
                    normalized.append({"id": str(i + 1), "label": label, "type": "text", "required": True, "active": True})
            elif isinstance(item, dict):
                label = str(item.get("label", "")).strip()[:100]
                if label:
                    normalized.append({
                        "id": str(item.get("id", i + 1)),
                        "label": label,
                        "type": "textarea" if item.get("type") == "textarea" else "text",
                        "required": bool(item.get("required", True)),
                        "active": bool(item.get("active", True)),
                    })
        return normalized
    except (TypeError, ValueError):
        return []

def save_registration_questions(fields):
    with db() as con:
        con.execute("INSERT INTO settings(key,value) VALUES('registration_questions',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (json.dumps(fields, ensure_ascii=False),))

def get_waiting_questions():
    raw = get_settings().get("waiting_questions", "[]")
    try:
        fields = json.loads(raw)
        if not isinstance(fields, list):
            return []
        return [{"id": str(x.get("id", i+1)), "label": str(x.get("label", "")).strip()[:100],
                 "type": "textarea" if x.get("type") == "textarea" else "text",
                 "required": bool(x.get("required", True)), "active": bool(x.get("active", True))}
                for i, x in enumerate(fields[:10]) if isinstance(x, dict) and str(x.get("label", "")).strip()]
    except (TypeError, ValueError):
        return []

def save_waiting_questions(fields):
    with db() as con:
        con.execute("INSERT INTO settings(key,value) VALUES('waiting_questions',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (json.dumps(fields, ensure_ascii=False),))

# Initialize schema on import as well as local startup (Gunicorn imports app:app).
init_db()

def phone_digest(phone):
    digits = re.sub(r"\D", "", phone)
    return hashlib.sha256((PHONE_SALT + ":" + digits).encode()).hexdigest(), digits

def masked_phone(digits):
    if len(digits) < 7:
        return "*" * len(digits)
    return digits[:3] + "****" + digits[-3:]

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapper

def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return session["_csrf"]

@app.context_processor
def inject_globals():
    return {"csrf_token": csrf_token, "settings": get_settings()}

@app.get("/")
def index():
    participant = None
    if session.get("participant_id"):
        with db() as con:
            participant = con.execute("SELECT * FROM participants WHERE id=?",
                                      (session["participant_id"],)).fetchone()
            if not participant:
                session.pop("participant_id", None)
    result = None
    if participant:
        with db() as con:
            result = con.execute("SELECT * FROM spins WHERE participant_id=?",
                                 (participant["id"],)).fetchone()
    waiting_answers = {}
    if participant:
        try:
            waiting_answers = json.loads(participant["waiting_answers"] or "{}")
        except (TypeError, ValueError):
            waiting_answers = {}
    with db() as con:
        user_messages = con.execute("SELECT * FROM messages WHERE participant_id=? ORDER BY id ASC", (participant["id"],)).fetchall() if participant else []
    return render_template("index.html", participant=participant, result=result,
                           registration_questions=get_registration_questions(),
                           waiting_questions=get_waiting_questions(), waiting_answers=waiting_answers,
                           user_messages=user_messages)

@app.post("/register")
def register():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    name = request.form.get("display_name", "").strip()[:40]
    phone = request.form.get("phone", "").strip()
    digest, digits = phone_digest(phone)
    if len(digits) < 8 or len(digits) > 15:
        flash("شماره تماس معتبر نیست. فقط عدد وارد کن.", "error")
        return redirect(url_for("index"))
    if not name:
        flash("لطفاً نام نمایشی را وارد کن.", "error")
        return redirect(url_for("index"))
    questions = [q for q in get_registration_questions() if q["active"]]
    answers = {}
    for question in questions:
        answer = request.form.get(f"extra_{question['id']}", "").strip()[:1000]
        if question["required"] and not answer:
            flash(f"لطفاً پاسخ کادر «{question['label']}» را وارد کن.", "error")
            return redirect(url_for("index"))
        if answer:
            answers[question["label"]] = answer
    try:
        with db() as con:
            con.execute("INSERT INTO participants(display_name,phone_hash,phone_masked,extra_answers) VALUES(?,?,?,?)",
                        (name, digest, masked_phone(digits), json.dumps(answers, ensure_ascii=False)))
            pid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        session["participant_id"] = pid
        flash(get_settings()["waiting_text"], "success")
    except sqlite3.IntegrityError:
        flash("این شماره قبلاً ثبت‌نام کرده است. هر شماره فقط یک بار مجاز است.", "error")
    return redirect(url_for("index"))

@app.post("/spin")
def spin():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    pid = session.get("participant_id")
    if not pid:
        return jsonify(ok=False, message="ابتدا ثبت‌نام کن."), 401
    try:
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            participant = con.execute("SELECT * FROM participants WHERE id=?", (pid,)).fetchone()
            if not participant or participant["status"] != "approved":
                con.rollback()
                return jsonify(ok=False, message="هنوز توسط مدیر تأیید نشده‌ای."), 403
            existing = con.execute("SELECT prize_name FROM spins WHERE participant_id=?", (pid,)).fetchone()
            if existing:
                con.rollback()
                return jsonify(ok=False, message="این شماره قبلاً چرخیده است."), 409
            spin_number = con.execute("SELECT COUNT(*) FROM spins").fetchone()[0] + 1
            if spin_number <= 10:
                prize_name = "پوچ"
            else:
                prizes = con.execute("SELECT name,weight FROM prizes WHERE active=1 AND weight>0").fetchall()
                if not prizes:
                    con.rollback()
                    return jsonify(ok=False, message="مدیر هنوز جایزه فعالی تنظیم نکرده است."), 503
                total = sum(int(p["weight"]) for p in prizes)
                pick = secrets.randbelow(total)
                prize_name = prizes[-1]["name"]
                for p in prizes:
                    pick -= int(p["weight"])
                    if pick < 0:
                        prize_name = p["name"]
                        break
            con.execute("INSERT INTO spins(participant_id,prize_name,spin_number) VALUES(?,?,?)",
                        (pid, prize_name, spin_number))
            con.commit()
        return jsonify(ok=True, prize=prize_name, spin_number=spin_number,
                       empty=(prize_name.strip().lower() == "پوچ"))
    except sqlite3.IntegrityError:
        return jsonify(ok=False, message="برای این شرکت‌کننده قبلاً نتیجه ثبت شده است."), 409

@app.get("/admin")
@admin_required
def admin():
    with db() as con:
        # Convert sqlite3.Row objects to mutable dictionaries before adding
        # template-only fields such as answers and message history.
        participants = [dict(row) for row in con.execute("""
            SELECT p.*, s.prize_name, s.spin_number
            FROM participants p LEFT JOIN spins s ON s.participant_id=p.id
            ORDER BY p.id DESC LIMIT 300
        """).fetchall()]
        prizes = con.execute("SELECT * FROM prizes ORDER BY id").fetchall()
        total_spins = con.execute("SELECT COUNT(*) FROM spins").fetchone()[0]
        total_users = con.execute("SELECT COUNT(*) FROM participants").fetchone()[0]
    for participant in participants:
        try:
            participant_answers = json.loads(participant["extra_answers"] or "{}")
            participant["answer_items"] = list(participant_answers.items()) if isinstance(participant_answers, dict) else []
        except (TypeError, ValueError):
            participant["answer_items"] = []
        try:
            waiting_answers = json.loads(participant["waiting_answers"] or "{}")
            participant["waiting_answer_items"] = list(waiting_answers.items()) if isinstance(waiting_answers, dict) else []
        except (TypeError, ValueError):
            participant["waiting_answer_items"] = []
        with db() as con:
            participant["messages"] = con.execute("SELECT * FROM messages WHERE participant_id=? ORDER BY id ASC", (participant["id"],)).fetchall()
    return render_template("admin.html", participants=participants, prizes=prizes,
                           total_spins=total_spins, total_users=total_users,
                           registration_questions=get_registration_questions(),
                           waiting_questions=get_waiting_questions())

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if request.form.get("csrf") != session.get("_csrf"):
            abort(400)
        if secrets.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD):
            session["is_admin"] = True
            return redirect(url_for("admin"))
        flash("رمز عبور نادرست است.", "error")
    return render_template("login.html")

@app.post("/admin/logout")
@admin_required
def admin_logout():
    session.pop("is_admin", None)
    return redirect(url_for("admin_login"))

@app.post("/admin/approve/<int:pid>")
@admin_required
def approve(pid):
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    with db() as con:
        con.execute("UPDATE participants SET status='approved' WHERE id=?", (pid,))
    flash("شرکت‌کننده تأیید شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/reject/<int:pid>")
@admin_required
def reject(pid):
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    with db() as con:
        # Do not delete a participant who already has a recorded spin.
        con.execute("UPDATE participants SET status='rejected' WHERE id=? AND id NOT IN (SELECT participant_id FROM spins)", (pid,))
    flash("درخواست شرکت‌کننده رد شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/questions/add")
@admin_required
def add_registration_question():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    label = request.form.get("label", "").strip()[:100]
    field_type = "textarea" if request.form.get("field_type") == "textarea" else "text"
    required = request.form.get("required") == "on"
    if not label:
        flash("عنوان کادر را وارد کن.", "error")
        return redirect(url_for("admin"))
    fields = get_registration_questions()
    if len(fields) >= 10:
        flash("حداکثر ۱۰ کادر می‌توانی بسازی.", "error")
        return redirect(url_for("admin"))
    fields.append({"id": secrets.token_hex(5), "label": label, "type": field_type, "required": required, "active": True})
    save_registration_questions(fields)
    flash("کادر جدید اضافه شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/questions/update/<field_id>")
@admin_required
def update_registration_question(field_id):
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    fields = get_registration_questions()
    for field in fields:
        if field["id"] == field_id:
            field["required"] = request.form.get("required") == "on"
            field["active"] = request.form.get("active") == "on"
            field["type"] = "textarea" if request.form.get("field_type") == "textarea" else "text"
            break
    save_registration_questions(fields)
    flash("تنظیمات کادر ذخیره شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/questions/delete/<field_id>")
@admin_required
def delete_registration_question(field_id):
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    fields = [field for field in get_registration_questions() if field["id"] != field_id]
    save_registration_questions(fields)
    flash("کادر حذف شد. پاسخ‌های ثبت‌نام‌های قبلی در سوابق باقی می‌مانند.", "success")
    return redirect(url_for("admin"))

@app.post("/waiting/answers")
def save_waiting_answers():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    pid = session.get("participant_id")
    if not pid:
        return redirect(url_for("index"))
    fields = [q for q in get_waiting_questions() if q["active"]]
    answers = {}
    for field in fields:
        answer = request.form.get(f"waiting_{field['id']}", "").strip()[:1000]
        if field["required"] and not answer:
            flash(f"لطفاً کادر «{field['label']}» را تکمیل کن.", "error")
            return redirect(url_for("index"))
        if answer:
            answers[field["label"]] = answer
    with db() as con:
        con.execute("UPDATE participants SET waiting_answers=? WHERE id=?", (json.dumps(answers, ensure_ascii=False), pid))
    flash("پاسخ‌های صفحه انتظار ذخیره شد.", "success")
    return redirect(url_for("index"))

@app.post("/messages/send")

@app.post("/messages/send")
def send_user_message():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)

    pid = session.get("participant_id")
    body = request.form.get("body", "").strip()[:2000]

    if not pid:
        flash("برای ارسال پیام ابتدا ثبت‌نام کن.", "error")
        return redirect(url_for("index"))

    if not body:
        flash("متن پیام را بنویس.", "error")
        return redirect(url_for("index"))

    try:
        with db() as con:
            participant = con.execute(
                "SELECT id FROM participants WHERE id = ?",
                (pid,)
            ).fetchone()

            if participant is None:
                session.pop("participant_id", None)
                flash(
                    "ثبت‌نام قبلی در پایگاه داده موجود نیست. لطفاً دوباره ثبت‌نام کن.",
                    "error"
                )
                return redirect(url_for("index"))

            con.execute(
                """
                INSERT INTO messages (participant_id, sender, body)
                VALUES (?, 'user', ?)
                """,
                (participant["id"], body)
            )

    except sqlite3.IntegrityError:
        session.pop("participant_id", None)
        flash(
            "اطلاعات ثبت‌نام با پایگاه داده هماهنگ نیست. لطفاً دوباره ثبت‌نام کن.",
            "error"
        )
        return redirect(url_for("index"))

    except sqlite3.Error:
        app.logger.exception("Database error while sending user message")
        flash("خطایی در ذخیره پیام رخ داد. دوباره تلاش کن.", "error")
        return redirect(url_for("index"))

    flash("پیامت برای مدیر ارسال شد.", "success")
    return redirect(url_for("index"))


@app.post("/admin/messages/<int:pid>")
@admin_required
def send_admin_message(pid):
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    body = request.form.get("body", "").strip()[:2000]
    with db() as con:
        exists = con.execute("SELECT id FROM participants WHERE id=?", (pid,)).fetchone()
        if not exists:
            abort(404)
        if body:
            con.execute("INSERT INTO messages(participant_id,sender,body) VALUES(?, 'admin', ?)", (pid, body))
    flash("پیام برای شرکت‌کننده ارسال شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/waiting-questions/add")
@admin_required
def add_waiting_question():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    label = request.form.get("label", "").strip()[:100]
    fields = get_waiting_questions()
    if not label:
        flash("عنوان کادر را وارد کن.", "error")
    elif len(fields) >= 10:
        flash("حداکثر ۱۰ کادر برای صفحه انتظار می‌توانی بسازی.", "error")
    else:
        fields.append({"id": secrets.token_hex(5), "label": label,
                       "type": "textarea" if request.form.get("field_type") == "textarea" else "text",
                       "required": request.form.get("required") == "on", "active": True})
        save_waiting_questions(fields)
        flash("کادر صفحه انتظار اضافه شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/waiting-questions/update/<field_id>")
@admin_required
def update_waiting_question(field_id):
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    fields = get_waiting_questions()
    for field in fields:
        if field["id"] == field_id:
            field["required"] = request.form.get("required") == "on"
            field["active"] = request.form.get("active") == "on"
            field["type"] = "textarea" if request.form.get("field_type") == "textarea" else "text"
            break
    save_waiting_questions(fields)
    flash("تنظیمات کادر صفحه انتظار ذخیره شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/waiting-questions/delete/<field_id>")
@admin_required
def delete_waiting_question(field_id):
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    save_waiting_questions([f for f in get_waiting_questions() if f["id"] != field_id])
    flash("کادر صفحه انتظار حذف شد؛ پاسخ‌های قبلی باقی می‌مانند.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/settings")
@admin_required
def save_settings():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    allowed = set(DEFAULT_SETTINGS.keys())
    with db() as con:
        for key in allowed:
            value = request.form.get(key, DEFAULT_SETTINGS[key]).strip()[:500]
            con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))
    flash("متن‌ها و تنظیمات ذخیره شدند.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/prizes")
@admin_required
def save_prizes():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    lines = request.form.get("prizes_text", "").splitlines()
    parsed = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if "|" not in line:
            flash("قالب جایزه نامعتبر است. هر خط باید به شکل نام جایزه | احتمال باشد.", "error")
            return redirect(url_for("admin"))
        name, weight = line.rsplit("|", 1)
        name = name.strip()[:60]
        try:
            weight = int(weight.strip())
        except ValueError:
            weight = -1
        if not name or weight < 0 or weight > 100000:
            flash("نام یا احتمال جایزه نامعتبر است. احتمال باید عددی بین ۰ تا ۱۰۰۰۰۰ باشد.", "error")
            return redirect(url_for("admin"))
        parsed.append((name, weight))
    if not parsed or not any(w > 0 for _, w in parsed):
        flash("حداقل یک جایزه با احتمال بیشتر از صفر لازم است.", "error")
        return redirect(url_for("admin"))
    with db() as con:
        con.execute("DELETE FROM prizes")
        con.executemany("INSERT INTO prizes(name,weight,active) VALUES(?,?,1)", parsed)
    flash("فهرست جایزه‌ها ذخیره شد. احتمال‌ها نسبت به مجموع وزن‌ها محاسبه می‌شوند.", "success")
    return redirect(url_for("admin"))

@app.get("/health")
def health():
    return {"status": "ok"}

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

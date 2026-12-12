import os, re, sqlite3, hashlib, secrets, logging, shutil
from functools import wraps
from logging.handlers import RotatingFileHandler
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, abort

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(APP_DIR, "contest.db"))

# Logs go to the hosting provider's console/terminal (and optionally a local rotating file).
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("cod_lucky_wheel")

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "CHANGE-THIS-SECRET-BEFORE-PUBLISHING")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "true").lower() == "true",
    MAX_CONTENT_LENGTH=64 * 1024,
)
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "ChangeMe-123!")
PHONE_SALT = os.environ.get("PHONE_HASH_SALT", app.secret_key)

DEFAULT_SETTINGS = {
    "site_title": "گردونه شانس کالاف",
    "subtitle": "شانس خودت را امتحان کن و جایزه ببر!",
    "name_label": "نام نمایشی",
    "phone_label": "شماره تلفن",
    "name_placeholder": "مثلاً Player_01",
    "phone_placeholder": "شماره تماس خود را وارد کن",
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
    {"name": "پوچ", "weight": 55}, {"name": "۵۰۰ CP", "weight": 20},
    {"name": "اسکین ویژه", "weight": 12}, {"name": "بتل پس", "weight": 8},
    {"name": "اپراتور ویژه", "weight": 5},
]

def log_event(event, **details):
    safe = " | ".join(f"{key}={value}" for key, value in details.items())
    logger.info("EVENT=%s%s", event, f" | {safe}" if safe else "")

def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con

def init_db():
    # On first hosted startup, seed the persistent volume with the supplied DB
    # so the existing site text and prize configuration are retained.
    if not os.path.exists(DB_PATH):
        seed_db = os.path.join(APP_DIR, "contest.db")
        os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
        if os.path.abspath(seed_db) != os.path.abspath(DB_PATH) and os.path.isfile(seed_db):
            shutil.copy2(seed_db, DB_PATH)
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("""CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT, display_name TEXT NOT NULL,
            phone_hash TEXT NOT NULL UNIQUE, phone_masked TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))""")
        con.execute("""CREATE TABLE IF NOT EXISTS spins (
            id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL UNIQUE,
            prize_name TEXT NOT NULL, spin_number INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(participant_id) REFERENCES participants(id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS prizes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            weight INTEGER NOT NULL CHECK(weight >= 0), active INTEGER NOT NULL DEFAULT 1)""")
        if con.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0:
            con.executemany("INSERT INTO settings(key,value) VALUES(?,?)", DEFAULT_SETTINGS.items())
        if con.execute("SELECT COUNT(*) FROM prizes").fetchone()[0] == 0:
            con.executemany("INSERT INTO prizes(name,weight) VALUES(?,?)",
                            [(p["name"], p["weight"]) for p in DEFAULT_PRIZES])
    log_event("DATABASE_READY", database=DB_PATH)

def get_settings():
    with db() as con:
        values = dict(DEFAULT_SETTINGS)
        values.update({r["key"]: r["value"] for r in con.execute("SELECT key,value FROM settings")})
        return values

def phone_digest(phone):
    digits = re.sub(r"\D", "", phone)
    return hashlib.sha256((PHONE_SALT + ":" + digits).encode()).hexdigest(), digits

def masked_phone(digits):
    return digits[:3] + "****" + digits[-3:] if len(digits) >= 7 else "*" * len(digits)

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
            participant = con.execute("SELECT * FROM participants WHERE id=?", (session["participant_id"],)).fetchone()
        if not participant:
            session.pop("participant_id", None)
    result = None
    if participant:
        with db() as con:
            result = con.execute("SELECT * FROM spins WHERE participant_id=?", (participant["id"],)).fetchone()
    return render_template("index.html", participant=participant, result=result)

@app.post("/register")
def register():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    name = request.form.get("display_name", "").strip()[:40]
    phone = request.form.get("phone", "").strip()
    digest, digits = phone_digest(phone)
    if len(digits) < 8 or len(digits) > 15:
        log_event("REGISTRATION_REJECTED", reason="invalid_phone_length")
        flash("شماره تماس معتبر نیست. فقط عدد وارد کن.", "error")
        return redirect(url_for("index"))
    if not name:
        log_event("REGISTRATION_REJECTED", reason="empty_name")
        flash("لطفاً نام نمایشی را وارد کن.", "error")
        return redirect(url_for("index"))
    try:
        with db() as con:
            con.execute("INSERT INTO participants(display_name,phone_hash,phone_masked) VALUES(?,?,?)",
                        (name, digest, masked_phone(digits)))
            pid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        session["participant_id"] = pid
        log_event("USER_REGISTERED", participant_id=pid, display_name=name, phone=masked_phone(digits), status="pending")
        flash(get_settings()["waiting_text"], "success")
    except sqlite3.IntegrityError:
        log_event("REGISTRATION_DUPLICATE", phone=masked_phone(digits))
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
            if con.execute("SELECT 1 FROM spins WHERE participant_id=?", (pid,)).fetchone():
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
            con.execute("INSERT INTO spins(participant_id,prize_name,spin_number) VALUES(?,?,?)", (pid, prize_name, spin_number))
            con.commit()
        log_event("SPIN_COMPLETED", participant_id=pid, display_name=participant["display_name"],
                  spin_number=spin_number, prize=prize_name)
        return jsonify(ok=True, prize=prize_name, spin_number=spin_number, empty=(prize_name.strip().lower() == "پوچ"))
    except sqlite3.IntegrityError:
        log_event("SPIN_DUPLICATE_BLOCKED", participant_id=pid)
        return jsonify(ok=False, message="برای این شرکت‌کننده قبلاً نتیجه ثبت شده است."), 409

@app.get("/admin")
@admin_required
def admin():
    with db() as con:
        participants = con.execute("""SELECT p.*, s.prize_name, s.spin_number FROM participants p
            LEFT JOIN spins s ON s.participant_id=p.id ORDER BY p.id DESC LIMIT 300""").fetchall()
        prizes = con.execute("SELECT * FROM prizes ORDER BY id").fetchall()
        total_spins = con.execute("SELECT COUNT(*) FROM spins").fetchone()[0]
        total_users = con.execute("SELECT COUNT(*) FROM participants").fetchone()[0]
    return render_template("admin.html", participants=participants, prizes=prizes,
                           total_spins=total_spins, total_users=total_users)

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if request.form.get("csrf") != session.get("_csrf"):
            abort(400)
        if secrets.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD):
            session.clear()
            session["is_admin"] = True
            csrf_token()
            log_event("ADMIN_LOGIN", ip=request.headers.get("X-Forwarded-For", request.remote_addr))
            return redirect(url_for("admin"))
        log_event("ADMIN_LOGIN_FAILED", ip=request.headers.get("X-Forwarded-For", request.remote_addr))
        flash("رمز عبور نادرست است.", "error")
    return render_template("login.html")

@app.post("/admin/logout")
@admin_required
def admin_logout():
    log_event("ADMIN_LOGOUT")
    session.clear()
    return redirect(url_for("admin_login"))

@app.post("/admin/approve/<int:pid>")
@admin_required
def approve(pid):
    with db() as con:
        cur = con.execute("UPDATE participants SET status='approved' WHERE id=? AND status='pending'", (pid,))
        row = con.execute("SELECT display_name FROM participants WHERE id=?", (pid,)).fetchone()
    if cur.rowcount:
        log_event("USER_APPROVED", participant_id=pid, display_name=row["display_name"])
        flash("شرکت‌کننده تأیید شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/reject/<int:pid>")
@admin_required
def reject(pid):
    with db() as con:
        cur = con.execute("UPDATE participants SET status='rejected' WHERE id=? AND status='pending' AND id NOT IN (SELECT participant_id FROM spins)", (pid,))
        row = con.execute("SELECT display_name FROM participants WHERE id=?", (pid,)).fetchone()
    if cur.rowcount:
        log_event("USER_REJECTED", participant_id=pid, display_name=row["display_name"])
        flash("درخواست شرکت‌کننده رد شد.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/settings")
@admin_required
def save_settings():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    with db() as con:
        for key in DEFAULT_SETTINGS:
            value = request.form.get(key, DEFAULT_SETTINGS[key]).strip()[:500]
            con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    log_event("SETTINGS_UPDATED", fields=len(DEFAULT_SETTINGS))
    flash("متن‌ها و تنظیمات ذخیره شدند.", "success")
    return redirect(url_for("admin"))

@app.post("/admin/prizes")
@admin_required
def save_prizes():
    if request.form.get("csrf") != session.get("_csrf"):
        abort(400)
    parsed = []
    for line in request.form.get("prizes_text", "").splitlines():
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
    if not parsed or not any(weight > 0 for _, weight in parsed):
        flash("حداقل یک جایزه با احتمال بیشتر از صفر لازم است.", "error")
        return redirect(url_for("admin"))
    with db() as con:
        con.execute("DELETE FROM prizes")
        con.executemany("INSERT INTO prizes(name,weight,active) VALUES(?,?,1)", parsed)
    log_event("PRIZES_UPDATED", prize_count=len(parsed))
    flash("فهرست جایزه‌ها ذخیره شد. احتمال‌ها نسبت به مجموع وزن‌ها محاسبه می‌شوند.", "success")
    return redirect(url_for("admin"))

@app.get("/health")
def health():
    return {"status": "ok"}

# Render/Gunicorn imports this module, so initialize the database at import time too.
init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)

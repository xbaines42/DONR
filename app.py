import os
from functools import wraps
from datetime import date

import mysql.connector
from mysql.connector import Error
from dotenv import load_dotenv
from flask import Flask, flash, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash, check_password_hash

load_dotenv()
app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "dev-only-change-me")


def get_db():
    """Create a fresh MySQL connection for the current request."""
    try:
        return mysql.connector.connect(
            host=os.getenv("DB_HOST", "127.0.0.1"),
            port=int(os.getenv("DB_PORT", "3306")),
            user=os.getenv("DB_USER", "donr_app"),
            password=os.getenv("DB_PASSWORD", ""),
            database=os.getenv("DB_NAME", "donr"),
            autocommit=False,
        )
    except Error as exc:
        raise RuntimeError("Could not connect to MySQL. Check that MySQL is running and your .env DB settings match.") from exc


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("user_id"):
                flash("Please log in to continue.", "warning")
                return redirect(url_for("login"))
            if session.get("role") not in roles:
                flash("That feature is available to a different account type.", "warning")
                return redirect(url_for("dashboard"))
            return view(*args, **kwargs)
        return wrapped
    return decorator


def query_all(sql, params=()):
    conn = get_db(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute(sql, params); return cur.fetchall()
    finally:
        cur.close(); conn.close()


def query_one(sql, params=()):
    rows = query_all(sql, params)
    return rows[0] if rows else None


def execute(sql, params=()):
    conn = get_db(); cur = conn.cursor()
    try:
        cur.execute(sql, params); conn.commit(); return cur.lastrowid
    except Exception:
        conn.rollback(); raise
    finally:
        cur.close(); conn.close()


@app.errorhandler(RuntimeError)
def database_error(error):
    return render_template("error.html", message=str(error)), 503


@app.route("/")
def home():
    opportunities = query_all("""SELECT o.*, u.organization_name, u.name AS org_contact,
        (SELECT COUNT(*) FROM volunteer_signups s WHERE s.opportunity_id=o.id AND s.status!='cancelled') AS signup_count
        FROM opportunities o JOIN users u ON u.id=o.organization_id
        WHERE o.event_date IS NULL OR o.event_date >= CURDATE()
        ORDER BY o.event_date IS NULL, o.event_date LIMIT 3""")
    donations = query_all("""SELECT d.*, u.organization_name FROM donation_listings d
        JOIN users u ON u.id=d.organization_id WHERE d.status!='fulfilled' ORDER BY d.created_at DESC LIMIT 3""")
    return render_template("home.html", opportunities=opportunities, donations=donations)


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "donor")
        org_name = request.form.get("organization_name", "").strip() or None
        if not name or not email or len(password) < 8 or role not in ("volunteer", "donor", "organization"):
            flash("Enter your name and email, choose an account type, and use a password of at least 8 characters.", "danger")
            return render_template("signup.html")
        if role == "organization" and not org_name:
            flash("Please enter your organization name.", "danger")
            return render_template("signup.html")
        try:
            user_id = execute("INSERT INTO users (name,email,password_hash,role,organization_name) VALUES (%s,%s,%s,%s,%s)",
                (name, email, generate_password_hash(password), role, org_name))
            session.clear(); session.update(user_id=user_id, name=name, email=email, role=role)
            flash("Your DONR account has been created.", "success")
            return redirect(url_for("dashboard"))
        except mysql.connector.IntegrityError:
            flash("That email is already registered. Please log in instead.", "warning")
        except RuntimeError as exc:
            flash(str(exc), "danger")
    return render_template("signup.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        try:
            user = query_one("SELECT * FROM users WHERE email=%s", (email,))
            if user and check_password_hash(user["password_hash"], password):
                session.clear(); session.update(user_id=user["id"], name=user["name"], email=user["email"], role=user["role"])
                flash("Welcome back!", "success")
                return redirect(url_for("dashboard"))
            flash("Email or password is incorrect.", "danger")
        except RuntimeError as exc:
            flash(str(exc), "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear(); flash("You have been logged out.", "success"); return redirect(url_for("home"))


@app.route("/dashboard")
@login_required
def dashboard():
    role = session["role"]; uid = session["user_id"]
    if role == "organization":
        opportunities = query_all("SELECT o.*, (SELECT COUNT(*) FROM volunteer_signups s WHERE s.opportunity_id=o.id AND s.status!='cancelled') signup_count FROM opportunities o WHERE organization_id=%s ORDER BY created_at DESC", (uid,))
        donations = query_all("SELECT * FROM donation_listings WHERE organization_id=%s ORDER BY created_at DESC", (uid,))
        pledges = query_all("SELECT r.*, d.title AS listing_title, u.name AS donor_name FROM donation_records r JOIN donation_listings d ON d.id=r.listing_id JOIN users u ON u.id=r.donor_id WHERE d.organization_id=%s ORDER BY r.pledged_at DESC", (uid,))
        volunteer_rows = query_all("SELECT s.id,s.status,s.hours_completed,v.name AS volunteer_name,v.email,o.title AS opportunity_title,o.event_date FROM volunteer_signups s JOIN users v ON v.id=s.volunteer_id JOIN opportunities o ON o.id=s.opportunity_id WHERE o.organization_id=%s AND s.status!='cancelled' ORDER BY o.event_date", (uid,))
        return render_template("org_dashboard.html", opportunities=opportunities, donations=donations, pledges=pledges, volunteer_rows=volunteer_rows)
    if role == "volunteer":
        signups = query_all("SELECT s.*, o.title,o.location,o.event_date,o.hours AS expected_hours FROM volunteer_signups s JOIN opportunities o ON o.id=s.opportunity_id WHERE s.volunteer_id=%s ORDER BY o.event_date", (uid,))
        total_hours = query_one("SELECT COALESCE(SUM(hours_completed),0) total FROM volunteer_signups WHERE volunteer_id=%s AND status='attended'", (uid,))["total"]
        return render_template("volunteer_dashboard.html", signups=signups, total_hours=total_hours)
    pledges = query_all("SELECT r.*, d.title AS listing_title, d.category, d.location FROM donation_records r JOIN donation_listings d ON d.id=r.listing_id WHERE r.donor_id=%s ORDER BY r.pledged_at DESC", (uid,))
    return render_template("donor_dashboard.html", pledges=pledges)


@app.route("/opportunities")
def opportunities():
    category = request.args.get("category", "").strip()
    search = request.args.get("q", "").strip()
    sql = "SELECT o.*, u.organization_name, (SELECT COUNT(*) FROM volunteer_signups s WHERE s.opportunity_id=o.id AND s.status!='cancelled') signup_count FROM opportunities o JOIN users u ON u.id=o.organization_id WHERE (o.event_date IS NULL OR o.event_date >= CURDATE())"
    params=[]
    if category: sql += " AND o.category=%s"; params.append(category)
    if search: sql += " AND (o.title LIKE %s OR o.description LIKE %s OR o.location LIKE %s)"; params.extend([f"%{search}%"]*3)
    sql += " ORDER BY o.event_date IS NULL,o.event_date"
    return render_template("opportunities.html", opportunities=query_all(sql, tuple(params)), category=category, q=search)


@app.route("/opportunities/new", methods=["GET","POST"])
@role_required("organization")
def new_opportunity():
    if request.method == "POST":
        title=request.form.get("title","").strip(); description=request.form.get("description","").strip()
        category=request.form.get("category","Community"); location=request.form.get("location","").strip()
        event_date=request.form.get("event_date") or None; hours=request.form.get("hours",0); capacity=request.form.get("capacity",25)
        if not title or not description or not location:
            flash("Title, description, and location are required.","danger")
        else:
            execute("INSERT INTO opportunities (organization_id,title,description,category,location,event_date,hours,capacity) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", (session["user_id"],title,description,category,location,event_date,hours,capacity))
            flash("Volunteer opportunity published.","success"); return redirect(url_for("dashboard"))
    return render_template("opportunity_form.html")


@app.route("/opportunities/<int:oid>/signup", methods=["POST"])
@role_required("volunteer")
def signup_opportunity(oid):
    try:
        execute("INSERT INTO volunteer_signups (opportunity_id,volunteer_id) VALUES (%s,%s)", (oid,session["user_id"]))
        flash("You are registered for this opportunity.","success")
    except mysql.connector.IntegrityError:
        flash("You are already registered for this opportunity.","warning")
    return redirect(request.referrer or url_for("opportunities"))


@app.route("/volunteer-signups/<int:sid>/cancel", methods=["POST"])
@role_required("volunteer")
def cancel_signup(sid):
    execute("UPDATE volunteer_signups SET status='cancelled' WHERE id=%s AND volunteer_id=%s", (sid,session["user_id"]))
    flash("Registration cancelled.","success"); return redirect(url_for("dashboard"))


@app.route("/volunteer-signups/<int:sid>/hours", methods=["POST"])
@role_required("organization")
def record_hours(sid):
    hours=request.form.get("hours", "0")
    execute("UPDATE volunteer_signups s JOIN opportunities o ON o.id=s.opportunity_id SET s.status='attended',s.hours_completed=%s WHERE s.id=%s AND o.organization_id=%s", (hours,sid,session["user_id"]))
    flash("Attendance and volunteer hours updated.","success"); return redirect(url_for("dashboard"))


@app.route("/donations")
def donations():
    category=request.args.get("category","").strip(); q=request.args.get("q","").strip()
    sql="SELECT d.*,u.organization_name FROM donation_listings d JOIN users u ON u.id=d.organization_id WHERE d.status!='fulfilled'"; params=[]
    if category: sql += " AND d.category=%s"; params.append(category)
    if q: sql += " AND (d.title LIKE %s OR d.description LIKE %s OR d.location LIKE %s)"; params.extend([f"%{q}%"]*3)
    sql += " ORDER BY d.created_at DESC"
    return render_template("donations.html", donations=query_all(sql,tuple(params)),category=category,q=q)


@app.route("/donations/new", methods=["GET","POST"])
@role_required("organization")
def new_donation():
    if request.method=="POST":
        title=request.form.get("title","").strip(); description=request.form.get("description","").strip(); category=request.form.get("category","Other"); quantity=request.form.get("quantity","").strip(); location=request.form.get("location","").strip()
        if not all([title,description,quantity,location]): flash("Please complete all required fields.","danger")
        else:
            execute("INSERT INTO donation_listings (organization_id,title,description,category,quantity,location) VALUES (%s,%s,%s,%s,%s,%s)",(session["user_id"],title,description,category,quantity,location))
            flash("Donation need published.","success"); return redirect(url_for("dashboard"))
    return render_template("donation_form.html")


@app.route("/donations/<int:did>/pledge", methods=["POST"])
@role_required("donor")
def pledge(did):
    amount=request.form.get("amount_or_quantity","").strip(); message=request.form.get("message","").strip()
    if not amount: flash("Enter the amount or quantity you can donate.","danger")
    else:
        execute("INSERT INTO donation_records (listing_id,donor_id,amount_or_quantity,message) VALUES (%s,%s,%s,%s)",(did,session["user_id"],amount,message or None))
        flash("Your donation pledge has been recorded.","success")
    return redirect(request.referrer or url_for("donations"))


@app.route("/pledges/<int:rid>/status", methods=["POST"])
@role_required("organization")
def pledge_status(rid):
    status=request.form.get("status","pledged")
    if status not in ("pledged","received","cancelled"): status="pledged"
    execute("UPDATE donation_records r JOIN donation_listings d ON d.id=r.listing_id SET r.status=%s WHERE r.id=%s AND d.organization_id=%s",(status,rid,session["user_id"]))
    flash("Pledge status updated.","success"); return redirect(url_for("dashboard"))



@app.route("/reports")
@role_required("organization")
def reports():
    uid = session["user_id"]

    totals = query_one("""
        SELECT COUNT(r.id) AS listing_count,
        COALESCE(SUM(r.status='received'), 0) AS received_count,
        COALESCE(SUM(r.status='pledged'), 0) AS pledged_count
        FROM donation_records r
        JOIN donation_listings d ON d.id=r.listing_id
        WHERE d.organization_id=%s
    """, (uid,))

    hours = query_one("""
        SELECT COALESCE(SUM(s.hours_completed), 0) AS hours_total,
        COUNT(*) AS volunteer_count
        FROM volunteer_signups s
        JOIN opportunities o ON o.id=s.opportunity_id
        WHERE o.organization_id=%s
        AND s.status='attended'
    """, (uid,))

    by_category = query_all("""
        SELECT d.category, COUNT(r.id) AS pledges
        FROM donation_listings d
        LEFT JOIN donation_records r ON r.listing_id=d.id
        WHERE d.organization_id=%s
        GROUP BY d.category
    """, (uid,))

    return render_template(
        "reports.html",
        totals=totals,
        hours=hours,
        by_category=by_category
    )

@app.route("/recommendations")
@login_required
def recommendations():
    """Transparent local recommendation engine; no external AI service/API key required."""
    if session["role"] not in ("volunteer","donor"):
        flash("Recommendations are available to volunteer and donor accounts.","info"); return redirect(url_for("dashboard"))
    kind=request.args.get("kind", "donations" if session.get("role") == "donor" else "opportunities")
    if kind=="donations" and session["role"]=="donor":
        rows=query_all("SELECT d.*,u.organization_name FROM donation_listings d JOIN users u ON u.id=d.organization_id WHERE d.status!='fulfilled'")
        history=query_all("SELECT d.category FROM donation_records r JOIN donation_listings d ON d.id=r.listing_id WHERE r.donor_id=%s",(session["user_id"],))
        preferred={r["category"] for r in history}
        for row in rows:
            row["score"]=3*(row["category"] in preferred)+2*(row["category"] in ("Food","Clothing"))+1
            row["reason"]="Based on categories you have supported" if row["category"] in preferred else "Popular community need in a supported category"
        rows.sort(key=lambda r:r["score"],reverse=True)
        return render_template("recommendations.html",items=rows,kind="donations")
    rows=query_all("SELECT o.*,u.organization_name FROM opportunities o JOIN users u ON u.id=o.organization_id WHERE o.event_date IS NULL OR o.event_date>=CURDATE()")
    history=query_all("SELECT o.category FROM volunteer_signups s JOIN opportunities o ON o.id=s.opportunity_id WHERE s.volunteer_id=%s",(session["user_id"],))
    preferred={r["category"] for r in history}
    for row in rows:
        row["score"]=4*(row["category"] in preferred)+2*(row["category"] in ("Food","Clothing","Community"))+1
        row["reason"]="Matches an opportunity category you have engaged with" if row["category"] in preferred else "Community opportunity with an accessible category match"
    rows.sort(key=lambda r:r["score"],reverse=True)
    return render_template("recommendations.html",items=rows,kind="opportunities")


@app.route("/health")
def health():
    try:
        query_one("SELECT 1 AS ok")
        return {"status":"ok","database":"connected"}
    except RuntimeError as exc:
        return {"status":"error","message":str(exc)},503


if __name__ == "__main__":
    app.run(debug=True)


import os, io, csv, sqlite3
from datetime import datetime, date
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("DATABASE_PATH", os.path.join(BASE, "billing.db"))

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-production-secret")

def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def init_db():
    con = db()
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password TEXT
    );
    CREATE TABLE IF NOT EXISTS settings(
      id INTEGER PRIMARY KEY CHECK(id=1), business_name TEXT DEFAULT 'My Business',
      address TEXT DEFAULT '', mobile TEXT DEFAULT '', email TEXT DEFAULT '',
      gstin TEXT DEFAULT '', upi TEXT DEFAULT '', invoice_prefix TEXT DEFAULT 'INV',
      default_gst REAL DEFAULT 0, advance_discount REAL DEFAULT 2, terms TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS customers(
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, mobile TEXT, whatsapp TEXT,
      email TEXT, address TEXT, gstin TEXT, notes TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS products(
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, code TEXT, description TEXT,
      unit TEXT DEFAULT 'Nos', price REAL DEFAULT 0, gst REAL DEFAULT 0, hsn TEXT
    );
    CREATE TABLE IF NOT EXISTS invoices(
      id INTEGER PRIMARY KEY AUTOINCREMENT, number TEXT UNIQUE NOT NULL, customer_id INTEGER NOT NULL,
      invoice_date TEXT NOT NULL, subtotal REAL DEFAULT 0, discount REAL DEFAULT 0, gst REAL DEFAULT 0,
      total REAL DEFAULT 0, paid REAL DEFAULT 0, advance_discount REAL DEFAULT 0,
      status TEXT DEFAULT 'Pending', notes TEXT, FOREIGN KEY(customer_id) REFERENCES customers(id)
    );
    CREATE TABLE IF NOT EXISTS invoice_items(
      id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER NOT NULL, product_id INTEGER,
      name TEXT NOT NULL, qty REAL DEFAULT 1, rate REAL DEFAULT 0, discount REAL DEFAULT 0,
      gst REAL DEFAULT 0, amount REAL DEFAULT 0, FOREIGN KEY(invoice_id) REFERENCES invoices(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS payments(
      id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER NOT NULL, customer_id INTEGER NOT NULL,
      payment_date TEXT NOT NULL, amount REAL NOT NULL, method TEXT, reference TEXT, notes TEXT,
      FOREIGN KEY(invoice_id) REFERENCES invoices(id), FOREIGN KEY(customer_id) REFERENCES customers(id)
    );
    """)
    if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        con.execute("INSERT INTO users(username,password) VALUES(?,?)",
                    ("admin", generate_password_hash("admin123")))
    if not con.execute("SELECT 1 FROM settings WHERE id=1").fetchone():
        con.execute("INSERT INTO settings(id) VALUES(1)")
    con.commit(); con.close()

def login_required(f):
    @wraps(f)
    def w(*a, **kw):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*a, **kw)
    return w

@app.template_filter("n2br")
def n2br(s):
    return (s or "").replace("\r\n","\n").replace("\r","\n").replace("\n","<br>")

def settings():
    return db().execute("SELECT * FROM settings WHERE id=1").fetchone()

@app.context_processor
def ctx():
    return {"settings": settings()}

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method=="POST":
        u=request.form.get("username",""); p=request.form.get("password","")
        con=db(); user=con.execute("SELECT * FROM users WHERE username=?",(u,)).fetchone(); con.close()
        if user and check_password_hash(user["password"],p):
            session["user_id"]=user["id"]; session["username"]=user["username"]
            return redirect(url_for("dashboard"))
        flash("Invalid username or password","danger")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear(); return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    con=db()
    stats={
      "customers": con.execute("SELECT COUNT(*) c FROM customers").fetchone()["c"],
      "invoices": con.execute("SELECT COUNT(*) c FROM invoices").fetchone()["c"],
      "sales": con.execute("SELECT COALESCE(SUM(total),0) x FROM invoices").fetchone()["x"],
      "outstanding": con.execute("SELECT COALESCE(SUM(total-paid),0) x FROM invoices").fetchone()["x"],
      "collections": con.execute("SELECT COALESCE(SUM(amount),0) x FROM payments WHERE substr(payment_date,1,7)=?",(date.today().strftime("%Y-%m"),)).fetchone()["x"]
    }
    recent=con.execute("""SELECT i.*,c.name customer FROM invoices i JOIN customers c ON c.id=i.customer_id
                          ORDER BY i.id DESC LIMIT 8""").fetchall()
    con.close()
    return render_template("dashboard.html",stats=stats,recent=recent)

@app.route("/customers", methods=["GET","POST"])
@login_required
def customers():
    con=db()
    if request.method=="POST":
        con.execute("""INSERT INTO customers(name,mobile,whatsapp,email,address,gstin,notes)
                       VALUES(?,?,?,?,?,?,?)""", tuple(request.form.get(x,"") for x in
                       ["name","mobile","whatsapp","email","address","gstin","notes"]))
        con.commit(); flash("Customer added","success")
    rows=con.execute("SELECT * FROM customers ORDER BY id DESC").fetchall(); con.close()
    return render_template("customers.html", customers=rows)

@app.route("/customers/<int:id>/delete", methods=["POST"])
@login_required
def delete_customer(id):
    con=db(); con.execute("DELETE FROM customers WHERE id=?",(id,)); con.commit(); con.close()
    flash("Customer deleted","success"); return redirect(url_for("customers"))

@app.route("/products", methods=["GET","POST"])
@login_required
def products():
    con=db()
    if request.method=="POST":
        con.execute("""INSERT INTO products(name,code,description,unit,price,gst,hsn)
                       VALUES(?,?,?,?,?,?,?)""",
                    (request.form["name"],request.form.get("code",""),request.form.get("description",""),
                     request.form.get("unit","Nos"),float(request.form.get("price") or 0),
                     float(request.form.get("gst") or 0),request.form.get("hsn","")))
        con.commit(); flash("Product added","success")
    rows=con.execute("SELECT * FROM products ORDER BY id DESC").fetchall(); con.close()
    return render_template("products.html",products=rows)

@app.route("/invoice/new", methods=["GET","POST"])
@login_required
def new_invoice():
    con=db()
    customers=con.execute("SELECT * FROM customers ORDER BY name").fetchall()
    products=con.execute("SELECT * FROM products ORDER BY name").fetchall()
    if request.method=="POST":
        customer_id=int(request.form["customer_id"])
        data=json.loads(request.form.get("items_json","[]"))
        advance=1 if request.form.get("advance") else 0
        s=0; g=0
        for it in data:
            base=float(it["qty"])*float(it["rate"])-float(it.get("discount",0))
            s += base; g += base*float(it.get("gst",0))/100
        disc = s*float(settings()["advance_discount"])/100 if advance else 0
        total=max(0,s-disc+g)
        prefix=settings()["invoice_prefix"] or "INV"
        n=con.execute("SELECT COUNT(*) c FROM invoices").fetchone()["c"]+1
        number=f"{prefix}-{n:04d}"
        cur=con.execute("""INSERT INTO invoices(number,customer_id,invoice_date,subtotal,discount,gst,total,
                         paid,advance_discount,status,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (number,customer_id,request.form.get("invoice_date") or date.today().isoformat(),
                         s,0,g,total,0,disc,"Pending",request.form.get("notes","")))
        iid=cur.lastrowid
        for it in data:
            base=float(it["qty"])*float(it["rate"])-float(it.get("discount",0))
            con.execute("""INSERT INTO invoice_items(invoice_id,product_id,name,qty,rate,discount,gst,amount)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (iid,it.get("product_id"),it["name"],it["qty"],it["rate"],it.get("discount",0),
                         it.get("gst",0),base+base*float(it.get("gst",0))/100))
        con.commit(); con.close()
        return redirect(url_for("view_invoice",id=iid))
    con.close()
    return render_template("create_invoice.html",customers=customers,products=products)

@app.route("/invoices")
@login_required
def invoices():
    con=db(); rows=con.execute("""SELECT i.*,c.name customer FROM invoices i JOIN customers c ON c.id=i.customer_id
                                  ORDER BY i.id DESC""").fetchall(); con.close()
    return render_template("invoices.html", invoices=rows)

@app.route("/invoice/<int:id>")
@login_required
def view_invoice(id):
    con=db()
    inv=con.execute("""SELECT i.*,c.name customer,c.mobile,c.whatsapp,c.email,c.address,c.gstin customer_gstin
                       FROM invoices i JOIN customers c ON c.id=i.customer_id WHERE i.id=?""",(id,)).fetchone()
    items=con.execute("SELECT * FROM invoice_items WHERE invoice_id=?",(id,)).fetchall()
    pays=con.execute("SELECT * FROM payments WHERE invoice_id=? ORDER BY id DESC",(id,)).fetchall()
    con.close()
    if not inv: return render_template("404.html"),404
    return render_template("view_invoice.html",invoice=inv,items=items,payments=pays,balance=inv["total"]-inv["paid"])

@app.route("/payment", methods=["POST"])
@login_required
def payment():
    iid=int(request.form["invoice_id"]); amount=float(request.form["amount"])
    con=db(); inv=con.execute("SELECT * FROM invoices WHERE id=?",(iid,)).fetchone()
    if not inv: con.close(); flash("Invoice not found","danger"); return redirect(url_for("invoices"))
    amount=min(amount,max(0,inv["total"]-inv["paid"]))
    con.execute("""INSERT INTO payments(invoice_id,customer_id,payment_date,amount,method,reference,notes)
                   VALUES(?,?,?,?,?,?,?)""",
                (iid,inv["customer_id"],request.form.get("payment_date") or date.today().isoformat(),
                 amount,request.form.get("method","Cash"),request.form.get("reference",""),request.form.get("notes","")))
    paid=inv["paid"]+amount
    status="Paid" if paid>=inv["total"] else "Partially Paid"
    con.execute("UPDATE invoices SET paid=?,status=? WHERE id=?",(paid,status,iid))
    con.commit(); con.close(); flash("Payment recorded","success")
    return redirect(url_for("view_invoice",id=iid))

@app.route("/reports")
@login_required
def reports():
    start=request.args.get("start",""); end=request.args.get("end","")
    con=db()
    q="SELECT i.*,c.name customer FROM invoices i JOIN customers c ON c.id=i.customer_id WHERE 1=1"
    args=[]
    if start: q+=" AND i.invoice_date>=?"; args.append(start)
    if end: q+=" AND i.invoice_date<=?"; args.append(end)
    rows=con.execute(q+" ORDER BY i.invoice_date DESC",args).fetchall()
    con.close(); return render_template("reports.html",rows=rows,start=start,end=end)

@app.route("/export.csv")
@login_required
def export_csv():
    con=db(); rows=con.execute("""SELECT i.number,i.invoice_date,c.name customer,i.subtotal,i.discount,i.gst,
                                  i.total,i.paid,(i.total-i.paid) balance,i.status
                                  FROM invoices i JOIN customers c ON c.id=i.customer_id ORDER BY i.id DESC""").fetchall()
    con.close()
    out=io.StringIO(); w=csv.writer(out); w.writerow(rows[0].keys() if rows else ["number","invoice_date","customer","subtotal","discount","gst","total","paid","balance","status"])
    for r in rows: w.writerow(list(r))
    return send_file(io.BytesIO(out.getvalue().encode()),mimetype="text/csv",as_attachment=True,download_name="billing-report.csv")

@app.route("/invoice/<int:id>/pdf")
@login_required
def invoice_pdf(id):
    con=db()
    inv=con.execute("""SELECT i.*,c.name customer,c.mobile,c.address,c.gstin customer_gstin
                       FROM invoices i JOIN customers c ON c.id=i.customer_id WHERE i.id=?""",(id,)).fetchone()
    items=con.execute("SELECT * FROM invoice_items WHERE invoice_id=?",(id,)).fetchall(); con.close()
    if not inv: return "Not found",404
    s=settings(); buf=io.BytesIO(); p=canvas.Canvas(buf,pagesize=A4); y=800
    p.setFont("Helvetica-Bold",16); p.drawString(45,y,s["business_name"]); y-=22
    p.setFont("Helvetica",9); p.drawString(45,y,s["address"] or ""); y-=14
    p.drawString(45,y,f"Mobile: {s['mobile']}   GSTIN: {s['gstin']}"); y-=30
    p.setFont("Helvetica-Bold",14); p.drawString(45,y,"TAX INVOICE"); p.drawRightString(550,y,inv["number"]); y-=25
    p.setFont("Helvetica",10); p.drawString(45,y,f"Bill To: {inv['customer']}"); y-=15
    p.drawString(45,y,inv["address"] or ""); y-=15; p.drawString(45,y,f"Date: {inv['invoice_date']}"); y-=28
    p.drawString(45,y,"Item"); p.drawString(300,y,"Qty"); p.drawString(350,y,"Rate"); p.drawRightString(550,y,"Amount"); y-=15
    for it in items:
        p.drawString(45,y,str(it["name"])[:40]); p.drawString(300,y,str(it["qty"])); p.drawString(350,y,f"{it['rate']:.2f}")
        p.drawRightString(550,y,f"{it['amount']:.2f}"); y-=16
        if y<80: p.showPage(); y=800
    y-=10; p.drawRightString(550,y,f"Subtotal: ₹{inv['subtotal']:.2f}"); y-=16
    p.drawRightString(550,y,f"Advance discount: ₹{inv['advance_discount']:.2f}"); y-=16
    p.drawRightString(550,y,f"GST: ₹{inv['gst']:.2f}"); y-=18
    p.setFont("Helvetica-Bold",11); p.drawRightString(550,y,f"Grand Total: ₹{inv['total']:.2f}"); y-=18
    p.setFont("Helvetica",10); p.drawRightString(550,y,f"Paid: ₹{inv['paid']:.2f}"); y-=18
    p.drawRightString(550,y,f"Balance: ₹{inv['total']-inv['paid']:.2f}")
    p.save(); buf.seek(0)
    return send_file(buf,mimetype="application/pdf",as_attachment=True,download_name=f"{inv['number']}.pdf")

@app.route("/search")
@login_required
def search():
    term=request.args.get("q","").strip()
    con=db()
    customers=con.execute("SELECT * FROM customers WHERE name LIKE ? OR mobile LIKE ?",(f"%{term}%",f"%{term}%")).fetchall()
    invoices=con.execute("""SELECT i.*,c.name customer FROM invoices i JOIN customers c ON c.id=i.customer_id
                            WHERE i.number LIKE ? OR c.name LIKE ? ORDER BY i.id DESC""",(f"%{term}%",f"%{term}%")).fetchall()
    con.close(); return render_template("search.html",term=term,customers=customers,invoices=invoices)

@app.route("/settings", methods=["GET","POST"])
@login_required
def app_settings():
    con=db()
    if request.method=="POST":
        fields=["business_name","address","mobile","email","gstin","upi","invoice_prefix","default_gst","advance_discount","terms"]
        vals=[request.form.get(x,"") for x in fields]
        con.execute("""UPDATE settings SET business_name=?,address=?,mobile=?,email=?,gstin=?,upi=?,
                       invoice_prefix=?,default_gst=?,advance_discount=?,terms=? WHERE id=1""",vals)
        con.commit(); flash("Settings saved","success")
    s=con.execute("SELECT * FROM settings WHERE id=1").fetchone(); con.close()
    return render_template("settings.html",s=s)

@app.route("/backup")
@login_required
def backup():
    return send_file(DB,mimetype="application/octet-stream",as_attachment=True,download_name="billing-backup.db")

@app.errorhandler(404)
def e404(e): return render_template("404.html"),404
@app.errorhandler(500)
def e500(e): return render_template("500.html"),500

init_db()
if __name__=="__main__":
    app.run(host="0.0.0.0",port=int(os.environ.get("PORT",5000)),debug=False)

import os
import sqlite3
import html
from datetime import datetime, timezone
from flask import Flask, request, jsonify, Response
from flask_cors import CORS

DB_PATH = "/data/results.db"
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
app = Flask(__name__)
CORS(app, origins=["*"])

VALID_GRADES = {"A", "B", "C", "D", "F", "?"}


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                grade TEXT NOT NULL,
                country TEXT NOT NULL,
                isp TEXT,
                router TEXT,
                connection_type TEXT,
                bloat_ms INTEGER,
                download_mbps REAL,
                upload_mbps REAL,
                submitted_at TEXT NOT NULL
            )
        """)


def validate_submit(data):
    errors = []
    grade = (data.get("grade") or "").upper()
    if grade not in VALID_GRADES:
        errors.append("Invalid grade")
    country = (data.get("country") or "").strip()
    if not country or len(country) > 100:
        errors.append("Country required (max 100 chars)")
    isp = (data.get("isp") or "").strip()[:200]
    router = (data.get("router") or "").strip()[:200]
    connection_type = (data.get("connection_type") or "").strip()[:50]

    def clamp_num(value, lo, hi, cast):
        if value is None or value == "":
            return None
        try:
            v = cast(value)
            if v < lo or v > hi:
                return None
            return v
        except (ValueError, TypeError):
            return None

    bloat_ms = clamp_num(data.get("bloat_ms"), 0, 100000, int)
    download_mbps = clamp_num(data.get("download_mbps"), 0, 100000, float)
    upload_mbps = clamp_num(data.get("upload_mbps"), 0, 100000, float)
    return errors, grade, country, isp, router, connection_type, bloat_ms, download_mbps, upload_mbps


@app.post("/submit")
def submit():
    data = request.get_json(silent=True) or {}
    errors, grade, country, isp, router, connection_type, bloat_ms, dl, ul = validate_submit(data)
    if errors:
        return jsonify({"error": "; ".join(errors)}), 400
    with get_db() as conn:
        conn.execute(
            "INSERT INTO results (grade, country, isp, router, connection_type, bloat_ms, download_mbps, upload_mbps, submitted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (grade, country, isp, router, connection_type, bloat_ms, dl, ul,
             datetime.now(timezone.utc).isoformat())
        )
    return jsonify({"ok": True}), 201


@app.get("/results")
def results():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, grade, country, isp, router, connection_type, bloat_ms, download_mbps, upload_mbps, submitted_at "
            "FROM results ORDER BY submitted_at DESC LIMIT 500"
        ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/stats")
def stats():
    with get_db() as conn:
        by_country = conn.execute("""
            SELECT country,
                   COUNT(*) as total,
                   AVG(bloat_ms) as avg_bloat_ms,
                   SUM(CASE WHEN grade IN ('A','B') THEN 1 ELSE 0 END) as good_count,
                   SUM(CASE WHEN grade IN ('D','F') THEN 1 ELSE 0 END) as bad_count
            FROM results
            GROUP BY country
            ORDER BY total DESC
        """).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM results").fetchone()[0]
        grade_dist = conn.execute(
            "SELECT grade, COUNT(*) as n FROM results GROUP BY grade ORDER BY grade"
        ).fetchall()
    return jsonify({
        "total_submissions": total,
        "grade_distribution": [dict(r) for r in grade_dist],
        "by_country": [dict(r) for r in by_country],
    })


@app.delete("/results/<int:rid>")
def delete_result(rid):
    if not ADMIN_TOKEN or request.headers.get("X-Admin-Token") != ADMIN_TOKEN:
        return jsonify({"error": "unauthorized"}), 401
    with get_db() as conn:
        cur = conn.execute("DELETE FROM results WHERE id = ?", (rid,))
        deleted = cur.rowcount
    if deleted == 0:
        return jsonify({"error": "not found"}), 404
    return jsonify({"ok": True, "deleted": deleted})


@app.get("/health")
def health():
    return jsonify({"ok": True})


@app.get("/")
def leaderboard():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT country,
                   COUNT(*) as total,
                   ROUND(AVG(bloat_ms)) as avg_bloat,
                   SUM(CASE WHEN grade='A' THEN 1 ELSE 0 END) as a_count,
                   SUM(CASE WHEN grade='B' THEN 1 ELSE 0 END) as b_count,
                   SUM(CASE WHEN grade='C' THEN 1 ELSE 0 END) as c_count,
                   SUM(CASE WHEN grade='D' THEN 1 ELSE 0 END) as d_count,
                   SUM(CASE WHEN grade='F' THEN 1 ELSE 0 END) as f_count
            FROM results
            GROUP BY country
            ORDER BY avg_bloat ASC NULLS LAST
        """).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM results").fetchone()[0]
        recent = conn.execute("""
            SELECT grade, country, isp, router, bloat_ms, submitted_at
            FROM results ORDER BY submitted_at DESC LIMIT 20
        """).fetchall()

    def grade_color(avg):
        if avg is None:
            return "#888"
        if avg < 5: return "#22c55e"
        if avg < 30: return "#84cc16"
        if avg < 60: return "#f59e0b"
        if avg < 200: return "#f97316"
        return "#ef4444"

    rows_html = ""
    for r in rows:
        avg = r["avg_bloat"]
        color = grade_color(avg)
        bar = f'<div style="width:{min(100, int((avg or 0)/3))}%;height:8px;background:{color};border-radius:4px;display:inline-block;margin-left:8px;vertical-align:middle"></div>'
        rows_html += f"""<tr>
            <td>{html.escape(r['country'])}</td>
            <td>{r['total']}</td>
            <td style="color:{color};font-weight:600">{int(avg) if avg is not None else '—'} ms {bar}</td>
            <td>{r['a_count']} A / {r['b_count']} B / {r['c_count']} C / {r['d_count']} D / {r['f_count']} F</td>
        </tr>"""

    recent_html = ""
    for r in recent:
        color = {"A":"#22c55e","B":"#84cc16","C":"#f59e0b","D":"#f97316","F":"#ef4444"}.get(r["grade"],"#888")
        submitted = r["submitted_at"][:10]
        recent_html += f"""<tr>
            <td style="color:{color};font-weight:700">{html.escape(r['grade'])}</td>
            <td>{html.escape(r['country'])}</td>
            <td>{html.escape(r['isp'] or '—')}</td>
            <td>{html.escape(r['router'] or '—')}</td>
            <td>{r['bloat_ms'] if r['bloat_ms'] is not None else '—'} ms</td>
            <td>{submitted}</td>
        </tr>"""

    return Response(f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bufferbloat Leaderboard</title>
<style>
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:32px 24px;max-width:1100px;margin:0 auto}}
  h1{{font-size:1.8rem;margin-bottom:4px}}
  .sub{{color:#94a3b8;margin-bottom:32px;font-size:0.95rem}}
  .sub a{{color:#60a5fa;text-decoration:none}}
  .stat{{display:inline-block;background:#1e293b;border-radius:8px;padding:16px 24px;margin-bottom:32px;margin-right:12px}}
  .stat-n{{font-size:2rem;font-weight:700;color:#60a5fa}}
  .stat-l{{font-size:0.8rem;color:#94a3b8;margin-top:2px}}
  h2{{font-size:1.1rem;margin-bottom:12px;color:#cbd5e1;margin-top:8px}}
  table{{width:100%;border-collapse:collapse;background:#1e293b;border-radius:10px;overflow:hidden;margin-bottom:40px}}
  th{{padding:12px 16px;text-align:left;font-size:0.8rem;text-transform:uppercase;letter-spacing:0.05em;color:#94a3b8;border-bottom:1px solid #334155}}
  td{{padding:12px 16px;font-size:0.9rem;border-bottom:1px solid #1e293b}}
  tr:last-child td{{border-bottom:none}}
  tr:hover td{{background:#263548}}
  footer{{color:#475569;font-size:0.8rem;margin-top:16px;line-height:1.5}}
  footer a{{color:#60a5fa;text-decoration:none}}
</style>
</head>
<body>
<h1>🌍 Bufferbloat Leaderboard</h1>
<p class="sub">Community results from <a href="https://github.com/pretjeuh/bufferbloat">bufferbloat.py</a> — run the tool and submit your grade from the HTML report.</p>

<div>
  <div class="stat"><div class="stat-n">{total}</div><div class="stat-l">Total submissions</div></div>
</div>

<h2>By Country (sorted by average bloat)</h2>
<table>
  <thead><tr><th>Country</th><th>Tests</th><th>Avg bloat</th><th>Grade breakdown</th></tr></thead>
  <tbody>{rows_html or '<tr><td colspan="4" style="color:#64748b;text-align:center;padding:32px">No results yet — be the first!</td></tr>'}</tbody>
</table>

<h2>Recent Submissions</h2>
<table>
  <thead><tr><th>Grade</th><th>Country</th><th>ISP</th><th>Router</th><th>Bloat</th><th>Date</th></tr></thead>
  <tbody>{recent_html or '<tr><td colspan="6" style="color:#64748b;text-align:center;padding:32px">No results yet</td></tr>'}</tbody>
</table>

<footer>
  Data submitted by users via <a href="https://github.com/pretjeuh/bufferbloat">bufferbloat.py</a>.<br>
  Grades: <span style="color:#22c55e">A &lt;5ms</span> · <span style="color:#84cc16">B &lt;30ms</span> · <span style="color:#f59e0b">C &lt;60ms</span> · <span style="color:#f97316">D &lt;200ms</span> · <span style="color:#ef4444">F &gt;200ms</span> bloat under load.
</footer>
</body>
</html>""", mimetype="text/html")


init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)

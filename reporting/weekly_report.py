#!/usr/bin/env python3
"""
E2 weekly report — campaign CC01 (Claude Campaign #1).

Reads the Streak "GC Pipeline" (every E2 lead from task #08 has Origin = CC01),
builds a 7-day report and emails it via Resend.

Env:
  STREAK_API_KEY   Streak API key (Gmail > Streak > Settings > API key)
  RESEND_API_KEY   optional. Without it, inside GitHub Actions the email is relayed through
                   report.gershoncrm.com/api/relay-email using GitHub's OIDC token (no secret needed)
  REPORT_TO        default report@gershonconsulting.com (comma-separated allowed)
  REPORT_FROM      default "GC E2 Weekly <reports@gershon.ai>"
  DAYS             window length, default 7 (the DAYS full days ending yesterday, New York)
  TASK_NUMBER      number in the subject/footer, default 30 (replaces scheduled task #30)
  DRY_RUN=1        write out/e2_weekly.html only, do not send
Standard library only.
"""
import base64
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PIPELINE_KEY = ("agxzfm1haWxmb29nYWVyNwsSDE9yZ2FuaXphdGlvbiIQb2F0dGlhQGdtYWlsLmNvbQwL"
                "EghXb3JrZmxvdxiAgICAwLWbCgw")
ORIGIN_FIELD = "1003"
COUNTRY_FIELD = "1044"
CAMPAIGN = "CC01"
CAMPAIGN_OPTION_KEY = "9230"   # "CC01" in the Origin dropdown (checked 2026-11-04)
DAILY_TARGET = 10
SCHEDULED_STAGE = "5010"      # "3. Scheduled" - calls scheduled = this stage or later

STREAK_KEY = os.environ.get("STREAK_API_KEY", "")
RESEND_KEY = os.environ.get("RESEND_API_KEY", "")
REPORT_TO = [a.strip() for a in os.environ.get("REPORT_TO", "report@gershonconsulting.com").split(",") if a.strip()]
REPORT_FROM = os.environ.get("REPORT_FROM", "GC E2 Weekly <reports@gershon.ai>")
DAYS = int(os.environ.get("DAYS", "7"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
TASK_NUMBER = os.environ.get("TASK_NUMBER", "30")
ET = ZoneInfo("America/New_York")


def streak(path):
    auth = base64.b64encode(f"{STREAK_KEY}:".encode()).decode()
    req = urllib.request.Request(f"https://api.streak.com/api{path}",
                                 headers={"Authorization": f"Basic {auth}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def ts(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc) if ms else None


def collector_health():
    log = Path(__file__).resolve().parent.parent / "data" / "candidates" / "latest.log"
    if not log.exists():
        return "❌ data/candidates/latest.log not found"
    lines = log.read_text(errors="ignore").splitlines()
    total = next((l for l in reversed(lines) if l.startswith("TOTAL")), "TOTAL candidates: ?")
    dates = sorted({w for l in lines for w in l.replace(":", " ").split() if len(w) == 10 and w[4] == "-" and w[7] == "-"})
    newest = dates[-1] if dates else "?"
    try:
        age = (datetime.now(timezone.utc).date() - datetime.strptime(newest, "%Y-%m-%d").date()).days
    except ValueError:
        age = 99
    mark = "✅" if age <= 4 else "❌"
    return f"{mark} Visa-signal collector: newest filing date {newest} ({age} days old). {total}"


def report_period(now):
    """Last DAYS full days ending yesterday (America/New_York), as UTC datetimes.
    Task #30 rule: the 7 days ending yesterday. Returns (start, end, first_day_et)."""
    today_et = now.astimezone(ET).replace(hour=0, minute=0, second=0, microsecond=0)
    start_et = today_et - timedelta(days=DAYS)
    return start_et.astimezone(timezone.utc), today_et.astimezone(timezone.utc), start_et.date()


# Since 2026-11-02 task #08 files CC01 boxes in the "GC Campaigns" pipeline (Origin field 1002,
# option 9212 "CC01"); older CC01 boxes stay in "GC Pipeline" (Origin 1003, option 9230). Both are read,
# as report.gershoncrm.com does. In GC Campaigns, stage 5001 is "1. Contacted" (the intro went out).
GC_CAMPAIGNS_KEY = ("agxzfm1haWxmb29nYWVyPAsSDE9yZ2FuaXphdGlvbiIVZ2Vyc2hvbmNvbnN1bHRpbmcuY29tDAsSCFdvcmtmbG93"
                    "GICAlZSi8K8JDA")
SOURCES = [
    {"pipeline": "GC Pipeline", "origin_field": ORIGIN_FIELD, "option": CAMPAIGN_OPTION_KEY, "country_field": COUNTRY_FIELD,
     "scheduled_stage": SCHEDULED_STAGE, "not_contacted_stage": "5001"},
    {"pipeline": "GC Campaigns", "origin_field": "1002", "option": "9212", "country_field": "1015",
     "scheduled_stage": "5003", "not_contacted_stage": None},
]


def _rows(pipe, boxes, src, comments_fn):
    stage_order = pipe.get("stageOrder") or list((pipe.get("stages") or {}).keys())
    stages = {k: v.get("name", k) for k, v in (pipe.get("stages") or {}).items()}
    origin_opts, country_opts = {}, {}
    for f in pipe.get("fields", []):
        items = (f.get("dropdownSettings") or {}).get("items", [])
        if f.get("key") == src["origin_field"]:
            origin_opts = {str(i["key"]): i["name"] for i in items}
        if f.get("key") == src["country_field"]:
            country_opts = {str(i["key"]): i["name"] for i in items}
    cc_keys = {k for k, n in origin_opts.items() if n.strip().upper() == CAMPAIGN} | {src["option"], CAMPAIGN}
    cc = [b for b in boxes if str((b.get("fields") or {}).get(src["origin_field"], "")) in cc_keys]
    sched_stage = src["scheduled_stage"]
    sched_idx = stage_order.index(sched_stage) if sched_stage in stage_order else None
    rows = []
    for b in cc:
        created = ts(b.get("creationTimestamp"))
        sent = ts(b.get("lastEmailSentTimestamp"))
        recv = ts(b.get("lastEmailReceivedTimestamp"))
        stage = stages.get(b.get("stageKey"), b.get("stageKey"))
        bounced = bool(comments_fn and comments_fn(b))
        replied = bool(recv and created and recv > created and not bounced)
        country = (b.get("fields") or {}).get(src["country_field"], "")
        sk = b.get("stageKey")
        # "Calls scheduled" = CC01 boxes in the scheduled stage or later (task #30 rule)
        is_sched = sched_idx is not None and sk in stage_order and stage_order.index(sk) >= sched_idx
        if sched_idx is None:
            is_sched = "schedul" in str(stage).lower()
        rows.append({
            "name": b.get("name", "?"), "key": b["boxKey"], "stage": stage,
            "stage_key": sk, "created": created, "sent": sent, "recv": recv,
            "replied": replied, "bounced": bounced, "scheduled": is_sched,
            "country": country_opts.get(str(country), str(country or "")),
            "contacted": src["not_contacted_stage"] is None or sk != src["not_contacted_stage"],
            "pipeline": src["pipeline"],
        })
    return rows


def build_report(pipe, boxes, now, health, comments_fn=None, campaigns=None):
    """Pure report builder (no network). Returns dict(kpi, subject, html, text, ...).
    pipe/boxes = GC Pipeline; campaigns = optional (pipe, boxes) of GC Campaigns."""
    start, end, first_day = report_period(now)
    rows = _rows(pipe, boxes, SOURCES[0], comments_fn)
    if campaigns:
        rows += _rows(campaigns[0], campaigns[1], SOURCES[1], comments_fn)

    week = [r for r in rows if r["created"] and start <= r["created"] < end]
    contacted = lambda r: r["contacted"]
    kpi = {
        "new": len(week),
        "intros": sum(1 for r in week if contacted(r)),
        "linkedin_only": sum(1 for r in week if not contacted(r)),
        "replies": sum(1 for r in rows if r["replied"] and start <= r["recv"] < end),
        "scheduled": sum(1 for r in rows if r["scheduled"]),
        "bounces": sum(1 for r in week if r["bounced"]),
    }
    per_day = Counter(r["created"].astimezone(ET).date() for r in week)
    days = [first_day + timedelta(days=i) for i in range(DAYS)]
    by_stage = Counter(r["stage"] for r in rows)
    target = DAILY_TARGET * DAYS
    problems = []
    if health.startswith("❌"):
        problems.append(health)
    if kpi["new"] < target:
        problems.append(f"❌ Objective missed: {kpi['new']} new companies vs {target} ({DAILY_TARGET} a day).")
    zero_days = [d.strftime("%a %d %b") for d in days if per_day[d] == 0]
    if zero_days:
        problems.append("❌ No new company on: " + ", ".join(zero_days) + ".")

    # ---------- HTML ----------
    e = html.escape
    S = "font-family:Arial,sans-serif;color:#12211d"
    def card(label, val, sub=""):
        return (f'<td style="padding:10px;border:1px solid #d8e2de;text-align:center;{S}">'
                f'<div style="font-size:24px;font-weight:bold">{val}</div>'
                f'<div style="font-size:12px;color:#4a5a55">{label}{sub}</div></td>')
    hot = [r for r in rows if r["replied"]]
    def link(r):
        return f'<a href="https://www.streak.com/a/boxes/{e(r["key"])}" style="color:#1f6f5c">{e(r["name"])}</a>'
    tbl = "".join(
        f'<tr><td style="padding:5px;border-bottom:1px solid #eee">{link(r)}</td>'
        f'<td style="padding:5px;border-bottom:1px solid #eee">{e(r["country"])}</td>'
        f'<td style="padding:5px;border-bottom:1px solid #eee">{e(str(r["stage"]))}</td>'
        f'<td style="padding:5px;border-bottom:1px solid #eee">{r["created"].astimezone(ET).strftime("%a %d %b")}</td>'
        f'<td style="padding:5px;border-bottom:1px solid #eee">{"✅ replied" if r["replied"] else ("❌ bounced" if r["bounced"] else ("sent" if contacted(r) else "LinkedIn only"))}</td></tr>'
        for r in sorted(week, key=lambda r: r["created"]))
    daily = "".join(
        f'<td style="padding:6px;border:1px solid #d8e2de;text-align:center;{S}"><div style="font-size:11px">{d.strftime("%a %d")}</div>'
        f'<div style="font-weight:bold;color:{"#1f6f5c" if per_day[d] >= DAILY_TARGET else "#b42318"}">{per_day[d]}</div></td>'
        for d in days)
    hot_html = ("".join(f"<li>{link(r)} — {e(str(r['stage']))}, last reply {r['recv'].astimezone(ET).strftime('%d %b')}</li>" for r in hot)
                or "<li>No replies yet.</li>")
    stage_html = "".join(f"<li>{e(str(k))}: {v}</li>" for k, v in by_stage.most_common())
    problems_html = "".join(f'<li style="color:#b42318">{e(p)}</li>' for p in problems) or "<li>None.</li>"
    last_day = days[-1]
    period = f"{first_day.strftime('%b %d')} – {last_day.strftime('%b %d, %Y')}"
    status = "✅" if kpi["new"] >= target else "❌"
    body = f"""<!DOCTYPE html><html><body style="background:#ffffff;margin:0;padding:16px">
<div style="max-width:680px;margin:auto;{S}">
<h2 style="margin:0 0 4px">E2 weekly report — {period}</h2>
<p style="margin:0 0 14px;color:#4a5a55">Campaign CC01 (Claude Campaign #1) · objective {DAILY_TARGET} new companies a day</p>
<table style="border-collapse:collapse;width:100%"><tr>
{card("new companies", kpi["new"], f" / {target} {status}")}{card("intros sent", kpi["intros"])}{card("replies", kpi["replies"])}
{card("calls scheduled", kpi["scheduled"])}{card("bounces", kpi["bounces"])}{card("LinkedIn only", kpi["linkedin_only"])}
</tr></table>
<h3>New companies per day</h3><table style="border-collapse:collapse"><tr>{daily}</tr></table>
<h3>🔥 Replies (all CC01 leads)</h3><ul>{hot_html}</ul>
<h3>This week's companies</h3>
<table style="border-collapse:collapse;width:100%;font-size:13px"><tr style="background:#eef4f2">
<th style="padding:5px;text-align:left">Company</th><th style="padding:5px;text-align:left">Country</th>
<th style="padding:5px;text-align:left">Stage</th><th style="padding:5px;text-align:left">Added</th><th style="padding:5px;text-align:left">Email</th></tr>
{tbl or '<tr><td colspan="5" style="padding:5px">No new companies this week.</td></tr>'}</table>
<h3>All CC01 leads by stage ({len(rows)} total)</h3><ul>{stage_html or "<li>none</li>"}</ul>
<h3>Problems</h3><ul>{problems_html}</ul>
<h3>Sources</h3><p>{e(health)}</p>
<p style="font-size:11px;color:#4a5a55;margin-top:20px">Task #{e(TASK_NUMBER)} · E2 app (github.com/gershonconsulting/E2, reporting/weekly_report.py) · data: Streak GC Campaigns (CC01 since Nov 2026) + GC Pipeline (older CC01). Replies = an email received on the box after it was created, excluding bounces.</p>
</div></body></html>"""
    text = (f"E2 weekly report — {period}\nNew companies: {kpi['new']} / {target}\nIntros sent: {kpi['intros']}\n"
            f"Replies: {kpi['replies']}\nCalls scheduled: {kpi['scheduled']}\nBounces: {kpi['bounces']}\n"
            f"LinkedIn only: {kpi['linkedin_only']}\n\n" + "\n".join(
                f"- {r['name']} ({r['country']}) — {r['stage']}" for r in sorted(week, key=lambda r: r["created"]))
            + "\n\nProblems:\n" + ("\n".join(problems) or "None") + f"\n\n{health}\n"
            + f"\nTask #{TASK_NUMBER}\n")
    # Subject standard 2026-12-01: TOOL by Gershon.AI - CLIENT - What - Major elements ("⚠ " first on problems)
    warn = "⚠ " if problems else ""
    subject = (f"Campaigns by Gershon.AI - Gershon Consulting - E2 weekly report {now.astimezone(ET).strftime('%b %-d')} - "
               f"{warn}{kpi['new']} new companies · {kpi['intros']} intros · {kpi['replies']} replies")
    idem = f"e2-weekly-{TASK_NUMBER}-{now.astimezone(ET).strftime('%Y-%m-%d')}"
    return {"kpi": kpi, "subject": subject, "html": body, "text": text, "idem": idem,
            "problems": problems, "rows": rows, "week": week}


def bounced_comment(b):
    for path in (f"/v2/boxes/{b['boxKey']}/comments", f"/v1/boxes/{b['boxKey']}/comments"):
        try:
            data = streak(path)
            items = data.get("results", data) if isinstance(data, dict) else data
            return any(str(c.get("message", "")).lower().startswith("bounced") for c in items or [])
        except Exception:
            continue
    return False


def main():
    if not STREAK_KEY:
        sys.exit("STREAK_API_KEY missing")
    now = datetime.now(timezone.utc)
    pipe = streak(f"/v1/pipelines/{PIPELINE_KEY}")
    boxes = streak(f"/v1/pipelines/{PIPELINE_KEY}/boxes")
    cpipe = streak(f"/v1/pipelines/{GC_CAMPAIGNS_KEY}")
    cboxes = streak(f"/v1/pipelines/{GC_CAMPAIGNS_KEY}/boxes")
    r = build_report(pipe, boxes, now, collector_health(), bounced_comment, campaigns=(cpipe, cboxes))
    # RESEND_TAG (workflow input) lets a corrected report go out the same day despite the anti-duplicate key.
    tag = "".join(ch for ch in os.environ.get("RESEND_TAG", "") if ch.isalnum() or ch in "-_")[:40]
    if tag:
        r["idem"] += "-" + tag
    kpi, body, text = r["kpi"], r["html"], r["text"]

    out = Path("out"); out.mkdir(exist_ok=True)
    (out / "e2_weekly.html").write_text(body, encoding="utf-8")
    print(text)
    if DRY_RUN:
        return
    if RESEND_KEY:
        send_resend(r)
    elif os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"):
        send_relay(r)
    else:
        sys.exit("No RESEND_API_KEY and not in GitHub Actions (OIDC): cannot send")


def send_resend(r):
    payload = json.dumps({
        "from": REPORT_FROM, "to": REPORT_TO,
        "subject": r["subject"],
        "html": r["html"], "text": r["text"],
    }).encode()
    req = urllib.request.Request("https://api.resend.com/emails", data=payload, method="POST", headers={
        "Authorization": f"Bearer {RESEND_KEY}", "Content-Type": "application/json",
        "Idempotency-Key": r["idem"]})
    with urllib.request.urlopen(req, timeout=60) as resp:
        print("Resend:", resp.status, resp.read().decode())


RELAY_URL = os.environ.get("RELAY_URL", "https://report.gershoncrm.com/api/relay-email")
RELAY_AUDIENCE = "https://report.gershoncrm.com"
# Cloudflare blocks the default "Python-urllib" user agent (403), so send a named one.
UA = "GershonE2WeeklyReport/1.0 (+https://github.com/gershonconsulting/E2)"


def send_relay(r):
    """Send through Report by Gershon.AI with GitHub's OIDC token (repo + main branch checked there)."""
    treq = urllib.request.Request(
        os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=" + urllib.parse.quote(RELAY_AUDIENCE, safe=""),
        headers={"Authorization": "bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"], "User-Agent": UA})
    with urllib.request.urlopen(treq, timeout=30) as t:
        token = json.load(t)["value"]
    payload = json.dumps({"subject": r["subject"], "html": r["html"], "text": r["text"],
                          "sender_name": REPORT_FROM.split("<")[0].strip() or "GC E2 Weekly",
                          "idempotency_key": r["idem"]}).encode()
    req = urllib.request.Request(RELAY_URL, data=payload, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            print("Relay:", resp.status, resp.read().decode())
    except urllib.error.HTTPError as e:
        sys.exit(f"Relay failed: HTTP {e.code} {e.read().decode(errors='replace')[:500]}")

if __name__ == "__main__":
    main()

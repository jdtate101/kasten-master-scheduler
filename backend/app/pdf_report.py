"""24h schedule → PDF (A4 landscape) using reportlab."""
from __future__ import annotations

import io
import os
from pathlib import Path
from datetime import datetime, timezone

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (Flowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

from . import schedule as S

ACCENT = colors.HexColor("#00b336")      # Veeam green
AMBER = colors.HexColor("#f0a500")
LOGO = Path(os.environ.get("FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend")) / "veeam-logo.jpg"
DARK = colors.HexColor("#0a0d12")
GRID = colors.HexColor("#d0d8e4")
TEXT = colors.HexColor("#1a2433")
TEXT2 = colors.HexColor("#4a6080")
RED = colors.HexColor("#ff3b5c")
PAGE = landscape(A4)
LABEL_W = 200
ROW_H = 17
ROWS_PER_PAGE = 22


def _shift(segs, off):
    out = []
    for s, e in segs:
        out.extend(S._wrap(s + off, e + off))
    return out


def _hex(c, alpha=1.0):
    col = colors.HexColor(c)
    return colors.Color(col.red, col.green, col.blue, alpha=alpha)


class Gantt(Flowable):
    def __init__(self, rows, overlap_spans, conc, off, now_min, width, show_actual=True):
        super().__init__()
        self.rows, self.ospans, self.conc = rows, overlap_spans, conc
        self.off, self.now_min, self.show_actual = off, now_min, show_actual
        self.width = width
        self.height = 34 + 16 + len(rows) * ROW_H + 6

    def wrap(self, *a):
        return self.width, self.height

    def draw(self):
        c = self.canv
        cw = self.width - LABEL_W
        x0 = LABEL_W
        top = self.height
        px = lambda m: x0 + cw * (m / S.DAY)  # noqa: E731

        # axis
        c.setFont("Helvetica-Bold", 7)
        c.setFillColor(TEXT2)
        for h in range(25):
            x = px(h * 60)
            if h < 24:
                c.drawCentredString(x + cw / 48, top - 10, f"{h:02d}")
        # concurrency strip
        y_conc = top - 30
        c.setFont("Helvetica", 6.5)
        c.drawRightString(x0 - 6, y_conc + 3, "CONCURRENT")
        mx = max(self.conc) if self.conc else 0
        conc = self.conc[-(self.off // S.SLOT):] + self.conc[:-(self.off // S.SLOT)] if self.off else self.conc
        for i, n in enumerate(conc):
            if not n:
                continue
            col = colors.HexColor("#9aa8bc") if n == 1 else AMBER if n == 2 else RED
            a = 0.25 + 0.75 * (n / max(mx, 1))
            c.setFillColor(colors.Color(col.red, col.green, col.blue, alpha=a))
            c.rect(px(i * S.SLOT), y_conc, cw / S.SLOTS + 0.2, 12, stroke=0, fill=1)
        # grid
        body_top = top - 34
        body_bot = body_top - len(self.rows) * ROW_H
        for h in range(25):
            x = px(h * 60)
            c.setStrokeColor(GRID if h % 6 else colors.HexColor("#9aa8bc"))
            c.setLineWidth(0.4 if h % 6 else 0.7)
            c.line(x, body_top + 2, x, body_bot)
        # rows
        last_cluster = None
        for i, r in enumerate(self.rows):
            yb = body_top - (i + 1) * ROW_H
            if i % 2 == 0:
                c.setFillColor(colors.HexColor("#f5f7fa"))
                c.rect(0, yb, self.width, ROW_H, stroke=0, fill=1)
            if r["cluster_id"] != last_cluster:
                c.setStrokeColor(colors.HexColor("#9aa8bc"))
                c.setLineWidth(0.6)
                c.line(0, yb + ROW_H, self.width, yb + ROW_H)
                last_cluster = r["cluster_id"]
            c.setFillColor(_hex(r["colour"]))
            c.circle(5, yb + ROW_H / 2, 3, stroke=0, fill=1)
            tag = (r["days"] + (" · ext" if r["source"] == "manual" else
                                (" · policy" if r["source"] == "policy" else "") + f" · {r['policy_count']}p"))
            c.setFont("Helvetica", 6)
            room = LABEL_W - 6 - c.stringWidth(tag, "Helvetica", 6) - 18
            c.setFillColor(TEXT2)
            c.drawRightString(LABEL_W - 6, yb + 6, tag)
            c.setFillColor(TEXT)
            label = f"{r['cluster']} / {r['name']}"
            while label and c.stringWidth(label, "Helvetica-Bold", 7.5) > room:
                label = label[:-2] + "…"
            c.setFont("Helvetica-Bold", 7.5)
            c.drawString(12, yb + 6, label)
            # bars
            segs = _shift(r["segments"], self.off)
            for s, e in segs:
                if r["kind"] == "window":
                    c.setFillColor(_hex(r["colour"], 0.75))
                    c.setStrokeColor(_hex(r["colour"]))
                    c.roundRect(px(s), yb + 4, max(px(e) - px(s), 1.2), ROW_H - 8, 1.5, stroke=1, fill=1)
                else:
                    c.setStrokeColor(_hex(r["colour"]))
                    c.setFillColor(_hex(r["colour"], 0.12 if r["kind"] == "observed" else 0.3))
                    c.setDash(*((0.6, 1.2) if r["kind"] == "observed" else (2, 1.5)))
                    c.rect(px(s), yb + 5, max(px(e) - px(s), 1.2), ROW_H - 10, stroke=1, fill=1)
                    c.setDash()
            for s, e in _shift(self.ospans.get(r["key"], []), self.off):
                c.setFillColor(colors.Color(RED.red, RED.green, RED.blue, alpha=0.55))
                c.rect(px(s), yb + 4, max(px(e) - px(s), 1.2), ROW_H - 8, stroke=0, fill=1)
            if self.show_actual:
                for a in r["actual"]:
                    for s, e in S._wrap(a["start"] + self.off, a["end"] + self.off):
                        c.setFillColor(DARK if a["state"] == "Complete" else RED)
                        c.rect(px(s), yb + 1.5, max(px(e) - px(s), 0.8), 1.8, stroke=0, fill=1)
        # now line
        nx = px((self.now_min + self.off) % S.DAY)
        c.setStrokeColor(ACCENT)
        c.setLineWidth(1)
        c.line(nx, body_top + 6, nx, body_bot)


def build_pdf(view: dict, tz_offset_min: int = 0, tz_label: str = "UTC",
              cluster_ids: list[int] | None = None, scope: str = "same_cluster",
              include_policies: bool = True) -> bytes:
    settings = view["settings"]
    rows = [r for r in view["rows"]
            if (not cluster_ids or r["cluster_id"] in cluster_ids)
            and (include_policies or r["source"] != "policy")]
    keys = {r["key"] for r in rows}
    byk = {r["key"]: r for r in rows}

    def in_scope(o):
        if o["a"] not in keys or o["b"] not in keys:
            return False
        if scope == "all":
            return True
        if scope == "shared_target":
            return o["same_cluster"] or bool(o["shared_targets"])
        return o["same_cluster"]

    ovs = [o for o in view["overlaps"] if in_scope(o)]
    ospans: dict[str, list] = {}
    for o in ovs:
        for k in (o["a"], o["b"]):
            ospans.setdefault(k, []).extend(o["spans"])
    conc = S.concurrency(rows)

    buf = io.BytesIO()
    title = settings.get("report_title") or "Kasten Backup Schedule"
    org = settings.get("report_org") or ""
    gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def chrome(c, doc):
        w, h = PAGE
        c.saveState()
        c.setFillColor(DARK)
        c.rect(0, h - 38, w, 38, stroke=0, fill=1)
        c.setFillColor(ACCENT)
        c.rect(0, h - 40, w, 2, stroke=0, fill=1)
        x0 = 28
        if LOGO.exists():
            c.drawImage(str(LOGO), 28, h - 33, 26, 26)
            x0 = 62
        c.setFont("Helvetica-Bold", 13)
        c.drawString(x0, h - 25, "KASTEN")
        c.setFillColor(colors.white)
        c.drawString(x0 + c.stringWidth("KASTEN ", "Helvetica-Bold", 13), h - 25, "// MASTER SCHEDULER")
        c.setFont("Helvetica", 8)
        c.drawRightString(w - 28, h - 18, title)
        c.drawRightString(w - 28, h - 29, f"{org + ' · ' if org else ''}Generated {gen} · Times shown in {tz_label}")
        c.setFillColor(TEXT2)
        c.setFont("Helvetica", 7)
        c.drawString(28, 16, "Windows = solid · Estimated runs = dashed · On-demand (observed 7d) = dotted · External jobs last · Red = overlap "
                              f"({scope.replace('_', ' ')}) · Thin line = actual runs, last 24h")
        c.drawRightString(w - 28, 16, f"Page {doc.page}")
        c.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=PAGE, leftMargin=28, rightMargin=28,
                            topMargin=52, bottomMargin=30, title=title, author="Kasten Master Scheduler")
    width = PAGE[0] - 56
    h1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=11, textColor=ACCENT, spaceAfter=6)
    small = ParagraphStyle("s", fontName="Helvetica", fontSize=7.5, textColor=TEXT, leading=9.5)
    story = []
    clusters = {r["cluster_id"] for r in rows if r["cluster_id"] is not None}
    n_ext = sum(1 for r in rows if r["source"] == "manual")
    story.append(Paragraph(
        f"24-hour view · {len(rows)} schedules across {len(clusters)} clusters"
        f"{f' + {n_ext} external jobs' if n_ext else ''} · "
        f"peak concurrency {max(conc) if conc else 0} · {len(ovs)} overlaps in scope", small))
    story.append(Spacer(1, 6))
    for i in range(0, max(len(rows), 1), ROWS_PER_PAGE):
        chunk = rows[i:i + ROWS_PER_PAGE]
        story.append(Gantt(chunk, ospans, conc, tz_offset_min, view["now_minute"], width))
        if i + ROWS_PER_PAGE < len(rows):
            story.append(PageBreak())

    # summary table
    story += [PageBreak(), Paragraph("Schedule summary", h1)]
    fmt = lambda m: S.fmt_hm(m + tz_offset_min)  # noqa: E731
    data = [["Cluster", "Schedule", "Type", "Frequency", "Window / Start", "Stagger",
             "Policies", "Longest run", "Window use", "Overlaps"]]
    for r in rows:
        if r["window"]:
            when = f"{fmt(r['window']['start'])}–{fmt(r['window']['end'])}"
        elif r["kind"] == "observed":
            when = ("ran " + ", ".join(f"{fmt(s)}–{fmt(e)}" for s, e in r["segments"][:2])) if r["segments"] else "no runs (7d)"
        else:
            pts = r["points"]
            when = ("every hour at :" + ",".join(f"{p % 60:02d}" for p in sorted({p % 60 for p in pts}))
                    if r["frequency"] == "@hourly" else ", ".join(fmt(p) for p in pts[:4]))
        fit = r["fit"]
        n_ov = sum(1 for o in ovs if r["key"] in (o["a"], o["b"]))
        typ = f"ext: {r['category']}" if r["source"] == "manual" else r["source"]
        data.append([r["cluster"], r["name"], typ, r["days"], when,
                     "yes" if r["staggering"] else "", str(r["policy_count"]) if r["source"] != "manual" else "–",
                     f"{fit['longest']:.0f} min" if fit.get("longest") else "–",
                     f"{fit['util_pct']:.0f}%" if fit.get("util_pct") is not None else "–",
                     str(n_ov) if n_ov else ""])
    t = Table(data, repeatRows=1, colWidths=[65, 115, 62, 85, 110, 40, 42, 62, 58, 50])
    style = [
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 7.5),
        ("BACKGROUND", (0, 0), (-1, 0), DARK), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("LINEBELOW", (0, 0), (-1, 0), 1.2, ACCENT),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7fa")]),
        ("GRID", (0, 0), (-1, -1), 0.25, GRID), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    for i, r in enumerate(rows, start=1):
        st = r["fit"]["status"]
        if st in ("warn", "over"):
            style.append(("TEXTCOLOR", (8, i), (8, i), AMBER if st == "warn" else RED))
            style.append(("FONT", (8, i), (8, i), "Helvetica-Bold", 7.5))
    t.setStyle(TableStyle(style))
    story.append(t)

    eps = [e for e in S.endpoint_load(rows) if e["rows"]]
    if eps:
        story += [Spacer(1, 12), Paragraph("Endpoint load (Kasten + external jobs)", h1)]
        ed = [["Endpoint", "Seen as", "Schedules", "Peak concurrent", "Peak at", "Busy", "Contended"]]
        for e in eps:
            name = e["key"] + (" (VBR server, all repos)" if e["kind"] == "server" else "")
            vl = next((lb for lb in e["labels"] if lb.lower().startswith("vbr:") and "/" in lb), None)
            if e["kind"] == "repo" and vl:
                host, _, repo = vl[4:].partition("/")
                name = f"{host.split(':')[0]} › {repo}"
            ed.append([Paragraph(name, small), Paragraph(", ".join(e["labels"]) or "–", small), str(len(e["rows"])), str(e["peak"]),
                       fmt(e["peak_at"]) if e["peak_at"] is not None else "–",
                       f"{e['busy_minutes'] // 60}h {e['busy_minutes'] % 60:02d}m",
                       f"{e['contended_minutes'] // 60}h {e['contended_minutes'] % 60:02d}m"])
        et = Table(ed, repeatRows=1, colWidths=[130, 200, 60, 80, 60, 70, 70])
        es = style[:7]
        for i, e in enumerate(eps, start=1):
            if e["peak"] > 1:
                es = es + [("TEXTCOLOR", (3, i), (3, i), RED if e["peak"] >= 3 else AMBER),
                           ("FONT", (3, i), (3, i), "Helvetica-Bold", 7.5)]
        et.setStyle(TableStyle(es))
        story.append(et)

    if ovs:
        story += [Spacer(1, 12), Paragraph("Overlaps", h1)]
        od = [["Schedule A", "Schedule B", "Minutes", "When", "Scope", "Notes"]]
        for o in ovs:
            a, b = byk[o["a"]], byk[o["b"]]
            spans = ", ".join(f"{fmt(s)}–{fmt(e)}" for s, e in o["spans"][:3])
            scope_s = "same cluster" if o["same_cluster"] else (
                "shared target" if o["shared_targets"] else "cross-cluster")
            note = []
            if o["shared_targets"]:
                note.append("target: " + ", ".join(o["shared_targets"]))
            if o["conditional"]:
                note.append("only on matching days")
            od.append([f"{a['cluster']}/{a['name']}", f"{b['cluster']}/{b['name']}",
                       str(o["minutes"]), spans, scope_s, Paragraph("; ".join(note), small)])
        ot = Table(od, repeatRows=1, colWidths=[140, 140, 45, 150, 80, 220])
        ot.setStyle(TableStyle(style[:7]))
        story.append(ot)

    doc.build(story, onFirstPage=chrome, onLaterPages=chrome)
    return buf.getvalue()

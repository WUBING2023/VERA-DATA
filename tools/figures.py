"""Rebuild the eight English GitHub diagrams from the released summaries.

Run with Python 3.11+ from the source root. No plotting packages or network
access are needed. See the evaluation guide for independent data checks.
"""
from html import escape
import json
from math import log10
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FIG = ROOT / "docs/figures"
INK, MUTED, RULE, PALE = "#102435", "#425C72", "#CADAE4", "#F0F5F8"
TEAL, CYAN, MINT, AQUA = "#006C78", "#31A4BA", "#E2F6F3", "#008879"
BLUE, COBALT, SKY = "#304C89", "#4367B5", "#E8EEFB"
FIRE, RED, PEACH = "#B3311F", "#E55239", "#FCEFE8"
OCHRE, WHITE = "#C17D27", "#FFFFFF"


def mix(a, b, k):
    k = max(0, min(k, 1))
    return "#" + "".join(f"{round(int(a[i:i+2],16)*(1-k)+int(b[i:i+2],16)*k):02x}" for i in (1, 3, 5))


class Canvas:
    def __init__(self, w, h, title, description):
        self.w = w
        self.h = h
        self.path = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            'role="img" aria-labelledby="t d" font-family="Arial, Helvetica, sans-serif">',
            f'<title id="t">{escape(title)}</title><desc id="d">{escape(description)}</desc>',
            '<defs><marker id="tip" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" '
            'markerHeight="6" orient="auto"><path fill="#52687A" d="M0,0 L8,4 L0,8 L1.7,4Z"/></marker></defs>',
        ]
        self.rect(0, 0, w, h, WHITE)

    def start(self, x, y, k=1):
        self.path.append(f'<g transform="translate({x} {y}) scale({k})">')

    def end(self):
        self.path.append("</g>")

    def rect(self, x, y, w, h, col, r=0, edge="none", lw=1):
        self.path.append(f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="{col}" '
                         f'rx="{r:g}" stroke="{edge}" stroke-width="{lw:g}"/>')

    def dot(self, x, y, r, col, edge="none", lw=1):
        self.path.append(f'<circle cx="{x:g}" cy="{y:g}" r="{r:g}" fill="{col}" '
                         f'stroke="{edge}" stroke-width="{lw:g}"/>')

    def curve(self, d, col, lw=1, fill="none", extra=""):
        self.path.append(f'<path d="{d}" stroke="{col}" stroke-width="{lw}" stroke-linecap="round" '
                         f'stroke-linejoin="round" fill="{fill}" {extra}/>')

    def line(self, x, y, x1, y1, col=RULE, lw=1, dash=False, arrow=False):
        self.curve(f"M{x:g},{y:g} L{x1:g},{y1:g}", col, lw,
                   extra=('stroke-dasharray="2.2 3.4" ' if dash else '') +
                         ('marker-end="url(#tip)"' if arrow else ''))

    def text(self, x, y, content, size=15, col=INK, bold=False, align="middle", mono=False):
        family = ' font-family="Consolas, monospace"' if mono else ""
        self.path.append(f'<text x="{x:g}" y="{y:g}" font-size="{size:g}" fill="{col}" '
                         f'font-weight="{700 if bold else 400}" text-anchor="{align}"{family}>'
                         f'{escape(str(content))}</text>')

    def left(self, x, y, content, *args):
        self.text(x, y, content, *args, align="start")

    def right(self, x, y, content, *args):
        self.text(x, y, content, *args, align="end")

    def header(self, letter, title, span):
        self.left(0, 19, letter, 22, INK, True)
        self.left(26, 19, title, 17.5, INK, True)
        self.line(0, 30, span, 30)

    def save(self, name, small):
        suffix = "-mobile-en" if small else "-en"
        data = "\n".join(self.path + ["</svg>"]) + "\n"
        (FIG / (name + suffix + ".svg")).write_text(data, encoding="utf-8", newline="\n")


def table_icon(c, x, y, col, kind):
    pale = mix(WHITE, col, .15)
    if kind == "SQLite":
        c.curve(f"M{x},{y+6} v19 c0,7 33,7 33,0 v-19", col, 1.4, pale)
        for t in (y+12, y+19):
            c.curve(f"M{x},{t} c0,7 33,7 33,0", col, 1.2)
        c.path.append(f'<ellipse cx="{x+16.5}" cy="{y+5}" rx="16.5" ry="5" fill="{WHITE}" '
                      f'stroke="{col}" stroke-width="1.4"/>')
    elif kind == "NDJSON":
        for i in range(3):
            c.rect(x, y+i*11, 34, 9, pale, 1)
            c.text(x+17, y+i*11+8, "{···}", 10, col, True, mono=True)
    else:
        for i in range(4):
            for j in range(3):
                c.rect(x+12*j, y+8*i, 10.7, 6.8, col if not i else mix(WHITE, col, .4 if not j else .16))


def architecture(small):
    obj = json.loads((ROOT / "docs/visit-result.json").read_text("utf-8-sig"))
    ans = obj["east"]
    n = ans["documents"]
    lab, follow = ans["with_first"], ans["with_second"]
    both, neither = ans["with_both"], ans["with_neither"]
    if lab+follow-both+neither != n or not obj["synthetic"]:
        raise ValueError("Inconsistent cohort")
    c = Canvas(390 if small else 1080, 1219 if small else 469, "From sources to a checked result",
               f'Synthetic East campus. {n} visits, {both} with both types of detail, {neither} with neither. '
               'Release requires a separate decision.')
    # The three views deliberately use the same width on mobile and desktop.
    c.start(*( (21, 14) if small else (16, 12) ))
    c.header("a", "Register the source fields", 326)
    c.left(0, 53, "Approved inputs", 14, MUTED, True)
    c.right(326, 53, "Physical keys", 14, MUTED, True)
    rows = (("Campus list", "CSV", "3 sites", "campus_key", AQUA),
            ("Visits", "SQLite", f'{obj["visits"]} visits', "visit_id", BLUE),
            ("Lab records", "CSV", f'{obj["labs"]} rows', "ref", TEAL),
            ("Follow-ups", "NDJSON", f'{obj["followups"]} rows', "encounter", FIRE))
    for j, (name, kind, count, key, color) in enumerate(rows):
        y = 78 + j*49
        table_icon(c, 1, y-13, color, kind)
        c.left(48, y, name, 16.5, INK, True)
        c.left(48, y+17, f"{kind}  ·  {count}", 13.4, MUTED)
        c.right(311, y+7, key, 14.3, color, True)
        c.dot(322, y+2, 3.8, color)
        if j < 3:
            c.line(0, y+27, 310, y+27, RULE, .75)
    c.rect(0, 265, 326, 31, SKY, 3)
    c.text(163, 286, f"East campus  ·  C01  ·  {n} visits", 15, BLUE, True)
    c.end()
    if not small:
        for i, color in enumerate((AQUA, BLUE, TEAL, FIRE)):
            y = 92+i*49
            c.curve(f"M343,{y} C360,{y} 347,171 362,171", color, 1.2)
        c.dot(361, 171, 3.6, WHITE, MUTED, 1.2)
        c.line(365,171,380,171,MUTED,1.4,arrow=True)
        c.line(723, 167, 742, 167, MUTED, 1.6, arrow=True)
    else:
        c.line(186, 318, 186, 338, MUTED, 1.6, arrow=True)

    c.start(*( (21, 348) if small else (387, 12) ))
    c.header("b", "Match details to each visit", 326)
    c.left(0, 53, "First eight visits at East campus", 14.4, MUTED)
    c.rect(0, 66, 83, 24, MINT, 2)
    c.rect(116, 66, 94, 24, SKY, 2)
    c.rect(237, 66, 89, 24, PEACH, 2)
    c.text(41.5, 83, "Lab", 15, TEAL, True)
    c.text(163, 83, "Visit ID", 15, BLUE, True)
    c.text(281.5, 83, "Follow-up", 15, FIRE, True)
    for i, (key, a, b) in enumerate(obj["first_eight_east"]):
        y = 105+i*21.8
        if i % 2 == 0:
            c.rect(0, y-10, 326, 20, "#F6F9FB")
        for count, x, side, color in ((a, 41, -1, TEAL), (b, 281, 1, RED)):
            start = 163+side*47
            if not count:
                c.line(start, y, x-side*10, y, RULE, 1, dash=True)
                c.dot(x, y, 4, WHITE, "#9BAFBC", 1.3)
            else:
                for j in range(count):
                    off = (j-.5*(count-1))*6.8
                    px = x + side*abs(off)*.58
                    c.curve(f"M{start},{y} C{start+side*33},{y} {px-side*33},{y+off} {px},{y+off}",
                            mix(WHITE, color, .65), 1.2)
                    c.dot(px, y+off, 3.05, color)
        c.rect(116, y-9.5, 94, 19, WHITE, 3, "#CBD9F2", .9)
        c.text(163, y+4.8, key, 13.5, BLUE, True, mono=True)
    c.dot(10, 285, 3.9, TEAL)
    c.dot(20, 285, 3.9, RED)
    c.left(30, 290, "One detail row", 13.6, MUTED)
    c.dot(171, 285, 4, WHITE, "#9BAFBC", 1.35)
    c.left(183, 290, "No matching row", 13.6, MUTED)
    c.end()
    if small:
        c.line(186, 653, 186, 673, MUTED, 1.6, arrow=True)
    c.start(*( (21, 683) if small else (751, 12) ))
    span = 314
    c.header("c", "Count each visit once", span)
    c.left(0, 53, "All visits at East campus", 14.4, MUTED)
    c.text(127, 87, "Follow-up", 14, FIRE, True)
    c.text(223, 87, "None", 14, MUTED, True)
    c.right(314, 87, "All", 14, MUTED, True)
    cells = [[both, lab-both], [follow-both, neither]]
    for i in range(2):
        y = 99+i*57
        c.left(0, y+31, ["Lab", "No lab"][i], 15, TEAL if not i else MUTED, True)
        for j in range(2):
            x = 81+j*96
            c.rect(x, y, 92, 53, [[TEAL, "#D8EEEE"], ["#FBE3DA", BLUE]][i][j], 3)
            c.text(x+46, y+35, cells[i][j], 25, WHITE if i==j else INK, True)
        c.right(314, y+33, sum(cells[i]), 16, MUTED, True)
    c.line(0, 215, 314, 215)
    c.left(0, 237, "All", 14, MUTED, True)
    for j, val in enumerate([follow, n-follow, n]):
        c.text([127,223,314][j], 237, val, 16, INK, True, "end" if j==2 else "middle")
    c.rect(0, 265, 314, 31, MINT, 3)
    c.text(157, 286, f"{both} with both   ·   {neither} with neither", 15, TEAL, True)
    c.end()

    # Differentiate read-only preview from the governed approval path.
    if small:
        c.line(18, 1007, 366, 1007)
        c.left(20, 1034, "d", 22, INK, True)
        c.left(46, 1034, "From preview to release", 17.5, INK, True)
    else:
        c.line(16, 331, 1065, 331)
        c.left(16, 360, "d", 22, INK, True)
        c.left(43, 360, "From workspace preview to governed release", 18, INK, True)
    labels = [("Plan", "Scope & grain"), ("Verify", "Keys & values"),
              ("Preview", "Read only"), ("Approve", "Purpose & recipient"), ("Release", "Version & lineage")]
    for index, (name, detail) in enumerate(labels):
        if small:
            y = 1065+index*31
            if index != 4:
                c.line(30, y+4, 30, y+22, RULE, 1.6)
            c.dot(30, y, 4.5, [BLUE, BLUE, TEAL, RED, TEAL][index])
            c.left(49, y+5, name, 15, INK, True)
            c.left(147, y+5, detail, 14.5, MUTED)
            continue
        x = 16+index*216
        if index != 4:
            c.line(x+191, 414, x+210, 414, MUTED, 1.4, arrow=True)
        color = [BLUE, BLUE, TEAL, FIRE, TEAL][index]
        c.rect(x, 383, 185, 62, mix(WHITE, color, .067), 3)
        c.rect(x, 383, 185, 2.6, mix(WHITE, color, .78))
        c.text(x+92.5, 409, name, 17, color, True)
        c.text(x+92.5, 431, detail, 14.5, MUTED)
    c.save("architecture", small)


def taxi(small):
    result = json.loads((ROOT / "docs/taxi-result.json").read_text("utf-8-sig"))
    routes = result["by_pickup_then_dropoff"]
    n = result["trips"]
    wrong = result["swapped_names_would_change"]
    rate = 100*(n-wrong)/n
    names = result["boroughs"]
    if n != sum(map(sum, routes)) or result["mismatched_trips"] or not result["replay_matches"]:
        raise ValueError("Expected the fully reconciled taxi case")
    group = ["Manhattan", "Queens", "Brooklyn", "Bronx"]
    indices = [[names.index(k)] for k in group] + [[i for i,k in enumerate(names) if k not in group]]
    matrix = [[sum(routes[i][j] for i in a for j in b) for b in indices] for a in indices]
    c = Canvas(390 if small else 1080, 894 if small else 484, "NYC yellow taxis, January 2024",
               f"{n:,} rows. Both role assignments would find zone keys. Swapping pickup and drop-off "
               f"changes {wrong:,} pairs of zone names.")
    if small:
        c.left(12, 24, "NYC yellow taxis", 20, INK, True)
        c.right(379, 24, "January 2024", 15.5, MUTED)
        c.left(12, 48, f"{n:,} trips   ·   {result['zones']} lookup rows", 15, MUTED)
    else:
        c.left(16, 31, "NYC yellow taxis", 24, INK, True)
        c.line(231, 12, 231, 35, "#91A6B7", 1.3)
        c.left(249, 31, "Which end of the trip?", 21, INK)
        c.right(1063, 30, f"January 2024   ·   {n:,} trips   ·   {result['zones']} lookup rows", 16.4, MUTED)
        c.line(16, 46, 1063, 46)

    c.start(11 if small else 16, 68 if small else 65)
    span = 367 if small else 601
    c.header("a", "Trips by pickup and drop-off", span)
    x0 = 53 if small else 105
    step = (span-x0)/5
    height = 40 if small else 47
    c.text(x0+2.5*step, 53, "Drop-off", 15.4, TEAL, True)
    c.left(0, 76, "Pickup", 13.8 if small else 15, BLUE, True)
    labels = ["MN", "QN", "BK", "BX", "Other"] if small else group+["Other"]
    for i, name in enumerate(labels):
        c.text(x0+(i+.5)*step, 76, name, 14.2 if small else 15.7, INK, True)
        c.left(0, 87+(i+.5)*height+5, name, 14.2 if small else 15.7, INK, True)
    # A logarithmic tint keeps sparse flows visible. Read the counts, not area or shade.
    top = max(map(max, matrix))
    for i,row in enumerate(matrix):
        for j,value in enumerate(row):
            cx = x0+j*step
            cy = 87+i*height
            scale = log10(1+value)/log10(1+top)
            hue = mix("#EEF7F9", "#69C5BF", scale/.74) if scale<.74 else mix("#69C5BF", "#004F64", (scale-.74)/.26)
            c.rect(cx+1,cy,step-2,height-2,hue,2)
            if i+j == 1:
                c.rect(cx+2,cy+1,step-4,height-4,"none",2,FIRE,2.1)
            display = f"{value:,}" if not small else f"{value}"
            c.text(cx+step/2, cy+height/2+4, display,
                   (13 if value>999999 else 14.3) if small else 17.4,
                   WHITE if scale > .88 else INK, i+j == 1 or i == j == 0)
    a, b = matrix[1][0], matrix[0][1]
    end_y = 87+5*height
    if small:
        c.left(0,end_y+20,"MN Manhattan · QN Queens · BK Brooklyn · BX Bronx",13.3,MUTED)
        c.left(0,end_y+41,"Other combines the four remaining TLC categories.",13.5,MUTED)
        c.rect(0,end_y+55,367,51,PEACH,3)
        c.left(9,end_y+76,f"Queens → Manhattan      {a:,}",15.4,FIRE,True)
        c.left(9,end_y+96,f"Manhattan → Queens       {b:,}",15.4,FIRE,True)
    else:
        c.rect(0,end_y+12,span,33,PEACH,3)
        c.text(span*.25,end_y+34,f"Queens → Manhattan  {a:,}",16.3,FIRE,True)
        c.line(span/2,end_y+19,span/2,end_y+39, "#D7907A", 1.1)
        c.text(span*.75,end_y+34,f"Manhattan → Queens  {b:,}",16.3,FIRE,True)
        c.left(0,end_y+69,"Other includes Staten Island, EWR, Unknown and N/A. Color follows log counts.",14.8,MUTED)
    c.end()
    if not small:
        c.line(640, 65, 640, 455)

    c.start(11 if small else 664, 488 if small else 65)
    width = 367 if small else 398
    c.header("b", "A role swap still matches every key", width)
    c.rect(0, 48, 12, 12, TEAL, 1)
    c.left(20, 59, "Declared roles", 14.5, TEAL, True)
    c.rect(width/2, 48, 12, 12, RED, 1)
    c.left(width/2+20, 59, "Swapped roles", 14.5, FIRE, True)
    bar = width-81
    for index,title in enumerate(("Both zone IDs resolve", "Both names in the correct positions")):
        y = 94+index*98
        c.left(0, y, title, 15.3, INK, True)
        for i,(p,color) in enumerate(((100,TEAL),(100 if not index else rate,RED))):
            c.rect(0, y+12+22*i, bar, 15, PALE, 1.5)
            c.rect(0, y+12+22*i, bar*p/100, 15, color, 1.5)
            c.right(width, y+25+22*i, f"{p:.2f}%", 15.6, TEAL if i==0 else FIRE, True)
    c.line(0,259,width,259)
    c.left(0,287,f"{wrong:,} trips",21,FIRE,True)
    c.left(0,309,"would have a different pair of zone names.",15.2,INK)
    c.rect(0,328,width,62,MINT,3)
    c.left(10,352,"Released with the declared roles",15.8,TEAL,True)
    c.left(10,375,f"{result['checked_cells']:,} cells checked   ·   0 discrepancies",15,INK)
    c.end()
    c.save("taxi", small)


OPERATIONS = [
    ("Seek", "Rank joinable columns", "#197876"),
    ("Clean", "Normalize units and dates", "#088674"),
    ("Fuse", "Resolve conflicting values", "#2A7996"),
    ("Link", "Match entities and facts", "#4367B5"),
    ("Investigate", "Trace across sources", "#5F64B5"),
    ("Query", "Compute grouped answers", "#875698"),
    ("Build", "Reconcile target tables", "#AE585F"),
    ("Curate", "Assess training sources", "#BE522B"),
]


if __name__ == "__main__":
    from runpy import run_path
    for small in (False, True):
        architecture(small)
        taxi(small)
    # One generator for the README, paper and both narrow layouts.
    run_path(str(ROOT / "Report/paper/figures.py"), run_name="__main__")

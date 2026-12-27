"""Generate VERA-DATA figures and the two responsive architecture layouts.

python Report/paper/figures.py       # pure standard library, writes SVG
python Report/paper/figures.py --pdf # also typeset vector PDF with Lato
"""
from pathlib import Path
from math import atan2, cos, sin, sqrt, pi
from xml.sax.saxutils import escape
import argparse
import sys
import json
from statistics import fmean as avg

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ART = HERE / "fig"
sys.path.insert(0, str(REPO))
from vera_data import standings, scores

I = "#12273E"   # ink
N = "#425871"
F = "#617387"
G = "#CCD7E0"
S = "#EEF2F6"
W = "#FFFFFF"
B = "#2857B4"   # input and binding
L = "#E9F0FF"
T = "#006F69"   # independent evidence
M = "#E0F4EE"
R = "#AC451F"   # unresolved
P = "#FFF0E4"
V = "#634799"
J = "#EFEAF9"
FONT = "Lato, Arial, Helvetica, sans-serif"


def mix(a, b, f):
    return "#" + "".join(f"{round(int(a[i:i+2],16)*(1-f)+int(b[i:i+2],16)*f):02x}" for i in (1, 3, 5))


def n(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")


class Art:
    def __init__(self, w, h, title, desc):
        self.w, self.h = w, h
        self.p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
                  f'role="img" aria-labelledby="figure-title figure-desc">',
                  f'<title id="figure-title">{escape(title)}</title><desc id="figure-desc">{escape(desc)}</desc>']
        self.box(0, 0, w, h, W)

    def start(self, x, y, k=1):
        self.p.append(f'<g transform="translate({n(x)} {n(y)}) scale({n(k)})">')

    def end(self):
        self.p.append("</g>")

    def label(self, x, y, text, size=20, color=I, bold=False, a="start", italic=False):
        self.p.append(f'<text x="{n(x)}" y="{n(y)}" font-family="{FONT}" font-size="{n(size)}" '
                      f'font-weight="{"bold" if bold else "normal"}" font-style="{"italic" if italic else "normal"}" '
                      f'text-anchor="{a}" fill="{color}">{escape(str(text))}</text>')

    def mid(self, x, y, t, s=20, color=I, bold=False):
        self.label(x, y, t, s, color, bold, "middle")

    def right(self, x, y, t, s=20, color=I, bold=False):
        self.label(x, y, t, s, color, bold, "end")

    def box(self, x, y, w, h, fill, stroke="none", sw=1.6, rad=0):
        self.p.append(f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" fill="{fill}" '
                      f'stroke="{stroke}" stroke-width="{n(sw)}" rx="{n(rad)}"/>')

    def path(self, d, color=N, thick=2, fill="none", dash=""):
        pattern = f' stroke-dasharray="{dash}"' if dash else ""
        self.p.append(f'<path d="{d}" fill="{fill}" stroke="{color}" stroke-width="{n(thick)}" '
                      f'stroke-linecap="round" stroke-linejoin="round"{pattern}/>')

    def line(self, x, y, x2, y2, color=G, width=1.6, dash=""):
        self.path(f"M{n(x)} {n(y)} L{n(x2)} {n(y2)}", color, width, dash=dash)

    def head(self, x, y, ang=0, color=N, length=10, half=5):
        px, py = cos(ang), sin(ang)
        a, b = x - length*px, y-length*py
        self.path(f"M{n(x)} {n(y)} L{n(a-half*py)} {n(b+half*px)} L{n(a+half*py)} {n(b-half*px)} Z",
                  color, .8, color)

    def arrow(self, x, y, x2, y2, color=N, width=2.3, dash="", length=10):
        ang = atan2(y2-y, x2-x)
        self.line(x, y, x2-length/2*cos(ang), y2-length/2*sin(ang), color, width, dash)
        self.head(x2, y2, ang, color, length, length*.5)

    def dot(self, x, y, r=5, color=B, stroke="none", sw=1.6):
        self.p.append(f'<circle cx="{n(x)}" cy="{n(y)}" r="{n(r)}" fill="{color}" '
                      f'stroke="{stroke}" stroke-width="{n(sw)}"/>')

    def diamond(self, x, y, r=8, color=T):
        self.path(f"M{x-r} {y} L{x} {y-r} L{x+r} {y} L{x} {y+r} Z", color, .6, color)

    def title(self, x, y, part, text, size=24):
        self.label(x, y, part, size, B, True)
        self.label(x+36, y, text, size, I, True)

    def svg(self):
        return "\n".join(self.p+["</svg>", ""])

    def save(self, name, *, copy=None):
        ART.mkdir(exist_ok=True)
        dest = ART/(name+".svg")
        if copy:
            dest = REPO/"docs"/"figures"/copy
        dest.write_text(self.svg(), encoding="utf-8", newline="\n")
        return dest


def icon(c, x, y, kind, color, bg, k=1):
    """Geometric line marks drawn here. Coordinates in a 48-unit square."""
    c.start(x, y, k)
    if kind == "cylinder":
        c.path("M5 10 C5 1 43 1 43 10 V38 C43 47 5 47 5 38 Z", color, 2.6, bg)
        for i in (10, 20, 30):
            c.path(f"M5 {i} C5 {i+9} 43 {i+9} 43 {i}", color, 2.2)
        c.dot(12, 36, 1.9, color)
    elif kind == "file":
        c.path("M8 3 H30 L41 14 V45 H8 Z", color, 2.6, bg)
        c.path("M30 3 V14 H41 M15 21 H34 M15 29 H34 M15 37 H26", color, 2.3)
    elif kind == "table":
        c.box(3, 6, 42, 36, bg, color, 2.4, 2)
        c.box(4, 7, 40, 8, color)
        c.path("M3 24 H45 M3 33 H45 M16 16 V41 M30 16 V41", color, 2)
    elif kind == "lock":
        c.path("M13 22 V14 C13 0 35 0 35 14 V22", color, 3.5)
        c.box(6, 20, 36, 24, bg, color, 2.6, 4)
        c.dot(24, 30, 3.1, color)
        c.line(24, 30, 24, 36, color, 3)
    elif kind == "check":
        c.dot(24, 24, 18.5, bg, color, 2.6)
        c.path("M14 24 L21 31 L35 16", color, 3.7)
    elif kind == "branch":
        c.path("M8 24 H15 Q20 24 20 19 V14 Q20 8 26 8 H39 M20 19 V34 Q20 40 26 40 H39", color, 2.7)
        for a, b in [(8, 24), (39, 8), (39, 40)]:
            c.dot(a, b, 5, bg, color, 2.5)
    elif kind == "user":
        c.dot(24, 13, 9, bg, color, 2.7)
        c.path("M6 42 V36 C6 22 42 22 42 36 V42 Z", color, 2.8, bg)
    elif kind == "model":
        for x1, y1 in [(6, 12), (6, 35)]:
            for x2, y2 in [(24, 5), (24, 24), (24, 43)]:
                c.line(x1, y1, x2, y2, color, 1.8)
                c.line(x2, y2, 42, 24, color, 1.8)
        for a, b in [(6, 12), (6, 35), (24, 5), (24, 24), (24, 43), (42, 24)]:
            c.dot(a, b, 4.7, bg, color, 2.4)
    elif kind == "eye":
        c.path("M2 24 Q24 -6 46 24 Q24 54 2 24 Z", color, 2.7, bg)
        c.dot(24, 24, 7, color)
        c.dot(27, 21, 2.5, W)
    c.end()


def swap(c, x, y, reverse):
    c.start(x, y)
    for i, symbol in enumerate(("x", "y")):
        c.mid(9, i*41+6, symbol, 20, I, True)
        c.mid(108, i*41+6, ("L","R")[i], 20, I, True)
    for i, (color, bg) in enumerate(((B,L), (V,J))):
        q, j = 41*i, 41*(1-i if reverse else i)
        d = f"M26 {q} C54 {q} 61 {j} 85 {j}"
        c.path(d, W, 9)
        c.path(d, color, 3.4)
        c.dot(26, q, 5, bg, color, 2.2)
        c.head(93, j, 0, color, 9, 4.5)
    c.end()


def stack(c, x, y, color, tint, k=1):
    """Perspective of a projected table with one accent column."""
    c.start(x,y,k)
    for delta, fill in [(22, mix(color,W,.74)), (11, mix(color,W,.87)), (0, W)]:
        c.start(0,delta)
        c.path("M0 0 L57 -23 L113 0 L56 23 Z",color,1.8,fill)
        if not delta:
            c.path("M14.25 -5.75 L71.25 17.25 L85.5 11.5 L28.5 -11.5 Z",color,1.2,tint)
            for i in (1,2,3):
                c.line(57*i/4,-23*i/4,56+57*i/4,23-23*i/4,color,1.35)
                c.line(56*i/4,23*i/4,57+56*i/4,-23+23*i/4,color,1.35)
        c.end()
    c.end()


def system():
    c = Art(1240, 556, "VERA-DATA | execution and authority",
            "Authorized inputs feed a planner and a bounded operator graph. Evidence is checked against "
            "source records. Review can change a definition. Only the governed service can approve release.")
    # Three group labels with fine rule, not process boxes.
    for x, right, key, heading in [(4,202,"a","Inputs"),(238,953,"b","Nexus execution"),(992,1234,"c","Output paths")]:
        c.label(x,27,key,26,B,True)
        c.label(x+32,27,heading,25,I,True)
        if key=="b":
            c.right(right,26,"Host-controlled tools",19,N)
        c.line(x,43,right,43,I,1.8)
    c.box(233,64,725,77,"#EEF3FA","none",1,8)
    icon(c,249,78,"file",B,W,1.02)
    c.label(310,96,"Versioned knowledge",23,I,True)
    c.label(310,123,"Definitions with a source and scope",19,N)
    c.line(640,82,640,124,"#B8CAE0",1.5)
    c.label(662,95,"Roles, units, mappings",20,B,True)
    c.label(662,122,"Prior checks and dependencies",19,N)
    c.arrow(334,143,334,176,B,2)
    c.arrow(852,143,852,176,B,2)
    # Explicitly show the competing flow of proposals and checks.
    c.line(444,177,444,212,G,1.3,"3 6")
    c.line(444,284,444,339,G,1.3,"3 6")
    c.line(729,177,729,212,G,1.3,"3 6")
    c.line(729,284,729,339,G,1.3,"3 6")
    c.mid(333,203,"Plan",23,I,True)
    c.mid(585,203,"Execute",23,I,True)
    c.mid(850,203,"Verify",23,I,True)
    # Authorization and a frozen data projection.
    icon(c,3,75,"user",B,L,.96)
    c.label(59,92,"Request",21,I,True)
    c.label(59,117,"Use & recipient",18.8,N)
    c.line(26,133,26,157,N,1.8)
    c.path("M26 157 H99 V177",N,1.8)
    c.head(99,184,pi/2,N,8,4)
    c.mid(102,210,"Allowed fields",20,I,True)
    c.box(4,227,197,85,"#F2F5FA","none",1,7)
    icon(c,17,238,"cylinder",B,W,.92)
    icon(c,81,238,"table",B,W,.92)
    icon(c,146,238,"file",B,W,.92)
    for x,txt in [(39,"DB"),(103,"Table"),(168,"File")]:
        c.mid(x,301,txt,17.5,N,True)
    c.arrow(102,316,102,365,B,2.2)
    stack(c,41,398,B,"#98B9FF",1.09)
    c.mid(102,478,"Frozen snapshot",21,B,True)
    c.mid(102,504,"Names, types, IDs",18,N)
    c.path("M166 398 H201 Q217 398 217 382 V281 Q217 265 233 265 H261",B,2.7)
    c.head(268,265,0,B)
    # Planner network with typed plan output.
    for v in [236,265,294]:
        for w in [227,252,278,303]:
            c.line(279,v,329,w,"#86A6D7",1.7)
    for v in [227,252,278,303]:
        for w in [247,283]:
            c.line(329,v,379,w,"#86A6D7",1.7)
    for x,levels in [(279,[236,265,294]),(329,[227,252,278,303]),(379,[247,283])]:
        for y in levels:
            c.dot(x,y,7.5,B if x==329 else W,B,2.5)
    c.mid(332,333,"Model or rules",20,N,True)
    c.arrow(395,265,480,265,I,2.4)
    c.mid(442,250,"plan",17.5,I)
    # Sketch of two input handles linked to a comparison.
    for y in (238,292):
        c.path(f"M510 {y} H534 C554 {y} 544 265 568 265",T,2.5)
        c.dot(500,y,13,M,T,2)
        c.mid(500,y+6,"x" if y==238 else "y",17,T,True)
    c.arrow(550,265,570,265,T,2,length=8)
    c.box(572,243,60,44,M,T,1.9,7)
    c.mid(602,272,"Link",19,T,True)
    c.arrow(633,265,660,265,T,2,length=8)
    icon(c,663,244,"table",T,M,.86)
    c.mid(585,333,"Typed operators",20,N,True)
    c.arrow(710,265,769,265,I,2.4)
    c.mid(735,250,"rows",17.5,I)
    # Two checker paths. Reverse roles have the same match count.
    c.box(775,223,152,35,M,"none",1,5)
    c.box(775,273,152,35,P,"none",1,5)
    icon(c,780,226,"check",T,W,.58)
    icon(c,780,276,"branch",R,W,.58)
    c.label(816,247,"Key match",18.5,T,True)
    c.label(816,297,"Role test",18.5,R,True)
    c.mid(850,333,"Rows & evidence",20,N,True)
    c.path("M927 240 H937 Q943 240 943 247 V282 Q943 290 937 290 H927",N,1.8)
    c.path("M943 265 H966 Q974 265 974 257 V120 Q974 110 984 110 H990",I,2.1)
    c.head(995,110,0,I,8,4)
    c.arrow(974,265,997,265,I,2)
    # Authority paths; workspace and governed service are separate.
    icon(c,1000,83,"eye",N,S,.93)
    c.label(1054,99,"Workspace",21,I,True)
    c.label(1054,124,"Candidate only",19,N)
    c.line(1005,159,1234,159,G,1.8,"6 6")
    c.label(1005,199,"Governed API",22,I,True)
    c.box(1004,219,230,90,M,"none",1,7)
    icon(c,1016,233,"lock",T,W,.88)
    c.label(1069,253,"Independent",20,T,True)
    c.label(1069,276,"approval",20,T,True)
    c.mid(1117,341,"Use, version & digest",19,N)
    c.arrow(1117,353,1117,371,T,2.3)
    stack(c,1034,397,T,"#84DCC6",1.03)
    icon(c,1163,383,"branch",T,M,1.04)
    c.mid(1117,479,"Dataset & lineage",21,T,True)
    c.mid(1117,505,"Recipient-bound",18.5,N)
    # Return an unresolved question only, not the authority to release it.
    c.path("M850 347 V370 Q850 382 838 382 H345 Q333 382 333 370 V355",R,2.2,dash="7 5")
    c.head(333,348,-pi/2,R)
    c.box(404,366,370,30,W)
    c.mid(590,388,"Resolve ambiguity, then revalidate",20,R,True)
    # Operation index forms the base of the execution view.
    c.box(233,412,725,102,"#F2F6FA","none",1,7)
    for i, (role,ops) in enumerate([("Discover","Seek · Link"),("Transform","Clean · Fuse"),
                                     ("Analyze","Query · Investigate"),("Produce","Build · Curate")]):
        x=(317,484,683,875)[i]
        if i:
            z=(0,397,571,793)[i]
            c.line(z,432,z,493,G,1.4)
        c.mid(x,452,role,18,N)
        c.mid(x,484,ops,20,I,True)
    c.path("M1117 518 V527 Q1117 542 1102 542 H118 Q102 542 102 526 V522",B,2,dash="5 5")
    c.head(102,516,-pi/2,B,9,4.5)
    c.box(311,525,598,28,W)
    c.mid(610,548,"Recheck affected outputs after a source change",18.8,B,True)
    return c


def engine_mobile():
    c=Art(392,918,"VERA-DATA | bound execution",
          "A question and a permitted snapshot enter planning. The host limits available tools. "
          "Execution leads to review or a candidate. Release is a separate governed operation.")
    c.title(12,26,"a","Inputs",22)
    c.line(12,40,380,40,I)
    icon(c,17,60,"user",B,L,.94)
    c.label(76,78,"Question and scope",20,I,True)
    c.label(76,101,"Purpose, recipient, allowed fields",17,N)
    stack(c,17,139,B,"#98B9FF",.45)
    c.label(76,141,"Frozen snapshot",20,I,True)
    c.label(76,164,"Tables, files and definitions",17,N)
    c.title(12,216,"b","Nexus execution",22)
    c.line(12,229,380,229,I)
    c.box(12,249,368,66,L,"none",1,6)
    icon(c,24,258,"file",B,W,.94)
    c.label(84,277,"Versioned knowledge",19,B,True)
    c.label(84,301,"Roles, units, prior evidence",17.5,N)
    c.arrow(47,316,47,336,B,1.8)
    for k,(mark,title,sub) in enumerate([
        ("model","Plan","Choose eligible tools"),
        ("branch","Execute","Apply typed operations"),
        ("check","Verify","Check rows and roles")]):
        y=339+76*k
        icon(c,28,y,mark,T if k else B,M if k else L,.8)
        c.label(87,y+15,title,19,I,True)
        c.label(87,y+39,sub,17,N)
        if k<2:
            c.arrow(47,y+45,47,y+70,T,1.8)
    c.path("M303 513 H339 Q354 513 354 498 V375 Q354 360 339 360 H307",R,1.9,dash="5 5")
    c.head(299,360,pi,R)
    c.right(334,443,"Review",16.5,R,True)
    c.box(12,551,368,74,S,"none",1,7)
    c.mid(196,580,"Seek    ·    Link    ·    Clean    ·    Fuse",18,I,True)
    c.mid(196,607,"Query    ·    Investigate    ·    Build    ·    Curate",16.5,I,True)
    c.title(12,676,"c","Output paths",22)
    c.line(12,689,380,689,I)
    icon(c,15,709,"eye",N,S,.94)
    c.label(76,724,"Workspace",19,I,True)
    c.label(76,748,"Candidate only",17,N)
    c.line(12,767,380,767,G,1.5,"5 5")
    icon(c,15,782,"lock",T,M,.94)
    c.label(76,797,"Governed API",19,T,True)
    c.label(76,822,"Approval binds the release to a",17,N)
    c.label(76,845,"recipient, purpose and version.",17,N)
    c.box(12,863,368,44,T,"none",1,6)
    c.mid(196,892,"Authorized dataset and lineage",19,W,True)
    return c


def public_context():
    c=Art(1220,401,"Local results in public score distributions",
        "Each diamond is one local result. Circles are selected public scores. The two panels use "
        "different scales and neither represents an official rank.")
    data=standings.run()
    snapshot=standings.load()["public"]
    for col in (0,1):
        name=("DataAgentBench","BIRD")[col]
        local=data[name]
        series={v[0]:v[1]/100 for v in snapshot[("dab","bird")[col]]["rows"]}
        keys=([1,0,2,3,9,11], [28,74,38,35,71,0,48])[col]
        systems=(["DataGallery + semantic layer","VERA-DATA · local","Phoenix-CLI tuned v9",
                  "Scout v2","DUO","AiWork.DataAgent"],
                 ["RS (entry A)","wmyaccept-SQL","RS (entry B)","flash-sqlite-4b",
                  "Claude Opus 4.6","VERA-DATA · local","flash-sqlite 2B"])[col]
        if not col:
            systems.append("PromptQL + Fable 5.2")
            keys.append(14)
        c.start(4+col*626,0)
        c.title(0,25,"ab"[col],("DataAgentBench","BIRD-SQL")[col],24)
        c.right(585,25,("Stratified Pass@1 (%)","Dev 20251106 EX (%)")[col],20,N,True)
        c.line(0,41,585,41,I,1.6)
        bound=([88,91,94,97,100],[66,68,70,72,74])[col]
        def loc(x):
            return 292+206*(x-bound[0])/(bound[-1]-bound[0])
        top=94
        y0=top+38*keys.index(0)
        c.box(0,y0-17,585,34,M,"none",1,4)
        for tick in bound:
            x=loc(tick)
            c.line(x,74,x,338,G,1.2,"4 5")
            c.mid(x,65,tick,17.8,N)
        for i,(idx,agent) in enumerate(zip(keys,systems)):
            xval=series[idx] if idx else local["displayed_pct"]
            y=top+i*38
            if i not in {0,keys.index(0),keys.index(0)+1}:
                c.line(1,y-19,584,y-19,S,1.4)
            c.label(8,y+6,agent,19.1,T if not idx else I,not idx)
            if not idx:
                c.diamond(loc(xval),y,9,T)
            else:
                c.dot(loc(xval),y,6.3,W,B,2.9)
            c.right(579,y+7,f"{xval:.2f}",20,T if not idx else I,True)
        c.line(0,345,585,345,G,1.7)
        c.label(3,377,f'{local["including_local"]-1} public scores',19,N)
        c.right(584,377,f'{local["higher"]} higher   /   {local["equal"]} tied   /   {local["lower"]} lower',19.5,T,True)
        c.end()
    return c


def role_effect():
    c=Art(1190,357,"A reversal is harder to observe after aggregation",
          "Left: the two mappings have identical coverage. Right: row disagreement, pair distance "
          "and marginal distance for taxi zones and boroughs, by month.")
    docs=json.loads((REPO/"docs/role-impact.json").read_text())
    c.title(1,25,"a","Two admissible plans",22.6)
    c.line(1,42,362,42,I)
    c.mid(83,80,"Declared",20,I,True)
    c.mid(264,80,"Reversed",20,I,True)
    swap(c,24,115,False)
    swap(c,205,115,True)
    c.line(4,189,358,189,G,1.7)
    c.mid(181,223,"Equal lookup coverage",21,I,True)
    c.mid(181,262,"One record can still change",19.5,N)
    c.mid(181,294,"from (A, B) to (B, A).",19.5,N)
    c.title(411,25,"b","Observed discrepancy",22.6)
    c.right(1186,25,"NYC yellow taxi · 2024",19.2,N,True)
    c.line(411,42,1188,42,I)
    for v in [0,25,50,75,100]:
        x=669+v*3.32
        c.mid(x,75,str(v)+"%",17.4,N)
        c.line(x,87,x,335,G,1.2,"3 5")
    c.right(1090,75,"Jan",18.5,B,True)
    c.right(1185,75,"Feb",18.5,T,True)
    for k,key in enumerate(("zone_id","borough")):
        y=113+133*k
        c.box(412,y-16,90,99,L if not k else S,"none",1,4)
        c.mid(457,y+39,["Zone","Borough"][k],18.1,I,True)
        for i,(metric,label) in enumerate(zip(("rows_changed","joint_mass","marginal_mass"),
                                               ("Rows","Joint TV","Marginal TV"))):
            yy=y+i*34
            c.label(517,yy+6,label,18.8,I)
            for j,record in enumerate(docs):
                r=record[key]
                v=r[metric]/r["n"]*100
                c.box(669,yy-9+j*10,v*3.32,8,[B,T][j])
                c.right((1090,1185)[j],yy+6,f"{v:.2f}",19,[B,T][j],True)
    c.line(413,211,1186,211,G,1.2)
    return c


def fixtures():
    """Round effects and their exact size-preserving control."""
    d = json.loads((REPO/"docs/fixture-roles.json").read_bytes())
    c = Art(1220, 264, "How fixture rounds expose a team role reversal",
            "All assignments change. Retaining league, season and stage raises marginal TV "
            "to 100%, versus an exact expectation of 68.42% for size-matched random rounds.")
    c.title(1,25,"a","Retained match context",24)
    c.right(549,25,"TV (%)",19,N,True)
    c.line(0,41,552,41,I)
    c.label(5,77,"Grouping",19,I,True)
    for x,label in [(322,"Groups"),(426,"Joint"),(545,"Marginal")]:
        c.right(x,77,label,19,I,True)
    for i,(key,desc) in enumerate([("pooled","None"),("league_season","League, season"),
                                   ("league_season_stage","League, season, round")]):
        h = d["levels"][key]
        y = 116+39*i
        col=T if i==2 else I
        if i==2:
            c.box(0,y-26,552,37,M,"none",1,4)
        else:
            c.line(0,y-26,552,y-26,G,1.2)
        c.label(5,y,desc,18.8,col,i==2)
        c.right(322,y,f'{h["contexts"]:,}',19,col,i==2)
        for x,kind in [(426,"joint"),(545,"marginal")]:
            c.right(x,y,f'{100*h[kind+"_mass"]/h["n"]:.2f}',19,col,i==2)
    c.label(5,242,f'{d["home_goal_cells_changed"]:,} of {d["league_team_seasons"]:,} team totals changed.  '
            f'{d["total_home_goals_each"]:,} goals in both plans.',17.4,N)
    start=597
    c.title(start,25,"b","Effect beyond group size",24)
    c.line(start,41,1218,41,I)
    c.dot(start+11,71,6,W,B,2.7)
    c.label(start+27,77,"Random allocation (exact mean)",18.5,I)
    c.diamond(start+342,71,7,T)
    c.label(start+358,77,"Actual rounds",18.5,I)
    c.right(1215,77,"Gain (pp)",18.5,N,True)
    for v in (0,25,50,75,100):
        x=728+v*3.61
        c.line(x,99,x,213,G,1.3,"3 5")
        c.mid(x,242,f"{v}%",18,N)
    for j,label in enumerate(["joint","marginal"]):
        y=122+j*66
        e = 100*d["size_control"][label]["expected_fraction"]
        r=d["levels"]["league_season_stage"]
        s=100*r[label+"_mass"]/r["n"]
        a,b=728+e*3.61,728+s*3.61
        c.label(start+2,y+6,["Joint","Marginal"][j],19,I,True)
        c.line(728,y,b,y,G,1.4)
        c.line(a,y,b,y,T,3.8)
        c.dot(a,y,6,W,B,2.8)
        c.diamond(b,y,6.7,T)
        c.right(a-13,y-9,f"{e:.2f}",19,B,True)
        c.right(1215,y+6,f"+{s-e:.2f}",20,T,True)
    return c


def matrix_fig():
    """Two complementary slices. Colour encodes only the printed metric."""
    c = Art(1216, 437, "How the evaluation population changes the result",
            "MaDI differences by domain and difficulty, and the separate KGI deterministic run by input sequence.")
    sup = json.loads((HERE/"supplement.json").read_bytes())
    c.title(0,25,"a","MaDI-Bench",24)
    c.right(574,25,"Strict fusion vs P4 (pp)",20,N,True)
    c.line(0,42,574,42,I)
    c.title(632,25,"b","KGI-Bench",24)
    c.right(1214,25,"Fact F1 after each batch (%)",20,N,True)
    c.line(632,42,1213,42,I)
    raw=scores.load()["comparisons"]["MaDI-Bench"]
    def score(q):
        return q[0]/q[1]*q[2]/q[3]*100
    for j,stage in enumerate(["Base","Easy","Medium","Hard"]):
        c.mid(198+108*j,75,stage,18.5,I,True)
    for i,domain in enumerate(("Companies","Games","Music","Papers","Products")):
        y=87+i*48
        c.label(2,y+30,domain,19.5,I)
        for j,level in enumerate(("base","easy","medium","hard")):
            _,a,b=raw[domain.lower()+"/"+level]
            delta=score(a)-score(b)
            strength=min(1,abs(delta)/14)
            color=mix(M if delta>=0 else P,T if delta>=0 else R,strength)
            c.box(146+108*j,y,104,44,color)
            c.mid(198+108*j,y+29,f"{delta:+.2f}".replace("-","−"),20,
                  W if strength>.65 else I,True)
    for i,color in enumerate([R,T]):
        x=5+i*200
        c.box(x,350,16,16,color)
        c.label(x+25,366,["P4 higher","VERA-DATA higher"][i],18.5,I)
    c.label(4,408,"One cell per task. Four variants share the domain.",19.3,N)
    grid=sup["kgi"]["fact_grid"]
    c.label(633,75,"Sequence",18.5,I,True)
    for j in range(3):
        c.mid(817+157*j,75,f"Batch {j+1}",18.5,I,True)
    order=["rdf-rdf-rdf","json-json-json","text-text-text","rdf-json-text","rdf-text-json",
           "json-rdf-text","json-text-rdf","text-rdf-json","text-json-rdf"]
    for i,route in enumerate(order):
        y=88+i*37+(7 if i>2 else 0)
        c.label(640,y+23,"  ".join(s[0].upper() for s in route.split("-")),19.1,I,True)
        for j in range(3):
            a,b=next((r[2],r[3])for r in grid if r[:2]==[route,j+1])
            fill=mix("#F5F8FC","#C8DBF6",a)
            c.box(740+157*j,y,153,34,fill)
            c.right(810+157*j,y+23,f"{100*a:.2f}",18.7,B,True)
            c.mid(820+157*j,y+23,"/",18,N)
            c.label(831+157*j,y+23,f"{100*b:.2f}",18.7,I)
    return c


def summary(mobile=False):
    data = standings.research_view()
    methods = (
        ("DataAgentBench", "Pass@1 · 54 × 5", "DataGallery + SL", "Tuned · unlisted"),
        ("BIRD", "Dev EX · 1,534", "RS · New Dev", "Dev · unlisted"),
        ("MaDI-Bench", "Strict fusion · 20", "Claude Code P4", "Rescored tables"),
        ("AutoDCWorkflow", "Answer F1 · 142", "Gemma 2 27B", "Paper, Table 7"),
        ("KGI-Bench", "Fact F1 · RDF", "RDF_llm", "Flash port"),
        ("LakeBench", "P@10 · 3,171", "DeepJoin", "Enhanced port"),
        ("ELT-Bench", "Tables · 202", "OpenHands SDK", "Local port"),
        ("DataPrep-Bench", "Pearson r · 3 domains", "DAS", "Local features"),
    )
    c=Art(394 if mobile else 1150, 1040 if mobile else 728, "VERA-DATA research outcomes",
        "Eight separate studies. Bar lengths compare each result with its named reference. "
        "The first two use public scores. Neither local result is listed. No cross-study average.")
    edge = c.w - 14
    if mobile:
        c.label(12,25,"VERA-DATA",20,I,True)
        c.right(edge,24,"Eight studies  /  23 Dec 2026",14,N)
        c.line(12,40,edge,40,I)
    else:
        c.label(14,32,"VERA-DATA",26,I,True)
        c.label(193,32,"Measured outcomes in eight studies",23,N)
        c.right(edge,32,"Research builds   /   23 December 2026",18,N)
        c.line(14,52,edge,52,I,2)
        for x, title in [(14,"Study"), (240,"Scoring unit"), (838,"Reference")]:
            c.label(x,82,title,18,N,True)
        for x, title, clr in [(648,"Ours",T), (783,"Ref.",N), (1131,"Gap",I)]:
            c.right(x,82,title,18,clr,True)
        c.box(568,70,21,8,T)
        c.box(705,70,21,8,N)
        c.line(14,95,edge,95)
    for idx,(key,metric,comparison,scope) in enumerate(methods):
        row=data[key]
        corr=row["unit"]=="r"
        places=4 if corr else 2
        unit="" if corr else "%"
        gap=f'{row["difference"]:+.{places}f}'.replace("-","−")+(" r" if corr else " pp")
        if mobile:
            y=48+idx*116
            c.label(12,y+18,key if key!="ELT-Bench" else "ELT-Bench++",17.5,I,True)
            c.right(edge,y+18,metric,14.6,N)
            c.label(12,y+46,"VERA-DATA",14.5,T,True)
            c.label(12,y+69,comparison,14.4,N)
            c.label(12,y+94,scope,14,N)
            c.right(edge,y+94,gap,14.5,I,True)
            axis,width=162,133
            c.line(12,y+105,edge,y+105,G,1.15)
        else:
            y=97+idx*71
            if idx < 2:
                c.box(14,y,1122,69,"#F3F7FC")
            c.label(20,y+31,key if key!="ELT-Bench" else "ELT-Bench++",21,I,True)
            c.label(20,y+54,scope,17,N)
            t,den=metric.split(" · ")
            c.label(240,y+31,t,19,I)
            c.label(240,y+54,den,17,N)
            c.label(838,y+42,comparison,18.5,N,True)
            c.right(1131,y+42,gap,18.6,I,True)
            axis,width=365,170
            c.line(14,y+70,edge,y+70,G,1.1)
        for j,(k,clr) in enumerate((("nexus",T),("comparator",N))):
            value=row[k]
            yy=y+(36+23*j if mobile else 24+15*j)
            c.box(axis,yy,width,8,G if mobile else "#E0E7ED",rad=1)
            c.box(axis,yy,width*(value if corr else value/100),8,clr,rad=1)
            c.right(edge if mobile else (648,783)[j], yy+10 if mobile else y+42,
                    f"{value:.{places}f}"+unit,16 if mobile else 21.5,clr,not j)
    if mobile:
        c.label(12,995,"DAB is tuned. BIRD reuses development queries.",14,N)
        c.label(12,1019,"Neither is officially ranked. pp = percentage points.",14,N)
    else:
        c.label(14,691,"DAB used benchmark feedback. SL = semantic layer. BIRD reused Dev candidates. Neither local score is listed.",17,I,True)
        c.label(14,716,"Each pair has its own protocol. Scales start at zero and end at 100% or r = 1. Gaps are percentage points (pp) or differences in r.",16,N)
    return c


def sensitivity_figure():
    """Group sensitivity at original precision. Separate generated SQL from pooled SQL."""
    from recalculate import run
    metrics = run()["sensitivity"]
    c = Art(602, 316, "Leaving out one dataset at a time",
            "VERA-DATA minus each reference in percentage points. DAB intervals cross zero. "
            "BIRD direct generation trails the AskData and CHESS ports for every deletion.")
    x = lambda v: 194 + 37*(v+5)
    c.label(0,24,"Reference",20,I,True)
    c.mid(378,24,"Difference (pp)",20,I,True)
    c.right(600,24,"Full",20,I,True)
    c.line(0,37,600,37,I,1.8)
    for v in (-4, -2, 0, 2, 4):
        c.line(x(v),46,x(v),281,N if not v else G,1.9 if not v else 1.35,"" if not v else "3 4")
        c.mid(x(v),306, (f"{v:+d}" if v else "0").replace("-", "−"),18,N)
    arms = [
        ("dab","DataGallery + semantic layer","DataGallery + SL"),
        ("dab","Phoenix-CLI tuned v9","Phoenix v9"),
        ("dab","Scout v2 (OceanBase Lab)","Scout v2"),
        ("bird","AskData","AskData port"),
        ("bird","CHESS","CHESS port")]
    for j,(key,method,name) in enumerate(arms):
        m=metrics[key][method]
        y=91+33*j+(55 if j>=3 else 0)
        if j in (0,3):
            c.label(0,y-24,"DAB" if not j else "BIRD · generator",19,I,True)
        if j==3:
            c.line(0,y-53,600,y-53,G,1.3)
        col=B if j<3 else R
        c.label(0,y+6,name,18.7,N)
        c.line(x(m["lower"]),y,x(m["upper"]),y,col,3)
        for v in [m["lower"],m["upper"]]:
            c.line(x(v),y-6,x(v),y+6,col,2.2)
        c.diamond(x(m["full"]),y,7.5,col)
        c.right(600,y+6,f'{m["full"]:+.2f}'.replace("-","−"),19.5,col,True)
    return c


def clinical():
    from recalculate import icu, read
    d = icu(read(REPO/"docs/icu-stays.json"))
    c = Art(1240, 350, "Lab records in the first day of a unit stay",
            "Left: schematic, not patient records. Right: three rules for counting unit stays "
            "with at least one qualifying laboratory row in the eICU-CRD Demo.")
    c.title(4, 28, "a", "Two stays in one admission")
    c.title(611, 28, "b", "Stays with a recorded draw")
    c.right(1234, 28, f'eICU  ·  n = {d["eligible"]:,}', 20, N)
    c.line(4, 43, 578, 43, I, 1.8)
    c.line(611, 43, 1236, 43, I, 1.8)
    c.label(6, 76, "Illustration", 19, N, True)
    c.right(568, 76, "Hours from each unit entry", 19, N)
    xh = lambda h: 117+18*h
    for hour in (0, 8, 16, 24):
        x = xh(hour)
        c.line(x, 114, x, 277, G, 1.4, "4 5")
        c.mid(x, 105, str(hour), 19, N)
    for y, name, hours in ((162, "Stay A", 24), (241, "Stay B", 8)):
        c.label(6, y+6, name, 22, I, True)
        c.line(xh(0), y, xh(24), y, G, 2)
        c.box(xh(0), y-9, 18*hours, 18, M)
        c.line(xh(0), y, xh(hours), y, T, 3.5)
        c.line(xh(hours), y-12, xh(hours), y+12, T, 3)
    c.dot(xh(6), 162, 8.5, T, W, 2)
    c.mid(xh(6), 140, "Draw at 6 h", 19.5, T, True)
    c.right(xh(24), 140, "24 h limit", 18.5, N)
    c.mid(xh(8), 218, "Exit at 8 h", 19.5, T, True)
    c.line(xh(14)-7,234,xh(14)+7,248,R,3.8)
    c.line(xh(14)-7,248,xh(14)+7,234,R,3.8)
    c.label(xh(14)+15, 248, "Draw at 14 h", 19.5, R, True)
    c.box(4,296,572,48,S,rad=5)
    c.label(17,327,"A qualifies. The draw in B falls after exit.",20.5,I,True)
    c.label(613,83,"Counting rule",19,N,True)
    c.right(881,83,"Stays",19,N,True)
    c.right(1234,83,"Share",19,N,True)
    x = lambda v: 923 + (v-90)*34
    for v in (90,92,94,96):
        c.line(x(v),106,x(v),273,G,1.5,"4 5")
        c.mid(x(v),83,str(v),18.7,N)
    rows = [("By stay, before exit", d["stays_with_record"]),
            ("Ignore early exit", d["without_exit_stays"]), ("Pool by admission", d["pooled_stays"])]
    for i,(name,numerator) in enumerate(rows):
        y=133+i*60
        color=T if i==0 else R
        c.label(613,y+7,name,20.7,T if i==0 else I,i==0)
        c.right(881,y+7,f"{numerator:,}",21.3,I,True)
        c.line(x(90),y,x(96),y,G,1.5)
        v = d["percent"][i]
        if i==0:
            c.line(x(v),y,x(v),263,T,1.6,"4 5")
            c.diamond(x(v),y,9,T)
        else:
            c.line(x(d["percent"][0]),y,x(v),y,R,2.8)
            c.dot(x(v),y,7,W,R,3.2)
        c.right(1234,y+7,f"{v:.2f}%",21.8,color,True)
    c.box(611,296,625,48,M,rad=5)
    c.label(624,327,f'Pooling adds {d["pooled_excess"]} stays across {d["affected_admissions"]} admissions.',20.5,T,True)
    return c


def render(paths):
    import subprocess
    from svglib.fonts import register_font
    from reportlab.graphics import renderPDF
    from svglib.svglib import svg2rlg
    from io import BytesIO
    for weight in ("Regular","Bold","Italic","BoldItalic"):
        filename = "Lato-"+weight+".ttf"
        dest = subprocess.check_output(["kpsewhich",filename], text=True).strip()
        register_font("Lato", dest, weight="bold" if "Bold" in weight else "normal",
                      style="italic" if "Italic" in weight else "normal")
    for src in paths:
        body = src.read_text(encoding="utf-8").replace(FONT, "Lato")
        vector = svg2rlg(BytesIO(body.encode()))
        renderPDF.drawToFile(vector, str(ART/(src.stem+".pdf")), title=src.stem, author="VERA AI")


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--pdf", action="store_true")
    args = options.parse_args()
    paths = []
    paths.append(system().save("engine-en",copy="engine-en.svg"))
    engine_mobile().save("engine-mobile",copy="engine-mobile-en.svg")
    for mobile in (False, True):
        summary(mobile).save("benchmarks",copy="benchmarks"+("-mobile" if mobile else "")+"-en.svg")
    paths.extend([public_context().save("context"),role_effect().save("role-effect"),
                  fixtures().save("fixture-rounds"),matrix_fig().save("domains")])
    sys.path.insert(0, str(HERE))
    paths.append(sensitivity_figure().save("sensitivity"))
    paths.append(clinical().save("icu-stays"))
    if args.pdf:
        render(paths)


if __name__ == "__main__":
    main()

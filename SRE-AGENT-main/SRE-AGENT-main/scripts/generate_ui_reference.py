from pathlib import Path
from xml.sax.saxutils import escape


OUT = Path(__file__).resolve().parents[1] / "sre-platform" / "ui-reference"
W, H = 1440, 900

ROLES = {
    "viewer": {"name": "viewer.sre", "initial": "V", "banner": "VIEW ONLY  ·  Monitor health, benchmark results and logs. Diagnosis and remediation require an operator account.", "color": "#94671f"},
    "operator": {"name": "operator.sre", "initial": "O", "banner": "OPERATOR ACCESS  ·  Diagnose incidents and approve fixes. Fault injection and benchmark runs are admin-only.", "color": "#287b70"},
    "admin": {"name": "admin.sre", "initial": "A", "banner": "ADMIN ACCESS  ·  Full console access, including local fault injection and benchmark controls.", "color": "#285d45"},
}

CSS = """
<style>
text{font-family:Inter,'Segoe UI',Arial,sans-serif;fill:#23362e}.bg{fill:#f4f7f4}.side{fill:#153d32}.top{fill:#fff}.card{fill:#fff;stroke:#dfe8e1;stroke-width:1}.navtext{font-size:13px;fill:#d6e5db}.navactive{fill:#294f42}.brand{font-size:16px;font-weight:800;letter-spacing:1.5px;fill:#f1faf4}.smallcap{font-size:10px;letter-spacing:1.4px;fill:#8eac9c}.title{font-size:20px;font-weight:700;fill:#173d32}.label{font-size:10px;letter-spacing:1px;fill:#75837b}.value{font-size:25px;font-weight:750;fill:#173d32}.sub{font-size:11px;fill:#77847c}.ctitle{font-size:14px;font-weight:700;fill:#173d32}.body{font-size:12px;fill:#34463d}.tiny{font-size:10px;fill:#78867e}.green{fill:#2f805f}.teal{fill:#287f83}.button{fill:#2f805f}.button2{fill:#287f83}.buttonLight{fill:#fff;stroke:#d8e3da}.buttonText{fill:#fff;font-size:11px;font-weight:700}.btnlighttext{fill:#28513e;font-size:11px;font-weight:700}.pill{fill:#e7f3e9}.pilltext{fill:#28674a;font-size:10px;font-weight:700}.warnpill{fill:#fff1d9}.warntext{fill:#97651c;font-size:10px;font-weight:700}.rule{stroke:#e8eee9;stroke-width:1}.mono{font-family:Consolas,monospace;font-size:10px}.headerpill{fill:#e5f2e8}.headertext{fill:#28694b;font-size:11px;font-weight:700}.barbg{fill:#edf2ed}.bar{fill:#78b493}.rowtext{font-size:11px}.headcell{font-size:9px;letter-spacing:.7px;fill:#78857e;font-weight:700}.rolebox{fill:#e8efe9}.roleactive{fill:#fff;stroke:#dce6dd;stroke-width:1}.roletext{font-size:10px;font-weight:700;fill:#617066}.roleactiveText{fill:#183d32}.tabactive{fill:#e6f0e8}.tabtext{font-size:11px;font-weight:650;fill:#617168}.tabactiveText{fill:#173d32}.badge{fill:#153d32}.avatar{fill:#c3e1cf}.avatarText{font-size:12px;font-weight:800;fill:#153d32}.darklog{fill:#173a30}.logtext{font-family:Consolas,monospace;font-size:10px;fill:#dcebe1}.logwarn{fill:#ffd17b}.logerr{fill:#ff9f91}
</style>"""


def rect(x, y, w, h, cls="card", rx=12):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" class="{cls}"/>'


def text(x, y, value, cls="body", anchor="start"):
    return f'<text x="{x}" y="{y}" text-anchor="{anchor}" class="{cls}">{escape(str(value))}</text>'


def button(x, y, label, width=145, style="button"):
    return f'<rect x="{x}" y="{y}" width="{width}" height="34" rx="8" class="{style}"/>' + text(x + width / 2, y + 22, label, "buttonText" if style in {"button", "button2"} else "btnlighttext", "middle")


def shell(role, section):
    r = ROLES[role]
    title = {"operations": "Incident Operations", "benchmarks": "Benchmarks & ML Analytics", "audit": "Audit Trail & Live Logs"}[section]
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">{CSS}{rect(0,0,W,H,"bg",0)}']
    s += [rect(0,0,224,H,"side",0), '<circle cx="43" cy="43" r="16" fill="none" stroke="#c8e8d4" stroke-width="2"/><path d="M30 43h8l4-10 7 20 5-10h7" fill="none" stroke="#c8e8d4" stroke-width="2"/>', text(70,49,"SRE-AGENT","brand"), text(24,100,"WORKSPACE","smallcap")]
    for i, (key, label) in enumerate((("operations","Incident Operations"),("benchmarks","Benchmarks & ML"),("audit","Audit Trail & Logs"))):
        y = 119 + i*49
        if key == section: s.append(rect(12,y,200,40,"navactive",8))
        glyph = {"operations":"◉","benchmarks":"▥","audit":"≋"}[key]
        s += [text(29,y+25,glyph,"navtext"), text(54,y+25,label,"navtext")]
    s += ['<line x1="20" y1="828" x2="204" y2="828" stroke="#3b6053"/>', '<circle cx="42" cy="863" r="17" class="avatar"/>', text(42,867,r["initial"],"avatarText","middle"), text(68,858,r["name"],"navtext"), text(68,876,role.upper(),"smallcap")]
    s += [rect(224,0,W-224,76,"top",0), text(260,45,title,"title"), '<circle cx="1255" cy="37" r="5" fill="#44a176"/>', rect(1268,20,139,34,"headerpill",17), text(1337,42,"200 OK  ·  LIVE","headertext","middle")]
    # Role selector, included in every reference for comparison.
    s += [text(260,104,"ROLE PREVIEW","label"), rect(1190,86,218,38,"rolebox",9)]
    for i, item in enumerate(("viewer","operator","admin")):
        x=1194+i*70
        if item == role: s.append(rect(x,90,68,30,"roleactive",7))
        s.append(text(x+34,110,item.capitalize(),"roleactiveText" if item==role else "roletext","middle"))
    if role != "admin":
        s += [rect(260,120,1148,34,"card",7), f'<rect x="260" y="120" width="5" height="34" rx="2" fill="{r["color"]}"/>', text(278,142,r["banner"],"tiny")]
        tab_y=168
    else:
        s += [rect(260,120,1148,34,"card",7), f'<rect x="260" y="120" width="5" height="34" rx="2" fill="{r["color"]}"/>', text(278,142,r["banner"],"tiny")]
        tab_y=168
    for i,(key,label) in enumerate((("operations","Overview"),("benchmarks","Benchmarks & ML"),("audit","Audit Trail & Logs"))):
        x=260+i*145
        if key==section:s.append(rect(x,tab_y,136,34,"tabactive",7))
        s.append(text(x+68,tab_y+22,label,"tabactiveText" if key==section else "tabtext","middle"))
    return s, tab_y+48


def operations(role):
    s,y=shell(role,"operations")
    if role=="viewer":
        s += [button(260,y,"Check Service · read only",185,"buttonLight"), button(455,y,"Diagnosis · operator role",190,"buttonLight"), button(655,y,"Propose Fix · operator role",190,"buttonLight")]
    else:
        s += [button(260,y,"1. Check Service",145),button(415,y,"2. Run AI Diagnosis",165,"button2"), '<rect x="590" y="%s" width="136" height="34" rx="8" class="buttonLight"/>'%y,text(658,y+22,"UCB bandit  ▾","btnlighttext","middle"),button(736,y,"3. Propose Fixes",145)]
    y+=48
    # Pipeline
    s.append(rect(260,y,1148,77,"card"));
    labels=["Check service","Diagnose","Review fix","Verify recovery"]
    for i,l in enumerate(labels):
        x=286+i*278; fill="#2f805f" if i==0 else "#e9f0ea"; fg="#fff" if i==0 else "#2f805f"
        s += [f'<circle cx="{x+11}" cy="{y+27}" r="12" fill="{fill}"/>', f'<text x="{x+11}" y="{y+31}" text-anchor="middle" style="font:700 10px Arial;fill:{fg}">{i+1}</text>', text(x+32,y+31,l,"body")]
        if i<3:s.append(f'<line x1="{x+148}" y1="{y+27}" x2="{x+260}" y2="{y+27}" stroke="#e4ebe5" stroke-width="2"/>')
    y+=92
    vals=[("SERVICE HEALTH","Degraded","dependency fault detected"),("API LATENCY · P95","842 ms","4.2× above baseline"),("5XX ERROR RATE","2.8 /s","last 5 minutes"),("ACTIVE MODEL","Interaction ML","trained · 51 samples")]
    for i,(a,b,c) in enumerate(vals):
        x=260+i*292; s.append(rect(x,y,276,108)); s += [text(x+17,y+25,a,"label"),text(x+17,y+61,b,"value" if i<3 else "ctitle"),text(x+17,y+86,c,"sub")]
    y+=124
    # Main diagnosis and incident cards
    s.append(rect(260,y,720,350));s.append(rect(994,y,414,350));s += [text(280,y+28,"Incident diagnosis","ctitle"),rect(280,y+44,680,64,"warnpill",9),text(296,y+69,"HIGH SIGNAL","warntext"),text(405,y+70,"Cache connection unavailable","body"),text(405,y+91,"Redis health checks failing · confidence 92%","sub"),text(280,y+137,"Ranked remediation candidates","ctitle")]
    for j,(action,risk,prob,mttr) in enumerate((("restart_cache_service","R2","88%","6.8 s"),("restore_cache_connection","R1","71%","3.1 s"))):
        yy=y+157+j*78
        s += [f'<line x1="280" y1="{yy}" x2="960" y2="{yy}" class="rule"/>',rect(282,yy+16,38,24,"warnpill",5),text(301,yy+32,risk,"warntext","middle"),text(334,yy+30,action,"body"),text(334,yy+49,f"Target: Redis · estimated MTTR {mttr}","tiny"),text(728,yy+30,f"Recovery {prob}","tiny"),rect(728,yy+38,87,5,"barbg",3),f'<rect x="728" y="{yy+38}" width="{int(87*int(prob[:-1])/100)}" height="5" rx="3" class="bar"/>']
        if role=="viewer":s += [button(830,yy+17,"Operator role",112,"buttonLight")]
        elif risk=="R2" and role=="operator":s += [button(830,yy+17,"Hold to approve",112)]
        else:s += [button(830,yy+17,"Approve & execute",112)]
    s += [text(280,y+330,"Safety-gated · successful recovery is verified with 20 paced HTTP probes.","tiny"),text(1015,y+28,"Current incident","ctitle"),text(1015,y+61,"Cache dependency degradation","body"),text(1015,y+84,"INC-2408 · opened 14:32","tiny"),text(1015,y+113,"Impact","label"),text(1015,y+136,"API summary requests affected","body")]
    if role=="admin":
        s += [text(1015,y+180,"LOCAL FAULT INJECTION","label"),rect(1015,y+196,174,44,"card",8),text(1030,y+223,"●   cache_unavailable","body"),rect(1200,y+196,180,44,"card",8),text(1215,y+223,"○   api_latency","body"),text(1015,y+268,"Admin controls · faults are local and reversible.","tiny")]
    else:
        msg="Fault controls are admin-only." if role=="operator" else "Read-only · fault controls hidden for this role."
        s += [rect(1015,y+180,364,76,"rolebox",8),text(1030,y+207,msg,"tiny"),text(1030,y+229,"Prometheus · PostgreSQL · Redis","tiny")]
    return s


def benchmarks(role):
    s,y=shell(role,"benchmarks")
    if role=="admin":s += [button(260,y,"Run Training Suite",155,"button2"),'<rect x="425" y="%s" width="184" height="34" rx="8" class="buttonLight"/>'%y,text(517,y+22,"15 repetitions / scenario  ▾","btnlighttext","middle"),button(620,y,"Run Comparison Suite",180),button(1290,y,"Refresh Results",118,"buttonLight")]
    else:s += [text(260,y+22,"Saved benchmark results · read only","sub"),button(1290,y,"Refresh Results",118,"buttonLight")]
    y+=50
    stats=[("BEST POLICY · SUCCESS","95.8%","UCB bandit · 92 / 96"),("RUNBOOK BASELINE","95.8%","92 / 96 incidents"),("ML RANKER","88.5%","85 / 96 incidents"),("MEAN RECOVERY TIME","7.6 s","successful UCB runs")]
    for i,(a,b,c) in enumerate(stats):
        x=260+i*292;s.append(rect(x,y,276,111));s += [text(x+16,y+26,a,"label"),text(x+16,y+65,b,"value"),text(x+16,y+91,c,"sub")]
    y+=128;s.append(rect(260,y,704,390));s.append(rect(980,y,428,390));s += [text(280,y+29,"Policy comparison · hard benchmark","ctitle")]
    cols=[("POLICY",280),("SUCCESS",475),("95% CI",618),("MEAN MTTR",820)]
    for name,x in cols:s.append(text(x,y+62,name,"headcell"))
    rows=[("UCB bandit","92 / 96 · 95.8%","89.8–98.4%","7.61 s"),("Runbook","92 / 96 · 95.8%","89.8–98.4%","7.36 s"),("ML ranker","85 / 96 · 88.5%","80.6–93.5%","7.03 s"),("Naive cheapest","54 / 96 · 56.2%","46.3–65.7%","7.63 s")]
    for j,row in enumerate(rows):
        yy=y+96+j*53;s.append(f'<line x1="280" y1="{yy-18}" x2="940" y2="{yy-18}" class="rule"/>')
        for (value,(_,x)) in zip(row,cols):s.append(text(x,yy,value,"rowtext"))
    s += [text(280,y+335,"Live faults · noisy evidence · two-action incidents · drift","tiny"),text(280,y+358,"Small scenario sample; intervals are wide.","tiny"),text(1002,y+29,"Recovery success by policy","ctitle")]
    labels=["UCB","Runbook","ML","Naive"]; rates=[95.8,95.8,88.5,56.2]
    for i,(label,rate) in enumerate(zip(labels,rates)):
        x=1020+i*91; bh=180*rate/100; base=y+285
        s += [f'<rect x="{x}" y="{base-bh}" width="50" height="{bh}" rx="6" class="bar"/>',text(x+25,base-bh-8,f"{rate}%","tiny","middle"),text(x+25,base+20,label,"tiny","middle")]
    s += [text(1002,y+348,"Hard benchmark results · 96 incidents per policy","tiny")]
    return s


def audit(role):
    s,y=shell(role,"audit")
    s.append(rect(260,y,556,330));s.append(rect(830,y,578,330));s += [text(280,y+28,"Incident timeline","ctitle"),text(790,y+28,"Last 24 hours","tiny","end"),text(850,y+28,"Remediation history","ctitle")]
    incidents=[("14:32","Cache connection unavailable","INC-2408 · opened · admin console","OPEN",True),("14:19","API latency returned to normal","INC-2407 · recovered in 8.4 s","RESOLVED",False),("13:54","Database connection restored","INC-2405 · recovered in 11.2 s","RESOLVED",False)]
    for i,(tm,title,detail,status,open_) in enumerate(incidents):
        yy=y+80+i*76;s.append(f'<line x1="280" y1="{yy+23}" x2="796" y2="{yy+23}" class="rule"/>');s += [text(280,yy,tm,"mono"),text(340,yy,title,"rowtext"),text(340,yy+19,detail,"tiny"),rect(715,yy-17,77,23,"warnpill" if open_ else "pill",12),text(753,yy-2,status,"warntext" if open_ else "pilltext","middle")]
    headers=[("TIME",850),("ACTION",915),("POLICY",1125),("OUTCOME",1240)]
    for label,x in headers:s.append(text(x,y+66,label,"headcell"))
    runs=[("14:19","restart_api_worker","ucb_bandit","SUCCESS"),("13:54","restore_db_connection","runbook","SUCCESS"),("13:31","flush_cache_keys","ml_ranker","FAILED")]
    for i,row in enumerate(runs):
        yy=y+101+i*53;s.append(f'<line x1="850" y1="{yy-19}" x2="1388" y2="{yy-19}" class="rule"/>')
        for j,v in enumerate(row):s.append(text(headers[j][1],yy,v,"rowtext"))
    s.append(rect(260,y+348,1148,265,"darklog"));s += [text(280,y+377,"Live application logs","ctitle"),text(1385,y+377,"STREAMING · 2 SEC","smallcap","end")]
    logs=[("14:32:08","WARN","redis | cache_unavailable","Redis health check exceeded 2s timeout","logwarn"),("14:32:07","ERROR","api | dependency_timeout","/api/summary returned 503","logerr"),("14:31:54","INFO","prometheus | scrape","scrape completed · 14 metrics collected","logtext"),("14:31:50","INFO","auth | session","operator login accepted","logtext")]
    for i,(tm,lvl,src,msg,color) in enumerate(logs):
        yy=y+414+i*37;s += [text(280,yy,tm,"logtext"),text(356,yy,lvl,color),text(417,yy,src,"logtext"),text(665,yy,msg,"logtext")]
    s += [text(280,y+594,"Role-based access enforced by the API · Audit rows identify authenticated actors.","smallcap")]
    return s


def write_svg(role, section):
    draw={"operations":operations,"benchmarks":benchmarks,"audit":audit}[section](role)
    return "\n".join(draw+["</svg>"])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    names={"operations":"incident-operations","benchmarks":"benchmarks-ml","audit":"audit-trail-logs"}
    for role in ROLES:
        for section in names:
            (OUT/f"{role}-{names[section]}.svg").write_text(write_svg(role,section),encoding="utf-8")
    # A visual index sheet lets the redesign work start from a single overview.
    cw,ch=1680,1240
    cells=[]
    cells += [f'<svg xmlns="http://www.w3.org/2000/svg" width="{cw}" height="{ch}" viewBox="0 0 {cw} {ch}">{CSS}{rect(0,0,cw,ch,"bg",0)}',text(48,52,"SRE-AGENT  ·  ROLE UI REFERENCE SET","title")]
    cells += [text(48,82,"Static design previews based on the current console and its viewer, operator, and admin access rules.","sub")]
    colw,rowh=510,342
    for ri,role in enumerate(ROLES):
        cells += [text(48,135+ri*365,role.capitalize(),"ctitle")]
        for ci,section in enumerate(names):
            x=48+ci*540;y=151+ri*365
            file=f"{role}-{names[section]}.svg"
            cells += [f'<image href="{file}" x="{x}" y="{y}" width="{colw}" height="{rowh}" preserveAspectRatio="xMidYMid meet"/>',f'<rect x="{x}" y="{y}" width="{colw}" height="{rowh}" rx="8" fill="none" stroke="#d7e2d9"/>',text(x+6,y+rowh+19,names[section].replace("-"," ").title(),"tiny")]
    cells += ["</svg>"]
    (OUT/"gallery.svg").write_text("\n".join(cells),encoding="utf-8")
    print(f"Wrote 9 role screenshots and gallery to {OUT}")


if __name__ == "__main__":
    main()

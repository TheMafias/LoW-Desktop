"""Generate an offline report and audit tables from reign_trial.py's JSON lines."""
import csv
from collections import Counter
from statistics import median
from html import escape as esc
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT/"reports"/"twenty-years"
SOURCE = ROOT/".local"/"reigns20.jsonl"


def save(name,fields,rows):
    with (DEST/(name+".csv")).open("w",newline="",encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(fields)
        writer.writerows(rows)


def seats(houses):
    return {h["region"]:n for n,h in houses.items() if h["rank"]=="Warden"}


def monarch(houses):
    return next(n for n,h in houses.items() if h["rank"]=="King")


def title_list(items):
    return ", ".join(items or []) or "No active council"


def analyze(log):
    changes, wars, successions, warnings, coups, activities, snapshots = ([] for _ in range(7))
    opening = seats(log[0][2])
    by_region = {region:[(0,owner)] for region,owner in sorted(opening.items())}
    for i,(week,date,houses,events) in enumerate(log):
        assert week==i
        if not i:
            continue
        old = log[i-1][2]
        king = monarch(houses)
        if king != monarch(old):
            coups.append([week,date,monarch(old),king])
        incumbents = seats(houses)
        last = seats(old)
        assert set(incumbents)==set(opening)
        for event in events:
            if event[0]=="politics":
                activities.append([week,date,*event[1:]])
            if event[0]=="war":
                _,a,b,cause,crown=event
                wars.append([week,date,a,b,cause,crown,b==crown and cause in ("revolt","succession","crown")])
        for region,n in incumbents.items():
            transfers = [e[2:] for e in events if e[:2]==["office",region]]
            previous = last[region]
            for src,dst,why in transfers:
                assert previous==src
                changes.append([week,date,region,src,dst,why])
                by_region[region].append((week,dst))
                previous=dst
            if previous!=n:
                assert king != monarch(old)
                changes.append([week,date,region,previous,n,"Crown changed hands"])
                by_region[region].append((week,n))
        for n,h in houses.items():
            prior = old[n]
            if h["due"] and h["due"]!=prior["due"]:
                warnings.append([week,date,n,king,h["allegiance"]])
            if prior["ruler"]!=h["ruler"]:
                successions.append((week,date,n,prior,h))
        w = [h for h in houses.values() if h["rank"]=="Warden"]
        snapshots.append([week,date,king,houses[king]["name"],houses[king]["legitimacy"],
                          min(v["allegiance"] for v in w),sum(bool(v["due"]) for v in w),
                          sum(bool(h["goals"]) for h in houses.values()),
                          sum(bool(h["goals"]) and h["goals"][0]=="Lead the kingdom" for h in w)])
    return by_region,changes,wars,successions,warnings,coups,activities,snapshots


def rebellion_details(log):
    # A warden answering a call is not the original declarant. Several primary
    # declarations can overlap even when the Crown negotiates separate peaces.
    active, last, history = {}, {}, []
    for week,date,houses,events in log:
        for ev in events:
            if ev[0] not in ("war","end"):
                continue
            a,b,reason = ev[1:4]
            key = tuple(sorted([a,b]))
            if ev[0]=="end" and key in active:
                row = active.pop(key)
                row[4:6] = [week,week-row[0]]
                last[key] = week
            if ev[0]=="war" and b==ev[4] and reason in ("revolt","succession","crown"):
                assert key not in active
                before = log[week-1][2]
                goal = (before[a]["goals"] or ["No council"])[0]
                record = [week,date,a,b,"Open","—",week-last[key] if key in last else "—",goal,
                          before[a]["allegiance"],before[b]["legitimacy"],reason]
                active[key] = record
                history.append(record)
    return history


def intervals(log,changes,rebels,coups):
    periods=[]
    for yr in range(1000,1020,5):
        def bucket(events):
            return [r for r in events if yr<=min(1019,int(r[1][:4]))<yr+5]
        attacks = bucket(rebels)
        periods.append([f"{yr}–{yr+4}",len(bucket(changes)),len(attacks),
                        len({r[2] for r in attacks}),len(bucket(coups))])
    return periods


def timeline(challenges,counts,weeks):
    """One row per initial challenger. Show elapsed weeks even for unfinished wars."""
    lines=[]
    for n,count in counts.most_common():
        spans=[]
        for week,_,a,king,end,_,_,goal,*_ in challenges:
            if a!=n:
                continue
            finish = end if isinstance(end,int) else weeks+1
            tip = f"{a} against {king} · Week {week} to {end} · {goal}"
            spans.append(f'<span class="attack" title="{esc(tip)}" style="left:{(week-1)*100/weeks:.4f}%;width:{max(1,finish-week)*100/weeks:.4f}%"></span>')
        lines.append(f'<div class="line"><b>{n}</b><div class="track">{"".join(spans)}</div><strong>{count}</strong></div>')
    return "".join(lines)


def report(log,reigns,uprisings):
    DEST.mkdir(exist_ok=True,parents=True)
    by_region,changes,wars,successions,warnings,coups,activities,snapshots = analyze(log)
    weeks = log[-1][0]
    rebels = [e for e in wars if e[-1]]
    challenges=rebellion_details(log)
    assert len(challenges)==len(rebels)
    periods=intervals(log,changes,rebels,coups)
    counts=Counter(x[2] for x in rebels)
    durations = [row[5] for row in challenges if row[4]!="Open"]
    attack_weeks = {t for r in challenges for t in range(r[0],weeks+1 if r[4]=="Open" else r[4])}
    print("rebel houses",counts,"weeks in revolt",len(attack_weeks),"durations",durations,"periods",periods)
    save("royal-rebellions",["Week","Date","Rebel","Crown","Last week (exclusive)","Duration","Weeks since last peace","Prior ambition","Prior oath","Prior legitimacy","Cause"],challenges)
    save("periods",["Years","Wardens replaced","Rebellions","Rebel houses","Royal transfers"],periods)
    save("monarchs",["Week","Date","Outgoing","Incoming"],coups)
    assert weeks==1044 and len(log)==weeks+1
    assert sum(len(r)-1 for r in reigns.values())==len(successions)
    causes = {k:[x.get("reason","") for x in entries[:-1]] for k,entries in reigns.items()}
    save("appointments",["Week","Date","Region","Previous house","New house","Reason"],changes)
    save("wars",["Week","Date","Initiator","Target","Cause","Current Crown","Against Crown"],wars)
    save("warnings",["Week","Date","Challenger","Crown","Allegiance"],warnings)
    save("politics",["Week","Date","House","Action","Result"],activities)
    save("weekly",["Week","Date","Crown","Monarch","Legitimacy","Lowest warden allegiance","Warnings","AI councils","Wardens seeking Crown"],snapshots)
    save("uprisings",["Week","Rebel","House","Won"],[[x["turn"]//7,x["attacker"],x["defender"],x["won"]] for x in uprisings])
    succession_rows, cards = [], []
    for w,date,n,old,h in successions:
        cause = causes[n.lower()].pop(0)
        states = []
        for delta in [-1,0,26,52,104]:
            if w+delta>weeks:
                continue
            v = log[w+delta][2][n]
            if delta>0 and v["ruler"]!=h["ruler"]:
                continue
            goals = v["goals"] or ["No active council"]
            label = {-1:"Last council",0:"First council",26:"26 weeks later",52:"52 weeks later",104:"104 weeks later"}[delta]
            succession_rows.append([n,w,date,cause,label,w+delta,v["rank"],v["name"],title_list(v["style"]),*goals,
                                    *([""]*(3-len(goals))),v["priority"],v["land"]])
            states.append([label,v["name"],v["rank"],title_list(v["style"]),goals[0],title_list(goals[1:]) if len(goals)>1 else "—",v["priority"] or "—"])
        cards.append(f'<h3>House {n} · Week {w} · {date}</h3><p>{old["name"]} {cause}. {h["name"]} took over.</p>'+
                     table(["Council","Ruler","Office","Personality","Primary ambition","Secondary ambitions","Immediate priority"],states))
    save("successions",["House","Week","Date","Cause","Checkpoint","Council week","Office","Ruler","Personality","Primary","Secondary 1","Secondary 2","Priority","Towns"],succession_rows)
    valid = [x for x in successions if x[3]["goals"] and x[4]["goals"]]
    changed = sum(o["goals"][0]!=h["goals"][0] for _,_,_,o,h in valid)
    comparisons = Counter()
    for left,right in zip(log,log[1:]):
        for name,b in right[2].items():
            a=left[2][name]
            if not (a["goals"] and b["goals"]):
                continue
            key = "Succession" if a["ruler"]!=b["ruler"] else "Title change" if a["rank"]!=b["rank"] else "Same ruler and rank"
            comparisons[key,"weeks"] += 1
            comparisons[key,"changed"] += int(a["goals"][0]!=b["goals"][0])
    contrast = [[k,comparisons[k,"weeks"],comparisons[k,"changed"],f'{comparisons[k,"changed"]/comparisons[k,"weeks"]:.1%}']
                for k in ("Succession","Title change","Same ruler and rank") if comparisons[k,"weeks"]]
    save("ambition-comparison",["Transition","Council pairs","Primary changed","Share"],contrast)
    print("comparisons",contrast)
    print("succession",len(successions),len(valid),changed,[(w,n,o["goals"],h["goals"]) for w,_,n,o,h in successions])
    print("wars",Counter(r[4] for r in wars),"rebels",len(rebels),"warnings",len(warnings),"coups",coups,"uprisings",len(uprisings))
    print("offices",len(changes),Counter(c[2] for c in changes),Counter(c[-1] for c in changes))
    print("lowest",min(s[5] for s in snapshots),"lowest legitimacy",min(s[4] for s in snapshots))
    print("years",Counter(min(19,int(r[1][:4])-1000)//5 for r in changes))
    print("politics",Counter(a[3] for a in activities))
    lines=[]
    for region,chain in by_region.items():
        strip = ""
        for j,(start,n) in enumerate(chain):
            end = chain[j+1][0] if j+1<len(chain) else weeks
            width = 100*(end-start)/weeks
            idx = list(dict.fromkeys(x[1] for x in chain)).index(n)
            tooltip = f"House {n} · week {start} to {end}"
            strip += f'<span title="{tooltip}" class="c{idx%5}" style="width:{width:.4f}%">{n if width>8 else ""}</span>'
        lines.append(f'<div class="line"><b>{region}</b><div class="chain">{strip}</div><strong>{len(chain)-1}</strong></div>')
    routes = Counter(x[-1] for x in changes)
    frequencies = f'{routes["petition"]} transfers followed petitions and {routes["vacant"]} filled vacancies after the incumbent lost its land.'
    totals = [[s,len(t)-1,t[0][1],t[-1][1]," → ".join(n for _,n in t)] for s,t in by_region.items()]
    save("regions",["Region","Replacements","First","Last","Houses in order"],totals)
    stats = [(len(changes),"Wardenships transferred"),(len(rebels),"Wars against the Crown"),(len(successions),"Ruler successions"),(changed,"New primary ambitions")]
    badges = "".join(f"<div><strong>{n}</strong>{s}</div>" for n,s in stats)
    markers = "".join(f"<span>Year {i}</span>" for i in (0,5,10,15,20))
    royal = table(["Week","Date","House","Crown","Cause"],[r[:5] for r in rebels]) if rebels else "<p>No house declared a rebellion against the king.</p>"
    if challenges:
        duration = f" Median duration of completed rebellions was {median(durations):g} weeks." if durations else ""
        royal = f"<p>{len(challenges)} declarations by {len(counts)} houses. The Crown faced at least one such rebellion for {len(attack_weeks)} weeks ({len(attack_weeks)/weeks:.1%} of the run).{duration}</p>"
        royal += '<div class="markers">'+markers+'</div>'+timeline(challenges,counts,weeks)
        royal += "<p>Each bar runs from a declaration to peace or the end of the trial. Rows can overlap because different houses may rebel at the same time.</p>"
        royal += table(["House","Rebellions led","First declaration","Last declaration"],
                       [[n,k,min(r[0] for r in challenges if r[2]==n),max(r[0] for r in challenges if r[2]==n)]
                        for n,k in counts.most_common()])
        royal += "<details><summary>Every rebellion, including overlapping declarations</summary>"
        royal += table(["Week","Date","Rebel","Crown","Peace week","Weeks","Weeks since last peace","Previous ambition","Prior oath","Prior legitimacy","Cause"],challenges)+"</details>"
        repeat = sum(r[6]==6 for r in challenges)
        motive = sum(r[7]=="Lead the kingdom" for r in challenges)
        royal += f"<p>In the last council before {motive} of the {len(challenges)} declarations, the challenger’s primary ambition was <b>Lead the kingdom</b>. On {repeat} occasions the same house declared again just six weeks after peace.</p>"
    if coups:
        royal += table(["Week","Date","Former Crown","New Crown"],coups)
    names = sorted({n for _,_,_,a,b,_ in changes for n in (a,b)})
    options = "".join(f"<option>{n}</option>" for n in names)
    rows = table(["Week","Date","Region","Outgoing","Incoming","Reason"],changes)
    details = "".join(cards) or "<p>No succession occurred in this campaign.</p>"
    note = f"{changed} of {len(valid)} measurable transitions changed the primary ambition. The comparison uses the last council before inheritance and the first one after it."
    opening = log[0][2]
    last = log[-1][2]
    king_start,king_end = monarch(opening),monarch(last)
    starting = f"{opening[king_start]['name']} of {king_start}"
    ending = f"{last[king_end]['name']} of {king_end}"
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Twenty years in the Three Marches</title>
<style>
*{{box-sizing:border-box}}body{{background:#faf6ed;color:#203640;font:15px/1.55 system-ui;margin:0}}
header{{background:#162f3c;color:#fff8ea;border-bottom:4px solid #b89454}}
main,header>div{{max-width:1180px;margin:auto;padding:26px}}
small{{letter-spacing:2px;color:#ffda94}}h1,h2,h3,strong{{font:normal 28px Georgia,serif}}h1{{font-size:42px;margin:12px 0}}h2{{margin:32px 0 8px}}h3{{font-size:22px;color:#235950;margin-bottom:0}}
p{{max-width:86ch}}.badges{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:18px}}
.badges div{{border-left:1px solid #6a8c93;padding-left:14px}}.badges strong{{display:block;color:#ffda94;font-size:36px}}
.line{{display:grid;grid-template-columns:152px 1fr 32px;gap:8px;align-items:center;margin:6px 0}}.line strong{{text-align:right;font-size:21px}}
.chain,.markers{{display:flex;justify-content:space-between}}.markers{{margin:0 40px 0 160px;color:#536873;font-size:13px}}
.track{{background:repeating-linear-gradient(to right,#eae4d7 0,#eae4d7 calc(25% - 1px),#baae95 calc(25% - 1px),#baae95 25%);position:relative;height:23px}}
.attack{{position:absolute;top:3px;bottom:3px;min-width:1px;background:#9e4335}}.attack:hover{{background:#173d52}}
.chain span{{overflow:hidden;white-space:nowrap;color:white;text-align:center;line-height:36px;height:36px;box-shadow:inset -1px 0 #fff7}}
.c0{{background:#325067}}.c1{{background:#277568}}.c2{{background:#9d502d}}.c3{{background:#67496d}}.c4{{background:#505f30}}
.scroll{{overflow:auto;max-height:460px;border:1px solid #d6cfbe;margin:12px 0}}
table{{width:100%;border-collapse:collapse;background:#fffdf8;font-size:14px}}
td,th{{padding:9px 12px;text-align:left;vertical-align:top}}th{{position:sticky;top:0;background:#204658;color:white;white-space:nowrap}}
tr:nth-child(even){{background:#f0ede2}}select{{font:inherit;padding:4px 10px}}summary{{cursor:pointer;color:#185f58;font-weight:bold}}
@media(max-width:650px){{main,header>div{{padding:12px}}.line{{grid-template-columns:89px 1fr 22px;font-size:12px}}.markers{{margin:0 30px 0 97px;font-size:10px}}}}
</style>
<header><div><small>LORDS OF WAR &nbsp; / &nbsp; THREE MARCHES</small><h1>Twenty years of rule</h1>
<p>Year 1000 to 1020 · {weeks:,} weekly turns · 35 starting houses · Six regional titles</p><div class="badges">{badges}</div></div></header>
<main><h2>Five-year comparison</h2>{table(["Years","Wardens replaced","Rebellions","Distinct rebel houses","Royal house changes"],periods)}<h2>Who held each wardenship?</h2>
<p>{len(changes)/20:.2f} changes per year across the kingdom. {frequencies} Each strip follows one region. Hover over a segment for dates. The number at right counts transfers between houses.</p>
<div class="markers">{markers}</div>{"".join(lines)}
<details><summary>Regional totals and full lines of succession</summary>{table(["Region","Changes","First","Last","Holders in sequence"],totals)}</details>
<h2>Challenges to the Crown</h2><p>Opening monarch · {starting}<br>Closing monarch · {ending}</p>{royal}
<p>There were {len(warnings)} formal revolt warnings, {len(coups)} changes of royal house and {len(uprisings)} armed uprisings within houses. The lowest weekly warden allegiance to the Crown was {min(s[5] for s in snapshots)} out of 100. Royal legitimacy reached a low of {min(s[4] for s in snapshots)}.</p>
<h2>What heirs chose</h2><p>{note} The new ruler may retain an ambition as a secondary goal. The comparison also reflects any changes in circumstances at succession. Later checkpoints appear only when observed during the same reign.</p>
{table(["Transition","Consecutive weekly council pairs","Primary goal changes","Share"],contrast)}
<p>Each comparison covers one house across two weeks with an active council. A change of ruler takes precedence if a title also changed that week. These are observed rates within one campaign.</p>{details}
<h2>Wardenship transfers</h2><label>Filter by incoming or outgoing house <select id="pick"><option value="">All houses</option>{options}</select></label>
<section id="moves">{rows}</section>
<h2>How the run was measured</h2><p>Standard Three Marches, seed 20201220. All houses played autonomously without forced wars, deaths or manual changes to allegiance. The run ended on {log[-1][1]}, the first weekly turn at or after the twentieth anniversary. Only a change of house counts as a warden replacement. Only first declarations against the reigning king count as royal rebellions. Calls to arms, refused treaties and internal uprisings are separate.</p></main>
<script>document.querySelector("#pick").onchange=function(){{for(const row of document.querySelectorAll("#moves tbody tr"))row.hidden=!!this.value&&![row.cells[3].textContent,row.cells[4].textContent].includes(this.value)}}</script></html>"""
    (DEST/"index.html").write_text(html,encoding="utf8")
    with ZipFile(DEST.with_suffix(".zip"),"w",ZIP_DEFLATED) as z:
        for path in sorted(DEST.glob("*.csv"))+[DEST/"index.html"]:
            z.write(path,path.name)


def table(head,rows):
    titles="".join(f"<th>{esc(str(x))}</th>" for x in head)
    body="".join("<tr>"+"".join(f"<td>{esc(str(x))}</td>" for x in row)+"</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{titles}</tr></thead><tbody>{body}</tbody></table>'+"</div>"


if __name__=="__main__":
    records = list(map(json.loads,SOURCE.read_text(encoding="utf8").splitlines()))
    assert records[-2][0]=="reigns" and records[-1][0]=="uprisings"
    report(records[:-2],records[-2][1],records[-1][1])

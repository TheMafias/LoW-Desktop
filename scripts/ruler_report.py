"""Build a self-contained campaign review from ruler_trials.py CSVs."""
import csv
from collections import Counter
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]/"reports"


def read(name):
    with (ROOT/f"phase20-{name}.csv").open(encoding="utf8") as f:
        return list(csv.DictReader(f))


def table(rows, keys, participants=("House",)):
    titles = "".join(f"<th>{escape(k)}</th>" for k in keys)
    html = f"<div class=scroll><table><thead><tr>{titles}</tr></thead><tbody>"
    for row in rows:
        names = "|".join(row[k] for k in participants)
        html += f'<tr data-house="{escape(names)}">'
        for k in keys:
            v = row[k]
            html += f"<td>{escape(v)}</td>"
        html += "</tr>"
    return html+"</tbody></table></div>"


def build():
    rulers, wars, weeks, history, revolts, checks = map(read,("rulers","wars","weeks","history","rebellions","assessments"))
    politics = read("politics") if (ROOT/"phase20-politics.csv").exists() else []
    campaigns = read("campaigns") if (ROOT/"phase20-campaigns.csv").exists() else []
    contests = ""
    if politics:
        contests += "<h2>Court campaigns and titles</h2><p>Legitimacy refers to the king. Allegiance is the acting house’s oath to the Crown at the time of the action.</p>"
        contests += table(politics,list(politics[0]))+'<p class=empty>No court actions recorded for this house.</p>'
    if campaigns:
        contests += "<h2>Completed offensives</h2><p>A successful offensive needs net territorial gains or a favorable settlement. Losses count units on the attacking side. Every net settlement gained is worth 25 land points.</p>"
        contests += table(campaigns,list(campaigns[0]),("House","Opponent"))+'<p class=empty>No completed offensives for this house.</p>'
    won = [r for r in history if r["Outcome"]=="Succeeded"]
    declarations = [r for r in wars if r["Cause"]!="holdout"]
    rebels = [r for r in declarations if r["Cause"] in ("revolt","succession","crown")]
    stats = [(len(won),"Ambitions achieved"),(len(declarations),"New wars"),(len(rebels),"Challenges to the Crown"),(len(revolts),"Armed court uprisings")]
    choices = "".join("<option>"+escape(r["House"])+"</option>" for r in rulers)
    cards = "".join(f"<div><strong>{n}</strong>{label}</div>" for n,label in stats)
    counts = Counter(r["Ambition"] for r in won)
    bars = "".join(f"<div class=bar>{escape(goal)}<meter max={max(counts.values())} value={n}></meter><b>{n}</b></div>" for goal,n in counts.most_common())
    curve = " ".join(f'{i*5},{120-int(r["Lowest warden oath"])}' for i,r in enumerate(weeks))
    first = min(weeks,key=lambda w:int(w["Lowest warden oath"]))
    extra = len(wars)-len(declarations)
    html = f"""<!DOCTYPE html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Three Marches · Rulers and wars</title>
<style>
*{{box-sizing:border-box}}body{{background:#f5f1e6;color:#1b343c;font:15px/1.5 system-ui;margin:0}}
main,header>div{{max-width:1180px;margin:auto;padding:24px}}header{{background:#142e3b;color:#fffcf1;border-bottom:4px solid #b58b43}}
h1,h2,strong{{font:normal 35px Georgia}}h1{{font-size:42px;margin:12px 0}}h2{{font-size:26px;margin-bottom:10px}}small{{letter-spacing:2px;color:#e4c089}}
.cards,.charts{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:20px}}.cards div{{border-left:1px solid #61828a;padding-left:15px}}strong{{display:block;color:#e4c089}}
.bar{{display:grid;grid-template-columns:2fr 1fr 25px;gap:10px;align-items:center}}meter{{width:100%}}.scroll{{max-height:440px;overflow:auto;border:1px solid #d4ccba}}
table{{width:100%;border-collapse:collapse;text-align:left;background:#fffdf7;font-size:14px}}
td,th{{padding:9px 12px;vertical-align:top}}th{{position:sticky;top:0;background:#214354;color:white;white-space:nowrap}}tr:nth-child(even){{background:#eeeee5}}
nav{{position:sticky;top:0;background:#e7dfcb;z-index:2;padding:12px 16px;margin:25px 0}}select{{font:inherit;padding:5px 15px;margin-left:10px}}
.empty{{display:none}}.scroll:has(tbody):not(:has(tbody tr:not([hidden]))) + .empty{{display:block}}p{{max-width:85ch}}
</style>
<header><div><small>LORDS OF WAR &nbsp; / &nbsp; PHASE {"20.5" if politics else "20"}</small><h1>Three years in the Three Marches</h1>
<p>{len(rulers)} AI houses · {sum(int(r['Start towns']) for r in rulers)} settlements · {len(weeks)} weekly turns · Standard start · Seed 20201220</p>
<div class=cards>{cards}</div></div></header>
<main><div class=charts><section><h2>Completed ambitions</h2>{bars}<p>{len(set(r["House"] for r in won))} houses reached at least one goal. A ruler can achieve several goals during a reign.</p></section>
<section><h2>Lowest warden allegiance to the Crown</h2>
<svg role="img" aria-label="Weekly minimum warden allegiance on a scale from zero to one hundred" viewBox="-35 0 830 158">
<path d="M0 20H780 M0 70H780 M0 120H780 M260 20V120 M520 20V120" stroke="#d5caba" fill="none"/>
<polyline points="{curve}" fill="none" stroke="#11746c" stroke-width="4"/>
<g font-size="17" fill="#234656"><text x="-34" y="26">100</text><text x="-27" y="76">50</text><text x="-16" y="126">0</text>
<text y="148">Start</text><text x="230" y="148">Year 1</text><text x="490" y="148">Year 2</text><text x="727" y="148">Year 3</text></g></svg>
<p>Lowest point of {first["Lowest warden oath"]} in week {first["Week"]}. The weakest oath ended at {weeks[-1]["Lowest warden oath"]}. {weeks[-1]["Crown"]} held the Crown at the end.</p></section></div>
<nav><label>Filter the records below by house<select id="pick"><option value="">All houses</option>{choices}</select></label></nav>
<h2>Rulers and holdings</h2>{table(rulers,["House","Rank","Leader","Personality","Start towns","End towns","First","Current","Achieved"])}
<h2>War ledger</h2><p>Includes {extra} separate continuation(s) following a rejected peace treaty. The ambition column shows the last primary ambition at declaration. It provides context for the formal cause. Calls to arms do not count as new wars.</p>
{table(wars,list(wars[0]) if wars else ["Week","Aggressor","Defender","Cause"],("Aggressor","Defender"))}<p class=empty>No wars led by this house.</p>
{contests}<h2>Ambition history</h2>{table(history,["Week","House","Ambition","Outcome"])}<p class=empty>No completed or reconsidered ambitions.</p>
<h2>Council checkpoints</h2><p>Scores run from 0 to 100. Support estimates likely banner backing for overlords and political influence for other rulers. Readiness combines military strength, economic security and support.</p>
{table(checks,["Week","House","Ambition","Priority","Phase","Military","Economy","Support","Readiness","Crown allegiance","Concerns"])}
<h2>How to read this trial</h2><p>Every house played autonomously. The clock advanced to the first weekly tick past three calendar years. No wars or rebellions were injected. Results describe one seed. A separate crisis test is excluded from these totals.</p></main>
<script>document.getElementById("pick").onchange=function(){{for(const row of document.querySelectorAll("[data-house]"))row.hidden=!!this.value&&!row.dataset.house.split("|").includes(this.value)}}</script></html>"""
    (ROOT/"phase20.html").write_text(html,encoding="utf8")


if __name__=="__main__":
    build()

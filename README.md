# Lords of War for Windows

Open the Lords of War desktop shortcut. On this computer it starts
`.venv\Scripts\pythonw.exe desktop.py` from the project folder.
Keep the project folder in place while using the shortcut.

For a fresh checkout, install Python 3.11 and Microsoft Edge WebView2 Runtime.
Run these commands in PowerShell from the project root.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe desktop.py
```

After installation, the game works offline. Flask serves the embedded WebView2
window on a temporary loopback port. Each launch uses a fresh session and a
single-use ticket. No Discord credentials, .env file, cloud service, MongoDB
server or background scheduler is required.

## Game design

Keep research and technology out of all future phases. Do not add research
points, technology trees, or technology requirements for buildings, units,
or decisions.

## Campaigns

Choose **New Game** and name the campaign. New games in The Three Marches
start with 109 settlements. Choose the Crown, one of six wardens or one of
28 minor lords and set starting reserves. Rowan holds seven gold territories.
Each other house has three, shaded by region. Open land favors crops and mounts,
forests favor wood and luxuries, and hills and mountains favor stone and ores.
Richness belongs to the land and survives a change of owner. Rockiness of 70
or more grants a defensive bonus. Wardens start with 400 more residents per
settlement than minor lords. Royal towns start with 4,000 people except
Redhaven, which starts with 8,000 people and five Tier 2 buildings. Existing campaigns retain their
maps and political structure. Old Marches starting bonuses of 140% reset to 100%.

By default, minor lords send 20% of annual settlement taxes to their regional warden.
Wardens send 20% of their settlement taxes and receipts from minor lords
to the Crown. Each payment rounds down to whole gold. Hover over the treasury
to see the transfers.

**Continue** opens the last campaign. **Load Game** switches between campaigns
or restores a checkpoint. Changes are stored as you play. Submit edits and save
your map before navigating away. F5 creates or replaces a quick save and F9
opens a confirmation page. On the map, Escape returns to the realm overview first.
Use **Save Game** to keep a named checkpoint indefinitely.

## Campaign map

Click a province to inspect it. Drag to pan, scroll to zoom and use the center
button between + and − to fit the map. Switch overlays to compare population,
military presence and prosperity or return to house borders.

Hover over a resource at the top or focus it with Tab to compare settlements.
Each row shows stored goods, weekly production, consumption, net trade and the
resulting weekly contribution. Goods in transit leave the house total until
they arrive at another holding. Scroll over the resource or use Page Up
and Page Down for long lists. Click the resource to inspect the selected settlement’s reserves.

Use the left toolbar to review the
realm, manage taxes, build, train or move troops, trade and handle diplomacy.
Check **Orders** to review or cancel pending commands before the next week.
A tier 1 town has three buildings. Each completed housing upgrade adds one.
**Houses** shows land ownership, rulers, allegiances and wars. **Political**
shows how each house views the selected house. White is neutral, green
is friendly and red is hostile. Hover for the reasons. Click another house
to see how others view it, then use **My house** to return.
**Logistics** shows population, prosperity and stability. Hover over a
number for its breakdown. A town without a continuous route through
its own house's land to its capital loses 60 stability on top of the
distance penalty. Check the breakdown in Estate. **Military**
counts garrisons, visiting troops and marching units at their current location.
Blue marks your forces, green allies, purple neutrals, red enemies and cream
empty provinces. In mixed locations enemy forces take priority, then your
own, then allies. Hover for the full breakdown.

**Notices** keeps the most recent 60 events per campaign. Category icons,
colors and text identify each new report. Alert status is shown separately. Select a
notice in the feed or a pop-up to mark just that report read and open
its related panel or territory.

Hover over **Treasury** for taxes collected this year, current rates and
the estimated next collection for each settlement. The gold change in the
top bar is the recorded year-to-date net. The ledger includes other income and
spending for the current year and the previous year. Earlier
saves start tracking expenses when opened. Orders only appear when paid.
Building and troop upkeep paid in goods appears under those resources.

## Managing provinces

Select your settlement on the map or in **Realm**. Use the arrows or the
settlement list to change locations while keeping the same management view.
Hover over a local reserve or focus it with Tab to see the weekly sources,
costs, trade partners and projected balance. Click to open the breakdown
in **Estate**. Switch settlements there to compare the same resource,
or click its building to inspect construction and upgrades.

The forecast uses current conditions. Changes in temperature, military
movements and one-time orders can change the actual balance. Orders resolve
after weekly production. Review or cancel pending orders under **Orders**.

- **Estate** shows housing, natural growth before migration, stability, labor
  and estimated annual tax. Raising tax by one point reduces stability by two
  before limits. Open Trade to send a shipment from the estate.
  Development costs 400, 1,200 and 2,400 gold. Each level permanently adds
  10% of base farm and extraction output. Spending is checked on execution.
- Workshops run automatically. Unfilled jobs reduce raw output and
  processing capacity proportionally. Sawmills turn wood into planks,
  stonemills turn stone into slabs, forges turn metal ore into metal and
  smiths turn metal into tools. Workshops use opening reserves remaining
  after local upkeep and building costs.
  New output can feed another workshop the next week.
- **Estate** also compares local reserves, production, usage and trade with
  realm totals. The last 12 tax records show taxes collected, population,
  prosperity and food. Negative nonfood reserves represent deficits and lower
  prosperity. Realm warnings show shortages expected within seven weeks if
  this week's balance holds. Weather, orders and route changes can alter timing.

Food stops at zero. Each weekly shortfall counts as one hungry week. Local
reserves show unmet demand and any deaths. Growth stops, migration attraction
and stability decline, and discontent increases pressure on court loyalty.
Starting in week three, deaths scale with both the fraction of demand missed
and the length of the shortage, up to 3% of residents per week, rounded up.
Every fourth consecutive short week one unassigned garrison unit can desert.
A fully supplied week resets hunger. Older food debt clears on the next
resource tick. Siege surrender and formed army attrition use separate rules.

Existing worlds default to balanced production, active workshops and level
zero development. Annual records start with the next tax collection.

Open **How staffing and richness affect output** in a settlement or Estate
to see current workers, job demand and temperature-adjusted food and mount
richness. Raw output multiplies base production by staffing, richness and
the development multiplier. Workshop capacity scales with staffing.
Routine deliveries update reserves silently. Blocked routes, cancellations
and raids still produce notices.

Construction and upgrades require a complete set of weekly materials from
opening reserves after upkeep and committed shipments. A shortfall pauses
that project without spending any of its materials. **Build → Existing**
shows what is missing. Work resumes automatically once supplied. Buildings
continue operating at their current level during upgrades.

Under **Build → Existing**, expand a finished building and choose
**Deconstruct**. When the order starts, the building stops operating.
Removal takes half its construction time rounded up to a full week.
No resources are returned.

## Armies and battles

Hover over **Units** for a breakdown by settlement and army. Troops in
training are excluded. Stationed visitors who lose military access are
returned to their own land when the campaign opens or a week resolves.


Use **Diplomacy → Houses**, **Military → Armies** or the host settlement
to ask an ally, warden or vassal to withdraw. Their stationed troops march to the nearest
reachable home towns. Orders cover your whole territory and preserve existing
relationships. If a route is blocked, repeat the request once the road opens.


Open **Military** to pick a garrison or an expedition stationed abroad.
Use **Organize** for army rosters and movement, **Recruit** for training and disbanding, and
**Armies** for active routes, deployment and battle reports.
Build barracks to train formations. When training starts, each unit costs
100 residents from that settlement plus the listed local supplies. This
applies to militia and AI recruitment too. Failed orders cost nothing. Garrisons use local stores. Formed armies
draw weekly upkeep from a reachable home settlement. Disbanding gives no refund.

New Three Marches settlements start with two militia, or three at each
house capital. Royal settlements start with four and the royal seat with five.
Militia can only march inside their own house territory.
Leave them in the garrison or a separate army when sending troops abroad.

1. Name an army, assign unassigned units and select **Form army**. Open
   its roster to adjust assignments or return troops to the garrison.
   Click its house banner on the map to see the roster. Right-click a
   territory to queue a march or attack. Only your stationary armies
   can take orders. Cancel a pending order or halt a march to redirect it.
   You can also use **Choose on map** or the destination list in Military.
   Dashed arrows preview orders.
2. Queue the order and advance a week to depart. A land border costs two
   movement points. The slowest unit sets the pace. Active routes show the
   army size. **Halt here** immediately stations the army at its current stop.
3. Neutral houses block passage. Allies, vassals and unassigned land allow
   passage. Declare war in **Diplomacy** to attack. An enemy province ends
   the route. Changing borders or making peace can stop a march.
4. On arrival, the army fights an open town's garrison or lays siege to a defended fort.
   Strength depends on formation size, health, damage and enemy resistance.
   Defenders get 10% plus 15% in a capital and 10% on rockiness of 70 or more.
   Ties favor defenders. Guests do not join the garrison in battle.
5. Open **Battle reports** for the last 20 outcomes. Surviving attackers
   fall back one border on defeat. Defeated defenders need adjacent territory
   to retreat. A captured province loses five prosperity, local recruitment
   and outgoing player trade orders. A displaced capital moves to the largest
   remaining land province by population.

Battles are deterministic. Friendly reinforcements arriving on the same
week as an attack join the garrison before combat.

## Phase Twelve — Sieges and occupation

Select a settlement or open **Build → Existing** to improve its defenses.
Construction spends local goods immediately. Work pauses during a siege.
Each tier adds 25 percentage points to garrison defense. Completed defenses appear around the town on the map.

| Upgrade | Wood | Stone | Weeks |
| --- | ---: | ---: | ---: |
| Palisade | 80 | 40 | 2 |
| Stone walls | 100 | 150 | 3 |
| Citadel | 150 | 250 | 4 |

Old saves start with open towns. Rivals consider fortifying their seats
every eight weeks and outlying towns from week 24 onward.

- March onto a defended fort at war to start a siege. One army can besiege
  a town at a time. It draws supplies through its approach province.
- Click the banner or settlement to assault next week, withdraw or wait.
  The wall bonus drops by 10 percentage points per siege week. A breach
  removes the wall bonus. Terrain and other garrison advantages remain.
- Each weekly resource update during a siege diverts the town’s new raw
  goods and workshop output to the besiegers’ supply depot. The town keeps
  its opening stocks and tax rights and still pays upkeep and workshop inputs.
  A severed supply line prevents delivery. Supplies taken this week are
  available to spend next week. Peace, withdrawal and capture end the raid.
- Select the army or the settlement to see weekly loot and its destination.
  Hover over a reserve to see the transfer alongside production and costs.
  These rules apply to every house. Rivals favor fortified targets that
  can relieve shortages when their army can face the defenders.
- Sieges block through traffic and outside supply lines.
  Caravans wait at blocked crossings. Two consecutive weeks ending with
  no food force surrender. Surviving walls recover after the siege.
- Reinforce the defending garrison and order a sortie from the town.
  This risks the settlement in open battle without defense bonuses.
- Capture starts a four-week occupation. Keep troops there to secure
  permanent ownership. Construction orders and recruitment are restricted
  until then. A new siege pauses progress. Abandonment or early peace
  restores the original house at the weekly review. Recapturing your own
  occupied territory liberates it immediately.

Find ongoing conflicts under **Military → Armies** and on the political
and military maps.

## Dynasty

Open **Dynasty** on the map or select a court in **Diplomacy**. Each house
receives a founding family when first opened, including in older campaigns.
Court decisions take effect immediately. Births, birthdays, education and
deaths resolve at the start of each month. Rival courts manage their own
appointments and marriages.

- **Court** shows the ruler, next heir and council. Assign adults as steward
  for annual income, marshal for garrison defense or chancellor for earlier
  peace terms. A noble holds one post at a
  time. The ruler or regent contributes half their own skills, rounded down.
- **Family** shows relatives and their skills. Expand a person to rename them,
  choose a child's studies or arrange a marriage with a minor noble house
  for 100 gold. These matches bring a new adult into court without changing
  diplomatic treaties. Children gain one point in their chosen skill per
  birthday through age 18, up to 10. New marriages can produce a first
  child after ten months and another 30 months later if both parents are
  under 46. Renown records years of rule, weddings and births.
- **Succession** lists heirs, reigns and family events. Choose eldest branch
  or oldest relative, name a successor for this reign, or abdicate permanently.
  Consorts and retired rulers cannot inherit. A minor inherits under a regency
  until 18. The most skilled adult serves as regent. When the last eligible
  relative dies, a distant cousin continues the house. Land, gold, armies
  and diplomatic agreements stay with the house.

## Intrigue and rebellion

Open **Intrigue → Loyalty** on the map. Expand a noble to inspect their loyalty,
relationships and available decisions. Personal bonds persist across reigns.
Passing over an heir damages their relationship with the ruler and the new
heir. Replacing an officer can also create a rivalry. A council seat adds
16 loyalty. Lower taxes, food relief and garrisons can reduce unrest.

- At weekly reviews, adults below 35 loyalty can plot to take the throne
  or divert up to 250 gold. One conspiracy can run per house. Raise the
  leader to 55 loyalty to end it, pay 200 gold to settle, or investigate
  and expose them. Exposure removes their office and costs 15 bond points.
- A 75-gold gift improves a personal bond by up to 20 once per 28 days.
  Winning support, mediating between nobles and gathering evidence each
  occupy the court for two reviews. Finish an investigation before the
  deadline so there is time to act on the evidence.
- A claimant gathers support for six weeks, openly rebelling for the last
  two. The marked capital shows the deadline. Move troops there before
  combat. Friends, martial ability and unrest determine rebel strength.
  A victory deposes the ruler but leaves the house and territories intact.
  Defeated rebels lose succession rights. Check **Military** for the battle
  report and **Dynasty → Succession** for the house chronicle.
- During war, a loyal agent can back a rival claimant for 150 gold. If peace
  intervenes or the agent or claimant becomes ineligible before the second
  review, the money is lost. Otherwise the foreign claimant starts a revolt
  that cannot be bought off by the AI.

## One kingdom

Open **Diplomacy → Crown** to review allegiance. The royal title follows the
ruling family through succession. Every four weeks, legitimacy below 50 and
dues of 30% each cost one allegiance. Without either pressure, wardens above
the rebellion threshold recover one allegiance up to 65. Normally an AI
warden with 25 or less allegiance can give
14 days’ notice of rebellion. A royal grant transfers 75 gold for 30
allegiance and cancels the warning. Each house must wait 28 days between
grants. An AI king can fund one grant every three weeks.

In **Diplomacy → Houses**, expand a house to select a war reason. A land
grab costs the attacker 15 allegiance, or all nobles 12 allegiance if the
king attacks. **Intrigue → Realm** lets a loyal agent prepare an ancestral
claim or a claim to the throne for 75 gold over two reviews. A claim
avoids the penalty and is consumed upon declaration. A noble can also
stir dissent to lower a peer’s allegiance by 35 and block grants for 21 days.

Take the royal seat in a throne war or rebellion to win the Crown. Rebellion
numbers alone cannot replace the king. Taking the king’s last territory
also wins the Crown. The player keeps their chosen family after deposition.

## Phase Sixteen — Feudal politics

Hover over scores in **Diplomacy → Crown** or **Fealty** for recent changes.
Minor lords have separate scores for the king and their warden. On first load
both start at the old saved value. A regional appointment starts new local
oaths at 50, or 35 for the replaced warden. Every four weeks minor lords
at peace with their warden recover up to five points toward a target of
45 plus the difference between 20 and their dues, ruler loyalty (±10)
and opinion of the warden (±20). The target ranges from 25 to 65.
Higher scores require political action. Recovery never lowers a score.

Wardens can open a direct vassal under **Fealty** to send 75 gold (+5),
pay 100 gold to clear a royal warrant for defying peace (+10), return
a secured former holding (+20), or join a vassal's defense (+15 on victory).
Each of the first three rewards has a 26-week cooldown. A joint victory led
by the warden earns five instead. Victory rewards have 12-week cooldowns.
A warden may send 150 food and spend 50 mounts to relieve a starving
vassal when the two houses have a clear road. Food aid travels by caravan
and earns loyalty on delivery.

Open **Diplomacy → Fealty** in a ranked Three Marches campaign. The realm
overview links to the same panel. Existing ranked saves start with 20% dues,
service in all wars and 75 Crown legitimacy. Older maps without regional offices
keep their original politics.

- Expand a direct vassal to set annual dues from 10% to 30% in five-point
  steps. Each extra point costs one allegiance. Lowering dues restores allegiance.
  Terms lock for 13 weeks. AI lieges reconsider one oath each quarter.
- If another house declares war on the king, **Diplomacy → Fealty → Defend the Crown**
  lets the king call any available landed house, even the attacker's own vassals.
  Truces, active summons, service cooldowns and wars with either side still apply.
  The AI favors houses bordering the attacker. Against a rebellious warden it
  seeks another warden first, then a second supporter, one call per council.
  In wars the king starts, the king can call direct vassals.
- Direct vassals may be summoned for any war their liege leads. An AI
  warden rebelling against the monarch calls all available vassals in one
  council. Each house decides separately whether to join.
- Call a vassal against an eligible wartime enemy. Accepting joins the war
  with independent command and raises the answering house’s allegiance to its caller by eight. Refusal
  costs five, waived during another war or a food crisis. The next call
  can come after 12 weeks. Only the first call per war tests the warden's
  strength. When a warden calls a
  vassal against an equal force, all direct vassals lose five allegiance.
  A weaker enemy costs ten instead. These comparisons use combat strength
  including stationed, visiting and marching troops.
- Royal and regional peace orders and calls to arms pause the calendar
  until you answer. Refusing a warden’s peace costs 15 allegiance.
- Wardens can impose a four-week truce between two direct vassals once every
  eight weeks unless the king has already ruled. A successful settlement
  earns five warden allegiance with both houses once per 12 weeks.
- Petition the Crown every 26 weeks. Tax relief cuts the rate by five points
  and locks it for a year. Minor lords may instead seek their regional office.
  Denial or expiry costs three Crown allegiance. Denying famine relief or
  relief to a shrinking population paying at least 25% costs eight. AI rulers
  weigh hunger, decline, recent wars, dues, rapport and regional rivals.
- The king can replace a warden with a minor lord from that region. The
  former warden becomes a vassal. Regional colors, dues and military oaths
  follow the new hierarchy. The appointment is protected for 26 weeks
  unless the new warden loses all land. Replacement costs five legitimacy.
- A royal succession opens a 12-week recognition period. Inheritance costs
  15 legitimacy, with further penalties for deposition or a regency. A house
  taking the throne starts at 45. Recognizing the ruler grants three
  legitimacy and ten allegiance. Below 60 legitimacy an uncommitted neutral
  noble can contest the succession by war. The rebellion threshold rises
  to 35 below 50 legitimacy and falls to 20 at 90 or more. Outside a dispute
  legitimacy recovers one point every four weeks up to 75.

## Royal peace and political backing

Choose any of the 34 noble banners in **New Game** to play under an AI
king. **Diplomacy → Crown** shows fighting between landed noble houses and royal orders.
Declare war from **Diplomacy → Houses** under the target house. The bottom
**Wars** window tracks only your active conflicts and peace negotiations.

Rival councils focus on land neighbors, houses in their region, their liege,
direct vassals and the Crown. Borders follow current settlement ownership.
New reports follow the same scope. Your own orders, wars and personal alerts
remain visible, and the wider kingdom can still be inspected in Diplomacy.

- The king may issue one ruling per war. Ordering peace asks both houses
  to accept a 28-day truce. AI nobles consider allegiance, alliances,
  temperament and who started the war. A player must answer before time advances.
  Refusal gives the Crown a single-use war reason against the
  refusing house in **Diplomacy → Houses**. Normal truces still apply.
- Back either side without joining. Backing the aggressor legitimizes its
  cause and restores a land grab’s 15 allegiance penalty. The king can
  also authorize a future war between two neutral houses. The favored
  noble can choose **Royal authorization** when declaring war. The next
  conflict between the pair consumes the writ.
- Preview allegiance changes under each dispute. Allies and enemies take
  sides, while a call for peace also divides defensive and expansionist
  nobles. Unaffected houses keep their allegiance.
- An AI king reviews wars after 14 days and favors allies and loyalists.
  The Crown can act against a defiant house after seven more days.
  Outstanding orders and authorizations lapse when the royal house changes.

## Rival houses and diplomacy

Rivals act only as the calendar advances. The simulation also applies to
existing campaigns. Houses without local control and with land make their
own decisions. A rival's first council starts its preparation period, even
in an older save. Open **Dynasty → Court → Personality and abilities** for
the ruler’s twelve traits and six skills. In the expanded Marches, the acting
ruler’s temperament sets each house’s outlook. Older scenarios retain their
original diplomatic styles.

Each council weighs food, production, defenses, court stability, standing
and succession. Its ruler keeps one major ambition and two lesser goals.
A succession or regency changes who makes decisions. Personal slights fade,
while major losses and past military aid can affect the next reign.
Trust, gratitude, loyalty, fear, respect, envy, resentment, opinion and
dependence are tracked separately for each side of a relationship.

Councils review emergencies weekly. Routine military, building, diplomatic
and strategic reviews are staggered over 2, 4, 8 and 12 weeks respectively.
New threats and shortages can bring reviews forward. Ambitions are reviewed
annually and on leadership or rank changes. A ruler may prepare a claim,
mobilize and reassess the target before actually declaring war.

For developer inspection, set the environment variable `LOW_AI_DEBUG=1`
before launching the desktop game. After a weekly update, select a rival in
**Dynasty → Court** and expand **AI inspection**. It shows the latest council’s
priorities, risks, memories, relationships, plans and recent decisions.
Leave the variable unset for normal play.

- Open **Diplomacy** to see troop totals, wars, mobilization warnings,
  peace offers and the next council date. Rivals answer next week.
- Defensive alliances are disabled. Old friendships retain passage and
  trade without automatic war entry. Peace starts a 28-day truce. A stronger rival may refuse an
  offer and wait seven days before reopening talks.
- Every seven days rivals check local supplies, develop their settlements, train
  troops and compare border strengths. They leave a guard behind when
  marching. A mobilization warning gives a week to prepare before a
  discretionary declaration.
- Look for incoming attacks on the map and in **Realm**, **Military** and
  **Diplomacy**. An invaded rival can send reserves from an adjacent
  province between councils. If you lose all land, you can observe the
  world or load a checkpoint.

## Phase 18 — Economic councils

Every week each computer-controlled house evaluates its towns. The first
four weeks use a weather report. Later weeks use a typical seasonal curve
based on the current season and elapsed weeks. The council checks 4, 12
and 26 weeks of harvests, heating and mounts. Forecasts assume the current
workforce and buildings. Each town reserves materials for work underway.
Season, war, existing production, shortages and ruler traits affect reserves.

Councils choose suppliers using local richness and available labor. A
supplier designation gives no production bonus. The council compares
construction costs, upkeep, missing inputs, staffing and expected benefits.
It can save for a higher tier, leave a town as it is, or dismantle surplus
production during sustained starvation and understaffing. Recruitment
checks the civilian workforce after construction and the 100 people per unit.

Domestic routes are recalculated each week. They account for loaded cargo,
transport mounts, sieges and hostile patrols. Councils prioritize food relief.
A vassal in crisis can request free food from its direct liege when a road
is open. If you receive a request, use **Trade → Offers** to send or decline it.
Delivery grants 10 allegiance during starvation or 4 otherwise, once per eight weeks per reward. A refusal can cause resentment.
The player never supplies grain automatically.

AI budgets estimate taxes after vassal payments, reserve outstanding tribute
and limit nonessential purchases. Periodic tax reviews consider stability,
hunger and treasury health. A major shortage can postpone recruitment,
discourage a new campaign or encourage peace. A greedy ruler may continue
a profitable siege for up to two extra weeks after a breach.

With `LOW_AI_DEBUG=1`, open **Dynasty → Court → AI inspection → Economic council**
on a rival after a weekly review. Select a town to inspect forecasts, expected
shortages, production, reserves, project scores and reasons for rejection.

Run an isolated simulation from the project root with
`.\.venv\Scripts\python.exe scripts/economy_trials.py normal`. Other cases are
`lean`, `heat`, `cold`, `war` and `peace`. Weather and initial personality seeds
default to 71425. Set `--years` or `--seed` to vary a trial. The output is one
JSON record per 52 weeks and a final summary. Each trial uses a temporary
campaign. The Crown stays idle and results cover towns outside House Rowan.

Automatic redistribution is internal to each AI house. Your provinces
cannot be automatic buyers, sellers or transit points. The game rebuilds
the automatic market when player ownership changes or a legacy market is
loaded. Existing stock balances are retained.

## Phase 20 — Rulers and ambitions

Open **Diplomacy**, expand a house and select **Ruler profile** to see its
leadership, public activity and memories of your house. The relationship
scores shown for political contacts reflect their latest council assessment.
The Political map shows public activity and the reasons for opinions. A
regency uses the acting leader’s traits. Personalities summarize the ruler’s
12 traits and grant no production or combat bonuses.

Each AI council keeps one measurable project, two supporting ambitions and
an immediate priority. It tracks progress through emergencies, reviews
alternatives annually and can reconsider stalled projects after two years.
Regional wealth and military benchmarks are recorded when a project starts.
Reaching one measures progress against that starting benchmark. Only
actually acquiring a title completes a title ambition. Succession ends a
personal project. The next ruler inherits treaties, holdings and a share of
important memories. Unresolved seizures persist until the land is recovered.

The council reviews risks before declaring war, including provisions,
fortifications, alliances, past campaigns and personal grievances. A warden
weighs banner support, military strength, other fronts and food security
before challenging the Crown. Readiness alone does not cancel an oath.

Set `LOW_AI_DEBUG=1` before launching and open **Dynasty → Court → AI
inspection** on a rival to inspect private projects, scores, blockers and
history. Remove the setting for normal play.

Run `python scripts/ruler_trials.py` from the project environment to
regenerate the three-year report under `reports/phase20-5/phase20.html` and its CSVs.
The script uses a temporary standard Three Marches campaign, seed 20201220,
with every house controlled by the AI. It replaces the previous report.
A holdout continues fighting after rejecting a treaty and is counted separately.

## Phase 20.5 — Political challenges and military setbacks

In **Diplomacy → Fealty**, a landed minor lord can compete for the wardenship.
Each court action costs 75 gold and has a shared 13-week cooldown. Backing,
court favor and evidence expire after a year without campaigning, or on
succession or a change of liege. Regional backing and court service improve
a petition. Spreading scandal can backfire. Military credit comes from
successful defenses and victories over outsiders in the past year. The AI
king normally approves an eligible petition at 20 points. A player king
can still decide personally. Existing office protections apply.

Wardens can challenge the Crown through scandals and overtures to neighboring
AI wardens. Receptive peers may resist royal peace orders and calls to arms
for 26 weeks. The player keeps control of responses. Campaigning against
the king weakens the challenger’s royal oath. AI challengers protect their
reserves and suspend campaigning during wars and emergencies.

Councils remember unsuccessful offensives against each opponent for up to
two years. A favorable settlement or net territorial gain ends that streak.
Repeated failures normally trigger a period of recovery, while highly
vengeful rulers can persist. AI inspection shows recent losses and penalties.

## Phase Eleven — Military logistics

Open **Military → Supply** or click an army banner. Select a supply town,
a food reserve and a road order, then apply the orders. The military map
shows supply routes. Selecting an army also highlights its route.

- Automatic supply favors the nearest home town able to cover the full
  weekly bill, including food, wood and metal. If none can, it prioritizes
  meals and then the smallest shortfall. One town pays the entire draw.
  A pinned town stays selected if the line breaks. Supply travels up to three
  land borders through your own, allied or vassal territory.
- Caravans load first. Armies draw from opening food stocks for this week
  and their reserve of zero, one, two (default) or four weeks. Check a town's
  food breakdown for each army's draw. Releasing an army at home returns
  its remaining food to that town.
- Troops use carried food when cut off. The first short week gives a warning.
  Each further consecutive short week costs 20% of the remaining units,
  rounded up. A full meal resets the count.
- Stationary armies guard your caravans by default. Switch to **Raid** to
  seize cargo from houses at war with yours. Militia cover crossings at
  their location. Professionals also cover roads touching adjacent towns.
  Marching and underfed armies cannot patrol.
- The strongest raider must beat the combined guard strength. Each raider
  can seize one shipment per week and delivers the goods to a reachable
  home settlement. Enemy professional garrisons can raid your roads too.
  Check **Trade → Transit** for risks and **Military → Supply** for reports.

## Phase Thirteen — War and peace

Every militia, footman, spearman and archer unit represents 100 soldiers.
Recruitment consumes 100 residents per unit.

Open a deployment under **Military → Armies** to change the garrison
and army rosters. Disbanding takes effect next week. Crossed swords on
a red marker indicate a raid at a settlement border.

Open **Wars** at the bottom of the map. Each conflict has two leaders.
Answering the banners adds a house to a side.
All members can move and supply troops through friendly land during the
war, and fight any opposing house. The sides share a score and exhaustion.
The AI compares combined military power, including marching and visiting
troops. Existing wars without a recorded leader remain separate.

Only leaders negotiate. Payments are exchanged by leaders. A settlement
awarded in the treaty stays with the house occupying it. When leaders
settle, each supporting house may accept a four-week truce or fight the
opposing leader alone. A player receives a mandatory choice. AI houses
consider grievances, trust, military power, occupied towns and shortages.
Refusal leaves a negative memory with the former allies who signed.
Elimination or an actual change of monarch ends the affected war outright.

Vassals weighing a rebellion consider royal legitimacy, trust in the
king, their local oath, military commitments and shortages. If a supporter
captures the royal seat, its war leader receives the Crown. A losing
claimant forfeits 15 allegiance and one quarter of remaining gold, capped
at 250. A loyal eligible minor lord can replace a defeated warden, even
during a protected term. Surrender, concessions to the Crown, or a Crown
victory by at least 25 points in an AI settlement can trigger these penalties.
White peace does not punish a challenger.

War score counts
victories (10), enemy units lost (2 each) and enemy towns held (25 each).
Your opponent earns the same points against you. War exhaustion increases
by 3 per week, 4 per unit lost and 12 per occupied home settlement.
Half the difference adjusts the war score to determine bargaining power.

- Offer peace without demands, or choose **Set demands**. Keeping an
  occupied town costs 25 points. Each 5 gold in reparations or total tribute
  costs one point. The rival rechecks the terms at the next council.
- Tribute runs for four weekly payments starting the week after peace.
  If a house runs short, it pays what it can that week. Check the treasury
  for actual payments.
- Accept, reject or counter incoming terms. Surrender immediately concedes
  enemy occupations and up to 100 gold. A truce lasts four weeks.
- Half the losing units removed from battle, rounded down, become prisoners.
  A starving garrison surrenders in full. Ransom costs 25 gold per unit.
  At peace, prisoners return free if their house still has a home.

## Trade and caravans

### Friendly deals

Open **Trade → Offers** to review a deal or follow a dispatched caravan.
Each council checks allied houses and vassals for projected four-week
shortages, including freight and army supply needs. AI sellers keep four
weeks of local consumption and reserve planned exports. For food they
also protect the seasonal target if it is higher. Domestic food relief
can travel even when unprofitable and still consumes mounts. Buyers budget up
to a quarter of the treasury per load. Offers use the game's base prices,
with a default of 10 gold per unit, and prioritize food and short journeys.

Only the two trading houses' open land can be used. Each house considers
one new shipment at a time. AI houses can agree with each other directly.
A player deal requires acceptance before any goods, mounts or gold move.
Offers expire after four weeks. Accepting or declining pauses new proposals
from that partner for four weeks. The buyer pays at departure and bears
the risk of loss in transit. Completed deliveries remain silent.

### Manual shipments

In the **Trade** sidebar, select the sending settlement at the top. Click
the destination town on the map. Compare
stored amounts and weekly net income in both towns. Click a resource to
select it. The double arrow swaps towns when you control both. **Max**
fills the shipment using the current goods and available mounts.

- **One time** sends goods from storage immediately. **Weekly** starts
  next week. Routes draw on opening stock in creation order and retry
  without taking partial loads if goods or mounts are short.
- Each shipment spends one mount for every three units, rounded up once
  at departure. Shipping five wood uses two mounts. Mounts travel without
  a transport charge. Distance affects travel time only.
- **Routes** groups weekly shipments by settlement pair. Open a pair to see
  both towns’ reserves, routes in both directions, offers and cargo in transit.
  Edit the destination, goods or quantity, or end a route from this window. Caravans already traveling keep their original destinations.
- **Transit** tracks the cargo and weeks remaining. Wagons cover one
  border a week. The map groups wagons sharing the same road and direction.
  Goods enter local reserves on arrival. If the receiver changes hands,
  the goods return to the sender when it still controls the source.

## Calendar and controls

New campaigns start in Winter, week 1 of 1000. The clock shows the week of
the season and temperature. Seasons last 9–21 weeks each. Longer winters
and summers reach more extreme temperatures near the midpoint. Spring warms
and autumn cools gradually. Reloading keeps the same weather schedule.

| Temperature | Farm output | Stable output | Heating wood per resident food ration |
| --- | --- | --- | --- |
| 0° | 0% | 50% | 2 |
| 25° | 75% | 75% | 2 |
| 50° | 100% | 100% | 1 |
| 75° | 125% | 100% | 0 |
| 100° | 0% | 25% | 0 |

Production scales linearly between rows. Heating changes at 25° and 50°
and is separate from workshop and construction costs.
Each tick advances seven days. Each campaign remembers its speed.
The game starts paused and has no offline or catch-up simulation.

| Key | Action |
| --- | --- |
| Space | Play or pause |
| 1–5 | Select a target of 4, 2, 1, 0.5 or 0.25 seconds per week |
| Period | Advance one week and pause |
| Escape | Close the map menu or panel, then return to the main menu |

Use the top bar on the map or gameplay pages. Pan the map with the middle or
right mouse button. Opening the menu pauses the clock. Submit unsaved
form changes before resuming. A week already being processed finishes before
the pause takes effect. Speed is limited by how quickly the world can update.

- Every tick updates temperature, resources, construction, training,
  army movement, orders, trade, intrigue and rival councils once.
- The first tick crossing into a new month updates families, population,
  prosperity and migration.
- The first tick crossing into a new year collects each settlement's annual
  tax and publishes the previous year's summary.
  The first payday comes after 53 weekly ticks.

Settings let you disable event pauses for shortages, completed work, arrivals,
failed orders and annual reports. Simulation errors roll back the week and
stop the clock. Individual orders can still be rejected during a successful week.

Use **+1 week** on the map to follow the schedule.

## Storage and recovery

The first launch copies the earlier world and crests into Original World.
The old world.sqlite3 remains unchanged. All new games are stored under
`%LOCALAPPDATA%\LoW\campaigns`. Each folder holds its own current.low
SQLite database and independent checkpoints. Each file includes uploaded
crests and map geometry. Keep a copy of the whole campaigns directory while
the game is closed for an external backup. Map editor JSON contains geometry only.

Automatic checkpoints every seven days, on event pauses, after manual runs
and on exit share three rotating slots.
Settings control both. Closing without changes since the last autosave uses
no slot. Restoring a save creates a single **Before last load** undo slot.
If a current world is damaged, open Load Game and restore a valid checkpoint.
The damaged file is retained separately. With no valid checkpoint, use an
external backup. The desktop log is at `%LOCALAPPDATA%\LoW\desktop.log`.

## Development

- `desktop.py` owns the window and server lifetime. `app.py` configures the interface.
- `game/campaigns.py` manages saves and recovery. `game/scenarios.py` seeds new games.
- `game/storage.py` stores versioned SQLite records and manages transactions.
- `game/calendar.py` defines the calendar and schedule. `routes/clock.py` validates each foreground week request.
- `game/engine.py` runs the turn. The game package separates world rules,
  economy, orders, military movement, and trade from request handling.
- `routes/` and `templates/` connect game actions to the interface.
- `json-data/` contains game balance values and province defaults.
- `static/vendor/chart.js` is a local copy of Chart.js 4.4.9 for the climate chart.

Run the integration tests against disposable SQLite worlds.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

"use strict";
document.addEventListener("DOMContentLoaded", () => {
  const $ = selector => document.querySelector(selector);
  const atlas = $("#atlas");
  const menu = $("#menu");
  const gameMenu = $("#game-menu");
  const live = $("#live");

  const headers = {
    "X-Campaign": document.body.dataset.world,
    "X-Clock-View": $("#clock").dataset.view,
    "X-Map-Action": "1"
  };
  let requestId = 0;
  let loading = null;
  const panels = new Map();
  const panelHeaders = () => ({...headers, "X-Panel-Revision":live.dataset.revision, "X-Panel-Lazy":"1"});

  // Keep only pristine templates. Form inputs, scroll and open menus belong
  // to the visible instance and must never leak into a later visit.
  function rememberPanel(key, panel) {
    panels.delete(key);
    panels.set(key, panel.cloneNode(true));
    if (panels.size > 14) panels.delete(panels.keys().next().value);
  }
  async function validatePanel(key, id) {
    try {
      const response = await fetch("/api/realm?" + key, {
        headers:{...panelHeaders(), "X-Panel-Hit":live.dataset.revision}
      });
      if (id !== requestId || response.status === 204) return;
      panels.clear();
      if (response.ok && !edited) await window.refreshRealm();
    } catch (_) { panels.clear(); }
  }
  const wars=$("#war-window");
  const popups = $("#popups");
  let drafts = document.createDocumentFragment();
  let popupRequest = 0;
  function showPopup(dialog) {
    pause();
    popupRequest++;
    if (!wars.hidden) toggleWars();
    popups.replaceChildren(dialog);
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    dialog.show();
  }
  async function fetchDialogs(panel, province) {
    const request = ++popupRequest;
    const params = new URLSearchParams({panel, province});
    const response = await fetch("/api/realm?" + params, {headers:panelHeaders()});
    if (!response.ok) throw Error("Unable to load window.");
    const template = document.createElement("template");
    template.innerHTML = await response.text();
    return request === popupRequest ? template.content : null;
  }
  let selectedVessel=null;
  let warRequest=0, navigating=0, held=false, postponed=false;
  const pendingOrders=new Set();
  let orderTail=Promise.resolve();
  let armyTab="towns", chosenForce="";
  function syncForces(){
    const view=$("#army-overview");
    if(!view)return;
    const options=[...view.querySelectorAll("[data-force]")];
    if(!options.some(el=>el.dataset.force===chosenForce)) chosenForce="";
    for(const el of options) el.setAttribute("aria-expanded",String(el.dataset.force===chosenForce));
    for(const el of view.querySelectorAll("[data-stores]")) el.hidden=el.dataset.stores!==chosenForce;
    for(const el of view.querySelectorAll("[data-army-tab]")) el.setAttribute("aria-pressed",String(el.dataset.armyTab===armyTab));
    for(const el of view.querySelectorAll("[data-army-page]")) el.hidden=el.dataset.armyPage!==(armyTab==="aid"?"aid":"overview");
  }
  function toggleWars(){
    wars.hidden=!wars.hidden;
    $("#war-dock").setAttribute("aria-pressed",String(!wars.hidden));
    if(!wars.hidden){popupRequest++; popups.replaceChildren(); refreshWars();}
  }
  async function refreshWars(force=false){
    if(wars.hidden)return;
    const key=++warRequest;
    const content=wars.querySelector(".war-content");
    try {
      const response=await fetch("/api/realm?panel=diplomacy",{headers:panelHeaders()});
      if(!response.ok)throw Error("Could not refresh wars.");
      const template=document.createElement("template");
      template.innerHTML=await response.text();
      const section=template.content.querySelector('[data-section="Wars"]');
      if(!section || key!==warRequest || (!force && held))return;
      const top=content.scrollTop;
      for(const front of section.querySelectorAll("[data-front-id]")){
        const old=[...content.querySelectorAll("[data-front-id]")].find(x=>x.dataset.frontId===front.dataset.frontId);
        if(!old)continue;
        if(old.dataset.dirty){
          front.replaceWith(old);
          continue;
        }
        front.open=old.open;
        front.dataset.warTab=old.dataset.warTab;
        const expanded=[...old.querySelectorAll("details")].map(d=>d.open);
        front.querySelectorAll("details").forEach((d,i)=>d.open=!!expanded[i]);
      }
      content.replaceChildren(section);
      content.scrollTop=top;
    }catch(e){announce(e.message);}
  }
  wars.addEventListener("input",e=>{
    const front=e.target.closest("[data-front-id]");
    if(front)front.dataset.dirty="1";
  });
  document.addEventListener("pointerdown",e=>{
    if(e.target.closest("#panel,#popups,#war-window,#army-banners,#stocks,#water-inspector,#notice-stack"))held=true;
  },true);
  function releaseUI(){
    setTimeout(()=>{
      held=false;
      if(postponed && !navigating && !pendingOrders.size){postponed=false;window.refreshRealm();}
    },0);
  }
  window.addEventListener("pointerup",releaseUI,true);
  window.addEventListener("pointercancel",releaseUI,true);
  window.addEventListener("blur",releaseUI);

  let edited = false;
  const pause = () => document.dispatchEvent(new Event("low:pause"));

  function announce(text, topic = "realm", ids = []) {
    window.showNotices(text, false, [topic], ids);
  }
  // The panel is replaced after each week. Resolve the current row again on refresh.
  const resourceRow = '#live [aria-describedby^="flow-"]';
  let lastTip;
  function showFlow(row) {
    if (lastTip) lastTip.hidden = true;
    lastTip = null;
    if (!row || (row.closest("details[open]") && !row.matches(".oath-score,.upgrade-preview"))) return;
    const tip = document.getElementById(row.getAttribute("aria-describedby"));
    if (!tip) return;
    if (tip.dataset.preview && !tip.dataset.loading) {
      tip.dataset.loading = "1";
      const params = new URLSearchParams({province:$("#panel").dataset.pid, building:tip.dataset.preview});
      fetch("/api/upgrade-preview?" + params, {headers:panelHeaders()})
        .then(async response => {
          if (!response.ok) throw Error();
          const html = await response.text();
          if (!tip.isConnected) return;
          (tip.querySelector(".work-forecast") || tip).innerHTML = html;
          delete tip.dataset.preview;
          if (lastTip === tip) showFlow(row);
        }).catch(() => {
          delete tip.dataset.loading;
          (tip.querySelector(".work-forecast") || tip).textContent = "Forecast unavailable. Reopen Build to refresh.";
        });
    }
    const box = row.getBoundingClientRect();
    if (row.closest("#stocks")) {
      tip.hidden = false;
      tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8,
        box.left + (box.width - tip.offsetWidth) / 2)) + "px";
      const list = tip.querySelector(".house-flow-list");
      tip.querySelector("footer small").hidden = list.scrollHeight <= list.clientHeight;
      lastTip = tip;
      return;
    }
    if (atlas.classList.contains("closed") && !row.closest("#town-window")) return;
    const body = (row.closest(".province-fixed") || $(".panel-body")).getBoundingClientRect();
    if (box.bottom <= body.top || box.top >= body.bottom) return;
    tip.hidden = false;
    const side = row.closest("#town-window") ? body.right + 12 : body.left - tip.offsetWidth - 12;
    tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8,side)) + "px";
    tip.style.top = Math.max(8, Math.min(innerHeight - tip.offsetHeight - 8,
      box.top + (box.height - tip.offsetHeight) / 2)) + "px";
    lastTip = tip;
  }
  function syncFlow() {
    showFlow($(resourceRow + ":hover") || $(resourceRow + ":focus-visible"));
  }
  document.addEventListener("pointerover", e => {
    const row = e.target.closest(resourceRow);
    if (row && e.pointerType !== "touch") showFlow(row);
  });
  document.addEventListener("pointerout", e => {
    const row = e.target.closest(resourceRow);
    if (row && !row.contains(e.relatedTarget)) showFlow(null);
  });
  document.addEventListener("focusin", e => {
    if (e.target.matches(resourceRow)) showFlow(e.target);
  });
  document.addEventListener("focusout", e => {
    if (e.target.matches(resourceRow)) showFlow(null);
  });
  function revealResourceOrders(account) {
    const body = account.closest(".panel-body");
    if (!body || !account.open) return;
    const orders = account.querySelector(".excess-order");
    const top = account.getBoundingClientRect().top - body.getBoundingClientRect().top;
    const bottom = orders.getBoundingClientRect().bottom - body.getBoundingClientRect().bottom;
    if (top < 0 || bottom > 0) body.scrollTop += Math.min(top, bottom > 0 ? bottom + 8 : 0);
  }
  document.addEventListener("click", e => {
    const account = e.target.closest("summary.reserve")?.parentElement;
    if (account) requestAnimationFrame(() => revealResourceOrders(account));
  });
  document.addEventListener("toggle", e => {
    if (e.target.matches?.("[data-account]")) syncFlow();
  }, true);
  document.addEventListener("scroll", e => {
    if (e.target.matches?.(".panel-body,.build-list")) syncFlow();
  }, true);
  // Keep the pointer on the resource while browsing a long settlement list.
  function scrollHouse(event, distance) {
    const local = lastTip?.querySelector(".flow-sheet");
    const list = local ? lastTip : lastTip?.querySelector(".house-flow-list");
    if (list && event.target.closest(local ? "[data-resource]" : "#stocks") && list.scrollHeight > list.clientHeight) {
      event.preventDefault();
      list.scrollTop += distance;
    }
  }
  document.addEventListener("wheel", e => scrollHouse(e, e.deltaY), {passive:false});
  document.addEventListener("keydown", e => {
    if (e.key === "PageDown" || e.key === "PageUp") scrollHouse(e, e.key === "PageDown" ? 180 : -180);
  });
  window.addEventListener("resize", syncFlow);
  function resetEditing() {
    edited = false;
    document.dispatchEvent(new Event("low:edited"));
  }
  function toggleMenu(show) {
    if (show) pause();
    menu.hidden = !show;
    gameMenu.setAttribute("aria-expanded", String(show));
  }
  function collapse(value) {
    atlas.classList.toggle("closed", value);
    const panel = $("#panel"), toggle = $("#panel-toggle");
    toggle.hidden = panel.dataset.name === "map" && !panel.dataset.home;
    toggle.title = value ? "Show panel" : "Hide panel";
    toggle.setAttribute("aria-label", toggle.title);
    toggle.setAttribute("aria-expanded", String(!value));
    // Settlement windows share the panel DOM but stay usable over the map.
    panel.inert = value && !panel.hasAttribute("data-inline-town");
    for (const child of panel.children) {
      if (child.id !== "town-window") child.inert = value;
    }
    if (value) showFlow(null);
  }

  function selectFacility(name) {
    const panel = $("#panel");
    panel.dataset.facility = name;
    for (const tab of panel.querySelectorAll("[data-facility]"))
      tab.setAttribute("aria-pressed", String(tab.dataset.facility === name));
    for (const list of panel.querySelectorAll("[data-catalog]"))
      list.hidden = list.dataset.catalog !== name;
  }

  function selectSection(name) {
    if (name === "Port") {
      selectFacility("Port");
      name = "Recruit";
    }
    const panel = $("#panel");
    const sections = [...panel.querySelectorAll("[data-section]")];
    if (!sections.length) return;
    if (panel.dataset.name === "build") {
      // Open a category with something to build on the first visit.
      if (!name) name = sections.find(s => s.querySelector(".building"))?.dataset.section;
      const list = panel.querySelector(".new-column .build-list");
      if (list) list.scrollTop = 0;
    }
    if (!sections.some(s => s.dataset.section === name)) name = sections[0].dataset.section;
    panel.dataset.current = name;
    if (name === "Merchant Fleets") {
      const grid = panel.querySelector(".mf-grid");
      if (grid && fleetSelection.has(grid.dataset.harbor)) selectMerchant(grid, fleetSelection.get(grid.dataset.harbor));
    }
    if (panel.dataset.name === "diplomacy") {
      panel.querySelector(".panel-head h1").textContent = name === "Houses" ? "Choose a house" : name;
    }

    for (const section of sections) section.hidden = section.dataset.section !== name;
    for (const tab of panel.querySelectorAll("[data-show]")) {
      tab.setAttribute("aria-pressed", String(tab.dataset.show === name));
    }
    $(".panel-body").scrollTop = 0;
  }

  const fleetSelection = new Map();
  function selectMerchant(grid, id) {
    const choices = [...grid.querySelectorAll("[data-pick-fleet]")];
    if (!choices.some(b => b.dataset.pickFleet === id)) return;
    fleetSelection.set(grid.dataset.harbor, id);
    for (const b of choices) b.setAttribute("aria-pressed", String(b.dataset.pickFleet === id));
    for (const part of grid.querySelectorAll("[data-for-fleet]")) part.hidden = part.dataset.forFleet !== id;
  }
  document.addEventListener("click", e => {
    const choice = e.target.closest("[data-pick-fleet]");
    if (choice) selectMerchant(choice.closest(".mf-grid"), choice.dataset.pickFleet);
  });

  document.addEventListener("low:reveal-order", e => {
    const form = e.target;
    const catalog = form.closest("[data-catalog]");
    if (catalog) selectFacility(catalog.dataset.catalog);
    const page = form.closest(".house-pages > section");
    if (page?.hidden) form.closest("dialog").querySelector('[aria-controls="'+page.id+'"]')?.click();
    if (form.closest("#panel")) {
      if (!form.closest("#town-window")) collapse(false);
      const section = form.closest("[data-section]");
      if (section?.hidden) selectSection(section.dataset.section);
    }
  });

  function paginate(list, page) {
    const size = Number(list.dataset.paginate);
    const pages = Math.ceil(list.children.length / size);
    if (pages <= 1) return;
    page = Math.max(1, Math.min(pages, page));
    list.dataset.page = page;
    [...list.children].forEach((item, i) => item.hidden = Math.floor(i / size) !== page - 1);
    let nav = list.previousElementSibling;
    if (!nav?.matches(".pager")) {
      nav = document.createElement("nav");
      nav.className = "pager";
      nav.innerHTML = '<button data-step="-1">‹ Prev</button><small></small><button data-step="1">Next ›</button>';
      list.before(nav);
    }
    nav.querySelector("small").textContent = page + " / " + pages;
    nav.firstElementChild.disabled = page === 1;
    nav.lastElementChild.disabled = page === pages;
  }

  function setupPanel(section, page = 1) {
    // Keep unopened forms out of the live DOM so their IDs never collide
    // with a window that belongs to a previously selected settlement.
    drafts = document.createDocumentFragment();
    drafts.append(...document.querySelectorAll("#panel dialog"));
    const body = $(".panel-body");
    const controls = document.createElement("div");
    controls.className = "panel-controls";
    for (const el of body.querySelectorAll(":scope > .picker, :scope > #court-select, :scope > .estate-tabs")) {
      if ($("#panel").matches('[data-name="province"],[data-inline-town]') && el.matches(".settlement-picker")) {
        $("#panel .panel-head h1").replaceWith(el);
      } else controls.append(el);
    }
    const sections = [...body.querySelectorAll(":scope > [data-section]")];
    if (sections.length && $("#panel").dataset.name !== "diplomacy") {
      const tabs = document.createElement("nav");
      tabs.className = "estate-tabs";
      tabs.setAttribute("aria-label", "Panel sections");
      for (const part of sections) {
        if (part.dataset.section === "Wars") continue;
        const button = document.createElement("button");
        button.dataset.show = part.dataset.section;
        button.textContent = (part.dataset.section==="Organize" ? "Overview" : part.dataset.section) + (Number(part.dataset.count) ? " (" + part.dataset.count + ")" : "");
        tabs.append(button);
      }
      controls.append(tabs);
    }
    if (controls.children.length) body.before(controls);
    selectSection(section);
    for (const list of body.querySelectorAll("[data-paginate]")) paginate(list, page);
  }

  function updateRoster(form, reset) {
    const peer = form.elements.partner?.selectedOptions[0];
    const pool = peer ? JSON.parse(peer.dataset.pool) : null;
    const returning = Number(form.dataset.return);
    form.querySelector("[data-source]").textContent = returning ? "Remaining" : peer?.textContent || "Garrison";
    let total = 0, left = 0;
    for (const row of form.querySelectorAll("[data-uid]")) {
      const input = row.querySelector("input");
      const start = Number(row.dataset.start);
      const available = start + (pool ? pool[row.dataset.uid] || 0 : Number(row.dataset.free));
      if (reset) input.value = start;
      input.max = available;
      row.hidden = !available;
      const n = input.valueAsNumber || 0;
      const slider=row.querySelector("[data-range]");
      if(slider){
        slider.max=available;
        slider.value=n;
        row.querySelector("[data-all]").disabled=n===available;
      }
      total += n;
      left += available-n;
      row.querySelector("b").textContent = available-n;
      row.querySelector("[data-step='-1']").disabled = n<=0;
      row.querySelector("[data-step='1']").disabled = n>=available;
    }
    const staying=form.querySelector("[data-staying]");
    if(staying) staying.textContent=left.toLocaleString()+" remain in garrison";
    form.querySelector("[data-total]").textContent = total.toLocaleString()+(returning?" returning home":" soldiers");
    form.querySelector("[type=submit]").disabled = !total || (!!peer?.value && left<1);
    form.querySelector("[role=alert]").textContent = peer?.value && left<1 ? "Keep at least one unit in the other army." : "";
  }
  document.addEventListener("input",e=>{
    const form = e.target.closest("[data-roster]");
    if(form && e.target.hasAttribute("data-range")){
      e.target.closest("[data-uid]").querySelector("input[type=number]").value=e.target.value;
    }
    if (form) updateRoster(form,e.target.name==="partner");
  });

  function tradeTown(id) {
    return JSON.parse($("#trade-towns").textContent).find(t => t.id === id);
  }

  function seaPlan() {
    const home=$("#choose").value, target=$("#export-route").elements.trade_to_id.value;
    return JSON.parse($("#sea-plans").textContent).find(p=>
      (p.a===home && p.b===target) || (p.a===target && p.b===home));
  }

  function pairRoutes() {
    const home = $("#choose").value;
    const target = $("#export-route").elements.trade_to_id.value;
    const lanes=JSON.parse($("#trade-lanes").textContent).filter(r =>
      (r.source === home && r.target === target) || (r.source === target && r.target === home));
    const plan=seaPlan();
    if(plan){
      for(const [source,dest,goods] of [[plan.a,plan.b,plan.out],[plan.b,plan.a,plan.back]]){
        for(const [good,amount] of Object.entries(goods)){
          lanes.push({source,target:dest,good,amount,mode:"sea",paired:true,
                      id:source===home ? "leg:"+good : null});
        }
      }
    }
    return lanes;
  }

  function chooseShipment(route, good) {
    const fields = $("#export-route").elements;
    if (route && route.source !== $("#choose").value) {
      editRoute({from:route.source,to:route.target,editRoute:route.id,good:route.good,
                 transport:route.mode,amount:route.amount});
      return;
    }
    if(route && !route.paired) fields.fleet_id.value="";
    if(!route && !good)delete fields.fleet_id.form.dataset.fleetPair;
    fields.route_id.value = route?.id || "";
    fields.resource.value = route?.good || good || fields.resource.options[0].value;
    if (route) fields.transport.value = route.mode;
    fields.command_type.value = route || (fields.transport.value==="sea" && seaPlan()) ||
      (!good && pairRoutes().some(r=>!r.fleet)) ? "trade_save" : "trade_send";
    fields.amount.value = route?.amount ?? (good ? 2 : "");
    resetEditing();
    exportPreview();
  }

  function selectPairRoute(mode) {
    const fields = $("#export-route").elements;
    const home = $("#choose").value;
    if(!mode && seaPlan()) mode="sea";
    const existing = pairRoutes().find(r => r.id && !r.fleet && r.source === home && (!mode || mode === r.mode));
    fields.transport.value = mode || existing?.mode || "land";
    chooseShipment(existing);
  }

  function exportPreview() {
    const form = $("#export-route");
    if (!form) return;
    const f = form.elements, town = tradeTown(f.trade_to_id.value);
    const home = $("#choose").value;
    const hint = $("#trade-hint");
    hint.classList.remove("loss");
    hint.hidden = !!town;
    hint.textContent = "Click another town to send goods from '" + $("#choose").selectedOptions[0].textContent + "'";
    for (const group of document.querySelectorAll(".trade-workspace [data-needs-town]")) group.hidden = !town;
    const submit = form.querySelector('button[type="submit"]');
    const modes = form.querySelectorAll("[data-mode-route]");
    const rows = document.querySelectorAll("button.transfer-grid");
    for (const row of rows) row.disabled = !town;
    $("#destination-name").textContent = town?.name || "Destination";
    if (!town) {
      submit.disabled = true;
      for (const button of modes) button.disabled = true;
      for (const row of rows) {
        row.removeAttribute("aria-pressed");
        row.children[1].textContent = row.children[3].textContent = "";
        for (const cell of row.lastElementChild.children) {cell.textContent="—"; cell.className="";}
      }
      return;
    }
    if (!town.sea_weeks) f.transport.value = "land";
    else if (!town.weeks) f.transport.value = "sea";
    const sea = f.transport.value === "sea";
    for (const button of modes) {
      const water = button.dataset.modeRoute === "sea";
      button.disabled = !(water ? town.sea_weeks : town.weeks);
      button.title = button.disabled ? (water ? "Requires two connected ports" : "No land route") : "";
      button.setAttribute("aria-pressed",String(water === sea));
    }
    const domestic=sea && town.house===form.dataset.house;
    const plan=domestic ? seaPlan() : null;
    f.schedule_ids.disabled=!domestic;
    f.schedule_ids.value=plan?.ids.join(",")||"";
    const routes = pairRoutes().filter(r => r.mode === f.transport.value);
    const editing = routes.find(r=>r.id && r.id===f.route_id.value && !r.fleet && r.source===home);
    if (!editing) f.route_id.value = "";
    const key = f.resource.value;
    const choice = $("#shipment-choice");
    const listKey = JSON.stringify([town.id,sea,editing?.id]);
    if (choice.dataset.list !== listKey) {
      choice.dataset.list = listKey;
      choice.replaceChildren();
      const group = document.createElement("optgroup");
      group.label = domestic ? "On this route" : "Existing weekly routes";
      for (const r of routes.filter(r=>r.id && !r.fleet)) {
        const incoming = r.source !== home;
        const option = new Option((incoming ? "← " : "→ ") + r.good + " · " + r.amount + " / trip", "route:"+r.id);
        group.append(option);
      }
      if (group.children.length) choice.append(group);
      const goods = document.createElement("optgroup");
      goods.label = "New shipment";
      for (const o of f.resource.options) {
        goods.append(new Option(o.value, "new:"+o.value));
      }
      choice.append(goods);
    }
    choice.value = editing ? "route:"+editing.id : "new:"+key;
    $("#sea-fleet").hidden = !sea;
    f.fleet_id.disabled = !sea;
    if (!sea) f.fleet_id.value = "";
    for(const o of f.fleet_id.options){
      if(!o.value)continue;
      o.disabled=o.hidden=!domestic && (o.dataset.home!==home || o.dataset.away==="1");
    }
    const selectionKey=JSON.stringify([town.id,sea]);
    if(form.dataset.fleetPair!==selectionKey){
      form.dataset.fleetPair=selectionKey;
      f.fleet_id.value=plan?.fleets.length===1 ? plan.fleets[0] : "";
      if(f.fleet_id.selectedIndex<0)f.fleet_id.selectedIndex=0;
    }
    const fleet = sea && f.fleet_id.value ? f.fleet_id.selectedOptions[0] : null;
    if (fleet) f.command_type.value = "trade_save";
    f.command_type.options[1].textContent = fleet || domestic ? "Per voyage" : "Weekly";
    const once = f.command_type.value === "trade_send";
    f.command_type.options[0].disabled = !!editing;
    const shared=domestic && !once;
    f.fleet_id.options[0].textContent=shared ? "Unassigned" : "Unassigned ships";
    form.querySelector('[value="remove_goods"]').hidden=!editing?.paired;
    $("#route-target").textContent = town.name;
    $("#swap-towns").disabled = ![...$("#choose").options].some(o => o.value===town.id && o.hasAttribute("data-owned"));
    $("#trade-title").textContent = editing ? sea ? "Edit sea route" : "Edit caravan" : "New shipment";
    $("#cancel-edit").hidden = !editing;
    const qty = f.amount.valueAsNumber || 0;
    const stored = Number(f.resource.selectedOptions[0].dataset.stock);
    const mounts = Number([...f.resource.options].find(o=>o.value==="Mounts")?.dataset.stock || 0);
    const rate = Number(form.dataset.capacity);
    const cost = key==="Mounts" ? 0 : Math.ceil(qty/rate);
    const holds = JSON.parse(form.dataset.holds);
    const capacity = fleet ? Number(fleet.dataset.hold) : holds.reduce((n,v)=>n+v,0);
    const other=routes.filter(r=>r.paired && r.source===home && r.good!==key).reduce((n,r)=>n+r.amount,0);
    const inbound=routes.filter(r=>r.paired && r.source!==home).reduce((n,r)=>n+r.amount,0);
    const used=shared ? other+qty : qty;
    const available=shared ? fleet ? capacity-other : stored : capacity;
    const max = Math.floor(Math.min(stored,sea ? available : key==="Mounts" ? Infinity : mounts*rate));
    $("#max-load").disabled = max<=0;
    $("#max-load").dataset.limit = max;
    const weeks = sea ? town.sea_weeks : town.weeks;
    const active = !shared && !fleet && !once && town.active?.[f.transport.value];
    const arrival = active ? active.arrival : weeks;
    const back = active ? active.home : weeks + (sea ? weeks : town.back);
    const duration = $("#route-duration");
    duration.textContent = (arrival ? "Arrival "+arrival+"w" : "Arrived") + (once ? "" : " / Home "+back+"w");
    duration.title = active ? "Home port or town: "+active.base+". Changes apply on the next round trip." : "Weeks from departure";
    $("#cost-label").textContent = fleet ? "Cargo / fleet capacity" : sea ? "Cargo needed / free" : "Mounts per trip";
    $("#route-cost").textContent = sea ? qty.toLocaleString()+" / "+capacity.toLocaleString() : cost.toLocaleString();
    const room = Math.max(0,Math.min(town.space,(town.limits[key]??Infinity)-(town.stock[key]||0)));
    $("#shipment-label").textContent = editing ? "Current shipment" : "Room for "+key;
    $("#route-current").textContent = editing ? editing.amount+" "+key+" / trip" : Math.floor(room).toLocaleString();
    if(shared){
      $("#cost-label").textContent="This direction / capacity";
      $("#route-cost").textContent=used.toLocaleString()+" / "+(fleet ? capacity.toLocaleString() : "Unassigned");
    }
    const shortage = stored<qty || (!shared && (sea ? capacity<qty : mounts<cost));
    const oversized = shared ? fleet && Math.max(used,inbound)>capacity : sea && qty>(fleet ? capacity : Number(form.dataset.total));
    submit.disabled = !f.amount.validity.valid || (once && shortage) || oversized;
    submit.textContent = shared ? "Save sea route" : fleet ? "Assign to fleet" : editing ? sea ? "Save sea route" : "Save caravan" : once ? "Send now" : "Start weekly route";
    const note = $("#export-balance");
    note.classList.toggle("loss", !active || oversized || !f.amount.validity.valid);
    note.textContent = !f.amount.value ? "" : !f.amount.validity.valid ? "Enter a positive whole amount." :
      oversized && shared ? "Each direction must fit the fleet. Opposite load: "+inbound+"." :
      shared && !fleet ? "Route will wait for a merchant fleet." :
      oversized ? (fleet ? "Shipment exceeds fleet capacity." : "Insufficient ship capacity.") : active ? "Changes apply after returning to "+active.base+"." : shortage ? "Short of goods or transport."+(once?"":" Route will wait.") :
      qty>room ? "Excess may be lost on arrival." : editing?.blocked || "";
    note.hidden = !note.textContent;
    const mode = sea ? "Sea Route" : "Caravans";
    $("#transfer-title").textContent = once ? "One-time transfer" : mode;
    const voyages = routes.some(r=>r.agreement);
    $("#transfer-period").textContent = once ? mode : voyages ? "Per week / per trip" : "Per trip";
    const draw = (cell,n) => {
      cell.textContent = n ? (n>0?"+":"")+n.toLocaleString() : "";
      cell.className = n>0?"gain":n<0?"loss":"";
    };
    for (const row of rows) {
      const good = row.dataset.resource;
      row.setAttribute("aria-pressed",String(good===key));
      row.lastElementChild.querySelector("b").textContent = (town.stock[good]||0).toLocaleString();
      const delta = row.lastElementChild.querySelector("small");
      draw(delta,town.net[good]||0);
      if (!delta.textContent) delta.textContent="—";
      // Keep recurring cargo visible while drafting a one-off shipment.
      // Never combine weekly and per-voyage amounts into one total.
      const amounts = {weekly:[0,0],voyage:[0,0]};
      for (const r of routes) {
        if (r.good !== good) continue;
        const replaced = !once && !editing && !r.agreement && !r.fleet && r.source===home && good===key && f.amount.validity.valid;
        if (replaced) continue;
        const amount = r === editing && f.amount.validity.valid ? qty : r.amount;
        amounts[r.agreement ? "weekly" : "voyage"][r.source===home ? 0 : 1] += amount;
      }
      if (!once && !editing && good===key && f.amount.validity.valid) amounts.voyage[0] += qty;
      for (const [i,sign] of [[1,-1],[3,1]]) {
        const cell = row.children[i];
        cell.replaceChildren();
        cell.className = "trade-periods";
        for (const [period,values] of Object.entries(amounts)) {
          for (const [direction,n] of values.entries()) {
            if (!n) continue;
            const part = document.createElement("span");
            draw(part, direction ? -sign*n : sign*n);
            if (voyages) part.append(period==="weekly" ? " / wk" : " / trip");
            cell.append(part);
          }
        }
      }
    }
  }

  async function swapTowns() {
    const current = $("#export-route").elements;
    const from = $("#choose").value, to = current.trade_to_id.value;
    const transport = current.transport.value;
    const paired=transport==="sea" && seaPlan();
    const good = current.resource.value, amount = current.amount.value, kind = current.command_type.value;
    resetEditing();
    await openPanel("trade", to, null, null, "Trade");
    if ($("#choose")?.value !== to || !$("#export-route")) return;
    const fields = $("#export-route").elements;
    fields.trade_to_id.value = from;
    if(paired){
      selectPairRoute("sea");
      return;
    }
    fields.resource.value = good;
    fields.transport.value = transport;
    fields.amount.value = amount;
    fields.command_type.value = kind;
    fields.amount.dispatchEvent(new Event("input", {bubbles:true}));
  }

  async function openPair(from, to) {
    pause();
    const opened = await openPanel("trade", from, null, null, "Trade");
    if (!opened) return;
    const form = $("#export-route");
    if (!form || $("#choose")?.value !== from ||
        !tradeTown(to)) {
      announce("These towns no longer have a reachable trade route.");
      selectSection("Routes");
      return;
    }
    form.elements.trade_to_id.value = to;
    selectPairRoute();
    return form;
  }

  function syncRoute(form, source) {
    const slider = form.querySelector("input[type=range]");
    const amount = form.elements.amount;
    if (source === slider) amount.value = slider.value;
    else if (amount.validity.valid) {
      slider.max = Math.max(Number(slider.max), amount.valueAsNumber);
      slider.value = amount.value;
    }
    form.querySelector("[type=submit]").disabled =
      !amount.validity.valid || amount.valueAsNumber === Number(amount.defaultValue);
  }
  document.addEventListener("input", e => {
    const form = e.target.closest(".route-quick");
    if (form) syncRoute(form, e.target);
  });
  document.addEventListener("reset", e => {
    if (e.target.matches(".route-quick")) queueMicrotask(() => syncRoute(e.target));
  });

  async function editRoute(data) {
    const form = await openPair(data.from, data.to);
    if (!form) return;
    const fields = form.elements;
    fields.route_id.value = data.editRoute;
    fields.command_type.value = "trade_save";
    fields.resource.value = data.good;
    fields.transport.value = data.transport;
    fields.amount.value = data.amount;
    form.scrollIntoView({block:"nearest"});
    fields.amount.dispatchEvent(new Event("input", {bubbles:true}));
    fields.amount.select();
  }
  document.addEventListener("input", e => {
    if (e.target.name === "trade_to_id") {
      const hint = $("#trade-hint");
      hint.classList.remove("loss");

      selectPairRoute();
      return;
    }
    if (e.target.id === "shipment-choice") {
      const value=e.target.value;
      chooseShipment(pairRoutes().find(r=>r.id && "route:"+r.id===value),value.slice(4));
      return;
    }
    if (e.target.closest("#export-route")) {
      if(e.target.name==="command_type" && e.target.value==="trade_send") e.target.form.elements.fleet_id.value="";
      exportPreview();
    }
  });
  const decree = $("#decree");
  decree.addEventListener("cancel", e => e.preventDefault());
  window.showDecree = order => {
    if (!order) {
      if (decree.open) decree.close();
      return;
    }
    pause();
    decree.querySelector("strong").textContent = order.issuer + " · Reply required";
    decree.querySelector("h2").textContent = order.title;
    decree.querySelector(":scope > p").textContent = order.terms;
    const sides = decree.querySelector("section");
    sides.replaceChildren();
    sides.hidden = !order.allies;
    if (order.allies) {
      for (const [label, value] of [["War reason", order.cause], ["Declared by", order.aggressor],
                                    ["Your side", order.allies.join(", ")], ["Opposition", order.opponents.join(", ")]]) {
        if (!value) continue;
        const item = document.createElement("p");
        const title = document.createElement("b");
        title.textContent = label;
        item.append(title, document.createTextNode(value));
        sides.append(item);
      }
    }
    const error = decree.querySelector("small");
    error.textContent = "";
    const actions = decree.querySelector("div");
    actions.replaceChildren();
    const choices = Object.entries(order.choices);
    if (order.choices.sign) choices.sort(([a],[b]) => Number(b==="sign") - Number(a==="sign"));
    for (const [choice, label] of choices) {
      const button = document.createElement("button");
      button.textContent = label;
      button.onclick = async () => {
        if (actions.inert) return;
        actions.inert = true;
        try {
          const response = await fetch(order.endpoint + choice, {
            method:"POST", headers, body:new URLSearchParams(order.fields)
          });
          if (!response.ok) throw Error("Could not record your answer. Try again.");
          const result = await response.json();
          decree.close();
          await refresh();
          announce(result.messages.join(" "), "fealty", result.notice_ids);
        } catch (err) {
          error.textContent = err.message;
        } finally {
          actions.inert = false;
        }
      };
      actions.append(button);
    }
    if (!decree.open) decree.show();
  };

  function openNegotiation(key, source = drafts) {
    const dialog = [...source.querySelectorAll("[data-negotiation]")]
      .find(item => item.dataset.negotiation === key);
    if (!dialog) return announce("That offer has expired.");
    showPopup(dialog.cloneNode(true));
    checkTerms(popups.querySelector("form"));
  }

  function tradeImpact(form, towns) {
    const box = form.querySelector("[data-impact]");
    const t = JSON.parse(box.dataset.terms);
    const town = form.elements.town?.value || t.town;
    const delta = {};
    const add = (good,n) => delta[good] = (delta[good] || 0) + n;
    function cargo(good,n) {
      add(good,n);
      if (n < 0 && good !== "Gold" && good !== "Mounts" && !t.sea.includes(town))
        add("Mounts",-Math.ceil(-n/t.mounts));
    }
    if (!t.release) {
      const sign = t.selling ? -1 : 1;
      const amount = form.elements.send_amount || form.elements.partial;
      cargo(t.resource, sign * (amount ? Math.max(0,Number(amount.value)) : t.amount));
      if (form.hasAttribute("data-counter")) {
        for (const row of form.querySelectorAll(".payment-line"))
          cargo(row.querySelector("[name=payment]").value,-sign*Math.max(0,Number(row.querySelector("[name=quantity]").value)));
      } else {
        for (const [g,n] of Object.entries(t.payments)) if (n) cargo(g,-sign*n);
      }
    }
    const rows = new Map();
    function change(id,g,n) {
      const key = (g==="Gold" ? "house" : id) + ":" + g;
      if (!rows.has(key)) {
        const before = g==="Gold" ? (t.weekly ? t.gold : t.treasury)
          : (t.weekly ? towns[id].net : towns[id].stock)[g] || 0;
        rows.set(key,{id,g,before,after:before});
      }
      rows.get(key).after += n;
    }
    for (const [g,n] of Object.entries(delta)) change(town,g,n);
    for (const [g,n] of Object.entries(t.prior)) if (n) change(t.home,g,-n);
    box.replaceChildren();
    const cell = (text,style="") => {
      const span = document.createElement("span");
      span.textContent = text;
      span.className = style;
      box.append(span);
    };
    const number = n => (t.weekly && n>0 ? "+" : "") + n.toLocaleString();
    cell(t.weekly ? "Weekly balance" : "One-time stock","impact-title");
    cell("Before"); cell("After");
    const deficits = [];
    for (const {id,g,before,after} of rows.values()) {
      const label = id!==town && g!=="Gold" ? g+" · "+towns[id].name : g;
      cell(label);
      cell(number(before),before<0 ? "loss" : "");
      cell(number(after),after<0 ? "loss" : after>0 ? "gain" : "");
      if (after<0 && before>=0) deficits.push(label);
    }
    if (deficits.length) cell((t.weekly ? "New deficit · " : "Insufficient stock · ")+deficits.join(", "),"impact-note loss");
    const goldNote = rows.has("house:Gold") ? " Gold includes taxes and trade only." : "";
    cell(t.weekly ? "Once deliveries begin, before any new overflow." + goldNote
                  : "After delivery. Weekly income stays the same.","impact-note");
  }

  function checkTerms(form,changed=false) {
    const towns = JSON.parse($("#local-trade-stocks").textContent);
    tradeImpact(form,towns);
    if (!form.hasAttribute("data-counter")) return;
    const submit = form.querySelector('[value="suggest"]');
    if (changed) submit.textContent = "Suggest deal";
    const verdict = form.querySelector("[data-verdict]");
    submit.disabled = true;
    verdict.textContent = "";
    verdict.className = "";
    const selected = towns[form.elements.town.value];
    for (const row of form.querySelectorAll("[data-stock-good]")) {
      const g = row.dataset.stockGood;
      const net = selected.net[g] || 0;
      row.querySelector("b").textContent = (selected.stock[g] || 0).toLocaleString();
      const flow = row.querySelector("i:last-child");
      flow.textContent = (net > 0 ? "+" : "") + net.toLocaleString();
      flow.className = net < 0 ? "loss" : net > 0 ? "gain" : "";
    }
    submit.disabled = !form.querySelector("[name=payment]") || !form.checkValidity();
  }
  document.addEventListener("input",e => {
    const form = e.target.closest(".bargain form");
    if (form && !e.target.matches("[data-add-payment]")) checkTerms(form,true);
  });
  document.addEventListener("change", e => {
    const select = e.target;
    if (!select.matches("[data-add-payment]") || !select.value) return;
    const form = select.form;
    const option = select.selectedOptions[0];
    const row = form.querySelector("[data-payment-row]").content.firstElementChild.cloneNode(true);
    row.querySelector("[name=payment]").value = option.value;
    row.querySelector("span").textContent = option.value;
    row.querySelector("button").setAttribute("aria-label","Remove " + option.value);
    const input = row.querySelector("[name=quantity]");
    input.value = option.dataset.price || 1;
    form.querySelector("[data-payments]").append(row);
    option.disabled = true;
    select.value = "";
    input.select();
    checkTerms(form,true);
  });

  const stack = $("#notice-stack");
  const tip = $("#notice-tip");
  function previewNotice(event) {
    const circle = event.target.closest("[data-notice]");
    if (!circle) return;
    tip.dataset.topic = circle.dataset.topic;
    tip.querySelector("strong").textContent = circle.dataset.heading;
    tip.querySelector("span").textContent = circle.dataset.message;
    tip.hidden = false;
    const box = circle.getBoundingClientRect();
    tip.style.left = (box.right+10)+"px";
    tip.style.top = Math.max(8, Math.min(box.top, innerHeight-tip.offsetHeight-8))+"px";
  }
  for (const name of ["pointerover","focusin"]) stack.addEventListener(name,previewNotice);
  for (const name of ["pointerout","focusout","scroll"]) stack.addEventListener(name,() => tip.hidden=true);
  const clearing = new Set();
  function updateUnread() {
    const count = $("#rail b");
    count.textContent = stack.childElementCount;
    count.hidden = !stack.childElementCount;
    $("#panel").dataset.unread = count.textContent;
  }
  async function readReport(button) {
    const key = button.dataset.notice;
    clearing.add(key);
    tip.hidden = true;
    const circle = [...stack.children].find(el=>el.dataset.notice===key);
    circle?.remove();
    updateUnread();
    try {
      const reply = await fetch("/api/notifications/read",{method:"POST",headers,
        body:new URLSearchParams({notice:key})});
      if (!reply.ok) throw Error("Unable to read report.");
      const target = await reply.json();
      button.classList.remove("fresh");
      return target;
    } catch (error) {
      clearing.delete(key);
      if (circle && ![...stack.children].some(el=>el.dataset.notice===key)) stack.prepend(circle);
      updateUnread();
      throw error;
    }
  }
  async function openHouseTab(town, tab, source) {
    const content = source || await fetchDialogs("province", town);
    const profile = content?.querySelector("#house-profile")?.cloneNode(true);
    if (!profile) return false;
    profile.dataset.town = town;
    showPopup(profile);
    profile.querySelector('[data-profile-tab="'+tab+'"]')?.click();
    for (const form of profile.querySelectorAll(".house-bid form")) checkTerms(form);
    return true;
  }

  async function handleReport(event) {
    const button = event.target.closest("#notice-stack [data-notice], #panel .event[data-notice]");
    if (!button) return;
    const dismissOnly = event.type === "contextmenu";
    if (dismissOnly && !stack.contains(button)) return;
    event.preventDefault();
    event.stopPropagation();
    if (clearing.has(button.dataset.notice)) return;
    tip.hidden = true;
    try {
      if (dismissOnly) {
        await readReport(button);
        if ($("#panel").dataset.name==="events") await refresh();
        return;
      }
      pause();
      const reply = await fetch("/api/notifications/open", {method:"POST", headers,
        body:new URLSearchParams({notice:button.dataset.notice})});
      if (!reply.ok) throw Error("Unable to open report.");
      const target = await reply.json();
      if (target.house_tab) {
        await openHouseTab(target.province,target.house_tab);
        return;
      }
      if (target.offer && button.dataset.partnerTown) {
        if (!await openHouseTab(button.dataset.partnerTown,"Economy")) return;
        const bid = [...document.querySelectorAll("#house-profile [data-bid]")].find(el=>el.dataset.bid===String(target.offer));
        if (!bid) return announce("That offer has expired.");
        bid.open = true;
        bid.scrollIntoView({block:"start"});
        return;
      }
      if (target.offer) {
        const content = await fetchDialogs("trade",target.province || "");
        if (content) openNegotiation(String(target.offer),content);
        return;
      }
      await openPanel(target.panel,target.province || "",undefined,undefined,target.tab,target.army);
    } catch {
      announce(dismissOnly ? "Unable to dismiss this report." : "Unable to open this report.");
    }
  }
  // Hold the rail steady across a weekly redraw until the click has fired.
  // A mouse click also works without a preceding pointer event in the WebView.
  let pressedReport = null;
  let deferredNotices = false;
  stack.addEventListener("pointerdown", event => {
    if (event.button === 0 && event.target.closest("[data-notice]")) {
      pressedReport = event.pointerId;
    }
  });
  function releaseReport(event) {
    if (pressedReport === null || (event.pointerId != null && event.pointerId !== pressedReport)) return;
    pressedReport = null;
    if (deferredNotices) setTimeout(syncNotices,0);
  }
  window.addEventListener("pointerup",releaseReport,true);
  window.addEventListener("pointercancel",releaseReport,true);
  window.addEventListener("blur",releaseReport);
  document.addEventListener("click", handleReport, true);
  document.addEventListener("contextmenu", handleReport, true);
  function syncNotices() {
    deferredNotices = pressedReport !== null;
    if (deferredNotices) return;
    tip.hidden = true;
    const position = stack.scrollTop;
    const notices = $("#notice-template").content.cloneNode(true);
    // An older realm response may still include a report just dismissed.
    const incoming = new Set();
    for (const button of [...notices.children]) {
      incoming.add(button.dataset.notice);
      if (clearing.has(button.dataset.notice)) button.remove();
    }
    for (const key of clearing) if (!incoming.has(key)) clearing.delete(key);
    stack.replaceChildren(notices);
    updateUnread();
    stack.scrollTop = position;
    const hovered = stack.querySelector("button:hover");
    if (hovered) previewNotice({target:hovered});
  }
  function sync(panelOnly=false) {
    syncForces();
    if (!panelOnly) syncNotices();
    window.showDecree(JSON.parse($("#panel").dataset.decree));
    exportPreview();
    const panel = $("#panel").dataset;
    const dock = $("#war-dock");
    dock.querySelector("b").textContent = panel.wars;
    dock.classList.toggle("at-war", Number(panel.wars)>0);
    dock.classList.toggle("negotiating", Number(panel.peace)>0);
    dock.title = Number(panel.peace) ? panel.peace+" peace offers waiting" : "Wars and peace negotiations";
    dock.setAttribute("aria-pressed",String(!wars.hidden));
    for (const button of document.querySelectorAll("#rail button[data-panel]")) {
      const name = button.dataset.panel;
      const active = panel.name === "army" ? "military" : 
        ["family", "succession"].includes(panel.name) ? "dynasty" : panel.name;
      button.setAttribute("aria-pressed", String(name === active));
      const n = Number(name === "orders" ? panel.queued : name === "events" ? panel.unread : name === "trade" ? panel.offers : name === "intrigue" ? panel.plots : 0);
      button.querySelector("b").hidden = !n;
      button.querySelector("b").textContent = n;
    }
    const selected = $("#choose")?.value || panel.pid;
    document.dispatchEvent(new CustomEvent("low:realm", {detail:{
      selected, provinces: panelOnly ? null : JSON.parse($("#chart-data").textContent)
    }}));
  }

  function panelQuery(current, panel, province, court, army, inline) {
    const params = new URLSearchParams({panel:panel || current.name, province:province ?? current.pid});
    if (inline || (current.inlineTown!==undefined && (!panel || panel===current.name))) params.set("inline","1");
    if (params.get("panel") === "army") params.set("army", army || current.army);
    if (court || (!panel && current.court)) params.set("court", court || current.court);
    return params.toString();
  }

  // Warm just the destination under a resting pointer. The server rejects
  // stale revisions, so a hover never requests a full map or a week preview.
  let warming, warmTimer;
  document.addEventListener("pointerover", event => {
    if (event.pointerType !== "mouse") return;
    const button = event.target.closest("button[data-panel]");
    if (!button || button.contains(event.relatedTarget)) return;
    clearTimeout(warmTimer);
    const {panel, province, court, tab} = button.dataset;
    if (panel === "army" || tab === "Wars" || button.hasAttribute("data-inline-town")) return;
    warmTimer = setTimeout(() => {
      if (!button.matches(":hover") || loading || warming || navigating || edited || held || pendingOrders.size) return;
      const revision = live.dataset.revision;
      const key = panelQuery($("#panel").dataset, panel, province, court);
      if (!revision || panels.has(key)) return;
      const id = requestId;
      const job = fetch("/api/realm?" + key, {
        headers:{...panelHeaders(), "X-Panel-Prefetch":"1"}, priority:"low"
      }).then(async response => {
        if (!response.ok || response.headers.get("X-Realm-Revision") !== revision ||
            response.headers.has("X-Week-Preview")) return null;
        const html = await response.text();
        if (id === requestId && revision === live.dataset.revision && !pendingOrders.size) {
          const template = document.createElement("template");
          template.innerHTML = html;
          const next = template.content.querySelector("#panel");
          if (next) rememberPanel(key, next);
        }
        return {response, html};
      }).catch(() => null).finally(() => { warming = null; });
      warming = {key, revision, job};
    }, 65);
  });

  async function refresh(panel, province, court, army, inline) {
    const current = $("#panel").dataset;
    const partner = !panel && $("#export-route")?.elements.trade_to_id.value;
    const key = panelQuery(current, panel, province, court, army, inline);
    const id = ++requestId;

    const page = Number($("#panel [data-page]")?.dataset.page || 1);

    const fragment = document.createElement("template");
    const cached = panel && !pendingOrders.size && panels.get(key);
    let panelOnly = !!cached;
    if (cached) {
      fragment.content.append(cached.cloneNode(true));
      void validatePanel(key, id);
    } else {
      // Allow one expensive render at a time. Only the newest destination
      // still waiting when it completes gets to start another render.
      if (loading) {
        // Discard superseded destinations as soon as the active render finishes.
        await loading.catch(() => {});
      }
      if (id !== requestId) return false;
      const revision = live.dataset.revision;
      const loadPanel = () => fetch("/api/realm?" + key, {
        headers:panel ? panelHeaders() : {...headers, "X-Panel-Lazy":"1"}
      }).then(async response => ({response, html:await response.text()}));
      const job = panel && !pendingOrders.size && warming?.key === key && warming.revision === revision
        ? warming.job.then(result => result || loadPanel()) : loadPanel();
      loading = job;
      let result;
      try { result = await job; }
      finally { if (loading === job) loading = null; }
      if (id !== requestId || (panel && edited)) return false;
      if (!panel && held) { postponed = true; return false; }
      const {response,html} = result;
      if (!response.ok) throw Error("Cannot update the map. Reopen your campaign.");
      const version = response.headers.get("X-Realm-Revision");
      panelOnly = !!panel && !!version && version === revision;
      fragment.innerHTML = html;
      const next = fragment.content.querySelector("#panel");
      if (!next) throw Error("Reopen the campaign to refresh the map.");
      if (version !== revision || !panel) panels.clear();
      live.dataset.revision = version || "";
      if (panel && version && !response.headers.has("X-Week-Preview")) rememberPanel(key, next);
    }
    const draftMarch = !panel && $("#map-march")?.elements.to_province_id.value;
    const tactic = draftMarch && $("#map-march").elements.tactic.value;
    const focusedRow = !panel && document.activeElement.matches(resourceRow)
      ? document.activeElement.getAttribute("aria-describedby") : null;
    const focused = !panel && (edited ||
      ($("#panel").contains(document.activeElement) && document.activeElement.matches("input,select,textarea")));
    const openRoutes = new Set([...document.querySelectorAll("#panel [data-route-pair][open]")]
      .map(item => item.dataset.routePair));
    const expanded = [...document.querySelectorAll("#panel details")].map(item => item.open);
    const listScroll = [...document.querySelectorAll(".build-list")].map(el=>el.scrollTop);
    const recruitScroll = [...document.querySelectorAll("#panel [data-catalog],#panel .training-list")].map(el=>el.scrollTop);
    const liveScroll=$(".panel-body").scrollTop;
    const provinceBody = $("#panel > .panel-body");
    const provinceScroll = provinceBody?.scrollTop;
    const accounts = [...document.querySelectorAll("#panel [data-account][open]")].map(d=>d.dataset.account);
    const houseScroll = !panel && lastTip?.querySelector(".house-flow-list")?.scrollTop;
    const tipId = lastTip?.id;
    if(focused){
      // Keep the actual input and its focus while refreshing the map and totals.
      for(const child of [...fragment.content.children]){
        if(child.id==="panel"){
          for(const key of ["decree","wars","peace","offers","plots","unread","queued"])
            $("#panel").dataset[key]=child.dataset[key];
        }else if(child.id)live.querySelector("#"+child.id)?.replaceWith(child);
      }
    }else{
      if (panelOnly) {
        $("#panel").replaceWith(fragment.content.querySelector("#panel"));
        const home = $("#panel").dataset.home;
        if (home) {
          for (const button of live.querySelectorAll('#stocks [data-panel="province"]')) button.dataset.province = home;
        }
      } else live.replaceChildren(fragment.content);
      setupPanel(!panel || panel === current.name ? current.current : null, panel ? 1 : page);
      const sameWindow = current.inlineTown !== undefined && current.pid === $("#panel").dataset.pid &&
        (panel === "province" || $("#panel").hasAttribute("data-inline-town"));
      collapse($("#panel").dataset.name === "map" || ((!panel || sameWindow) && atlas.classList.contains("closed")));
      if (current.facility && $("#panel").dataset.name === "military") selectFacility(current.facility);
      if(selectedVessel)markVessel(selectedVessel);
    }
    if (!panel) {
      document.querySelectorAll("#panel details").forEach((item,i) => {
        if (item.dataset.routePair) {
          item.open = openRoutes.has(item.dataset.routePair);
          return;
        }
        item.open = !!expanded[i];
      });
      $(".panel-body").scrollTop = liveScroll;
      document.querySelectorAll("#panel [data-catalog],#panel .training-list").forEach((el,i)=>el.scrollTop=recruitScroll[i] || 0);
      document.querySelectorAll(".build-list").forEach((el,i)=>el.scrollTop=listScroll[i] || 0);
    }
    if (current.pid === $("#panel").dataset.pid && provinceBody && $("#panel > .panel-body")) {
      for (const row of document.querySelectorAll("#panel [data-account]")) row.open = accounts.includes(row.dataset.account);
      $("#panel > .panel-body").scrollTop = provinceScroll;
    }
    const destinations = $("#export-route")?.elements.trade_to_id;
    if (partner && destinations && tradeTown(partner)) {
      destinations.value = partner;
      if (!focused) selectPairRoute();
    }
    if (focusedRow) document.querySelector('[aria-describedby="' + focusedRow + '"]')?.focus({preventScroll:true});
    sync(panelOnly);
    if (draftMarch && $("#map-march") && current.army === $("#panel").dataset.army) {
      $("#map-march").elements.tactic.value = tactic;
      document.dispatchEvent(new CustomEvent("low:destination",{detail:draftMarch}));
    }
    requestAnimationFrame(() => {
      syncFlow();
      if (houseScroll && lastTip?.id === tipId) lastTip.querySelector(".house-flow-list").scrollTop = houseScroll;
    });
  }
  window.refreshRealm = async () => {
    refreshWars();
    if(held || navigating || pendingOrders.size){postponed=true;return;}
    postponed=false;
    await refresh();
  };

  async function openPanel(panel, province, resource, court, tab, army, inline) {
    if(panel==="military" && tab==="Allied supply"){
      armyTab="aid";
      tab="Organize";
    }else if(panel==="military" && ["Armies","Supply"].includes(tab)){
      if(!wars.hidden)toggleWars();
      popupRequest++;
      popups.replaceChildren();
      armyTab="forces";
      tab="Organize";
      inline=true;
    }else if(panel==="military" && (tab==="Organize" || $("#panel").dataset.name!=="military")){
      armyTab="towns";
    }
    if(panel==="diplomacy" && tab==="Wars"){if(wars.hidden)toggleWars();return true;}
    toggleMenu(false);
    if (panel === "trade" || panel === "diplomacy") pause();
    resetEditing();
    navigating++;
    const previous = $("#panel");
    const destination = [...previous.querySelectorAll("[data-panel]")]
      .find(b => b.dataset.panel === panel && (!province || b.dataset.province === province));
    previous.setAttribute("aria-busy","true");
    destination?.classList.add("panel-opening");
    try {
      if(await refresh(panel, province, court, army, inline)===false)return false;
      if (tab) selectSection(tab);
      else if (panel === "diplomacy") selectSection("Houses");
      if (resource) {
        const account = [...document.querySelectorAll("[data-account]")].find(row => row.dataset.account === resource);
        if (account) {
          account.open = true;
          revealResourceOrders(account);
        }
      }
      return true;
    } catch (error) { announce(error.message); }
    finally {
      destination?.classList.remove("panel-opening");
      if (!--navigating) {
        previous.removeAttribute("aria-busy");
        $("#panel").removeAttribute("aria-busy");
        if (postponed && !pendingOrders.size && !held) window.refreshRealm();
      }
    }
  }
  function markVessel(id){
    selectedVessel=id;
    for(const row of document.querySelectorAll(".sail"))
      row.classList.toggle("selected-vessel",row.dataset.vessel===id);
  }
  document.addEventListener("low:vessel",async e=>{
    const b=e.detail;
    if (!b.own || !await openPanel("military",b.home,null,null,"Port")) return;
    const form=[...document.querySelectorAll(".sail")].find(f=>f.dataset.vessel===b.id);
    markVessel(b.id);
    if(form && b.assign)form.elements.destination.value=b.assign;
    form?.scrollIntoView({block:"center"});
    form?.querySelector("select").focus({preventScroll:true});
  });
  document.addEventListener("low:specialize", e => openPanel("economy", e.detail,null,null,null,null,true));
  document.addEventListener("low:destination", e => {
    const panel = $("#panel");
    if (panel.inert || panel.dataset.name !== "army" || !panel.dataset.army) return;
    const form = $("#map-march");
    if (!form) {
      announce("Select a stationary army you control with no pending orders.", "military");
      return;
    }
    const plan = JSON.parse($("#march-options").textContent)[e.detail];
    const preview = $("#march-preview");
    const confirm = preview.querySelector('[type="submit"]');
    const show = detail => document.dispatchEvent(new CustomEvent("low:march-preview",{detail}));
    function clear() {
      form.elements.to_province_id.value = "";
      confirm.disabled = true;
      preview.hidden = true;
      show(null);
    }
    if (!plan) {
      clear();
      announce("Choose a reachable town. Sea travel needs a port, free ships and provisions.", "military");
      return;
    }
    const towns = new Map(JSON.parse($("#chart-data").textContent).map(p=>[p.id,p.name]));
    form.elements.to_province_id.value = e.detail;
    form.elements.by_sea.value = plan.sea ? "1" : "0";
    $("#march-target").textContent = towns.get(e.detail);
    $("#march-time").textContent = plan.weeks + (plan.weeks===1 ? " week" : " weeks");
    $("#march-stops").textContent = plan.path.map(id=>towns.get(id)).join(" → ");
    $("#march-arrival").textContent = plan.sea ?
      `${plan.ships} ships · ${plan.size} slots · Load ${plan.load} / sail ${plan.sail} / unload ${plan.unload} weeks` :
      "Depart next week · Arrive in " + (plan.weeks+1) + " weeks";
    $("#clear-march").onclick = clear;
    confirm.disabled = false;
    preview.hidden = false;
    preview.scrollIntoView({block:"nearest"});
    show(plan);
  });
  document.addEventListener("low:province", e => {
    const panel = $("#panel");
    const trade = $("#export-route");
    if (!panel.inert && panel.dataset.current === "Trade" && trade) {

      const select = trade.elements.trade_to_id;
      const hint = $("#trade-hint");
      const valid = tradeTown(e.detail);
      if (!valid) {
        hint.hidden = false;
        hint.textContent = e.detail === $("#choose").value
          ? "Choose a different town from the sending town."
          : "No trade route to this destination. Choose another town.";
        hint.classList.add("loss");
        return;
      }
      select.value = e.detail;
      select.dispatchEvent(new Event("input", {bubbles:true}));
      $(".panel-body").scrollTop = 0;
      return;
    }
    // Use the settlement picker’s navigation, including the current subtab and resource.
    const picker = panel.querySelector("#choose");
    if (!panel.inert && picker && [...picker.options].some(o => o.value === e.detail && o.hasAttribute("data-owned"))) {
      switchSettlement(e.detail);
      return;
    }
    openPanel("province", e.detail);
  });
  document.addEventListener("input", e => { if (e.target.closest("#panel form") && e.target.name !== "trade_to_id") edited = true; });
  document.addEventListener("input", e => {
    if (!e.target.matches(".tax-slider, [name=tax_rate]")) return;
    const rate = e.target.form.elements.tax_rate;
    const slider = e.target.form.querySelector(".tax-slider");
    if (slider && e.target === slider) rate.value = slider.value;
    else if (slider && rate.validity.valid) slider.value = rate.value;
    const estimate = $("[data-tax-base]");
    if (estimate) estimate.textContent = e.target.validity.valid
      ? Math.floor(Math.round(Number(estimate.dataset.taxBase) * e.target.valueAsNumber / 100) / Number(estimate.dataset.divisor) + Number(estimate.dataset.carry) + 1e-10).toLocaleString("en-US")
      : "—";
  });
  function switchSettlement(pid) {
    const open = [...document.querySelectorAll("[data-account][open]")];
    const active = open.find(row => row.getBoundingClientRect().bottom > $(".panel-body").getBoundingClientRect().top);
    openPanel($("#panel").dataset.name, pid, (active || open[0])?.dataset.account);
  }
  document.addEventListener("change", e => {
    const peace = e.target.closest("form.peace-terms");
    if (peace && ["impose","policy","against","good"].includes(e.target.name)) {
      const {impose,policy,against,good} = peace.elements;
      const summary = peace.querySelector("[data-restriction-summary]");
      const actor = "House " + summary.dataset.opponent;
      against.disabled = !impose.checked;
      peace.querySelector("[data-restriction-target]").hidden = !impose.checked;
      policy.required = impose.checked;
      if (!impose.checked) {
        summary.textContent = policy.value
          ? actor + " must lift this restriction against House " + summary.dataset.player + "."
          : "Leave unchecked to have " + actor + " lift the selected restriction against House " + summary.dataset.player + ".";
      } else if (!policy.value) {
        summary.textContent = "Choose the restriction " + actor + " must impose as a condition of peace.";
      } else {
        const target = against.value ? "House " + against.value : "the selected house";
        const terms = {
          embargo: "stop all trade with " + target,
          transit: "block shipments from " + target + " through its lands",
          imports: "stop importing " + good.value + " from " + target,
          exports: "stop exporting " + good.value + " to " + target
        };
        summary.textContent = "For peace, " + actor + " must " + terms[policy.value] + ".";
      }
    }
    if (e.target.id === "court-select") openPanel($("#panel").dataset.name, undefined, undefined, e.target.value);
    if (e.target.id === "choose") switchSettlement(e.target.value);
  });
  document.addEventListener("click", e => {
    if (!e.target.closest("#game-menu,#menu")) toggleMenu(false);
    const button = e.target.closest("button");
    if (!button) return;
    if(button.matches(".stock.military")){
      openPanel("military",undefined,null,null,"Armies");
      return;
    }
    if(button.dataset.armyTab || button.dataset.force){
      armyTab=button.dataset.armyTab || "forces";
      if(button.dataset.force)chosenForce=chosenForce===button.dataset.force ? "" : button.dataset.force;
      syncForces();
      if(button.dataset.armyTab)$("#army-overview").closest(".panel-body").scrollTop=0;
      if(button.dataset.force)$("#army-overview [data-stores]:not([hidden])")?.scrollIntoView({block:"nearest"});
      return;
    }
    if(button.dataset.warNav){
      const front=button.closest("[data-front-id]");
      const prisoners=button.dataset.warNav==="prisoners";
      front.dataset.warTab=prisoners?"overview":button.dataset.warNav;
      (prisoners ? front.querySelector("[data-prisoners]") : front.querySelector("summary"))?.scrollIntoView({block:"nearest"});
      return;
    }
    if(button.dataset.locate){
      if(!wars.hidden)toggleWars();
      if($("#town-window"))openPanel("province",$("#panel").dataset.pid);
      document.dispatchEvent(new CustomEvent("low:locate",{detail:button.dataset.locate}));
      return;
    }
    if(button.closest("#war-window") && button.dataset.panel && !wars.hidden) toggleWars();
    if(button.id==="war-dock" || button.hasAttribute("data-close-wars")){toggleWars();return;}
    if (button.hasAttribute("data-open-house")) {
      openHouseTab($("#panel").dataset.pid, "Economy", drafts);
      return;
    }
    const profile = button.closest("#house-profile");
    if (profile?.hasAttribute("aria-busy")) { e.preventDefault(); return; }
    if (profile && !button.hasAttribute("data-remove-payment")) {
      if (button.closest("form")) return;
      const tab = button.dataset.profileTab;
      if (tab) {
        for (const item of profile.querySelectorAll("[data-profile-tab]"))
          item.setAttribute("aria-pressed",String(item===button));
        for (const page of profile.querySelectorAll(".house-pages > section"))
          page.hidden = page.id !== "profile-"+tab;
        profile.querySelector(".house-pages").scrollTop = 0;
        profile.querySelector("[data-profile-result]").textContent = "";
        return;
      }
      const house = profile.dataset.profileId;
      const to = button.dataset.profileGo;
      profile.close();
      if (button.dataset.profileTown) openPanel("province",button.dataset.profileTown);
      else if (to==="dynasty") openPanel("dynasty","",null,house);
      else if (button.dataset.panel) openPanel(button.dataset.panel,button.dataset.province);
      return;
    }
    if (button.hasAttribute("data-remove-payment")) {
      const form = button.form;
      const row = button.closest(".payment-line");
      const select = form.querySelector("[data-add-payment]");
      const good = row.querySelector("[name=payment]").value;
      [...select.options].find(o => o.value === good).disabled = false;
      row.remove();
      select.focus();
      checkTerms(form,true);
      return;
    }
    if (button.dataset.offer) {
      openNegotiation(button.dataset.offer);
      return;
    }
    if (button.hasAttribute("data-muster")) {
      pause();
      const dialog = drafts.getElementById(button.dataset.muster || "roster-dialog").cloneNode(true);
      const form = dialog.querySelector("form");
      form.reset();
      form.querySelector("[role=alert]").textContent = "";
      if(button.dataset.musterPool){
        const available=JSON.parse(button.dataset.musterPool);
        form.action=button.dataset.musterUrl;
        form.querySelector("[data-town-name]").textContent=button.dataset.townName;
        form.elements.army_name.value=(button.dataset.townName+" Guard").slice(0,40);
        for(const row of form.querySelectorAll("[data-uid]"))row.dataset.free=available[row.dataset.uid] || 0;
      }
      updateRoster(form,true);
      showPopup(dialog);
    } else if (button.hasAttribute("data-dismiss")) {
      button.closest("dialog").close();
    } else if (button.hasAttribute("data-all") && button.closest("[data-roster]")) {
      const field=button.closest("[data-uid]").querySelector("input[type=number]");
      field.value=field.max;
      field.dispatchEvent(new Event("input",{bubbles:true}));
    } else if (button.dataset.step) {
      const field = button.parentElement.querySelector("input");
      if (Number(button.dataset.step)>0) field.stepUp(); else field.stepDown();
      field.dispatchEvent(new Event("input",{bubbles:true}));
    } else if (button.dataset.pairFrom) {
      openPair(button.dataset.pairFrom,button.dataset.pairTo).then(form=>{
        if(form && button.hasAttribute("data-schedule"))selectPairRoute("sea");
      });
    } else if (button.dataset.houseTown) {
      openHouseTab(button.dataset.houseTown,button.dataset.houseTab || "Politics").then(opened=>{
        if (!opened) return;
        if (button.hasAttribute("data-declare")) {
          const declaration = $("#house-profile .declaration");
          if (declaration) declaration.open = true;
        }
      });
    } else if (button.dataset.modeRoute) {
      if (button.getAttribute("aria-pressed")!=="true") selectPairRoute(button.dataset.modeRoute);
    } else if (button.id === "swap-towns") {
      swapTowns();
    } else if (button.id === "max-load") {
      const amount = $("#export-route").elements.amount;
      amount.value = button.dataset.limit;
      amount.dispatchEvent(new Event("input", {bubbles:true}));
    } else if (button.dataset.editRoute) {
      const amount = button.closest(".route-quick")?.elements.amount;
      editRoute(amount?.validity.valid ? {...button.dataset, amount:amount.value} : button.dataset);
    } else if (button.id === "cancel-edit") {
      resetEditing();
      chooseShipment(null);
    } else if (button.matches("button.transfer-grid")) {
      const fields = $("#export-route").elements;
      const options = pairRoutes().filter(r=>r.id && r.mode===fields.transport.value && r.good===button.dataset.resource);
      const route = options.find(r=>r.source===$("#choose").value) || options[0];
      chooseShipment(route,button.dataset.resource);
      fields.amount.select();
    } else if (button.dataset.army) {
      pause();
      openPanel("army", "", null, null, null, button.dataset.army).then(ok=>{
        if(!ok || !button.dataset.inspect)return;
        const target=$(button.dataset.inspect==="raid" ? "#panel [name=raid_target]" : "#panel .supply-card");
        target?.scrollIntoView({block:"nearest"});
        target?.focus({preventScroll:true});
      });
    } else if (button.dataset.cycle) {
      const picker = $("#choose");
      const next = (picker.selectedIndex + Number(button.dataset.cycle) + picker.length) % picker.length;
      switchSettlement(picker.options[next].value);
    } else if (button.dataset.facility) {
      selectFacility(button.dataset.facility);
    } else if (button.closest(".build-categories")) {
      selectSection(button.dataset.show);
    } else if (button.dataset.show) {
      if (edited) {
        document.querySelectorAll("#panel form").forEach(form => form.reset());
        if ($("#export-route")) {
          $("#export-route").elements.route_id.value = "";
          exportPreview();
        }
        resetEditing();
      }
      selectSection(button.dataset.show);
    } else if (button.dataset.step) {
      const list = button.closest(".pager").nextElementSibling;
      paginate(list, Number(list.dataset.page) + Number(button.dataset.step));
      button.closest(".pager").scrollIntoView({block:"nearest"});
    } else if (button === gameMenu) toggleMenu(menu.hidden);
    else if (button.id === "panel-toggle") {
      const pane = $("#panel");
      if (pane.dataset.name === "map") openPanel("province",pane.dataset.home);
      else collapse(!atlas.classList.contains("closed"));
    }
    else if (button.hasAttribute("data-inline-town")) {
      const active = button.getAttribute("aria-pressed")==="true";
      openPanel(active ? "province" : button.dataset.panel, button.dataset.province,null,null,null,null,!active);
    }
    else if (button.dataset.panel) openPanel(button.dataset.panel, button.dataset.province, button.dataset.resource, button.dataset.court, button.dataset.tab);
    else if (button.dataset.mode) {
      document.querySelectorAll("#modes [data-mode]").forEach(b => b.setAttribute("aria-pressed",String(b===button)));
      document.dispatchEvent(new CustomEvent("low:mode",{detail:button.dataset.mode}));
    }
    else if (button.id === "quick") toggleMenu(false);
  });
  document.addEventListener("keydown", e => {
    if (decree.open || e.key !== "Escape") return;
    if (popups.firstElementChild) { e.preventDefault(); popups.firstElementChild.close(); return; }
    if (!wars.hidden) { toggleWars(); return; }
    if (lastTip) { showFlow(null); return; }
    if (!menu.hidden) toggleMenu(false);
    else if ($("#town-window")) openPanel("province",$("#panel").dataset.pid);
    else if (!atlas.classList.contains("closed")) collapse(true);
    else location.assign("/");
  });

  document.addEventListener("submit", async e => {
    const form = e.target;
    if (!form.closest("#panel,#war-window,#popups")) return;
    const popup = form.closest("#popups dialog");
    e.preventDefault();
    if(e.submitter?.value==="remove_goods" && !window.confirm("Remove "+form.elements.resource.value+" in this direction?"))return;
    if (form.dataset.demolish && !window.confirm(form.dataset.demolish)) return;
    const inWar=wars.contains(form);
    if(form.dataset.vessel)markVessel(form.dataset.vessel);
    const payload = new FormData(form, e.submitter);
    const orderKey=form.getAttribute("action")+"?"+new URLSearchParams(payload);
    if(pendingOrders.has(orderKey)){announce("Order already queued.");return;}
    // Invalidate an earlier automatic refresh while this order is being validated.
    if(!inWar && !navigating)requestId++;
    pendingOrders.add(orderKey);
    announce("Order received · Awaiting confirmation");
    const previous=orderTail;
    let done;
    orderTail=new Promise(resolve=>done=resolve);
    const submittingPanel=$("#panel");
    if(!inWar)pause();
    const profile = form.closest("#house-profile");
    if (profile) {
      profile.querySelector("[data-profile-result]").textContent = "";
      profile.setAttribute("aria-busy","true");
    }
    const activeTab = profile?.querySelector("[data-profile-tab][aria-pressed=true]").dataset.profileTab;
    const panelName = $("#panel").dataset.name;
    const endpoint = form.getAttribute("action");
    const topic = endpoint.includes("/api/fortress/") ? "military" :
      endpoint.includes("/api/crown/") ? "crown" :
      ({army:"military", build:"construction", events:"realm",
        family:"dynasty", succession:"dynasty"})[panelName] || panelName;
    form.inert = true;
    try {
      await previous;
      const response = await fetch(endpoint, {method:"POST", headers, body:payload});
      if (!response.ok) throw Error("Action unavailable. Check the province owner and reload the map.");
      const result = await response.json();
      if(inWar){
        announce(result.messages?.join(" ")||"War order processed.");
        if(!result.retry){const front=form.closest("[data-front-id]");if(front)delete front.dataset.dirty;await refreshWars(true);postponed=true;}
        return;
      }
      if(popup ? !popup.isConnected : submittingPanel!==$("#panel") || navigating){
        announce(result.messages?.join(" ")||"Order processed.");
        postponed=true;
        return;
      }
      if (profile && result.retry) {
        profile.querySelector("[data-profile-result]").textContent = result.messages.join(" ");
        return;
      }
      if (result.retry) {
        if (form.hasAttribute("data-counter")) {
          const verdict = form.querySelector("[data-verdict]");
          verdict.className = "loss";
          verdict.textContent = result.messages.join(" ");
        } else if (form.hasAttribute("data-roster")) form.querySelector("[role=alert]").textContent = result.messages.join(" ");
        else announce(result.messages.join(" "), topic);
        if (payload.get("command_type")==="change_queue") await refresh();
        return;
      }
      if (profile) {
        const content = await fetchDialogs("province",profile.dataset.town);
        if (profile.isConnected && content) {
          if (await openHouseTab(profile.dataset.town,activeTab,content))
            popups.querySelector("[data-profile-result]").textContent = result.messages.join(" ");
          else profile.close();
        }
        postponed = true;
        return;
      }
      if (popup) {
        popup.close();
        postponed = true;
        if (result.counter) {
          const content = await fetchDialogs("trade",payload.get("town") || "");
          if (content) openNegotiation(result.counter,content);
        }
        announce(result.messages.join(" "),topic,result.notice_ids);
        return;
      }
      // Saving one direction must keep pending edits to the other shipments.
      const drafts = new Map();
      if (form.matches(".route-quick")) {
        for (const row of document.querySelectorAll("#panel .route-quick")) {
          const amount = row.elements.amount;
          if (row !== form && amount.value !== amount.defaultValue)
            drafts.set(row.elements.route_id.value, amount.value);
        }
      }
      resetEditing();
      if (payload.get("release") && panelName==="army") {
        await refresh("military",$("#panel").dataset.pid);
        selectSection("Organize");
      } else await refresh();
      if (drafts.size) {
        for (const row of document.querySelectorAll("#panel .route-quick")) {
          const id = row.elements.route_id.value;
          if (!drafts.has(id)) continue;
          row.elements.amount.value = drafts.get(id);
          syncRoute(row);
          edited = true;
        }
      }
      if (result.counter) openNegotiation(result.counter);
      if (form.id === "export-route") {
        const fields = $("#export-route")?.elements;
        if (fields) {
          fields.trade_to_id.value = payload.get("trade_to_id");
          fields.transport.value = payload.get("transport") || "land";
          fields.resource.value = payload.get("resource");
          const saved = pairRoutes().find(r=>r.id && !r.fleet && r.source===$("#choose").value &&
            (payload.get("route_id") ? r.id===payload.get("route_id") : r.mode===fields.transport.value && r.good===fields.resource.value));
          if (saved && payload.get("command_type")==="trade_save") chooseShipment(saved);
          else if(payload.get("operation")==="remove_goods")selectPairRoute("sea");
          else chooseShipment(null, payload.get("resource"));
        }
        selectSection("Trade");
      }
      announce(result.messages?.join(" ") || "Notifications marked as read.", topic, result.notice_ids);
    } catch (error) {
      if (profile?.open) {
        profile.querySelector("[data-profile-result]").textContent = error.message;
      } else announce(error.message);
    } finally {
      profile?.removeAttribute("aria-busy");
      form.inert = false;
      pendingOrders.delete(orderKey);
      done();
      if(postponed && !held && !navigating && !pendingOrders.size)window.refreshRealm();
    }
  });
  setupPanel();
  collapse(atlas.classList.contains("closed"));
  sync();
  if ($("#flashed")) announce($("#flashed").textContent);
});



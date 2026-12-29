// Test13 only. Log interface identifiers, never text fields or form values.
document.addEventListener("DOMContentLoaded", () => {
  const pending = [];
  let timer;
  function flush() {
    clearTimeout(timer);
    if (!pending.length) return;
    fetch("/api/activity", {method:"POST",keepalive:true,
      headers:{"Content-Type":"application/json","X-Campaign":document.body.dataset.world},
      body:JSON.stringify(pending.splice(0))}).catch(() => console.warn("Activity log unavailable"));
  }
  function record(action, el, target) {
    const panel=document.querySelector("#panel");
    const area=el.closest("dialog,#town-window,#war-window,#notice-stack,#panel,#rail,#stocks,#modes,#clock,#menu,#gamebar");
    const screen=area?.id==="panel" && panel.hasAttribute("data-inline-town") ? "province" :
      area?.matches("#panel,#town-window") ? panel.dataset.name :
      area?.id || (area?.dataset.negotiation ? "negotiation" : "map");
    const section=el.closest("[data-section]")?.dataset.section ||
      area?.querySelector("[data-profile-tab][aria-pressed=true]")?.dataset.profileTab ||
      (area?.id==="town-window" ? panel.dataset.current : "");
    const date=document.querySelector("#clock time").textContent.trim()+" "+document.querySelector("#year-week").textContent.trim();
    pending.push({date,action,screen,section,target,province:area?.dataset.town || panel.dataset.pid,
      notice:el.closest("[data-notice]")?.dataset.notice});
    if(pending.length>=12) flush();
    else if(pending.length===1) timer=setTimeout(flush,350);
  }
  for(const type of ["click","contextmenu","change","submit"]) {
    document.addEventListener(type,e=>{
      const el=e.target.closest("button,summary,select,input,form,a,[data-notice],[data-resource]");
      if(!el || !e.isTrusted && type==="click") return;
      const d=el.dataset;
      const target=d.panel || d.show || d.profileTab || d.mode || d.topic || d.resource ||
        d.muster || el.id || el.name || el.form?.getAttribute("action") || el.getAttribute("action") ||
        el.closest("details")?.className || el.tagName;
      record(type,el,String(target).slice(0,80));
    },true);
  }
  document.addEventListener("low:province",e=>record("select",document.body,String(e.detail)));
  document.addEventListener("keydown",e=>{if(e.key==="Escape") record("close",e.target,"Escape");},true);
  let lastPanel = "";
  new MutationObserver(changes=>{
    for(const change of changes) {
      const el=change.target;
      if(el.matches("dialog,#war-window")) record(el.open || el.id==="war-window" && !el.hidden ? "open":"close",el,el.id || "trade");
      for(const node of change.addedNodes)
        if(node.id==="panel" && lastPanel!==node.dataset.name+":"+node.dataset.pid) {
          lastPanel=node.dataset.name+":"+node.dataset.pid;
          record("open",node,node.dataset.name);
        }
    }
  }).observe(document.querySelector("#atlas"),{subtree:true,childList:true,attributes:true,attributeFilter:["open","hidden"]});
  window.addEventListener("pagehide",flush);
  document.addEventListener("visibilitychange",()=>{if(document.hidden) flush();});
  const status=document.querySelector("#gamebar output");
  new MutationObserver(()=>{
    if(status.textContent) record("status",status,status.textContent);
  }).observe(status,{childList:true});
  record("open",document.body,"map");
});

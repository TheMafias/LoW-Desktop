(() => {
  const world = document.body.dataset.world;
  const output = document.querySelector('output[role=status]');
  const scenario = document.getElementById('scenario');
  if (scenario) {
    function showScenario() {
      for (const group of document.querySelectorAll('[data-scenario]')) {
        group.disabled = group.hidden = group.dataset.scenario !== scenario.value;
        if (!group.disabled) {
          const region = group.querySelector('[data-region]').value;
          for (const card of group.querySelectorAll('[data-home]')) {
            card.hidden = !!region && card.dataset.home !== region;
          }
          if (!group.querySelector('[data-home]:not([hidden]) input:checked')) {
            group.querySelector('[data-home]:not([hidden]) input').checked = true;
          }
        }
      }

    }
    document.querySelectorAll('[data-region]').forEach(el => el.addEventListener('change',showScenario));
    scenario.addEventListener('change', showScenario);
    showScenario();
  }
  document.querySelectorAll('form[data-restore]').forEach(form => {
    form.addEventListener('submit', e => {
      if (!confirm('Restore this save? This replaces the previous undo copy.')) e.preventDefault();
    });
  });
  if (document.getElementById('gamebar')) {
    document.addEventListener('submit', e => {
      if (e.target.method === 'post' && !e.target.elements.namedItem('_campaign')) {
        const field = document.createElement('input');
        Object.assign(field, {name:'_campaign', value:world, type:'hidden'});
        e.target.append(field);
      }
    }, true);
  }
  let timer;
  async function save() {
    if (!world) return;
    clearTimeout(timer);
    output.textContent = 'Saving…';
    try {
      const res = await fetch('/campaign/quick', {method:'POST',
        headers:{'X-Quick-Save':'1'}, body:new URLSearchParams({id:world})});
      if (!res.ok || !(await res.json()).saved) throw Error();
      output.textContent = 'Quick save complete';
      timer = setTimeout(() => output.textContent = '', 3000);
    } catch {
      output.textContent = 'Quick save failed. Check the active campaign and disk space.';
    }
  }
  document.getElementById('quick')?.addEventListener('click',save);
  document.addEventListener('keydown', e => {
    if (e.repeat || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    if (world && ['F5','F9'].includes(e.key)) {
      e.preventDefault();
      if (e.key === 'F5') save();
      else location.assign('/menu/quickload');
    }
    if (e.key === 'Escape' && !document.body.classList.contains('atlas') && !['/map/editor','/'].includes(location.pathname)
        && !document.querySelector('dialog[open]')) location.assign('/');
  });
  addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
})();

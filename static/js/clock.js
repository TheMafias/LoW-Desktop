(() => {
  const clock = document.querySelector('#clock');
  const campaign = document.body.dataset.world;
  const runningKey = 'low.running';
  if (!clock?.dataset.view) {
    sessionStorage.removeItem(runningKey);
    return;
  }

  const intervals = JSON.parse(clock.dataset.intervals);
  const view = clock.dataset.view;
  const play = document.querySelector('#play');
  const step = document.querySelector('#step');
  const rates = clock.querySelectorAll('button[data-speed]');
  const date = clock.querySelector('time');
  const news = document.querySelector('#clock-news');
  let turn = Number(clock.dataset.turn);
  let speed = Number(clock.dataset.speed);
  let running = sessionStorage.getItem(runningKey) === campaign && !document.hidden;
  let timer, nextDue, newsTimer;
  let busy = false;
  // The sidebar and a separate dialog can each contain an unfinished order.
  const drafts = new Map();
  const review = document.querySelector('#review-order');
  function pendingDraft() {
    let current;
    for (const [scope, draft] of drafts) {
      if (!draft.form.isConnected || (scope.matches('dialog') && !scope.open)) {
        drafts.delete(scope);
      } else {
        current = draft;
      }
    }
    if (!current && review) review.hidden = true;
    return current;
  }

  function revealOrder() {
    const draft = pendingDraft();
    if (!draft) return;
    const {form, field} = draft;
    form.dispatchEvent(new CustomEvent('low:reveal-order', {bubbles:true}));
    for (let parent = form; parent; parent = parent.parentElement) {
      if (parent.matches('details')) parent.open = true;
    }
    if (field.isConnected) {
      for (let node = field.parentElement; node && node !== form; node = node.parentElement) {
        if (node.matches('details')) node.open = true;
      }
    }
    const usable = el => el.isConnected && !el.disabled && el.getClientRects().length;
    const controls = [...form.elements].filter(usable);
    const target = (usable(field) && field) || controls.find(el => el.matches(':invalid')) ||
      controls.find(el => el.matches('input,textarea,select')) || controls[0] || form;
    target.scrollIntoView({block:'center',inline:'nearest'});
    target.focus({preventScroll:true});
    target.animate?.([{outline:'3px solid #ffda85'}, {outline:'3px solid transparent'}], 1800);
    if (review) review.hidden = true;
  }
  if (review) review.onclick = revealOrder;
  const popups = document.querySelector('#popups');
  if (popups) new MutationObserver(pendingDraft).observe(popups, {childList:true});
  let leaving = false;

  function notify(message, persistent = false, categories = [], ids = []) {
    if (!news) {
      // The map shows campaign reports in its rail. Keep unsaved errors visible.
      if (!ids.length && !Array.isArray(message)) {
        const status = document.querySelector("#gamebar output");
        clearTimeout(newsTimer);
        status.textContent = message;
        newsTimer = setTimeout(() => status.textContent = "", 5000);
      }
      return;
    }
    clearTimeout(newsTimer);
    const content = news.querySelector('span');
    content.replaceChildren();
    const messages = Array.isArray(message) ? message : [message];
    messages.forEach((text, i) => {
      const item = document.createElement(ids[i] ? 'button' : 'span');
      if (ids[i]) item.dataset.notice = ids[i];
      const topic = categories[i] || 'realm';
      item.dataset.topic = topic;
      const label = document.createElement('strong');
      label.className = 'notice-topic';
      label.textContent = topic;
      const symbol = {construction:'build', crown:'realm'}[topic] || topic;
      if (document.getElementById('i-' + symbol)) {
        const icon = document.createElementNS('http://www.w3.org/2000/svg','svg');
        const use = document.createElementNS(icon.namespaceURI, 'use');
        use.setAttribute('href','#i-' + symbol);
        icon.append(use);
        label.prepend(icon);
      }
      item.append(label, document.createTextNode(text));
      content.append(item);
    });
    news.scrollTop = 0;
    news.hidden = false;
    if (!persistent) newsTimer = setTimeout(() => news.hidden = true, 5000);
  }
  window.showNotices = notify;
  if (news) news.querySelector('button').onclick = () => news.hidden = true;

  async function send(action, fields) {
    const response = await fetch('/api/clock/' + action, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({campaign, view, ...fields})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Clock stopped. Reopen the map.');
    return data;
  }

  function schedule() {
    clearTimeout(timer);
    if (running && !busy && !leaving && !document.hidden) {
      timer = setTimeout(advance, Math.max(0, nextDue - performance.now()));
    }
  }

  function setRunning(value) {
    running = value;
    if (running) sessionStorage.setItem(runningKey, campaign);
    else sessionStorage.removeItem(runningKey);
    play.textContent = running ? 'Ⅱ Running' : '▶ Paused';
    play.setAttribute('aria-pressed', String(running));
    nextDue = performance.now() + intervals[speed - 1];
    schedule();
  }

  async function changeSpeed(value) {
    if (value === speed) return;
    speed = value;
    rates.forEach(b => b.setAttribute('aria-pressed', String(Number(b.dataset.speed) === value)));
    nextDue = performance.now() + intervals[value - 1];
    schedule();
    try {
      await send('speed', {speed:value});
    } catch (error) {
      setRunning(false);
      notify('Speed could not be saved. Reopen the map.', true);
    }
  }

  async function refreshPage() {
    if (location.pathname === '/map') {
      if (window.refreshRealm) await window.refreshRealm();
      return;
    }
    if (!/^\/(province\/|houses\/|commands$|admin\/trade-routes$)/.test(location.pathname)) return;
    const response = await fetch(location.href, {headers:{'X-Clock-View':view}});
    if (!response.ok) throw new Error('Could not refresh this view. Reopen the map.');
    const fresh = new DOMParser().parseFromString(await response.text(), 'text/html');
    if (pendingDraft() || leaving || document.activeElement.closest('main input,main textarea,main select') || fresh.querySelector('#clock')?.dataset.view !== view) return;
    const main = document.querySelector('main');
    const replacement = fresh.querySelector('main');
    const snippet = main.querySelector('canvas');
    if (snippet) replacement.querySelector('canvas')?.replaceWith(snippet);
    const open = [...main.querySelectorAll('details')].map(item => item.open);
    const filter = main.querySelector('button.active[data-command-filter],button.active[data-province-command-filter]');
    main.replaceChildren(...replacement.childNodes);
    main.querySelectorAll('details').forEach((item,i) => item.open = !!open[i]);
    // Only reinitialize the page's own form and filter scripts.
    main.querySelectorAll('script[data-live]').forEach(old => {
      const script = document.createElement('script');
      script.textContent = old.textContent;
      old.replaceWith(script);
    });
    if (filter) {
      const attr = filter.hasAttribute('data-command-filter') ? 'data-command-filter' : 'data-province-command-filter';
      main.querySelector('button[' + attr + '="' + filter.getAttribute(attr) + '"]')?.click();
    }
  }

  async function advance() {
    if (busy || leaving || document.hidden || pendingDraft()) return;
    busy = true;
    step.disabled = true;
    nextDue = performance.now() + intervals[speed - 1];
    try {
      const state = await send('week', {turn});
      if (leaving) return;
      if (state.specialize) {
        setRunning(false);
        document.dispatchEvent(new CustomEvent("low:specialize",{detail:state.specialize}));
        return;
      }
      turn = state.turn;
      clock.dataset.turn = turn;
      date.dateTime = state.iso;
      date.textContent = "Year " + state.year;
      clock.querySelector("#year-week").textContent = "Week " + state.week;
      clock.querySelector('#season').textContent = state.season;
      const weather = clock.querySelector('#weather');
      weather.textContent = state.temperature + '°';
      weather.style.setProperty('--temp', state.temperature);
      if (state.pause) setRunning(false);
      if (news && state.notices.length) notify(state.notices, state.pause, state.categories, state.notice_ids);
      else if (state.notice_ids?.[0] === null) notify(state.notices[0],true);
      if (state.decree) window.showDecree?.(state.decree);
      if (!pendingDraft()) await refreshPage();
    } catch (error) {
      if (!leaving) {
        setRunning(false);
        notify(error.message || 'Clock stopped. Reopen the map.', true);
      }
    } finally {
      busy = false;
      step.disabled = false;
      schedule();
    }
  }

  function control(single) {
    if (document.querySelector("#decree[open]")) return;
    if (pendingDraft()) {
      if (review) review.hidden = false;
      else revealOrder();
      return;
    }
    if (single) {
      setRunning(false);
      advance();
    } else setRunning(!running);
  }
  document.addEventListener("low:pause", () => setRunning(false));
  document.addEventListener("low:edited", () => {
    drafts.delete(document.querySelector('#panel'));
    pendingDraft();
    if (review) review.hidden = true;
  });
  play.onclick = () => control(false);
  step.onclick = () => control(true);
  rates.forEach(button => button.onclick = () => changeSpeed(Number(button.dataset.speed)));
  document.addEventListener('keydown', event => {
    if (event.repeat || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey ||
        event.target.closest('input, select, textarea, [contenteditable="true"], main button:not(#gamebar button, #rail button, #chart button)')) return;
    if (event.code === 'Space' || event.key === ' ' || event.key === 'Spacebar') control(false);
    else if (event.key === '.') control(true);
    else if (/^[1-5]$/.test(event.key)) changeSpeed(Number(event.key));
    else return;
    event.preventDefault();
  });
  document.addEventListener('focusin', event => {
    if (event.target.matches('main input,main textarea,main select')) setRunning(false);
  });
  document.addEventListener('input', event => {
    const field = event.target;
    const form = field.closest('main form');
    if (!form || form.closest('#war-window')) return;
    // Picking a destination for a new route is navigation, not a changed order.
    if (field.name === 'trade_to_id' && !form.elements.route_id?.value) return;
    const scope = form.closest('dialog,#panel') || form;
    drafts.delete(scope);
    drafts.set(scope, {form, field});
    if (review) review.hidden = true;
    setRunning(false);
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && !leaving) setRunning(false);
  });
  addEventListener('pagehide', () => {
    leaving = true;
    clearTimeout(timer);
  });
  setRunning(running);
})();

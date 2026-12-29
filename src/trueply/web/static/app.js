// Small helpers. Pages work without them, only live updates need HTMX.
const say = text => { document.querySelector('.toast')?.remove(); const p = document.createElement('p'); p.className = 'message bad toast'; p.setAttribute('role', 'alert'); p.textContent = text; document.body.append(p); setTimeout(() => p.remove(), 9000); };
document.addEventListener('htmx:sendError', () => say('The app does not answer. Is it still running in the terminal?'));
document.addEventListener('htmx:responseError', () => say('That did not work. Reload the page and try again.'));
let lost = 0;
document.addEventListener('htmx:sseError', () => { if (++lost === 3) say('Live updates stopped. Is the app still running in the terminal?'); });
document.addEventListener('htmx:sseOpen', () => { lost = 0; });
document.addEventListener('submit', e => { const b = e.submitter; if (b) setTimeout(() => { b.setAttribute('aria-busy', 'true'); b.disabled = true; }); });
addEventListener('pageshow', e => { if (e.persisted) document.querySelectorAll('[aria-busy]').forEach(b => { b.removeAttribute('aria-busy'); b.disabled = false; }); });
const tick = () => document.querySelectorAll('[data-since]').forEach(t => { const s = Math.max(0, Math.round(Date.now() / 1000 - t.dataset.since) + Number(t.dataset.before || 0)); t.textContent = s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`; });
tick(); setInterval(tick, 1000);
const hash = () => { const t = document.getElementById(location.hash.slice(1)); const d = t?.querySelector('details.fold') || t?.closest?.('details'); if (d) d.open = true; };
hash(); addEventListener('hashchange', hash);

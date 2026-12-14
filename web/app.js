/* SonaSetu web app: one file, no build step. Hash routes, phone first. */
"use strict";

// ------------------------------------------------------------------ helpers
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const gfine = ug => (Number(ug || 0) / 1e6).toFixed(3);          // micrograms of fine gold -> "x.xxx"
const gmg = mg => (Number(mg || 0) / 1000).toFixed(3);            // milligrams -> grams
const rs = paise => "Rs " + Math.round(Number(paise || 0) / 100).toLocaleString("en-IN");
const pct = x => Math.round(Number(x || 0) * 100) + "%";
const today = () => (ME && ME.today) || new Date().toISOString().slice(0, 10);
const STATE_LABEL = {
  terms_pending: "Terms to sign", terms_signed: "Ready to weigh", issue_pending_signatures: "Issue to sign",
  in_progress: "In progress", return_pending_signatures: "Return to sign", returned: "Returned: settle",
  settle_pending_signatures: "Settlement to sign", settled: "Settled", one_sided: "My record"
};
const CAT = { plain: "Plain gold", chain: "Chain", cast: "Cast", studded: "Studded (stones)", antique: "Antique / temple" };
const STEP = s => s.replace(/_/g, " ");
let ME = null;
const t = k => ((I18N[(ME && ME.lang) || localStorage.lang || "en"] || I18N.en)[k]) || I18N.en[k] || k;

async function api(path, opts = {}) {
  const o = { method: opts.method || (opts.body ? "POST" : "GET"), headers: {}, credentials: "same-origin" };
  if (opts.body instanceof FormData) o.body = opts.body;
  else if (opts.body) { o.body = JSON.stringify(opts.body); o.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, o);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const msg = (data && (data.error || data.detail)) || r.statusText;
    const e = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    e.status = r.status;
    throw e;
  }
  return data;
}

function toast(msg, ms = 2600) {
  const d = document.createElement("div");
  d.className = "toast"; d.textContent = msg; document.body.appendChild(d);
  setTimeout(() => d.remove(), ms);
}

function modal(html, onMount) {
  const bg = document.createElement("div");
  bg.className = "modal-bg";
  bg.innerHTML = `<div class="modal">${html}</div>`;
  document.body.appendChild(bg);
  const close = () => bg.remove();
  bg.addEventListener("click", e => { if (e.target === bg) close(); });
  onMount && onMount(bg.firstElementChild, close);
  return close;
}

// Ask for the PIN to sign. Signing is a deliberate act, so the PIN is asked every time.
function askPin(title, detail) {
  return new Promise(resolve => {
    modal(`<h2>${esc(title)}</h2>${detail ? `<p class="muted">${detail}</p>` : ""}
      <label>${t("pin")}</label><input id="pin" class="big" type="password" inputmode="numeric" maxlength="6" autocomplete="off">
      ${ME && ME.demo_pin ? `<div class="hint">Sample account PIN: ${ME.demo_pin}</div>` : ""}
      <div class="row" style="margin-top:1rem"><button class="secondary block" id="c">${t("cancel")}</button><button class="block" id="ok">${t("sign")}</button></div>`,
      (m, close) => {
        const pin = $("#pin", m); pin.focus();
        const done = v => { close(); resolve(v); };
        $("#c", m).onclick = () => done(null);
        $("#ok", m).onclick = () => done(pin.value);
        pin.onkeydown = e => { if (e.key === "Enter") done(pin.value); };
      });
  });
}

async function signed(title, detail, fn) {
  const pin = await askPin(title, detail);
  if (pin === null) return null;
  try { const r = await fn(pin); toast("Signed"); return r; }
  catch (e) { toast(e.message, 4000); return null; }
}

function errBox(e) { return `<div class="msg err">${esc(e.message || e)}</div>`; }
function loading() { return `<div class="center" style="padding:2rem"><span class="spin"></span></div>`; }
function stateTag(st, needs) { return needs ? `<span class="state needs">Sign</span>` : `<span class="state ${st}">${esc(STATE_LABEL[st] || st)}</span>`; }

function chart(el, option) {
  if (!window.echarts) { el.innerHTML = `<p class="tiny">Chart library could not load (offline?).</p>`; return null; }
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const c = echarts.init(el, null, { renderer: "svg" });
  const base = { textStyle: { color: dark ? "#f1ece2" : "#1d1a14", fontFamily: "system-ui, sans-serif" }, backgroundColor: "transparent" };
  c.setOption(Object.assign(base, option));
  addEventListener("resize", () => c.resize());
  return c;
}
const cssVar = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

// ------------------------------------------------------------------ shell
async function loadMe() {
  try { ME = await api("/api/me"); } catch { ME = null; }
  if (ME) localStorage.lang = ME.lang;
  renderTop();
  renderNav();
}

function renderTop() {
  const h = $("#top");
  const ROLE = { jeweller: "Jeweller", karigar: "Karigar", subkarigar: "Setter / polisher", refiner: "Refiner" };
  h.innerHTML = `<a class="brand" href="#/"><img src="/static/icon.svg" alt="">SonaSetu</a><span class="spacer"></span>` +
    `<button class="help-btn" id="help" aria-label="Help for this screen">?</button>` +
    (ME ? `<div class="who">${esc(ME.name)}<br><span class="pill ${ME.world === "demo" ? "demo" : ""}">${esc(ROLE[ME.role] || ME.role)}${ME.world === "demo" ? " · sample" : ""}</span></div>`
        : `<a class="btn secondary" style="min-height:38px;padding:.4rem .8rem" href="#/login">Log in</a>`);
  $("#help").onclick = showHelp;
}

function navItems() {
  if (!ME) return [];
  const r = ME.role;
  if (r === "karigar") return [["#/home", "🏠", t("khata")], ["#/jobs", "🪙", t("jobs")], ["#/agent", "🤝", t("saathi")], ["#/more", "☰", t("more")]];
  if (r === "jeweller") return [["#/home", "🏪", t("shop")], ["#/jobs", "🪙", t("jobs")], ["#/agent", "📒", t("munim")], ["#/more", "☰", t("more")]];
  if (r === "refiner") return [["#/lots", "⚗️", t("lots")], ["#/ledger", "🔗", t("ledger")], ["#/more", "☰", t("more")]];
  return [["#/home", "🏠", t("home")], ["#/jobs", "🪙", t("jobs")], ["#/more", "☰", t("more")]];
}

function renderNav() {
  const n = $("#nav");
  const items = navItems();
  n.hidden = !items.length;
  const cur = location.hash.split("/").slice(0, 2).join("/");
  n.innerHTML = items.map(([h, ic, l]) => `<a href="${h}" class="${cur === h ? "on" : ""}"><span class="ic">${ic}</span>${esc(l)}` +
    (h === "#/home" && ME && ME.pending_signatures ? `<span class="badge">${ME.pending_signatures}</span>` : "") + `</a>`).join("");
  // tapping the tab you are on refreshes it
  n.querySelectorAll("a").forEach(a => a.onclick = () => { if (location.hash === a.getAttribute("href")) router(); });
}

// The other side signs on their own phone: poll lightly for new signatures to show the badge.
setInterval(async () => {
  if (!ME || document.hidden) return;
  try {
    const before = ME.pending_signatures;
    ME = await api("/api/me");
    if (ME.pending_signatures !== before) { renderNav(); if (location.hash === "#/home") router(); }
  } catch {}
}, 20000);

const routes = [];
const route = (re, fn, needAuth = true) => routes.push({ re, fn, needAuth });

async function router() {
  const hash = location.hash || "#/";
  const app = $("#app");
  for (const r of routes) {
    const m = hash.match(r.re);
    if (!m) continue;
    if (r.needAuth && !ME) { location.hash = "#/"; return; }
    renderNav();
    app.innerHTML = loading();
    try { await r.fn(app, ...m.slice(1).map(x => x === undefined ? undefined : decodeURIComponent(x))); }
    catch (e) { if (e.status === 401) { ME = null; renderTop(); renderNav(); location.hash = "#/login"; return; } app.innerHTML = errBox(e); }
    scrollTo(0, 0);
    return;
  }
  app.innerHTML = `<div class="card">Page not found. <a href="#/">Go home</a></div>`;
}
addEventListener("hashchange", router);

// ------------------------------------------------------------------ landing and auth
route(/^#\/?$/, async app => {
  if (ME) { location.hash = ME.role === "refiner" ? "#/lots" : "#/home"; return; }
  app.innerHTML = `
  <section class="hero">
    <span class="eyebrow">Gold job-work, recorded fairly</span>
    <h1>One shared gold khata for jewellers and karigars</h1>
    <p class="lead">Record every gram you give out or take back. Both sides weigh, both sides sign, and every gap is explained when the piece comes back.</p>
    <div class="grid2" style="margin-top:1rem"><a class="btn" href="#/signup">Create free account</a><a class="btn secondary" href="#/login">Log in</a></div>
  </section>

  <h2 class="section">How it works</h2>
  <ol class="journey">
    <li><span class="n">1</span><div><b>Agree the terms</b><small>Design, purity, wastage allowance, labour and due date. Both sign before any gold moves.</small></div></li>
    <li><span class="n">2</span><div><b>Weigh on both scales</b><small>Each side weighs on its own scale. You see the other reading only after both are entered.</small></div></li>
    <li><span class="n">3</span><div><b>Make the piece</b><small>The karigar marks steps as they finish. Work handed to a setter or polisher is signed too.</small></div></li>
    <li><span class="n">4</span><div><b>Weigh the return</b><small>The piece and the scrap are weighed on both scales again.</small></div></li>
    <li><span class="n">5</span><div><b>Tula explains the gap</b><small>Scale error, dust still to recover, purity change and true loss, each shown separately.</small></div></li>
    <li><span class="n">6</span><div><b>Settle and pay</b><small>Pick how to settle, pay labour by UPI, and both sign. The record is closed.</small></div></li>
  </ol>

  <h2 class="section">Who it is for</h2>
  <div class="grid2 roles">
    <div class="card flat"><div class="ic-big">🏪</div><h3>Jewellers</h3><small>See all gold out with karigars, get alerts when your scale drifts, keep the GST job-work register and challans, and know who has room for a rush order.</small></div>
    <div class="card flat"><div class="ic-big">🔨</div><h3>Karigars</h3><small>Your own book with every shop, proof of your good work, a fair explanation of wastage, and a signed record you can show to get more gold or a loan.</small></div>
    <div class="card flat"><div class="ic-big">💎</div><h3>Setters and polishers</h3><small>Sign each handover, so the weight that passed through your hands is on record.</small></div>
    <div class="card flat"><div class="ic-big">⚗️</div><h3>Refiners</h3><small>Enter the assay for a dust lot once; it is shared back to each shop correctly.</small></div>
  </div>

  <div class="card">
    <h2>Built to be trusted</h2>
    <ul class="ticks">
      <li>Every entry that moves gold or money needs both people's PIN.</li>
      <li>Records are chained and signed, so nobody can change them later.</li>
      <li>Shops never see a karigar's work for other shops.</li>
      <li>SonaSetu never holds your gold or your money.</li>
    </ul>
  </div>
  <div class="card gold center"><h2>Ready to start?</h2><p class="muted">Free. Just a mobile number and a PIN.</p>
    <div class="grid2"><a class="btn" href="#/signup">Create account</a><a class="btn secondary" href="#/guide">Read the user guide</a></div></div>`;
}, false);

route(/^#\/demo$/, async app => {
  // Not linked from the app: a sandbox with sample shops for presentations.
  const demo = await api("/api/demo/personas");
  if (!demo.available) { app.innerHTML = `<div class="card">Sample data is not available on this server.</div>`; return; }
  app.innerHTML = `<div class="card"><h1>Sample workspace</h1><p class="muted">Sample shops and karigars with six months of history. Changes here do not touch real accounts. Signing PIN: <b>${esc(demo.pin)}</b>.</p>
    ${demo.personas.map(p => `<button class="persona" data-p="${esc(p.id)}"><b>${esc(p.name)}</b><small>${esc(p.about)}</small></button>`).join("")}</div>`;
  app.querySelectorAll(".persona").forEach(b => b.onclick = async () => {
    await api("/api/demo/login", { body: { persona: b.dataset.p } });
    await loadMe(); location.hash = ME.role === "refiner" ? "#/lots" : "#/home";
  });
}, false);

route(/^#\/login$/, async app => {
  app.innerHTML = `<div class="card"><h1>Log in</h1>
    <label>Mobile number</label><input id="ph" inputmode="tel" autocomplete="tel" placeholder="98xxxxxxxx">
    <label>PIN</label><input id="pin" type="password" inputmode="numeric" maxlength="6">
    <div id="m"></div><button class="block" id="go" style="margin-top:1rem">Log in</button>
    <p class="muted center" style="margin-top:1rem">New here? <a href="#/signup">Create an account</a></p></div>`;
  $("#go").onclick = async () => {
    try { await api("/api/login", { body: { phone: $("#ph").value, pin: $("#pin").value } }); await loadMe(); location.hash = "#/home"; }
    catch (e) { $("#m").innerHTML = errBox(e); }
  };
}, false);

route(/^#\/signup$/, async app => {
  app.innerHTML = `<div class="card"><h1>Create your account</h1>
    <label>I am a</label><div class="seg" id="role">
      <button data-v="karigar" class="on">Karigar</button><button data-v="jeweller">Jeweller</button>
      <button data-v="subkarigar">Sub-karigar</button><button data-v="refiner">Refiner</button></div>
    <label>Name</label><input id="nm" placeholder="Your name or shop name">
    <label>Mobile number</label><input id="ph" inputmode="tel" placeholder="98xxxxxxxx">
    <label>Choose a PIN (4 to 6 digits)</label><input id="pin" type="password" inputmode="numeric" maxlength="6">
    <label>Language</label><select id="lang"><option value="en">English</option><option value="hi">हिन्दी</option><option value="kn">ಕನ್ನಡ</option></select>
    <div id="extra"></div><div id="m"></div>
    <button class="block" id="go" style="margin-top:1rem">Create account</button>
    <p class="tiny">We store your number to log you in and so the people you work with can find you. No OTP is sent in this version; keep your PIN private.</p></div>`;
  let role = "karigar";
  const extra = () => {
    $("#extra").innerHTML = role === "karigar" || role === "subkarigar"
      ? `<label>UPI ID (to get paid)</label><input id="upi" placeholder="name@bank">`
      : role === "jeweller" ? `<label>City</label><input id="city"><label>GSTIN (optional)</label><input id="gstin" maxlength="15">` : "";
  };
  extra();
  $("#role").onclick = e => { const b = e.target.closest("button"); if (!b) return; role = b.dataset.v; $("#role").querySelectorAll("button").forEach(x => x.classList.toggle("on", x === b)); extra(); };
  $("#go").onclick = async () => {
    try {
      await api("/api/signup", { body: { role, name: $("#nm").value, phone: $("#ph").value, pin: $("#pin").value, lang: $("#lang").value,
        upi: $("#upi")?.value || null, city: $("#city")?.value || null, gstin: $("#gstin")?.value || null } });
      await loadMe(); location.hash = "#/welcome";
    } catch (e) { $("#m").innerHTML = errBox(e); }
  };
}, false);

route(/^#\/welcome$/, async app => {
  const k = ME.role === "karigar", j = ME.role === "jeweller";
  const steps = [
    ["👥", "Add the people you work with", k ? "Your jewellers, and any setter, polisher or refiner. They get a WhatsApp link to set their own PIN." : j ? "Your karigars. They get a WhatsApp link to set their own PIN." : "The karigars you work with.", "#/contacts", "Add people"],
    ["⚖️", "Check your scale once", "Put a known test weight on it and enter what it shows. SonaSetu learns your scale from this and from every job.", "#/kaanta", "Check scale"],
    ...(k || j ? [["🪙", k ? "Log your first job" : "Offer your first job", "Fill in the terms and sign with your PIN. The other side signs on their phone.", "#/new-job", "New job"]] : []),
  ];
  app.innerHTML = `<div class="card gold"><h1>Welcome, ${esc(ME.name)} 👋</h1><p>Three things to do first. It takes about five minutes.</p></div>
    ${steps.map(([ic, h, d, href, l], i) => `<div class="card"><div class="row" style="align-items:flex-start"><span class="n-big">${i + 1}</span><div style="flex:1"><h3>${ic} ${h}</h3><p class="muted">${d}</p><a class="btn ${i ? "secondary" : ""}" href="${href}">${l}</a></div></div></div>`).join("")}
    <div class="row between"><a href="#/guide">Read the full user guide</a><a href="#/home">Skip for now ›</a></div>`;
});

route(/^#\/invite\/([^/]+)$/, async (app, token) => {
  let info;
  try { info = await api(`/api/invite/${token}`); } catch (e) { app.innerHTML = errBox(e); return; }
  app.innerHTML = `<div class="card gold"><h1>${esc(info.invited_by)} added you on SonaSetu</h1>
    <p>As a <b>${esc(info.role)}</b>, for number ending ${esc(info.phone_last4)}. Your records on SonaSetu belong to you: every entry needs your signature, and you can see your full book with every shop.</p>
    <label>Your name</label><input id="nm" value="${esc(info.name)}">
    <label>Choose a PIN</label><input id="pin" type="password" inputmode="numeric" maxlength="6">
    <label>Language</label><select id="lang"><option value="en">English</option><option value="hi">हिन्दी</option><option value="kn">ಕನ್ನಡ</option></select>
    ${info.role !== "jeweller" ? `<label>UPI ID (to get paid)</label><input id="upi" placeholder="name@bank">` : ""}
    <div id="m"></div><button class="block" id="go" style="margin-top:1rem">Join</button></div>`;
  $("#go").onclick = async () => {
    try { await api(`/api/invite/${token}`, { body: { pin: $("#pin").value, name: $("#nm").value, lang: $("#lang").value, upi: $("#upi")?.value || null } }); await loadMe(); location.hash = "#/home"; }
    catch (e) { $("#m").innerHTML = errBox(e); }
  };
}, false);

route(/^#\/verify\/([^/]+)\/(.+)$/, async (app, world, token) => {
  const r = await api(`/api/verify/${world}/${token}`);
  const b = r.body || {};
  const c = b.claims || {};
  const names = { jobs_closed_180d: "Jobs closed (180 days)", on_time_rate: "On time", within_allowance_rate: "Within agreed allowance",
    disputes: "Disputes", digital_payments: "Digital payments received", fine_returned_180d_ug: "Fine gold returned (180 days)", by_category: "Work by type" };
  const fmt = (k, v) => k.endsWith("_rate") ? pct(v) : k === "fine_returned_180d_ug" ? gfine(v) + " g" : k === "by_category" ? Object.entries(v).map(([a, n]) => `${CAT[a] || a}: ${n}`).join(", ") : v;
  app.innerHTML = `<div class="card ${r.valid ? "good" : "bad"}"><h1>${r.valid ? "✓ Valid Sona Patra" : "✗ Not valid"}</h1>
    ${r.valid ? "" : `<p>${esc(r.reason)}</p>`}
    ${b.karigar ? `<h2>${esc(b.karigar)}</h2><div class="kv">${Object.entries(c).map(([k, v]) => `<span>${esc(names[k] || k)}</span><span>${esc(fmt(k, v))}</span>`).join("")}</div>
    <div class="sep"></div><p class="tiny">Issued ${esc(b.issued)}, expires ${esc(b.expires)}. Signed by the SonaSetu platform key over the karigar's signed ledger (chain head ${esc((b.chain_head || "").slice(0, 16))}…). The karigar chose which facts to share.</p>` : ""}
    ${world === "demo" ? `<p class="tiny">This record comes from sample data, not a real karigar.</p>` : ""}</div>`;
}, false);

// ------------------------------------------------------------------ home
route(/^#\/home$/, async app => {
  if (ME.role === "karigar") return karigarHome(app);
  if (ME.role === "jeweller") return shopHome(app);
  if (ME.role === "refiner") { location.hash = "#/lots"; return; }
  return subHome(app);
});

async function pendingCard() {
  const p = await api("/api/pending");
  if (!p.pending.length) return "";
  return `<div class="card warn"><h2>✍️ ${t("waiting_sign")} (${p.pending.length})</h2><ul class="list">` +
    p.pending.slice(0, 8).map(x => `<li><div class="row between"><div><b>${esc(x.type)}</b> ${x.design ? "· " + esc(x.design) : ""}<br><small>${esc(x.summary)}</small><br><span class="tiny">from ${esc(x.from)}</span></div>
      <button data-sign="${x.entry}" data-type="${esc(x.type)}" data-sum="${esc(x.summary)}">${t("sign")}</button></div>${x.job ? `<a class="tiny" href="#/job/${x.job}">Open job</a>` : ""}</li>`).join("") + `</ul></div>`;
}
function wireSign(root, after) {
  root.querySelectorAll("[data-sign]").forEach(b => b.onclick = async () => {
    const r = await signed(`Sign ${b.dataset.type.toLowerCase()}`, esc(b.dataset.sum), pin => api("/api/sign", { body: { entry: b.dataset.sign, pin } }));
    if (r) { await loadMe(); after ? after() : router(); }
  });
}

async function inboxCard() {
  try {
    const r = await api("/api/agents/inbox");
    if (!r.messages.length) return "";
    const who = { saathi: "Saathi", munim: "Munim", panch: "Panch" };
    return `<div class="card"><h2>💬 From your agents</h2><ul class="list">` + r.messages.slice(0, 8).map(m =>
      `<li><b>${who[m.agent]}</b> <span class="tiny">${esc(m.kind.replace("_", " "))}</span><br>${esc(m.text)}
       ${m.kind === "negotiation" || m.kind === "deadline_risk" ? `<br><a href="#/negotiations">See options</a>` : ""}</li>`).join("") + `</ul></div>`;
  } catch { return ""; }
}

async function karigarHome(app) {
  const k = await api("/api/khata");
  const rows = k.accounts.by_jeweller;
  const owed = rows.reduce((a, r) => a + r.owed_paise, 0);
  const gold = rows.reduce((a, r) => a + r.custody_ug + r.with_subs_ug, 0);
  const busy = k.busy.level;
  const risky = k.capacity.jobs.filter(j => j.p_miss >= 0.3);
  app.innerHTML = `<h1>${t("khata")}</h1>
  <div class="grid2" style="margin-bottom:.9rem">
    <div class="stat"><div class="v">${rs(owed)}</div><div class="l">${t("owed_to_you")}</div></div>
    <div class="stat"><div class="v">${gfine(gold)} g</div><div class="l">${t("gold_with_you")} (fine)</div></div>
  </div>
  <div id="pend"></div>
  <div class="card"><h2>By jeweller</h2><div class="scroll"><table class="t"><tr><th>Jeweller</th><th class="n">Gold with you</th><th class="n">Metal balance</th><th class="n">Owed to you</th></tr>
    ${rows.map(r => `<tr><td>${esc(r.jeweller_name)}</td><td class="n">${gfine(r.custody_ug + r.with_subs_ug)} g</td>
      <td class="n">${r.metal_balance_ug > 0 ? `you owe ${gfine(r.metal_balance_ug)} g` : r.metal_balance_ug < 0 ? `+${gfine(-r.metal_balance_ug)} g yours` : "0"}</td><td class="n">${rs(r.owed_paise)}</td></tr>`).join("")}
  </table></div><p class="tiny">"Metal balance" is what signed settlements left: positive means you returned less than allowed, "yours" means you saved under the allowance.</p></div>
  <div class="card ${busy === "Fully booked" ? "bad" : risky.length ? "warn" : ""}"><h2>📅 ${t("busy")}: ${esc(busy)}</h2>
    <p class="muted">Booked until <b>${esc(k.capacity.booked_until || today())}</b> at your usual pace (×${k.capacity.pace}).</p>
    <ul class="list">${k.capacity.jobs.map(j => `<li><div class="row between"><div>${esc(j.design)}<br><small>due ${esc(j.due)} · likely ${esc(j.likely_finish)}</small></div>
      <div class="mono ${j.p_miss >= .3 ? "" : "muted"}" style="font-weight:700;color:${j.p_miss >= .5 ? "var(--bad)" : j.p_miss >= .3 ? "var(--warn)" : "inherit"}">${pct(j.p_miss)} late</div></div></li>`).join("") || "<li class='muted'>No open work.</li>"}</ul>
    ${risky.length ? `<a class="btn block" href="#/negotiations">See options Saathi agreed with the shops</a>` : ""}
    <p class="tiny">Shops never see this list. They see only your busy level.</p></div>
  <div id="inbox"></div>
  <div class="grid2"><a class="btn secondary" href="#/credit">📜 ${t("credit")}</a><a class="btn secondary" href="#/new-job">＋ ${t("new_job")}</a></div>`;
  $("#pend").innerHTML = await pendingCard(); wireSign($("#pend"));
  $("#inbox").innerHTML = await inboxCard();
}

async function shopHome(app) {
  const s = await api("/api/shop");
  const out = s.karigars.reduce((a, r) => a + r.gold_out_ug, 0);
  app.innerHTML = `<div class="row between"><h1>${esc(s.name)}</h1><a class="btn" style="min-height:40px" href="#/new-job">＋ ${t("new_job")}</a></div>
  <div class="grid3" style="margin-bottom:.9rem">
    <div class="stat"><div class="v">${gfine(out)} g</div><div class="l">${t("gold_out")}</div></div>
    <div class="stat"><div class="v">${s.jobs.filter(j => j.state !== "settled").length}</div><div class="l">${t("open_jobs")}</div></div>
    <div class="stat"><div class="v">${s.record.avg_days_delivery_to_payment ?? "–"}</div><div class="l">Your avg days to pay</div></div>
  </div>
  ${s.scale_alerts.map(a => `<div class="card bad"><h2>⚖️ Your scale needs attention</h2><p>${esc(a.message)}.</p><p class="muted">SonaSetu learned this from paired weighings with your karigars' scales. Until it is serviced, Tula corrects for it, but put the check weight on it today.</p><a class="btn secondary" href="#/kaanta">See the evidence</a></div>`).join("")}
  ${s.gst_alerts.length ? `<div class="card warn"><h2>🧾 GST: ${s.gst_alerts.length} challan(s) near the one-year limit</h2><a href="#/gst">Open register</a></div>` : ""}
  <div id="pend"></div><div id="inbox"></div>
  <div class="card"><h2>${t("karigars")}</h2><div class="scroll"><table class="t"><tr><th>Karigar</th><th class="n">Gold out</th><th class="n">Suggested limit</th><th>Busy</th><th>Losses</th></tr>
  ${s.karigars.map(k => `<tr><td><a href="#/karigar/${k.karigar}">${esc(k.name)}</a></td><td class="n">${gfine(k.gold_out_ug)}</td><td class="n">${gfine(k.suggested_exposure_ug)}</td>
    <td>${esc(k.busy.level)}</td><td>${k.fairloss.needs_review ? `<span class="state" style="background:var(--warn-soft);color:var(--warn)">Pattern since ${esc(k.fairloss.since)}</span>` : `<span class="tiny">normal</span>`}</td></tr>`).join("")}
  </table></div><p class="tiny">Limits use only your own signed history with each karigar unless the karigar shares their full record with you. "Pattern" is a sustained run above the norm for that type of work, never one job.</p></div>
  <div class="card flat"><div class="row between"><span class="muted">Shop rate: Rs ${Number(s.rate.rupees_per_g_fine).toLocaleString("en-IN")}/g fine · ${esc(s.rate.source)}</span><button class="ghost" id="rate">Change</button></div></div>`;
  $("#pend").innerHTML = await pendingCard(); wireSign($("#pend"));
  $("#inbox").innerHTML = await inboxCard();
  $("#rate").onclick = () => modal(`<h2>Shop rate</h2><label>Rupees per gram of fine gold</label><input id="r" inputmode="decimal" value="${s.rate.rupees_per_g_fine}">
    <label>Source (shown on every settlement)</label><input id="src" placeholder="e.g. IBJA 24K AM rate">
    <button class="block" id="ok" style="margin-top:1rem">Save</button>`, (m, close) => {
    $("#ok", m).onclick = async () => { try { await api("/api/rate", { body: { rupees_per_g_fine: +$("#r", m).value, source: $("#src", m).value } }); close(); router(); } catch (e) { toast(e.message); } };
  });
}

async function subHome(app) {
  app.innerHTML = `<h1>${t("home")}</h1><div id="pend"></div><div class="card"><p>Work handed to you by karigars appears under Jobs. Every handover needs your signature, so your record is exact too.</p></div>`;
  $("#pend").innerHTML = (await pendingCard()) || `<div class="card good">Nothing waiting for your signature.</div>`; wireSign($("#pend"));
}

// ------------------------------------------------------------------ jobs list and new job
route(/^#\/jobs$/, async app => {
  const r = await api("/api/jobs");
  const item = j => `<li><a class="item" href="#/job/${j.job_id}"><div class="row between"><div><b>${esc(j.design)}</b> <span class="tiny">${esc(j.job_id)}</span><br>
    <small>${esc(ME.role === "jeweller" ? j.karigar_name : j.jeweller_name)} · ${esc(CAT[j.category] || j.category)} · due ${esc(j.due)}</small></div>${stateTag(j.state, j.needs_me)}</div></a></li>`;
  app.innerHTML = `<div class="row between"><h1>${t("jobs")}</h1>${["jeweller", "karigar"].includes(ME.role) ? `<a class="btn" style="min-height:40px" href="#/new-job">＋ ${t("new_job")}</a>` : ""}</div>
    <div class="card"><h2>${t("open_jobs")} (${r.open.length})</h2><ul class="list">${r.open.map(item).join("") || "<li class='muted'>No open jobs.</li>"}</ul></div>
    <div class="card"><h2>${t("settled")} (${r.settled_total})</h2><ul class="list">${r.settled.slice(0, 40).map(item).join("") || "<li class='muted'>None yet.</li>"}</ul></div>`;
});

route(/^#\/new-job$/, async app => {
  const c = await api("/api/contacts");
  const want = ME.role === "jeweller" ? "karigar" : "jeweller";
  const people = c.contacts.filter(p => p.role === want);
  if (!people.length) {
    app.innerHTML = `<div class="card"><h2>${t("new_job")}</h2><p>First add the ${want} you work with.</p><a class="btn" href="#/contacts">Add a ${want}</a></div>`;
    return;
  }
  const occ = new Date(Date.parse(today()) + 21 * 864e5).toISOString().slice(0, 10);
  app.innerHTML = `<div class="card"><h1>${t("new_job")} (sauda)</h1>
    <p class="muted">These terms are signed by both of you before any gold moves.</p>
    <label>${want === "karigar" ? "Karigar" : "Jeweller"}</label><select id="cp">${people.map(p => `<option value="${p.id}">${esc(p.name)}${p.on_sonasetu ? "" : " (invited)"}</option>`).join("")}</select>
    <label>Design</label><input id="ds" placeholder="e.g. plain haar, bangle pair">
    <label>Type of work</label><select id="cat">${Object.entries(CAT).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>
    <div class="grid2"><div><label>Customer's occasion</label><input id="occ" type="date" value="${occ}"></div><div><label>Purity</label><select id="pur"><option>22K</option><option>18K</option><option>24K</option><option>20K</option><option>14K</option></select></div></div>
    <div class="hint">Due date is set 4 days before the occasion, for hallmarking and checks.</div>
    <div class="grid2"><div><label>Allowance (wastage) %</label><input id="al" inputmode="decimal" value="3"></div><div><label>Labour Rs per gram</label><input id="lb" inputmode="decimal" value="350"></div></div>
    <div class="grid2"><div><label>Stones count</label><input id="sc" inputmode="numeric" value="0"></div><div><label>Stones weight (mg)</label><input id="sm" inputmode="numeric" value="0"></div></div>
    <label>Dust (lal) belongs to</label><select id="du"><option value="jeweller">Jeweller (usual)</option><option value="karigar">Karigar</option></select>
    <label>Customer / note (optional)</label><input id="cu">
    ${ME.role === "karigar" ? `<label class="row"><input type="checkbox" id="os" style="width:auto;min-height:0"> Only my own record (the jeweller is not on SonaSetu yet)</label>` : ""}
    <div id="fit"></div><div id="m"></div>
    <div class="grid2" style="margin-top:1rem"><button class="secondary" id="chk">Will it fit?</button><button id="go">Propose and sign</button></div></div>`;
  $("#chk").onclick = async () => {
    const kid = ME.role === "jeweller" ? $("#cp").value : ME.party;
    try {
      const r = await api("/api/capacity/whatif", { body: { karigar: kid, category: $("#cat").value, occasion: $("#occ").value } });
      $("#fit").innerHTML = `<div class="msg ${r.chance_of_missing >= .4 ? "warn" : "ok"}">Due ${esc(r.due)}. Chance of missing it: <b>${pct(r.chance_of_missing)}</b>. Karigar's busy level: ${esc(r.busy.level)}.</div>`;
    } catch (e) { $("#fit").innerHTML = errBox(e); }
  };
  $("#go").onclick = async () => {
    const body = { counterparty: $("#cp").value, design: $("#ds").value, category: $("#cat").value, occasion: $("#occ").value, purity: $("#pur").value,
      allowance_pct: +$("#al").value, labour_rs_per_g: +$("#lb").value, stones_count: +$("#sc").value, stones_mg: +$("#sm").value,
      dust_owner: $("#du").value, customer: $("#cu").value || null, one_sided: !!$("#os")?.checked };
    const r = await signed("Sign the terms", `${esc(body.design)}: allowance ${body.allowance_pct}%, labour Rs ${body.labour_rs_per_g}/g`, pin => api("/api/jobs", { body: { ...body, pin } }));
    if (r) location.hash = `#/job/${r.job_id}`;
  };
});

// ------------------------------------------------------------------ job detail
route(/^#\/job\/([^/]+)$/, async (app, id) => {
  const j = await api(`/api/jobs/${id}`);
  const done = new Set(j.milestones.map(m => m.step));
  const deleg = new Set(j.delegated_steps || []);
  const other = ME.party === j.jeweller ? j.karigar_name : j.jeweller_name;
  const capRow = (item, label) => {
    const c = j.captures[item];
    if (!c) return "";
    const st = c.status || {};
    let s = "";
    if (st.state === "waiting") s = `<span class="muted">Waiting for ${esc((st.waiting_for || []).join(", "))}</span>`;
    else if (st.state === "agree") s = `<span style="color:var(--good)">✓ Agree · booked ${gmg(st.booked_mg)} g</span>`;
    else if (st.state === "mismatch") s = `<span style="color:var(--bad)">✗ ${esc(st.message)}</span>`;
    return `<li><div class="row between"><b>${label}</b>${s}</div>
      ${(c.readings || []).map(r => `<div class="tiny">${esc(r.party === ME.party ? "You" : other)}: ${gmg(r.value_mg)} g on ${esc(r.scale_id)} (${esc(r.method)})</div>`).join("")}
      ${st.note ? `<div class="msg info tiny">${esc(st.note)}</div>` : ""}</li>`;
  };
  app.innerHTML = `<a href="#/jobs" class="tiny">‹ ${t("jobs")}</a>
  ${tracker(j)}
  <div class="card"><div class="row between"><h1>${esc(j.design)}</h1>${stateTag(j.state)}</div>
    <div class="kv"><span>Jeweller</span><span>${esc(j.jeweller_name)}</span><span>Karigar</span><span>${esc(j.karigar_name)}</span>
    <span>Type</span><span>${esc(CAT[j.category])}</span><span>Purity</span><span>${j.issue_ppt}</span>
    <span>Occasion / due</span><span>${esc(j.occasion)} / ${esc(j.due)}</span><span>Allowance</span><span>${(j.allowance_bp / 100).toFixed(2)}%</span>
    <span>Labour</span><span>Rs ${(j.labour_paise_per_g / 100).toLocaleString("en-IN")}/g</span>
    ${j.stones && j.stones.mg ? `<span>Stones</span><span>${j.stones.count} · ${gmg(j.stones.mg)} g</span>` : ""}
    ${j.issued_fine_ug ? `<span>Issued (fine)</span><span>${j.issued_g} g</span>` : ""}
    ${j.challan ? `<span>Challan</span><span><a href="/api/jobs/${id}/challan" target="_blank">${esc(j.challan)}</a></span>` : ""}
    ${j.hallmark ? `<span>Hallmark</span><span>${esc(j.hallmark.huid)} ${j.hallmark.ppt ? "· " + j.hallmark.ppt : ""}</span>` : ""}</div>
    <div class="sep"></div><div class="steps">${j.steps_all.map(s => `<span class="${done.has(s) ? "done" : deleg.has(s) ? "deleg" : ""}">${done.has(s) ? "✓ " : deleg.has(s) ? "↗ " : ""}${esc(STEP(s))}</span>`).join("")}</div>
  </div>
  <div class="card"><h2>What to do now</h2><div class="actions" id="acts">${j.next_actions.map((a, i) => `<button data-i="${i}" class="${a.do === "sign" ? "" : a.do === "water" ? "secondary" : ""}">${esc(a.label)}</button>`).join("") || "<p class='muted'>Nothing for you right now.</p>"}</div>
    ${j.has_tula && !j.next_actions.some(a => a.do === "settle") ? `<a class="btn secondary block" style="margin-top:.55rem" href="#/job/${id}/tula">🧮 Open Tula: where did the gold go?</a>` : ""}</div>
  ${Object.keys(j.captures).length ? `<div class="card"><h2>⚖️ Do-Kaanta readings</h2><ul class="list">${capRow("issue", "Issue")}${capRow("return_piece", "Finished piece")}${capRow("scrap", "Scrap")}</ul>
    <p class="tiny">Each side sees the other's reading only after both are in.</p></div>` : ""}
  ${j.negotiations.length ? `<div class="card"><h2>🤝 Agreements on this job</h2>${j.negotiations.map(n => `<p>${esc(n.trigger.replace("_", " "))}: <b>${esc(n.state.replace("_", " "))}</b>${n.agreed_option ? " · " + esc((n.options.find(o => o.id === n.agreed_option) || {}).label || "") : ""}</p>`).join("")}<a href="#/negotiations">Open</a></div>` : ""}
  ${j.water_tests.length ? `<div class="card"><h2>💧 Water tests</h2>${j.water_tests.map(w => `<p>${esc(w.stage)}: <b>${esc(w.verdict)}</b> · density ${w.result.density ?? "–"}</p>`).join("")}</div>` : ""}
  <div class="card"><h2>🔗 Signed entries</h2><ul class="list">${j.entries_detail.map(e => `<li class="row between"><span><b>${esc(e.type)}</b> <span class="tiny">${esc(e.ts.slice(0, 16).replace("T", " "))}</span><br><span class="tiny">${e.signed_by.length ? "signed by " + esc(e.signed_by.join(", ")) : ""}</span></span><a class="tiny" href="#/receipt/${e.id}">${esc(e.status)}</a></li>`).join("")}</ul></div>
  <div class="row wrap"><a class="btn secondary" href="#/agent/panch/${id}">Ask Panch about this job</a>${j.state !== "settled" && !j.disputed ? `<button class="secondary" id="disp">Raise a dispute</button>` : ""}
   ${ME.party === j.jeweller && ["in_progress", "returned", "settled"].includes(j.state) ? `<button class="secondary" id="hm">Record hallmark</button>` : ""}</div>`;

  const acts = j.next_actions;
  $("#acts").querySelectorAll("button").forEach(b => b.onclick = () => doAction(j, acts[+b.dataset.i]));
  $("#disp") && ($("#disp").onclick = () => modal(`<h2>Raise a dispute</h2><p class="muted">Panch will gather the evidence both of you signed and propose checks. Nobody is blamed by the system.</p>
    <textarea id="st" rows="4" placeholder="What is wrong?"></textarea><button class="block" id="ok" style="margin-top:.8rem">Raise</button>`, (m, close) => {
    $("#ok", m).onclick = async () => { try { const r = await api(`/api/jobs/${id}/dispute`, { body: { statement: $("#st", m).value } }); close(); toast(r.negotiation ? "Panch opened a negotiation" : "Dispute recorded"); router(); } catch (e) { toast(e.message); } };
  }));
  $("#hm") && ($("#hm").onclick = () => modal(`<h2>Hallmark (BIS HUID)</h2><label>HUID</label><input id="h" maxlength="6" style="text-transform:uppercase"><label>Purity found (ppt)</label><input id="p" inputmode="numeric" value="${j.issue_ppt}">
    <p class="hint">If the centre finds lower purity than issued, Tula counts the difference as dilution, not loss.</p><button class="block" id="ok">Save</button>`, (m, close) => {
    $("#ok", m).onclick = async () => { try { await api(`/api/jobs/${id}/hallmark`, { body: { huid: $("#h", m).value, ppt: +$("#p", m).value } }); close(); router(); } catch (e) { toast(e.message); } };
  }));
});

// Where the job is, in six plain stages.
function tracker(j) {
  const stages = ["Terms", "Issue", "Making", "Return", "Settle", "Paid"];
  const at = { terms_pending: 0, one_sided: 0, terms_signed: 1, issue_pending_signatures: 1, in_progress: 2,
    return_pending_signatures: 3, returned: 4, settle_pending_signatures: 4, settled: j.paid_ts || !(j.labour_paise > 0) ? 6 : 5 }[j.state] ?? 0;
  return `<ol class="tracker">${stages.map((s, i) => `<li class="${i < at ? "done" : i === at ? "now" : ""}"><span>${i < at ? "✓" : i + 1}</span>${s}</li>`).join("")}</ol>`;
}

async function doAction(j, a) {
  const id = j.job_id;
  if (a.do === "sign") {
    const r = await signed(`Sign ${a.type.toLowerCase()}`, "", pin => api("/api/sign", { body: { entry: a.entry, pin } }));
    if (r) { await loadMe(); router(); }
  } else if (a.do === "weigh") weighModal(j, a.item);
  else if (a.do === "issue") {
    const r = await signed("Book the issue", "Both readings agree. This creates the issue entry and the GST challan.", pin => api(`/api/jobs/${id}/issue`, { body: { pin } }));
    if (r) router();
  } else if (a.do === "milestone") {
    const done = new Set(j.milestones.map(m => m.step));
    modal(`<h2>Mark a step done</h2><div class="actions">${j.steps_all.filter(s => !done.has(s)).map(s => `<button class="secondary" data-s="${s}">${esc(STEP(s))}</button>`).join("")}</div>`, (m, close) => {
      m.querySelectorAll("[data-s]").forEach(b => b.onclick = async () => { await api(`/api/jobs/${id}/milestone`, { body: { step: b.dataset.s } }); close(); router(); });
    });
  } else if (a.do === "handoff") {
    modal(`<h2>Sub-karigar handover</h2><label>To / from</label><select id="sub">${j.subkarigars.map(s => `<option value="${s.id}">${esc(s.name)}</option>`).join("")}</select>
      ${j.subkarigars.length ? "" : `<p class="msg warn">Add your setter or polisher under People first.</p>`}
      <label>Direction</label><select id="dir"><option value="out">I hand over</option><option value="back">I take back</option></select>
      <label>Weight (grams)</label><input id="w" inputmode="decimal" class="big"><button class="block" id="ok" style="margin-top:1rem">Sign handover</button>`, (m, close) => {
      $("#ok", m).onclick = async () => {
        close();
        const r = await signed("Sign handover", "", pin => api(`/api/jobs/${id}/handoff`, { body: { sub: $("#sub", m).value, direction: $("#dir", m).value, gross_mg: Math.round(+$("#w", m).value * 1000), pin } }));
        if (r) { toast(`Waiting for ${r.waiting_for} to sign`); router(); }
      };
    });
  } else if (a.do === "receive") {
    const r = await signed("Book the return", "Piece and scrap readings agree.", pin => api(`/api/jobs/${id}/receive`, { body: { pin } }));
    if (r) router();
  } else if (a.do === "water") location.hash = `#/job/${id}/water`;
  else if (a.do === "settle") location.hash = `#/job/${id}/tula`;
  else if (a.do === "pay") payModal(j);
}

function weighModal(j, item) {
  const label = { issue: "gold being issued", return_piece: "finished piece (with stones)", scrap: "scrap (lal / cuttings)" }[item];
  modal(`<h2>Weigh the ${label}</h2>
    <p class="muted">Use your own scale. ${j.jeweller_name === ME.name ? j.karigar_name : j.jeweller_name} weighs separately; you'll see each other's reading only when both are in.</p>
    <label>Scale</label><select id="sc">${j.my_scales.map(s => `<option value="${s.id}">${esc(s.label)}</option>`).join("")}</select>
    <label>Weight</label><input id="w" class="big" placeholder="e.g. 12.345 g or 'barah point teen'" autocomplete="off">
    <div class="hint">Type grams, or say it: Hindi, Kannada or English words, tola and pavan work too.</div>
    <div class="row" style="margin-top:.6rem">${ME.speech ? `<button class="secondary" id="mic">🎤 Speak</button>` : ""}${ME.ai ? `<label class="btn secondary" style="margin:0">📷 Photo of display<input type="file" id="ph" accept="image/*" capture="environment" hidden></label>` : ""}</div>
    <div id="rb"></div><div class="row" style="margin-top:1rem"><button class="secondary block" id="c">${t("cancel")}</button><button class="block" id="ok">${t("next")}</button></div>`,
    (m, close) => {
      let method = "typed", pending = null;
      $("#c", m).onclick = close;
      const show = (r) => {
        pending = r.value_mg ?? r.mg;
        $("#rb", m).innerHTML = `<div class="msg info"><div style="font-size:1.6rem;font-weight:800" class="mono">${gmg(pending)} g</div>${esc(r.readback || "")}<br><b>Is this right?</b></div>`;
        $("#ok", m).textContent = t("confirm");
      };
      $("#w", m).oninput = () => { pending = null; $("#rb", m).innerHTML = ""; $("#ok", m).textContent = t("next"); };
      $("#ok", m).onclick = async () => {
        try {
          if (pending == null) {
            const v = $("#w", m).value.trim();
            const r = await api(`/api/jobs/${j.job_id}/capture`, { body: { item, scale_id: $("#sc", m).value, text: v, method, confirmed: false } });
            show(r);
          } else {
            const r = await api(`/api/jobs/${j.job_id}/capture`, { body: { item, scale_id: $("#sc", m).value, value_mg: pending, method, confirmed: true } });
            close();
            toast(r.state === "waiting" ? "Saved. Waiting for the other side." : r.state === "agree" ? "Both readings agree ✓" : "Readings differ: re-weigh together", 3500);
            router();
          }
        } catch (e) { $("#rb", m).innerHTML = errBox(e); }
      };
      const ph = $("#ph", m);
      ph && (ph.onchange = async () => {
        const fd = new FormData(); fd.append("file", ph.files[0]);
        $("#rb", m).innerHTML = loading();
        try { const r = await api("/api/scale-photo", { body: fd }); if (!r.mg) throw new Error(r.error || "could not read the display"); method = "photo"; $("#w", m).value = gmg(r.mg); show(r); }
        catch (e) { $("#rb", m).innerHTML = errBox(e); }
      });
      const mic = $("#mic", m);
      mic && (mic.onclick = async () => {
        try {
          const st = await navigator.mediaDevices.getUserMedia({ audio: true });
          const rec = new MediaRecorder(st); const chunks = [];
          rec.ondataavailable = e => chunks.push(e.data);
          rec.onstop = async () => {
            st.getTracks().forEach(x => x.stop());
            const fd = new FormData(); fd.append("file", new Blob(chunks, { type: "audio/webm" }), "w.webm"); fd.append("lang", ME.lang === "kn" ? "kn" : ME.lang === "hi" ? "hi" : "en");
            $("#rb", m).innerHTML = loading();
            try { const r = await api("/api/speech", { body: fd }); $("#w", m).value = r.transcript || ""; if (r.parsed && r.parsed.ok) { method = "voice"; show({ mg: r.parsed.mg, readback: r.readback }); } else throw new Error("Heard: " + (r.transcript || "nothing") + ". Please type it."); }
            catch (e) { $("#rb", m).innerHTML = errBox(e); }
          };
          rec.start(); mic.textContent = "⏹ Stop"; mic.onclick = () => rec.stop();
        } catch (e) { toast("Microphone not available"); }
      });
    });
}

async function payModal(j) {
  const u = await api(`/api/jobs/${j.job_id}/upi`);
  const due = u.amount_paise - u.already_paid_paise;
  const isJ = ME.party === j.jeweller;
  modal(`<h2>${isJ ? "Pay labour" : "Payment received"}</h2>
    <div class="kv"><span>Labour for this job</span><span>${rs(u.amount_paise)}</span><span>Already paid</span><span>${rs(u.already_paid_paise)}</span><span>To ${esc(u.vpa)}</span><span><b>${rs(due)}</b></span></div>
    ${isJ ? `<a class="btn block" style="margin-top:.8rem" href="${esc(u.link)}">Open UPI app to pay ${rs(due)}</a><p class="tiny">SonaSetu never holds money. After paying, enter the UTR from your UPI app.</p>` : ""}
    <label>Amount (Rs)</label><input id="a" inputmode="decimal" value="${(due / 100).toFixed(2)}"><label>UTR / reference</label><input id="u" placeholder="12-digit UPI reference">
    <button class="block" id="ok" style="margin-top:1rem">Record and sign</button>`, (m, close) => {
    $("#ok", m).onclick = async () => {
      close();
      const r = await signed("Sign payment", "", pin => api(`/api/jobs/${j.job_id}/payment`, { body: { amount_rs: +$("#a", m).value, utr: $("#u", m).value, pin } }));
      if (r) router();
    };
  });
}

// ------------------------------------------------------------------ Tula
route(/^#\/job\/([^/]+)\/tula$/, async (app, id) => {
  const [h, j] = await Promise.all([api(`/api/jobs/${id}/tula`), api(`/api/jobs/${id}`)]);
  const tl = h.tula;
  const verdictCls = { within_allowance: "good", within_noise: "good", over_allowance: "warn", review: "bad" }[tl.verdict] || "";
  const comp = tl.components;
  const settling = j.state === "returned";
  app.innerHTML = `<a href="#/job/${id}" class="tiny">‹ ${esc(j.design)}</a>
  <div class="card ${verdictCls}"><h1>🧮 Tula</h1><p style="font-size:1.08rem"><b>${esc(tl.verdict_text || tl.verdict)}</b></p>
    <ol style="padding-left:1.2rem;margin:.4rem 0">${h.explanation.map(l => `<li style="margin:.3rem 0">${esc(l)}</li>`).join("")}</ol></div>
  <div class="card"><h2>Where the fine gold went</h2><div id="sk" class="chart small"></div>
    <details><summary class="tiny">Show as a table</summary><table class="t">${h.sankey.map(x => `<tr><td>${esc(x.target)}</td><td class="n">${gfine(x.ug)} g</td></tr>`).join("")}</table></details></div>
  <div class="card"><h2>The numbers</h2><div class="kv">
    <span>Notebook gap (one scale, no corrections)</span><span>${gfine(tl.notebook_gap_ug)} g</span>
    <span>Scale bias found by Kaanta</span><span>${comp.scale_bias_ug >= 0 ? "+" : ""}${gfine(comp.scale_bias_ug)} g</span>
    <span>Real gap</span><span>${gfine(tl.physical_gap_ug)} g</span>
    <span>Dilution (purity below issue)</span><span>${gfine(comp.dilution_ug)} g</span>
    <span>Dust, recoverable from refiner</span><span>${gfine(comp.dust_ug)} g</span>
    <span>Process loss</span><span>${gfine(comp.process_loss_ug)} g</span>
    <span>Agreed allowance</span><span>${gfine(tl.allowance_ug)} g</span>
    <span><b>${tl.margin_ug >= 0 ? "Saved under allowance (karigar's)" : "Over allowance"}</b></span><span><b>${gfine(Math.abs(tl.margin_ug))} g</b></span>
  </div><div class="sep"></div>
    <p class="tiny">Data reconciliation: global test γ = ${tl.global_test.gamma} on ${tl.global_test.dof} degree(s) of freedom, p = ${tl.global_test.p_value}. ${tl.flagged_readings.length ? tl.flagged_readings.length + " reading(s) set aside as outliers." : "No reading was set aside."}
    ${tl.fairloss ? ` FairLoss: this job's process loss is <b>${esc(tl.fairloss.band)}</b> for this type of work (percentile ${tl.fairloss.percentile}; typical ${(tl.fairloss.expected * 100).toFixed(2)}% ± ${(tl.fairloss.sd * 100).toFixed(2)}%).` : ""}</p>
    <details><summary class="tiny">Every reading used</summary><table class="t"><tr><th>Item</th><th>Scale</th><th class="n">Raw</th><th class="n">Bias</th><th class="n">Corrected</th></tr>
      ${Object.entries(tl.items).flatMap(([k, it]) => (it.readings || []).map(r => `<tr><td>${esc(k)}</td><td>${esc(r.scale)}</td><td class="n">${gmg(r.raw_mg)}</td><td class="n">${(+r.bias_mg).toFixed(1)} mg</td><td class="n">${r.excluded ? "set aside" : gmg(r.corrected_mg)}</td></tr>`)).join("")}</table></details></div>
  <div class="card"><h2>Hisaab</h2><div class="kv"><span>Labour</span><span>${rs(h.labour_paise)}</span>
    ${h.job_balance_ug <= 0 ? `<span>Wastage saved (value at shop rate)</span><span>${rs(h.wastage_margin_paise)}</span>` : `<span>Karigar owes in metal</span><span>${gfine(h.job_balance_ug)} g</span>`}
    <span>Dust pending refiner</span><span>${gfine(h.dust_pending_ug)} g</span></div>
    <p class="tiny">Rate: Rs ${(h.rate.paise_per_g_fine / 100).toLocaleString("en-IN")}/g fine, ${esc(h.rate.source)}</p>
    ${h.fair_pay ? `<div class="msg ${h.fair_pay.below_benchmark ? "warn" : "info"}"><b>Only you see this:</b> this job paid about ${rs(h.fair_pay.per_hour_paise)} per hour of work (${h.fair_pay.hours_estimated} h at your pace). Benchmark ${rs(h.fair_pay.benchmark_per_hour_paise)}/h, ${esc(h.fair_pay.benchmark_source)}.</div>` : ""}
    ${settling ? `<label>How to settle</label><div class="actions">${(h.options.length ? h.options : [{ id: "carry", label: h.job_balance_ug < 0 ? "Keep the saved metal on my account with this shop" : "Close the job" }, ...(h.job_balance_ug < 0 ? [{ id: "pay_margin_cash", label: "Shop pays the saved metal in cash at the stated rate" }] : [])])
      .map(o => `<button class="secondary" data-o="${o.id}">${esc(o.label)}${o.value_paise ? " · " + rs(o.value_paise) : ""}</button>`).join("")}</div>
      ${h.job_balance_ug > 0 ? `<button class="ghost" id="neg">Not sure? Ask Panch for options both sides can accept</button>` : ""}` : `<p class="muted">State: ${esc(STATE_LABEL[j.state] || j.state)}</p>`}
  </div>`;
  // The finished piece is ~95% of the gold, so a flow diagram squashes everything else.
  // Show the piece as a headline and chart only the rest, one bar per destination.
  const piece = h.sankey.find(x => x.target === "Finished piece");
  const rest = h.sankey.filter(x => x.target !== "Finished piece" && x.ug > 0);
  const issued = h.sankey.reduce((a, x) => a + Math.max(x.ug, 0), 0);
  $("#sk").insertAdjacentHTML("beforebegin", `<p><span class="mono" style="font-size:1.4rem;font-weight:800">${gfine(piece ? piece.ug : 0)} g</span> of ${gfine(issued)} g fine is in the finished piece. The rest went here:</p>`);
  const ink2 = cssVar("--ink-2"), line = cssVar("--line"), bar = cssVar("--gold");
  $("#sk").style.height = (60 + rest.length * 46) + "px";
  chart($("#sk"), {
    grid: { left: 150, right: 70, top: 6, bottom: 6 },
    tooltip: { trigger: "item", formatter: p => `${p.name}: ${p.value.toFixed(3)} g fine` },
    xAxis: { type: "value", show: false },
    yAxis: { type: "category", inverse: true, data: rest.map(x => x.target), axisTick: { show: false }, axisLine: { lineStyle: { color: line } }, axisLabel: { color: ink2, fontSize: 12 } },
    series: [{ type: "bar", barWidth: 18, data: rest.map(x => x.ug / 1e6), itemStyle: { color: bar, borderRadius: [0, 4, 4, 0] },
      label: { show: true, position: "right", color: ink2, formatter: p => p.value.toFixed(3) + " g" } }]
  });
  app.querySelectorAll("[data-o]").forEach(b => b.onclick = async () => {
    const r = await signed("Sign the settlement", esc(b.textContent), pin => api(`/api/jobs/${id}/settle`, { body: { option: b.dataset.o, pin } }));
    if (r) location.hash = `#/job/${id}`;
  });
  $("#neg") && ($("#neg").onclick = async () => { try { await api(`/api/jobs/${id}/negotiate`, { body: { trigger: "over_allowance" } }); location.hash = "#/negotiations"; } catch (e) { toast(e.message); } });
});

// ------------------------------------------------------------------ water test
route(/^#\/job\/([^/]+)\/water$/, async (app, id) => {
  const j = await api(`/api/jobs/${id}`);
  app.innerHTML = `<a href="#/job/${id}" class="tiny">‹ ${esc(j.design)}</a>
  <div class="card"><h1>💧 ${t("water")} (Paani Pariksha)</h1>
    <p class="muted">Weigh the piece in air, then the weight shown when it hangs fully in water on a thread (or the rise in a cup of water on the scale). Density tells you if the purity is plausible. It is a screen: it can ask for an assay, never change a balance.</p>
    <label>Stage</label><select id="stg"><option value="return">On return</option><option value="issue">At issue (to compare later)</option></select>
    <label>How was it made?</label><select id="proc"><option value="mixed">Mixed / not sure</option><option value="wire">Wire / sheet work</option><option value="cast">Cast</option><option value="chain">Machine chain</option></select>
    <div class="grid2"><div><label>Water temperature °C</label><input id="tc" inputmode="decimal" value="27"></div><div><label>Scale step (mg)</label><input id="res" inputmode="decimal" value="1"></div></div>
    <h3 style="margin-top:1rem">Dips (repeat 3 times for a better answer)</h3><div id="dips"></div><button class="ghost" id="add">＋ Add a dip</button>
    <details style="margin-top:.6rem"><summary>Calibrate with a reference piece (recommended)</summary>
      <p class="tiny">Weigh a hallmarked piece of known purity the same way. This cancels thread, bubbles and scale bias.</p>
      <div class="grid3"><div><label>Ref purity (ppt)</label><input id="rp" inputmode="numeric" value="916"></div><div><label>Ref in air (g)</label><input id="ra" inputmode="decimal"></div><div><label>Ref displaced (g)</label><input id="rd" inputmode="decimal"></div></div></details>
    <label class="row" style="margin-top:.6rem"><input type="checkbox" id="st" style="width:auto;min-height:0" ${j.stones && j.stones.mg ? "checked" : ""}> Has stones or enamel</label>
    <label class="row"><input type="checkbox" id="ho" style="width:auto;min-height:0"> Hollow piece</label>
    <button class="block" id="go" style="margin-top:1rem">Check</button><div id="out"></div></div>`;
  const dips = $("#dips");
  const addDip = () => { const d = document.createElement("div"); d.className = "grid2"; d.innerHTML = `<div><label>In air (g)</label><input class="air" inputmode="decimal"></div><div><label>Displaced water (g)</label><input class="dis" inputmode="decimal"></div>`; dips.appendChild(d); };
  addDip(); $("#add").onclick = addDip;
  $("#go").onclick = async () => {
    const ds = [...dips.children].map(d => ({ air_mg: Math.round(+$(".air", d).value * 1000), displaced_mg: Math.round(+$(".dis", d).value * 1000) })).filter(d => d.air_mg > 0 && d.displaced_mg > 0);
    const ref = $("#ra").value ? { ppt: +$("#rp").value, air_mg: Math.round(+$("#ra").value * 1000), displaced_mg: Math.round(+$("#rd").value * 1000) } : null;
    try {
      const r = await api(`/api/jobs/${id}/water`, { body: { dips: ds, process: $("#proc").value, temp_c: +$("#tc").value, resolution_mg: +$("#res").value, reference: ref, stage: $("#stg").value, has_stones: $("#st").checked, hollow: $("#ho").checked } });
      const cls = { consistent: "ok", request_assay: "warn", not_applicable: "info" }[r.verdict] || "info";
      $("#out").innerHTML = `<div class="msg ${cls}" style="margin-top:1rem"><b>${esc(r.verdict.replace("_", " "))}</b>: ${esc(r.message)}
        ${r.density ? `<div class="kv" style="margin-top:.5rem"><span>Density</span><span>${r.density} ± ${r.density_sd} g/cm³</span><span>Expected for ${r.claimed_ppt}</span><span>${(r.expected_band_for_claim || []).join(" – ")}</span><span>Purity range this fits</span><span>${(r.consistent_ppt_range || []).join(" – ")} ppt</span></div>` : ""}
        <p class="tiny">${esc(r.calibration || "")} ${esc(r.rule || "")}</p></div>`;
    } catch (e) { $("#out").innerHTML = errBox(e); }
  };
});

// ------------------------------------------------------------------ negotiations
route(/^#\/negotiations$/, async app => {
  const r = await api("/api/negotiations");
  const me = ME.role === "jeweller" ? "jeweller" : "karigar";
  app.innerHTML = `<h1>🤝 ${t("negotiations")}</h1>
  <p class="muted">When a deadline is at risk or a settlement is over the allowance, Saathi (for the karigar) and Munim (for the shop) each score options in a fixed format. Panch keeps only options both can accept and ranks them by joint benefit. You each pick privately; it is agreed only if you pick the same one.</p>
  ${r.negotiations.map(n => `<div class="card ${n.state === "agreed" ? "good" : ""}">
    <div class="row between"><h2>${esc(n.design || n.job_id)}</h2><span class="state ${n.state === "agreed" ? "settled" : "returned"}">${esc(n.state.replace("_", " "))}</span></div>
    <p class="muted">${esc(n.trigger === "deadline_risk" ? `Due ${n.due}. Chance of missing it: ${pct(n.context.chance_of_missing)}.` : "Settlement is over the agreed allowance.")} Between ${esc(n.jeweller_name)} and ${esc(n.karigar_name)}.</p>
    ${n.options.map(o => `<div class="opt ${n.my_choice === o.id ? "chosen" : ""} ${n.agreed_option === o.id ? "chosen" : ""}">
      <b>${esc(o.label)}</b>
      <div class="scorebar"><span>For karigar</span><div class="bar"><span style="width:${Math.round(n.scores[o.id].karigar * 100)}%;background:var(--series-1)"></span></div><span class="mono">${Math.round(n.scores[o.id].karigar * 100)}</span></div>
      <div class="scorebar"><span>For shop</span><div class="bar"><span style="width:${Math.round(n.scores[o.id].jeweller * 100)}%;background:var(--series-2)"></span></div><span class="mono">${Math.round(n.scores[o.id].jeweller * 100)}</span></div>
      ${n.state === "awaiting_choices" ? `<button class="${n.my_choice === o.id ? "" : "secondary"} block" style="margin-top:.5rem" data-n="${n.id}" data-o="${o.id}">${n.my_choice === o.id ? "✓ Your choice" : "Choose this"}</button>` : ""}
    </div>`).join("")}
    ${n.state === "awaiting_choices" ? `<p class="tiny">${n.other_chose ? "The other side has chosen (you'll see what only if it matches)." : "Waiting for both sides."}</p>` : ""}
    <details><summary class="tiny">How the agents got here</summary><ul class="tiny">${n.transcript.map(x => `<li><b>${esc(x.from)}</b>: ${esc(x.text)}</li>`).join("")}</ul>
      ${n.blocked && n.blocked.length ? `<p class="tiny">${n.blocked.length} offer(s) blocked by the data wall.</p>` : ""}</details>
  </div>`).join("") || `<div class="card muted">No negotiations yet. They open automatically when a deadline is at risk.</div>`}`;
  app.querySelectorAll("[data-n]").forEach(b => b.onclick = async () => {
    try { const x = await api(`/api/negotiations/${b.dataset.n}/choose`, { body: { option: b.dataset.o } }); toast(x.state === "agreed" ? "Agreed! The job is updated." : "Choice saved"); router(); }
    catch (e) { toast(e.message); }
  });
});

// ------------------------------------------------------------------ agents chat
route(/^#\/agent(?:\/panch\/([^/]+))?$/, async (app, jobId) => {
  const agent = jobId ? "panch" : ME.role === "karigar" ? "saathi" : ME.role === "jeweller" ? "munim" : null;
  if (!agent) { app.innerHTML = `<div class="card">No agent for this role.</div>`; return; }
  const intro = {
    saathi: "I work only for you. I can tell you what each jeweller owes you, whether you can take more work, and explain any settlement. I never share your other shops' work.",
    munim: "I work only for your shop. Ask about gold out, scale alerts, GST deadlines or a job. I see each karigar's busy level, never their work for other shops.",
    panch: "I am neutral. I see only what both of you signed for this job and propose checks. I flag numbers, never people."
  }[agent];
  const sugg = { saathi: ["How much do jewellers owe me?", "Am I too busy for a new job?"], munim: ["How much gold is out?", "Any scale or GST alerts?"], panch: ["Explain this job's numbers", "What should we check?"] }[agent];
  const hist = [];
  app.innerHTML = `${jobId ? `<a class="tiny" href="#/job/${jobId}">‹ job</a>` : ""}<h1>${{ saathi: "🤝 Saathi", munim: "📒 Munim", panch: "⚖️ Panch" }[agent]}</h1>
    <div class="chat" id="ch"><div class="bubble ai">${esc(intro)}</div></div>
    <div class="row wrap" id="sg">${sugg.map(s => `<button class="secondary" style="min-height:36px;padding:.3rem .7rem;font-weight:500">${esc(s)}</button>`).join("")}</div>
    <div class="row" style="margin-top:.6rem"><input id="q" placeholder="Type in any language"><button id="send">${t("ask")}</button></div>
    <p class="tiny">Agents can't sign anything. Anything that moves gold or money comes to you to sign.</p>`;
  const send = async (msg) => {
    if (!msg) return;
    $("#ch").insertAdjacentHTML("beforeend", `<div class="bubble me">${esc(msg)}</div><div class="bubble ai" id="wait"><span class="spin"></span></div>`);
    $("#q").value = "";
    try {
      const r = await api(`/api/agents/${agent}/chat`, { body: { message: msg, history: hist, job_id: jobId || null } });
      $("#wait").outerHTML = `<div class="bubble ai">${esc(r.reply)}${r.tool_calls && r.tool_calls.length ? `<div class="tools">used: ${esc(r.tool_calls.map(x => x.tool).join(", "))}${r.mode === "offline" ? " · offline mode" : ""}</div>` : ""}</div>`;
      hist.push({ role: "user", content: msg }, { role: "assistant", content: r.reply });
    } catch (e) { $("#wait").outerHTML = `<div class="bubble ai">${esc(e.message)}</div>`; }
  };
  $("#send").onclick = () => send($("#q").value.trim());
  $("#q").onkeydown = e => { if (e.key === "Enter") send($("#q").value.trim()); };
  $("#sg").querySelectorAll("button").forEach(b => b.onclick = () => send(b.textContent));
});

// ------------------------------------------------------------------ more
route(/^#\/more$/, async app => {
  const r = ME.role;
  const items = [
    ["#/negotiations", "🤝", t("negotiations")],
    r === "karigar" && ["#/credit", "📜", `${t("credit")} & ${t("passport")}`],
    r === "jeweller" && ["#/gst", "🧾", t("gst")],
    ["#/contacts", "👥", t("contacts")],
    ["#/kaanta", "⚖️", t("scales")],
    (r === "karigar" || r === "refiner" || r === "jeweller") && ["#/lots", "⚗️", t("lots")],
    ["#/ledger", "🔗", t("ledger")],
    ["#/profile", "👤", t("profile")],
    ["#/guide", "📘", t("guide")],
  ].filter(Boolean);
  app.innerHTML = `<h1>${t("more")}</h1><div class="card"><ul class="list">${items.map(([h, ic, l]) => `<li><a class="item row between" href="${h}"><span>${ic} ${esc(l)}</span><span class="chev"></span></a></li>`).join("")}</ul></div>
    <div class="grid2">${ME.world === "demo" ? `<button class="secondary" id="reset">Reset sample data</button>` : ""}<button class="secondary" id="out">${t("logout")}</button></div>`;
  $("#out").onclick = async () => { await api("/api/logout", { body: {} }); ME = null; renderTop(); renderNav(); location.hash = "#/"; };
  $("#reset") && ($("#reset").onclick = async () => { $("#reset").disabled = true; $("#reset").innerHTML = `<span class="spin"></span> Rebuilding…`; try { await api("/api/demo/reset", { body: {} }); toast("Sample data reset"); } catch (e) { toast(e.message); } await loadMe(); router(); });
});

route(/^#\/profile$/, async app => {
  app.innerHTML = `<div class="card"><h1>${t("profile")}</h1>
    <label>Name</label><input id="nm" value="${esc(ME.name)}">
    <label>${t("lang")}</label><select id="lang">${[["en", "English"], ["hi", "हिन्दी"], ["kn", "ಕನ್ನಡ"]].map(([v, l]) => `<option value="${v}" ${ME.lang === v ? "selected" : ""}>${l}</option>`).join("")}</select>
    ${ME.role !== "jeweller" ? `<label>UPI ID</label><input id="upi" value="${esc(ME.meta.upi || "")}">` : ""}
    ${ME.world === "live" ? `<label>New PIN (optional)</label><input id="np" type="password" inputmode="numeric" maxlength="6">` : ""}
    <button class="block" id="go" style="margin-top:1rem">Save</button>
    <div class="sep"></div><h3>My scales</h3><ul class="list">${ME.scales.map(s => `<li>${esc(s.label)} <span class="tiny">${esc(s.id)} · ${s.resolution_mg} mg step</span></li>`).join("")}</ul></div>`;
  $("#go").onclick = async () => {
    const r = await signed("Confirm with PIN", "", pin => api("/api/profile", { body: { name: $("#nm").value, lang: $("#lang").value, upi: $("#upi")?.value ?? null, new_pin: $("#np")?.value || null, pin } }));
    if (r) { await loadMe(); router(); }
  };
});

// ------------------------------------------------------------------ contacts
route(/^#\/contacts$/, async app => {
  const c = await api("/api/contacts");
  const roleOpts = ME.role === "jeweller" ? [["karigar", "Karigar"]] : ME.role === "karigar" ? [["jeweller", "Jeweller"], ["subkarigar", "Sub-karigar (setter, polisher)"], ["refiner", "Refiner"]] : [["karigar", "Karigar"]];
  app.innerHTML = `<h1>👥 ${t("contacts")}</h1>
  <div class="card"><h2>Add someone</h2>
    <label>Role</label><select id="rl">${roleOpts.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select>
    <label>Name</label><input id="nm"><label>Mobile number</label><input id="ph" inputmode="tel">
    <button class="block" id="go" style="margin-top:.8rem">Add and invite</button><div id="m"></div></div>
  <div class="card"><ul class="list">${c.contacts.map(p => `<li class="row between"><span><b>${esc(p.name)}</b><br><span class="tiny">${esc(p.role)} · ••${esc(p.phone_last4)}</span></span>
    <span>${p.on_sonasetu ? `<span class="state settled">on SonaSetu</span>` : `<span class="state">invited</span>`} ${ME.role === "jeweller" && p.role === "karigar" ? `<a class="tiny" href="#/karigar/${p.id}">card</a>` : ""}</span></li>`).join("") || "<li class='muted'>No one yet.</li>"}</ul></div>`;
  $("#go").onclick = async () => {
    try {
      const r = await api("/api/contacts", { body: { role: $("#rl").value, name: $("#nm").value, phone: $("#ph").value } });
      $("#m").innerHTML = r.already_on_sonasetu ? `<div class="msg ok">${esc(r.name)} is already on SonaSetu and is now in your people.</div>`
        : `<div class="msg ok">Added. Send them this invite so they set their own PIN:<br><a class="btn block" style="margin-top:.5rem" href="${esc(r.whatsapp)}" target="_blank">Send on WhatsApp</a>
           <input readonly value="${esc(r.invite_url)}" style="margin-top:.5rem" onclick="this.select()"></div>`;
    } catch (e) { $("#m").innerHTML = errBox(e); }
  };
});

// ------------------------------------------------------------------ karigar card (jeweller view)
route(/^#\/karigar\/([^/]+)$/, async (app, kid) => {
  const k = await api(`/api/karigar/${kid}`);
  const c = k.credit, f = c.formula;
  app.innerHTML = `<a class="tiny" href="#/home">‹ ${t("shop")}</a><h1>${esc(c.name)}</h1>
  <div class="grid3" style="margin-bottom:.9rem"><div class="stat"><div class="v">${gfine(c.gold_out_ug)} g</div><div class="l">With them now</div></div>
    <div class="stat"><div class="v">${gfine(c.suggested_exposure_ug)} g</div><div class="l">Suggested limit</div></div>
    <div class="stat"><div class="v">${esc(k.busy.level)}</div><div class="l">${t("busy")}</div></div></div>
  <div class="card"><h2>Why this limit</h2><p class="mono">${gfine(f.base_ug)} g base + ${f.multiplier} × ${gfine(f.avg_monthly_returned_ug)} g returned per month × ${pct(f.on_time_rate)} on time × ${pct(f.within_allowance_rate)} within allowance, capped at ${gfine(f.cap_ug)} g</p>
    <p class="tiny">Based on ${esc(c.record_scope)}. ${k.record_shared ? "" : "The karigar can share their full record with you from the app to raise this."} ${esc(c.note)}</p>
    ${Object.keys(c.ageing).length ? `<h3>Ageing of gold with them</h3><div class="kv">${Object.entries(c.ageing).map(([b, v]) => `<span>${esc(b)}</span><span>${gfine(v)} g</span>`).join("")}</div>` : ""}</div>
  <div class="card ${k.fairloss.needs_review ? "warn" : ""}"><h2>Loss pattern (FairLoss)</h2>
    <p>${k.fairloss.needs_review ? `Losses have run above the norm for this type of work since <b>${esc(k.fairloss.since)}</b>. This is a sustained pattern across jobs, not one job. Suggested: re-weigh open work together and assay this month's dust.` : "Losses are within the normal band for his types of work."}</p>
    <p class="tiny">${k.fairloss.jobs} jobs · average ${k.fairloss.mean_z} standard deviations from the norm · CUSUM ${k.fairloss.cusum} (alarm above 4)</p></div>
  <div class="card"><h2>Jobs with your shop</h2><ul class="list">${k.jobs.slice().reverse().slice(0, 20).map(j => `<li><a class="item row between" href="#/job/${j.job_id}"><span>${esc(j.design)}<br><span class="tiny">${esc(j.due)}</span></span>${stateTag(j.state)}</a></li>`).join("")}</ul></div>`;
});

// ------------------------------------------------------------------ credit and passport
route(/^#\/credit$/, async app => {
  const [c, ct] = await Promise.all([api("/api/credit"), api("/api/contacts")]);
  const r = c.record, f = c.formula;
  const claims = [["jobs_closed_180d", "Jobs closed", r.jobs_closed_180d], ["on_time_rate", "On time", pct(r.on_time_rate)], ["within_allowance_rate", "Within allowance", pct(r.within_allowance_rate)],
    ["disputes", "Disputes", r.disputes], ["digital_payments", "Digital payments", r.digital_payments], ["fine_returned_180d_ug", "Fine gold returned", gfine(r.fine_returned_180d_ug) + " g"], ["by_category", "Work by type", Object.entries(r.by_category).map(([a, n]) => `${CAT[a] || a} ${n}`).join(", ")]];
  app.innerHTML = `<h1>📜 ${t("credit")}</h1>
  <div class="card gold"><div class="grid2"><div class="stat"><div class="v">${gfine(c.suggested_exposure_ug)} g</div><div class="l">Gold a shop can safely trust you with</div></div><div class="stat"><div class="v">${gfine(c.headroom_ug)} g</div><div class="l">Room for more work now</div></div></div>
    <p class="mono" style="margin-top:.7rem">${gfine(f.base_ug)} g + ${f.multiplier} × ${gfine(f.avg_monthly_returned_ug)} g/month × ${pct(f.on_time_rate)} × ${pct(f.within_allowance_rate)}</p>
    <p class="tiny">From signed facts only. Every number here is something you and a jeweller both signed. No hidden score, no blacklist.</p></div>
  <div class="card"><h2>Your record (180 days)</h2><div class="kv">${claims.map(([, l, v]) => `<span>${esc(l)}</span><span>${esc(v)}</span>`).join("")}</div></div>
  <div class="card"><h2>Make a Sona Patra</h2><p class="muted">A signed card you can show any jeweller, bank or NBFC. You choose what it says; it expires.</p>
    ${claims.map(([k, l]) => `<label class="row" style="font-weight:500"><input type="checkbox" value="${k}" class="cl" style="width:auto;min-height:0" ${["jobs_closed_180d", "on_time_rate", "within_allowance_rate"].includes(k) ? "checked" : ""}> ${esc(l)}</label>`).join("")}
    <label>Valid for</label><select id="days"><option value="7">7 days</option><option value="30" selected>30 days</option><option value="90">90 days</option></select>
    <button class="block" id="mk" style="margin-top:.8rem">Create Sona Patra</button><div id="pp"></div></div>
  <div class="card"><h2>Share my full record with a jeweller</h2><p class="muted">Lets one shop see your record across all shops (never the shops' names or jobs), so they can offer a higher limit.</p>
    <select id="to">${ct.contacts.filter(p => p.role === "jeweller").map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select>
    <button class="secondary block" id="share" style="margin-top:.6rem">Share for 30 days</button></div>`;
  $("#mk").onclick = async () => {
    const cl = [...app.querySelectorAll(".cl:checked")].map(x => x.value);
    const p = await api("/api/passport", { body: { claims: cl, days: +$("#days").value } });
    let qr = "";
    if (window.qrcode) { const q = qrcode(0, "L"); q.addData(p.verify_url); q.make(); qr = `<div class="qr">${q.createSvgTag({ cellSize: 3, margin: 0 })}</div>`; }
    $("#pp").innerHTML = `<div class="msg ok center" style="margin-top:.8rem">${qr}<p>Anyone can scan this to check it is genuine.</p>
      <a class="btn block" href="https://wa.me/?text=${encodeURIComponent("My SonaSetu Sona Patra: " + p.verify_url)}" target="_blank">Share on WhatsApp</a>
      <a href="${esc(p.verify_url)}" target="_blank" class="tiny">Open verification page</a></div>`;
  };
  $("#share").onclick = async () => { try { await api("/api/consent", { body: { to: $("#to").value, scope: ["record"], days: 30 } }); toast("Shared for 30 days"); } catch (e) { toast(e.message); } };
});

// ------------------------------------------------------------------ Kaanta
route(/^#\/kaanta$/, async app => {
  const k = await api("/api/kaanta");
  app.innerHTML = `<h1>⚖️ ${t("scales")}</h1><p class="muted">${esc(k.how)}</p>
    ${k.scales.map((s, i) => `<div class="card ${s.alert ? "bad" : ""}"><div class="row between"><h2>${esc(s.label || s.scale)}</h2><span class="tiny">${esc(s.owner_name)}</span></div>
      <p>${s.alert ? `<b>${esc(s.message)}</b>` : `Within tolerance. Estimated bias ${s.bias_mg >= 0 ? "+" : ""}${s.bias_mg} mg ± ${s.sd_mg}.`}</p>
      <div class="chart small" id="kc${i}"></div>
      <p class="tiny">Blue line: estimated bias, shaded: uncertainty, dashed: tolerance ±${s.tolerance_mg} mg · ${s.observations} paired observations</p>
      ${s.mine ? `<button class="secondary" data-check="${esc(s.scale)}">Check with a known weight</button>` : ""}</div>`).join("")}
    <div class="card"><h2>Add a scale</h2><label>Name</label><input id="nl" placeholder="e.g. Pocket scale"><label>Smallest step</label><select id="nr"><option value="1">1 mg (0.001 g)</option><option value="10" selected>10 mg (0.01 g)</option><option value="100">100 mg (0.1 g)</option></select>
      <button class="block" id="add" style="margin-top:.7rem">Add</button></div>`;
  k.scales.forEach((s, i) => {
    const ser = s.series || [];
    if (!ser.length) { $(`#kc${i}`).innerHTML = `<p class="tiny">No observations yet. Weigh a job with someone on a different scale, or use a check weight.</p>`; return; }
    const blue = cssVar("--series-1"), ink2 = cssVar("--ink-2"), line = cssVar("--line");
    // keep the early, uncertain days from flattening the line: scale to the bias and tolerance
    const lim = Math.ceil(Math.max(2 * s.tolerance_mg, ...ser.map(x => Math.abs(x.bias_mg) + 5)) / 10) * 10;
    chart($(`#kc${i}`), {
      grid: { left: 40, right: 12, top: 12, bottom: 28 },
      tooltip: { trigger: "axis", formatter: p => `${p[0].axisValue}<br>bias ${(+p.find(x => x.seriesName === "bias").value[1]).toFixed(1)} mg` },
      xAxis: { type: "category", data: ser.map(x => x.day), axisLabel: { color: ink2, fontSize: 10 }, axisLine: { lineStyle: { color: line } } },
      yAxis: { type: "value", name: "mg", nameTextStyle: { color: ink2 }, axisLabel: { color: ink2 }, splitLine: { lineStyle: { color: line } },
        min: -lim, max: lim },
      series: [
        { name: "low", type: "line", data: ser.map(x => [x.day, x.bias_mg - 2 * x.sd_mg]), lineStyle: { opacity: 0 }, stack: "band", symbol: "none" },
        { name: "band", type: "line", data: ser.map(x => [x.day, 4 * x.sd_mg]), lineStyle: { opacity: 0 }, areaStyle: { color: blue, opacity: .15 }, stack: "band", symbol: "none" },
        { name: "bias", type: "line", data: ser.map(x => [x.day, x.bias_mg]), lineStyle: { width: 2, color: blue }, itemStyle: { color: blue }, symbol: "none",
          markLine: { silent: true, symbol: "none", lineStyle: { color: ink2, type: "dashed" }, label: { show: false }, data: [{ yAxis: s.tolerance_mg }, { yAxis: -s.tolerance_mg }] } }
      ]
    });
  });
  app.querySelectorAll("[data-check]").forEach(b => b.onclick = () => modal(`<h2>Check weight</h2><p class="muted">Put a certified weight (e.g. a 10 g or 50 g test weight) on the scale.</p>
    <label>True weight (g)</label><input id="rf" inputmode="decimal" value="10.000"><label>Scale shows (g)</label><input id="rd" inputmode="decimal" class="big">
    <button class="block" id="ok" style="margin-top:1rem">Save</button>`, (m, close) => {
    $("#ok", m).onclick = async () => { try { const r = await api(`/api/scales/${b.dataset.check}/check`, { body: { ref_mg: Math.round(+$("#rf", m).value * 1000), reading_mg: Math.round(+$("#rd", m).value * 1000) } }); close(); toast(`Bias now ${r.bias_mg} ± ${r.sd_mg} mg`); router(); } catch (e) { toast(e.message); } };
  }));
  $("#add").onclick = async () => { try { await api("/api/scales", { body: { label: $("#nl").value, resolution_mg: +$("#nr").value } }); await loadMe(); router(); } catch (e) { toast(e.message); } };
});

// ------------------------------------------------------------------ dust lots
route(/^#\/lots$/, async app => {
  const r = await api("/api/lots");
  const ct = ME.role === "karigar" ? await api("/api/contacts") : { contacts: [] };
  const refiners = ct.contacts.filter(p => p.role === "refiner");
  app.innerHTML = `<h1>⚗️ ${t("lots")}</h1><p class="muted">Dust and polishing water (lal) hold real gold. The karigar sends a month's lot to a refiner; the refiner's assay is shared back to each jeweller in proportion to what Tula estimated for each job.</p>
  ${ME.role === "karigar" ? `<div class="card"><h2>Send a new lot</h2>${r.eligible_jobs.length ? `
    ${r.eligible_jobs.map(j => `<label class="row" style="font-weight:500"><input type="checkbox" class="lj" value="${j.job_id}" checked style="width:auto;min-height:0"> ${esc(j.design)} · ${esc(j.jeweller)} · est. ${j.dust_g} g</label>`).join("")}
    <label>Total lot weight (g)</label><input id="gw" inputmode="decimal"><label>Refiner</label><select id="rf">${refiners.map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select>
    ${refiners.length ? "" : `<p class="msg warn">Add your refiner under People first.</p>`}
    <button class="block" id="mk" style="margin-top:.7rem">Create lot</button>` : `<p class="muted">No settled jobs with dust waiting.</p>`}</div>` : ""}
  ${r.lots.slice().reverse().map(l => `<div class="card"><div class="row between"><h2>${esc(l.lot_id)}</h2><span class="state ${l.state === "allocated" ? "settled" : "returned"}">${esc(l.state.replace("_", " "))}</span></div>
    <p class="muted">${esc(l.karigar_name)} → ${esc(l.refiner_name)} · ${gmg(l.gross_mg)} g · ${l.jobs.length} jobs</p>
    ${l.allocation ? `<table class="t"><tr><th>Job</th><th class="n">Estimated</th><th class="n">Credited</th></tr>${l.allocation.allocations.map((a, i) => `<tr><td>${esc(a.job)}</td><td class="n">${gfine(l.estimates[i].estimate_ug)}</td><td class="n">${gfine(a.credit_ug)}</td></tr>`).join("")}</table>
      <p class="tiny">Recovered ${gfine(l.recovered_ug)} g fine; refiner charges ${rs(l.charges_paise)}.</p>` : ""}
    ${ME.role === "refiner" && l.state === "with_refiner" ? `<label>Recovered fine gold (g)</label><input class="rg" inputmode="decimal"><label>Charges (Rs)</label><input class="rc" inputmode="decimal" value="0"><button class="block" data-assay="${l.lot_id}" style="margin-top:.6rem">Submit assay</button>` : ""}
    ${ME.role === "karigar" && l.state === "assayed" ? `<button class="block" data-alloc="${l.lot_id}">Propose allocation and sign</button>` : ""}
  </div>`).join("")}`;
  $("#mk") && ($("#mk").onclick = async () => {
    try { await api("/api/lots", { body: { jobs: [...app.querySelectorAll(".lj:checked")].map(x => x.value), gross_mg: Math.round(+$("#gw").value * 1000), refiner: $("#rf").value } }); router(); } catch (e) { toast(e.message); }
  });
  app.querySelectorAll("[data-assay]").forEach(b => b.onclick = async () => {
    const card = b.closest(".card");
    try { await api(`/api/lots/${b.dataset.assay}/assay`, { body: { recovered_g_fine: +$(".rg", card).value, charges_rs: +$(".rc", card).value } }); router(); } catch (e) { toast(e.message); }
  });
  app.querySelectorAll("[data-alloc]").forEach(b => b.onclick = async () => { const r = await signed("Sign allocation", "", pin => api(`/api/lots/${b.dataset.alloc}/allocate`, { body: { pin } })); if (r) router(); });
});

// ------------------------------------------------------------------ GST
route(/^#\/gst$/, async app => {
  const r = await api("/api/gst/register");
  app.innerHTML = `<h1>🧾 ${t("gst")}</h1><p class="muted">${esc(r.note)}</p>
    <a class="btn secondary" href="/api/gst/itc04.csv">Download ITC-04 data (CSV)</a>
    <div class="card" style="margin-top:.9rem"><div class="scroll"><table class="t"><tr><th>Challan</th><th>Karigar</th><th class="n">Gross g</th><th>Status</th><th class="n">Days left</th></tr>
    ${r.rows.slice().reverse().slice(0, 150).map(x => `<tr><td><a href="/api/jobs/${x.job}/challan" target="_blank">${esc(x.challan)}</a><br><span class="tiny">${esc(x.date.slice(0, 10))}</span></td><td>${esc(x.karigar)}</td><td class="n">${gmg(x.gross_mg)}</td>
      <td>${esc(x.status)}</td><td class="n" style="${x.alert ? "color:var(--bad);font-weight:700" : ""}">${x.status === "with job worker" ? x.days_left : "–"}</td></tr>`).join("")}</table></div>
    <p class="tiny">${r.total} challans in total.</p></div>`;
});

// ------------------------------------------------------------------ ledger and receipts
route(/^#\/ledger$/, async app => {
  const [v, m] = await Promise.all([api("/api/ledger/verify"), api("/api/ledger/mine")]);
  app.innerHTML = `<h1>🔗 ${t("ledger")}</h1>
  <div class="card ${v.ok ? "good" : "bad"}"><h2>${v.ok ? "✓ Chain verified" : "✗ Chain broken"}</h2><p>${v.entries} entries, each linked to the one before by SHA-256 and signed with Ed25519 keys. Head: <span class="mono">${esc(v.head.slice(0, 20))}…</span></p>
    <p class="tiny">Anything that moves gold or money needs two human signatures and must balance to zero. Agents can't sign.</p></div>
  <div class="card"><h2>My entries</h2><ul class="list">${m.entries.map(e => `<li><a class="item" href="#/receipt/${e.id}"><div class="row between"><span><b>${esc(e.type)}</b> <span class="tiny">#${e.seq} · ${esc(e.ts.slice(0, 16).replace("T", " "))}</span><br><small>${esc(e.summary)}</small></span><span class="tiny">${esc(e.status)}</span></div></a></li>`).join("")}</ul></div>`;
});

route(/^#\/receipt\/([^/]+)$/, async (app, id) => {
  const r = await api(`/api/receipt/${id}`);
  app.innerHTML = `<div class="card"><h1>Receipt</h1><p><b>${esc(r.summary)}</b></p><pre style="white-space:pre-wrap;font-size:.75rem;overflow:auto">${esc(JSON.stringify(r, null, 1))}</pre></div>`;
});

// ------------------------------------------------------------------ metrics (public)
route(/^#\/metrics$/, async app => {
  const m = await api("/api/metrics");
  const row = (l, v, cls = "") => `<span>${esc(l)}</span><span class="${cls}">${esc(v)}</span>`;
  app.innerHTML = `<h1>📊 How well does it work?</h1>
  <p class="muted">The demo world is a six-month simulation with faults planted on purpose. These numbers compare what SonaSetu concluded from signed data with what the simulator actually did. They are recomputed every time the demo is rebuilt.</p>
  <div class="card"><h2>⚖️ Drifting scale (Kaanta)</h2><p class="tiny">${esc(m.kaanta.planted)}</p><div class="kv">
    ${row("Detected", m.kaanta.detected ? "yes" : "no")}${row("Estimated bias", m.kaanta.estimated_bias_mg + " mg")}${row("Days from drift start to alert", m.kaanta.days_from_drift_onset_to_alert)}
    ${row("False alerts on other scales", `${m.kaanta.false_alerts_on_other_scales} of ${m.kaanta.scales_monitored - 1}`)}${row("Bapi's scale: estimated vs planted", `${m.kaanta.bapi_scale_estimate_mg} vs ${m.kaanta.bapi_scale_truth_mg} mg`)}</div></div>
  <div class="card"><h2>📈 Sustained over-loss (FairLoss)</h2><p class="tiny">${esc(m.fairloss.planted)}</p><div class="kv">
    ${row("Detected", m.fairloss.detected ? "yes" : "no")}${row("Days from start to flag", m.fairloss.days_from_leak_to_flag)}${row("Honest karigars flagged", `${m.fairloss.honest_karigars_flagged} of ${m.fairloss.karigars_monitored - 1}`)}</div></div>
  <div class="card"><h2>⌨️ Typing errors caught at the counter</h2><div class="kv">${row("Planted", m.typos.planted)}${row("Caught by two-scale capture", `${m.typos.caught} (${pct(m.typos.rate)})`)}</div></div>
  <div class="card"><h2>🧪 Diluted returns</h2><div class="kv">${row("Planted", m.dilution.planted_jobs)}${row("Surfaced via hallmark records", m.dilution.surfaced)}${row("False positives", m.dilution.false_positives)}</div><p class="tiny">${esc(m.dilution.how)}. Jobs never hallmarked stay unseen; the water test and dust assay are the next line.</p></div>
  <div class="card"><h2>📒 A notebook vs Tula</h2><div class="kv">${row("Settled jobs checked", m.notebook_vs_tula.jobs_checked)}${row("Notebook says an honest karigar owes gold", m.notebook_vs_tula.notebook_blames_innocent)}${row("Notebook right about over-loss", m.notebook_vs_tula.notebook_blames_correctly)}${row("Tula: over allowance or review", m.notebook_vs_tula.tula_over_or_review)}</div>
    <p class="tiny">A single-scale notebook ignores scale bias and counts recoverable dust as loss, so it blames honest karigars. Tula separates the two.</p></div>
  <div class="card"><h2>🛡️ Agent data walls</h2><p>${m.red_team.blocked} of ${m.red_team.attacks} attacks blocked.</p><ul class="tiny">${m.red_team.detail.map(d => `<li>${d.blocked ? "✓" : "✗"} ${esc(d.attack)}</li>`).join("")}</ul></div>
  <div class="card"><h2>🔗 Ledger</h2><p>${m.ledger.entries} signed entries over ${m.ledger.jobs} jobs; chain ${m.ledger.chain_ok ? "verified" : "BROKEN"}.</p><p class="tiny">${esc(m.capacity.note)}</p></div>`;
}, false);


// ------------------------------------------------------------------ user guide and screen help
// Short help for the screen you are on. Keys are the first part of the route.
const HELP = {
  "": ["SonaSetu", "Create an account with your mobile number and a PIN, or log in. The user guide explains every step."],
  signup: ["Creating an account", "Pick what you are (jeweller, karigar, setter or refiner), enter your name, mobile number and a 4 to 6 digit PIN. Remember the PIN: you need it every time you sign."],
  login: ["Logging in", "Enter the mobile number and PIN you signed up with. After 5 wrong PINs the account is locked for 10 minutes."],
  home: ["Your home screen", "The top shows totals. Yellow cards are entries waiting for your signature: read the summary and tap Sign. Messages from your assistant appear below. Tap the Home tab again to refresh."],
  jobs: ["Jobs", "Open jobs are at the top, with a red Sign tag where your signature is needed. Tap a job to see what to do next. Settled jobs are listed below."],
  "new-job": ["Starting a job", "Choose the person, the design and type of work, the customer's occasion date, purity, wastage allowance % and labour per gram. Tap \"Will it fit?\" to check if the karigar can finish in time. Then sign with your PIN. The other side signs on their phone."],
  job: ["A job", "The tracker at the top shows where the job is. \"What to do now\" lists only the actions that are yours. Weigh on your own scale: you see the other side's reading only after both are in. If the readings disagree, weigh together again."],
  tula: ["Tula: where the gold went", "Tula compares what was issued with what came back. It shows how much was hidden by scale error, how much is in dust that the refiner will recover, any drop in purity, and the true loss, against the allowance you both agreed. Pick how to settle and sign."],
  water: ["Water test", "Weigh the piece in air, then hanging in water (or the rise when it goes into a cup of water on the scale). Do it three times. A hallmarked piece of known purity, done the same way, makes it more accurate. The result can only suggest an assay; it never changes any balance."],
  negotiations: ["Agreements", "When a job may be late, or a settlement is over the allowance, your assistant and the other side's assistant prepare options both can accept. Each option shows how good it is for each side. Pick one. It is agreed only when both of you pick the same option."],
  agent: ["Your assistant", "Ask in your own words, in English, Hindi or Kannada. The karigar's assistant (Saathi) works only for the karigar, the shop's assistant (Munim) only for the shop, and Panch is neutral on one job. Assistants cannot sign anything."],
  more: ["More", "Agreements, people, scales, dust lots, records and your profile. Log out at the bottom."],
  contacts: ["People", "Add someone with their name and mobile number. If they are new, send them the WhatsApp invite: they open the link and set their own PIN."],
  kaanta: ["Scales", "Each chart shows how far a scale reads off (blue), how sure SonaSetu is (shaded) and the allowed limit (dashed). A scale turns red only when it is clearly outside the limit. Use \"Check with a known weight\" now and then."],
  credit: ["Gold credit and Sona Patra", "The gold limit is worked out from your signed record only, and the formula is shown. A Sona Patra is a signed card with the facts you choose; share its QR code with a jeweller, bank or lender. It expires on the date you pick."],
  karigar: ["Karigar card", "Gold now with this karigar, a suggested limit and how it was worked out, and whether losses show a sustained pattern. You see only your own shop's history unless the karigar shares their full record."],
  lots: ["Dust lots", "Karigar: tick the jobs whose dust and polishing water go in this lot, enter the total weight, choose the refiner. Refiner: enter the fine gold recovered. Karigar then signs the split, and each shop gets its share."],
  gst: ["GST job-work register", "Every issue creates a challan. Gold sent for job-work must come back within one year (Section 143); red days-left means it is close. Download the ITC-04 data as a CSV for your accountant."],
  ledger: ["Records", "Every entry you made or signed. The green card confirms no entry has been changed. Tap an entry for its full signed receipt."],
  profile: ["Profile", "Change your name, language and UPI ID. Confirm with your PIN. You can also set a new PIN."],
  guide: ["User guide", "Pick your role at the top, then open any topic."],
};

function helpKey() {
  const parts = (location.hash || "#/").slice(2).split("/");
  if (parts[0] === "job" && parts[2]) return parts[2];
  return parts[0] || "";
}

function showHelp() {
  const [title, body] = HELP[helpKey()] || HELP[""];
  modal(`<h2>❓ ${esc(title)}</h2><p>${esc(body)}</p>
    <div class="row" style="margin-top:1rem"><a class="btn secondary block" href="#/guide" id="g">Full user guide</a><button class="block" id="c">Got it</button></div>`,
    (m, close) => { $("#c", m).onclick = close; $("#g", m).onclick = close; });
}

const GUIDE = {
  start: { title: "Getting started", icon: "🚀", body: `
    <ol class="steps-list">
      <li><b>Create your account.</b> Tap <i>Create account</i>, choose your role, enter your name, mobile number and a PIN of 4 to 6 digits.</li>
      <li><b>Add your people.</b> Go to <i>More → People</i>. Enter a name and mobile number. New people get a WhatsApp invite link and set their own PIN.</li>
      <li><b>Check your scale.</b> Go to <i>More → Scales</i>, tap <i>Check with a known weight</i>, put a test weight on the scale and enter what it shows.</li>
      <li><b>Start a job.</b> Tap <i>＋ New job</i> and fill in the terms.</li>
    </ol>
    <p class="tip">💡 Your PIN is your signature. Never share it. SonaSetu staff will never ask for it.</p>` },
  journey: { title: "A job from start to finish", icon: "🪙", body: `
    <ol class="steps-list">
      <li><b>Terms.</b> One side fills in the job and signs. The other side sees it under <i>Waiting for your signature</i> and signs.</li>
      <li><b>Weigh the issue.</b> Both open the job and tap <i>Weigh the gold being issued</i>. Each uses their own scale. Type the weight, or say it. Check the read-back and tap <i>Confirm</i>.</li>
      <li><b>Book the issue.</b> When the two readings agree, tap <i>Book the issue</i> and sign. The other side signs. A GST challan is made.</li>
      <li><b>Making.</b> The karigar taps <i>Mark a step done</i> as work moves on. If a setter or polisher takes the piece, use <i>Hand to a sub-karigar</i>; they sign on their phone.</li>
      <li><b>Return.</b> Both weigh the finished piece (with stones) and the scrap. Then tap <i>Book the return</i> and both sign.</li>
      <li><b>Tula and settle.</b> Open <i>Tula</i> to see where the gold went. Choose how to settle and sign. The other side signs.</li>
      <li><b>Pay.</b> The jeweller taps <i>Pay labour by UPI</i>, pays in their UPI app, and enters the UTR. The karigar confirms with their PIN.</li>
    </ol>
    <p class="tip">💡 If the two readings disagree, weigh the piece together on one scale and enter again. The latest reading from each side is used; earlier ones stay in the record.</p>` },
  weigh: { title: "Weighing and entering weights", icon: "⚖️", body: `
    <p>You can enter a weight in any of these ways:</p>
    <ul class="ticks"><li>Digits: <code>12.345</code> or <code>12.345 g</code> or <code>12345 mg</code></li>
      <li>Local units: <code>1 tola</code>, <code>2 pavan</code></li>
      <li>Words in English, Hindi or Kannada: <i>barah point teen chaar paanch</i></li>
      <li>Devanagari or Kannada digits: <code>१२.३४५</code></li>
      <li>The 🎤 or 📷 buttons, when they are switched on for your account</li></ul>
    <p>SonaSetu always reads the number back digit by digit. Nothing is saved until you tap <i>Confirm</i>.</p>
    <p>Every time two people weigh the same piece on two scales, SonaSetu learns a little about both scales. If a scale starts reading high or low, its owner gets an alert, and Tula corrects for it until the scale is fixed.</p>` },
  tula: { title: "Understanding Tula", icon: "🧮", body: `
    <p>When a piece comes back, it weighs less than the gold issued. Tula explains the difference in plain lines:</p>
    <ul class="ticks"><li><b>Scale error:</b> how much of the gap was only a scale reading high or low.</li>
      <li><b>Dust:</b> gold in filings and polishing water. It is not lost: the refiner recovers it and it is returned to the shop.</li>
      <li><b>Purity change:</b> if the hallmark centre finds lower purity than was issued.</li>
      <li><b>Process loss:</b> what was really lost in melting and working, compared with the agreed allowance.</li></ul>
    <p>If the loss is within the allowance, the saving belongs to the karigar under the signed terms. If it is over, you choose how to settle: return metal, deduct at the stated rate, hold until the refiner's assay, or carry it forward.</p>
    <p class="tip">💡 Only the karigar sees the "per hour" earning for the job.</p>` },
  agents: { title: "Your assistant and agreements", icon: "🤝", body: `
    <p>Each person has an assistant that works only for them. Karigars have <b>Saathi</b>, jewellers have <b>Munim</b>. <b>Panch</b> is neutral and works on one job at a time.</p>
    <ul class="ticks"><li>Ask things like <i>"How much do jewellers owe me?"</i> or <i>"Any scale or GST alerts?"</i></li>
      <li>When a job may miss its date, the assistants prepare up to three options both sides can accept: a helper for one step, delivering the main piece first, or a later date. Open <i>Agreements</i> and pick one. It is agreed when both pick the same option.</li>
      <li>Assistants never sign. Anything that moves gold or money comes to you.</li>
      <li>A shop's assistant never sees a karigar's work for other shops, only a busy level.</li></ul>` },
  credit: { title: "Gold credit and Sona Patra (karigars)", icon: "📜", body: `
    <p>Your record of jobs closed, on-time returns and wastage within allowance is built from entries you and your jewellers both signed.</p>
    <ul class="ticks"><li><b>Gold limit:</b> a suggested amount of gold a shop can trust you with, with the formula shown.</li>
      <li><b>Sona Patra:</b> choose which facts to share and for how long, then share the QR code. Anyone can scan it to check it is genuine.</li>
      <li><b>Share with one shop:</b> lets that shop see your full record (never other shops' names or jobs) so they can offer a higher limit.</li></ul>` },
  shop: { title: "Running your shop (jewellers)", icon: "🏪", body: `
    <ul class="ticks"><li><b>My shop</b> shows gold out with each karigar, a suggested limit, their busy level and any loss pattern.</li>
      <li>A red card means your counter scale is reading off. Put a known weight on it and get it serviced.</li>
      <li><b>Shop rate:</b> set the rate per gram of fine gold and its source. It is shown on every settlement.</li>
      <li><b>GST register</b> lists every job-work challan, warns before the one-year limit, and exports ITC-04 data.</li>
      <li>Before offering an urgent job, tap <i>Will it fit?</i> to see the chance of it being late.</li></ul>` },
  dust: { title: "Dust lots and refiners", icon: "⚗️", body: `
    <ol class="steps-list"><li>Karigar: <i>More → Dust lots</i>, tick the settled jobs whose dust is in this lot, enter the total weight and choose the refiner.</li>
      <li>Refiner: open the lot and enter the fine gold recovered and the charges.</li>
      <li>Karigar: tap <i>Propose allocation and sign</i>. Each shop signs its share.</li></ol>` },
  water: { title: "Water test (purity check)", icon: "💧", body: `
    <p>A quick home check of purity using water. On an in-progress job tap <i>Water test</i>.</p>
    <ol class="steps-list"><li>Weigh the piece in air.</li><li>Weigh it hanging fully in water on a thin thread, or note how much the reading rises when it goes into a cup of water on the scale.</li><li>Repeat three times. Add a hallmarked reference piece for better accuracy.</li></ol>
    <p>The result says <i>consistent</i>, <i>request an assay</i>, or <i>not applicable</i> (for example hollow pieces or many stones). It is a screen, not an assay, and never changes a balance.</p>` },
  safety: { title: "Privacy and safety", icon: "🔒", body: `
    <ul class="ticks"><li>Every entry that moves gold or money needs both people's PIN.</li>
      <li>Entries are chained and signed. <i>More → Records</i> checks that none has been changed.</li>
      <li>A shop sees only its own jobs with you. Your other shops stay private.</li>
      <li>SonaSetu never holds gold or money. Payments go directly through your UPI app.</li>
      <li>Forgot your PIN? Ask the person who invited you to contact support; PIN reset by SMS is coming.</li></ul>` },
};
const GUIDE_FOR = {
  karigar: ["start", "journey", "weigh", "tula", "agents", "credit", "dust", "water", "safety"],
  jeweller: ["start", "journey", "weigh", "tula", "shop", "agents", "water", "safety"],
  subkarigar: ["start", "journey", "weigh", "safety"],
  refiner: ["start", "dust", "safety"],
};

route(/^#\/guide$/, async app => {
  let role = (ME && ME.role) || "karigar";
  const draw = () => {
    app.innerHTML = `<h1>📘 User guide</h1>
      <div class="seg" id="gr" style="margin-bottom:.9rem">${[["karigar", "Karigar"], ["jeweller", "Jeweller"], ["subkarigar", "Setter / polisher"], ["refiner", "Refiner"]]
        .map(([v, l]) => `<button data-v="${v}" class="${v === role ? "on" : ""}">${l}</button>`).join("")}</div>
      ${GUIDE_FOR[role].map((k, i) => `<details class="card guide" ${i === 0 ? "open" : ""}><summary><span>${GUIDE[k].icon}</span> ${esc(GUIDE[k].title)}</summary><div class="gbody">${GUIDE[k].body}</div></details>`).join("")}
      <p class="muted center">Tap <b>?</b> at the top of any screen for help with that screen.</p>
      ${ME ? "" : `<div class="grid2"><a class="btn" href="#/signup">Create account</a><a class="btn secondary" href="#/login">Log in</a></div>`}`;
    $("#gr").onclick = e => { const b = e.target.closest("button"); if (b) { role = b.dataset.v; draw(); } };
  };
  draw();
}, false);

// ------------------------------------------------------------------ boot
(async () => {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  await loadMe();
  router();
})();

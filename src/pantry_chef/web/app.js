/* Pantry Chef web app: plain JS, no build step. Every answer comes from the Relate graph via /api. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const plural = (n, word, many = word + "s") => `${n} ${n === 1 ? word : many}`;

const state = {
  catalog: null,
  people: [],
  eaters: new Set(JSON.parse(localStorage.getItem("pc.eaters") || '["me"]')),
  kitchen: new Map(),
  maxMinutes: 999,
  filter: "ready",
  plan: null,
  chat: [],
  howLoaded: false,
  currentRecipe: null,
};

const STATUS = {
  ready: { label: "Ready to cook", short: "Ready", icon: "✅" },
  almost: { label: "1–2 items away", short: "Almost", icon: "🛒" },
  shop: { label: "Needs shopping", short: "Shop", icon: "🧺" },
  blocked: { label: "Can't serve", short: "Can't serve", icon: "⛔" },
};
const REL = { USES: "uses", MADE_WITH: "made with", IS_A: "is a", CONTAINS: "contains" };
const ITEM_STATUS = { have: "In your pantry", swap: "Swap", buy: "Buy", skip: "Leave out", blocked: "Not safe" };
const ART = ["#ffe3cf", "#dff3e6", "#e6e1ff", "#ffe0e6", "#dcefff", "#fff1c9", "#e4f5f1", "#f6e2ff"];
const artFor = (key) => ART[[...String(key)].reduce((a, c) => (a * 31 + c.charCodeAt(0)) >>> 0, 7) % ART.length];

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return res.json();
}

function toast(text) {
  const t = $("#toast");
  t.textContent = text; t.hidden = false;
  t.style.animation = "none"; void t.offsetWidth; t.style.animation = "";
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 2600);
}

const ingById = (id) => state.catalog.ingredients.find((i) => i.id === id);
const dietName = (id) => state.catalog.diets.find((d) => d.id === id)?.name ?? id;
const allergenName = (id) => state.catalog.allergens.find((a) => a.id === id)?.name ?? id;
const personById = (id) => state.people.find((p) => p.id === id);
const seated = () => state.people.filter((p) => state.eaters.has(p.id));

/* ------------------------------------------------------------------ boot */

async function boot() {
  const h = new Date().getHours();
  $("#greeting").textContent = h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
  renderSkeleton();
  const b = await api("/api/bootstrap");
  state.catalog = { ingredients: b.ingredients, diets: b.diets, allergens: b.allergens };
  state.people = b.people;
  state.kitchen = new Map(b.kitchen.map((k) => [k.id, k.use_soon]));
  const ids = new Set(state.people.map((p) => p.id));
  state.eaters = new Set([...state.eaters].filter((e) => ids.has(e)));
  if (!state.eaters.size) state.eaters.add("me");
  renderGraphInfo(b);
  $("#chatMode").textContent = b.chat_mode === "claude" ? "Claude + graph" : "offline mode";
  $("#chatMode").title = b.chat_mode === "claude"
    ? "Claude reads your question and calls graph tools to answer it."
    : "No API key: a built-in parser understands common cooking questions and calls the same graph tools. Sign in to Anthropic for free-form chat.";
  renderPeople(); renderKitchen(); bindStatic();
  await refreshPlan();
}

function renderGraphInfo(b) {
  const n = Object.values(b.graph.nodes).reduce((a, x) => a + x, 0);
  const r = Object.values(b.graph.relationships).reduce((a, x) => a + x, 0);
  $("#relateTip").innerHTML = `Everything here runs on an embedded <b>Relate</b> graph: ${n} nodes and ${r} relationships in one file, <b>${esc(b.store)}</b>.<br><br>Click to see how it works.`;
  $("#storePath").textContent = b.store;
  $("#graphCounts").innerHTML = [...Object.entries(b.graph.nodes).map(([k, v]) => `<span><b>${v}</b> ${esc(k)}</span>`),
    ...Object.entries(b.graph.relationships).map(([k, v]) => `<span><b>${v}</b> <code>${esc(k)}</code></span>`)].join("");
}

function renderSkeleton() {
  $("#recipes").innerHTML = Array.from({ length: 6 }, () => `<div class="skeleton"></div>`).join("");
}

/* ------------------------------------------------------------------ people (the table) */

function ruleText(p) {
  const parts = [...p.follows.map(dietName), ...p.allergic_to.map((a) => `no ${allergenName(a).toLowerCase()}`)];
  return parts.join(" · ") || "eats everything";
}

function renderPeople() {
  $("#people").innerHTML = state.people.map((p) => `
    <div class="seat ${state.eaters.has(p.id) ? "on" : ""}" data-id="${esc(p.id)}" role="button" tabindex="0"
         aria-pressed="${state.eaters.has(p.id)}" aria-label="${esc(p.name)}: ${esc(ruleText(p))}">
      <span class="ava">${esc(p.emoji)}<span class="tick">✓</span></span>
      <span class="nm">${esc(p.name)}${p.guest ? ' <span class="tag guest">guest</span>' : ""}</span>
      <span class="rl">${esc(ruleText(p))}</span>
      <button class="pen" data-edit="${esc(p.id)}" title="Edit ${esc(p.name)}" aria-label="Edit ${esc(p.name)}">✎</button>
    </div>`).join("") + `
    <button class="seat add" id="addPerson"><span class="ava">＋</span><span class="nm">Add guest</span><span class="rl">diet, allergies…</span></button>`;
  const names = seated().map((p) => p.name);
  $("#tableLine").textContent = names.length
    ? `Checked for ${names.length === 1 ? names[0] : names.slice(0, -1).join(", ") + " & " + names.at(-1)}`
    : "Seat someone at the table to start";
}

function renderAvoid() {
  const rules = (state.plan?.rules || []).flatMap((r) => [
    ...r.diets.map((d) => ({ cls: "diet", t: d, who: r.name })),
    ...r.allergies.map((a) => ({ cls: "allergy", t: `No ${a.toLowerCase()}`, who: r.name })),
    ...r.dislikes.map((d) => ({ cls: "dislike", t: `No ${d.toLowerCase()}`, who: r.name })),
  ]);
  $("#avoidLine").innerHTML = rules.length
    ? `<span class="lbl">Keeping safe:</span>` + rules.map((r, i) => `<span class="rule ${r.cls}" style="animation-delay:${i * 40}ms">${esc(r.t)} <small>${esc(r.who)}</small></span>`).join("")
    : `<span class="lbl">No restrictions at this table. Seat a friend to see what changes.</span>`;
}

function togglePerson(id) {
  if (state.eaters.has(id)) state.eaters.delete(id); else state.eaters.add(id);
  localStorage.setItem("pc.eaters", JSON.stringify([...state.eaters]));
  renderPeople(); refreshPlan();
}

const EMOJIS = ["🙂", "👩🏽", "👨🏻", "👩🏼", "🧑🏾", "👵", "👴", "🧒", "👧🏻", "👦🏿", "🧔", "👩‍🦱"];

function openPersonModal(id) {
  const p = id ? structuredClone(personById(id)) : { name: "", emoji: "🙂", guest: true, follows: [], allergic_to: [], dislikes: [] };
  const toggles = (items, key) => items.map((x) => `<button type="button" class="toggle ${p[key].includes(x.id) ? "on" : ""}" data-k="${key}" data-v="${esc(x.id)}">${esc(x.emoji || "")} ${esc(x.name)}</button>`).join("");
  $("#modalPanel").innerHTML = `
    <div class="row between"><h2>${id ? "Edit " + esc(p.name) : "Who's joining you?"}</h2>
      <button class="icon-btn" data-close aria-label="Close">✕</button></div>
    <div class="field"><label>Name</label><input type="text" id="pName" value="${esc(p.name)}" maxlength="40" placeholder="e.g. Zara"></div>
    <div class="field"><label>Avatar</label><div class="emojis">${EMOJIS.map((e) => `<button type="button" class="${e === p.emoji ? "on" : ""}" data-emoji="${e}">${e}</button>`).join("")}</div></div>
    <div class="field"><label>Diet</label><div class="toggles">${toggles(state.catalog.diets, "follows")}</div>
      <p class="hint" style="margin-top:8px">Halal avoids pork, alcohol and animal rennet. Gluten-free also avoids regular oats (usually cross-contaminated with wheat).</p></div>
    <div class="field"><label>Allergies</label><div class="toggles">${toggles(state.catalog.allergens, "allergic_to")}</div></div>
    <div class="field"><label>Doesn't like (optional)</label>
      <div class="toggles" id="dislikeTags">${p.dislikes.map((d) => `<button type="button" class="toggle on" data-k="dislikes" data-v="${esc(d)}">${esc(ingById(d)?.emoji ?? "")} ${esc(ingById(d)?.name ?? d)} ✕</button>`).join("")}</div>
      <div class="search" style="margin-top:8px"><input id="pDislike" type="text" placeholder="Add an ingredient they don't like…" autocomplete="off"><div id="pDislikeSuggest" class="suggest" hidden></div></div></div>
    <div class="row between">
      ${id && id !== "me" ? `<button class="btn danger small" id="pDelete">Remove</button>` : "<span></span>"}
      <div class="row"><button class="btn ghost" data-close>Cancel</button><button class="btn primary" id="pSave">${id ? "Save" : "Seat them"}</button></div>
    </div>`;
  $("#modal").hidden = false;
  $("#pName").focus();
  const panel = $("#modalPanel");
  panel.onclick = async (e) => {
    const t = e.target.closest("button"); if (!t) return;
    if (t.dataset.emoji) { p.emoji = t.dataset.emoji; $$(".emojis button", panel).forEach((b) => b.classList.toggle("on", b === t)); }
    else if (t.dataset.k) {
      const list = p[t.dataset.k], v = t.dataset.v;
      if (list.includes(v)) { list.splice(list.indexOf(v), 1); if (t.dataset.k === "dislikes") t.remove(); else t.classList.remove("on"); }
      else { list.push(v); t.classList.add("on"); }
    } else if (t.id === "pSave") {
      p.name = $("#pName").value.trim();
      if (!p.name) { $("#pName").focus(); return toast("Give them a name first"); }
      try {
        const saved = await api("/api/people", { method: "POST", body: p });
        state.eaters.add(saved.id); localStorage.setItem("pc.eaters", JSON.stringify([...state.eaters]));
        await reloadPeople(); closeModal(); toast(`${saved.emoji} ${saved.name} is at the table`); refreshPlan();
      } catch (err) { toast(err.message); }
    } else if (t.id === "pDelete") {
      await api(`/api/people/${encodeURIComponent(id)}`, { method: "DELETE" });
      state.eaters.delete(id); await reloadPeople(); closeModal(); toast("Removed"); refreshPlan();
    }
  };
  attachSuggest($("#pDislike"), $("#pDislikeSuggest"), (ing) => {
    if (!p.dislikes.includes(ing.id)) {
      p.dislikes.push(ing.id);
      $("#dislikeTags").insertAdjacentHTML("beforeend", `<button type="button" class="toggle on" data-k="dislikes" data-v="${esc(ing.id)}">${esc(ing.emoji)} ${esc(ing.name)} ✕</button>`);
    }
  });
}

async function reloadPeople() {
  const b = await api("/api/bootstrap");
  state.people = b.people; renderPeople();
}
function closeModal() { $("#modal").hidden = true; }

/* ------------------------------------------------------------------ pantry */

function renderKitchen() {
  const groups = {};
  for (const [id, soon] of state.kitchen) {
    const ing = ingById(id); if (!ing) continue;
    (groups[ing.category] ??= []).push({ ...ing, soon });
  }
  const order = Object.keys(groups).sort();
  $("#kitchen").innerHTML = order.length ? order.map((g) => `
    <div class="kgroup"><h3>${esc(g)}</h3><div class="chips">
      ${groups[g].sort((a, b) => a.name.localeCompare(b.name)).map((i) => `
        <span class="chip ${i.soon ? "soon" : ""}">${esc(i.emoji)} ${esc(i.name)}
          <button class="soon-btn" data-soon="${esc(i.id)}" title="${i.soon ? "Using up soon" : "Use up soon"}" aria-label="Use ${esc(i.name)} soon">⏰</button>
          <button data-remove="${esc(i.id)}" title="Remove" aria-label="Remove ${esc(i.name)}">✕</button></span>`).join("")}
    </div></div>`).join("")
    : `<div class="empty" style="padding:28px 12px"><div class="big">🫙</div><b>Empty pantry</b>Add a few things you have.</div>`;
  const soon = [...state.kitchen.values()].filter(Boolean).length;
  $("#kitchenCount").textContent = `${plural(state.kitchen.size, "item")}` + (soon ? ` · ${soon} to use soon` : "") + " · salt, pepper & water assumed";
}

let saveTimer;
function saveKitchen() {
  renderKitchen();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    await api("/api/kitchen", { method: "PUT", body: { items: [...state.kitchen].map(([id, use_soon]) => ({ id, use_soon })) } });
    await refreshPlan();
    if (!$("#drawer").hidden && state.currentRecipe) openRecipe(state.currentRecipe, true);
  }, 250);
}

function attachSuggest(input, box, onPick, exclude = () => false) {
  let hl = 0, items = [];
  const close = () => { box.hidden = true; };
  const render = () => {
    const q = input.value.trim().toLowerCase();
    if (!q) return close();
    items = state.catalog.ingredients.filter((i) => !i.staple && !exclude(i) &&
      (i.name.toLowerCase().includes(q) || (i.aliases || []).some((a) => a.toLowerCase().includes(q))))
      .sort((a, b) => (b.name.toLowerCase().startsWith(q) - a.name.toLowerCase().startsWith(q)) || b.used_in - a.used_in)
      .slice(0, 8);
    hl = 0;
    box.innerHTML = items.length ? items.map((i, n) => `<button type="button" data-n="${n}" class="${n === 0 ? "hl" : ""}">
      <span>${esc(i.emoji)}</span><span>${esc(i.name)}</span><span class="cat">${esc(i.category)}</span></button>`).join("")
      : `<div class="hint" style="padding:10px">No ingredient called “${esc(input.value)}” yet.</div>`;
    box.hidden = false;
  };
  const pick = (i) => { if (!i) return; onPick(i); input.value = ""; close(); input.focus(); };
  input.addEventListener("input", render);
  input.addEventListener("keydown", (e) => {
    if (box.hidden) return;
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && items.length) {
      e.preventDefault(); hl = (hl + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      $$("button", box).forEach((b, n) => b.classList.toggle("hl", n === hl));
    } else if (e.key === "Enter") { e.preventDefault(); pick(items[hl]); }
    else if (e.key === "Escape") close();
  });
  box.addEventListener("mousedown", (e) => { const b = e.target.closest("button"); if (b) { e.preventDefault(); pick(items[+b.dataset.n]); } });
  input.addEventListener("blur", () => setTimeout(close, 120));
}

/* ------------------------------------------------------------------ plan */

let planSeq = 0;
async function refreshPlan() {
  const seq = ++planSeq;
  $("#recipes").style.opacity = .6;
  const plan = await api("/api/plan", { method: "POST", body: { eaters: [...state.eaters], max_minutes: state.maxMinutes } });
  if (seq !== planSeq) return;
  state.plan = plan;
  if (!plan.counts[state.filter]) state.filter = ["ready", "almost", "shop", "blocked"].find((s) => plan.counts[s]) || "ready";
  $("#recipes").style.opacity = 1;
  renderAvoid(); renderHighlights(); renderFilters(); renderRecipes();
}

function renderHighlights() {
  const p = state.plan, cards = [];
  const strict = p.rules.filter((r) => r.diets.length || r.allergies.length || r.dislikes.length);
  if (strict.length) {
    cards.push(`<div class="hl safe"><span class="ico">🛡️</span><div>
      <b>${plural(p.hidden_catches, "hidden ingredient")} caught</b>
      <p>Checked inside every sauce, paste and stock. ${plural(p.counts.blocked, "dish", "dishes")} ruled out, the rest adapted with safe swaps.</p></div></div>`);
  }
  const bb = p.best_buys[0];
  if (bb) {
    cards.push(`<div class="hl buy"><span class="ico">${esc(bb.emoji)}</span><div>
      <b>Best buy: ${esc(bb.name)}</b>
      <p>Unlocks ${plural(bb.unlocks.length, "more dish", "more dishes")}: ${bb.unlocks.slice(0, 3).map(esc).join(", ")}${bb.unlocks.length > 3 ? "…" : ""}</p>
      <button class="btn small" data-add="${esc(bb.id)}">＋ I've got it</button></div></div>`);
  }
  const soon = [...state.kitchen].filter(([, s]) => s).map(([id]) => ingById(id)?.name).filter(Boolean);
  if (soon.length) {
    const using = p.recipes.filter((r) => r.status === "ready" && r.uses_up.length).length;
    cards.push(`<div class="hl soon"><span class="ico">⏰</span><div><b>Using up ${esc(soon.slice(0, 2).join(" & "))}${soon.length > 2 ? "…" : ""}</b>
      <p>${plural(using, "ready dish", "ready dishes")} use them. They're shown first.</p></div></div>`);
  }
  $("#highlights").innerHTML = cards.join("");
}

function renderFilters() {
  $("#filters").innerHTML = Object.entries(STATUS).map(([s, m]) => `
    <button class="seg-btn ${state.filter === s ? "active" : ""}" data-s="${s}" role="tab" aria-selected="${state.filter === s}">${m.label}
      <span class="n">${state.plan.counts[s]}</span></button>`).join("");
}

function cardLines(r) {
  const out = [];
  if (r.status === "blocked") {
    const b = r.blocked_by[0];
    return [`<div class="line"><span class="k no">Why</span><span>${esc(b.reasons[0].sentence)}</span></div>`];
  }
  if (r.to_buy.length) out.push(`<div class="line"><span class="k buy">Buy</span><span>${r.to_buy.map((x) => esc(x.name)).join(", ")}</span></div>`);
  if (r.swaps.length) out.push(`<div class="line"><span class="k swap">Swap</span><span>${r.swaps.slice(0, 2).map((s) => `${esc(s.from)} → ${esc(s.to)}`).join(", ")}${r.swaps.length > 2 ? ` +${r.swaps.length - 2} more` : ""}</span></div>`);
  if (r.uses_up.length) out.push(`<div class="line"><span class="k soon">Uses up</span><span>${r.uses_up.map(esc).join(", ")}</span></div>`);
  if (!out.length) out.push(`<div class="line"><span class="k ok">All set</span><span>Everything's in your pantry.</span></div>`);
  return out;
}

function cardFoot(r) {
  const people = seated();
  if (!people.length) return "";
  const v = (p) => r.affects[p.id] || "safe";
  const unsafe = people.filter((p) => v(p) === "unsafe").map((p) => p.name);
  const adapted = people.filter((p) => v(p) === "adapted").map((p) => p.name);
  const all = people.length === 1 ? people[0].name === "Me" ? "you" : people[0].name : `all ${people.length}`;
  const text = unsafe.length ? `Not safe for ${unsafe.join(", ")}`
    : adapted.length ? `Safe for ${all}<small>with swaps for ${adapted.join(", ")}</small>`
    : `Safe for ${all}<small>as written</small>`;
  return `<div class="stack">${people.slice(0, 6).map((p) => `<span class="${v(p)}" title="${esc(p.name)}: ${v(p)}">${esc(p.emoji)}</span>`).join("")}</div>
    <div class="foot-text">${text}</div>`;
}

function renderRecipes() {
  const list = state.plan.recipes.filter((r) => r.status === state.filter);
  $("#empty").hidden = list.length > 0;
  if (!list.length) {
    $("#empty").innerHTML = `<div class="big">🍽️</div><b>Nothing here yet</b>Try another tab, add a few ingredients, or allow more time.`;
  }
  $("#recipes").innerHTML = list.map((r, n) => `
    <button class="card ${r.status}" data-recipe="${esc(r.id)}" style="animation-delay:${Math.min(n, 12) * 35}ms">
      <div class="art" style="--art:${artFor(r.id)}"><span class="emo">${esc(r.emoji)}</span>
        <span class="chip-status ${r.status}"><i></i>${STATUS[r.status].short}</span><span class="mins">${r.minutes} min</span></div>
      <div class="card-body">
        <div><div class="card-title">${esc(r.name)}</div><div class="card-sub">${esc(r.cuisine)} · serves ${r.serves}${r.hidden_catches ? ` · 🛡️ ${plural(r.hidden_catches, "hidden catch", "hidden catches")}` : ""}</div></div>
        <div class="lines">${cardLines(r).join("")}</div>
        <div class="card-foot">${cardFoot(r)}<span class="go">→</span></div>
      </div>
    </button>`).join("");
}

/* ------------------------------------------------------------------ recipe drawer */

function pathHTML(reason) {
  const parts = [];
  reason.nodes.forEach((n, i) => {
    if (i > 0) parts.push(`<span class="arrow">${REL[reason.rels[i - 1]] ?? reason.rels[i - 1].toLowerCase()}</span>`);
    parts.push(`<span class="node ${esc(n.kind)}">${esc(n.name)}</span>`);
  });
  const rule = reason.kind === "allergy" ? "allergic" : reason.kind === "diet" ? esc(reason.rule.toLowerCase()) : "dislikes";
  parts.push(`<span class="arrow">${rule}</span><span class="node Person">${esc(reason.person_name)}</span>`);
  return `<div class="path">${parts.join("")}</div>`;
}

async function openRecipe(id, keepScroll = false) {
  state.currentRecipe = id;
  const d = await api(`/api/recipes/${encodeURIComponent(id)}?eaters=${[...state.eaters].join(",")}`);
  const verdictText = { safe: "Safe as written", adapted: "Safe with swaps", unsafe: "Not safe" };
  const whys = d.items.flatMap((i) => i.reasons.map((r) => ({ i, r })));
  const fix = (i) => i.status === "blocked" ? `<span class="fix bad">No safe swap, so this dish is off.</span>` :
    i.swap ? `<span class="fix">→ Use ${esc(i.swap.name.toLowerCase())}${i.swap.note ? ". " + esc(i.swap.note) : ""}</span>` :
    i.status === "skip" ? `<span class="fix">→ Just leave it out.</span>` : "";
  const panel = $("#drawerPanel"), top = panel.scrollTop;
  panel.innerHTML = `
    <div class="d-hero" style="--art:${artFor(d.id)}">
      <button class="icon-btn" data-close aria-label="Close">✕</button>
      <div class="d-top"><div class="d-emoji">${esc(d.emoji)}</div>
        <div><h2>${esc(d.name)}</h2>
          <div class="meta"><span>${STATUS[d.status].icon} ${STATUS[d.status].label}</span><span>⏱ ${d.minutes} min</span><span>🍽 serves ${d.serves}</span><span>${esc(d.cuisine)}</span></div>
        </div></div>
      <p class="d-note">🔎 Relate checked ${plural(d.ingredients, "ingredient")} and ${plural(d.hidden_components, "hidden component")} for everyone at the table.</p>
    </div>
    <div class="d-body">
      <section class="d-section"><h3>Who can eat it</h3><div class="verdicts">
        ${d.checks.map((c) => `<div class="verdict ${c.verdict}"><span class="ava">${esc(c.emoji)}</span><div><b>${esc(c.name)}</b><span class="v">${verdictText[c.verdict]}</span></div></div>`).join("")}
      </div></section>
      ${whys.length ? `<section class="d-section"><h3>Why: the paths the graph followed</h3><div class="whys">
        ${whys.map(({ i, r }) => `<div class="why"><div class="sent">${esc(r.sentence)}<br>${fix(i)}</div>${pathHTML(r)}</div>`).join("")}
        </div><div class="legend"><span><i style="background:var(--ing)"></i>Ingredient</span><span><i style="background:var(--cat)"></i>Category</span><span><i style="background:var(--alg)"></i>Allergen</span><span><i style="background:var(--person)"></i>Person</span></div></section>` : ""}
      <section class="d-section"><h3>Ingredients</h3><div class="ings">
        ${d.items.map((i) => `<div class="ing"><span class="e">${esc(i.emoji)}</span>
          <div><div class="nm"><button data-ing="${esc(i.id)}" title="What's inside?">${esc(i.name)}</button><span class="qty">${esc(i.qty)}${i.optional ? " · optional" : ""}</span></div>
            ${i.swap ? `<div class="note">↳ ${esc(i.swap.emoji)} <b>${esc(i.swap.name)}</b>${i.swap.note ? " · " + esc(i.swap.note) : ""}${i.swap.have ? " · in your pantry" : ""}</div>` : ""}</div>
          <span class="st ${i.status}">${i.status === "buy" && i.swap ? "Buy swap" : ITEM_STATUS[i.status]}</span></div>`).join("")}
      </div></section>
      ${d.to_buy.length ? `<section class="d-section"><h3>Shopping list</h3><div class="row">
        ${d.to_buy.map((x) => `<button class="btn ghost small" data-add="${esc(x.id)}">＋ ${esc(x.emoji)} ${esc(x.name)}: got it</button>`).join("")}</div></section>` : ""}
      <section class="d-section"><h3>Method</h3><ol class="steps">${d.steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol></section>
    </div>`;
  $("#drawer").hidden = false;
  panel.scrollTop = keepScroll ? top : 0;
}

async function openIngredient(id) {
  const f = await api(`/api/ingredients/${encodeURIComponent(id)}`);
  const tree = (items) => items.length ? `<ul class="tree">${items.map((x) => `<li>${esc(x.emoji)} ${esc(x.name)}${tree(x.made_with)}</li>`).join("")}</ul>` : "";
  $("#modalPanel").innerHTML = `
    <div class="row between"><h2>${esc(f.emoji)} ${esc(f.name)}</h2><button class="icon-btn" data-close aria-label="Close">✕</button></div>
    <div class="field"><label>Made with</label>
      ${f.made_with.length ? `<div class="tree-root">${esc(f.emoji)} ${esc(f.name)}</div>${tree(f.made_with)}` : `<p class="hint">A basic ingredient. Nothing hidden inside.</p>`}</div>
    <div class="field"><label>Allergens, including hidden ones</label><div class="toggles">${f.allergens.map((a) => `<span class="pill allergy">⚠ ${esc(a)}</span>`).join("") || '<span class="hint">None</span>'}</div></div>
    <div class="field"><label>Suits these diets</label><div class="toggles">${f.suits.map((a) => `<span class="pill diet">${esc(a)}</span>`).join("") || '<span class="hint">None of the diets we track</span>'}</div></div>
    <div class="field"><label>Used in</label><p class="hint">${f.used_in.map(esc).join(", ") || "—"}</p></div>`;
  $("#modal").hidden = false;
}

/* ------------------------------------------------------------------ chat */

const SUGGESTIONS = [
  "What can I cook tonight?",
  "My vegan friend is coming. Something quick with spinach?",
  "Does butter chicken contain nuts?",
  "Is miso soup vegetarian?",
  "What can I use instead of eggs?",
  "What should I buy?",
];

function renderChat() {
  const body = $("#chatBody");
  if (!state.chat.length) {
    body.innerHTML = `<div class="msg bot">Hi, I'm Chef 👋 Ask me what to cook, whether a dish is safe for someone, what to swap, or what's hiding inside an ingredient. I answer by walking the graph, and you can see every lookup I make.</div>`;
  } else {
    body.innerHTML = state.chat.map((m) => {
      if (m.role === "user") return `<div class="msg user">${esc(m.text)}</div>`;
      if (m.typing) return `<div class="msg bot"><span class="typing"><i></i><i></i><i></i></span></div>`;
      const cards = (m.cards || []).slice(0, 4).map((c) => `<button class="mini" data-recipe="${esc(c.id)}"><span class="e">${esc(c.emoji)}</span><b>${esc(c.name)}</b><span class="st ${c.status === "ready" ? "have" : c.status === "blocked" ? "blocked" : "buy"}">${STATUS[c.status]?.short ?? ""}</span></button>`).join("");
      const trace = (m.trace || []).length ? `<details class="trace"><summary>🔎 ${plural(m.trace.length, "graph lookup")}${m.guest ? " · guest added just for this question" : ""} ▾</summary><ol>
        ${m.trace.map((t) => `<li><code>${esc(t.tool)}</code> ${esc(t.summary)}</li>`).join("")}</ol></details>` : "";
      const text = esc(m.text).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
      return `<div class="msg bot">${text}${cards ? `<div class="mini-cards">${cards}</div>` : ""}${trace}</div>`;
    }).join("");
  }
  body.scrollTop = body.scrollHeight;
  $("#chatSuggest").innerHTML = state.chat.length > 2 ? "" : SUGGESTIONS.map((s) => `<button type="button">${esc(s)}</button>`).join("");
}

async function sendChat(text) {
  text = text.trim(); if (!text) return;
  const history = state.chat.filter((m) => !m.typing).map((m) => ({ role: m.role, text: m.text }));
  state.chat.push({ role: "user", text }, { role: "assistant", typing: true });
  renderChat();
  try {
    const r = await api("/api/chat", { method: "POST", body: { message: text, eaters: [...state.eaters], max_minutes: state.maxMinutes, history } });
    state.chat[state.chat.length - 1] = { role: "assistant", text: r.reply, cards: r.cards, trace: r.trace, guest: r.guest };
  } catch (e) {
    state.chat[state.chat.length - 1] = { role: "assistant", text: "Sorry, something went wrong: " + e.message };
  }
  renderChat();
}

/* ------------------------------------------------------------------ how it works */

async function renderHow() {
  const s = await api("/api/insights");
  const c = s.comparison;
  $("#whyStats").innerHTML = `
    <div class="stat bad"><div class="v">${c.missed_total}</div><div class="l">unsafe dishes a keyword filter would serve to this household</div></div>
    <div class="stat warn"><div class="v">${c.wrongly_rejected_total}</div><div class="l">safe dishes it would wrongly reject (coconut milk isn't dairy)</div></div>
    <div class="stat good"><div class="v">${s.hidden_recipes}<span style="font-size:22px;color:var(--muted)"> / ${c.recipes}</span></div><div class="l">recipes hide an allergen inside another ingredient</div></div>`;
  $("#whyPeople").innerHTML = c.people.map((p) => `
    <div class="wp"><h3>${esc(p.emoji)} ${esc(p.person)} <span class="muted small">${p.rules.map(esc).join(", ")}</span></h3>
      <div class="num"><b style="color:var(--red)">${p.missed.length} missed</b> · <b style="color:var(--amber)">${p.wrongly_rejected.length} wrongly rejected</b></div>
      <ul>${p.missed.map((m) => `<li>✗ ${esc(m.emoji)} <b>${esc(m.recipe)}</b><br><span class="muted">${esc(m.because)}</span></li>`).join("")}
          ${p.wrongly_rejected.map((m) => `<li>⚠ ${esc(m.emoji)} <b>${esc(m.recipe)}</b><br><span class="muted">Rejected because of “${esc(m.because)}”, which is fine.</span></li>`).join("")}</ul></div>`).join("");
  $("#whyHidden").innerHTML = s.hidden.map((h) => `
    <div class="hid"><div class="t">${esc(h.emoji)} ${esc(h.recipe)}</div>
      <div class="path"><span class="node Ingredient">${esc(h.ingredient)}</span><span class="arrow">made with</span><span class="node Ingredient">${esc(h.hidden)}</span><span class="arrow">contains</span><span class="node Allergen">${esc(h.allergen)}</span></div></div>`).join("");
  if (!$("#cypher").value) { $("#cypher").value = Object.values(SAMPLES)[0]; runCypher(); }
}

const SAMPLES = {
  "Hidden allergens in a recipe": `MATCH path = (r:Recipe {id: 'pad_thai'})-[:USES]->(i)-[:MADE_WITH]->{0,4}(x)-[:IS_A]->{0,4}()-[:CONTAINS]->(a:Allergen)
RETURN i.name AS ingredient, [n IN nodes(path) | n.name] AS path, a.name AS allergen`,
  "What's inside every sauce": `MATCH (s:Ingredient)-[:IS_A]->(:Category {id: 'condiment'})
RETURN s.name AS sauce, COLLECT { MATCH (s)-[:MADE_WITH]->{1,4}(x) RETURN DISTINCT x.name } AS made_with
ORDER BY size(made_with) DESC LIMIT 12`,
  "Who can't eat what": `MATCH (p:Person)-[:FOLLOWS|ALLERGIC_TO]->(rule)
RETURN p.name AS person, collect(rule.name) AS rules`,
  "Most useful swaps": `MATCH (a:Ingredient)-[s:SWAP_FOR]->(b:Ingredient)
RETURN b.name AS replacement, count(a) AS replaces, collect(a.name) AS for
ORDER BY replaces DESC LIMIT 10`,
  "Pantry use per cuisine": `MATCH (:Kitchen)-[:STOCKS]->(i)<-[:USES]-(r:Recipe)-[:FROM]->(c:Cuisine)
RETURN c.name AS cuisine, count(DISTINCT r) AS recipes, count(DISTINCT i) AS my_ingredients_used
ORDER BY recipes DESC`,
};

async function runCypher() {
  const out = $("#cypherOut"); $("#cypherInfo").textContent = "Running…";
  const t0 = performance.now();
  const r = await api("/api/cypher", { method: "POST", body: { statement: $("#cypher").value } });
  $("#cypherInfo").textContent = r.error ? "" : `${plural(r.rows.length, "row")} · ${Math.round(performance.now() - t0)} ms`;
  if (r.error) { out.innerHTML = `<div class="err">${esc(r.error)}</div>`; return; }
  if (!r.rows.length) { out.innerHTML = `<p class="hint">No rows.</p>`; return; }
  const cols = Object.keys(r.rows[0]);
  const fmt = (v) => Array.isArray(v) ? v.map((x) => typeof x === "object" ? JSON.stringify(x) : x).join(" → ") : typeof v === "object" && v !== null ? JSON.stringify(v) : v;
  out.innerHTML = `<table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
    <tbody>${r.rows.map((row) => `<tr>${cols.map((c) => `<td>${esc(fmt(row[c]))}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}

/* ------------------------------------------------------------------ events */

function show(view) {
  $$(".nav-btn").forEach((t) => { t.classList.toggle("active", t.dataset.view === view); t.setAttribute("aria-selected", t.dataset.view === view); });
  $$(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
  if (view === "how") renderHow();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function closeChat() { $("#chat").hidden = true; $("#chatFab").hidden = false; }

function bindStatic() {
  $$("[data-view]").forEach((t) => t.addEventListener("click", (e) => { e.preventDefault(); show(t.dataset.view); }));
  $("#people").addEventListener("click", (e) => {
    const ed = e.target.closest("[data-edit]");
    if (ed) { e.stopPropagation(); return openPersonModal(ed.dataset.edit); }
    if (e.target.closest("#addPerson")) return openPersonModal(null);
    const p = e.target.closest(".seat[data-id]"); if (p) togglePerson(p.dataset.id);
  });
  $("#people").addEventListener("keydown", (e) => {
    const p = e.target.closest(".seat[data-id]");
    if (p && e.target === p && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); togglePerson(p.dataset.id); }
  });
  attachSuggest($("#ingSearch"), $("#ingSuggest"), (ing) => {
    state.kitchen.set(ing.id, false); saveKitchen(); toast(`${ing.emoji} ${ing.name} added`);
  }, (i) => state.kitchen.has(i.id));
  $("#kitchen").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.remove) state.kitchen.delete(b.dataset.remove);
    if (b.dataset.soon) state.kitchen.set(b.dataset.soon, !state.kitchen.get(b.dataset.soon));
    saveKitchen();
  });
  $("#clearKitchen").addEventListener("click", () => { if (state.kitchen.size) { state.kitchen.clear(); saveKitchen(); toast("Pantry cleared"); } });
  $$(".time .seg-btn").forEach((b) => b.addEventListener("click", () => {
    state.maxMinutes = +b.dataset.min;
    $$(".time .seg-btn").forEach((x) => x.classList.toggle("active", x === b)); refreshPlan();
  }));
  $("#filters").addEventListener("click", (e) => {
    const f = e.target.closest(".seg-btn"); if (!f) return;
    state.filter = f.dataset.s; renderFilters(); renderRecipes();
  });
  document.addEventListener("click", (e) => {
    const add = e.target.closest("[data-add]");
    if (add) {
      const ing = ingById(add.dataset.add);
      state.kitchen.set(add.dataset.add, false); saveKitchen(); toast(`${ing?.emoji ?? ""} ${ing?.name ?? ""} added to your pantry`);
      return;
    }
    const rc = e.target.closest("[data-recipe]"); if (rc) return openRecipe(rc.dataset.recipe);
    const ig = e.target.closest("[data-ing]"); if (ig) return openIngredient(ig.dataset.ing);
    if (e.target.closest("[data-close]")) {
      if (!$("#modal").hidden) closeModal(); else { $("#drawer").hidden = true; state.currentRecipe = null; }
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#modal").hidden) closeModal();
    else if (!$("#drawer").hidden) { $("#drawer").hidden = true; state.currentRecipe = null; }
    else closeChat();
  });
  $("#chatFab").addEventListener("click", () => { $("#chat").hidden = false; $("#chatFab").hidden = true; renderChat(); $("#chatText").focus(); });
  $("#chatClose").addEventListener("click", closeChat);
  $("#chatForm").addEventListener("submit", (e) => { e.preventDefault(); const t = $("#chatText"); sendChat(t.value); t.value = ""; });
  $("#chatSuggest").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) sendChat(b.textContent); });
  $("#samples").innerHTML = Object.keys(SAMPLES).map((k) => `<button type="button">${esc(k)}</button>`).join("");
  $("#samples").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { $("#cypher").value = SAMPLES[b.textContent]; runCypher(); } });
  $("#runCypher").addEventListener("click", runCypher);
  $("#cypher").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) runCypher(); });
  $("#resetData").addEventListener("click", async () => {
    await api("/api/reset", { method: "POST" });
    state.eaters = new Set(["me"]); localStorage.setItem("pc.eaters", '["me"]');
    const b = await api("/api/bootstrap");
    state.people = b.people; state.kitchen = new Map(b.kitchen.map((k) => [k.id, k.use_soon]));
    renderGraphInfo(b); renderPeople(); renderKitchen(); refreshPlan();
    toast("Demo data restored");
  });
}

boot().catch((e) => { document.body.insertAdjacentHTML("afterbegin", `<div class="err" style="margin:20px">Couldn't load Pantry Chef: ${esc(e.message)}</div>`); });

"use strict";

const $ = (id) => document.getElementById(id);
const state = { connection: null, campaigns: [], offers: new Map(), id: null, flows: [], history: [], drafts: new Map(), requestId: "", saving: false };

/* ---------------------------------------------------------------- мелочи */

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === false || value == null) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.filter((c) => c != null));
  return node;
}

function toast(message, isError = false) {
  $("toasts").replaceChildren(el("div", { class: `toast${isError ? " toast-error" : ""}` }, message));
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("toasts").replaceChildren(), isError ? 8000 : 3500);
}

async function api(method, path, body) {
  let response;
  try {
    response = await fetch(`/api${path}`, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body && JSON.stringify(body) });
  } catch {
    throw new Error("Программа не отвечает. Проверьте, запущена ли она.");
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(data.detail || "Не получилось. Повторите ещё раз."), data);
  return data;
}

const moment = (iso) => new Date(iso).toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const country = (() => {
  const names = new Intl.DisplayNames(["ru"], { type: "region", fallback: "none" });
  return (code) => {
    try {
      return names.of(code) ?? null;
    } catch {
      return null;
    }
  };
})();
const offerName = (id) => state.offers.get(id)?.name ?? `Оффер ${id}`;
const note = (tone, text) => el("p", { class: `note ${tone}` }, text);

/* ---------------------------------------------------------------- подключение */

async function start() {
  state.connection = await api("GET", "/connection");
  const c = state.connection;
  $("connect").hidden = Boolean(c);
  $("work").hidden = !c;
  $("btn-leave").hidden = !c;
  $("where").textContent = c ? (c.training ? "Учебный Keitaro, всё придумано" : `${c.url} · ключ …${c.key_tail}`) : "";
  $("where").title = c?.plain ? "Адрес без https: ключ идёт по сети незашифрованным" : "";
  if (c?.plain) $("where").append(" ⚠ без https");
  if (c) await loadCampaigns();
}

async function connect(work) {
  $("c-go").disabled = $("c-training").disabled = true;
  $("connect-report").replaceChildren(el("p", { class: "muted" }, "Проверяю…"));
  try {
    await work();
    $("c-key").value = "";
    $("connect-report").replaceChildren();
    await start();
  } catch (error) {
    $("connect-report").replaceChildren(note("t-bad", error.message));
  }
  $("c-go").disabled = $("c-training").disabled = false;
}

$("connect-form").addEventListener("submit", (event) => {
  event.preventDefault();
  connect(() => api("PUT", "/connection", { url: $("c-url").value.trim(), key: $("c-key").value.trim() }));
});
$("c-training").addEventListener("click", () => connect(() => api("PUT", "/connection/training")));
$("btn-leave").addEventListener("click", async () => {
  if (!window.confirm(`Отключиться? Ключ будет удалён с этого компьютера. В Keitaro ничего не изменится.${unsavedText()}`)) return;
  await api("DELETE", "/connection").catch((error) => toast(error.message, true));
  Object.assign(state, { id: null, flows: [], campaigns: [], drafts: new Map() });
  start().catch(fail);
});

/* ---------------------------------------------------------------- кампании */

async function loadCampaigns() {
  $("list").replaceChildren(el("p", { class: "empty" }, "Загружаю…"));
  $("content").replaceChildren();
  let data;
  try {
    data = await api("GET", "/campaigns");
  } catch (error) {
    $("list").replaceChildren(el("p", { class: "empty" }, "Список не загрузился."));
    $("content").replaceChildren(el("section", { class: "card flow" }, note("t-bad", error.message), el("button", { type: "button", class: "btn", onclick: () => loadCampaigns().catch(fail) }, "Повторить")));
    return;
  }
  state.campaigns = data.campaigns;
  state.offers = new Map(data.offers.map((o) => [o.id, o]));
  $("offers").replaceChildren(...data.offers.filter((o) => o.active).map((o) => el("option", { value: `${o.name} [${o.id}]` })));
  if (!state.campaigns.some((c) => c.id === state.id)) state.id = state.campaigns[0]?.id ?? null;
  renderList();
  await loadCampaign();
}

function renderList() {
  const query = $("search").value.trim().toLowerCase();
  const found = state.campaigns.filter((c) => `${c.id} ${c.name}`.toLowerCase().includes(query));
  $("list").replaceChildren(
    ...found.map((c) => el("button", { type: "button", "aria-current": String(c.id === state.id), onclick: () => open(c.id) },
      el("i", { class: `dot${c.active ? " on" : ""}`, title: c.active ? "включена" : "выключена" }), el("span", {}, c.name), el("small", {}, String(c.id)))),
  );
  if (!found.length) $("list").replaceChildren(el("p", { class: "empty" }, state.campaigns.length ? "Ничего не найдено." : "Кампаний пока нет."));
}

const unsaved = () => state.flows.filter((f) => isDirty(f));
const unsavedText = () => (unsaved().length ? " Несохранённые изменения пропадут." : "");

function open(id) {
  if (unsaved().length && !window.confirm("В этой кампании есть несохранённые изменения. Уйти и потерять их?")) return;
  state.id = id;
  renderList();
  loadCampaign().catch(fail);
}

let turn = 0;
async function loadCampaign() {
  const mine = ++turn, id = state.id;
  Object.assign(state, { flows: [], history: [], drafts: new Map() });
  if (id === null) return $("content").replaceChildren(el("p", { class: "empty" }, "Создайте первую кампанию."));
  $("content").replaceChildren(el("p", { class: "empty" }, "Читаю потоки из Keitaro…"));
  try {
    const data = await api("GET", `/campaigns/${id}`);
    if (mine !== turn) return; // пока грузилось, открыли другую
    Object.assign(state, data);
    render();
  } catch (error) {
    if (mine === turn) $("content").replaceChildren(el("section", { class: "card flow" }, note("t-bad", error.message)));
  }
}

async function loadHistory() {
  const id = state.id;
  const data = await api("GET", `/campaigns/${id}`).catch(() => null);
  if (!data || id !== state.id) return;
  state.history = data.history;
  render();
}

/* ---------------------------------------------------------------- потоки */

const draftOf = (f) => state.drafts.get(f.id) ?? f.offers;
const isDirty = (f) => state.drafts.has(f.id) && !Shares.same(state.drafts.get(f.id), f.offers);
const plain = (lines) => lines.map(({ offer_id, share, active }) => ({ offer_id, share, active }));

function edit(flow, lines) {
  if (state.saving) return toast("Подождите, идёт запись.");
  state.drafts.set(flow.id, lines);
  render();
}

function render() {
  const campaign = state.campaigns.find((c) => c.id === state.id);
  const top = $("content").scrollTop;
  const parts = [
    el("div", { class: "head" }, el("h2", {}, campaign.name), el("span", { class: "muted" }, `ID ${campaign.id} · ${campaign.active ? "включена" : "выключена"}`)),
    ...state.flows.map(flowCard),
    state.flows.length ? null : el("p", { class: "empty" }, "В этой кампании нет потоков."),
    historyCard(),
  ];
  $("content").replaceChildren(...parts.filter(Boolean));
  $("content").scrollTop = top;
}

function geoText(flow) {
  const parts = flow.geo.map((g) => `${g.accept ? "" : "кроме "}${g.codes.map((c) => country(c) ?? c).join(", ")}`);
  if (!parts.length) parts.push(flow.type === "default" ? "все, кто не подошёл выше" : "все страны");
  if (flow.other_filters) parts.push(`и ещё фильтров: ${flow.other_filters}`);
  return parts.join("; ");
}

function flowCard(flow) {
  const lines = draftOf(flow), dirty = isDirty(flow);
  const active = Shares.active(lines);
  const colour = (id) => `c${lines.findIndex((x) => x.offer_id === id) % 6}`;
  const head = el("div", { class: "head" },
    el("div", {}, el("h3", {}, flow.name), el("p", { class: "muted" }, `${geoText(flow)}${flow.active ? "" : " · поток выключен"}`)),
    flow.editable ? el("div", {}, el("button", { type: "button", class: "btn btn-small", title: "Снять замки и разделить поровну", onclick: () => edit(flow, Shares.fill(lines.map((x) => ({ ...x, pinned: false })), true)) }, "Поровну")) : null);
  if (!flow.editable) return el("article", { class: "card flow" }, head, el("p", { class: "muted" }, flow.target ? `Ведёт на ${flow.target}` : "Офферов здесь нет."));

  const bar = el("div", { class: "bar", role: "img", "aria-label": "Доли активных офферов, числа ниже" });
  active.forEach((x) => {
    const part = el("i", { class: colour(x.offer_id), title: `${offerName(x.offer_id)}: ${x.share} %` });
    part.style.flexBasis = `${x.share}%`;
    bar.append(part);
  });
  return el("article", { class: `card flow${dirty ? " dirty" : ""}`, "data-flow": flow.id }, head, bar,
    el("table", { class: "lines" }, el("tbody", {}, ...lines.map((x) => lineRow(flow, lines, x, colour(x.offer_id))))),
    addForm(flow, lines), dirty ? saveBar(flow, lines) : null);
}

function lineRow(flow, lines, x, colour) {
  const was = flow.offers.find((o) => o.offer_id === x.offer_id);
  const name = offerName(x.offer_id), id = x.offer_id;
  const small = !was ? "новый" : was.active !== x.active ? (x.active ? "включаем" : "выключаем") : was.share !== x.share ? `было ${was.share} %` : "";
  const button = (text, onclick, title) => el("button", { type: "button", class: "btn btn-small", onclick, title, "aria-label": `${text}: ${name}` }, text);
  return el("tr", { class: x.active ? null : "off" },
    el("td", { class: "name" }, el("i", { class: x.active ? `chip ${colour}` : "chip" }), el("b", {}, name), " ", el("small", {}, `ID ${id}`), small ? el("small", { class: "changed" }, ` · ${small}`) : null),
    el("td", {}, x.active ? el("button", {
      type: "button", class: "pin", "aria-pressed": String(Boolean(x.pinned)), "aria-label": `Закрепить долю: ${name}`,
      title: x.pinned ? "Доля закреплена, другие её не сдвинут" : "Закрепить долю", onclick: () => edit(flow, Shares.pin(lines, id)),
    }, x.pinned ? "🔒" : "🔓") : null),
    el("td", {}, x.active ? el("label", {}, el("input", {
      type: "number", min: 0, max: 100, step: 1, value: x.share, "aria-label": `Доля: ${name}`,
      onchange: (event) => {
        const value = event.target.value === "" ? NaN : Number(event.target.value);
        if (Number.isNaN(value)) event.target.value = x.share;
        else edit(flow, Shares.set(lines, id, value));
      },
    }), " %") : "0 %"),
    el("td", {}, x.active
      ? button("Выключить", () => {
          if (Shares.active(lines).length < 2) return toast("В потоке должен остаться хотя бы один активный оффер.", true);
          edit(flow, was ? Shares.turnOff(lines, id) : Shares.fill(lines.filter((o) => o.offer_id !== id)));
        }, "Трафик на него не пойдёт, вернуть можно в любой момент")
      : el("span", {}, button("Вернуть", () => edit(flow, Shares.turnOn(lines, id))), " ", button("✕", () => edit(flow, Shares.drop(lines, id)), "Убрать из потока совсем"))),
  );
}

function pickOffer(text) {
  const value = text.trim();
  const id = Number(value.match(/\[(\d+)\]$/)?.[1] ?? (/^\d+$/.test(value) ? value : NaN));
  if (state.offers.has(id)) return id;
  const same = [...state.offers.values()].filter((o) => o.name.toLowerCase() === value.toLowerCase());
  return same.length === 1 ? same[0].id : null;
}

function addForm(flow, lines) {
  const input = el("input", { list: "offers", placeholder: "Добавить оффер: название или ID", "aria-label": `Добавить оффер в поток ${flow.name}`, autocomplete: "off" });
  return el("form", { class: "add", onsubmit: (event) => {
    event.preventDefault();
    if (!input.value.trim()) return;
    const id = pickOffer(input.value);
    if (id === null) return toast("Такого оффера нет. Выберите из списка.", true);
    if (lines.some((x) => x.offer_id === id && x.active)) return toast("Этот оффер уже в потоке.", true);
    edit(flow, Shares.turnOn(lines, id));
    document.querySelector(`[data-flow="${flow.id}"] .add input`)?.focus();
  } }, input, el("button", { class: "btn" }, "Добавить"));
}

function saveBar(flow, lines) {
  const total = Shares.total(lines);
  const problem = total !== 100 ? `Сумма ${total} %, а нужно 100 %. Снимите один из замков.` : null;
  const go = el("button", { type: "button", class: "btn btn-primary", disabled: Boolean(problem), onclick: async (event) => {
    event.target.disabled = true;
    event.target.textContent = "Записываю…";
    await save(flow, lines);
  } }, "Записать в Keitaro");
  return el("div", { class: "save" },
    el("p", {}, problem ? el("b", {}, problem) : `Не записано: ${difference(flow.offers, lines)}`),
    el("div", {}, go, el("button", { type: "button", class: "btn", onclick: () => { state.drafts.delete(flow.id); render(); } }, "Отменить")));
}

async function save(flow, lines) {
  state.saving = true;
  try {
    const answer = await api("PUT", `/flows/${flow.id}/offers`, { base: plain(flow.offers), lines: plain(lines) });
    accept(answer.flow);
    toast("Записано в Keitaro и проверено.");
  } catch (error) {
    if (error.flow) accept(error.flow, error.code === "changed" ? lines : null);
    toast(error.message, true);
    render();
  }
  state.saving = false;
  loadHistory();
}

// В потоке уже другое: показываем новое состояние, а правки человека оставляем поверх, чтобы он решил сам.
function accept(flow, keep = null) {
  const at = state.flows.findIndex((f) => f.id === flow.id);
  if (at >= 0) state.flows[at] = flow;
  if (keep) state.drafts.set(flow.id, keep);
  else state.drafts.delete(flow.id);
  render();
}

function difference(before, after) {
  const parts = [];
  for (const x of after) {
    const was = before.find((o) => o.offer_id === x.offer_id), name = offerName(x.offer_id);
    if (!was) parts.push(x.active ? `+ ${name} ${x.share} %` : `+ ${name}: выключен`);
    else if (was.active && !x.active) parts.push(`${name}: выключен`);
    else if (!was.active && x.active) parts.push(`${name}: включён, ${x.share} %`);
    else if (was.share !== x.share) parts.push(`${name} ${was.share} → ${x.share} %`);
  }
  for (const was of before) if (!after.some((x) => x.offer_id === was.offer_id)) parts.push(`${offerName(was.offer_id)}: убран`);
  return parts.join(", ") || "без изменений";
}

/* ---------------------------------------------------------------- история */

function historyCard() {
  if (!state.history.length) return null;
  const last = new Map();
  state.history.forEach((h) => last.has(h.flow_id) || last.set(h.flow_id, h.id)); // вернуть можно последнее изменение потока
  return el("section", { class: "card history" }, el("h3", {}, "Что меняли отсюда"),
    el("ul", {}, ...state.history.map((h) => {
      const text = h.kind === "create" ? `Кампания создана, оффер ${offerName(h.after[0].offer_id)}` : `${h.flow_name}: ${h.kind === "undo" ? "возврат, " : ""}${difference(h.before, h.after)}`;
      return el("li", {}, el("time", {}, moment(h.at)), el("p", {}, text),
        h.kind !== "create" && last.get(h.flow_id) === h.id ? el("button", { type: "button", class: "btn btn-small", onclick: (event) => undo(h, event.target) }, "Вернуть как было") : null);
    })));
}

async function undo(change, button) {
  const flow = state.flows.find((f) => f.id === change.flow_id);
  if (flow && isDirty(flow)) return toast("Сначала запишите или отмените правки в этом потоке.", true);
  button.disabled = true;
  try {
    accept((await api("POST", `/changes/${change.id}/undo`)).flow);
    toast("Вернули как было.");
  } catch (error) {
    if (error.flow) accept(error.flow);
    toast(error.code === "changed" ? "После этого поток меняли в Keitaro, поэтому возвращать не стали." : error.message, true);
  }
  loadHistory();
}

/* ---------------------------------------------------------------- новая кампания */

const newId = () => `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
const codes = () => $("n-geo").value.toUpperCase().split(/[\s,;]+/).filter(Boolean);

$("btn-new").addEventListener("click", () => {
  $("new-form").reset();
  $("new-report").replaceChildren();
  $("n-geo-names").textContent = "";
  state.requestId = newId(); // один на открытое окно: повторный щелчок не создаст вторую кампанию
  $("dialog").showModal();
});
$("new-close").addEventListener("click", () => $("dialog").close());
$("n-geo").addEventListener("input", () => { $("n-geo-names").textContent = codes().map((c) => country(c) ?? `${c}?`).join(", "); });
$("new-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const offer_id = pickOffer($("n-offer").value);
  const wrong = codes().find((c) => !/^[A-Z]{2}$/.test(c));
  if (offer_id === null) return $("new-report").replaceChildren(note("t-bad", "Такого оффера нет. Выберите из списка."));
  if (wrong) return $("new-report").replaceChildren(note("t-bad", `Код страны это две латинские буквы, а здесь «${wrong}».`));
  $("new-report").replaceChildren();
  $("n-go").disabled = true;
  $("n-go").textContent = "Создаю…";
  try {
    const { id } = await api("POST", "/campaigns", {
      name: $("n-name").value.trim(), flow: $("n-flow").value.trim(), geo: codes(), offer_id, elsewhere: $("n-else").value.trim(), request_id: state.requestId,
    });
    if (!unsaved().length) state.id = id;
    $("dialog").close();
    $("search").value = "";
    if (unsaved().length) {
      state.campaigns = (await api("GET", "/campaigns")).campaigns; // чужой черновик на экране не трогаем
      renderList();
    } else await loadCampaigns();
    toast("Кампания создана и включена.");
  } catch (error) {
    $("new-report").replaceChildren(note("t-bad", error.message));
  }
  $("n-go").disabled = false;
  $("n-go").textContent = "Создать";
});

/* ---------------------------------------------------------------- события */

const fail = (error) => toast(error.message, true);
$("search").addEventListener("input", renderList);
$("btn-theme").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try {
    localStorage.setItem("campaigneditor-theme", next);
  } catch {
    // хранилище недоступно: тема останется до закрытия страницы
  }
});
window.addEventListener("beforeunload", (event) => { if (unsaved().length) event.preventDefault(); });
start().catch(fail);

// 記帳画面。表計算ソフトのように、Enter だけで続けて入力できるようにする。
//
// 最後の欄で Enter を押したとき、
//   貸借が一致していれば  → 確定して次の伝票へ
//   一致していなければ    → 同じ伝票に行を足して続ける
import { formatAmount, parseAmount, send, toHalfWidth } from "./common.js";

const $ = (selector) => document.querySelector(selector);
const form = $("#entry");
const linesBody = $("#lines");
const slipsBox = $("#slips");
const message = $("#message");
const yymm = form.dataset.yymm;

let accounts = []; // 科目。{code, input_key, name, is_active, …}
let notes = []; // 摘要の候補。新しく使った順
let editingId = null; // 修正中の伝票の id。新しい伝票なら null
let newDate = form.dataset.date; // 新しい伝票の日付の初期値
let saving = false;

// --- 行と欄 ------------------------------------------------------------------

const rows = () => [...linesBody.rows];
const field = (row, name) => row.querySelector(`[name=${name}]`);
const allInputs = () => [...linesBody.querySelectorAll("input")];

function addRow(line = {}) {
  const row = $("#line-template").content.firstElementChild.cloneNode(true);
  // 日付は伝票に 1 つなので、2 行目以降には欄を置かない
  if (linesBody.rows.length > 0) field(row, "date").remove();
  linesBody.append(row);
  for (const [name, value] of Object.entries(line)) {
    if (value === null) continue;
    const input = field(row, name);
    if (name.endsWith("_code")) setAccount(input, value);
    else input.value = name.endsWith("_amount") ? formatAmount(value) : value;
  }
  return row;
}

function readRow(row) {
  const line = {};
  for (const input of row.querySelectorAll("input")) {
    if (input.name === "date") continue;
    if (input.name.endsWith("_amount")) line[input.name] = parseAmount(input.value);
    // 科目に決まっていない文字があれば undefined にして、空欄と区別する
    else if (input.name.endsWith("_code")) line[input.name] = input.value.trim() ? (codeOf(input) ?? undefined) : null;
    else line[input.name] = input.value.trim();
  }
  return line;
}

const isEmpty = (line) => Object.values(line).every((v) => v === null || v === "");

function totals() {
  let debit = 0;
  let credit = 0;
  for (const row of rows()) {
    const line = readRow(row);
    debit += line.debit_amount ?? 0;
    credit += line.credit_amount ?? 0;
  }
  return { debit, credit, difference: debit - credit };
}

function showTotals() {
  const { debit, credit, difference } = totals();
  $("#totals").textContent =
    debit || credit
      ? `借方 ${formatAmount(debit)}　貸方 ${formatAmount(credit)}　差 ${formatAmount(Math.abs(difference))}`
      : "";
}

function say(text, isError = false) {
  message.textContent = text;
  message.className = isError ? "error" : "";
}

function focusOn(input) {
  input.focus();
  input.select();
}

// --- 科目 ---------------------------------------------------------------------
// 欄には科目名を表示し、番号は data-code に持つ。
// 入力キー（b など）か科目名の一部を打つと候補が出て、Enter で決まる。

// 日本語入力がオンのまま入力キーを打つと「u」は「う」、「ni」は「に」になる。
// よく起きるので、かなをローマ字に戻したものでも探す。
const ROMAJI = {
  あ: "a", い: "i", う: "u", え: "e", お: "o", か: "ka", さ: "sa", た: "ta", な: "na", は: "ha",
  ま: "ma", や: "ya", ら: "ra", わ: "wa", に: "ni", そ: "so", ん: "n", っ: "s",
};
const normalize = (text) => toHalfWidth(text).toLowerCase();
const toKey = (text) => normalize(text).replace(/[ぁ-ん]/g, (c) => ROMAJI[c] ?? c);

const codeOf = (input) => (input.dataset.code ? Number(input.dataset.code) : null);
const accountName = (code) => accounts.find((a) => a.code === code)?.name ?? "";

function setAccount(input, code) {
  input.dataset.code = code ?? "";
  input.value = accountName(code);
  input.classList.remove("invalid");
}

/** 入力に合う使用中の科目。入力キーか名前がちょうど一致するものを先頭にする。 */
function findAccounts(text) {
  const typed = normalize(text);
  const key = toKey(text);
  if (!typed) return [];
  const rank = (a) => {
    if (a.input_key === typed || a.input_key === key) return 0;
    if (normalize(a.name) === typed) return 1;
    if (normalize(a.name).includes(typed)) return 2;
    return a.input_key?.startsWith(key) ? 3 : 4;
  };
  return accounts
    .filter((a) => a.is_active && rank(a) < 4)
    .sort((a, b) => rank(a) - rank(b))
    .map((account) => ({ account, exact: rank(account) < 2 }));
}

/** 打たれた文字を科目に決める。1 つに決まらなければ false。 */
function resolveAccount(input) {
  if (codeOf(input) !== null) return true;
  if (!input.value.trim()) {
    input.classList.remove("invalid");
    return true;
  }
  const found = findAccounts(input.value);
  const ok = found.length === 1 || Boolean(found[0]?.exact);
  if (ok) setAccount(input, found[0].account.code);
  input.classList.toggle("invalid", !ok);
  return ok;
}

// --- 候補 ---------------------------------------------------------------------

let suggestion = null; // {input, list, items, active}。items は {text, detail, choose}

function closeSuggestions() {
  suggestion?.list.remove();
  suggestion = null;
}

function showSuggestions(input, items, active) {
  closeSuggestions();
  if (!items.length) return;
  const list = document.createElement("ul");
  list.className = "suggestions";
  list.setAttribute("role", "listbox");
  for (const [i, item] of items.entries()) {
    const li = document.createElement("li");
    li.setAttribute("role", "option");
    const detail = document.createElement("span");
    detail.textContent = item.detail;
    li.append(item.text, detail);
    // click より先に欄の blur が起きて候補が消えるので、mousedown で受ける
    li.addEventListener("mousedown", (e) => {
      e.preventDefault();
      suggestion.active = i;
      pickSuggestion();
    });
    list.append(li);
  }
  input.after(list);
  suggestion = { input, list, items, active };
  markActive();
}

function suggestAccounts(input) {
  const items = findAccounts(input.value).slice(0, 8).map(({ account }) => ({
    text: account.name,
    detail: account.input_key ?? "",
    choose: () => setAccount(input, account.code),
  }));
  // 科目は必ずどれかに決めるので、先頭を選んだ状態にして Enter だけで進めるようにする
  showSuggestions(input, items, 0);
}

function suggestNotes(input) {
  const text = normalize(input.value);
  const row = input.closest("tr");
  const side = input.name === "debit_note" ? "debit" : "credit";
  const typedCode = codeOf(field(row, `${side}_code`));
  const items = notes
    .filter((n) => text && n.side === side && normalize(n.note).includes(text))
    // 科目を入れてあれば、同じ科目で使った候補を先に出す（sort は元の順を保つ）
    .sort((a, b) => (b[`${side}_code`] === typedCode) - (a[`${side}_code`] === typedCode))
    .slice(0, 8)
    .map((n) => ({
      text: n.note,
      detail: `${accountName(n.debit_code) || "―"} / ${accountName(n.credit_code) || "―"}`,
      // 摘要と、空いている科目の欄に前回の科目を入れる
      choose: () => {
        input.value = n.note;
        for (const name of ["debit_code", "credit_code"]) {
          if (!field(row, name).value && n[name]) setAccount(field(row, name), n[name]);
        }
      },
    }));
  // 摘要は自由に書けるので、矢印キーで選ぶまでは何も選んでいない状態にする
  showSuggestions(input, items, -1);
}

function markActive() {
  [...suggestion.list.children].forEach((li, i) =>
    li.setAttribute("aria-selected", String(i === suggestion.active)),
  );
}

function moveSuggestion(step) {
  const count = suggestion.items.length;
  const from = suggestion.active < 0 && step < 0 ? 0 : suggestion.active;
  suggestion.active = (from + step + count) % count;
  markActive();
}

function pickSuggestion() {
  const { input, items, active } = suggestion;
  items[active].choose();
  closeSuggestions();
  advance(input);
}

// --- 移動と保存 ----------------------------------------------------------------

function moveField(input, step) {
  const inputs = allInputs();
  const next = inputs[inputs.indexOf(input) + step];
  if (next) focusOn(next);
}

/** Enter で進む。最後の欄なら、確定するか行を足す。 */
function advance(input) {
  if (input.name === "credit_code") finishRow(input.closest("tr"));
  else moveField(input, 1);
}

/** 最後の欄で Enter を押したとき。 */
function finishRow(row) {
  const next = row.nextElementSibling;
  if (next) return focusOn(field(next, "debit_code"));
  const { difference } = totals();
  if (difference === 0) return save(true);
  if (isEmpty(readRow(row))) return say("借方と貸方が一致していません", true);
  focusOn(field(addRow(), "debit_code"));
  say(`${difference > 0 ? "貸方" : "借方"}があと ${formatAmount(Math.abs(difference))} 円足りません。続けて入力してください`);
}

function rejectAccount(input) {
  focusOn(input);
  say(
    findAccounts(input.value).length
      ? `「${input.value}」に合う科目が複数あります。候補から選んでください`
      : `「${input.value}」に合う科目はありません`,
    true,
  );
}

async function save(confirm) {
  if (saving) return;
  closeSuggestions();
  for (const input of allInputs()) {
    if (input.name.endsWith("_code") && !resolveAccount(input)) return rejectAccount(input);
    if (input.name.endsWith("_amount") && !((parseAmount(input.value) ?? 0) >= 0)) {
      input.classList.add("invalid");
      focusOn(input);
      return say("金額は 0 以上の整数で入力してください", true);
    }
  }
  const lines = rows().map(readRow).filter((line) => !isEmpty(line));
  if (!lines.length) return say("まだ何も入力されていません", true);

  const date = field(rows()[0], "date").value;
  saving = true;
  try {
    const result = await send(
      editingId === null ? "POST" : "PUT",
      editingId === null ? `/api/months/${yymm}/slips` : `/api/slips/${editingId}`,
      { date, lines, confirm },
    );
    if (editingId === null) newDate = result.date;
    startNew();
    await refresh();
    markSaved(result.id);
    say(`${result.date} の伝票を${confirm ? "確定しました" : "仮で保存しました"}。${result.notice}`);
  } catch (error) {
    say(error.message, true);
  } finally {
    saving = false;
  }
}

/** 一覧と摘要の候補を、保存後の内容にする。 */
async function refresh() {
  const [html, data] = await Promise.all([
    fetch(`/months/${yymm}/slips`).then((r) => r.text()),
    fetch("/api/entry-data").then((r) => r.json()),
  ]);
  slipsBox.innerHTML = html;
  ({ accounts, notes } = data);
}

const slipRows = () => [...slipsBox.querySelectorAll("[data-slip]")];
const slipData = (el) => JSON.parse(el.dataset.slip);

function markSaved(id) {
  const el = slipRows().find((s) => slipData(s).id === id);
  el?.classList.add("saved");
  el?.scrollIntoView({ block: "center" });
}

/** 入力欄を空にして、新しい伝票の入力に戻る。 */
function startNew() {
  editingId = null;
  closeSuggestions();
  linesBody.replaceChildren();
  field(addRow(), "date").value = newDate;
  $("#mode").textContent = "新しい伝票";
  $("#delete").hidden = true;
  slipsBox.querySelector(".editing")?.classList.remove("editing");
  showTotals();
  focusOn(field(rows()[0], "date"));
}

const hasInput = () => editingId !== null || rows().some((row) => !isEmpty(readRow(row)));

function startEdit(el) {
  if (editingId === null && hasInput()) {
    focusOn(allInputs().at(-1));
    return say("入力中の伝票があります。保存するか、Esc で消してから選んでください", true);
  }
  const slip = slipData(el);
  startNew();
  editingId = slip.id;
  linesBody.replaceChildren();
  slip.lines.forEach((line) => addRow(line));
  field(rows()[0], "date").value = slip.date;
  $("#mode").textContent = "伝票を修正中";
  $("#delete").hidden = false;
  el.classList.add("editing");
  showTotals();
  say("");
  focusOn(field(rows()[0], "date"));
}

async function removeSlip(id) {
  if (!window.confirm("この伝票を削除しますか？元には戻せません。")) return;
  try {
    await send("DELETE", `/api/slips/${id}`);
    startNew();
    await refresh();
    say("伝票を削除しました");
  } catch (error) {
    say(error.message, true);
  }
}

// --- 入力欄の操作 ---------------------------------------------------------------

form.addEventListener("keydown", (e) => {
  // 日本語入力の変換を確定する Enter を「次の欄」と取り違えない
  if (e.isComposing || e.keyCode === 229) return;
  const input = e.target;
  if (e.ctrlKey && e.key.toLowerCase() === "s") {
    e.preventDefault();
    return save(true);
  }
  if (e.key === "Escape") {
    e.preventDefault();
    if (suggestion) return closeSuggestions();
    startNew();
    return say("");
  }
  if (input.tagName !== "INPUT") return;
  const row = input.closest("tr");
  if (e.key === "Enter") {
    e.preventDefault();
    if (e.ctrlKey) return save(false);
    if (e.shiftKey) return moveField(input, -1);
    if (suggestion?.active >= 0) return pickSuggestion();
    if (input.name.endsWith("_code") && !resolveAccount(input)) return rejectAccount(input);
    return advance(input);
  }
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const step = e.key === "ArrowDown" ? 1 : -1;
    if (suggestion) return moveSuggestion(step);
    const target = step > 0 ? row.nextElementSibling : row.previousElementSibling;
    if (target) return focusOn(field(target, input.name) ?? field(target, "debit_code"));
    if (step < 0) slipRows().at(-1)?.focus();
  }
});

form.addEventListener("input", (e) => {
  if (e.target.tagName !== "INPUT") return;
  e.target.classList.remove("invalid");
  if (e.target.name.endsWith("_code")) {
    e.target.dataset.code = ""; // 打ち直したら、決まっていた科目を取り消す
    suggestAccounts(e.target);
  }
  if (e.target.name.endsWith("_note")) suggestNotes(e.target);
  if (e.target.name.endsWith("_amount")) showTotals();
});

let amountBefore = null; // 借方金額を直す前の値

form.addEventListener("focusin", (e) => {
  const input = e.target;
  if (!input.name?.endsWith("_amount")) return;
  const row = input.closest("tr");
  const { difference } = totals();
  if (input.name === "debit_amount") amountBefore = parseAmount(input.value);
  if (input.value !== "") return;
  // 足りない側の金額を先に入れておく。違えば、そのまま打てば置き換わる
  if (input.name === "credit_amount" && difference > 0) input.value = formatAmount(difference);
  if (input.name === "debit_amount" && difference < 0 && field(row, "debit_code").value) {
    input.value = formatAmount(-difference);
  }
  input.select();
  showTotals();
});

form.addEventListener("focusout", (e) => {
  const input = e.target;
  if (suggestion?.input === input) closeSuggestions();
  if (input.name?.endsWith("_code")) resolveAccount(input);
  if (!input.name?.endsWith("_amount")) return;
  const value = parseAmount(input.value);
  input.classList.toggle("invalid", value === undefined || value < 0);
  if (value === undefined) return;
  input.value = formatAmount(value);
  // 借方と貸方が同額だった行の借方を直したら、貸方もそろえる
  if (input.name === "debit_amount" && value !== null && amountBefore !== null && value !== amountBefore) {
    const credit = field(input.closest("tr"), "credit_amount");
    if (parseAmount(credit.value) === amountBefore) credit.value = formatAmount(value);
  }
  showTotals();
});

form.addEventListener("submit", (e) => e.preventDefault());
$("#save").addEventListener("click", () => save(true));
$("#save-draft").addEventListener("click", () => save(false));
$("#cancel").addEventListener("click", () => { startNew(); say(""); });
$("#delete").addEventListener("click", () => removeSlip(editingId));

// --- 一覧の操作 ----------------------------------------------------------------

slipsBox.addEventListener("click", (e) => {
  const el = e.target.closest("[data-slip]");
  if (el) startEdit(el);
});

slipsBox.addEventListener("keydown", (e) => {
  const el = e.target.closest("[data-slip]");
  if (!el) return;
  const all = slipRows();
  const i = all.indexOf(el);
  const actions = {
    ArrowUp: () => all[i - 1]?.focus(),
    ArrowDown: () => (all[i + 1] ? all[i + 1].focus() : focusOn(allInputs()[0])),
    Enter: () => startEdit(el),
    Delete: () => removeSlip(slipData(el).id),
    Escape: () => focusOn(allInputs()[0]),
  };
  if (!actions[e.key]) return;
  e.preventDefault();
  actions[e.key]();
});

window.addEventListener("beforeunload", (e) => {
  if (hasInput()) e.preventDefault();
});


// --- 通勤 ---------------------------------------------------------------------

$("#commute")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (saving) return;
  const { route_id: route, dates } = e.target.elements;
  saving = true;
  try {
    const result = await send("POST", `/api/months/${yymm}/commutes`, {
      route_id: Number(route.value),
      dates: dates.value,
    });
    dates.value = "";
    await refresh();
    say(result.message);
  } catch (error) {
    say(error.message, true);
  } finally {
    saving = false;
  }
  dates.focus();
});

await refresh();
startNew();
window.scrollTo(0, document.body.scrollHeight);

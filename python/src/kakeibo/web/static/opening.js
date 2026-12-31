import { formatAmount, parseAmount, send, toHalfWidth } from "./common.js";

const form = document.querySelector("#opening");
const message = document.querySelector("#message");

function showError(text, input) {
  message.textContent = text;
  message.className = "error";
  input?.focus();
}

form.addEventListener("change", (e) => {
  if (!e.target.classList.contains("balance")) return;
  const value = parseAmount(e.target.value);
  e.target.classList.toggle("invalid", value === undefined);
  if (value !== undefined) e.target.value = formatAmount(value);
});

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const balances = {};
  for (const input of form.querySelectorAll(".balance")) {
    const value = parseAmount(input.value);
    if (value === undefined) return showError("金額は整数で入力してください", input);
    if (value !== null) balances[input.name] = value;
  }
  try {
    const yymm = toHalfWidth(form.elements.yymm.value);
    location.href = (await send("PUT", "/api/opening", { yymm, balances })).next;
  } catch (error) {
    showError(error.message);
  }
});

// 口座の追加。入力中の残高が消えないように、画面を読み直さずに欄を足す
const adding = document.querySelector("#new-account");
const addButton = adding.querySelector("button");
const field = (name) => adding.querySelector(`[data-field=${name}]`);

addButton.addEventListener("click", async () => {
  const category = field("category").value;
  const name = field("name").value.trim();
  addButton.disabled = true;
  try {
    const result = await send("POST", "/api/accounts", {
      name, category, input_key: field("input_key").value,
    });
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.className = "num balance";
    input.name = result.code;
    input.inputMode = "numeric";
    label.append(`${name} `, input);
    form.querySelector(`[data-category=${category}]`).append(label);
    field("name").value = field("input_key").value = "";
    message.textContent = result.message;
    message.className = "";
    input.focus();
  } catch (error) {
    showError(error.message, field("name"));
  } finally {
    addButton.disabled = false;
  }
});

// 追加の欄で Enter を押したら、開始残高の保存ではなく追加にする
adding.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.isComposing || e.keyCode === 229 || e.target.tagName !== "INPUT") return;
  e.preventDefault();
  addButton.click();
});

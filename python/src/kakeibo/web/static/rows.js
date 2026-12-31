// マスタとバックアップの画面。1 行の入力をまとめて送り、終わったら画面を読み直す。
//
// data-row   … 1 件分の範囲。data-url に送り先を書く（data-next があれば、終わった後に開く）
// data-method … 押すと送るボタン。data-confirm があれば先に確認する
import { parseAmount, send } from "./common.js";
import { keepMessage } from "./flash.js";

const message = document.querySelector("#message");

function showError(text) {
  message.textContent = text;
  message.className = "error";
  message.scrollIntoView({ block: "center" });
}

function readRow(row) {
  const body = {};
  for (const input of row.querySelectorAll("[name]")) {
    const { type } = input.dataset;
    if (input.required && !input.value.trim()) throw new Error(`${input.ariaLabel}を入力してください`);
    if (input.type === "checkbox") body[input.name] = input.checked;
    else if (type === "optional") body[input.name] = input.value || null;
    else if (type === "number") {
      if (!input.value) throw new Error(`${input.ariaLabel}を選んでください`);
      body[input.name] = Number(input.value);
    } else if (type === "amount") {
      const value = parseAmount(input.value);
      if (value === undefined || value < 0) throw new Error(`${input.ariaLabel}は 0 以上の整数で入力してください`);
      body[input.name] = value;
    } else body[input.name] = input.value;
  }
  return body;
}

document.addEventListener("click", async (e) => {
  const button = e.target.closest("[data-method]");
  if (!button) return;
  const row = button.closest("[data-row]");
  if (button.dataset.confirm && !window.confirm(button.dataset.confirm)) return;
  button.disabled = true;
  try {
    const { method } = button.dataset;
    const result = await send(method, row.dataset.url, method === "DELETE" ? undefined : readRow(row));
    keepMessage(result.message);
    if (row.dataset.next) location.href = row.dataset.next;
    else location.reload();
  } catch (error) {
    showError(error.message);
    button.disabled = false;
  }
});

// 行の中で Enter を押したら、その行の最初のボタン（保存か追加）を押したことにする
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.isComposing || e.keyCode === 229 || e.target.tagName !== "INPUT") return;
  e.target.closest("[data-row]")?.querySelector("[data-method]").click();
});

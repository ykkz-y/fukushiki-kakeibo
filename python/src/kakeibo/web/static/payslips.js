// 給与明細の画面。入力しながら合計を確かめられるようにする。
// ここの合計は表示だけに使い、保存する値と伝票の金額は DB が計算する。
import { formatAmount, parseAmount, send } from "./common.js";
import { keepMessage } from "./flash.js";

const message = document.querySelector("#message");

function showError(text) {
  message.textContent = text;
  message.className = "error";
  message.scrollIntoView({ block: "center" });
}

function showTotals(form) {
  const totals = {};
  for (const group of form.querySelectorAll("[data-group]")) {
    totals[group.dataset.group] = [...group.querySelectorAll(".amount")].reduce(
      (sum, input) => sum + Number(input.dataset.sign) * (parseAmount(input.value) ?? 0),
      0,
    );
  }
  totals.gross_total = totals.taxable_total + totals.nontaxable_total;
  totals.net_pay = totals.gross_total - totals.deduction_total - totals.tax_total;
  for (const output of form.querySelectorAll("[data-total]")) {
    output.textContent = formatAmount(totals[output.dataset.total]);
  }
}

async function run(method, url, body) {
  try {
    const result = await send(method, url, body);
    keepMessage(result.message);
    location.reload();
  } catch (error) {
    showError(error.message);
  }
}

for (const form of document.querySelectorAll(".payslip")) {
  const amounts = [...form.querySelectorAll(".amount")];
  showTotals(form);

  form.addEventListener("input", () => showTotals(form));
  form.addEventListener("change", (e) => {
    if (!e.target.classList.contains("amount")) return;
    const value = parseAmount(e.target.value);
    e.target.classList.toggle("invalid", value === undefined);
    if (value !== undefined) e.target.value = formatAmount(value);
  });

  // Enter で次の欄へ進む。最後の欄では保存する
  form.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229 || e.target.tagName === "BUTTON") return;
    e.preventDefault();
    const fields = [...form.querySelectorAll("input, select")];
    const next = fields[fields.indexOf(e.target) + (e.shiftKey ? -1 : 1)];
    if (next) {
      next.focus();
      next.select?.();
    } else if (!e.shiftKey) form.requestSubmit();
  });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const items = {};
    for (const input of amounts) {
      const value = parseAmount(input.value);
      if (value === undefined) {
        input.focus();
        return showError("金額は整数で入力してください");
      }
      items[input.name] = value ?? 0;
    }
    run("PUT", form.dataset.url, {
      kind: form.dataset.kind,
      pay_date: form.elements.pay_date.value,
      deposit_code: Number(form.elements.deposit_code.value),
      items,
    });
  });

  form.querySelector(".copy")?.addEventListener("click", () => {
    const previous = JSON.parse(form.dataset.previous);
    for (const input of amounts) input.value = formatAmount(previous[input.name] || null);
    showTotals(form);
  });

  form.querySelector(".delete")?.addEventListener("click", () => {
    if (window.confirm("この明細と、その伝票を削除しますか？")) run("DELETE", form.dataset.delete);
  });
}

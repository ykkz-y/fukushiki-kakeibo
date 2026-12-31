// 一覧の費目別の列を、まとめて開閉する。開いたかどうかは、ウィンドウを閉じるまで覚えておく。
const button = document.querySelector("#fold");
const table = document.querySelector("#months");
const KEY = "expenses-open";

function show(open) {
  table.classList.toggle("folded", !open);
  button.setAttribute("aria-expanded", open);
  button.textContent = open ? "費目別を閉じる" : "費目別を開く";
}

button?.addEventListener("click", () => {
  const open = table.classList.contains("folded");
  sessionStorage.setItem(KEY, open ? "1" : "");
  show(open);
});
if (button && sessionStorage.getItem(KEY)) show(true);

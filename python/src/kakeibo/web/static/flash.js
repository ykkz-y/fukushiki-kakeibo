// 画面を読み直したり移ったりした後に、直前の操作の結果を見せる。
const FLASH = "kakeibo-message";

export const keepMessage = (text) => sessionStorage.setItem(FLASH, text);

const box = document.querySelector("#message");
const text = sessionStorage.getItem(FLASH);
if (box && text) {
  box.textContent = text;
  sessionStorage.removeItem(FLASH);
}

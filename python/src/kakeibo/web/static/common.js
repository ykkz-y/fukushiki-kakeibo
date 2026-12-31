// 記帳と開始残高の画面で共通に使う関数。

/** 全角で打たれた英数字や記号を半角にする。 */
export const toHalfWidth = (text) => text.normalize("NFKC").trim();

/** 金額の入力を整数にする。空欄は null、読み取れなければ undefined。 */
export function parseAmount(text) {
  const s = toHalfWidth(text).replace(/[,、¥\\円\s]/g, "");
  if (s === "") return null;
  return /^-?\d{1,12}$/.test(s) ? Number(s) : undefined;
}

export const formatAmount = (value) => (value === null ? "" : value.toLocaleString("ja-JP"));

/** JSON を送り、結果を返す。失敗したら、画面に出せるメッセージの Error を投げる。 */
export async function send(method, url, body) {
  let response;
  try {
    response = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("通信できませんでした。家計簿が起動しているか確認してください");
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.message ?? result.detail ?? `保存できませんでした（${response.status}）`);
  }
  return result;
}

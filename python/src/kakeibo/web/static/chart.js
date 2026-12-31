// 一覧の折れ線グラフ。SVG を直接組み立てる。
// 同じ数字はすべて下の表にもあるので、グラフは変化の形を見るためのもの。
const box = document.querySelector("#chart");
const source = document.querySelector("#chart-data");

const HEIGHT = 340;
const PAD = { top: 12, right: 20, bottom: 30, left: 76 };
const yen = (value) => value.toLocaleString("ja-JP");

function svg(name, attributes, parent) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
  parent?.append(el);
  return el;
}

function html(name, className, text, parent) {
  const el = document.createElement(name);
  el.className = className;
  el.textContent = text;
  parent.append(el);
  return el;
}

/** 目盛りを 1・2・5 の倍数の切りのよい間隔にする。0 は必ず入れる。 */
function ticks(values) {
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const rough = (high - low || 1) / 5;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = Math.max(1, [1, 2, 5, 10].find((n) => n * power >= rough) * power);
  const result = [];
  for (let v = Math.floor(low / step) * step; v < high + step; v += step) result.push(v);
  return result;
}

function draw(data) {
  const { months, titles, series } = data;
  const last = months.length - 1;
  const width = box.clientWidth;
  const scale = ticks(series.flatMap((s) => s.values));
  const bottom = scale[0];
  const top = scale.at(-1);
  const plotWidth = width - PAD.left - PAD.right;
  const plotHeight = HEIGHT - PAD.top - PAD.bottom;
  const x = (i) => PAD.left + (last ? (plotWidth * i) / last : plotWidth / 2);
  const y = (v) => PAD.top + (plotHeight * (top - v)) / (top - bottom);

  box.replaceChildren();
  const legend = html("ul", "legend", "", box);
  series.forEach((s, n) => {
    const li = html("li", "", "", legend);
    html("i", `key s${n + 1}`, "", li);
    li.append(s.name);
  });

  const root = svg("svg", {
    width, height: HEIGHT, tabindex: 0, role: "img",
    "aria-label": "資産の推移。左右の矢印キーで月を選べます。数値は下の表にもあります",
  }, box);

  // 1 万円以上の軸は「万」でまとめる
  const inMan = Math.max(top, -bottom) >= 10_000;
  for (const v of scale) {
    svg("line", { class: v === 0 ? "zero-line" : "grid", x1: PAD.left, x2: width - PAD.right, y1: y(v), y2: y(v) }, root);
    svg("text", { x: PAD.left - 8, y: y(v) + 4, "text-anchor": "end" }, root).textContent =
      v === 0 ? "0" : inMan ? `${yen(v / 10_000)}万` : yen(v);
  }
  // 月の文字が重ならない間隔で、最新の月から逆にたどって付ける
  const every = Math.max(1, Math.ceil((last + 1) / Math.max(1, Math.floor(plotWidth / 56))));
  for (let i = last; i >= 0; i -= every) {
    svg("text", { x: x(i), y: HEIGHT - 8, "text-anchor": "middle" }, root).textContent = months[i];
  }

  const crosshair = svg("line", { class: "crosshair", y1: PAD.top, y2: HEIGHT - PAD.bottom, visibility: "hidden" }, root);
  // 先に書いた線ほど下に隠れるので、総資産が一番上に来るよう逆順に描く
  const dots = series.map((s, n) => ({ s, n })).reverse().map(({ s, n }) => {
    svg("polyline", { class: `line s${n + 1}`, points: s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ") }, root);
    return { s, dot: svg("circle", { class: `dot s${n + 1}`, r: 5, cx: x(last), cy: y(s.values[last]) }, root) };
  });

  const tooltip = html("div", "tooltip", "", box);
  tooltip.hidden = true;
  let current = last;

  function select(i) {
    current = Math.max(0, Math.min(last, i));
    crosshair.setAttribute("x1", x(current));
    crosshair.setAttribute("x2", x(current));
    crosshair.setAttribute("visibility", "visible");
    for (const { s, dot } of dots) {
      dot.setAttribute("cx", x(current));
      dot.setAttribute("cy", y(s.values[current]));
    }
    tooltip.replaceChildren();
    html("p", "", titles[current], tooltip);
    series.forEach((s, n) => {
      const row = html("p", "", "", tooltip);
      html("i", `key s${n + 1}`, "", row);
      html("b", "", yen(s.values[current]), row);
      html("span", "", s.name, row);
    });
    tooltip.hidden = false;
    // 右半分では左側に出し、枠からはみ出さないようにする
    const left = x(current) > width / 2 ? x(current) - tooltip.offsetWidth - 14 : x(current) + 14;
    tooltip.style.left = `${Math.max(0, left)}px`;
  }

  function clear() {
    tooltip.hidden = true;
    crosshair.setAttribute("visibility", "hidden");
    for (const { s, dot } of dots) {
      dot.setAttribute("cx", x(last));
      dot.setAttribute("cy", y(s.values[last]));
    }
    current = last;
  }

  root.addEventListener("pointermove", (e) => {
    const position = e.clientX - root.getBoundingClientRect().left - PAD.left;
    select(last ? Math.round((position / plotWidth) * last) : 0);
  });
  root.addEventListener("pointerleave", clear);
  root.addEventListener("focus", () => select(current));
  root.addEventListener("blur", clear);
  root.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!step) return;
    e.preventDefault();
    select(current + step);
  });
}

if (source) {
  const data = JSON.parse(source.textContent);
  let drawnWidth = 0;
  new ResizeObserver(() => {
    if (box.clientWidth === drawnWidth) return;
    drawnWidth = box.clientWidth;
    draw(data);
  }).observe(box);
}

// Plain sentences about numbers, and the one number format they and the cards use.
// A line-by-line port of backend/src/koc_review/analysis/say.py (see there for the rules);
// tests/test_plain_language.py checks that both give the same sentences.
export const SIX = 6;
const TREND_STATES = ["better", "steady", "worse", "up", "down", "same"];
const TIME_UNITS = { days: "days", hours: "hours", minutes: "min" };

const jsRound = x => Math.floor(x + 0.5);
export function group(n) {
  const s = String(Math.abs(n));
  let head = s.slice(0, -3);
  const tail = s.slice(-3), parts = [];
  while (head.length > 2) { parts.unshift(head.slice(-2)); head = head.slice(0, -2); }
  if (head) parts.unshift(head);
  return (n < 0 ? "-" : "") + [...parts, tail].join(",");
}
const dec = (x, places) => (jsRound(x * 10 ** places) / 10 ** places).toFixed(places);
function pctNumber(p) {
  const r1 = jsRound(p * 10) / 10;
  if (Math.abs(r1) < 10 && r1 !== jsRound(r1)) return r1.toFixed(1);
  return String(jsRound(p));
}
function money(a) {
  if (a >= 1e5) {
    const lakh = jsRound(a / 1e4) / 10;
    if (a >= 1e7 || lakh >= 100) return dec(a / 1e7, 2) + " Cr";
    return lakh.toFixed(1) + " L";
  }
  return group(jsRound(a));
}

// the number as the page shows it: rounded for reading
export function fmt(v, f) {
  if (v == null || Number.isNaN(v)) return "—";
  const a = Math.abs(v), sign = v < 0 ? "-" : "";
  if (f === "percent") return pctNumber(v * 100) + "%";
  if (f === "currency") return (jsRound(a) ? sign : "") + "₹" + money(a);
  if (TIME_UNITS[f]) return `${dec(v, 1)} ${TIME_UNITS[f]}`;
  if (a >= 1e5) return sign + money(a);
  const r1 = jsRound(v * 10) / 10;
  if (a < 100 && r1 !== jsRound(r1)) return r1.toFixed(1);
  return group(jsRound(v));
}
// the exact value, for tooltips only
export function exact(v, f) {
  if (v == null || Number.isNaN(v)) return "";
  if (f === "percent") return (v * 100).toFixed(2) + "%";
  if (f === "currency") return (v < 0 ? "-" : "") + "₹" + group(jsRound(Math.abs(v)));
  if (TIME_UNITS[f]) return `${v.toFixed(2)} ${TIME_UNITS[f]}`;
  return Number.isInteger(v) ? group(v) : v.toFixed(2);
}
export const per100 = v => v == null ? "—" : pctNumber(v * 100);
// "▲ 36%" / "▼ 12%" / "0%"
export function changeText(p) {
  if (p == null || !Number.isFinite(p)) return "";
  const r = jsRound(Math.abs(p));
  return r === 0 ? "0%" : `${p > 0 ? "▲" : "▼"} ${r}%`;
}

// ---------- names and months ----------
// first words that keep their capital inside a sentence
const PROPER = new Set(["Google", "Amazon", "Instagram", "Facebook", "Meta", "Bitespeed", "Kwik", "Banjara", "Hyderabad"]);
const isLower = s => s.length > 0 && s === s.toLowerCase() && s !== s.toUpperCase();
export function sayName(k) {
  const name = k.name.replace(/\s*(?:%|\(%\)|\(₹\))$/, "").trim();
  const first = name.split(/[\s\-→/]/)[0];
  if (name.length < 2 || PROPER.has(first) || !isLower(first.slice(1))) return name;
  return name[0].toLowerCase() + name.slice(1);
}
export function monthWord(monthsFull, i, b) {
  const n = monthsFull[i];
  return n.split(" ").pop() === monthsFull[b].split(" ").pop() ? n.split(" ")[0] : n;
}
const cap = s => s.slice(0, 1).toUpperCase() + s.slice(1);

// ---------- templates ----------
export function defaultTemplate(k, kind) {
  return {
    up: "{Name} went up to {value} in {month}, from {base} in {base_month}.",
    down: "{Name} went down to {value} in {month}, from {base} in {base_month}.",
    same: "{Name} stayed about the same at {value}, close to {base} in {base_month}.",
    only: "In {month}, {name} came to {value}.",
  }[kind];
}
export const template = (k, kind) => ((k.say || {})[kind] || "").trim() || defaultTemplate(k, kind);
export function fill(tpl, vals) {
  let missing = false;
  const out = tpl.replace(/\{(\w+)\}/g, (_, key) => {
    const v = vals[key];
    if (v == null) { missing = true; return ""; }
    return v;
  });
  return missing ? null : cap(out);
}
const at = (s, i) => s != null && i >= 0 && i < s.length ? s[i] : null;
export function values(k, r, b, monthsFull, baseI) {
  const f = k.format, pc = f === "percent", name = sayName(k);
  const out = {
    value: r.value != null ? fmt(r.value, f) : null,
    base: r.base != null ? fmt(r.base, f) : null,
    per100: pc && r.value != null ? per100(r.value) : null,
    base_per100: pc && r.base != null ? per100(r.base) : null,
    month: monthsFull[b].split(" ")[0],
    base_month: baseI != null && baseI >= 0 && baseI < monthsFull.length ? monthWord(monthsFull, baseI, b) : null,
    name, Name: cap(name), num: null, den: null,
  };
  const num = at(k.num, b), den = at(k.den, b);
  if (num != null && den != null) {
    out.num = fmt(num, k.num_format || "number");
    out.den = fmt(den, k.den_format || "number");
  }
  return out;
}
export const say = (k, kind, vals) => fill(template(k, kind), vals) || fill(defaultTemplate(k, kind), vals) || "";

// ---------- history: highs, lows and runs ----------
export function history(k, r, b, monthsFull, runs = true) {
  const first = r.first;
  if (k.housekeeping || first == null || r.value == null) return "";
  if (!TREND_STATES.includes(r.state) && r.state !== "no_base") return "";
  const span = b - first + 1;
  if (span === 1) return "This is the first month we have figures for.";
  const out = [], rec = r.record, six = r.six;
  if (rec && (rec.at_high || rec.at_low)) out.push(`That's the ${rec.at_high ? "highest" : "lowest"} in ${rec.months} months.`);
  else if (six && (six.at_high || six.at_low)) {
    const word = six.at_high ? "highest" : "lowest";
    out.push(span < SIX ? `That's the ${word} since ${monthWord(monthsFull, first, b)}.` : `That's the ${word} in ${SIX} months.`);
  }
  const m = r.momentum;
  if (runs && m && m.since != null)
    out.push(`It has ${m.dir === "improving" ? "improved" : "got worse"} every month since ${monthWord(monthsFull, m.since, b)}.`);
  return out.join(" ");
}

// ---------- the sentences ----------
export function reason(k, r, b, monthsFull, baseI) {
  const month = monthsFull[b].split(" ")[0];
  switch (r.state) {
    case "no_base": return `There is no ${baseI != null && baseI >= 0 && baseI < monthsFull.length ? monthsFull[baseI] : "the other month"} figure to compare with.`;
    case "not_settled": return `${month}'s figures are still coming in, so it is too early to judge.`;
    case "to_confirm": return "This is a new number. It still has to be checked against Power BI.";
    case "no_data": return `There is no ${monthsFull[b]} figure.`;
    case "no_source": return "There is no data source for this number yet.";
    case "error": return "There was a problem reading this number.";
    default: return "";
  }
}
const kindOf = r => (r.state === "steady" || r.state === "same") ? "same"
  : r.value > r.base ? "up" : r.value < r.base ? "down" : "same";

export function compareSentence(k, r, b, monthsFull, baseI) {
  const vals = values(k, r, b, monthsFull, baseI), st = r.state;
  const loose = ["info", "action", "not_judged"].includes(st);
  const comparable = r.value != null && r.base != null && vals.base_month != null;
  let text;
  if (TREND_STATES.includes(st) || (loose && comparable)) text = say(k, kindOf(r), vals);
  else if (loose && r.value != null) text = say(k, "only", vals);
  else text = reason(k, r, b, monthsFull, baseI);
  return `${text} ${history(k, r, b, monthsFull)}`.trim();
}
export function onlySentence(k, r, b, monthsFull) {
  if (r.value == null) return reason(k, r, b, monthsFull, null);
  return `${say(k, "only", values(k, r, b, monthsFull, null))} ${history(k, r, b, monthsFull, false)}`.trim();
}
export function summarySentence(sm, baseName) {
  if (!sm.judged || !baseName) return baseName ? `There is no ${baseName} data to compare with.` : "There is nothing to compare with.";
  const parts = [[sm.better, "got better"], [sm.steady, "stayed about the same"], [sm.worse, "got worse"]].filter(p => p[0]);
  const words = parts.map(([n, w]) => `${n} ${w}`);
  words[0] = `${parts[0][0]} number${parts[0][0] === 1 ? "" : "s"} ${parts[0][1]}`;
  const text = words.length === 1 ? words[0] : words.slice(0, -1).join(", ") + " and " + words[words.length - 1];
  return `Compared with ${baseName}, ${text}.`;
}

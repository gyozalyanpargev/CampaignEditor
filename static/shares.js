"use strict";
// Доли офферов. Чистые функции без экрана: их же проверяют тесты.
// Правило одно: закреплённая доля стоит на месте, остальные делят оставшееся, сохраняя пропорции между собой.

const Shares = {
  active: (lines) => lines.filter((x) => x.active),
  total: (lines) => Shares.active(lines).reduce((sum, x) => sum + x.share, 0),

  // Раскладывает rest целыми процентами по весам. Лишние единицы достаются тем, у кого больше остаток.
  split(rest, weights) {
    const sum = weights.reduce((a, b) => a + b, 0);
    const exact = weights.map((w) => (sum ? (rest * w) / sum : rest / weights.length));
    const whole = exact.map((x) => Math.floor(x + 1e-9));
    let left = rest - whole.reduce((a, b) => a + b, 0);
    const order = exact.map((x, i) => [x - whole[i], i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
    for (const [, i] of order) if (left-- > 0) whole[i] += 1;
    return whole;
  },

  // equal: поровну, иначе с прежними пропорциями
  fill(lines, equal = false) {
    const free = lines.filter((x) => x.active && !x.pinned);
    const held = lines.filter((x) => x.active && x.pinned).reduce((sum, x) => sum + x.share, 0);
    const parts = Shares.split(Math.max(100 - held, 0), free.map((x) => (equal ? 1 : x.share)));
    return lines.map((x) => {
      if (!x.active) return { ...x, share: 0, pinned: false };
      const at = free.indexOf(x);
      return at < 0 ? { ...x } : { ...x, share: parts[at] };
    });
  },

  // Новый или возвращённый оффер получает среднюю долю свободных
  turnOn(lines, id) {
    const free = lines.filter((x) => x.active && !x.pinned);
    const average = free.reduce((sum, x) => sum + x.share, 0) / (free.length || 1);
    const on = { offer_id: id, share: average, active: true, pinned: false };
    const known = lines.some((x) => x.offer_id === id);
    return Shares.fill(known ? lines.map((x) => (x.offer_id === id ? { ...x, ...on } : x)) : [...lines, on]);
  },

  turnOff: (lines, id) => Shares.fill(lines.map((x) => (x.offer_id === id ? { ...x, active: false } : x))),
  drop: (lines, id) => lines.filter((x) => x.offer_id !== id || x.active),
  pin: (lines, id) => lines.map((x) => (x.offer_id === id ? { ...x, pinned: !x.pinned } : x)),

  set(lines, id, value) {
    const others = lines.filter((x) => x.active && x.pinned && x.offer_id !== id).reduce((sum, x) => sum + x.share, 0);
    const share = Math.min(Math.max(Math.round(value), 0), Math.max(100 - others, 0));
    return Shares.fill(lines.map((x) => (x.offer_id === id ? { ...x, share, pinned: true } : x)));
  },

  same: (a, b) => {
    const key = (list) => list.map((x) => `${x.offer_id}:${x.share}:${x.active}`).sort().join();
    return key(a) === key(b);
  },
};

if (typeof module !== "undefined") module.exports = Shares;

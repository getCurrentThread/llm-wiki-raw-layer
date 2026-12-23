// Where the pages of the graph stand. It runs in a Web Worker of graph.js, so the page never freezes, and in node.
// A page starts where the hash of its key puts it and nothing here is random: the same graph gives the same picture.

const TICKS = 220
const PULL = 0.5            // of a link, on the page with fewer of them
const PUSH = 150            // between any two pages, over their distance
const CENTRE = 0.08         // keeps the parts that no link joins together
const GAP = 5               // between the edges of two pages

/** 32 bits of a text (FNV-1a). */
export function hash(text) {
  let h = 0x811c9dc5
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193)
  return h >>> 0
}

/** [x0, y0, x1, y1, ...] for the pages `keys`, circles of `radii`. Only those `on` are laid out, by the `edges`
    [i, j, weight] between them; each other one is put beside the mean of its neighbours. */
export function layout({ keys, radii, edges, on }) {
  const shown = keys.flatMap((_, i) => on[i] ? [i] : []), n = shown.length
  const place = new Map(shown.map((i, a) => [i, a]))
  const x = new Float64Array(n), y = new Float64Array(n), vx = new Float64Array(n), vy = new Float64Array(n)
  const r = Float64Array.from(shown, (i) => radii[i] + GAP / 2)
  const start = (key, reach) => {
    const h = hash(key), turn = (h & 0xffff) / 0x10000 * 2 * Math.PI, far = Math.sqrt((h >>> 16) / 0x10000) * reach
    return [Math.cos(turn) * far, Math.sin(turn) * far]
  }
  shown.forEach((i, a) => { [x[a], y[a]] = start(keys[i], 20 * Math.sqrt(n)) })

  const links = edges.filter(([i, j]) => on[i] && on[j]).map(([i, j, weight]) => [place.get(i), place.get(j), weight])
  const count = new Float64Array(n)
  for (const [a, b] of links) { count[a]++; count[b]++ }
  const mean = links.reduce((sum, [, , weight]) => sum + weight, 0) / links.length

  for (let tick = 0; tick < TICKS; tick++) {
    const heat = (1 - tick / TICKS) ** 2
    for (const [a, b, weight] of links) {
      const dx = x[b] + vx[b] - x[a] - vx[a], dy = y[b] + vy[b] - y[a] - vy[a], d = Math.hypot(dx, dy) || 1
      const rest = r[a] + r[b] + 12
      const pull = (d - rest) / d * heat * PULL * Math.min(2, weight / mean) / Math.min(count[a], count[b])
      const share = count[a] / (count[a] + count[b])
      vx[b] -= dx * pull * share; vy[b] -= dy * pull * share
      vx[a] += dx * pull * (1 - share); vy[a] += dy * pull * (1 - share)
    }
    for (let a = 0; a < n; a++) {
      const xa = x[a], ya = y[a], ra = r[a]
      let fx = 0, fy = 0
      for (let b = a + 1; b < n; b++) {
        const dx = xa - x[b], dy = ya - y[b], dd = dx * dx + dy * dy + 0.01, near = ra + r[b]
        let push = PUSH * heat / dd
        if (dd < near * near) push += 0.35 * (near / Math.sqrt(dd) - 1)
        fx += dx * push; fy += dy * push
        vx[b] -= dx * push; vy[b] -= dy * push
      }
      vx[a] += fx - xa * CENTRE * heat; vy[a] += fy - ya * CENTRE * heat
    }
    for (let a = 0; a < n; a++) { x[a] += vx[a] *= 0.6; y[a] += vy[a] *= 0.6 }
  }

  const at = new Float32Array(2 * keys.length)
  shown.forEach((i, a) => { at[2 * i] = x[a]; at[2 * i + 1] = y[a] })
  const beside = new Map(keys.flatMap((key, i) => on[i] ? [] : [[i, [0, 0, 0]]]))
  for (const [i, j] of edges) {
    for (const [out, by] of [[i, j], [j, i]]) {
      if (on[out] || !on[by]) continue
      const sum = beside.get(out)
      sum[0] += at[2 * by]; sum[1] += at[2 * by + 1]; sum[2]++
    }
  }
  for (const [i, [sx, sy, k]] of beside) {
    const [dx, dy] = start(keys[i], 40)
    at[2 * i] = sx / (k || 1) + dx; at[2 * i + 1] = sy / (k || 1) + dy
  }
  return at
}

if (globalThis.WorkerGlobalScope) onmessage = ({ data }) => postMessage(layout(data))       // the page imports hash()

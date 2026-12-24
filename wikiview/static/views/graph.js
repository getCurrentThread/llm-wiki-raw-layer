// The graph of a vault (GET /api/graph) on a canvas, with its legend and its insights. A page that is switched off
// keeps its place; 다시 배치 lays out what is shown. The field 페이지 찾기 and the legend's lists of pages are the ways in
// without a mouse.
import { h, icon, TYPES } from "../dom.js"
import { parse, toDom } from "../markdown.js"
import { hash } from "./graph-layout.js"

const ICONS = {
  graph: "M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4M6 16v-4h12v4",
  type: "M3 4v7.5l9.5 9.5 8.5-8.5L11.5 3H4a1 1 0 0 0-1 1M7.5 7.5h.01",
  community: "M12 2 2 7l10 5 10-5zM2 12l10 5 10-5M2 17l10 5 10-5",
  insights: "M9 18h6M10 21.5h4M9 14.5c0-1.5-3-3-3-6.5a6 6 0 0 1 12 0c0 3.5-3 5-3 6.5",
  find: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14M21 21l-5-5",
  layout: "M3 12a9 9 0 0 1 15-6.7L21 8M21 3v5h-5M21 12a9 9 0 0 1-15 6.7L3 16M3 21v-5h5",
  in: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14M21 21l-5-5M11 8v6M8 11h6",
  out: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14M21 21l-5-5M8 11h6",
  fit: "M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3",
  surprising: "M16 3h5v5M4 20 21 3M21 16v5h-5M15 15l6 6M4 4l5 5",
  gaps: "M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0M12 9v4M12 17h.01",
  more: "m9 18 6-6-6-6", close: "M18 6 6 18M6 6l12 12",
}
const COLOURS = 12              // of the communities, --graph-1 to --graph-12; the next twelve are drawn as rings
const ALONE = -1                // the legend's one group for all communities of a single page
const OFFERED = 8               // of the pages found by name
const CLASSES = 6               // of edges by weight, each drawn as one path
const LARGEST = 20              // this many pages have their names in bold
const LINKED = 16               // a page of so many links may have its name over discs
const MARGIN = [120, 80]        // across and down, left free of pages by fit()
const DISMISSED = "wiki.graph.dismissed"        // in localStorage: the ids of the insights this browser hides
const kept = new Map()          // vault -> its state (see mount), so that Back finds the picture as it was

const number = (n) => n.toLocaleString("ko")
const kind = (node) => Object.hasOwn(TYPES, node.type) ? node.type : "other"

/** The pages whose titles hold every word of the text, the best first: the title is the text, begins with it, a word of
    it does, any other; of equals the one with more links. A space beside a Korean letter may be there or not. */
export function matches(nodes, text) {
  const words = text.normalize().trim().split(/\s+/).map((word) =>
    RegExp.escape(word).replace(/(?<=.)(?=\p{sc=Hangul})|(?<=\p{sc=Hangul})(?=.)/gu, "\\s*"))
  const whole = words.join("\\s*"), test = (pattern) => new RegExp(pattern, "iu")
  const held = words.map(test), ranks = [`^${whole}$`, `^${whole}`, `(?<![\\p{L}\\p{N}])${whole}`, ""].map(test)
  return nodes.flatMap(({ title, degree }, i) => {
    const name = title.normalize().trim(), rank = ranks.findIndex((pattern) => pattern.test(name))
    return held.every((word) => word.test(name)) ? [{ i, degree, rank }] : []
  }).sort((a, b) => a.rank - b.rank || b.degree - a.degree).map(({ i }) => i)
}

/** The texts in at most n letters each, cut at the end. Those that would read alike keep less of their beginning, then
    what follows from the word in which they part. */
export function cut(texts, n) {
  const start = (text, n) => text.slice(0, n).replace(/\p{Cs}$/u, "").trimEnd() + "…"     // not half a letter
  const short = texts.map((text) => text.length > n ? start(text, n - 1) : text), alike = new Map()
  short.forEach((text, i) => { if (text !== texts[i]) alike.set(text, [...alike.get(text) ?? [], i]) })
  for (const group of alike.values()) {
    if (group.length < 2 || n < 6) continue
    const [first, ...others] = group.map((i) => texts[i]), room = n - 1 - Math.ceil(n / 3)
    let same = 0
    while (others.every((text) => same < text.length && text[same] === first[same])) same++
    if (/\p{Cs}$/u.test(first.slice(0, same))) same--        // they part inside a letter of two code units
    const head = first.slice(0, same)
    const from = [head.lastIndexOf(" ") + 1, head.search(/[\p{L}\p{N}]*$/u), same].find((at) => same - at <= room - 2)
    const ends = cut(group.map((i) => texts[i].slice(from)),
      Math.min(room, Math.max(...group.map((i) => texts[i].length - from))))
    group.forEach((i, at) => { short[i] = start(texts[i], n - 1 - ends[at].length) + ends[at] })
  }
  return short
}

const LINE = 16                 // the height of a name
// Where it may stand, seen from the middle of its disc, the best first: right, left, below, above, at the corners.
const SIDES = [[1, 0], [-1, 0], [0, 1], [0, -1], [0.75, 0.75], [0.75, -0.75], [-0.75, 0.75], [-0.75, -0.75]]

/** Where the names of these pages stand, none on another: Map of page -> { side, left, top }, the last two from the
    middle of its disc to the corner of its name. Who comes first in `pages` chooses first: of SIDES the one where the
    other discs reach least into the name, together no deeper than may(i, clear) px, or the page gets no name. The side
    in `last` goes before a better one, and is the only one if stays(i).
    x, y, r: the discs; width(i): of the name; gap(i): between it and its disc; seen(box): clear, that is in full view,
    where a name stands rather than elsewhere. */
export function stand(pages, { x, y, r, width, gap, may, last, stays, seen }) {
  const found = new Map(), discs = new Map(), boxes = new Map(), most = Math.max(0, ...pages.map((i) => r[i]))
  const row = (v) => Math.floor(v / 40)         // what is near a name is looked for in the rows of the canvas around it
  const put = (rows, v, one) => rows.has(row(v)) ? rows.get(row(v)).push(one) : rows.set(row(v), [one])
  const near = (rows, v, far, test) => {
    const all = []
    for (let n = row(v - far); n <= row(v + far); n++) for (const one of rows.get(n) ?? []) if (test(one)) all.push(one)
    return all
  }
  for (const i of pages) put(discs, y[i], i)
  for (const i of pages) {
    const wide = width(i), far = r[i] + gap(i), reach = far + wide
    const around = near(discs, y[i], far + LINE + most, (j) => j !== i && Math.abs(x[j] - x[i]) < reach + r[j])
    const taken = near(boxes, y[i], far + 2 * LINE, (box) => box.left < x[i] + reach && box.right > x[i] - reach)
    let least = Infinity
    for (const side of stays(i) ? [last.get(i)] : new Set([last.get(i) ?? 0, ...SIDES.keys()])) {
      const [across, down] = SIDES[side]
      const left = across * far - (1 - Math.sign(across)) / 2 * wide, top = down * (far + LINE / 2 - 2) - LINE / 2
      const box = { left: x[i] + left, top: y[i] + top, right: x[i] + left + wide, bottom: y[i] + top + LINE }
      if (taken.some((other) => box.left < other.right && box.right > other.left && box.top < other.bottom &&
        box.bottom > other.top)) continue
      const clear = seen(box), limit = may(i, clear)
      let depth = 0
      for (const j of around) {
        depth += Math.max(0, r[j] - Math.hypot(Math.max(box.left - x[j], 0, x[j] - box.right),
          Math.max(box.top + 1 - y[j], 0, y[j] - box.bottom + 1)))
        if (depth > limit) break
      }
      const cost = clear ? depth : depth + 1000
      if (depth > limit || cost >= least) continue
      least = cost
      found.set(i, { side, left, top, box })
      if (clear && (depth === 0 || side === last.get(i))) break
    }
    if (found.has(i)) {
      const { box } = found.get(i)
      put(boxes, box.top + LINE / 2, { ...box, left: box.left - 4, right: box.right + 4 })
    }
  }
  return found
}

/** The canvas: its camera, what is under the pointer, and the drawing. A page is its place in graph.nodes; `at` are the
    places graph-layout.js gave them, null until then. All pages are dimmed but the one under the pointer and its
    neighbours, else those of the Set `lit`, else the selected one and its neighbours. The names: of the picture at
    `rest`, and `over` it while some pages are dimmed. */
class Picture {
  /** legend: the box over the lower left corner of the canvas. act: {open(i), go(i), clear()} for a click on a page, a
      double click, a click beside all pages. */
  constructor(canvas, legend, act) {
    Object.assign(this, { canvas, legend, pen: canvas.getContext("2d"), wide: 0, high: 0, camera: null, at: null,
      shown: [], hover: null, lit: null, selected: null, whole: null, place: 0, colours: new Map(), widths: new Map(),
      rest: { names: new Map() }, over: { names: new Map() } })
    let from = null, dragged = false, timer = 0
    const place = (event) => {
      const box = canvas.getBoundingClientRect()
      return [event.clientX - box.left, event.clientY - box.top]
    }
    canvas.addEventListener("pointerdown", (event) => {
      if (event.button || !this.camera) return
      canvas.setPointerCapture(event.pointerId)
      from = { x: event.clientX, y: event.clientY, camera: { ...this.camera }, moved: false }
    })
    canvas.addEventListener("pointermove", (event) => {
      if (!this.camera) return
      if (!from) return this.point(this.under(...place(event)))
      const dx = event.clientX - from.x, dy = event.clientY - from.y
      if (!from.moved && Math.hypot(dx, dy) < 4) return
      from.moved = true
      this.move({ ...from.camera, x: from.camera.x + dx, y: from.camera.y + dy })
    })
    canvas.addEventListener("pointerup", () => { dragged = Boolean(from?.moved); from = null })
    canvas.addEventListener("click", (event) => {
      if (!this.camera || dragged || event.detail > 1) return
      const i = this.selected = this.under(...place(event))
      this.redraw()
      clearTimeout(timer)
      timer = setTimeout(() => i === null ? act.clear() : act.open(i), 230)
      // The panel that a click opens moves the picture: a slow second click may land on the panel or on the legend.
      if (i !== null) document.addEventListener("click", (next) => {
        if (next.detail !== 2) return
        next.preventDefault()
        next.stopPropagation()
        clearTimeout(timer)
        act.go(i)
      }, { capture: true, once: true })
    })
    canvas.addEventListener("pointercancel", () => { from = null })
    canvas.addEventListener("pointerleave", () => this.point(null))
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault()
      this.zoom(Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015)), ...place(event))
    }, { passive: false })
    canvas.addEventListener("keydown", (event) => {
      if (!this.camera) return
      const step = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[event.key]
      if (step) this.move({ ...this.camera, x: this.camera.x + step[0], y: this.camera.y + step[1] })
      else if (event.key === "+" || event.key === "=") this.zoom(1.4)
      else if (event.key === "-") this.zoom(1 / 1.4)
      else if (event.key === "0") this.restore()
      else return
      event.preventDefault()
    })
  }

  set(graph) {
    const heaviest = Math.max(...graph.edges.map((edge) => edge[2]), 4)
    this.nodes = graph.nodes
    const size = Math.min(2, Math.max(1, (500 / graph.nodes.length) ** 0.25))    // a small graph has room
    this.radii = graph.nodes.map((node) => size * (4 + 2 * Math.sqrt(node.degree)))
    this.short = cut(graph.nodes.map((node) => node.title), Math.round(24 * size))
    this.near = graph.nodes.map(() => [])
    this.edges = graph.edges.map(([i, j, weight]) => {
      this.near[i].push(j)
      this.near[j].push(i)
      return [i, j, Math.min(CLASSES - 1, Math.floor(((weight - 3) / (heaviest - 3)) ** 0.7 * CLASSES))]
    })
  }

  /** The pages to draw, the largest first; name(i): the CSS variable of a page's colour; ring(i): drawn as a ring. */
  show(shown, name, ring) {
    Object.assign(this, { shown, name, ring })
    this.redraw()
  }

  resize(wide, high) {
    Object.assign(this, { wide, high })
    this.canvas.width = Math.round(wide * devicePixelRatio)
    this.canvas.height = Math.round(high * devicePixelRatio)
    if (!this.at || !wide) return
    if (this.whole) this.refit()
    else if (!this.camera) this.fit()
    if (this.selected !== null && !this.inside(this.selected)) this.centre(this.selected)
    this.draw()             // at once: a canvas that was resized is empty
  }

  // ---- the camera: a place (x, y) of the layout is drawn at (camera.x + x * k, camera.y + y * k)

  x(i) { return this.camera.x + this.at[2 * i] * this.camera.k }
  y(i) { return this.camera.y + this.at[2 * i + 1] * this.camera.k }
  /** On the screen: a circle grows by the root of the zoom, so that zooming in parts the pages. */
  radius(i) { return Math.max(3, this.radii[i] * Math.sqrt(this.camera.k)) }
  /** In view, and not under the legend. Until there is a layout, which comes with all pages in view, every page is. */
  inside(i) {
    if (!this.camera) return true
    const { left, top } = this.canvas.getBoundingClientRect()
    return document.elementFromPoint(left + this.x(i), top + this.y(i)) === this.canvas
  }

  /** The part of the canvas in which a picture of this width and height is larger, beside the legend or above it: its
      middle, and the zoom that fills it but for a margin. */
  room(wide = 1, high = 1) {
    const { offsetLeft, offsetWidth, offsetTop } = this.legend
    const [beside, above] = [[offsetLeft + offsetWidth, this.high], [0, offsetTop]].map(([left, bottom]) => ({
      x: (left + this.wide) / 2, y: bottom / 2,
      k: Math.min((this.wide - left - MARGIN[0]) / wide, (bottom - MARGIN[1]) / high) }))
    return beside.k > above.k ? beside : above
  }

  /** All of these pages in view, if possible at the place `first` (see below). When that is the whole graph, `whole` is
      its pages until something else moves the picture: a canvas or a legend of another size fits it again (refit). */
  fit(pages = this.shown, first = 0) {
    if (!this.at || !this.wide) return
    if (!pages.length) {
      this.camera ??= { ...this.room(), k: 1 }
      this.whole ??= pages
      return
    }
    let [left, top, right, bottom] = [Infinity, Infinity, -Infinity, -Infinity]
    for (const i of pages) {
      left = Math.min(left, this.at[2 * i]); right = Math.max(right, this.at[2 * i])
      top = Math.min(top, this.at[2 * i + 1]); bottom = Math.max(bottom, this.at[2 * i + 1])
    }
    const across = right - left || 1, down = bottom - top || 1, room = this.room(across, down)
    const { offsetLeft, offsetWidth, offsetTop } = this.legend, edge = offsetLeft + offsetWidth + 20
    if (!this.whole) this.rest = { names: new Map() }           // the names as at first sight
    const at = (k, x, y) => ({ k, x: x - (left + right) / 2 * k, y: y - (top + bottom) / 2 * k })
    const [wide, high] = [this.wide - MARGIN[0], this.high - MARGIN[1]]
    this.camera = at(Math.max(0.05, Math.min(2.2, room.k)), room.x, room.y)
    // Larger than in that room, if some place on the whole canvas has no page under the legend.
    for (let k = Math.min(2.2, wide / across, high / down), found; !found && k > this.camera.k; k *= 0.97) {
      for (let m = -1; !found && m < 25; m++) {             // `first`, then from the middle to the right, then higher
        const n = m < 0 ? first : m
        const x = (this.wide + n % 5 / 4 * (wide - across * k)) / 2
        const y = (this.high - Math.floor(n / 5) / 4 * (high - down * k)) / 2, there = at(k, x, y)
        found = !pages.some((i) => there.x + this.at[2 * i] * k < edge &&
          there.y + this.at[2 * i + 1] * k > offsetTop - 20)
        if (found) Object.assign(this, { camera: there, place: n })
      }
    }
    this.whole = pages === this.shown ? pages : null
    this.redraw()
  }

  /** The pages that were in view stay so, switched off or not, and those that are shown since come into view. */
  refit() {
    const pages = [...new Set([...this.whole, ...this.shown])]
    this.fit(pages, this.place)
    this.whole = pages
  }

  /** As at first sight: also the names, which else stay where a page that was switched off left them. */
  restore() {
    this.whole = null
    this.fit()
  }

  move(camera) {
    Object.assign(this, { camera, whole: null })
    this.redraw()
  }

  centre(i) {
    const { camera } = this, { x, y } = this.room()
    this.move({ ...camera, x: camera.x + x - this.x(i), y: camera.y + y - this.y(i) })
  }

  /** Nearer or farther, the place (x, y) of the screen staying where it is. */
  zoom(by, x = this.wide / 2, y = this.high / 2) {
    if (!this.camera) return
    const { camera } = this, k = Math.min(8, Math.max(0.05, camera.k * by))
    this.move({ k, x: x - (x - camera.x) * k / camera.k, y: y - (y - camera.y) * k / camera.k })
  }

  // ---- the pointer

  under(x, y) {
    let best = null, least = 3
    for (const i of this.shown) {
      const far = Math.hypot(this.x(i) - x, this.y(i) - y) - this.radius(i)
      if (far < least) { best = i; least = far }
    }
    return best
  }

  point(i) {
    if (this.hover === i) return
    this.hover = i
    this.canvas.classList.toggle("graph-over", i !== null)
    this.redraw()
  }

  // ---- drawing

  redraw() { this.queued ??= requestAnimationFrame(() => this.draw()) }

  /** A colour of the style sheets as the canvas takes it. */
  css(name) {
    if (!this.colours.has(name)) {
      this.canvas.style.color = `var(${name})`
      this.colours.set(name, getComputedStyle(this.canvas).color)
    }
    return this.colours.get(name)
  }

  /** The theme has changed. */
  recolour = () => {
    this.colours.clear()
    this.redraw()
  }

  draw() {
    cancelAnimationFrame(this.queued)
    this.queued = null
    if (!this.camera) return
    const { pen, wide, high, hover, selected, shown } = this
    const thick = Math.min(1.6, Math.max(0.7, Math.sqrt(this.camera.k)))
    const about = hover ?? (this.lit ? null : selected)
    const bright = about === null ? this.lit : new Set([about, ...this.near[about]])
    const drawn = new Set(shown), x = [], y = [], r = []
    for (const i of shown) { x[i] = this.x(i); y[i] = this.y(i); r[i] = this.radius(i) }
    pen.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0)
    pen.fillStyle = this.css("--ground")
    pen.fillRect(0, 0, wide, high)

    const paths = Array.from({ length: 2 * CLASSES }, () => new Path2D())
    for (const [i, j, weight] of this.edges) {
      if (!drawn.has(i) || !drawn.has(j) || Math.max(x[i], x[j]) < 0 || Math.min(x[i], x[j]) > wide ||
        Math.max(y[i], y[j]) < 0 || Math.min(y[i], y[j]) > high) continue
      const near = bright && (about === null ? bright.has(i) && bright.has(j) : i === about || j === about)
      const path = paths[near ? CLASSES + weight : weight]
      path.moveTo(x[i], y[i])
      path.lineTo(x[j], y[j])
    }
    pen.strokeStyle = this.css("--graph-edge")
    paths.forEach((path, n) => {
      const share = n % CLASSES / (CLASSES - 1), near = n >= CLASSES
      pen.globalAlpha = near ? 0.6 + 0.4 * share : (0.16 + 0.74 * share) * (bright ? 0.25 : 1)
      pen.lineWidth = (0.7 + 3.6 * share + (near ? 0.6 : 0)) * thick
      pen.stroke(path)
    })

    pen.strokeStyle = this.css("--ground")
    pen.lineWidth = 1.5
    const circle = (i, radius) => { pen.beginPath(); pen.arc(x[i], y[i], radius, 0, 2 * Math.PI) }
    const order = bright ? [...shown.filter((i) => !bright.has(i)), ...shown.filter((i) => bright.has(i))] : shown
    const visible = order.filter((i) => x[i] > -r[i] && x[i] < wide + r[i] && y[i] > -r[i] && y[i] < high + r[i])
    for (const i of visible) {
      pen.globalAlpha = !bright || bright.has(i) ? 1 : 0.15
      pen.fillStyle = this.css(this.name(i))
      circle(i, r[i])
      pen.fill()
      pen.stroke()
      if (this.ring(i)) { circle(i, r[i] * 0.5); pen.fillStyle = this.css("--ground"); pen.fill() }
    }
    pen.globalAlpha = 1
    if (selected !== null && drawn.has(selected)) {
      pen.strokeStyle = this.css("--fg")
      pen.lineWidth = 2
      circle(selected, r[selected] + 3)
      pen.stroke()
    }
    this.label(bright, x, y, r)
  }

  /** The names. Where they stand is worked out for all pages, in view or not, and only for another zoom, other pages or
      another canvas: while the picture is dragged each stays beside its disc. Over the picture at rest, those that are
      still shown stay as they were, and more come where there is room. */
  label(bright, x, y, r) {
    const { pen, hover, selected, shown, at, wide, high, camera: { k } } = this
    const now = [at, shown, k, wide, high]
    if (now.some((value, n) => value !== this.rest.now?.[n])) {
      const last = this.rest.now?.[0] === at ? this.rest.names : new Map()
      this.rest = { now, names: this.names(shown, [], new Map(), last, x, y, r) }
    }
    let { names } = this.rest
    const first = [hover, selected].filter((i) => shown.includes(i))
    if (bright) {                                               // as whenever a page is hovered or selected
      const key = [hover, selected, ...bright].join()
      if (this.over.key !== key || this.over.rest !== names) {
        const lit = shown.filter((i) => bright.has(i) || first.includes(i))
        this.over = { key, rest: names, names: this.names(lit, first, names, this.over.names, x, y, r) }
      }
      names = this.over.names
    }
    pen.textBaseline = "middle"
    pen.lineJoin = "round"
    pen.lineWidth = 3
    pen.strokeStyle = this.css("--ground")
    for (const [i, { text, font, strong, width, left, top }] of names) {
      const whole = i === hover && x[i] > -r[i] && x[i] < wide + r[i]           // moved into view, if its disc is
      const from = whole ? Math.max(4, Math.min(wide - 4 - width, x[i] + left)) : x[i] + left
      const line = y[i] + top + LINE / 2
      if (from > wide || from + width < 0 || line < -LINE || line > high + LINE) continue
      pen.font = font
      pen.fillStyle = this.css(strong ? "--fg" : "--muted")
      pen.strokeText(text, from, line)
      pen.fillText(text, from, line)
    }
  }

  /** The names of these pages (see stand). The `first` ones choose first, then those with a name in `kept`, which
      stays, or in `last`, then the largest. Only a page of many links may cover discs: in a large graph its name has no
      other place, and it is what a reader finds his way by. */
  names(pages, first, kept, last, x, y, r) {
    const { pen, nodes, hover, selected, widths, legend: { offsetLeft, offsetWidth, offsetTop } } = this
    const family = getComputedStyle(this.canvas).fontFamily, says = new Map()
    const bold = new Set(this.shown.slice(0, LARGEST))
    for (const i of pages) {
      const { title } = nodes[i], strong = bold.has(i) || first.includes(i)
      const font = `${strong ? 600 : 400} 12px ${family}`
      const text = first.includes(i) && i === hover ? title : this.short[i], key = font + text
      if (!widths.has(key)) { pen.font = font; widths.set(key, pen.measureText(text).width) }
      says.set(i, { text, font, strong, width: widths.get(key) })
    }
    const rank = (i) => first.includes(i) ? 0 : kept.has(i) ? 1 : last.has(i) ? 2 : 3
    const found = stand([...pages].sort((i, j) => rank(i) - rank(j)), { x, y, r,
      last: new Map([...last, ...kept].map(([i, { side }]) => [i, side])), stays: (i) => rank(i) === 1,
      width: (i) => says.get(i).width, gap: (i) => i === selected ? 8 : 4,
      may: (i, clear) => first.includes(i) || kept.has(i) ? Infinity
        : !clear && x[i] > 0 && x[i] < this.wide && y[i] > 0 && y[i] < this.high ? -1       // it would be seen cut
        : nodes[i].degree < LINKED ? 0 : 2 * Math.sqrt(nodes[i].degree),
      seen: ({ left, top, right, bottom }) => left > 0 && top > 0 && right < this.wide && bottom < this.high &&
        (left > offsetLeft + offsetWidth || bottom < offsetTop) })
    return new Map([...found].map(([i, place]) => [i, { ...says.get(i), ...place }]))
  }
}

/** Other children for a box that keeps its scroll position and, on the element of the same data-row, the focus. */
function refill(box, ...children) {
  const { scrollTop } = box, row = box.contains(document.activeElement) && document.activeElement.dataset.row
  box.replaceChildren(...children)
  box.scrollTop = scrollTop
  if (row) box.querySelector(`[data-row="${row}"]`)?.focus({ preventScroll: true })
}

/** What the card of an insight says: [title, reason, advice]. */
function words({ nodes, communities }, card) {
  const [i, j] = card.pages, many = number(card.pages.length)
  const title = (page) => nodes[page].title, type = (page) => TYPES[kind(nodes[page])][0]
  return {
    surprising: () => [`${title(i)} ↔ ${title(j)}`, card.reasons.map((reason) => ({
      community: "서로 다른 묶음을 잇습니다.", types: `유형이 다릅니다(${type(i)}, ${type(j)}).`,
      degree: "링크가 적은 페이지가 많은 페이지와 이어집니다." })[reason]).join(" ")],
    isolated: () => [`고립된 페이지 ${many}개`, card.pages.slice(0, 5).map(title).join(", ") +
      (card.pages.length > 5 ? ` 외 ${number(card.pages.length - 5)}개` : ""),
    "링크가 하나뿐이거나 없습니다. 관련된 페이지와 [[링크]]로 이어 보세요."],
    sparse: () => [`느슨한 묶음: ${communities[nodes[i].community].label}`, `페이지 ${many}개가 서로 드물게 이어져 있습니다.`,
      "묶음 안에서 빠진 링크가 없는지 살펴보세요."],
    bridge: () => [`다리 역할: ${title(i)}`, `서로 다른 묶음 ${card.communities}개와 이어집니다.`,
      "여러 주제가 이 페이지를 거칩니다. 내용이 얇으면 먼저 보강하세요."],
  }[card.kind]()
}

function mount(root, ctx) {
  // by: what the colours and the legend stand for; off: the groups switched off in each; query, hub, insights: shown;
  // open: the groups whose pages are listed; nodes: the answer that `at`, the layout, and the camera belong to.
  const state = kept.get(ctx.vault) ?? { by: "type", off: { type: new Set(), community: new Set() }, query: false,
    hub: false, insights: false, open: new Set(), nodes: "", at: null, camera: null }
  kept.set(ctx.vault, state)
  let graph, order, card = null, gone = false

  // ---- the frame

  const canvas = h("canvas", { class: "graph-canvas", tabindex: "0", role: "img" })
  const note = h("p", { class: "graph-note", role: "status" }, "그래프를 불러오는 중입니다")
  const pages = h("span", { class: "chip" }), links = h("span", { class: "chip" }), found = h("span", { class: "chip" })
  const legend = h("section", { class: "graph-legend card", "aria-label": "범례" })
  const insights = h("aside", { class: "graph-insights", "aria-label": "인사이트" })
  const button = (name, text, onclick, ...more) =>
    h("button", { class: "btn", type: "button", onclick }, icon(ICONS[name]), text, ...more)
  const small = (name, text, onclick) =>
    h("button", { class: "icon-btn", type: "button", title: text, "aria-label": text, onclick }, icon(ICONS[name]))
  const by = Object.entries({ type: "유형", community: "묶음" }).map(([name, text]) =>
    [name, button(name, text, () => { state.by = name; show() })])
  const lamp = button("insights", "인사이트", () => { state.insights = !state.insights; show() }, found)
  const again = button("layout", "다시 배치", () => arrange())
  const tools = h("div", { class: "graph-tools", inert: true }, ...by.map(([, tool]) => tool), lamp, again)
  const hits = h("div", { id: "graph-hits", role: "listbox", "aria-label": "찾은 페이지" })
  const rest = h("p", { role: "status" })
  const offer = h("div", { class: "menu graph-offer", hidden: true,
    onmousedown: (event) => event.preventDefault() }, hits, rest)               // the focus stays in the field
  const finder = h("input", { placeholder: "페이지 찾기", "aria-label": "페이지 찾기", autocomplete: "off", spellcheck: "false",
    role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": "graph-hits",
    oninput: find, onkeydown: steer, onblur: close })
  const search = h("div", { class: "graph-find", inert: true },
    h("label", { class: "search-box" }, icon(ICONS.find), finder), offer)
  const field = h("div", { class: "graph-field" }, canvas, note, legend, h("div", { class: "graph-zoom" },
    small("in", "확대", () => picture.zoom(1.4)), small("out", "축소", () => picture.zoom(1 / 1.4)),
    small("fit", "화면에 맞추기", () => picture.restore())))
  const frame = h("div", { class: "graph" },
    h("header", { class: "graph-head" }, icon(ICONS.graph), h("h2", {}, "지식 그래프"), pages, links, search, tools),
    h("div", { class: "graph-work" }, field, insights))
  root.append(frame)

  const picture = new Picture(canvas, legend,
    { open: select, go: (i) => ctx.go("wiki", graph.nodes[i].key), clear: () => light(null) })
  const watch = new ResizeObserver(([{ contentRect: box }]) => picture.resize(box.width, box.height))
  watch.observe(field)
  const grown = new ResizeObserver(() => {                  // no page under the legend, and back when it is small again
    if (!picture.whole) return
    const { place } = picture
    picture.refit()
    picture.place = place
  })
  grown.observe(legend)
  addEventListener("themechange", picture.recolour)
  frame.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.isComposing && graph) light(null)
  })

  // ---- what is shown

  const group = (node) => state.by === "type" ? kind(node)
    : graph.communities[node.community].size > 1 ? node.community : ALONE
  const switched = (node) => (state.query || node.type !== "query") && (state.hub || !node.hub)
  const colour = (key) => state.by === "type" ? `--type-${key}`
    : key === ALONE ? "--type-other" : `--graph-${key % COLOURS + 1}`
  const ring = (key) => state.by === "community" && Math.floor(key / COLOURS) % 2 === 1

  function show() {
    const { nodes, edges } = graph, off = state.off[state.by]
    const shown = order.filter((i) => picture.lit?.has(i) || picture.selected === i ||
      (switched(nodes[i]) && !off.has(group(nodes[i])))), on = new Set(shown)
    pages.textContent = `${number(shown.length)} 페이지`
    links.textContent = `${number(edges.filter(([i, j]) => on.has(i) && on.has(j)).length)} 링크`
    canvas.setAttribute("aria-label", `지식 그래프, ${pages.textContent}, ${links.textContent}. ` +
      "화살표로 옮기고 +와 -로 확대, 축소, 0으로 화면에 맞춥니다. 페이지 목록은 범례에서 펼칩니다.")
    for (const [name, tool] of by) tool.setAttribute("aria-pressed", String(state.by === name))
    picture.show(shown, (i) => colour(group(nodes[i])), (i) => ring(group(nodes[i])))
    if (!again.disabled) tell()
    drawLegend()
    drawInsights()
  }

  function tell() { note.textContent = picture.shown.length ? "" : "보여 줄 페이지가 없습니다" }

  /** Light up the pages of an insight, all others dimmed, or none. No page is selected any longer. */
  function light(insight) {
    card = insight
    picture.selected = null
    ctx.setPanel(null)
    picture.lit = card && new Set(card.pages)
    show()
    if (card && !card.pages.every((i) => picture.inside(i))) picture.fit(card.pages)
  }

  /** What a click on a page does: a ring around it, and its text in the right panel. */
  async function select(i) {
    picture.selected = i
    show()
    if (!picture.inside(i)) picture.centre(i)
    try {
      const page = await ctx.api.get("/api/page", { vault: ctx.vault, key: graph.nodes[i].key })
      if (!gone && picture.selected === i) ctx.setPanel(preview(page, graph.nodes[i]))
    } catch (error) { ctx.toast(error.message) }
  }

  // ---- the field that finds a page by its name

  let offered = [], chosen = -1, timer = 0

  /** The list for the words in the field. A syllable that is not finished (발ㅍ, 밢) may stand in no title: that nothing
      is found is said once the typing rests. */
  function find(event) {
    clearTimeout(timer)
    if (!finder.value.trim()) return close()
    const all = matches(graph.nodes, finder.value), more = all.length - OFFERED
    if (!all.length && event?.isComposing) return void (timer = setTimeout(find, 300))
    offered = all.slice(0, OFFERED)
    hits.replaceChildren(...offered.map((i, n) => {
      const { title } = graph.nodes[i], type = kind(graph.nodes[i])
      return h("div", { role: "option", id: `graph-hit-${n}`, onmousemove: () => choose(n), onclick: () => take(i) },
        dot(`--type-${type}`), h("span", {}, title), h("small", {}, TYPES[type][0]))
    }))
    rest.textContent = !all.length ? "찾은 페이지가 없습니다" : more > 0 ? `외 ${number(more)}개가 더 있습니다` : ""
    offer.hidden = false
    finder.setAttribute("aria-expanded", "true")
    choose(0)
  }

  /** The row that Enter takes; its page is lit up as if under the pointer, unless it is switched off. */
  function choose(n) {
    hits.children[chosen]?.removeAttribute("aria-selected")
    chosen = n
    const row = hits.children[n]
    row?.setAttribute("aria-selected", "true")
    row?.scrollIntoView({ block: "nearest" })
    row ? finder.setAttribute("aria-activedescendant", row.id) : finder.removeAttribute("aria-activedescendant")
    picture.point(picture.shown.includes(offered[n]) ? offered[n] : null)
  }

  function close() {
    clearTimeout(timer)
    if (offer.hidden) return
    choose(-1)
    offer.hidden = true
    finder.setAttribute("aria-expanded", "false")
  }

  function take(i) {
    close()                 // first: a page under the list is not in view
    finder.select()
    select(i)
  }

  function steer(event) {
    const { key } = event, open = !offer.hidden
    if (event.isComposing) return                       // Enter and the arrows belong to the Korean input first
    if (key === "ArrowDown") open ? choose(Math.min(chosen + 1, offered.length - 1)) : find()
    else if (key === "ArrowUp") open ? choose(Math.max(chosen - 1, 0)) : find()
    else if (key === "Enter" && open && offered.length) take(offered[chosen])
    else if (key === "Escape" && open) {
      close()
      event.stopPropagation()
    } else {
      if (key === "Escape") finder.value = ""           // and the frame undoes the selection
      return
    }
    event.preventDefault()
  }

  // ---- layout

  const worker = new Worker(new URL("./graph-layout.js", import.meta.url), { type: "module" })
  worker.onmessage = ({ data }) => { state.at = data; place(null) }
  worker.onerror = () => { note.textContent = "그래프를 배치하지 못했습니다" }

  /** Lay out the pages that are shown. A link across two communities pulls less, so that each stands together. */
  function arrange() {
    const { nodes, edges } = graph, on = nodes.map(() => false)
    for (const i of picture.shown) on[i] = true
    again.disabled = true
    note.textContent = "배치하는 중입니다"
    worker.postMessage({ keys: nodes.map((node) => node.key), radii: picture.radii, on, edges: edges.map(
      ([i, j, weight]) => [i, j, nodes[i].community === nodes[j].community ? weight : 0.35 * weight]) })
  }

  function place(camera) {
    again.disabled = false
    tell()
    Object.assign(picture, { at: state.at, camera })
    camera ? picture.redraw() : picture.fit()
  }

  // ---- legend

  function drawLegend() {
    const { nodes, communities } = graph, members = new Map(), off = state.off[state.by]
    nodes.forEach((node, i) => {
      const key = group(node)
      if (switched(node)) members.has(key) ? members.get(key).push(i) : members.set(key, [i])
    })
    const names = state.by === "type" ? Object.entries(TYPES).map(([type, [name]]) => [type, name])
      : [...communities.map((c) => [c.id, c.label]), [ALONE, "이어지지 않은 페이지"]]
    const all = (test) => nodes.flatMap((node, i) => test(node) ? [i] : [])
    const switches = [["query", "질의", all((node) => node.type === "query"), state.by === "type" && "--type-query"],
      ["hub", "허브", all((node) => node.hub)]]
    refill(legend, h("h3", {}, state.by === "type" ? "유형" : "묶음"),
      h("ul", {}, ...names.filter(([key]) => key !== "query" && members.has(key)).map(([key, name]) =>
        row(key, name, members.get(key), !off.has(key), () => off.delete(key) || off.add(key),
          colour(key), ring(key)))),
      h("ul", { class: "graph-switches" }, ...switches.filter(([, , list]) => list.length).map(
        ([key, name, list, paint]) => row(key, name, list, state[key], () => { state[key] = !state[key] }, paint))))
  }

  function dot(paint, ringed) {
    const node = h("i", { class: ringed ? "graph-dot graph-ring" : "graph-dot" })
    if (paint) node.style.setProperty("--dot", `var(${paint})`)
    return node
  }

  /** A group: a switch with its colour, name and number of pages, and its pages as buttons once it is opened. */
  function row(key, name, list, on, flip, paint, ringed) {
    const open = state.open.has(key)
    return h("li", {}, h("div", { class: "graph-row" },
      h("button", { type: "button", role: "switch", "aria-checked": String(on), title: name, "data-row": `on ${key}`,
        onclick: () => { flip(); show() } }, dot(paint, ringed), h("span", { class: "graph-name" }, name),
      h("span", { class: "graph-count" }, number(list.length))),
      h("button", { type: "button", class: "graph-more", "aria-expanded": String(open), "aria-label": `${name} 페이지 목록`,
        "data-row": `list ${key}`,
        onclick: () => { state.open.delete(key) || state.open.add(key); drawLegend() } }, icon(ICONS.more))),
    open ? h("ul", { class: "graph-pages" }, ...titled(list)) : "")
  }

  function titled(list) {
    const { compare } = new Intl.Collator("ko", { numeric: true }), title = (i) => graph.nodes[i].title
    return [...list].sort((i, j) => compare(title(i), title(j))).map((i) => {
      const here = () => picture.point(i), left = () => picture.point(null)
      return h("li", {}, h("button", { type: "button", title: title(i), "data-row": `page ${i}`,
        onclick: () => select(i), onfocus: here, onmouseenter: here, onblur: left, onmouseleave: left }, title(i)))
    })
  }

  // ---- insights

  const id = ({ kind, pages }) => hash([ctx.vault, kind, ...pages.map((i) => graph.nodes[i].key)].join("\n"))

  function drawInsights() {
    const dismissed = new Set(JSON.parse(localStorage.getItem(DISMISSED) ?? "[]"))
    const keep = () => { localStorage.setItem(DISMISSED, JSON.stringify([...dismissed])); drawInsights() }
    const all = Object.values(graph.insights).flat(), left = all.filter((one) => !dismissed.has(id(one)))
    found.textContent = number(left.length)
    lamp.setAttribute("aria-pressed", String(state.insights))
    insights.hidden = !state.insights
    if (!state.insights) return
    const part = (name, text) => {
      const list = left.filter((one) => graph.insights[name].includes(one))
      return list.length ? [h("h3", { class: `graph-${name}` }, icon(ICONS[name]), text), ...list.map((one) => {
        const [title, reason, advice] = words(graph, one)
        return h("article", { class: "card" },
          h("button", { type: "button", "data-row": `card ${id(one)}`, "aria-pressed": String(one === card),
            onclick: () => light(one === card ? null : one) },
          h("strong", {}, title), h("span", {}, reason), advice ? h("em", {}, advice) : ""),
          small("close", "이 카드 숨기기", () => { dismissed.add(id(one)); keep(); if (one === card) light(null) }))
      })] : []
    }
    refill(insights, ...part("surprising", "뜻밖의 연결"), ...part("gaps", "지식의 빈틈"),
      left.length ? "" : h("p", {}, "새로 볼 인사이트가 없습니다"),
      left.length === all.length ? "" : h("button", { class: "btn", type: "button",
        onclick: () => { all.forEach((one) => dismissed.delete(id(one))); keep() } },
      `숨긴 카드 ${number(all.length - left.length)}개 다시 보기`))
  }

  // ---- the panel

  function preview(page, node) {
    const { size, label } = graph.communities[node.community]
    const openPage = (key, _heading, vault = ctx.vault) => {
      const i = vault === ctx.vault ? graph.nodes.findIndex((node) => node.key === key) : -1
      i < 0 ? ctx.go("wiki", key, vault) : select(i)
    }
    return h("article", { class: "graph-preview", "aria-label": page.title },
      h("header", {}, h("p", {}, `${TYPES[kind(node)][0]} · 이웃 ${number(node.degree)}개 · ` +
        (size > 1 ? `묶음 ${label}` : "이어지지 않은 페이지")),
        h("button", { class: "btn", type: "button", onclick: () => ctx.go("wiki", page.key) }, "페이지로 이동"),
        small("close", "닫기", () => { light(card); canvas.focus() })),
      h("div", { class: "prose" }, toDom(parse(page.text), { targets: page.targets, days: {}, openPage })))
  }

  ctx.api.get("/api/graph", { vault: ctx.vault }).then((answer) => {
    if (gone) return
    graph = answer
    search.inert = tools.inert = false
    order = graph.nodes.map((_, i) => i).sort((i, j) => graph.nodes[j].degree - graph.nodes[i].degree)
    picture.set(graph)
    const nodes = JSON.stringify(graph.nodes)
    if (state.nodes !== nodes) {                // the vault has changed: other places, other numbers of communities
      Object.assign(state, { nodes, at: null, camera: null })
      state.off.community.clear()
      state.open.clear()
    }
    show()
    state.at ? place(state.camera) : arrange()
  }, (error) => { note.textContent = error.message })

  return () => {
    gone = true
    state.camera = picture.whole ? null : picture.camera      // the canvas may have another size by then
    worker.terminate()
    watch.disconnect()
    grown.disconnect()
    removeEventListener("themechange", picture.recolour)
    ctx.setPanel(null)
  }
}

export default { title: "그래프", css: "views/graph.css", mount }

<template>
  <div ref="container" class="modernist" style="width: 100%; height: 100%; position: relative; overflow: hidden">
    <canvas ref="canvas" style="display: block" />

    <!-- Field legend, mirroring the reference console's entity-type key. Nodes are
         coloured by the arXiv category that mentions the concept most often. -->
    <div
      v-if="legend.length"
      style="position: absolute; left: 12px; top: 12px; z-index: 18; max-width: 250px;
             background: var(--mn-color-surface); border: 1px solid var(--mn-color-divider);
             padding: 9px 12px 10px"
    >
      <div style="font-size: 9px; letter-spacing: .12em; text-transform: uppercase;
                  opacity: .55; margin-bottom: 7px">arXiv field</div>
      <div style="display: flex; flex-wrap: wrap; gap: 5px 14px">
        <div v-for="l in legend" :key="l.cat"
             style="display: flex; align-items: center; gap: 6px; font-size: 11px">
          <span :style="{ background: l.color }"
                style="width: 9px; height: 9px; border-radius: 50%; display: inline-block;
                       flex: 0 0 auto"></span>
          <span>{{ l.cat }}</span>
          <span style="opacity: .45">{{ l.n }}</span>
        </div>
      </div>
    </div>

    <!-- Hover tooltip -->
    <div
      v-show="tooltip.visible"
      :style="{ left: tooltip.x + 'px', top: tooltip.y + 'px' }"
      style="position: absolute; pointer-events: none; z-index: 20; min-width: 176px;
             background: var(--mn-color-surface); border: 1px solid var(--mn-color-divider);
             padding: 8px 12px; font-size: 12px"
    >
      <div style="font-weight: var(--mn-font-heading-weight); font-family: var(--mn-font-heading); margin-bottom: 4px">{{ tooltip.name }}</div>
      <div style="opacity: .7">composite: <span style="opacity: 1">{{ tooltip.composite }}</span></div>
      <div style="opacity: .7">velocity: <span style="opacity: 1">{{ tooltip.velocity }}</span></div>
      <div style="opacity: .7">trend: <span :style="{ color: tooltip.trendColor }">{{ tooltip.trend }}</span></div>
      <div style="opacity: .5; margin-top: 4px; font-size: 10px">dbl-click to zoom</div>
    </div>
  </div>
</template>

<script setup>
import { ref, watch, onMounted, onUnmounted } from 'vue'
import * as d3 from 'd3'
import api from '../services/api'
import { useGraphState } from '../stores/graphState'

const gState = useGraphState()

const props = defineProps({
  concepts:    { type: Array,  default: () => [] },
  trendFilter: { type: String, default: 'all' },
  searchQuery: { type: String, default: '' },
  focusNodeId: { type: String, default: null },
  nodeCount:   { type: Number, default: 200 },
})

const emit = defineEmits(['select'])

const container = ref(null)
const canvas    = ref(null)
const tooltip   = ref({ visible: false, x: 0, y: 0, name: '', composite: '', velocity: '', trend: '' })
const legend    = ref([])   // [{ cat, n, color }] — arXiv fields present in the current draw

// Canvas colors — populated from CSS variables at draw time via readCanvasColors().
// Flat/mono system: accelerating = accent, decelerating = accent-2, stable = neutral.
let CANVAS_COLORS = {
  accelerating: '#ff563c',
  decelerating: '#ef6853',
  stable:       '#9b9797',
  default:      '#9b9797',
  edge:         '#201e1d66',
  label:        '#201e1d',
  selectionRing:'#201e1d',
}

function readCanvasColors() {
  const s = getComputedStyle(document.documentElement)
  const get = (v) => s.getPropertyValue(v).trim()
  CANVAS_COLORS = {
    accelerating: get('--mn-color-accent-500'),
    decelerating: get('--mn-color-accent-2-500'),
    stable:       get('--mn-color-neutral-500'),
    default:      get('--mn-color-neutral-500'),
    edge:         get('--mn-color-divider'),
    label:        get('--mn-color-text'),
    selectionRing:get('--mn-color-text'),
  }
}

// ── Mutable simulation state ───────────────────────────────────────────────
let ctx              = null
let canvasW          = 0
let canvasH          = 0
let simulation       = null
let zoomBehavior     = null
let canvasSel        = null
let currentTransform = d3.zoomIdentity
let nodes            = []
let links            = []
let top30Ids         = new Set()
let maxLinkWeight    = 1
let hoveredNode      = null
let selectedNodeId   = null
let connectedIds     = new Set()
let draggedNode      = null
let ro               = null

// ── Incremental loading state ──────────────────────────────────────────────
let allLoadedConcepts = []   // full cache of fetched concept data (grows on demand)
let fadingNodes       = new Set()
let animFrameId       = null
let batchTimer        = null

function toTitleCase(s) {
  return s.split(' ').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')
}

// arXiv category palette. The graph has no entity types — every node is a concept — so the
// field that mentions a concept most is the one real taxonomy available to colour by.
const CATEGORY_COLORS = {
  'cs.LG':   '#e8663d',  // machine learning
  'cs.CV':   '#3f7fb5',  // vision
  'cs.CL':   '#4f9e78',  // language
  'cs.AI':   '#8b6bb1',  // artificial intelligence
  'cs.NE':   '#c9a227',  // neural / evolutionary
  'cs.IR':   '#2aa198',  // information retrieval
  'cs.RO':   '#b5566d',  // robotics
  'stat.ML': '#6a7f95',  // statistics
  'eess.SP': '#a8763e',  // signal processing
  'eess.IV': '#75919b',  // image / video
}
const CATEGORY_FALLBACK = '#9b9797'

// concept_key (lowercase) -> arXiv category. Filled once from /graph/concept-categories.
let categoryByConcept = new Map()

function nodeColor(d) {
  const cat = categoryByConcept.get(d.id.toLowerCase())
  if (cat) return CATEGORY_COLORS[cat] ?? CATEGORY_FALLBACK
  // Before categories load — and for concepts the corpus never categorised — fall back to
  // the trend colouring this panel used previously.
  return CANVAS_COLORS[d.trend] ?? CANVAS_COLORS.default
}

// Categories present in the current draw, for the legend. Sorted by frequency so dominant
// fields lead, the way MiroFish orders its entity-type key.
function activeCategories() {
  const counts = new Map()
  for (const n of nodes) {
    const cat = categoryByConcept.get(n.id.toLowerCase())
    if (cat && CATEGORY_COLORS[cat]) counts.set(cat, (counts.get(cat) ?? 0) + 1)
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([cat, n]) => ({ cat, n, color: CATEGORY_COLORS[cat] }))
}

let _maxScore = 1

// Degree per node, recomputed whenever links change. Obsidian sizes nodes by how many
// things link to them, not by an external score.
let degreeById = new Map()

function computeDegrees() {
  degreeById = new Map()
  for (const l of links) {
    const s = typeof l.source === 'object' ? l.source.id : l.source
    const t = typeof l.target === 'object' ? l.target.id : l.target
    degreeById.set(s, (degreeById.get(s) ?? 0) + 1)
    degreeById.set(t, (degreeById.get(t) ?? 0) + 1)
  }
}

// Small and near-uniform, 3.5–10.5px. The previous 5–40px range meant a handful of nodes
// occupied most of the canvas and everything else fought for the remainder, which is what
// made the graph feel congested rather than structured.
function nodeRadius(d) {
  const deg = degreeById.get(d.id) ?? 0
  return 3.5 + Math.min(Math.sqrt(deg) * 1.7, 7)
}

// Real co-occurrence edges, fetched once and cached. Two concepts are joined because the
// same papers mentioned both — `weight` is how many did.
//
// This replaces a derivation that intersected the *words* of two concept names, so
// "Large Language Models" linked to "Language Modeling" purely because both contain
// "Language". That was string overlap presented as structure, while the 713,680 weighted
// edges in concept_cooccurrence sat unused.
let edgeCache = null

async function loadEdges() {
  if (edgeCache) return edgeCache
  try {
    // Categories ride along with the edge fetch — both are one-off lookups that the first
    // build needs, and running them together avoids a second render pass.
    const [edges, cats] = await Promise.all([
      api.getGraphEdges({ limit: 2000, minWeight: 2 }),
      api.getConceptCategories({ limit: 1000 }).catch(() => []),
    ])
    categoryByConcept = new Map(cats.map(c => [c.concept.toLowerCase(), c.category]))
    legend.value = []          // recomputed after the rebuild, once nodes exist
    edgeCache = edges
  } catch {
    // A graph of isolated nodes is still readable; degrading to that beats an empty
    // canvas, and the failure stays visible in the network panel.
    edgeCache = []
  }
  return edgeCache
}

// Keep only edges whose endpoints are both currently drawn. The server already returned
// them strongest-first, so taking a prefix preserves that ordering.
//
// Matching is case-insensitive because the two sides disagree on casing: /graph/top-concepts
// returns display names in Title Case ("Hypergraph Neural Networks") while
// concept_cooccurrence stores normalised lowercase keys ("large language models"). An exact
// match finds zero edges out of 2,000 — the graph renders as an unstructured blob and looks
// like a layout bug rather than a join failure.
function edgesAmong(nodesSubset, cap = 200) {
  if (!edgeCache) return []
  const byKey = new Map(nodesSubset.map(n => [n.id.toLowerCase(), n.id]))
  const out = []
  for (const e of edgeCache) {
    if (out.length >= cap) break
    const s = byKey.get(e.source)
    const t = byKey.get(e.target)
    if (s && t && s !== t) out.push({ source: s, target: t, weight: e.weight })
  }
  return out
}

function getConnectedIds(nodeId) {
  const ids = new Set()
  for (const l of links) {
    const sid = typeof l.source === 'object' ? l.source.id : l.source
    const tid = typeof l.target === 'object' ? l.target.id : l.target
    if (sid === nodeId || tid === nodeId) { ids.add(sid); ids.add(tid) }
  }
  return ids
}

// ── Drawing ────────────────────────────────────────────────────────────────

function redraw() {
  if (!ctx || canvasW === 0) return
  ctx.clearRect(0, 0, canvasW, canvasH)
  ctx.save()
  ctx.translate(currentTransform.x, currentTransform.y)
  ctx.scale(currentTransform.k, currentTransform.k)
  drawEdges()
  drawNodes()
  drawLabels()
  ctx.restore()
}

function drawEdges() {
  ctx.shadowBlur = 0
  ctx.lineWidth  = 0.8 / currentTransform.k

  for (const lnk of links) {
    const src = lnk.source
    const tgt = lnk.target
    if (src.x == null || tgt.x == null) continue

    const srcConnected = selectedNodeId && (src.id === selectedNodeId || tgt.id === selectedNodeId)

    if (srcConnected) {
      ctx.globalAlpha = 0.8
      ctx.strokeStyle = CANVAS_COLORS.edge
      ctx.lineWidth   = 1.5 / currentTransform.k
    } else if (selectedNodeId) {
      ctx.globalAlpha = 0.06
      ctx.strokeStyle = CANVAS_COLORS.edge
      ctx.lineWidth   = 0.8 / currentTransform.k
    } else {
      // Hairlines. Edges are context here, not content — they should describe the shape
      // of the graph without competing with the nodes for attention.
      ctx.globalAlpha = 0.16
      ctx.strokeStyle = CANVAS_COLORS.edge
      ctx.lineWidth   = 0.6 / currentTransform.k
    }

    ctx.beginPath()
    ctx.moveTo(src.x, src.y)
    ctx.lineTo(tgt.x, tgt.y)
    ctx.stroke()
  }
  ctx.globalAlpha = 1
}

function drawNodes() {
  const q = props.searchQuery.trim().toLowerCase()

  for (const node of nodes) {
    if (node.x == null) continue
    const r       = nodeRadius(node)  // half-width of the square
    const color   = nodeColor(node)
    const isHover = hoveredNode?.id === node.id
    const isSel   = selectedNodeId === node.id
    const isCon   = selectedNodeId ? connectedIds.has(node.id) : false

    let alpha = 0.85
    if (selectedNodeId && !isSel && !isCon) alpha = 0.12
    if (q && !node.id.includes(q))          alpha *= 0.15
    if (node.birthTime != null) {
      alpha *= Math.min((Date.now() - node.birthTime) / 300, 1)
    }

    // Glow
    if (isHover || isSel) {
      ctx.shadowBlur  = 18
      ctx.shadowColor = color
    } else {
      ctx.shadowBlur = 0
    }

    ctx.globalAlpha = alpha
    ctx.fillStyle   = color
    ctx.beginPath()
    ctx.arc(node.x, node.y, r, 0, Math.PI * 2)
    ctx.fill()

    // Thin light rim, as in the reference: separates overlapping nodes without adding
    // visual weight the way a darker outline would.
    ctx.shadowBlur  = 0
    ctx.strokeStyle = '#ffffff'
    ctx.lineWidth   = 1.5 / currentTransform.k
    ctx.stroke()

    // Selection ring — theme-aware, circular to match the node
    if (isSel) {
      ctx.globalAlpha = 1
      ctx.strokeStyle = CANVAS_COLORS.selectionRing
      ctx.lineWidth   = 2.5 / currentTransform.k
      ctx.beginPath()
      ctx.arc(node.x, node.y, r + 4 / currentTransform.k, 0, Math.PI * 2)
      ctx.stroke()
    }
  }
  ctx.globalAlpha = 1
  ctx.shadowBlur  = 0
}

function drawLabels() {
  const q        = props.searchQuery.trim().toLowerCase()
  const fontSize = Math.max(9, 11 / Math.max(currentTransform.k, 0.4))
  ctx.font       = `${fontSize}px Inter, system-ui, sans-serif`
  ctx.textAlign  = 'center'

  // Obsidian reveals labels as you zoom in and keeps the wide view clean. Below the
  // threshold only the hovered node, the selection and its neighbours are named; past it,
  // the top-ranked nodes label up too.
  const zoomedIn = currentTransform.k >= 1.25

  for (const node of nodes) {
    if (node.x == null) continue

    const isHover = hoveredNode?.id === node.id
    const isSel   = selectedNodeId === node.id
    const isCon   = selectedNodeId ? connectedIds.has(node.id) : false
    const ranked  = top30Ids.has(node.id)
    if (!(isHover || isSel || isCon || (zoomedIn && ranked))) continue

    const r     = nodeRadius(node)
    const label = node.display.length > 20 ? node.display.slice(0, 19) + '…' : node.display

    let alpha = isHover || isSel ? 0.95 : 0.6
    if (q && !node.id.includes(q))                          alpha = 0.08
    if (selectedNodeId && !connectedIds.has(node.id) && selectedNodeId !== node.id) alpha = 0.15

    ctx.globalAlpha = alpha
    ctx.fillStyle   = CANVAS_COLORS.label
    ctx.fillText(label, node.x, node.y + r + 13 / currentTransform.k)
  }
  ctx.globalAlpha = 1
}

// ── Graph build ────────────────────────────────────────────────────────────

function buildGraph() {
  // Edges arrive from the API, so the first build may run before they land. Kick the
  // fetch off once and rebuild when it resolves; `edgeCache` is then non-null, so this
  // cannot recurse.
  if (edgeCache === null) loadEdges().then(buildGraph)

  if (!canvas.value || !allLoadedConcepts.length) return

  readCanvasColors()

  // Clear any in-flight batch timer
  if (batchTimer) { clearInterval(batchTimer); batchTimer = null }

  // Stop previous simulation
  if (simulation) simulation.stop()

  // Resize canvas to container
  canvasW = container.value.clientWidth  || 1000
  canvasH = container.value.clientHeight || 650
  canvas.value.width  = canvasW
  canvas.value.height = canvasH
  ctx = canvas.value.getContext('2d')

  // Filter + deduplicate from the loaded cache (capped at nodeCount prop)
  const source = allLoadedConcepts.slice(0, props.nodeCount)
  const filtered = props.trendFilter === 'all'
    ? source
    : source.filter(c => c.trend === props.trendFilter)

  const deduped = new Map()
  for (const c of filtered) {
    const key = c.concept_name.toLowerCase()
    if (!deduped.has(key) || c.composite_score > deduped.get(key).composite_score) {
      deduped.set(key, c)
    }
  }

  _maxScore = Math.max(...Array.from(deduped.values()).map(c => c.composite_score ?? 0), 1)

  nodes = Array.from(deduped.values()).map(c => ({
    id:              c.concept_name.toLowerCase(),
    display:         toTitleCase(c.concept_name.toLowerCase()),
    composite_score: c.composite_score ?? 0,
    velocity:        c.velocity ?? 0,
    acceleration:    c.acceleration ?? 0,
    centrality:      c.centrality_score ?? c.centrality ?? null,
    trend:           c.trend ?? 'stable',
    birthTime:       null,
  }))

  // Top 30 get labels. Real edges are sparse, so match against every drawn node rather
  // than the top 100 — capping the source set would drop genuine links between
  // mid-ranked concepts, which is exactly where the interesting structure sits.
  const sortedAll = [...nodes].sort((a, b) => b.composite_score - a.composite_score)
  top30Ids  = new Set(sortedAll.slice(0, 30).map(n => n.id))
  links     = edgesAmong(nodes, 200)
  computeDegrees()
  legend.value = activeCategories()
  maxLinkWeight = Math.max(...links.map(l => l.weight), 1)

  // Reset selection
  selectedNodeId = props.focusNodeId ?? null
  connectedIds   = selectedNodeId ? getConnectedIds(selectedNodeId) : new Set()

  // Simulation
  simulation = d3.forceSimulation(nodes)
    .alphaDecay(0.02)
    .force('link',    d3.forceLink(links).id(d => d.id).distance(60).strength(0.3))
    .force('charge',  d3.forceManyBody().strength(-70).distanceMax(420))
    .force('center',  d3.forceCenter(canvasW / 2, canvasH / 2).strength(0.05))
    .force('x',       d3.forceX(canvasW / 2).strength(0.012))
    .force('y',       d3.forceY(canvasH / 2).strength(0.012))
    .force('collide', d3.forceCollide(d => nodeRadius(d) + 3))
    // No position clamping. Clamping every node into the canvas rectangle packed the
    // layout against invisible walls, so zooming out revealed a hard rectangular edge and
    // the graph never looked like it had grown outward. Nodes now settle wherever the
    // forces put them; pan and zoom are how you reach the parts off-screen.
    .on('tick', redraw)

  canvasSel = d3.select(canvas.value)

  // ── Drag registered FIRST so it takes priority over zoom ──────────────────
  // Hit-test uses transform-adjusted coordinates to find the node under the
  // pointer. stopPropagation() prevents zoom from consuming the same event.
  canvasSel.call(
    d3.drag()
      .on('start', (event) => {
        const sx = event.sourceEvent.offsetX
        const sy = event.sourceEvent.offsetY
        const node = findNodeAt(sx, sy)
        if (!node) return                          // no node hit — let zoom pan
        draggedNode = node
        if (!event.active) simulation.alphaTarget(0.3).restart()
        draggedNode.fx = draggedNode.x
        draggedNode.fy = draggedNode.y
        event.sourceEvent.stopPropagation()        // prevent zoom from firing
      })
      .on('drag', (event) => {
        if (!draggedNode) return
        const sx = event.sourceEvent.offsetX
        const sy = event.sourceEvent.offsetY
        draggedNode.fx = (sx - currentTransform.x) / currentTransform.k
        draggedNode.fy = (sy - currentTransform.y) / currentTransform.k
      })
      .on('end', (event) => {
        if (!draggedNode) return
        if (!event.active) simulation.alphaTarget(0)
        draggedNode.fx = null
        draggedNode.fy = null
        draggedNode = null
      })
  )

  // ── Zoom registered AFTER drag (lower priority) ───────────────────────────
  zoomBehavior = d3.zoom()
    .scaleExtent([0.1, 8])
    .on('zoom', (event) => {
      currentTransform = event.transform
      gState.zoomTransform = { x: currentTransform.x, y: currentTransform.y, k: currentTransform.k }
      redraw()
    })

  canvasSel.call(zoomBehavior)
  canvasSel.on('dblclick.zoom', null) // override d3 default
}

// ── Incremental node addition ──────────────────────────────────────────────

function startFadeLoop() {
  if (animFrameId) return
  function loop() {
    const now = Date.now()
    let stillFading = false
    for (const n of fadingNodes) {
      if (now - n.birthTime < 300) { stillFading = true; break }
    }
    redraw()
    if (stillFading) {
      animFrameId = requestAnimationFrame(loop)
    } else {
      fadingNodes.clear()
      animFrameId = null
    }
  }
  animFrameId = requestAnimationFrame(loop)
}

function addDeltaNodes(newConceptData) {
  if (!newConceptData.length || !simulation) return

  const existingIds = new Set(nodes.map(n => n.id))
  const toAdd = newConceptData
    .filter(c => props.trendFilter === 'all' || c.trend === props.trendFilter)
    .filter(c => !existingIds.has(c.concept_name.toLowerCase()))
    .map(c => ({
      id:              c.concept_name.toLowerCase(),
      display:         toTitleCase(c.concept_name.toLowerCase()),
      composite_score: c.composite_score ?? 0,
      velocity:        c.velocity ?? 0,
      acceleration:    c.acceleration ?? 0,
      centrality:      c.centrality_score ?? c.centrality ?? null,
      trend:           c.trend ?? 'stable',
      birthTime:       null,
    }))

  if (!toAdd.length) return

  let i = 0
  batchTimer = setInterval(() => {
    const batch = toAdd.slice(i, i + 10)
    if (!batch.length) {
      clearInterval(batchTimer)
      batchTimer = null
      return
    }
    const now = Date.now()
    batch.forEach(n => { n.birthTime = now; fadingNodes.add(n) })
    nodes.push(...batch)

    // Re-match edges against the enlarged node set (covers newly promoted nodes)
    const sortedAll = [...nodes].sort((a, b) => b.composite_score - a.composite_score)
    top30Ids = new Set(sortedAll.slice(0, 30).map(n => n.id))
    links    = edgesAmong(nodes, 200)
    computeDegrees()
    maxLinkWeight = Math.max(...links.map(l => l.weight), 1)

    simulation.nodes(nodes)
    simulation.force('link', d3.forceLink(links).id(d => d.id).distance(60).strength(0.3))
    simulation.alpha(0.3).restart()

    startFadeLoop()
    i += 10
  }, 50)
}

async function onNodeCountChange(target) {
  if (target <= nodes.length) {
    // Slider went down — trim to the top-N by composite score and rebuild
    allLoadedConcepts = allLoadedConcepts
      .slice()
      .sort((a, b) => (b.composite_score ?? 0) - (a.composite_score ?? 0))
      .slice(0, target)
    buildGraph()
    return
  }

  // Need more nodes — check cache first
  if (target <= allLoadedConcepts.length) {
    // Already fetched — add from cache progressively
    const delta = allLoadedConcepts.slice(nodes.length, target)
    addDeltaNodes(delta)
    return
  }

  // Fetch the missing range from the backend
  const from = allLoadedConcepts.length
  const limit = target - from
  try {
    const fresh = await api.getGraphConcepts(limit, from)
    allLoadedConcepts.push(...fresh)
    const delta = allLoadedConcepts.slice(nodes.length, target)
    addDeltaNodes(delta)
  } catch {
    // silently ignore network errors — slider stays where it is
  }
}

// ── Mouse interactions ─────────────────────────────────────────────────────

function findNodeAt(sx, sy) {
  const wx = (sx - currentTransform.x) / currentTransform.k
  const wy = (sy - currentTransform.y) / currentTransform.k
  for (let i = nodes.length - 1; i >= 0; i--) {
    const n = nodes[i]
    if (n.x == null) continue
    const r  = nodeRadius(n)  // half-width of the square
    if (Math.abs(n.x - wx) <= r && Math.abs(n.y - wy) <= r) return n
  }
  return null
}

function onMouseMove(event) {
  const node = findNodeAt(event.offsetX, event.offsetY)
  if (node !== hoveredNode) {
    hoveredNode = node
    canvas.value.style.cursor = node ? 'pointer' : 'default'
    redraw()
  }
  if (node) {
    tooltip.value = {
      visible:      true,
      x:            event.offsetX + 14,
      y:            event.offsetY - 14,
      name:         node.display,
      composite:    Number(node.composite_score).toFixed(3),
      velocity:     Number(node.velocity).toFixed(3),
      trend:        node.trend,
      trendColor:   CANVAS_COLORS[node.trend] ?? CANVAS_COLORS.default,
    }
  } else {
    tooltip.value.visible = false
  }
}

function onClick(event) {
  // Prevent firing after pan
  if (event.defaultPrevented) return
  const node = findNodeAt(event.offsetX, event.offsetY)
  if (node) {
    selectedNodeId = node.id
    connectedIds   = getConnectedIds(node.id)
    emit('select', node)
  } else {
    selectedNodeId = null
    connectedIds   = new Set()
    emit('select', null)
  }
  redraw()
}

function onDblClick(event) {
  const node = findNodeAt(event.offsetX, event.offsetY)
  if (!node || node.x == null) return
  const targetK = Math.min(currentTransform.k * 2.5, 6)
  const targetX = canvasW / 2 - node.x * targetK
  const targetY = canvasH / 2 - node.y * targetK
  canvasSel
    .transition()
    .duration(500)
    .call(zoomBehavior.transform, d3.zoomIdentity.translate(targetX, targetY).scale(targetK))
}

// ── Public API ─────────────────────────────────────────────────────────────

function resetZoom() {
  if (canvasSel && zoomBehavior) {
    canvasSel.transition().duration(400).call(zoomBehavior.transform, d3.zoomIdentity)
    gState.zoomTransform = { x: 0, y: 0, k: 1 }
  }
}

defineExpose({ resetZoom })

// ── Lifecycle ──────────────────────────────────────────────────────────────

watch(() => props.concepts, (newConcepts) => {
  if (batchTimer) { clearInterval(batchTimer); batchTimer = null }
  allLoadedConcepts = [...newConcepts]
  buildGraph()
  // If Top N exceeds the initial fetch, delta-load the remainder
  if (props.nodeCount > allLoadedConcepts.length) {
    onNodeCountChange(props.nodeCount)
  }
}, { deep: true })

watch(() => props.nodeCount, (newVal, oldVal) => {
  if (newVal !== oldVal) onNodeCountChange(newVal)
})

watch(() => props.trendFilter, buildGraph)
watch(() => props.searchQuery, redraw)

watch(() => props.focusNodeId, (id) => {
  selectedNodeId = id ?? null
  connectedIds   = selectedNodeId ? getConnectedIds(selectedNodeId) : new Set()
  redraw()
})

function onThemeChange() {
  readCanvasColors()
  redraw()
}

onMounted(() => {
  window.addEventListener('rtt-theme-change', onThemeChange)
  allLoadedConcepts = [...props.concepts]
  buildGraph()
  if (props.nodeCount > allLoadedConcepts.length) {
    onNodeCountChange(props.nodeCount)
  }
  // Restore saved zoom transform (persists across navigation)
  const saved = gState.zoomTransform
  if (saved && (saved.x !== 0 || saved.y !== 0 || saved.k !== 1)) {
    const t = d3.zoomIdentity.translate(saved.x, saved.y).scale(saved.k)
    currentTransform = t
    if (canvasSel && zoomBehavior) canvasSel.call(zoomBehavior.transform, t)
  }

  canvas.value.addEventListener('mousemove', onMouseMove)
  canvas.value.addEventListener('click',     onClick)
  canvas.value.addEventListener('dblclick',  onDblClick)

  ro = new ResizeObserver(() => {
    const newW = container.value?.clientWidth  ?? 0
    const newH = container.value?.clientHeight ?? 0
    if (newW === canvasW && newH === canvasH) return
    canvasW = newW
    canvasH = newH
    canvas.value.width  = canvasW
    canvas.value.height = canvasH
    if (simulation) {
      simulation
        .force('center', d3.forceCenter(canvasW / 2, canvasH / 2).strength(0.3))
        .force('x',      d3.forceX(canvasW / 2).strength(0.08))
        .force('y',      d3.forceY(canvasH / 2).strength(0.08))
      simulation.alpha(0.2).restart()
    }
    redraw()
  })
  ro.observe(container.value)
})

onUnmounted(() => {
  window.removeEventListener('rtt-theme-change', onThemeChange)
  if (simulation)  simulation.stop()
  if (ro)          ro.disconnect()
  if (batchTimer)  clearInterval(batchTimer)
  if (animFrameId) cancelAnimationFrame(animFrameId)
  if (canvas.value) {
    canvas.value.removeEventListener('mousemove', onMouseMove)
    canvas.value.removeEventListener('click',     onClick)
    canvas.value.removeEventListener('dblclick',  onDblClick)
  }
})
</script>

<template>
  <section class="trace" :aria-label="title">
    <header class="trace__bar">
      <span class="trace__title">{{ title }}</span>
      <span class="trace__id">{{ runId }}</span>
    </header>

    <ol ref="log" class="trace__log">
      <li v-for="(e, i) in entries" :key="i" class="trace__row" :class="`is-${e.level || 'info'}`">
        <time class="trace__ts">{{ e.ts }}</time>
        <span class="trace__glyph">{{ glyph(e.level) }}</span>
        <span class="trace__msg">{{ e.msg }}</span>
      </li>
      <li v-if="!entries.length" class="trace__row is-idle">
        <span class="trace__msg">Awaiting run…</span>
      </li>
    </ol>
  </section>
</template>

<script setup>
import { ref, watch, nextTick } from 'vue'

/**
 * Timestamped execution log rendered beside pipeline output.
 *
 * The point is legibility, not decoration: the backend already emits structlog JSON with
 * request_id, module and duration_ms. Surfacing it lets a viewer watch the engine work
 * rather than only see its result — the one thing MiroFish's console does better than ours.
 */
const props = defineProps({
  title:   { type: String, default: 'SYSTEM DASHBOARD' },
  runId:   { type: String, default: '' },
  entries: { type: Array,  default: () => [] },
})

const log = ref(null)

function glyph(level) {
  if (level === 'ok')   return '✓'
  if (level === 'warn') return '!'
  return ' '
}

// Follow the tail as rows arrive, the way a real console does.
watch(
  () => props.entries.length,
  async () => {
    await nextTick()
    if (log.value) log.value.scrollTop = log.value.scrollHeight
  }
)
</script>

<style scoped>
.trace {
  display: flex;
  flex-direction: column;
  background: var(--mn-color-text, #201e1d);
  color: #e8e5e2;
  font-family: var(--mn-font-mono, ui-monospace, "SF Mono", Menlo, monospace);
  font-size: 11px;
  line-height: 1.55;
  min-height: 0;
}

.trace__bar {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  padding: 8px 14px 6px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
  flex: 0 0 auto;
}

.trace__title {
  letter-spacing: 0.14em;
  text-transform: uppercase;
  font-size: 9.5px;
  opacity: 0.55;
}

.trace__id {
  font-size: 9.5px;
  opacity: 0.35;
}

.trace__log {
  margin: 0;
  padding: 8px 14px 12px;
  list-style: none;
  overflow-y: auto;
  flex: 1 1 auto;
  min-height: 0;
  scrollbar-width: thin;
}

.trace__row {
  display: grid;
  grid-template-columns: 6.5em 1em 1fr;
  gap: 0 8px;
  padding: 1px 0;
}

.trace__ts    { opacity: 0.42; font-variant-numeric: tabular-nums; }
.trace__glyph { opacity: 0.9; }
.trace__msg   { opacity: 0.82; word-break: break-word; }

.is-ok   .trace__glyph,
.is-ok   .trace__msg { color: #7ddfae; opacity: 1; }
.is-warn .trace__glyph,
.is-warn .trace__msg { color: #ffb454; opacity: 1; }
.is-idle .trace__msg { opacity: 0.35; grid-column: 1 / -1; }
</style>

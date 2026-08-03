<template>
  <ol class="stages" aria-label="Pipeline stages">
    <li
      v-for="s in stages"
      :key="s.n"
      class="stage"
      :class="[`is-${s.status}`, { 'is-active': s.status === 'processing' }]"
    >
      <header class="stage__head">
        <span class="stage__n">{{ s.n }}</span>
        <h3 class="stage__title">{{ s.title }}</h3>
        <span class="stage__badge">{{ label(s) }}</span>
      </header>

      <!-- The endpoint is the point of this component: it makes the engine legible.
           A viewer sees which call each stage corresponds to, so the pipeline reads as
           a real system rather than a sequence of animations. -->
      <code class="stage__endpoint">{{ s.endpoint }}</code>

      <p v-if="s.description" class="stage__desc">{{ s.description }}</p>

      <div v-if="s.metrics && s.metrics.length" class="stage__metrics">
        <div v-for="m in s.metrics" :key="m.label" class="metric">
          <span class="metric__v">{{ m.value }}</span>
          <span class="metric__l">{{ m.label }}</span>
        </div>
      </div>

      <div
        v-if="s.status === 'processing' && typeof s.progress === 'number'"
        class="stage__bar"
        role="progressbar"
        :aria-valuenow="s.progress"
        aria-valuemin="0"
        aria-valuemax="100"
      >
        <span :style="{ width: s.progress + '%' }" />
      </div>
    </li>
  </ol>
</template>

<script setup>
/**
 * Stage cards for the graph/prediction pipeline, each labelled with the API call it makes.
 *
 * Borrowed deliberately from MiroFish's console, which shows `POST /api/graph/build` on
 * every step. It costs nothing and it is the difference between a demo that looks like a
 * slideshow and one that looks like an engine.
 */
defineProps({
  stages: { type: Array, default: () => [] },
})

function label(s) {
  if (s.status === 'complete')   return 'complete'
  if (s.status === 'processing') return typeof s.progress === 'number' ? `${s.progress}%` : 'running'
  return 'waiting'
}
</script>

<style scoped>
.stages {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.stage {
  border: 1px solid var(--mn-color-divider, #dcd8d2);
  background: var(--mn-color-surface, #fff);
  padding: 14px 16px 16px;
}

.stage.is-active {
  border-color: var(--mn-color-accent-500, #ff563c);
}

.stage.is-waiting { opacity: 0.55; }

.stage__head {
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.stage__n {
  font-family: var(--mn-font-heading, inherit);
  font-size: 15px;
  font-weight: 600;
  opacity: 0.35;
  font-variant-numeric: tabular-nums;
}

.stage__title {
  margin: 0;
  font-family: var(--mn-font-heading, inherit);
  font-size: 14px;
  font-weight: 600;
  flex: 1 1 auto;
}

.stage__badge {
  font-size: 9.5px;
  letter-spacing: 0.09em;
  text-transform: uppercase;
  padding: 2px 6px;
  white-space: nowrap;
  background: var(--mn-color-divider, #ebe8e3);
  color: var(--mn-color-text, #201e1d);
}

.is-complete   .stage__badge { background: #e2efe9; color: #176b57; }
.is-processing .stage__badge { background: #fdece8; color: var(--mn-color-accent-500, #c2412d); }

.stage__endpoint {
  display: block;
  margin: 8px 0 0;
  font-family: var(--mn-font-mono, ui-monospace, "SF Mono", Menlo, monospace);
  font-size: 10.5px;
  letter-spacing: 0.02em;
  opacity: 0.5;
}

.stage__desc {
  margin: 8px 0 0;
  font-size: 12.5px;
  line-height: 1.5;
  opacity: 0.8;
}

.stage__metrics {
  display: flex;
  gap: 28px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--mn-color-divider, #ebe8e3);
}

.metric__v {
  display: block;
  font-family: var(--mn-font-heading, inherit);
  font-size: 21px;
  font-weight: 600;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.metric__l {
  display: block;
  margin-top: 4px;
  font-size: 9.5px;
  letter-spacing: 0.09em;
  text-transform: uppercase;
  opacity: 0.5;
}

.stage__bar {
  margin-top: 12px;
  height: 2px;
  background: var(--mn-color-divider, #ebe8e3);
}

.stage__bar > span {
  display: block;
  height: 100%;
  background: var(--mn-color-accent-500, #ff563c);
  transition: width 240ms cubic-bezier(0.16, 1, 0.3, 1);
}

@media (prefers-reduced-motion: reduce) {
  .stage__bar > span { transition: none; }
}
</style>

<script setup lang="ts">
import { Headphones, Hexagon, Layers, Upload } from '@lucide/vue'
import { NProgress, NTag } from 'naive-ui'
import { computed } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import { statusAccent, type OverviewAccent } from '../design/theme'
import type { Board, BoardMetric, TrackCard } from '../model/contracts'
import {
  displayCount,
  orderedCards,
  type DisplayPreference,
} from '../model/display'
import GroupTrack from './GroupTrack.vue'
import OverviewIcon from './OverviewIcon.vue'

const props = defineProps<{ board: Board; preference: DisplayPreference }>()
const emit = defineEmits<{
  metric: [value: BoardMetric]
  card: [value: TrackCard]
}>()
const visuals = {
  operations: { glyph: Layers, tone: 'blue' },
  library: { glyph: Hexagon, tone: 'cyan' },
  afterSales: { glyph: Headphones, tone: 'cyan' },
  listing: { glyph: Upload, tone: 'emerald' },
} as const
const visual = computed(() => visuals[props.board.id])
const metrics = computed(() =>
  orderedCards(props.board.metrics, props.preference),
)
const trackCards = computed(() =>
  props.board.trackCards.filter(
    (card) => !props.preference.trackHidden.includes(card.id),
  ),
)

const maxCount = computed(() =>
  Math.max(
    0,
    ...metrics.value
      .filter((item) => item.id !== 'groups')
      .map((item) => item.value ?? 0),
  ),
)

function metricAccent(metric: BoardMetric): OverviewAccent {
  return metric.value === null
    ? 'neutral'
    : metric.tone
      ? statusAccent[metric.tone]
      : visual.value.tone
}
</script>

<template>
  <section
    class="overview-panel overview-business"
    :data-board="board.id"
    :aria-label="board.label"
  >
    <div class="overview-panel-heading">
      <div class="overview-heading-title">
        <OverviewIcon :glyph="visual.glyph" :tone="visual.tone" boxed />
        <div class="overview-heading-copy">
          <h2>{{ board.label }}</h2>
          <p>{{ board.subtitle }}</p>
        </div>
      </div>
      <NTag
        class="overview-status overview-mono"
        :data-tone="visual.tone"
        size="small"
      >
        {{ board.status }}
      </NTag>
    </div>
    <div class="overview-metric-grid">
      <AppButton
        v-for="metric in metrics"
        :key="metric.id"
        :data-metric="metric.id"
        tone="text"
        class="overview-metric"
        :data-tone="metricAccent(metric)"
        :data-empty="metric.value === null"
        :data-plain-value="!metric.tone"
        :disabled="metric.value === null"
        @click="emit('metric', metric)"
      >
        <span class="overview-metric-copy">
          <span>{{ metric.label }}</span>
          <strong class="overview-mono">{{
            displayCount(metric.value)
          }}</strong>
          <small>{{ metric.detail }}</small>
          <NProgress
            class="overview-progress"
            type="line"
            :height="3"
            :show-indicator="false"
            :percentage="
              maxCount && metric.id !== 'groups'
                ? (100 * (metric.value ?? 0)) / maxCount
                : 0
            "
            color="var(--overview-accent)"
            rail-color="var(--border-default)"
            aria-hidden="true"
          />
        </span>
      </AppButton>
      <div v-if="!metrics.length" class="overview-muted">
        当前区域未选择指标
      </div>
    </div>
    <GroupTrack
      :label="board.trackLabel"
      :count-unit="board.id === 'listing' ? '家' : '组'"
      :cards="trackCards"
      :pinned="preference.pinned"
      :empty="board.trackCards.length ? '当前没有显示的卡片' : board.empty"
      @detail="emit('card', $event)"
    />
  </section>
</template>

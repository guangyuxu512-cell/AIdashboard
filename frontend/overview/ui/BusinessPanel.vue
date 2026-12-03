<script setup lang="ts">
import { computed } from 'vue'
import StatusTag from '@/shared/components/StatusTag.vue'
import AppButton from '@/shared/ui/AppButton.vue'

import type { Board, BoardMetric, TrackCard } from '../model/contracts'
import {
  displayCount,
  orderedCards,
  type DisplayPreference,
} from '../model/display'
import GroupTrack from './GroupTrack.vue'

const props = defineProps<{ board: Board; preference: DisplayPreference }>()
const emit = defineEmits<{
  metric: [value: BoardMetric]
  card: [value: TrackCard]
}>()
const metrics = computed(() =>
  orderedCards(props.board.metrics, props.preference),
)
const trackCards = computed(() =>
  props.board.trackCards.filter(
    (card) => !props.preference.trackHidden.includes(card.id),
  ),
)
</script>

<template>
  <section
    class="overview-panel overview-business"
    :data-board="board.id"
    :aria-label="board.label"
  >
    <div class="overview-panel-heading">
      <div class="overview-heading-copy">
        <h2>{{ board.label }}</h2>
        <p>{{ board.subtitle }}</p>
      </div>
      <StatusTag :label="board.status" :tone="board.statusTone" />
    </div>
    <div class="overview-metric-grid">
      <AppButton
        v-for="metric in metrics"
        :key="metric.id"
        :data-metric="metric.id"
        tone="text"
        class="overview-metric"
        :class="
          'overview-tone--' +
          (metric.value === null ? 'neutral' : (metric.tone ?? 'neutral'))
        "
        :disabled="metric.value === null"
        @click="emit('metric', metric)"
      >
        <span class="overview-metric-copy">
          <span>{{ metric.label }}</span>
          <strong>{{ displayCount(metric.value) }}</strong>
          <small>{{ metric.detail }}</small>
        </span>
      </AppButton>
      <div v-if="!metrics.length" class="overview-muted">
        当前区域未选择指标
      </div>
    </div>
    <GroupTrack
      :label="board.trackLabel"
      :cards="trackCards"
      :pinned="preference.pinned"
      :empty="board.trackCards.length ? '当前没有显示的卡片' : board.empty"
      @detail="emit('card', $event)"
    />
  </section>
</template>

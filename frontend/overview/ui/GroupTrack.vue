<script setup lang="ts">
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { useElementSize } from '@vueuse/core'
import { NButton, NIcon, NPopover } from 'naive-ui'
import { computed, ref } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'
import { overviewTrackSize } from '../design/theme'
import type { TrackCard } from '../model/contracts'
import { activeFirst } from '../model/display'
import { useTrack } from '../model/use-track'
import GroupCard from './GroupCard.vue'

const props = defineProps<{
  label: string
  cards: TrackCard[]
  pinned: string[]
  empty: string
  countUnit?: '组' | '家'
}>()
const emit = defineEmits<{ detail: [card: TrackCard] }>()

const body = ref<HTMLElement | null>(null)
const { track, canLeft, canRight, step, horizontalWheel, dragging, startDrag, moveDrag, endDrag, stopDraggedClick } = useTrack(() => overviewTrackSize.step)
const { width } = useElementSize(body)
const cardStep = overviewTrackSize.cardWidth + overviewTrackSize.gap
const slots = computed(() =>
  Math.max(1, Math.floor((width.value + overviewTrackSize.gap) / cardStep)),
)
const pins = computed(() => {
  const byId = new Map(props.cards.map((item) => [item.id, item]))
  return props.pinned.flatMap((id) => {
    const card = byId.get(id)
    return card ? [card] : []
  })
})
const fixed = computed(() =>
  pins.value.slice(
    0,
    props.cards.length > slots.value ? slots.value - 1 : slots.value,
  ),
)
const rolling = computed(() => {
  const fixedIds = new Set(fixed.value.map((item) => item.id))
  return activeFirst(
    props.cards.filter((item) => !fixedIds.has(item.id)),
    (card) => card.activity?.active === true,
  )
})
</script>

<template>
  <section class="overview-track">
    <div class="overview-track__heading">
      <h3>
        {{ label }}
        <span v-if="cards.length" class="overview-mono"
          >（{{ cards.length }} {{ countUnit ?? '组' }}）</span
        >
      </h3>
      <div class="overview-actions overview-track__controls">
        <NPopover
          v-if="pins.length > fixed.length"
          trigger="click"
          placement="bottom-end"
        >
          <template #trigger
            ><AppButton size="small" tone="text"
              >置顶 {{ pins.length }}</AppButton
            ></template
          >
          <div class="overview-pin-list">
            <AppButton
              v-for="item in pins"
              :key="item.id"
              size="small"
              tone="text"
              @click="emit('detail', item)"
            >
              {{ item.label }}
            </AppButton>
          </div>
        </NPopover>
        <NButton
          :aria-label="label + '向左滚动'"
          size="tiny"
          circle
          secondary
          :disabled="!canLeft"
          @click="step(-1)"
        >
          <NIcon :component="ChevronLeft" aria-hidden="true" />
        </NButton>
        <NButton
          :aria-label="label + '向右滚动'"
          size="tiny"
          circle
          secondary
          :disabled="!canRight"
          @click="step(1)"
        >
          <NIcon :component="ChevronRight" aria-hidden="true" />
        </NButton>
      </div>
    </div>
    <div ref="body" class="overview-track__body">
      <div v-if="fixed.length" class="overview-track__fixed">
        <GroupCard
          v-for="item in fixed"
          :key="item.id"
          :card="item"
          pinned
          @detail="emit('detail', $event)"
        />
      </div>
      <AppFadeScroll
        ref="track"
        axis="horizontal"
        class="overview-track__viewport"
        content-class="overview-track__cards"
        :class="{ 'overview-track--dragging': dragging }"
        :label="label"
        @wheel="horizontalWheel"
        @pointerdown="startDrag"
        @pointermove="moveDrag"
        @pointerup="endDrag"
        @pointercancel="endDrag"
        @lostpointercapture="endDrag"
        @pointerleave="!dragging && endDrag()"
        @click.capture="stopDraggedClick"
        @keydown.left.self.prevent="step(-1)"
        @keydown.right.self.prevent="step(1)"
      >
        <GroupCard
          v-for="item in rolling"
          :key="item.id"
          :card="item"
          @detail="emit('detail', $event)"
        />
        <template v-if="!cards.length">
          <div
            v-for="index in slots"
            :key="index"
            class="overview-track-card overview-track-card--empty"
            :aria-hidden="index !== 1"
          >
            <span v-if="index === 1">{{ empty }}</span>
            <span v-else class="overview-skeleton"></span>
          </div>
        </template>
      </AppFadeScroll>
    </div>
  </section>
</template>

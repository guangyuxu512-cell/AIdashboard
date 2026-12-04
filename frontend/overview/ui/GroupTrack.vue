<script setup lang="ts">
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import {
  useElementSize,
  usePreferredReducedMotion,
  useScroll,
} from '@vueuse/core'
import { NButton, NIcon, NPopover } from 'naive-ui'
import { computed, ref, watch } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import { overviewTrackSize } from '../design/theme'
import type { TrackCard } from '../model/contracts'
import GroupCard from './GroupCard.vue'

const props = defineProps<{
  label: string
  cards: TrackCard[]
  pinned: string[]
  empty: string
}>()
const emit = defineEmits<{ detail: [card: TrackCard] }>()

const body = ref<HTMLElement | null>(null)
const viewport = ref<HTMLElement | null>(null)
const { width } = useElementSize(body)
const { arrivedState, measure } = useScroll(viewport, {
  offset: { left: 2, right: 2 },
})
const reducedMotion = usePreferredReducedMotion()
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
  return props.cards
    .filter((item) => !fixedIds.has(item.id))
    .sort(
      (left, right) =>
        Number(right.activity?.active === true) -
        Number(left.activity?.active === true),
    )
})
const canLeft = computed(() => !arrivedState.left)
const canRight = computed(() => !arrivedState.right)
watch([width, rolling], measure, { flush: 'post', immediate: true })

function step(direction: number) {
  viewport.value?.scrollBy({
    left: direction * overviewTrackSize.step,
    behavior: reducedMotion.value === 'reduce' ? 'auto' : 'smooth',
  })
}

function horizontalWheel(event: WheelEvent) {
  if (Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return
  if (event.deltaY > 0 ? !canRight.value : !canLeft.value) return
  const el = viewport.value
  if (!el) return
  const multiplier =
    event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? el.clientWidth : 1
  event.preventDefault()
  el.scrollLeft += event.deltaY * multiplier
}

const dragging = ref(false)
let origin: { id: number; x: number; scroll: number } | undefined
let dragged = false
function startDrag(event: PointerEvent) {
  dragged = false
  if (
    event.pointerType !== 'mouse' ||
    event.button !== 0 ||
    (!canLeft.value && !canRight.value)
  )
    return
  origin = {
    id: event.pointerId,
    x: event.clientX,
    scroll: viewport.value?.scrollLeft ?? 0,
  }
}
function moveDrag(event: PointerEvent) {
  const el = viewport.value
  if (!el || !origin || origin.id !== event.pointerId) return
  if (!(event.buttons & 1)) {
    endDrag()
    return
  }
  const distance = event.clientX - origin.x
  if (!dragging.value && Math.abs(distance) < 5) return
  if (!dragging.value) el.setPointerCapture(event.pointerId)
  dragging.value = dragged = true
  const zoom = el.getBoundingClientRect().width / el.clientWidth
  el.scrollLeft = origin.scroll - distance / zoom
}
function endDrag() {
  origin = undefined
  dragging.value = false
}
function stopDraggedClick(event: MouseEvent) {
  if (!dragged || event.detail === 0) return
  dragged = false
  event.preventDefault()
  event.stopPropagation()
}
</script>

<template>
  <section class="overview-track">
    <div class="overview-track__heading">
      <h3>
        {{ label }}
        <span v-if="cards.length" class="overview-mono"
          >（{{ cards.length }} 组）</span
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
      <div
        ref="viewport"
        class="overview-track__viewport"
        :class="{ 'overview-track--dragging': dragging }"
        :data-fade-left="canLeft"
        :data-fade-right="canRight"
        :aria-label="label"
        :tabindex="canLeft || canRight ? 0 : undefined"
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
      </div>
    </div>
  </section>
</template>

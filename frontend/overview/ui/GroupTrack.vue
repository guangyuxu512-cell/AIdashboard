<script setup lang="ts">
import {
  useElementSize,
  useIntervalFn,
  usePreferredReducedMotion,
} from '@vueuse/core'
import { NPopover } from 'naive-ui'
import { computed, ref, watch } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import type { TrackCard } from '../model/contracts'

const props = defineProps<{
  label: string
  cards: TrackCard[]
  pinned: string[]
  empty: string
}>()
const emit = defineEmits<{ detail: [card: TrackCard] }>()
const track = ref<HTMLElement | null>(null)
const { width } = useElementSize(track)
const reducedMotion = usePreferredReducedMotion()
const hovered = ref(false)
const focused = ref(false)
const page = ref(0)
const direction = ref<'next' | 'previous'>('next')
const slots = computed(() =>
  width.value >= 405 || !width.value ? 3 : width.value >= 220 ? 2 : 1,
)
const pins = computed(() =>
  props.pinned.flatMap((id) => {
    const item = props.cards.find((card) => card.id === id)
    return item ? [item] : []
  }),
)
const fixed = computed(() =>
  pins.value.slice(
    0,
    Math.max(0, slots.value - (props.cards.length > slots.value ? 1 : 0)),
  ),
)
const rolling = computed(() =>
  props.cards.filter(
    (card) => !fixed.value.some((item) => item.id === card.id),
  ),
)
const remaining = computed(() => Math.max(1, slots.value - fixed.value.length))
const pages = computed(() =>
  Math.max(1, Math.ceil(rolling.value.length / remaining.value)),
)
const visible = computed(() => [
  ...fixed.value,
  ...rolling.value.slice(
    page.value * remaining.value,
    page.value * remaining.value +
      Math.max(0, slots.value - fixed.value.length),
  ),
])
const placeholders = computed(() =>
  Math.max(0, slots.value - visible.value.length),
)

function step(delta: number) {
  if (pages.value === 1) return
  direction.value = delta > 0 ? 'next' : 'previous'
  page.value = (page.value + delta + pages.value) % pages.value
}

const rotation = useIntervalFn(() => step(1), 9000, { immediate: false })
watch(
  [pages, hovered, focused, reducedMotion],
  () => {
    if (page.value >= pages.value) page.value = 0
    if (
      pages.value > 1 &&
      !hovered.value &&
      !focused.value &&
      reducedMotion.value !== 'reduce'
    )
      rotation.resume()
    else rotation.pause()
  },
  { immediate: true },
)

function resumeOnExit(event: FocusEvent) {
  focused.value = !!(
    event.currentTarget instanceof HTMLElement &&
    event.relatedTarget instanceof Node &&
    event.currentTarget.contains(event.relatedTarget)
  )
}
</script>

<template>
  <section
    class="overview-track"
    @mouseenter="hovered = true"
    @mouseleave="hovered = false"
    @focusin="focused = true"
    @focusout="resumeOnExit"
  >
    <div class="overview-track__heading">
      <h3>
        {{ label }}
        <span v-if="cards.length" class="overview-muted"
          >（{{ cards.length }}）</span
        >
      </h3>
      <div class="overview-actions">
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
        <template v-if="pages > 1">
          <AppButton
            size="small"
            :aria-label="label + '上一组'"
            @click="step(-1)"
            >‹</AppButton
          >
          <AppButton
            size="small"
            :aria-label="label + '下一组'"
            @click="step(1)"
            >›</AppButton
          >
        </template>
      </div>
    </div>
    <div
      ref="track"
      class="overview-track__viewport"
      :style="{ '--overview-slots': slots }"
    >
      <div
        :key="page"
        class="overview-track__cards"
        :class="pages > 1 && 'overview-track--' + direction"
      >
        <AppButton
          v-for="item in visible"
          :key="item.id"
          class="overview-track-card"
          tone="text"
          :class="{ 'overview-track-card--pinned': pinned.includes(item.id) }"
          :title="item.label"
          @click="emit('detail', item)"
        >
          <span class="overview-card-copy">
            <strong>{{ item.label }}</strong>
            <small
              >{{ pinned.includes(item.id) ? '置顶 · ' : ''
              }}{{ item.detail }}</small
            >
          </span>
        </AppButton>
        <div
          v-for="i in placeholders"
          :key="'empty-' + i"
          class="overview-track-card overview-track-card--empty"
          :aria-hidden="visible.length > 0 || i !== 1"
        >
          <span v-if="!visible.length && i === 1">{{ empty }}</span>
          <span v-else class="overview-skeleton" />
        </div>
      </div>
    </div>
  </section>
</template>

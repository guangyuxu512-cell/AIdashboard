<script setup lang="ts">
import { useResizeObserver, useScroll } from '@vueuse/core'
import { computed, onMounted, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    axis?: 'horizontal' | 'vertical'
    label: string
    contentClass?: string
  }>(),
  { axis: 'vertical' },
)

const viewport = ref<HTMLElement | null>(null)
const content = ref<HTMLElement | null>(null)
const overflowing = ref(false)
const horizontal = computed(() => props.axis === 'horizontal')
const { arrivedState, measure: measureScroll } = useScroll(viewport, {
  offset: { left: 2, right: 2, top: 2, bottom: 2 },
})
const canScrollStart = computed(
  () =>
    overflowing.value &&
    !(horizontal.value ? arrivedState.left : arrivedState.top),
)
const canScrollEnd = computed(
  () =>
    overflowing.value &&
    !(horizontal.value ? arrivedState.right : arrivedState.bottom),
)

function measure() {
  const el = viewport.value
  overflowing.value =
    !!el &&
    (horizontal.value
      ? el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 2
      : el.clientHeight > 0 && el.scrollHeight > el.clientHeight + 2)
  measureScroll()
}

useResizeObserver([viewport, content], measure)
onMounted(measure)
watch(horizontal, measure, { flush: 'post' })

defineExpose({ viewport, canScrollStart, canScrollEnd })
</script>

<template>
  <div
    ref="viewport"
    class="app-fade-scroll"
    :data-axis="axis"
    :data-fade-start="canScrollStart"
    :data-fade-end="canScrollEnd"
    :aria-label="label"
    role="region"
    :tabindex="overflowing ? 0 : undefined"
  >
    <div ref="content" class="app-fade-scroll__content" :class="contentClass">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.app-fade-scroll {
  --fade-direction: to bottom;
  --fade-distance: min(var(--app-scroll-fade, var(--space-6)), 25%);
  --fade-start: 0px;
  --fade-end: 0px;
  min-inline-size: 0;
  min-block-size: 0;
  overflow-x: hidden;
  overflow-y: auto;
  scrollbar-width: none;
}

.app-fade-scroll[data-axis='horizontal'] {
  --fade-direction: to right;
  overflow-x: auto;
  overflow-y: hidden;
}

.app-fade-scroll::-webkit-scrollbar {
  display: none;
}

.app-fade-scroll[data-fade-start='true'] {
  --fade-start: var(--fade-distance);
}

.app-fade-scroll[data-fade-end='true'] {
  --fade-end: var(--fade-distance);
}

.app-fade-scroll:is([data-fade-start='true'], [data-fade-end='true']) {
  mask-image: linear-gradient(
    var(--fade-direction),
    transparent 0,
    black var(--fade-start),
    black calc(100% - var(--fade-end)),
    transparent 100%
  );
}

.app-fade-scroll:focus-visible {
  outline: 2px solid var(--text-link);
  outline-offset: -2px;
}

.app-fade-scroll__content {
  min-inline-size: 0;
}

.app-fade-scroll[data-axis='horizontal'] > .app-fade-scroll__content {
  inline-size: max-content;
  min-inline-size: 100%;
  min-block-size: 100%;
}
</style>

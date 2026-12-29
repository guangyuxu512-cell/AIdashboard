import { usePreferredReducedMotion } from '@vueuse/core'
import { computed, ref } from 'vue'
import type AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'

export function useTrack(distance: () => number) {
  const track = ref<InstanceType<typeof AppFadeScroll>>()
  const viewport = computed(() => track.value?.viewport)
  const reducedMotion = usePreferredReducedMotion()
  const canLeft = computed(() => track.value?.canScrollStart ?? false)
  const canRight = computed(() => track.value?.canScrollEnd ?? false)

  function step(direction: number) {
    viewport.value?.scrollBy({
      left: direction * distance(),
      behavior: reducedMotion.value === 'reduce' ? 'auto' : 'smooth',
    })
  }

  function horizontalWheel(event: WheelEvent) {
    if (Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return
    if (event.deltaY > 0 ? !canRight.value : !canLeft.value) return
    const el = viewport.value
    if (!el) return
    const multiplier = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? el.clientWidth : 1
    event.preventDefault()
    el.scrollLeft += event.deltaY * multiplier
  }

  const dragging = ref(false)
  let origin: { id: number; x: number; scroll: number } | undefined
  let dragged = false
  function startDrag(event: PointerEvent) {
    dragged = false
    if (event.pointerType !== 'mouse' || event.button !== 0 || (!canLeft.value && !canRight.value)) return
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

  return {
    track,
    canLeft,
    canRight,
    step,
    horizontalWheel,
    dragging,
    startDrag,
    moveDrag,
    endDrag,
    stopDraggedClick,
  }
}

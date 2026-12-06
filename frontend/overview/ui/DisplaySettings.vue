<script setup lang="ts">
import { NAlert, NCheckbox, NModal, NSelect } from 'naive-ui'
import { computed, ref, watch } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import type { Board } from '../model/contracts'
import {
  boardIds,
  boardNames,
  orderedCards,
  type ActorCard,
  type DisplayPreference,
  type PreferenceArea,
} from '../model/display'

const shown = defineModel<boolean>('show', { required: true })
const props = defineProps<{
  boards: Board[]
  actors: ActorCard[]
  preferences: Record<PreferenceArea, DisplayPreference>
  disabled: boolean
  syncFailed: boolean
}>()
const emit = defineEmits<{
  update: [area: PreferenceArea, value: DisplayPreference]
  retry: []
}>()
const area = ref<PreferenceArea>('operations')
const trackId = ref<string | null>(null)
const options = [
  ...boardIds.map((value) => ({ label: boardNames[value], value })),
  { label: 'AI 岗位', value: 'actors' },
]
const board = computed(() =>
  props.boards.find((item) => item.id === area.value),
)
const preference = computed(() => props.preferences[area.value])
const cards = computed(() =>
  orderedCards(
    area.value === 'actors'
      ? props.actors.map((item) => ({ id: item.id, label: item.name }))
      : (board.value?.metrics ?? []),
    preference.value,
    true,
  ),
)
const trackOptions = computed(
  () =>
    board.value?.trackCards.map(({ id, label }) => ({ value: id, label })) ??
    [],
)
watch(
  trackOptions,
  (items) => {
    if (!items.some((item) => item.value === trackId.value))
      trackId.value = items[0]?.value ?? null
  },
  { immediate: true },
)

const set = (items: string[], id: string, included: boolean) =>
  included ? [...new Set([...items, id])] : items.filter((item) => item !== id)

function showMetric(id: string, visible: boolean) {
  emit('update', area.value, {
    ...preference.value,
    hidden: set(preference.value.hidden, id, !visible),
  })
}

function move(index: number, delta: number) {
  const list = cards.value.map((card) => card.id)
  const next = index + delta
  if (next < 0 || next >= list.length) return
  ;[list[index], list[next]] = [list[next], list[index]]
  emit('update', area.value, { ...preference.value, order: list })
}

function showTrack(visible: boolean) {
  if (!trackId.value) return
  emit('update', area.value, {
    ...preference.value,
    trackHidden: set(preference.value.trackHidden, trackId.value, !visible),
    pinned: visible
      ? preference.value.pinned
      : set(preference.value.pinned, trackId.value, false),
  })
}

function pinTrack(pinned: boolean) {
  if (!trackId.value) return
  emit('update', area.value, {
    ...preference.value,
    pinned: set(preference.value.pinned, trackId.value, pinned),
    trackHidden: pinned
      ? set(preference.value.trackHidden, trackId.value, false)
      : preference.value.trackHidden,
  })
}
</script>

<template>
  <NModal
    v-model:show="shown"
    preset="card"
    title="卡片设置"
    class="overview-settings"
    :bordered="false"
  >
    <div class="overview-form">
      <NAlert v-if="syncFailed" type="warning" :show-icon="false">
        看板设置暂未同步，当前显示本机保存的配置。
        <AppButton size="small" @click="emit('retry')">重试同步</AppButton>
      </NAlert>
      <label for="overview-setting-area">区域</label>
      <NSelect
        v-model:value="area"
        :options="options"
        input-id="overview-setting-area"
      />
      <h3>{{ area === 'actors' ? '岗位卡片' : '固定指标' }}</h3>
      <ul class="overview-settings-list">
        <li v-for="(item, i) in cards" :key="item.id">
          <NCheckbox
            :checked="!preference.hidden.includes(item.id)"
            :disabled="disabled"
            :aria-disabled="disabled"
            @update:checked="showMetric(item.id, $event)"
          >
            {{ item.label }}
          </NCheckbox>
          <div class="overview-actions">
            <AppButton
              :disabled="disabled || i === 0"
              size="small"
              :aria-label="'上移 ' + item.label"
              @click="move(i, -1)"
              >↑</AppButton
            >
            <AppButton
              :disabled="disabled || i === cards.length - 1"
              size="small"
              :aria-label="'下移 ' + item.label"
              @click="move(i, 1)"
              >↓</AppButton
            >
          </div>
        </li>
      </ul>
      <template v-if="trackOptions.length">
        <h3>{{ board?.trackLabel }}</h3>
        <NSelect
          v-model:value="trackId"
          :options="trackOptions"
          filterable
          aria-label="选择分组或店铺"
        />
        <div v-if="trackId" class="overview-actions">
          <NCheckbox
            :checked="!preference.trackHidden.includes(trackId)"
            :disabled="disabled"
            :aria-disabled="disabled"
            @update:checked="showTrack"
            >显示卡片</NCheckbox
          >
          <NCheckbox
            :checked="preference.pinned.includes(trackId)"
            :disabled="disabled"
            :aria-disabled="disabled"
            @update:checked="pinTrack"
            >置顶卡片</NCheckbox
          >
        </div>
      </template>
    </div>
    <template #footer
      ><AppButton tone="primary" @click="shown = false"
        >完成</AppButton
      ></template
    >
  </NModal>
</template>

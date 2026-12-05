<script setup lang="ts">
import { NModal } from 'naive-ui'
import type { Component } from 'vue'

import type { OverviewAccent } from '../design/theme'
import OverviewIcon from './OverviewIcon.vue'

const show = defineModel<boolean>('show', { required: true })
defineProps<{
  title: string
  glyph: Component
  tone: OverviewAccent
  scale: number
  fixedHeight?: boolean
}>()
</script>

<template>
  <NModal
    v-model:show="show"
    :aria-label="title"
    :style="{ '--overview-modal-scale': scale }"
    preset="card"
    size="large"
    class="overview-modal"
    :class="{ 'overview-modal--fixed': fixedHeight }"
    :mask-closable="false"
  >
    <template #header>
      <div class="overview-modal__heading">
        <div class="overview-modal__title">
          <OverviewIcon :glyph="glyph" :tone="tone" boxed />
          <div>
            <strong>{{ title }}</strong>
            <div
              v-if="$slots.description"
              class="overview-muted overview-modal__caption"
            >
              <slot name="description" />
            </div>
          </div>
        </div>
        <div v-if="$slots.actions" class="overview-modal__actions">
          <slot name="actions" />
        </div>
      </div>
    </template>
    <slot />
  </NModal>
</template>

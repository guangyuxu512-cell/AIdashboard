<script setup lang="ts">
import { NTag } from 'naive-ui'

import StatusTag from '@/shared/components/StatusTag.vue'

import type { HealthLine } from '../model/control-details'
import { displayTime } from '../model/display'

defineProps<{
  items: HealthLine[]
  title: string
  countLabel: string
  empty: string
  accounts?: boolean
}>()
</script>

<template>
  <section
    class="overview-modal__tile overview-health-list"
    :class="{ 'overview-health-list--accounts': accounts }"
  >
    <header class="overview-modal__row">
      <strong>{{ title }}</strong>
      <span class="overview-muted overview-mono"
        >{{ items.length }} {{ countLabel }}</span
      >
    </header>
    <div
      v-for="item in items"
      :key="item.key"
      class="overview-modal__row overview-health-line"
      :data-abnormal="item.abnormal"
    >
      <div class="overview-modal__inline overview-health-line__name">
        <strong :title="item.name">{{ item.name }}</strong>
        <NTag
          v-if="accounts && item.meta"
          class="overview-health-line__platform"
          type="primary"
          size="tiny"
        >{{ item.meta }}</NTag>
        <StatusTag v-else-if="item.meta" :label="item.meta" />
      </div>
      <div class="overview-modal__inline overview-health-line__status">
        <StatusTag
          v-for="status in item.statuses"
          :key="status.label"
          v-bind="status"
          bordered
        />
        <time
          v-if="item.time"
          class="overview-muted overview-mono"
          :datetime="item.time"
          :title="displayTime(item.time)"
          >{{ displayTime(item.time) }}</time
        >
      </div>
    </div>
    <p v-if="!items.length" class="overview-modal__empty">{{ empty }}</p>
  </section>
</template>

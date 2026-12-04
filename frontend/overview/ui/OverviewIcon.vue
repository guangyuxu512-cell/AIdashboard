<script setup lang="ts">
import { NIcon } from 'naive-ui'
import type { Component } from 'vue'

import type { OverviewAccent } from '../design/theme'

defineProps<{ glyph: Component; tone: OverviewAccent; boxed?: boolean }>()
</script>

<template>
  <span
    class="overview-icon"
    :class="{ 'overview-icon--boxed': boxed }"
    :data-tone="tone"
    aria-hidden="true"
  >
    <NIcon :component="glyph" />
  </span>
</template>

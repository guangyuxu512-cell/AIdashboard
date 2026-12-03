<script setup lang="ts">
import { computed, watchEffect } from 'vue'
import {
  darkTheme,
  dateZhCN,
  NConfigProvider,
  NGlobalStyle,
  NMessageProvider,
  zhCN,
} from 'naive-ui'
import { RouterView } from 'vue-router'

import {
  overviewPalettes,
  applyOverviewPalette,
  overviewThemeOverrides,
  useOverviewTheme,
} from './design/theme'

const settings = useOverviewTheme()
const palette = computed(() => overviewPalettes[settings.theme])
const overrides = computed(() => overviewThemeOverrides(palette.value))
watchEffect(() => applyOverviewPalette(palette.value))
</script>

<template>
  <NConfigProvider
    abstract
    :theme="settings.theme === 'light' ? null : darkTheme"
    :theme-overrides="overrides"
    :locale="zhCN"
    :date-locale="dateZhCN"
  >
    <NGlobalStyle />
    <NMessageProvider>
      <RouterView />
    </NMessageProvider>
  </NConfigProvider>
</template>

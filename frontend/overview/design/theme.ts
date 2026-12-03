import { useStorage } from '@vueuse/core'
import type { GlobalThemeOverrides } from 'naive-ui'
import { defineStore } from 'pinia'
import { computed } from 'vue'

export const overviewPalettes = {
  dark: {
    label: '炭黑哑光',
    page: '#0B0B0D',
    panel: '#131316',
    tile: '#1A1A1F',
    track: '#0F0F12',
    border: '#24242B',
    outline: '#34343E',
    text: '#F4F4F6',
    muted: '#9E9EA9',
    primary: '#4E7FE8',
    info: '#2CA3B8',
    success: '#26A66F',
    warning: '#DC8B2C',
    error: '#DC4E4E',
  },
  light: {
    label: '极简纸白',
    page: '#F3F4F6',
    panel: '#FFFFFF',
    tile: '#F8F9FB',
    track: '#ECEEF2',
    border: '#E2E5EB',
    outline: '#CBD1DC',
    text: '#111318',
    muted: '#4E5563',
    primary: '#2F64D8',
    info: '#1D7E91',
    success: '#1B8A5A',
    warning: '#A95D10',
    error: '#C93B3B',
  },
  pine: {
    label: '松烟墨绿',
    page: '#0D110F',
    panel: '#141A17',
    tile: '#1B231F',
    track: '#101513',
    border: '#26312C',
    outline: '#36453E',
    text: '#ECEEE8',
    muted: '#98A39C',
    primary: '#2FA372',
    info: '#5288C9',
    success: '#2FA372',
    warning: '#D99426',
    error: '#D4534A',
  },
  clay: {
    label: '黑金陶土',
    page: '#110F0E',
    panel: '#191615',
    tile: '#221E1C',
    track: '#141110',
    border: '#2F2926',
    outline: '#423A36',
    text: '#F2EEE9',
    muted: '#A69D95',
    primary: '#DE982E',
    info: '#5A82C4',
    success: '#349C74',
    warning: '#DE982E',
    error: '#D55C54',
  },
} as const

export type OverviewTheme = keyof typeof overviewPalettes
type Palette = (typeof overviewPalettes)[OverviewTheme]

export const overviewThemeOptions = Object.entries(overviewPalettes).map(
  ([value, palette]) => ({
    label: palette.label,
    value,
  }),
)

export const useOverviewTheme = defineStore('overview-theme', () => {
  const stored = useStorage<OverviewTheme>('mirgeagent.theme.v1', 'dark')
  const theme = computed(() =>
    Object.hasOwn(overviewPalettes, stored.value) ? stored.value : 'dark',
  )
  function select(value: string) {
    if (Object.hasOwn(overviewPalettes, value))
      stored.value = value as OverviewTheme
  }
  return { theme, select }
})

export function applyOverviewPalette(palette: Palette): void {
  const tokens = {
    '--bg-app': palette.page,
    '--bg-card': palette.panel,
    '--bg-surface': palette.panel,
    '--overview-tile': palette.tile,
    '--overview-track': palette.track,
    '--border-default': palette.border,
    '--border-strong': palette.outline,
    '--text-primary': palette.text,
    '--text-secondary': palette.muted,
    '--text-muted': palette.muted,
    '--text-link': palette.primary,
    '--status-info': palette.info,
    '--status-success': palette.success,
    '--status-warning': palette.warning,
    '--status-danger': palette.error,
    '--overview-primary': palette.primary,
  }
  for (const [name, value] of Object.entries(tokens))
    document.documentElement.style.setProperty(name, value)
}

export function overviewThemeOverrides(palette: Palette): GlobalThemeOverrides {
  return {
    common: {
      primaryColor: palette.primary,
      primaryColorHover: palette.primary,
      primaryColorPressed: palette.primary,
      primaryColorSuppl: palette.primary,
      infoColor: palette.info,
      successColor: palette.success,
      warningColor: palette.warning,
      errorColor: palette.error,
      textColorBase: palette.text,
      textColor1: palette.text,
      textColor2: palette.muted,
      textColor3: palette.muted,
      bodyColor: palette.page,
      cardColor: palette.panel,
      popoverColor: palette.panel,
      modalColor: palette.panel,
      borderColor: palette.border,
      dividerColor: palette.border,
      borderRadius: 'var(--overview-control-radius)',
      fontFamily: 'var(--font-family-base)',
    },
  }
}

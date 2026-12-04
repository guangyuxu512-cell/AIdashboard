import { useStorage } from '@vueuse/core'
import type { GlobalThemeOverrides } from 'naive-ui'
import { defineStore } from 'pinia'
import { computed } from 'vue'

import type { MetricTone } from '../model/contracts'

export const overviewReferenceSize = { width: 1755, height: 906 } as const
export const overviewTrackSize = { cardWidth: 186, gap: 10, step: 210 } as const

export const overviewPalettes = {
  dark: {
    label: '炭黑哑光',
    page: '#0B0B0D',
    panel: '#131316',
    tile: '#1A1A1F',
    track: '#0F0F12',
    elevated: '#222228',
    border: '#24242B',
    outline: '#34343E',
    text: '#F4F4F6',
    secondary: '#9E9EA9',
    muted: '#686873',
    dotBorder: '#52525B',
    accents: {
      blue: ['#4E7FE8', '#162035', '#253659'],
      cyan: ['#2CA3B8', '#14252A', '#203B43'],
      emerald: ['#26A66F', '#132820', '#1E4234'],
      amber: ['#DC8B2C', '#2A1E11', '#47331D'],
      coral: ['#DC4E4E', '#2A1617', '#472325'],
    },
  },
  light: {
    label: '极简纸白',
    page: '#F3F4F6',
    panel: '#FFFFFF',
    tile: '#F8F9FB',
    track: '#ECEEF2',
    elevated: '#F1F3F7',
    border: '#E2E5EB',
    outline: '#CBD1DC',
    text: '#111318',
    secondary: '#4E5563',
    muted: '#868E9C',
    dotBorder: '#CBD1DC',
    accents: {
      blue: ['#2F64D8', '#EDF3FE', '#C4D7FA'],
      cyan: ['#1D7E91', '#EBF6F8', '#BBE0E7'],
      emerald: ['#1B8A5A', '#EAF7F1', '#B8E5D1'],
      amber: ['#C47118', '#FDF4EA', '#F3D5B1'],
      coral: ['#C93B3B', '#FDECEC', '#F5C2C2'],
    },
  },
  pine: {
    label: '松烟墨绿',
    page: '#0D110F',
    panel: '#141A17',
    tile: '#1B231F',
    track: '#101513',
    elevated: '#232D28',
    border: '#26312C',
    outline: '#36453E',
    text: '#ECEEE8',
    secondary: '#98A39C',
    muted: '#637069',
    dotBorder: '#2FA372',
    accents: {
      blue: ['#5288C9', '#172433', '#253B54'],
      cyan: ['#329E96', '#142927', '#20423F'],
      emerald: ['#2FA372', '#142B22', '#214738'],
      amber: ['#D99426', '#2B2112', '#47361D'],
      coral: ['#D4534A', '#2B1817', '#472725'],
    },
  },
  clay: {
    label: '黑金陶土',
    page: '#110F0E',
    panel: '#191615',
    tile: '#221E1C',
    track: '#141110',
    elevated: '#2B2623',
    border: '#2F2926',
    outline: '#423A36',
    text: '#F2EEE9',
    secondary: '#A69D95',
    muted: '#736B64',
    dotBorder: '#DE982E',
    accents: {
      blue: ['#5A82C4', '#1A2230', '#2B384F'],
      cyan: ['#38969E', '#162729', '#244042'],
      emerald: ['#349C74', '#162922', '#244539'],
      amber: ['#DE982E', '#2E2213', '#4D391F'],
      coral: ['#D96245', '#2E1B16', '#4D2C24'],
    },
  },
} as const

export type OverviewTheme = keyof typeof overviewPalettes
type Palette = (typeof overviewPalettes)[OverviewTheme]
export type OverviewAccent = keyof Palette['accents'] | 'neutral'

export const statusAccent: Record<MetricTone, OverviewAccent> = {
  neutral: 'neutral',
  info: 'cyan',
  success: 'emerald',
  warning: 'amber',
  error: 'coral',
}

export const overviewThemeOptions = Object.entries(overviewPalettes).map(
  ([value, palette]) => ({
    label: palette.label,
    value,
    dot: value === 'light' ? palette.panel : palette.tile,
    dotBorder: palette.dotBorder,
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
  const tokens: Record<string, string> = {
    '--bg-app': palette.page,
    '--bg-card': palette.panel,
    '--bg-surface': palette.panel,
    '--overview-tile': palette.tile,
    '--overview-track': palette.track,
    '--overview-elevated': palette.elevated,
    '--border-default': palette.border,
    '--border-strong': palette.outline,
    '--text-primary': palette.text,
    '--text-secondary': palette.secondary,
    '--text-muted': palette.muted,
    '--text-link': palette.accents.blue[0],
    '--status-info': palette.accents.cyan[0],
    '--status-success': palette.accents.emerald[0],
    '--status-warning': palette.accents.amber[0],
    '--status-danger': palette.accents.coral[0],
    '--overview-group-width': overviewTrackSize.cardWidth + 'px',
    '--overview-group-gap': overviewTrackSize.gap + 'px',
  }

  for (const [name, [color, background, border]] of Object.entries(
    palette.accents,
  )) {
    tokens['--overview-' + name] = color
    tokens['--overview-' + name + '-bg'] = background
    tokens['--overview-' + name + '-border'] = border
  }
  for (const [name, value] of Object.entries(tokens))
    document.documentElement.style.setProperty(name, value)
}

export function overviewThemeOverrides(palette: Palette): GlobalThemeOverrides {
  const { blue, cyan, emerald, amber, coral } = palette.accents
  return {
    common: {
      primaryColor: blue[0],
      primaryColorHover: blue[0],
      primaryColorPressed: blue[0],
      primaryColorSuppl: blue[0],
      infoColor: cyan[0],
      successColor: emerald[0],
      warningColor: amber[0],
      errorColor: coral[0],
      textColorBase: palette.text,
      textColor1: palette.text,
      textColor2: palette.secondary,
      textColor3: palette.muted,
      bodyColor: palette.page,
      cardColor: palette.panel,
      popoverColor: palette.tile,
      modalColor: palette.panel,
      borderColor: palette.border,
      dividerColor: palette.border,
      borderRadius: 'var(--overview-control-radius)',
      fontFamily: 'var(--overview-font-sans)',
    },
  }
}

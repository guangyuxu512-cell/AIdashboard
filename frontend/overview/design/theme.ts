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
    elevated: '#222229',
    border: '#26262E',
    outline: '#353540',
    text: '#F2F2F5',
    secondary: '#9898A6',
    muted: '#646472',
    dotBorder: '#52525B',
    primary: ['#4E7FE8', '#6491F2', '#3D6CD1'],
    accents: {
      blue: ['#4E7FE8', '#162035', '#253659'],
      cyan: ['#2A9D9E', '#14252A', '#203B43'],
      emerald: ['#23A56B', '#132820', '#1E4234'],
      amber: ['#DC8B2C', '#2A1E11', '#47331D'],
      coral: ['#DC4C4C', '#2A1617', '#472325'],
    },
  },
  light: {
    label: '极简纸白',
    page: '#F3F4F6',
    panel: '#FFFFFF',
    tile: '#F8F9FA',
    track: '#ECEEF2',
    elevated: '#EFEFF2',
    border: '#E2E4E9',
    outline: '#CBD0D8',
    text: '#14151A',
    secondary: '#5A5E6B',
    muted: '#8C919E',
    dotBorder: '#CBD0D8',
    primary: ['#2F64D8', '#4376E6', '#2452B8'],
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
    page: '#0B100E',
    panel: '#121916',
    tile: '#18221E',
    track: '#0E1412',
    elevated: '#1F2B26',
    border: '#24332D',
    outline: '#32463E',
    text: '#EDF3F0',
    secondary: '#8FA39B',
    muted: '#5C7068',
    dotBorder: '#23A56B',
    primary: ['#23A56B', '#31B87B', '#1B8756'],
    accents: {
      blue: ['#5288C9', '#172433', '#253B54'],
      cyan: ['#2A9D9E', '#142927', '#20423F'],
      emerald: ['#23A56B', '#142B22', '#214738'],
      amber: ['#DC8B2C', '#2B2112', '#47361D'],
      coral: ['#DC4C4C', '#2B1817', '#472725'],
    },
  },
  clay: {
    label: '黑金陶土',
    page: '#100E0C',
    panel: '#181411',
    tile: '#211C18',
    track: '#14110E',
    elevated: '#2A231E',
    border: '#332B24',
    outline: '#453A30',
    text: '#F4EFEA',
    secondary: '#A69A8E',
    muted: '#70655B',
    dotBorder: '#DC8B2C',
    primary: ['#DC8B2C', '#E89B41', '#C27720'],
    accents: {
      blue: ['#4E7FE8', '#1A2230', '#2B384F'],
      cyan: ['#2A9D9E', '#162729', '#244042'],
      emerald: ['#23A56B', '#162922', '#244539'],
      amber: ['#DC8B2C', '#2E2213', '#4D391F'],
      coral: ['#DC4C4C', '#2E1B16', '#4D2C24'],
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
  const [primary, hover, pressed] = palette.primary
  const statusSurfaces = {
    color: palette.panel,
    border: '1px solid ' + palette.border,
    colorInfo: cyan[1],
    borderInfo: '1px solid ' + cyan[2],
    colorSuccess: emerald[1],
    borderSuccess: '1px solid ' + emerald[2],
    colorWarning: amber[1],
    borderWarning: '1px solid ' + amber[2],
    colorError: coral[1],
    borderError: '1px solid ' + coral[2],
  }
  return {
    common: {
      primaryColor: primary,
      primaryColorHover: hover,
      primaryColorPressed: pressed,
      primaryColorSuppl: primary,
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
      fontFamilyMono: 'var(--overview-font-mono)',
    },
    Tag: {
      ...statusSurfaces,
      colorBordered: palette.panel,
      textColor: palette.secondary,
      colorPrimary: blue[1],
      colorBorderedPrimary: blue[1],
      textColorPrimary: blue[0],
      borderPrimary: '1px solid ' + blue[2],
      colorBorderedInfo: cyan[1],
      textColorInfo: cyan[0],
      colorBorderedSuccess: emerald[1],
      textColorSuccess: emerald[0],
      colorBorderedWarning: amber[1],
      textColorWarning: amber[0],
      colorBorderedError: coral[1],
      textColorError: coral[0],
    },
    Alert: {
      ...statusSurfaces,
      iconColorInfo: cyan[0],
      iconColorSuccess: emerald[0],
      iconColorWarning: amber[0],
      iconColorError: coral[0],
    },
    Tooltip: { color: palette.tile, textColor: palette.text },
  }
}

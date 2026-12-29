import { useStorage } from '@vueuse/core'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { z } from 'zod'

import { ApiError, httpClient } from '@/shared/api'
import {
  defaultPreferences,
  normalizePreferences,
  type DisplayPreference,
  type PreferenceArea,
} from './display'

export type Preferences = Record<PreferenceArea, DisplayPreference>
const ids = z.array(z.string().min(1).max(200)).max(500)
const area = z.object({ order: ids, hidden: ids, trackHidden: ids, pinned: ids }).strict()
const snapshot = z.object({
  version: z.number().int().nonnegative().safe(),
  preferences: z.object({ operations: area, library: area, afterSales: area, listing: area, actors: area }).strict().nullable(),
}).strict().refine((value) => (value.version === 0) === (value.preferences === null))
const endpoint = '/api/v1/users/me/overview-preferences'

async function readPreferences() {
  return snapshot.parse((await httpClient.get(endpoint)).data)
}

async function savePreferences(expectedVersion: number, preferences: Preferences) {
  return snapshot.parse((await httpClient.put(endpoint, { expectedVersion, preferences })).data)
}

export function useOverviewPreferences(userId: string, notify: (message: string) => void) {
  const key = 'mirgeagent.cards.v1.' + userId
  const hadLegacy = window.localStorage.getItem(key) !== null
  const stored = useStorage<Preferences>(key, defaultPreferences())
  const preferences = computed(() => normalizePreferences(stored.value))
  const ready = ref(false)
  const saving = ref(false)
  const syncing = ref(false)
  const syncFailed = ref(false)
  let version = 0
  let reading = false
  let mounted = true
  let timer: ReturnType<typeof setInterval> | undefined

  function retainLegacy(incoming: Preferences) {
    if (hadLegacy && JSON.stringify(preferences.value) !== JSON.stringify(incoming)) {
      const backupKey = key + '.before-cloud-sync'
      if (window.localStorage.getItem(backupKey) === null)
        window.localStorage.setItem(backupKey, JSON.stringify(preferences.value))
    }
  }

  async function synchronize() {
    if (reading || saving.value || !mounted) return
    reading = true
    syncing.value = true
    try {
      let data = await readPreferences()
      if (!mounted) return
      if (data.version === 0 && hadLegacy &&
        JSON.stringify(preferences.value) !== JSON.stringify(defaultPreferences())) {
        try {
          data = await savePreferences(0, preferences.value)
        } catch (error) {
          if (!(error instanceof ApiError) || error.status !== 409) throw error
          data = await readPreferences()
        }
      }
      if (!mounted) return
      if (data.preferences) {
        const incoming = normalizePreferences(data.preferences)
        retainLegacy(incoming)
        stored.value = incoming
      }
      version = data.version
      ready.value = true
      syncFailed.value = false
    } catch {
      if (mounted) {
        ready.value = false
        syncFailed.value = true
      }
    } finally {
      reading = false
      if (mounted) syncing.value = false
    }
  }

  async function update(area: PreferenceArea, value: DisplayPreference) {
    if (!ready.value || saving.value || reading) return
    saving.value = true
    const previous = preferences.value
    const next = { ...previous, [area]: value }
    stored.value = next
    try {
      const data = await savePreferences(version, next)
      if (!mounted) return
      version = data.version
      stored.value = normalizePreferences(data.preferences)
      syncFailed.value = false
    } catch (error) {
      if (!mounted) return
      stored.value = previous
      ready.value = false
      syncFailed.value = true
      notify(error instanceof ApiError && error.status === 409
        ? '其他电脑修改了看板设置，正在同步，请重新操作'
        : '设置暂未确认保存，请检查连接后重试')
    } finally {
      saving.value = false
      if (mounted && !ready.value) void synchronize()
    }
  }

  const onVisible = () => { if (!document.hidden) void synchronize() }
  onMounted(() => {
    void synchronize()
    timer = setInterval(synchronize, 30_000)
    document.addEventListener('visibilitychange', onVisible)
  })
  onUnmounted(() => {
    mounted = false
    if (timer) clearInterval(timer)
    document.removeEventListener('visibilitychange', onVisible)
  })
  return { preferences, update, ready, saving, syncing, syncFailed, synchronize }
}

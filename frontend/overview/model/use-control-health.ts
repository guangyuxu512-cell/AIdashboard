import { useQuery } from '@tanstack/vue-query'
import { computed, type Ref } from 'vue'

import { deviceOverviewDataSource } from '@/entities/device'
import type { DeviceShopOverviewDto } from '@/entities/device/api/contracts'
import { buildOverviewTree } from '@/entities/device/model/device-overview-tree'
import { useAuthStore } from '@/stores/auth'

import { presentHealth, summarizeHealth } from './control-details'

export function useControlHealth(now: Readonly<Ref<number>>) {
  const auth = useAuthStore()
  const scope = computed(
    () => [auth.currentUser?.userId, auth.activeTeamId] as const,
  )
  const guard = useQuery({
    queryKey: computed(() => ['overview-guard-health', ...scope.value]),
    queryFn: deviceOverviewDataSource.getWatchdogOverview,
    refetchInterval: 30_000,
  })
  const guards = computed(() =>
    (guard.data.value ?? []).filter((device) => device.device_enabled),
  )
  const shops = useQuery({
    queryKey: computed(() => ['overview-device-shops', ...scope.value]),
    queryFn: deviceOverviewDataSource.getShopOverview,
    refetchInterval: 30_000,
  })
  const canReadSourcing = computed(() => auth.isSuperAccount)
  const sourcing = useQuery({
    queryKey: computed(() => ['overview-device-sourcing', ...scope.value]),
    queryFn: deviceOverviewDataSource.getSourcingSnapshot,
    enabled: canReadSourcing,
    refetchInterval: 30_000,
  })
  const bindings = useQuery({
    queryKey: computed(() => ['overview-device-bindings', ...scope.value]),
    queryFn: deviceOverviewDataSource.getSourcingBindings,
    enabled: canReadSourcing,
    refetchInterval: 30_000,
  })
  const failed = computed(
    () =>
      guard.isError.value ||
      shops.isError.value ||
      (canReadSourcing.value &&
        (sourcing.isError.value || bindings.isError.value)),
  )
  const refreshing = computed(
    () =>
      guard.isFetching.value ||
      shops.isFetching.value ||
      (canReadSourcing.value &&
        (sourcing.isFetching.value || bindings.isFetching.value)),
  )
  const tree = computed(() => {
    const devices = new Map<string, DeviceShopOverviewDto>()
    for (const device of shops.data.value ?? [])
      if (device.device_enabled) devices.set(device.device_id, device)
    for (const guard of guards.value)
      if (!devices.has(guard.device_id))
        devices.set(guard.device_id, {
          device_id: guard.device_id,
          device_name: guard.device_name,
          device_enabled: true,
          worker_runtime: null,
          available: false,
          last_discovered_at: null,
          shops: [],
        })
    return buildOverviewTree(
      [...devices.values()],
      guards.value,
      canReadSourcing.value && bindings.data.value
        ? (sourcing.data.value?.items ?? [])
        : [],
      canReadSourcing.value && !bindings.isError.value
        ? (bindings.data.value ?? [])
        : [],
      {
        guard: guard.isError.value,
        sourcing: canReadSourcing.value && sourcing.isError.value,
      },
    )
  })
  const loading = computed(
    () =>
      guard.isPending.value ||
      shops.isPending.value ||
      (canReadSourcing.value &&
        (sourcing.isPending.value || bindings.isPending.value)),
  )
  const panels = computed(() => presentHealth(tree.value, now.value))
  const summary = computed(() => summarizeHealth(panels.value))
  async function refresh() {
    await Promise.all([
      guard.refetch(),
      shops.refetch(),
      ...(auth.isSuperAccount ? [sourcing.refetch(), bindings.refetch()] : []),
    ])
  }

  return computed(() => ({
    sourcingProgress: canReadSourcing.value && !sourcing.isError.value
      ? sourcing.data.value?.progress
      : undefined,
    guards: guards.value,
    guardFailed: guard.isError.value,
    guardLoading: guard.isPending.value,
    online: guards.value.filter(
      (device) => device.connection_status === 'online',
    ).length,
    tree: tree.value,
    panels: panels.value,
    summary: summary.value,
    loading: loading.value,
    failed: failed.value,
    refreshing: refreshing.value,
    refresh,
  }))
}

export type ControlHealth = ReturnType<typeof useControlHealth>['value']

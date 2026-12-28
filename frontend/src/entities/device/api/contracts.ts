export interface DeviceRuntimeReadDto {
  device_id: string
  worker_version: string
  connection_status: 'online' | 'offline'
  last_seen_at: string
  started_at: string
  updated_at: string
}

export interface DeviceWorkstationRuntimeReadDto {
  device_id: string
  app_version: string
  connection_status: 'online' | 'offline'
  last_seen_at: string | null
  instance_id: string
  generation: number
}

export interface WatchdogItemDto {
  id: string
  name: string
  kind: 'process' | 'task_app' | 'rpa' | 'worker' | 'sourcing' | 'bit' | 'service' | 'plugin' | 'listing' | 'listing_window'
  state: 'running' | 'busy' | 'offline' | 'network_error' | 'starting' | 'disabled' | 'uncertain' | 'error' | 'paused' | 'unconfigured' | 'valid' | 'expired' | 'needs_verification' | 'unknown'
  observed_at?: string | null
  process_state?: 'running' | 'busy' | 'offline' | 'diagnostic' | 'starting' | 'error' | null
}

export interface WatchdogOverviewDto {
  device_id: string
  device_name: string
  device_enabled: boolean
  connection_status: 'online' | 'offline' | 'not_configured'
  version: string | null
  last_seen_at: string | null
  items: WatchdogItemDto[]
}

export interface DeviceReadDto {
  device_id: string
  display_name: string
  enabled: boolean
  location: string | null
  note: string | null
  deleted_at: string | null
  worker_runtime: DeviceRuntimeReadDto | null
  workstation_runtime?: DeviceWorkstationRuntimeReadDto | null
  created_at: string
  updated_at: string
}

export interface DeviceLocalShopDto {
  local_shop_id: string
  platform_shop_id: string | null
  shop_name: string
  platform: string
  session_status: 'valid' | 'invalid' | 'reauthorization_required' | 'unknown'
  status_observed_at: string | null
  compass_session_verified?: boolean | null
  compass_session_status?: 'valid' | 'invalid' | 'reauthorization_required' | 'unknown'
  compass_status_observed_at?: string | null
}

export interface DeviceLocalShopInventoryDto {
  device_id: string
  available: boolean
  last_discovered_at: string | null
  shops: DeviceLocalShopDto[]
}

export interface DeviceShopOverviewDto extends DeviceLocalShopInventoryDto {
  device_name: string
  device_enabled: boolean
  worker_runtime: DeviceRuntimeReadDto | null
}

export interface DeviceCreateDto {
  display_name: string
  enabled?: boolean
  location?: string | null
  note?: string | null
}

export interface DeviceUpdateDto {
  display_name?: string
  enabled?: boolean
  location?: string | null
  note?: string | null
}

export interface DeviceSkillCapabilityReadDto {
  device_id: string
  skill_id: string
  display_name: string
  runtime: 'python' | 'rpa' | 'discovery'
  provider: string | null
  version: string
  classification: 'internal' | 'business' | null
  input_schema: Record<string, unknown> | null
  updated_at: string
}

export type WorkerCredentialStatusDto = 'issued' | 'revoked' | 'not_issued'

export interface WorkerCredentialReadDto {
  device_id: string
  status: WorkerCredentialStatusDto
  issued_at: string | null
}

export interface WorkerTokenIssuedReadDto extends WorkerCredentialReadDto {
  token: string
}
export type SourcingAccountPresenceDto = {
  accountId: string
  name: string
  sessionStatus: 'unverified' | 'valid' | 'expired' | 'needs_verification'
  sessionCheckedAt: number | null
  workStatus: 'idle' | 'working'
}

export type SourcingAgentPresenceDto = {
  reporterId: string
  installationId: string
  deviceName: string
  appVersion: string
  lastSeenAt: number
  online: boolean
  accounts: SourcingAccountPresenceDto[]
}

export type SourcingInstallationBindingDto = {
  installation_id: string
  device_id: string
  host_name: string
}

export type SourcingStepDto = {
  total: number
  done: number
  failed: number
  until: number | null
}

export type TaskLedgerDto =
  | { window: number | null; available: false }
  | {
      window: number | null
      available: true
      checkedAt: number
      lastProgressAt: number | null
      pending: number
      running: number
      retry: number
      review: number
      completed: number
      rejected: number
      baseline: number
      enteredToday: number
      retried: number
      reasons: Record<string, number>
      steps: Record<string, number>
    }

export type SourcingProgressDto = {
  observedAt: number
  guestState: 'running' | 'idle' | 'blocked' | 'stopped' | 'unknown' | null
  groups: Record<string, {
    guestSearch?: SourcingStepDto
    guestDetail?: SourcingStepDto
    ledger?: TaskLedgerDto
    loginDetail?: SourcingStepDto & {
      running: number
      reason: 'quota' | 'cooldown' | 'queued' | 'account' | 'unconfirmed' | null
      waitUntil: number | null
    }
  }>
}

export type SourcingOverviewDto = {
  items: SourcingAgentPresenceDto[]
  progress?: SourcingProgressDto
}

export type ManagedClient = 'sourcing' | 'workstation' | 'douyin-collector'
export type SoftwareSelection = {
  mode: 'local' | 'off' | 'managed'
  auto_update: boolean
  restart: boolean
}

export interface SoftwarePolicy {
  clients?: Partial<Record<ManagedClient, SoftwareSelection>>
  revision: number
  listing: 'local' | 'off' | 'managed'
  auto_update: boolean
  restart: boolean
  guard_update: boolean
}

export interface DeviceSoftware {
  policy: SoftwarePolicy
  latest: Record<'listing-tool' | 'siyu-watchdog', string | null> & Partial<Record<ManagedClient, string | null>>
  observed_at: string | null
  observed: {
    revision: number
    guard: string
    guard_state: string
    listing: string | null
    listing_state: string
    listing_running: boolean | null
    clients?: Partial<Record<ManagedClient, { state: string; version: string | null; running: boolean | null }>>
  } | null
}

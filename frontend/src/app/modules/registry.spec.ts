import { describe, expect, it } from 'vitest'

import {
  getModuleAccessCode,
  getModuleAccessOptions,
  getModuleDefinition,
  getNavigationEntries,
  getNavigationModules,
  MODULE_REGISTRY,
} from './registry'

describe('execution-layer navigation', () => {
  it('removes retired AI and product-library modules and hides shop management', () => {
    expect(getModuleDefinition('ai-workbench')).toBeUndefined()
    expect(getModuleDefinition('product-library')).toBeUndefined()
    expect(getModuleDefinition('product-selection')).toBeUndefined()
    expect(getModuleDefinition('product-data')).toBeUndefined()
    expect(getModuleDefinition('shop')).toMatchObject({ navigationVisible: false })
    const visible = getNavigationModules().map((module) => module.moduleCode)
    expect(visible).not.toContain('shop')
    expect(visible).not.toContain('ai-workbench')
    expect(visible).not.toContain('product-library')
    expect(visible).not.toContain('product-selection')
    expect(visible).toEqual(expect.arrayContaining(['device', 'task']))
  })

  it('retains device, task and schedule navigation without retired presets', () => {
    const automation = getNavigationEntries().find(
      (entry) => entry.type === 'group' && entry.groupCode === 'automation',
    )
    expect(automation?.type === 'group' && automation.children.map((item) => item.moduleCode))
      .toEqual(['device', 'task'])
    expect(getModuleAccessCode(getModuleDefinition('worker-shops')!)).toBe('device')
    expect(getModuleDefinition('parameter-preset')).toBeUndefined()
  })

  it('keeps schedules accessible to schedule-only users', () => {
    const modules = getNavigationModules(MODULE_REGISTRY, { allowedModuleCodes: new Set(['schedule']) })
    expect(modules.map((module) => [module.moduleCode, module.routePath])).toEqual([['task', '/schedules']])
  })

  it('keeps the legacy dashboard route and grant without a navigation entry', () => {
    expect(getModuleAccessCode(getModuleDefinition('operating-dashboard')!)).toBe('shop')
    expect(getModuleDefinition('operating-dashboard')).toMatchObject({ navigationVisible: false })
    expect(getNavigationModules(MODULE_REGISTRY, {
      allowedModuleCodes: new Set(['shop']),
    })).toEqual([])
  })

  it('retains the asset grant without exposing a material-center menu', () => {
    expect(getModuleDefinition('asset')).toMatchObject({ enabled: true, navigationVisible: false })
    expect(getModuleAccessOptions()).toContainEqual({ value: 'asset', label: '资料库' })
    expect(getModuleAccessOptions().map((option) => option.value)).not.toContain('ai-workbench')
    expect(getNavigationModules(MODULE_REGISTRY, {
      allowedModuleCodes: new Set(['asset']),
    })).toEqual([])
  })
})

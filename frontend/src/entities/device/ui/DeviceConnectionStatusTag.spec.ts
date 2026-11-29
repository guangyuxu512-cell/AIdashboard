import { shallowMount } from '@vue/test-utils'
import { expect, it } from 'vitest'

import StatusTag from '@/shared/components/StatusTag.vue'
import DeviceConnectionStatusTag from './DeviceConnectionStatusTag.vue'

it('distinguishes a missing execution runtime from an offline runtime', async () => {
  const wrapper = shallowMount(DeviceConnectionStatusTag, { props: { status: 'unavailable' } })
  expect(wrapper.findComponent(StatusTag).props('label')).toBe('未接入')
  await wrapper.setProps({ status: 'offline' })
  expect(wrapper.findComponent(StatusTag).props('label')).toBe('离线')
  await wrapper.setProps({ status: 'busy' })
  expect(wrapper.findComponent(StatusTag).props('label')).toBe('在线')
})

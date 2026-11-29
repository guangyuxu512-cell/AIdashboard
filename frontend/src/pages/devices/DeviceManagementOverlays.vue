<script setup lang="ts">
import { DeviceDetailDrawer, DeviceCapabilityDrawer, DeviceFormDialog, DeviceRemoveDialog, WorkerCredentialConfirmDialog, WorkerTokenDialog, type useDeviceManagement } from '@/features/device-management'
import { TaskRuntimeDrawer } from '@/features/task-runtime'

const props = defineProps<{ management: ReturnType<typeof useDeviceManagement> }>()
const { detailVisible, runtimeVisible, capabilityVisible, formVisible, removeVisible, credentialConfirmVisible } = props.management
</script>

<template>
    <DeviceDetailDrawer
      v-model:show="detailVisible"
      :device="management.detailDevice.value"
      :loading="management.detailLoading.value"
      :error="management.detailError.value"
      :current-execution="management.detailCurrentExecution.value"
      :local-shops="management.detailLocalShops.value"
      :recent-executions="management.recentExecutions.value"
      :status-changing="
        management.statusChangingDeviceId.value ===
        management.detailDevice.value?.deviceId
      "
      :removing="management.removeSubmitting.value"
      :worker-credential="management.workerCredential.value"
      :worker-credential-loading="management.workerCredentialLoading.value"
      :worker-credential-error="management.workerCredentialError.value"
      :worker-credential-submitting="
        management.workerCredentialSubmitting.value
      "
      @retry="management.retryDetail"
      @view-capabilities="management.openCapabilities"
      @edit="management.openEdit"
      @toggle-enabled="management.toggleEnabled"
      @remove="management.requestRemove"
      @view-runtime="management.openTaskRuntime"
      @retry-worker-credential="management.retryWorkerCredential"
      @issue-worker-credential="management.issueWorkerCredential"
      @rotate-worker-credential="
        management.requestWorkerCredentialAction('rotate')
      "
      @revoke-worker-credential="
        management.requestWorkerCredentialAction('revoke')
      "
    />

    <TaskRuntimeDrawer
      v-model:show="runtimeVisible"
      :task-id="management.runtimeTaskId.value"
      :device-name="management.runtimeDeviceName.value"
    />

    <DeviceCapabilityDrawer
      v-model:show="capabilityVisible"
      :device="management.capabilityDevice.value"
      :skills="management.skillCapabilities.value"
      :skills-loading="management.skillCapabilitiesLoading.value"
      :skills-error="management.skillCapabilitiesError.value"
      @retry-skills="management.retrySkillCapabilities"
    />

    <DeviceFormDialog
      v-model:show="formVisible"
      :mode="management.formMode.value"
      :initial-value="management.formInitialValue.value"
      :submitting="management.formSubmitting.value"
      @save="management.saveDevice"
    />

    <DeviceRemoveDialog
      v-model:show="removeVisible"
      :device="management.removeDevice.value"
      :submitting="management.removeSubmitting.value"
      @confirm="management.confirmRemove"
    />

    <WorkerCredentialConfirmDialog
      v-model:show="credentialConfirmVisible"
      :action="management.credentialAction.value"
      :device-name="management.detailDevice.value?.deviceName"
      :submitting="management.workerCredentialSubmitting.value"
      @confirm="management.confirmWorkerCredentialAction"
    />

    <WorkerTokenDialog
      :show="management.workerTokenVisible.value"
      :token="management.oneTimeWorkerToken.value"
      @update:show="management.setWorkerTokenVisible"
    />
</template>

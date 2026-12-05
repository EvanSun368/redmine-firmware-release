<template>
  <div class="stack">
    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <div>
            <div class="card-title">系统在线更新</div>
            <div class="card-subtitle">
              上传通过 <code>scripts\build-update-package.ps1</code> 打包的 .zip 更新包，校验通过后自动备份当前版本并应用更新。
            </div>
          </div>
          <el-space>
            <el-tag type="info">当前版本：v{{ status?.current_version || '-' }}</el-tag>
            <el-button :loading="loading" :disabled="busy" @click="loadStatus">刷新状态</el-button>
          </el-space>
        </div>
      </template>

      <el-alert
        v-if="status && !status.web_update_enabled"
        type="warning"
        show-icon
        :closable="false"
        title="当前服务器已通过 RELEASE_TOOL_ALLOW_WEB_UPDATE=0 禁用 Web 在线更新。"
        style="margin-bottom: 16px"
      />

      <el-alert
        v-if="restartingNotice"
        type="info"
        show-icon
        :closable="false"
        :title="restartingNotice"
        style="margin-bottom: 16px"
      />

      <el-upload
        ref="uploadRef"
        drag
        :auto-upload="false"
        :limit="1"
        accept=".zip"
        :disabled="busy || !canUpdate"
        :on-change="onFileChange"
        :on-remove="onFileRemove"
      >
        <div style="padding: 12px 0">
          <div style="font-size: 15px; font-weight: 600; margin-bottom: 6px">拖拽 .zip 更新包到此处，或点击选择文件</div>
          <div style="font-size: 12px; color: var(--el-text-color-secondary)">
            支持最大 {{ status?.max_update_mb ?? 100 }} MB 的更新包；不会覆盖数据库、虚拟环境、日志与 scripts/production.env
          </div>
        </div>
      </el-upload>

      <div style="margin-top: 12px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap">
        <el-button
          type="primary"
          :loading="uploading"
          :disabled="!selectedFile || busy || !canUpdate"
          @click="uploadAndVerify"
        >
          上传并校验更新包
        </el-button>
        <el-button v-if="staged" :disabled="busy" @click="resetStaged">清除当前暂存</el-button>
      </div>

      <div v-if="staged" style="margin-top: 20px">
        <el-divider content-position="left">更新包校验结果</el-divider>

        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="文件名">{{ staged.filename }}</el-descriptions-item>
          <el-descriptions-item label="版本变化">
            v{{ staged.current_version }} → <strong>v{{ staged.target_version }}</strong>
          </el-descriptions-item>
          <el-descriptions-item label="更新文件数">{{ staged.file_count }} 个</el-descriptions-item>
          <el-descriptions-item label="包大小">{{ formatSize(staged.size_bytes) }}</el-descriptions-item>
          <el-descriptions-item label="前端构建产物">
            <el-tag :type="staged.has_frontend_dist ? 'success' : 'warning'" size="small">
              {{ staged.has_frontend_dist ? '包含 frontend/dist' : '未包含（仅更新后端）' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="Python 依赖">
            <el-tag :type="staged.requirements_changed ? 'warning' : 'info'" size="small">
              {{ staged.requirements_changed ? 'requirements.txt 有变更' : '无变更' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="SHA256" :span="2">
            <code style="word-break: break-all">{{ staged.sha256 }}</code>
          </el-descriptions-item>
        </el-descriptions>

        <div v-if="staged.warnings.length" style="margin-top: 12px; display: flex; flex-direction: column; gap: 8px">
          <el-alert
            v-for="(warning, idx) in staged.warnings"
            :key="idx"
            type="warning"
            show-icon
            :closable="false"
            :title="warning"
          />
        </div>

        <div style="margin-top: 14px; display: flex; gap: 20px; align-items: center; flex-wrap: wrap">
          <el-checkbox v-model="installRequirements" :disabled="busy">
            依赖变化时自动执行 pip install
          </el-checkbox>
          <el-checkbox v-model="autoRestart" :disabled="busy">
            更新后自动重启服务（Windows NSSM 服务会自动拉起新版本）
          </el-checkbox>
        </div>

        <div style="margin-top: 14px; display: flex; gap: 10px">
          <el-button type="danger" :loading="applying" :disabled="busy || !canUpdate" @click="confirmApply">
            确认应用更新（v{{ staged.target_version }}）
          </el-button>
        </div>
      </div>
    </el-card>

    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <div>
            <div class="card-title">历史备份与回滚</div>
            <div class="card-subtitle">每次应用更新前自动保留当前应用代码与静态页面备份（最多保留最近 5 份）。</div>
          </div>
        </div>
      </template>

      <el-table :data="status?.backups || []" border size="small" empty-text="暂无更新备份">
        <el-table-column prop="backup_id" label="备份标识" min-width="220" />
        <el-table-column prop="version" label="备份版本" width="160">
          <template #default="{ row }">v{{ row.version }}</template>
        </el-table-column>
        <el-table-column prop="created_at" label="备份时间" width="180" />
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-button
              size="small"
              type="warning"
              :loading="rollingBackId === row.backup_id"
              :disabled="busy || !canUpdate"
              @click="confirmRollback(row)"
            >
              回滚到此版本
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <ExecutionLogDialog v-model="logDialogVisible" title="系统更新日志" :logs="logs" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox, type UploadFile, type UploadInstance } from 'element-plus'
import ExecutionLogDialog from '../components/ExecutionLogDialog.vue'
import {
  applySystemUpdate,
  errorMessage,
  getMeta,
  getSystemUpdateStatus,
  rollbackSystemUpdate,
  uploadSystemUpdatePackage,
} from '../api/http'
import type { SystemUpdateBackup, SystemUpdateStageResult, SystemUpdateStatus } from '../types'

const emit = defineEmits<{ (e: 'version-updated', version: string): void }>()

const uploadRef = ref<UploadInstance>()
const status = ref<SystemUpdateStatus | null>(null)
const loading = ref(false)
const uploading = ref(false)
const applying = ref(false)
const rollingBackId = ref('')
const selectedFile = ref<File | null>(null)
const staged = ref<SystemUpdateStageResult | null>(null)
const installRequirements = ref(true)
const autoRestart = ref(true)
const logDialogVisible = ref(false)
const logs = ref<string[]>([])
const restartingNotice = ref('')

let pollTimer: number | null = null

const canUpdate = computed(() => Boolean(status.value?.web_update_enabled))
const busy = computed(() => uploading.value || applying.value || Boolean(rollingBackId.value) || Boolean(restartingNotice.value))

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(2)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

function stopPolling() {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer)
    pollTimer = null
  }
}

function onFileChange(file: UploadFile) {
  selectedFile.value = file.raw || null
  staged.value = null
}

function onFileRemove() {
  selectedFile.value = null
  staged.value = null
}

function resetStaged() {
  staged.value = null
  selectedFile.value = null
  uploadRef.value?.clearFiles()
}

async function loadStatus() {
  loading.value = true
  try {
    status.value = await getSystemUpdateStatus()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    loading.value = false
  }
}

async function uploadAndVerify() {
  if (!selectedFile.value) return
  uploading.value = true
  try {
    const form = new FormData()
    form.append('file', selectedFile.value)
    staged.value = await uploadSystemUpdatePackage(form)
    ElMessage.success(`更新包校验通过，目标版本 v${staged.value.target_version}`)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    uploading.value = false
  }
}

function waitForRestart(targetVersion: string) {
  stopPolling()
  restartingNotice.value = `服务正在重启以切换至 v${targetVersion}，正在等待服务恢复连接...`
  const startedAt = Date.now()
  const poll = async () => {
    try {
      const meta = await getMeta()
      if (meta?.app_version) {
        restartingNotice.value = ''
        emit('version-updated', meta.app_version)
        ElMessage.success(`服务已恢复，当前版本 v${meta.app_version}，即将刷新页面`)
        window.setTimeout(() => window.location.reload(), 1000)
        return
      }
    } catch {
      // 服务重启期间连接断开属于预期行为，继续轮询
    }
    if (Date.now() - startedAt > 60000) {
      restartingNotice.value = '等待服务自动重启超时（60 秒）。若当前为前台手动运行模式，请在服务器重新启动工具后刷新本页面。'
      return
    }
    pollTimer = window.setTimeout(poll, 2000)
  }
  pollTimer = window.setTimeout(poll, 2500)
}

async function confirmApply() {
  if (!staged.value) return
  try {
    await ElMessageBox.confirm(
      `确认将系统从 v${staged.value.current_version} 更新至 v${staged.value.target_version} 吗？更新前会自动备份当前版本。`,
      '确认系统更新',
      { type: 'warning', confirmButtonText: '确认更新', cancelButtonText: '取消' }
    )
  } catch {
    return
  }

  applying.value = true
  try {
    const result = await applySystemUpdate({
      token: staged.value.token,
      restart: autoRestart.value,
      install_requirements: installRequirements.value,
    })
    logs.value = result.logs || []
    logDialogVisible.value = true
    resetStaged()
    if (result.restarting) {
      waitForRestart(result.target_version)
    } else {
      ElMessage.success(`文件已更新至 v${result.target_version}，请手动重启服务使新版本生效`)
      await loadStatus()
    }
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    applying.value = false
  }
}

async function confirmRollback(value: unknown) {
  const row = value as SystemUpdateBackup
  try {
    await ElMessageBox.confirm(
      `确认回滚到备份 ${row.backup_id}（v${row.version}）吗？`,
      '确认回滚版本',
      { type: 'warning', confirmButtonText: '确认回滚', cancelButtonText: '取消' }
    )
  } catch {
    return
  }

  rollingBackId.value = row.backup_id
  try {
    const result = await rollbackSystemUpdate({
      backup_id: row.backup_id,
      restart: autoRestart.value,
    })
    logs.value = result.logs || []
    logDialogVisible.value = true
    if (result.restarting) {
      waitForRestart(result.target_version)
    } else {
      ElMessage.success(`已恢复备份 v${result.target_version}，请手动重启服务生效`)
      await loadStatus()
    }
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    rollingBackId.value = ''
  }
}

onMounted(loadStatus)
onBeforeUnmount(stopPolling)
</script>

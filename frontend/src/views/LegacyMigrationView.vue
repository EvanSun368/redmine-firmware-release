<template>
  <div>
    <el-card class="card">
      <template #header>旧项目版本升级</template>
      <div class="toolbar">
        <el-select v-model="projectId" placeholder="选择项目" filterable style="width: 320px" @change="clearPreview">
          <el-option v-for="project in projects" :key="project.identifier" :label="`${project.name} (${project.identifier})`" :value="project.identifier" />
        </el-select>
        <el-input v-model="entryPagesText" placeholder="多个页面用逗号分隔" style="width: 300px">
          <template #prepend>旧 Changelog 入口</template>
        </el-input>
        <el-select v-model="releaseDetailMode" placeholder="目标版本布局" style="width: 250px" @change="clearPreview">
          <el-option label="自动：沿用版本管理配置" value="auto" />
          <el-option label="所有版本一个页面" value="inline" />
          <el-option label="每个版本独立页面" value="page" />
        </el-select>
        <el-button :loading="previewing" @click="preview">预览升级</el-button>
        <el-button type="danger" :loading="executing" :disabled="executeDisabled" @click="execute">确认执行升级</el-button>
      </div>

      <el-alert class="card" type="warning" :closable="false" show-icon>
        <template #title>
          工具会从源页面自动判断单型号或多型号，并按版本管理的四种标准结构生成页面；不会创建额外的 *_List 中间页，也不会删除旧 Changelog 页面。
        </template>
      </el-alert>

      <el-alert v-if="message" class="card" :type="ok ? 'success' : 'warning'" :closable="false" show-icon>
        <template #title>{{ message }}</template>
      </el-alert>
    </el-card>

    <el-card v-if="previewData" class="card">
      <template #header>升级预览</template>
      <div class="migration-summary">
        <div v-if="previewData.upgrade_strategy === 'adopt_existing_release_pages'">升级方式：纳管现有 Release 页面并创建配置，不重复迁移版本或附件</div>
        <div>项目型号结构：{{ previewData.project_structure_label }}</div>
        <div>版本页面布局：{{ previewData.release_detail_mode_label || modeLabel(releaseDetailMode) }}</div>
        <div>目标页面类型：{{ previewData.target_page_label }}</div>
        <div>型号数量：{{ previewData.model_count }}</div>
        <div>源页面：{{ previewData.source_page_count }}</div>
        <div>历史版本：{{ previewData.release_count }}</div>
        <div>附件引用：{{ previewData.attachment_ref_count }}</div>
        <div>匹配附件：{{ previewData.matched_attachment_count }}</div>
        <div>新建 Version：{{ previewData.versions_to_create }}</div>
        <div>复用 Version：{{ previewData.existing_versions }}</div>
        <div>{{ previewData.release_detail_mode === 'page' ? '新建 Release 页' : '待写入版本块' }}：{{ previewData.release_pages_to_create }}</div>
        <div>{{ previewData.release_detail_mode === 'page' ? '更新 Release 页' : '已有版本块' }}：{{ previewData.existing_release_pages }}</div>
        <div>上传项目文件：{{ previewData.project_files_to_upload }}</div>
        <div>复用项目文件：{{ previewData.existing_project_files }}</div>
      </div>

      <div class="release-log migration-target-pages">
        <div>将维护的索引/型号页面：</div>
        <div v-for="page in previewData.index_pages_to_write" :key="page">- {{ page }}</div>
        <div v-if="previewData.release_detail_mode === 'page'">每个历史版本另建独立版本页面。</div>
        <div v-else>每个型号的历史版本直接写入对应承载页面。</div>
      </div>

      <el-alert
        v-for="warning in previewData.warnings"
        :key="warning"
        class="card"
        type="warning"
        :closable="false"
        show-icon
      >
        <template #title>{{ warning }}</template>
      </el-alert>

      <el-table :data="previewData.source_pages" border height="300">
        <el-table-column prop="model" label="型号" width="180" />
        <el-table-column prop="title" label="源 Wiki 页面" min-width="220" />
        <el-table-column prop="release_count" label="版本数" width="100" />
        <el-table-column prop="attachment_ref_count" label="附件引用" width="110" />
        <el-table-column prop="matched_attachment_count" label="已匹配附件" width="120" />
      </el-table>

      <el-table v-if="previewData.problems.length" :data="previewData.problems" border height="260" style="margin-top: 12px">
        <el-table-column prop="level" label="级别" width="100" />
        <el-table-column prop="source_page" label="源页面" width="180" />
        <el-table-column prop="version" label="版本" width="140" />
        <el-table-column prop="message" label="问题" min-width="260" />
      </el-table>
    </el-card>

    <el-dialog
      v-model="progressVisible"
      title="旧项目升级进度"
      width="760px"
      :close-on-click-modal="!executing"
      :close-on-press-escape="!executing"
    >
      <div class="toolbar">
        <span>状态：{{ jobStatusText }}</span>
        <span v-if="currentJobId" class="muted">任务：{{ currentJobId }}</span>
      </div>
      <div ref="progressLogEl" class="release-log migration-progress-log">
        <div v-for="(item, index) in progressLogs" :key="index">{{ index + 1 }}. {{ item }}</div>
      </div>
      <template #footer>
        <el-button :disabled="executing" @click="progressVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { errorMessage, getLegacyMigrationJob, previewLegacyMigration, startLegacyMigrationJob, type LegacyReleaseDetailMode } from '../api/http'
import type { LegacyMigrationJob, LegacyMigrationPreview, Project } from '../types'

const props = defineProps<{ projects: Project[] }>()
const projectId = ref(props.projects[0]?.identifier || '')
const entryPagesText = ref('Changelog')
const releaseDetailMode = ref<LegacyReleaseDetailMode>('auto')
const previewData = ref<LegacyMigrationPreview | null>(null)
const previewing = ref(false)
const executing = ref(false)
const message = ref('')
const ok = ref(true)
const progressVisible = ref(false)
const progressLogs = ref<string[]>([])
const progressLogEl = ref<HTMLDivElement | null>(null)
const currentJobId = ref('')
const currentJobStatus = ref<'idle' | 'running' | 'succeeded' | 'failed'>('idle')
let pollTimer: number | undefined
let pollFailures = 0
const MAX_POLL_FAILURES = 3
const executeDisabled = computed(() => !previewData.value || (previewData.value.attachment_ref_count > 0 && !previewData.value.can_read_project_files))
const jobStatusText = computed(() => {
  if (currentJobStatus.value === 'running') return '执行中'
  if (currentJobStatus.value === 'succeeded') return '已完成'
  if (currentJobStatus.value === 'failed') return '失败'
  return '未开始'
})

watch(
  () => props.projects,
  (value) => {
    if (!projectId.value && value.length) projectId.value = value[0].identifier
  },
  { immediate: true }
)

watch(entryPagesText, clearPreview)

watch(
  () => [progressLogs.value.length, progressVisible.value],
  scrollProgressToBottom,
  { flush: 'post' }
)

function modeLabel(mode: LegacyReleaseDetailMode): string {
  if (mode === 'page') return '每个版本独立页面'
  if (mode === 'inline') return '所有版本一个页面'
  return '自动沿用版本管理配置'
}

function migrationPayload() {
  return {
    project_id: projectId.value,
    entry_pages: entryPages(),
    release_detail_mode: releaseDetailMode.value
  }
}

function entryPages(): string[] {
  const pages = entryPagesText.value.split(/[,，;\s]+/).map((item) => item.trim()).filter(Boolean)
  return pages.length ? pages : ['Changelog']
}

function clearPreview() {
  previewData.value = null
  message.value = ''
}

function stopPolling() {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

async function scrollProgressToBottom() {
  await nextTick()
  const el = progressLogEl.value
  if (el) el.scrollTop = el.scrollHeight
}

function applyJob(job: LegacyMigrationJob) {
  currentJobId.value = job.job_id
  currentJobStatus.value = job.status
  progressLogs.value = job.logs || []
  if (job.status === 'succeeded') {
    if (job.result?.preview) {
      previewData.value = job.result.preview
    }
    message.value = job.result?.message || '旧项目升级完成'
    ok.value = true
    executing.value = false
    stopPolling()
    ElMessage.success(message.value)
  } else if (job.status === 'failed') {
    message.value = job.error || '旧项目升级失败'
    ok.value = false
    executing.value = false
    stopPolling()
    ElMessage.error(message.value)
  }
}

async function pollJob() {
  if (!currentJobId.value || !executing.value) return
  try {
    const job = await getLegacyMigrationJob(currentJobId.value)
    pollFailures = 0
    applyJob(job)
    if (job.status === 'running') {
      pollTimer = window.setTimeout(pollJob, 1000)
    }
  } catch (error) {
    pollFailures += 1
    if (pollFailures < MAX_POLL_FAILURES) {
      progressLogs.value = [
        ...progressLogs.value,
        `查询进度暂时失败（第 ${pollFailures}/${MAX_POLL_FAILURES} 次），稍后重试：${errorMessage(error)}`,
      ]
      pollTimer = window.setTimeout(pollJob, 2000)
      return
    }
    progressLogs.value = [...progressLogs.value, `查询进度失败：${errorMessage(error)}`]
    executing.value = false
    currentJobStatus.value = 'failed'
    stopPolling()
  }
}

async function preview() {
  if (!projectId.value) return ElMessage.warning('请选择项目')
  previewing.value = true
  try {
    previewData.value = await previewLegacyMigration(migrationPayload())
    const modeText = previewData.value.release_detail_mode_label || modeLabel(releaseDetailMode.value)
    message.value = `预览完成：${previewData.value.project_structure_label} / ${modeText}，识别 ${previewData.value.model_count} 个型号、${previewData.value.release_count} 个历史版本`
    ok.value = !previewData.value.warnings.length && !previewData.value.problems.length
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    previewing.value = false
  }
}

async function execute() {
  if (!projectId.value || !previewData.value) return
  const modeText = previewData.value.release_detail_mode_label || modeLabel(releaseDetailMode.value)
  try {
    await ElMessageBox.confirm(
      previewData.value.upgrade_strategy === 'adopt_existing_release_pages'
        ? `将按“${previewData.value.project_structure_label} / ${modeText}”纳管现有 Release 页面：创建 Release_Tool_Config 并重建索引，不迁移版本或附件，也不删除现有版本页面。是否继续？`
        : `将按“${previewData.value.project_structure_label} / ${modeText}”写入 Redmine：创建或复用版本、迁移附件、生成标准型号页和版本页面并重建索引。旧 Changelog 页面不会删除。是否继续？`,
      '确认执行旧项目升级',
      { type: 'warning' }
    )
  } catch {
    return
  }

  executing.value = true
  progressVisible.value = true
  progressLogs.value = []
  currentJobId.value = ''
  currentJobStatus.value = 'running'
  pollFailures = 0
  stopPolling()
  try {
    const job = await startLegacyMigrationJob(migrationPayload())
    applyJob(job)
    if (job.status === 'running') {
      pollTimer = window.setTimeout(pollJob, 1000)
    }
  } catch (error) {
    const msg = errorMessage(error)
    progressLogs.value = [`启动失败：${msg}`]
    currentJobStatus.value = 'failed'
    message.value = msg
    ok.value = false
    executing.value = false
    ElMessage.error(msg)
  }
}

onBeforeUnmount(stopPolling)
</script>

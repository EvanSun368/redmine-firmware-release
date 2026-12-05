import axios from 'axios'
import type { AdminMailSettingsPayload, ContactPersonConfig, ContactTemplateConfig, LegacyMigrationJob, LegacyMigrationPreview, MailSettings, MetaInfo, ProjectReleaseCategories, ReleaseDetail, ReleaseSummary, SessionInfo, SystemUpdateApplyResult, SystemUpdateStageResult, SystemUpdateStatus, UserExternalMailSettingsPayload, UserInternalMailSettingsPayload, WikiModeConvertPreview, WikiModeConvertResult, WikiRefreshPreview, WikiRefreshResult } from '../types'

const DEFAULT_TIMEOUT = 30000
const LONG_TIMEOUT = 300000
const AUTH_401_IGNORE_PATHS = ['/api/auth/me', '/api/auth/login', '/api/mail/passwords/reveal']

const http = axios.create({ baseURL: '', withCredentials: true, timeout: DEFAULT_TIMEOUT })

type UnauthorizedHandler = () => void
let unauthorizedHandler: UnauthorizedHandler | null = null

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler
}

http.interceptors.response.use(
  (response) => response,
  (error) => {
    if (axios.isAxiosError(error) && error.response?.status === 401) {
      const url = String(error.config?.url || '')
      const ignored = AUTH_401_IGNORE_PATHS.some((path) => url === path || url.startsWith(`${path}?`))
      if (!ignored && unauthorizedHandler) {
        unauthorizedHandler()
      }
    }
    return Promise.reject(error)
  }
)

export type PublishReleaseResult = { ok: boolean; title: string; notice_message: string; releases: ReleaseSummary[]; logs: string[]; publish_history_id: number; release_status: string; release_status_label: string; file_status: string; wiki_status: string; index_status: string; mail_status: string; mail_status_label: string; result_summary: string }
export type ReleasePlan = { ok: boolean; mode: 'inline' | 'page'; project_structure: 'single_model' | 'multi_model'; project_structure_label: string; version_layout: 'inline' | 'page'; version_layout_label: string; model: string; action: string; project_id: string; version_name: string; release_date: string; target_page: string; wiki_title: string; display_target: string; container_page: string; block_id: string; version_plan: string; attachment_plan: string; old_files: Array<Record<string, unknown>>; new_files: Array<Record<string, unknown>>; files: Array<Record<string, unknown>>; notice_enabled: boolean; mail_scope_label: string; mail_to_count: number; mail_cc_count: number; warnings: string[]; summary_lines: string[]; logs: string[]; summary?: string }
export type MailHistoryItem = { id: number; project_id: string; wiki_title: string; version_name: string; scope: string; subject: string; to_addrs: string[]; cc_addrs: string[]; attachment_count: number; sender_user: string; status: string; error_message: string; send_type: string; created_at: string }
export type RecoverAction = { action: 'rebuild_index' | 'continue'; label: string }
export type PublishHistoryItem = { id: number; project_id: string; wiki_title: string; version_name: string; action: string; release_status: string; file_status: string; wiki_status: string; index_status: string; mail_status: string; release_status_label?: string; file_status_label?: string; wiki_status_label?: string; index_status_label?: string; mail_status_label?: string; status_summary?: string; recover_actions?: RecoverAction[]; can_rebuild_index?: boolean; can_continue?: boolean; error_message: string; logs: string[]; created_at: string; updated_at: string }
export type LegacyReleaseDetailMode = 'auto' | 'inline' | 'page'
export type LegacyMigrationPayload = { project_id: string; entry_pages: string[]; release_detail_mode?: LegacyReleaseDetailMode }
export type MailContactSettings = { contacts_to: string[]; contacts_cc: string[]; contacts_to_people?: ContactPersonConfig[]; contacts_cc_people?: ContactPersonConfig[]; contact_templates: ContactTemplateConfig[] }

export function errorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      const messages = detail
        .map((item) => (typeof item === 'string' ? item : item && typeof item.msg === 'string' ? item.msg : ''))
        .filter(Boolean)
      if (messages.length) return messages.join('; ')
    }
    if (error.response?.status === 401) return '登录已过期，请重新登录'
    if (error.response?.status === 403) return '当前账号无权执行该操作'
    return error.message
  }
  return error instanceof Error ? error.message : String(error)
}
export function errorLogs(error: unknown): string[] { if (!axios.isAxiosError(error)) return []; const logs = error.response?.data?.logs; return Array.isArray(logs) ? logs.filter((item) => typeof item === 'string') : [] }
export async function getMeta(): Promise<MetaInfo> { const { data } = await http.get('/api/meta'); return data }
export async function login(payload: { auth_mode: string; username: string; password: string; api_key: string; remember: boolean }): Promise<SessionInfo> { const { data } = await http.post('/api/auth/login', payload); return data }
export async function getMe(): Promise<SessionInfo> { const { data } = await http.get('/api/auth/me'); return data }
export async function logout(): Promise<void> { await http.post('/api/auth/logout') }
export async function listReleases(projectId: string, productLine = ''): Promise<ReleaseSummary[]> { const { data } = await http.get('/api/releases', { params: { project_id: projectId, product_line: productLine } }); return data }
export async function getProjectReleaseCategories(projectId: string): Promise<ProjectReleaseCategories> { const { data } = await http.get(`/api/projects/${encodeURIComponent(projectId)}/release-categories`); return data }
export async function getReleaseDetail(projectId: string, wikiTitle: string): Promise<ReleaseDetail> { const { data } = await http.get('/api/releases/detail', { params: { project_id: projectId, wiki_title: wikiTitle } }); return data }
export async function previewRelease(form: FormData): Promise<ReleasePlan> { const { data } = await http.post('/api/releases/preview', form, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: LONG_TIMEOUT }); return data }
export async function publishRelease(form: FormData): Promise<PublishReleaseResult> { const { data } = await http.post('/api/releases/publish', form, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: LONG_TIMEOUT }); return data }
export async function sendReleaseNotice(form: FormData): Promise<{ ok: boolean; message: string; logs: string[] }> { const { data } = await http.post('/api/releases/notice/send', form, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: LONG_TIMEOUT }); return data }
export async function getMailSettings(): Promise<MailSettings> { const { data } = await http.get('/api/mail/settings'); return data }
export async function revealMailPasswords(credential: string): Promise<{ internal_password: string; external_password: string }> { const { data } = await http.post('/api/mail/passwords/reveal', { credential }); return data }
export async function saveAdminMailSettings(payload: AdminMailSettingsPayload): Promise<void> { await http.put('/api/mail/admin-settings', payload) }
export async function saveUserInternalMailSettings(payload: UserInternalMailSettingsPayload): Promise<void> { await http.put('/api/mail/user-internal-settings', payload) }
export async function saveUserExternalMailSettings(payload: UserExternalMailSettingsPayload): Promise<void> { await http.put('/api/mail/user-external-settings', payload) }
export async function testMailConnection(payload: { scope: string; smtp_user: string; smtp_password: string; smtp_from: string }): Promise<{ ok: boolean; message: string }> { const { data } = await http.post('/api/mail/test-connection', payload); return data }
export async function testAdminMailServer(payload: { scope: string; smtp_host: string; smtp_port: number; smtp_from: string; use_tls: boolean }): Promise<{ ok: boolean; message: string }> { const { data } = await http.post('/api/mail/admin-test-connection', payload); return data }
export async function getMailHistory(params: { project_id?: string; wiki_title?: string; version_name?: string; limit?: number }): Promise<{ ok: boolean; items: MailHistoryItem[] }> { const { data } = await http.get('/api/mail/history', { params }); return data }
export async function getPublishHistory(params: { project_id?: string; wiki_title?: string; version_name?: string; limit?: number }): Promise<{ ok: boolean; items: PublishHistoryItem[] }> { const { data } = await http.get('/api/releases/publish-history', { params }); return data }
export async function recoverPublishHistory(id: number, action: 'rebuild_index' | 'continue'): Promise<{ ok: boolean; message: string; logs: string[] }> { const { data } = await http.post(`/api/releases/publish-history/${encodeURIComponent(id)}/recover`, { action }, { timeout: LONG_TIMEOUT }); return data }
export async function getContacts(scope: string): Promise<MailContactSettings> { const { data } = await http.get('/api/mail/contacts', { params: { scope } }); return data }
export async function getExternalAccountContacts(smtpUser: string): Promise<MailContactSettings> { const { data } = await http.get('/api/mail/external-account-contacts', { params: { smtp_user: smtpUser } }); return data }
export async function getWikiConfig(projectId: string): Promise<{ text: string; message: string }> { const { data } = await http.get(`/api/wiki-config/${encodeURIComponent(projectId)}`); return data }
export async function generateWikiConfig(projectId: string, templateKey: string): Promise<{ text: string; message: string }> { const { data } = await http.post('/api/wiki-config/generate', { project_id: projectId, template_key: templateKey }); return data }
export async function checkWikiConfig(text: string): Promise<{ ok: boolean; message: string }> { const { data } = await http.post('/api/wiki-config/check', { text }); return data }
export async function saveWikiConfig(projectId: string, text: string): Promise<{ message: string }> { const { data } = await http.put(`/api/wiki-config/${encodeURIComponent(projectId)}`, { text }); return data }
export async function getWikiTemplates(): Promise<Array<[string, string]>> { const { data } = await http.get('/api/wiki-config/templates'); return data }
export async function previewWikiRefresh(projectId: string): Promise<WikiRefreshPreview> { const { data } = await http.get(`/api/wiki-config/${encodeURIComponent(projectId)}/refresh-preview`); return data }
export async function refreshWikiIndex(projectId: string): Promise<WikiRefreshResult> { const { data } = await http.post(`/api/wiki-config/${encodeURIComponent(projectId)}/refresh`, undefined, { timeout: LONG_TIMEOUT }); return data }
export async function previewWikiModeConvert(projectId: string, targetMode: 'inline' | 'page'): Promise<WikiModeConvertPreview> { const { data } = await http.post(`/api/wiki-config/${encodeURIComponent(projectId)}/convert-preview`, { target_mode: targetMode }, { timeout: LONG_TIMEOUT }); return data }
export async function convertWikiMode(projectId: string, targetMode: 'inline' | 'page'): Promise<WikiModeConvertResult> { const { data } = await http.post(`/api/wiki-config/${encodeURIComponent(projectId)}/convert`, { target_mode: targetMode }, { timeout: LONG_TIMEOUT }); return data }
export async function previewLegacyMigration(payload: LegacyMigrationPayload): Promise<LegacyMigrationPreview> { const { data } = await http.post('/api/legacy-migration/preview', payload, { timeout: LONG_TIMEOUT }); return data }
export async function startLegacyMigrationJob(payload: LegacyMigrationPayload): Promise<LegacyMigrationJob> { const { data } = await http.post('/api/legacy-migration/execute-job', payload, { timeout: LONG_TIMEOUT }); return data }
export async function getLegacyMigrationJob(jobId: string): Promise<LegacyMigrationJob> { const { data } = await http.get(`/api/legacy-migration/jobs/${encodeURIComponent(jobId)}`); return data }

export type IssueImportVersion = { id: number; name: string; status: string }
export type IssueImportAssignee = { id: number; name: string; login: string }
export type IssueImportOptions = { versions: IssueImportVersion[]; assignees: IssueImportAssignee[]; warnings: string[] }
export type IssueImportRow = {
  row_key: string
  sheet: string
  excel_row: number
  seq: string
  seq_note: string
  found_on: string
  module: string
  level: string
  priority_name: string
  tracker_name: string
  subject: string
  description: string
  duplicate: boolean
  existing_id: number | null
  existing_version: string
}
export type IssueImportPreview = {
  ok: boolean
  filename: string
  context: { title: string; software_version: string; mcu: string; extra_versions: Array<{ name: string; value: string }>; sample: string; suggested_version: string }
  suggested_version: IssueImportVersion | null
  warnings: string[]
  skipped_sheets: string[]
  used_sheets: string[]
  issues: IssueImportRow[]
  counts: { total: number; new: number; duplicate: number }
}
export type IssueImportResult = {
  ok: boolean
  created: Array<{ id: number; subject: string; url: string }>
  skipped: Array<{ row_key: string; subject: string; reason: string }>
  failed: { row_key: string; subject: string; error: string } | null
  version: IssueImportVersion
  assignee: IssueImportAssignee
}

export async function getIssueImportOptions(projectId: string): Promise<IssueImportOptions> {
  const { data } = await http.get('/api/issue-import/options', { params: { project_id: projectId } })
  return data
}

export async function previewIssueImport(form: FormData): Promise<IssueImportPreview> {
  const { data } = await http.post('/api/issue-import/preview', form, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: LONG_TIMEOUT })
  return data
}

export async function commitIssueImport(form: FormData): Promise<IssueImportResult> {
  const { data } = await http.post('/api/issue-import/commit', form, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: LONG_TIMEOUT })
  return data
}

export async function getSystemUpdateStatus(): Promise<SystemUpdateStatus> {
  const { data } = await http.get('/api/system-update/status')
  return data
}

export async function uploadSystemUpdatePackage(form: FormData): Promise<SystemUpdateStageResult> {
  const { data } = await http.post('/api/system-update/upload', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: LONG_TIMEOUT,
  })
  return data
}

export async function applySystemUpdate(payload: {
  token: string
  restart: boolean
  install_requirements: boolean
}): Promise<SystemUpdateApplyResult> {
  const { data } = await http.post('/api/system-update/apply', payload, { timeout: LONG_TIMEOUT })
  return data
}

export async function rollbackSystemUpdate(payload: {
  backup_id: string
  restart: boolean
}): Promise<SystemUpdateApplyResult> {
  const { data } = await http.post('/api/system-update/rollback', payload, { timeout: LONG_TIMEOUT })
  return data
}

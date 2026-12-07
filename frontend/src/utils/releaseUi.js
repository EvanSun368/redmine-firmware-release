export function splitEmails(text) {
  return String(text || '')
    .split(/[;,\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

export function mergeEmails(groups) {
  const seen = new Set()
  const result = []
  groups.flat().forEach((email) => {
    const value = String(email || '').trim()
    const key = value.toLowerCase()
    if (value && !seen.has(key)) {
      seen.add(key)
      result.push(value)
    }
  })
  return result
}

export function mergeContactPeople(groups) {
  const seen = new Set()
  const result = []
  groups.flat().forEach((item) => {
    const email = String(item?.email || item || '').trim()
    const key = email.toLowerCase()
    if (!email.includes('@') || seen.has(key)) return
    seen.add(key)
    const name = String(item?.name || '').trim() || email.split('@')[0]
    result.push({ name, email })
  })
  return result
}

export function changelogLines(text) {
  return String(text || '').split(/\r?\n/).map((item) => item.trim()).filter(Boolean)
}

export function uniqueItems(items) {
  const seen = new Set()
  const result = []
  items.forEach((item) => {
    const value = String(item || '').trim()
    const key = value.toLowerCase()
    if (value && !seen.has(key)) {
      seen.add(key)
      result.push(value)
    }
  })
  return result
}

export function formatBytes(size) {
  const value = Number(size || 0)
  if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`
  if (value >= 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${value} B`
}

export function duplicateFileNames(files) {
  const counts = new Map()
  ;(files || []).forEach((file) => {
    const name = String(file?.name || '').trim().toLowerCase()
    if (!name) return
    counts.set(name, (counts.get(name) || 0) + 1)
  })
  return new Set([...counts.entries()].filter(([, count]) => count > 1).map(([name]) => name))
}

export function selectedFileRows(files) {
  const duplicates = duplicateFileNames(files)
  return (files || []).map((file) => ({
    name: file.name,
    size: file.size || 0,
    sizeText: formatBytes(file.size || 0),
    duplicate: duplicates.has(String(file.name || '').trim().toLowerCase()),
  }))
}

export function totalFileSize(files) {
  return (files || []).reduce((sum, file) => sum + Number(file?.size || 0), 0)
}

function normalizeMailLang(lang) {
  return lang === 'en' ? 'en' : 'zh'
}

export function releaseNameFromAttachments(names, fallbackVersion, fallbackDate, lang = 'zh') {
  const models = []
  let parsedVersion = ''
  let parsedDate = ''
  ;(names || []).forEach((filename) => {
    const stem = String(filename || '').replace(/\.[A-Za-z0-9]+$/, '')
    const parts = stem.split('_').filter(Boolean)
    const versionIndex = parts.findIndex((part) => /^V?\d+(?:\.\d+)+$/i.test(part))
    const dateIndex = parts.findIndex((part) => /^\d{8}$|^\d{4}-\d{2}-\d{2}$/.test(part))
    if (versionIndex > 0) {
      const model = parts.slice(0, versionIndex).join('_')
      if (model) models.push(model)
      if (!parsedVersion) parsedVersion = parts[versionIndex]
      if (dateIndex > versionIndex && !parsedDate) parsedDate = parts[dateIndex]
    } else if (stem) {
      models.push(stem)
    }
  })
  const cleanModels = uniqueItems(models)
  const isEn = normalizeMailLang(lang) === 'en'
  const modelText = cleanModels.length > 4
    ? isEn
      ? `${cleanModels.slice(0, 4).join('/')} (${cleanModels.length} models)`
      : `${cleanModels.slice(0, 4).join('/')} 等${cleanModels.length}个机型`
    : cleanModels.join('/')
  return [modelText, parsedVersion || fallbackVersion, parsedDate || String(fallbackDate || '').replace(/-/g, '')].filter(Boolean).join(' ')
}

export function publishedAttachmentIssue(files) {
  const named = (files || []).filter((item) => String(item?.filename || '').trim())
  if (!named.length) return '该版本没有可随邮件发送的固件附件'
  const missing = named.filter((item) => !String(item?.url || '').trim()).map((item) => item.filename)
  if (missing.length) return `固件附件缺少下载地址：${missing.join('、')}`
  return ''
}

const MAIL_COPY = {
  zh: {
    subjectInternal: '【固件版本发布】',
    subjectExternal: '【固件发布通知】',
    subjectFallback: '版本发布通知',
    emptyField: '（未填写）',
    emptyChangelog: '（无）',
    noFilesInternal: '（本次邮件未附带固件文件，请前往项目文件库查看或下载。）',
    noFilesExternal: '（本次邮件未附带固件文件，如需获取请联系您的专属对接人或技术支持。）',
    projectLabel: '所属项目：',
    productLineLabel: '适用型号：',
    versionLabel: '发布版本：',
    dateLabel: '发布日期：',
    commitLabel: '代码提交：',
    infoHeading: '【版本信息】',
    changelogHeading: '【变更说明】',
    attachmentsHeading: '【附件清单】',
    internalGreeting: '各位同事，大家好：',
    internalIntro: '本次固件版本已完成发布，具体信息如下，请知悉。',
    linksHeading: '【相关链接】',
    wikiLabel: '版本说明页：{{wiki_url}}',
    filesLabel: '项目文件库：{{files_url}}',
    internalClosing: '如有问题，请及时反馈沟通。',
    externalGreeting: '尊敬的客户/合作伙伴，您好：',
    externalIntro: '我们已完成新版固件的发布，现将版本信息及变更内容同步如下，请查收。',
    supportHeading: '【技术支持】',
    supportBody: '如在升级或使用过程中遇到任何问题，或需要进一步的技术支持，欢迎随时与我们联系。',
    externalClosing: '顺颂商祺！',
  },
  en: {
    subjectInternal: '[Firmware Release] ',
    subjectExternal: '[Firmware Release Notice] ',
    subjectFallback: 'Release Notification',
    emptyField: 'N/A',
    emptyChangelog: '(None)',
    noFilesInternal: '(No firmware files attached. Please check the project files repository.)',
    noFilesExternal: '(No firmware files attached. Please contact your representative or technical support to obtain the files.)',
    projectLabel: 'Project: ',
    productLineLabel: 'Model: ',
    versionLabel: 'Version: ',
    dateLabel: 'Release Date: ',
    commitLabel: 'Commit: ',
    infoHeading: '[Release Information]',
    changelogHeading: '[Changelog]',
    attachmentsHeading: '[Attachments]',
    internalGreeting: 'Dear Team,',
    internalIntro: 'A new firmware version has been released. Please find the details below.',
    linksHeading: '[Links]',
    wikiLabel: 'Release Notes: {{wiki_url}}',
    filesLabel: 'Project Files: {{files_url}}',
    internalClosing: 'Please let us know if you have any questions.',
    externalGreeting: 'Dear Valued Customer / Partner,',
    externalIntro: 'We are pleased to announce the release of a new firmware version. Please find the details below.',
    supportHeading: '[Technical Support]',
    supportBody: 'If you encounter any issues during upgrading or usage, or require further assistance, please feel free to contact us.',
    externalClosing: 'Best regards,',
  },
}

export function buildMailSubject(scope, names, versionName, releaseDate, lang = 'zh') {
  const mailLang = normalizeMailLang(lang)
  const copy = MAIL_COPY[mailLang]
  const releaseName = releaseNameFromAttachments(names, versionName, releaseDate, mailLang)
  const prefix = scope === 'external' ? copy.subjectExternal : copy.subjectInternal
  return releaseName ? `${prefix}${releaseName}` : `${prefix}${copy.subjectFallback}`
}

export function buildMailBody(scope, names, versionName, releaseDate, commit, changelogText, options = {}) {
  const mailLang = normalizeMailLang(options?.lang)
  const copy = MAIL_COPY[mailLang]
  const releaseName = releaseNameFromAttachments(names, versionName, releaseDate, mailLang) || String(versionName || '').trim() || copy.emptyField
  const projectName = String(options?.projectName || '').trim()
  const productLine = String(options?.productLine || '').trim()
  const dateText = String(releaseDate || '').trim() || copy.emptyField
  const commitText = String(commit || '').trim() || copy.emptyField
  const changelog = changelogLines(changelogText).map((item, index) => `${index + 1}. ${item}`).join('\n') || copy.emptyChangelog
  const fileNames = (names || []).map((name) => String(name || '').trim()).filter(Boolean)
  const attachments = fileNames.length
    ? fileNames.map((name) => `- ${name}`).join('\n')
    : scope === 'external'
      ? copy.noFilesExternal
      : copy.noFilesInternal

  const infoLines = []
  if (projectName) infoLines.push(`- ${copy.projectLabel}${projectName}`)
  if (productLine) infoLines.push(`- ${copy.productLineLabel}${productLine}`)
  infoLines.push(`- ${copy.versionLabel}${releaseName}`)
  infoLines.push(`- ${copy.dateLabel}${dateText}`)
  if (scope !== 'external') {
    infoLines.push(`- ${copy.commitLabel}${commitText}`)
  }

  if (scope === 'external') {
    return [
      copy.externalGreeting,
      '',
      copy.externalIntro,
      '',
      copy.infoHeading,
      ...infoLines,
      '',
      copy.changelogHeading,
      changelog,
      '',
      copy.attachmentsHeading,
      attachments,
      '',
      copy.supportHeading,
      copy.supportBody,
      '',
      copy.externalClosing,
    ].join('\n')
  }

  return [
    copy.internalGreeting,
    '',
    copy.internalIntro,
    '',
    copy.infoHeading,
    ...infoLines,
    '',
    copy.changelogHeading,
    changelog,
    '',
    copy.attachmentsHeading,
    attachments,
    '',
    copy.linksHeading,
    `- ${copy.wikiLabel}`,
    `- ${copy.filesLabel}`,
    '',
    copy.internalClosing,
  ].join('\n')
}

export function validateReleaseInput(input) {
  const errors = []
  if (!String(input.projectId || '').trim()) errors.push('请选择项目')
  if (input.requireSelectedVersion && !String(input.selectedWikiTitle || '').trim()) errors.push('请选择要编辑的版本')
  if (input.requireProductLine && !String(input.productLine || '').trim()) errors.push('请选择型号')
  if (!String(input.versionName || '').trim()) errors.push('请填写版本号')
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(input.releaseDate || '').trim())) errors.push('发布日期格式必须是 YYYY-MM-DD')
  if (!String(input.commit || '').trim()) errors.push('请填写 Commit')
  if (!changelogLines(input.changelog).length) errors.push('请填写至少一条变更说明')
  const duplicates = duplicateFileNames(input.files || [])
  if (duplicates.size) errors.push(`选择的附件有重名文件：${[...duplicates].join(', ')}`)
  if (input.noticeEnabled) {
    const recipients = mergeEmails([input.mailTo || [], splitEmails(input.manualMailTo || '')])
    if (!recipients.length) errors.push('请填写或选择至少一个收件人')
    if (!String(input.mailSubject || '').trim()) errors.push('请先生成或填写邮件主题')
    if (!String(input.mailBody || '').trim()) errors.push('请先生成或填写邮件正文')
  }
  return errors
}

export function friendlyReleaseError(message) {
  const text = String(message || '')
  if (text.includes('正在发布中') || text.includes('发布锁')) {
    return '该项目版本正在被其他用户发布，请稍后刷新列表后再试。'
  }
  if (text.includes('Wiki 页面已被其他用户修改')) {
    return 'Wiki 页面已被其他用户修改。请先刷新版本详情，确认内容后重新发布。'
  }
  if (text.includes('Network Error')) return '无法连接后端服务，请检查服务是否启动或网络是否可用。'
  if (text.includes('timeout')) return '请求超时，请稍后重试；如果正在发布大文件，请检查后端日志。'
  return text
}

export function hasReleaseDraft(input) {
  return Boolean(
    String(input.versionName || '').trim() ||
    String(input.commit || '').trim() ||
    String(input.changelog || '').trim() ||
    String(input.productLine || '').trim() ||
    (input.files || []).length ||
    input.noticeEnabled ||
    String(input.mailSubject || '').trim() ||
    String(input.mailBody || '').trim()
  )
}

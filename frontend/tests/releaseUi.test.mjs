import assert from 'node:assert/strict'
import test from 'node:test'

import {
  buildMailBody,
  buildMailSubject,
  duplicateFileNames,
  friendlyReleaseError,
  releaseNameFromAttachments,
  mergeContactPeople,
  publishedAttachmentIssue,
  validateReleaseInput,
} from '../src/utils/releaseUi.js'

function file(name, size = 10) {
  return { name, size }
}

test('releaseNameFromAttachments parses model version and date', () => {
  assert.equal(releaseNameFromAttachments(['DP580_V5.3.8.3_20260705.bin'], 'V1', '2026-01-01'), 'DP580 V5.3.8.3 20260705')
})

test('duplicateFileNames detects duplicate selected files', () => {
  assert.deepEqual([...duplicateFileNames([file('fw.bin'), file('FW.bin'), file('other.bin')])], ['fw.bin'])
})

test('validateReleaseInput reports frontend validation errors', () => {
  const errors = validateReleaseInput({ projectId: '', versionName: '', releaseDate: '2026/07/05', commit: '', changelog: '', files: [file('a.bin'), file('A.bin')] })
  assert.ok(errors.includes('请选择项目'))
  assert.ok(errors.includes('请填写版本号'))
  assert.ok(errors.includes('发布日期格式必须是 YYYY-MM-DD'))
  assert.ok(errors.some((item) => item.includes('重名文件')))
})

test('mergeContactPeople keeps cc-only and template-only addresses', () => {
  const people = mergeContactPeople([
    [{ name: '在职', email: 'stay@example.com' }],
    ['stay@example.com'],
    [{ name: '离职', email: 'Left@example.com' }],
    [{ email: 'left@example.com' }],
  ])
  assert.deepEqual(people.map((item) => item.email), ['stay@example.com', 'Left@example.com'])
  assert.equal(people[1].name, '离职')
})

test('publishedAttachmentIssue requires every firmware file to have a download url', () => {
  assert.equal(publishedAttachmentIssue([]), '该版本没有可随邮件发送的固件附件')
  assert.match(publishedAttachmentIssue([{ filename: 'fw.bin' }, { filename: 'boot.bin', url: '/attachments/download/2/boot.bin' }]), /fw\.bin/)
  assert.equal(publishedAttachmentIssue([{ filename: 'fw.bin', url: '/attachments/download/1/fw.bin' }]), '')
})

test('friendlyReleaseError maps publish lock and wiki conflict errors', () => {
  assert.match(friendlyReleaseError('当前项目版本正在发布中，请稍后再试'), /正在被其他用户发布/)
  assert.match(friendlyReleaseError('Wiki 页面已被其他用户修改：Release_A'), /刷新版本详情/)
})

test('buildMailSubject generates pure Chinese subjects for internal and external scopes', () => {
  assert.equal(
    buildMailSubject('internal', ['DP580_V5.3.8.3_20260705.bin'], 'V5.3.8.3', '2026-07-05'),
    '【固件版本发布】DP580 V5.3.8.3 20260705'
  )
  assert.equal(
    buildMailSubject('external', ['DP580_V5.3.8.3_20260705.bin'], 'V5.3.8.3', '2026-07-05'),
    '【固件发布通知】DP580 V5.3.8.3 20260705'
  )
  assert.doesNotMatch(buildMailSubject('external', ['DP580_V5.3.8.3_20260705.bin'], 'V5.3.8.3', '2026-07-05'), /Firmware Release/)
})

test('buildMailBody generates structured pure Chinese templates for internal and external scopes', () => {
  const internalBody = buildMailBody(
    'internal',
    ['DP580_V5.3.8.3_20260705.bin'],
    'V5.3.8.3',
    '2026-07-05',
    'abc1234',
    '修复音频异常\n优化开机速度',
    { projectName: '智能终端固件', productLine: 'DP580' }
  )
  assert.match(internalBody, /^各位同事，大家好：/)
  assert.match(internalBody, /- 所属项目：智能终端固件/)
  assert.match(internalBody, /- 适用型号：DP580/)
  assert.match(internalBody, /- 代码提交：abc1234/)
  assert.match(internalBody, /- 版本说明页：\{\{wiki_url\}\}/)
  assert.match(internalBody, /- 项目文件库：\{\{files_url\}\}/)
  assert.doesNotMatch(internalBody, /Commit：|Wiki：|Redmine/)

  const externalBody = buildMailBody(
    'external',
    [],
    'V5.3.8.3',
    '2026-07-05',
    'abc1234',
    '修复音频异常',
    { projectName: '智能终端固件', productLine: 'DP580' }
  )
  assert.match(externalBody, /^固件版本已发布，请查收。/)
  assert.match(externalBody, /\n版本：V5\.3\.8\.3 20260705\n/)
  assert.match(externalBody, /\n发布日期：2026-07-05\n/)
  assert.match(externalBody, /\n变更说明：\n1\. 修复音频异常\n/)
  assert.match(externalBody, /\n附件：\n（本次邮件未附加文件，请联系相关人员获取固件文件）$/)
  assert.doesNotMatch(externalBody, /abc1234|代码提交|wiki_url|files_url|Redmine|尊敬的/)
})

test('buildMailSubject and buildMailBody support pure English templates without Chinese text', () => {
  const manyFiles = [
    'M1_V1.0_20260705.bin',
    'M2_V1.0_20260705.bin',
    'M3_V1.0_20260705.bin',
    'M4_V1.0_20260705.bin',
    'M5_V1.0_20260705.bin',
  ]
  const enSubject = buildMailSubject('external', manyFiles, 'V1.0', '2026-07-05', 'en')
  assert.equal(enSubject, '[Firmware Release Notice] M1/M2/M3/M4 (5 models) V1.0 20260705')
  assert.doesNotMatch(enSubject, /[\u4e00-\u9fa5]/)

  const enInternalBody = buildMailBody(
    'internal',
    ['DP580_V5.3.8.3_20260705.bin'],
    'V5.3.8.3',
    '2026-07-05',
    'abc1234',
    'Fix audio issue',
    { projectName: 'Smart Terminal', productLine: 'DP580', lang: 'en' }
  )
  assert.match(enInternalBody, /^Dear Team,/)
  assert.match(enInternalBody, /- Commit: abc1234/)
  assert.match(enInternalBody, /- Release Notes: \{\{wiki_url\}\}/)
  assert.match(enInternalBody, /- Project Files: \{\{files_url\}\}/)
  assert.doesNotMatch(enInternalBody, /[\u4e00-\u9fa5]/)

  const enExternalBody = buildMailBody(
    'external',
    [],
    'V5.3.8.3',
    '2026-07-05',
    'abc1234',
    '',
    { lang: 'en' }
  )
  assert.match(enExternalBody, /^A new firmware version has been released\. Please find the details below\./)
  assert.match(enExternalBody, /\nVersion: V5\.3\.8\.3 20260705\n/)
  assert.match(enExternalBody, /\nRelease Date: 2026-07-05\n/)
  assert.match(enExternalBody, /\nChangelog:\n\(None\)\n/)
  assert.match(enExternalBody, /\nAttachments:\n\(No firmware files attached\./)
  assert.doesNotMatch(enExternalBody, /[\u4e00-\u9fa5]|abc1234|Commit:|wiki_url|files_url/)
})

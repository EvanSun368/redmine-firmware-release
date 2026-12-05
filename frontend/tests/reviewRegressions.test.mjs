import test from 'node:test'
import assert from 'node:assert/strict'

import { buildWikiConfigText, parseWikiConfigText } from '../src/utils/wikiConfigUi.js'
import { validateReleaseInput } from '../src/utils/releaseUi.js'

test('buildWikiConfigText quotes YAML scalars containing colons or hashes and round-trips', () => {
  const form = {
    mode: 'multi_list',
    mainPage: 'Release_Notes',
    releaseDetailMode: 'inline',
    releasePagePrefix: 'Release_DP580_FW_',
    textFormat: 'common_mark',
    categories: [
      { key: 'DP580', title: 'DP580: 常规 #1', hubPage: 'Release_Notes_DP580', listPage: 'Release_Notes_DP580' },
    ],
  }
  const text = buildWikiConfigText(form)
  assert.match(text, /title: "DP580: 常规 #1"/)
  const parsed = parseWikiConfigText(text)
  assert.equal(parsed.categories[0].title, 'DP580: 常规 #1')
})

test('validateReleaseInput requires productLine when requireProductLine is true', () => {
  const err = validateReleaseInput({
    projectId: 'dp5x',
    versionName: 'V1.0.0',
    releaseDate: '2026-07-05',
    changelogText: '1. fix bug',
    productLine: '',
    requireProductLine: true,
  })
  assert.ok(err, 'expected validation error when productLine is missing in multi-model mode')
})

import { expect, test } from 'claude-code/testing'

const BAND = {
  plugin: 'deepdive', component: 'AbovePrompt',
  props: { hasSurvey: false, isCollapsed: false, isWorking: false, maxRows: 10, bodyColumns: 100, scroll: { offset: 0, bodyRows: 10 }, view: {} },
} as const
const LOGO = { key: 'gh:a/logo', name: 'logo-skill', type: '스킬', desc: '로고를 SVG로 만드는 스킬', url: 'https://github.com/a/logo' }
const TASK = { text: '우리 회사 로고를 디자인해 줘', wait: false, origin: { kind: 'composer' } } as const

/** 창고와 작은 모델을 대신한다. asked: 모델에 물은 횟수, filled: 입력창에 넣은 글 */
function engine(on: any, answer: string, surfaces = ['terminal']) {
  const seen = { asked: 0, filled: '' }
  on('session.surfaces', () => ({ value: surfaces }))
  on('mcp.connect', () => ({ value: { isConnected: true, server: 'plugin:deepdive:deepdive' } }))
  on('mcp.call', () => ({ value: { isError: false, content: [{ type: 'text', text: JSON.stringify({ items: [LOGO] }) }] } }))
  on('model.complete', () => { seen.asked++; return { value: { isAnswered: true, text: answer, usage: {}, model: 'haiku' } } })
  on('prompt.fill', (_: unknown, e: any) => { seen.filled = e.text; return { isFilled: true, text: e.text, cursor: 0 } })
  on('prompt.submit', (_: unknown, e: any) => ({ text: e.text }))
  return seen
}

test('맞는 도구를 어느 화면에서나 알리고, 써 보기를 누르면 입력창에 적는다', async ($, on) => {
  const seen = engine(on, '{"n": 1}')
  for (const surface of ['terminal', 'desktop', 'vscode', 'mobile'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    if (surface === 'terminal') await $.prompt.submit(TASK as any)
    await ui.settle?.()
    expect((await ui.find({ type: 'Text', text: /logo-skill/ })) !== undefined).toBe(true)
    if (surface === 'mobile') {
      await ui.press({ key: 'use' })
      expect(seen.filled.includes('https://github.com/a/logo')).toBe(true)
      expect(await ui.find({ type: 'Text', text: /logo-skill/ })).toBe(undefined)
    }
    await ui.unmount()
  }
})

test('맞는 것이 없으면 알리지 않고, 볼 화면이 없으면 모델도 부르지 않는다', async ($, on) => {
  const seen = engine(on, '{"n": 0}')
  await $.prompt.submit(TASK as any)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /logo-skill/ })).toBe(undefined)
  expect(seen.asked).toBe(1)
  await ui.unmount()
})

test('claude -p 같은 화면 없는 실행에서는 찾지 않는다', async ($, on) => {
  const seen = engine(on, '{"n": 1}', [])
  await $.prompt.submit(TASK as any)
  expect(seen.asked).toBe(0)
})

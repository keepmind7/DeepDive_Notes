import { expect, test } from 'claude-code/testing'

const LIST = '- 도구 gh:a/logo | logo-skill (스킬, 미설치) | 로고를 SVG로 만드는 스킬'
const say = (text: string) => ({ text, wait: false, origin: { kind: 'composer' } }) as any

/** 창고를 대신한다. asked: 창고에 물은 것, got: 클로드에게 간 글 */
function engine(on: any, entry: string, call: () => unknown = () => ({ text: LIST, keys: ['gh:a/logo'] })) {
  const seen = { asked: [] as any[], got: [] as any[], waits: [] as number[] }
  on('env.get', () => ({ value: entry }))
  on('clock.sleep', (_: unknown, e: any) => { seen.waits.push(e.ms); return new Promise(() => {}) })   // 늦을 때를 위한 기다림은 끝나지 않는다
  on('mcp.connect', () => ({ value: { isConnected: true, server: 'plugin:deepdive:deepdive' } }))
  on('mcp.call', (_: unknown, e: any) => { seen.asked.push(e.args); return { value: { isError: false, content: [{ type: 'text', text: JSON.stringify(call()) }] } } })
  on('prompt.submit', (_: unknown, e: any) => { seen.got.push(e.context ?? []); return { text: e.text } })
  return seen
}

test('찾은 목록을 사용자의 말과 함께 보내고, 보낸 것은 다음부터 빼 달라고 한다', async ($, on) => {
  const seen = engine(on, 'claude-vscode')
  await $.prompt.submit(say('로고를 디자인해 줘'))
  await $.prompt.submit(say('명함도 만들어 줘'))
  expect(seen.got[0].includes(LIST)).toBe(true)
  expect(seen.asked.map(a => a.skip)).toEqual([[], ['gh:a/logo']])
  expect(seen.waits).toEqual([8000, 4000])   // 노트를 처음 읽는 첫 말만 더 기다린다
})

test('claude -p로 띄운 실행에는 아무것도 더하지 않는다', async ($, on) => {
  const seen = engine(on, 'sdk-cli')
  await $.prompt.submit(say('로고를 디자인해 줘'))
  expect(seen.asked.length).toBe(0)
  expect(seen.got).toEqual([[]])
})

test('창고를 읽지 못해도 사용자의 말은 그대로 간다', async ($, on) => {
  const seen = engine(on, 'cli', () => { throw new Error('앱이 없다') })
  await $.prompt.submit(say('로고를 디자인해 줘'))
  expect(seen.got).toEqual([[]])
})

// 내 노트 자동 연결: 채팅을 칠 때마다 그 일에 맞을 만한 내 노트와 도구를 찾아 클로드에게 함께 보낸다 (app/recall.py의 attach).
// 낱말로 찾은 후보라 맞는지는 대화를 아는 클로드가 판단한다. 화면에는 아무것도 그리지 않는다.
// Claude Code에서만 쓴다 (Codex는 이 폴더를 읽지 않는다). 끄기: /plugin configure deepdive@deepdive
import type { EngineInterface, Register } from 'claude-code'

// 이보다 늦으면 빼고 보낸다. 보통 0.5초 안에 찾고, 막 켠 대화의 첫 말만 노트를 읽느라 몇 초 더 걸린다 (훅의 한도 10초보다 짧아야 한다)
const WAIT = 4000
const FIRST_WAIT = 8000

async function find($: EngineInterface, query: string, skip: string[]): Promise<{ text?: string; keys?: string[] }> {
  const server = await $.mcp.connect('deepdive')
  if (!server.isConnected) return {}
  const reply = await $.mcp.call(server.server, 'search_notes', { query, attach: true, skip })
  return reply.isError ? {} : JSON.parse(reply.content[0]?.text ?? '{}')
}

/** claude -p나 다른 프로그램이 띄운 실행. 사람이 보는 대화가 아니라서 시킨 글에 아무것도 더하지 않는다 */
const isScript = async ($: EngineInterface) => ((await $.env.get('CLAUDE_CODE_ENTRYPOINT')) ?? '').startsWith('sdk')

export const register: Register = (on, options) => {
  if (options.hints === false) return
  const sent = new Set<string>()   // 이 대화에서 이미 보낸 노트와 도구는 다시 보내지 않는다
  let ready = false   // 노트를 한 번 읽어 두었는가

  on('session.start', async ($, e, next) => {
    if (!(await isScript($))) void find($, '', []).then(() => { ready = true }).catch(() => {})   // 첫 말이 늦지 않게 노트를 미리 읽어 둔다
    return next(e)
  }).catch(($, e, next) => next(e))

  on('prompt.submit', async ($, e, next) => {
    const typed = e.origin.kind === 'composer' || e.origin.kind === 'bridge' || e.origin.kind === 'sdk'
    if (!typed || e.command || e.isMeta || !e.text.trim() || (await isScript($))) return next(e)
    const found = await Promise.race([find($, e.text, [...sent]), $.clock.sleep(ready ? WAIT : FIRST_WAIT).then(() => null)]).catch(() => null)
    ready = true
    if (!found?.text) return next(e)
    found.keys?.forEach(k => sent.add(k))
    return next({ ...e, context: [...(e.context ?? []), found.text] })
  }).catch(($, e, next) => next(e))   // 여기서 무엇이 잘못돼도 사용자의 말은 그대로 전한다
}

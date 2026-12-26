// 창고 알림: 일을 시키면 내 도구 창고에서 그 일에 맞는 도구를 찾아 입력창 위에 한 줄로 알린다.
// 낱말로만 찾으면 "진행해"에도 뜨므로, 뽑힌 후보가 정말 맞는지 작은 모델(haiku)이 한 번 거른다. 대답은 기다리게 하지 않는다.
// Claude Code에서만 쓴다 (Codex는 이 폴더를 읽지 않는다). 끄기: /plugin > deepdive > 창고 알림
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Hint } from '../types'

const hint = atom({ plugin: 'deepdive', key: 'hint' } as const, null)

const JUDGE = `너는 도구 추천을 거르는 심사자다. 사용자가 AI 코딩 도구(Claude Code)에 방금 한 말과, 낱말이 겹쳐서 뽑힌 도구 후보를 받는다.
말에 **새로 만들거나 처리할 것이 구체적으로** 적혀 있고, 후보 중에 **바로 그 일을 하는 전용 도구**가 있을 때만 하나를 고른다. 대부분의 말에는 맞는 도구가 없다.
고르지 않는다:
- 질문, 의견, 확인, 진행 지시, 커밋·푸시, 설명 요청, 이미 하던 일을 고치거나 이어서 하라는 말
- 말만으로는 무엇을 만들거나 처리하려는지 알 수 없는 경우 ("1번부터 고쳐줘")
- 낱말만 겹치고 도구가 하는 일이 시킨 일과 다른 경우
- 어느 일에나 갖다 붙일 수 있는 도구 (일하는 방식, 기억·토큰 절약, 여러 에이전트 모음)
- 이미 그 도구 이름을 말하고 있는 경우
JSON 한 줄로만 답한다. 맞는 것이 있으면 {"n": 후보 번호}, 없으면 {"n": 0}`

type Found = Hint & { type: string; status?: string }

async function find($: EngineInterface, text: string, told: Set<string>): Promise<Hint | null> {
  const server = await $.mcp.connect('deepdive')
  if (!server.isConnected) return null
  const reply = await $.mcp.call(server.server, 'search_tools', { query: text, limit: 8, loose: true })
  if (reply.isError) return null
  const items = (JSON.parse(reply.content[0]?.text ?? '{}').items ?? []) as Found[]
  const picks = items.filter(i => i.desc && i.status !== '안 맞음' && !told.has(i.key))
  if (!picks.length) return null
  const list = picks.map((i, n) => `${n + 1}. ${i.name} (${i.type}): ${i.desc.slice(0, 160)}`).join('\n')
  const said = await $.model.complete({
    model: 'haiku', system: JUDGE, prompt: `사용자의 말:\n${text}\n\n후보:\n${list}`, effort: 'low', maxTokens: 50, timeoutMs: 15000,
  })
  const pick = said.isAnswered ? picks[Number(/"n"\s*:\s*(\d+)/.exec(said.text)?.[1] ?? 0) - 1] : undefined
  return pick ? { key: pick.key, name: pick.name, desc: pick.desc, url: pick.url } : null
}

export const register: Register = (on, options) => {
  if (options.hints === false) return
  const told = new Set<string>()   // 이 대화에서 이미 알린 도구는 다시 알리지 않는다
  let turn = 0

  on('prompt.submit', async ($, e, next) => {
    const entered = await next(e)
    const typed = e.origin.kind === 'composer' || e.origin.kind === 'bridge' || e.origin.kind === 'sdk'
    // 화면이 없는 실행(claude -p)에서는 볼 사람이 없으니 찾지 않는다
    if (!typed || e.command || e.isMeta || !(await $.session.surfaces()).length) return entered
    const mine = ++turn
    await update($, hint, () => null)
    const text = e.text.trim().slice(0, 1500)
    if (text.length < 6) return entered
    void find($, text, told).then(async found => {
      if (!found || mine !== turn) return
      told.add(found.key)
      await update($, hint, () => found)
    }).catch(() => {})   // 창고를 못 읽거나 모델이 답하지 않으면 조용히 넘어간다
    return entered
  }).catch(($, e, next) => next(e))   // 여기서 무엇이 잘못돼도 사용자의 말은 그대로 전한다

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const tool = e.props.hasSurvey ? null : await read($, hint)
    if (!tool) return next(e)
    const { Box, Button, Text } = $.ui.resolve(e)
    const close = () => update($, hint, () => null)
    const use = async () => {
      await $.prompt.fill({ text: `내 창고에 있는 ${tool.name}(${tool.url})가 이 일에 맞는지 보고, 맞으면 써서 해 줘.`, mode: 'append' })
      await close()
    }
    return (
      <Box gap={1}>
        <Box flexGrow={1} flexShrink={1}>
          <Text wrap="truncate-end">
            창고에 맞는 도구가 있어요: <Text bold>{tool.name}</Text> <Text dimColor>{tool.desc}</Text>
          </Text>
        </Box>
        <Button key="use" label="써 보기" onPress={use} />
        <Button key="close" label="닫기" onPress={close} />
      </Box>
    )
  })
}

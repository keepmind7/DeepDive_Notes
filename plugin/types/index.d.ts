/** 입력창 위에 알릴 창고 도구 하나 */
export type Hint = { key: string; name: string; desc: string; url: string }

declare module 'claude-code' {
  interface PluginState {
    deepdive: { hint: Hint | null }
  }
}

import { useEffect, useState } from 'react'
import { fetchLessonRebuild, startLessonRebuild, type LessonRebuildState } from './analysisApi'

/**
 * 「重建知识库」的共享状态（对接文档第四节）。
 *
 * 两处有这个按钮：知识库图谱页、配置中心「经验知识库」组。放在模块级而不是组件里：
 * 在一处点了、切到另一处，按钮也要是置灰的「重建中」，而不是让用户再点一次撞 409。
 * 轮询也只有一份（1 秒一次，running 结束就停）。
 */

type Listener = (s: LessonRebuildState | null, err: string | null) => void
const listeners = new Set<Listener>()
let current: LessonRebuildState | null = null
let lastErr: string | null = null
let timer: ReturnType<typeof setTimeout> | null = null
/** 每次从 running 变成 done/failed 时 +1，订阅方据此刷新图谱 */
let finishSeq = 0

function emit() {
  for (const fn of listeners) fn(current, lastErr)
}

function schedule() {
  if (timer) return
  timer = setTimeout(async () => {
    timer = null
    try {
      const s = await fetchLessonRebuild()
      const wasRunning = current?.state === 'running'
      current = s
      lastErr = null
      if (wasRunning && s.state !== 'running') finishSeq++
    } catch (e) {
      lastErr = (e as Error).message
    }
    emit()
    if (current?.state === 'running') schedule()
  }, 1000)
}

export async function startRebuild() {
  lastErr = null
  try {
    current = await startLessonRebuild()
  } catch (e) {
    lastErr = (e as Error).message
  }
  emit()
  if (current?.state === 'running') schedule()
}

/** 进页面时查一次：后端可能已经在重建（别处点的、或页面刷新前点的） */
async function probe() {
  try {
    current = await fetchLessonRebuild()
    emit()
    if (current.state === 'running') schedule()
  } catch {
    // 老后端没有这个接口 / 连不上：按钮照常可点，点了再报错
  }
}

export function useLessonRebuild() {
  const [state, setState] = useState<LessonRebuildState | null>(current)
  const [err, setErr] = useState<string | null>(lastErr)
  const [seq, setSeq] = useState(finishSeq)
  useEffect(() => {
    const fn: Listener = (s, e) => {
      setState(s)
      setErr(e)
      setSeq(finishSeq)
    }
    listeners.add(fn)
    if (!current || current.state !== 'running') probe()
    return () => {
      listeners.delete(fn)
    }
  }, [])
  return { state, err, running: state?.state === 'running', finishSeq: seq, start: startRebuild }
}

import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react'
import { MultiDirectedGraph } from 'graphology'
import forceAtlas2 from 'graphology-layout-forceatlas2'
import Sigma from 'sigma'
import type { Coordinates } from 'sigma/types'
import type { LessonEdge, LessonNode } from '../services/analysisApi'
import { tr } from '../services/i18n'
import {
  ABSORBER_COLOR,
  DEFAULT_EDGE_COLOR,
  DP_COLOR,
  EDGE_STYLE,
  INACTIVE_COLOR,
  KIND_COLOR,
  SKILL_COLOR,
  isInactive,
} from './lessonGraphStyle'

/**
 * 知识关系图画布（sigma + graphology + forceatlas2，参照 llm_wiki 的 graph-view）。
 *
 * ★ sigma 是 WebGL：建不起来（显卡驱动/远程桌面/上下文丢失）时必须有退路，
 *   否则整页白屏。构造失败和 webglcontextlost 都回调 onFail，外层换成列表展示。
 * ★ 卸载时必须 kill()：不然 WebGL 上下文和 requestAnimationFrame 一直挂着。
 */

export interface GraphCanvasHandle {
  zoomIn: () => void
  zoomOut: () => void
  reset: () => void
}

interface Props {
  nodes: LessonNode[]
  edges: LessonEdge[]
  /** 搜索词：命中的节点高亮，其余淡化 */
  query: string
  labelsVisible: boolean
  onPick: (node: LessonNode) => void
  onFail: () => void
}

const BASE = 5
const MAX = 17
const DP_SIZE = 13
const MINOR_SIZE = 5
const DRAG_THRESHOLD = 4

interface NodeDrag {
  node: string
  start: Coordinates
  offset: Coordinates
  moved: boolean
}

/** 迭代次数随节点数递减（≤250 → 140 次，>2500 → 28 次） */
function iterationsFor(n: number) {
  if (n <= 250) return 140
  if (n >= 2500) return 28
  return Math.round(140 - ((n - 250) / (2500 - 250)) * (140 - 28))
}

/** 稳定的伪随机：同一节点每次初始位置相同，布局可复现 */
function hash01(s: string, salt = 0) {
  let h = 2166136261 ^ salt
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return ((h >>> 0) % 10000) / 10000
}

/** 算完缓存坐标：数据没变就不重排（切页签再切回来，图不该跳） */
const layoutCache = new Map<string, Record<string, { x: number; y: number }>>()

function signatureOf(nodes: LessonNode[], edges: LessonEdge[]) {
  return (
    nodes.map((n) => n.id).sort().join('|') +
    '#' +
    edges
      .map((e) => `${e.source}>${e.target}:${e.type}`)
      .sort()
      .join('|')
  )
}

function buildGraph(nodes: LessonNode[], edges: LessonEdge[]) {
  const g = new MultiDirectedGraph()
  const maxW = Math.max(1, ...nodes.map((n) => (n.type === 'pattern' ? n.weight || 1 : 1)))

  // 决策点是天然分组：先把它们摆在一个圆上当聚类中心，经验从所属决策点附近起步
  const dps = nodes.filter((n) => n.type === 'decision_point')
  const dpPos = new Map<string, { x: number; y: number }>()
  dps.forEach((n, i) => {
    const a = (2 * Math.PI * i) / Math.max(1, dps.length)
    dpPos.set(n.id, { x: Math.cos(a) * 100, y: Math.sin(a) * 100 })
  })
  const homeOf = new Map<string, string>()
  for (const e of edges) if (e.type === 'applies_at') homeOf.set(e.source, e.target)

  for (const n of nodes) {
    const home = dpPos.get(homeOf.get(n.id) ?? '') ?? dpPos.get(n.id)
    const jx = (hash01(n.id, 1) - 0.5) * 60
    const jy = (hash01(n.id, 2) - 0.5) * 60
    const x = (home?.x ?? (hash01(n.id, 3) - 0.5) * 200) + (dpPos.has(n.id) ? 0 : jx)
    const y = (home?.y ?? (hash01(n.id, 4) - 0.5) * 200) + (dpPos.has(n.id) ? 0 : jy)

    let size = MINOR_SIZE
    let color = SKILL_COLOR
    if (n.type === 'pattern') {
      size = BASE + Math.sqrt((n.weight || 1) / maxW) * (MAX - BASE)
      color = isInactive(n.status) ? INACTIVE_COLOR : KIND_COLOR[n.kind] ?? '#8f8f8f'
    } else if (n.type === 'decision_point') {
      size = DP_SIZE
      color = DP_COLOR
    } else if (n.type === 'absorber') {
      color = ABSORBER_COLOR
    }
    g.addNode(n.id, { x, y, size, color, label: n.label, nodeType: n.type })
  }

  for (const e of edges) {
    if (!g.hasNode(e.source) || !g.hasNode(e.target)) continue
    const st = EDGE_STYLE[e.type] ?? { color: DEFAULT_EDGE_COLOR, size: 0.8 }
    g.addEdge(e.source, e.target, {
      color: st.color,
      size: st.size,
      type: st.arrow ? 'arrow' : 'line',
      edgeType: e.type,
      // 矛盾边画在最上层，不被别的线盖住
      zIndex: e.type === 'conflicts_with' ? 2 : 0,
    })
  }

  const sig = signatureOf(nodes, edges)
  const cached = layoutCache.get(sig)
  if (cached) {
    g.forEachNode((id) => {
      const p = cached[id]
      if (p) g.mergeNodeAttributes(id, p)
    })
  } else if (g.order > 1) {
    const settings = {
      ...forceAtlas2.inferSettings(g),
      gravity: 1,
      strongGravityMode: true,
      barnesHutOptimize: g.order > 50,
    }
    forceAtlas2.assign(g, { iterations: iterationsFor(g.order), settings })
    const pos: Record<string, { x: number; y: number }> = {}
    g.forEachNode((id, a) => (pos[id] = { x: a.x, y: a.y }))
    layoutCache.set(sig, pos)
  }
  return g
}

export const LessonGraphCanvas = forwardRef<GraphCanvasHandle, Props>(function LessonGraphCanvas(
  { nodes, edges, query, labelsVisible, onPick, onFail },
  ref,
) {
  const boxRef = useRef<HTMLDivElement>(null)
  const sigmaRef = useRef<Sigma | null>(null)
  const queryRef = useRef(query.trim().toLowerCase())
  const labelsVisibleRef = useRef(labelsVisible)
  // 回调用 ref 读最新值：不能因为父组件重渲染就重建 sigma（会重新布局、丢缩放）
  const onPickRef = useRef(onPick)
  onPickRef.current = onPick
  const onFailRef = useRef(onFail)
  onFailRef.current = onFail

  useImperativeHandle(ref, () => ({
    zoomIn: () => sigmaRef.current?.getCamera().animatedZoom({ duration: 200 }),
    zoomOut: () => sigmaRef.current?.getCamera().animatedUnzoom({ duration: 200 }),
    reset: () => {
      const renderer = sigmaRef.current
      if (!renderer) return
      if (renderer.getCustomBBox()) renderer.setCustomBBox(null).refresh()
      renderer.getCamera().animatedReset({ duration: 250 })
    },
  }))

  useEffect(() => {
    const box = boxRef.current
    if (!box) return
    const nodeById = new Map(nodes.map((n) => [n.id, n]))
    let g: MultiDirectedGraph
    let s: Sigma
    let hovered: string | null = null
    let selected: string | null = null
    let drag: NodeDrag | null = null
    let suppressClick = false
    try {
      g = buildGraph(nodes, edges)
      s = new Sigma(g, box, {
        allowInvalidContainer: true,
        renderEdgeLabels: false,
        zIndex: true,
        labelFont: '"Microsoft YaHei", "Segoe UI", sans-serif',
        labelSize: 12,
        labelWeight: '500',
        labelColor: { color: '#1f2328' },
        // 打开名称开关后，由 Sigma 在较拥挤的视角里控制标签密度。
        labelRenderedSizeThreshold: 4,
        labelDensity: 0.9,
        labelGridCellSize: 70,
        minCameraRatio: 0.08,
        maxCameraRatio: 6,
        // 标签画在节点右侧，右边留宽一些，否则靠边的标题会被截掉
        stagePadding: 60,
        nodeReducer: (id, data) => {
          const hov = drag?.moved ? drag.node : hovered
          const focused = id === (hov ?? selected)
          const showLabel = labelsVisibleRef.current || focused
          const display = { ...data, label: showLabel ? data.label : null, forceLabel: focused }
          const q = queryRef.current
          if (hov) {
            if (id === hov || g.areNeighbors(id, hov)) {
              return { ...display, size: data.size * 1.25, zIndex: 2 }
            }
            return { ...display, color: '#e6e8ec', size: data.size * 0.6, zIndex: 0 }
          }
          if (q) {
            const hit = String(data.label ?? '').toLowerCase().includes(q)
            return hit
              ? { ...display, forceLabel: showLabel, highlighted: true, zIndex: 2 }
              : { ...display, color: '#e6e8ec', label: focused ? display.label : null, zIndex: 0 }
          }
          return display
        },
        edgeReducer: (id, data) => {
          const hov = drag?.moved ? drag.node : hovered
          if (hov) {
            const [a, b] = g.extremities(id)
            if (a !== hov && b !== hov) return { ...data, color: '#f1f2f4', zIndex: 0 }
            return { ...data, size: (data.size ?? 1) * 1.4, zIndex: 3 }
          }
          if (queryRef.current) return { ...data, color: '#f1f2f4' }
          return data
        },
      })
    } catch (e) {
      console.warn('[LessonGraph] WebGL 图谱初始化失败，改用列表:', e)
      onFailRef.current()
      return
    }
    sigmaRef.current = s

    const updateCursor = () => {
      box.style.cursor = drag?.moved ? 'grabbing' : hovered ? 'pointer' : ''
    }
    s.on('enterNode', ({ node }) => {
      hovered = node
      updateCursor()
      if (!drag?.moved) s.scheduleRefresh()
    })
    s.on('leaveNode', () => {
      hovered = null
      updateCursor()
      if (!drag?.moved) s.scheduleRefresh()
    })
    s.on('clickNode', ({ node }) => {
      selected = node
      s.scheduleRefresh()
      const n = nodeById.get(node)
      if (n) onPickRef.current(n)
    })
    s.on('clickStage', () => {
      if (!selected) return
      selected = null
      s.scheduleRefresh()
    })

    s.on('downNode', ({ node, event }) => {
      if (!(event.original instanceof MouseEvent) || event.original.button !== 0) return
      const { x, y } = s.viewportToGraph(event)
      const position = g.getNodeAttributes(node)
      drag = {
        node,
        start: { x: event.x, y: event.y },
        offset: { x: position.x - x, y: position.y - y },
        moved: false,
      }
    })

    const endDrag = () => {
      if (!drag) return
      const moved = drag.moved
      drag = null
      suppressClick = moved
      updateCursor()
      if (moved) s.scheduleRefresh()
    }
    const mouse = s.getMouseCaptor()
    mouse.on('mouseup', endDrag)
    s.on('moveBody', ({ event, preventSigmaDefault }) => {
      if (!drag) return
      preventSigmaDefault()
      if (event.original instanceof MouseEvent && (event.original.buttons & 1) === 0) {
        endDrag()
        return
      }
      if (!drag.moved) {
        if (Math.hypot(event.x - drag.start.x, event.y - drag.start.y) < DRAG_THRESHOLD) return
        drag.moved = true
        selected = drag.node
        // 移动边缘节点时固定视角，避免图谱重新缩放而让节点跳离鼠标。
        if (!s.getCustomBBox()) s.setCustomBBox(s.getBBox())
        updateCursor()
      }
      const { x, y } = s.viewportToGraph(event)
      g.mergeNodeAttributes(drag.node, { x: x + drag.offset.x, y: y + drag.offset.y })
    })
    const clearSuppressedClick = () => { suppressClick = false }
    const stopDragClick = (event: MouseEvent) => {
      if (!suppressClick) return
      suppressClick = false
      event.stopPropagation()
    }
    // Sigma 阻止平移后仍会收到浏览器 click，拖动结束不应打开详情。
    box.addEventListener('pointerdown', clearSuppressedClick, true)
    box.addEventListener('click', stopDragClick, true)
    window.addEventListener('blur', endDrag)

    const canvases = box.querySelectorAll('canvas')
    const lost = (ev: Event) => {
      ev.preventDefault()
      console.warn('[LessonGraph] WebGL 上下文丢失，改用列表')
      onFailRef.current()
    }
    canvases.forEach((c) => c.addEventListener('webglcontextlost', lost))

    return () => {
      box.removeEventListener('pointerdown', clearSuppressedClick, true)
      box.removeEventListener('click', stopDragClick, true)
      window.removeEventListener('blur', endDrag)
      box.style.cursor = ''
      canvases.forEach((c) => c.removeEventListener('webglcontextlost', lost))
      s.kill()
      sigmaRef.current = null
    }
  }, [nodes, edges])

  // 搜索和名称开关只刷新显示，保留视角和拖动后的位置。
  useEffect(() => {
    queryRef.current = query.trim().toLowerCase()
    labelsVisibleRef.current = labelsVisible
    sigmaRef.current?.scheduleRefresh()
  }, [query, labelsVisible])

  return <div ref={boxRef} className="lg-canvas" role="img" aria-label={tr('经验知识关系图，点击节点查看详情，拖动节点可调整位置')} />
})

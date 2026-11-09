import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { FileText, ImagePlus, Keyboard, Loader2, Plus, Upload, X } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { Modal } from '@/components/Modal'
import { toast } from '@/components/Toast'
import { ExtensionSlot } from '@/extensions/ExtensionSlot'
import { NO_MATCH_MSG, WatchlistCandidateList, candidateRowState } from '@/components/WatchlistCandidateList'
import { WatchlistGroupPicker, LIVE_GROUP_BY_ACCOUNT, visibleLiveGroups } from '@/components/WatchlistGroupPicker'
import { api, type WatchlistGroup, type WatchlistGroupColor, type WatchlistImportCandidate, type WatchlistImportResult } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { useImportCandidates } from '@/lib/useImportCandidates'
import {
  DEFAULT_WATCHLIST_GROUP_COLOR,
  WATCHLIST_GROUP_COLORS,
} from '@/lib/watchlist-group-colors'

interface Props {
  open: boolean
  onClose: () => void
  groupId?: string | null
  groups: WatchlistGroup[]
  existingBySymbol: ReadonlyMap<string, string[]>
}

const MAX_IMPORT_IMAGES = 10
const DROP_ACCEPT =
  'image/jpeg,image/png,image/webp,image/bmp,image/gif,text/csv,text/plain,' +
  '.csv,.txt,.jpg,.jpeg,.png,.webp,.bmp,.gif'

function isImageFile(file: File): boolean {
  return file.type.startsWith('image/') || /\.(jpe?g|png|webp|bmp|gif)$/i.test(file.name)
}

function isCsvFile(file: File): boolean {
  return /\.(csv|txt)$/i.test(file.name)
}

/** 多来源候选按 code 合并，保留已匹配项。 */
export function mergeImportCandidates(
  lists: WatchlistImportCandidate[][],
): WatchlistImportCandidate[] {
  const byCode = new Map<string, WatchlistImportCandidate>()
  for (const list of lists) {
    for (const c of list) {
      const prev = byCode.get(c.code)
      if (!prev) {
        byCode.set(c.code, c)
        continue
      }
      if (c.matched && !prev.matched) {
        byCode.set(c.code, c)
        continue
      }
      if (c.matched && prev.matched) {
        byCode.set(c.code, {
          ...prev,
          symbol: prev.symbol || c.symbol,
          name: prev.name || c.name,
          already_in_watchlist: prev.already_in_watchlist || c.already_in_watchlist,
          group_names: prev.group_names || c.group_names
            ? [...new Set([...(prev.group_names ?? []), ...(c.group_names ?? [])])]
            : undefined,
          accounts: prev.accounts || c.accounts
            ? [...new Set([...(prev.accounts ?? []), ...(c.accounts ?? [])])]
            : undefined,
          is_fund: prev.is_fund || c.is_fund,
        })
      } else {
        byCode.set(c.code, {
          ...prev,
          group_names: prev.group_names || c.group_names
            ? [...new Set([...(prev.group_names ?? []), ...(c.group_names ?? [])])]
            : undefined,
          accounts: prev.accounts || c.accounts
            ? [...new Set([...(prev.accounts ?? []), ...(c.accounts ?? [])])]
            : undefined,
          is_fund: prev.is_fund || c.is_fund,
        })
      }
    }
  }
  return [...byCode.values()]
}

function Dropzone({
  busy,
  label,
  onPick,
}: {
  busy: boolean
  label: string
  onPick: (list: FileList | File[] | null | undefined) => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  return (
    <>
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={DROP_ACCEPT}
        className="hidden"
        onChange={e => {
          onPick(e.target.files)
          e.target.value = ''
        }}
      />
      <button
        type="button"
        disabled={busy}
        onClick={() => inputRef.current?.click()}
        onDragOver={e => { e.preventDefault(); e.stopPropagation() }}
        onDrop={e => {
          e.preventDefault()
          onPick(e.dataTransfer.files)
        }}
        className="w-full flex flex-col items-center justify-center gap-2 rounded-btn border border-dashed border-border bg-elevated/40 hover:bg-elevated/70 px-4 py-6 text-secondary transition-colors disabled:opacity-50"
      >
        {busy ? (
          <Loader2 className="h-6 w-6 animate-spin text-accent" />
        ) : (
          <ImagePlus className="h-6 w-6 text-accent" />
        )}
        <span className="text-xs">{busy ? label : '点击选择或拖拽券商自选截图 / CSV / TXT'}</span>
      </button>
    </>
  )
}

export function WatchlistImportDialog({
  open,
  onClose,
  groupId,
  groups,
  existingBySymbol: membership,
}: Props) {
  const abortRef = useRef<AbortController | null>(null)
  const genRef = useRef(0)
  const qc = useQueryClient()

  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null)
  const [candidates, setCandidates] = useState<WatchlistImportCandidate[]>([])
  const [liveCodes, setLiveCodes] = useState<Set<string>>(new Set())
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [previewUrls, setPreviewUrls] = useState<string[]>([])
  const [sourceFile, setSourceFile] = useState('')
  const [pasteOpen, setPasteOpen] = useState(false)
  const [codesText, setCodesText] = useState('')
  const [targetGroupIds, setTargetGroupIds] = useState<string[]>([])
  const [liveSelection, setLiveSelection] = useState<string[] | null>(null)
  const [account, setAccount] = useState('normal')
  const [includeFunds, setIncludeFunds] = useState(false)
  const [newGroupOpen, setNewGroupOpen] = useState(false)
  const [newGroupName, setNewGroupName] = useState('')
  const [newGroupColor, setNewGroupColor] = useState<WatchlistGroupColor>(DEFAULT_WATCHLIST_GROUP_COLOR)
  const [creatingGroup, setCreatingGroup] = useState(false)
  const importer = useImportCandidates()

  const groupNameById = useMemo(() => {
    const m = new Map<string, string>()
    for (const g of groups) m.set(g.id, g.name)
    return m
  }, [groups])
  const groupIdByName = useMemo(
    () => new Map(groups.map(g => [g.name, g.id])),
    [groups],
  )

  const eligibleFor = (c: WatchlistImportCandidate, targetIds: string[]) =>
    candidateRowState(c, membership, targetIds, groupIdByName).eligible

  const liveCandidates = useMemo(
    () => candidates.filter(c => liveCodes.has(c.code)),
    [candidates, liveCodes],
  )
  const liveGroups = useMemo(
    () => [...new Set(liveCandidates.flatMap(c => c.group_names ?? []))],
    [liveCandidates],
  )
  const liveAccounts = useMemo(() => {
    const present = new Set(liveCandidates.flatMap(c => c.accounts ?? []))
    return ['normal', 'credit'].filter(value => present.has(value))
  }, [liveCandidates])
  const activeAccount = liveAccounts.includes(account) ? account : liveAccounts[0] ?? account
  const existingGroupNames = useMemo(() => new Set(groups.map(g => g.name)), [groups])
  const pickerLiveGroups = visibleLiveGroups(liveGroups, existingGroupNames, activeAccount)
  // 默认选中当前账户对应的实盘分组；用户手动选择后以 liveSelection 为准。
  const currentLiveGroup = LIVE_GROUP_BY_ACCOUNT[activeAccount]
  const defaultLiveGroups = currentLiveGroup && pickerLiveGroups.includes(currentLiveGroup)
    ? [currentLiveGroup]
    : []
  const selectedLiveGroups = liveSelection ?? defaultLiveGroups
  useEffect(() => {
    setLiveSelection(null)
  }, [activeAccount])
  // 账户/基金开关只过滤展示，数据仍一次性全量拉取；确认时只导入可见候选。
  const visibleCandidates = useMemo(() => candidates.filter(c => {
    if (!includeFunds && c.is_fund) return false
    if (liveAccounts.length > 1 && c.accounts?.length && !c.accounts.includes(activeAccount)) return false
    return true
  }), [candidates, includeFunds, liveAccounts.length, activeAccount])
  const visibleSelected = visibleCandidates.filter(c => c.symbol && selected.has(c.symbol)).length

  const abortInFlight = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    genRef.current += 1
  }, [])

  const revokePreviews = useCallback((urls: string[]) => {
    for (const url of urls) URL.revokeObjectURL(url)
  }, [])

  const reset = useCallback(() => {
    abortInFlight()
    setBusy(false)
    setProgress(null)
    setCandidates([])
    setLiveCodes(new Set())
    setSelected(new Set())
    setLiveSelection(null)
    setAccount('normal')
    setIncludeFunds(false)
    setPreviewUrls(prev => {
      revokePreviews(prev)
      return []
    })
    setSourceFile('')
    setPasteOpen(false)
    setCodesText('')
    setNewGroupOpen(false)
    setNewGroupName('')
    setNewGroupColor(DEFAULT_WATCHLIST_GROUP_COLOR)
  }, [abortInFlight, revokePreviews])

  useEffect(() => {
    if (!open) {
      reset()
      return
    }
    // 从实盘分组页打开时交给实盘标签选中，避免同一分组既在标签又在 targetGroupIds 里。
    const target = groupId ? groups.find(g => g.id === groupId) : undefined
    const isLiveGroup = !!target && Object.values(LIVE_GROUP_BY_ACCOUNT).includes(target.name)
    setTargetGroupIds(groupId && !isLiveGroup ? [groupId] : [])
    if (isLiveGroup) setLiveSelection([target!.name])
  }, [open, groupId, reset])

  const defaultSelection = (list: WatchlistImportCandidate[]) => {
    const out = new Set<string>()
    for (const c of list) {
      if (c.symbol && eligibleFor(c, targetGroupIds)) out.add(c.symbol)
    }
    return out
  }

  /** 扩展来源把候选并入当前列表，不打开第二层弹窗；同时收起粘贴框。 */
  const addCandidates = (incoming: WatchlistImportCandidate[]) => {
    const merged = mergeImportCandidates([candidates, incoming])
    setCandidates(merged)
    setLiveCodes(prev => new Set([...prev, ...incoming.map(c => c.code)]))
    const incomingAccounts = [...new Set(incoming.flatMap(c => c.accounts ?? []))]
    if (incomingAccounts.length > 0 && !incomingAccounts.includes(activeAccount)) {
      setAccount(incomingAccounts[0])
    }
    setPasteOpen(false)
    setSelected(prev => {
      const next = new Set(prev)
      for (const c of merged) {
        if (c.symbol && eligibleFor(c, targetGroupIds)) next.add(c.symbol)
      }
      return next
    })
  }

  /** 粘贴代码时隐藏实盘候选（保留入口按钮）；再次点「从实盘导入」可重新拉取。 */
  const openPaste = () => {
    setPasteOpen(true)
    if (liveCodes.size === 0) return
    const remaining = candidates.filter(c => !liveCodes.has(c.code))
    setCandidates(remaining)
    setLiveCodes(new Set())
    setLiveSelection(null)
    const symbols = new Set(remaining.map(c => c.symbol).filter((s): s is string => !!s))
    setSelected(prev => new Set([...prev].filter(symbol => symbols.has(symbol))))
  }

  /** 只摘掉不再可选的已勾标的。 */
  const changeTargetGroups = (next: string[]) => {
    setTargetGroupIds(next)
    const eligibleNow = new Set<string>()
    for (const c of candidates) {
      const sym = c.symbol
      if (sym && eligibleFor(c, next)) eligibleNow.add(sym)
    }
    setSelected(prev => {
      let changed = false
      const kept = new Set<string>()
      for (const sym of prev) {
        if (eligibleNow.has(sym)) kept.add(sym)
        else changed = true
      }
      return changed ? kept : prev
    })
  }

  const stage = async (run: (signal: AbortSignal) => Promise<WatchlistImportResult>) => {
    abortInFlight()
    const controller = new AbortController()
    abortRef.current = controller
    const gen = genRef.current
    setBusy(true)
    try {
      const res = await run(controller.signal)
      if (gen !== genRef.current) return
      setCandidates(res.candidates)
      setLiveCodes(new Set())
      setSelected(defaultSelection(res.candidates))
      if (res.candidates.length > 0 && res.matched_count === 0) toast(NO_MATCH_MSG, 'error')
    } catch {
      /* 请求错误已由 request 封装弹出 */
    } finally {
      if (gen === genRef.current) setBusy(false)
    }
  }

  const runRecognizeQueue = async (files: File[]) => {
    const images = files.filter(isImageFile)
    const queue = images.slice(0, MAX_IMPORT_IMAGES)
    if (images.length > MAX_IMPORT_IMAGES) {
      toast(`一次最多识别 ${MAX_IMPORT_IMAGES} 张，已取前 ${MAX_IMPORT_IMAGES} 张`, 'error')
    }
    setPreviewUrls(prev => {
      revokePreviews(prev)
      return queue.map(f => URL.createObjectURL(f))
    })
    setSourceFile('')
    const controller = new AbortController()
    abortRef.current = controller
    const gen = genRef.current
    const merged: WatchlistImportCandidate[][] = []
    let failed = 0
    let lastError = ''
    setProgress({ done: 0, total: queue.length })
    setBusy(true)
    try {
      for (let i = 0; i < queue.length; i++) {
        try {
          const res = await api.watchlistImportImage(queue[i], controller.signal, true)
          merged.push(res.candidates)
        } catch (err) {
          if (gen !== genRef.current || controller.signal.aborted) return
          failed += 1
          lastError = err instanceof Error ? err.message : ''
        }
        setProgress({ done: i + 1, total: queue.length })
      }
      if (gen !== genRef.current) return
      const all = mergeImportCandidates(merged)
      setCandidates(all)
      setLiveCodes(new Set())
      setSelected(defaultSelection(all))
      if (all.length === 0) {
        toast(
          lastError
            || (failed > 0 ? '识别失败或未识别到股票代码' : '未识别到股票代码，请换更清晰的截图'),
          'error',
        )
      } else if (all.every(c => !c.matched)) {
        toast(NO_MATCH_MSG, 'error')
      } else if (failed > 0) {
        toast(`有 ${failed} 张识别失败，已合并其余结果`, 'error')
      }
    } finally {
      if (gen === genRef.current) {
        setBusy(false)
        setProgress(null)
      }
    }
  }

  const runCsvImport = async (file: File) => {
    setSourceFile(file.name)
    setPreviewUrls(prev => { revokePreviews(prev); return [] })
    await stage(signal => api.watchlistImportCsv(file, signal))
  }

  const runCodesParse = async () => {
    setSourceFile('')
    await stage(signal => api.watchlistImportCodes(codesText.trim(), signal))
  }

  const onSourcePick = async (list: FileList | File[] | null | undefined) => {
    if (!list || list.length === 0) return
    const files = Array.from(list)
    const images = files.filter(isImageFile)
    const csvs = files.filter(isCsvFile)
    if (csvs.length > 0) {
      if (csvs.length > 1 || images.length > 0) {
        toast('截图与 CSV 请分别导入', 'error')
        return
      }
      await runCsvImport(csvs[0])
      return
    }
    if (images.length > 0) {
      if (images.length < files.length) toast('已忽略非截图文件', 'error')
      await runRecognizeQueue(images)
      return
    }
    toast('请选择券商自选截图或 CSV / TXT 文件', 'error')
  }

  const runCodes = async () => {
    if (!codesText.trim()) {
      toast('请粘贴或输入股票代码', 'error')
      return
    }
    await runCodesParse()
  }

  const createGroup = async () => {
    const name = newGroupName.trim()
    if (!name) return
    setCreatingGroup(true)
    try {
      const data = await api.watchlistGroupCreate(name, newGroupColor)
      qc.setQueryData(QK.watchlistGroups, { groups: data.groups })
      changeTargetGroups(
        targetGroupIds.includes(data.group.id)
          ? targetGroupIds
          : [...targetGroupIds, data.group.id],
      )
      setNewGroupOpen(false)
      setNewGroupName('')
      setNewGroupColor(DEFAULT_WATCHLIST_GROUP_COLOR)
    } catch {
      /* 已由 request 弹出 */
    } finally {
      setCreatingGroup(false)
    }
  }

  const toggle = (symbol: string) => {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(symbol)) next.delete(symbol)
      else next.add(symbol)
      return next
    })
  }

  const toggleAll = (symbols: string[], allSelected: boolean) => {
    setSelected(prev => {
      const next = new Set(prev)
      for (const symbol of symbols) {
        if (allSelected) next.delete(symbol)
        else next.add(symbol)
      }
      return next
    })
  }

  const confirmAdd = async () => {
    // 过滤只影响展示，只导入可见且勾选的候选。
    const chosen = visibleCandidates
      .filter(c => c.symbol && selected.has(c.symbol))
      .map(c => c.group_names?.length
        ? { ...c, group_names: c.group_names.filter(name => selectedLiveGroups.includes(name)) }
        : c)
    if (chosen.length === 0) {
      toast('请至少选择一只股票', 'error')
      return
    }
    try {
      // 实盘候选走自带分组（缺失时创建）；其余候选走弹窗里选的目标分组。
      const { count, newCount, names } = await importer.run({
        chosen,
        membership,
        targetGroupIds,
        groups,
      })
      const groupNames = [
        ...targetGroupIds.map(id => groupNameById.get(id)).filter((n): n is string => !!n),
        ...names,
      ].join('、')
      toast(
        `已导入 ${count} 只${groupNames ? `到「${groupNames}」` : '自选'}（新增 ${newCount}）`,
        'success',
      )
      onClose()
    } catch {
      /* 已由 request 弹出 */
    }
  }

  if (!open) return null

  const progressLabel =
    progress && progress.total > 1
      ? `识别中 ${progress.done}/${progress.total}…`
      : progress
        ? '识别中…'
        : null

  return (
    <Modal
      onClose={onClose}
      labelledBy="watchlist-import-title"
      panelClassName="w-[92vw] max-w-lg max-h-[85vh] flex flex-col bg-surface border border-border rounded-card shadow-xl"
    >
      <div className="flex items-center justify-between px-4 py-3 border-b border-border shrink-0">
        <div>
          <h2 id="watchlist-import-title" className="text-sm font-semibold text-foreground">
            批量导入自选
          </h2>
          <p className="text-[11px] text-muted mt-0.5">
            截图 / CSV / TXT / 粘贴代码均支持，解析后按证券主数据匹配，可多选分组导入
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="h-8 w-8 inline-flex items-center justify-center rounded-btn text-secondary hover:bg-elevated"
          aria-label="关闭"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="px-4 py-3 overflow-y-auto flex-1 space-y-3">
        {busy && progressLabel && (
          <p className="text-[11px] text-muted">{progressLabel}</p>
        )}

        <div className="space-y-2">
          <Dropzone busy={busy} label={progressLabel ?? '解析中…'} onPick={(l) => void onSourcePick(l)} />
          <div className="flex items-center gap-2">
            <div className="min-w-0 flex-1">
              <ExtensionSlot name="watchlist.import.source" context={{ addCandidates }} />
            </div>
            <span className="shrink-0 text-[11px] text-muted">或</span>
            <button
              type="button"
              onClick={openPaste}
              aria-pressed={pasteOpen}
              className="min-w-0 flex-1 inline-flex items-center justify-center gap-1.5 rounded-btn border border-dashed border-border bg-elevated/40 px-3 py-2 text-xs text-secondary hover:bg-elevated/70"
            >
              <Keyboard className="h-3.5 w-3.5 text-accent" />
              粘贴证券代码
            </button>
          </div>
          {pasteOpen && (
            <div className="space-y-2 rounded-btn border border-border bg-elevated/40 p-2.5">
              <textarea
                autoFocus
                value={codesText}
                onChange={e => setCodesText(e.target.value)}
                onKeyDown={e => {
                  if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') void runCodes()
                }}
                placeholder={'示例：\n600519\n000001 平安银行\n515880 通信ETF国泰'}
                rows={4}
                className="w-full resize-y rounded-btn border border-border bg-surface px-3 py-2 text-xs text-foreground placeholder:text-muted focus:border-accent/50 focus:outline-none"
              />
              <div className="flex items-center justify-between">
                <span className="text-[11px] text-muted">空格 / 逗号 / 换行分隔，Ctrl/⌘+Enter 解析</span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => { setPasteOpen(false); setCodesText('') }}
                    className="h-7 px-2 rounded-btn text-[11px] text-secondary hover:bg-elevated"
                  >
                    收起
                  </button>
                  <button
                    type="button"
                    disabled={busy || !codesText.trim()}
                    onClick={() => void runCodes()}
                    className="h-7 px-3 rounded-btn text-xs inline-flex items-center gap-1.5 bg-accent text-white hover:bg-accent/90 disabled:opacity-40"
                  >
                    {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Keyboard className="h-3.5 w-3.5" />}
                    解析
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>

        {previewUrls.length > 0 && (
          <div className="flex gap-2 overflow-x-auto pb-1">
            {previewUrls.map((url, i) => (
              <div
                key={url}
                className="shrink-0 w-16 h-16 rounded-btn overflow-hidden border border-border bg-black/40"
              >
                <img src={url} alt={`预览 ${i + 1}`} className="w-full h-full object-contain" />
              </div>
            ))}
          </div>
        )}

        {sourceFile && (
          <div className="flex items-center gap-2 rounded-btn border border-border bg-elevated/40 px-3 py-2 text-xs text-secondary">
            <FileText className="h-3.5 w-3.5 shrink-0 text-accent" />
            <span className="truncate flex-1">{sourceFile}</span>
          </div>
        )}

        <WatchlistCandidateList
          candidates={visibleCandidates}
          membership={membership}
          groups={groups}
          targetGroupIds={targetGroupIds}
          selected={selected}
          onToggle={toggle}
          onToggleAll={toggleAll}
          accounts={liveAccounts.length > 1 ? liveAccounts : undefined}
          account={activeAccount}
          onAccountChange={setAccount}
          includeFunds={liveCandidates.length > 0 ? includeFunds : undefined}
          onIncludeFundsChange={liveCandidates.length > 0 ? setIncludeFunds : undefined}
          extra={!includeFunds && liveCandidates.some(c => c.is_fund)
            ? <span className="text-[11px] text-muted">
                已隐藏 {liveCandidates.filter(c => c.is_fund).length} 个基金/ETF（上方开关可重新纳入）
              </span>
            : undefined}
        />
      </div>

      <div className="px-4 py-3 border-t border-border shrink-0 space-y-2.5">
        <div className="space-y-1.5">
          <WatchlistGroupPicker
            groups={groups}
            targetGroupIds={targetGroupIds}
            onTargetGroupIdsChange={changeTargetGroups}
            liveGroups={pickerLiveGroups}
            selectedLiveGroups={selectedLiveGroups}
            onSelectedLiveGroupsChange={setLiveSelection}
            onCreateNew={newGroupOpen ? undefined : () => setNewGroupOpen(true)}
          />
          {newGroupOpen && (
            <div className="rounded-btn border border-border bg-elevated/40 p-2 space-y-2">
              <div className="flex items-center gap-1.5">
                <input
                  autoFocus
                  maxLength={24}
                  value={newGroupName}
                  onChange={e => setNewGroupName(e.target.value)}
                  onKeyDown={e => {
                    if (e.key === 'Enter') void createGroup()
                    if (e.key === 'Escape') { setNewGroupOpen(false); setNewGroupName(''); setNewGroupColor(DEFAULT_WATCHLIST_GROUP_COLOR) }
                  }}
                  placeholder="新分组名称，Enter 创建"
                  className="h-8 min-w-0 flex-1 rounded-btn border border-border bg-surface px-2 text-xs text-foreground placeholder:text-muted focus:border-accent/50 focus:outline-none"
                  aria-label="新分组名称"
                />
                <button
                  type="button"
                  onClick={() => void createGroup()}
                  disabled={creatingGroup || !newGroupName.trim()}
                  title="创建分组，并作为本次导入的目标分组"
                  className="h-8 shrink-0 px-3 rounded-btn text-xs inline-flex items-center gap-1.5 bg-accent text-white hover:bg-accent/90 disabled:opacity-40"
                >
                  {creatingGroup ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
                  创建
                </button>
              </div>
              <div className="flex items-center gap-2 pl-1">
                <span className="text-[11px] text-secondary shrink-0">颜色</span>
                <div className="flex flex-wrap items-center gap-1.5">
                  {WATCHLIST_GROUP_COLORS.map(option => {
                    const active = option.id === newGroupColor
                    return (
                      <button
                        key={option.id}
                        type="button"
                        onClick={() => setNewGroupColor(option.id)}
                        aria-pressed={active}
                        aria-label={`颜色 ${option.label}`}
                        title={option.label}
                        className={`h-4 w-4 rounded-full transition-transform ${option.dot} ${active ? `ring-2 ${option.ring} scale-110` : 'hover:scale-110'}`}
                      />
                    )
                  })}
                </div>
              </div>
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="h-8 px-3 rounded-btn text-xs text-secondary hover:bg-elevated"
          >
            取消
          </button>
          <button
            type="button"
            disabled={visibleSelected === 0 || importer.isPending || busy}
            onClick={() => void confirmAdd()}
            className="h-8 px-3 rounded-btn text-xs inline-flex items-center gap-1.5 bg-accent text-white hover:bg-accent/90 disabled:opacity-40"
          >
            {importer.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Upload className="h-3.5 w-3.5" />
            )}
            导入所选 ({visibleSelected})
          </button>
        </div>
      </div>
    </Modal>
  )
}

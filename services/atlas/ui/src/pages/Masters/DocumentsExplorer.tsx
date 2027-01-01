import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Box, Breadcrumbs, Button, Drawer, FormControlLabel, IconButton, InputAdornment, Link,
  MenuItem, Paper, Skeleton, Snackbar, Stack, Switch, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography,
  useMediaQuery, useTheme,
} from '@mui/material';
import GridViewIcon from '@mui/icons-material/GridView';
import SpaceDashboardOutlinedIcon from '@mui/icons-material/SpaceDashboardOutlined';
import ViewListIcon from '@mui/icons-material/ViewList';
import ViewColumnIcon from '@mui/icons-material/ViewColumn';
import ViewCarouselIcon from '@mui/icons-material/ViewCarousel';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import KeyboardArrowLeftIcon from '@mui/icons-material/KeyboardArrowLeft';
import KeyboardArrowRightIcon from '@mui/icons-material/KeyboardArrowRight';
import SearchIcon from '@mui/icons-material/Search';
import CloseIcon from '@mui/icons-material/Close';
import FolderIcon from '@mui/icons-material/Folder';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import DownloadIcon from '@mui/icons-material/Download';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import { useQuery } from '@tanstack/react-query';
import { FolderEntries } from './DocumentsEntries';
import {
  countedRecords, documentsService, explorerService, needsReview,
  type ExplorerCompany, type ExplorerFile, type FolderRecord, type Preview,
} from '../../services/documentsService';
import { TOP, buildTree, countTree, keyOf, rowName, within, type FolderNode } from '../../services/folderTree';
import DataRegisterDialog from '../Deals/DataRegisterDialog';
import Company360Dialog from '../../components/panorama/Company360Dialog';
import TrackChangesIcon from '@mui/icons-material/TrackChanges';
import { PreviewPane } from '../../components/documents/FileView';
import { CameLocked, LockedFile } from '../../components/documents/LockedFile';
import { DownloadSizeDialog } from '../../components/documents/DownloadSize';
import { BoardView } from './DocumentsBoard';
import { tokens } from '../../theme';

/**
 * Masters → Documents: every company's Data Register as a file explorer.
 *
 * Left, the companies that hold documents (newest activity first, filterable, with how
 * many wait for review). Middle, the company's folders (Customer Provided Info, Evam
 * Intelligence, Evam Workings — release 414) as tiles, each opening to its own folders and
 * files. Right, a preview: PDFs, images and text open in place; other files download.
 * The search box above looks through every company's files at once. What each person
 * sees is the register's rule — all companies, or only their own.
 */

/** Where a file is, as words: "Business Data › FY26 › Operational Data › Bank Statements". */
const whereOf = (f: ExplorerFile) => (f.path.length > 2 ? f.path.slice(1) : f.path).join(' › ');
const rowTitle = (f: ExplorerFile) => rowName(f.row);

const day = (iso?: string | null) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
};
const size = (n: number) => (!n ? '' : n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`);
const monthName = (ym: string) => {
  const [y, m] = ym.split('-').map(Number);
  return new Date(y, (m || 1) - 1, 1).toLocaleString('en-IN', { month: 'short', year: 'numeric' });
};
const periodText = (p?: { from: string; to: string }) =>
  !p ? '' : p.from === p.to ? monthName(p.from) : `${monthName(p.from)} – ${monthName(p.to)}`;

function FileBadge({ name, px = 30 }: { name: string; px?: number }) {
  const ext = (name.split('.').pop() || '').toLowerCase();
  const [label, color] = ext === 'pdf' ? ['PDF', '#D93025']
    : ['xls', 'xlsx', 'xlsm', 'csv'].includes(ext) ? ['X', '#1D7044']
      : ['doc', 'docx'].includes(ext) ? ['W', '#2B579A']
        : ['ppt', 'pptx'].includes(ext) ? ['P', '#C4501F']
          : ['png', 'jpg', 'jpeg', 'gif', 'webp', 'heic', 'tif', 'tiff'].includes(ext) ? ['IMG', '#7A4FC4']
            : ['zip', 'rar', '7z'].includes(ext) ? ['ZIP', tokens.am] : ['FILE', tokens.muted];
  return (
    <Box aria-hidden sx={{ width: px, height: px, borderRadius: px > 40 ? 2 : 1, flexShrink: 0, display: 'flex', alignItems: 'center',
      justifyContent: 'center', bgcolor: color, color: '#fff', fontWeight: 800,
      fontSize: (label.length > 2 ? 8.5 : 12) * (px / 30) }}>{label}</Box>
  );
}

function Status({ f }: { f: ExplorerFile }) {
  const e = f.entry;
  const [label, fg, bg] = e.locked ? ['Locked · needs a password', '#8A5D0F', '#FBEFD5']
    : e.status === 'Verified' ? ['Accepted', tokens.ok, tokens.okBg]
    : e.review === 'team-drive' ? ['On file · team Drive', tokens.ink, tokens.paper]
      : e.review === 'placed' ? [e.placedBy?.startsWith('moved by') ? 'On file · moved here' : 'On file · placed by PRISM', tokens.ink, tokens.paper]
        : needsReview(e) ? ['Needs review', '#8A5D0F', '#FBEFD5'] : ['On file', tokens.ink, tokens.paper];
  return (
    <Box component="span" title={e.placedBy ? `Placed by ${e.placedBy}` : undefined}
      sx={{ display: 'inline-block', px: 1, py: 0.25, borderRadius: 1.2, fontSize: 11.5, fontWeight: 600, color: fg, bgcolor: bg, whiteSpace: 'nowrap' }}>
      {label}
    </Box>
  );
}

function sourceOf(f: ExplorerFile): string {
  const kinds = new Set((f.entry.sources || []).map((s) => s.kind));
  if (kinds.has('email') && kinds.has('drive')) return 'E-mail + Drive';
  if (kinds.has('email')) return 'E-mail';
  if (kinds.has('drive')) return 'Drive';
  return f.slot.includes('x_') ? 'Found by PRISM' : 'Uploaded';
}

type SortKey = 'date' | 'name' | 'size';

/** One list of files: the folder's, or the search's (with the company shown). */
function FileTable({ files, withCompany, withFolder, onOpen, onDownload }: {
  files: ExplorerFile[]; withCompany?: boolean; withFolder?: boolean;
  onOpen: (f: ExplorerFile) => void; onDownload: (f: ExplorerFile) => void;
}) {
  const [sort, setSort] = useState<SortKey>('date');
  const sorted = useMemo(() => [...files].sort((a, b) =>
    sort === 'name' ? a.entry.name.localeCompare(b.entry.name)
      : sort === 'size' ? b.entry.size - a.entry.size
        : b.uploadedAt.localeCompare(a.uploadedAt)), [files, sort]);
  const cols = withCompany ? 'minmax(0,2.2fr) minmax(0,1.4fr) minmax(0,1.4fr) 110px 150px 96px 40px'
    : 'minmax(0,2.4fr) minmax(0,1.5fr) 130px 110px 150px 96px 40px';
  const head = (label: string, k?: SortKey) => (
    <Typography component={k ? 'button' : 'span'} onClick={k ? () => setSort(k) : undefined}
      sx={{ all: 'unset', cursor: k ? 'pointer' : 'default', fontSize: 11.5, fontWeight: 700, color: sort === k ? tokens.teal : tokens.muted,
        textTransform: 'uppercase', letterSpacing: '.04em' }}>
      {label}{sort === k ? ' ↓' : ''}
    </Typography>
  );
  return (
    <Paper variant="outlined" sx={{ borderRadius: 2, overflow: 'hidden' }}>
      <Box sx={{ display: { xs: 'none', md: 'grid' }, gridTemplateColumns: cols, gap: 1.5, px: 1.5, py: 1, bgcolor: tokens.paper, alignItems: 'center' }}>
        {head('Name', 'name')}
        {withCompany ? head('Company') : withFolder ? head('Folder') : head('Checklist row')}
        {withCompany ? head('Folder') : head('Period')}
        {head('Source')}
        {head('Status')}
        {head('Added', 'date')}
        <span />
      </Box>
      {sorted.map((f) => (
        <Box key={f.id} role="button" tabIndex={0} onClick={() => onOpen(f)}
          onKeyDown={(e) => { if (e.key === 'Enter') onOpen(f); }}
          sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 40px', md: cols }, gap: 1.5, px: 1.5, py: 1, alignItems: 'center',
            borderTop: `1px solid ${tokens.line}`, cursor: 'pointer', '&:hover, &:focus-visible': { bgcolor: '#F0F7F6', outline: 'none' } }}>
          <Stack direction="row" spacing={1.2} alignItems="center" sx={{ minWidth: 0 }}>
            <FileBadge name={f.entry.name} />
            <Box sx={{ minWidth: 0 }}>
              <Typography noWrap sx={{ fontSize: 13.5, fontWeight: 600 }} title={f.entry.name}>{f.entry.name}</Typography>
              <Typography noWrap sx={{ fontSize: 11.5, color: tokens.muted }}>
                {[size(f.entry.size), withCompany ? rowTitle(f) : '', f.entry.period ? periodText(f.entry.period) : '',
                  f.entry.cameAs ? `came as ${f.entry.cameAs}` : ''].filter(Boolean).join(' · ')}
              </Typography>
            </Box>
          </Stack>
          <Typography noWrap sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>
            {withCompany ? <><b>{f.company}</b> <span style={{ color: tokens.muted }}>{f.companyCode}</span></>
              : withFolder ? <span title={whereOf(f)}>{whereOf(f)}</span>
                : rowTitle(f) || <span style={{ color: tokens.muted }}>In the folder</span>}
          </Typography>
          <Typography noWrap sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>
            {withCompany ? <span title={whereOf(f)}>{whereOf(f)}</span> : periodText(f.entry.period) || <span style={{ color: tokens.muted }}>—</span>}
          </Typography>
          <Typography noWrap sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>{sourceOf(f)}</Typography>
          <Box sx={{ display: { xs: 'none', md: 'block' } }}><Status f={f} /></Box>
          <Typography noWrap sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>{day(f.uploadedAt)}</Typography>
          <Tooltip title="Download">
            <IconButton size="small" aria-label={`Download ${f.entry.name}`} onClick={(e) => { e.stopPropagation(); onDownload(f); }}>
              <DownloadIcon fontSize="small" />
            </IconButton>
          </Tooltip>
        </Box>
      ))}
    </Paper>
  );
}

/** A file's bytes as a page-local URL while it is shown (revoked when it is not). */
function usePreview(file: ExplorerFile | null) {
  const [pv, setPv] = useState<Preview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    let alive = true;
    let url = '';
    setPv(null); setErr(null); setLoading(false);
    if (!file) return undefined;
    setLoading(true);
    void explorerService.preview(file).then((r) => {
      if (!alive) { if (r.preview) URL.revokeObjectURL(r.preview.url); return; }
      setLoading(false);
      if (r.ok && r.preview) { url = r.preview.url; setPv(r.preview); } else setErr(r.error || 'The file could not be opened.');
    });
    return () => { alive = false; if (url) URL.revokeObjectURL(url); };
  }, [file]);
  return { pv, err, loading };
}

/** The file itself, as large as the box allows: PDF, image, text, or an Office file's
 *  reading view (release 411); otherwise a download. */
function PreviewBody({ file, pv, err, loading, onDownload, minHeight = 480 }: {
  file: ExplorerFile; pv: Preview | null; err: string | null; loading: boolean; onDownload: (f: ExplorerFile) => void; minHeight?: number;
}) {
  return <PreviewPane name={file.entry.name} pv={pv} err={err} loading={loading} onDownload={() => onDownload(file)} minHeight={minHeight} />;
}

/** The preview pane: the file in place where the browser can show it, its details beside. */
function PreviewDrawer({ file, onClose, onDownload, onOpenRegister, onChanged, onSmaller, at, of, onStep }: {
  file: ExplorerFile | null; onClose: () => void; onDownload: (f: ExplorerFile) => void; onOpenRegister: (f: ExplorerFile) => void;
  onChanged: () => void; onSmaller: (f: ExplorerFile) => void;
  /** Where the file is in the list it was opened from (0-based), how long that list is,
   *  and a step to the one before or after — also on the ← and → keys. */
  at?: number; of?: number; onStep?: (by: number) => void;
}) {
  const { pv, err, loading } = usePreview(file);
  const canStep = !!onStep && (of || 0) > 1 && at !== undefined && at >= 0;
  useEffect(() => {
    if (!file || !canStep) return undefined;
    const onKey = (ev: KeyboardEvent) => {
      const t = ev.target as HTMLElement | null;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
      if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
      if (ev.key === 'ArrowLeft' && at! > 0) { ev.preventDefault(); onStep!(-1); }
      if (ev.key === 'ArrowRight' && at! < of! - 1) { ev.preventDefault(); onStep!(1); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [file, canStep, at, of, onStep]);
  const [nameBusy, setNameBusy] = useState(false);
  const [nameErr, setNameErr] = useState<string | null>(null);
  const restoreName = async () => {
    if (!file?.id) return;
    setNameBusy(true); setNameErr(null);
    const r = await documentsService.restoreName(file.id);
    setNameBusy(false);
    if (!r.ok) { setNameErr(r.error || 'The name could not be put back.'); return; }
    onChanged(); onClose();
  };
  const e = file?.entry;
  const sources = (e?.sources || []).filter((s) => s.kind === 'email' || s.kind === 'drive');
  return (
    <Drawer anchor="right" open={!!file} onClose={onClose}
      PaperProps={{ sx: { width: { xs: '100vw', md: 'min(1100px, 78vw)' } } }}>
      {file && e && (
        <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
          <Stack direction="row" spacing={1.2} alignItems="center" sx={{ px: 2, py: 1.25, borderBottom: `1px solid ${tokens.line}` }}>
            <FileBadge name={e.name} />
            <Box sx={{ minWidth: 0, flex: 1 }}>
              <Typography noWrap sx={{ fontSize: 15, fontWeight: 700 }} title={e.name}>{e.name}</Typography>
              <Typography noWrap sx={{ fontSize: 12, color: tokens.muted }}>
                {[file.company, whereOf(file), rowTitle(file)].filter(Boolean).join(' › ')}
              </Typography>
            </Box>
            {canStep && (
              <Stack direction="row" alignItems="center" sx={{ flexShrink: 0 }}>
                <Tooltip title="Previous file (←)"><span>
                  <IconButton size="small" aria-label="Previous file" disabled={at! <= 0} onClick={() => onStep!(-1)}><KeyboardArrowLeftIcon /></IconButton>
                </span></Tooltip>
                <Typography aria-live="polite" sx={{ fontSize: 12, color: tokens.muted, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }}>
                  {at! + 1} of {of}
                </Typography>
                <Tooltip title="Next file (→)"><span>
                  <IconButton size="small" aria-label="Next file" disabled={at! >= of! - 1} onClick={() => onStep!(1)}><KeyboardArrowRightIcon /></IconButton>
                </span></Tooltip>
              </Stack>
            )}
            <Button size="small" variant="contained" startIcon={<DownloadIcon />} onClick={() => onDownload(file)}>Download</Button>
            <Tooltip describeChild title="A smaller copy, to send where files must be under a size">
              <Button size="small" onClick={() => onSmaller(file)}>Smaller…</Button>
            </Tooltip>
            {pv && pv.kind !== 'none' && (
              <Button size="small" startIcon={<OpenInNewIcon />} href={pv.url} target="_blank" rel="noreferrer">New tab</Button>
            )}
            <IconButton aria-label="Close preview" onClick={onClose}><CloseIcon /></IconButton>
          </Stack>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 280px' }, flex: 1, minHeight: 0 }}>
            <Box sx={{ bgcolor: '#E9ECEE', minHeight: 320, display: 'flex', alignItems: 'stretch', justifyContent: 'center', overflow: 'auto' }}>
              <PreviewBody file={file} pv={pv} err={err} loading={loading} onDownload={onDownload} />
            </Box>
            <Box sx={{ p: 2, borderLeft: { md: `1px solid ${tokens.line}` }, overflow: 'auto' }}>
              <Stack spacing={1.25}>
                <Box><Status f={file} /></Box>
                {e.locked && file.id && <LockedFile docId={file.id} kind={e.locked} onUnlocked={() => { onChanged(); onClose(); }} />}
                {e.unlockedHow && <CameLocked how={e.unlockedHow} />}
                {e.keptAsZip && !e.locked && (
                  <Box sx={{ p: 1, borderRadius: 1.5, bgcolor: '#FBF4E3', border: '1px solid #E8D9A8' }}>
                    <Typography sx={{ fontSize: 12.5 }}>
                      {e.size && e.size <= 22
                        ? <><b>This zip is empty</b> — there are no files inside it, so there was nothing to file. Remove
                          it from the company's Data Register.</>
                        : <><b>PRISM kept this zip as it came</b> ({zipWhy(e.keptAsZip)}). Open it yourself and upload
                          what is inside, or remove it from the company's Data Register.</>}
                    </Typography>
                  </Box>
                )}
                {e.cameAs && (
                  <Box sx={{ p: 1, borderRadius: 1.5, bgcolor: '#F0F8F6', border: `1px solid ${tokens.line}` }}>
                    <Typography sx={{ fontSize: 12.5 }}>
                      PRISM named this file from {e.namedFrom || 'its content'}. It came as <b style={{ overflowWrap: 'anywhere' }}>{e.cameAs}</b>.
                    </Typography>
                    <Button size="small" sx={{ mt: 0.5, px: 0 }} disabled={nameBusy} onClick={() => void restoreName()}>
                      {nameBusy ? 'Putting it back…' : 'Use the name it came with'}
                    </Button>
                    {nameErr && <Typography sx={{ fontSize: 12, color: tokens.bad }}>{nameErr}</Typography>}
                  </Box>
                )}
                {[['Folder', whereOf(file)], ['Checklist row', rowTitle(file) || 'In the folder (no row)'],
                  ['Period', periodText(e.period) || '—'], ['Size', size(e.size) || '—'], ['Added', day(file.uploadedAt)],
                  ['By', e.by || '—'], ...(e.placedBy ? [['Placed by PRISM', e.placedBy]] : [])].map(([k, v]) => (
                  <Box key={k}>
                    <Typography sx={{ fontSize: 10.5, fontWeight: 700, letterSpacing: '.05em', textTransform: 'uppercase', color: tokens.muted }}>{k}</Typography>
                    <Typography sx={{ fontSize: 13 }}>{v}</Typography>
                  </Box>
                ))}
                {sources.length > 0 && (
                  <Box>
                    <Typography sx={{ fontSize: 10.5, fontWeight: 700, letterSpacing: '.05em', textTransform: 'uppercase', color: tokens.muted }}>Where it came from</Typography>
                    {sources.map((s, i) => (
                      <Typography key={i} sx={{ fontSize: 12.5 }}>
                        {s.kind === 'drive' ? 'Drive' : 'E-mail'}{s.account ? ` · ${s.account}` : ''}
                        {s.link ? <> · <Link href={s.link} target="_blank" rel="noreferrer">open</Link></> : null}
                        {s.label ? <span style={{ color: tokens.muted }}> · {s.label}</span> : null}
                      </Typography>
                    ))}
                  </Box>
                )}
                <Button size="small" variant="outlined" startIcon={<FolderOpenIcon />} onClick={() => onOpenRegister(file)}>
                  Open the company's Data Register
                </Button>
              </Stack>
            </Box>
          </Box>
        </Box>
      )}
    </Drawer>
  );
}

/* ------------------------------------------------------------------ views (Dec 2026)
 * Like a desktop file manager: Icons, List (folders open in place), Columns (folders ›
 * files › the file) and Gallery (one file large, the rest in a strip). The choice is
 * remembered on this browser. */
type View = 'board' | 'icons' | 'list' | 'columns' | 'gallery';
// Overview (the whole Data Register on one screen, release 419) is what a company opens on
// until a person chooses another view; the key is new so that everyone sees it once.
const VIEW_KEY = 'prism.explorer.view.2';
const readView = (): View => {
  try { const v = localStorage.getItem(VIEW_KEY); return v === 'icons' || v === 'list' || v === 'columns' || v === 'gallery' ? v : 'board'; }
  catch { return 'board'; }
};
type Tile = { k: string; t: string };
type Counts = Record<string, { n: number; review: number }>;
const newestFirst = (a: ExplorerFile, b: ExplorerFile) => b.uploadedAt.localeCompare(a.uploadedAt);
const folderColor = (k: string, empty: boolean) => (empty ? tokens.muted : within(k, TOP.unsorted) ? tokens.am : '#E0A82E');

function ViewSwitch({ view, onChange, columns = true, board = true }: {
  view: View; onChange: (v: View) => void; columns?: boolean; board?: boolean }) {
  const opts: [View, string, JSX.Element][] = [
    ...(board ? [['board', 'Overview', <SpaceDashboardOutlinedIcon fontSize="small" />] as [View, string, JSX.Element]] : []),
    ['icons', 'Icons', <GridViewIcon fontSize="small" />], ['list', 'List', <ViewListIcon fontSize="small" />],
    ...(columns ? [['columns', 'Columns', <ViewColumnIcon fontSize="small" />] as [View, string, JSX.Element]] : []),
    ['gallery', 'Gallery', <ViewCarouselIcon fontSize="small" />]];
  return (
    <ToggleButtonGroup size="small" exclusive value={view} aria-label="View"
      // Overview pressed while it is already the view (a search is showing) still goes to it.
      onChange={(_, v) => { if (v) onChange(v); else if (view === 'board') onChange('board'); }}>
      {opts.map(([v, label, icon]) => (
        <Tooltip key={v} title={`${label} view`}><ToggleButton value={v} aria-label={`${label} view`} sx={{ px: 1.1, py: 0.5 }}>{icon}</ToggleButton></Tooltip>
      ))}
    </ToggleButtonGroup>
  );
}

const tileSx = { p: 1.25, borderRadius: 2, textAlign: 'center' as const, cursor: 'pointer', border: '1px solid transparent',
  '&:hover, &:focus-visible': { bgcolor: '#F0F7F6', borderColor: tokens.line, outline: 'none' } };

/** Icons: big folders at the top of a company, big file icons inside a folder. */
function IconsView({ tiles, counts, files, withCompany, onFolder, onOpen }: {
  tiles?: Tile[]; counts?: Counts; files?: ExplorerFile[]; withCompany?: boolean; onFolder?: (k: string) => void; onOpen: (f: ExplorerFile) => void;
}) {
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(132px, 1fr))', gap: 1 }}>
      {tiles?.map((t) => {
        const x = counts?.[t.k]; const empty = !x?.n;
        return (
          <Box key={t.k} role="button" tabIndex={empty ? -1 : 0} aria-disabled={empty}
            onClick={() => { if (!empty) onFolder?.(t.k); }} onKeyDown={(e) => { if (e.key === 'Enter' && !empty) onFolder?.(t.k); }}
            sx={{ ...tileSx, opacity: empty ? 0.45 : 1, cursor: empty ? 'default' : 'pointer' }}>
            <FolderIcon sx={{ fontSize: 64, color: folderColor(t.k, empty) }} />
            <Typography sx={{ fontSize: 12.5, fontWeight: 600, lineHeight: 1.25 }}>{t.t}</Typography>
            <Typography sx={{ fontSize: 11, color: tokens.muted }}>
              {empty ? 'Empty' : `${x.n} file${x.n === 1 ? '' : 's'}`}
              {x?.review ? <span style={{ color: '#8A5D0F', fontWeight: 700 }}> · {x.review} to review</span> : null}
            </Typography>
          </Box>
        );
      })}
      {files?.map((f) => (
        <Box key={f.id} role="button" tabIndex={0} onClick={() => onOpen(f)} onKeyDown={(e) => { if (e.key === 'Enter') onOpen(f); }}
          title={f.entry.name} sx={tileSx}>
          <Box sx={{ display: 'flex', justifyContent: 'center', position: 'relative', mb: 0.75 }}>
            <FileBadge name={f.entry.name} px={56} />
            {needsReview(f.entry) && <Box title="Needs review" sx={{ position: 'absolute', top: -2, right: 'calc(50% - 34px)', width: 10, height: 10,
              borderRadius: '50%', bgcolor: '#E0A82E', border: '2px solid #fff' }} />}
          </Box>
          <Typography sx={{ fontSize: 12, fontWeight: 600, lineHeight: 1.25, overflowWrap: 'anywhere',
            display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{f.entry.name}</Typography>
          <Typography noWrap sx={{ fontSize: 11, color: tokens.muted }}>
            {withCompany ? f.company : [size(f.entry.size), day(f.uploadedAt)].filter(Boolean).join(' · ')}
          </Typography>
        </Box>
      ))}
    </Box>
  );
}

const LIST_COLS = 'minmax(0,2.6fr) minmax(0,1.5fr) 90px 120px 150px 40px';

/** List: every folder as a row that opens in place — its folders, then its files. */
function TreeView({ roots, counts, files, onOpen, onDownload }: {
  roots: FolderNode[]; counts: Counts; files: ExplorerFile[]; onOpen: (f: ExplorerFile) => void; onDownload: (f: ExplorerFile) => void;
}) {
  const [openK, setOpenK] = useState<Set<string>>(new Set(roots.map((r) => r.key)));
  const toggle = (k: string) => setOpenK((o) => { const n = new Set(o); if (n.has(k)) n.delete(k); else n.add(k); return n; });
  const head = (t: string) => <Typography sx={{ fontSize: 11.5, fontWeight: 700, color: tokens.muted, textTransform: 'uppercase', letterSpacing: '.04em' }}>{t}</Typography>;
  const folderRow = (t: FolderNode, depth: number): JSX.Element => {
    const x = counts[t.key]; const empty = !x?.n; const isOpen = openK.has(t.key) && !empty;
    const inside = isOpen ? files.filter((f) => f.at === t.key).sort(newestFirst) : [];
    return (
      <Box key={t.key}>
        <Box role="button" tabIndex={empty ? -1 : 0} aria-expanded={isOpen} onClick={() => { if (!empty) toggle(t.key); }}
          onKeyDown={(e) => { if (e.key === 'Enter' && !empty) toggle(t.key); }}
          sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: LIST_COLS }, gap: 1.5, pl: 1.5 + depth * 2.5, pr: 1.5, py: 0.75, alignItems: 'center',
            borderTop: `1px solid ${tokens.line}`, cursor: empty ? 'default' : 'pointer', opacity: empty ? 0.5 : 1,
            bgcolor: isOpen && !depth ? '#E3F2EE' : 'transparent', '&:hover': empty ? {} : { bgcolor: isOpen && !depth ? '#E3F2EE' : '#F0F7F6' } }}>
          <Stack direction="row" spacing={0.5} alignItems="center" sx={{ minWidth: 0 }}>
            {empty ? <Box sx={{ width: 20 }} /> : isOpen ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" />}
            <FolderIcon sx={{ color: folderColor(t.key, empty) }} />
            <Typography noWrap sx={{ fontSize: 13.5, fontWeight: depth ? 500 : 700 }}>{t.title}</Typography>
          </Stack>
          <Typography sx={{ fontSize: 12.5, color: tokens.muted, display: { xs: 'none', md: 'block' } }}>
            {empty ? 'Empty' : `${x.n} file${x.n === 1 ? '' : 's'}`}
          </Typography>
          <span /><span />
          <Typography sx={{ fontSize: 12, color: '#8A5D0F', fontWeight: 700, display: { xs: 'none', md: 'block' } }}>{x?.review ? `${x.review} to review` : ''}</Typography>
          <span />
        </Box>
        {isOpen && t.children.filter((ch) => counts[ch.key]?.n).map((ch) => folderRow(ch, depth + 1))}
        {inside.map((f) => (
          <Box key={f.id} role="button" tabIndex={0} onClick={() => onOpen(f)} onKeyDown={(e) => { if (e.key === 'Enter') onOpen(f); }}
            sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 40px', md: LIST_COLS }, gap: 1.5, pl: 5 + (depth + 1) * 2.5, pr: 1.5, py: 0.6, alignItems: 'center',
              borderTop: `1px solid ${tokens.line}`, cursor: 'pointer', '&:hover, &:focus-visible': { bgcolor: '#F0F7F6', outline: 'none' } }}>
            <Stack direction="row" spacing={1} alignItems="center" sx={{ minWidth: 0 }}>
              <FileBadge name={f.entry.name} px={22} />
              <Typography noWrap sx={{ fontSize: 13 }} title={f.entry.name}>{f.entry.name}</Typography>
            </Stack>
            <Typography noWrap sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>
              {rowTitle(f) || <span style={{ color: tokens.muted }}>In the folder</span>}
            </Typography>
            <Typography sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>{size(f.entry.size)}</Typography>
            <Typography sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>{day(f.uploadedAt)}</Typography>
            <Box sx={{ display: { xs: 'none', md: 'block' } }}><Status f={f} /></Box>
            <IconButton size="small" aria-label={`Download ${f.entry.name}`} onClick={(e) => { e.stopPropagation(); onDownload(f); }}>
              <DownloadIcon fontSize="small" />
            </IconButton>
          </Box>
        ))}
      </Box>
    );
  };
  return (
    <Paper variant="outlined" sx={{ borderRadius: 2, overflow: 'hidden' }}>
      <Box sx={{ display: { xs: 'none', md: 'grid' }, gridTemplateColumns: LIST_COLS, gap: 1.5, px: 1.5, py: 1, bgcolor: tokens.paper }}>
        {head('Name')}{head('Checklist row')}{head('Size')}{head('Added')}{head('Status')}<span />
      </Box>
      {roots.map((t) => folderRow(t, 0))}
    </Paper>
  );
}

/** Columns: folders › the folder's files › the file (a preview and its details). */
function ColumnsView({ roots, counts, files, folder, onFolder, onOpen, onDownload }: {
  roots: FolderNode[]; counts: Counts; files: ExplorerFile[]; folder: string | null; onFolder: (k: string) => void;
  onOpen: (f: ExplorerFile) => void; onDownload: (f: ExplorerFile) => void;
}) {
  const [sel, setSel] = useState<ExplorerFile | null>(null);
  useEffect(() => { setSel(null); }, [folder]);
  const inside = useMemo(() => (folder ? files.filter((f) => within(f.at, folder)).sort(newestFirst) : []), [files, folder]);
  // every folder that holds something, indented under its own (the three top folders always)
  const tiles = useMemo(() => {
    const out: (Tile & { depth: number })[] = [];
    const visit = (n: FolderNode, depth: number) => {
      if (depth && !counts[n.key]?.n) return;
      out.push({ k: n.key, t: n.title, depth });
      n.children.forEach((ch) => visit(ch, depth + 1));
    };
    roots.forEach((r) => visit(r, 0));
    return out;
  }, [roots, counts]);
  const { pv, err, loading } = usePreview(sel);
  const item = (on: boolean) => ({ display: 'flex', alignItems: 'center', gap: 1, px: 1.25, py: 0.75, cursor: 'pointer',
    bgcolor: on ? tokens.teal : 'transparent', color: on ? '#fff' : tokens.ink, '&:hover': { bgcolor: on ? tokens.teal : '#F0F7F6' } });
  const col = { borderRight: `1px solid ${tokens.line}`, overflow: 'auto', minWidth: 0 };
  return (
    <Paper variant="outlined" sx={{ borderRadius: 2, overflow: 'hidden', display: 'grid',
      gridTemplateColumns: 'minmax(200px,0.9fr) minmax(240px,1.1fr) minmax(280px,1.3fr)', height: 'min(640px, calc(100vh - 260px))' }}>
      <Box sx={col}>
        {tiles.map((t) => {
          const x = counts[t.k]; const empty = !x?.n; const on = folder === t.k;
          return (
            <Box key={t.k} role="button" tabIndex={empty ? -1 : 0} onClick={() => { if (!empty) onFolder(t.k); }}
              onKeyDown={(e) => { if (e.key === 'Enter' && !empty) onFolder(t.k); }}
              sx={{ ...item(on), pl: 1.25 + t.depth * 1.75, opacity: empty ? 0.45 : 1, cursor: empty ? 'default' : 'pointer' }}>
              <FolderIcon fontSize="small" sx={{ color: on ? '#fff' : folderColor(t.k, empty) }} />
              <Typography noWrap sx={{ fontSize: 13, flex: 1, fontWeight: t.depth ? 400 : 700 }} title={t.t}>{t.t}</Typography>
              <Typography sx={{ fontSize: 11.5, opacity: 0.8 }}>{x?.n || ''}</Typography>
              {!empty && <ChevronRightIcon fontSize="small" sx={{ opacity: 0.7 }} />}
            </Box>
          );
        })}
      </Box>
      <Box sx={col}>
        {!folder && <Typography sx={{ p: 2, fontSize: 13, color: tokens.muted }}>Choose a folder.</Typography>}
        {inside.map((f) => {
          const on = sel?.id === f.id;
          return (
            <Box key={f.id} role="button" tabIndex={0} onClick={() => setSel(f)} onDoubleClick={() => onOpen(f)}
              onKeyDown={(e) => { if (e.key === 'Enter') onOpen(f); }} sx={item(on)}>
              <FileBadge name={f.entry.name} px={22} />
              <Typography noWrap sx={{ fontSize: 13, flex: 1 }} title={f.entry.name}>{f.entry.name}</Typography>
            </Box>
          );
        })}
      </Box>
      <Box sx={{ overflow: 'auto', display: 'flex', flexDirection: 'column' }}>
        {!sel ? <Typography sx={{ p: 2, fontSize: 13, color: tokens.muted }}>{folder ? 'Choose a file to see it here.' : ''}</Typography> : (
          <>
            <Box sx={{ bgcolor: '#E9ECEE', height: 300, flexShrink: 0, display: 'flex', alignItems: 'stretch', justifyContent: 'center', overflow: 'hidden' }}>
              <PreviewBody file={sel} pv={pv} err={err} loading={loading} onDownload={onDownload} minHeight={300} />
            </Box>
            <Box sx={{ p: 1.5 }}>
              <Typography sx={{ fontSize: 14, fontWeight: 700, overflowWrap: 'anywhere' }}>{sel.entry.name}</Typography>
              <Box sx={{ my: 0.75 }}><Status f={sel} /></Box>
              {[['Folder', whereOf(sel)], ['Checklist row', rowTitle(sel) || 'In the folder'], ['Period', periodText(sel.entry.period) || '—'],
                ['Size', size(sel.entry.size) || '—'], ['Added', day(sel.uploadedAt)], ['Source', sourceOf(sel)], ['By', sel.entry.by || '—'],
                ...(sel.entry.cameAs ? [['Came as', `${sel.entry.cameAs} — named by PRISM; Open to put it back`]] : []),
                ...(sel.entry.locked ? [['Lock', 'Needs a password — Open to type it']] : []),
                ...(sel.entry.unlockedHow ? [['Came locked', `Opened with ${sel.entry.unlockedHow}; the password is not stored`]] : [])].map(([k, v]) => (
                <Stack key={k} direction="row" spacing={1} sx={{ fontSize: 12.5, py: 0.2 }}>
                  <Typography sx={{ fontSize: 12.5, color: tokens.muted, width: 104, flexShrink: 0 }}>{k}</Typography>
                  <Typography sx={{ fontSize: 12.5 }}>{v}</Typography>
                </Stack>
              ))}
              <Stack direction="row" spacing={1} sx={{ mt: 1.25 }}>
                <Button size="small" variant="contained" startIcon={<OpenInNewIcon />} onClick={() => onOpen(sel)}>Open</Button>
                <Button size="small" variant="outlined" startIcon={<DownloadIcon />} onClick={() => onDownload(sel)}>Download</Button>
              </Stack>
            </Box>
          </>
        )}
      </Box>
    </Paper>
  );
}

/** Gallery: one file large; the rest in a strip below (← → to move). */
function GalleryView({ files, withCompany, onOpen, onDownload }: {
  files: ExplorerFile[]; withCompany?: boolean; onOpen: (f: ExplorerFile) => void; onDownload: (f: ExplorerFile) => void;
}) {
  const [i, setI] = useState(0);
  useEffect(() => { setI(0); }, [files]);
  const cur = files[Math.min(i, files.length - 1)] || null;
  const { pv, err, loading } = usePreview(cur);
  const strip = useRef<HTMLDivElement>(null);
  useEffect(() => { strip.current?.querySelector<HTMLElement>(`[data-i="${i}"]`)?.scrollIntoView({ block: 'nearest', inline: 'center', behavior: 'smooth' }); }, [i]);
  if (!cur) return <Typography sx={{ fontSize: 13, color: tokens.muted }}>No files here.</Typography>;
  const go = (d: number) => setI((x) => Math.max(0, Math.min(files.length - 1, x + d)));
  return (
    <Paper variant="outlined" tabIndex={0} onKeyDown={(e) => { if (e.key === 'ArrowRight') go(1); if (e.key === 'ArrowLeft') go(-1); }}
      sx={{ borderRadius: 2, overflow: 'hidden', outline: 'none' }}>
      <Box sx={{ position: 'relative', bgcolor: '#E9ECEE', height: { xs: 360, md: 'min(560px, calc(100vh - 380px))' }, display: 'flex', alignItems: 'stretch', justifyContent: 'center' }}>
        <PreviewBody file={cur} pv={pv} err={err} loading={loading} onDownload={onDownload} minHeight={300} />
        {i > 0 && <IconButton aria-label="Previous file" onClick={() => go(-1)}
          sx={{ position: 'absolute', left: 8, top: '50%', transform: 'translateY(-50%)', bgcolor: 'rgba(255,255,255,.9)', '&:hover': { bgcolor: '#fff' } }}><KeyboardArrowLeftIcon /></IconButton>}
        {i < files.length - 1 && <IconButton aria-label="Next file" onClick={() => go(1)}
          sx={{ position: 'absolute', right: 8, top: '50%', transform: 'translateY(-50%)', bgcolor: 'rgba(255,255,255,.9)', '&:hover': { bgcolor: '#fff' } }}><KeyboardArrowRightIcon /></IconButton>}
      </Box>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} sx={{ px: 1.5, py: 1, borderTop: `1px solid ${tokens.line}` }}>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography noWrap sx={{ fontSize: 14, fontWeight: 700 }} title={cur.entry.name}>{cur.entry.name}</Typography>
          <Typography noWrap sx={{ fontSize: 12, color: tokens.muted }}>
            {[withCompany ? cur.company : '', whereOf(cur), rowTitle(cur), size(cur.entry.size), day(cur.uploadedAt), `${i + 1} of ${files.length}`].filter(Boolean).join(' · ')}
          </Typography>
        </Box>
        <Status f={cur} />
        <Button size="small" variant="outlined" startIcon={<OpenInNewIcon />} onClick={() => onOpen(cur)}>Details</Button>
        <Button size="small" variant="contained" startIcon={<DownloadIcon />} onClick={() => onDownload(cur)}>Download</Button>
      </Stack>
      <Box ref={strip} sx={{ display: 'flex', gap: 0.75, overflowX: 'auto', px: 1, py: 1, bgcolor: tokens.paper, borderTop: `1px solid ${tokens.line}` }}>
        {files.map((f, n) => (
          <Box key={f.id} data-i={n} role="button" tabIndex={0} onClick={() => setI(n)} onKeyDown={(e) => { if (e.key === 'Enter') setI(n); }}
            title={f.entry.name}
            sx={{ flex: '0 0 auto', width: 96, p: 0.75, borderRadius: 1.5, textAlign: 'center', cursor: 'pointer', bgcolor: n === i ? '#fff' : 'transparent',
              border: `2px solid ${n === i ? tokens.teal : 'transparent'}`, '&:hover': { bgcolor: '#fff' } }}>
            <Box sx={{ display: 'flex', justifyContent: 'center' }}><FileBadge name={f.entry.name} px={40} /></Box>
            <Typography sx={{ fontSize: 10.5, mt: 0.5, lineHeight: 1.2, overflowWrap: 'anywhere',
              display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{f.entry.name}</Typography>
          </Box>
        ))}
      </Box>
    </Paper>
  );
}

/** Why a zip was not opened, in plain words. (A zip of 22 bytes is an archive with nothing
 *  in it, and says so instead.) */
function zipWhy(said: string): string {
  if (/nothing inside/i.test(said)) return 'nothing inside it could be filed';
  if (/password/i.test(said)) return 'it is locked with a password';
  return said;
}

export default function DocumentsExplorer() {
  const [compQ, setCompQ] = useState('');
  const [order, setOrder] = useState<'recent' | 'name' | 'files' | 'review'>('recent');
  const [withDocsOnly, setWithDocsOnly] = useState(false);
  const [company, setCompany] = useState<ExplorerCompany | null>(null);
  const [folder, setFolder] = useState<string | null>(null);
  const [inFolderQ, setInFolderQ] = useState('');
  const [q, setQ] = useState('');
  const [needsOnly, setNeedsOnly] = useState(false);
  const [debouncedQ, setDebouncedQ] = useState('');
  const [open, setOpen] = useState<ExplorerFile | null>(null);
  const [register, setRegister] = useState<{ code: string; entityId: string } | null>(null);
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null);
  const [zipBusy, setZipBusy] = useState(false);
  const [zipSaid, setZipSaid] = useState('');   // how far a download is (release 437)
  const [c360, setC360] = useState(false);     // Company 360, as on a deal (release 427)
  const [view, setViewState] = useState<View>(readView);
  const setView = (v: View) => { setViewState(v); try { localStorage.setItem(VIEW_KEY, v); } catch { /* private window */ } };
  const phone = useMediaQuery(useTheme().breakpoints.down('md'));
  const shown: View = phone && view === 'columns' ? 'list' : view;   // three columns need a wide screen
  // Overview is one screen — the whole register — so choosing it always goes there, from any
  // folder and any other view (release 436). Inside a folder it used to change nothing.
  const pickView = (v: View) => {
    setView(v);
    if (v === 'board') { setFolder(null); setInFolderQ(''); setFind(''); }
  };

  useEffect(() => { const t = setTimeout(() => setDebouncedQ(q.trim()), 300); return () => clearTimeout(t); }, [q]);

  const comps = useQuery({
    queryKey: ['explorer', 'companies'],
    queryFn: async () => { const r = await explorerService.companies(); if (!r.ok) throw new Error(r.error); return r.items; },
    staleTime: 60_000,
  });
  const files = useQuery({
    queryKey: ['explorer', 'files', company?.entity_id],
    queryFn: async () => { const r = await explorerService.files(company!.entity_id); if (!r.ok) throw new Error(r.error); return r; },
    enabled: !!company, staleTime: 60_000,
  });
  const fileList = files.data?.items;
  // What PRISM itself holds for the company — filed VOCX conversations, PULSE findings, IRG
  // versions. They are entries, not files, so the folders showed "empty" here while the
  // Data Register on a deal listed them (release 424).
  const recs = useQuery({
    queryKey: ['explorer', 'records', company?.entity_id],
    queryFn: () => documentsService.records(company!.entity_id),
    enabled: !!company, staleTime: 60_000,
  });
  const recordsOf = (n?: FolderNode): FolderRecord[] => (n?.leaf && !n.person ? (recs.data || {})[n.leaf.code] || [] : []);
  const searching = debouncedQ.length >= 2 || needsOnly;
  const search = useQuery({
    queryKey: ['explorer', 'search', debouncedQ, needsOnly],
    queryFn: async () => { const r = await explorerService.search(debouncedQ, needsOnly); if (!r.ok) throw new Error(r.error); return r; },
    enabled: searching, staleTime: 30_000,
  });

  const list = useMemo(() => {
    const words = compQ.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const all = (comps.data || []).filter((c) => (!withDocsOnly || c.documents > 0)
      && words.every((w) => `${c.name} ${c.legal_name || ''} ${c.code}`.toLowerCase().includes(w)));
    return all.sort((a, b) => order === 'name' ? a.name.localeCompare(b.name)
      : order === 'files' ? b.documents - a.documents
        : order === 'review' ? b.needs_review - a.needs_review || b.documents - a.documents
          : (b.last_at || '').localeCompare(a.last_at || ''));
  }, [comps.data, compQ, order, withDocsOnly]);
  const totals = useMemo(() => (comps.data || []).reduce((t, c) => ({ docs: t.docs + c.documents, review: t.review + c.needs_review,
    withDocs: t.withDocs + (c.documents > 0 ? 1 : 0) }), { docs: 0, review: 0, withDocs: 0 }), [comps.data]);

  // The company's folders: the structure, its years, people and deals, and where each file is.
  const tree = useMemo(() => buildTree({
    places: (fileList || []).map((f) => f.entry.place!).filter(Boolean), products: files.data?.products || [] }), [fileList, files.data?.products]);
  const perFolder = useMemo(() => {
    const at: Record<string, ExplorerFile[]> = {};
    (fileList || []).forEach((f) => { (at[f.at] = at[f.at] || []).push(f); });
    return countTree(tree, (k) => at[k] || [], (f) => needsReview(f.entry),
      (n) => (n.leaf && !n.person ? countedRecords(n.leaf.code, (recs.data || {})[n.leaf.code]) : 0));
  }, [tree, fileList, recs.data]);
  const node: FolderNode | undefined = folder ? tree.nodes[folder] : undefined;
  const tiles = useMemo(() => (node ? node.children : tree.roots).map((n) => ({ k: n.key, t: n.title })), [node, tree.roots]);
  const matches = (f: ExplorerFile) => {
    const words = inFolderQ.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return words.every((w) => `${f.entry.name} ${rowTitle(f)} ${periodText(f.entry.period)} ${whereOf(f)}`.toLowerCase().includes(w));
  };
  /** Everything in the open folder, its folders' files included. */
  const folderFiles = useMemo(() => (fileList || []).filter((f) => (!folder || within(f.at, folder)) && matches(f)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [fileList, folder, inFolderQ]);
  /** The files directly in the open folder (its own folders are tiles beside them). */
  const ownFiles = useMemo(() => folderFiles.filter((f) => f.at === folder), [folderFiles, folder]);

  // Find in this company (release 424): type a few letters of a name, a folder, a checklist
  // row or a month, and the company's files that match are listed — "/" puts the cursor
  // there, Enter opens the first, Esc clears.
  const [find, setFind] = useState('');
  const findRef = useRef<HTMLInputElement | null>(null);
  const finding = find.trim().length >= 2;
  const showFound = !folder && finding;
  const found = useMemo(() => {
    if (!showFound) return [] as ExplorerFile[];
    const words = find.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return (fileList || []).filter((f) => words.every((w) =>
      `${f.entry.name} ${whereOf(f)} ${rowTitle(f) || ''} ${periodText(f.entry.period) || ''} ${f.entry.cameAs || ''} ${f.entry.locked ? 'locked password' : ''}`.toLowerCase().includes(w)))
      .sort(newestFirst);
  }, [showFound, fileList, find]);
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      const t = ev.target as HTMLElement | null;
      if (ev.key !== '/' || ev.altKey || ev.ctrlKey || ev.metaKey) return;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
      if (findRef.current) { ev.preventDefault(); findRef.current.focus(); findRef.current.select(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  // the files beside the one that is open: what ← and → step through
  const beside = useMemo(() => {
    if (!open) return [] as ExplorerFile[];
    if (showFound && found.some((f) => f.id === open.id)) return found;
    const same = (fileList || []).filter((f) => f.at === open.at).sort(newestFirst);
    return same.some((f) => f.id === open.id) ? same : [open];
  }, [open, showFound, found, fileList]);
  const openAt = open ? beside.findIndex((f) => f.id === open.id) : -1;

  const pickCompany = (c: ExplorerCompany) => {
    setCompany(c); setFolder(null); setInFolderQ(''); setQ(''); setNeedsOnly(false); setFind('');
  };
  const download = async (f: ExplorerFile) => {
    const r = await documentsService.download(f.entry);
    if (!r.ok) setToast({ sev: 'error', msg: r.error || 'The download failed.' });
  };
  // "Download all" (or the open folder), as the files are or each made to fit a size; and
  // one file as a smaller copy (release 418). The files on record are not changed.
  const [sizeFor, setSizeFor] = useState<{ file?: ExplorerFile } | null>(null);
  const downloadSized = async (maxKb: number | null) => {
    if (!company && !sizeFor?.file) return;
    const one = sizeFor?.file;
    setZipBusy(true); setZipSaid('');
    const r = one
      ? (maxKb ? await documentsService.downloadSmaller(one.entry, maxKb) : await documentsService.download(one.entry))
      : await documentsService.downloadAll(company!.entity_id, company!.name, { under: node?.path, maxFileKb: maxKb, onProgress: setZipSaid });
    setZipBusy(false); setZipSaid(''); setSizeFor(null);
    if (!r.ok) setToast({ sev: 'error', msg: r.error || 'The download failed.' });
    else { const said = (r as { note?: string }).note; if (said) setToast({ sev: 'success', msg: said }); }
  };
  const openRegister = (f: ExplorerFile) => {
    const c = (comps.data || []).find((x) => x.entity_id === f.entityId) || company;
    if (c) { setOpen(null); setRegister({ code: c.code, entityId: c.entity_id }); }
  };

  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '300px minmax(0,1fr)' }, gap: 2, alignItems: 'start' }}>
      {/* ---- companies ---- */}
      {/* on a phone the list steps aside once a company is open or a search runs ("Documents" brings it back) */}
      <Paper variant="outlined" sx={{ borderRadius: 2, overflow: 'hidden', position: { md: 'sticky' }, top: { md: 12 },
        display: { xs: company || searching ? 'none' : 'block', md: 'block' } }}>
        <Box sx={{ p: 1.5, borderBottom: `1px solid ${tokens.line}` }}>
          <Stack direction="row" alignItems="baseline" spacing={0.75} sx={{ mb: 0.75 }}>
            <Typography sx={{ fontSize: 13, fontWeight: 700 }}>
              Companies{comps.data ? ` · ${(withDocsOnly ? totals.withDocs : comps.data.length).toLocaleString('en-IN')}` : ''}
            </Typography>
            {comps.data && !withDocsOnly && (
              <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>({totals.withDocs.toLocaleString('en-IN')} with documents)</Typography>
            )}
          </Stack>
          <TextField size="small" fullWidth placeholder="Filter by name or code" value={compQ}
            onChange={(e) => setCompQ(e.target.value)} inputProps={{ 'aria-label': 'Filter companies', autoComplete: 'off' }} />
          <TextField select size="small" fullWidth value={order} onChange={(e) => setOrder(e.target.value as typeof order)}
            sx={{ mt: 1 }} inputProps={{ 'aria-label': 'Sort companies' }}>
            <MenuItem value="recent">Latest activity first</MenuItem>
            <MenuItem value="review">Most to review first</MenuItem>
            <MenuItem value="files">Most files first</MenuItem>
            <MenuItem value="name">A–Z</MenuItem>
          </TextField>
          <FormControlLabel sx={{ mt: 0.5, ml: 0 }}
            control={<Switch size="small" checked={withDocsOnly} onChange={(e) => setWithDocsOnly(e.target.checked)} />}
            label={<Typography sx={{ fontSize: 12.5 }}>With documents only</Typography>} />
        </Box>
        <Box sx={{ maxHeight: { md: 'calc(100vh - 330px)' }, overflow: 'auto' }}>
          {comps.isLoading && <Typography sx={{ p: 1.5, fontSize: 13, color: tokens.muted }}>Loading…</Typography>}
          {comps.error && <Alert severity="error" sx={{ m: 1, fontSize: 12.5 }}>{String((comps.error as Error).message)}</Alert>}
          {!comps.isLoading && !list.length && !comps.error && (
            <Typography sx={{ p: 1.5, fontSize: 13, color: tokens.muted }}>{compQ ? 'No company matches.' : 'No documents on file yet.'}</Typography>
          )}
          {list.map((c) => {
            const on = company?.entity_id === c.entity_id;
            return (
              <Box key={c.entity_id} role="button" tabIndex={0} aria-pressed={on} onClick={() => pickCompany(c)}
                onKeyDown={(e) => { if (e.key === 'Enter') pickCompany(c); }}
                sx={{ px: 1.5, py: 1, cursor: 'pointer', borderLeft: `3px solid ${on ? tokens.teal : 'transparent'}`,
                  bgcolor: on ? '#E3F2EE' : 'transparent', '&:hover, &:focus-visible': { bgcolor: on ? '#E3F2EE' : tokens.paper, outline: 'none' } }}>
                <Stack direction="row" spacing={1} alignItems="center">
                  <Box sx={{ minWidth: 0, flex: 1 }}>
                    <Typography noWrap sx={{ fontSize: 13, fontWeight: 600, color: c.documents ? tokens.ink : tokens.muted }} title={c.name}>{c.name}</Typography>
                    <Typography noWrap sx={{ fontSize: 11, color: tokens.muted, fontFamily: 'ui-monospace, monospace' }}>{c.code}</Typography>
                  </Box>
                  <Stack alignItems="flex-end" spacing={0.25}>
                    <Typography sx={{ fontSize: 12, fontWeight: 700, fontVariantNumeric: 'tabular-nums',
                      color: c.documents ? tokens.ink : tokens.muted }}>{c.documents}</Typography>
                    {c.needs_review > 0 && (
                      <Typography sx={{ fontSize: 10.5, fontWeight: 700, color: '#8A5D0F', bgcolor: '#FBEFD5', px: 0.6, borderRadius: 1 }}>
                        {c.needs_review} to review
                      </Typography>
                    )}
                  </Stack>
                </Stack>
              </Box>
            );
          })}
        </Box>
      </Paper>

      {/* ---- files ---- */}
      <Box sx={{ minWidth: 0 }}>
        <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5} alignItems={{ sm: 'center' }} sx={{ mb: 1.5 }}>
          <TextField size="small" fullWidth placeholder="Search every company's files — file name or company"
            value={q} onChange={(e) => setQ(e.target.value)} inputProps={{ 'aria-label': 'Search all documents', autoComplete: 'off' }}
            InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment>,
              endAdornment: q ? <InputAdornment position="end"><IconButton size="small" aria-label="Clear search" onClick={() => setQ('')}><CloseIcon fontSize="small" /></IconButton></InputAdornment> : undefined }} />
          <FormControlLabel sx={{ whiteSpace: 'nowrap', mr: 0 }}
            control={<Switch size="small" checked={needsOnly} onChange={(e) => setNeedsOnly(e.target.checked)} />}
            label={<Typography sx={{ fontSize: 13 }}>Needs review only</Typography>} />
        </Stack>

        {searching ? (
          <Box>
            <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }}>
              <Typography sx={{ fontSize: 13, color: tokens.muted, flex: 1 }}>
                {search.isLoading ? 'Searching…' : `${search.data?.items.length ?? 0} file(s)${debouncedQ ? ` matching “${debouncedQ}”` : ''}${needsOnly ? ' waiting for review' : ''}, across all companies you can see`}
                {search.data && !search.data.complete ? ' — showing the newest; narrow the search to see the rest' : ''}
              </Typography>
              <ViewSwitch view={shown === 'columns' || shown === 'board' ? 'list' : shown} onChange={setView} columns={false} board={false} />
            </Stack>
            {search.error && <Alert severity="error" sx={{ fontSize: 12.5, mb: 1 }}>{String((search.error as Error).message)}</Alert>}
            {!!search.data?.items.length && (shown === 'icons' ? <IconsView files={search.data.items} withCompany onOpen={setOpen} />
              : shown === 'gallery' ? <GalleryView files={search.data.items} withCompany onOpen={setOpen} onDownload={(f) => void download(f)} />
                : <FileTable files={search.data.items} withCompany onOpen={setOpen} onDownload={(f) => void download(f)} />)}
          </Box>
        ) : !company ? (
          <Paper variant="outlined" sx={{ p: 4, borderRadius: 2, textAlign: 'center' }}>
            <FolderIcon sx={{ fontSize: 44, color: tokens.teal }} />
            <Typography sx={{ fontSize: 16, fontWeight: 700, mt: 1 }}>Every company's documents, in one place</Typography>
            <Typography sx={{ fontSize: 13.5, color: tokens.muted, mt: 0.5 }}>
              {comps.data ? `${totals.docs.toLocaleString('en-IN')} documents across ${comps.data.length} companies` : ' '}
              {totals.review ? ` · ${totals.review.toLocaleString('en-IN')} waiting for review` : ''}
            </Typography>
            <Typography sx={{ fontSize: 13.5, mt: 1.5 }}>Choose a company on the left, or search every company's files above.</Typography>
            {totals.review > 0 && (
              <Button sx={{ mt: 1.5 }} variant="outlined" size="small" onClick={() => setNeedsOnly(true)}>Show everything waiting for review</Button>
            )}
          </Paper>
        ) : (
          <Box>
            <Stack direction={{ xs: 'column', md: 'row' }} spacing={1} alignItems={{ md: 'center' }} sx={{ mb: 1.25 }}>
              <Breadcrumbs sx={{ flex: 1, fontSize: 14 }}>
                <Link component="button" underline="hover" onClick={() => { setCompany(null); setFolder(null); }}>Documents</Link>
                {folder ? <Link component="button" underline="hover" onClick={() => { setFolder(null); setInFolderQ(''); }}>{company.name}</Link>
                  : <Typography sx={{ fontWeight: 700 }}>{company.name}</Typography>}
                {(node?.path || []).map((seg, i, all) => (i === all.length - 1
                  ? <Typography key={i} sx={{ fontWeight: 700 }}>{seg}</Typography>
                  : <Link key={i} component="button" underline="hover" onClick={() => { setFolder(keyOf(all.slice(0, i + 1))); setInFolderQ(''); }}>{seg}</Link>))}
              </Breadcrumbs>
              <Stack direction="row" spacing={1} alignItems="center" sx={{ flexWrap: 'wrap', rowGap: 1 }}>
                <ViewSwitch view={folder && shown === 'board' ? 'icons' : shown} onChange={pickView} columns={!phone} />
                <Tooltip title="Company 360 — everything PRISM knows">
                  <Button size="small" variant="outlined" startIcon={<TrackChangesIcon />} onClick={() => setC360(true)}>Company 360</Button>
                </Tooltip>
                <Button size="small" variant="outlined" startIcon={<FolderOpenIcon />}
                  onClick={() => setRegister({ code: company.code, entityId: company.entity_id })}>Data Register</Button>
                <Button size="small" variant="outlined" startIcon={<DownloadIcon />} disabled={zipBusy} onClick={() => setSizeFor({})}>
                  {zipBusy ? 'Preparing zip…' : node ? 'Download folder' : 'Download all'}
                </Button>
              </Stack>
            </Stack>
            {files.error && <Alert severity="error" sx={{ fontSize: 12.5, mb: 1 }}>{String((files.error as Error).message)}</Alert>}
            {files.isLoading && (
              <Box role="status" aria-label="Opening the company's folders">
                <Skeleton variant="rounded" height={132} sx={{ mb: 1.75 }} />
                <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1.6fr 1fr 1fr' }, gap: 2 }}>
                  <Skeleton variant="rounded" height={420} /><Skeleton variant="rounded" height={320} /><Skeleton variant="rounded" height={260} />
                </Box>
              </Box>
            )}

            {!folder && fileList && fileList.length > 0 && (
              <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} sx={{ mb: 1.25 }}>
                <TextField size="small" value={find} onChange={(e) => setFind(e.target.value)} inputRef={findRef}
                  placeholder={`Find in ${company.name} — a name, a folder, a month`}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') setFind('');
                    if (e.key === 'Enter' && found.length) setOpen(found[0]);
                  }}
                  sx={{ flex: 1, maxWidth: { sm: 520 }, bgcolor: tokens.card }}
                  inputProps={{ 'aria-label': `Find in ${company.name}'s files`, 'aria-keyshortcuts': '/', autoComplete: 'off' }}
                  InputProps={{
                    startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment>,
                    endAdornment: (
                      <InputAdornment position="end">
                        {find ? <IconButton size="small" aria-label="Clear" onClick={() => { setFind(''); findRef.current?.focus(); }}><CloseIcon fontSize="small" /></IconButton>
                          : <Box component="kbd" aria-hidden sx={{ display: { xs: 'none', md: 'inline-block' }, fontSize: 11, color: tokens.muted, border: `1px solid ${tokens.line}`, borderRadius: '4px', px: 0.6, fontFamily: 'inherit' }}>/</Box>}
                      </InputAdornment>
                    ) }} />
              </Stack>
            )}
            {showFound && fileList && (
              <Box>
                <Typography role="status" sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
                  {found.length === 0 ? 'No file matches.' : `${found.length} file${found.length === 1 ? '' : 's'}`}
                  {found.length > 0 ? ` for “${find.trim()}”` : ''}
                  {found.length > 0 && ' · Enter opens the first, ← → step through them'}
                </Typography>
                {found.length === 0 ? (
                  <Paper variant="outlined" sx={{ p: 3, borderRadius: 2, textAlign: 'center' }}>
                    <Typography sx={{ fontSize: 13.5 }}>
                      {`Nothing in ${company.name}'s files matches “${find.trim()}”.`}
                    </Typography>
                    <Typography sx={{ fontSize: 12.5, color: tokens.muted, mt: 0.5 }}>
                      Try fewer letters, or search every company's files in the box at the top.
                    </Typography>
                    <Button size="small" sx={{ mt: 1 }} onClick={() => setFind('')}>Back to the folders</Button>
                  </Paper>
                ) : <FileTable files={found} withFolder onOpen={setOpen} onDownload={(f) => void download(f)} />}
              </Box>
            )}
            {!folder && fileList && fileList.length === 0 && (
              <Alert severity="info" sx={{ fontSize: 12.5, mb: 1.25 }}>
                Nothing on file for {company.name} yet. Upload in its <b>Data Register</b>, or connect the mailbox
                or Drive folder its documents come from.
              </Alert>
            )}
            {folder && !showFound && fileList && node?.leaf && !node.person && (
              <FolderEntries code={node.leaf.code} entityId={company.entity_id} companyName={company.legal_name || company.name}
                records={recordsOf(node)} />
            )}
            {!showFound && shown === 'columns' && fileList && fileList.length > 0 && (
              <ColumnsView roots={tree.roots} counts={perFolder} files={fileList} folder={folder}
                onFolder={(k) => { setFolder(k); setInFolderQ(''); }} onOpen={setOpen} onDownload={(f) => void download(f)} />
            )}
            {!showFound && shown === 'list' && fileList && fileList.length > 0 && (
              <TreeView key={folder || ''} roots={node ? [node] : tree.roots} counts={perFolder} files={fileList} onOpen={setOpen} onDownload={(f) => void download(f)} />
            )}
            {!showFound && shown === 'gallery' && fileList && fileList.length > 0 && (
              <GalleryView files={folder ? [...folderFiles].sort(newestFirst) : [...fileList].sort(newestFirst)}
                onOpen={setOpen} onDownload={(f) => void download(f)} />
            )}
            {!showFound && shown === 'board' && !folder && fileList && (
              <>
                <BoardView tree={tree} counts={perFolder} onFolder={(k) => { setFolder(k); setInFolderQ(''); }} />
                {(fileList.length > 0) && (
                  <Box sx={{ mt: 2 }}>
                    <Typography sx={{ fontSize: 13, fontWeight: 700, mb: 0.75 }}>Latest files</Typography>
                    <FileTable files={[...fileList].sort((a, b) => b.uploadedAt.localeCompare(a.uploadedAt)).slice(0, 8)}
                      onOpen={setOpen} onDownload={(f) => void download(f)} />
                  </Box>
                )}
              </>
            )}
            {!showFound && shown === 'icons' && !folder && fileList && (
              <>
                <IconsView tiles={tiles} counts={perFolder} onFolder={(k) => setFolder(k)} onOpen={setOpen} />
                {(fileList.length > 0) && (
                  <Box sx={{ mt: 2 }}>
                    <Typography sx={{ fontSize: 13, fontWeight: 700, mb: 0.75 }}>Latest files</Typography>
                    <FileTable files={[...fileList].sort((a, b) => b.uploadedAt.localeCompare(a.uploadedAt)).slice(0, 8)}
                      onOpen={setOpen} onDownload={(f) => void download(f)} />
                  </Box>
                )}
              </>
            )}

            {folder && fileList && (shown === 'icons' || shown === 'board') && (
              <>
                {node?.leaf?.examples && <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1 }}>{node.leaf.examples}</Typography>}
                {(ownFiles.length > 0 || inFolderQ) && (
                  <TextField size="small" placeholder={`Filter ${ownFiles.length} file(s) in this folder`} value={inFolderQ}
                    onChange={(e) => setInFolderQ(e.target.value)} sx={{ mb: 1, minWidth: { sm: 340 } }} inputProps={{ 'aria-label': 'Filter files in this folder', autoComplete: 'off' }} />
                )}
                {!tiles.length && !ownFiles.length
                  ? (recordsOf(node).length > 0 && !inFolderQ ? null
                    : <Typography sx={{ fontSize: 13, color: tokens.muted }}>{inFolderQ ? 'No file matches.'
                      : node?.leaf?.code === 'in_vox' || node?.leaf?.code === 'in_pulse' ? ''   // said beside the entries
                        : 'Nothing in this folder yet.'}</Typography>)
                  : <IconsView tiles={tiles} counts={perFolder} files={[...ownFiles].sort(newestFirst)} onFolder={(k) => { setFolder(k); setInFolderQ(''); }} onOpen={setOpen} />}
              </>
            )}
          </Box>
        )}
      </Box>

      {company && (
        <Company360Dialog open={c360} entityId={company.entity_id} company={company.name} onClose={() => setC360(false)} />
      )}
      <DownloadSizeDialog open={!!sizeFor} busy={zipBusy} progress={zipSaid} onClose={() => setSizeFor(null)} onDownload={(kb) => void downloadSized(kb)}
        title={sizeFor?.file ? 'Download a smaller copy' : node ? 'Download folder' : 'Download all'} allowAsIs={!sizeFor?.file}
        what={sizeFor?.file ? `${sizeFor.file.entry.name} — now ${size(sizeFor.file.entry.size)}`
          : `${company?.name || ''}${node ? ` › ${node.path.slice(1).join(' › ') || node.title}` : ''}: ${(node ? (fileList || []).filter((f) => within(f.at, node.key)).length : fileList?.length) || 0} files, as one zip`} />
      <PreviewDrawer file={open} onClose={() => setOpen(null)} onDownload={(f) => void download(f)} onOpenRegister={openRegister}
        onSmaller={(f) => setSizeFor({ file: f })}
        at={openAt} of={beside.length} onStep={(by) => { const next = beside[openAt + by]; if (next) setOpen(next); }}
        onChanged={() => { void files.refetch(); void search.refetch(); }} />
      {register && (
        <DataRegisterDialog code={register.code} entityId={register.entityId} open onClose={() => { setRegister(null); void files.refetch(); void comps.refetch(); }} />
      )}
      <Snackbar open={!!toast} autoHideDuration={6000} onClose={() => setToast(null)}>
        {toast ? <Alert severity={toast.sev} onClose={() => setToast(null)}>{toast.msg}</Alert> : undefined}
      </Snackbar>
    </Box>
  );
}

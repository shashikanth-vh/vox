import { useEffect, useMemo, useState } from 'react';
import {
  Alert, Box, Breadcrumbs, Button, Chip, Drawer, FormControlLabel, IconButton, InputAdornment, Link,
  MenuItem, Paper, Snackbar, Stack, Switch, TextField, Tooltip, Typography,
} from '@mui/material';
import SearchIcon from '@mui/icons-material/Search';
import CloseIcon from '@mui/icons-material/Close';
import FolderIcon from '@mui/icons-material/Folder';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import DownloadIcon from '@mui/icons-material/Download';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import { useQuery } from '@tanstack/react-query';
import {
  REQ_DOCS, documentsService, explorerService, needsReview,
  type ExplorerCompany, type ExplorerFile, type Preview,
} from '../../services/documentsService';
import DataRegisterDialog from '../Deals/DataRegisterDialog';
import { tokens } from '../../theme';

/**
 * Masters → Documents: every company's Data Register as a file explorer.
 *
 * Left, the companies that hold documents (newest activity first, filterable, with how
 * many wait for review). Middle, a company's thirteen folders as tiles, then a folder's
 * files. Right, a preview: PDFs, images and text open in place; other files download.
 * The search box above looks through every company's files at once. What each person
 * sees is the register's rule — all companies, or only their own.
 */

const UNSORTED: { k: string; t: string }[] = [
  { k: 'From email', t: 'Not sorted yet — from e-mail' },
  { k: 'From Drive', t: 'Not sorted yet — from Drive' },
];
const FOLDER_TITLE: Record<string, string> = Object.fromEntries(
  [...REQ_DOCS.map((f) => [f.k, f.t]), ...UNSORTED.map((f) => [f.k, f.t]), ['other', 'Other']]);
const folderTitle = (k: string) => FOLDER_TITLE[k] || k;
const rowTitle = (sec: string, row?: string) =>
  (row ? REQ_DOCS.find((f) => f.k === sec)?.d.find((d) => d.k === row)?.n : undefined) || '';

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

function FileBadge({ name }: { name: string }) {
  const ext = (name.split('.').pop() || '').toLowerCase();
  const [label, color] = ext === 'pdf' ? ['PDF', '#D93025']
    : ['xls', 'xlsx', 'xlsm', 'csv'].includes(ext) ? ['X', '#1D7044']
      : ['doc', 'docx'].includes(ext) ? ['W', '#2B579A']
        : ['ppt', 'pptx'].includes(ext) ? ['P', '#C4501F']
          : ['png', 'jpg', 'jpeg', 'gif', 'webp', 'heic', 'tif', 'tiff'].includes(ext) ? ['IMG', '#7A4FC4']
            : ['zip', 'rar', '7z'].includes(ext) ? ['ZIP', tokens.am] : ['FILE', tokens.muted];
  return (
    <Box aria-hidden sx={{ width: 30, height: 30, borderRadius: 1, flexShrink: 0, display: 'flex', alignItems: 'center',
      justifyContent: 'center', bgcolor: color, color: '#fff', fontSize: label.length > 2 ? 8.5 : 12, fontWeight: 800 }}>{label}</Box>
  );
}

function Status({ f }: { f: ExplorerFile }) {
  const e = f.entry;
  const [label, fg, bg] = e.status === 'Verified' ? ['Accepted', tokens.ok, tokens.okBg]
    : e.review === 'team-drive' ? ['On file · team Drive', tokens.ink, tokens.paper]
      : e.review === 'placed' ? ['On file · placed by PRISM', tokens.ink, tokens.paper]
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
function FileTable({ files, withCompany, onOpen, onDownload }: {
  files: ExplorerFile[]; withCompany?: boolean; onOpen: (f: ExplorerFile) => void; onDownload: (f: ExplorerFile) => void;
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
        {withCompany ? head('Company') : head('Checklist row')}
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
                {[size(f.entry.size), withCompany ? rowTitle(f.section, f.row) : '', f.entry.period ? periodText(f.entry.period) : ''].filter(Boolean).join(' · ')}
              </Typography>
            </Box>
          </Stack>
          <Typography noWrap sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>
            {withCompany ? <><b>{f.company}</b> <span style={{ color: tokens.muted }}>{f.companyCode}</span></> : rowTitle(f.section, f.row) || <span style={{ color: tokens.muted }}>In the folder</span>}
          </Typography>
          <Typography noWrap sx={{ fontSize: 12.5, display: { xs: 'none', md: 'block' } }}>
            {withCompany ? folderTitle(f.section) : periodText(f.entry.period) || <span style={{ color: tokens.muted }}>—</span>}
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

/** The preview pane: the file in place where the browser can show it, its details beside. */
function PreviewDrawer({ file, onClose, onDownload, onOpenRegister }: {
  file: ExplorerFile | null; onClose: () => void; onDownload: (f: ExplorerFile) => void; onOpenRegister: (f: ExplorerFile) => void;
}) {
  const [pv, setPv] = useState<Preview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    let alive = true;
    let url = '';
    setPv(null); setErr(null);
    if (!file) return undefined;
    setLoading(true);
    void explorerService.preview(file).then((r) => {
      if (!alive) { if (r.preview) URL.revokeObjectURL(r.preview.url); return; }
      setLoading(false);
      if (r.ok && r.preview) { url = r.preview.url; setPv(r.preview); } else setErr(r.error || 'The file could not be opened.');
    });
    return () => { alive = false; if (url) URL.revokeObjectURL(url); };
  }, [file]);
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
                {[file.company, folderTitle(file.section), rowTitle(file.section, file.row)].filter(Boolean).join(' › ')}
              </Typography>
            </Box>
            <Button size="small" variant="contained" startIcon={<DownloadIcon />} onClick={() => onDownload(file)}>Download</Button>
            {pv && pv.kind !== 'none' && (
              <Button size="small" startIcon={<OpenInNewIcon />} href={pv.url} target="_blank" rel="noreferrer">New tab</Button>
            )}
            <IconButton aria-label="Close preview" onClick={onClose}><CloseIcon /></IconButton>
          </Stack>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 280px' }, flex: 1, minHeight: 0 }}>
            <Box sx={{ bgcolor: '#E9ECEE', minHeight: 320, display: 'flex', alignItems: 'stretch', justifyContent: 'center', overflow: 'auto' }}>
              {loading && <Typography sx={{ m: 'auto', fontSize: 13, color: tokens.muted }}>Opening…</Typography>}
              {err && <Alert severity="error" sx={{ m: 'auto', fontSize: 12.5 }}>{err}</Alert>}
              {pv?.kind === 'pdf' && <iframe title={e.name} src={pv.url} style={{ border: 0, width: '100%', height: '100%', minHeight: 480 }} />}
              {pv?.kind === 'image' && <Box component="img" src={pv.url} alt={e.name} sx={{ maxWidth: '100%', objectFit: 'contain', m: 'auto' }} />}
              {pv?.kind === 'text' && (
                <Box component="pre" sx={{ m: 0, p: 2, width: '100%', bgcolor: '#fff', fontSize: 12.5, whiteSpace: 'pre-wrap', overflow: 'auto' }}>
                  {pv.text ?? 'Too large to show here — download it.'}
                </Box>
              )}
              {pv?.kind === 'none' && (
                <Stack spacing={1} alignItems="center" sx={{ m: 'auto', p: 3, textAlign: 'center' }}>
                  <FileBadge name={e.name} />
                  <Typography sx={{ fontSize: 13.5 }}>This kind of file cannot be shown in the browser.</Typography>
                  <Button variant="contained" size="small" startIcon={<DownloadIcon />} onClick={() => onDownload(file)}>Download to open it</Button>
                </Stack>
              )}
            </Box>
            <Box sx={{ p: 2, borderLeft: { md: `1px solid ${tokens.line}` }, overflow: 'auto' }}>
              <Stack spacing={1.25}>
                <Box><Status f={file} /></Box>
                {[['Folder', folderTitle(file.section)], ['Checklist row', rowTitle(file.section, file.row) || 'In the folder (no row)'],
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

  useEffect(() => { const t = setTimeout(() => setDebouncedQ(q.trim()), 300); return () => clearTimeout(t); }, [q]);

  const comps = useQuery({
    queryKey: ['explorer', 'companies'],
    queryFn: async () => { const r = await explorerService.companies(); if (!r.ok) throw new Error(r.error); return r.items; },
    staleTime: 60_000,
  });
  const files = useQuery({
    queryKey: ['explorer', 'files', company?.entity_id],
    queryFn: async () => { const r = await explorerService.files(company!.entity_id); if (!r.ok) throw new Error(r.error); return r.items; },
    enabled: !!company, staleTime: 60_000,
  });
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

  const folderFiles = useMemo(() => {
    const words = inFolderQ.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return (files.data || []).filter((f) => (!folder || f.section === folder)
      && words.every((w) => `${f.entry.name} ${rowTitle(f.section, f.row)} ${periodText(f.entry.period)}`.toLowerCase().includes(w)));
  }, [files.data, folder, inFolderQ]);
  const perFolder = useMemo(() => {
    const m: Record<string, { n: number; review: number }> = {};
    (files.data || []).forEach((f) => {
      const x = (m[f.section] = m[f.section] || { n: 0, review: 0 });
      x.n += 1; if (needsReview(f.entry)) x.review += 1;
    });
    return m;
  }, [files.data]);
  const tiles = useMemo(() => [
    ...REQ_DOCS.map((f) => ({ k: f.k, t: f.t })),
    ...UNSORTED.filter((u) => perFolder[u.k]),
    ...Object.keys(perFolder).filter((k) => !FOLDER_TITLE[k] || k === 'other').map((k) => ({ k, t: folderTitle(k) })),
  ], [perFolder]);

  const pickCompany = (c: ExplorerCompany) => { setCompany(c); setFolder(null); setInFolderQ(''); setQ(''); setNeedsOnly(false); };
  const download = async (f: ExplorerFile) => {
    const r = await documentsService.download(f.entry);
    if (!r.ok) setToast({ sev: 'error', msg: r.error || 'The download failed.' });
  };
  const downloadAll = async () => {
    if (!company) return;
    setZipBusy(true);
    const r = await documentsService.downloadAll(company.entity_id, company.name);
    setZipBusy(false);
    if (!r.ok) setToast({ sev: 'error', msg: r.error || 'The download failed.' });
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
            onChange={(e) => setCompQ(e.target.value)} inputProps={{ 'aria-label': 'Filter companies' }} />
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
            value={q} onChange={(e) => setQ(e.target.value)} inputProps={{ 'aria-label': 'Search all documents' }}
            InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment>,
              endAdornment: q ? <InputAdornment position="end"><IconButton size="small" aria-label="Clear search" onClick={() => setQ('')}><CloseIcon fontSize="small" /></IconButton></InputAdornment> : undefined }} />
          <FormControlLabel sx={{ whiteSpace: 'nowrap', mr: 0 }}
            control={<Switch size="small" checked={needsOnly} onChange={(e) => setNeedsOnly(e.target.checked)} />}
            label={<Typography sx={{ fontSize: 13 }}>Needs review only</Typography>} />
        </Stack>

        {searching ? (
          <Box>
            <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
              {search.isLoading ? 'Searching…' : `${search.data?.items.length ?? 0} file(s)${debouncedQ ? ` matching “${debouncedQ}”` : ''}${needsOnly ? ' waiting for review' : ''}, across all companies you can see`}
              {search.data && !search.data.complete ? ' — showing the newest; narrow the search to see the rest' : ''}
            </Typography>
            {search.error && <Alert severity="error" sx={{ fontSize: 12.5, mb: 1 }}>{String((search.error as Error).message)}</Alert>}
            {!!search.data?.items.length && <FileTable files={search.data.items} withCompany onOpen={setOpen} onDownload={(f) => void download(f)} />}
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
                {folder && <Typography sx={{ fontWeight: 700 }}>{folderTitle(folder)}</Typography>}
              </Breadcrumbs>
              <Stack direction="row" spacing={1}>
                <Button size="small" variant="outlined" startIcon={<FolderOpenIcon />}
                  onClick={() => setRegister({ code: company.code, entityId: company.entity_id })}>Data Register</Button>
                <Button size="small" variant="outlined" startIcon={<DownloadIcon />} disabled={zipBusy} onClick={() => void downloadAll()}>
                  {zipBusy ? 'Preparing zip…' : 'Download all'}
                </Button>
              </Stack>
            </Stack>
            {files.error && <Alert severity="error" sx={{ fontSize: 12.5, mb: 1 }}>{String((files.error as Error).message)}</Alert>}
            {files.isLoading && <Typography sx={{ fontSize: 13, color: tokens.muted }}>Opening the company's folders…</Typography>}

            {!folder && files.data && files.data.length === 0 && (
              <Alert severity="info" sx={{ fontSize: 12.5, mb: 1.25 }}>
                Nothing on file for {company.name} yet. Upload in its <b>Data Register</b>, or connect the mailbox
                or Drive folder its documents come from.
              </Alert>
            )}
            {!folder && files.data && (
              <>
                <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(210px, 1fr))', gap: 1.25 }}>
                  {tiles.map((t) => {
                    const x = perFolder[t.k];
                    const empty = !x?.n;
                    return (
                      <Paper key={t.k} variant="outlined" role="button" tabIndex={empty ? -1 : 0} aria-disabled={empty}
                        onClick={() => { if (!empty) setFolder(t.k); }}
                        onKeyDown={(e) => { if (e.key === 'Enter' && !empty) setFolder(t.k); }}
                        sx={{ p: 1.25, borderRadius: 2, display: 'flex', gap: 1, alignItems: 'center', cursor: empty ? 'default' : 'pointer',
                          opacity: empty ? 0.5 : 1, '&:hover, &:focus-visible': empty ? {} : { borderColor: tokens.teal, bgcolor: '#F0F7F6', outline: 'none' } }}>
                        <FolderIcon sx={{ color: empty ? tokens.muted : UNSORTED.some((u) => u.k === t.k) ? tokens.am : '#E0A82E', fontSize: 30 }} />
                        <Box sx={{ minWidth: 0 }}>
                          <Typography sx={{ fontSize: 13, fontWeight: 600, lineHeight: 1.25 }}>{t.t}</Typography>
                          <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                            {empty ? 'Empty' : `${x.n} file${x.n === 1 ? '' : 's'}`}
                            {x?.review ? <span style={{ color: '#8A5D0F', fontWeight: 700 }}> · {x.review} to review</span> : null}
                          </Typography>
                        </Box>
                      </Paper>
                    );
                  })}
                </Box>
                {(files.data.length > 0) && (
                  <Box sx={{ mt: 2 }}>
                    <Typography sx={{ fontSize: 13, fontWeight: 700, mb: 0.75 }}>Latest files</Typography>
                    <FileTable files={[...files.data].sort((a, b) => b.uploadedAt.localeCompare(a.uploadedAt)).slice(0, 8)}
                      onOpen={setOpen} onDownload={(f) => void download(f)} />
                  </Box>
                )}
              </>
            )}

            {folder && files.data && (
              <>
                <TextField size="small" placeholder={`Filter ${folderFiles.length} file(s) in this folder`} value={inFolderQ}
                  onChange={(e) => setInFolderQ(e.target.value)} sx={{ mb: 1, minWidth: { sm: 340 } }} inputProps={{ 'aria-label': 'Filter files in this folder' }} />
                {folderFiles.length ? <FileTable files={folderFiles} onOpen={setOpen} onDownload={(f) => void download(f)} />
                  : <Typography sx={{ fontSize: 13, color: tokens.muted }}>No file matches.</Typography>}
              </>
            )}
          </Box>
        )}
      </Box>

      <PreviewDrawer file={open} onClose={() => setOpen(null)} onDownload={(f) => void download(f)} onOpenRegister={openRegister} />
      {register && (
        <DataRegisterDialog code={register.code} entityId={register.entityId} open onClose={() => { setRegister(null); void files.refetch(); void comps.refetch(); }} />
      )}
      <Snackbar open={!!toast} autoHideDuration={6000} onClose={() => setToast(null)}>
        {toast ? <Alert severity={toast.sev} onClose={() => setToast(null)}>{toast.msg}</Alert> : undefined}
      </Snackbar>
    </Box>
  );
}

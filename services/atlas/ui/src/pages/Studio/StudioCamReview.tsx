import { useEffect, useMemo, useState } from 'react';
import {
  Alert, Box, Button, Checkbox, Chip, CircularProgress, Dialog, DialogContent, DialogTitle,
  IconButton, MenuItem, Select, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import RestartAltIcon from '@mui/icons-material/RestartAlt';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import { tokens } from '../../theme';
import ChatMarkdown from './ChatMarkdown';
import {
  type CamDocFull, type CamPack, camStudio, errText, fmt,
} from '../../services/studioService';

/**
 * Review before writing: every document's text exactly as the CAM will read it, page by
 * page and laid out (tables as tables), with an editor. The Admin can correct a page,
 * remove a page, leave a whole document out, or reset it to what was read — and the CAM is
 * written from exactly what is left.
 */

interface Page { n: string; body: string }

/** The text split at DocRAG's "[page N]" markers; text before the first is kept apart. */
export function splitPages(text: string): { pre: string; pages: Page[] } {
  const re = /^\[page (\d+)\][ \t]*$/gm;
  const marks = [...text.matchAll(re)];
  if (!marks.length) return { pre: '', pages: [{ n: '', body: text.trim() }] };
  const pages = marks.map((m, i) => ({
    n: m[1],
    body: text.slice((m.index ?? 0) + m[0].length, marks[i + 1]?.index ?? text.length).trim(),
  }));
  return { pre: text.slice(0, marks[0].index ?? 0).trim(), pages };
}

export function joinPages(pre: string, pages: Page[]): string {
  return [pre, ...pages.map((p) => (p.n ? `[page ${p.n}]\n\n${p.body.trim()}` : p.body.trim()))]
    .filter((x) => x.trim()).join('\n\n');
}

const shortName = (name: string) => name.split(' / ').slice(-1)[0];

export default function StudioCamReview({ pack, open, onClose, onChanged }: {
  pack: CamPack; open: boolean; onClose: () => void; onChanged: () => void;
}) {
  const [key, setKey] = useState<string>(pack.documents[0]?.key || '');
  const [doc, setDoc] = useState<CamDocFull | null>(null);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(0);
  const [mode, setMode] = useState<'read' | 'edit'>('read');
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [filter, setFilter] = useState('');

  const split = useMemo(() => (doc ? splitPages(doc.text) : { pre: '', pages: [] }), [doc]);
  const current = split.pages[Math.min(page, Math.max(0, split.pages.length - 1))];
  const dirty = mode === 'edit' && current && draft.trim() !== current.body.trim();

  useEffect(() => {
    if (!open || !key) return;
    let live = true;
    setLoading(true); setErr(null);
    camStudio.doc(pack.id, key).then((d) => { if (live) { setDoc(d); setPage(0); setMode('read'); } })
      .catch((e) => live && setErr(errText(e)))
      .finally(() => live && setLoading(false));
    return () => { live = false; };
  }, [open, key, pack.id]);

  useEffect(() => { setDraft(current?.body || ''); }, [current?.body, page]); // eslint-disable-line react-hooks/exhaustive-deps

  const leave = (then: () => void) => {
    if (dirty && !window.confirm('This page has changes that are not saved. Discard them?')) return;
    setMode('read');
    then();
  };

  async function apply(body: { text?: string; excluded?: boolean; reset?: boolean }) {
    if (!doc) return;
    setSaving(true); setErr(null);
    try {
      const d = await camStudio.editDoc(pack.id, doc.key, body);
      setDoc(d);
      onChanged();
      return d;
    } catch (e) {
      setErr(errText(e));
      return null;
    } finally {
      setSaving(false);
    }
  }

  async function savePage() {
    if (!current) return;
    const pages = split.pages.map((p, i) => (i === page ? { ...p, body: draft } : p));
    if (await apply({ text: joinPages(split.pre, pages) })) setMode('read');
  }

  async function removePage() {
    if (!current || split.pages.length < 2) return;
    if (!window.confirm(`Remove ${current.n ? `page ${current.n}` : 'this part'} from what the CAM reads?`)) return;
    const pages = split.pages.filter((_, i) => i !== page);
    if (await apply({ text: joinPages(split.pre, pages) })) {
      setPage((p) => Math.max(0, Math.min(p, pages.length - 1)));
      setMode('read');
    }
  }

  const shown = pack.documents.filter((d) => !filter.trim()
    || d.name.toLowerCase().includes(filter.trim().toLowerCase()));

  return (
    <Dialog open={open} onClose={() => leave(onClose)} fullScreen>
      <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1, py: 1, fontSize: 16,
        borderBottom: `1px solid ${tokens.line}` }}>
        Review what the CAM will read
        <Typography sx={{ fontSize: 12.5, color: tokens.muted, ml: 1 }}>
          {pack.included} of {pack.documents.length} documents in · {pack.edited} edited ·{' '}
          {fmt(pack.chars)} characters
        </Typography>
        <IconButton sx={{ ml: 'auto' }} onClick={() => leave(onClose)}><CloseIcon /></IconButton>
      </DialogTitle>
      <DialogContent sx={{ p: 0, display: 'flex', minHeight: 0 }}>
        {/* The documents */}
        <Box sx={{ width: 330, flexShrink: 0, borderRight: `1px solid ${tokens.line}`, bgcolor: '#F7F9FA',
          display: 'flex', flexDirection: 'column' }}>
          <Box sx={{ p: 1 }}>
            <TextField size="small" fullWidth placeholder="Find a document" value={filter}
              onChange={(e) => setFilter(e.target.value)} />
            <Typography sx={{ fontSize: 11, color: tokens.muted, mt: 0.6 }}>
              Untick a document to leave it out of the CAM.
            </Typography>
          </Box>
          <Box sx={{ flex: 1, overflowY: 'auto', px: 0.5 }}>
            {shown.map((d) => (
              <Box key={d.key} onClick={() => d.key !== key && leave(() => setKey(d.key))}
                sx={{ display: 'flex', alignItems: 'flex-start', gap: 0.3, px: 0.5, py: 0.5, borderRadius: 1,
                  cursor: 'pointer', bgcolor: d.key === key ? '#E3EEEC' : 'transparent',
                  opacity: d.excluded ? 0.55 : 1, '&:hover': { bgcolor: d.key === key ? '#E3EEEC' : '#EDF2F3' } }}>
                <Tooltip title={d.excluded ? 'Put it back in the CAM' : 'Leave it out of the CAM'}>
                  <Checkbox size="small" checked={!d.excluded} sx={{ p: 0.4 }}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => {
                      void camStudio.editDoc(pack.id, d.key, { excluded: !e.target.checked })
                        .then((nd) => { if (nd.key === doc?.key) setDoc(nd); onChanged(); })
                        .catch((er) => setErr(errText(er)));
                    }} />
                </Tooltip>
                <Box sx={{ minWidth: 0, flex: 1 }}>
                  <Tooltip title={d.name}>
                    <Typography sx={{ fontSize: 12.8, fontWeight: 600, overflow: 'hidden',
                      textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                      textDecoration: d.excluded ? 'line-through' : 'none' }}>{shortName(d.name)}</Typography>
                  </Tooltip>
                  <Typography sx={{ fontSize: 11, color: tokens.muted }}>
                    {d.pages ? `${d.pages} pages · ` : ''}{fmt(d.chars)} chars
                    {d.edited && <Box component="span" sx={{ color: tokens.warn, fontWeight: 700 }}> · edited</Box>}
                    {!!d.warnings.length && <Box component="span" sx={{ color: tokens.warn }}> · ⚠ {d.warnings.length}</Box>}
                  </Typography>
                </Box>
              </Box>
            ))}
          </Box>
          {!!pack.skipped.length && (
            <Box sx={{ p: 1, borderTop: `1px solid ${tokens.line}`, maxHeight: 160, overflowY: 'auto' }}>
              <Typography sx={{ fontSize: 11.5, fontWeight: 700, color: tokens.bad }}>
                Not read ({pack.skipped.length})
              </Typography>
              {pack.skipped.map((s, i) => (
                <Typography key={i} sx={{ fontSize: 11 }}>{shortName(s.file)} — {s.reason}</Typography>
              ))}
            </Box>
          )}
        </Box>

        {/* The document */}
        <Box sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
          {err && <Alert severity="warning" onClose={() => setErr(null)} sx={{ borderRadius: 0 }}>{err}</Alert>}
          {loading || !doc ? (
            <Box sx={{ p: 3 }}>{loading ? <CircularProgress size={20} /> : 'Choose a document.'}</Box>
          ) : (
            <>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', px: 2, py: 1,
                borderBottom: `1px solid ${tokens.line}` }}>
                <Box sx={{ minWidth: 0, flex: '1 1 260px' }}>
                  <Typography sx={{ fontSize: 14, fontWeight: 700, overflow: 'hidden',
                    textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={doc.name}>{doc.name}</Typography>
                  <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                    Read by {doc.via}{doc.doc_type ? ` as ${doc.doc_type.replace(/_/g, ' ')}` : ''}
                    {' · '}{fmt(doc.chars)} characters
                  </Typography>
                </Box>
                {doc.excluded && <Chip size="small" color="default" label="left out of the CAM" />}
                {doc.edited && <Chip size="small" color="warning" label="edited" />}
                <Button size="small" variant="outlined" disabled={saving}
                  onClick={() => void apply({ excluded: !doc.excluded })}>
                  {doc.excluded ? 'Put back in the CAM' : 'Leave out of the CAM'}
                </Button>
                {doc.edited && (
                  <Button size="small" startIcon={<RestartAltIcon />} disabled={saving}
                    onClick={() => { if (window.confirm('Undo every edit to this document?')) void apply({ reset: true }); }}>
                    Reset to what was read
                  </Button>
                )}
              </Box>
              {!!doc.warnings.length && (
                <Alert severity="warning" sx={{ borderRadius: 0, fontSize: 12 }}>
                  {doc.warnings.join(' · ')}
                </Alert>
              )}
              {/* Page bar */}
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, px: 2, py: 0.6,
                borderBottom: `1px solid ${tokens.line}`, bgcolor: '#FAFBFB' }}>
                <IconButton size="small" disabled={page <= 0} onClick={() => leave(() => setPage(page - 1))}>
                  <ChevronLeftIcon fontSize="small" />
                </IconButton>
                {split.pages.length > 1 ? (
                  <Select size="small" value={page} sx={{ fontSize: 12.5 }}
                    onChange={(e) => { const v = Number(e.target.value); leave(() => setPage(v)); }}>
                    {split.pages.map((p, i) => (
                      <MenuItem key={i} value={i} sx={{ fontSize: 12.5 }}>
                        {p.n ? `Page ${p.n}` : `Part ${i + 1}`} of {split.pages.length}
                      </MenuItem>
                    ))}
                  </Select>
                ) : <Typography sx={{ fontSize: 12.5 }}>{current?.n ? `Page ${current.n}` : 'Whole document'}</Typography>}
                <IconButton size="small" disabled={page >= split.pages.length - 1}
                  onClick={() => leave(() => setPage(page + 1))}>
                  <ChevronRightIcon fontSize="small" />
                </IconButton>
                <ToggleButtonGroup size="small" exclusive value={mode} sx={{ ml: 1 }}
                  onChange={(_, v) => v && (v === 'read' ? leave(() => setMode('read')) : setMode('edit'))}>
                  <ToggleButton value="read" sx={{ textTransform: 'none', py: 0.2 }}>Read</ToggleButton>
                  <ToggleButton value="edit" sx={{ textTransform: 'none', py: 0.2 }}>Edit</ToggleButton>
                </ToggleButtonGroup>
                <Box sx={{ ml: 'auto', display: 'flex', gap: 0.5 }}>
                  {split.pages.length > 1 && (
                    <Button size="small" color="error" startIcon={<DeleteOutlineIcon />} disabled={saving}
                      onClick={() => void removePage()}>Remove this page</Button>
                  )}
                  {mode === 'edit' && (
                    <>
                      <Button size="small" disabled={!dirty || saving}
                        onClick={() => setDraft(current?.body || '')}>Undo changes</Button>
                      <Button size="small" variant="contained" disabled={!dirty || saving}
                        onClick={() => void savePage()}>
                        {saving ? <CircularProgress size={14} sx={{ color: '#fff' }} /> : 'Save page'}
                      </Button>
                    </>
                  )}
                </Box>
              </Box>
              <Box sx={{ flex: 1, overflowY: 'auto', px: 3, py: 2, opacity: doc.excluded ? 0.6 : 1 }}>
                {mode === 'read' ? (
                  <Box sx={{ maxWidth: 980, fontSize: 13.5,
                    '& table': { fontSize: 12.5 } }}>
                    {current?.body ? <ChatMarkdown text={current.body} />
                      : <Typography sx={{ color: tokens.muted }}>This page is empty.</Typography>}
                  </Box>
                ) : (
                  <>
                    <Typography sx={{ fontSize: 11.5, color: tokens.muted, mb: 0.8 }}>
                      The page as text (Markdown: tables are rows of | cells |). Correct figures, delete
                      lines that should not be read, then Save page — the CAM reads exactly this.
                    </Typography>
                    <TextField fullWidth multiline minRows={20} value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                      InputProps={{ sx: { fontSize: 12.5, fontFamily: 'ui-monospace, Menlo, Consolas, monospace',
                        bgcolor: dirty ? '#FFFBF0' : '#fff' } }} />
                  </>
                )}
              </Box>
            </>
          )}
        </Box>
      </DialogContent>
    </Dialog>
  );
}

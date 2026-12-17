import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Box, Button, Chip, CircularProgress, Dialog, DialogContent, IconButton, InputAdornment,
  Paper, Radio, Snackbar, Stack, TextField, Tooltip, Typography, useMediaQuery, useTheme,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import SearchIcon from '@mui/icons-material/Search';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import UndoIcon from '@mui/icons-material/Undo';
import RefreshIcon from '@mui/icons-material/Refresh';
import ArrowBackIcon from '@mui/icons-material/ArrowBack';
import {
  REQ_DOCS, duplicatesService, type DupCompany, type DupDoc, type DupGroup,
} from '../../services/documentsService';
import { tokens } from '../../theme';

/**
 * Tools → Duplicates (release 401).
 *
 * PRISM keeps ONE copy of each document per company, by what the file says — not its
 * bytes. Exact copies (the same cells or text: a "(2)" download, the same file from mail
 * and from Drive) are folded into the best copy on their own; each can be put back here.
 * Two things only a person can settle wait under "To check": scans whose pages all look
 * the same (PRISM cannot read a scan, so it never folds one by itself), and files with
 * the same name but different content (which one is current?).
 */

const FOLDER: Record<string, string> = Object.fromEntries([
  ...REQ_DOCS.map((f) => [f.k, f.t]), ['From email', 'Not sorted yet — from e-mail'], ['From Drive', 'Other — from Drive']]);
const rowName = (sec?: string | null, row?: string | null) =>
  (row ? REQ_DOCS.find((f) => f.k === sec)?.d.find((d) => d.k === row)?.n : undefined) || '';
const where = (d: DupDoc) => [FOLDER[d.section || ''] || d.section || 'No folder', rowName(d.section, d.row)].filter(Boolean).join(' › ');
const size = (n?: number | null) => (!n ? '' : n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`);
const day = (iso?: string | null) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
};
const SOURCE: Record<string, string> = { email: 'E-mail', drive: 'Drive', upload: 'Uploaded' };
const HOW: Record<string, string> = { content: 'Same content as', bytes: 'The same file as', person: 'Removed by a person, kept',
  'older version': 'An older version of', 'same scan': 'The same scan as' };

function Meta({ d }: { d: DupDoc }) {
  return (
    <Typography sx={{ fontSize: 11.8, color: tokens.muted }}>
      {[where(d), size(d.size), d.modified ? `saved ${day(d.modified)}` : '', `filed ${day(d.at)}`,
        d.sources.map((s) => SOURCE[s] || s).join(' + ')].filter(Boolean).join(' · ')}
      {d.repaired && <Box component="span" sx={{ color: tokens.ok, fontWeight: 600 }}> · repaired ({d.repaired})</Box>}
    </Typography>
  );
}

function OpenButton({ d, onError }: { d: DupDoc; onError: (m: string) => void }) {
  return (
    <Tooltip title="Open in a new tab">
      <IconButton size="small" aria-label={`Open ${d.filename || d.title}`}
        onClick={async (e) => { e.stopPropagation(); const r = await duplicatesService.open(d); if (!r.ok) onError(r.error || 'Could not open it.'); }}>
        <OpenInNewIcon fontSize="small" />
      </IconButton>
    </Tooltip>
  );
}

function GroupCard({ g, busy, onKeep, onNotSame, onError }: {
  g: DupGroup; busy: boolean; onKeep: (keep: string, remove: string[]) => void; onNotSame: (ids: string[]) => void;
  onError: (m: string) => void;
}) {
  const [keep, setKeep] = useState(g.suggested_keep);
  const scan = g.kind === 'scan';
  return (
    <Paper variant="outlined" sx={{ borderRadius: 2, p: 1.5 }}>
      <Typography sx={{ fontSize: 13.5, fontWeight: 700 }}>
        {scan ? 'These scans look the same' : 'Same name, different content — which one is current?'}
      </Typography>
      <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 1 }}>
        {scan ? 'The pages look alike, but not closely enough for PRISM to be sure (or it is a one-page form). Open them, pick the one to keep.'
          : 'PRISM could not tell which is current (no saved date, or too different). Keep the current one — or say they are different documents.'}
      </Typography>
      <Stack spacing={0.5}>
        {g.documents.map((d) => (
          <Box key={d.id} onClick={() => setKeep(d.id)} role="radio" aria-checked={keep === d.id} tabIndex={0}
            onKeyDown={(e) => { if (e.key === ' ' || e.key === 'Enter') setKeep(d.id); }}
            sx={{ display: 'flex', alignItems: 'center', gap: 1, p: 0.75, borderRadius: 1.5, cursor: 'pointer',
              border: `1px solid ${keep === d.id ? tokens.tealHi : tokens.line}`, bgcolor: keep === d.id ? '#F0F8F6' : 'transparent' }}>
            <Radio size="small" checked={keep === d.id} tabIndex={-1} sx={{ p: 0.5 }} />
            <Box sx={{ minWidth: 0, flex: 1 }}>
              <Typography sx={{ fontSize: 13.2, fontWeight: 600, overflowWrap: 'anywhere' }}>
                {d.filename || d.title}
                {d.id === g.suggested_keep && <Chip size="small" label="suggested" sx={{ ml: 1, height: 18, fontSize: 10.5 }} />}
                {d.status === 'Verified' && <Chip size="small" color="success" label="accepted" sx={{ ml: 0.5, height: 18, fontSize: 10.5 }} />}
              </Typography>
              <Meta d={d} />
            </Box>
            {scan && d.alike != null && (
              <Typography sx={{ fontSize: 11.5, color: tokens.muted, whiteSpace: 'nowrap', display: { xs: 'none', sm: 'block' } }}>
                {Math.round(d.alike * 100)}% alike
              </Typography>
            )}
            {!scan && d.similar != null && (
              <Typography sx={{ fontSize: 11.5, color: tokens.muted, whiteSpace: 'nowrap', display: { xs: 'none', sm: 'block' } }}
                title="How much of its content it shares with the suggested one">
                {Math.round(d.similar * 100)}% the same
              </Typography>
            )}
            <OpenButton d={d} onError={onError} />
          </Box>
        ))}
      </Stack>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ mt: 1.2 }}>
        <Button size="small" variant="contained" disabled={busy}
          onClick={() => onKeep(keep, g.documents.filter((d) => d.id !== keep).map((d) => d.id))}>
          Keep the selected one, remove {g.documents.length === 2 ? 'the other' : `the other ${g.documents.length - 1}`}
        </Button>
        <Button size="small" disabled={busy} onClick={() => onNotSame(g.documents.map((d) => d.id))}>
          They are different documents
        </Button>
      </Stack>
    </Paper>
  );
}

function CompanyPanel({ company, onChanged, onBack }: { company: DupCompany; onChanged: () => void; onBack?: () => void }) {
  const [folded, setFolded] = useState<DupDoc[]>([]);
  const [check, setCheck] = useState<DupGroup[]>([]);
  const [reading, setReading] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    const r = await duplicatesService.company(company.entity_id);
    setLoading(false);
    if (!r.ok) { setErr(r.error || 'Could not load.'); return; }
    setErr(null); setFolded(r.folded); setCheck(r.check); setReading(r.stillReading);
  };
  useEffect(() => { void load(); }, [company.entity_id]); // eslint-disable-line react-hooks/exhaustive-deps

  // Files not read yet cannot be compared: read them now, a batch at a time, while the
  // company is open — exact copies are then put away and only real questions remain.
  const [autoRead, setAutoRead] = useState<{ left: number; done: number } | null>(null);
  const stop = useRef(false);
  useEffect(() => () => { stop.current = true; }, []);
  useEffect(() => {
    if (loading || !reading || autoRead || busy) return;
    stop.current = false;
    void (async () => {
      let left = reading; let done = 0;
      setAutoRead({ left, done });
      for (let round = 0; round < 60 && left > 0 && !stop.current; round += 1) {
        const r = await duplicatesService.check(company.entity_id);
        if (!r.ok) { setErr(r.error || 'Reading the files stopped.'); break; }
        done += r.read || 0;
        const before = left; left = r.stillReading || 0;
        setAutoRead({ left, done });
        if (!r.read && left >= before) break;          // nothing moved: do not spin
      }
      setAutoRead(null);
      if (!stop.current) { await load(); onChanged(); }
    })();
  }, [loading, reading, company.entity_id]); // eslint-disable-line react-hooks/exhaustive-deps

  const act = async (fn: () => Promise<{ ok: boolean; error?: string }>, done: string) => {
    setBusy(true);
    const r = await fn();
    setBusy(false);
    if (!r.ok) { setErr(r.error || 'That did not work.'); return; }
    setNote(done); await load(); onChanged();
  };
  const checkNow = async () => {
    setBusy(true);
    const r = await duplicatesService.check(company.entity_id);
    setBusy(false);
    if (!r.ok) { setErr(r.error || 'The check did not finish.'); return; }
    setNote(`Read ${r.read} file${r.read === 1 ? '' : 's'} · ${r.folded} cop${r.folded === 1 ? 'y' : 'ies'} folded`
      + (r.stillReading ? ` · ${r.stillReading} still to read — press again` : ''));
    await load(); onChanged();
  };

  return (
    <Box sx={{ minWidth: 0 }}>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 1.5 }}>
        {onBack && <IconButton aria-label="Back to companies" onClick={onBack}><ArrowBackIcon /></IconButton>}
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography noWrap sx={{ fontSize: 16, fontWeight: 700 }}>{company.name}</Typography>
          <Typography sx={{ fontSize: 12, color: tokens.muted }}>
            {company.code}{reading && !autoRead ? ` · ${reading} of its files not read yet` : ''}
          </Typography>
        </Box>
        <Button size="small" variant="outlined" startIcon={busy ? <CircularProgress size={14} /> : <RefreshIcon />}
          disabled={busy} onClick={() => void checkNow()}>Check now</Button>
      </Stack>
      {err && <Alert severity="error" onClose={() => setErr(null)} sx={{ mb: 1.5 }}>{err}</Alert>}
      {autoRead && (
        <Alert severity="info" icon={<CircularProgress size={16} />} sx={{ mb: 1.5 }}>
          Reading this company's files to find the copies — {autoRead.done} read, {autoRead.left} to go.
          Exact copies are put away as soon as they are read.
        </Alert>
      )}
      {loading ? <CircularProgress size={22} /> : (
        <Stack spacing={2.5}>
          <Box>
            <Typography sx={{ fontSize: 12, fontWeight: 700, letterSpacing: '.05em', textTransform: 'uppercase', color: tokens.muted, mb: 1 }}>
              To check ({check.length})
            </Typography>
            {check.length === 0
              ? <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing to check — no look-alike scans or same-name versions.</Typography>
              : (
                <Stack spacing={1.2}>
                  {check.map((g) => (
                    <GroupCard key={g.documents.map((d) => d.id).join('|')} g={g} busy={busy} onError={setErr}
                      onKeep={(keep, remove) => void act(() => duplicatesService.keep(keep, remove),
                        `Kept one, removed ${remove.length} — each can be put back below.`)}
                      onNotSame={(ids) => void act(() => duplicatesService.notSame(ids), 'Noted: they are different. PRISM will not ask again.')} />
                  ))}
                </Stack>
              )}
          </Box>
          <Box>
            <Typography sx={{ fontSize: 12, fontWeight: 700, letterSpacing: '.05em', textTransform: 'uppercase', color: tokens.muted, mb: 0.5 }}>
              Copies and older versions put away ({folded.length})
            </Typography>
            <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 1 }}>
              Exact copies, the same scan saved twice, and older versions of a file PRISM could date. Nothing is deleted — put one back if it should stay.
            </Typography>
            {folded.length === 0
              ? <Typography sx={{ fontSize: 13, color: tokens.muted }}>No copies removed.</Typography>
              : (
                <Paper variant="outlined" sx={{ borderRadius: 2, overflow: 'hidden' }}>
                  {folded.map((d, i) => (
                    <Box key={d.id} sx={{ display: 'flex', alignItems: 'center', gap: 1, px: 1.5, py: 1, borderTop: i ? `1px solid ${tokens.line}` : 0 }}>
                      <Box sx={{ minWidth: 0, flex: 1 }}>
                        <Typography sx={{ fontSize: 13, fontWeight: 600, overflowWrap: 'anywhere' }}>{d.filename || d.title}</Typography>
                        <Meta d={d} />
                        <Typography noWrap sx={{ fontSize: 11.8 }}>
                          {HOW[d.folded?.how || ''] || 'A copy of'} <b>{d.kept?.filename || d.kept?.title || 'the copy kept'}</b>
                          {d.kept ? <span style={{ color: tokens.muted }}> · {where(d.kept)}</span> : null}
                        </Typography>
                      </Box>
                      <OpenButton d={d} onError={setErr} />
                      <Button size="small" startIcon={<UndoIcon />} disabled={busy}
                        onClick={() => void act(() => duplicatesService.unfold(d.id), 'Put back. PRISM will not fold these two again.')}>
                        Put back
                      </Button>
                    </Box>
                  ))}
                </Paper>
              )}
          </Box>
        </Stack>
      )}
      <Snackbar open={!!note} autoHideDuration={5000} onClose={() => setNote(null)} message={note || ''} />
    </Box>
  );
}

export default function DuplicatesDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const theme = useTheme();
  const phone = useMediaQuery(theme.breakpoints.down('md'));
  const [items, setItems] = useState<DupCompany[]>([]);
  const [reading, setReading] = useState(0);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [q, setQ] = useState('');
  const [sel, setSel] = useState<DupCompany | null>(null);

  const load = async (keepSel = true) => {
    setLoading(true);
    const r = await duplicatesService.overview();
    setLoading(false);
    if (!r.ok) { setErr(r.error || 'Could not load.'); return; }
    setErr(null); setItems(r.items); setReading(r.stillReading);
    if (!keepSel) setSel(null);
  };
  useEffect(() => { if (open) void load(false); }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    return items.filter((c) => words.every((w) => `${c.name} ${c.code}`.toLowerCase().includes(w)));
  }, [items, q]);
  const totals = useMemo(() => ({ check: items.reduce((n, c) => n + c.to_check, 0), folded: items.reduce((n, c) => n + c.folded, 0) }), [items]);

  const list = (
    <Box sx={{ minWidth: 0 }}>
      <TextField size="small" fullWidth placeholder="Find a company" value={q} onChange={(e) => setQ(e.target.value)}
        InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment> }} sx={{ mb: 1 }} />
      {loading && <CircularProgress size={20} />}
      {!loading && shown.length === 0 && (
        <Typography sx={{ fontSize: 13, color: tokens.muted, p: 1 }}>
          {items.length ? 'No company matches.' : 'No duplicates found yet.'}
        </Typography>
      )}
      <Stack spacing={0.5}>
        {shown.map((c) => (
          <Box key={c.entity_id} role="button" tabIndex={0} onClick={() => setSel(c)}
            onKeyDown={(e) => { if (e.key === 'Enter') setSel(c); }}
            sx={{ p: 1, borderRadius: 1.5, cursor: 'pointer', border: `1px solid ${sel?.entity_id === c.entity_id ? tokens.tealHi : tokens.line}`,
              bgcolor: sel?.entity_id === c.entity_id ? '#F0F8F6' : tokens.card, '&:hover': { borderColor: tokens.tealHi } }}>
            <Typography noWrap sx={{ fontSize: 13.2, fontWeight: 600 }}>{c.name}</Typography>
            <Stack direction="row" spacing={0.5} sx={{ mt: 0.4 }}>
              {c.to_check > 0 && <Chip size="small" label={`${c.to_check} to check`} sx={{ height: 20, fontSize: 11, bgcolor: '#FBEFD5', color: '#8A5D0F' }} />}
              {c.folded > 0 && <Chip size="small" label={`${c.folded} cop${c.folded === 1 ? 'y' : 'ies'} removed`} sx={{ height: 20, fontSize: 11 }} />}
            </Stack>
          </Box>
        ))}
      </Stack>
    </Box>
  );

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="lg" fullScreen={phone}>
      <Stack direction="row" alignItems="flex-start" sx={{ px: 2.5, pt: 2, pb: 1 }}>
        <Box sx={{ flex: 1 }}>
          <Typography sx={{ fontSize: 18, fontWeight: 700 }}>Duplicates</Typography>
          <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>
            PRISM keeps one copy of each document. Exact copies are removed on their own (and can be put back);
            look-alike scans and same-name versions wait for you.
            {totals.check || totals.folded ? ` ${totals.check} to check · ${totals.folded} copies removed.` : ''}
            {reading ? ` Still reading ${reading} older files — this list grows as it goes.` : ''}
          </Typography>
        </Box>
        <IconButton aria-label="Close" onClick={onClose}><CloseIcon /></IconButton>
      </Stack>
      <DialogContent sx={{ pt: 1 }}>
        {err && <Alert severity="error" sx={{ mb: 1.5 }}>{err}</Alert>}
        {phone ? (sel ? <CompanyPanel company={sel} onChanged={() => void load()} onBack={() => setSel(null)} /> : list) : (
          <Box sx={{ display: 'grid', gridTemplateColumns: '280px minmax(0,1fr)', gap: 2.5, minHeight: 480 }}>
            <Box sx={{ maxHeight: '70vh', overflow: 'auto', pr: 0.5 }}>{list}</Box>
            {sel ? <CompanyPanel key={sel.entity_id} company={sel} onChanged={() => void load()} />
              : (
                <Stack alignItems="center" justifyContent="center" sx={{ color: tokens.muted, textAlign: 'center', p: 3 }}>
                  <Typography sx={{ fontSize: 14 }}>Pick a company on the left.</Typography>
                </Stack>
              )}
          </Box>
        )}
      </DialogContent>
    </Dialog>
  );
}

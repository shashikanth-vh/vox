/**
 * What PRISM itself holds in a folder, beside the files (release 427).
 *
 *   VOX    the company's whole log — every e-mail, call, meeting and VOX conversation on its
 *          timeline — under one brief of all of it, written with Sarvam. The brief is asked
 *          for when the folder is opened and the log has moved on; PULSE writes it in about
 *          a minute and this screen waits for it.
 *   PULSE  the news about the company: what PULSE filed, and what its search finds for the
 *          company's name now (the same search as the PULSE screen), graded good, bad, ugly.
 *   IRG    the grade's versions.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Box, Button, Chip, Skeleton, Stack, TextField, Typography } from '@mui/material';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { documentsService, type FolderRecord, type LogBrief } from '../../services/documentsService';
import { classify, SEV_LABEL, SEV_OF, tradingName } from '../../services/newsService';
import { pulseService } from '../../services/pulseService';
import { tokens } from '../../theme';

const day = (iso?: string | null) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10)
    : d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
};
const dayTime = (iso?: string | null) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : `${day(iso)}, ${d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })}`;
};
const many = (n: number, one: string, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;

const KIND_MARK: Record<string, { mark: string; bg: string; fg: string }> = {
  email: { mark: 'MAIL', bg: '#E8EEF7', fg: tokens.lend },
  vox: { mark: 'VOX', bg: '#EFE9FA', fg: tokens.synd },
  call: { mark: 'CALL', bg: '#E3F2EE', fg: tokens.teal },
  meeting: { mark: 'MEET', bg: '#FBF1E2', fg: '#8A5A10' },
  message: { mark: 'MSG', bg: '#E3F2EE', fg: tokens.teal },
  note: { mark: 'NOTE', bg: tokens.paper, fg: tokens.muted },
  news: { mark: 'NEWS', bg: '#E3F2EE', fg: tokens.teal },
};
const TONE_BG: Record<string, string> = { ugly: tokens.bad, bad: '#9A6700', good: tokens.ok, policy: tokens.lend };
const SHOWN_AT_FIRST = 40;

/* ------------------------------------------------------------------ the brief */

function BriefList({ title, items, empty }: { title: string; items: string[]; empty: string }) {
  return (
    <Box sx={{ flex: 1, minWidth: 0 }}>
      <Typography sx={{ fontSize: 11.5, fontWeight: 700, color: tokens.muted, textTransform: 'uppercase', letterSpacing: 0.4, mb: 0.5 }}>
        {title}
      </Typography>
      {items.length === 0
        ? <Typography sx={{ fontSize: 13, color: tokens.muted }}>{empty}</Typography>
        : (
          <Box component="ul" sx={{ m: 0, pl: 2.25 }}>
            {items.map((x) => <Typography component="li" key={x} sx={{ fontSize: 13.5, lineHeight: 1.5, mb: 0.35 }}>{x}</Typography>)}
          </Box>
        )}
    </Box>
  );
}

/** The brief of the company's whole log, above the log. */
export function LogBriefPanel({ entityId }: { entityId: string }) {
  const qc = useQueryClient();
  const key = ['explorer', 'brief', entityId];
  const q = useQuery({
    queryKey: key,
    queryFn: () => documentsService.brief(entityId),
    staleTime: 15_000,
    refetchInterval: (query) => ((query.state.data as LogBrief | null | undefined)?.writing ? 5000 : false),
  });
  const b = q.data;
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState('');
  const asked = useRef('');

  const ask = async () => {
    setAsking(true);
    setAskError('');
    const r = await documentsService.askBrief(entityId);
    setAsking(false);
    if (r.ok && r.brief) qc.setQueryData(key, r.brief);
    else setAskError(r.error || 'The request did not go through.');
  };

  // Opened with a log the brief has not read: ask once for this state of the log. A failed
  // attempt is not repeated behind the reader's back — the reason shows, with Try again.
  useEffect(() => {
    if (!b || !b.total || !b.stale || b.writing || b.error) return;
    const state = `${entityId}:${b.total}:${b.covers}:${b.written_at || ''}`;
    if (asked.current === state) return;
    asked.current = state;
    void ask();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entityId, b?.total, b?.stale, b?.writing, b?.error, b?.covers, b?.written_at]);

  if (!b || !b.total) return null;
  const f = b.facts;
  const text = b.brief;
  const span = f.first && f.last ? (day(f.first) === day(f.last) ? day(f.first) : `${day(f.first)} – ${day(f.last)}`) : '';
  const status = b.writing ? (text ? 'Updating' : 'Writing')
    : b.error ? 'Not updated' : b.stale ? 'Behind the log' : 'Up to date';

  return (
    <Box component="section" aria-label="Brief of all interactions"
      sx={{ mb: 2, border: `1px solid ${tokens.line}`, borderRadius: 2, bgcolor: tokens.card, overflow: 'hidden' }}>
      <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1, px: 2, pt: 1.5 }}>
        <Typography component="h3" sx={{ fontSize: 15, fontWeight: 700, color: tokens.ink, mr: 'auto' }}>
          Brief of all {many(b.total, 'interaction')}
        </Typography>
        <Chip size="small" label={status} role="status"
          color={status === 'Up to date' ? 'success' : status === 'Not updated' ? 'warning' : 'default'}
          variant={status === 'Up to date' ? 'filled' : 'outlined'} sx={{ fontSize: 11.5, height: 22 }} />
        {!b.writing && (
          <Button size="small" onClick={() => void ask()} disabled={asking} sx={{ minHeight: 32 }}>
            {b.error ? 'Try again' : text ? 'Write again' : 'Write the brief'}
          </Button>
        )}
      </Box>
      <Typography sx={{ px: 2, pt: 0.25, fontSize: 12.5, color: tokens.muted }}>
        {[span, ...f.kinds.map((k) => `${k.count} ${k.label}${k.count === 1 ? '' : 's'}`),
          f.open ? `${f.open} with a next step` : ''].filter(Boolean).join(' · ')}
      </Typography>

      <Box sx={{ px: 2, py: 1.5 }}>
        {b.error && (
          <Alert severity="warning" sx={{ fontSize: 13, mb: text ? 1.5 : 0 }}>
            {b.error}{text ? ' The brief below is the last one written.' : ''}
          </Alert>
        )}
        {askError && <Alert severity="error" sx={{ fontSize: 13, mb: 1.5 }}>{askError}</Alert>}
        {b.writing && (
          <Typography role="status" sx={{ fontSize: 13, color: tokens.muted, mb: text ? 1.25 : 0.75 }}>
            {b.stuck
              ? 'Still waiting after ten minutes. PULSE writes the brief: check that PULSE is running and has its Sarvam key.'
              : text
                ? `${b.new_since > 0 ? `${many(b.new_since, 'new entry', 'new entries')} since this brief. ` : 'The log changed since this brief. '}Sarvam is writing it again — about a minute.`
                : `Sarvam is reading ${many(b.total, 'entry', 'entries')} — about a minute. The log is below meanwhile.`}
          </Typography>
        )}
        {!text && b.writing && !b.stuck && (
          <Box aria-hidden>
            <Skeleton variant="text" width="96%" /><Skeleton variant="text" width="88%" /><Skeleton variant="text" width="62%" />
          </Box>
        )}
        {!text && !b.writing && !b.error && !askError && (
          <Typography sx={{ fontSize: 13, color: tokens.muted }}>No brief has been written yet.</Typography>
        )}
        {text && (
          <>
            <Typography sx={{ fontSize: 14.5, lineHeight: 1.6, color: tokens.ink, maxWidth: '86ch' }}>{text.brief}</Typography>
            {text.parties.length > 0 && (
              <Box sx={{ mt: 1.75 }}>
                <Typography sx={{ fontSize: 11.5, fontWeight: 700, color: tokens.muted, textTransform: 'uppercase', letterSpacing: 0.4, mb: 0.5 }}>
                  Where it stands with each
                </Typography>
                <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'minmax(120px, 220px) 1fr' }, columnGap: 2, rowGap: { xs: 0.25, sm: 0.6 } }}>
                  {text.parties.map((p) => (
                    <Box key={p.party} sx={{ display: 'contents' }}>
                      <Typography sx={{ fontSize: 13.5, fontWeight: 600, color: tokens.ink, mt: { xs: 0.75, sm: 0 } }}>{p.party}</Typography>
                      <Typography sx={{ fontSize: 13.5, lineHeight: 1.5, color: tokens.ink }}>{p.status}</Typography>
                    </Box>
                  ))}
                </Box>
              </Box>
            )}
            <Stack direction={{ xs: 'column', md: 'row' }} spacing={{ xs: 1.5, md: 3 }} sx={{ mt: 1.75 }}>
              <BriefList title="Open next steps" items={text.open} empty="None open in the log." />
              <BriefList title="To watch" items={text.watch} empty="Nothing flagged in the log." />
            </Stack>
            <Typography sx={{ mt: 1.5, fontSize: 12, color: tokens.muted }}>
              Written{(b.engine || '').startsWith('sarvam') ? ' with Sarvam' : ''} on {dayTime(b.written_at)} from {many(b.covers, 'entry', 'entries')}
              {!b.writing && b.stale && b.new_since > 0 ? ` · ${many(b.new_since, 'entry', 'entries')} added since` : ''}
              . A summary of the log below — open an entry on the company's timeline for its full note.
            </Typography>
          </>
        )}
      </Box>
    </Box>
  );
}

/* ------------------------------------------------------------------ PULSE: the company's news */

const when = (seen: string) => {
  const s = String(seen || '');
  const m = s.match(/^(\d{4})(\d{2})(\d{2})/) || s.match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[1]}-${m[2]}-${m[3]}T00:00:00Z` : undefined;
};

const ENTITY: Record<string, string> = { nbsp: ' ', amp: '&', quot: '"', apos: "'", lt: '<', gt: '>', ndash: '–', mdash: '—', rsquo: '’', lsquo: '‘' };
/** A feed's text as words: its HTML entities read, its tags and doubled spaces gone. */
export const plain = (t: unknown) => String(t ?? '')
  .replace(/<[^>]+>/g, ' ')
  .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(Number(n)))
  .replace(/&([a-z]+);/gi, (m, n) => ENTITY[n.toLowerCase()] ?? m)
  .replace(/\s+/g, ' ').trim();
const squash = (t: string) => t.toLowerCase().replace(/[^a-z0-9]+/g, '');

// Words too common to name a company by themselves: "Quality Bio Green" is not every
// headline with "quality" in it.
const COMMON = new Set(('quality green bio energy energies solar power renewable renewables sustainable sustainability '
  + 'solutions industries enterprises india indian infra capital finance financial tech technologies systems global '
  + 'international national premier prime royal super shree shri sri sai new first united universal advanced modern '
  + 'standard general clean eco natural future smart digital classic supreme perfect excel star golden silver').split(' '));

/**
 * Whether a headline (with its excerpt) names this company. A news search by name also
 * returns its namesakes — "Srichakra Polyplast" brought back TVS Srichakra, the tyre
 * maker, and "Quality Bio Green" brought back Bio Green Med (staging, 30 Dec 2026).
 * It names the company when it carries the first two words of the name together, or the
 * first word alone when that word is the company's own (six letters or more, not a common
 * word) and is not the tail of another firm's name ("TVS Srichakra").
 */
export function namesCompany(company: string): (text: string) => boolean {
  const words = tradingName(company).replace(/\(.*?\)/g, ' ').split(/[^A-Za-z0-9&]+/).filter(Boolean);
  const first = (words[0] || '').toLowerCase();
  const two = words.length >= 2 ? squash(words.slice(0, 2).join('')) : '';
  const own = first.length >= 6 && !COMMON.has(first);
  return (text: string) => {
    if (!first) return true;
    const flat = squash(text);
    if (two ? flat.includes(two) : flat.includes(first)) return true;
    if (!own) return false;
    const re = new RegExp(`\\b${first.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`, 'gi');
    for (let m = re.exec(text); m; m = re.exec(text)) {
      const before = text.slice(0, m.index).trimEnd().split(/\s+/).pop() || '';
      if (!/^[A-Z][A-Z&.]+$/.test(before)) return true;       // not "TVS Srichakra", "JSW Acme"
    }
    return false;
  };
}

/** What PULSE's own search finds for the company now, as entries of the folder: those
 *  that name the company, and the rest of what the search returned. */
async function pulseNews(name: string): Promise<{ items: FolderRecord[]; others: FolderRecord[]; error?: string }> {
  const r = await pulseService.search(name);
  if (!r.ok) return { items: [], others: [], error: r.error };
  const about = namesCompany(name);
  const items: FolderRecord[] = [];
  const others: FolderRecord[] = [];
  for (const a of r.data?.articles || []) {
    const title = plain(a.title || a.headline);
    const url = String(a.url || '');
    if (!title || !/^https?:\/\//i.test(url)) continue;
    const sev: keyof typeof SEV_LABEL = (a.severity && SEV_OF[a.severity]) || classify(title)[0];
    // An excerpt that only repeats the headline says nothing more.
    const excerpt = plain(a.reason || a.snippet || a.description);
    const more = excerpt && !squash(excerpt).startsWith(squash(title).slice(0, 40)) ? excerpt : '';
    const rec: FolderRecord = {
      id: `pulse:${url}`, title, url, at: when(a.seendate || a.when || a.published_at || ''),
      note: [plain(a.source || a.domain), plain(a.via), more].filter(Boolean).join(' · '),
      tone: SEV_LABEL[sev].toLowerCase() as FolderRecord['tone'], kind: 'news', kind_label: 'News',
    };
    (about(`${title}. ${excerpt}`) ? items : others).push(rec);
  }
  return { items, others };
}

/* ------------------------------------------------------------------ the entries of a folder */

function EntryRow({ r }: { r: FolderRecord }) {
  const k = KIND_MARK[r.kind || ''] || { mark: 'PRISM', bg: '#E3F2EE', fg: tokens.teal };
  return (
    <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 1.4, px: 1.5, py: 1, borderTop: `1px solid ${tokens.line}` }}>
      <Box aria-hidden sx={{ width: 34, height: 28, borderRadius: 1, flexShrink: 0, display: 'flex', alignItems: 'center', mt: '1px',
        justifyContent: 'center', bgcolor: k.bg, color: k.fg, fontSize: 9, fontWeight: 800, letterSpacing: 0.2 }}>{k.mark}</Box>
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Typography sx={{ fontSize: 14, lineHeight: 1.45, color: tokens.ink, overflowWrap: 'anywhere' }}>{r.title}</Typography>
        {r.note && <Typography sx={{ fontSize: 12, color: tokens.muted, overflowWrap: 'anywhere' }}>{r.note}</Typography>}
      </Box>
      {r.tone && (
        <Box component="span" sx={{ flexShrink: 0, fontSize: 10.5, fontWeight: 800, letterSpacing: 0.4, textTransform: 'uppercase',
          px: 0.75, py: '1px', mt: '3px', borderRadius: '4px', color: '#fff', bgcolor: TONE_BG[r.tone] || tokens.lend }}>
          {r.tone}
        </Box>
      )}
      {r.url && <Button size="small" href={r.url} target="_blank" rel="noreferrer" sx={{ fontSize: 12, minWidth: 0, flexShrink: 0 }}>Source</Button>}
      <Typography sx={{ fontSize: 12.5, color: tokens.muted, whiteSpace: 'nowrap', flexShrink: 0, mt: '2px' }}>{day(r.at)}</Typography>
    </Box>
  );
}

/** A folder's entries: the log under its brief (VOX), the news (PULSE), the grades (IRG). */
export function FolderEntries({ code, entityId, companyName, records }: {
  code?: string; entityId?: string; companyName?: string; records: FolderRecord[] }) {
  const [kind, setKind] = useState('');
  const [text, setText] = useState('');
  const [all, setAll] = useState(false);
  useEffect(() => { setKind(''); setText(''); setAll(false); }, [code, entityId]);

  const live = useQuery({
    queryKey: ['explorer', 'pulse-news', companyName],
    queryFn: () => pulseNews(companyName!),
    enabled: code === 'in_pulse' && !!companyName && documentsService.live, staleTime: 5 * 60_000, retry: false,
  });

  const byDate = (a: FolderRecord, b: FolderRecord) => (b.at || '').localeCompare(a.at || '');
  const rows = useMemo(() => {
    if (code !== 'in_pulse') return records;
    const seen = new Set(records.map((r) => r.url).filter(Boolean));
    const found = (live.data?.items || []).filter((r) => !seen.has(r.url));
    return [...records.map((r) => ({ ...r, title: plain(r.title), note: plain(r.note) })), ...found].sort(byDate);
  }, [code, records, live.data]);
  // What the search returned that does not name the company: shown apart, never mixed in.
  const others = useMemo(() => {
    if (code !== 'in_pulse') return [];
    const seen = new Set(records.map((r) => r.url).filter(Boolean));
    return (live.data?.others || []).filter((r) => !seen.has(r.url)).sort(byDate);
  }, [code, records, live.data]);
  // Folded away beside news that names the company; open when they are all there is.
  const [othersOpen, setOthersOpen] = useState<boolean | null>(null);
  useEffect(() => { setOthersOpen(null); }, [code, entityId]);
  const showOthers = othersOpen ?? rows.length === 0;

  const kinds = useMemo(() => {
    const n = new Map<string, { label: string; count: number }>();
    for (const r of rows) {
      if (!r.kind) continue;
      const k = n.get(r.kind) || { label: r.kind_label || r.kind, count: 0 };
      k.count += 1;
      n.set(r.kind, k);
    }
    return [...n.entries()].sort((a, b) => b[1].count - a[1].count);
  }, [rows]);
  const words = text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const shown = rows.filter((r) => (!kind || r.kind === kind)
    && words.every((w) => `${r.title} ${r.note || ''}`.toLowerCase().includes(w)));
  const cut = all || words.length > 0 ? shown : shown.slice(0, SHOWN_AT_FIRST);
  const log = code === 'in_vox';
  const news = code === 'in_pulse';

  return (
    <>
      {log && entityId && <LogBriefPanel entityId={entityId} />}
      {news && live.isFetching && rows.length === 0 && (
        <Typography role="status" sx={{ fontSize: 13, color: tokens.muted, mb: 1.5 }}>Searching PULSE for {companyName}…</Typography>
      )}
      {news && live.data?.error && (
        <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1 }}>
          PULSE's search could not be run just now ({live.data.error}); the news it has filed is listed.
        </Typography>
      )}
      {rows.length > 0 && (
        <Box sx={{ mb: 2, border: `1px solid ${tokens.line}`, borderRadius: 1.5, overflow: 'hidden' }}>
          <Box sx={{ bgcolor: tokens.paper, px: 1.5, py: 1, display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1 }}>
            <Typography sx={{ fontSize: 12, fontWeight: 700, color: tokens.muted, mr: 'auto' }}>
              {log ? `The log · ${many(rows.length, 'entry', 'entries')}${rows.length >= 500 ? ', the most recent' : ''}`
                : news ? `News from PULSE · ${rows.length}${live.isFetching ? ' · searching…' : ''}`
                  : `From PRISM · ${rows.length}${rows.length >= 100 ? ' most recent' : ''}`}
            </Typography>
            {log && kinds.length > 1 && (
              <Stack direction="row" spacing={0.5} sx={{ flexWrap: 'wrap', rowGap: 0.5 }} role="group" aria-label="Show one kind of entry">
                <Chip size="small" label={`All ${rows.length}`} color={!kind ? 'primary' : 'default'} variant={!kind ? 'filled' : 'outlined'}
                  onClick={() => setKind('')} aria-pressed={!kind} sx={{ fontSize: 11.5 }} />
                {kinds.map(([k, v]) => (
                  <Chip key={k} size="small" label={`${v.label} ${v.count}`} color={kind === k ? 'primary' : 'default'}
                    variant={kind === k ? 'filled' : 'outlined'} onClick={() => setKind(kind === k ? '' : k)} aria-pressed={kind === k}
                    sx={{ fontSize: 11.5 }} />
                ))}
              </Stack>
            )}
            {rows.length > 8 && (
              <TextField size="small" placeholder={log ? 'Find in the log' : 'Find'} value={text} onChange={(e) => setText(e.target.value)}
                inputProps={{ 'aria-label': log ? 'Find in the log' : 'Find in these entries', autoComplete: 'off' }} sx={{ width: { xs: '100%', sm: 200 }, bgcolor: tokens.card }} />
            )}
          </Box>
          {cut.map((r) => <EntryRow key={r.id} r={r} />)}
          {shown.length === 0 && (
            <Typography sx={{ fontSize: 13, color: tokens.muted, px: 1.5, py: 2, borderTop: `1px solid ${tokens.line}` }}>
              Nothing matches. <Button size="small" onClick={() => { setKind(''); setText(''); }}>Show all</Button>
            </Typography>
          )}
          {cut.length < shown.length && (
            <Box sx={{ borderTop: `1px solid ${tokens.line}`, px: 1.5, py: 0.75 }}>
              <Button size="small" onClick={() => setAll(true)}>Show all {shown.length}</Button>
            </Box>
          )}
        </Box>
      )}
      {news && rows.length === 0 && !live.isFetching && (
        <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1.5 }}>
          {others.length > 0 ? `PULSE has found no news that names ${companyName || 'this company'} — good, bad or ugly.`
            : 'PULSE has found no news on this company yet — good, bad or ugly.'}
        </Typography>
      )}
      {news && others.length > 0 && (
        <Box sx={{ mb: 2, border: `1px solid ${tokens.line}`, borderRadius: 1.5, overflow: 'hidden' }}>
          <Box sx={{ bgcolor: tokens.paper, px: 1.5, py: 1, display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1 }}>
            <Typography sx={{ fontSize: 12, color: tokens.muted, mr: 'auto' }}>
              <b>{many(others.length, 'other result')} of the search</b> {others.length === 1 ? 'does' : 'do'} not name the
              company — {others.length === 1 ? 'it' : 'they'} may be about another firm with a similar name.
            </Typography>
            <Button size="small" onClick={() => setOthersOpen(!showOthers)} aria-expanded={showOthers}>
              {showOthers ? 'Hide' : 'Show'}
            </Button>
          </Box>
          {showOthers && others.map((r) => <EntryRow key={r.id} r={r} />)}
        </Box>
      )}
      {log && rows.length === 0 && (
        <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1.5 }}>
          Nothing has been logged for this company yet. Its e-mails, calls, meetings and VOX conversations show here,
          under a brief of them all.
        </Typography>
      )}
    </>
  );
}

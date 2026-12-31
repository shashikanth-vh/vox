/**
 * What PRISM itself holds in a folder, beside the files (release 427).
 *
 *   VOCX   the company's VOCX conversations, under one brief of its WHOLE log — every e-mail,
 *          call, meeting and VOCX conversation on its timeline — written with Sarvam. The
 *          list opens on the VOCX conversations; the e-mails and calls are one tap away. The
 *          brief is asked for when the folder is opened and the log has moved on; PULSE
 *          writes it in about a minute and this screen waits for it.
 *   PULSE  the news about the company: what the PULSE screen's own search finds for the
 *          company's name now — the same list, graded good, bad, ugly, with a chip for each
 *          (release 438) — and what PULSE has filed that names the company.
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
    : d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }).replace('Sept', 'Sep');
};
const dayTime = (iso?: string | null) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : `${day(iso)}, ${d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })}`;
};
const many = (n: number, one: string, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;

const KIND_MARK: Record<string, { mark: string; bg: string; fg: string }> = {
  email: { mark: 'MAIL', bg: '#E8EEF7', fg: tokens.lend },
  vox: { mark: 'VOCX', bg: '#EFE9FA', fg: tokens.synd },
  call: { mark: 'CALL', bg: '#E3F2EE', fg: tokens.teal },
  meeting: { mark: 'MEET', bg: '#FBF1E2', fg: '#8A5A10' },
  message: { mark: 'MSG', bg: '#E3F2EE', fg: tokens.teal },
  note: { mark: 'NOTE', bg: tokens.paper, fg: tokens.muted },
  news: { mark: 'NEWS', bg: '#E3F2EE', fg: tokens.teal },
};
const TONE_BG: Record<string, string> = { ugly: tokens.bad, bad: '#9A6700', good: tokens.ok, policy: tokens.lend };
const SHOWN_AT_FIRST = 40;

/* ------------------------------------------------------------------ the brief */

const label = { fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase' as const, color: tokens.muted };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
/** "2026-12-03" as people write it. Briefs written before release 429 carry such dates. */
const human = (t: string) => String(t || '').replace(/\b(20\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b/g,
  (_, y, m, d) => `${Number(d)} ${MONTHS[Number(m) - 1]} ${y}`).replace(/\bEVM Finance\b/g, 'Evam Finance');

// Where a lender stands, in the desk's words; colour is never the only sign — the word is on the chip.
const STAGE: Record<string, { bg: string; fg: string }> = {
  Disbursed: { bg: tokens.ok, fg: '#fff' },
  Sanctioned: { bg: tokens.okBg, fg: tokens.ok },
  'Term sheet': { bg: '#E8EEF7', fg: tokens.lend },
  'In discussion': { bg: tokens.paper, fg: tokens.muted },
  Stalled: { bg: '#FBF1E2', fg: '#8A5A10' },
  Declined: { bg: tokens.badBg, fg: tokens.bad },
};
const STAGE_ORDER = Object.keys(STAGE);

function StageChip({ stage }: { stage?: string }) {
  const c = stage ? STAGE[stage] : undefined;
  if (!c) return null;
  return (
    <Box component="span" sx={{ display: 'inline-block', fontSize: 11, fontWeight: 700, px: 0.9, py: '2px', borderRadius: '5px',
      bgcolor: c.bg, color: c.fg, whiteSpace: 'nowrap', lineHeight: 1.4 }}>{stage}</Box>
  );
}

const ABBREV = /(?:^|\s)(?:pvt|ltd|rs|mr|mrs|ms|dr|no|co|inc|st|vs|approx|[A-Z])$/i;
/** The first sentence, to lead with — never cut at "Pvt." or "Rs." */
function lead(text: string): [string, string] {
  const re = /\.\s+(?=[A-Z₹])/g;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    const before = text.slice(0, m.index);
    if (before.length < 40 || ABBREV.test(before)) continue;
    return before.length <= 280 ? [`${before}.`, text.slice(m.index + m[0].length)] : ['', text];
  }
  return ['', text];
}

/** The brief itself: what a colleague reads in a minute. The summary and where it stands
 *  with each lender on the left; what is owed and what to watch beside them, not under. */
const ISO_DAY = /^20\d\d-\d\d-\d\d$/;
const daysBetween = (from: string, to: string) => Math.round((Date.parse(to.slice(0, 10)) - Date.parse(from)) / 86_400_000);
/** A step this many days older than the log's last entry may have been overtaken since. */
const STEP_AGES_AT = 10;

function BriefBody({ text, companyName, lastAt }: { text: NonNullable<LogBrief['brief']>; companyName?: string; lastAt?: string | null }) {
  const own = companyName ? squash(tradingName(companyName)) : '';
  const parties = text.parties.filter((p) => !own || squash(tradingName(p.party)) !== own);
  const [first, rest] = lead(human(text.brief));
  const staged = STAGE_ORDER.map((st) => [st, parties.filter((p) => p.stage === st).length] as const).filter(([, n]) => n > 0);
  const steps = text.open.map((o) => (typeof o === 'string' ? { what: human(o) } : { ...o, what: human(o.what), by: o.by ? human(o.by) : undefined }));
  const events = (text.timeline || []).filter((e) => e.what);
  const span = (p: { since?: string; as_of?: string }) => {
    const a = p.since && ISO_DAY.test(p.since) ? day(p.since) : '';
    const z = p.as_of && ISO_DAY.test(p.as_of) ? day(p.as_of) : '';
    return a && z && a !== z ? `${a} – ${z}` : z || a;
  };
  return (
    // Side by side on a wide screen; on a narrow one what is owed comes straight after the
    // summary, before the lender-by-lender detail.
    <Box sx={{ display: 'grid', columnGap: 3, rowGap: 2,
      gridTemplateColumns: { xs: '1fr', lg: 'minmax(0, 1.55fr) minmax(280px, 1fr)' },
      gridTemplateAreas: { xs: '"summary" "side" "parties"', lg: '"summary side" "parties side"' },
      gridTemplateRows: { lg: 'auto 1fr' } }}>
      <Box sx={{ minWidth: 0, gridArea: 'summary' }}>
        <Typography sx={{ ...label, mb: 0.6 }}>Summary</Typography>
        {first && <Typography sx={{ fontSize: 16, fontWeight: 600, lineHeight: 1.5, color: tokens.ink, mb: 0.75, maxWidth: '74ch' }}>{first}</Typography>}
        <Typography sx={{ fontSize: 14.5, lineHeight: 1.65, color: tokens.ink, maxWidth: '74ch' }}>{rest}</Typography>
        {events.length > 0 && (
          <Box sx={{ mt: 1.75 }}>
            <Typography sx={{ ...label, mb: 0.5 }}>How it got here</Typography>
            <Box component="ol" sx={{ m: 0, p: 0, listStyle: 'none', maxWidth: '74ch' }}>
              {events.map((e, i) => (
                <Box component="li" key={`${e.at}-${i}`} sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '104px 1fr' }, columnGap: 1.5,
                  py: 0.55, borderTop: i ? `1px solid ${tokens.line}` : 'none' }}>
                  <Typography sx={{ fontSize: 12.5, color: tokens.muted, fontVariantNumeric: 'tabular-nums', pt: '1px' }}>
                    {ISO_DAY.test(e.at) ? day(e.at) : human(e.at)}
                  </Typography>
                  <Typography sx={{ fontSize: 13.5, lineHeight: 1.5, color: tokens.ink }}>{human(e.what)}</Typography>
                </Box>
              ))}
            </Box>
          </Box>
        )}
      </Box>

      <Box sx={{ minWidth: 0, gridArea: 'side', display: 'flex', flexDirection: 'column', gap: 1.5 }}>
        <Box sx={{ border: `1px solid ${tokens.line}`, borderRadius: 1.5, p: 1.5 }}>
          <Typography sx={{ ...label, mb: 0.75 }}>Open next steps{steps.length ? ` · ${steps.length}` : ''}</Typography>
          {steps.length === 0 ? <Typography sx={{ fontSize: 13, color: tokens.muted }}>None open in the log.</Typography> : (
            <Box component="ul" sx={{ m: 0, p: 0, listStyle: 'none' }}>
              {steps.map((o, i) => (
                <Box component="li" key={`${o.what}-${i}`} sx={{ display: 'flex', gap: 1, py: 0.7, borderTop: i ? `1px solid ${tokens.line}` : 'none' }}>
                  <Box aria-hidden sx={{ width: 13, height: 13, mt: '4px', flexShrink: 0, border: `1.5px solid ${tokens.teal}`, borderRadius: '3px' }} />
                  <Box sx={{ minWidth: 0 }}>
                    <Typography sx={{ fontSize: 13.5, lineHeight: 1.5, color: tokens.ink }}>
                      {'who' in o && o.who ? <b>{o.who}: </b> : null}{o.what}
                    </Typography>
                    {(() => {
                      const by = 'by' in o && o.by ? `due ${o.by}` : '';
                      const since = 'since' in o && o.since && ISO_DAY.test(o.since) ? o.since : '';
                      const old = since && lastAt ? daysBetween(since, lastAt) >= STEP_AGES_AT : false;
                      if (!by && !since) return null;
                      return (
                        <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                          {[by, since ? `from the entry of ${day(since)}` : ''].filter(Boolean).join(' · ')}
                          {old && <Box component="span" sx={{ color: '#8A5A10', fontWeight: 600 }}> · check it is still open</Box>}
                        </Typography>
                      );
                    })()}
                  </Box>
                </Box>
              ))}
            </Box>
          )}
        </Box>
        <Box sx={{ border: `1px solid ${tokens.line}`, borderRadius: 1.5, p: 1.5 }}>
          <Typography sx={{ ...label, mb: 0.75 }}>To watch{text.watch.length ? ` · ${text.watch.length}` : ''}</Typography>
          {text.watch.length === 0 ? <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing flagged in the log.</Typography> : (
            <Box component="ul" sx={{ m: 0, p: 0, listStyle: 'none' }}>
              {text.watch.map((w, i) => (
                <Typography component="li" key={`${w}-${i}`} sx={{ fontSize: 13.5, lineHeight: 1.5, color: tokens.ink, pl: 1.25, my: 0.75,
                  borderLeft: `3px solid ${tokens.warn}` }}>{human(w)}</Typography>
              ))}
            </Box>
          )}
        </Box>
      </Box>
      <Box sx={{ minWidth: 0, gridArea: 'parties' }}>
        {parties.length > 0 && (
          <Box>
            <Box sx={{ display: 'flex', alignItems: 'baseline', flexWrap: 'wrap', columnGap: 1.25, rowGap: 0.25, mb: 0.5 }}>
              <Typography sx={label}>Where it stands with each · {parties.length}</Typography>
              {staged.length > 0 && (
                <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                  {staged.map(([st, n]) => `${st} ${n}`).join(' · ')}
                </Typography>
              )}
            </Box>
            {parties.map((p, i) => (
              <Box key={p.party} sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'minmax(140px, 210px) 1fr' }, columnGap: 2, rowGap: 0.4,
                py: 1, borderTop: i ? `1px solid ${tokens.line}` : 'none', alignItems: 'start' }}>
                <Box sx={{ minWidth: 0 }}>
                  <Typography sx={{ fontSize: 14, fontWeight: 700, color: tokens.ink, overflowWrap: 'anywhere' }}>{p.party}</Typography>
                  {p.stage && <Box sx={{ mt: 0.4 }}><StageChip stage={p.stage} /></Box>}
                  {span(p) && <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.35 }}>{span(p)}</Typography>}
                </Box>
                <Typography sx={{ fontSize: 13.5, lineHeight: 1.55, color: tokens.ink }}>{human(p.status)}</Typography>
              </Box>
            ))}
          </Box>
        )}
      </Box>

    </Box>
  );
}

/** The brief of the company's whole log, above the log. */
export function LogBriefPanel({ entityId, companyName }: { entityId: string; companyName?: string }) {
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
      <Box sx={{ px: 2, pt: 0.75, display: 'flex', alignItems: 'center', flexWrap: 'wrap', columnGap: 1.25, rowGap: 0.5 }}>
        {span && <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>{span}</Typography>}
        {[...f.kinds].sort((a, z) => Number(z.kind === 'vox') - Number(a.kind === 'vox')).map((k) => (
          <Box key={k.kind} component="span" sx={{ fontSize: 12, color: tokens.ink, bgcolor: tokens.paper, borderRadius: '5px', px: 0.9, py: '2px' }}>
            <b style={{ fontVariantNumeric: 'tabular-nums' }}>{k.count}</b> {k.label}{k.count === 1 ? '' : 's'}
          </Box>
        ))}
      </Box>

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
        {text && <BriefBody text={text} companyName={companyName} lastAt={f.last} />}
        {text && (
          <Typography sx={{ mt: 1.75, pt: 1.25, borderTop: `1px solid ${tokens.line}`, fontSize: 12, color: tokens.muted }}>
            Written{(b.engine || '').startsWith('sarvam') ? ' with Sarvam' : ''} on {dayTime(b.written_at)} from {b.covers === 1 ? 'the one entry' : `all ${b.covers} entries`} —
            e-mails, calls and meetings as well as VOCX conversations
            {!b.writing && b.stale && b.new_since > 0 ? ` · ${many(b.new_since, 'entry', 'entries')} added since` : ''}
            . Open an entry on the company's timeline for its full note.
          </Typography>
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

/** What PULSE's own search finds for the company now, as entries of the folder — every
 *  result, as Tools › PULSE lists them for the same name (release 438). Before, the results
 *  were sifted here by name, and the folder and the PULSE screen showed different news. */
async function pulseNews(name: string): Promise<{ items: FolderRecord[]; error?: string }> {
  const r = await pulseService.search(name);
  if (!r.ok) return { items: [], error: r.error };
  const items: FolderRecord[] = [];
  for (const a of r.data?.articles || []) {
    const title = plain(a.title || a.headline);
    const url = String(a.url || '');
    if (!title || !/^https?:\/\//i.test(url)) continue;
    const sev: keyof typeof SEV_LABEL = (a.severity && SEV_OF[a.severity]) || classify(title)[0];
    // An excerpt that only repeats the headline says nothing more.
    const excerpt = plain(a.reason || a.snippet || a.description);
    const more = excerpt && !squash(excerpt).startsWith(squash(title).slice(0, 40)) ? excerpt : '';
    items.push({
      id: `pulse:${url}`, title, url, at: when(a.seendate || a.when || a.published_at || ''),
      note: [plain(a.source || a.domain), plain(a.via), more].filter(Boolean).join(' · '),
      tone: SEV_LABEL[sev].toLowerCase() as FolderRecord['tone'], kind: 'news', kind_label: 'News',
    });
  }
  return { items };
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

/** A folder's entries: the log under its brief (VOCX), the news (PULSE), the grades (IRG). */
export function FolderEntries({ code, entityId, companyName, records }: {
  code?: string; entityId?: string; companyName?: string; records: FolderRecord[] }) {
  // The VOCX folder opens on the VOCX conversations; '' is every kind of entry.
  const home = code === 'in_vox' ? 'vox' : '';
  const [kind, setKind] = useState(home);
  const [text, setText] = useState('');
  const [all, setAll] = useState(false);
  const [tone, setTone] = useState('');          // PULSE: good, bad, ugly — '' is all of it
  useEffect(() => { setKind(home); setText(''); setAll(false); setTone(''); }, [code, entityId, home]);

  const live = useQuery({
    queryKey: ['explorer', 'pulse-news', companyName],
    queryFn: () => pulseNews(companyName!),
    enabled: code === 'in_pulse' && !!companyName && documentsService.live, staleTime: 5 * 60_000, retry: false,
  });

  const byDate = (a: FolderRecord, b: FolderRecord) => (b.at || '').localeCompare(a.at || '');
  // PULSE: the search's results as the PULSE screen lists them, and what PULSE has filed for
  // the company besides. A filed story is kept only when it names the company (or is an
  // official record): the monitor also files namesakes — TVS Srichakra, the tyre maker,
  // under Srichakra Polyplast (staging, 31 Dec 2026) — and those are shown apart.
  const [rows, others] = useMemo((): [FolderRecord[], FolderRecord[]] => {
    if (code !== 'in_pulse') return [records, []];
    const found = live.data?.items || [];
    const seen = new Set(found.map((r) => r.url).filter(Boolean));
    const about = namesCompany(companyName || '');
    const filed: FolderRecord[] = [];
    const apart: FolderRecord[] = [];
    for (const r of records) {
      if (r.url && seen.has(r.url)) continue;                 // the search has it already
      const t = { ...r, title: plain(r.title), note: plain(r.note) };
      (/^official record/i.test(t.note || '') || about(`${t.title}. ${t.note || ''}`) ? filed : apart).push(t);
    }
    return [[...found, ...filed].sort(byDate), apart.sort(byDate)];
  }, [code, records, live.data, companyName]);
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
    return [...n.entries()].sort((a, b) => Number(b[0] === 'vox') - Number(a[0] === 'vox') || b[1].count - a[1].count);
  }, [rows]);
  const words = text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const tones = useMemo(() => {
    const n: Record<string, number> = {};
    for (const r of rows) if (r.tone) n[r.tone] = (n[r.tone] || 0) + 1;
    return n;
  }, [rows]);
  const shown = rows.filter((r) => (!kind || r.kind === kind) && (!tone || r.tone === tone)
    && words.every((w) => `${r.title} ${r.note || ''}`.toLowerCase().includes(w)));
  const cut = all || words.length > 0 ? shown : shown.slice(0, SHOWN_AT_FIRST);
  const log = code === 'in_vox';
  const news = code === 'in_pulse';
  // What the log holds besides VOCX conversations: "92 e-mails · 1 phone call".
  const voxCount = rows.filter((r) => r.kind === 'vox').length;
  const rest = kinds.filter(([k]) => k !== 'vox').map(([, v]) => many(v.count, v.label.toLowerCase())).join(' · ');
  const kindLabel = kinds.find(([k]) => k === kind)?.[1].label || 'VOCX conversation';

  return (
    <>
      {log && entityId && <LogBriefPanel entityId={entityId} companyName={companyName} />}
      {news && live.isFetching && rows.length === 0 && (
        <Typography role="status" sx={{ fontSize: 13, color: tokens.muted, mb: 1.5 }}>Searching PULSE for {companyName}…</Typography>
      )}
      {news && live.data?.error && (
        <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1 }}>
          PULSE's search could not be run just now ({live.data.error}); the news it has filed for the company is listed.
        </Typography>
      )}
      {rows.length > 0 && (
        <Box sx={{ mb: 2, border: `1px solid ${tokens.line}`, borderRadius: 1.5, overflow: 'hidden' }}>
          <Box sx={{ bgcolor: tokens.paper, px: 1.5, py: 1, display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1 }}>
            <Typography sx={{ fontSize: 12, fontWeight: 700, color: tokens.muted, mr: 'auto' }}>
              {log ? (kind ? `${kindLabel}s · ${rows.filter((r) => r.kind === kind).length}`
                : `Everything logged · ${many(rows.length, 'entry', 'entries')}${rows.length >= 500 ? ', the most recent' : ''}`)
                : news ? `News from PULSE · ${tone ? `${shown.length} of ${rows.length}` : rows.length}${live.isFetching ? ' · searching…' : ''}`
                  : `From PRISM · ${rows.length}${rows.length >= 100 ? ' most recent' : ''}`}
            </Typography>
            {log && (kinds.length > 1 || voxCount === 0) && (
              <Stack direction="row" spacing={0.5} sx={{ flexWrap: 'wrap', rowGap: 0.5 }} role="group" aria-label="Show one kind of entry">
                {voxCount === 0 && (
                  <Chip size="small" label="VOCX conversations 0" color={kind === 'vox' ? 'primary' : 'default'} variant={kind === 'vox' ? 'filled' : 'outlined'}
                    onClick={() => setKind('vox')} aria-pressed={kind === 'vox'} sx={{ fontSize: 11.5 }} />
                )}
                {kinds.map(([k, v]) => (
                  <Chip key={k} size="small" label={`${v.label}s ${v.count}`} color={kind === k ? 'primary' : 'default'}
                    variant={kind === k ? 'filled' : 'outlined'} onClick={() => setKind(k)} aria-pressed={kind === k}
                    sx={{ fontSize: 11.5 }} />
                ))}
                <Chip size="small" label={`Everything ${rows.length}`} color={!kind ? 'primary' : 'default'} variant={!kind ? 'filled' : 'outlined'}
                  onClick={() => setKind('')} aria-pressed={!kind} sx={{ fontSize: 11.5 }} />
              </Stack>
            )}
            {news && (
              <Stack direction="row" spacing={0.5} sx={{ flexWrap: 'wrap', rowGap: 0.5 }} role="group" aria-label="Show good, bad or ugly news">
                <Chip size="small" label={`All ${rows.length}`} color={!tone ? 'primary' : 'default'} variant={!tone ? 'filled' : 'outlined'}
                  onClick={() => setTone('')} aria-pressed={!tone} sx={{ fontSize: 11.5 }} />
                {(['good', 'bad', 'ugly', 'policy'] as const).filter((t) => t !== 'policy' || tones.policy).map((t) => (
                  <Chip key={t} size="small" label={`${t[0].toUpperCase()}${t.slice(1)} ${tones[t] || 0}`} onClick={() => setTone(t)} aria-pressed={tone === t}
                    variant={tone === t ? 'filled' : 'outlined'}
                    sx={{ fontSize: 11.5, ...(tone === t ? { bgcolor: TONE_BG[t], color: '#fff', '&:hover': { bgcolor: TONE_BG[t] } }
                      : { borderColor: TONE_BG[t], color: TONE_BG[t] }) }} />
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
              {log && kind === 'vox' && voxCount === 0 && !words.length
                ? `No VOCX conversation has been logged for this company yet. Its log holds ${rest}.`
                : news && tone && !words.length ? `No ${tone} news in this list.`
                  : 'Nothing matches.'}{' '}
              <Button size="small" onClick={() => { setKind(''); setText(''); setTone(''); }}>{log ? 'Show everything logged' : 'Show all'}</Button>
            </Typography>
          )}
          {cut.length < shown.length && (
            <Box sx={{ borderTop: `1px solid ${tokens.line}`, px: 1.5, py: 0.75 }}>
              <Button size="small" onClick={() => setAll(true)}>Show all {shown.length}</Button>
            </Box>
          )}
          {log && kind === 'vox' && voxCount > 0 && rest && (
            <Box sx={{ borderTop: `1px solid ${tokens.line}`, px: 1.5, py: 0.75, display: 'flex', alignItems: 'center', flexWrap: 'wrap', columnGap: 1 }}>
              <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>
                Also logged for this company: {rest}. The brief above covers them too.
              </Typography>
              <Button size="small" onClick={() => setKind('')}>Show everything logged</Button>
            </Box>
          )}
        </Box>
      )}
      {news && rows.length === 0 && !live.isFetching && (
        <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1.5 }}>
          PULSE has found no news on this company yet — good, bad or ugly.
        </Typography>
      )}
      {news && others.length > 0 && (
        <Box sx={{ mb: 2, border: `1px solid ${tokens.line}`, borderRadius: 1.5, overflow: 'hidden' }}>
          <Box sx={{ bgcolor: tokens.paper, px: 1.5, py: 1, display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1 }}>
            <Typography sx={{ fontSize: 12, color: tokens.muted, mr: 'auto' }}>
              <b>{many(others.length, 'story', 'stories')} PULSE filed under this company</b> {others.length === 1 ? 'does' : 'do'} not
              name it — {others.length === 1 ? 'it' : 'they'} may be about another firm with a similar name.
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
          Nothing has been logged for this company yet. Its VOCX conversations show here, with its e-mails, calls
          and meetings a tap away, under a brief of them all.
        </Typography>
      )}
    </>
  );
}

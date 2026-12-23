import { useCallback, useEffect, useMemo, useState } from 'react';
import { Box, Button, LinearProgress, Link, Paper, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import { db } from '../../api/atlasStore';
import { tokens } from '../../theme';
import ConfirmDialog from '../../components/common/ConfirmDialog';
import {
  agentsService, liveService, evidenceText, isLiveBorrower, safeUrl, sevLabel,
  type AgentRun, type AgentsStatus, type FoundBy, type LiveStatus, type Mirror, type MonitorStatus, type NewsItem,
} from '../../services/newsService';
import { AgentLogo } from './AgentLogo';

/* THE TOP OF NEWS RADAR ANSWERS TWO QUESTIONS, IN THIS ORDER.

   1. What is waiting for the desk? The ugly and bad stories on our firms that nobody
      has marked seen, grouped by firm, firms we have money out to first, each with the
      reason it was flagged and who found it. This is the work.
   2. Can the desk trust that list? One line for each way the book is watched (the
      name search, the live feeds, the official records, each agent), each with a state
      the desk can read at a glance and the one number that matters, then who had the
      adverse stories first.

   It replaces three stacked panels (the monitor strip, the proof tiles and the agents'
   run table), which read as an operator's log: raw totals, server settings and runs
   that "stopped reporting" when they had simply finished. The run log is still here,
   one click down. */

/** "12 min", "3 h 5 min", "2 days": how long after publication PULSE had a story. */
export function lagText(min: number): string {
  if (min < 60) return `${min} min`;
  if (min < 48 * 60) return `${Math.floor(min / 60)} h${min % 60 ? ` ${min % 60} min` : ''}`;
  return `${Math.round(min / 1440)} days`;
}

/** A finding's filing time: the Register's created_at, kept as "YYYY-MM-DD HH:MM" in UTC. */
function filedMs(n: NewsItem): number {
  const t = Date.parse(n.at.replace(' ', 'T') + 'Z');
  return Number.isNaN(t) ? 0 : t;
}

function ago(ms: number): string {
  if (!ms) return '';
  const min = Math.max(0, Math.round((Date.now() - ms) / 60_000));
  if (min < 2) return 'just now';
  if (min < 60) return `${min} min ago`;
  if (min < 24 * 60) return `${Math.round(min / 60)} h ago`;
  const d = Math.round(min / 1440);
  return d === 1 ? 'yesterday' : `${d} days ago`;
}

/** An ISO time on the desk's clock ("22 Dec, 07:05"); '' when absent or unreadable. */
function deskTime(iso?: string | null): string {
  const t = Date.parse(String(iso || ''));
  return Number.isNaN(t) ? '' : new Date(t).toLocaleString([], {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}
const hhmm = (ms: number) => new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

/* MIRROR MODE. The test box can show a copy of production's radar; it runs nothing
   itself. One notice at the top says so, and every control that would start work is
   off with the same reason. */
export function mirrorNotice(m: Mirror): string {
  const taken = deskTime(m.taken_at);
  return `A copy of ${m.of}’s news radar, ${taken ? `taken ${taken}` : 'with no record of when it was taken'}. `
    + 'Searches and agents run there; nothing runs here.';
}
export const mirrorWhy = (m: Mirror) =>
  `Nothing runs here: this radar is a copy of ${m.of}’s, and searches and agents run there.`;

/** A disabled control's reason, on hover and on keyboard focus. A disabled button takes
 *  no pointer or focus events, so the reason sits on a wrapper that does. */
export function Because({ why, children }: { why: string; children: React.ReactElement }) {
  if (!why) return children;
  return (
    <Tooltip title={why}>
      <Box component="span" tabIndex={0} sx={{ display: 'inline-flex',
        '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: 1, borderRadius: '4px' } }}>
        {children}
      </Box>
    </Tooltip>
  );
}

/** What an agent's reading rests on, in the words before it: the page, or the headline. */
export function readLead(by: string, how?: 'opened' | 'headline_only'): string {
  return how === 'opened' ? `${by} read it`
    : how === 'headline_only' ? `${by} read the headline only (the page would not open)`
      : `${by}’s reading`;
}

const clock = (s?: number | null) => (s
  ? new Date(s * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '');
const dayClock = (s: number) => new Date(s * 1000).toLocaleString([], {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const plural = (n: number, one: string, many = one + 's') => `${n.toLocaleString()} ${n === 1 ? one : many}`;

type Tone = 'ok' | 'warn' | 'bad' | 'off';
const TONE: Record<Tone, { color: string; word: string }> = {
  ok: { color: tokens.ok, word: 'working' },
  warn: { color: tokens.warn, word: 'partly working' },
  bad: { color: tokens.bad, word: 'not working' },
  off: { color: '#A9B4BA', word: 'off' },
};

/** A state mark. Never the only signal: the line beside it says the same in words. */
function Dot({ tone, size = 8 }: { tone: Tone; size?: number }) {
  return (
    <Box component="span" role="img" aria-label={TONE[tone].word}
      sx={{ display: 'inline-block', width: size, height: size, borderRadius: '50%',
        bgcolor: TONE[tone].color, flex: '0 0 auto' }} />
  );
}

const SEV_TAG: Record<string, { label: string; color: string; bg: string }> = {
  RED: { label: 'Ugly', color: tokens.bad, bg: tokens.badBg },
  AMBER: { label: 'Bad', color: '#8A5A00', bg: '#FBF1DD' },
};

function SevTag({ s, category }: { s: string; category?: string }) {
  const t = SEV_TAG[s];
  if (!t) return null;
  const word = s === 'AMBER' ? sevLabel('AMBER', category) : t.label;
  return (
    <Box component="span" sx={{ fontSize: 10.5, fontWeight: 700, color: t.color, bgcolor: t.bg,
      borderRadius: '4px', py: '1px', px: '5px', minWidth: 46, boxSizing: 'border-box', textAlign: 'center', display: 'inline-block',
      flex: '0 0 auto', lineHeight: 1.5 }}>{word.charAt(0) + word.slice(1).toLowerCase()}</Box>
  );
}

/** Who had a story first, in the desk's words. */
function provenance(n: NewsItem): string {
  switch (n.foundBy) {
    case 'live': return `Live feed${n.feed ? ` (${n.feed})` : ''}${n.lagMin !== undefined ? `, ${lagText(n.lagMin)} after publishing` : ''}`;
    case 'agent': return `Found by ${n.agent || 'a search agent'}${n.channel ? ` on ${n.channel}` : ''}`;
    case 'official': return `Official record${n.source ? `, ${n.source}` : ''}`;
    default: return `Name search${n.source ? `, ${n.source}` : ''}`;
  }
}

/** Why it was flagged: the agent's reading if one read it, else the record's terms, else the rule. */
function whyOf(n: NewsItem): string {
  if (n.readBy && n.readNote) return `${readLead(n.readBy, n.readHow)}: ${n.readNote}`;
  return evidenceText(n.evidence) || n.reason || (n.unconfirmed ? `Not confirmed: ${n.unconfirmed}` : '');
}

const FINDERS: { key: FoundBy; label: string; color: string; hint: string }[] = [
  { key: 'search', label: 'Name search', color: tokens.navy,
    hint: 'PULSE’s own search for each firm and its promoters, overnight' },
  { key: 'live', label: 'Live feeds', color: tokens.teal,
    hint: 'Publishers’ feeds and sector searches, read every few minutes all day' },
  { key: 'official', label: 'Official records', color: '#5B7DB1',
    hint: 'SEBI, IBBI, NSE, rating agencies and NCLT cause lists' },
  { key: 'agent', label: 'Agents', color: '#D97757',
    hint: 'The Claude and Grok search agents: regional press, LinkedIn and X, leads taken further' },
];

const isAdverse = (n: NewsItem) => n.severity === 'RED' || n.severity === 'AMBER';
const firmName = (code: string) => (db().clients as any)?.[code]?.name || code;

export interface NewsBriefProps {
  findings: NewsItem[]; loading: boolean; error: string;
  /** The last read of the findings that worked: when, for which window, and what it
   *  could not cover. Null until one has. */
  read: { at: number; days: number; gaps: string[] } | null;
  days: number; onDays: (d: number) => void; onRefresh: () => void;
  /** Bumped by Refresh, so the live channel and the agents are asked again too. */
  refreshKey: number;
  mstat: MonitorStatus; running: boolean;
  /** The last ask for the monitor's status failed: `mstat` is the last good answer. */
  statusErr: { text: string; at: number; retryAt: number; okAt: number } | null;
  picked: FoundBy | ''; onPick: (f: FoundBy | '') => void;
  waitingOnly: boolean; onWaitingOnly: (on: boolean) => void;
  onTriage: (n: NewsItem, how: 'seen' | 'dismiss') => void;
  /** May this user mark stories (the Register's edit_intel); who may, in words. */
  canTriage: boolean; triageWho: string;
  onOpen: (n: NewsItem) => void;
  by: string; oversees: boolean;
}

const FIRMS_SHOWN = 6;
const STORIES_PER_FIRM = 2;

export default function NewsBrief(p: NewsBriefProps) {
  const { findings, mstat } = p;

  /* ---- what is waiting ---- */
  const waiting = useMemo(() => findings.filter((n) => isAdverse(n) && !n.acknowledged && n.intelId), [findings]);
  const firms = useMemo(() => {
    const by = new Map<string, NewsItem[]>();
    waiting.forEach((n) => by.set(n.code, [...(by.get(n.code) || []), n]));
    // Ugly, then bad, then watch and group, then what is only to be verified.
    const rank = (n: NewsItem) => (n.severity === 'RED' ? 0 : n.category === 'verify' ? 3
      : n.category === 'watch' || n.category === 'group' ? 2 : 1);
    by.forEach((xs) => xs.sort((a, b) => rank(a) - rank(b) || filedMs(b) - filedMs(a)));
    // Money out first, then the firm with an ugly story, then the most recent.
    return [...by.entries()].sort(([ca, a], [cb, b]) =>
      Number(isLiveBorrower(cb)) - Number(isLiveBorrower(ca))
      || Number(b[0].severity === 'RED') - Number(a[0].severity === 'RED')
      || filedMs(b[0]) - filedMs(a[0]));
  }, [waiting]);
  const exposed = firms.filter(([c]) => isLiveBorrower(c)).length;
  const adverse = findings.filter(isAdverse);
  /* CAN THE LIST BE CALLED AN ANSWER? Only a read for this window that worked in full
     may say "nothing is waiting". A failed read, a partial one (a page that would not
     load, findings on firms this screen cannot name), or a read for another window says
     what it could not cover and is never drawn as the all-clear. */
  const fresh = Boolean(p.read && p.read.days === p.days);
  const gaps = p.read?.gaps || [];
  const whole = fresh && !p.error && gaps.length === 0;

  return (
    <Box component="section" aria-label="Today on the book"
      sx={{ mb: 1.2, '& .MuiLink-button': { textAlign: 'left' } }}>
      <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1, mb: 0.8 }}>
        <Typography component="h2" sx={{ fontSize: 15, fontWeight: 700, color: tokens.ink }}>Today on the book</Typography>
        <Box sx={{ flex: 1 }} />
        <Typography id="nb-window" sx={{ fontSize: 12, color: tokens.muted, display: { xs: 'none', sm: 'block' } }}>Stories filed in the last</Typography>
        <ToggleButtonGroup size="small" exclusive value={p.days} aria-labelledby="nb-window"
          onChange={(_, v) => { if (v) p.onDays(v); }}
          sx={{ '& .MuiToggleButton-root': { py: 0.2, px: 1, fontSize: 12, textTransform: 'none' } }}>
          {[7, 30, 90].map((d) => <ToggleButton key={d} value={d}>{d} days</ToggleButton>)}
        </ToggleButtonGroup>
        <Button size="small" onClick={p.onRefresh} disabled={p.loading}>{p.loading ? 'Reading…' : 'Refresh'}</Button>
      </Box>

      <Box sx={{ display: 'grid', gap: 1, alignItems: 'start',
        gridTemplateColumns: { xs: 'minmax(0,1fr)', lg: 'minmax(0,1.45fr) minmax(340px,1fr)' } }}>
        {/* ================= 1. WAITING FOR A LOOK ================= */}
        <Paper variant="outlined" sx={{ borderColor: tokens.line, overflow: 'hidden' }}>
          <Box sx={{ px: 1.5, pt: 1.2, pb: 1, display: 'flex', alignItems: 'baseline', flexWrap: 'wrap', gap: 1 }}>
            <Typography component="h3" sx={{ fontSize: 13.5, fontWeight: 700 }}>Waiting for a look</Typography>
            {waiting.length > 0 && (
              <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>
                {plural(waiting.length, 'ugly or bad story', 'ugly or bad stories')} on {plural(firms.length, 'firm')} nobody has marked seen
                {exposed > 0 && <> · <Box component="b" sx={{ color: tokens.ink }}>{exposed} with our money out</Box></>}
              </Typography>
            )}
            <Box sx={{ flex: 1 }} />
            {waiting.length > 0 && (
              <Link component="button" onClick={() => p.onWaitingOnly(!p.waitingOnly)} sx={{ fontSize: 12.5 }}>
                {p.waitingOnly ? 'Show every story in the list' : 'Show only these in the list'}
              </Link>
            )}
          </Box>

          {fresh && (p.error || gaps.length > 0) && (
            <Box role="status" sx={{ mx: 1.5, mb: 1, px: 1, py: 0.6, borderLeft: `3px solid ${p.error ? tokens.bad : tokens.warn}`,
              bgcolor: p.error ? tokens.badBg : '#FBF1DD', fontSize: 12, color: tokens.ink, lineHeight: 1.45 }}>
              {p.error && (
                <Box>
                  {p.error}. What is shown is the read from {hhmm(p.read!.at)}.{' '}
                  <Link component="button" onClick={p.onRefresh} sx={{ fontSize: 12 }}>Try again</Link>
                </Box>
              )}
              {gaps.length > 0 && (
                <Box>This read is not complete: {gaps.join('; ')}. Stories may be waiting that are not listed here.</Box>
              )}
            </Box>
          )}

          {!fresh ? (
            p.error && !p.loading ? (
              <Typography sx={{ px: 1.5, pb: 1.5, fontSize: 12.5, color: tokens.bad }}>
                {p.error}. Nothing can be said about what is waiting until the findings are read.{' '}
                <Link component="button" onClick={p.onRefresh} sx={{ fontSize: 12.5 }}>Try again</Link>
              </Typography>
            ) : (
              <Box sx={{ px: 1.5, pb: 1.5 }}>
                <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 0.6 }}>Reading the findings from the Register…</Typography>
                <LinearProgress sx={{ height: 3, borderRadius: 99 }} />
              </Box>
            )
          ) : !waiting.length ? (
            whole ? (
              <Box sx={{ px: 1.5, pb: 1.5, display: 'flex', gap: 1, alignItems: 'baseline' }}>
                <Dot tone="ok" />
                <Typography sx={{ fontSize: 12.5, color: tokens.ink }}>
                  Nothing is waiting.{' '}
                  <Box component="span" sx={{ color: tokens.muted }}>
                    {adverse.length
                      ? `All ${plural(adverse.length, 'ugly or bad story', 'ugly or bad stories')} from the last ${p.days} days ${adverse.length === 1 ? 'has' : 'have'} been marked seen.`
                      : `No ugly or bad story on our firms in the last ${p.days} days.`}
                  </Box>
                </Typography>
              </Box>
            ) : (
              <Box sx={{ px: 1.5, pb: 1.5, display: 'flex', gap: 1, alignItems: 'baseline' }}>
                <Dot tone="warn" />
                <Typography sx={{ fontSize: 12.5, color: tokens.ink }}>
                  Nothing waiting in what could be read.{' '}
                  <Box component="span" sx={{ color: tokens.muted }}>Part of the read failed (above), so this is not an all-clear.</Box>
                </Typography>
              </Box>
            )
          ) : (
            <Box component="ul" sx={{ listStyle: 'none', m: 0, p: 0 }}>
              {!p.canTriage && (
                <Box component="li" sx={{ px: 1.5, pb: 0.8, fontSize: 11.5, color: tokens.muted }}>
                  Marking a story seen or not relevant is for the desks that cover the firm. {p.triageWho}
                </Box>
              )}
              {firms.slice(0, FIRMS_SHOWN).map(([code, xs]) => (
                <Box component="li" key={code} sx={{ borderTop: `1px solid ${tokens.line}`, px: 1.5, py: 1 }}>
                  <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 0.8, flexWrap: 'wrap', mb: 0.4 }}>
                    <Typography sx={{ fontSize: 13, fontWeight: 700 }}>{firmName(code)}</Typography>
                    {isLiveBorrower(code) && (
                      <Box component="span" title="We have money out to this firm"
                        sx={{ fontSize: 10.5, fontWeight: 700, color: tokens.navy, border: `1px solid ${tokens.navy}`,
                          borderRadius: '4px', px: '5px', lineHeight: 1.5 }}>Money out</Box>
                    )}
                    {xs.length > STORIES_PER_FIRM && (
                      <Typography sx={{ fontSize: 12, color: tokens.muted }}>{xs.length} stories</Typography>
                    )}
                  </Box>
                  {xs.slice(0, STORIES_PER_FIRM).map((n) => {
                    const why = whyOf(n);
                    return (
                      <Box key={n.id} sx={{ display: 'flex', gap: 1, alignItems: 'flex-start', py: 0.4,
                        flexWrap: { xs: 'wrap', sm: 'nowrap' } }}>
                        <Box sx={{ pt: '2px' }}><SevTag s={n.severity} category={n.category} /></Box>
                        <Box sx={{ flex: { xs: '1 1 calc(100% - 50px)', sm: '1 1 0' }, minWidth: 0 }}>
                          <Link href={safeUrl(n.url) || undefined} target="_blank" rel="noopener" underline="hover"
                            onClick={(e) => { e.preventDefault(); p.onOpen(n); }}
                            sx={{ display: 'block', fontSize: 13, fontWeight: 600, color: tokens.ink, lineHeight: 1.35, wordBreak: 'break-word' }}>
                            {n.headline}
                          </Link>
                          {why && (
                            <Typography sx={{ fontSize: 12, color: '#3E4C55', mt: 0.2, lineHeight: 1.4 }}>{why}</Typography>
                          )}
                          <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.2, display: 'flex', gap: 0.5, alignItems: 'center' }}>
                            {n.agent && <AgentLogo agent={n.agent} size={11} />}
                            {provenance(n)} · filed {ago(filedMs(n))}
                          </Typography>
                        </Box>
                        {p.canTriage && (
                          <Box sx={{ display: 'flex', gap: 0.5, flex: '0 0 auto', ml: { xs: '46px', sm: 0 } }}>
                            <Button size="small" variant="outlined" onClick={() => p.onTriage(n, 'seen')}
                              aria-label={`Mark seen: ${n.headline}`}
                              title="Mark as seen, for the whole desk">Seen</Button>
                            <Button size="small" color="inherit" onClick={() => p.onTriage(n, 'dismiss')}
                              aria-label={`Not relevant: ${n.headline}`}
                              title="Not about this firm, or not material: hidden for the whole desk (Undo is offered)">Not relevant</Button>
                          </Box>
                        )}
                      </Box>
                    );
                  })}
                </Box>
              ))}
              {firms.length > FIRMS_SHOWN && (
                <Box component="li" sx={{ borderTop: `1px solid ${tokens.line}`, px: 1.5, py: 0.9 }}>
                  <Link component="button" onClick={() => p.onWaitingOnly(true)} sx={{ fontSize: 12.5 }}>
                    {plural(firms.length - FIRMS_SHOWN, 'more firm')} with stories waiting: show them in the list
                  </Link>
                </Box>
              )}
            </Box>
          )}
        </Paper>

        {/* ================= 2. HOW THE BOOK IS WATCHED ================= */}
        <Watching {...p} adverse={adverse} />
      </Box>
    </Box>
  );
}

/* ---------------------------------------------------------------- coverage */

function Row({ tone, label, children, aside }: {
  tone: Tone; label: React.ReactNode; children: React.ReactNode; aside?: React.ReactNode;
}) {
  return (
    <Box component="li" sx={{ display: 'grid', columnGap: 0.8, rowGap: 0.2, py: 0.8,
      gridTemplateColumns: { xs: '10px minmax(0,1fr) auto', sm: '10px 104px minmax(0,1fr) auto' },
      gridTemplateAreas: { xs: '"dot label aside" ". body body"', sm: '"dot label body aside"' },
      borderTop: `1px solid ${tokens.line}`, '&:first-of-type': { borderTop: 0 },
      '& .MuiLink-button': { textAlign: 'left' } }}>
      <Box sx={{ gridArea: 'dot', display: 'flex', alignItems: 'center', height: 18 }}><Dot tone={tone} /></Box>
      <Typography sx={{ gridArea: 'label', fontSize: 12.5, fontWeight: 600, display: 'flex', gap: 0.5,
        alignItems: 'center', height: 18 }}>{label}</Typography>
      <Box sx={{ gridArea: 'body', fontSize: 12.5, color: tokens.ink, minWidth: 0, lineHeight: 1.45 }}>{children}</Box>
      <Box sx={{ gridArea: 'aside' }}>{aside}</Box>
    </Box>
  );
}

const Sub = ({ children, tone }: { children: React.ReactNode; tone?: string }) => (
  <Box sx={{ fontSize: 11.5, color: tone || tokens.muted, mt: 0.2 }}>{children}</Box>
);

/** The last agent run, in one sentence. */
function runSentence(r: AgentRun): string {
  if (r.running) {
    return `Working now: ${plural(r.reported, 'firm')} searched${r.handed ? ` of ${r.handed}` : ''}`
      + `${r.read ? `, ${plural(r.read, 'story', 'stories')} read` : ''} so far.`;
  }
  const parts = [`searched ${plural(r.reported, 'firm')}`
    + (r.deep ? ` (${r.deep_ok || 0} of ${r.deep} deep checks complete)` : '')];
  if (r.read) parts.push(`read ${plural(r.read, 'story', 'stories')} PULSE had filed unread`
    + (r.opened === undefined ? ' (how many with the page opened is not known)'
      : r.opened < r.read ? `, ${r.opened} with the page opened` : '')
    + (r.set_aside ? `, setting ${r.set_aside} aside as not about our firm` : ''));
  parts.push(r.filed ? `filed ${plural(r.filed, 'new story', 'new stories')}` : 'found nothing new');
  return `${dayClock(r.started_at)}: ${parts.join(', ')} (${Math.max(1, Math.round(r.minutes))} min).`;
}

/* WHAT A RUN DID NOT COVER. A run cut off by its limit, the night's allowance or an
   agent that went quiet used to read exactly like a finished one: "searched 12 firms,
   found nothing new". The ways a run ends are PULSE's (monitor._end_run); `cut` says
   whether the shortfall is a fault the desk should look at, not just the limit working. */
export function runShortfall(r: AgentRun): { text: string; cut: boolean } {
  if (r.running) return { text: '', cut: false };
  const notes: string[] = [];
  let cut = false;
  const missing = Math.max(0, (r.handed || 0) - (r.reported || 0));
  if (r.ended === 'cap') {
    notes.push(`It stopped at its limit of ${plural(r.cap || r.handed, 'firm')}; firms not reached wait for the next run`);
  } else if (r.ended === 'night_cap') {
    notes.push('It stopped at tonight’s allowance; firms not reached wait for the next night');
  }
  if (missing) {
    cut = true;
    notes.push(r.ended === 'quiet'
      ? `It stopped reporting with ${missing} of the ${r.handed} firms handed to it not reported back`
      : `${missing} of the ${r.handed} firms handed to it were not reported back`);
  }
  if (r.failed) { cut = true; notes.push(`${plural(r.failed, 'reading')} PULSE could not apply`); }
  if (r.deep && (r.deep_ok || 0) < r.deep) notes.push(`${r.deep - (r.deep_ok || 0)} deep checks fell short of the full method`);
  if (r.shallow) notes.push(`${plural(r.shallow, 'report')} shorter than the method asked`);
  return { text: notes.length ? notes.join('. ') + '.' : '', cut };
}

/* THE GROK READER'S LAST ERROR. PULSE keeps one per day; on its own it read as current
   all day, even after the reader had worked again. With `last_error_at` and
   `last_ok_at` (newer PULSE) an error older than the last clean read is history, not a
   pause. An older PULSE sends neither, and the error is shown as current, as before. */
export function grokError(today?: { last_error?: string; last_error_at?: string | null; last_ok_at?: string | null }):
  { text: string; at: string; current: boolean; okAt: string } {
  const text = (today?.last_error || '').replace(/\s*\(HTTP \d+\)\s*$/, '');
  if (!text) return { text: '', at: '', current: false, okAt: '' };
  const errMs = Date.parse(String(today?.last_error_at || ''));
  const okMs = Date.parse(String(today?.last_ok_at || ''));
  const current = !(Number.isFinite(errMs) && Number.isFinite(okMs) && okMs > errMs);
  return { text, at: deskTime(today?.last_error_at), current, okAt: current ? '' : deskTime(today?.last_ok_at) };
}

/** How long before a live read counts as stale: three of its cycles. */
const LIVE_STALE_CYCLES = 3;

function Watching(p: NewsBriefProps & { adverse: NewsItem[] }) {
  const { mstat, running } = p;
  // The last good answers stay on screen when a later ask fails; the error says so.
  const [live, setLive] = useState<LiveStatus | null>(null);
  const [liveErr, setLiveErr] = useState<{ text: string; at: number } | null>(null);
  const [agents, setAgents] = useState<AgentsStatus | null>(null);
  const [agentsErr, setAgentsErr] = useState<{ text: string; at: number } | null>(null);
  const [open, setOpen] = useState<'' | 'gaps' | 'feeds' | 'uncovered' | 'runs'>('');
  const [startMsg, setStartMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [starting, setStarting] = useState(false);
  const [confirmRun, setConfirmRun] = useState(false);
  const toggle = (k: typeof open) => setOpen((o) => (o === k ? '' : k));

  const loadLive = useCallback(async () => {
    try { setLive(await liveService.status()); setLiveErr(null); }
    catch (e: any) { setLiveErr({ text: String(e?.message || e), at: Date.now() }); }
  }, []);
  const loadAgents = useCallback(async () => {
    try { setAgents(await agentsService.status()); setAgentsErr(null); }
    catch (e: any) { setAgentsErr({ text: String(e?.message || e), at: Date.now() }); }
  }, []);
  useEffect(() => {
    loadLive(); loadAgents();
    const t = setInterval(loadLive, 60_000);
    return () => clearInterval(t);
  }, [loadLive, loadAgents, p.refreshKey]);
  const agentBusy = Boolean(agents?.runs.some((r) => r.running));
  useEffect(() => {
    if (!agentBusy) return undefined;
    const t = setInterval(loadAgents, 15_000);
    return () => clearInterval(t);
  }, [agentBusy, loadAgents]);

  const mirror = mstat.mirror || agents?.mirror || null;
  const offWhy = mirror ? mirrorWhy(mirror) : '';
  const nowS = Date.now() / 1000;

  /* -- name search -- */
  const lastPass = !running && mstat.run?.finished && mstat.run.note ? mstat.run : null;
  const passFailed = Boolean(lastPass && /^could not/i.test(lastPass.note || ''));
  const searchTone: Tone = !mstat.enabled ? 'off' : passFailed ? 'bad' : mstat.gap_count > 0 ? 'warn' : 'ok';
  /* -- live feeds -- */
  const failed = (live?.feeds || []).filter((f) => !f.ok);
  const liveAt = Number(live?.cycle?.at || 0);
  const liveNotYet = Boolean(live?.enabled && !liveAt);
  const liveStale = Boolean(live?.enabled && liveAt && live.every_s
    && nowS - liveAt > LIVE_STALE_CYCLES * live.every_s);
  const liveTone: Tone = !live ? (liveErr ? 'bad' : 'off') : !live.enabled ? 'off'
    : liveNotYet || liveStale ? 'warn'
      : failed.length > live.feeds_total / 2 ? 'bad'
        : failed.length || live.cycle.search_error || liveErr ? 'warn' : 'ok';
  /* -- official records -- */
  const official = Object.entries(mstat.official || {});
  const offDown = official.filter(([, o]) => !o.ok);
  const offTone: Tone = !official.length ? 'off' : offDown.length ? 'warn' : 'ok';
  const uncovered = Object.entries(mstat.not_covered || {});
  /* -- agents -- */
  const runsOf = (a: string) => (agents?.runs || []).filter((r) => r.agent === a);
  const claudeLast = runsOf('claude')[0];
  const grokLast = runsOf('grok')[0];
  const stale = (r?: AgentRun) => !r || nowS - r.started_at > 36 * 3600;
  const claudeShort = claudeLast ? runShortfall(claudeLast) : { text: '', cut: false };
  const claudeTone: Tone = !agents ? (agentsErr ? 'bad' : 'off') : claudeLast?.running ? 'ok' : !claudeLast ? 'off'
    : stale(claudeLast) || claudeShort.cut ? 'warn' : 'ok';
  const an = mstat.analyst;
  const grokErr = grokError(an?.today);
  const grokTone: Tone = !an?.enabled && !grokLast ? 'off' : grokErr.current ? 'bad' : an?.budget_spent ? 'warn' : 'ok';
  const sweep = agents?.sweeps?.claude;

  const startClaude = async () => {
    setConfirmRun(false);
    if (!agents || mirror) return;
    setStarting(true);
    try {
      const r = await agentsService.runClaude(p.by, agents.claude.firms_per_run);
      setStartMsg({ ok: r.ok, text: r.message });
    } catch (e: any) {
      setStartMsg({ ok: false, text: 'The agent was not started: ' + String(e?.message || e) });
    } finally {
      setStarting(false);
      loadAgents();
    }
  };

  /* -- who had the adverse stories first -- */
  const counts = FINDERS.map((f) => ({ ...f, n: p.adverse.filter((x) => (x.foundBy || 'search') === f.key).length }));
  const total = counts.reduce((a, c) => a + c.n, 0);

  return (
    <Paper variant="outlined" sx={{ borderColor: tokens.line, px: 1.5, pt: 1.2, pb: 1 }}>
      <Typography component="h3" sx={{ fontSize: 13.5, fontWeight: 700, mb: 0.4 }}>How the book is watched</Typography>
      {/* One failed ask no longer blanks this panel: the last answer stays, said to be old. */}
      {p.statusErr && (
        <Box role="status" sx={{ mb: 0.6, px: 1, py: 0.5, borderLeft: `3px solid ${tokens.warn}`, bgcolor: '#FBF1DD',
          fontSize: 12, lineHeight: 1.45 }}>
          PULSE did not answer at {hhmm(p.statusErr.at)} ({p.statusErr.text}).
          {' '}{p.statusErr.okAt ? `These lines are as it last reported them, at ${hhmm(p.statusErr.okAt)}.` : 'These lines may be out of date.'}
          {' '}Trying again at {hhmm(p.statusErr.retryAt)}.
        </Box>
      )}
      <Box component="ul" sx={{ listStyle: 'none', m: 0, p: 0 }}>
        <Row tone={searchTone} label="Name search">
          {mstat.enabled ? (
            <>
              {mstat.searched_fresh.toLocaleString()} of {plural(mstat.firms, 'firm')} searched in the last {Math.round(mstat.refresh_hours)} h
              {mstat.hours ? <Box component="span" sx={{ color: tokens.muted }}>, nightly {mstat.hours}</Box> : null}
              {running ? (
                <>
                  <Sub>Searching now: {mstat.run.done || 0} of {mstat.run.total || '…'} firms, {plural(mstat.run.filed || 0, 'new story', 'new stories')} so far</Sub>
                  <LinearProgress variant={mstat.run.total ? 'determinate' : 'indeterminate'}
                    value={mstat.run.total ? Math.round(((mstat.run.done || 0) / mstat.run.total) * 100) : undefined}
                    sx={{ mt: 0.4, height: 3, borderRadius: 99 }} />
                </>
              ) : mstat.next_batch ? <Sub>Next batch at {clock(mstat.next_batch)}</Sub> : null}
              {lastPass && (
                <Sub tone={passFailed ? tokens.bad : /wait for the next/.test(lastPass.note || '') ? '#8A5A00' : undefined}>
                  Last pass, {dayClock(lastPass.finished!)}: {lastPass.note}
                </Sub>
              )}
              {mstat.gap_count > 0 && (
                <Sub tone={tokens.ink}>
                  <Link component="button" onClick={() => toggle('gaps')} aria-expanded={open === 'gaps'}
                    sx={{ fontSize: 11.5, color: '#8A5A00' }}>
                    {plural(mstat.gap_count, 'firm')} not completely searched in the last day
                  </Link>
                </Sub>
              )}
              {open === 'gaps' && (
                <Box component="ul" sx={{ m: 0, mt: 0.4, pl: 2, fontSize: 11.5, color: tokens.muted, maxHeight: 160, overflow: 'auto' }}>
                  {mstat.gaps.map((g) => (
                    <li key={g.id}><b>{g.name}</b>: {Object.entries(g.down || {}).map(([s, w]) => `${s} ${w}`).join('; ')
                      || (g.last_ok ? `last searched ${dayClock(g.last_ok)}` : 'not reached yet')}</li>
                  ))}
                  {mstat.gap_count > mstat.gaps.length && <li>and {mstat.gap_count - mstat.gaps.length} more</li>}
                </Box>
              )}
              {mstat.people && (
                <Sub tone={mstat.people.firms_with_people < mstat.firms / 2 ? '#8A5A00' : undefined}>
                  Promoters searched for {mstat.people.firms_with_people} of {mstat.firms} firms. Add key people on a firm to widen this.
                </Sub>
              )}
            </>
          ) : 'Off. Firms are searched only when someone asks.'}
        </Row>

        <Row tone={liveTone} label="Live feeds">
          {!live ? (liveErr ? `Could not read the live channel: ${liveErr.text}.` : 'Asking PULSE…')
            : !live.enabled ? 'Off. Stories arrive only from the name search and the agents.'
              : liveNotYet ? (
                <>Not read yet: PULSE has not finished a pass over the {live.feeds_total} feeds since it started
                  {live.cycle.running ? '; the first is running now' : ''}.</>
              ) : (
                <>
                  {live.feeds_total - failed.length} of {live.feeds_total} publisher feeds answering, read every {Math.round(live.every_s / 60)} min
                  <Sub tone={liveStale ? '#8A5A00' : undefined}>
                    Last read {dayClock(liveAt)}
                    {liveStale ? `, more than ${LIVE_STALE_CYCLES} cycles ago: the live channel may have stopped` : ''}
                  </Sub>
                  <Sub>
                    Today {plural(live.today.new || 0, 'story', 'stories')} read, {live.today.matched || 0} named our firms
                    {live.median_lag_minutes !== null ? `; on file a median ${lagText(live.median_lag_minutes)} after publishing` : ''}
                  </Sub>
                  {failed.length > 0 && (
                    <Sub>
                      <Link component="button" onClick={() => toggle('feeds')} aria-expanded={open === 'feeds'}
                        sx={{ fontSize: 11.5, color: '#8A5A00' }}>
                        {failed.length === 1 ? `${failed[0].name} is not answering` : `${failed.length} feeds not answering`}
                      </Link>
                    </Sub>
                  )}
                  {open === 'feeds' && (
                    <Box component="ul" sx={{ m: 0, mt: 0.4, pl: 2, fontSize: 11.5, color: tokens.muted }}>
                      {failed.map((f) => (
                        <li key={f.name}><b>{f.name}</b>: {f.error || 'no answer'}
                          {f.ok_at ? ` (last answered ${dayClock(f.ok_at)})` : ''}</li>
                      ))}
                    </Box>
                  )}
                  {live.cycle.search_error && <Sub tone="#8A5A00">Sector search: {live.cycle.search_error}</Sub>}
                </>
              )}
          {live && liveErr && (
            <Sub tone="#8A5A00">Could not ask again at {hhmm(liveErr.at)} ({liveErr.text}); this is the last answer.</Sub>
          )}
        </Row>

        <Row tone={offTone} label="Official records">
          {official.length ? (
            <Box component="span" sx={{ display: 'inline-flex', flexWrap: 'wrap', columnGap: 1.2, rowGap: 0.3 }}>
              {official.map(([src, o]) => (
                <Box component="span" key={src} tabIndex={0}
                  title={`${src}: ${o.ok ? '' : 'failed: '}${o.detail}${o.at ? `, read ${dayClock(o.at)}` : ''}`}
                  sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.5, whiteSpace: 'nowrap',
                    '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: 1, borderRadius: '3px' } }}>
                  <Dot tone={o.ok ? 'ok' : 'bad'} size={6} />
                  {src}
                  {o.matched ? <Box component="b" sx={{ color: tokens.bad }}>{o.matched}</Box> : null}
                </Box>
              ))}
            </Box>
          ) : 'Not read yet.'}
          <Sub>
            Read every hour{official.some(([, o]) => o.matched) ? '; a number is a record naming one of our firms' : ''}.
            {uncovered.length > 0 && (
              <>{' '}<Link component="button" onClick={() => toggle('uncovered')} aria-expanded={open === 'uncovered'}
                sx={{ fontSize: 11.5 }}>{uncovered.length} sources out of reach</Link></>
            )}
          </Sub>
          {offDown.length > 0 && (
            <Sub tone={tokens.bad}>{offDown.map(([s, o]) => `${s}: ${o.detail}`).join(' · ')}</Sub>
          )}
          {open === 'uncovered' && (
            <Box component="ul" sx={{ m: 0, mt: 0.4, pl: 2, fontSize: 11.5, color: tokens.muted }}>
              {uncovered.map(([k, v]) => <li key={k}><b>{k}</b>: {v}</li>)}
            </Box>
          )}
        </Row>

        <Row tone={claudeTone} label={<><AgentLogo agent="Claude" size={12} title="Claude search agent" />Claude</>}
          aside={p.oversees && agents?.claude.can_start ? (
            <Because why={offWhy}>
              <Button size="small" variant="outlined" disabled={Boolean(mirror) || starting || Boolean(claudeLast?.running)}
                onClick={() => setConfirmRun(true)}
                title={offWhy ? undefined : `Starts the Claude agent now, for up to ${agents.claude.firms_per_run} firms, due firms first`}>
                {claudeLast?.running ? 'Running' : starting ? 'Starting…' : 'Run now'}
              </Button>
            </Because>
          ) : undefined}>
          {!agents ? (agentsErr ? `Could not read the agents’ runs from PULSE: ${agentsErr.text}.` : 'Asking PULSE…')
            : !claudeLast ? 'Has not run yet.'
              : runSentence(claudeLast)}
          {claudeShort.text && <Sub tone={claudeShort.cut ? '#8A5A00' : undefined}>{claudeShort.text}</Sub>}
          {mstat.deep && mstat.deep.per_night > 0 && (
            <Sub tone={mstat.deep.priority && mstat.deep.priority_done_7d < mstat.deep.priority ? '#8A5A00' : undefined}>
              Deep checks this week: {mstat.deep.priority_done_7d} of {plural(mstat.deep.priority, 'client or flagged firm', 'clients and flagged firms')}
              {mstat.deep.done_7d > mstat.deep.priority_done_7d ? `, ${mstat.deep.done_7d - mstat.deep.priority_done_7d} more in rotation` : ''}
              {' '}({mstat.deep.per_night} a night)
            </Sub>
          )}
          {sweep?.open && (
            <Sub>{sweep.days}-day look back over the whole book: {sweep.covered} of {sweep.total} firms done</Sub>
          )}
          {claudeLast && stale(claudeLast) && !claudeLast.running && (
            <Sub tone="#8A5A00">No run for over a day and a half; its schedule may have stopped.</Sub>
          )}
          {agents && agentsErr && (
            <Sub tone="#8A5A00">Could not ask again at {hhmm(agentsErr.at)} ({agentsErr.text}); this is the last answer.</Sub>
          )}
          {startMsg && <Sub tone={startMsg.ok ? tokens.ok : tokens.bad}>{startMsg.text}</Sub>}
        </Row>

        <Row tone={grokTone} label={<><AgentLogo agent="Grok" size={12} title="Grok agent" />Grok</>}>
          {grokTone === 'off' ? 'Not set up on this server.'
            : grokErr.current ? (
              <>Paused{grokErr.at ? ` since ${grokErr.at}` : ''}: {grokErr.text}.
                <Sub>Stories it would have read wait for the next agent.{grokErr.at ? '' : ' (PULSE did not record when this happened.)'}</Sub></>
            ) : an?.budget_spent ? `Today’s $${an.daily_usd ?? ''} allowance is used; it resumes tomorrow.`
              : an?.enabled ? (
                <>Today: read {an.today?.read || 0}, filed {an.today?.filed || 0}
                  {an.daily_usd ? <Box component="span" sx={{ color: tokens.muted }}> · ${(an.today?.usd || 0).toFixed(2)} of ${an.daily_usd} a day</Box> : null}</>
              ) : grokLast ? runSentence(grokLast) : null}
          {grokErr.text && !grokErr.current && (
            <Sub>Error at {grokErr.at}: {grokErr.text}. It has read cleanly since, last at {grokErr.okAt}.</Sub>
          )}
        </Row>
      </Box>

      {(agents?.runs.length || 0) > 0 && (
        <Box sx={{ mt: 0.4 }}>
          <Link component="button" onClick={() => toggle('runs')} aria-expanded={open === 'runs'} sx={{ fontSize: 12 }}>
            {open === 'runs' ? 'Hide agent runs' : `Agent runs (${agents!.runs.length})`}
          </Link>
          {open === 'runs' && agents && <RunLog runs={agents.runs} />}
        </Box>
      )}

      {agents && (
        <ConfirmDialog open={confirmRun} title="Start the Claude agent now?"
          message={`It will search up to ${plural(agents.claude.firms_per_run, 'firm')}, the firms most due first, `
            + 'and uses the agent plan’s allowance for today. Its stories are filed as it reports.'}
          confirmLabel="Start the run" confirmColor="primary"
          onCancel={() => setConfirmRun(false)} onConfirm={startClaude} />
      )}

      {/* ---- who had the adverse stories first ---- */}
      <Box sx={{ borderTop: `1px solid ${tokens.line}`, mt: 1, pt: 1 }}>
        <Typography sx={{ fontSize: 12.5, fontWeight: 600, mb: 0.6 }}>
          Who found the {plural(total, 'ugly or bad story', 'ugly or bad stories')} first
          <Box component="span" sx={{ fontWeight: 400, color: tokens.muted }}> · last {p.days} days</Box>
        </Typography>
        {total > 0 ? (
          <>
            <Box aria-hidden sx={{ display: 'flex', height: 8, borderRadius: 99, overflow: 'hidden', bgcolor: tokens.line, mb: 0.6 }}>
              {counts.filter((c) => c.n).map((c) => (
                <Box key={c.key} sx={{ width: `${(c.n / total) * 100}%`, minWidth: 4, bgcolor: c.color,
                  opacity: p.picked && p.picked !== c.key ? 0.3 : 1 }} />
              ))}
            </Box>
            <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
              {counts.map((c) => {
                const on = p.picked === c.key;
                return (
                  <Box key={c.key} component="button" type="button" title={c.hint} aria-pressed={on}
                    disabled={!c.n} onClick={() => p.onPick(on ? '' : c.key)}
                    sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.6, font: 'inherit', fontSize: 12,
                      border: `1px solid ${on ? tokens.navy : tokens.line}`, bgcolor: on ? '#EEF3F8' : 'transparent',
                      color: c.n ? tokens.ink : tokens.muted, borderRadius: '6px', px: 0.9, py: 0.3,
                      cursor: c.n ? 'pointer' : 'default',
                      '&:hover:not(:disabled)': { borderColor: tokens.navy },
                      '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: 1 } }}>
                    <Box component="span" sx={{ width: 8, height: 8, borderRadius: '2px', bgcolor: c.color }} />
                    {c.label} <b>{c.n}</b>
                  </Box>
                );
              })}
              {p.picked && (
                <Link component="button" onClick={() => p.onPick('')} sx={{ fontSize: 12, ml: 0.5 }}>show all</Link>
              )}
            </Box>
            <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>Pick one to see only its stories in the list.</Typography>
          </>
        ) : (
          <Typography sx={{ fontSize: 12, color: tokens.muted }}>None in this window.</Typography>
        )}
      </Box>
    </Paper>
  );
}

const RUNS_SHOWN = 10;

/** Every agent run, for whoever wants to check the work behind the sentence above. */
function RunLog({ runs }: { runs: AgentRun[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? runs : runs.slice(0, RUNS_SHOWN);
  return (
    <Box sx={{ overflowX: 'auto', mt: 0.5 }}>
      <Box component="table" sx={{ borderCollapse: 'collapse', fontSize: 12, width: '100%',
        '& td, & th': { px: 0.8, py: 0.4, textAlign: 'left', borderTop: `1px solid ${tokens.line}`, whiteSpace: 'nowrap' },
        '& th': { fontWeight: 600, color: tokens.muted, borderTop: 0 },
        '& td.n, & th.n': { textAlign: 'right' } }}>
        <thead>
          <tr><th>Started</th><th>Agent</th><th className="n">Firms</th><th className="n" title="Stories PULSE had filed unread that the agent read · with the page opened · set aside as not about our firm">Read · opened · set aside</th>
            <th className="n" title="New stories filed · already on file">Filed · known</th><th className="n">Took</th></tr>
        </thead>
        <tbody>
          {shown.map((r) => {
            const short = runShortfall(r);
            const session = safeUrl(r.session_url);
            return (
              <tr key={r.id}>
                <td>{dayClock(r.started_at)}{r.by !== 'schedule' ? <Box component="span" sx={{ color: tokens.muted }}> · {r.by}</Box> : null}</td>
                <td><Box component="span" sx={{ display: 'inline-flex', gap: 0.5, alignItems: 'center' }}>
                  <AgentLogo agent={r.agent === 'grok' ? 'Grok' : 'Claude'} size={11} />{r.agent === 'grok' ? 'Grok' : 'Claude'}</Box></td>
                <td className="n" title={short.text || undefined}>
                  {r.reported}{r.handed ? ` of ${r.handed}` : ''}{r.deep ? ` · ${r.deep_ok || 0}/${r.deep} deep` : ''}
                  {short.cut ? <Box component="span" sx={{ color: '#8A5A00' }}> · cut short</Box>
                    : r.ended === 'cap' || r.ended === 'night_cap' ? <Box component="span" sx={{ color: tokens.muted }}> · at limit</Box> : null}</td>
                <td className="n">{r.read ? `${r.read} · ${r.opened ?? 'not known'} · ${r.set_aside || 0}` : '—'}
                  {r.failed ? <Box component="span" sx={{ color: tokens.bad }} title="Readings PULSE could not apply"> · {r.failed} failed</Box> : null}</td>
                <td className="n">{r.filed} · {r.already_on_file}{r.social ? ` (${r.social} LinkedIn/X)` : ''}</td>
                <td className="n">{r.running ? 'working' : `${Math.max(1, Math.round(r.minutes))} min`}
                  {session ? <> · <Link href={session} target="_blank" rel="noreferrer">open</Link></> : null}</td>
              </tr>
            );
          })}
        </tbody>
      </Box>
      {runs.length > RUNS_SHOWN && (
        <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.4 }}>
          {all ? `Showing all ${runs.length} runs.` : `Showing the latest ${RUNS_SHOWN} of ${runs.length} runs.`}{' '}
          <Link component="button" onClick={() => setAll((v) => !v)} sx={{ fontSize: 11.5 }}>
            {all ? `Show the latest ${RUNS_SHOWN}` : 'Show all'}
          </Link>
        </Typography>
      )}
    </Box>
  );
}

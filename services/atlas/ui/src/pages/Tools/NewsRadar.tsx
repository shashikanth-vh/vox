import { useState, useRef, useMemo, useEffect, useCallback } from 'react';
import { Box, Button, Chip, Typography, Paper, TextField, Accordion, AccordionSummary, AccordionDetails, Alert, Link, LinearProgress, Menu, MenuItem, ListItemText } from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useSearch } from '../../context/SearchContext';
import { CodeText } from '../../components/common/Pills';
import { db } from '../../api/atlasStore';
import { useAuth } from '../../auth/AuthContext';
import { can, whoCan } from '../../auth/rbac';
import { apiErr } from '../../api/http';
import ConfirmDialog from '../../components/common/ConfirmDialog';
import { tokens } from '../../theme';
import { newsService, monitorService, linkedFirms, evidenceText, news, watch, classify, fetchTerm, lastFailure, contextReason, isLiveBorrower, tradingName, safeUrl, SEV_LABEL, sevLabel, type Severity, type NewsItem, type Evidence, type MonitorStatus, type FoundBy } from '../../services/newsService';
import { EmailNewsDialog, EmailAllFirmsDialog } from './EmailDialogs';
import SchedulesDialog from './SchedulesDialog';
import { AgentLogo } from './AgentLogo';
import NewsBrief, { lagText, mirrorNotice, mirrorWhy, Because, readLead } from './NewsBrief';

export interface AdhocState {
  term: string; running: boolean; items: { headline: string; url: string; source: string; when: string; severity: Severity }[];
  err: string; dfrom: string; dto: string;
}
const BLANK_ADHOC: AdhocState = { term: '', running: false, items: [], err: '', dfrom: '', dto: '' };

const SEV_BG: Record<Severity, string> = {
  RED: tokens.bad, AMBER: tokens.warn, GREEN: tokens.ok,
  // POLICY is its own colour, not a shade of warning: a tariff order is not a problem
  // with the borrower, it is a change in the ground they stand on.
  BLUE: '#1F6FA8',
};

function SevPill({ s, category }: { s: Severity; category?: string }) {
  return (
    <Box component="span" sx={{ flex: '0 0 auto', fontSize: 10, fontWeight: 800, borderRadius: '99px',
      px: '9px', py: '2px', color: '#fff', bgcolor: SEV_BG[s] }}>{sevLabel(s, category)}</Box>
  );
}

// One headline row — click anywhere opens the source article.
function NewsLine({ severity, category, unconfirmed, headline, url, meta, onOpen, actions, flag, evidence, about, official, seen, agent, channel, lagMin, capped, quote, readBy, readNote, readHow, notRead, hint }: {
  severity: Severity; category?: string; unconfirmed?: string; headline: string; url?: string; meta: string;
  onOpen: () => void; actions?: React.ReactNode; flag?: string;
  evidence?: Evidence; about?: string; official?: boolean; seen?: boolean; agent?: string;
  channel?: string; lagMin?: number; capped?: boolean; quote?: string;
  readBy?: string; readNote?: string; readHow?: 'opened' | 'headline_only';
  notRead?: string; hint?: string;
}) {
  const ev = evidenceText(evidence);
  const link = safeUrl(url);
  return (
    <Box onClick={onOpen} title="Open the source article"
      sx={{ display: 'flex', alignItems: 'flex-start', gap: 1, py: 0.8, px: 1, cursor: 'pointer',
        borderTop: `1px solid ${tokens.line}`, borderLeft: `3px solid ${SEV_BG[severity]}`,
        '&:hover': { bgcolor: '#F7FAFB' } }}>
      <SevPill s={severity} category={category} />
      <Box sx={{ flex: 1, minWidth: 0, opacity: seen ? 0.7 : 1 }}>
        {/* Who it is about, when it was found through a director or promoter. */}
        {about && (
          <Typography sx={{ fontSize: 11, fontWeight: 700, color: '#1F6FA8' }}>{about}</Typography>
        )}
        <Typography sx={{ fontSize: 13, fontWeight: 600, lineHeight: 1.35, wordBreak: 'break-word' }}>
          {official && (
            <Box component="span" title="A regulator's own record, not a news report"
              sx={{ fontSize: 10, fontWeight: 800, color: tokens.navy, border: `1px solid ${tokens.navy}`,
                borderRadius: '4px', px: '4px', mr: 0.6, verticalAlign: 'middle' }}>RECORD</Box>
          )}
          {agent && (
            <Box component="span" sx={{ mr: 0.6, verticalAlign: 'middle', display: 'inline-flex' }}>
              <AgentLogo agent={agent}
                title={`Found by the ${agent} search agent — PULSE opened the link and checked it names the firm`} />
            </Box>
          )}
          {channel && (
            <Box component="span"
              title={`A ${channel} post, read by the agent through a search index — PULSE cannot open ${channel}; the post's words are quoted below. A claim, not a finding${capped ? '; held at amber until a second source says it' : ''}`}
              sx={{ fontSize: 10, fontWeight: 800, color: '#0A66C2', border: '1px solid #0A66C2',
                borderRadius: '4px', px: '4px', mr: 0.6, verticalAlign: 'middle' }}>{channel.toUpperCase()}</Box>
          )}
          {link ? <Link href={link} target="_blank" rel="noopener" underline="hover"
            onClick={(e) => e.stopPropagation()} sx={{ color: tokens.navy }}>{headline} ↗</Link> : headline}
          {lagMin !== undefined && (
            <Box component="span" title="Filed by the live channel this long after the story was published"
              sx={{ fontSize: 10.5, fontWeight: 700, color: tokens.ok, ml: 0.6, whiteSpace: 'nowrap' }}>
              live · {lagText(lagMin)}
            </Box>
          )}
        </Typography>
        <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>{meta}{seen ? ' · ✓ seen' : ''}</Typography>
        {quote && (
          <Typography sx={{ fontSize: 11.3, fontStyle: 'italic', color: '#3A4A5A', mt: 0.2 }}>
            “{quote}”{capped ? ' — red once a second source says it' : ''}
          </Typography>
        )}
        {unconfirmed && (
          <Typography sx={{ fontSize: 11.3, color: tokens.muted, mt: 0.2 }}>Not confirmed: {unconfirmed}</Typography>
        )}
        {/* WHAT THE AGENT ACTUALLY READ. "Claude read it" over a judgement made from the
            headline alone (the page would not open) claims a reading that did not happen. */}
        {readBy && readNote && (
          <Typography title={readHow === 'opened'
            ? `${readBy} opened the story and judged it by the desk's rules after PULSE filed it on the headline`
            : readHow === 'headline_only'
              ? `${readBy} could not open the page, so it judged the headline and snippet only. Open the source before acting`
              : `${readBy}'s reading, filed before PULSE recorded whether the page was opened`}
            sx={{ fontSize: 11.3, color: readHow === 'opened' ? '#2F4A3A' : '#5A4A1F', mt: 0.2 }}>
            <b>{readLead(readBy, readHow)}:</b> {readNote}</Typography>
        )}
        {notRead && (
          <Typography sx={{ fontSize: 11.3, color: tokens.muted, mt: 0.2 }}>
            Graded by the headline rules; no agent read it ({notRead}).
          </Typography>
        )}
        {/* AN ALLEGATION IS NOT AN ORDER. Both are Ugly; the desk has to tell a probe
            from a ban before it acts, and the line says which this story is. */}
        {ev && (
          <Typography title="PRISM's reading of the headline (or the regulator's record) — open the source before acting"
            sx={{ fontSize: 11.3, color: '#5A4A1F', mt: 0.2 }}>{ev}</Typography>
        )}
        {/* The context flip, explained where it is read. Good-looking news on a firm we
            have lent to is a question, and the answer to "why is this flagged?" has to
            be one hover away or the flag is just noise. */}
        {flag && (
          <Typography title={flag} sx={{ fontSize: 11.3, fontWeight: 600, color: tokens.warn, mt: 0.2 }}>
            ⚠ good-news check — live borrower: {flag}
          </Typography>
        )}
        {/* The browser's keyword rules, offered as a second look. The grade on the left
            is PULSE's and stays PULSE's. */}
        {!flag && hint && (
          <Typography title="The browser's headline rules, not the grade: the grade is PULSE's"
            sx={{ fontSize: 11.3, color: tokens.muted, mt: 0.2 }}>
            Worth a second look, as we lend to this firm: {hint}
          </Typography>
        )}
      </Box>
      {actions && <Box onClick={(e) => e.stopPropagation()} sx={{ display: 'flex', gap: 0.5 }}>{actions}</Box>}
    </Box>
  );
}

export default function NewsRadar() {
  const { user } = useAuth();
  const { search } = useSearch();
  const [, force] = useState(0);
  const bump = () => force((n) => n + 1);

  const [sev, setSev] = useState<Severity | ''>('');
  /* LIVE EXPOSURE is not a colour.
     Severity says how bad a story is; exposure says whose money is in it — and the
     question that actually matters ("ugly news on a name we have lent to") needs BOTH
     at once. Putting exposure in the colour row would make it look mutually exclusive
     with Ugly, which is the opposite of how it is used, so it is its own toggle and it
     combines with whatever colour is selected. */
  const [liveOnly, setLiveOnly] = useState(false);
  const [agentsOnly, setAgentsOnly] = useState(false);
  // The proof panel's tiles: only the stories one finder had first.
  const [finder, setFinder] = useState<FoundBy | ''>('');
  // "Waiting for a look": ugly and bad stories nobody has marked seen.
  const [waitingOnly, setWaitingOnly] = useState(false);
  const [moreAt, setMoreAt] = useState<HTMLElement | null>(null);
  const [scan, setScan] = useState({ running: false, done: 0, total: 0, found: 0, failTerms: 0, why: '', firms: 0 });
  const [adhoc, setAdhoc] = useState<AdhocState>(BLANK_ADHOC);
  const [qBox, setQBox] = useState('');
  const ctrl = useRef<AbortController | null>(null);
  const stopped = useRef(false);

  const [emailNews, setEmailNews] = useState(false);
  const [emailAll, setEmailAll] = useState(false);
  const [sched, setSched] = useState<false | 'all' | 'plain'>(false);

  /* THE MONITOR'S FINDINGS ARE THE BOOK. PULSE searches every firm through the day and
     files what it finds in the Register; this screen opens on those, read as the
     signed-in user. "Scan all now" is there for when the desk wants it this minute. */
  const [findings, setFindings] = useState<NewsItem[]>([]);
  const [days, setDays] = useState(30);
  /* THE LAST READ THAT WORKED, and what it could not cover. `days` is the window it
     was for: after the window changes, the list on screen belongs to the old one until
     the new read lands, and the brief must not call it this window's answer. */
  const [read, setRead] = useState<{ at: number; days: number; gaps: string[] } | null>(null);
  const [mstat, setMstat] = useState<MonitorStatus | null>(null);
  /* The monitor's status, when the last ask failed: the error, when, and how many in a
     row (for the backoff). The last good status stays on screen, marked as stale. */
  const [sErr, setSErr] = useState<{ text: string; at: number; fails: number } | null>(null);
  const [statusAt, setStatusAt] = useState(0);
  const [mErr, setMErr] = useState('');
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<{ sev: 'info' | 'error'; text: string } | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const readSeq = useRef(0);

  const loadFindings = useCallback(async () => {
    const seq = ++readSeq.current;
    setLoading(true);
    try {
      const r = await monitorService.findings(days);
      if (seq !== readSeq.current) return;      // a newer read (another window) is on its way
      setFindings(r.items); setRead({ at: Date.now(), days, gaps: r.gaps }); setMErr('');
    } catch (e: any) {
      if (seq !== readSeq.current) return;
      setMErr('Could not read the findings from the Register: ' + String(e?.message || e));
    } finally { if (seq === readSeq.current) setLoading(false); }
  }, [days]);
  const loadStatus = useCallback(async () => {
    try {
      setMstat(await monitorService.status());
      setSErr(null); setStatusAt(Date.now());
    } catch (e: any) {
      // Never blank the brief for one failed call: keep the last good status and say it
      // is stale. With no status ever, the screen says the monitor is not answering;
      // it does not quietly turn into a browser-only radar.
      setSErr((p) => ({ text: String(e?.message || e), at: Date.now(), fails: (p?.fails || 0) + 1 }));
    }
  }, []);
  useEffect(() => { loadFindings(); }, [loadFindings]);
  useEffect(() => { loadStatus(); }, [loadStatus]);
  const running = Boolean(mstat?.run?.running);
  /* The status is asked for all the time: every 10 s while a pass runs, every minute
     otherwise, and after a failure 15 s, 30 s, 1 min … up to 5 min apart. Each answer
     (or failure) sets new state, which schedules the next ask. */
  const fails = sErr?.fails || 0;
  const nextIn = fails ? Math.min(300_000, 15_000 * 2 ** (fails - 1)) : running ? 10_000 : 60_000;
  useEffect(() => {
    const t = setTimeout(loadStatus, nextIn);
    return () => clearTimeout(t);
  }, [nextIn, loadStatus, mstat, sErr]);
  // While a pass runs: the findings it has filed every minute, and once more when it ends.
  useEffect(() => {
    if (!running) return undefined;
    const fi = setInterval(loadFindings, 60_000);
    return () => { clearInterval(fi); loadFindings(); };
  }, [running, loadFindings]);

  /* A COPY OF ANOTHER SERVER'S RADAR (the test box mirroring production) runs nothing:
     every control that would start work is off, and says why. */
  const mirror = mstat?.mirror || null;
  const offWhy = mirror ? mirrorWhy(mirror) : '';
  // "Seen" and "Not relevant" are Register writes gated on edit_intel; offered only to
  // the roles that hold it, so a credit reader is not handed a button that 403s.
  const canTriage = can(user.roles, 'editIntel');
  const refreshAll = () => { loadFindings(); loadStatus(); setRefreshKey((k) => k + 1); };

  // The local store still holds what this browser scanned itself (policy sweeps, and
  // the fallback when no monitor answers); a story already among the findings is shown once.
  const seenKeys = new Set(findings.map((n) => n.code + '|' + n.headline.toLowerCase()));
  const all = [...findings,
    ...news().filter((n) => !seenKeys.has(n.code + '|' + n.headline.toLowerCase()))];
  const reds = all.filter((n) => n.severity === 'RED').length;
  const ambs = all.filter((n) => n.severity === 'AMBER').length;
  const blues = all.filter((n) => n.severity === 'BLUE').length;
  const greens = all.filter((n) => n.severity === 'GREEN').length;
  const codes = Object.keys(db().clients || {});
  const lives = all.filter((n) => isLiveBorrower(n.code)).length;
  const byAgents = all.filter((n) => n.agent).length;

  const q = search.trim().toLowerCase();
  const shown = all.filter((n) =>
    (!sev || n.severity === sev)
    && (!liveOnly || isLiveBorrower(n.code))
    && (!agentsOnly || Boolean(n.agent))
    && (!finder || (n.foundBy || 'search') === finder)
    && (!waitingOnly || ((n.severity === 'RED' || n.severity === 'AMBER') && !n.acknowledged && Boolean(n.intelId)))
    && (!q || [n.headline, db().clients?.[n.code]?.name, n.code, n.term, n.source]
      .some((x) => String(x || '').toLowerCase().includes(q))));

  /* The colour tiles read the AD-HOC results as well as the book. They used to filter
     only the stored news, so picking Ugly while a search was on screen silently did
     nothing to it — the one list the desk was actually looking at. */
  const adhocShown = useMemo(
    () => (sev ? adhoc.items.filter((n) => n.severity === sev) : adhoc.items),
    [adhoc.items, sev]);

  // Ugly / bad stories per firm, for the linked-firm line on each card.
  const adverseOf = new Map<string, number>();
  all.forEach((n) => {
    if (n.severity === 'RED' || n.severity === 'AMBER') adverseOf.set(n.code, (adverseOf.get(n.code) || 0) + 1);
  });

  // Group by firm, most-adverse first.
  const groups = useMemo(() => {
    const by: Record<string, NewsItem[]> = {};
    shown.forEach((n) => { (by[n.code] = by[n.code] || []).push(n); });
    return Object.entries(by).sort((a, b) => {
      const ra = a[1].filter((n) => n.severity === 'RED').length;
      const rb = b[1].filter((n) => n.severity === 'RED').length;
      return rb - ra || b[1].length - a[1].length;
    });
  }, [shown]);

  /* ---------------- scans ---------------- */
  /** Scan every firm now — on the server, in the background, paced for Google. The
   *  browser sweep below is kept only for a deployment with no monitor. */
  const [askBrowser, setAskBrowser] = useState(false);
  const scanAllNow = async (mode: 'all' | 'history' | 'official' = 'all') => {
    if (mirror) return;
    if (!mstat) {
      // NO SILENT FALLBACK. With no answer from the monitor, a browser sweep is a
      // different thing (slower, this tab only, kept in this browser), so the desk is
      // asked first rather than given one under the server's button.
      if (mode === 'all') setAskBrowser(true);
      else setNotice({ sev: 'error', text: 'PULSE’s news monitor is not answering, so this cannot be started now.' });
      return;
    }
    const r = await monitorService.scanAll(user.full, mode);
    setNotice({ sev: r.ok ? 'info' : 'error', text: r.message });
    await loadStatus();
  };

  const scanAll = async () => {
    if (scan.running || mirror) return;
    // total 0 until the sweep knows its term list — an honest "reading the register…"
    // beats a fake denominator taken from the firm count.
    setScan({ running: true, done: 0, total: 0, found: 0, failTerms: 0, why: '', firms: codes.length });
    const progress = (p: { done: number; total: number; found: number }) =>
      setScan((s) => ({ ...s, done: p.done, total: p.total, found: p.found }));
    let r: { found: number; failTerms: number; firms: number };
    try {
      // ONE request; PULSE fans out next to the upstreams.
      r = await newsService.sweepAll(user.full, progress);
    } catch {
      // No PULSE in front of this build (a static host, or the gateway is down): fall
      // back to the old firm-by-firm walk rather than leaving the desk with nothing.
      r = await newsService.scanAll(user.full, progress);
    }
    // A sweep that files nothing across 400 firms is either a quiet news week or a
    // broken pipe, and the count alone cannot say which — so carry the last reason.
    setScan((s) => ({ ...s, running: false, done: s.total, found: r.found,
                      firms: r.firms, failTerms: r.failTerms, why: lastFailure() }));
    bump();
  };

  /* Is it us or the network? The one question the search itself cannot answer: no
     articles reads the same for a quiet company and a container with no egress. */
  const [probe, setProbe] = useState('');
  const runProbe = async () => {
    setProbe('checking the news sources…');
    try {
      const out: any = await newsService.diagnostics();
      setProbe([
        out.summary + ' — ' + (out.sources || []).map((s: any) =>
          `${s.name}: ${s.ok ? `ok (${s.ms}ms, ${s.count} items)` : s.error}`).join(' · '),
        // A digest that never arrives and a schedule that never fires look identical
        // from here, and both are usually one unset variable. Say which.
        out.email ? 'Email — ' + out.email.detail : '',
        out.scheduler ? 'Schedules — ' + out.scheduler.detail
          + (out.scheduler.next_run ? ` · next ${String(out.scheduler.next_run).slice(0, 16).replace('T', ' ')}` : '') : '',
      ].filter(Boolean).join('  |  '));
    } catch (e: any) {
      setProbe('could not reach PULSE itself — ' + String(e?.message || e));
    }
  };

  const [busyFirm, setBusyFirm] = useState('');
  const scanOne = async (code: string) => {
    if (mirror) return;
    const name = db().clients?.[code]?.name || code;
    setBusyFirm(code);
    try {
      if (mstat && (db().clients as any)?.[code]?.entityId) {
        const r = await monitorService.scanFirm(code, user.full);
        setNotice({ sev: r.ok ? 'info' : 'error', text: `${name}: ${r.message}` });
        await loadFindings();
      } else {
        // Said, not done quietly: this search ran in the browser, and its stories stay here.
        const r = await newsService.scanCompany(code, user.full);
        setNotice({ sev: r.fails ? 'error' : 'info',
          text: `${name}: searched from this browser, as ${mstat ? 'the firm is not on the Register yet' : 'PULSE’s monitor is not answering'}. `
            + `${r.added} new ${r.added === 1 ? 'story' : 'stories'}, kept in this browser only`
            + (r.fails ? `; ${r.fails} search${r.fails === 1 ? '' : 'es'} failed (${lastFailure() || 'no reason given'})` : '') + '.' });
      }
    } finally { setBusyFirm(''); bump(); }
  };

  /** The Register's refusal, in words the desk can act on. */
  const triageErr = (e: any, what: string) => (e?.response?.status === 403
    ? `The Register would not let you ${what}: you can mark stories only on firms you cover (${apiErr(e, what)}).`
    : `Could not ${what}: ${apiErr(e, what)}`);

  // The story just set aside, so it can be brought back. The Register's acknowledge
  // clears the dismissal (custom.py acknowledge_intel), so Undo returns it marked seen.
  const [undo, setUndo] = useState<NewsItem | null>(null);
  const triage = async (n: NewsItem, how: 'seen' | 'dismiss') => {
    try {
      if (how === 'seen') await monitorService.acknowledge(n, user.full);
      else await monitorService.dismiss(n, user.full);
      setFindings((fs) => how === 'dismiss' ? fs.filter((f) => f.id !== n.id)
        : fs.map((f) => (f.id === n.id ? { ...f, acknowledged: true } : f)));
      if (how === 'dismiss') setUndo(n);
    } catch (e: any) {
      setNotice({ sev: 'error', text: triageErr(e, how === 'seen' ? 'mark this story seen' : 'set this story aside') });
    }
  };
  const undoDismiss = async () => {
    const n = undo;
    if (!n) return;
    try {
      await monitorService.acknowledge(n, user.full);
      setFindings((fs) => [{ ...n, acknowledged: true }, ...fs.filter((f) => f.id !== n.id)]);
      setUndo(null);
    } catch (e: any) {
      setNotice({ sev: 'error', text: triageErr(e, 'bring this story back') });
    }
  };

  // The risk that never names the firm — state-level tariff / ALMM / open-access moves.
  const [policyBusy, setPolicyBusy] = useState('');
  const policyScan = async (code: string) => {
    setPolicyBusy(code);
    try {
      const r = await newsService.policyScan(code, user.full);
      if (!r.state) window.alert('Set this firm’s State first — policy risk is state-scoped.');
    } finally { setPolicyBusy(''); bump(); }
  };

  const addTerm = (code: string) => {
    const name = db().clients?.[code]?.name || code;
    const t = window.prompt(`Watch term for ${name} — owner / promoter / brand / plant name:`, '');
    if (!t || !t.trim()) return;
    newsService.addTerm(code, t, user.full); bump();
  };
  const delTerm = (code: string, i: number) => { newsService.delTerm(code, i); bump(); };

  const setVerdict = (id: string, v: string) => { newsService.verdict(id, v, user.full); bump(); };

  const clearAll = () => {
    const n = all.length;
    if (!n) return;
    if (!window.confirm(`Clear all stored firm news (${n} items)? This starts the radar fresh — scans and verdicts are removed.`)) return;
    newsService.clearAll(user.full); bump();
  };

  /* ---------------- ad-hoc search ---------------- */
  const searchStop = () => {
    if (!adhoc.running) return;
    stopped.current = true;
    try { ctrl.current?.abort(); } catch { /* already gone */ }
    setAdhoc((a) => ({ ...a, running: false }));
  };

  const searchGo = async () => {
    if (adhoc.running) { searchStop(); return; }   // TOGGLE: 2nd click stops
    const term = qBox.trim();
    if (!term) return;
    if (adhoc.dfrom && adhoc.dto && adhoc.dfrom > adhoc.dto) {
      setAdhoc((a) => ({ ...a, err: 'From date is after To date' })); return;
    }
    stopped.current = false;
    ctrl.current = typeof AbortController !== 'undefined' ? new AbortController() : null;
    setAdhoc((a) => ({ ...a, term, running: true, items: [], err: '' }));
    try {
      const arts = await fetchTerm(term, adhoc.dfrom, adhoc.dto, ctrl.current?.signal);
      if (stopped.current) return;                 // ignore a late result after Stop
      setAdhoc((a) => ({
        ...a, running: false,
        // PULSE already judged these; only a fallback source leaves it to us.
        items: arts.map((x) => ({ ...x, severity: x.severity || classify(x.headline)[0] })),
      }));
    } catch (e: any) {
      if (stopped.current || e?.name === 'AbortError') { setAdhoc((a) => ({ ...a, running: false })); return; }
      // Say WHAT failed. The old text guessed one cause — a file:// page — and read as
      // nonsense to a desk sitting on the gateway over HTTPS, while the server had
      // already explained itself (a permission it lacks, a service that is down, an
      // upstream that would not answer). Show that, and keep the file:// hint only for
      // the case it actually describes.
      const why = String(e?.message || '').trim();
      const local = location.protocol === 'file:';
      setAdhoc((a) => ({
        ...a, running: false,
        err: 'News search failed'
          + (why ? ' — ' + why : '.')
          + (local ? ' This page was opened as a local file; browsers block cross-site news calls from file://. Run it from the PRISM gateway.' : ''),
      }));
    }
  };

  const searchClear = () => { setAdhoc(BLANK_ADHOC); setQBox(''); };

  // v12's nrSearchWatch(): attach the searched term to a firm's watch list by code.
  const saveAsWatchTerm = () => {
    const pick = window.prompt(`Save “${adhoc.term}” as a watch term. Type the Group Code of the firm to attach it to:`, '');
    if (!pick) return;
    const code = pick.trim().toUpperCase();
    if (!db().clients?.[code]) { window.alert('No firm with code ' + code); return; }
    newsService.addTerm(code, adhoc.term, user.full); bump();
  };

  /* THE COUNT IS THE FILTER.
     Two rows said the same thing: tiles reporting "25 ugly", and chips to filter to
     Ugly. The desk reads the number, then hunts for the matching chip — two controls
     for one intention, on a bar wide enough to wrap. The tile IS the button now: it
     carries the count in its own colour and selecting it filters to that colour, so
     what you read and what you press are the same object. `items` clears back to
     everything; `firms watched` is context rather than a colour, so it stays inert. */
  const stat = (label: string, value: number | string, opts?: {
    color?: string; filter?: Severity | ''; title?: string;
  }) => {
    const pickable = opts?.filter !== undefined;
    const on = pickable && sev === opts!.filter;
    return (
      <Paper variant="outlined" key={label} title={opts?.title}
        onClick={pickable ? () => setSev(opts!.filter!) : undefined}
        sx={{ display: 'flex', alignItems: 'baseline', gap: 0.7, userSelect: 'none',
          cursor: pickable ? 'pointer' : 'default',
          // A 2px border on selection eats 1px of padding, so the tile does not jump.
          borderWidth: on ? 2 : 1, px: on ? '11px' : '12px', py: on ? '4.6px' : '5.6px',
          borderColor: on ? (opts?.color || tokens.teal) : tokens.line,
          bgcolor: on ? '#F0F8F6' : tokens.card,
          ...(pickable ? { '&:hover': { borderColor: opts?.color || tokens.tealHi } } : {}) }}>
        <Typography component="b" sx={{ fontSize: 15, fontWeight: 700, color: opts?.color }}>{value}</Typography>
        <Typography sx={{ fontSize: 12, color: tokens.muted }}>{label}</Typography>
      </Paper>
    );
  };

  return (
    <>
      {mirror && (
        <Alert severity="info" sx={{ fontSize: 12.5, mb: 1 }}>{mirrorNotice(mirror)}</Alert>
      )}
      {/* ---- today on the book: what is waiting, and how the book is watched ---- */}
      {mstat ? (
        <NewsBrief findings={findings} loading={loading} error={mErr}
          read={read}
          days={days} onDays={setDays} onRefresh={refreshAll} refreshKey={refreshKey}
          mstat={mstat} running={running}
          statusErr={sErr ? { text: sErr.text, at: sErr.at, retryAt: sErr.at + nextIn, okAt: statusAt } : null}
          picked={finder} onPick={setFinder}
          waitingOnly={waitingOnly} onWaitingOnly={setWaitingOnly}
          onTriage={triage} canTriage={canTriage} triageWho={whoCan('editIntel')}
          onOpen={(n) => newsService.open(n, user.full)}
          by={user.full}
          oversees={(user.roles as string[]).some((r) => r === 'Admin' || r === 'Management')} />
      ) : sErr ? (
        <Alert severity="error" sx={{ fontSize: 12.5, mb: 1 }}
          action={<Button color="inherit" size="small" onClick={refreshAll}>Try again</Button>}>
          PULSE’s news monitor is not answering ({sErr.text}), so this screen cannot say how the book is
          being watched or start a search on the server. Trying again at {new Date(sErr.at + nextIn)
            .toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.
        </Alert>
      ) : null}
      {/* THE FILTER BAR SITS ABOVE EVERYTHING IT FILTERS.
          It used to live below the search box and its results, which read as though the
          colours belonged to the firm list alone — so a desk searching one company saw
          the chips underneath and never thought to use them on what it was looking at.
          Above both, one control governs the search results and the book alike. */}
      {/* ---- register KPIs + filters ---- */}
      <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, alignItems: 'center', mb: 1 }}>
        {stat('items', all.length, { filter: '', title: 'Everything on file — clears the filter' })}
        {stat('good', greens, { color: tokens.ok, filter: 'GREEN' })}
        {stat('ugly', reds, { color: tokens.bad, filter: 'RED' })}
        {stat('bad or to check', ambs, { color: tokens.warn, filter: 'AMBER', title: 'Bad, watch, group and verify: the label on each story says which' })}
        {blues > 0 && stat('policy', blues, { color: SEV_BG.BLUE, filter: 'BLUE' })}
        {stat('firms watched', codes.length)}
        {/* A SECOND AXIS, set apart by a rule: exposure is not a colour, and it
            COMBINES with whichever colour is selected rather than replacing it.
            "Ugly + Live exposure" is the view the credit desk actually wants, and one
            exclusive row of tiles could never express it. */}
        {lives > 0 && (
          <>
            <Box sx={{ width: '1px', height: 24, bgcolor: tokens.line, mx: 0.2 }} />
            <Chip label={`Money out (${lives})`} clickable size="small"
              variant={liveOnly ? 'filled' : 'outlined'} color={liveOnly ? 'primary' : 'default'}
              title="Only firms we already have money out to — combines with the colour"
              onClick={() => setLiveOnly((v) => !v)} />
          </>
        )}
        {/* What the search agents (Claude, Grok) added beyond PULSE's own name search —
            combines with the colour and with Live exposure. */}
        {byAgents > 0 && (
          <Chip label={`Found by agents (${byAgents})`} clickable size="small"
            variant={agentsOnly ? 'filled' : 'outlined'} color={agentsOnly ? 'primary' : 'default'}
            title="Only stories the Claude or Grok search agent found — combines with the colour"
            onClick={() => setAgentsOnly((v) => !v)} />
        )}
        {/* Filters set from the brief above, shown where the list is, so a narrowed
            list always says why it is narrow. */}
        {waitingOnly && (
          <Chip size="small" color="primary" label="Waiting for a look" onDelete={() => setWaitingOnly(false)} />
        )}
        {finder && (
          <Chip size="small" color="primary" onDelete={() => setFinder('')}
            label={`Found first by ${{ search: 'the name search', live: 'a live feed', official: 'an official record', agent: 'an agent' }[finder]}`} />
        )}
        <Box sx={{ flex: 1 }} />
        <Because why={offWhy}>
          <Button variant="contained" disabled={Boolean(mirror) || scan.running || running} onClick={() => scanAllNow('all')}
            title={offWhy ? undefined : "Search every firm and its promoters now, in the background, at Google's pace"}>
            {scan.running || running ? 'Searching…' : 'Search all firms now'}
          </Button>
        </Because>
        <Button onClick={(e) => setMoreAt(e.currentTarget)} aria-haspopup="menu"
          aria-expanded={Boolean(moreAt)} endIcon={<ExpandMoreIcon fontSize="small" />}>More</Button>
        <Menu anchorEl={moreAt} open={Boolean(moreAt)} onClose={() => setMoreAt(null)}
          MenuListProps={{ dense: true, sx: { maxWidth: 360 } }}>
          {all.length > 0 && (
            <MenuItem onClick={() => { setMoreAt(null); setEmailAll(true); }}>
              <ListItemText primary="Email firms’ news" secondary="Send each firm’s stories to whoever covers it" />
            </MenuItem>
          )}
          <MenuItem disabled={Boolean(mirror)} onClick={() => { setMoreAt(null); setSched('all'); }}>
            <ListItemText primary="Schedule a search" secondary={offWhy || 'Search every firm at a set time and email the result'} />
          </MenuItem>
          {mstat && (
            <MenuItem disabled={Boolean(mirror) || running} onClick={() => { setMoreAt(null); scanAllNow('official'); }}>
              <ListItemText primary="Check the official records now"
                secondary={offWhy || 'Every firm against IBBI insolvency notices, SEBI orders, NSE filings, rating actions and NCLT lists: a few minutes'} />
            </MenuItem>
          )}
          {mstat && (
            <MenuItem disabled={Boolean(mirror) || running} onClick={() => { setMoreAt(null); scanAllNow('history'); }}>
              <ListItemText primary="Search 12 months back"
                secondary={offWhy || "Every firm and its promoters, a year back, plus the official records' history: hours"} />
            </MenuItem>
          )}
          <MenuItem onClick={() => { setMoreAt(null); runProbe(); }}>
            <ListItemText primary="Test the news sources" secondary="Is it a quiet week, or can this server not reach the news?" />
          </MenuItem>
          {news().length > 0 && (
            <MenuItem onClick={() => { setMoreAt(null); clearAll(); }} sx={{ color: tokens.bad }}>
              <ListItemText primary="Clear this browser’s own scans" secondary="The monitor’s findings are kept" />
            </MenuItem>
          )}
        </Menu>
      </Box>

      {/* Not dismissable: it is the state of the list below, not a message about it. With
          the brief on screen, the brief says it, once. */}
      {mErr && !mstat && (
        <Alert severity="warning" sx={{ py: 0, fontSize: 12, mb: 1 }}
          action={<Button color="inherit" size="small" onClick={loadFindings} disabled={loading}>Try again</Button>}>
          {mErr}{read ? `. The list below is the read from ${new Date(read.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}${read.days !== days ? `, for the last ${read.days} days` : ''}.` : '. No findings from the monitor are shown.'}
        </Alert>
      )}
      {notice && (
        <Alert severity={notice.sev} onClose={() => setNotice(null)} sx={{ py: 0, fontSize: 12, mb: 1 }}>{notice.text}</Alert>
      )}
      {undo && (
        <Alert severity="info" onClose={() => setUndo(null)} sx={{ py: 0, fontSize: 12, mb: 1 }}
          action={<Button color="inherit" size="small" onClick={undoDismiss}
            title="Brings the story back for the whole desk, marked seen">Undo</Button>}>
          “{undo.headline.slice(0, 90)}{undo.headline.length > 90 ? '…' : ''}” is hidden for the whole desk.
        </Alert>
      )}

      {probe && (
        <Alert severity={/^NO source|could not reach/.test(probe) ? 'error' : 'info'}
          onClose={() => setProbe('')} sx={{ py: 0, fontSize: 12, mb: 1 }}>
          {probe}
        </Alert>
      )}
      {/* ---- ad-hoc search ---- */}
      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', mb: 0.8 }}>
        <TextField value={qBox} onChange={(e) => setQBox(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') searchGo(); }}
          placeholder="🔎 Search any name — company, owner, partner, plant…"
          sx={{ flex: '1 1 200px', minWidth: 0 }} />
        <Button variant="contained" onClick={searchGo}
          sx={{ flex: { xs: '1 1 100%', sm: '0 0 auto' },
            ...(adhoc.running ? { background: 'linear-gradient(135deg,#B3432B,#C85A3F)' } : {}) }}>
          {adhoc.running ? '■ Stop' : 'Search news'}
        </Button>
      </Box>
      <Box sx={{ display: 'flex', gap: 1.2, alignItems: 'center', flexWrap: 'wrap', mb: 0.5 }}>
        <TextField type="date" label="From" InputLabelProps={{ shrink: true }} value={adhoc.dfrom}
          sx={{ flex: { xs: '1 1 40%', sm: '0 0 auto' } }}
          onChange={(e) => setAdhoc((a) => ({ ...a, dfrom: e.target.value }))} />
        <TextField type="date" label="To" InputLabelProps={{ shrink: true }} value={adhoc.dto}
          sx={{ flex: { xs: '1 1 40%', sm: '0 0 auto' } }}
          onChange={(e) => setAdhoc((a) => ({ ...a, dto: e.target.value }))} />
        <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>leave blank = last 3 months</Typography>
        <Box sx={{ flex: 1 }} />
        {(adhoc.term || adhoc.items.length) ? <Button onClick={searchClear}>↺ New search</Button> : null}
        <Button onClick={() => setSched('plain')}>Schedules</Button>
      </Box>

      {adhoc.term && (
        <Paper variant="outlined" sx={{ borderColor: tokens.line, p: 1.2, mb: 1.8 }}>
          <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', mb: 0.5 }}>
            <Typography component="b" sx={{ fontSize: 13, fontWeight: 700 }}>Results for “{adhoc.term}”</Typography>
            <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
              {adhoc.running ? 'searching…'
                : sev && adhocShown.length !== adhoc.items.length
                  ? `${adhocShown.length} of ${adhoc.items.length} real articles`
                  : `${adhoc.items.length} real articles`}
            </Typography>
            <Box sx={{ flex: 1 }} />
            {!adhoc.running && adhoc.items.length > 0 && <Button onClick={() => setEmailNews(true)}>📧 Email these</Button>}
            {!adhoc.running && adhoc.items.length > 0 && <Button onClick={saveAsWatchTerm}>★ Save as watch term</Button>}
            <Button onClick={searchClear}>✕ Clear</Button>
          </Box>
          {adhoc.err && <Alert severity="error" sx={{ py: 0, fontSize: 12, mb: 1 }}>{adhoc.err}</Alert>}
          {adhoc.running
            ? <Typography sx={{ p: 2, textAlign: 'center', color: tokens.muted, fontSize: 12.5 }}>Scraping live news for “{adhoc.term}”…</Typography>
            : adhocShown.length
              ? adhocShown.map((n, i) => (
                <NewsLine key={i} severity={n.severity} headline={n.headline} url={n.url}
                  meta={`${n.source || ''} · ${n.when || ''}`}
                  onOpen={() => newsService.open(n, user.full)} />
              ))
              : !adhoc.err && (
                <Typography sx={{ p: 2, textAlign: 'center', color: tokens.muted, fontSize: 12.5 }}>
                  {adhoc.items.length
                    ? `None of the ${adhoc.items.length} articles for “${adhoc.term}” is ${SEV_LABEL[sev as Severity]}.`
                    : `No articles found for “${adhoc.term}”.`}
                </Typography>
              )}
        </Paper>
      )}

      {scan.running && (
        <Alert severity="info" icon={false} sx={{ py: 0.4, fontSize: 12, mb: 1 }}>
          {/* SEARCHES, not firms. The unit was wrong: the sweep runs one search per
              company name AND per watch term, so a book of 340 firms is often 400-odd
              searches — the counter appeared to overshoot its own total. */}
          {scan.total
            ? `Searching ${scan.done} / ${scan.total} terms across ${scan.firms || codes.length} firms · ${scan.found} real items so far…`
            : 'Reading the register…'}
          <LinearProgress variant={scan.total ? 'determinate' : 'indeterminate'}
            value={scan.total ? Math.round((scan.done / scan.total) * 100) : undefined}
            sx={{ mt: 0.6, height: 4, borderRadius: 99 }} />
        </Alert>
      )}
      {!scan.running && scan.failTerms > 0 && (
        <Alert severity="error" sx={{ py: 0, fontSize: 12, mb: 1 }}>
          {scan.failTerms} source request{scan.failTerms > 1 ? 's' : ''} failed in the last scan
          {scan.why ? <> — <b>{scan.why}</b></> : '. Usually connectivity or rate limiting'}. Everything shown is a
          real scraped article; nothing is invented.
        </Alert>
      )}

      {/* ---- per-firm groups ---- */}
      {!all.length ? (
        <Paper variant="outlined" sx={{ borderColor: tokens.line, p: 3, textAlign: 'center' }}>
          <Typography sx={{ color: tokens.muted, fontSize: 12.5 }}>
            {loading ? 'Reading the monitor’s findings…'
              : mErr ? 'The monitor’s findings could not be read, so this list may be missing stories.'
                : read && read.gaps.length ? `Nothing could be shown from what was read; part of the read failed: ${read.gaps.join('; ')}.`
                  : mstat ? <>No findings in the last {days} days{mstat.searched_fresh ? '' : ' — the monitor has not searched yet'}.
                    {!mirror && <> Use <b>Search all firms now</b> to search every firm this minute (only real articles are stored).</>}</>
                    : <>No news on file from this browser’s own searches.</>}
          </Typography>
        </Paper>
      ) : !groups.length ? (
        <Paper variant="outlined" sx={{ borderColor: tokens.line, p: 3, textAlign: 'center' }}>
          <Typography sx={{ color: tokens.muted, fontSize: 12.5 }}>Nothing matches the filter.</Typography>
        </Paper>
      ) : groups.map(([code, items]) => {
        const c = db().clients?.[code] || {};
        const terms = watch()[code] || [];
        return (
          /* COLLAPSED, and unmounted until opened.
             Every firm used to render expanded, so a book of 340 firms mounted all
             7,400 headline rows at once — tens of thousands of DOM nodes, rebuilt on
             every keystroke in the filter and every re-render. That is the freeze:
             not the network, the page. Closed by default the sweep costs 340 summary
             rows, and a firm's headlines are built when someone actually opens it.
             A filter or a search that narrows to a few firms opens them itself. */
          <Accordion key={code} disableGutters variant="outlined"
            defaultExpanded={groups.length <= 12}
            TransitionProps={{ unmountOnExit: true }}
            sx={{ borderColor: tokens.line, mb: 0.8, '&:before': { display: 'none' } }}>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}>
              {/* On a phone this row cannot be one line: the name got squeezed to a
                  word per line while Scan/Policy ran off the right edge. The name takes
                  its own full-width line there and the meta/controls wrap beneath it. */}
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, width: '100%', pr: 1,
                flexWrap: { xs: 'wrap', sm: 'nowrap' }, rowGap: 0.4 }}>
                <Typography component="b" sx={{ fontSize: 13.2, fontWeight: 700,
                  flex: { xs: '1 1 100%', sm: '0 1 auto' }, minWidth: 0 }}>{c.name || code}</Typography>
                <CodeText code={code} />
                <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                  {items.length} item{items.length > 1 ? 's' : ''}
                </Typography>
                <Box sx={{ flex: 1, display: { xs: 'none', sm: 'block' } }} />
                {isLiveBorrower(code) && (
                  <Chip label="live exposure" size="small" variant="outlined"
                    title="Our money is out to this firm, so good-looking news is flagged for review rather than filed as a win."
                    sx={{ height: 20, fontSize: 10.5 }} />
                )}
                <Because why={offWhy}>
                  <Button disabled={Boolean(mirror) || busyFirm === code}
                    aria-label={`Search ${c.name || code} now`}
                    onClick={(e) => { e.stopPropagation(); scanOne(code); }}>
                    {busyFirm === code ? 'searching…' : '↻ Scan'}
                  </Button>
                </Because>
                {c.state && (
                  <Because why={offWhy}>
                    <Button disabled={Boolean(mirror) || policyBusy === code}
                      aria-label={`Policy sweep for ${c.state}`}
                      title={offWhy ? undefined : `Policy sweep: tariff / ALMM / payment-security / net-metering × ${c.state} — these never name the firm`}
                      onClick={(e) => { e.stopPropagation(); policyScan(code); }}>
                      {policyBusy === code ? 'sweeping…' : '⚡ Policy'}
                    </Button>
                  </Because>
                )}
              </Box>
            </AccordionSummary>
            <AccordionDetails sx={{ p: 0 }}>
              <Box sx={{ px: 1, pb: 0.8, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 0.6 }}>
                {/* The term actually searched, not the register's legal name — otherwise
                    this line claims a search that never went out. */}
                <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                  watching: {c.name ? tradingName(c.name) : ''}
                </Typography>
                {terms.map((t, i) => (
                  <Typography key={i} sx={{ fontSize: 11.5, color: tokens.muted }}>
                    · {t}{' '}
                    <Box component="button" type="button" onClick={() => delTerm(code, i)}
                      aria-label={`Stop watching “${t}”`} title={`Stop watching “${t}”`}
                      sx={{ font: 'inherit', border: 0, bgcolor: 'transparent', p: 0, cursor: 'pointer',
                        color: tokens.bad, fontWeight: 700,
                        '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: 1 } }}>×</Box>
                  </Typography>
                ))}
                <Button onClick={() => addTerm(code)}>＋ owner / term</Button>
              </Box>
              {/* LINKED FIRMS: a sibling in the same promoter group, or a firm sharing a
                  key person, with adverse news of its own — risk that travels. */}
              {(() => {
                const links = linkedFirms(code)
                  .map((l) => ({ ...l, ugly: adverseOf.get(l.code) || 0 }))
                  .filter((l) => l.ugly > 0);
                return links.length ? (
                  <Box sx={{ px: 1, pb: 0.8, display: 'flex', flexWrap: 'wrap', gap: 0.6, alignItems: 'center' }}>
                    <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>🔗 linked firms with adverse news:</Typography>
                    {links.map((l) => (
                      <Chip key={l.code} size="small" variant="outlined" color="error"
                        label={`${db().clients?.[l.code]?.name || l.code} (${l.why}) · ${l.ugly} ugly/bad`}
                        sx={{ height: 20, fontSize: 10.5 }} />
                    ))}
                  </Box>
                ) : null;
              })()}
              {items.map((n) => (
                <NewsLine key={n.id} severity={n.severity} category={n.category} unconfirmed={n.unconfirmed} headline={n.headline} url={n.url}
                  meta={`${n.source || ''} · ${n.when || ''}`
                    + (n.official || n.about || !n.term ? '' : ` · matched “${n.term}”`)}
                  about={n.about} evidence={n.evidence} official={n.official} seen={n.acknowledged}
                  agent={n.agent} channel={n.channel} lagMin={n.lagMin} capped={n.capped} quote={n.quote}
                  readBy={n.readBy} readNote={n.readNote} readHow={n.readHow} notRead={n.notRead} hint={n.hint}
                  flag={n.category === 'context-review'
                    ? (n.reason || contextReason(n.headline)) : undefined}
                  actions={n.intelId && canTriage ? (
                    <>
                      {!n.acknowledged && (
                        <Button size="small" title="Mark as read — shared with the desk"
                          aria-label={`Mark seen: ${n.headline}`}
                          onClick={() => triage(n, 'seen')}>✓ Seen</Button>
                      )}
                      <Button size="small" color="inherit" title="Not about this firm, or not material — hidden for everyone (Undo is offered)"
                        aria-label={`Not relevant: ${n.headline}`}
                        onClick={() => triage(n, 'dismiss')}>✕ Not relevant</Button>
                    </>
                  ) : undefined}
                  onOpen={() => newsService.open(n, user.full)} />
              ))}
            </AccordionDetails>
          </Accordion>
        );
      })}

      <ConfirmDialog open={askBrowser} title="Search from this browser?"
        message={`PULSE’s news monitor is not answering${sErr ? ` (${sErr.text})` : ''}, so the server cannot search the book. `
          + 'This browser can search every firm itself instead: it is slower, it runs only while this page stays open, '
          + 'and what it finds is kept in this browser, not filed in the Register.'}
        confirmLabel="Search from this browser" confirmColor="primary"
        onCancel={() => setAskBrowser(false)}
        onConfirm={() => { setAskBrowser(false); scanAll(); }} />
      <EmailNewsDialog open={emailNews} onClose={() => setEmailNews(false)} adhoc={adhoc} />
      <EmailAllFirmsDialog open={emailAll} onClose={() => setEmailAll(false)} items={all} />
      <SchedulesDialog open={sched !== false} prefillAll={sched === 'all'} onClose={() => setSched(false)} />
    </>
  );
}

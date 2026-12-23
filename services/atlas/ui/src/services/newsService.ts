import { db, nowStamp, today } from '../api/atlasStore';
import { writeAudit } from './auditService';
import { PULSE_URL, USE_REAL_API } from '../api/axiosClient';
import { authHeaders } from '../auth/session';
import { entitiesService } from './entitiesService';
import { api, apiErr, nextCursorOf } from '../api/http';

// Port of v12 AUGMENT 16 — India News Radar. Every item stored here is a REAL
// article scraped live from GDELT; when a source is unreachable the scan reports
// the failure rather than inventing anything.

export type Severity = 'RED' | 'AMBER' | 'GREEN' | 'BLUE';

/** What a story asserts (PULSE's evidence.py): an allegation is not an order. */
export interface Evidence {
  nature?: string; stage?: string; forums?: string[]; amount?: string;
  amount_cr?: number | null; favourable?: boolean; basis?: string;
}

export interface NewsItem {
  id: string; code: string; term: string;
  headline: string; url: string; source: string; when: string;
  severity: Severity; category: string; reason?: string; mode: string;
  verdict: string | null; at: string;
  /** Monitor findings only: the Register row, so Seen / Not relevant is shared. */
  intelId?: string; about?: string; evidence?: Evidence; official?: boolean;
  acknowledged?: boolean;
  /** Why the story is held: PULSE could not confirm its link, or the reader was unsure. */
  unconfirmed?: string;
  /** Found by an outside search agent (PULSE still opened and checked the link). */
  agent?: 'Claude' | 'Grok';
  /** Who found it first: the live channel, PULSE's own name search, an official
   *  record, or an agent — the proof panel counts by this. */
  foundBy?: FoundBy;
  /** Live channel only: the feed, and minutes from publication to PULSE seeing it. */
  feed?: string; lagMin?: number;
  /** A post on LinkedIn, X …, read by an agent through a search index. */
  channel?: string; quote?: string;
  /** A red held at amber because it rests on one post. */
  capped?: boolean;
  /** Filed on the headline, then read by an agent: who, and what it made of it. */
  readBy?: string; readNote?: string;
  /** How the agent read it: the page itself, or only the headline and snippet (the page
   *  would not open). Absent on readings filed before PULSE recorded it. */
  readHow?: 'opened' | 'headline_only';
  /** Filed by the rules alone: the analyst did not read it, and why. */
  notRead?: string;
  /** A live borrower's good-graded story whose headline words would make the browser's
   *  rules ask for a check. A hint beside the grade, never the grade. */
  hint?: string;
}

/** Only an http(s) address may become a link: a `javascript:` or `data:` url stored in a
 *  finding must never be clickable. Anything else reads back as no link at all. */
export function safeUrl(u: unknown): string {
  const s = String(u || '').trim();
  return /^https?:\/\//i.test(s) ? s : '';
}

export type FoundBy = 'live' | 'search' | 'official' | 'agent';

/** Who found a filed story first, from the label PULSE filed it under. */
export function foundByOf(via: unknown, official: boolean): FoundBy {
  const v = String(via || '');
  if (v.startsWith('Live:')) return 'live';
  if (agentOf(v)) return 'agent';
  return official ? 'official' : 'search';
}

/** The search agent behind a finding, from the label PULSE files it under
 *  ("Claude search", "Grok Bot search", "Grok task search"); none for PULSE's own. */
export function agentOf(via: unknown): 'Claude' | 'Grok' | undefined {
  const v = String(via || '');
  return v.startsWith('Claude') ? 'Claude' : v.startsWith('Grok') ? 'Grok' : undefined;
}

export interface Article {
  headline: string; url: string; source: string; when: string;
  // Present only when PULSE answered: its verdict, which the screen prefers over the
  // client-side fallback so a digest and a live search never disagree about a headline.
  severity?: Severity; category?: string; reason?: string;
}

/* ---------------- state ---------------- */
export function news(): NewsItem[] {
  const d: any = db(); if (!d.news) d.news = [];
  return d.news;
}
// code -> [extra terms: owners, brands…]
export function watch(): Record<string, string[]> {
  const d: any = db(); if (!d.newswatch) d.newswatch = {};
  return d.newswatch;
}

/* ---------------- triage, client-side ----------------
   PULSE IS THE AUTHORITY. Every article it returns already carries `severity`,
   `category` and — for a context flip — the `reason`, and the screen renders what the
   server decided. That matters beyond tidiness: a scheduled digest and a live search
   must colour the same headline the same way, and only one copy of the rules can be
   right about that.

   What follows is the FALLBACK, used when the answer came from somewhere other than
   PULSE (the direct-GDELT hop, a public proxy, the offline prototype build). It mirrors
   services/pulse/app/news/triage.py — keep the two in step. */

const T_RED = ['fraud', 'frauds', 'fraudulent', 'defrauded', 'default', 'defaults', 'defaulter',
  'wilful defaulter', 'willful defaulter', 'insolvency', 'insolvent', 'bankruptcy', 'bankrupt',
  'arrest', 'arrested', 'raid', 'raids', 'raided', 'scam', 'npa', 'npas', 'money laundering',
  'cbi', 'ed probe', 'probe', 'fir', 'firs', 'embezzlement', 'embezzled', 'irregularity',
  'irregularities', 'misappropriation', 'shell company', 'shell entity', 'tax evasion',
  'forgery', 'fugitive', 'fraud case', 'loan fraud',
  'siphoning', 'siphoned', 'diversion of funds', 'round-tripping', 'round tripping',
  'fake itc', 'gst evasion', 'dggi', 'sfio', 'eow', 'lookout notice', 'lookout circular',
  'chargesheet', 'charge sheet', 'absconding', 'hawala', 'ponzi', 'forensic audit',
  'asset attachment', 'provisional attachment', 'sarfaesi', 'nclt', 'ibc', 'liquidation',
  'winding up', 'pmla', 'benami', 'circular trading', 'cross-default', 'event of default',
  'enforcement directorate'];
// The stress ladder — separate from the routine watch words because it must outrank a
// positive verb ("Promoter pledge RISES to 62 per cent" is not good news).
const T_STRESS = ['downgrade', 'downgraded', 'defaulted payment',
  'sma-0', 'sma-1', 'sma-2', 'special mention account', 'restructuring', 'restructured',
  'debt recast', 'recast', 'moratorium', 'one-time settlement', 'one time settlement', 'ots',
  'credit watch', 'rating withdrawn', 'covenant breach', 'dscr breach', 'dsra breach',
  'promoter pledge', 'share pledge', 'pledged shares', 'invocation of pledge', 'discom dues',
  'receivables from discom', 'auditor change', 'auditor resigns', 'auditor resignation',
  'new auditor appointed', 'qualified opinion', 'restatement', 'accounting irregularity',
  'cfo exit', 'cfo resigns', 'kmp resignation', 'gst notice', 'it survey', 'pcb notice',
  'almm delisting', 'roc charge', 'second charge', 'pari passu', 'inter-corporate deposit',
  'upstreaming', 'related party', 'related-party'];
const T_AMBER = ['litigation', 'lawsuit', 'court', 'penalty', 'penalties', 'fined', 'fine',
  'delay', 'delays', 'delayed', 'layoff', 'layoffs', 'strike', 'dispute', 'disputes',
  'show cause', 'showcause', 'investigation', 'investigated', 'shortfall', 'recall',
  'recalled', 'resignation', 'resigns', 'resigned', 'warning', 'summons'];
// Policy: fires with NO company name. A state tariff order re-prices a portfolio.
const T_BLUE = ['tariff order', 'tariff revision', 'true-up', 'serc', 'cerc', 'regulator order',
  'regulatory order', 'open access', 'demand charge', 'fixed charge', 'sub-metering',
  'cross-subsidy surcharge', 'ists waiver', 'connectivity regulation', 'rpo',
  'renewable purchase obligation', 'payment security mechanism', 'late payment surcharge',
  'almm', 'dcr', 'domestic content requirement', 'pli scheme', 'pli disbursement',
  'anti-dumping duty', 'safeguard duty', 'net metering', 'gross metering',
  'mnre notification', 'mop notification', 'gazette notification', 'viability gap funding',
  'vgf', 'must-run status', 'curtailment compensation', 'deviation settlement',
  'dsm regulation', 'green hydrogen incentive'];
const T_GOOD = ['wins', 'win', 'won', 'bags', 'bagged', 'awarded', 'awards', 'award',
  'ppa signed', 'signs ppa', 'mou', 'commissions', 'commissioned', 'cod achieved',
  'inaugurates', 'inaugurated', 'inauguration', 'launches', 'launched', 'expansion',
  'expands', 'profit', 'profits', 'record', 'milestone', 'partnership', 'partners',
  'tie-up', 'ipo', 'listing', 'growth', 'surges', 'jumps', 'rises', 'upgrade', 'upgraded',
  'credit upgrade', 'accretive acquisition', 'wins order', 'wins contract', 'bags order'];
// Good-looking news that a live borrower doing it makes a question, with the reason.
const T_CONTEXT: [string, string[], string][] = [
  ['fresh_debt', ['raises debt', 'fresh debt', 'raises funding', 'raised funding', 'secures loan',
    'secures funding', 'new loan', 'bridge loan', 'top-up loan', 'refinance', 'rollover',
    'raises capital', 'funding round', 'debt raise', 'funding', 'funded', 'raises', 'raised',
    'investment', 'invests'],
    'Borrower levering up elsewhere dilutes our cover — could be desperation funding or ever-greening.'],
  ['settlement', ['one-time settlement', 'one time settlement', 'ots', 'settles with lender',
    'settlement with bank', 'debt settled'],
    'An OTS means a lender took a haircut — a default event, not a win.'],
  ['pledge', ['pledges shares', 'share pledge', 'promoter pledge', 'pledged stake'],
    'Promoter share-pledging for cash is a classic early-distress signal.'],
  ['big_order', ['wins huge order', 'bags order worth', 'wins order worth', 'largest order',
    'record order'],
    'Over-trading: orders beyond funding capacity start working-capital blowups.'],
  ['stake_sale', ['stake sale', 'sells stake', 'strategic investor', 'promoter stake',
    'divests stake', 'equity infusion'],
    'Could be growth — or a distress sale / promoter exit. Context decides.'],
  ['auditor_change', ['auditor change', 'new auditor appointed', 'auditor appointed',
    'changes auditor', 'auditor resigns'],
    'Auditor churn often precedes a qualified opinion or fraud discovery.'],
];
// A negator this close BEFORE a keyword means the headline clears the name, not accuses it.
const T_NEG = ['cleared of', 'clears', 'cleared', 'absolves', 'absolved', 'denies', 'denied',
  'deny', 'refutes', 'refuted', 'rejects', 'no default', 'not defaulted', 'acquitted',
  'acquittal', 'exonerated', 'dismisses', 'dismissed', 'quashes', 'quashed', 'clean chit'];
// keyword -> phrases that mean it is the WRONG sense. "Charging station" is not a charge.
const T_SENSE: Record<string, string[]> = {
  charge: ['charging station', 'ev charg', 'fast charg', 'battery charg', 'free of charge',
    'in charge of', 'took charge'],
  charges: ['charging station', 'ev charg'],
  default: ['by default', 'default setting', 'default option', 'default mode'],
  fine: ['doing fine', 'works fine', 'fine print'],
  strike: ['strike price', 'strikes a deal'],
  recast: ['recasts its board', 'recasts board', 'recasts team'],
};
const NEG_WINDOW = 70;

// Whole words and whole phrases, tolerant of punctuation: the press writes both
// "one-time settlement" and "one time settlement".
const wordRe = (arr: string[]) =>
  new RegExp('\\b(' + arr.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    .replace(/[\s-]+/g, '[\\s-]+')).join('|') + ')\\b', 'i');
const RE_RED = wordRe(T_RED), RE_STRESS = wordRe(T_STRESS), RE_AMBER = wordRe(T_AMBER);
const RE_BLUE = wordRe(T_BLUE), RE_GOOD = wordRe(T_GOOD), RE_NEG = wordRe(T_NEG);
const RE_CTX: [string, RegExp, string][] = T_CONTEXT.map(([n, ws, why]) => [n, wordRe(ws), why]);

const blockedWords = (h: string): Set<string> => {
  const low = h.toLowerCase();
  return new Set(Object.keys(T_SENSE).filter((k) => T_SENSE[k].some((p) => low.includes(p))));
};

// The first match that is neither the wrong word sense nor negated. Every match is
// checked, not just the first: "EV charging firm arrested over fraud" has a blocked
// "charge" and a real "fraud", and stopping early would drop the alert.
function realHit(h: string, re: RegExp, blocked: Set<string>): boolean {
  const rx = new RegExp(re.source, 'gi');
  let m: RegExpExecArray | null;
  while ((m = rx.exec(h)) !== null) {
    if (blocked.has(m[0].toLowerCase())) continue;
    if (RE_NEG.test(h.slice(Math.max(0, m.index - NEG_WINDOW), m.index))) continue;
    return true;
  }
  return false;
}

/** Is our money already out to this firm? A lending line that is not Rejected or On Hold.
 *  Mirrors the exposure the server is told about via `exposure=live`. */
export function isLiveBorrower(code: string): boolean {
  const rows: any[] = (db() as any).lending || [];
  return rows.some((r) => r?.code === code
    && String(r?.stage || '').trim() !== ''
    && !['rejected', 'on hold'].includes(String(r.stage).toLowerCase()));
}

/** Why a context phrase tenses credit up — for the flag's tooltip. */
export function contextReason(h: string): string {
  const hit = RE_CTX.find(([, re]) => re.test(String(h || '')));
  return hit ? hit[2] : '';
}

/* Precedence: hard-adverse, the context flip (live names only, so the flag carries its
   reason), the stress ladder, a genuine win, the routine watch words, then policy. */
export function classify(h: string, live = false): [Severity, string] {
  h = String(h || '');
  if (!h.trim()) return ['GREEN', 'neutral'];
  const blocked = blockedWords(h);
  if (realHit(h, RE_RED, blocked)) return ['RED', 'adverse'];
  const ctx = RE_CTX.find(([, re]) => re.test(h));
  if (ctx && live) return ['AMBER', 'context-review'];
  if (realHit(h, RE_STRESS, blocked)) return ['AMBER', 'stress'];
  if (RE_GOOD.test(h)) return ['GREEN', 'positive'];
  if (realHit(h, RE_AMBER, blocked)) return ['AMBER', 'watch'];
  if (RE_AMBER.test(h)) return ['GREEN', 'neutral'];   // matched, but negated / wrong sense
  if (RE_BLUE.test(h)) return ['BLUE', 'policy'];
  if (ctx) return ['GREEN', 'positive'];               // a name we are chasing: a win
  return ['GREEN', 'neutral'];
}

/** PULSE speaks the desk's labels; the screen's palette is keyed by colour. */
export const SEV_OF: Record<string, Severity> = {
  UGLY: 'RED', BAD: 'AMBER', GOOD: 'GREEN', POLICY: 'BLUE',
};

export const SEV_LABEL: Record<Severity, string> = { GREEN: 'GOOD', AMBER: 'BAD', RED: 'UGLY', BLUE: 'POLICY' };

/* Amber is four different things, and only one of them is bad news about the firm. */
const AMBER_LABEL: Record<string, string> = {
  watch: 'WATCH', group: 'GROUP', verify: 'VERIFY', 'context-review': 'CHECK',
};
export function sevLabel(severity: Severity, category?: string): string {
  return (severity === 'AMBER' && AMBER_LABEL[category || '']) || SEV_LABEL[severity];
}

/* ---------------- adapters ----------------
   PULSE is the source of record: it searches Google News + GDELT + Bing server-side,
   merges and de-duplicates them, and classifies each headline. The browser cannot do
   that itself — none of those upstreams send CORS headers.

   The order below is deliberate:
     0. PULSE (/pulse/v1/news/search) — three sources, and the desk's search terms stay
        inside PRISM;
     1. GDELT directly — works only where CORS happens to allow it;
     2. public CORS proxies — LAST RESORT. These route the names of companies we are
        looking at through a third party nobody vetted, so they exist only to keep the
        prototype/static build usable and are skipped the moment PULSE answers.
   The FIRST endpoint that returns real articles wins. Nothing is fabricated.
   config: window.NEWS_PROXY = 'https://your-proxy/?url=' overrides the list. */
function gdeltURL(term: string): string {
  return 'https://api.gdeltproject.org/api/v2/doc/doc?query='
    + encodeURIComponent('"' + term + '"')
    + '&mode=ArtList&maxrecords=12&format=json&sort=DateDesc&timespan=3m';
}

let PULSE_UP: boolean | null = null; // null=untried · true=gateway present · false=static host

function newsEndpoints(term: string, dfrom?: string, dto?: string, live?: boolean) {
  const g = gdeltURL(term), enc = encodeURIComponent(g);
  const list: { k: string; u: string }[] = [];
  const dr = (dfrom ? '&from=' + encodeURIComponent(dfrom) : '') + (dto ? '&to=' + encodeURIComponent(dto) : '')
    // Polarity depends on our relationship with the firm and the BROWSER is what knows
    // it — the book is in this store. Told this, PULSE flips good-looking news on a
    // borrower to a review flag instead of filing it as a win.
    + (live ? '&exposure=live' : '');
  // 0 — same-origin PULSE proxy, only when a PRISM gateway is present. On a plain
  // static host this 404s, so after the first miss we never ask again this session.
  const havePulse = location.protocol.indexOf('http') === 0 && PULSE_UP !== false;
  if (havePulse)
    list.push({ k: 'pulse', u: PULSE_URL + '/v1/news/search?q=' + encodeURIComponent(term) + dr });
  // WHEN PULSE IS THERE, PULSE IS THE ANSWER — right or wrong.
  //
  // The public fallbacks below were written for a static build with no server at all.
  // Left in the chain on a real deployment they did two bad things. They turned a
  // 2-second refusal into a 50-second one: PULSE's own 30s budget, then GDELT direct
  // (blocked by CORS), then three third-party proxies at 9s each — which is why a
  // failed search reads on screen as a hang rather than an error. And they put the
  // desk's search terms — the names of the companies we are looking at — through
  // corsproxy.io and allorigins.win, services nobody here vetted.
  //
  // If PULSE answered badly, that is a fault to fix in PULSE, and its diagnostics
  // endpoint says which source is down. Guessing around it hides the fault.
  if (havePulse) return list;
  list.push({ k: 'direct', u: g });
  const cfg = (window as any).NEWS_PROXY;
  if (cfg) list.push({ k: 'proxy', u: cfg + enc });
  list.push({ k: 'proxy', u: 'https://corsproxy.io/?url=' + enc });
  list.push({ k: 'proxy', u: 'https://api.allorigins.win/raw?url=' + enc });
  return list;
}

function parseArticles(j: any): Article[] {
  const arts = (j && j.articles) || (j && j.contents && JSON.parse(j.contents).articles) || [];
  return arts.map((a: any) => ({
    headline: a.title || a.headline || '', url: a.url || '',
    source: (a.source || a.domain || '') + (a.via ? ' · ' + a.via : ''),
    when: (a.seendate || a.when || a.published_at || '').slice(0, 8),
    // PULSE labels in the desk's words (UGLY/BAD/GOOD/POLICY); GDELT and the proxies
    // send no verdict at all, and those fall through to the client-side rules.
    ...(a.severity && SEV_OF[a.severity] ? { severity: SEV_OF[a.severity] } : {}),
    ...(a.category ? { category: String(a.category) } : {}),
    ...(a.reason ? { reason: String(a.reason) } : {}),
  })).filter((a: Article) => a.headline && /^https?:\/\//i.test(a.url));
}

/* Whatever the far end called the problem. PULSE answers `{error:"…"}`, the gateway
   answers the problem envelope `{error:{detail:"…"}}`, and FastAPI's own refusals are
   `{detail:"…"}` — all three have to read back as one sentence. */
function detailOf(j: any): string {
  if (!j) return '';
  const e = j.error;
  if (typeof e === 'string') return e;
  if (e && typeof e === 'object') return String(e.detail || e.title || '');
  return typeof j.detail === 'string' ? j.detail : '';
}

/* WHO IS ASKING.
   Every PULSE call here uses raw `fetch` — for the abort signal, the mixed endpoint
   kinds and the non-JSON error pages — and `fetch` knows nothing about the axios
   request interceptor that attaches identity to every OTHER API call. So all of them
   went to the gateway anonymously and came back "HTTP 401 — Authentication required
   (Bearer token)", four hundred times per sweep. The screen reported it faithfully;
   nobody read it as "the radar is signed out" because nothing else on the page was.

   Sent to PULSE ONLY. The public CORS proxies in the fallback chain are third parties,
   and handing one of them a live bearer token would be far worse than a failed search. */
function pulseHeaders(): Record<string, string> {
  return { Accept: 'application/json', ...authHeaders() };
}

function tryEndpoint(u: string, ms: number, userSignal?: AbortSignal,
                     mine = false): Promise<Article[]> {
  const to = typeof AbortSignal !== 'undefined' && AbortSignal.timeout ? AbortSignal.timeout(ms || 9000) : undefined;
  let sig: AbortSignal | undefined;
  if (userSignal && typeof AbortSignal !== 'undefined' && (AbortSignal as any).any)
    sig = (AbortSignal as any).any([to, userSignal].filter(Boolean)); // timeout OR user-stop
  else sig = userSignal || to;
  return fetch(u, { signal: sig, headers: mine ? pulseHeaders() : { Accept: 'application/json' } })
    .then((r) => r.text().then((t) => {
      let j: any;
      try { j = JSON.parse(t); } catch { j = null; }   // HTML error page → no detail to read
      // Carry the far end's OWN words. "HTTP 403" is unanswerable; "HTTP 403 —
      // Forbidden: run_news_scan" names the permission to grant, and "HTTP 502 —
      // Upstream unavailable" says the service is down rather than the news.
      if (!r.ok) throw new Error('HTTP ' + r.status + (detailOf(j) ? ' — ' + detailOf(j) : ''));
      if (j === null) throw new Error('non-JSON response');
      // A 200 that carries an error and no articles is a REACHED-BUT-EMPTY answer:
      // PULSE saying every upstream failed. Treat it as a failure so the fallbacks
      // still get their turn and the reason reaches the screen.
      const why = detailOf(j);
      if (why && !((j.articles || []).length)) throw new Error(why);
      return parseArticles(j);
    }));
}

// The reason the LAST search failed, in the server's own words — held here so the screen
// can show it and a support call starts from a fact rather than a guess. A function
// rather than a live binding, so it reads the same however the bundle is built.
let _lastFailure = '';
export const lastFailure = (): string => _lastFailure;

// PRODUCTION RULE: returns REAL articles or throws — never fabricates.
export function fetchTerm(term: string, dfrom?: string, dto?: string, userSignal?: AbortSignal,
                          live?: boolean): Promise<Article[]> {
  const eps = newsEndpoints(term, dfrom, dto, live);
  const aborted = () => !!(userSignal && userSignal.aborted);
  return new Promise((resolve, reject) => {
    let i = 0, lastErr: any, pulseErr = '';
    (function next() {
      if (aborted()) { const a: any = new Error('stopped'); a.name = 'AbortError'; return reject(a); }
      if (i >= eps.length) {
        // PULSE is the only endpoint whose failure is diagnosable — the public proxies
        // fail for a hundred uninteresting reasons — so its reason is the one to keep.
        _lastFailure = pulseErr || String(lastErr?.message || lastErr || 'all sources failed');
        const err: any = new Error(_lastFailure);
        err.pulse = pulseErr;
        return reject(err);
      }
      const ep = eps[i++];
      tryEndpoint(ep.u, ep.k === 'pulse' ? 30000 : 9000, userSignal, ep.k === 'pulse')
        .then((arts) => { if (ep.k === 'pulse') { PULSE_UP = true; _lastFailure = ''; } resolve(arts); })
        .catch((e) => {
          if (aborted()) { e.name = 'AbortError'; return reject(e); } // user stopped — don't try more
          if (ep.k === 'pulse') {
            pulseErr = String(e?.message || e);
            // Only a 404 means "no gateway here" (a static host). Any other answer —
            // 403, 502, an upstream outage — means PULSE exists and is worth asking
            // again; giving up on it for the session would silently downgrade every
            // later search to the public proxies.
            if (/HTTP 404/.test(pulseErr)) PULSE_UP = false;
          }
          lastErr = e; next();
        });
    })();
  });
}

/* ---------------- the scan ---------------- */
const coName = (code: string) => (db().clients?.[code]?.name) || code || '';

/* The register holds LEGAL names — "Avana Capital Private Limited". Headlines do not:
   they say "Avana Capital". Searching the legal name verbatim is why a sweep of four
   hundred firms can finish with nothing at all and look like a broken pipeline; the
   suffix is the whole reason the phrase never matches. Strip it and search the name the
   press actually prints. (Watch terms are typed by the desk and left exactly as typed.) */
const CORP_SUFFIX =
  /\s*[,.]?\s*\b(private limited|pvt\.?\s?ltd\.?|pvt\.?\s?limited|public limited|limited|ltd\.?|llp|inc\.?|incorporated|corporation|corp\.?|plc|pte\.?\s?ltd\.?|gmbh|s\.?a\.?|b\.?v\.?|&\s?co\.?|company)\b\.?\s*$/i;

export function tradingName(name: string): string {
  const original = String(name || '').trim();
  let s = original;
  // Twice, so "Acme Solar India Pvt. Ltd." sheds "Ltd." and then "Pvt." — but never so
  // far that nothing recognisable is left ("Reliance Ltd" must not become "Reliance"
  // by way of an empty string).
  for (let i = 0; i < 2 && CORP_SUFFIX.test(s); i++) s = s.replace(CORP_SUFFIX, '').trim();
  s = s.replace(/[,\s]+$/, '').trim();
  return s.length >= 3 ? s : original;
}

export function termsFor(code: string): string[] {
  const legal = db().clients?.[code]?.name;
  const terms = [legal ? tradingName(legal) : '', ...(watch()[code] || [])]
    .map((t) => String(t || '').trim()).filter(Boolean);
  return Array.from(new Set(terms));   // a watch term equal to the name is one search
}

function ingest(code: string, term: string, arts: Article[], mode: string): number {
  let added = 0;
  const live = isLiveBorrower(code);
  arts.forEach((a) => {
    if (!a.headline) return;
    if (news().some((n) => (a.url && n.url === a.url) || (n.headline === a.headline && n.code === code))) return;
    // The server's verdict wins where there is one — it knows the same rules and it is
    // the copy a scheduled digest also used.
    const cc: [Severity, string] = a.severity
      ? [a.severity, a.category || 'neutral'] : classify(a.headline, live);
    const why = a.reason || (cc[1] === 'context-review' ? contextReason(a.headline) : '');
    news().unshift({
      id: 'N' + (news().length + 1) + '-' + code, code, term,
      headline: a.headline, url: a.url, source: a.source, when: a.when,
      severity: cc[0], category: cc[1], ...(why ? { reason: why } : {}),
      mode, verdict: null, at: nowStamp(),
    });
    added++;
  });
  return added;
}

export interface ScanState { running: boolean; done: number; total: number; failTerms: number }

export interface ScanState { running: boolean; done: number; total: number; failTerms: number }

/* The state-scoped themes a policy sweep asks about. PULSE publishes them; this copy is
   only for a build with no gateway in front of it. */
const POLICY_FALLBACK = ['tariff order', 'open access charges', 'net metering policy', 'ALMM',
  'payment security mechanism DISCOM', 'anti-dumping duty solar'];
let POLICY_CACHE: string[] | null = null;

async function policyThemes(): Promise<string[]> {
  if (POLICY_CACHE) return POLICY_CACHE;
  try {
    const r = await fetch(PULSE_URL + '/v1/news/config', { headers: pulseHeaders() });
    const j = r.ok ? await r.json() : null;
    const list = Array.isArray(j?.policy_themes) ? j.policy_themes.filter(Boolean) : [];
    POLICY_CACHE = list.length ? list : POLICY_FALLBACK;
  } catch { POLICY_CACHE = POLICY_FALLBACK; }
  return POLICY_CACHE || POLICY_FALLBACK;
}

/* THE FIRMS ARE THE REGISTER'S, not the browser's.

   `db().clients` is a working cache that only ever GROWS: lead conversion adds a row,
   a ledger import adds rows, every screen that lists companies merges its page into it,
   and nothing prunes. Read it as the roster and the radar sweeps companies the register
   does not have — which is why "firms watched" climbed past the number the Clients
   table shows, and why the sweep spent time on names nobody is lending to.

   hydrateAll() REPLACES the cache with the register's own entity list — the same source,
   and the same rows, the Clients table renders. Refreshed on every sweep, so the two
   screens cannot drift apart within a session. */
async function refreshFirms(): Promise<string> {
  try {
    const [{ clientsService }, { lendingService }] = await Promise.all([
      import('./clientsService'), import('./lendingService')]);
    // THE LENDING BOOK TOO, because exposure is what makes the radar a CREDIT tool.
    // isLiveBorrower() reads db().lending, which only the Lending screen ever filled —
    // so a desk that opened Tools directly had an empty book, and every firm looked
    // like a prospect. Two consequences, both silent: the 💰 exposure filter never
    // appeared, and the context flip never fired, so "raises fresh debt" on a live
    // borrower was filed as good news instead of raising the ⚠ review flag.
    await Promise.all([clientsService.hydrateAll(), lendingService.hydrateAll()]);
    return '';
  } catch (e: any) {
    // Offline / mock mode: keep whatever the store already holds. The reason goes back
    // to the caller: a stale roster means findings that cannot be put to a firm.
    return String(e?.message || e || 'the firm list could not be read');
  }
}

/* ================= THE MONITOR =================
   PULSE searches the book a slice an hour, overnight, and files what it finds in the
   Register (external-intelligence: News, and Regulatory for SEBI / IBBI records). The
   screen READS those findings from the Register as the signed-in user — the Register's
   RBAC decides what this desk sees — and asks PULSE only for the monitor's coverage
   and to scan now. */

/** A PULSE that shows a copy of another server's radar and runs nothing itself (the
 *  test box mirroring production). Times are ISO; absent on servers without mirror mode. */
export interface Mirror { of: string; taken_at: string | null; applied_at: string | null }

export interface MonitorStatus {
  /** Set when this radar is a copy: every search and agent runs on `of`, none here. */
  mirror?: Mirror | null;
  enabled: boolean; firms: number; searched_fresh: number; searched_24h: number;
  never_searched: number; refresh_hours: number; google_per_hour: number;
  hours?: string | null;   // when batches run, desk time ("00:00–06:00"); absent = all day
  next_batch: number | null;
  run: { kind?: string; running?: boolean; started?: number; finished?: number;
         done?: number; total?: number; filed?: number; note?: string };
  gaps: { id: string; name: string; last_ok: number | null; down: Record<string, string> }[];
  gap_count: number;
  official: Record<string, { at: number; ok: boolean; detail: string; matched?: number }>;
  not_covered: Record<string, string>;
  /** Whose promoters / directors are searched, and how many came from leads. */
  people?: { firms_with_people: number; from_leads: number; people: number };
  /** The paid Grok reader beside the monitor: today's work and its last error. */
  analyst?: { enabled: boolean; daily_usd?: number; budget_spent?: boolean;
    today?: { usd?: number; read?: number; filed?: number; last_error?: string;
      /** When the last error happened (ISO), and when it last read a story cleanly.
       *  Both absent on an older PULSE. */
      last_error_at?: string | null; last_ok_at?: string | null } };
  /** The weekly deep check: clients and recently flagged firms, and how many had one. */
  deep?: { per_night: number; every_days: number; priority: number; priority_done_7d: number; done_7d: number };
}

const SEV_OF_SERVER: Record<string, Severity> = { UGLY: 'RED', BAD: 'AMBER', GOOD: 'GREEN', POLICY: 'BLUE' };
const SIGNALS = new Set(['RED', 'AMBER', 'GREEN', 'BLUE']);

/** entity id -> client code, from the roster the screen already holds. */
function codeOfEntity(): Map<string, string> {
  const out = new Map<string, string>();
  Object.entries(db().clients || {}).forEach(([code, c]: [string, any]) => {
    if (c?.entityId) out.set(String(c.entityId), code);
  });
  return out;
}

export function findingOf(row: any, code: string): NewsItem {
  const p = row?.payload || {};
  const sev: Severity = SEV_OF_SERVER[p.severity]
    || (SIGNALS.has(row?.signal) ? row.signal : 'AMBER');
  const cat: string = p.category || 'neutral';
  /* THE STORED GRADE IS THE GRADE. This used to re-grade a GOOD story on a live
     borrower by the browser's headline keywords, so the same story read Good in the
     digest and Ugly here, and an analyst's considered reading lost to a word list. The
     keyword rules still have something to say about good-looking news on a firm we lend
     to, so they say it as a hint beside PULSE's grade. */
  const hintOf = (): string => {
    if (sev !== 'GREEN' || !isLiveBorrower(code)) return '';
    const [ks] = classify(row?.title || '', true);
    return ks === 'GREEN' ? '' : (contextReason(row?.title || '')
      || 'the headline uses words the rules read as adverse');
  };
  const hint = hintOf();
  const why = cat === 'context-review' ? (p.reason || contextReason(row?.title || '')) : (p.reason || '');
  const official = row?.intel_type === 'Regulatory';
  const readKind = String(p.analyst?.read || '');
  return {
    id: 'I-' + row.id, intelId: String(row.id), code,
    term: p.about || p.matched || '', about: p.about || undefined,
    headline: row?.title || '', url: safeUrl(row?.url),
    source: p.publisher || String(row?.source || '').replace(/^PULSE:/, ''),
    when: p.when || String(row?.observed_at || '').slice(0, 10).replace(/-/g, ''),
    severity: sev, category: cat, ...(why ? { reason: why } : {}),
    mode: official ? 'official' : 'monitor', verdict: null,
    at: String(row?.created_at || '').slice(0, 16).replace('T', ' '),
    evidence: p.evidence || undefined, official,
    acknowledged: Boolean(row?.acknowledged_at),
    ...(agentOf(p.via) ? { agent: agentOf(p.via) } : {}),
    foundBy: foundByOf(p.via, official),
    ...(String(p.via || '').startsWith('Live:') ? { feed: String(p.via).slice(6) } : {}),
    ...(lagOf(p.seen_at, p.published_at) !== undefined ? { lagMin: lagOf(p.seen_at, p.published_at) } : {}),
    ...(p.channel || p.analyst?.channel ? { channel: p.channel || p.analyst?.channel } : {}),
    ...(p.analyst?.capped_from ? { capped: true } : {}),
    ...(p.analyst?.bucket === 'VERIFY' && p.analyst?.evidence_note
      ? { unconfirmed: String(p.analyst.evidence_note) } : {}),
    ...(p.analyst?.quote ? { quote: String(p.analyst.quote) } : {}),
    ...(p.read_by && (p.analyst?.meaning || p.analyst?.what) ? {
      readBy: p.read_by === 'claude' ? 'Claude' : p.read_by === 'grok' ? 'Grok' : String(p.read_by),
      readNote: String(p.analyst.meaning || p.analyst.what).slice(0, 300),
      ...(readKind === 'opened' || readKind === 'headline_only' ? { readHow: readKind } : {}),
    } : {}),
    ...(readKind === 'not_read' ? { notRead: String(p.analyst?.why || 'no reason recorded') } : {}),
    ...(hint ? { hint } : {}),
  };
}

/** Minutes from publication to PULSE first seeing the story; none without both times. */
function lagOf(seenAt: unknown, publishedAt: unknown): number | undefined {
  const seen = Number(seenAt);
  const pub = Date.parse(String(publishedAt || ''));
  if (!seen || Number.isNaN(pub)) return undefined;
  return Math.max(0, Math.round((seen * 1000 - pub) / 60_000));
}

/* The search agents (Claude, Grok) work PULSE's worklist from outside. PULSE keeps one
   record a run — started here or by the agent's own schedule — with what it can count
   itself. Claude's service reports no tokens per run, so none is shown; `tokens` says
   where the plan's usage is. */
export interface AgentRun {
  id: string; agent: string; by: string; cap: number; started_at: number;
  /** Why the run ended (PULSE monitor._end_run): 'done' (no firm left to hand out),
   *  'cap' (the run's own firm limit), 'night_cap' (the night's allowance), 'quiet'
   *  (the agent stopped calling for 45 min); '' while it runs. */
  last_at: number; ended_at: number; ended: string; running: boolean; minutes: number;
  session_url: string; handed: number; reported: number; searches: number; pages: number;
  filed: number; held: number; already_on_file: number;
  /** PULSE's own leads the run took further; LinkedIn/X posts filed, and refused. */
  leads?: number; social?: number; social_refused?: number;
  /** Stories filed unread that the agent read, re-graded, set aside; readings not applied. */
  to_read?: number; read?: number; regraded?: number; set_aside?: number; failed?: number;
  /** Full-depth reports short of the full method (filed all the same). */
  shallow?: number;
  /** Stories it read with the page opened (the rest were judged on the headline). */
  opened?: number;
  /** Weekly deep checks reported, and those that met the deep check's floor. */
  deep?: number; deep_ok?: number;
}
/* The live channel: publishers' feeds and sector searches read all day by PULSE. */
export interface LiveFeed {
  name: string; url: string; kind: string; at: number; ok: boolean; items: number;
  newest: number | null; error: string; new: number; matched: number; ok_at: number | null;
}
export interface LiveCatch {
  firm: string; entity_id: string; title: string; url: string; source: string; feed: string;
  severity: string; seen_at: number; published_at: string | null; lag_minutes: number | null;
}
export interface LiveStatus {
  enabled: boolean; every_s: number;
  cycle: { at?: number; running?: boolean; seconds?: number; feeds?: number; feeds_ok?: number;
    searches?: number; search_error?: string; new?: number; matched?: number; filed?: number;
    official_filed?: number; firms?: number };
  today: { date?: string; cycles?: number; new?: number; matched?: number; filed?: number; searches?: number };
  yesterday: { date?: string; cycles?: number; new?: number; matched?: number; filed?: number };
  feeds: LiveFeed[]; feeds_total: number; queries_total: number; google_per_cycle: number;
  recent: LiveCatch[]; median_lag_minutes: number | null;
}

export const liveService = {
  async status(): Promise<LiveStatus> {
    const r = await fetch(PULSE_URL + '/v1/news/live', { headers: pulseHeaders() });
    const j = await r.json().catch(() => null);
    if (!r.ok || !j) throw new Error('HTTP ' + r.status + (detailOf(j) ? ' — ' + detailOf(j) : ''));
    return j;
  },
};

export interface AgentsStatus {
  mirror?: Mirror | null;
  claude: { can_start: boolean; why: string; firms_per_run: number };
  runs: AgentRun[]; tokens: string;
  /** A back-search over the whole book, worked across runs: firms covered so far. */
  sweeps?: Record<string, { days: number; total: number; covered: number; open: boolean; started_at: number }>;
}

export const agentsService = {
  async status(): Promise<AgentsStatus> {
    const r = await fetch(PULSE_URL + '/v1/news/agents', { headers: pulseHeaders() });
    const j = await r.json().catch(() => null);
    if (!r.ok || !j) throw new Error('HTTP ' + r.status + (detailOf(j) ? ' — ' + detailOf(j) : ''));
    return j;
  },
  async runClaude(by: string, firms: number): Promise<{ ok: boolean; message: string }> {
    let r: Response;
    try {
      r = await fetch(PULSE_URL + '/v1/news/agents/claude/run', {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...pulseHeaders() },
        body: JSON.stringify({ firms }),
      });
    } catch (e: any) {
      // Never reached PULSE: nothing was started, and the desk is told so.
      return { ok: false, message: 'PULSE could not be reached, so the agent was not started'
        + (e?.message ? ` (${e.message})` : '') + '.' };
    }
    const j = await r.json().catch(() => null);
    writeAudit(by, 'News agent run', 'ALL', r.ok ? `Claude, up to ${firms} firms` : 'refused');
    return { ok: r.ok, message: j?.message || detailOf(j) || ('HTTP ' + r.status) };
  },
};

/** One read of the monitor's findings. `gaps` names every part that could not be read
 *  or placed; an empty list is the only state in which "nothing is waiting" may be said. */
export interface FindingsRead { items: NewsItem[]; gaps: string[] }

/** Is this read complete enough to call clean? Only with no gaps at all. */
export const readIsWhole = (r: { gaps: string[] } | null | undefined): boolean =>
  Boolean(r) && r!.gaps.length === 0;

export const monitorService = {
  /** The monitor's findings for the last `days`, newest first, dismissed ones left out.
   *
   *  NEVER A SILENT EMPTY LIST. Everything that used to fall through to "no findings"
   *  (the offline build, a firm list that would not load, the official records' page
   *  failing after the news page worked, rows on firms this screen cannot name) is
   *  returned as a gap, so the brief can say what it could not read instead of reading
   *  as an all-clear. A failure of the whole read still throws. */
  async findings(days: number): Promise<FindingsRead> {
    if (!USE_REAL_API) {
      return { items: [], gaps: ['this build has no Register, so the monitor’s findings cannot be read here'] };
    }
    const gaps: string[] = [];
    const rosterErr = await refreshFirms();
    const codes = codeOfEntity();
    if (rosterErr) gaps.push(`the firm list did not load (${rosterErr}), so findings on firms added since may be missing`);
    const since = Date.now() - days * 86400_000;
    const out: NewsItem[] = [];
    let unplaced = 0;
    let readAny = false;
    for (const intel_type of ['News', 'Regulatory']) {
      let cursor: string | undefined;
      try {
        // Newest first; stop at the first row older than the window, so a long history
        // is never read whole for a 30-day view.
        do {
          const page: any = await api.get<any>('/external-intelligence', {
            intel_type, limit: 200, ...(cursor ? { cursor } : {}) });
          const rows: any[] = page?.items ?? page?.data ?? (Array.isArray(page) ? page : []);
          let older = false;
          for (const row of rows) {
            if (row?.created_at && Date.parse(row.created_at) < since) { older = true; break; }
            if (row?.is_dismissed || !row?.payload?.monitor) continue;
            const code = codes.get(String(row.entity_id));
            if (code) out.push(findingOf(row, code));
            else unplaced++;
          }
          cursor = older ? undefined : (nextCursorOf(page) || undefined);
        } while (cursor);
        readAny = true;
      } catch (e: any) {
        const what = intel_type === 'News' ? 'news findings' : 'official-record findings';
        gaps.push(`the ${what} could not be read${cursor ? ' in full' : ''}: ${apiErr(e, `read the ${what}`)}`);
      }
    }
    // Neither kind could be read: that is a failed read, not a partial one.
    if (!readAny) throw new Error(gaps.filter((g) => !g.startsWith('the firm list')).join('; '));
    if (unplaced) {
      gaps.push(`${unplaced} finding${unplaced === 1 ? ' is' : 's are'} on firms this screen could not name, so ${unplaced === 1 ? 'it is' : 'they are'} not shown`);
    }
    return { items: out, gaps };
  },

  async status(): Promise<MonitorStatus> {
    const r = await fetch(PULSE_URL + '/v1/news/monitor', { headers: pulseHeaders() });
    const j = await r.json().catch(() => null);
    if (!r.ok || !j) throw new Error('HTTP ' + r.status + (detailOf(j) ? ' — ' + detailOf(j) : ''));
    return j;
  },

  /** In the background: every firm now ('all'), every firm 12 months back with the
   *  official records' history ('history'), or the official records' history alone —
   *  minutes, no news search ('official'). */
  async scanAll(by: string, mode: 'all' | 'history' | 'official' = 'all'): Promise<{ ok: boolean; message: string }> {
    const body = mode === 'official' ? { scope: 'official' }
      : { scope: 'all', history: mode === 'history' };
    let r: Response;
    try {
      r = await fetch(PULSE_URL + '/v1/news/monitor/scan', {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...pulseHeaders() },
        body: JSON.stringify(body),
      });
    } catch (e: any) {
      return { ok: false, message: 'PULSE could not be reached, so no search was started'
        + (e?.message ? ` (${e.message})` : '') + '.' };
    }
    const j = await r.json().catch(() => null);
    writeAudit(by, 'News scan', 'ALL', { all: 'scan all now', history: '12-month history',
      official: 'official records history' }[mode]);
    return { ok: r.ok, message: j?.message || detailOf(j) || ('HTTP ' + r.status) };
  },

  /** One firm, now. Waits up to 50 s; a paced Google can take longer, and then says so. */
  async scanFirm(code: string, by: string): Promise<{ ok: boolean; message: string }> {
    const entityId = (db().clients as any)?.[code]?.entityId;
    if (!entityId) return { ok: false, message: 'This firm is not on the Register yet.' };
    let r: Response;
    try {
      r = await fetch(PULSE_URL + '/v1/news/monitor/scan', {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...pulseHeaders() },
        body: JSON.stringify({ scope: 'firm', entity_id: entityId }),
      });
    } catch (e: any) {
      return { ok: false, message: 'PULSE could not be reached, so the firm was not searched'
        + (e?.message ? ` (${e.message})` : '') + '.' };
    }
    const j = await r.json().catch(() => null);
    writeAudit(by, 'News scan', code, j?.done ? `${j.filed} new` : 'scan started');
    return { ok: r.ok, message: j?.done ? `${j.filed} new finding${j.filed === 1 ? '' : 's'}`
      : (j?.message || detailOf(j) || ('HTTP ' + r.status)) };
  },

  /** Shared triage, in the Register: everyone sees that it was read, or set aside. */
  async acknowledge(n: NewsItem, by: string): Promise<void> {
    if (!n.intelId) return;
    await api.post(`/external-intelligence/${n.intelId}/acknowledge`, {});
    writeAudit(by, 'News verdict', n.code, `seen — ${n.headline.slice(0, 70)}`);
  },
  async dismiss(n: NewsItem, by: string): Promise<void> {
    if (!n.intelId) return;
    await api.post(`/external-intelligence/${n.intelId}/dismiss`, {});
    writeAudit(by, 'News verdict', n.code, `not relevant — ${n.headline.slice(0, 70)}`);
  },
};

/* LINKED FIRMS — the network, from what the Register already holds: firms sharing a
   promoter group, and firms sharing a key person. A fraud case at a group company is
   news about its siblings even when they are never named. */
export function linkedFirms(code: string): { code: string; why: string }[] {
  const all = db().clients as Record<string, any>;
  const me = all?.[code];
  if (!me) return [];
  const norm = (s: string) => String(s || '').toLowerCase().replace(/[^a-z ]+/g, ' ').replace(/\s+/g, ' ').trim();
  const mine = new Set((me.keyPeople || []).map((p: any) => norm(p?.name))
    .filter((n: string) => n.split(' ').length >= 2));
  const out: { code: string; why: string }[] = [];
  Object.entries(all).forEach(([other, c]) => {
    if (other === code) return;
    if (me.promoterGroup && c?.promoterGroup === me.promoterGroup) {
      out.push({ code: other, why: 'same promoter group' }); return;
    }
    const shared = (c?.keyPeople || []).map((p: any) => p?.name)
      .find((n: string) => mine.has(norm(n)));
    if (shared) out.push({ code: other, why: `shares ${shared}` });
  });
  return out;
}

/** "Allegation · pending · SEBI · Rs 120 crore" — what the story asserts. */
export function evidenceText(ev?: Evidence): string {
  if (!ev || !ev.nature) return '';
  const nature: Record<string, string> = { allegation: 'Allegation', action: 'Action taken', outcome: 'Outcome', report: 'Report' };
  const bits = [(ev.basis === 'official record' ? 'Official record — ' : '') + (nature[ev.nature] || ev.nature)];
  if (ev.favourable) bits.push("in the firm's favour");
  else if (ev.stage && ev.stage !== 'unknown') bits.push(ev.stage);
  bits.push(...(ev.forums || []).slice(0, 2));
  if (ev.amount) bits.push(ev.amount);
  return bits.filter(Boolean).join(' · ');
}

export const newsService = {
  async scanCompany(code: string, by: string, quiet?: boolean): Promise<{ added: number; fails: number }> {
    const terms = termsFor(code);
    const live = isLiveBorrower(code);
    let total = 0, fails = 0;
    for (const term of terms) {
      try { total += ingest(code, term, await fetchTerm(term, undefined, undefined, undefined, live), 'live'); }
      catch { fails++; } // real data only — never invent
    }
    if (!quiet) {
      writeAudit(by, 'News scan', code, `${terms.length} terms · ${total} new${fails ? ` · ${fails} source failures` : ''}`);
    }
    return { added: total, fails };
  },

  /**
   * ONE request for the whole sweep.
   *
   * This used to be a `for` loop over four hundred firms, each awaiting its own
   * fetch — and a loop that awaits cannot overlap, so no two firms were ever
   * searched at the same time. Four hundred serial crossings of the gateway, each
   * re-opening TLS to the same three news hosts, plus a deliberate 250 ms pause
   * between firms, is half an hour of spinner for work the upstreams could have
   * done in a couple of minutes.
   *
   * PULSE now takes every term at once and fans out next to the upstreams, sharing
   * one connection pool and the cache and coalescing it already had. The browser's
   * job shrinks to what only the browser can do: knowing which term belongs to which
   * firm, and which of those firms we have money out to.
   *
   * Falls back to the old firm-by-firm path when PULSE is not reachable (a static
   * build, or a deployment with no gateway), so the sweep degrades rather than dies.
   */
  async sweepAll(by: string, onProgress: (s: { done: number; total: number; found: number }) => void) {
    await refreshFirms();
    const codes = Object.keys(db().clients || {})
      .filter((c) => !(db().clients as any)[c]?.aliasOf);   // one firm, one scan
    // term -> the firms watching it. Two firms watching the same promoter is ONE
    // search whose result files against both.
    const owners = new Map<string, string[]>();
    const liveTerms: string[] = [];
    for (const code of codes) {
      for (const term of termsFor(code)) {
        const at = owners.get(term);
        if (at) at.push(code); else owners.set(term, [code]);
        if (isLiveBorrower(code)) liveTerms.push(term);
      }
    }
    const terms = [...owners.keys()];
    if (!terms.length) return { found: 0, failTerms: 0, firms: 0 };
    onProgress({ done: 0, total: terms.length, found: 0 });

    /* IN BATCHES, so the counter can move.
       One request for all four hundred terms was the right shape for the upstreams and
       the wrong shape for the screen: nothing can be reported until it returns, so the
       banner read "0 / 340" for the whole run and then jumped to done. A progress bar
       that only moves at the end is worse than none — it looks stuck, and the desk
       cannot tell a slow scan from a dead one.

       Batching costs almost nothing. Each batch still fans out server-side, six terms
       at a time; the only loss is the small idle at each boundary. What it buys is a
       count that advances every few seconds, articles that appear on screen while the
       rest is still running, and a request short enough that no single failure throws
       away the whole sweep. */
    // Twenty, not forty: Google is asked no faster than every 2.5 s and a throttled batch
    // waits out up to two pauses (60 s + 120 s) — still inside the 5-minute wait below.
    const BATCH = 20;
    const live = new Set(liveTerms);
    let found = 0, failTerms = 0, done = 0;
    for (let i = 0; i < terms.length; i += BATCH) {
      const slice = terms.slice(i, i + BATCH);
      const r = await fetch(PULSE_URL + '/v1/news/sweep', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...pulseHeaders() },
        // A batch of twenty is ~50 s at Google's pace, under four minutes if throttled.
        signal: typeof AbortSignal !== 'undefined' && AbortSignal.timeout
          ? AbortSignal.timeout(300_000) : undefined,
        body: JSON.stringify({ terms: slice,
          live_terms: slice.filter((t) => live.has(t)) }),
      });
      const j = await r.json().catch(() => null);
      if (!r.ok || !j || !Array.isArray(j.results)) {
        // The FIRST batch failing means the sweep never started — report it, so the
        // caller can fall back. A later one failing has already filed real articles,
        // so it counts as unreachable terms and the rest of the scan carries on.
        if (i === 0) throw new Error('HTTP ' + r.status + (detailOf(j) ? ' — ' + detailOf(j) : ''));
        _lastFailure = 'HTTP ' + r.status + (detailOf(j) ? ' — ' + detailOf(j) : '');
        failTerms += slice.length;
        onProgress({ done: (done += slice.length), total: terms.length, found });
        continue;
      }
      for (const row of j.results) {
        if (row.error) failTerms++;
        const arts = parseArticles(row);
        for (const code of owners.get(row.term) || []) found += ingest(code, row.term, arts, 'live');
        done++;
      }
        // Once per batch, not once per term: forty setState calls in a tight loop is
      // forty renders of a list that is about to change again anyway.
      onProgress({ done, total: terms.length, found });
    }
    writeAudit(by, 'News scan', 'ALL',
      `${codes.length} firms · ${terms.length} terms · ${found} new`
      + (failTerms ? ` · ${failTerms} term(s) unreachable` : ''));
    return { found, failTerms, firms: codes.length };
  },

  // Sequential with a small gap between firms — be a polite API citizen.
  async scanAll(by: string, onProgress: (s: { done: number; total: number; found: number }) => void) {
    // The sweep reads the CLIENT STORE, which is filled by whichever screen the user
    // happened to visit first. Land straight on Tools (a bookmark, a reload, the tab
    // the sign-in lands on) and that store is empty — so "Scan all firms" swept ZERO
    // firms and reported success. Warm it here rather than trusting the route someone
    // took to arrive.
    await refreshFirms();
    const codes = Object.keys(db().clients || {})
      .filter((c) => !(db().clients as any)[c]?.aliasOf);   // one firm, one scan
    let found = 0, failTerms = 0, done = 0;
    for (const code of codes) {
      const r = await this.scanCompany(code, by, true);
      found += r.added; failTerms += r.fails; done++;
      onProgress({ done, total: codes.length, found });
      await new Promise((res) => setTimeout(res, 250));
    }
    writeAudit(by, 'News scan', 'ALL', `${codes.length} firms · ${found} new${failTerms ? ` · ${failTerms} source failures` : ''}`);
    return { found, failTerms, firms: codes.length };
  },

  /** Can PULSE reach the news from where it runs? Names each source and its latency. */
  async diagnostics(): Promise<{ ok: boolean; summary: string; sources: any[] }> {
    const r = await fetch(PULSE_URL + '/v1/news/diagnostics', {
      headers: pulseHeaders(),
      signal: typeof AbortSignal !== 'undefined' && AbortSignal.timeout
        ? AbortSignal.timeout(45_000) : undefined,
    });
    const j = await r.json().catch(() => null);
    // 503 is a real ANSWER here — "I am up, the sources are not" — so it is read, not
    // thrown. Only an unparseable reply means PULSE itself could not be reached.
    if (!j || typeof j.summary !== 'string') {
      throw new Error('HTTP ' + r.status + (detailOf(j) ? ' — ' + detailOf(j) : ''));
    }
    return j;
  },

  /* POLICY SWEEP — the risk that never names the firm.
     A state tariff order, an ALMM revision, a change to open-access charges: none of
     these mention a borrower, so a radar that only matches company names cannot see
     them, yet they re-price whole exposures at once. The sweep asks each theme AGAINST
     THE FIRM'S STATE and files what it finds against that firm, so triage shows which
     exposure the policy move touches.

     Themes come from PULSE (/v1/news/config) so there is one list, not a copy here that
     drifts; POLICY_FALLBACK only covers a static build with no gateway. */
  async policyScan(code: string, by: string): Promise<{ added: number; fails: number; state: string }> {
    const c: any = db().clients?.[code] || {};
    const state = String(c.state || '').trim();
    if (!state) return { added: 0, fails: 0, state: '' };   // policy risk is state-scoped
    const themes = await policyThemes();
    let added = 0, fails = 0;
    for (const theme of themes) {
      const q = theme + ' ' + state;
      try { added += ingest(code, 'policy: ' + q, await fetchTerm(q), 'scan'); }
      catch { fails++; }
    }
    writeAudit(by, 'News scan', code, `policy sweep (${state}) · ${added} new${fails ? ` · ${fails} source failures` : ''}`);
    return { added, fails, state };
  },

  verdict(id: string, v: string, by: string) {
    const n = news().find((x) => x.id === id); if (!n) return;
    n.verdict = v;
    writeAudit(by, 'News verdict', n.code, `${v} — ${n.headline.slice(0, 70)}`);
  },

  open(n: { url?: string; code?: string; headline?: string }, by: string): boolean {
    if (n.url && /^https?:\/\//i.test(n.url)) {
      window.open(n.url, '_blank', 'noopener');
      writeAudit(by, 'News opened', n.code || '', (n.headline || '').slice(0, 70));
      return true;
    }
    return false;
  },

  addTerm(code: string, term: string, by: string) {
    (watch()[code] = watch()[code] || []).push(term.trim());
    writeAudit(by, 'News watch', code, 'term added: ' + term.trim());
  },
  delTerm(code: string, i: number) { (watch()[code] || []).splice(i, 1); },

  clearAll(by: string): number {
    const n = news().length;
    (db() as any).news = [];
    writeAudit(by, 'News cleared', '', `all firm news (${n} items)`);
    return n;
  },

  // Terms the all-firms digest covers: every client name plus its watch terms.
  allFirmTerms(): string[] {
    return Object.keys(db().clients || {}).flatMap((code) => termsFor(code));
  },

  // Tools-tab CSV export = the full news register (v12 pageExport override).
  exportCsv(by: string) {
    const q = (v: any) => { v = String(v == null ? '' : v); return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; };
    const head = ['id', 'code', 'company', 'term', 'severity', 'category', 'headline', 'source', 'when', 'url', 'verdict', 'mode'];
    const day = today();
    const csv = 'EVAM — News Radar,' + day + '\n\n' + head.join(',') + '\n'
      + news().map((n) => [n.id, n.code, coName(n.code), n.term, n.severity,
        n.category, n.headline, n.source, n.when, n.url, n.verdict || '', n.mode].map(q).join(',')).join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
    a.download = 'EVAM_NewsRadar_' + day + '.csv';
    document.body.appendChild(a); a.click(); a.remove();
    writeAudit(by, 'Exported', '', 'News Radar CSV');
  },
};

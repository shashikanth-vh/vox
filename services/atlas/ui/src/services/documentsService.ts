import { db } from '../api/atlasStore';
import { localMinute, localDay } from '../api/time';
import { api, errText, listAll, USE_REAL_API } from '../api/http';
import { writeAudit } from './auditService';
import { fallbackPlace, keyOf, type Place, type ProductRef } from './folderTree';
export interface DocEntry {
  /** Register document id — present for anything actually on file. */
  id?: string;
  name: string; size: number; type: string; when: string; by: string; label: string;
  status?: string;
  verifiedBy?: string | null;
  /**
   * SHA-256 the register computed over the stored bytes at upload. Governance evidence
   * has to be tamper-evident, and asking a person to produce a digest by hand is asking
   * them to open a terminal — so where the file is already on the register, its digest
   * comes from here.
   */
  checksum?: string;
  /**
   * Where the register has seen this file — the mailbox and Drive readers link every
   * further source of the same bytes here instead of filing a copy.
   */
  sources?: DocSource[];
  /** "team-drive": filed from the team's own Drive folder; "placed": PRISM placed it by its
   *  name and folders or by reading it — both on file, not waiting for review. */
  review?: string;
  /** The months the document covers, as PRISM read them ({from: "2025-04", to: "2025-09"}). */
  period?: { from: string; to: string };
  /** The name the file came with, when it said nothing ("document (8).pdf") and PRISM
   *  named the file from its first page — and what the name was read from. */
  cameAs?: string;
  namedFrom?: string;
  /** Needs a password to open: 'pdf' | 'office' | 'zip' (release 440). */
  locked?: string;
  /** It came locked and PRISM opened it — with what ("the password written in the mail"). */
  unlockedHow?: string;
  /** How PRISM placed a found document ("its name and folders", "read the document (0.86)"). */
  placedBy?: string;
  /** A zip PRISM could not open (password-protected, damaged…): why it stays as one file. */
  keptAsZip?: string;
  /** The folder code and slot the register stores it under (what a Replace must reuse),
   *  and where that is in the folder structure (release 414). */
  section?: string; slot?: string; place?: Place;
  /** Mock mode only: a data: URI kept in the session. */
  data?: string; inline?: boolean;
}

export interface DocSource { kind: 'email' | 'drive' | 'upload' | string; label?: string; account?: string;
  at?: string; link?: string; name?: string }

// THE FOLDERS USED UNTIL RELEASE 413. The Data Register now shows the structure in
// folderTree.ts; these thirteen codes stay valid — a document filed under one is shown in
// its new folder (the Register maps each code and row), and the mail and Drive readers'
// own rules are still written against them (a Pulse test reads this list).
// The required-document checklist, per section (ports v11's REQ_DOCS). `k` is the
// register's `section`, and each item's `k` its `slot_key` — so what the UI calls a
// checklist row and what the register calls a document slot are the same thing.
// Kannan's thirteen folders (adopted 4 Dec 2026). A section CODE never changes meaning
// for a document filed under it; folders whose meaning moved took their files with them
// (register migrations 0034/0035 — e.g. GST returns now sit under Financial Statements &
// Tax, the CIBIL consent under Banking & Existing Borrowings). Only the new slots are
// optional, so the 17 required items are the same 17.
export const REQ_DOCS: { k: string; t: string; d: { k: string; n: string; req: number }[] }[] = [
  { k: 'kyc', t: 'Company KYC & Corporate Documents', d: [
    { k: 'coi', n: 'Certificate of Incorporation', req: 1 }, { k: 'moa', n: 'MOA & AOA', req: 1 },
    { k: 'pan', n: 'Company PAN', req: 1 }, { k: 'gst', n: 'GST Registration', req: 1 },
    { k: 'shp', n: 'Shareholding pattern', req: 1 }] },
  { k: 'prom', t: 'Promoters & Management', d: [
    { k: 'dirkyc', n: 'Promoter / Director KYC', req: 1 }, { k: 'pnw', n: 'Promoter net worth statements', req: 0 },
    { k: 'pitr', n: 'Promoter ITRs', req: 0 }, { k: 'pcibil', n: 'Promoter CIBIL / bureau', req: 0 }] },
  { k: 'ops', t: 'Business & Operations', d: [
    { k: 'profile', n: 'Company profile / deck', req: 0 }, { k: 'cust', n: 'Customers and order book', req: 0 },
    { k: 'orders', n: 'Work orders / LOAs / POs', req: 0 }] },
  { k: 'fin', t: 'Financial Statements & Tax', d: [
    { k: 'af3', n: 'Audited financials — last 3 FYs', req: 1 }, { k: 'prov', n: 'Provisional financials — current FY', req: 1 },
    { k: 'itr', n: 'ITR acknowledgements — 3 years', req: 1 }, { k: 'cma', n: 'Projections / CMA data', req: 1 },
    { k: 'gstr', n: 'GST returns — 12 months', req: 1 }, { k: 'stat', n: 'Statutory dues confirmation', req: 0 }] },
  { k: 'bank', t: 'Banking & Existing Borrowings', d: [
    { k: 'bs12', n: 'Bank statements — 12 months', req: 1 }, { k: 'sanc', n: 'Existing loan sanction letters', req: 1 },
    { k: 'soa', n: 'Loan outstanding / SOA', req: 1 }, { k: 'cibc', n: 'CIBIL consent letter', req: 1 },
    { k: 'rtr', n: 'Repayment track record', req: 0 }] },
  { k: 'proj', t: 'Projects, Assets & Security', d: [
    { k: 'dpr', n: 'Project report / DPR', req: 1 }, { k: 'ppa', n: 'PPA / offtake agreement', req: 0 },
    { k: 'land', n: 'Land documents', req: 0 }, { k: 'env', n: 'Environmental clearances', req: 0 },
    { k: 'security', n: 'Security documents / valuations', req: 0 }] },
  { k: 'deal', t: 'Funding Requests & Transactions', d: [
    { k: 'mand', n: 'Mandate letter', req: 1 }, { k: 'im', n: 'Information Memorandum', req: 0 }, { k: 'ts', n: 'Term sheet', req: 0 }] },
  { k: 'work', t: 'Analyst Workings', d: [
    { k: 'spreads', n: 'Spreads / financial model', req: 0 }, { k: 'bsa', n: 'Bank statement analysis', req: 0 },
    { k: 'gsta', n: 'GST analysis', req: 0 }] },
  { k: 'cam', t: 'Credit Appraisal & Approvals', d: [
    { k: 'camdoc', n: 'CAM', req: 0 }, { k: 'cquery', n: 'Credit queries and responses', req: 0 },
    { k: 'capprove', n: 'Credit approvals', req: 0 }] },
  { k: 'sanc_disb', t: 'Sanctions, Agreements & Disbursements', d: [
    { k: 'fsanc', n: 'Sanction letter (this facility)', req: 0 }, { k: 'agmt', n: 'Signed facility agreements', req: 0 },
    { k: 'cpcs', n: 'CP / CS compliance', req: 0 }, { k: 'disb', n: 'Disbursement proofs', req: 0 }] },
  { k: 'monitor', t: 'Monitoring & Collections', d: [
    { k: 'stock', n: 'Stock statements', req: 0 }, { k: 'cov', n: 'Covenant / compliance certificates', req: 0 },
    { k: 'collect', n: 'Repayment / collection records', req: 0 }] },
  { k: 'corr', t: 'General Correspondence & Clarifications', d: [] },
  { k: 'meet', t: 'Meetings & Meeting Records', d: [] },
];

const sizeText = (n: number) => (n >= 1073741824 ? `${(n / 1073741824).toFixed(2)} GB` : n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
const INLINE_MAX = 400 * 1024; // mock mode only: keep bytes in the session up to this size

/** section -> slot_key -> entry. The shape the dialog renders, from either source. */
export type DocIndex = Record<string, Record<string, DocEntry>>;

function mockStore(code: string): DocIndex {
  const d: any = db(); if (!d.docs) d.docs = {}; if (!d.docs[code]) d.docs[code] = {}; return d.docs[code];
}

/** A register document row as the dialog's entry. */
function toEntry(r: any): DocEntry {
  return {
    id: r.id,
    name: r.original_filename || r.title || 'document',
    size: Number(r.size_bytes) || 0,
    type: r.content_type || 'file',
    when: localMinute(String(r.uploaded_at || r.created_at || '')),
    by: r.uploaded_by || r.created_by || '',
    label: r.title || '',
    status: r.status,
    verifiedBy: r.verified_by ?? null,
    checksum: r.checksum || undefined,
    sources: Array.isArray(r.meta?.sources) ? r.meta.sources : undefined,
    review: typeof r.meta?.review === 'string' ? r.meta.review : undefined,
    keptAsZip: typeof r.meta?.kept_as_zip === 'string' ? r.meta.kept_as_zip : undefined,
    placedBy: typeof r.meta?.placed_by === 'string' ? r.meta.placed_by : undefined,
    cameAs: typeof r.meta?.original_name === 'string' ? r.meta.original_name : undefined,
    namedFrom: typeof r.meta?.named?.how === 'string' ? r.meta.named.how : undefined,
    locked: typeof r.meta?.locked === 'string' ? r.meta.locked : undefined,
    unlockedHow: typeof r.meta?.unlocked?.how === 'string' ? r.meta.unlocked.how : undefined,
    period: r.meta?.period && typeof r.meta.period.from === 'string' && typeof r.meta.period.to === 'string'
      ? { from: r.meta.period.from, to: r.meta.period.to } : undefined,
  };
}

/** A company's Data Register: every live file under the key of the folder it is in
 *  (folderTree.keyOf(path)), and what the tree is drawn from. */
export interface RegisterView { docs: DocIndex; places: Place[]; products: ProductRef[] }
/** An entry PRISM itself made that belongs in a folder beside its files: a filed VOCX
 *  conversation, a PULSE alert, an IRG version. Title and date only. */
/** What the server said went wrong. A download asks for a blob, so the error body is one
 *  too: read it, and give its "detail" (the reason) rather than a bare status code. */
async function problemText(e: any): Promise<string> {
  try {
    const d = e?.response?.data;
    const raw = d instanceof Blob ? await d.text() : typeof d === 'string' ? d : d ? JSON.stringify(d) : '';
    if (!raw) return '';
    try {
      const j = JSON.parse(raw);
      return String(j?.detail || j?.message || j?.title || '').slice(0, 240);
    } catch { return raw.slice(0, 240); }
  } catch { return ''; }
}

export interface FolderRecord {
  id: string; title: string; at?: string; note?: string; url?: string | null;
  /** A PULSE story's grade (release 425): the news about the company, good, bad and ugly. */
  tone?: 'good' | 'bad' | 'ugly' | 'policy' | null;
  /** What kind of entry (release 427): email, vox, call, meeting, message, note, news. */
  kind?: string; kind_label?: string;
}

/** The brief of everything logged against a company (release 427). PULSE writes it with
 *  Sarvam; the register says what it covers and whether the log has moved on since. */
/** How many of a folder's entries its badge counts. The VOCX folder holds the company's
 *  whole log so that its brief can cover all of it, but it is the VOCX folder: it counts,
 *  and opens on, the VOCX conversations (release 435). */
export const countedRecords = (code: string | undefined, list: FolderRecord[] | undefined): number =>
  (code === 'in_vox' ? (list || []).filter((r) => r.kind === 'vox').length : (list || []).length);

export interface LogBrief {
  brief: {
    brief: string;
    /** `stage` from release 430: Disbursed, Sanctioned, Term sheet, In discussion, Stalled, Declined. */
    parties: { party: string; status: string; stage?: string; since?: string; as_of?: string }[];
    /** A plain sentence in briefs written before 430; who / what / by after; `since` (the
     *  date of the entry the step comes from) from 435. */
    open: (string | { what: string; who?: string; by?: string; since?: string })[];
    watch: string[];
    /** From 435: what moved the financing, oldest first. */
    timeline?: { at: string; what: string }[];
  } | null;
  written_at?: string | null; engine?: string | null;
  covers: number; total: number; new_since: number;
  stale: boolean; writing: boolean; stuck: boolean; error?: string | null;
  facts: { total: number; first?: string | null; last?: string | null; inbound: number; outbound: number;
    open: number; kinds: { kind: string; label: string; count: number }[] };
}
/** Demo mode has no register: the proposal's own three deals, so Evam Workings shows. */
const DEMO_PRODUCTS: ProductRef[] = [
  { kind: 'Lending', id: 'demo-lending', title: 'Lending – Nov 2026', fy: 'FY27' },
  { kind: 'Syndication', id: 'demo-syndication', title: 'Syndication – Nov 2026', fy: 'FY27' },
  { kind: 'AssetMonetisation', id: 'demo-am', title: 'Asset Monetisation – Dec 2026', fy: 'FY27' },
];

export const documentsService = {
  maxInline: INLINE_MAX,
  /** A register is connected (not the demo data). */
  live: USE_REAL_API,

  /**
   * The company's files in the folder structure (release 414). The register says where
   * each document is — its folder, and the year, person or deal folder above it; if that
   * call fails (an older register) the place is worked out here from the folder code.
   */
  async register(code: string, entityId?: string): Promise<RegisterView> {
    if (!USE_REAL_API || !entityId) {
      const store = mockStore(code);
      const places: Place[] = Object.keys(store).filter((k) => Object.keys(store[k]).length)
        .map((k) => { const path = k.split('\n'); return { top: '', leaf: '', path }; });
      return { docs: store, places, products: DEMO_PRODUCTS };
    }
    const docs: DocIndex = {};
    try {
      const [rows, placed] = await Promise.all([
        listAll(`/entities/${entityId}/documents`, { key: 'documents' }),
        api.get<{ products: ProductRef[]; places: Record<string, Place> }>(`/entities/${entityId}/documents/places`).catch(() => null),
      ]);
      const stamp = (r: any) => String(r?.uploaded_at || r?.created_at || '');
      const best: Record<string, any> = {};
      rows.forEach((r: any) => {
        if (!r?.section || !r?.slot_key || String(r.status) === 'Superseded') return;
        const k = `${r.section}\n${r.slot_key}`;
        if (!best[k] || stamp(r) > stamp(best[k])) best[k] = r;
      });
      const places: Place[] = [];
      Object.values(best).forEach((r: any) => {
        const place = placed?.places?.[r.id] || fallbackPlace(r.section, r.slot_key, stamp(r));
        places.push(place);
        const at = (docs[keyOf(place.path)] = docs[keyOf(place.path)] || {});
        // two files from different old folders can share a slot name in one new folder
        let k = String(r.slot_key);
        for (let n = 2; at[k]; n++) k = `${r.slot_key}~dup${n}`;
        at[k] = { ...toEntry(r), section: r.section, slot: r.slot_key, place };
      });
      return { docs, places, products: placed?.products || [] };
    } catch (e) {
      console.warn('[register] could not read the data register:', e);
      return { docs, places: [], products: [] };
    }
  },

  /** What PRISM itself holds for the company, by folder code: its whole log of interactions
   *  (in_vox), the news PULSE filed (in_pulse), the IRG's versions (cipher_irg). */
  async records(entityId?: string): Promise<Record<string, FolderRecord[]>> {
    if (!USE_REAL_API || !entityId) return {};
    try {
      const r: any = await api.get(`/entities/${entityId}/documents/records`);
      return r?.records || {};
    } catch {
      return {};                          // an older register: the folders simply show their files
    }
  },

  /** The brief of the company's whole log, and what it covers. null: demo mode, or a
   *  register from before 427 — the log is simply listed without one. */
  async brief(entityId?: string): Promise<LogBrief | null> {
    if (!USE_REAL_API || !entityId) return null;
    try {
      return (await api.get(`/entities/${entityId}/interactions/brief`)) as any;
    } catch {
      return null;
    }
  },

  /** Ask for the brief to be written from the log as it stands; PULSE writes it within
   *  about a minute. */
  async askBrief(entityId: string): Promise<{ ok: boolean; brief?: LogBrief; error?: string }> {
    try {
      return { ok: true, brief: (await api.post(`/entities/${entityId}/interactions/brief`, {})) as any };
    } catch (e: any) {
      return { ok: false, error: errText(e?.response?.data)
        || `The register did not take the request (HTTP ${e?.response?.status ?? 'no response'}).` };
    }
  },

  /** An ADMIN moves a document to another folder (and can set its year, person or deal).
   *  The file, its name, its status and its history stay as they are. */
  async move(docId: string, to: { folder: string; row?: string | null; fy?: string; person?: string; product_id?: string | null }):
  Promise<{ ok: boolean; place?: Place; error?: string }> {
    try {
      const r: any = await api.post(`/documents/${docId}/move`, to);
      return { ok: true, place: r?.place };
    } catch (e: any) {
      return { ok: false, error: errText(e?.response?.data)
        || `The register refused the move (HTTP ${e?.response?.status ?? 'no response'}).` };
    }
  },

  /**
   * Everything on file for this company, indexed by section and slot.
   *
   * SUPERSEDED documents are skipped: a replaced file stays on the register (the chain is
   * the audit trail) but the checklist shows what is current, not the history.
   */
  async load(code: string, entityId?: string): Promise<DocIndex> {
    if (!USE_REAL_API || !entityId) return mockStore(code);
    const index: DocIndex = {};
    try {
      const rows = await listAll(`/entities/${entityId}/documents`, { key: 'documents' });
      // Newest per slot wins: rows stacked in one slot before the register learned
      // to supersede on re-upload must still show the latest file, not the first.
      const stamp = (r: any) => String(r?.uploaded_at || r?.created_at || '');
      const best: Record<string, Record<string, any>> = {};
      rows.forEach((r: any) => {
        if (!r?.section || !r?.slot_key) return;
        if (String(r.status) === 'Superseded') return;
        const cur = (best[r.section] = best[r.section] || {})[r.slot_key];
        if (!cur || stamp(r) > stamp(cur)) best[r.section][r.slot_key] = r;
      });
      Object.entries(best).forEach(([sec, slots]) => {
        Object.entries(slots).forEach(([k, r]) => {
          (index[sec] = index[sec] || {})[k] = toEntry(r);
        });
      });
    } catch (e) {
      console.warn('[register] could not read the data register:', e);
    }
    return index;
  },

  /**
   * Put a file on the register against one checklist slot. Multipart, because the
   * register stores the BYTES — which is the whole point of the exercise.
   */
  async upload(args: {
    code: string; entityId?: string; section: string; slotKey: string;
    title: string; required: boolean; file: File; by: string; sectionTitle: string;
    /** The folder it was put in (release 414): its key in the tree (demo mode files it
     *  there), and the year, person or deal folder above it, which the register keeps. */
    node?: string; fy?: string; person?: string; productId?: string;
  }): Promise<{ ok: boolean; error?: string }> {
    const { code, entityId, section, slotKey, title, required, file, by, sectionTitle } = args;
    if (USE_REAL_API && entityId) {
      const form = new FormData();
      form.append('file', file);
      form.append('section', section);
      form.append('slot_key', slotKey);
      form.append('title', title);
      form.append('is_required', String(required));
      if (args.fy) form.append('fy', args.fy);
      if (args.person) form.append('person', args.person);
      if (args.productId && !args.productId.startsWith('demo-')) form.append('product_id', args.productId);
      try {
        await api.post(`/entities/${entityId}/documents/upload`, form);
      } catch (e: any) {
        console.warn('[register] document upload refused:', e?.response?.data ?? e);
        return { ok: false, error: errText(e?.response?.data)
          || `The register refused the upload (HTTP ${e?.response?.status ?? '?'}).` };
      }
      writeAudit(by, 'Document uploaded', code, `${sectionTitle} · ${title} (${file.name})`);
      return { ok: true };
    }
    // Mock mode: the session store, exactly as the prototype behaved.
    const entry: DocEntry = { name: file.name, size: file.size, type: file.type || 'file',
      when: localMinute(new Date().toISOString()), by, label: title };
    if (file.size <= INLINE_MAX) {
      entry.data = await new Promise<string>((res) => {
        const r = new FileReader();
        r.onload = () => res(String(r.result)); r.onerror = () => res(''); r.readAsDataURL(file);
      });
      entry.inline = !!entry.data;
    }
    const at = args.node || section;
    const s = mockStore(code); (s[at] = s[at] || {})[slotKey] = entry;
    writeAudit(by, 'Document uploaded', code, `${sectionTitle} · ${title} (${file.name})`);
    return { ok: true };
  },

  /** The whole company file as one .zip, foldered by section — the register
   *  packs it, so S3-backed files come along too. */
  async downloadAll(entityId: string, company: string, opts: {
    /** Only this folder and what is inside it (its path in the tree). */
    under?: string[];
    /** A smaller COPY of each file larger than this (release 418); the files on record are untouched. */
    maxFileKb?: number | null;
    /** How far it is, in words: packing on the server, then how much has arrived (release 437). */
    onProgress?: (said: string) => void;
  } = {}): Promise<{ ok: boolean; error?: string; note?: string }> {
    try {
      const { default: axiosClient } = await import('../api/axiosClient');
      opts.onProgress?.('Packing the files on the server');
      const res = await axiosClient.get(`/entities/${entityId}/documents/archive`, {
        // The edge allows 625 s. A zip can be up to 2 GB now: packing it and then receiving it.
        responseType: 'blob', timeout: 620_000,
        onDownloadProgress: (ev) => {
          if (!ev.loaded) return;
          opts.onProgress?.(ev.total ? `Downloading — ${sizeText(ev.loaded)} of ${sizeText(ev.total)}`
            : `Downloading — ${sizeText(ev.loaded)} so far`);
        },
        params: { under: opts.under?.length ? opts.under.join(' > ') : undefined, max_file_kb: opts.maxFileKb || undefined } });
      const blob = res.data as Blob;
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      const what = opts.under?.length ? opts.under[opts.under.length - 1] : 'documents';
      a.href = url; a.download = `${`${company} — ${what}`.replace(/[\\/:*?"<>|]+/g, ' ').trim() || 'company'}.zip`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      const skipped = Number(res.headers?.['x-skipped'] || 0);
      const packed = Number(res.headers?.['x-packed'] || 0);
      const over = Number(res.headers?.['x-not-reached'] || 0);
      const notes = [
        packed ? `${packed} file${packed === 1 ? '' : 's'} in the zip (${sizeText(blob.size)}).` : '',
        opts.maxFileKb && over ? `${over} could not be brought under ${sizeText(opts.maxFileKb * 1024)} and ${over === 1 ? 'is' : 'are'} in it at the smallest size PRISM could make.` : '',
        skipped ? `${skipped} file(s) had no bytes on the register and were left out.` : '',
      ].filter(Boolean);
      return { ok: true, note: notes.join(' ') || undefined, error: skipped && !packed ? notes.join(' ') : undefined };
    } catch (e: any) {
      const status = e?.response?.status;
      const why = await problemText(e);
      return { ok: false, error: status === 404 ? (opts.under?.length ? 'No document bytes on the register for this folder.' : 'No document bytes on the register for this company.')
        : status === 400 || status === 422 ? (why && !why.startsWith('[') ? why : 'These files are too large together — download a folder at a time, or ask for a smaller size.')
        : status === 403 && /internal context|expired/i.test(why) ? 'PRISM was too busy to start the download in time. Nothing is wrong with your access — try again in a minute, or download one folder at a time.'
        : !status ? 'The download took too long and was stopped. Try one folder at a time, or a larger size (less to redraw).'
        : status === 502 || status === 504 ? 'The server took too long to pack the files. Try one folder at a time.'
        : `Could not download the archive (HTTP ${status})${why ? `: ${why}` : '.'}` };
    }
  },

  /**
   * A smaller COPY of one document, to send (release 418): the register draws its scanned
   * pages and pictures at a lower resolution until it is within ``maxKb``. The file on
   * record is not changed. Says what size it came to — and when the size could not be reached.
   */
  async downloadSmaller(entry: DocEntry, maxKb: number): Promise<{ ok: boolean; error?: string; note?: string }> {
    if (!entry.id) return this.download(entry);
    try {
      const { default: axiosClient } = await import('../api/axiosClient');
      const res = await axiosClient.get(`/documents/${entry.id}/smaller`,
        { responseType: 'blob', timeout: 300_000, params: { max_kb: maxKb } });
      const blob = res.data as Blob;
      let name = entry.name;
      try { name = decodeURIComponent(String(res.headers?.['x-name'] || '')) || entry.name; } catch { /* keep its own name */ }
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = name;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      const was = Number(res.headers?.['x-original-bytes'] || entry.size || 0);
      const reached = String(res.headers?.['x-reached'] || '') !== 'false' && blob.size <= maxKb * 1024;
      const how = String(res.headers?.['x-how'] || '');
      const note = blob.size >= was && was
        ? (reached ? `${name} is already ${sizeText(blob.size)}: downloaded as it is.`
          : `${name} could not be made smaller (${how || 'nothing in it could be'}): downloaded as it is, ${sizeText(blob.size)}.`)
        : reached ? `${name}: ${sizeText(was)} made ${sizeText(blob.size)}.`
          : `${name}: ${sizeText(was)} made ${sizeText(blob.size)} — the smallest PRISM could make it, still over ${sizeText(maxKb * 1024)}.`;
      return { ok: true, note };
    } catch (e: any) {
      const status = e?.response?.status;
      const why = await problemText(e);
      return { ok: false, error: status === 502 || status === 504 || !status
        ? 'Making the smaller copy took too long and was stopped. Try again, or ask for a larger size.'
        : status === 403 && /internal context|expired/i.test(why) ? 'PRISM was too busy to start in time. Nothing is wrong with your access — try again in a minute.'
        : `The smaller copy could not be made (HTTP ${status})${why ? `: ${why}` : '.'}` };
    }
  },

  /**
   * Verify a document — the checker half of the maker/checker pair.
   *
   * The register REFUSES a validation by the person who uploaded it. That refusal is
   * surfaced rather than hidden: four-eyes is the control, and a user who hits it should
   * be told what it is, not shown a button that quietly does nothing.
   */
  async validate(docId: string, note: string, by: string, code: string): Promise<{ ok: boolean; error?: string }> {
    if (!USE_REAL_API) return { ok: true };
    try {
      await api.post(`/documents/${docId}/validate`, note ? { note } : {});
    } catch (e: any) {
      return { ok: false, error: errText(e?.response?.data)
        || `The register refused the verification (HTTP ${e?.response?.status ?? '?'}).` };
    }
    writeAudit(by, 'Document verified', code, docId);
    return { ok: true };
  },

  /**
   * Accept many files at once (a folder of files PRISM found in mail and Drive). The
   * register applies the same checks to each — a file the reviewer uploaded, or one not
   * in a checkable state, is skipped with the reason; the rest are accepted.
   */
  async validateMany(ids: string[], by: string, code: string):
  Promise<{ ok: boolean; verified: number; skipped: { id: string; why: string }[]; error?: string }> {
    if (!USE_REAL_API) return { ok: true, verified: ids.length, skipped: [] };
    let verified = 0;
    const skipped: { id: string; why: string }[] = [];
    try {
      for (let i = 0; i < ids.length; i += 500) {
        const r = await api.post<{ verified: number; skipped: { id: string; why: string }[] }>(
          '/documents/validate-bulk', { ids: ids.slice(i, i + 500) });
        verified += Number(r?.verified || 0);
        skipped.push(...(r?.skipped || []));
      }
    } catch (e: any) {
      return { ok: false, verified, skipped, error: errText(e?.response?.data)
        || `The register refused the acceptance (HTTP ${e?.response?.status ?? '?'}).` };
    }
    writeAudit(by, `Documents accepted (${verified})`, code, '');
    return { ok: true, verified, skipped };
  },

  /**
   * The stored bytes, as a download.
   *
   * Reported rather than thrown: a download that quietly does nothing is indistinguishable
   * from a broken button. The commonest cause is a register configured to REDIRECT to
   * object storage — the browser is sent to an internal host it cannot resolve — which is
   * why the compose file streams bytes through the API instead.
   */
  async download(entry: DocEntry): Promise<{ ok: boolean; error?: string }> {
    if (entry.data) {                       // mock mode
      const a = document.createElement('a');
      a.href = entry.data; a.download = entry.name;
      document.body.appendChild(a); a.click(); a.remove();
      return { ok: true };
    }
    if (!entry.id) return { ok: false, error: 'This document has no bytes on the register.' };
    try {
      const { default: axiosClient } = await import('../api/axiosClient');
      const res = await axiosClient.get(`/documents/${entry.id}/content`, { responseType: 'blob' });
      const blob = res.data as Blob;
      // A JSON body here is the register answering with a storage REFERENCE rather than
      // bytes — it means object storage is configured to redirect, and the browser cannot
      // follow it.
      if (blob.type.includes('application/json') && blob.size < 2048) {
        return { ok: false, error: 'The register returned a storage reference instead of the '
          + 'file. Set REGISTER_S3_STREAM_THROUGH_API=true so documents are served through '
          + 'the API.' };
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = entry.name;
      document.body.appendChild(a); a.click(); a.remove();
      URL.revokeObjectURL(url);
      return { ok: true };
    } catch (e: any) {
      console.warn('[register] document download failed:', e?.response ?? e);
      return { ok: false, error: errText(e?.response?.data)
        || `The file could not be fetched (HTTP ${e?.response?.status ?? 'no response'}).` };
    }
  },

  /**
   * A document to show in place (release 411). A PDF, a picture and a text file are the
   * bytes themselves, shown by the browser. A Word / Excel / PowerPoint file is asked for
   * as the register's reading of it (its text and tables) — its bytes are not fetched.
   */
  async preview(doc: { id?: string; name: string; type?: string; data?: string }): Promise<{ ok: boolean; preview?: Preview; error?: string }> {
    const ext = (doc.name.split('.').pop() || '').toLowerCase();
    try {
      if (doc.id && OFFICE.has(ext)) {
        const r = await api.get<Rendition>(`/documents/${doc.id}/rendition`);
        return { ok: true, preview: r.kind === 'none' ? { url: '', mime: '', kind: 'none', why: r.why }
          : { url: '', mime: '', kind: 'office', rendition: r } };
      }
      let blob: Blob;
      if (doc.data) blob = await (await fetch(doc.data)).blob();          // mock mode: bytes held in the session
      else if (!doc.id) return { ok: false, error: 'This document has no bytes on the register.' };
      else {
        const { default: axiosClient } = await import('../api/axiosClient');
        blob = (await axiosClient.get(`/documents/${doc.id}/content`, { responseType: 'blob', timeout: 120_000 })).data as Blob;
      }
      const mime = blob.type || doc.type || '';
      if (mime.includes('application/json') && blob.size < 2048 && ext !== 'json') {
        return { ok: false, error: 'The register returned a storage reference instead of the file. '
          + 'Set REGISTER_S3_STREAM_THROUGH_API=true so documents are served through the API.' };
      }
      const kind: Preview['kind'] = mime.includes('pdf') || ext === 'pdf' ? 'pdf'
        : mime.startsWith('image/') || ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp'].includes(ext) ? 'image'
          : mime.startsWith('text/') || ['txt', 'csv', 'json', 'md', 'log'].includes(ext) ? 'text' : 'none';
      if (kind === 'none') return { ok: true, preview: { url: '', mime, kind } };
      const typed = kind === 'pdf' && !mime.includes('pdf') ? new Blob([blob], { type: 'application/pdf' }) : blob;
      const text = kind === 'text' && blob.size < 2_000_000 ? await blob.text() : undefined;
      return { ok: true, preview: { url: URL.createObjectURL(typed), mime, text, kind } };
    } catch (e: any) {
      return { ok: false, error: errText(e?.response?.data) || `The file could not be opened (HTTP ${e?.response?.status ?? 'no response'}).` };
    }
  },

  /** Open a password-locked file (release 440): the Register keeps an unlocked copy in its
   *  place. The password goes in this one request and is not stored. */
  async unlock(docId: string, password: string): Promise<{ ok: boolean; id?: string; error?: string }> {
    try {
      const r: any = await api.post(`/documents/${docId}/unlock`, { password });
      return { ok: true, id: r?.id };
    } catch (e: any) {
      const why = errText(e?.response?.data);
      return { ok: false, error: why && !why.startsWith('[') ? why
        : `The file could not be unlocked (HTTP ${e?.response?.status ?? 'no response'}).` };
    }
  },

  /** Put back the name a file came with (PRISM named it from its content, release 410);
   *  PRISM does not name that file again. */
  async restoreName(docId: string): Promise<{ ok: boolean; name?: string; error?: string }> {
    try {
      const r: any = await api.post(`/documents/${docId}/restore-name`, {});
      return { ok: true, name: r?.name };
    } catch (e: any) {
      return { ok: false, error: errText(e?.response?.data)
        || `The name could not be put back (HTTP ${e?.response?.status ?? 'no response'}).` };
    }
  },

  /** Rename an ad-hoc document's title — the register's DocumentUpdate carries
   *  `title`, the dialog just never exposed it ("example_file" was forever). */
  async rename(docId: string, title: string): Promise<{ ok: boolean; error?: string }> {
    if (!USE_REAL_API) return { ok: true };
    try {
      await api.patch(`/documents/${docId}`, { title: title.trim().slice(0, 300) });
    } catch (e: any) {
      return { ok: false, error: errText(e?.response?.data)
        || `The register refused the rename (HTTP ${e?.response?.status ?? '?'}).` };
    }
    return { ok: true };
  },

  async remove(code: string, section: string, slotKey: string, entry: DocEntry,
               by: string, sectionTitle: string): Promise<{ ok: boolean; error?: string }> {
    if (USE_REAL_API && entry.id) {
      try {
        await api.del(`/documents/${entry.id}`);
      } catch (e: any) {
        return { ok: false, error: errText(e?.response?.data)
          || `The register refused the removal (HTTP ${e?.response?.status ?? '?'}).` };
      }
    } else {
      const s = mockStore(code);
      if (s[section]?.[slotKey]) delete s[section][slotKey];
    }
    writeAudit(by, 'Document removed', code, `${sectionTitle} · ${entry.label} (${entry.name})`);
    return { ok: true };
  },
};

/** Waiting for a person: on file but neither accepted nor rejected, and not the team's
 *  own Drive filing (which is on file without review). */
/** Waits for a person only where PRISM was unsure (Dec 2026): a document PRISM FOUND (mail,
 *  Drive) that nobody accepted or rejected, that PRISM could not place, and that is not the
 *  team's own Drive filing. A person's own upload is on file. Same rule as the register's. */
export const needsReview = (e?: DocEntry): boolean =>
  !!e?.id && e.status !== 'Verified' && e.status !== 'Rejected' && e.review !== 'team-drive' && e.review !== 'placed'
  && (e.sources || []).some((x) => x.kind === 'email' || x.kind === 'drive');

/* ------------------------------------------------------------------ period coverage
 * "Bank statements — 12 months", "Audited financials — last 3 FYs": complete only when
 * the months / years are there. From the periods PRISM read off each file. */
export const COVERAGE: Record<string, 'months' | 'years'> = { bs12: 'months', gstr: 'months', af3: 'years', itr: 'years' };

const ymNum = (ym: string) => { const [y, m] = ym.split('-').map(Number); return y * 12 + (m - 1); };
const numYm = (n: number) => `${Math.floor(n / 12)}-${String((n % 12) + 1).padStart(2, '0')}`;
const monShort = (n: number) => new Date(Math.floor(n / 12), n % 12, 1).toLocaleString('en-IN', { month: 'short' });
const fyName = (s: number) => `FY ${s}-${String((s + 1) % 100).padStart(2, '0')}`;

/** Runs of missing months as "Jul–Sep 2025". */
function monthRuns(ns: number[]): string {
  const out: string[] = [];
  for (let i = 0; i < ns.length;) {
    let j = i;
    while (j + 1 < ns.length && ns[j + 1] === ns[j] + 1) j++;
    const a = ns[i], b = ns[j];
    const ya = Math.floor(a / 12), yb = Math.floor(b / 12);
    out.push(a === b ? `${monShort(a)} ${ya}` : ya === yb ? `${monShort(a)}–${monShort(b)} ${yb}` : `${monShort(a)} ${ya}–${monShort(b)} ${yb}`);
    i = j + 1;
  }
  return out.join(', ');
}

export interface Coverage { got: number; of: number; unit: 'months' | 'years'; window: string; missing: string; undated: number }

export function coverageOf(row: string, periods: ({ from: string; to: string } | undefined)[], today = new Date()): Coverage | null {
  const unit = COVERAGE[row];
  if (!unit) return null;
  const covered = new Set<number>();
  let undated = 0;
  periods.forEach((p) => {
    if (!p) { undated += 1; return; }
    for (let n = ymNum(p.from); n <= ymNum(p.to) && n - ymNum(p.from) < 240; n++) covered.add(n);
  });
  const nowN = today.getFullYear() * 12 + today.getMonth();
  if (unit === 'months') {
    const lastComplete = nowN - 1;
    const latest = covered.size ? Math.max(...covered) : -1;
    // Recent statements set the window (no nagging for a month not out yet); stale ones show it.
    const end = latest >= lastComplete - 5 ? Math.min(latest, lastComplete) : lastComplete;
    const win = Array.from({ length: 12 }, (_, i) => end - 11 + i);
    const miss = win.filter((n) => !covered.has(n));
    return { got: 12 - miss.length, of: 12, unit, undated, missing: monthRuns(miss),
      window: `${monShort(win[0])} ${Math.floor(win[0] / 12)} – ${monShort(end)} ${Math.floor(end / 12)}` };
  }
  // The last three financial years whose accounts are due: ended at least six months ago.
  let s = today.getFullYear() - (today.getMonth() >= 3 ? 0 : 1) - 1;       // the FY that ended last March
  if (ymNum(`${s + 1}-03`) > nowN - 6) s -= 1;
  const fys = [s - 2, s - 1, s];
  const has = (fy: number) => {
    let n = 0;
    for (let m = ymNum(`${fy}-04`); m <= ymNum(`${fy + 1}-03`); m++) if (covered.has(m)) n++;
    return n >= 10;
  };
  const miss = fys.filter((fy) => !has(fy));
  return { got: 3 - miss.length, of: 3, unit, undated, missing: miss.map(fyName).join(', '),
    window: `${fyName(fys[0])} – ${fyName(fys[2])}` };
}
export { numYm };

/* ------------------------------------------------------------------ documents explorer
 * Masters → Documents: every company's Data Register as folders and files. The register
 * decides what each person may see (the clients view: all, or only their own companies). */
export interface ExplorerCompany {
  entity_id: string; code: string; name: string; legal_name?: string;
  documents: number; needs_review: number; last_at?: string | null; folders: Record<string, number>;
}

export interface ExplorerFile {
  id: string; entityId: string; company?: string; companyCode?: string;
  section: string; slot: string; row?: string; entry: DocEntry; uploadedAt: string; meta: any;
  /** Where it is in the folder structure, and that folder's key (release 414). */
  path: string[]; at: string;
}

const DEAD_STATUS = new Set(['Superseded', 'Removed', 'Rejected']);

function toFile(r: any, place?: Place): ExplorerFile {
  const slot = String(r.slot_key || '');
  const base = slot.split('~')[0];
  const row = base && !base.startsWith('x_') ? base : undefined;
  const uploadedAt = String(r.uploaded_at || r.created_at || '');
  const where = place || fallbackPlace(String(r.section || ''), slot, uploadedAt);
  return { id: r.id, entityId: String(r.entity_id || ''), company: r.company, companyCode: r.company_code,
    section: String(r.section || 'other'), slot, row, entry: { ...toEntry(r), section: r.section, slot, place: where },
    uploadedAt, meta: r.meta || {}, path: where.path, at: keyOf(where.path) };
}

/** What an Office file says, as the register read it (release 411): never HTML, only text. */
export interface Rendition {
  kind: 'sheets' | 'doc' | 'slides' | 'none';
  why?: string; name?: string;
  sheets?: { name: string; rows: string[][]; more_rows?: boolean; more_cols?: boolean }[]; more_sheets?: number;
  blocks?: { t: 'h' | 'p' | 'li' | 'table'; text?: string; level?: number; rows?: string[][] }[]; truncated?: boolean;
  slides?: { n: number; lines: string[] }[]; more_slides?: number;
}
export interface Preview {
  url: string; mime: string; text?: string; kind: 'pdf' | 'image' | 'text' | 'office' | 'none';
  rendition?: Rendition; why?: string;
}
const OFFICE = new Set(['xlsx', 'xlsm', 'xls', 'docx', 'pptx']);

export const explorerService = {
  async companies(): Promise<{ ok: boolean; items: ExplorerCompany[]; error?: string }> {
    try {
      const r: any = await api.get('/documents/explorer/companies', { all: true });
      return { ok: true, items: r?.items || [] };
    } catch (e: any) {
      return { ok: false, items: [], error: errText(e?.response?.data) || `Could not load companies (HTTP ${e?.response?.status ?? '?'}).` };
    }
  },
  async search(q: string, needsReview: boolean): Promise<{ ok: boolean; items: ExplorerFile[]; complete: boolean; error?: string }> {
    try {
      const r: any = await api.get('/documents/explorer/search', { q, needs_review: needsReview || undefined });
      return { ok: true, items: (r?.items || []).map((x: any) => toFile(x)), complete: r?.complete !== false };
    } catch (e: any) {
      return { ok: false, items: [], complete: true, error: errText(e?.response?.data) || `Search failed (HTTP ${e?.response?.status ?? '?'}).` };
    }
  },
  /** A company's files, each with where the register says it is, and the company's deals
   *  (the folders under Evam Workings). */
  async files(entityId: string): Promise<{ ok: boolean; items: ExplorerFile[]; products: ProductRef[]; error?: string }> {
    try {
      const [rows, placed] = await Promise.all([
        listAll(`/entities/${entityId}/documents`, { key: 'documents' }),
        api.get<{ products: ProductRef[]; places: Record<string, Place> }>(`/entities/${entityId}/documents/places`).catch(() => null),
      ]);
      return { ok: true, products: placed?.products || [],
        items: rows.filter((r: any) => !DEAD_STATUS.has(String(r.status))).map((r: any) => toFile(r, placed?.places?.[r.id])) };
    } catch (e: any) {
      return { ok: false, items: [], products: [], error: errText(e?.response?.data) || `Could not load the files (HTTP ${e?.response?.status ?? '?'}).` };
    }
  },
  /** The file's bytes as a page-local URL, for an inline preview (revoke it when done). */
  preview: (file: ExplorerFile) => documentsService.preview({ id: file.id, name: file.entry.name, type: file.entry.type }),
};

/* ------------------------------------------------------------------ duplicates (release 401)
 * Tools → Review queue → Duplicates. The register keeps one copy of each document by
 * CONTENT: exact copies (same cells / text, any bytes) are folded into the best one on
 * their own and can be put back; a file whose content differs is never a duplicate. Only
 * same-name scans whose numbers could not be read wait for a person. */
export interface DupDoc {
  id: string; title: string; filename?: string | null; section?: string | null; row?: string | null;
  status: string; size?: number | null; at?: string | null; by?: string | null; sources: string[];
  repaired?: string | null; content_type?: string | null; alike?: number | null; similar?: number | null; modified?: string | null;
  folded?: { of: string; was?: string; by?: string; how?: string; at?: string };
  kept?: DupDoc | null;
}
export interface DupGroup { kind: 'scan' | 'version'; suggested_keep: string; documents: DupDoc[] }
export interface DupCompany { entity_id: string; code: string; name: string; folded: number; to_check: number }

const dupErr = (e: any, what: string) =>
  errText(e?.response?.data) || `${what} (HTTP ${e?.response?.status ?? 'no response'}).`;

export const duplicatesService = {
  async overview(): Promise<{ ok: boolean; items: DupCompany[]; stillReading: number; error?: string }> {
    try {
      // Longer than the usual 15 s: right after an upgrade the register is busy reading
      // every file again, and a list that gives up reads as "no duplicates".
      const { default: axiosClient } = await import('../api/axiosClient');
      const r: any = (await axiosClient.get('/documents/duplicates/overview', { timeout: 90_000 })).data;
      return { ok: true, items: r?.items || [], stillReading: Number(r?.still_reading || 0) };
    } catch (e: any) {
      return { ok: false, items: [], stillReading: 0, error: dupErr(e, 'Could not load duplicates') };
    }
  },
  async company(entityId: string): Promise<{ ok: boolean; folded: DupDoc[]; check: DupGroup[]; stillReading: number; error?: string }> {
    try {
      const { default: axiosClient } = await import('../api/axiosClient');
      const r: any = (await axiosClient.get(`/documents/duplicates/company/${entityId}`, { timeout: 90_000 })).data;
      return { ok: true, folded: r?.folded || [], check: r?.check || [], stillReading: Number(r?.still_reading || 0) };
    } catch (e: any) {
      return { ok: false, folded: [], check: [], stillReading: 0, error: dupErr(e, 'Could not load this company') };
    }
  },
  async check(entityId: string): Promise<{ ok: boolean; read?: number; folded?: number; stillReading?: number; error?: string }> {
    try {
      const { default: axiosClient } = await import('../api/axiosClient');
      const res = await axiosClient.post('/documents/duplicates/check', null, { params: { entity_id: entityId }, timeout: 300_000 });
      const r: any = res.data;
      return { ok: true, read: Number(r?.read || 0), folded: Number(r?.folded || 0), stillReading: Number(r?.still_reading || 0) };
    } catch (e: any) {
      return { ok: false, error: dupErr(e, 'The check did not finish') };
    }
  },
  async keep(keep: string, remove: string[]): Promise<{ ok: boolean; error?: string }> {
    try { await api.post('/documents/duplicates/keep', { keep, remove }); return { ok: true }; }
    catch (e: any) { return { ok: false, error: dupErr(e, 'Could not remove the copies') }; }
  },
  async notSame(ids: string[]): Promise<{ ok: boolean; error?: string }> {
    try { await api.post('/documents/duplicates/not-same', { ids }); return { ok: true }; }
    catch (e: any) { return { ok: false, error: dupErr(e, 'Could not save that') }; }
  },
  async unfold(id: string): Promise<{ ok: boolean; error?: string }> {
    try { await api.post(`/documents/${id}/unfold`, {}); return { ok: true }; }
    catch (e: any) { return { ok: false, error: dupErr(e, 'Could not put it back') }; }
  },
  /** Open one file in a new tab (to compare two side by side). */
  async open(d: DupDoc): Promise<{ ok: boolean; error?: string }> {
    const tab = window.open('', '_blank');
    try {
      const { default: axiosClient } = await import('../api/axiosClient');
      const res = await axiosClient.get(`/documents/${d.id}/content`, { responseType: 'blob', timeout: 120_000 });
      let blob = res.data as Blob;
      const name = d.filename || d.title || 'document';
      if (/\.pdf$/i.test(name) && !blob.type.includes('pdf')) blob = new Blob([blob], { type: 'application/pdf' });
      const url = URL.createObjectURL(blob);
      const viewable = blob.type.includes('pdf') || blob.type.startsWith('image/') || blob.type.startsWith('text/');
      if (tab && viewable) { tab.location.href = url; } else {
        tab?.close();
        const a = document.createElement('a'); a.href = url; a.download = name;
        document.body.appendChild(a); a.click(); a.remove();
      }
      setTimeout(() => URL.revokeObjectURL(url), 120_000);
      return { ok: true };
    } catch (e: any) {
      tab?.close();
      return { ok: false, error: dupErr(e, 'The file could not be opened') };
    }
  },
};

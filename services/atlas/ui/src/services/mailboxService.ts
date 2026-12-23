import axios from 'axios';
import { PULSE_URL, TENANT } from '../api/axiosClient';
import { authHeaders } from '../auth/session';
import { errText } from '../api/http';
import { attach401Recovery } from '../auth/refresh';

/* The mailbox reader (PULSE, /pulse/v1/mail/*): a person's own connection, the
   review queue of conversations the reader could not place, and the Admin's
   coverage view. Every call answers the same {ok, data | error} shape so the
   dialogs can show the SERVER's words when something is refused. */

const mail = axios.create({ baseURL: `${PULSE_URL}/v1/mail`, timeout: 60_000 });
mail.interceptors.request.use((c) => {
  c.headers = { ...(c.headers || {}), 'X-Tenant': TENANT, ...authHeaders() } as any;
  return c;
});
attach401Recovery(mail);

export type MailboxState = 'connected' | 'backfill' | 'reconnect';

export interface MailboxStatus {
  email: string;
  connected: boolean;
  configured: boolean;      // Google client id + secret present on the server
  enabled?: boolean;
  engine?: string;
  client_id?: string;
  name?: string;
  status?: MailboxState;
  auth?: 'workspace' | null;  // read through Google Workspace, chosen by an admin
  enrolled_by?: string;
  enrolled_at?: number;
  error?: string | null;
  since?: string | null;
  connected_at?: number;
  last_run?: number | null;
  last_ok?: number | null;
  reading?: boolean;
  schedule?: string;          // "every 4 hours", "daily at 09:00 (IST)"
  next_run?: number | null;
  backfill?: { done: boolean; pages: number; threads: number };
  counts?: { seen: number; filed: number; queued: number; errors: number; skipped: Record<string, number>;
    documents?: Record<string, number> };
  last_pass?: { seen: number; filed: number; queued: number; errors: number; note?: string; skipped: Record<string, number>;
    documents?: Record<string, number> };
  att_backfill?: { done: boolean; threads: number };
  last_error?: { at: number; thread: string | null; error: string } | null;
}

export interface QueueItem {
  key: string;
  mailbox: string;
  subject: string;
  first_at: string;
  last_at: string;
  messages: number;
  parties: { email: string; name: string }[];
  excerpt: string;
  suggested: { entity_id: string; name: string; confidence: number; how: string } | null;
  queued_at: number;
  kind?: 'email' | 'meeting';
  files?: number;
  /** "low": shown under Probably not needed (a lender's mail naming no client, a one-line note). */
  priority?: 'normal' | 'low';
  why_low?: string | null;
  rescued_by?: string;
  /** Companies the subject writes out that PRISM does not have ("Dexler Energy Private Limited"). */
  named?: string[];
  /** PRISM's companies named in the text, when it names more than one (a list of cases). */
  several?: string[];
}

/** A conversation the reader left out (kept 30 days): subject, sender and why. */
export interface LeftOutItem {
  key: string; mailbox: string; mailboxes: string[]; thread_id: string; subject: string;
  from: string; from_name?: string; reason: string; parties: string[]; messages: number;
  last_at: string; at: number;
}

/** A conversation the reader filed by itself, for spot-checks. */
export interface FiledItem {
  key: string; entity_id: string; entity_name?: string; subject?: string | null; kind: string;
  matched_on?: string; filed_at?: number; last_at?: string | null; messages?: number;
  mailboxes: string[]; signal?: string | null; interaction_ids: string[];
}

export interface Coverage {
  items: MailboxStatus[];
  enabled: boolean;
  configured: boolean;
  engine: string;
  store_ok: boolean;
  store_error: string;
  queue: number;
}

type Result<T> = Promise<{ ok: boolean; error?: string; data?: T }>;

async function call<T>(fn: () => Promise<{ data: T }>): Result<T> {
  try {
    const r = await fn();
    return { ok: true, data: r.data };
  } catch (e: any) {
    const d = e?.response?.data;
    const msg = (d && (d.message || errText(d))) || e?.message || 'PULSE did not answer.';
    return { ok: false, error: msg };
  }
}

export const mailboxService = {
  me: () => call<MailboxStatus>(() => mail.get('/me')),
  connect: (code: string, sinceMonths: number, name: string) =>
    call<MailboxStatus>(() => mail.post('/connect', { code, since_months: sinceMonths, name })),
  disconnect: () => call<{ ok: boolean; disconnected: boolean }>(() => mail.post('/disconnect')),
  readNow: () => call<{ ok: boolean; started: boolean }>(() => mail.post('/read-now')),
  queue: () => call<{ items: QueueItem[]; total: number }>(() => mail.get('/queue')),
  attach: (key: string, entityId: string, addDomain: boolean) =>
    call<{ ok: boolean; interaction_id: string; subject_type: string }>(
      () => mail.post('/queue/attach', { key, entity_id: entityId, add_domain: addDomain })),
  ignore: (key: string) => call<{ ok: boolean; ignored: boolean }>(() => mail.post('/queue/ignore', { key })),
  leftOut: () => call<{ items: LeftOutItem[]; total: number; by_reason: Record<string, number> }>(() => mail.get('/left-out')),
  rescue: (key: string) => call<{ ok: boolean }>(() => mail.post('/left-out/rescue', { key })),
  filed: (days = 30) => call<{ items: FiledItem[]; total: number }>(() => mail.get('/filed', { params: { days } })),
  markLender: (domain: string) => call<{ ok: boolean; moved: number }>(() => mail.post('/queue/lender-domain', { domain })),
  ignoreDomain: (domain: string) => call<{ ok: boolean; dequeued: number }>(() => mail.post('/queue/ignore-domain', { domain })),
  ignoredDomains: () => call<{ built_in: string[]; chosen: { domain: string; by?: string; at?: number }[] }>(
    () => mail.get('/ignored-domains')),
  unignoreDomain: (domain: string) => call<{ ok: boolean; removed: boolean }>(() => mail.post('/ignored-domains/remove', { domain })),
  coverage: () => call<Coverage>(() => mail.get('/coverage')),
  fetchList: () => call<{ items: FetchItem[]; total: number }>(() => mail.get('/fetch-list')),
  dismissFetch: (key: string) => call<{ ok: boolean }>(() => mail.post('/fetch-list/dismiss', { key })),
};

/** A document a filed conversation links to that PRISM could not open. */
export interface FetchItem {
  key: string;
  url: string;
  service: string;           // "Google Drive", "SharePoint", "Zoho WorkDrive", …
  reason: string;
  entity_id: string;
  entity_name: string;
  mailbox: string;
  who?: string | null;       // who sent the link — who can provide the file
  subject?: string | null;
  date?: string | null;
  first_seen: number;
  last_try?: number;
  tries?: number;
}

/* The Drive reader (PULSE, /pulse/v1/drive/*): a person's own Drive connection and the
   folder that holds one folder per customer; the queue of customer folders whose
   company the reader could not tell. */
const drive = axios.create({ baseURL: `${PULSE_URL}/v1/drive`, timeout: 60_000 });
drive.interceptors.request.use((c) => {
  c.headers = { ...(c.headers || {}), 'X-Tenant': TENANT, ...authHeaders() } as any;
  return c;
});
attach401Recovery(drive);

export const DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.readonly';

export interface DriveStatus {
  email: string;
  connected: boolean;
  configured: boolean;
  enabled?: boolean;
  client_id?: string;
  picker?: boolean;          // Google's folder picker is set up on the server
  status?: 'connected' | 'reconnect';
  auth?: 'workspace' | null;
  enrolled_by?: string;
  error?: string | null;
  root?: { id: string; name: string; link?: string | null; drive_id?: string | null };
  roots?: { id: string; name: string; link?: string | null; drive_id?: string | null }[];
  connected_at?: number;
  last_run?: number | null;
  last_ok?: number | null;
  reading?: boolean;
  schedule?: string;
  next_run?: number | null;
  waiting?: number;
  folders?: { seen: number; mapped: number; waiting: number };
  counts?: { files: number; errors: number; documents: Record<string, number>; skipped: Record<string, number> };
  last_pass?: { files: number; errors: number; note?: string; documents: Record<string, number> };
}

export interface DriveFolder {
  folder_id: string;
  kind?: 'folder' | 'file';   // a file outside any company folder ("Credit Notes / MFT.docx")
  /** "group": inside one group's folder (decide together); "container"/"root": inside a
   *  folder of many companies (Own Book, Syndication) — each is its own company. */
  under?: 'group' | 'container' | 'root';
  /** Own Book (Evam lends: a lending deal) or Syndication (a platform deal), from the folder above. */
  book?: 'own_book' | 'syndication' | null;
  name: string;
  owner: string;
  path?: string;
  link?: string | null;
  queued_at: number;
  suggested: { entity_id: string; name: string; confidence: number; how: string } | null;
}

export const driveService = {
  me: () => call<DriveStatus>(() => drive.get('/me')),
  connect: (code: string, folder: string, name: string, folders: string[] = []) =>
    call<DriveStatus>(() => drive.post('/connect', { code, folder, name, folders })),
  pickerToken: () => call<{ ok: boolean; access_token: string; key: string; app_id?: string }>(
    () => drive.get('/picker-token')),
  addFolders: (folders: string[]) => call<DriveStatus & { added?: number }>(
    () => drive.post('/folders/add', { folders })),
  setFolder: (folder: string) => call<DriveStatus>(() => drive.post('/folder', { folder })),
  addFolder: (folder: string) => call<DriveStatus>(() => drive.post('/folders/add', { folder })),
  removeFolder: (id: string) => call<DriveStatus>(() => drive.post('/folders/remove', { id })),
  disconnect: () => call<{ ok: boolean; disconnected: boolean }>(() => drive.post('/disconnect')),
  readNow: () => call<{ ok: boolean; started: boolean }>(() => drive.post('/read-now')),
  queue: () => call<{ items: DriveFolder[]; total: number }>(() => drive.get('/queue')),
  map: (folderId: string, entityId: string) =>
    call<{ ok: boolean }>(() => drive.post('/queue/map', { folder_id: folderId, entity_id: entityId })),
  ignore: (folderId: string) => call<{ ok: boolean; ignored: boolean }>(() => drive.post('/queue/ignore', { folder_id: folderId })),
};

/** "new 4 · already on file 2 · new version 1" — what the Register made of found files. */
export function docSummary(d?: Record<string, number>): string {
  if (!d) return '';
  const label: Record<string, string> = { new: 'filed', duplicate: 'already on file', version: 'new version',
    seen: 'unchanged', 'left out': 'left out', 'to fetch': 'could not be opened', failed: 'failed' };
  return ['new', 'version', 'duplicate', 'seen', 'left out', 'to fetch', 'failed']
    .filter((k) => d[k]).map((k) => `${label[k]} ${d[k]}`).join(' · ');
}

export const when = (t?: number | null) => (t ? new Date(t * 1000).toLocaleString('en-IN', {
  day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—');

/* Documents PRISM placed on file without review (PULSE /v1/placed): to spot-check,
   accept, or move — a move also teaches PRISM where that kind of file goes. */
const placed = axios.create({ baseURL: `${PULSE_URL}/v1/placed`, timeout: 60_000 });
placed.interceptors.request.use((c) => {
  c.headers = { ...(c.headers || {}), 'X-Tenant': TENANT, ...authHeaders() } as any;
  return c;
});
attach401Recovery(placed);

export interface PlacedItem {
  id: string; entity_id?: string | null; company?: string | null; section: string; row?: string | null;
  name: string; kind?: string | null; account?: string | null; placed_by?: string | null; what?: string | null;
  period?: { from: string; to: string } | null; at?: string | null;
}

export const placedService = {
  list: (days = 30) => call<{ items: PlacedItem[]; total: number; lessons: number }>(() => placed.get('', { params: { days } })),
  move: (id: string, section: string, row: string | null, name: string) =>
    call<{ ok: boolean; moved: number; learnt: string | null }>(() => placed.post('/move', { id, section, row, name })),
};

/* Google Workspace (PULSE, /pulse/v1/workspace/*): an admin chooses whose mailbox and
   Drive are read, through domain-wide delegation — no one connects anything.
   Admin / Management only (gateway: edit_employee; PULSE checks the roles too). */
const ws = axios.create({ baseURL: `${PULSE_URL}/v1/workspace`, timeout: 120_000 });
ws.interceptors.request.use((c) => {
  c.headers = { ...(c.headers || {}), 'X-Tenant': TENANT, ...authHeaders() } as any;
  return c;
});
attach401Recovery(ws);

export interface WorkspacePerson { email: string; mail?: MailboxStatus; drive?: DriveStatus }

export interface WorkspaceStatus {
  configured: boolean;
  error?: string | null;
  client_id?: string | null;
  client_email?: string | null;
  project_id?: string | null;
  scopes: string[];
  scopes_csv: string;
  domains: string[];
  mail_enabled: boolean;
  drive_enabled: boolean;
  engine: string;
  schedule?: ReadingSchedule | null;
  schedule_text?: string;
  every_hours?: number[];
  people: WorkspacePerson[];
}

export type ReadingSchedule = { mode: 'every'; hours: number } | { mode: 'daily'; times: string[]; tz?: string };

export interface WorkspaceCheck { email: string; gmail: { ok: boolean; message?: string }; drive: { ok: boolean; message?: string } }

export const workspaceService = {
  status: () => call<WorkspaceStatus>(() => ws.get('')),
  check: (email: string) => call<WorkspaceCheck>(() => ws.post('/check', { email })),
  readMail: (emails: string[], sinceMonths: number, names: Record<string, string>) =>
    call<{ ok: boolean; results: { email: string; ok: boolean; message?: string; status?: string }[] }>(
      () => ws.post('/mail', { emails, since_months: sinceMonths, names })),
  stopMail: (email: string) => call<{ ok: boolean; stopped: boolean }>(() => ws.post('/mail/remove', { email })),
  readDrive: (email: string, folders: string[], name: string, only = false) =>
    call<DriveStatus>(() => ws.post('/drive', { email, folders, name, only })),
  removeDriveFolder: (email: string, id: string) =>
    call<DriveStatus>(() => ws.post('/drive/remove-folder', { email, id })),
  stopDrive: (email: string) => call<{ ok: boolean; stopped: boolean }>(() => ws.post('/drive/remove', { email })),
  readNow: (email: string) => call<{ ok: boolean; started: string[] }>(() => ws.post('/read-now', { email })),
  setSchedule: (s: ReadingSchedule | { mode: 'default' }) =>
    call<{ ok: boolean; schedule: ReadingSchedule | null; schedule_text: string }>(() => ws.post('/schedule', s)),
};

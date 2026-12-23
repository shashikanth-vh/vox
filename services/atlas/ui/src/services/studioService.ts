// Studio — the Admin's chat bench over Sarvam's APIs (orchestrator /v1/studio/*).
//
// Everything goes through the gateway like every other call. The chat answer is
// STREAMED (JSON lines: start · reasoning · text · usage · notice · error · done), so it
// uses fetch rather than axios, which cannot hand over a body while it is still arriving.
// Conversations are kept in this browser only (localStorage, per signed-in Admin); the
// server keeps nothing but the usage ledger.

import { useEffect, useState } from 'react';
import orchestratorClient, { orchestrator } from '../api/orchestratorClient';
import { ORCHESTRATOR_URL } from '../api/axiosClient';
import { authHeaders, getSession } from '../auth/session';
import { refreshIdToken } from '../auth/refresh';
import { errText as problemText } from '../api/http';

export interface StudioModel {
  id: string; label: string; family: 'GLM' | 'Sarvam' | 'DeepSeek' | 'Kimi'; images: boolean;
  efforts: string[]; default_effort: string; context: number; max_tokens: number; note: string;
  /** Sarvam enables beta models per API key on request. */
  beta: boolean;
  /** Whether Sarvam lets this key call it: false = not yet; null = Sarvam's list unread. */
  available: boolean | null;
  access_note: string;
}

export interface UsageBucket {
  calls: number; failed: number; prompt_tokens: number; completion_tokens: number;
  reasoning_tokens: number; total_tokens: number; characters: number;
  audio_seconds: number; pages: number; seconds: number;
  by_model?: Record<string, UsageBucket>;
}

export interface UsageRow {
  at: string; who: string; api: string; model: string; ok: boolean; seconds: number;
  prompt_tokens: number; completion_tokens: number; reasoning_tokens: number;
  total_tokens: number; characters: number; audio_seconds: number; pages: number; error: string;
}

export interface StudioUsage {
  since: string; you: UsageBucket; everyone: UsageBucket;
  /** Kept on the server (survives restarts) — and why not, when it could not be. */
  kept?: boolean; write_error?: string;
  people: { who: string; calls: number; total_tokens: number; characters: number;
    audio_seconds: number }[];
  recent: UsageRow[];
}

export interface StudioConfig {
  enabled: boolean; sarvam_configured: boolean; documents: 'docrag' | 'basic';
  /** Chats kept on the server with versions; false = this browser only. */
  chats_on_server?: boolean;
  models: StudioModel[]; languages: { code: string; name: string }[];
  mayura_languages: string[]; translate_models: string[]; translate_modes: string[];
  /** What each API takes (the rest of `languages` are refused, or a Sarvam beta for TTS). */
  transliterate_languages: string[]; tts_languages: string[];
  stt_languages: Record<string, string[]>;
  tts_model: string; tts_speakers: string[]; stt_models: Record<'transcribe' | 'translate', string[]>;
  limits: { file_mb: number; file_chars: number; clip_seconds: number; cam_file_mb?: number };
  usage: StudioUsage;
}

/** Tokens one answer spent, as Sarvam reported them (`reported: false` = it did not). */
export interface TurnUsage {
  reported: boolean; prompt_tokens?: number; completion_tokens?: number;
  reasoning_tokens?: number; cached_tokens?: number; total_tokens?: number;
  seconds: number; finish: string;
}

export interface Attachment {
  name: string; chars: number; text: string; truncated: boolean; via: string[];
  pages: number | null; warnings: string[]; skipped: { file: string; reason: string }[];
  /** A picture, sent as itself to a model that reads images. */
  image?: string;
}

export interface ChatTurn {
  role: 'user' | 'assistant';
  content: string;
  reasoning?: string;
  attachments?: Attachment[];
  model?: string;
  effort?: string;
  usage?: TurnUsage;
  error?: string;
  notice?: string;
  at: string;
  /** A comparison: the same message answered by several models, one answer each. */
  answers?: ChatTurn[];
}

export interface Conversation {
  id: string; title: string; model: string; effort: string; system: string;
  turns: ChatTurn[]; updated: string;
  /** Listed from the server, its turns not fetched yet (they load when it is opened). */
  stub?: boolean;
  /** Set on a comparison chat: the models each message goes to. */
  compare?: string[];
}

/** The models offered on screen: only those Sarvam lets this key call. A beta model
 * without access is left out, not shown greyed (null = Sarvam's list unread: offered). */
export const usableModels = (c: StudioConfig): StudioModel[] =>
  c.models.filter((m) => m.available !== false);

/** An effort as the menu says it: "none" turns thinking off. */
export const effortLabel = (x: string): string => (x === 'none' ? 'off (no thinking)' : x);

/** The effort a model runs at in a comparison: the chosen one where it offers it,
 * else its own default (one shared setting cannot fit every model's list). */
export const effortFor = (m: StudioModel | undefined, chosen: string): string =>
  (m && chosen && m.efforts.includes(chosen) ? chosen : m?.default_effort || '');

/** What a model said in an assistant turn: its own answer in a comparison, else the
 * turn's text. A model that did not answer a turn (stopped, failed, added later) is told
 * so, keeping the conversation's turns in step rather than two user turns in a row. */
export function answerFor(t: ChatTurn, model: string): string {
  if (!t.answers) return t.content;
  const a = t.answers.find((x) => x.model === model);
  return a?.content || '(You gave no answer to that message.)';
}

/** The server's words for a failure — with the field a 422 names ("max_tokens: Input
 * should be greater than or equal to 16"), not just "One or more fields are invalid". */
export const errText = (e: any): string =>
  problemText(e?.response?.data) || e?.message || String(e);

// ---------------------------------------------------------------------------
// Availability — the nav shows Studio only to an Admin on a deployment that runs it.
// ---------------------------------------------------------------------------
let probe: Promise<StudioConfig | null> | null = null;
let probedFor = '';

export function loadConfig(force = false): Promise<StudioConfig | null> {
  const who = getSession()?.email || '';
  if (!probe || force || probedFor !== who) {
    probedFor = who;
    // A failed check is never kept: one 502 while the stack restarts must not hide
    // Studio for the rest of the session — the next look asks again.
    probe = ORCHESTRATOR_URL
      ? orchestrator.get<StudioConfig>('/v1/studio/config').catch(() => {
        probe = null;
        return null;
      })
      : Promise.resolve(null);
  }
  return probe;
}

/** True once the orchestrator has confirmed Studio for this Admin; false otherwise. */
export function useStudioAvailable(isAdmin: boolean): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    let live = true;
    if (!isAdmin) { setOn(false); return; }
    void loadConfig().then((c) => { if (live) setOn(!!c?.enabled); });
    return () => { live = false; };
  }, [isAdmin]);
  return on;
}

// ---------------------------------------------------------------------------
// The streamed chat
// ---------------------------------------------------------------------------
export type ChatEvent =
  | { type: 'start'; model: string; effort: string; max_tokens: number }
  | { type: 'reasoning'; text: string }
  | { type: 'text'; text: string }
  | ({ type: 'usage' } & TurnUsage)
  | { type: 'notice'; message: string }
  | { type: 'error'; message: string }
  | { type: 'done'; finish: string };

export interface ChatRequest {
  model: string;
  /** How the usage ledger counts the call. */
  purpose?: 'chat' | 'prompt';
  messages: { role: 'user' | 'assistant'; content: string; images?: string[] }[];
  system?: string;
  reasoning_effort?: string;
  temperature?: number | null;
  max_tokens?: number | null;
}

async function post(path: string, body: unknown, signal?: AbortSignal): Promise<Response> {
  const send = () => fetch(`${ORCHESTRATOR_URL}${path}`, {
    method: 'POST', signal, body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
  });
  let r = await send();
  // Same recovery the axios clients get: one silent re-mint on an expired token.
  if (r.status === 401 && getSession()?.idToken && (await refreshIdToken())) r = await send();
  return r;
}

/** Stream one answer; `onEvent` sees every event as it arrives. Abort = Stop. `path` is
 * the chat, or any Studio route that answers the same way (a CAM part's rewrite). */
export async function streamChat(req: unknown, onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal, path = '/v1/studio/chat'): Promise<void> {
  const r = await post(path, req, signal);
  if (!r.ok || !r.body) {
    let detail = `HTTP ${r.status}`;
    try { detail = problemText(await r.json()) || detail; } catch { /* not JSON */ }
    throw new Error(detail);
  }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let nl: number;
    while ((nl = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (line) onEvent(JSON.parse(line) as ChatEvent);
    }
  }
  if (buf.trim()) onEvent(JSON.parse(buf) as ChatEvent);
}

/** Stream one answer into a turn: `patch` applies each piece as it arrives. A stop or a
 * failure is written on the turn, never thrown, so parallel answers settle on their own. */
export async function streamInto(req: unknown, patch: (fn: (t: ChatTurn) => ChatTurn) => void,
  signal?: AbortSignal, path = '/v1/studio/chat'): Promise<void> {
  try {
    await streamChat(req, (ev) => {
      if (ev.type === 'reasoning') patch((t) => ({ ...t, reasoning: (t.reasoning || '') + ev.text }));
      else if (ev.type === 'text') patch((t) => ({ ...t, content: t.content + ev.text }));
      else if (ev.type === 'usage') {
        const { type: _t, ...u } = ev;
        patch((t) => ({ ...t, usage: u }));
      } else if (ev.type === 'notice') {
        patch((t) => ({ ...t, notice: t.notice ? `${t.notice}\n${ev.message}` : ev.message }));
      }
      else if (ev.type === 'error') patch((t) => ({ ...t, error: ev.message }));
    }, signal, path);
  } catch (e: any) {
    patch((t) => ({ ...t, error: e?.name === 'AbortError'
      ? 'Stopped. Tokens for a stopped answer are not reported.' : errText(e) }));
  }
}

// ---------------------------------------------------------------------------
// Files, language and speech
// ---------------------------------------------------------------------------
export function fileToBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result).split(',', 2)[1] || '');
    fr.onerror = () => reject(fr.error);
    fr.readAsDataURL(file);
  });
}

export function fileToDataUrl(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result));
    fr.onerror = () => reject(fr.error);
    fr.readAsDataURL(file);
  });
}

const LONG = { timeoutMs: 620_000 };

export interface PromptSection {
  title: string; heading: string; final: boolean; words: [number, number] | null;
  spec: string; instruction: string;
}
export interface PromptView {
  title: string; system: string; rules: string; phases: Record<string, string>; qa: string;
  sections: PromptSection[];
}
export interface PromptLibrary {
  cam_system: string; ask_system: string;
  stages: { id: string; title: string; what: string; template: string }[];
  irg: PromptView;
}

export const studio = {
  usage: () => orchestrator.get<StudioUsage>('/v1/studio/usage'),
  prompts: () => orchestrator.get<PromptLibrary>('/v1/studio/prompts'),
  masterPrompt: (b: { doc_id?: string; text?: string; title?: string }) =>
    orchestrator.post<PromptView>('/v1/studio/prompts/master', b),
  readFile: async (file: File): Promise<Attachment> => {
    const body = await orchestrator.post<Omit<Attachment, 'image'> & { is_image: boolean }>(
      '/v1/studio/files',
      { name: file.name, content_type: file.type, data_b64: await fileToBase64(file) }, LONG);
    const out: Attachment = { ...body };
    if (body.is_image) out.image = await fileToDataUrl(file);
    return out;
  },
  translate: (b: { input: string; source_language_code: string; target_language_code: string;
    model: string; mode?: string }) =>
    orchestrator.post<{ translated_text: string; source_language_code: string; pieces: number;
      characters: number }>('/v1/studio/translate', b, LONG),
  transliterate: (b: { input: string; source_language_code: string; target_language_code: string }) =>
    orchestrator.post<{ transliterated_text: string; characters: number }>(
      '/v1/studio/transliterate', b, LONG),
  detect: (input: string) =>
    orchestrator.post<{ language_code: string; language: string; script_code: string;
      note: string }>('/v1/studio/detect-language', { input }),
  speak: (b: { text: string; target_language_code: string; speaker?: string; pace?: number }) =>
    orchestrator.post<{ audios: string[]; characters: number; audio_seconds: number;
      speaker: string }>('/v1/studio/speak', b, LONG),
  transcribe: (b: { clips_b64: string[]; mode: 'transcribe' | 'translate'; model?: string;
    language_code?: string }) =>
    orchestrator.post<{ transcript: string; language_code: string; language: string;
      clips: number; audio_seconds: number; model: string }>('/v1/studio/transcribe', b, LONG),
};

// ---------------------------------------------------------------------------
// CAM: one zip of a borrower's papers (zips inside it opened too) → a CAM written by the
// credit team's master prompt with the CAM's own staged pipeline. Held in the
// orchestrator's memory only, for a few hours; nothing is filed to the Register.
// ---------------------------------------------------------------------------
export interface CamPackDoc {
  key: string; name: string; chars: number; pages: number | null; via: string;
  doc_type: string; warnings: string[];
  /** Changed by the Admin (what was read is kept for a reset). */
  edited: boolean;
  /** Left out of the CAM by the Admin. */
  excluded: boolean;
}
/** One document with its text, as the CAM will read it. */
export interface CamDocFull extends CamPackDoc { text: string }
export interface CamPack {
  id: string; status: 'reading' | 'ready' | 'failed'; stage: string; done: number;
  total: number; files: string[]; created: number; error: string;
  documents: CamPackDoc[]; skipped: { file: string; reason: string }[];
  /** Documents the CAM will be written from, and how many of them were edited. */
  included: number; edited: number;
  chars: number; pages: number;
}
export interface CamJob {
  id: string; status: 'running' | 'done' | 'failed' | 'stopped'; stage: string; done: number;
  total: number; engine: string; harness: string; sections: number; documents: number;
  left_out?: number; edited?: number;
  /** The model that wrote it, and the comparison it belongs to (several models at once). */
  model_label?: string; group?: string; created?: number; finished?: number;
  /** The groundwork (fact sheets, dataset, public checks) done once for every model. */
  groundwork_by?: string;
  groundwork?: { engine: string; usage: { calls?: number; input_tokens?: number;
    output_tokens?: number } };
  /** Kept on the server: this CAM's newest version, and how many are kept. */
  version?: number; versions?: number; save_error?: string;
  /** Parts rewritten and kept, oldest first. */
  changes?: { at: string; heading: string; by: string; suggestion: string }[];
  title: string; error?: string; draft_md?: string; workpaper_md?: string; calls?: number;
  notes?: { document?: string; note?: string; reason?: string }[];
  usage?: { llm?: { calls?: number; input_tokens?: number; output_tokens?: number;
    by_stage?: Record<string, { calls: number }>; last_stage?: string; last_at?: number;
    last_finish?: string } };
  /** Server time of this view, and when the current step began (both epoch seconds). */
  now?: number; stage_at?: number;
}

const UPLOAD = { timeoutMs: 300_000 };

const STEP: Record<string, string> = {
  digest: 'reading the documents', dataset: 'building the financial dataset',
  dataset_fix: 'correcting the financial dataset', public_checks: 'public checks',
  section: 'writing a section', sub: 'writing a section', outline: 'planning a part',
  critic: 'reviewing a part', repair: 'repairing a part', repair_sub: 'repairing a part',
  title: 'writing the title page', final: 'writing the summary',
};

/** What a CAM being written is doing right now, in words — so a long step (a dataset
 * continued past the output cap takes many minutes) is seen to be working. */
export function camActivity(j: CamJob): string {
  const llm = j.usage?.llm;
  const now = j.now || Date.now() / 1000;
  if (!llm?.last_stage) {
    return j.stage_at ? `waiting for the first answer · ${Math.round(now - j.stage_at)}s` : '';
  }
  const ago = Math.max(0, Math.round(now - (llm.last_at || now)));
  const step = STEP[llm.last_stage] || llm.last_stage.replace(/_/g, ' ');
  const n = llm.by_stage?.[llm.last_stage]?.calls || 0;
  return `working: ${step} · ${n} call${n === 1 ? '' : 's'} in this step · last answer ${
    ago < 60 ? `${ago}s` : `${Math.floor(ago / 60)}m ${ago % 60}s`} ago`
    + (llm.last_finish === 'length' ? ' (it hit the output limit — continuing)' : '');
}

export const camStudio = {
  newPack: async (file: File) => orchestrator.post<CamPack>('/v1/studio/cam/packs',
    { name: file.name, content_type: file.type, data_b64: await fileToBase64(file) }, UPLOAD),
  addFile: async (id: string, file: File) => orchestrator.post<CamPack>(
    `/v1/studio/cam/packs/${id}/files`,
    { name: file.name, content_type: file.type, data_b64: await fileToBase64(file) }, UPLOAD),
  pack: (id: string) => orchestrator.get<CamPack>(`/v1/studio/cam/packs/${id}`),
  drop: (id: string) => orchestratorClient.delete(`/v1/studio/cam/packs/${id}`),
  /** One CAM (no model, or one) — or, with several models, one full CAM each. */
  draft: (id: string, b: { prompt_doc_id?: string; prompt_text?: string; instruction?: string;
    title?: string; models?: string[]; reasoning_effort?: string; shared_groundwork?: boolean }) =>
    orchestrator.post<CamJob | { group: string; jobs: CamJob[] }>(
      `/v1/studio/cam/packs/${id}/draft`, b),
  job: (id: string) => orchestrator.get<CamJob>(`/v1/studio/cam/jobs/${id}`),
  stop: (id: string) => orchestrator.post<CamJob>(`/v1/studio/cam/jobs/${id}/stop`, {}),
  doc: (pack: string, key: string) => orchestrator.get<CamDocFull>(
    `/v1/studio/cam/packs/${pack}/documents/${key}`),
  editDoc: (pack: string, key: string, b: { text?: string; excluded?: boolean; reset?: boolean }) =>
    orchestratorClient.put<CamDocFull>(`/v1/studio/cam/packs/${pack}/documents/${key}`, b,
      { timeout: 60_000 }).then((r) => r.data),
  sections: (id: string) => orchestrator.get<{ sections: { index: number; heading: string;
    chars: number; changes: number }[]; rewritable: boolean }>(`/v1/studio/cam/jobs/${id}/sections`),
  /** Path to stream a part's rewrite from (with streamInto). */
  rewritePath: (id: string, index: number) => `/v1/studio/cam/jobs/${id}/sections/${index}/rewrite`,
  keepSection: (id: string, index: number, b: { text: string; model: string; suggestion: string }) =>
    orchestratorClient.put<CamJob>(`/v1/studio/cam/jobs/${id}/sections/${index}`, b,
      { timeout: 60_000 }).then((r) => r.data),
  saved: () => orchestrator.get<{ cams: { id: string; title: string; updated: string;
    version: number; versions: number }[]; on_server: boolean }>('/v1/studio/cam/saved'),
  versions: (id: string) => orchestrator.get<{ versions: { version: number; at: string;
    reason: string; title: string }[] }>(`/v1/studio/cam/jobs/${id}/versions`),
  restore: (id: string, version: number) => orchestrator.post<CamJob>(
    `/v1/studio/cam/jobs/${id}/restore`, { version }),
  dropSaved: (id: string) => orchestratorClient.delete(`/v1/studio/cam/saved/${id}`),
  docx: (markdown: string, title: string) =>
    orchestrator.postBlob('/v1/studio/cam/docx', { markdown, title }, { timeoutMs: 120_000 }),
};

// ---------------------------------------------------------------------------
// Audio: any clip the browser can decode → 16 kHz mono WAV pieces Sarvam's REST API
// takes (≤ 30 s each). Decoding here means a phone's m4a, an mp3 or the recorder's
// webm all arrive as the one format, and the clip lengths are known exactly.
// ---------------------------------------------------------------------------
const RATE = 16000;

function wav(samples: Float32Array): Blob {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buf);
  const w = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, 'RIFF'); v.setUint32(4, 36 + samples.length * 2, true); w(8, 'WAVE');
  w(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, RATE, true); v.setUint32(28, RATE * 2, true); v.setUint16(32, 2, true);
  v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buf], { type: 'audio/wav' });
}

export async function audioToClips(blob: Blob, clipSeconds = 25): Promise<{ clips: string[];
  seconds: number }> {
  const raw = await blob.arrayBuffer();
  const ctx = new AudioContext();
  let decoded: AudioBuffer;
  try {
    decoded = await ctx.decodeAudioData(raw);
  } finally {
    void ctx.close();
  }
  const off = new OfflineAudioContext(1, Math.ceil(decoded.duration * RATE), RATE);
  const src = off.createBufferSource();
  src.buffer = decoded;
  src.connect(off.destination);
  src.start();
  const mono = (await off.startRendering()).getChannelData(0);
  const per = clipSeconds * RATE;
  const clips: string[] = [];
  for (let i = 0; i < mono.length; i += per) {
    clips.push(await fileToBase64(wav(mono.subarray(i, Math.min(i + per, mono.length)))));
  }
  return { clips, seconds: decoded.duration };
}

// ---------------------------------------------------------------------------
// Conversations — this browser only, per signed-in Admin.
// ---------------------------------------------------------------------------
const store = () => `prism.studio.${getSession()?.email || 'anon'}`;

export function loadConversations(): Conversation[] {
  try {
    return JSON.parse(localStorage.getItem(store()) || '[]') as Conversation[];
  } catch {
    return [];
  }
}

/** A conversation as it is kept: pictures are left out (the bulk of a chat, and the model
 * has already seen them); everything else, the files' text included, is kept. */
export const slim = (c: Conversation): Conversation => {
  const { stub: _s, ...rest } = c;
  return { ...rest, turns: c.turns.map((t) => ({
    ...t, attachments: t.attachments?.map((a) => ({ ...a, image: undefined })) })) };
};

export interface ChatHead {
  id: string; title: string; model: string; effort: string; system: string;
  compare?: string[] | null; updated: string; version: number; versions: number; saved_at: string;
}
export interface ChatVersion { version: number; at: string; reason: string; turns: number;
  bytes: number; title: string }

/** Chats on the server, each change a version (orchestrator /v1/studio/conversations). */
export const chats = {
  list: () => orchestrator.get<{ conversations: ChatHead[]; keep_versions: number }>(
    '/v1/studio/conversations'),
  get: (id: string, version?: number) => orchestrator.get<{ version: number; at: string;
    conversation: Conversation }>(`/v1/studio/conversations/${id}`,
    version ? { version } : undefined),
  versions: (id: string) => orchestrator.get<{ versions: ChatVersion[]; keep_versions: number }>(
    `/v1/studio/conversations/${id}/versions`),
  save: (c: Conversation, reason: string) => orchestratorClient.put<{ version: number;
    versions: number; saved: boolean }>(`/v1/studio/conversations/${c.id}`,
    { conversation: slim(c), reason }, { timeout: 60_000 }).then((r) => r.data),
  remove: (id: string) => orchestratorClient.delete(`/v1/studio/conversations/${id}`),
};

/** A server-listed chat as a conversation whose turns load when it is opened. */
export const stubOf = (h: ChatHead): Conversation => ({
  id: h.id, title: h.title || 'Chat', model: h.model, effort: h.effort || '', system: h.system || '',
  turns: [], updated: h.updated || h.saved_at, stub: true,
  ...(h.compare ? { compare: h.compare } : {}),
});

export function saveConversations(list: Conversation[]): string | null {
  // Pictures are the bulk of a conversation; they are not kept between visits, so the
  // history fits the browser's few MB.
  const slim = list.slice(0, 60).map((c) => ({ ...c, turns: c.turns.map((t) => ({
    ...t, attachments: t.attachments?.map((a) => ({ ...a, image: undefined })) })) }));
  try {
    localStorage.setItem(store(), JSON.stringify(slim));
    return null;
  } catch {
    return 'This browser would not keep the conversation history (storage full or blocked).';
  }
}

export const sumUsage = (turns: ChatTurn[]) => turns.flatMap((t) => (t.answers ? t.answers : [t]))
  .reduce((acc, t) => {
  if (t.usage?.reported) {
    acc.prompt += t.usage.prompt_tokens || 0;
    acc.completion += t.usage.completion_tokens || 0;
    acc.reasoning += t.usage.reasoning_tokens || 0;
    acc.total += t.usage.total_tokens || 0;
  } else if (t.role === 'assistant' && t.usage) acc.unreported += 1;
  return acc;
}, { prompt: 0, completion: 0, reasoning: 0, total: 0, unreported: 0 });

export const fmt = (n: number) => n.toLocaleString('en-IN');

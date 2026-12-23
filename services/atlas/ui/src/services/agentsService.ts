// Studio → Agents: the public-record agents (orchestrator /v1/studio/agents/*).
//
// A run happens on the server, in the background: start it, then poll the run until it
// is done. Results are saved in the Register as the signed-in Admin, so the dossier is
// read back from there — it survives a restart, and the CAM reads the same rows.

import { orchestrator } from '../api/orchestratorClient';
import { fileToBase64 } from './studioService';

export type CheckStatus = 'found' | 'not_found' | 'unclear' | 'needs_person'
  | 'not_applicable' | 'failed' | 'queued' | 'running' | 'never_run';

export interface AgentInfo { id: string; label: string; about: string }

export interface CheckInfo {
  id: string; agent: string; title: string; mode: 'web' | 'news' | 'person' | 'review' | 'file';
  source: string; ask: string; updates: string; why_person: string; fee: string;
  state: string; per: string; scope: string; ttl_days: number;
}

export interface Catalogue {
  agents: AgentInfo[]; checks: CheckInfo[];
  search: { configured: boolean; kind: string | null }; model: boolean; news: boolean;
  explore?: { steps: number; pages: number; leads: number }; isolated_fetch?: boolean;
  /** The fetch service carries a headless browser (for pages built by scripts). */
  browser?: boolean;
  governance?: { policy: string; egress_guard?: boolean | null; blocked_hosts: string[];
    run_max_tokens: number; runs_per_hour: number };
}

export interface CheckResult {
  check: string; agent: string; title: string; status: CheckStatus; finding: string;
  source?: string; updates?: string; checked_at?: string; url?: string; quote?: string;
  verified?: boolean; note?: string; portal?: string; why?: string; fee?: string;
  ask?: string; inputs?: { label: string; value: string }[]; searches?: string[];
  queries?: string[]; pages?: { url: string; skipped?: string; fetched_at?: string;
    rendered?: boolean; tier?: string; suspect?: string[]; hidden_chars?: number }[];
  per_name?: { name: string; status: CheckStatus; finding: string; url?: string;
    why?: string; flag?: string; fields?: Record<string, string>; trail?: TrailStep[];
    notes?: AgentNote[] }[];
  flag?: string; fields?: Record<string, string>;
  /** The agent's own steps, when it explored: what it did, why, what came back. */
  trail?: TrailStep[]; notes?: AgentNote[]; rejected?: string[]; explored?: boolean;
  steps?: number; contradictions?: { between: string[]; what: string }[];
  by?: string; read_by?: string; kept?: boolean; saved?: boolean; save_error?: string;
  /** Whether the finding may be relied on as it stands, or a person must confirm it. */
  trust?: Trust; policy?: string; engine?: string;
  from_sector_cache?: boolean; evidence?: { file?: string; sha256?: string };
}

export interface Trust {
  state: 'auto' | 'review' | 'approved' | 'rejected' | 'person'; reasons?: string[];
  tiers?: string[]; reviewed_by?: string; reviewed_at?: string; note?: string;
}

/** A finding saved before the review policy carries no decision: it awaits review. */
export const trustState = (c: CheckResult): Trust['state'] =>
  c.by ? 'person' : c.trust?.state
    || (c.status === 'found' || c.status === 'unclear' ? 'review' : 'auto');

export interface TrailStep {
  step: number; action: string; why?: string; target?: string; result?: string;
}
export interface AgentNote { fact: string; value: string; quote: string; url: string }

export interface Company {
  id: string; name: string; display_name?: string | null; city?: string | null;
  state?: string | null; sector?: string | null;
}

export interface Dossier {
  company: Company & { has_gstin: boolean; has_pan: boolean; people: string[] };
  checks: CheckResult[]; note: string | null; active_run: string | null;
}

export interface RunView {
  run_id: string; entity_id: string; company: string; started_by: string; started_at: string;
  done: boolean; error: string; notified: boolean; counts: Record<string, number>;
  /** What the identity check filled in for this run (the legal name searched under). */
  identity?: string;
  /** Tokens the run's model calls spent, as the provider reported them. */
  usage?: { calls?: number; total_tokens?: number; input_tokens?: number;
    output_tokens?: number };
  checks: CheckResult[];
}

export interface RunInput {
  entity_id: string; agents?: string[]; checks?: string[]; refresh?: boolean;
  brand?: string; website?: string; customers?: string[]; peers?: string[];
}

const LONG = { timeoutMs: 620_000 };

export const agents = {
  catalogue: () => orchestrator.get<Catalogue>('/v1/studio/agents/catalogue'),
  companies: (q: string) =>
    orchestrator.get<{ items: Company[] }>('/v1/studio/agents/companies', { q }),
  dossier: (entityId: string) =>
    orchestrator.get<Dossier>('/v1/studio/agents/dossier', { entity_id: entityId }),
  run: (b: RunInput) => orchestrator.post<RunView>('/v1/studio/agents/runs', b),
  runView: (id: string) => orchestrator.get<RunView>(`/v1/studio/agents/runs/${id}`),
  report: (entityId: string) => orchestrator.get<{ markdown: string;
    counts: Record<string, number>; flags: number; pages: number }>(
    '/v1/studio/agents/report', { entity_id: entityId }),
  reportDocx: (entityId: string) => orchestrator.getBlob('/v1/studio/agents/report',
    { entity_id: entityId, format: 'docx' }),
  review: (checkId: string, b: { entity_id: string; decision: 'approve' | 'reject';
    note?: string }) =>
    orchestrator.post<CheckResult>(`/v1/studio/agents/checks/${checkId}/review`,
      { entity_id: b.entity_id, decision: b.decision, note: b.note || '' }),
  record: async (checkId: string, b: { entity_id: string; status?: string; finding?: string;
    url?: string; file?: File | null }) => {
    const file = b.file ? { name: b.file.name, content_type: b.file.type,
      data_b64: await fileToBase64(b.file) } : undefined;
    return orchestrator.post<CheckResult>(`/v1/studio/agents/checks/${checkId}/record`, {
      entity_id: b.entity_id, status: b.status || '', finding: b.finding || '',
      url: b.url || '', ...(file ? { file } : {}) }, LONG);
  },
};

export const STATUS: Record<CheckStatus, { label: string; color: string }> = {
  found: { label: 'Found', color: '#2E7D4F' },
  not_found: { label: 'Not found', color: '#1F6FA8' },
  unclear: { label: 'Unclear', color: '#C98A1B' },
  needs_person: { label: 'Needs you', color: '#7A4FC4' },
  not_applicable: { label: 'Not applicable', color: '#5F6E76' },
  failed: { label: 'Failed', color: '#B3432B' },
  queued: { label: 'Queued', color: '#5F6E76' },
  running: { label: 'Running…', color: '#0D7377' },
  never_run: { label: 'Not run yet', color: '#9AA6AD' },
};

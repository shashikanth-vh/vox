import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Autocomplete, Box, Button, Chip, CircularProgress, Collapse, Dialog, DialogActions,
  DialogContent, DialogTitle, FormControlLabel, IconButton, LinearProgress, Link, MenuItem,
  Paper, Switch, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography,
} from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import DownloadIcon from '@mui/icons-material/Download';
import CamMarkdown from '../../components/workflow/CamMarkdown';
import { tokens } from '../../theme';
import { errText } from '../../services/studioService';
import {
  type AgentNote, type Catalogue, type CheckResult, type Company, type Dossier, type RunView,
  type TrailStep, STATUS, agents, trustState,
} from '../../services/agentsService';

/**
 * Studio → Agents: four public-record agents for one company on the Register. They read
 * public sources and write each finding to the Register as you; a portal behind a
 * captcha, a login or a fee is handed to you (and lands in your inbox) with the inputs to
 * type — upload what it showed, or type the finding. Any check can be taken over the
 * same way.
 */

const splitNames = (s: string) => s.split(/[,\n;]/).map((x) => x.trim()).filter(Boolean);

/** Only https links are rendered as links; anything else is shown as text. */
function SafeLink({ href, children }: { href?: string; children: React.ReactNode }) {
  if (!href || !href.startsWith('https://')) return <>{children}</>;
  return <Link href={href} target="_blank" rel="noopener noreferrer">{children}</Link>;
}

function StatusChip({ s }: { s: CheckResult['status'] }) {
  const v = STATUS[s] || STATUS.failed;
  return <Chip size="small" label={v.label} sx={{ height: 20, fontSize: 11, fontWeight: 600,
    color: '#fff', bgcolor: v.color }} />;
}

/** The agent's steps, as it took them — what it did, where, why, and what came back. */
function Trail({ steps }: { steps?: TrailStep[] }) {
  if (!steps?.length) return null;
  return (
    <Box sx={{ my: 0.75, pl: 1, borderLeft: `2px solid ${tokens.line}` }}>
      {steps.map((t) => (
        <Typography key={t.step} sx={{ fontSize: 12 }}>
          <b>{t.step}. {t.action}</b>{' '}
          {t.target?.startsWith('https://') ? <SafeLink href={t.target}>{t.target}</SafeLink> : t.target}
          {t.result ? ` → ${t.result}` : ''}
          {t.why && <span style={{ color: tokens.muted }}> — {t.why}</span>}
        </Typography>
      ))}
    </Box>
  );
}

/** What the agent verified: each fact with the passage it quoted and the page it is on. */
function Notes({ notes }: { notes?: AgentNote[] }) {
  if (!notes?.length) return null;
  return (
    <Box sx={{ my: 0.75 }}>
      {notes.map((n, i) => (
        <Typography key={`${n.fact}-${i}`} sx={{ fontSize: 12 }}>
          <b>{n.fact}:</b> {n.value} — <i>“{n.quote}”</i>{' '}
          <SafeLink href={n.url}>source</SafeLink>
        </Typography>
      ))}
    </Box>
  );
}

function Copy({ value }: { value: string }) {
  return (
    <Tooltip title="Copy">
      <IconButton size="small" onClick={() => void navigator.clipboard?.writeText(value)}>
        <ContentCopyIcon sx={{ fontSize: 14 }} />
      </IconButton>
    </Tooltip>
  );
}

function RecordDialog({ check, entityId, onClose, onSaved }: {
  check: CheckResult | null; entityId: string; onClose: () => void; onSaved: () => void;
}) {
  const [status, setStatus] = useState('found');
  const [finding, setFinding] = useState('');
  const [url, setUrl] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setStatus('found'); setFinding(''); setUrl(''); setFile(null); setErr(null); },
    [check]);
  if (!check) return null;
  const save = async () => {
    setBusy(true); setErr(null);
    try {
      // With only a file, the agent reads it (status comes from its reading).
      await agents.record(check.check, { entity_id: entityId, finding, url, file,
        status: finding.trim() ? status : '' });
      onSaved(); onClose();
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog open onClose={busy ? undefined : onClose} fullWidth maxWidth="sm">
      <DialogTitle sx={{ fontSize: 15 }}>Record: {check.title}</DialogTitle>
      <DialogContent>
        {check.ask && <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1.5 }}>
          What to record: {check.ask}</Typography>}
        <Button component="label" variant="outlined" sx={{ mb: 1 }}>
          {file ? file.name : 'Upload what the portal showed (PDF, screenshot, saved page)'}
          <input hidden type="file" accept=".pdf,.png,.jpg,.jpeg,.html,.htm,.txt"
            onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Button>
        <Typography sx={{ fontSize: 11.5, color: tokens.muted, mb: 1.5 }}>
          Upload only, and the agent reads it and quotes it. Or type the finding yourself.
          The file is read, not stored: its fingerprint and an excerpt are kept as evidence.
        </Typography>
        <TextField select label="Result" value={status} onChange={(e) => setStatus(e.target.value)}
          sx={{ mb: 1.5, minWidth: 180 }} disabled={!finding.trim()}>
          <MenuItem value="found">Found</MenuItem>
          <MenuItem value="not_found">Not found</MenuItem>
          <MenuItem value="unclear">Unclear</MenuItem>
        </TextField>
        <TextField label="Finding (optional with an upload)" value={finding} multiline minRows={3}
          fullWidth onChange={(e) => setFinding(e.target.value)} sx={{ mb: 1.5 }}
          inputProps={{ maxLength: 4000 }} />
        <TextField label="Source link (https://, optional)" value={url} fullWidth
          onChange={(e) => setUrl(e.target.value)} inputProps={{ maxLength: 500 }} />
        {err && <Alert severity="error" sx={{ mt: 1.5 }}>{err}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={() => void save()}
          disabled={busy || (!file && !finding.trim())}>
          {busy ? <CircularProgress size={16} /> : 'Save to the Register'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

function CheckCard({ c, onRecord, onReview }: { c: CheckResult;
  onRecord: (c: CheckResult) => void;
  onReview: (c: CheckResult, decision: 'approve' | 'reject') => void }) {
  const claims = c.status === 'found' || c.status === 'unclear';
  const trust = trustState(c);
  const [open, setOpen] = useState(false);
  const waiting = c.status === 'needs_person';
  return (
    <Paper variant="outlined" sx={{ p: 1.25, mb: 1, borderColor: waiting ? '#7A4FC4' : tokens.line }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <StatusChip s={c.status} />
        <Typography sx={{ fontWeight: 700, fontSize: 13 }}>{c.title}</Typography>
        {c.verified && <Chip size="small" variant="outlined" label="quoted from source"
          sx={{ height: 18, fontSize: 10.5 }} />}
        {claims && trust === 'review' && <Chip size="small" label="awaiting your review"
          sx={{ height: 18, fontSize: 10.5, bgcolor: tokens.warn, color: '#fff' }} />}
        {claims && trust === 'approved' && <Chip size="small" variant="outlined"
          label={`confirmed by ${c.trust?.reviewed_by || '?'}`} sx={{ height: 18, fontSize: 10.5 }} />}
        {claims && trust === 'rejected' && <Chip size="small" variant="outlined"
          label={`rejected by ${c.trust?.reviewed_by || '?'}`} sx={{ height: 18, fontSize: 10.5 }} />}
        {c.by && <Chip size="small" variant="outlined" label={`by ${c.by}`}
          sx={{ height: 18, fontSize: 10.5 }} />}
        {c.explored && <Chip size="small" variant="outlined"
          label={`explored · ${c.steps || 0} step${c.steps === 1 ? '' : 's'}`}
          sx={{ height: 18, fontSize: 10.5 }} />}
        {c.from_sector_cache && <Chip size="small" variant="outlined" label="sector cache"
          sx={{ height: 18, fontSize: 10.5 }} />}
        <Box sx={{ ml: 'auto', display: 'flex', gap: 0.5 }}>
          {claims && trust === 'review' && (
            <>
              <Button size="small" variant="contained" color="success"
                onClick={() => onReview(c, 'approve')}>Approve</Button>
              <Button size="small" color="error" onClick={() => onReview(c, 'reject')}>Reject</Button>
            </>
          )}
          {c.status !== 'running' && c.status !== 'queued' && (
            <Button size="small" onClick={() => onRecord(c)}>
              {waiting ? 'Record result' : 'Take over'}
            </Button>
          )}
          <Button size="small" onClick={() => setOpen((v) => !v)}>{open ? 'Less' : 'More'}</Button>
        </Box>
      </Box>
      {claims && trust === 'review' && (
        <Typography sx={{ fontSize: 12, mt: 0.75, color: tokens.warn }}>
          The CAM will not use this until you confirm it at the source:{' '}
          {(c.trust?.reasons || []).join('; ') || 'it was saved before the review policy'}.
        </Typography>
      )}
      {c.flag && <Typography sx={{ fontSize: 12.5, mt: 0.75, fontWeight: 700, color: tokens.bad }}>
        ⚑ {c.flag}</Typography>}
      {c.finding && <Typography sx={{ fontSize: 12.5, mt: 0.75, whiteSpace: 'pre-wrap' }}>
        {c.finding}</Typography>}
      {c.fields && Object.keys(c.fields).length > 0 && (
        <Box component="table" sx={{ mt: 0.75, fontSize: 12, borderCollapse: 'collapse',
          '& td': { borderBottom: `1px solid ${tokens.line}`, py: 0.3, pr: 2, verticalAlign: 'top' } }}>
          <tbody>
            {Object.entries(c.fields).map(([k, v]) => (
              <tr key={k}><td style={{ color: tokens.muted, whiteSpace: 'nowrap' }}>{k}</td>
                <td>{v}</td></tr>
            ))}
          </tbody>
        </Box>
      )}
      {waiting && (
        <Box sx={{ mt: 1, p: 1, bgcolor: '#F4F0FB', borderRadius: 1 }}>
          {c.portal?.startsWith('https://') && (
            <Button size="small" variant="contained" endIcon={<OpenInNewIcon />}
              href={c.portal} target="_blank" rel="noopener noreferrer" sx={{ mb: 1 }}>
              Open {c.source}
            </Button>
          )}
          {c.fee && <Typography sx={{ fontSize: 12, color: tokens.bad, mb: 0.5 }}>
            Costs {c.fee} — your call.</Typography>}
          {(c.inputs || []).map((i) => (
            <Box key={i.label} sx={{ display: 'flex', alignItems: 'center', fontSize: 12.5 }}>
              <Typography sx={{ fontSize: 12.5, color: tokens.muted, minWidth: 170 }}>{i.label}</Typography>
              <Typography sx={{ fontSize: 12.5, fontFamily: 'monospace' }}>{i.value}</Typography>
              <Copy value={i.value} />
            </Box>
          ))}
          {(c.searches || []).map((s, n) => (
            <Typography key={s} sx={{ fontSize: 12 }}>
              <SafeLink href={s}>Search {n + 1}</SafeLink></Typography>
          ))}
        </Box>
      )}
      <Collapse in={open}>
        <Box sx={{ mt: 1, fontSize: 12, color: tokens.muted }}>
          {c.updates && <Typography sx={{ fontSize: 12 }}>Feeds: {c.updates}</Typography>}
          <Typography sx={{ fontSize: 12 }}>Source: {c.source}
            {c.url && <> · <SafeLink href={c.url}>{c.url}</SafeLink></>}</Typography>
          {c.quote && <Typography sx={{ fontSize: 12, fontStyle: 'italic' }}>“{c.quote}”</Typography>}
          {c.note && <Typography sx={{ fontSize: 12, color: tokens.warn }}>{c.note}</Typography>}
          {c.checked_at && <Typography sx={{ fontSize: 12 }}>Checked {new Date(c.checked_at)
            .toLocaleString()}{c.read_by ? ` · read by ${c.read_by}` : ''}</Typography>}
          {(c.queries || []).length > 0 && <Typography sx={{ fontSize: 12 }}>
            Searched: {(c.queries || []).join(' · ')}</Typography>}
          {(c.pages || []).map((p) => (
            <Typography key={p.url} sx={{ fontSize: 12 }}>
              <SafeLink href={p.url}>{p.url}</SafeLink>{p.skipped ? ` — not read: ${p.skipped}` : ''}
              {p.rendered ? ' — read in the browser' : ''}
              {p.tier ? ` — ${p.tier} source` : ''}
              {p.hidden_chars ? ` — ${p.hidden_chars} hidden characters dropped` : ''}
              {p.suspect?.length ? <span style={{ color: tokens.bad }}>
                {' '}— carries text aimed at an AI: “{p.suspect[0]}”</span> : null}
            </Typography>
          ))}
          {(c.contradictions || []).map((x) => (
            <Typography key={x.what} sx={{ fontSize: 12, color: tokens.bad }}>
              Sources disagree ({x.between.join(' vs ')}): {x.what}</Typography>
          ))}
          {c.trail?.length ? <Typography sx={{ fontSize: 12, fontWeight: 700, mt: 0.5 }}>
            How the agent got there</Typography> : null}
          <Trail steps={c.trail} />
          <Notes notes={c.notes} />
          {(c.rejected || []).map((r) => (
            <Typography key={r} sx={{ fontSize: 12, color: tokens.warn }}>
              Thrown away (could not be quoted): {r}</Typography>
          ))}
          {(c.per_name || []).map((p) => (
            <Box key={p.name} sx={{ mt: 0.5 }}>
              <Typography sx={{ fontSize: 12 }}>
                <b>{p.name}</b>: {STATUS[p.status]?.label || p.status} — {p.finding}
                {p.why ? ` (followed because: ${p.why})` : ''}</Typography>
              {p.flag && <Typography sx={{ fontSize: 12, color: tokens.bad }}>⚑ {p.flag}</Typography>}
              <Trail steps={p.trail} />
              <Notes notes={p.notes} />
            </Box>
          ))}
          {c.save_error && <Typography sx={{ fontSize: 12, color: tokens.bad }}>{c.save_error}</Typography>}
          {c.evidence?.sha256 && <Typography sx={{ fontSize: 12 }}>
            Evidence: {c.evidence.file} (sha256 {c.evidence.sha256.slice(0, 12)}…)</Typography>}
        </Box>
      </Collapse>
    </Paper>
  );
}

export default function StudioAgents({ initialEntity }: { initialEntity?: string | null }) {
  const [cat, setCat] = useState<Catalogue | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [options, setOptions] = useState<Company[]>([]);
  const [company, setCompany] = useState<Company | null>(null);
  const [dossier, setDossier] = useState<Dossier | null>(null);
  const [run, setRun] = useState<RunView | null>(null);
  const [brand, setBrand] = useState('');
  const [website, setWebsite] = useState('');
  const [customers, setCustomers] = useState('');
  const [peers, setPeers] = useState('');
  const [refresh, setRefresh] = useState(false);
  const [recording, setRecording] = useState<CheckResult | null>(null);
  const [view, setView] = useState<'report' | 'checks'>('report');
  const [report, setReport] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(() => { agents.catalogue().then(setCat).catch((e) => setErr(errText(e))); }, []);
  const search = useCallback((q: string) => {
    agents.companies(q).then((r) => setOptions(r.items)).catch((e) => setErr(errText(e)));
  }, []);
  useEffect(() => { search(''); }, [search]);
  useEffect(() => {
    if (initialEntity && !company) setCompany({ id: initialEntity, name: '' });
  }, [initialEntity, company]);

  const loadDossier = useCallback((id: string) => {
    agents.report(id).then((r) => setReport(r.markdown)).catch(() => setReport(null));
    agents.dossier(id).then((d) => {
      setDossier(d);
      if (d.active_run) watch(d.active_run);
    }).catch((e) => setErr(errText(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    setDossier(null); setRun(null); setReport(null);
    if (company?.id) loadDossier(company.id);
  }, [company?.id, loadDossier]);

  const watch = useCallback((runId: string) => {
    if (timer.current) window.clearTimeout(timer.current);
    const tick = () => {
      agents.runView(runId).then((v) => {
        setRun(v);
        if (v.done) { if (company?.id) loadDossier(company.id); return; }
        timer.current = window.setTimeout(tick, 2500);
      }).catch((e) => setErr(errText(e)));
    };
    tick();
  }, [company?.id, loadDossier]);
  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);

  const download = async () => {
    if (!company) return;
    setDownloading(true);
    try {
      const blob = await agents.reportDocx(company.id);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `Public record - ${dossier?.company.name || company.id}.docx`;
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) { setErr(errText(e)); } finally { setDownloading(false); }
  };

  const review = async (c: CheckResult, decision: 'approve' | 'reject') => {
    if (!company) return;
    const note = decision === 'reject'
      ? window.prompt('Why is this finding wrong? (kept with the decision)') : '';
    if (note === null) return;
    try {
      await agents.review(c.check, { entity_id: company.id, decision, note: note || '' });
      loadDossier(company.id);
    } catch (e) { setErr(errText(e)); }
  };

  const start = async (agentIds: string[]) => {
    if (!company) return;
    setErr(null);
    try {
      const v = await agents.run({ entity_id: company.id, agents: agentIds, refresh,
        brand, website, customers: splitNames(customers), peers: splitNames(peers) });
      setRun(v); watch(v.run_id);
    } catch (e) { setErr(errText(e)); }
  };

  // What the run is doing, laid over what the Register already holds.
  const rows = useMemo(() => {
    const byId = new Map((dossier?.checks || []).map((c) => [c.check, c]));
    if (run && !run.done) run.checks.forEach((c) => byId.set(c.check, { ...byId.get(c.check), ...c }));
    return byId;
  }, [dossier, run]);
  const running = !!run && !run.done;
  const waiting = [...rows.values()].filter((c) => c.status === 'needs_person').length;

  if (!cat) return err ? <Alert severity="info" sx={{ m: 2 }}>{err}</Alert>
    : <Box sx={{ p: 3 }}><CircularProgress size={22} /></Box>;

  return (
    <Box sx={{ p: 2, overflowY: 'auto', height: '100%' }}>
      <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1.5 }}>
        The agents work through public sources on one company — searching, opening pages,
        following links — and save each finding to the Register as you. Only what an agent
        can quote from a page counts, and every step it took is kept under More. A last
        pass sets the checks against each other and looks up any company they tie to the
        borrower. Portals behind a captcha, a login or a fee come to you. A finding from a
        commercial or self-published site, any red flag, and anything read from a page that
        addressed an AI waits for your Approve or Reject before the CAM may use it.
      </Typography>
      {!cat.search.configured && (
        <Alert severity="warning" sx={{ mb: 1.5 }}>
          No web-search provider is configured (WORKFLOWS_PUBLIC_RECORD_SEARCH_KIND). Every
          automatic check is handed to you instead, with the searches written out.
        </Alert>
      )}
      {cat.governance?.egress_guard === false && (
        <Alert severity="error" sx={{ mb: 1.5 }}>
          The browser is switched off: the fetch container can reach the cloud metadata
          service. Apply the fetch-network firewall on the host (public-record-firewall.sh).
        </Alert>
      )}
      {cat.governance && cat.governance.blocked_hosts.length > 0 && (
        <Alert severity="info" sx={{ mb: 1.5 }}>
          Sources switched off by the desk: {cat.governance.blocked_hosts.join(', ')}.
        </Alert>
      )}
      {!cat.model && <Alert severity="warning" sx={{ mb: 1.5 }}>
        No model is configured to read pages (the CAM engine).</Alert>}
      {err && <Alert severity="error" sx={{ mb: 1.5 }} onClose={() => setErr(null)}>{err}</Alert>}

      <Autocomplete options={options} value={company}
        getOptionLabel={(o) => o.name ? `${o.name}${o.city ? ` — ${o.city}` : ''}` : (dossier?.company.name || o.id)}
        isOptionEqualToValue={(a, b) => a.id === b.id}
        onInputChange={(_, q, why) => { if (why === 'input') search(q); }}
        onChange={(_, v) => setCompany(v)} filterOptions={(x) => x}
        renderInput={(p) => <TextField {...p} label="Company on the Register" />}
        sx={{ maxWidth: 520, mb: 1.5 }} />

      {dossier && (
        <>
          <Paper variant="outlined" sx={{ p: 1.5, mb: 1.5, borderColor: tokens.line }}>
            <Typography sx={{ fontWeight: 700 }}>{dossier.company.name}
              {dossier.company.display_name ? ` (${dossier.company.display_name})` : ''}</Typography>
            <Typography sx={{ fontSize: 12, color: tokens.muted }}>
              {[dossier.company.city, dossier.company.state, dossier.company.sector].filter(Boolean).join(' · ')}
              {' · '}GSTIN {dossier.company.has_gstin ? 'on record' : 'missing'} · PAN{' '}
              {dossier.company.has_pan ? 'on record' : 'missing'} · people:{' '}
              {dossier.company.people.join(', ') || 'none on the Register'}
            </Typography>
            <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', mt: 1.25 }}>
              <TextField label="Brand (if not the trading name)" value={brand}
                onChange={(e) => setBrand(e.target.value)} inputProps={{ maxLength: 120 }} />
              <TextField label="Website" value={website} placeholder="pulzebatteries.com"
                onChange={(e) => setWebsite(e.target.value)} inputProps={{ maxLength: 200 }} />
              <TextField label="Customers (comma-separated)" value={customers} sx={{ minWidth: 280 }}
                onChange={(e) => setCustomers(e.target.value)} />
              <TextField label="Listed peers (comma-separated)" value={peers} sx={{ minWidth: 240 }}
                onChange={(e) => setPeers(e.target.value)} />
            </Box>
            <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>
              Names only. A PAN or GSTIN is refused here, because identifiers stay off the web
              search. Guarantors' PANs are typed at the portal from the KYC file.
            </Typography>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mt: 1, flexWrap: 'wrap' }}>
              <Button variant="contained" startIcon={<PlayArrowIcon />} disabled={running}
                onClick={() => void start(cat.agents.map((a) => a.id))}>Run everything</Button>
              <FormControlLabel control={<Switch checked={refresh}
                onChange={(e) => setRefresh(e.target.checked)} />}
                label={<Typography sx={{ fontSize: 12.5 }}>Re-check fresh results (a person's
                  answers are always kept)</Typography>} />
              {waiting > 0 && <Chip label={`${waiting} need you`} sx={{ bgcolor: '#7A4FC4',
                color: '#fff' }} size="small" />}
            </Box>
            {running && <Box sx={{ mt: 1 }}>
              <LinearProgress />
              <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.5 }}>
                {Object.entries(run!.counts).map(([k, n]) => `${STATUS[k as keyof typeof STATUS]?.label || k}: ${n}`).join(' · ')}
              </Typography>
            </Box>}
            {run?.done && <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.75 }}>
              Run finished.{run.notified ? ' What needs you is also in your PRISM inbox.' : ''}
              {run.usage?.total_tokens ? ` Spent ${run.usage.total_tokens.toLocaleString('en-IN')} tokens over ${run.usage.calls} model calls.` : ''}
              {run.error ? ` ${run.error}` : ''}</Typography>}
            {run?.identity && <Alert severity="info" sx={{ mt: 1 }}>{run.identity}. Add these to
              the company on the Register so every check starts from them.</Alert>}
            {dossier.note && <Alert severity="warning" sx={{ mt: 1 }}>{dossier.note}</Alert>}
          </Paper>

          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1.5 }}>
            <ToggleButtonGroup size="small" exclusive value={view}
              onChange={(_, v) => v && setView(v)}>
              <ToggleButton value="report" sx={{ textTransform: 'none' }}>Report</ToggleButton>
              <ToggleButton value="checks" sx={{ textTransform: 'none' }}>Checks</ToggleButton>
            </ToggleButtonGroup>
            {view === 'report' && <Button startIcon={<DownloadIcon />} disabled={downloading}
              onClick={() => void download()}>{downloading ? 'Preparing…' : 'Download Word'}</Button>}
          </Box>
          {view === 'report' && (
            <Paper variant="outlined" sx={{ p: 2.5, borderColor: tokens.line, mb: 2 }}>
              {report ? <CamMarkdown text={report} /> : <CircularProgress size={20} />}
            </Paper>
          )}
          {view === 'checks' && cat.agents.map((a) => {
            const mine = cat.checks.filter((c) => c.agent === a.id);
            return (
              <Box key={a.id} sx={{ mb: 2 }}>
                <Box sx={{ display: 'flex', alignItems: 'center', mb: 0.75 }}>
                  <Box>
                    <Typography sx={{ fontWeight: 800, fontSize: 14 }}>{a.label}</Typography>
                    <Typography sx={{ fontSize: 12, color: tokens.muted }}>{a.about}</Typography>
                  </Box>
                  <Button sx={{ ml: 'auto' }} startIcon={<PlayArrowIcon />} disabled={running}
                    onClick={() => void start([a.id])}>Run</Button>
                </Box>
                {mine.map((c) => {
                  const r = rows.get(c.id) || { check: c.id, agent: c.agent, title: c.title,
                    status: 'never_run' as const, finding: '', source: c.source };
                  return <CheckCard key={c.id} c={{ ...r, ask: r.ask || c.ask,
                    source: r.source || c.source }} onRecord={setRecording}
                    onReview={(x, d) => void review(x, d)} />;
                })}
              </Box>
            );
          })}
        </>
      )}
      <RecordDialog check={recording} entityId={company?.id || ''} onClose={() => setRecording(null)}
        onSaved={() => company && loadDossier(company.id)} />
    </Box>
  );
}

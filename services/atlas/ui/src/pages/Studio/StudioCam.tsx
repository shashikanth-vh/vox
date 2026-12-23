import { useEffect, useRef, useState } from 'react';
import {
  Alert, Box, Button, Checkbox, Chip, CircularProgress, Collapse, Dialog, DialogActions, DialogContent,
  FormControlLabel,
  DialogTitle, IconButton, LinearProgress, MenuItem, Paper, Select, Tab, Tabs, TextField, Tooltip,
  Typography,
} from '@mui/material';
import HistoryIcon from '@mui/icons-material/History';
import StopIcon from '@mui/icons-material/Stop';
import StudioCamSections from './StudioCamSections';
import StudioCamCompare from './StudioCamCompare';
import {
  type Mode, ModeSwitch, ModelPicker, compareEfforts, savedCompare,
} from './StudioCompare';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import AddIcon from '@mui/icons-material/Add';
import RestartAltIcon from '@mui/icons-material/RestartAlt';
import DescriptionOutlinedIcon from '@mui/icons-material/DescriptionOutlined';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { tokens } from '../../theme';
import { camService } from '../../services/camService';
import ChatMarkdown from './ChatMarkdown';
import StudioCamReview from './StudioCamReview';
import FactCheckOutlinedIcon from '@mui/icons-material/FactCheckOutlined';
import {
  type CamJob, type CamPack, type StudioConfig, camActivity, camStudio, effortLabel, errText, fmt, studio,
  usableModels,
} from '../../services/studioService';

/** A full CAM's calls need this much context; smaller models are for rewriting a part. */
const MIN_CAM_CONTEXT = 100_000;

/**
 * CAM — drop one zip of a borrower's papers (zips inside it are opened too), see every
 * document read or not read with the reason, pick the credit team's master prompt, and
 * the CAM's own staged pipeline writes the memo: fact sheets, a locked financial dataset,
 * then section by section. Everything is held in the orchestrator's memory for a few hours
 * and nothing is filed to the Register — the draft is downloaded as Word.
 */

// Survives a tab switch or reload within the session: the pack and draft live on the
// server; this only remembers which ones were ours.
const KEY = 'prism.studio.cam';
const remembered = (): { pack?: string; job?: string; group?: string[] } => {
  try { return JSON.parse(sessionStorage.getItem(KEY) || '{}'); } catch { return {}; }
};
const remember = (v: { pack?: string; job?: string; group?: string[] }) => {
  try { sessionStorage.setItem(KEY, JSON.stringify(v)); } catch { /* storage blocked */ }
};

function Step({ n, title, children, done }: { n: number; title: string; done?: boolean;
  children: React.ReactNode }) {
  return (
    <Paper variant="outlined" sx={{ p: 2, borderColor: tokens.line, mb: 2 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1.2 }}>
        <Box sx={{ width: 22, height: 22, borderRadius: '50%', display: 'grid', placeItems: 'center',
          fontSize: 12, fontWeight: 700, color: '#fff', bgcolor: done ? tokens.teal : tokens.muted }}>
          {n}
        </Box>
        <Typography sx={{ fontSize: 14, fontWeight: 700 }}>{title}</Typography>
      </Box>
      {children}
    </Paper>
  );
}

export default function StudioCam({ config, onUsage }: { config: StudioConfig;
  onUsage: () => void }) {
  const [pack, setPack] = useState<CamPack | null>(null);
  const [job, setJob] = useState<CamJob | null>(null);
  const [uploading, setUploading] = useState<string[]>([]);
  const [templates, setTemplates] = useState<{ id: string; title: string }[]>([]);
  const [templateId, setTemplateId] = useState('');
  const [ownPrompt, setOwnPrompt] = useState<{ name: string; text: string } | null>(null);
  const [instruction, setInstruction] = useState('');
  const [title, setTitle] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [listOpen, setListOpen] = useState(false);
  const [view, setView] = useState(0);
  const [reviewing, setReviewing] = useState(false);
  // Who writes the CAM: '' = the deployment's CAM engine, a model, or several (compare).
  const camModels = usableModels(config).filter((m) => m.context >= MIN_CAM_CONTEXT);
  const tooSmall = usableModels(config).filter((m) => m.context < MIN_CAM_CONTEXT);
  const [genMode, setGenMode] = useState<Mode>('single');
  const [genModel, setGenModel] = useState('');
  const [genIds, setGenIds] = useState<string[]>(() => savedCompare(camModels));
  const [genEffort, setGenEffort] = useState('');
  // Read the documents once (PRISM's CAM engine) and let the chosen model(s) write.
  const [sharedGround, setSharedGround] = useState(true);
  const picksModels = genMode === 'compare' || !!genModel;
  const genEfforts = genMode === 'compare' ? compareEfforts(camModels, genIds)
    : camModels.find((m) => m.id === genModel)?.efforts || [];
  /** A comparison: one full CAM per model, written side by side. */
  const [group, setGroup] = useState<CamJob[] | null>(null);
  // Written CAMs kept on the server (with versions), to reopen and keep working on.
  const [savedCams, setSavedCams] = useState<{ id: string; title: string; updated: string;
    version: number }[]>([]);
  const [versions, setVersions] = useState<{ version: number; at: string; reason: string }[] | null>(null);
  const loadSaved = () => { camStudio.saved().then((r) => setSavedCams(r.cams)).catch(() => undefined); };
  useEffect(loadSaved, [job?.version]); // eslint-disable-line react-hooks/exhaustive-deps

  async function reopen(id: string) {
    setErr(null);
    try {
      const j = await camStudio.job(id);
      setJob(j); setView(0); setTitle(j.title || '');
      remember({ pack: pack?.id, job: j.id });
    } catch (e) {
      setErr(`That CAM could not be opened: ${errText(e)}`);
    }
  }
  async function openVersions() {
    if (!job) return;
    try { setVersions((await camStudio.versions(job.id)).versions); } catch (e) { setErr(errText(e)); }
  }
  async function restoreVersion(v: number) {
    if (!job) return;
    try {
      setJob(await camStudio.restore(job.id, v));
      setVersions(null);
    } catch (e) {
      setErr(`Version ${v} could not be restored: ${errText(e)}`);
    }
  }
  const refreshPack = () => { if (pack) camStudio.pack(pack.id).then(setPack).catch(() => undefined); };
  const fileRef = useRef<HTMLInputElement | null>(null);
  const promptRef = useRef<HTMLInputElement | null>(null);
  const limitMb = config.limits.cam_file_mb ?? 45;

  // Bring back this session's pack and draft (they live on the server for a few hours).
  useEffect(() => {
    const r = remembered();
    if (r.pack) camStudio.pack(r.pack).then(setPack).catch(() => remember({}));
    if (r.job) camStudio.job(r.job).then(setJob).catch(() => remember({ pack: r.pack }));
    if (r.group?.length) {
      void Promise.all(r.group.map((id) => camStudio.job(id).catch(() => null)))
        .then((list) => setGroup(list.filter(Boolean) as CamJob[]));
    }
    void camService.templates('cam_prompt').then((t) => {
      setTemplates(t);
      if (t[0]) setTemplateId((v) => v || t[0].id);
    });
  }, []);

  // Poll while the server is reading the files or writing the CAM.
  useEffect(() => {
    if (pack?.status !== 'reading') return;
    const t = window.setInterval(() => {
      camStudio.pack(pack.id).then((p) => { setPack(p); if (p.status !== 'reading') onUsage(); })
        .catch((e) => setErr(errText(e)));
    }, 1500);
    return () => window.clearInterval(t);
  }, [pack?.id, pack?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (job?.status !== 'running') return;
    const t = window.setInterval(() => {
      camStudio.job(job.id).then((j) => { setJob(j); if (j.status !== 'running') onUsage(); })
        .catch((e) => setErr(errText(e)));
    }, 3000);
    return () => window.clearInterval(t);
  }, [job?.id, job?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!group?.some((j) => j.status === 'running')) return undefined;
    const t = window.setInterval(() => {
      void Promise.all(group.map((j) => (j.status === 'running' ? camStudio.job(j.id).catch(() => j)
        : Promise.resolve(j)))).then((list) => {
        setGroup(list);
        if (!list.some((j) => j.status === 'running')) onUsage();
      });
    }, 3000);
    return () => window.clearInterval(t);
  }, [group]); // eslint-disable-line react-hooks/exhaustive-deps

  async function stopOne(j: CamJob) {
    if (!window.confirm(`Stop ${j.model_label || 'this model'}? Nothing it wrote so far is kept.`)) return;
    try {
      const s = await camStudio.stop(j.id);
      setGroup((g) => g?.map((x) => (x.id === s.id ? s : x)) || null);
    } catch (e) { setErr(`Could not stop it: ${errText(e)}`); }
  }

  async function addFiles(list: FileList | File[] | null) {
    const files = Array.from(list || []);
    if (!files.length) return;
    setErr(null);
    const tooBig = files.filter((f) => f.size > limitMb * 1024 * 1024);
    const empty = files.filter((f) => f.size === 0);
    if (tooBig.length || empty.length) {
      setErr([tooBig.length ? `Over ${limitMb} MB, not sent: ${tooBig.map((f) => f.name).join(', ')}`
        + ' — split the folder into several zips and drop them one after another.' : '',
      empty.length ? `Empty, not sent: ${empty.map((f) => f.name).join(', ')}` : '']
        .filter(Boolean).join(' · '));
    }
    let current = pack && pack.status !== 'failed' ? pack : null;
    for (const f of files.filter((x) => !tooBig.includes(x) && !empty.includes(x))) {
      setUploading((u) => [...u, f.name]);
      try {
        current = current ? await camStudio.addFile(current.id, f) : await camStudio.newPack(f);
        setPack(current);
        remember({ pack: current.id, job: job?.id });
      } catch (e) {
        setErr(`${f.name} could not be sent: ${errText(e)}`);
      } finally {
        setUploading((u) => u.filter((n) => n !== f.name));
      }
    }
    if (!title && files[0]) setTitle(files[0].name.replace(/\.[^.]+$/, ''));
  }

  async function startOver() {
    if (pack) void camStudio.drop(pack.id).catch(() => undefined);
    setPack(null); setJob(null); setTitle(''); setInstruction(''); setErr(null);
    remember({});
  }

  async function loadOwnPrompt(f: File) {
    try {
      const a = await studio.readFile(f);
      if (!a.text.trim()) throw new Error('no text could be read');
      setOwnPrompt({ name: f.name, text: a.text });
    } catch (e) {
      setErr(`${f.name} could not be read: ${errText(e)}`);
    }
  }

  async function write() {
    if (!pack) return;
    setErr(null);
    try {
      const r = await camStudio.draft(pack.id, {
        ...(ownPrompt ? { prompt_text: ownPrompt.text } : { prompt_doc_id: templateId }),
        instruction, title: title || 'CAM', reasoning_effort: genEffort,
        shared_groundwork: sharedGround,
        models: genMode === 'compare' ? genIds : genModel ? [genModel] : [] });
      if ('jobs' in r) {
        setGroup(r.jobs); setJob(null);
        remember({ pack: pack.id, group: r.jobs.map((j) => j.id) });
      } else {
        setGroup(null); setJob(r); setView(0);
        remember({ pack: pack.id, job: r.id });
      }
    } catch (e) {
      setErr(errText(e));
    }
  }

  const [stopping, setStopping] = useState(false);
  async function stop() {
    if (!job || !window.confirm('Stop writing this CAM? Nothing written so far is kept; the '
      + 'tokens already spent stay spent.')) return;
    setStopping(true);
    try {
      setJob(await camStudio.stop(job.id));
    } catch (e) {
      setErr(`Could not stop it: ${errText(e)}`);
    } finally {
      setStopping(false);
      onUsage();
    }
  }

  async function download() {
    if (!job?.draft_md) return;
    try {
      const blob = await camStudio.docx(job.draft_md, title || job.title || 'CAM');
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${(title || job.title || 'CAM').replace(/[^A-Za-z0-9._ -]+/g, '_')} - draft.docx`;
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) {
      setErr(`The Word file could not be made: ${errText(e)}`);
    }
  }

  const reading = pack?.status === 'reading' || uploading.length > 0;
  const writing = job?.status === 'running';
  const groupRunning = !!group?.some((j) => j.status === 'running');
  const hasPrompt = !!ownPrompt || !!templateId;
  const llm = job?.usage?.llm;

  return (
    <Box sx={{ height: '100%', overflowY: 'auto', p: 2 }}>
      <Box sx={{ maxWidth: 1100, mx: 'auto' }}>
        <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1.5 }}>
          Drop a borrower's folder as one zip — zips inside it are opened too — and PRISM writes
          the CAM with the credit team's master prompt, the way the CAM workbench does: a fact
          sheet per document, a locked financial dataset, then section by section. Nothing is
          filed to the Register; the files and the draft are kept on the server for a few hours
          (a restart clears them) and the draft is yours to download as Word.
        </Typography>
        {err && <Alert severity="warning" onClose={() => setErr(null)} sx={{ mb: 1.5 }}>{err}</Alert>}
        {!!savedCams.length && (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1.5, flexWrap: 'wrap' }}>
            <Typography sx={{ fontSize: 12.5, fontWeight: 600 }}>Your CAMs</Typography>
            <Select size="small" displayEmpty value={savedCams.some((c) => c.id === job?.id) ? job?.id : ''}
              sx={{ minWidth: 320, fontSize: 13 }}
              onChange={(e) => { const id = String(e.target.value); if (id) void reopen(id); }}
              renderValue={(v) => (v ? savedCams.find((c) => c.id === v)?.title || String(v)
                : 'Open a CAM you wrote before…')}>
              {savedCams.map((c) => (
                <MenuItem key={c.id} value={c.id} sx={{ fontSize: 13 }}>
                  {c.title} · v{c.version} · {new Date(c.updated || '').toLocaleString()}
                </MenuItem>
              ))}
            </Select>
            <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
              Kept on the server with every version — reopen one to keep rewriting its parts.
            </Typography>
          </Box>
        )}

        <Step n={1} title="Documents" done={pack?.status === 'ready'}>
          <input ref={fileRef} type="file" multiple hidden accept=".zip,.pdf,.xlsx,.xls,.docx,.doc,.csv,.txt,.md,.html,.htm,.json,.png,.jpg,.jpeg,.tif,.tiff,.webp"
            onChange={(e) => { void addFiles(e.target.files); e.target.value = ''; }} />
          <Box onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => { e.preventDefault(); setDragging(false); void addFiles(e.dataTransfer.files); }}
            onClick={() => !writing && fileRef.current?.click()}
            sx={{ border: `2px dashed ${dragging ? tokens.teal : tokens.line}`, borderRadius: 2,
              p: 2.5, textAlign: 'center', cursor: writing ? 'default' : 'pointer',
              bgcolor: dragging ? '#EEF6F4' : '#FAFBFB' }}>
            <UploadFileIcon sx={{ color: tokens.muted }} />
            <Typography sx={{ fontSize: 13.5, fontWeight: 600 }}>
              {pack ? 'Drop more zips or files to add them' : 'Drop the zip here, or click to choose'}
            </Typography>
            <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
              Zips inside zips are opened (up to 5 levels, 200 files, 250 MB unpacked) · up to {limitMb} MB
              an upload — a bigger folder goes in as several zips · PDFs, scans, Excel, Word, images
            </Typography>
          </Box>
          {uploading.map((n) => (
            <Typography key={n} sx={{ fontSize: 12, color: tokens.muted, mt: 1 }}>
              <CircularProgress size={11} sx={{ mr: 0.8 }} />Sending {n}…
            </Typography>
          ))}
          {pack && (
            <Box sx={{ mt: 1.5 }}>
              {pack.status === 'reading' && (
                <Box sx={{ mb: 1 }}>
                  <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                    {pack.stage} — {pack.done} of {pack.total} files read
                  </Typography>
                  <LinearProgress variant={pack.total ? 'determinate' : 'indeterminate'}
                    value={pack.total ? (100 * pack.done) / pack.total : 0} sx={{ mt: 0.5 }} />
                </Box>
              )}
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
                <Chip size="small" color="success" variant="outlined"
                  label={`${pack.documents.length} read · ${fmt(pack.pages)} pages · ${fmt(pack.chars)} characters`} />
                {(pack.included < pack.documents.length || pack.edited > 0) && (
                  <Chip size="small" color="warning" variant="outlined"
                    label={`${pack.documents.length - pack.included} left out · ${pack.edited} edited`} />
                )}
                {!!pack.skipped.length && (
                  <Chip size="small" color="error" variant="outlined" label={`${pack.skipped.length} not read`} />
                )}
                <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>from {pack.files.join(', ')}</Typography>
                <Button size="small" onClick={() => setListOpen(!listOpen)}
                  endIcon={<ExpandMoreIcon sx={{ transform: listOpen ? 'rotate(180deg)' : 'none' }} />}>
                  {listOpen ? 'Hide' : 'Show'} the list
                </Button>
                <Box sx={{ ml: 'auto', display: 'flex', gap: 0.5 }}>
                  <Button size="small" startIcon={<AddIcon />} disabled={writing}
                    onClick={() => fileRef.current?.click()}>Add files</Button>
                  <Button size="small" startIcon={<RestartAltIcon />} disabled={writing}
                    onClick={() => void startOver()}>Start over</Button>
                </Box>
              </Box>
              {pack.error && <Alert severity="error" sx={{ mt: 1 }}>{pack.error}</Alert>}
              {!!pack.documents.length && (
                <Box sx={{ mt: 1.2, p: 1.2, borderRadius: 1, bgcolor: '#F2F7F6',
                  display: 'flex', alignItems: 'center', gap: 1.5, flexWrap: 'wrap' }}>
                  <Button variant="contained" color="secondary" startIcon={<FactCheckOutlinedIcon />}
                    disabled={writing} onClick={() => setReviewing(true)}>
                    Review and edit the content
                  </Button>
                  <Typography sx={{ fontSize: 12, color: tokens.muted, flex: '1 1 300px' }}>
                    See each document exactly as the CAM will read it, page by page — correct a figure,
                    remove a page, or leave a document out. The CAM is written from what you leave.
                  </Typography>
                </Box>
              )}
              {/* Never silent: what could not be read is always shown, with why. */}
              {!!pack.skipped.length && (
                <Box sx={{ mt: 1, p: 1, borderRadius: 1, bgcolor: '#FDF3F2' }}>
                  {pack.skipped.map((s, i) => (
                    <Typography key={i} sx={{ fontSize: 12 }}>
                      <b>{s.file}</b> — {s.reason}
                    </Typography>
                  ))}
                </Box>
              )}
              <Collapse in={listOpen}>
                <Box sx={{ mt: 1, maxHeight: 280, overflowY: 'auto' }}>
                  {pack.documents.map((d) => (
                    <Box key={d.key} sx={{ display: 'flex', gap: 1, fontSize: 12, py: 0.3,
                      borderBottom: `1px solid ${tokens.line}` }}>
                      <Box sx={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap' }} title={d.name}>{d.name}</Box>
                      <Box sx={{ color: tokens.muted, whiteSpace: 'nowrap' }}>
                        {d.pages ? `${d.pages} p · ` : ''}{fmt(d.chars)} chars · {d.via}
                        {d.warnings.length ? (
                          <Tooltip title={d.warnings.join('\n')}>
                            <Box component="span" sx={{ color: tokens.warn, ml: 0.5 }}>⚠ {d.warnings.length}</Box>
                          </Tooltip>) : null}
                      </Box>
                    </Box>
                  ))}
                </Box>
              </Collapse>
            </Box>
          )}
        </Step>

        <Step n={2} title="The credit team's rules" done={hasPrompt}>
          <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
            <Select size="small" value={ownPrompt ? '__own' : templateId} displayEmpty sx={{ minWidth: 320, fontSize: 13 }}
              onChange={(e) => { const v = String(e.target.value);
                if (v !== '__own') { setOwnPrompt(null); setTemplateId(v); } }}
              renderValue={(v) => (v === '__own' ? `Your file: ${ownPrompt?.name}`
                : templates.find((t) => t.id === v)?.title || (templates.length ? 'Choose a master prompt'
                  : 'No master prompt on the Register'))}>
              {templates.map((t) => <MenuItem key={t.id} value={t.id} sx={{ fontSize: 13 }}>{t.title}</MenuItem>)}
              {ownPrompt && <MenuItem value="__own" sx={{ fontSize: 13 }}>Your file: {ownPrompt.name}</MenuItem>}
            </Select>
            <input ref={promptRef} type="file" hidden accept=".docx,.doc,.md,.txt,.pdf"
              onChange={(e) => { const f = e.target.files?.[0]; if (f) void loadOwnPrompt(f); e.target.value = ''; }} />
            <Button size="small" startIcon={<UploadFileIcon />} onClick={() => promptRef.current?.click()}>
              Use a prompt file of your own
            </Button>
          </Box>
          <TextField fullWidth multiline minRows={2} maxRows={6} sx={{ mt: 1.5 }} value={instruction}
            onChange={(e) => setInstruction(e.target.value)} label="Anything else for this CAM (optional)"
            placeholder="e.g. The facility is a Rs 12 crore term loan for 7 years; focus on DSCR and the order book." />
          <TextField size="small" sx={{ mt: 1.5, width: 320 }} label="Title" value={title}
            onChange={(e) => setTitle(e.target.value)} placeholder="Borrower name" />
        </Step>

        <Step n={3} title="Write the CAM" done={job?.status === 'done'}>
          <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', mb: 1.5 }}>
            <Typography sx={{ fontSize: 12.5, fontWeight: 600 }}>Written by</Typography>
            <ModeSwitch mode={genMode} disabled={writing || groupRunning}
              onChange={(m) => { setGenMode(m); setGenEffort(''); }} />
            {genMode === 'compare' ? (
              <ModelPicker models={camModels} value={genIds} onChange={setGenIds}
                disabled={writing || groupRunning} />
            ) : (
              <Select size="small" value={genModel} displayEmpty disabled={writing || groupRunning}
                sx={{ fontSize: 13, minWidth: 260 }}
                onChange={(e) => { setGenModel(String(e.target.value)); setGenEffort(''); }}
                renderValue={(v) => (v ? camModels.find((m) => m.id === v)?.label || String(v)
                  : "PRISM's CAM engine (as the workbench)")}>
                <MenuItem value="" sx={{ fontSize: 13 }}>PRISM's CAM engine (as the workbench)</MenuItem>
                {camModels.map((m) => <MenuItem key={m.id} value={m.id} sx={{ fontSize: 13 }}>{m.label}</MenuItem>)}
              </Select>
            )}
            {!!genEfforts.length && (
              <Select size="small" value={genEffort} displayEmpty disabled={writing || groupRunning}
                sx={{ fontSize: 12.5 }} onChange={(e) => setGenEffort(String(e.target.value))}
                renderValue={(v) => (v ? `Reasoning: ${effortLabel(String(v))}`
                  : genMode === 'compare' ? "Reasoning: each model's default" : 'Reasoning: model default')}>
                <MenuItem value="">{genMode === 'compare' ? "each model's default" : 'model default'}</MenuItem>
                {genEfforts.map((x) => <MenuItem key={x} value={x}>{effortLabel(x)}</MenuItem>)}
              </Select>
            )}
          </Box>
          {picksModels && (
            <FormControlLabel sx={{ mb: 0.5, '& .MuiFormControlLabel-label': { fontSize: 12.5 } }}
              control={<Checkbox size="small" checked={sharedGround} disabled={writing || groupRunning}
                onChange={(e) => setSharedGround(e.target.checked)} />}
              label={sharedGround
                ? "Same groundwork for every model: PRISM's CAM engine reads the documents into fact "
                  + 'sheets and the financial dataset once, and the model(s) write the CAM from it. '
                  + 'Cheaper, and a fair comparison; writing again with another model skips the reading.'
                : 'Each model does everything itself — its own fact sheets and dataset (costs the reading per model).'} />
          )}
          {genMode === 'compare' && !sharedGround && (
            <Typography sx={{ fontSize: 11.5, color: tokens.warn, mb: 1 }}>
              Each model writes a complete CAM — about the tokens of one CAM per model
              (a full CAM has run to about 2 million tokens). They run side by side; every one is kept.
              {tooSmall.length ? ` ${tooSmall.map((m) => m.label).join(', ')} cannot hold a full CAM's calls — use it to rewrite a part.` : ''}
            </Typography>
          )}
          <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
            <Button variant="contained" startIcon={<DescriptionOutlinedIcon />}
              disabled={!pack || pack.status !== 'ready' || reading || writing || groupRunning
                || !hasPrompt || !pack.included || (genMode === 'compare' && genIds.length < 2)}
              onClick={() => void write()}>
              {genMode === 'compare' ? (genIds.length < 2 ? 'Pick 2+ models'
                : `Write ${genIds.length} CAMs side by side`)
                : job && job.status !== 'running' ? 'Write it again' : 'Write the CAM'}
            </Button>
            {writing && (
              <Button variant="outlined" color="error" startIcon={<StopIcon />} disabled={stopping}
                onClick={() => void stop()}>
                {stopping ? 'Stopping…' : 'Stop'}
              </Button>
            )}
            <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
              {!pack ? 'Drop the documents first.' : reading ? 'Waiting for every file to be read…'
                : !hasPrompt ? 'Choose the master prompt.'
                  : !pack.included ? 'Every document is left out — put one back in the review.'
                  : `From ${pack.included} of ${pack.documents.length} documents`
                    + `${pack.edited ? ` (${pack.edited} edited by you)` : ''}. A full CAM takes `
                    + 'several minutes and many calls.'}
            </Typography>
          </Box>
          {job && (
            <Box sx={{ mt: 1.5 }}>
              {writing && (
                <>
                  <Typography sx={{ fontSize: 12.5 }}>
                    {job.stage}{job.total ? ` — ${job.done} of ${job.total}` : ''}
                  </Typography>
                  <LinearProgress variant={job.total ? 'determinate' : 'indeterminate'}
                    value={job.total ? (100 * job.done) / job.total : 0} sx={{ mt: 0.5 }} />
                  <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.4 }}>{camActivity(job)}</Typography>
                </>
              )}
              {llm && (
                <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>
                  {fmt(llm.calls || 0)} calls · {fmt(llm.input_tokens || 0)} tokens in ·{' '}
                  {fmt(llm.output_tokens || 0)} out · {job.engine} · harness {job.harness} ·{' '}
                  written from {job.documents} documents{job.left_out ? ` (${job.left_out} left out)` : ''}
                  {job.edited ? `, ${job.edited} edited` : ''}
                </Typography>
              )}
              {job.groundwork && (
                <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.3 }}>
                  Groundwork by {job.groundwork.engine} (fact sheets, dataset, public checks):{' '}
                  {fmt(job.groundwork.usage.calls || 0)} calls · {fmt(job.groundwork.usage.input_tokens || 0)} in ·{' '}
                  {fmt(job.groundwork.usage.output_tokens || 0)} out — the line above is the writing.
                </Typography>
              )}
              {job.status === 'failed' && <Alert severity="error" sx={{ mt: 1 }}>{job.error}</Alert>}
              {job.status === 'stopped' && <Alert severity="warning" sx={{ mt: 1 }}>{job.error}</Alert>}
            </Box>
          )}
          {group && (
            <StudioCamCompare jobs={group} current={job?.id} onStop={(j) => void stopOne(j)}
              onOpen={(j) => { setJob(j); setView(0); setTitle(j.title || '');
                remember({ pack: pack?.id, job: j.id, group: group.map((x) => x.id) }); }} />
          )}
        </Step>

        {job?.status === 'done' && (
          <Paper variant="outlined" sx={{ borderColor: tokens.line, mb: 3 }}>
            <Box sx={{ display: 'flex', alignItems: 'center', borderBottom: `1px solid ${tokens.line}`, px: 1 }}>
              <Tabs value={view} onChange={(_, v) => setView(v)}
                sx={{ minHeight: 38, '& .MuiTab-root': { minHeight: 38, textTransform: 'none', fontSize: 13 } }}>
                <Tab label="CAM" />
                <Tab label="Financial workpaper" disabled={!job.workpaper_md} />
                <Tab label={`What the drafter noted (${job.notes?.length || 0})`} />
              </Tabs>
              <Box sx={{ ml: 'auto', display: 'flex', gap: 0.5, alignItems: 'center' }}>
                {job.version && (
                  <Button size="small" startIcon={<HistoryIcon />} onClick={() => void openVersions()}>
                    v{job.version} · versions
                  </Button>
                )}
                <Tooltip title="Copy the CAM as Markdown"><IconButton size="small"
                  onClick={() => void navigator.clipboard.writeText(job.draft_md || '')}>
                  <ContentCopyIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                <Button size="small" variant="outlined" onClick={() => void download()}>Download Word</Button>
              </Box>
            </Box>
            <Alert severity="info" sx={{ borderRadius: 0, fontSize: 12.5 }}>
              A draft: check every figure against the documents. There was no deal record and no
              public-source check behind it — the CAM says where it needed them. Use{' '}
              <b>Suggest edits and rewrite</b> on any part to rework it with any model, or several
              side by side; every version you keep is saved.
            </Alert>
            {job.save_error && <Alert severity="error" sx={{ borderRadius: 0 }}>{job.save_error}</Alert>}
            <Box sx={{ p: 2, fontSize: 13.5 }}>
              {view === 0 && (
                <StudioCamSections job={job} config={config} onUsage={onUsage}
                  onJob={(j) => setJob(j)} />
              )}
              {view === 1 && <ChatMarkdown text={job.workpaper_md || ''} />}
              {view === 2 && (job.notes?.length ? job.notes.map((n, i) => (
                <Typography key={i} sx={{ fontSize: 12.5, mb: 0.5 }}>
                  <b>{n.document || 'Draft'}</b> — {n.reason || n.note}
                </Typography>
              )) : <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>Nothing noted.</Typography>)}
            </Box>
          </Paper>
        )}
        <Dialog open={!!versions} onClose={() => setVersions(null)} maxWidth="sm" fullWidth>
          <DialogTitle sx={{ fontSize: 16 }}>Versions of "{job?.title}"</DialogTitle>
          <DialogContent>
            <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 1 }}>
              Every kept rewrite is a version. Restoring one makes it the newest — the later ones
              stay here.
            </Typography>
            {versions?.map((v, i) => (
              <Box key={v.version} sx={{ display: 'flex', alignItems: 'center', gap: 1, py: 0.7,
                borderBottom: `1px solid ${tokens.line}` }}>
                <Box sx={{ flex: 1 }}>
                  <Typography sx={{ fontSize: 13, fontWeight: 600 }}>v{v.version}{i === 0 ? ' · current' : ''}</Typography>
                  <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                    {new Date(v.at).toLocaleString()} · {v.reason}
                  </Typography>
                </Box>
                {i > 0 && <Button size="small" onClick={() => void restoreVersion(v.version)}>Restore</Button>}
              </Box>
            ))}
          </DialogContent>
          <DialogActions><Button onClick={() => setVersions(null)}>Close</Button></DialogActions>
        </Dialog>
        {pack && reviewing && (
          <StudioCamReview pack={pack} open={reviewing} onChanged={refreshPack}
            onClose={() => { setReviewing(false); refreshPack(); }} />
        )}
        {!config.sarvam_configured && (
          <Alert severity="error">The orchestrator has no Sarvam key — documents cannot be read.</Alert>
        )}
      </Box>
    </Box>
  );
}

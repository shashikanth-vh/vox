import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Box, Button, Chip, CircularProgress, Collapse, IconButton, MenuItem, Select, Tab, Tabs,
  TextField, Tooltip, Typography,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import StopIcon from '@mui/icons-material/Stop';
import RestartAltIcon from '@mui/icons-material/RestartAlt';
import AttachFileIcon from '@mui/icons-material/AttachFile';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import { tokens } from '../../theme';
import { getSession } from '../../auth/session';
import { camService } from '../../services/camService';
import ChatMarkdown from './ChatMarkdown';
import { Thinking, usageLine } from './StudioChat';
import {
  type Attachment, type ChatTurn, type PromptLibrary, type PromptView, type StudioConfig,
  effortFor, effortLabel, errText, fmt, streamInto, studio, usableModels,
} from '../../services/studioService';
import {
  CompareGrid, type Mode, ModeSwitch, ModelPicker, compareEfforts, compareTotal, savedCompare,
} from './StudioCompare';

/**
 * Prompts — PRISM's own prompts, open to play with. Each item is what a pipeline call
 * really sends: the system prompt, and the instruction (a CAM section's, composed from
 * the credit team's master prompt the way the pipeline composes it; an IRG section's; a
 * stage's). The Admin edits either, puts their own content in front of it (the pipeline
 * sends "<content>\n\n<instruction>"), runs it on any Studio model and compares runs.
 *
 * A playground: nothing here changes the prompts the desk's CAMs and IRGs are written
 * with. Edits are kept in this browser so an experiment survives a reload.
 */

interface Item {
  key: string; group: string; title: string; what: string; system: string; instruction: string;
}
/** One run of a prompt; a comparison's turn carries one answer per model. */
interface Run { turn: ChatTurn; model: string; edited: boolean }

const editsKey = () => `prism.studio.prompts.${getSession()?.email || 'anon'}`;
const loadEdits = (): Record<string, { system?: string; instruction?: string; content?: string }> => {
  try { return JSON.parse(localStorage.getItem(editsKey()) || '{}'); } catch { return {}; }
};
const saveEdits = (e: Record<string, unknown>) => {
  try { localStorage.setItem(editsKey(), JSON.stringify(e)); } catch { /* storage blocked */ }
};

function sectionItems(view: PromptView, group: string, prefix: string): Item[] {
  return view.sections.map((s) => ({
    key: `${prefix}:${s.heading}`, group, title: s.heading,
    what: `${s.final ? 'Written last, from the finished body. ' : ''}`
      + `${s.words ? `${s.words[0]}–${s.words[1]} words. ` : ''}`
      + 'Your content = the fact sheets and locked dataset this section reads (or any text '
      + 'you want to see it written from).',
    system: view.system, instruction: s.instruction,
  }));
}

function Field({ label, value, onChange, rows, edited, onReset, hint }: {
  label: string; value: string; onChange: (v: string) => void; rows: number; edited: boolean;
  onReset: () => void; hint?: string;
}) {
  const [open, setOpen] = useState(true);
  return (
    <Box sx={{ mb: 1.5 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.8, mb: 0.4 }}>
        <Button size="small" onClick={() => setOpen(!open)} sx={{ px: 0.3, color: tokens.ink }}
          endIcon={<ExpandMoreIcon sx={{ transform: open ? 'rotate(180deg)' : 'none' }} />}>
          {label}
        </Button>
        {edited && <Chip size="small" label="edited" color="warning" sx={{ height: 18, fontSize: 10.5 }} />}
        <Typography sx={{ fontSize: 11, color: tokens.muted }}>{fmt(value.length)} characters</Typography>
        {edited && (
          <Button size="small" startIcon={<RestartAltIcon />} onClick={onReset} sx={{ ml: 'auto' }}>
            Reset to PRISM's
          </Button>
        )}
      </Box>
      <Collapse in={open}>
        <TextField fullWidth multiline minRows={rows} maxRows={rows * 3} value={value}
          onChange={(e) => onChange(e.target.value)} helperText={hint}
          InputProps={{ sx: { fontSize: 12.5, fontFamily: 'ui-monospace, Menlo, Consolas, monospace',
            bgcolor: edited ? '#FFFBF0' : '#fff' } }} />
      </Collapse>
    </Box>
  );
}

export default function StudioPrompts({ config, onUsage }: { config: StudioConfig;
  onUsage: () => void }) {
  const [lib, setLib] = useState<PromptLibrary | null>(null);
  const [master, setMaster] = useState<PromptView | null>(null);
  const [templates, setTemplates] = useState<{ id: string; title: string }[]>([]);
  const [templateId, setTemplateId] = useState('');
  const [loadingMaster, setLoadingMaster] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [activeKey, setActiveKey] = useState('');
  const [edits, setEdits] = useState(loadEdits);
  const [files, setFiles] = useState<Attachment[]>([]);
  const [reading, setReading] = useState(false);
  // The first model Sarvam lets this key call, as the Chat starts on.
  const models = usableModels(config);
  const firstUsable = models[0] || config.models[0];
  const [model, setModel] = useState(firstUsable?.id || 'glm5.3');
  const [effort, setEffort] = useState(firstUsable?.default_effort || '');
  const [maxTokens, setMaxTokens] = useState('');
  const [runs, setRuns] = useState<Record<string, Run[]>>({});
  const [shown, setShown] = useState(0);
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState<Mode>('single');
  const [compareIds, setCompareIds] = useState<string[]>(() => savedCompare(usableModels(config)));
  /** Models still answering the latest run. */
  const [liveIds, setLiveIds] = useState<string[]>([]);
  const comparing = mode === 'compare';
  const efforts = comparing ? compareEfforts(models, compareIds) : [];
  const abort = useRef<AbortController | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const promptFileRef = useRef<HTMLInputElement | null>(null);
  const spec = config.models.find((m) => m.id === model);

  useEffect(() => {
    studio.prompts().then(setLib).catch((e) => setErr(errText(e)));
    void camService.templates('cam_prompt').then((t) => {
      setTemplates(t);
      if (t[0]) void loadMaster({ doc_id: t[0].id, title: t[0].title }, t[0].id);
    });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function loadMaster(b: { doc_id?: string; text?: string; title?: string }, id = '') {
    setLoadingMaster(true); setErr(null);
    try {
      setMaster(await studio.masterPrompt(b));
      setTemplateId(id);
    } catch (e) {
      setErr(`The CAM master prompt could not be loaded: ${errText(e)}`);
    } finally {
      setLoadingMaster(false);
    }
  }

  async function loadPromptFile(f: File) {
    setLoadingMaster(true);
    try {
      const a = await studio.readFile(f);
      if (!a.text.trim()) {
        throw new Error(`no text could be read${a.skipped.length
          ? ` (${a.skipped.map((x) => x.reason).join('; ')})` : ''}`);
      }
      await loadMaster({ text: a.text, title: f.name });
    } catch (e) {
      setErr(`${f.name} could not be read: ${errText(e)}`);
      setLoadingMaster(false);
    }
  }

  const items = useMemo<Item[]>(() => {
    if (!lib) return [];
    const base = master?.system || `${lib.cam_system}`;
    return [
      ...(master ? sectionItems(master, `CAM sections — ${master.title}`, 'cam') : []),
      ...sectionItems(lib.irg, 'IRG report sections', 'irg'),
      ...lib.stages.map((s) => ({ key: `stage:${s.id}`, group: 'CAM pipeline stages', title: s.title,
        what: s.what, system: base, instruction: s.template })),
      { key: 'ask', group: 'Assistant', title: 'CAM workbench assistant (Ask)',
        what: "The analyst's open conversation in the CAM workbench. Write your question as the "
          + 'instruction.', system: lib.ask_system, instruction: '' },
    ];
  }, [lib, master]);

  useEffect(() => {
    if (!items.some((i) => i.key === activeKey) && items[0]) setActiveKey(items[0].key);
  }, [items, activeKey]);

  const item = items.find((i) => i.key === activeKey);
  const mine = (item && edits[item.key]) || {};
  const system = mine.system ?? item?.system ?? '';
  const instruction = mine.instruction ?? item?.instruction ?? '';
  const content = mine.content ?? '';
  const itemRuns = (item && runs[item.key]) || [];

  const setEdit = (field: 'system' | 'instruction' | 'content', value: string | undefined) => {
    if (!item) return;
    const next = { ...edits, [item.key]: { ...edits[item.key], [field]: value } };
    setEdits(next);
    saveEdits(next);
  };

  async function addFiles(list: FileList | null) {
    if (!list?.length) return;
    setReading(true);
    for (const f of Array.from(list)) {
      try {
        const a = await studio.readFile(f);
        setFiles((x) => [...x, { ...a, image: undefined }]);
        if (a.skipped.length && !a.chars) {
          setErr(`${f.name} could not be read: ${a.skipped.map((s) => s.reason).join('; ')}`);
        }
      } catch (e) {
        setErr(`${f.name} could not be read: ${errText(e)}`);
      }
    }
    setReading(false);
    onUsage();
  }

  async function run() {
    if (!item || busy) return;
    const fileText = files.filter((a) => a.text.trim()).map((a) =>
      `===== DOCUMENT: ${a.name} =====\n${a.text}`).join('\n\n');
    const user = [fileText, content, instruction].filter((x) => x.trim()).join('\n\n');
    if (!user.trim()) { setErr('Give the prompt something to work on — content or an instruction.'); return; }
    if (comparing && compareIds.length < 2) { setErr('Pick at least two models to compare.'); return; }
    if (maxTokens !== '' && !(Number.isInteger(Number(maxTokens)) && Number(maxTokens) >= 16)) {
      setErr('Max tokens must be a whole number, 16 or more.'); return;
    }
    const key = item.key;
    const edited = system !== item.system || instruction !== item.instruction;
    const at = new Date().toISOString();
    const byId = Object.fromEntries(config.models.map((m) => [m.id, m]));
    const ids = comparing ? compareIds : [model];
    const one = (m: string): ChatTurn => ({ role: 'assistant', content: '', reasoning: '', model: m,
      effort: comparing ? effortFor(byId[m], effort) : effort, at });
    const turn: ChatTurn = comparing
      ? { role: 'assistant', content: '', at, answers: ids.map(one) } : one(model);
    setRuns((r) => ({ ...r, [key]: [{ turn, model: ids.join(','), edited }, ...(r[key] || [])].slice(0, 6) }));
    setShown(0);
    const patch = (slot: number) => (fn: (t: ChatTurn) => ChatTurn) => setRuns((r) => ({
      ...r, [key]: (r[key] || []).map((x, i) => (i !== 0 ? x : { ...x, turn: slot < 0 ? fn(x.turn)
        : { ...x.turn, answers: (x.turn.answers || []).map((a, k) => (k === slot ? fn(a) : a)) } })) }));
    const ctl = new AbortController();
    abort.current = ctl;
    setBusy(true); setErr(null);
    setLiveIds(ids);
    const ask = async (m: string, slot: number) => {
      try {
        await streamInto({ model: m, purpose: 'prompt', system,
          reasoning_effort: comparing ? effortFor(byId[m], effort) : effort,
          max_tokens: maxTokens === '' ? null : Math.min(Number(maxTokens), byId[m]?.max_tokens || Infinity),
          messages: [{ role: 'user', content: user }] }, patch(slot), ctl.signal);
      } finally {
        setLiveIds((l) => l.filter((x) => x !== m));
      }
    };
    try {
      await Promise.all(comparing ? ids.map((m, k) => ask(m, k)) : [ask(model, -1)]);
    } finally {
      setBusy(false);
      setLiveIds([]);
      abort.current = null;
      onUsage();
    }
  }

  if (!lib) return err ? <Alert severity="error" sx={{ m: 2 }}>{err}</Alert>
    : <Box sx={{ p: 3 }}><CircularProgress size={20} /></Box>;
  const groups = [...new Set(items.map((i) => i.group))];
  const current = itemRuns[shown];

  return (
    <Box sx={{ display: 'flex', height: '100%', minHeight: 0 }}>
      {/* The prompt library */}
      <Box sx={{ width: 290, flexShrink: 0, borderRight: `1px solid ${tokens.line}`, bgcolor: '#F7F9FA',
        display: 'flex', flexDirection: 'column' }}>
        <Box sx={{ p: 1.2, borderBottom: `1px solid ${tokens.line}` }}>
          <Typography sx={{ fontSize: 11.5, color: tokens.muted, mb: 0.5 }}>
            CAM master prompt (from the Register)
          </Typography>
          <Box sx={{ display: 'flex', gap: 0.5 }}>
            <Select size="small" fullWidth value={templateId} displayEmpty sx={{ fontSize: 12.5 }}
              onChange={(e) => { const t = templates.find((x) => x.id === e.target.value);
                if (t) void loadMaster({ doc_id: t.id, title: t.title }, t.id); }}
              renderValue={(v) => templates.find((t) => t.id === v)?.title
                || (master ? master.title : templates.length ? 'Choose a prompt' : 'None on the Register')}>
              {templates.map((t) => <MenuItem key={t.id} value={t.id} sx={{ fontSize: 12.5 }}>{t.title}</MenuItem>)}
            </Select>
            <input ref={promptFileRef} type="file" hidden accept=".docx,.doc,.md,.txt,.pdf"
              onChange={(e) => { const f = e.target.files?.[0]; if (f) void loadPromptFile(f);
                e.target.value = ''; }} />
            <Tooltip title="Load a master prompt from a file of your own">
              <IconButton size="small" onClick={() => promptFileRef.current?.click()}>
                <UploadFileIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          </Box>
          {loadingMaster && <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>
            Reading the prompt…</Typography>}
        </Box>
        <Box sx={{ flex: 1, overflowY: 'auto', p: 0.8 }}>
          {groups.map((g) => (
            <Box key={g} sx={{ mb: 1.2 }}>
              <Typography sx={{ fontSize: 11, fontWeight: 700, color: tokens.muted, px: 1, py: 0.4,
                textTransform: 'uppercase', letterSpacing: 0.3 }}>{g}</Typography>
              {items.filter((i) => i.group === g).map((i) => (
                <Box key={i.key} onClick={() => { setActiveKey(i.key); setShown(0); }}
                  sx={{ px: 1, py: 0.55, borderRadius: 1, cursor: 'pointer', fontSize: 12.5,
                    display: 'flex', alignItems: 'center', gap: 0.5,
                    bgcolor: i.key === activeKey ? '#E3EEEC' : 'transparent',
                    '&:hover': { bgcolor: i.key === activeKey ? '#E3EEEC' : '#EDF2F3' } }}>
                  <Box sx={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {i.title}
                  </Box>
                  {(edits[i.key]?.system !== undefined || edits[i.key]?.instruction !== undefined) && (
                    <Box sx={{ width: 6, height: 6, borderRadius: '50%', bgcolor: tokens.warn }} />
                  )}
                </Box>
              ))}
            </Box>
          ))}
        </Box>
      </Box>

      {/* The editor and the run */}
      <Box sx={{ flex: 1, overflowY: 'auto', p: 2, minWidth: 0 }}>
        {err && <Alert severity="warning" onClose={() => setErr(null)} sx={{ mb: 1.5 }}>{err}</Alert>}
        {item && (
          <>
            <Typography sx={{ fontSize: 16, fontWeight: 700 }}>{item.title}</Typography>
            <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 1.5 }}>
              {item.what} This is the prompt PRISM sends; edits here are yours to try and do not
              change the CAMs the desk generates.
            </Typography>
            <Field label="System prompt" value={system} rows={4}
              edited={mine.system !== undefined && system !== item.system}
              onChange={(v) => setEdit('system', v)} onReset={() => setEdit('system', undefined)} />
            <Field label="Instruction" value={instruction} rows={8}
              edited={mine.instruction !== undefined && instruction !== item.instruction}
              onChange={(v) => setEdit('instruction', v)} onReset={() => setEdit('instruction', undefined)}
              hint="Sent after your content, as the pipeline does. Text in {braces} is what PRISM fills in at run time." />
            <Box sx={{ mb: 1.5 }}>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.4 }}>
                <Typography sx={{ fontSize: 12.5, fontWeight: 600 }}>Your content</Typography>
                <input ref={fileRef} type="file" multiple hidden
                  onChange={(e) => { void addFiles(e.target.files); e.target.value = ''; }} />
                <Button size="small" startIcon={reading ? <CircularProgress size={12} /> : <AttachFileIcon />}
                  disabled={reading} onClick={() => fileRef.current?.click()}>Attach documents</Button>
                {files.map((a, j) => (
                  <Chip key={j} size="small" variant="outlined"
                    label={`${a.name} · ${fmt(a.chars)} chars${a.skipped.length ? ` · ${a.skipped.length} not read` : ''}`}
                    onDelete={() => setFiles((x) => x.filter((_, k) => k !== j))} />
                ))}
              </Box>
              <TextField fullWidth multiline minRows={5} maxRows={18} value={content}
                placeholder="Paste fact sheets, a dataset, a draft section, figures — whatever this prompt should work on"
                onChange={(e) => setEdit('content', e.target.value || undefined)}
                InputProps={{ sx: { fontSize: 13 } }} />
            </Box>
            <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', mb: 2 }}>
              <ModeSwitch mode={mode} disabled={busy}
                onChange={(m) => { setMode(m); setEffort(m === 'single'
                  ? config.models.find((x) => x.id === model)?.default_effort || '' : ''); }} />
              {comparing ? (
                <ModelPicker models={models} value={compareIds} onChange={setCompareIds}
                  disabled={busy} />
              ) : (<>
              <Select size="small" value={model} disabled={busy} sx={{ fontSize: 13, minWidth: 190 }}
                onChange={(e) => { const id = String(e.target.value); setModel(id);
                  setEffort(config.models.find((m) => m.id === id)?.default_effort || ''); }}>
                {models.map((m) => (
                  <MenuItem key={m.id} value={m.id}>{m.label}</MenuItem>
                ))}
              </Select>
              {!!spec?.efforts.length && (
                <Select size="small" value={effort} displayEmpty disabled={busy} sx={{ fontSize: 12.5 }}
                  onChange={(e) => setEffort(String(e.target.value))}
                  renderValue={(v) => (v ? `Reasoning: ${effortLabel(String(v))}` : 'Reasoning: model default')}>
                  {!spec.default_effort && <MenuItem value="">model default</MenuItem>}
                  {spec.efforts.map((x) => <MenuItem key={x} value={x}>{effortLabel(x)}</MenuItem>)}
                </Select>
              )}
              </>)}
              {comparing && !!efforts.length && (
                <Tooltip title="Each model runs at this effort where it offers it, otherwise at its own default.">
                  <Select size="small" value={effort} displayEmpty disabled={busy} sx={{ fontSize: 12.5 }}
                    onChange={(e) => setEffort(String(e.target.value))}
                    renderValue={(v) => (v ? `Reasoning: ${effortLabel(String(v))}` : "Reasoning: each model's default")}>
                    <MenuItem value="">each model's default</MenuItem>
                    {efforts.map((x) => <MenuItem key={x} value={x}>{effortLabel(x)}</MenuItem>)}
                  </Select>
                </Tooltip>
              )}
              <TextField size="small" type="number" label="Max tokens" value={maxTokens} sx={{ width: 130 }}
                placeholder={String(spec?.max_tokens || '')} onChange={(e) => setMaxTokens(e.target.value)} />
              {busy ? (
                <Button variant="contained" color="inherit" startIcon={<StopIcon />}
                  onClick={() => abort.current?.abort()}>Stop</Button>
              ) : (
                <Button variant="contained" startIcon={<PlayArrowIcon />} onClick={() => void run()}
                  disabled={reading || (comparing && compareIds.length < 2)}>
                  {!comparing ? 'Run' : compareIds.length < 2 ? 'Pick 2+ models' : `Run on ${compareIds.length} models`}
                </Button>
              )}
              <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                The CAM itself runs on {config.models.find((m) => m.id === 'glm5.3')?.label || 'GLM 5.3'}.
              </Typography>
            </Box>

            {!!itemRuns.length && (
              <Box sx={{ border: `1px solid ${tokens.line}`, borderRadius: 1.5 }}>
                <Tabs value={Math.min(shown, itemRuns.length - 1)} onChange={(_, v) => setShown(v)}
                  variant="scrollable" sx={{ minHeight: 34, borderBottom: `1px solid ${tokens.line}`,
                    '& .MuiTab-root': { minHeight: 34, textTransform: 'none', fontSize: 12 } }}>
                  {itemRuns.map((r, i) => (
                    <Tab key={i} label={`${i === 0 ? 'Latest' : `Run −${i}`} · `
                      + `${r.turn.answers ? `compare ${r.turn.answers.length} models`
                        : config.models.find((m) => m.id === r.model)?.label || r.model}`
                      + `${r.edited ? ' · edited prompt' : " · PRISM's prompt"}`} />
                  ))}
                </Tabs>
                {current?.turn.answers && (
                  <Box sx={{ p: 1.5 }}>
                    <CompareGrid answers={current.turn.answers} live={busy && shown === 0 ? liveIds : []}
                      labelOf={(id) => config.models.find((m) => m.id === id)?.label || id} />
                    {!(busy && shown === 0) && (
                      <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.8 }}>
                        {compareTotal(current.turn.answers)}
                      </Typography>
                    )}
                  </Box>
                )}
                {current && !current.turn.answers && (
                  <Box sx={{ p: 2 }}>
                    {!!current.turn.reasoning && (
                      <Thinking text={current.turn.reasoning} live={busy && shown === 0 && !current.turn.content} />
                    )}
                    {current.turn.content ? <ChatMarkdown text={current.turn.content} />
                      : busy && shown === 0 && !current.turn.reasoning && <CircularProgress size={16} />}
                    {current.turn.error && <Alert severity="error" sx={{ mt: 1 }}>{current.turn.error}</Alert>}
                    {current.turn.notice && <Alert severity="info" sx={{ mt: 1 }}>{current.turn.notice}</Alert>}
                    {current.turn.usage && (
                      <Box sx={{ display: 'flex', alignItems: 'center', mt: 1, color: tokens.muted }}>
                        <Tooltip title="Copy the output"><IconButton size="small"
                          onClick={() => void navigator.clipboard.writeText(current.turn.content)}>
                          <ContentCopyIcon sx={{ fontSize: 15 }} /></IconButton></Tooltip>
                        <Typography sx={{ fontSize: 11.5 }}>
                          {usageLine(current.turn, config.models.find((m) => m.id === current.model)?.label || current.model)}
                        </Typography>
                      </Box>
                    )}
                  </Box>
                )}
              </Box>
            )}
          </>
        )}
      </Box>
    </Box>
  );
}

import { useMemo, useRef, useState } from 'react';
import {
  Alert, Box, Button, Chip, MenuItem, Paper, Select, TextField, Tooltip, Typography,
} from '@mui/material';
import EditNoteIcon from '@mui/icons-material/EditNote';
import StopIcon from '@mui/icons-material/Stop';
import AutoFixHighIcon from '@mui/icons-material/AutoFixHigh';
import { tokens } from '../../theme';
import ChatMarkdown from './ChatMarkdown';
import {
  type CamJob, type ChatTurn, type StudioConfig, camStudio, effortFor, effortLabel, errText,
  streamInto, usableModels,
} from '../../services/studioService';
import {
  CompareGrid, type Mode, ModeSwitch, ModelPicker, compareEfforts, savedCompare,
} from './StudioCompare';

/**
 * The CAM, part by part. Each part ("## " heading) can be reworked: the Admin writes what
 * to change, one Studio model — or several side by side — rewrite that part with the
 * credit team's rules, the part's own instruction, the locked dataset, the reviewed
 * documents and the rest of the CAM, and the Admin keeps the version they want. Every kept
 * rewrite is a new version of the CAM (the history can bring back any earlier one).
 */

/** The same split the server makes (studio_cam.split_parts), so indexes agree. */
export function splitParts(md: string): { heading: string; text: string }[] {
  const re = /^## (?!#)/gm;
  const marks = [...md.matchAll(re)].map((m) => m.index ?? 0);
  if (!marks.length) return md.trim() ? [{ heading: '', text: md.trim() }] : [];
  const out = md.slice(0, marks[0]).trim() ? [{ heading: '', text: md.slice(0, marks[0]).trim() }] : [];
  marks.forEach((at, i) => {
    const block = md.slice(at, marks[i + 1] ?? md.length).trim();
    out.push({ heading: block.split('\n')[0].slice(3).trim(), text: block });
  });
  return out;
}

function PartEditor({ job, index, heading, config, onKept, onUsage }: {
  job: CamJob; index: number; heading: string; config: StudioConfig;
  onKept: (j: CamJob) => void; onUsage: () => void;
}) {
  const models = useMemo(() => usableModels(config), [config]);
  const byId = useMemo(() => Object.fromEntries(models.map((m) => [m.id, m])), [models]);
  const [suggestion, setSuggestion] = useState('');
  const [mode, setMode] = useState<Mode>('single');
  const [model, setModel] = useState(models.find((m) => m.id === 'glm5.3')?.id || models[0]?.id || '');
  const [compareIds, setCompareIds] = useState<string[]>(() => savedCompare(models));
  const [effort, setEffort] = useState(byId[model]?.default_effort || '');
  const [answers, setAnswers] = useState<ChatTurn[]>([]);
  const [live, setLive] = useState<string[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [keeping, setKeeping] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const comparing = mode === 'compare';
  const ids = comparing ? compareIds : [model];
  const efforts = comparing ? compareEfforts(models, compareIds) : byId[model]?.efforts || [];
  const busy = live.length > 0;

  async function rewrite() {
    if (comparing && compareIds.length < 2) { setErr('Pick at least two models to compare.'); return; }
    setErr(null);
    const at = new Date().toISOString();
    setAnswers(ids.map((m) => ({ role: 'assistant', content: '', reasoning: '', model: m,
      effort: comparing ? effortFor(byId[m], effort) : effort, at })));
    setLive(ids);
    const ctl = new AbortController();
    abort.current = ctl;
    await Promise.all(ids.map(async (m, k) => {
      try {
        await streamInto({ model: m, suggestion,
          reasoning_effort: comparing ? effortFor(byId[m], effort) : effort },
        (fn) => setAnswers((list) => list.map((a, i) => (i === k ? fn(a) : a))), ctl.signal,
        camStudio.rewritePath(job.id, index));
      } finally {
        setLive((l) => l.filter((x) => x !== m));
      }
    }));
    abort.current = null;
    onUsage();
  }

  async function keep(i: number) {
    const a = answers[i];
    if (!a?.content) return;
    setKeeping(true); setErr(null);
    try {
      onKept(await camStudio.keepSection(job.id, index, {
        text: a.content, model: a.model || '', suggestion }));
    } catch (e) {
      setErr(`This version could not be kept: ${errText(e)}`);
    } finally {
      setKeeping(false);
    }
  }

  return (
    <Box sx={{ mt: 1.5, p: 1.5, borderRadius: 1.5, bgcolor: '#F4F8F7', border: `1px solid ${tokens.line}` }}>
      <TextField fullWidth multiline minRows={2} maxRows={8} value={suggestion} disabled={busy}
        onChange={(e) => setSuggestion(e.target.value)} label={`What should change in ${heading || 'the title page'}?`}
        placeholder="e.g. Explain why DSCR falls in FY25, cite the bank statements, and keep it under 400 words." />
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', mt: 1.2 }}>
        <ModeSwitch mode={mode} disabled={busy}
          onChange={(m) => { setMode(m); setEffort(m === 'single' ? byId[model]?.default_effort || '' : ''); }} />
        {comparing ? (
          <ModelPicker models={models} value={compareIds} onChange={setCompareIds} disabled={busy} />
        ) : (
          <Select size="small" value={model} disabled={busy} sx={{ fontSize: 13, minWidth: 190 }}
            onChange={(e) => { const id = String(e.target.value); setModel(id);
              setEffort(byId[id]?.default_effort || ''); }}>
            {models.map((m) => <MenuItem key={m.id} value={m.id}>{m.label}</MenuItem>)}
          </Select>
        )}
        {!!efforts.length && (
          <Select size="small" value={effort} displayEmpty disabled={busy} sx={{ fontSize: 12.5 }}
            onChange={(e) => setEffort(String(e.target.value))}
            renderValue={(v) => (v ? `Reasoning: ${effortLabel(String(v))}`
              : comparing ? "Reasoning: each model's default" : 'Reasoning: model default')}>
            {(comparing || !byId[model]?.default_effort) && (
              <MenuItem value="">{comparing ? "each model's default" : 'model default'}</MenuItem>
            )}
            {efforts.map((x) => <MenuItem key={x} value={x}>{effortLabel(x)}</MenuItem>)}
          </Select>
        )}
        {busy ? (
          <Button variant="contained" color="inherit" startIcon={<StopIcon />}
            onClick={() => abort.current?.abort()}>Stop</Button>
        ) : (
          <Button variant="contained" startIcon={<AutoFixHighIcon />} onClick={() => void rewrite()}
            disabled={comparing && compareIds.length < 2}>
            {comparing ? `Rewrite with ${compareIds.length} models` : 'Rewrite this part'}
          </Button>
        )}
      </Box>
      <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.8 }}>
        The model gets the credit team's rules and this part's instruction, the locked dataset,
        the documents as you reviewed them and the rest of the CAM. Nothing changes until you
        pick a version to keep.
      </Typography>
      {err && <Alert severity="warning" sx={{ mt: 1 }} onClose={() => setErr(null)}>{err}</Alert>}
      {!!answers.length && (
        <Box sx={{ mt: 1.5 }}>
          <CompareGrid answers={answers} live={live} labelOf={(id) => byId[id]?.label || id}
            onPick={busy || keeping ? undefined : (i) => void keep(i)} pickLabel="Use this version" />
        </Box>
      )}
    </Box>
  );
}

export default function StudioCamSections({ job, config, onJob, onUsage }: {
  job: CamJob; config: StudioConfig; onJob: (j: CamJob) => void; onUsage: () => void;
}) {
  const parts = useMemo(() => splitParts(job.draft_md || ''), [job.draft_md]);
  const [open, setOpen] = useState<number | null>(null);
  const changed = (heading: string) => (job.changes || [])
    .filter((c) => c.heading === (heading || 'Title'));

  return (
    <Box>
      {parts.map((p, i) => {
        const edits = changed(p.heading);
        return (
          <Paper key={`${i}-${p.heading}`} variant="outlined"
            sx={{ p: 2, mb: 1.5, borderColor: open === i ? tokens.teal : tokens.line }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.5 }}>
              <Typography sx={{ fontSize: 11, color: tokens.muted, fontWeight: 700,
                textTransform: 'uppercase', letterSpacing: 0.4 }}>
                Part {i + 1} of {parts.length}
              </Typography>
              {!!edits.length && (
                <Tooltip title={edits.map((c) => `${new Date(c.at).toLocaleString()} — ${c.by}`
                  + (c.suggestion ? `: ${c.suggestion}` : '')).join('\n')}>
                  <Chip size="small" color="warning" variant="outlined"
                    label={`rewritten ${edits.length}× · last by ${edits[edits.length - 1].by}`} />
                </Tooltip>
              )}
              <Button size="small" sx={{ ml: 'auto' }} startIcon={<EditNoteIcon />}
                variant={open === i ? 'contained' : 'outlined'}
                onClick={() => setOpen(open === i ? null : i)}>
                {open === i ? 'Close' : 'Suggest edits and rewrite'}
              </Button>
            </Box>
            <Box sx={{ fontSize: 13.5 }}><ChatMarkdown text={p.text} /></Box>
            {open === i && (
              <PartEditor job={job} index={i} heading={p.heading} config={config} onUsage={onUsage}
                onKept={(j) => { onJob(j); setOpen(null); }} />
            )}
          </Paper>
        );
      })}
    </Box>
  );
}

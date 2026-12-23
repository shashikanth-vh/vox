import { useState } from 'react';
import {
  Alert, Box, Button, Chip, Collapse, LinearProgress, Paper, Typography,
} from '@mui/material';
import StopIcon from '@mui/icons-material/Stop';
import { tokens } from '../../theme';
import ChatMarkdown from './ChatMarkdown';
import { type CamJob, camActivity, fmt } from '../../services/studioService';

/**
 * Several models, one full CAM each, written side by side. Each card shows its progress
 * and what it spent; when done, its size and parts, a preview, and "Work on this CAM" to
 * open it for section rewrites. Every CAM is kept (Your CAMs) — picking one hides nothing.
 */
export default function StudioCamCompare({ jobs, current, onOpen, onStop }: {
  jobs: CamJob[]; current?: string; onOpen: (j: CamJob) => void; onStop: (j: CamJob) => void;
}) {
  const [preview, setPreview] = useState<string | null>(null);
  const done = jobs.filter((j) => j.status === 'done');
  const secs = (j: CamJob) => Math.round(((j as { finished?: number }).finished || Date.now() / 1000)
    - ((j as { created?: number }).created || 0));
  const fastest = done.length > 1 ? done.reduce((a, b) => (secs(a) <= secs(b) ? a : b)).id : '';
  const tokensOf = (j: CamJob) => (j.usage?.llm?.input_tokens || 0) + (j.usage?.llm?.output_tokens || 0);
  const leanest = done.length > 1 ? done.reduce((a, b) => (tokensOf(a) <= tokensOf(b) ? a : b)).id : '';

  const ground = jobs.find((j) => j.groundwork)?.groundwork;
  return (
    <>
    {ground && (
      <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 1.5 }}>
        Shared groundwork by {ground.engine} — fact sheets, financial dataset and public checks,
        done once for every model: {fmt(ground.usage.calls || 0)} calls ·{' '}
        {fmt(ground.usage.input_tokens || 0)} in · {fmt(ground.usage.output_tokens || 0)} out.
        Each card below counts only that model's writing.
      </Typography>
    )}
    <Box sx={{ display: 'grid', gap: 1.5, mt: 1.5,
      gridTemplateColumns: { xs: '1fr', md: `repeat(${Math.min(jobs.length, 3)}, minmax(0, 1fr))` } }}>
      {jobs.map((j) => {
        const parts = (j.draft_md || '').split(/^## (?!#)/m).length - 1;
        const llm = j.usage?.llm;
        return (
          <Paper key={j.id} variant="outlined" sx={{ p: 1.5, display: 'flex', flexDirection: 'column',
            borderColor: j.id === current ? tokens.teal : tokens.line, borderWidth: j.id === current ? 2 : 1 }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.6, flexWrap: 'wrap' }}>
              <Typography sx={{ fontSize: 14, fontWeight: 700 }}>{j.model_label || j.engine}</Typography>
              {j.id === fastest && <Chip size="small" color="success" variant="outlined" label="fastest" sx={{ height: 18 }} />}
              {j.id === leanest && <Chip size="small" color="info" variant="outlined" label="fewest tokens" sx={{ height: 18 }} />}
              {j.id === current && <Chip size="small" color="primary" label="open below" sx={{ height: 18 }} />}
            </Box>
            {j.status === 'running' && (
              <Box sx={{ mt: 1 }}>
                <Typography sx={{ fontSize: 12 }}>{j.stage}{j.total ? ` — ${j.done} of ${j.total}` : ''}</Typography>
                <LinearProgress variant={j.total ? 'determinate' : 'indeterminate'}
                  value={j.total ? (100 * j.done) / j.total : 0} sx={{ mt: 0.5 }} />
                <Typography sx={{ fontSize: 11, color: tokens.muted, mt: 0.4 }}>{camActivity(j)}</Typography>
              </Box>
            )}
            <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.8 }}>
              {fmt(llm?.calls || 0)} calls · {fmt(llm?.input_tokens || 0)} in · {fmt(llm?.output_tokens || 0)} out
              {j.status !== 'running' ? ` · ${Math.floor(secs(j) / 60)}m ${secs(j) % 60}s` : ''}
            </Typography>
            {j.status === 'done' && (
              <Typography sx={{ fontSize: 12, mt: 0.4 }}>
                {parts} parts · {fmt((j.draft_md || '').length)} characters
              </Typography>
            )}
            {j.status === 'failed' && <Alert severity="error" sx={{ mt: 1, fontSize: 12 }}>{j.error}</Alert>}
            {j.status === 'stopped' && <Alert severity="warning" sx={{ mt: 1, fontSize: 12 }}>{j.error}</Alert>}
            <Box sx={{ display: 'flex', gap: 0.8, mt: 'auto', pt: 1.2 }}>
              {j.status === 'running' && (
                <Button size="small" color="error" variant="outlined" startIcon={<StopIcon />}
                  onClick={() => onStop(j)}>Stop</Button>
              )}
              {j.status === 'done' && (
                <>
                  <Button size="small" variant="contained" disabled={j.id === current}
                    onClick={() => onOpen(j)}>Work on this CAM</Button>
                  <Button size="small" onClick={() => setPreview(preview === j.id ? null : j.id)}>
                    {preview === j.id ? 'Hide preview' : 'Preview'}
                  </Button>
                </>
              )}
            </Box>
            <Collapse in={preview === j.id}>
              <Box sx={{ mt: 1, maxHeight: 460, overflowY: 'auto', borderTop: `1px solid ${tokens.line}`,
                pt: 1, fontSize: 12.5 }}>
                {preview === j.id && <ChatMarkdown text={j.draft_md || ''} />}
              </Box>
            </Collapse>
          </Paper>
        );
      })}
    </Box>
    </>
  );
}

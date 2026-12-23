import { useCallback, useEffect, useState } from 'react';
import {
  Alert, Box, Button, CircularProgress, Paper, Tab, Table, TableBody, TableCell, TableHead,
  TableRow, Tabs, Typography,
} from '@mui/material';
import RefreshIcon from '@mui/icons-material/Refresh';
import { tokens } from '../../theme';
import {
  type StudioConfig, type StudioUsage, type UsageBucket, errText, fmt, loadConfig, studio,
} from '../../services/studioService';
import StudioChat from './StudioChat';
import { LanguageTools, SpeechTools } from './StudioTools';
import StudioPrompts from './StudioPrompts';
import StudioCam from './StudioCam';
import StudioAgents from './StudioAgents';
import { agents } from '../../services/agentsService';
import { useSearchParams } from 'react-router-dom';

/**
 * Studio — the Admin's bench for Sarvam's APIs (GLM and Sarvam's own models), laid out
 * like a chat app: chat with files and voice, PRISM's own prompts to play with, the
 * language and speech APIs, and what every call has spent. Shown only to an Admin on a deployment that has turned it on
 * (the orchestrator answers /v1/studio/config; anything else keeps the tab hidden).
 */

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <Paper variant="outlined" sx={{ p: 1.5, borderColor: tokens.line, minWidth: 150 }}>
      <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>{label}</Typography>
      <Typography sx={{ fontSize: 20, fontWeight: 700 }}>{value}</Typography>
      {sub && <Typography sx={{ fontSize: 11, color: tokens.muted }}>{sub}</Typography>}
    </Paper>
  );
}

function Totals({ b, title }: { b: UsageBucket; title: string }) {
  return (
    <Box sx={{ mb: 2 }}>
      <Typography sx={{ fontSize: 13, fontWeight: 700, mb: 1 }}>{title}</Typography>
      <Box sx={{ display: 'flex', gap: 1.2, flexWrap: 'wrap' }}>
        <Stat label="Tokens" value={fmt(b.total_tokens)}
          sub={`${fmt(b.prompt_tokens)} in · ${fmt(b.completion_tokens)} out`} />
        <Stat label="Reasoning tokens" value={fmt(b.reasoning_tokens)} sub="part of tokens out" />
        <Stat label="Calls" value={fmt(b.calls)} sub={b.failed ? `${b.failed} failed or stopped` : 'none failed'} />
        <Stat label="Characters" value={fmt(b.characters)} sub="translation, speech, documents" />
        <Stat label="Audio" value={`${b.audio_seconds}s`} sub="spoken and transcribed" />
        <Stat label="Pages read" value={fmt(b.pages)} sub="documents through DocRAG" />
      </Box>
    </Box>
  );
}

function UsageView({ usage, models, onRefresh }: { usage: StudioUsage | null;
  models: Record<string, string>; onRefresh: () => void }) {
  if (!usage) return <CircularProgress size={20} />;
  const mine = Object.entries(usage.you.by_model || {});
  return (
    <Box sx={{ p: 2.5, overflowY: 'auto', height: '100%' }}>
      <Box sx={{ display: 'flex', alignItems: 'center', mb: 2 }}>
        <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>
          {usage.kept
            ? `Counted since ${new Date(usage.since).toLocaleString()} — kept on the server, so a refresh, restart or deploy does not reset it.`
            : `Counted since the orchestrator last started (${new Date(usage.since).toLocaleString()}) — this deployment keeps no Studio data folder, so a restart starts the count again.`}
          {' '}Tokens are what Sarvam reported for each call; an answer it reported none for is
          counted as a call only.
        </Typography>
        <Button startIcon={<RefreshIcon />} sx={{ ml: 'auto' }} onClick={onRefresh}>Refresh</Button>
      </Box>
      {usage.write_error && <Alert severity="error" sx={{ mb: 2 }}>{usage.write_error}</Alert>}
      <Totals b={usage.you} title="You" />
      {mine.length > 0 && (
        <Paper variant="outlined" sx={{ mb: 2.5, borderColor: tokens.line }}>
          <Table size="small">
            <TableHead><TableRow>
              {['Model / API', 'Calls', 'Tokens in', 'Tokens out', 'Reasoning', 'Total tokens',
                'Characters', 'Audio', 'Time'].map((h) => <TableCell key={h}>{h}</TableCell>)}
            </TableRow></TableHead>
            <TableBody>
              {mine.map(([m, b]) => (
                <TableRow key={m}>
                  <TableCell>{models[m] || m}</TableCell>
                  <TableCell>{b.calls}{b.failed ? ` (${b.failed} failed)` : ''}</TableCell>
                  <TableCell>{fmt(b.prompt_tokens)}</TableCell>
                  <TableCell>{fmt(b.completion_tokens)}</TableCell>
                  <TableCell>{fmt(b.reasoning_tokens)}</TableCell>
                  <TableCell><b>{fmt(b.total_tokens)}</b></TableCell>
                  <TableCell>{fmt(b.characters)}</TableCell>
                  <TableCell>{b.audio_seconds}s</TableCell>
                  <TableCell>{Math.round(b.seconds)}s</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Paper>
      )}
      <Totals b={usage.everyone} title="Everyone using Studio" />
      {usage.people.length > 1 && (
        <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 2 }}>
          {usage.people.map((p) => `${p.who}: ${fmt(p.total_tokens)} tokens, ${p.calls} calls`).join(' · ')}
        </Typography>
      )}
      <Typography sx={{ fontSize: 13, fontWeight: 700, mb: 1 }}>Recent calls</Typography>
      <Paper variant="outlined" sx={{ borderColor: tokens.line, overflowX: 'auto' }}>
        <Table size="small">
          <TableHead><TableRow>
            {['When', 'Who', 'API', 'Model', 'In', 'Out', 'Reasoning', 'Total', 'Chars', 'Audio',
              'Time', 'Result'].map((h) => <TableCell key={h}>{h}</TableCell>)}
          </TableRow></TableHead>
          <TableBody>
            {usage.recent.map((r, i) => (
              <TableRow key={i}>
                <TableCell sx={{ whiteSpace: 'nowrap' }}>{new Date(r.at).toLocaleTimeString()}</TableCell>
                <TableCell>{r.who}</TableCell>
                <TableCell>{r.api}</TableCell>
                <TableCell>{models[r.model] || r.model}</TableCell>
                <TableCell>{fmt(r.prompt_tokens)}</TableCell>
                <TableCell>{fmt(r.completion_tokens)}</TableCell>
                <TableCell>{fmt(r.reasoning_tokens)}</TableCell>
                <TableCell><b>{fmt(r.total_tokens)}</b></TableCell>
                <TableCell>{fmt(r.characters)}</TableCell>
                <TableCell>{r.audio_seconds ? `${r.audio_seconds}s` : ''}</TableCell>
                <TableCell>{r.seconds}s</TableCell>
                <TableCell sx={{ color: r.ok ? tokens.ok : tokens.bad, maxWidth: 320 }}>
                  {r.ok ? 'ok' : r.error || 'failed'}
                </TableCell>
              </TableRow>
            ))}
            {!usage.recent.length && (
              <TableRow><TableCell colSpan={12} sx={{ color: tokens.muted }}>No calls yet.</TableCell></TableRow>
            )}
          </TableBody>
        </Table>
      </Paper>
    </Box>
  );
}

export default function StudioPage() {
  const [config, setConfig] = useState<StudioConfig | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [params] = useSearchParams();
  // Tabs: 0 Chat · 1 Prompts · 2 CAM · 3 Language · 4 Speech · 5 Usage · 6 Agents.
  // The inbox's "needs you" link opens Agents on the company; ?tab=cam opens CAM.
  const [tab, setTab] = useState(params.get('tab') === 'agents' ? 6
    : params.get('tab') === 'cam' ? 2 : 0);
  const [usage, setUsage] = useState<StudioUsage | null>(null);
  // The Agents tab shows only where the deployment turned the agents on.
  const [agentsOn, setAgentsOn] = useState(false);
  useEffect(() => { agents.catalogue().then(() => setAgentsOn(true)).catch(() => setAgentsOn(false)); },
    []);

  const load = useCallback(() => {
    setFailed(null);
    void loadConfig(true).then((c) => {
      if (c) { setConfig(c); setUsage(c.usage); }
      else setFailed('Studio did not answer — the server may be restarting, or this deployment '
        + 'has not turned Studio on.');
    });
  }, []);
  useEffect(load, [load]);

  const refreshUsage = useCallback(() => {
    studio.usage().then(setUsage).catch((e) => setFailed(errText(e)));
  }, []);

  if (failed && !config) {
    return (
      <Alert severity="info" sx={{ m: 2 }}
        action={<Button color="inherit" size="small" onClick={load}>Try again</Button>}>
        {failed}
      </Alert>
    );
  }
  if (!config) return <Box sx={{ p: 3 }}><CircularProgress size={22} /></Box>;
  const names = Object.fromEntries(config.models.map((m) => [m.id, m.label]));
  const you = usage?.you;

  return (
    <Paper variant="outlined" sx={{ height: 'calc(100vh - 128px)', minHeight: 540, display: 'flex',
      flexDirection: 'column', overflow: 'hidden', borderColor: tokens.line }}>
      <Box sx={{ display: 'flex', alignItems: 'center', borderBottom: `1px solid ${tokens.line}`,
        px: 1.5 }}>
        <Typography sx={{ fontWeight: 800, fontSize: 15, mr: 2 }}>✨ Studio</Typography>
        <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ minHeight: 40,
          '& .MuiTab-root': { minHeight: 40, textTransform: 'none', fontSize: 13 } }}>
          <Tab label="Chat" />
          <Tab label="Prompts" />
          <Tab label="CAM" />
          <Tab label="Language" />
          <Tab label="Speech" />
          <Tab label="Usage" />
          {agentsOn && <Tab label="Agents" />}
        </Tabs>
        {you && (
          <Typography sx={{ ml: 'auto', fontSize: 12, color: tokens.muted, cursor: 'pointer',
            display: { xs: 'none', sm: 'block' } }} onClick={() => setTab(5)}>
            Your usage: <b>{fmt(you.total_tokens)}</b> tokens · {fmt(you.characters)} characters ·{' '}
            {you.calls} calls
          </Typography>
        )}
      </Box>
      {!config.sarvam_configured && (
        <Alert severity="error" sx={{ borderRadius: 0 }}>
          The orchestrator has no Sarvam key (SARVAM_API_KEY) — every call will be refused.
        </Alert>
      )}
      <Box sx={{ flex: 1, minHeight: 0 }}>
        {/* The chat stays mounted across tabs, so an answer keeps streaming meanwhile. */}
        <Box sx={{ height: '100%', display: tab === 0 ? 'block' : 'none' }}>
          <StudioChat config={config} onUsage={refreshUsage} />
        </Box>
        {/* Prompts stays mounted too: a run keeps streaming, and its runs are kept. */}
        <Box sx={{ height: '100%', display: tab === 1 ? 'block' : 'none' }}>
          <StudioPrompts config={config} onUsage={refreshUsage} />
        </Box>
        {/* CAM stays mounted: its upload and progress keep going on another tab. */}
        <Box sx={{ height: '100%', display: tab === 2 ? 'block' : 'none' }}>
          <StudioCam config={config} onUsage={refreshUsage} />
        </Box>
        {tab === 3 && <Box sx={{ p: 2, overflowY: 'auto', height: '100%' }}>
          <LanguageTools config={config} onUsage={refreshUsage} /></Box>}
        {tab === 4 && <Box sx={{ p: 2, overflowY: 'auto', height: '100%' }}>
          <SpeechTools config={config} onUsage={refreshUsage} /></Box>}
        {tab === 5 && <UsageView usage={usage} models={names} onRefresh={refreshUsage} />}
        {tab === 6 && agentsOn && <StudioAgents initialEntity={params.get('entity')} />}
      </Box>
    </Paper>
  );
}

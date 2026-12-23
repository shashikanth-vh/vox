import {
  Alert, Box, Button, Chip, CircularProgress, IconButton, ToggleButton, ToggleButtonGroup,
  Tooltip, Typography,
} from '@mui/material';
import CheckIcon from '@mui/icons-material/Check';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import VolumeUpIcon from '@mui/icons-material/VolumeUp';
import { tokens } from '../../theme';
import ChatMarkdown from './ChatMarkdown';
import { Thinking, usageLine } from './StudioChat';
import { getSession } from '../../auth/session';
import { type ChatTurn, type StudioModel, fmt } from '../../services/studioService';

/**
 * Compare — one message to the models the Admin picks, all at once, their answers side by side. Shared by
 * the Chat and the Prompts tabs: each model's answer is its own streamed call (and its
 * own line in the usage ledger), so one slow or failing model never holds up the rest.
 */

export type Mode = 'single' | 'compare';

export function ModeSwitch({ mode, onChange, disabled }: { mode: Mode;
  onChange: (m: Mode) => void; disabled?: boolean }) {
  return (
    <ToggleButtonGroup size="small" exclusive value={mode} disabled={disabled}
      onChange={(_, v) => v && onChange(v as Mode)}
      sx={{ '& .MuiToggleButton-root': { textTransform: 'none', fontSize: 12.5, py: 0.3, px: 1.2 } }}>
      <ToggleButton value="single">Single model</ToggleButton>
      <Tooltip title="Send the same message to the models you pick and see every answer side by side">
        <ToggleButton value="compare">Compare</ToggleButton>
      </Tooltip>
    </ToggleButtonGroup>
  );
}

// The Admin's own pick of models to compare, kept in this browser. Nothing is chosen for
// them: a first comparison starts empty and asks.
const pickKey = () => `prism.studio.compare.${getSession()?.email || 'anon'}`;

/** The models this Admin last chose to compare — only those that still exist and that
 * Sarvam still lets this key call. Empty the first time. */
export function savedCompare(models: StudioModel[]): string[] {
  try {
    const ids = JSON.parse(localStorage.getItem(pickKey()) || '[]') as string[];
    return ids.filter((id) => models.some((m) => m.id === id && m.available !== false));
  } catch {
    return [];
  }
}

export function saveCompare(ids: string[]): void {
  try { localStorage.setItem(pickKey(), JSON.stringify(ids)); } catch { /* storage blocked */ }
}

/** Every Studio model as a chip: click to add it to the comparison or take it out. A model
 * this key may not call is shown, greyed, with the reason — not hidden. */
export function ModelPicker({ models, value, onChange, disabled }: { models: StudioModel[];
  value: string[]; onChange: (ids: string[]) => void; disabled?: boolean }) {
  const toggle = (id: string) => {
    // Kept in the order the models are listed, so the columns do not shuffle as you pick.
    const next = value.includes(id) ? value.filter((x) => x !== id)
      : models.map((m) => m.id).filter((x) => x === id || value.includes(x));
    saveCompare(next);
    onChange(next);
  };
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.6, flexWrap: 'wrap' }}>
      <Typography sx={{ fontSize: 12, color: value.length < 2 ? tokens.warn : tokens.muted }}>
        {value.length < 2 ? `Pick ${value.length ? 'one more model' : 'the models to compare'}:`
          : `Comparing ${value.length}:`}
      </Typography>
      {models.map((m) => {
        const picked = value.includes(m.id);
        const blocked = m.available === false;
        return (
          <Tooltip key={m.id} title={blocked ? m.access_note
            : `${m.note}${m.images ? ' · reads images' : ''} · ${fmt(m.context)} context`}>
            {/* span: a disabled chip still shows why */}
            <span>
              <Chip size="small" label={m.label} disabled={disabled || blocked}
                clickable={!disabled && !blocked} onClick={() => toggle(m.id)}
                color={picked ? 'primary' : 'default'} variant={picked ? 'filled' : 'outlined'}
                icon={picked ? <CheckIcon sx={{ fontSize: 15 }} /> : undefined}
                sx={{ fontSize: 12, fontWeight: picked ? 700 : 500 }} />
            </span>
          </Tooltip>
        );
      })}
    </Box>
  );
}

/** The effort choices a comparison offers: every effort any chosen model takes. */
export function compareEfforts(models: StudioModel[], ids: string[]): string[] {
  const seen: string[] = [];
  for (const id of ids) {
    for (const e of models.find((m) => m.id === id)?.efforts || []) if (!seen.includes(e)) seen.push(e);
  }
  return seen;
}

/** Marks the fastest answer and the one that spent fewest tokens, once all are in. A
 * failed or stopped answer is ranked on nothing, only answers Sarvam counted are ranked on
 * tokens, and a mark needs at least two answers in the running — "fastest" of one is not
 * a comparison. */
export function standouts(answers: ChatTurn[]): { fastest: number; leanest: number } {
  const done = answers.map((a, i) => ({ a, i })).filter(({ a }) => !a.error && a.content && a.usage);
  const counted = done.filter(({ a }) => a.usage?.reported);
  const least = (list: typeof done, by: (a: ChatTurn) => number) => (list.length < 2 ? -1
    : list.reduce((best, x) => (by(x.a) < by(best.a) ? x : best)).i);
  return {
    fastest: least(done, (a) => a.usage?.seconds ?? Infinity),
    leanest: least(counted, (a) => a.usage?.total_tokens ?? Infinity),
  };
}

export function CompareGrid({ answers, live, labelOf, onReadAloud, onPick, pickLabel }: {
  answers: ChatTurn[];
  /** Models whose answer is still streaming. */
  live: string[];
  labelOf: (id: string) => string; onReadAloud?: (text: string) => void;
  /** An action on a finished answer (a CAM part: "Use this version"). */
  onPick?: (i: number) => void; pickLabel?: string }) {
  const settled = !answers.some((a) => live.includes(a.model || ''));
  const { fastest, leanest } = settled && answers.length > 1
    ? standouts(answers) : { fastest: -1, leanest: -1 };
  return (
    <Box sx={{ display: 'grid', gap: 1.5, overflowX: 'auto', pb: 0.5,
      gridTemplateColumns: `repeat(${answers.length}, minmax(300px, 1fr))` }}>
      {answers.map((a, i) => {
        const running = live.includes(a.model || '');
        const label = labelOf(a.model || '');
        return (
          <Box key={`${a.model}-${i}`} sx={{ border: `1px solid ${tokens.line}`, borderRadius: 2,
            bgcolor: '#fff', display: 'flex', flexDirection: 'column', minWidth: 0 }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.6, px: 1.5, py: 0.8,
              borderBottom: `1px solid ${tokens.line}`, bgcolor: '#F7F9FA',
              borderTopLeftRadius: 8, borderTopRightRadius: 8 }}>
              <Typography sx={{ fontSize: 13, fontWeight: 700 }}>{label}</Typography>
              {a.effort && <Typography sx={{ fontSize: 11, color: tokens.muted }}>effort {a.effort}</Typography>}
              {running && <CircularProgress size={14} thickness={5} sx={{ ml: 0.5 }} />}
              <Box sx={{ ml: 'auto', display: 'flex', gap: 0.5 }}>
                {i === fastest && <Chip size="small" color="success" variant="outlined" label="fastest"
                  sx={{ height: 18, fontSize: 10.5 }} />}
                {i === leanest && <Chip size="small" color="info" variant="outlined" label="fewest tokens"
                  sx={{ height: 18, fontSize: 10.5 }} />}
              </Box>
            </Box>
            <Box sx={{ px: 1.5, py: 1, flex: 1, fontSize: 13.5, minWidth: 0 }}>
              {!!a.reasoning && <Thinking text={a.reasoning} live={running && !a.content} />}
              {a.content ? <ChatMarkdown text={a.content} />
                : running && !a.reasoning && <CircularProgress size={16} />}
              {a.error && <Alert severity="error" sx={{ mt: 1, fontSize: 12.5 }}>{a.error}</Alert>}
              {a.notice && <Alert severity="info" sx={{ mt: 1, fontSize: 12.5, whiteSpace: 'pre-wrap' }}>
                {a.notice}</Alert>}
            </Box>
            {!running && (a.content || a.usage) && (
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.3, px: 1, py: 0.5,
                borderTop: `1px solid ${tokens.line}`, color: tokens.muted }}>
                {a.content && (
                  <Tooltip title="Copy"><IconButton size="small"
                    onClick={() => void navigator.clipboard.writeText(a.content)}>
                    <ContentCopyIcon sx={{ fontSize: 15 }} /></IconButton></Tooltip>
                )}
                {a.content && onReadAloud && (
                  <Tooltip title="Read aloud (Sarvam Bulbul)"><IconButton size="small"
                    onClick={() => onReadAloud(a.content)}>
                    <VolumeUpIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                )}
                {onPick && a.content && !a.error && (
                  <Button size="small" variant="contained" sx={{ mr: 0.5, py: 0.1 }}
                    onClick={() => onPick(i)}>{pickLabel || 'Use this'}</Button>
                )}
                <Typography sx={{ fontSize: 11, ml: 0.5 }}>
                  {/* The card names the model already; the line carries the numbers. */}
                  {usageLine({ ...a, effort: undefined }, '').replace(/^ · /, '')}
                </Typography>
              </Box>
            )}
          </Box>
        );
      })}
    </Box>
  );
}

/** One line under a comparison: what all its answers spent together. */
export function compareTotal(answers: ChatTurn[]): string {
  const counted = answers.filter((a) => a.usage?.reported);
  const total = counted.reduce((n, a) => n + (a.usage?.total_tokens || 0), 0);
  const missing = answers.length - counted.length;
  return `${answers.length} models · ${fmt(total)} tokens together`
    + (missing ? ` · ${missing} without a count` : '');
}

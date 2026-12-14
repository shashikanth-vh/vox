import { useMemo, useState } from 'react';
import { Box, Button, Stack, TextField, Typography } from '@mui/material';
import InteractionRow from './InteractionRow';
import type { Interaction } from '../../services/interactionService';
import { tokens } from '../../theme';

const LATEST = 8;

/**
 * A company's or a lead's interactions: the latest eight, then "Show all N" — and, once
 * there are more than eight (mail reading files many), a search over who, type, lender
 * and what was said. Searching always looks through every interaction.
 */
export default function InteractionList({ ints, leadBadge, empty }: {
  ints: Interaction[]; leadBadge?: boolean; empty: React.ReactNode;
}) {
  const [all, setAll] = useState(false);
  const [q, setQ] = useState('');
  const shown = useMemo(() => {
    const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return all ? ints : ints.slice(0, LATEST);
    return ints.filter((i) => {
      const hay = [i.notes, i.fullNotes, i.person, i.interactionType, i.lenderName, i.source, i.direction,
        i.nextAction, i.occurredAt, i.outcome].filter(Boolean).join(' ').toLowerCase();
      return words.every((w) => hay.includes(w));
    });
  }, [ints, all, q]);
  if (!ints.length) return <>{empty}</>;
  const searching = !!q.trim();
  return (
    <Box>
      {ints.length > LATEST && (
        <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }}>
          <TextField size="small" fullWidth placeholder={`Search all ${ints.length} — who, lender, subject, what was said`}
            value={q} onChange={(e) => setQ(e.target.value)} inputProps={{ 'aria-label': 'Search interactions' }} />
        </Stack>
      )}
      <Box sx={{ borderLeft: `2px solid ${tokens.line}`, pl: 1.5 }}>
        {shown.map((i) => <InteractionRow key={i.interactionId} i={i} leadBadge={leadBadge} />)}
        {searching && !shown.length && (
          <Typography sx={{ fontSize: 12, color: tokens.muted }}>Nothing matches “{q.trim()}”.</Typography>
        )}
      </Box>
      {!searching && ints.length > LATEST && (
        <Button size="small" sx={{ mt: 0.5 }} onClick={() => setAll((v) => !v)}>
          {all ? `Show the latest ${LATEST}` : `Show all ${ints.length}`}
        </Button>
      )}
      {searching && <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>{shown.length} of {ints.length} match</Typography>}
    </Box>
  );
}

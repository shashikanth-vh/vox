/**
 * A file that needs a password to open (release 440).
 *
 * PRISM cannot show or read a locked file. A person types its password once; the
 * Register makes an unlocked copy, which takes the file's place, and keeps the file as
 * it came behind it. The password is sent once and is not stored anywhere — not here
 * either: it lives in this field until the request returns.
 */
import React, { useState } from 'react';
import { Box, Button, Stack, TextField, Typography } from '@mui/material';
import LockOutlinedIcon from '@mui/icons-material/LockOutlined';
import { tokens } from '../../theme';
import { documentsService } from '../../services/documentsService';

const KIND: Record<string, string> = { pdf: 'PDF', office: 'Excel or Word file', zip: 'zip' };

export function LockedFile({ docId, kind, onUnlocked, wide }: {
  docId: string; kind?: string; onUnlocked: () => void; wide?: boolean;
}) {
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const unlock = async () => {
    if (!password || busy) return;
    setBusy(true); setErr(null);
    const r = await documentsService.unlock(docId, password);
    setBusy(false);
    if (!r.ok) { setErr(r.error || 'The file could not be unlocked.'); return; }
    setPassword('');
    onUnlocked();
  };
  return (
    <Box component="form" onSubmit={(ev: React.FormEvent) => { ev.preventDefault(); void unlock(); }}
      sx={{ p: wide ? 2.5 : 1.25, borderRadius: 1.5, bgcolor: '#FBF4E3', border: '1px solid #E8D9A8',
        width: '100%', maxWidth: wide ? 460 : undefined }}>
      <Stack direction="row" spacing={1} alignItems="flex-start">
        <LockOutlinedIcon sx={{ fontSize: 18, color: '#8A5D0F', mt: 0.2 }} />
        <Typography sx={{ fontSize: 13 }}>
          <b>This {KIND[kind || ''] || 'file'} is locked with a password.</b> PRISM cannot show it or read it
          until it is unlocked. If the customer gave the password, type it here.
        </Typography>
      </Stack>
      <Stack direction={wide ? { xs: 'column', sm: 'row' } : 'column'} spacing={1} sx={{ mt: 1.25 }}
        alignItems={wide ? { sm: 'flex-start' } : 'stretch'}>
        <TextField size="small" type="password" label="The file's password" value={password} fullWidth
          autoComplete="off" error={!!err} helperText={err || undefined}
          InputProps={{ readOnly: busy }}     // not disabled: the field keeps the keyboard's focus for a second try
          onChange={(ev) => { setPassword(ev.target.value); if (err) setErr(null); }}
          inputProps={{ 'aria-label': "The file's password", maxLength: 128, spellCheck: false }} />
        <Button type="submit" variant="contained" disabled={!password || busy}
          sx={{ whiteSpace: 'nowrap', minHeight: 40, flexShrink: 0 }}>
          {busy ? 'Unlocking…' : 'Unlock file'}
        </Button>
      </Stack>
      <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.75 }}>
        PRISM keeps an unlocked copy in this file's place and the locked file behind it. The password is used once
        and is not stored.
      </Typography>
    </Box>
  );
}

/** A file that came locked and has been opened: said plainly, with how. */
export function CameLocked({ how }: { how: string }) {
  return (
    <Box sx={{ p: 1, borderRadius: 1.5, bgcolor: '#F0F8F6', border: `1px solid ${tokens.line}` }}>
      <Typography sx={{ fontSize: 12.5 }}>
        This file came locked. PRISM opened it with {how} and keeps this unlocked copy; the locked file is kept
        behind it. The password is not stored.
      </Typography>
    </Box>
  );
}

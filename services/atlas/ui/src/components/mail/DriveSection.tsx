import { useState } from 'react';
import { Alert, Box, Button, Chip, Link, Stack, TextField, Typography } from '@mui/material';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../../auth/AuthContext';
import { requestGoogleCode } from '../../auth/googleIdentity';
import { GOOGLE_SSO_CLIENT_ID } from '../../api/axiosClient';
import { DRIVE_SCOPE, docSummary, driveService, when, type DriveStatus } from '../../services/mailboxService';

/**
 * My Drive — a person's connection to the Drive reader, inside the My mailbox dialog.
 *
 * Not connected: the link of the folder that holds one folder per customer (in My
 * Drive or a Shared Drive), then Connect — Google's consent screen asks once for
 * read-only Drive. Connected: the folder, what was read and filed, folders waiting
 * for someone to say which company they are, more folders, Read now, Disconnect.
 * A folder may hold customers directly, or as groups and containers ("01 Customer
 * Groups / Srichakra / Srichakra Polymers") — the reader finds the company folders.
 */
export default function DriveSection({ open }: { open: boolean }) {
  const { user, session } = useAuth();
  const qc = useQueryClient();
  const [folder, setFolder] = useState('');
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<'connect' | 'folder' | 'disconnect' | 'read' | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const { data: st, isLoading } = useQuery({
    queryKey: ['drive', 'me'],
    queryFn: async () => { const r = await driveService.me(); if (!r.ok) throw new Error(r.error); return r.data as DriveStatus; },
    enabled: open,
    refetchInterval: open ? 15_000 : false,
  });
  const refresh = () => void qc.invalidateQueries({ queryKey: ['drive'] });

  const connect = async (given?: string) => {
    const target = (given ?? folder).trim();
    setErr(null); setNote(null); setBusy('connect');
    try {
      if (!target) throw new Error('Paste the link of your customers folder first.');
      const clientId = st?.client_id || GOOGLE_SSO_CLIENT_ID;
      if (!clientId) throw new Error('Google sign-in is not configured on this server (GOOGLE_SSO_CLIENT_ID).');
      const code = await requestGoogleCode(clientId, DRIVE_SCOPE, session?.email);
      const r = await driveService.connect(code, target, user.full);
      if (!r.ok) throw new Error(r.error);
      setNote('Connected. Reading your customer folders in the background; the first pass takes a few minutes.');
      setFolder(''); refresh();
    } catch (e: any) { setErr(e?.message || String(e)); } finally { setBusy(null); }
  };
  const addFolder = async () => {
    setErr(null); setBusy('folder');
    const r = await driveService.addFolder(folder.trim());
    setBusy(null);
    if (!r.ok) { setErr(r.error || 'That folder could not be used.'); return; }
    setEditing(false); setFolder(''); setNote('Folder added. Reading it now.'); refresh();
  };
  const removeFolder = async (id: string, name: string) => {
    if (!confirm(`Stop reading \u201c${name}\u201d? What was filed from it stays.`)) return;
    setErr(null); setBusy('folder');
    const r = await driveService.removeFolder(id);
    setBusy(null);
    if (!r.ok) { setErr(r.error || 'Could not remove it.'); return; }
    refresh();
  };
  const disconnect = async () => {
    setErr(null); setBusy('disconnect');
    const r = await driveService.disconnect();
    setBusy(null);
    if (!r.ok) setErr(r.error || 'Could not disconnect.');
    else { setNote('Disconnected. Nothing more is read; what was filed stays in the Data Registers.'); refresh(); }
  };
  const readNow = async () => {
    setErr(null); setBusy('read');
    const r = await driveService.readNow();
    setBusy(null);
    if (!r.ok) setErr(r.error || 'Could not start.'); else setNote('Reading now. Counts refresh in a moment.');
    refresh();
  };

  const connected = !!st?.connected;
  const folderField = (
    <TextField size="small" fullWidth id="drive-folder" label="Customers folder link"
      placeholder="https://drive.google.com/drive/folders/…" value={folder}
      onChange={(e) => setFolder(e.target.value)}
      helperText="The folder that holds your customer folders (directly, or grouped) — in My Drive or a Shared Drive." />
  );

  return (
    <Box>
      <Typography sx={{ fontSize: 14, fontWeight: 700, mb: 1 }}>My Drive</Typography>
      {isLoading && !st && <Typography sx={{ fontSize: 13 }}>Checking…</Typography>}
      {st && !st.enabled && <Alert severity="info" sx={{ fontSize: 12.5 }}>The Drive reader is switched off on this server.</Alert>}
      {st && st.enabled && !connected && (
        <Stack spacing={1.25}>
          <Typography sx={{ fontSize: 13.5 }}>
            PRISM can read your customer folders in Drive, <b>read-only</b>, and file each customer's documents in
            that company's Data Register. A file the register already holds (from e-mail, or a colleague's Drive)
            is not copied again. Nothing outside the folder you name is read.
          </Typography>
          {folderField}
          {!st.configured && (
            <Alert severity="warning" sx={{ fontSize: 12.5 }}>
              The server has no Google client secret yet (PULSE_GOOGLE_CLIENT_SECRET), so Connect cannot finish. Ask the Admin.
            </Alert>
          )}
          <Box>
            <Button variant="contained" size="small" onClick={() => void connect()} disabled={!!busy || !st.configured || !folder.trim()}>
              {busy === 'connect' ? 'Waiting for Google…' : 'Connect my Drive'}
            </Button>
          </Box>
        </Stack>
      )}
      {st && connected && (
        <Stack spacing={1.25}>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
            <Chip size="small" label={st.status === 'reconnect' ? 'Needs reconnect' : 'Connected'}
              color={st.status === 'reconnect' ? 'error' : 'success'} variant="outlined" />
            <Typography sx={{ fontSize: 12.5, color: 'text.secondary' }}>connected {when(st.connected_at)}</Typography>
          </Stack>
          <Box>
            <Typography sx={{ fontSize: 12, color: 'text.secondary', mb: 0.25 }}>Folders read</Typography>
            {(st.roots?.length ? st.roots : st.root ? [st.root] : []).map((r, _i, all) => (
              <Stack key={r.id} direction="row" spacing={1} alignItems="center">
                <Typography sx={{ fontSize: 13 }}>
                  📁 {r.link ? <Link href={r.link} target="_blank" rel="noreferrer">{r.name}</Link> : r.name}
                </Typography>
                {all.length > 1 && (
                  <Button size="small" color="inherit" sx={{ minWidth: 0, fontSize: 11.5 }} disabled={!!busy}
                    onClick={() => void removeFolder(r.id, r.name)}>Stop reading</Button>
                )}
              </Stack>
            ))}
          </Box>
          {st.error && <Alert severity="error" sx={{ fontSize: 12.5 }}>{st.error}</Alert>}
          <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: 1 }}>
            {[['Last read', when(st.last_run)], ['Customer folders', String(st.folders?.seen ?? 0)],
              ['Matched', String(st.folders?.mapped ?? 0)], ['Waiting for you', String(st.waiting ?? 0)],
              ['Files read', String(st.counts?.files ?? 0)], ['Errors', String(st.counts?.errors ?? 0)]].map(([k, v]) => (
              <Box key={k} sx={{ border: '1px solid', borderColor: 'divider', borderRadius: 1.5, p: 1 }}>
                <Typography sx={{ fontSize: 10.5, textTransform: 'uppercase', letterSpacing: '.04em', color: 'text.secondary' }}>{k}</Typography>
                <Typography sx={{ fontSize: 14, fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>{v}</Typography>
              </Box>
            ))}
          </Box>
          {docSummary(st.counts?.documents) && (
            <Typography sx={{ fontSize: 12.5, color: 'text.secondary' }}>Documents: {docSummary(st.counts?.documents)}</Typography>
          )}
          {st.last_pass?.note && <Typography sx={{ fontSize: 12.5, color: 'text.secondary' }}>{st.last_pass.note}</Typography>}
          {(st.waiting ?? 0) > 0 && (
            <Typography sx={{ fontSize: 12.5, color: 'text.secondary' }}>
              Folders whose company could not be told from the name wait under Tools → Mail review queue.
            </Typography>
          )}
          {editing && (
            <Stack direction="row" spacing={1} alignItems="flex-start">
              {folderField}
              <Button size="small" variant="contained" onClick={addFolder} disabled={!!busy || !folder.trim()} sx={{ mt: 0.5 }}>
                {busy === 'folder' ? 'Saving…' : 'Add'}
              </Button>
            </Stack>
          )}
          <Stack direction="row" spacing={1} flexWrap="wrap">
            {st.status !== 'reconnect' && (
              <Button size="small" onClick={readNow} disabled={!!busy || !!st.reading}>
                {st.reading ? 'Reading…' : busy === 'read' ? 'Starting…' : 'Read now'}
              </Button>
            )}
            {!editing && <Button size="small" onClick={() => setEditing(true)} disabled={!!busy}>Add another folder</Button>}
            {st.status === 'reconnect' && (
              <Button size="small" variant="contained" disabled={!!busy} onClick={() => void connect(st.root?.id || '')}>
                Reconnect my Drive
              </Button>
            )}
            <Box sx={{ flex: 1 }} />
            <Button size="small" color="error" onClick={disconnect} disabled={!!busy}>
              {busy === 'disconnect' ? 'Disconnecting…' : 'Disconnect Drive'}
            </Button>
          </Stack>
        </Stack>
      )}
      {note && <Alert severity="success" sx={{ mt: 1.25, fontSize: 12.5 }}>{note}</Alert>}
      {err && <Alert severity="error" sx={{ mt: 1.25, fontSize: 12.5 }}>{err}</Alert>}
    </Box>
  );
}

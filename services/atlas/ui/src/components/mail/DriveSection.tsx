import { useState } from 'react';
import { Alert, Box, Button, Chip, Link, Stack, TextField, Typography } from '@mui/material';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../../auth/AuthContext';
import { pickDriveFolders, requestGoogleCode } from '../../auth/googleIdentity';
import { GOOGLE_SSO_CLIENT_ID } from '../../api/axiosClient';
import { DRIVE_SCOPE, docSummary, driveService, when, type DriveStatus } from '../../services/mailboxService';

/**
 * My Drive — a person's connection to the Drive reader, inside the My mailbox dialog.
 *
 * Connect my Drive asks Google once for read-only Drive; then Google's own folder
 * picker opens and the person ticks the folders that hold their customers — one or
 * several, in My Drive, a Shared drive or Shared with me. Choose folders adds more
 * later. Where the server has no picker key, or for anyone who prefers it, a folder's
 * link can be pasted instead. A folder may hold customers directly or grouped
 * ("01 Customer Groups / Srichakra / Srichakra Polymers"); the reader finds the
 * company folders.
 */
export default function DriveSection({ open }: { open: boolean }) {
  const { user, session } = useAuth();
  const qc = useQueryClient();
  const [folder, setFolder] = useState('');
  const [pasting, setPasting] = useState(false);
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
  const picker = !!st?.picker;
  const roots = st?.roots?.length ? st.roots : st?.root ? [st.root] : [];

  /** Google's picker over the person's own Drive; the chosen folders are added. */
  const choose = async (): Promise<number> => {
    const t = await driveService.pickerToken();
    if (!t.ok || !t.data) throw new Error(t.error || 'The folder picker could not be opened.');
    const picked = await pickDriveFolders({ token: t.data.access_token, key: t.data.key, appId: t.data.app_id });
    if (!picked.length) return 0;
    const r = await driveService.addFolders(picked.map((p) => p.id));
    if (!r.ok) throw new Error(r.error);
    return r.data?.added ?? picked.length;
  };

  const connect = async (given?: string) => {
    const link = (given ?? folder).trim();
    setErr(null); setNote(null); setBusy('connect');
    try {
      if (!picker && !link) throw new Error('Paste the link of your customers folder first.');
      const clientId = st?.client_id || GOOGLE_SSO_CLIENT_ID;
      if (!clientId) throw new Error('Google sign-in is not configured on this server (GOOGLE_SSO_CLIENT_ID).');
      const code = await requestGoogleCode(clientId, DRIVE_SCOPE, session?.email);
      const r = await driveService.connect(code, link, user.full);
      if (!r.ok) throw new Error(r.error);
      setFolder(''); setPasting(false); refresh();
      if (link || (r.data?.roots?.length ?? 0) > 0) {
        setNote('Connected. Reading your customer folders in the background; the first pass takes a few minutes.');
      } else {
        const n = await choose();
        setNote(n ? `Connected, ${n} folder${n === 1 ? '' : 's'} chosen. Reading in the background; the first pass takes a few minutes.`
          : 'Connected. Choose the folders that hold your customers to start reading.');
        refresh();
      }
    } catch (e: any) { setErr(e?.message || String(e)); } finally { setBusy(null); }
  };
  const chooseMore = async () => {
    setErr(null); setNote(null); setBusy('folder');
    try {
      const n = await choose();
      setNote(n ? `${n} folder${n === 1 ? '' : 's'} added. Reading now.` : 'No new folder chosen.');
      refresh();
    } catch (e: any) { setErr(e?.message || String(e)); } finally { setBusy(null); }
  };
  const addPasted = async (only = false) => {
    if (only && roots.length && !confirm(`Read only this folder, and stop reading ${roots.map((r) => `“${r.name}”`).join(', ')}? What was filed from them stays.`)) return;
    setErr(null); setBusy('folder');
    const r = only ? await driveService.setFolder(folder.trim()) : await driveService.addFolder(folder.trim());
    setBusy(null);
    if (!r.ok) { setErr(r.error || 'That folder could not be used.'); return; }
    setPasting(false); setFolder('');
    setNote(only ? 'Only this folder is read from now on. Reading it now.' : 'Folder added. Reading it now.'); refresh();
  };
  const removeFolder = async (id: string, name: string) => {
    if (!confirm(`Stop reading “${name}”? What was filed from it stays.`)) return;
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
  const linkField = (
    <TextField size="small" fullWidth id="drive-folder" label="Folder link"
      placeholder="https://drive.google.com/drive/folders/…" value={folder}
      onChange={(e) => setFolder(e.target.value)}
      helperText="The folder that holds the deals, e.g. Progressed Deals. Open it in Drive and copy the address." />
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
            that company's Data Register. You choose the folders; nothing else in your Drive is read. A file the
            register already holds (from e-mail, or a colleague's Drive) is not copied again.
          </Typography>
          {(!picker || pasting) && linkField}
          {!st.configured && (
            <Alert severity="warning" sx={{ fontSize: 12.5 }}>
              The server has no Google client secret yet (PULSE_GOOGLE_CLIENT_SECRET), so Connect cannot finish. Ask the Admin.
            </Alert>
          )}
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
            <Button variant="contained" size="small" onClick={() => void connect()}
              disabled={!!busy || !st.configured || ((!picker || pasting) && !folder.trim())}>
              {busy === 'connect' ? 'Waiting for Google…' : picker && !pasting ? 'Connect my Drive and choose folders' : 'Connect my Drive'}
            </Button>
            {picker && (
              <Button size="small" onClick={() => setPasting((v) => !v)} disabled={!!busy}>
                {pasting ? 'Use the folder picker instead' : 'Paste a folder link instead'}
              </Button>
            )}
          </Stack>
        </Stack>
      )}
      {st && connected && (
        <Stack spacing={1.25}>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
            <Chip size="small" label={st.status === 'reconnect' ? 'Needs reconnect' : 'Connected'}
              color={st.status === 'reconnect' ? 'error' : 'success'} variant="outlined" />
            {st.auth === 'workspace' && <Chip size="small" label="Read by your admin (Google Workspace)" color="info" variant="outlined" />}
            <Typography sx={{ fontSize: 12.5, color: 'text.secondary' }}>connected {when(st.connected_at)}</Typography>
          </Stack>
          {st.error && <Alert severity="error" sx={{ fontSize: 12.5 }}>{st.error}</Alert>}
          {roots.length === 0 && st.status !== 'reconnect' && (
            <Alert severity="info" sx={{ fontSize: 12.5 }}>
              No folder chosen yet. Choose the folders that hold your customers; nothing is read until you do.
            </Alert>
          )}
          {roots.length > 0 && (
            <Box>
              <Typography sx={{ fontSize: 12, color: 'text.secondary', mb: 0.25 }}>Folders read</Typography>
              {roots.map((r) => (
                <Stack key={r.id} direction="row" spacing={1} alignItems="center">
                  <Typography sx={{ fontSize: 13 }}>
                    📁 {r.link ? <Link href={r.link} target="_blank" rel="noreferrer">{r.name}</Link> : r.name}
                  </Typography>
                  {roots.length > 1 && (
                    <Button size="small" color="inherit" sx={{ minWidth: 0, fontSize: 11.5 }} disabled={!!busy}
                      onClick={() => void removeFolder(r.id, r.name)}>Stop reading</Button>
                  )}
                </Stack>
              ))}
            </Box>
          )}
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
          {pasting && (
            <Stack direction="row" spacing={1} alignItems="flex-start">
              {linkField}
              <Button size="small" variant="contained" onClick={() => void addPasted(true)} disabled={!!busy || !folder.trim()}
                sx={{ mt: 0.5, whiteSpace: 'nowrap' }}>
                {busy === 'folder' ? 'Saving…' : roots.length ? 'Read only this' : 'Add'}
              </Button>
              {roots.length > 0 && (
                <Button size="small" onClick={() => void addPasted(false)} disabled={!!busy || !folder.trim()} sx={{ mt: 0.5 }}>Add</Button>
              )}
            </Stack>
          )}
          <Stack direction="row" spacing={1} flexWrap="wrap">
            {st.status !== 'reconnect' && picker && (
              <Button size="small" variant={roots.length ? 'text' : 'contained'} onClick={() => void chooseMore()} disabled={!!busy}>
                {busy === 'folder' ? 'Opening…' : roots.length ? 'Choose more folders' : 'Choose folders'}
              </Button>
            )}
            {st.status !== 'reconnect' && !pasting && (
              <Button size="small" onClick={() => setPasting(true)} disabled={!!busy}>Paste a folder link</Button>
            )}
            {st.status !== 'reconnect' && roots.length > 0 && (
              <Button size="small" onClick={readNow} disabled={!!busy || !!st.reading}>
                {st.reading ? 'Reading…' : busy === 'read' ? 'Starting…' : 'Read now'}
              </Button>
            )}
            {st.status === 'reconnect' && st.auth !== 'workspace' && (
              <Button size="small" variant="contained" disabled={!!busy} onClick={() => void connect(roots[0]?.id || '')}>
                Reconnect my Drive
              </Button>
            )}
            <Box sx={{ flex: 1 }} />
            {st.auth !== 'workspace' && (
              <Button size="small" color="error" onClick={disconnect} disabled={!!busy}>
                {busy === 'disconnect' ? 'Disconnecting…' : 'Disconnect Drive'}
              </Button>
            )}
          </Stack>
        </Stack>
      )}
      {note && <Alert severity="success" sx={{ mt: 1.25, fontSize: 12.5 }}>{note}</Alert>}
      {err && <Alert severity="error" sx={{ mt: 1.25, fontSize: 12.5 }}>{err}</Alert>}
    </Box>
  );
}

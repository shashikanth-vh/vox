import { useMemo, useState } from 'react';
import { Alert, Autocomplete, Box, Button, Checkbox, Chip, FormControlLabel, Paper, Snackbar, Stack, Tooltip,
  TextField, Typography } from '@mui/material';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../../auth/AuthContext';
import { entitiesService } from '../../services/entitiesService';
import { driveService, mailboxService, type DriveFolder, type FetchItem, type QueueItem } from '../../services/mailboxService';
import { tokens } from '../../theme';

// Personal mail providers: a domain here says nothing about who the sender works for.
const PERSONAL = new Set(['gmail.com', 'googlemail.com', 'yahoo.com', 'yahoo.in', 'yahoo.co.in', 'outlook.com',
  'hotmail.com', 'live.com', 'rediffmail.com', 'icloud.com', 'protonmail.com', 'proton.me', 'aol.com', 'msn.com', 'ymail.com']);

type Pick = { entityId: string; label: string };

const day = (iso: string) => (iso ? iso.slice(0, 10) : '');

/**
 * Tools → Mail review queue: conversations the reader could not place on a company
 * with confidence. A person picks the company (the reader's best guess is offered
 * first), optionally teaches the Register the outside domain so the next one files
 * itself, or ignores the conversation for good. Each person sees their own
 * mailbox's items; Admin and Management see everyone's.
 */
export default function MailQueue() {
  const { user } = useAuth();
  const qc = useQueryClient();
  const oversees = (user.roles as string[]).some((r) => r === 'Admin' || r === 'Management');
  const [picks, setPicks] = useState<Record<string, Pick | null>>({});
  const [remember, setRemember] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null);

  const { data: queue, isLoading, error } = useQuery({
    queryKey: ['mailbox', 'queue'],
    queryFn: async () => { const r = await mailboxService.queue(); if (!r.ok) throw new Error(r.error); return r.data!.items; },
    refetchInterval: 60_000,
  });
  const { data: companies = [] } = useQuery({
    queryKey: ['mailbox', 'companies'],
    queryFn: async () => (await entitiesService.list()).filter((c) => c.entityId)
      .map((c) => ({ entityId: c.entityId as string, label: c.name })),
    staleTime: 5 * 60_000,
  });
  const byId = useMemo(() => new Map(companies.map((c) => [c.entityId, c])), [companies]);

  const pickFor = (it: QueueItem): Pick | null => {
    if (it.key in picks) return picks[it.key];
    return it.suggested ? (byId.get(it.suggested.entity_id) || { entityId: it.suggested.entity_id, label: it.suggested.name }) : null;
  };

  const attach = async (it: QueueItem) => {
    const p = pickFor(it);
    if (!p) return;
    setBusy(it.key);
    const r = await mailboxService.attach(it.key, p.entityId, remember[it.key] ?? true);
    setBusy(null);
    if (!r.ok) { setToast({ sev: 'error', msg: r.error || 'Could not file it.' }); return; }
    setToast({ sev: 'success', msg: `Filed on ${p.label} as an interaction on its ${String(r.data?.subject_type || 'company').toLowerCase()}.` });
    void qc.invalidateQueries({ queryKey: ['mailbox', 'queue'] });
  };

  const ignore = async (it: QueueItem) => {
    setBusy(it.key);
    const r = await mailboxService.ignore(it.key);
    setBusy(null);
    if (!r.ok) { setToast({ sev: 'error', msg: r.error || 'Could not ignore it.' }); return; }
    void qc.invalidateQueries({ queryKey: ['mailbox', 'queue'] });
  };

  const ignoreDomain = async (domain: string, n: number) => {
    if (!window.confirm(`Never queue mail again that comes only from @${domain} and names no company? `
      + `${n} conversation${n === 1 ? '' : 's'} from it leave the queue now. Mail from ${domain} that names a company is still filed.`)) return;
    setBusy(`@${domain}`);
    const r = await mailboxService.ignoreDomain(domain);
    setBusy(null);
    if (!r.ok) { setToast({ sev: 'error', msg: r.error || 'Could not ignore the domain.' }); return; }
    setToast({ sev: 'success', msg: `@${domain} ignored: ${r.data?.dequeued ?? 0} conversation(s) left the queue.` });
    void qc.invalidateQueries({ queryKey: ['mailbox', 'queue'] });
  };

  const items = queue || [];
  // The domains most of the queue comes from: one click clears an office landlord or a
  // data vendor's notices. Personal addresses (gmail.com …) are never offered.
  const domainOf = (it: QueueItem): string | null => {
    const d = it.parties.map((x) => (x.email.split('@')[1] || '').toLowerCase())
      .find((x) => x && !PERSONAL.has(x));
    return d || null;
  };
  const topDomains = Object.entries(items.reduce<Record<string, number>>((acc, it) => {
    const d = domainOf(it); if (d) acc[d] = (acc[d] || 0) + 1; return acc;
  }, {})).filter(([, n]) => n >= 3).sort((a, b) => b[1] - a[1]).slice(0, 8);
  return (
    <Box>
      <DriveFolders companies={companies} byId={byId} oversees={oversees}
        onToast={(t) => setToast(t)} />
      <FetchList oversees={oversees} onToast={(t) => setToast(t)} />
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Conversations from connected mailboxes that could not be placed on a company. Pick the company and file it;
        with <b>remember the domain</b> ticked, the next mail from that address files by itself.
        {oversees ? ' You see every mailbox’s queue.' : ' You see your own mailbox’s queue.'}
      </Typography>
      {topDomains.length > 0 && (
        <Paper variant="outlined" sx={{ p: 1.25, mb: 1.25, borderRadius: 2 }}>
          <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 0.75 }}>
            Most of the queue comes from these senders. If one is a service provider (office, card, data vendor) rather
            than a client or lender, ignore it in one click — mail from it that names a company is still filed.
          </Typography>
          <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
            {topDomains.map(([d, n]) => (
              <Chip key={d} size="small" variant="outlined" label={`@${d} · ${n}`} disabled={busy === `@${d}`}
                onDelete={() => void ignoreDomain(d, n)} deleteIcon={<Tooltip title={`Ignore everything from @${d}`}><span style={{ fontSize: 11, padding: '0 6px' }}>Ignore all</span></Tooltip>} />
            ))}
          </Stack>
        </Paper>
      )}
      {error && <Alert severity="error" sx={{ fontSize: 12.5, mb: 1 }}>{String((error as Error).message)}</Alert>}
      {!isLoading && items.length === 0 && (
        <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing waiting. Conversations the reader can place go straight to the timelines.</Typography>
      )}
      <Stack spacing={1}>
        {items.map((it) => {
          const p = pickFor(it);
          return (
            <Paper key={it.key} variant="outlined" sx={{ p: 1.5, borderRadius: 2 }}>
              <Stack direction="row" spacing={1} alignItems="baseline" flexWrap="wrap">
                <Typography sx={{ fontSize: 14, fontWeight: 600 }}>{it.subject}</Typography>
                <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                  {it.messages} message{it.messages === 1 ? '' : 's'} · {day(it.first_at)}{it.first_at.slice(0, 10) !== it.last_at.slice(0, 10) ? ` to ${day(it.last_at)}` : ''}
                  {oversees ? ` · ${it.mailbox}` : ''}
                </Typography>
              </Stack>
              <Typography sx={{ fontSize: 12.5, color: tokens.muted, mt: 0.25 }}>
                With {it.parties.map((x) => x.name ? `${x.name} <${x.email}>` : x.email).join(', ') || 'an outside party'}
              </Typography>
              <Typography sx={{ fontSize: 12.75, mt: 0.75, fontStyle: 'italic' }}>“{it.excerpt}”</Typography>
              {it.suggested && (
                <Chip size="small" sx={{ mt: 0.75 }} variant="outlined" color="primary"
                  label={`Reader's guess: ${it.suggested.name} (${Math.round(it.suggested.confidence * 100)}%, ${it.suggested.how})`} />
              )}
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" sx={{ mt: 1 }}>
                <Autocomplete size="small" sx={{ minWidth: 280, flex: 1 }} options={companies}
                  value={p} isOptionEqualToValue={(a, b) => a.entityId === b.entityId}
                  onChange={(_, v) => setPicks((s) => ({ ...s, [it.key]: v }))}
                  renderInput={(params) => <TextField {...params} label="Company" id={`mailq-company-${it.key}`} />} />
                <FormControlLabel sx={{ mr: 0 }} label={<span style={{ fontSize: 12.5 }}>Remember the domain</span>}
                  control={<Checkbox size="small" id={`mailq-remember-${it.key}`} checked={remember[it.key] ?? true}
                    onChange={(e) => setRemember((s) => ({ ...s, [it.key]: e.target.checked }))} />} />
                <Button size="small" variant="contained" disabled={!p || busy === it.key} onClick={() => attach(it)}>
                  {busy === it.key ? 'Filing…' : 'File on this company'}
                </Button>
                <Button size="small" color="inherit" disabled={busy === it.key} onClick={() => ignore(it)}>Ignore</Button>
                {domainOf(it) && (
                  <Button size="small" color="inherit" disabled={!!busy}
                    onClick={() => void ignoreDomain(domainOf(it)!, items.filter((x) => domainOf(x) === domainOf(it)).length)}>
                    Ignore all from @{domainOf(it)}
                  </Button>
                )}
              </Stack>
            </Paper>
          );
        })}
      </Stack>
      <Snackbar open={!!toast} autoHideDuration={5000} onClose={() => setToast(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        <Alert severity={toast?.sev || 'success'} onClose={() => setToast(null)} sx={{ fontSize: 12.5 }}>{toast?.msg}</Alert>
      </Snackbar>
    </Box>
  );
}

/**
 * Customer folders from connected Drives whose company the reader could not tell from
 * the folder's name. Saying which company it is is remembered by folder id (renaming
 * the folder later changes nothing) and the folder is read right away.
 */
function DriveFolders({ companies, byId, oversees, onToast }: {
  companies: Pick[]; byId: Map<string, Pick>; oversees: boolean;
  onToast: (t: { sev: 'success' | 'error'; msg: string }) => void;
}) {
  const qc = useQueryClient();
  const [picks, setPicks] = useState<Record<string, Pick | null>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const { data: folders = [] } = useQuery({
    queryKey: ['drive', 'queue'],
    queryFn: async () => { const r = await driveService.queue(); if (!r.ok) throw new Error(r.error); return r.data!.items; },
    refetchInterval: 60_000,
  });
  if (folders.length === 0) return null;

  const pickFor = (f: DriveFolder): Pick | null => {
    if (f.folder_id in picks) return picks[f.folder_id];
    return f.suggested ? (byId.get(f.suggested.entity_id) || { entityId: f.suggested.entity_id, label: f.suggested.name }) : null;
  };
  const map = async (f: DriveFolder) => {
    const p = pickFor(f);
    if (!p) return;
    setBusy(f.folder_id);
    const r = await driveService.map(f.folder_id, p.entityId);
    setBusy(null);
    if (!r.ok) { onToast({ sev: 'error', msg: r.error || 'Could not map the folder.' }); return; }
    onToast({ sev: 'success', msg: `“${f.name}” is ${p.label}. Its files are being filed in the Data Register.` });
    void qc.invalidateQueries({ queryKey: ['drive'] });
  };
  const ignore = async (f: DriveFolder) => {
    setBusy(f.folder_id);
    const r = await driveService.ignore(f.folder_id);
    setBusy(null);
    if (!r.ok) { onToast({ sev: 'error', msg: r.error || 'Could not ignore it.' }); return; }
    void qc.invalidateQueries({ queryKey: ['drive', 'queue'] });
  };

  return (
    <Box sx={{ mb: 2.5 }}>
      <Typography sx={{ fontSize: 14, fontWeight: 700, mb: 0.5 }}>Drive folders and files waiting</Typography>
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Customer folders whose company could not be told from the name, and files lying outside any company
        folder whose name names no company. Say which company each one is — once; it is remembered even if it is
        renamed. <b>Ignore</b> means it is never read.
      </Typography>
      <Stack spacing={1}>
        {folders.map((f) => {
          const p = pickFor(f);
          return (
            <Paper key={f.folder_id} variant="outlined" sx={{ p: 1.5, borderRadius: 2 }}>
              <Stack direction="row" spacing={1} alignItems="baseline" flexWrap="wrap">
                <Typography sx={{ fontSize: 14, fontWeight: 600 }}>{f.kind === 'file' ? '📄' : '📁'} {f.path || f.name}</Typography>
                <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                  {oversees ? `in ${f.owner}'s Drive` : 'in your Drive'}
                  {f.link ? <> · <a href={f.link} target="_blank" rel="noreferrer">open in Drive</a></> : null}
                </Typography>
              </Stack>
              {f.suggested && (
                <Chip size="small" sx={{ mt: 0.75 }} variant="outlined" color="primary"
                  label={`Reader's guess: ${f.suggested.name} (${f.suggested.how})`} />
              )}
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" sx={{ mt: 1 }}>
                <Autocomplete size="small" sx={{ minWidth: 280, flex: 1 }} options={companies}
                  value={p} isOptionEqualToValue={(a, b) => a.entityId === b.entityId}
                  onChange={(_, v) => setPicks((s) => ({ ...s, [f.folder_id]: v }))}
                  renderInput={(params) => <TextField {...params} label="Company" id={`driveq-company-${f.folder_id}`} />} />
                <Button size="small" variant="contained" disabled={!p || busy === f.folder_id} onClick={() => map(f)}>
                  {busy === f.folder_id ? 'Saving…' : 'This is the company'}
                </Button>
                <Button size="small" color="inherit" disabled={busy === f.folder_id} onClick={() => ignore(f)}>Ignore</Button>
              </Stack>
            </Paper>
          );
        })}
      </Stack>
    </Box>
  );
}

/**
 * The Fetch list: documents a filed conversation LINKS to that PRISM could not open —
 * SharePoint, OneDrive, Zoho WorkDrive, Dropbox shares, or a Google Drive file not
 * shared with the person whose mailbox it came through. Someone asks the sender for
 * the file (as an attachment, or shared to them) and dismisses the item. Google Drive
 * items are tried again by themselves every few hours.
 */
function FetchList({ oversees, onToast }: {
  oversees: boolean; onToast: (t: { sev: 'success' | 'error'; msg: string }) => void;
}) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const { data: items = [] } = useQuery({
    queryKey: ['mailbox', 'fetch'],
    queryFn: async () => { const r = await mailboxService.fetchList(); if (!r.ok) throw new Error(r.error); return r.data!.items; },
    refetchInterval: 120_000,
  });
  if (items.length === 0) return null;
  const dismiss = async (it: FetchItem) => {
    setBusy(it.key);
    const r = await mailboxService.dismissFetch(it.key);
    setBusy(null);
    if (!r.ok) { onToast({ sev: 'error', msg: r.error || 'Could not dismiss it.' }); return; }
    void qc.invalidateQueries({ queryKey: ['mailbox', 'fetch'] });
  };
  return (
    <Box sx={{ mb: 2.5 }}>
      <Typography sx={{ fontSize: 14, fontWeight: 700, mb: 0.5 }}>Fetch list — linked documents not yet in PRISM</Typography>
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Files a customer sent as a link that PRISM could not open. Ask the sender for the file, then dismiss the
        line. Google Drive links are tried again by themselves once the file is shared or the mailbox owner connects Drive.
      </Typography>
      <Stack spacing={0.75}>
        {items.map((it) => (
          <Paper key={it.key} variant="outlined" sx={{ p: 1.25, borderRadius: 2 }}>
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
              <Chip size="small" label={it.service} variant="outlined" />
              <Typography sx={{ fontSize: 13.5, fontWeight: 600 }}>{it.entity_name || 'Unknown company'}</Typography>
              <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                {it.subject ? `“${it.subject}”` : ''}{it.date ? ` · ${it.date.slice(0, 10)}` : ''}
                {it.who ? ` · from ${it.who}` : ''}{oversees ? ` · ${it.mailbox}` : ''}
              </Typography>
              <Box sx={{ flex: 1 }} />
              <Button size="small" href={it.url} target="_blank" rel="noreferrer">Open link</Button>
              <Button size="small" color="inherit" disabled={busy === it.key} onClick={() => void dismiss(it)}>Dismiss</Button>
            </Stack>
            <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.25 }}>Why: {it.reason}</Typography>
          </Paper>
        ))}
      </Stack>
    </Box>
  );
}

import { Fragment, useEffect, useMemo, useState } from 'react';
import {
  Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton,
  Link, MenuItem, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Tooltip, Typography,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { employeesService } from '../../services/employeesService';
import {
  docSummary, when, workspaceService, type ReadingSchedule, type WorkspaceCheck, type WorkspacePerson,
} from '../../services/mailboxService';
import type { Employee } from './employee.types';

/**
 * Mail & Drive reading through Google Workspace: the admin decides whose mailbox and
 * Drive folders PRISM reads, without each person connecting. Google Admin must allow
 * PRISM's service account (domain-wide delegation) — the setup box says exactly what
 * to paste there. Admin / Management only.
 */
export default function WorkspaceReadingDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const { data: ws, refetch, isFetching } = useQuery({
    queryKey: ['workspace'],
    queryFn: async () => { const r = await workspaceService.status(); if (!r.ok) throw new Error(r.error); return r.data!; },
    refetchInterval: 30_000, retry: false,
  });
  const [team, setTeam] = useState<Employee[]>([]);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [months, setMonths] = useState(12);
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ sev: 'success' | 'error' | 'info'; text: string } | null>(null);
  const [check, setCheck] = useState<WorkspaceCheck | null>(null);
  const [testWho, setTestWho] = useState('');
  const [folderFor, setFolderFor] = useState<string | null>(null);
  const [links, setLinks] = useState('');
  const [onlyThese, setOnlyThese] = useState(true);
  const [loadErr, setLoadErr] = useState('');

  useEffect(() => {
    void employeesService.list({ pageIndex: 0, pageSize: 1000, globalFilter: '', sorting: [], columnFilters: [] })
      .then((res) => setTeam((res.rows as Employee[]).filter((e) => !e.inactive && e.email)))
      .catch((e) => setLoadErr(e?.message || 'Could not load the team.'));
  }, []);

  const domains = ws?.domains ?? [];
  const inDomain = (email?: string) => !!email && domains.some((d) => email.toLowerCase().endsWith(`@${d}`));
  const people = useMemo(() => {
    const byEmail = new Map<string, WorkspacePerson>((ws?.people ?? []).map((p) => [p.email, p]));
    const rows = team.filter((e) => inDomain(e.email)).map((e) => ({
      email: e.email!.toLowerCase(), name: e.full || e.name, person: byEmail.get(e.email!.toLowerCase()),
    }));
    // anyone read today who is not (or no longer) on the roster still shows
    for (const p of ws?.people ?? []) {
      if (!rows.some((r) => r.email === p.email)) rows.push({ email: p.email, name: p.email, person: p });
    }
    return rows.sort((a, b) => a.name.localeCompare(b.name));
  }, [team, ws]);   // eslint-disable-line react-hooks/exhaustive-deps

  const done = () => { void refetch(); void qc.invalidateQueries({ queryKey: ['mailbox', 'coverage'] }); };

  const readMail = async (emails: string[]) => {
    setBusy('mail'); setMsg(null);
    const names = Object.fromEntries(people.filter((p) => emails.includes(p.email)).map((p) => [p.email, p.name]));
    const r = await workspaceService.readMail(emails, months, names);
    setBusy(null);
    if (!r.ok && !r.data) { setMsg({ sev: 'error', text: r.error || 'Could not start.' }); return; }
    const bad = (r.data?.results ?? []).filter((x) => !x.ok);
    const good = (r.data?.results ?? []).length - bad.length;
    setMsg(bad.length
      ? { sev: 'error', text: `${good ? `${good} started. ` : ''}Not started: ${bad.map((b) => `${b.email} — ${b.message}`).join(' | ')}` }
      : { sev: 'success', text: `Reading started for ${good} mailbox${good === 1 ? '' : 'es'}. The first pass runs now; history (${months} months) is read a few hundred conversations an hour.` });
    setPicked(new Set());
    done();
  };

  const stopMail = async (email: string) => {
    if (!window.confirm(`Stop reading ${email}'s mailbox? What was filed stays on the timelines.`)) return;
    setBusy(`stop:${email}`);
    const r = await workspaceService.stopMail(email);
    setBusy(null);
    setMsg(r.ok ? { sev: 'success', text: `${email}: mailbox no longer read.` } : { sev: 'error', text: r.error || 'Could not stop.' });
    done();
  };

  const saveFolders = async (email: string, name: string) => {
    const list = links.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
    setBusy(`drive:${email}`); setMsg(null);
    const r = await workspaceService.readDrive(email, list, name, onlyThese && list.length > 0);
    setBusy(null);
    if (!r.ok) { setMsg({ sev: 'error', text: r.error || 'Could not add the folders.' }); return; }
    setMsg({ sev: 'success', text: `${email}: Drive is read${list.length ? (onlyThese ? ` — only ${list.length === 1 ? 'this folder' : `these ${list.length} folders`} from now on` : ` — ${list.length} folder link(s) added`) : ''}.` });
    setFolderFor(null); setLinks('');
    done();
  };

  const removeFolder = async (email: string, id: string, name: string) => {
    if (!window.confirm(`Stop reading “${name}” in ${email}'s Drive?`)) return;
    setBusy(`drive:${email}`);
    const r = await workspaceService.removeDriveFolder(email, id);
    setBusy(null);
    if (!r.ok) setMsg({ sev: 'error', text: r.error || 'Could not remove the folder.' });
    done();
  };

  const stopDrive = async (email: string) => {
    if (!window.confirm(`Stop reading ${email}'s Drive? What was filed stays in the Data Registers.`)) return;
    setBusy(`drive:${email}`);
    const r = await workspaceService.stopDrive(email);
    setBusy(null);
    setMsg(r.ok ? { sev: 'success', text: `${email}: Drive no longer read.` } : { sev: 'error', text: r.error || 'Could not stop.' });
    done();
  };

  const readNow = async (email: string) => {
    setBusy(`now:${email}`);
    const r = await workspaceService.readNow(email);
    setBusy(null);
    setMsg(r.ok ? { sev: 'info', text: `${email}: reading ${(r.data?.started ?? []).join(' and ') || 'nothing (not read)'} now.` }
      : { sev: 'error', text: r.error || 'Could not start.' });
    setTimeout(done, 3000);
  };

  const runCheck = async () => {
    setBusy('check'); setCheck(null);
    const r = await workspaceService.check(testWho);
    setBusy(null);
    if (r.ok) setCheck(r.data!); else setMsg({ sev: 'error', text: r.error || 'Check failed.' });
  };

  const copy = (t?: string | null) => { if (t) void navigator.clipboard?.writeText(t); };
  const toggle = (email: string) => setPicked((s) => { const n = new Set(s); if (n.has(email)) n.delete(email); else n.add(email); return n; });
  const readable = people.filter((p) => p.person?.mail?.auth !== 'workspace');

  return (
    <Dialog open onClose={busy ? undefined : onClose} maxWidth="lg" fullWidth disableEnforceFocus>
      <DialogTitle sx={{ fontSize: 17, pr: 6 }}>
        Mail &amp; Drive reading — Google Workspace
        <IconButton onClick={onClose} sx={{ position: 'absolute', right: 8, top: 8 }} aria-label="Close"><CloseIcon /></IconButton>
      </DialogTitle>
      <DialogContent dividers>
        <Typography sx={{ fontSize: 13, color: 'text.secondary', mb: 1.5 }}>
          Choose whose mailbox and Drive folders PRISM reads. No one has to connect anything: Google Workspace lets
          PRISM read them read-only. Client conversations are logged as interactions, meetings from Gemini notes as
          meetings, and documents go to each company's Data Register. Mail under Private and HR labels is never read.
        </Typography>

        {!ws && !isFetching && <Alert severity="error">Could not load the Workspace settings.</Alert>}
        {ws && !ws.configured && (
          <Alert severity="warning" sx={{ mb: 2, fontSize: 13 }}>
            <b>Not set up on the server yet</b> ({ws.error}). Once only, by a Google Workspace super-admin and the server admin:
            <ol style={{ margin: '6px 0 0', paddingLeft: 18 }}>
              <li>Google Cloud console (the project of PRISM's sign-in): IAM &amp; Admin → Service accounts → Create (e.g. “prism-reader”, no roles) → Keys → Add key → JSON.</li>
              <li>Same project: APIs &amp; Services → enable <b>Gmail API</b> and <b>Google Drive API</b>.</li>
              <li>On the PRISM server: save the key as <code>deploy/compose/pulse-secrets/workspace-sa.json</code> (chmod 600) and recreate <code>pulse</code>.</li>
              <li>Reopen this window: it shows the client ID and scopes to paste into Google Admin.</li>
            </ol>
          </Alert>
        )}
        {ws?.configured && (
          <Box sx={{ border: '1px solid', borderColor: 'divider', borderRadius: 1.5, p: 1.5, mb: 2 }}>
            <Typography sx={{ fontSize: 13, fontWeight: 600, mb: 0.5 }}>Google Admin must allow PRISM</Typography>
            <Typography sx={{ fontSize: 12.5, color: 'text.secondary', mb: 1 }}>
              admin.google.com → Security → Access and data control → API controls → Manage domain-wide delegation → Add new.
              Paste these two values; it can take a few minutes to apply. Removing the entry stops all Workspace reading at once.
            </Typography>
            <Stack spacing={0.75}>
              {[['Client ID', ws.client_id], ['OAuth scopes', ws.scopes_csv]].map(([k, v]) => (
                <Stack key={k} direction="row" spacing={1} alignItems="center">
                  <Typography sx={{ fontSize: 12, color: 'text.secondary', width: 90, flexShrink: 0 }}>{k}</Typography>
                  <Typography sx={{ fontSize: 12.5, fontFamily: 'monospace', wordBreak: 'break-all' }}>{v}</Typography>
                  <Tooltip title="Copy"><IconButton size="small" onClick={() => copy(v)}><ContentCopyIcon sx={{ fontSize: 15 }} /></IconButton></Tooltip>
                </Stack>
              ))}
            </Stack>
            <Stack direction="row" spacing={1} alignItems="center" sx={{ mt: 1.25 }} flexWrap="wrap">
              <TextField select size="small" label="Test with" value={testWho} onChange={(e) => setTestWho(e.target.value)} sx={{ minWidth: 260 }}>
                {people.map((p) => <MenuItem key={p.email} value={p.email}>{p.name} ({p.email})</MenuItem>)}
              </TextField>
              <Button size="small" variant="outlined" disabled={!testWho || busy === 'check'} onClick={() => void runCheck()}>
                {busy === 'check' ? 'Checking…' : 'Check access'}
              </Button>
              {check && (['gmail', 'drive'] as const).map((k) => (
                <Tooltip key={k} title={check[k].message || ''}>
                  <Chip size="small" label={`${k === 'gmail' ? 'Gmail' : 'Drive'}: ${check[k].ok ? 'allowed' : 'refused'}`}
                    color={check[k].ok ? 'success' : 'error'} variant="outlined" />
                </Tooltip>
              ))}
            </Stack>
            {check && (!check.gmail.ok || !check.drive.ok) && (
              <Typography sx={{ fontSize: 12, color: 'error.main', mt: 0.75 }}>{check.gmail.message || check.drive.message}</Typography>
            )}
          </Box>
        )}

        {ws && <ScheduleBox current={ws.schedule ?? null} text={ws.schedule_text || 'every hour'}
          hours={ws.every_hours || [1, 2, 4, 6, 12, 24]}
          onSaved={(t) => { setMsg({ sev: 'success', text: `Mailboxes and Drives are now read ${t}.` }); void refetch(); }}
          onError={(t) => setMsg({ sev: 'error', text: t })} />}

        {msg && <Alert severity={msg.sev} sx={{ mb: 1.5, fontSize: 12.5 }} onClose={() => setMsg(null)}>{msg.text}</Alert>}
        {loadErr && <Alert severity="error" sx={{ mb: 1.5 }}>{loadErr}</Alert>}

        <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }} flexWrap="wrap">
          <TextField select size="small" label="Read history" value={months} onChange={(e) => setMonths(Number(e.target.value))} sx={{ width: 150 }}>
            {[3, 6, 12, 24].map((m) => <MenuItem key={m} value={m}>{m} months</MenuItem>)}
          </TextField>
          <Button variant="contained" size="small" disabled={!ws?.configured || picked.size === 0 || busy === 'mail'}
            onClick={() => void readMail([...picked])}>
            {busy === 'mail' ? 'Starting…' : `Read mail of selected (${picked.size})`}
          </Button>
          <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>
            History applies to mailboxes read for the first time; one a person already connected keeps its place.
          </Typography>
        </Stack>

        <Box sx={{ overflowX: 'auto' }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell padding="checkbox">
                  <Checkbox size="small" disabled={!ws?.configured}
                    checked={readable.length > 0 && readable.every((p) => picked.has(p.email))}
                    indeterminate={picked.size > 0 && !readable.every((p) => picked.has(p.email))}
                    onChange={(e) => setPicked(e.target.checked ? new Set(readable.map((p) => p.email)) : new Set())} />
                </TableCell>
                <TableCell>Person</TableCell>
                <TableCell>Mailbox</TableCell>
                <TableCell>Drive folders</TableCell>
                <TableCell align="right">Actions</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {people.map(({ email, name, person }) => {
                const m = person?.mail; const d = person?.drive;
                const viaWs = m?.auth === 'workspace';
                const roots = d?.roots ?? (d?.root ? [d.root] : []);
                return (
                  <Fragment key={email}>
                    <TableRow hover>
                      <TableCell padding="checkbox">
                        <Checkbox size="small" disabled={!ws?.configured || viaWs} checked={picked.has(email)} onChange={() => toggle(email)} />
                      </TableCell>
                      <TableCell>
                        <Typography sx={{ fontSize: 13, fontWeight: 600 }}>{name}</Typography>
                        <Typography sx={{ fontSize: 11.5, color: 'text.secondary' }}>{email}</Typography>
                      </TableCell>
                      <TableCell sx={{ minWidth: 220 }}>
                        <MailCell m={m} />
                      </TableCell>
                      <TableCell sx={{ minWidth: 240 }}>
                        {!d?.connected && <Typography sx={{ fontSize: 12, color: 'text.disabled' }}>Not read</Typography>}
                        {d?.connected && (
                          <Stack spacing={0.25}>
                            <Typography sx={{ fontSize: 11.5, color: d.status === 'reconnect' ? 'error.main' : 'text.secondary' }}>
                              {d.auth === 'workspace' ? 'Read by admin' : 'Connected by them'}
                              {d.status === 'reconnect' ? ' · needs attention' : ''} · last read {when(d.last_run)}
                            </Typography>
                            {roots.map((r) => (
                              <Stack key={r.id} direction="row" alignItems="center" spacing={0.5}>
                                <Typography sx={{ fontSize: 12.5 }}>📁 {r.link ? <Link href={r.link} target="_blank" rel="noreferrer">{r.name}</Link> : r.name}</Typography>
                                {d.auth === 'workspace' && (
                                  <IconButton size="small" aria-label="Stop reading this folder" disabled={!!busy}
                                    onClick={() => void removeFolder(email, r.id, r.name)}><CloseIcon sx={{ fontSize: 14 }} /></IconButton>
                                )}
                              </Stack>
                            ))}
                            {roots.length === 0 && <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>No folder yet (Drive links in their mail are still opened)</Typography>}
                            {docSummary(d.counts?.documents) && <Typography sx={{ fontSize: 11.5, color: 'text.secondary' }}>{docSummary(d.counts?.documents)}</Typography>}
                            {d.error && <Typography sx={{ fontSize: 11.5, color: 'error.main' }}>{d.error}</Typography>}
                          </Stack>
                        )}
                      </TableCell>
                      <TableCell align="right" sx={{ whiteSpace: 'nowrap' }}>
                        {!viaWs && (
                          <Button size="small" disabled={!ws?.configured || !!busy} onClick={() => void readMail([email])}>
                            {m?.connected ? 'Switch to admin reading' : 'Read mail'}
                          </Button>
                        )}
                        {viaWs && <Button size="small" color="error" disabled={!!busy} onClick={() => void stopMail(email)}>Stop mail</Button>}
                        <Button size="small" disabled={!ws?.configured || !!busy}
                          onClick={() => { setFolderFor(folderFor === email ? null : email); setLinks(''); }}>
                          {d?.connected ? 'Add folders' : 'Read Drive'}
                        </Button>
                        {d?.auth === 'workspace' && <Button size="small" color="error" disabled={!!busy} onClick={() => void stopDrive(email)}>Stop Drive</Button>}
                        {(m?.connected || d?.connected) && (
                          <Button size="small" disabled={!!busy} onClick={() => void readNow(email)}>{busy === `now:${email}` ? 'Starting…' : 'Read now'}</Button>
                        )}
                      </TableCell>
                    </TableRow>
                    {folderFor === email && (
                      <TableRow>
                        <TableCell />
                        <TableCell colSpan={4}>
                          <Stack direction="row" spacing={1} alignItems="flex-start">
                            <TextField fullWidth size="small" multiline minRows={2} value={links} onChange={(e) => setLinks(e.target.value)}
                              label={`Folder links in ${name}'s Drive (one per line)`}
                              placeholder="https://drive.google.com/drive/folders/…"
                              helperText="The folder that holds the deals, e.g. Progressed Deals (Own Book = lending, Syndication = platform deals). Leave empty to only open Drive links found in their mail." />
                            <FormControlLabel sx={{ mt: 0.25, whiteSpace: 'nowrap' }}
                              control={<Checkbox size="small" checked={onlyThese} onChange={(e) => setOnlyThese(e.target.checked)} />}
                              label={<Typography sx={{ fontSize: 12.5 }}>Read only these</Typography>} />
                            <Button variant="contained" size="small" sx={{ mt: 0.5 }} disabled={busy === `drive:${email}`}
                              onClick={() => void saveFolders(email, name)}>
                              {busy === `drive:${email}` ? 'Saving…' : 'Save'}
                            </Button>
                          </Stack>
                        </TableCell>
                      </TableRow>
                    )}
                  </Fragment>
                );
              })}
              {people.length === 0 && (
                <TableRow><TableCell colSpan={5}><Typography sx={{ fontSize: 12.5, color: 'text.secondary' }}>
                  No active employees with an e-mail in {domains.join(', ') || 'the firm’s domain'}.
                </Typography></TableCell></TableRow>
              )}
            </TableBody>
          </Table>
        </Box>
        <Typography sx={{ fontSize: 12, color: 'text.secondary', mt: 1.5 }}>
          What each person's reading produced: on the server, <code>python3 deploy/mailbox-report.py &lt;email&gt;</code>.
          Conversations and folders PRISM could not place wait under Tools → Mail review queue. Model: {ws?.engine || '—'}.
        </Typography>
      </DialogContent>
      <DialogActions>
        <Button onClick={() => void refetch()} disabled={isFetching}>{isFetching ? 'Refreshing…' : 'Refresh'}</Button>
        <Box sx={{ flex: 1 }} />
        <Button onClick={onClose} disabled={!!busy}>Close</Button>
      </DialogActions>
    </Dialog>
  );
}

function MailCell({ m }: { m?: WorkspacePerson['mail'] }) {
  if (!m?.connected) return <Typography sx={{ fontSize: 12, color: 'text.disabled' }}>Not read</Typography>;
  const label = m.status === 'reconnect' ? 'Needs attention' : m.status === 'backfill' ? 'Reading history' : 'Reading';
  return (
    <Stack spacing={0.25}>
      <Stack direction="row" spacing={0.5} alignItems="center" flexWrap="wrap">
        <Chip size="small" label={label} variant="outlined"
          color={m.status === 'reconnect' ? 'error' : m.status === 'backfill' ? 'warning' : 'success'} />
        <Typography sx={{ fontSize: 11.5, color: 'text.secondary' }}>
          {m.auth === 'workspace' ? `by admin${m.enrolled_by ? ` (${m.enrolled_by.split('@')[0]})` : ''}` : 'connected by them'}
        </Typography>
      </Stack>
      <Typography sx={{ fontSize: 11.5, color: 'text.secondary' }}>
        last read {when(m.last_run)} · filed {m.counts?.filed ?? 0} · waiting {m.counts?.queued ?? 0}
      </Typography>
      {m.error && <Typography sx={{ fontSize: 11.5, color: 'error.main' }}>{m.error}</Typography>}
    </Stack>
  );
}


/** When everyone's mailbox and Drive are read: every N hours, or daily at set times (IST).
 *  One setting for the whole firm; a mailbox still reading its history catches up hourly. */
function ScheduleBox({ current, text, hours, onSaved, onError }: {
  current: ReadingSchedule | null; text: string; hours: number[];
  onSaved: (text: string) => void; onError: (text: string) => void;
}) {
  const [mode, setMode] = useState<'every' | 'daily'>(current?.mode === 'daily' ? 'daily' : 'every');
  const [every, setEvery] = useState<number>(current?.mode === 'every' ? current.hours : 1);
  const [times, setTimes] = useState<string>(current?.mode === 'daily' ? current.times.join(', ') : '09:00, 18:00');
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    const r = await workspaceService.setSchedule(mode === 'every'
      ? (every === 1 ? { mode: 'default' } : { mode: 'every', hours: every })
      : { mode: 'daily', times: times.split(/[\s,]+/).filter(Boolean) });
    setBusy(false);
    if (!r.ok) onError(r.error || 'The schedule was not saved.'); else onSaved(r.data!.schedule_text);
  };
  return (
    <Box sx={{ border: '1px solid', borderColor: 'divider', borderRadius: 1.5, p: 1.5, mb: 2 }}>
      <Typography sx={{ fontSize: 13, fontWeight: 600 }}>Reading schedule — for everyone</Typography>
      <Typography sx={{ fontSize: 12.5, color: 'text.secondary', mb: 1 }}>
        Now: <b>{text}</b>. Applies to every mailbox and Drive, whoever connected them. A mailbox still reading its history
        catches up every hour until it is done; “Read now” always works.
      </Typography>
      <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
        <TextField select size="small" label="Read" value={mode} onChange={(e) => setMode(e.target.value as 'every' | 'daily')} sx={{ width: 170 }}>
          <MenuItem value="every">Every few hours</MenuItem>
          <MenuItem value="daily">Daily at set times</MenuItem>
        </TextField>
        {mode === 'every' ? (
          <TextField select size="small" label="Every" value={every} onChange={(e) => setEvery(Number(e.target.value))} sx={{ width: 150 }}>
            {hours.map((h) => <MenuItem key={h} value={h}>{h === 1 ? '1 hour' : h === 24 ? '24 hours' : `${h} hours`}</MenuItem>)}
          </TextField>
        ) : (
          <TextField size="small" label="Times (IST, 24-hour)" value={times} onChange={(e) => setTimes(e.target.value)}
            placeholder="09:00, 18:00" helperText="Up to six, comma-separated" sx={{ width: 240 }} />
        )}
        <Button size="small" variant="contained" disabled={busy} onClick={() => void save()}>{busy ? 'Saving…' : 'Save schedule'}</Button>
      </Stack>
    </Box>
  );
}

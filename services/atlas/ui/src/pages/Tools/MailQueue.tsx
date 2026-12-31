import { useMemo, useState } from 'react';
import { Alert, Autocomplete, Box, Button, Checkbox, Chip, FormControlLabel, Paper, Snackbar, Stack, Tooltip, Accordion, AccordionSummary, AccordionDetails, Tabs, Tab,
  TextField, Typography } from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../../auth/AuthContext';
import { entitiesService } from '../../services/entitiesService';
import { driveService, mailboxService, placedService, type DriveFolder, type FetchItem, type FiledItem, type LeftOutItem, type PlacedItem, type QueueItem } from '../../services/mailboxService';
import { documentsService, duplicatesService } from '../../services/documentsService';
import { LEAVES, ROW_LEAF, ROW_NAME, leafCode, whereText } from '../../services/folderTree';
import { clientsService } from '../../services/clientsService';
import DuplicatesPanel from './DuplicatesPanel';
import { tokens } from '../../theme';

// Personal mail providers: a domain here says nothing about who the sender works for.
const PERSONAL = new Set(['gmail.com', 'googlemail.com', 'yahoo.com', 'yahoo.in', 'yahoo.co.in', 'outlook.com',
  'hotmail.com', 'live.com', 'rediffmail.com', 'icloud.com', 'protonmail.com', 'proton.me', 'aol.com', 'msn.com', 'ymail.com']);

type Pick = { entityId: string; label: string };

const day = (iso: string) => (iso ? iso.slice(0, 10) : '');
/** A domain that reads as a bank, NBFC or other financier (esafbank, jiocredit, northernarc…). */
const LENDER_RX = /bank|fin(ance|serv|corp)?|credit|capital|leas|lend|nbfc|arc$|oxyzo|orix|aerem/i;

/** Everything that waits for a person, read once and shared by the tab counts and the lists. */
function useWaiting() {
  const queue = useQuery({
    queryKey: ['mailbox', 'queue'],
    queryFn: async () => { const r = await mailboxService.queue(); if (!r.ok) throw new Error(r.error); return r.data!.items; },
    refetchInterval: 60_000,
  });
  const drive = useQuery({
    queryKey: ['drive', 'queue'],
    queryFn: async () => { const r = await driveService.queue(); if (!r.ok) throw new Error(r.error); return r.data!.items; },
    refetchInterval: 60_000,
  });
  const links = useQuery({
    queryKey: ['mailbox', 'fetch'],
    queryFn: async () => { const r = await mailboxService.fetchList(); if (!r.ok) throw new Error(r.error); return r.data!.items; },
    refetchInterval: 120_000,
  });
  return { queue, drive, links };
}
/** The same link sent in several mails is one thing to ask for. */
/** An attachment PRISM could not file after its retries (release 440): listed with the links. */
const ATTACHMENT = 'E-mail attachment';
const linkLines = (items: FetchItem[]) => new Set(items.map((it) => `${it.entity_id}|${it.url}`)).size;

/** A company's name without its corporate tail, to tell "Dexler Energy Private Limited",
 *  "Dexler Energy Pvt Ltd" and a Drive folder called "Dexler" are the same company. */
const nameKey = (s: string) => s.toLowerCase().replace(/\(.*?\)/g, ' ')
  .replace(/\b(private|pvt|limited|ltd|llp|inc|corp|corporation|company|co|plc|india)\b\.?/g, ' ')
  .replace(/[^a-z0-9]+/g, ' ').trim();

/** A company PRISM does not have yet, added from the queue: its registered name is asked
 *  for (the folder's name is offered) and it is created as a client — the same as Clients
 *  → Add, which refuses a name already on the register. */
async function addCompany(offer: string, by: string): Promise<{ pick?: Pick; error?: string }> {
  const name = (window.prompt('Add a new company to PRISM — its registered name:', offer.trim()) || '').trim();
  if (!name) return {};
  const r = await clientsService.create({ name }, by);
  if (!r.ok || !r.entityId) return { error: r.error || 'The company could not be added.' };
  return { pick: { entityId: r.entityId, label: name } };
}

/**
 * Tools → Review queue → Needs you: conversations the reader could not place on a company
 * with confidence. A person picks the company (the reader's best guess is offered
 * first), optionally teaches the Register the outside domain so the next one files
 * itself, or ignores the conversation for good. Each person sees their own
 * mailbox's items; Admin and Management see everyone's.
 */
function NeedsYou() {
  const { user } = useAuth();
  const qc = useQueryClient();
  const oversees = (user.roles as string[]).some((r) => r === 'Admin' || r === 'Management');
  const [picks, setPicks] = useState<Record<string, Pick | null>>({});
  const [remember, setRemember] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null);

  const waiting = useWaiting();
  const { data: queue, isLoading, error } = waiting.queue;
  const folders = waiting.drive.data || [];
  const fetchItems = waiting.links.data || [];
  // One list at a time: mail, Drive and links used to be one page several screens long.
  const [sec, setSec] = useState<'mail' | 'drive' | 'links' | null>(null);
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
    const r = await mailboxService.attach(it.key, p.entityId, remember[it.key] ?? rememberByDefault(it));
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

  // The company is not in PRISM yet: add it here and the conversation is ready to file.
  const newCompany = async (it: QueueItem) => {
    const r = await addCompany(it.named?.[0] || '', user.full);
    if (r.error) { setToast({ sev: 'error', msg: r.error }); return; }
    if (!r.pick) return;
    setPicks((s) => ({ ...s, [it.key]: r.pick! }));
    setToast({ sev: 'success', msg: `${r.pick.label} added to PRISM. Press File on this company to place the conversation.` });
    void qc.invalidateQueries({ queryKey: ['mailbox', 'companies'] });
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

  // Every conversation from one domain on one company: the first teaches the domain,
  // the rest follow. One by one, so a refusal names its conversation and the rest land.
  const fileDomain = async (domain: string, p: Pick) => {
    const mine = (queue || []).filter((it) => domainOf(it) === domain);
    if (!mine.length || !window.confirm(`File all ${mine.length} conversation(s) from @${domain} on ${p.label}, `
      + `and remember @${domain} as ${p.label}'s domain?`)) return;
    setBusy(`@${domain}`);
    let ok = 0; let first = true; const bad: string[] = [];
    for (const it of mine) {
      const r = await mailboxService.attach(it.key, p.entityId, first);
      if (r.ok) { ok += 1; first = false; } else bad.push(`${it.subject}: ${r.error}`);
    }
    setBusy(null);
    setToast(bad.length ? { sev: 'error', msg: `${ok} filed; not filed: ${bad.slice(0, 3).join(' | ')}` }
      : { sev: 'success', msg: `${ok} conversation(s) from @${domain} filed on ${p.label}; the domain is remembered.` });
    void qc.invalidateQueries({ queryKey: ['mailbox', 'queue'] });
  };

  const markLender = async (domain: string) => {
    setBusy(`@${domain}`);
    const r = await mailboxService.markLender(domain);
    setBusy(null);
    if (!r.ok) { setToast({ sev: 'error', msg: r.error || 'Could not mark the lender.' }); return; }
    setToast({ sev: 'success', msg: `@${domain} is a lender: ${r.data?.moved ?? 0} conversation(s) naming no client moved to Probably not needed.` });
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
  }, {})).filter(([, n]) => n >= 2).sort((a, b) => b[1] - a[1]).slice(0, 15);
  // A domain shown as a group carries its own conversations (open it to see them), so
  // they are not repeated in the list below.
  const grouped = new Set(topDomains.map(([d]) => d));
  const inGroup = (it: QueueItem) => { const d = domainOf(it); return !!d && grouped.has(d); };
  const main = items.filter((it) => it.priority !== 'low' && !inGroup(it));
  const low = items.filter((it) => it.priority === 'low' && !inGroup(it));
  // What a domain's conversations are about, by PRISM's guesses: one company → File all
  // fits; several → decide one by one.
  const aboutOf = (d: string) => {
    const counts: Record<string, number> = {};
    let unclear = 0;
    items.filter((it) => domainOf(it) === d).forEach((it) => {
      if (it.suggested) counts[it.suggested.name] = (counts[it.suggested.name] || 0) + 1; else unclear += 1;
    });
    const parts = Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([n, k]) => `${n} ${k}`);
    if (unclear) parts.push(`not clear ${unclear}`);
    return { text: parts.length ? `About: ${parts.join(' · ')}` : '', companies: Object.keys(counts).length };
  };
  // A lender's domain is never remembered as one client's: unticked unless a person ticks it.
  const rememberByDefault = (it: QueueItem) => { const d = domainOf(it); return !d || !lenderish(d); };
  // Banks, NBFCs and other financiers write about MANY clients: never "file all on one".
  const lenderish = (d: string) => LENDER_RX.test(d.split('.')[0]) || items.some((it) => domainOf(it) === d && it.priority === 'low'
    && /lender/i.test(it.why_low || ''));
  const renderCard = (it: QueueItem) => {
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
              {it.why_low && <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.5 }}>Why it is here: {it.why_low}.</Typography>}
              {it.suggested && (
                <Chip size="small" sx={{ mt: 0.75 }} variant="outlined" color="primary"
                  label={`Reader's guess: ${it.suggested.name} (${Math.round(it.suggested.confidence * 100)}%, ${it.suggested.how})`} />
              )}
              {!!it.named?.length && (
                <Chip size="small" sx={{ mt: 0.75, maxWidth: '100%' }} variant="outlined" color="warning"
                  label={`Names a company PRISM does not have: ${it.named.join(', ')}`} />
              )}
              {!!it.several?.length && (
                <Chip size="small" sx={{ mt: 0.75, maxWidth: '100%' }} variant="outlined"
                  label={`Names several companies: ${it.several.join(', ')}`} />
              )}
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" sx={{ mt: 1 }}>
                <Autocomplete size="small" sx={{ minWidth: 280, flex: 1 }} options={companies}
                  value={p} isOptionEqualToValue={(a, b) => a.entityId === b.entityId}
                  onChange={(_, v) => setPicks((s) => ({ ...s, [it.key]: v }))}
                  renderInput={(params) => <TextField {...params} label="Company" id={`mailq-company-${it.key}`} />} />
                <FormControlLabel sx={{ mr: 0 }} label={<span style={{ fontSize: 12.5 }}>Remember the domain</span>}
                  control={<Checkbox size="small" id={`mailq-remember-${it.key}`} checked={remember[it.key] ?? rememberByDefault(it)}
                    onChange={(e) => setRemember((s) => ({ ...s, [it.key]: e.target.checked }))} />} />
                <Button size="small" variant="contained" disabled={!p || busy === it.key} onClick={() => attach(it)}>
                  {busy === it.key ? 'Filing…' : 'File on this company'}
                </Button>
                {!p && (
                  <Tooltip title="The company is not in PRISM yet: add it, then file this conversation on it">
                    <Button size="small" disabled={!!busy} onClick={() => void newCompany(it)}>New company…</Button>
                  </Tooltip>
                )}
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
  };
  // Companies the queue names that PRISM does not have: one line each, with everything
  // that waits only for it — conversations whose subject writes the name out, and Drive
  // folders called by it. Added once, all of it is placed.
  const missing = (() => {
    const by = new Map<string, { key: string; name: string; mail: QueueItem[]; folders: DriveFolder[] }>();
    items.forEach((it) => {
      const name = it.named?.[0]; const k = name ? nameKey(name) : '';
      if (!name || !k) return;
      const g = by.get(k) || { key: k, name, mail: [], folders: [] };
      g.mail.push(it); by.set(k, g);
    });
    folders.filter((f) => f.kind !== 'file' && !f.suggested).forEach((f) => {
      const fk = nameKey((f.path || f.name).split('/').pop() || f.name);
      if (!fk) return;
      const g = [...by.values()].find((x) => x.key === fk || x.key.startsWith(`${fk} `) || fk.startsWith(`${x.key} `));
      if (g) g.folders.push(f);
    });
    return [...by.values()].sort((a, b) => (b.mail.length + b.folders.length) - (a.mail.length + a.folders.length));
  })();
  const addMissing = async (g: (typeof missing)[number]) => {
    const r = await addCompany(g.name, user.full);
    if (r.error) { setToast({ sev: 'error', msg: r.error }); return; }
    if (!r.pick) return;
    setBusy(`n:${g.key}`);
    const first = nameKey(r.pick.label).split(' ')[0] || '';
    let ok = 0; const bad: string[] = [];
    for (const it of g.mail) {
      // The sender's own domain is remembered only when it is the company's (dexlerenergy.com
      // for Dexler Energy) — never a lender's, whose mail is about many clients.
      const d = domainOf(it); const label = (d || '').split('.')[0];
      const own = !!d && !lenderish(d) && first.length >= 4 && label.length >= 4 && (label.startsWith(first) || first.startsWith(label));
      const a = await mailboxService.attach(it.key, r.pick.entityId, own);
      if (a.ok) ok += 1; else bad.push(`${it.subject}: ${a.error}`);
    }
    for (const f of g.folders) {
      const m = await driveService.map(f.folder_id, r.pick.entityId);
      if (m.ok) ok += 1; else bad.push(`${f.name}: ${m.error}`);
    }
    setBusy(null);
    setToast(bad.length ? { sev: 'error', msg: `${r.pick.label} added; ${ok} placed, not placed: ${bad.slice(0, 3).join(' | ')}` }
      : { sev: 'success', msg: `${r.pick.label} added to PRISM; ${ok} item(s) placed on it. Mail that names it from now on files by itself.` });
    void qc.invalidateQueries({ queryKey: ['mailbox'] });
    void qc.invalidateQueries({ queryKey: ['drive'] });
  };
  const counts = { mail: items.filter((it) => it.priority !== 'low').length, drive: folders.length, links: linkLines(fetchItems) };
  const shown = sec ?? (isLoading || counts.mail ? 'mail' : counts.drive ? 'drive' : counts.links ? 'links' : 'mail');
  return (
    <Box>
      {missing.length > 0 && (
        <Paper variant="outlined" sx={{ p: 1.25, mb: 1.5, borderRadius: 2, bgcolor: tokens.paper }}>
          <Typography sx={{ fontSize: 13, fontWeight: 700 }}>Companies named here that PRISM does not have yet</Typography>
          <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 0.5 }}>
            These wait only because the company is missing. <b>Add to PRISM and file all</b> adds it (you can correct
            the name) and places everything listed on it; mail that names it afterwards files by itself. A company
            added under Clients has the same effect on the next reading pass.
          </Typography>
          {missing.map((g) => (
            <Stack key={g.key} direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap
              sx={{ borderTop: `1px solid ${tokens.line}`, py: 0.6 }}>
              <Typography sx={{ fontSize: 13, fontWeight: 600, flex: '1 1 260px', minWidth: 0, overflowWrap: 'anywhere' }}>{g.name}</Typography>
              <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                {[g.mail.length ? `${g.mail.length} conversation${g.mail.length === 1 ? '' : 's'}` : '',
                  g.folders.length ? `${g.folders.length} Drive folder${g.folders.length === 1 ? '' : 's'}` : ''].filter(Boolean).join(' · ')}
              </Typography>
              <Button size="small" variant="contained" disabled={!!busy} onClick={() => void addMissing(g)}>
                {busy === `n:${g.key}` ? 'Adding…' : 'Add to PRISM and file all'}
              </Button>
            </Stack>
          ))}
        </Paper>
      )}
      <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap sx={{ mb: 1.5 }}>
        {([['mail', 'Mail conversations'], ['drive', 'Drive folders and files'], ['links', 'Files to fetch']] as const).map(([k, t]) => (
          <Chip key={k} label={`${t} · ${counts[k]}`} onClick={() => setSec(k)}
            color={shown === k ? 'primary' : 'default'} variant={shown === k ? 'filled' : 'outlined'} />
        ))}
      </Stack>
      {/* A failed read says so; it used to return nothing, which reads as "no folder waiting". */}
      {waiting.drive.error && (
        <Alert severity="error" sx={{ fontSize: 12.5, mb: 1.5 }}>
          The Drive folders waiting for a company could not be read: {String((waiting.drive.error as Error).message)}
        </Alert>
      )}
      {waiting.links.error && (
        <Alert severity="error" sx={{ fontSize: 12.5, mb: 1.5 }}>
          The links waiting to be fetched could not be read: {String((waiting.links.error as Error).message)}
        </Alert>
      )}
      {shown === 'drive' && (
        <DriveFolders folders={folders} companies={companies} byId={byId} oversees={oversees} by={user.full}
          onToast={(t) => setToast(t)} />
      )}
      {shown === 'links' && <FetchList items={fetchItems} oversees={oversees} onToast={(t) => setToast(t)} />}
      {shown === 'mail' && (<>
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Conversations from connected mailboxes that could not be placed on a company. Pick the company and file it;
        with <b>remember the domain</b> ticked, the next mail from that address files by itself.
        {oversees ? ' You see every mailbox’s queue.' : ' You see your own mailbox’s queue.'}
      </Typography>
      {topDomains.length > 0 && (
        <GroupPanel
          title="Several conversations from one sender's domain"
          help={'Show opens a domain\'s conversations to file each on its own company. When they are all about one company, '
            + 'File all puts every one on it and remembers the domain, so the next mail files by itself. A lender\'s mail is '
            + 'about many clients, so it is filed one by one. Ignore all is for service providers (office, cards, data vendors) '
            + '— mail from them that names a company is still filed.'}
          groups={topDomains.map(([d, n]) => {
            const about = aboutOf(d);
            const many = lenderish(d) || about.companies > 1;
            return { key: d, label: `@${d}`, count: n, summary: about.text,
              perItem: many ? (lenderish(d) ? 'A lender or financier — its mail is about different companies: file each one (Show)'
                : 'About different companies — file each one (Show)') : undefined };
          })}
          renderItems={(d) => items.filter((it) => domainOf(it) === d).map(renderCard)}
          companies={companies} busy={busy}
          fileLabel="File all on this company"
          onFile={(g, p) => void fileDomain(g.key, p)}
          onIgnore={(g) => void ignoreDomain(g.key, g.count)}
          onLender={(g) => void markLender(g.key)} />
      )}
      {error && (
        <Alert severity="error" sx={{ fontSize: 12.5, mb: 1 }}>
          The mail queue could not be read, so conversations may be waiting that are not shown here: {String((error as Error).message)}
        </Alert>
      )}
      {isLoading && <Typography sx={{ fontSize: 13, color: tokens.muted }}>Reading the mail queue…</Typography>}
      {/* "Nothing waiting" only after a read that worked: a failed read is not an empty queue. */}
      {!isLoading && !error && main.length === 0 && (
        <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing waiting. Conversations the reader can place go straight to the timelines.</Typography>
      )}
      <Stack spacing={1}>
        {main.map(renderCard)}
      </Stack>
      {low.length > 0 && (
        <Accordion disableGutters variant="outlined" sx={{ mt: 1.5, borderRadius: 2, '&:before': { display: 'none' } }}>
          <AccordionSummary expandIcon={<ExpandMoreIcon />}>
            <Typography sx={{ fontSize: 13.5, fontWeight: 600 }}>
              Probably not needed ({low.length})
              <span style={{ fontWeight: 400, color: tokens.muted }}> — lenders' mail that names no client, one-line notes with no company or files</span>
            </Typography>
          </AccordionSummary>
          <AccordionDetails><Stack spacing={1}>{low.map(renderCard)}</Stack></AccordionDetails>
        </Accordion>
      )}
      </>)}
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
/** The book a Progressed Deals folder sits in. */
const BOOK: Record<string, string> = { own_book: 'Own Book · lending', syndication: 'Syndication · platform deal' };

function DriveFolders({ folders, companies, byId, oversees, by, onToast }: {
  folders: DriveFolder[]; companies: Pick[]; byId: Map<string, Pick>; oversees: boolean; by: string;
  onToast: (t: { sev: 'success' | 'error'; msg: string }) => void;
}) {
  const qc = useQueryClient();
  const [picks, setPicks] = useState<Record<string, Pick | null>>({});
  const [busy, setBusy] = useState<string | null>(null);
  if (folders.length === 0) {
    return <Typography sx={{ fontSize: 13, color: tokens.muted }}>No Drive folder or file is waiting.</Typography>;
  }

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
  // A folder of a company PRISM does not have: add the company and place the folder on
  // it in one step (it used to mean leaving for Clients and waiting for the next pass).
  const addNew = async (f: DriveFolder) => {
    const r = await addCompany((f.path || f.name).split('/').pop() || f.name, by);
    if (r.error) { onToast({ sev: 'error', msg: r.error }); return; }
    if (!r.pick) return;
    setBusy(f.folder_id);
    const m = await driveService.map(f.folder_id, r.pick.entityId);
    setBusy(null);
    void qc.invalidateQueries({ queryKey: ['mailbox', 'companies'] });
    if (!m.ok) {
      setPicks((s) => ({ ...s, [f.folder_id]: r.pick! }));
      onToast({ sev: 'error', msg: `${r.pick.label} was added to PRISM, but the folder could not be placed on it: ${m.error || 'try This is the company'}` });
      return;
    }
    onToast({ sev: 'success', msg: `${r.pick.label} added to PRISM and “${f.name}” placed on it. Its files are being filed in the Data Register.` });
    void qc.invalidateQueries({ queryKey: ['drive'] });
  };
  const ignore = async (f: DriveFolder) => {
    setBusy(f.folder_id);
    const r = await driveService.ignore(f.folder_id);
    setBusy(null);
    if (!r.ok) { onToast({ sev: 'error', msg: r.error || 'Could not ignore it.' }); return; }
    void qc.invalidateQueries({ queryKey: ['drive', 'queue'] });
  };

  // Items waiting from the same Drive folder ("Syndication/Ovik Solar/KYC", "…/Financials",
  // "…/Audit Report.pdf"): decided once for the folder.
  // Only items inside ONE group's folder are offered together ("Own Book/Sri Chakra": its
  // papers and member folders). Folders inside Own Book, Syndication or CAM are each a
  // different company — never "place all on one company".
  const parentOf = (f: DriveFolder) => (f.path || f.name).split('/').slice(0, -1).join('/');
  const groups = Object.entries(folders.filter((f) => f.under === 'group')
    .reduce<Record<string, DriveFolder[]>>((acc, f) => {
      const k = parentOf(f); if (k) (acc[k] = acc[k] || []).push(f); return acc;
    }, {})).filter(([, fs]) => fs.length >= 2).sort((a, b) => b[1].length - a[1].length);
  // What a group row carries is shown under that row (Show), not again in the list below.
  const inGroup = new Set(groups.flatMap(([, fs]) => fs.map((f) => f.folder_id)));
  const guessOf = (fs: DriveFolder[]): Pick | null => {
    const s = fs.find((f) => f.suggested)?.suggested;
    return s ? (byId.get(s.entity_id) || { entityId: s.entity_id, label: s.name }) : null;
  };
  // Companies PRISM does not know yet, per deal-stage folder, for the hint line.
  const unknownBy = folders.filter((f) => f.under !== 'group' && f.kind !== 'file' && !f.suggested)
    .reduce<Record<string, number>>((acc, f) => { const k = BOOK[f.book || ''] || parentOf(f) || 'top'; acc[k] = (acc[k] || 0) + 1; return acc; }, {});
  const mapGroup = async (key: string, p: Pick) => {
    const fs = folders.filter((f) => parentOf(f) === key);
    if (!window.confirm(`Place all ${fs.length} folder(s) and file(s) waiting in “${key}” on ${p.label}?`)) return;
    setBusy(`g:${key}`);
    let ok = 0; const bad: string[] = [];
    for (const f of fs) {
      const r = await driveService.map(f.folder_id, p.entityId);
      if (r.ok) ok += 1; else bad.push(`${f.name}: ${r.error}`);
    }
    setBusy(null);
    onToast(bad.length ? { sev: 'error', msg: `${ok} placed; not placed: ${bad.slice(0, 3).join(' | ')}` }
      : { sev: 'success', msg: `${ok} item(s) in “${key}” are ${p.label}. Their files are being filed.` });
    void qc.invalidateQueries({ queryKey: ['drive'] });
  };
  const ignoreGroup = async (key: string) => {
    const fs = folders.filter((f) => parentOf(f) === key);
    if (!window.confirm(`Never read the ${fs.length} item(s) waiting in “${key}”?`)) return;
    setBusy(`g:${key}`);
    for (const f of fs) await driveService.ignore(f.folder_id);
    setBusy(null);
    void qc.invalidateQueries({ queryKey: ['drive', 'queue'] });
  };

  const renderFolder = (f: DriveFolder) => {
          const p = pickFor(f);
          return (
            <Paper key={f.folder_id} variant="outlined" sx={{ p: 1.5, borderRadius: 2 }}>
              <Stack direction="row" spacing={1} alignItems="baseline" flexWrap="wrap">
                <Typography sx={{ fontSize: 14, fontWeight: 600 }}>{f.kind === 'file' ? '📄' : '📁'} {f.path || f.name}</Typography>
                {f.book && <Chip size="small" variant="outlined" color={f.book === 'own_book' ? 'success' : 'info'} label={BOOK[f.book]} />}
                <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                  {oversees ? `in ${f.owner}'s Drive` : 'in your Drive'}
                  {/^https?:\/\//i.test(f.link || '') ? <> · <a href={f.link || undefined} target="_blank" rel="noreferrer">open in Drive</a></> : null}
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
                {f.kind !== 'file' && (
                  <Tooltip title="This company is not in PRISM yet: add it and place this folder on it">
                    <Button size="small" disabled={busy === f.folder_id} onClick={() => void addNew(f)}>Add as a new company</Button>
                  </Tooltip>
                )}
                <Button size="small" color="inherit" disabled={busy === f.folder_id} onClick={() => ignore(f)}>Ignore</Button>
              </Stack>
            </Paper>
          );
  };
  return (
    <Box sx={{ mb: 2.5 }}>
      {groups.length > 0 && (
        <GroupPanel
          title="Several items waiting inside one group's folder"
          help="Papers and folders inside one group's folder (e.g. Own Book / Sri Chakra): PRISM's best guess is filled in — check it and place them all at once."
          groups={groups.map(([k, fs]) => ({ key: k, label: `📁 ${k}`, count: fs.length, guess: guessOf(fs) }))}
          companies={companies} busy={busy?.startsWith('g:') ? `@${busy.slice(2)}` : busy}
          fileLabel="Place all on this company"
          renderItems={(k) => (groups.find(([key]) => key === k)?.[1] || []).map(renderFolder)}
          onFile={(g, p) => void mapGroup(g.key, p)}
          onIgnore={(g) => void ignoreGroup(g.key)} />
      )}
      {Object.keys(unknownBy).length > 0 && (
        <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1 }}>
          Companies not in PRISM yet (each its own folder): {Object.entries(unknownBy).map(([k, n]) => `${k} ${n}`).join(' · ')}.
          <b> Add as a new company</b> on a folder's line adds it to PRISM (you can correct the name) and places the
          folder on it; or pick an existing company, or Ignore. Its deal — a lending deal for Own Book, a platform
          deal for Syndication — is added under Clients as before.
        </Typography>
      )}
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Customer folders whose company could not be told from the name, and files lying outside any company
        folder whose name names no company. Say which company each one is — once; it is remembered even if it is
        renamed. <b>Ignore</b> means it is never read.
      </Typography>
      <Stack spacing={1}>
        {folders.filter((f) => !inGroup.has(f.folder_id)).map(renderFolder)}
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
function FetchList({ items, oversees, onToast }: {
  items: FetchItem[]; oversees: boolean; onToast: (t: { sev: 'success' | 'error'; msg: string }) => void;
}) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  if (items.length === 0) {
    return <Typography sx={{ fontSize: 13, color: tokens.muted }}>No linked document is waiting.</Typography>;
  }
  // By company, and a link once: the same share sent in three mails is one file to ask for.
  type Line = { first: FetchItem; all: FetchItem[] };
  const byCo = new Map<string, { name: string; lines: Line[] }>();
  items.forEach((it) => {
    const k = it.entity_id || 'unknown';
    const co = byCo.get(k) || { name: it.entity_name || 'Unknown company', lines: [] };
    const line = co.lines.find((l) => l.first.url === it.url);
    if (line) line.all.push(it); else co.lines.push({ first: it, all: [it] });
    byCo.set(k, co);
  });
  const cos = [...byCo.entries()].sort((a, b) => b[1].lines.length - a[1].lines.length || a[1].name.localeCompare(b[1].name));
  const dismiss = async (key: string, its: FetchItem[]) => {
    setBusy(key);
    const bad: string[] = [];
    for (const it of its) { const r = await mailboxService.dismissFetch(it.key); if (!r.ok) bad.push(r.error || 'not dismissed'); }
    setBusy(null);
    if (bad.length) onToast({ sev: 'error', msg: `Could not dismiss ${bad.length} of ${its.length}: ${bad[0]}` });
    void qc.invalidateQueries({ queryKey: ['mailbox', 'fetch'] });
  };
  return (
    <Box sx={{ mb: 2.5 }}>
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Files a customer sent as a link that PRISM could not open, and attachments it could not file after three
        tries, by company. Ask the sender for the file, then dismiss the line. Google Drive links are tried again by themselves once the file is shared or the mailbox owner connects Drive.
      </Typography>
      <Stack spacing={0.75}>
        {cos.map(([k, co]) => {
          const all = co.lines.flatMap((l) => l.all);
          const isOpen = open[k] ?? co.lines.length <= 2;
          const services = Object.entries(co.lines.reduce<Record<string, number>>((acc, l) => {
            acc[l.first.service] = (acc[l.first.service] || 0) + 1; return acc; }, {})).map(([sv, n]) => `${sv} ${n}`).join(' · ');
          return (
            <Paper key={k} variant="outlined" sx={{ p: 1.25, borderRadius: 2 }}>
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                <Typography sx={{ fontSize: 13.5, fontWeight: 600 }}>{co.name}</Typography>
                <Typography sx={{ fontSize: 12, color: tokens.muted }}>{services}</Typography>
                <Box sx={{ flex: 1 }} />
                <Button size="small" variant="text" onClick={() => setOpen((o) => ({ ...o, [k]: !isOpen }))}
                  endIcon={<ExpandMoreIcon sx={{ transform: isOpen ? 'rotate(180deg)' : 'none' }} />}>
                  {isOpen ? 'Hide' : 'Show'} the {co.lines.length} {co.lines.length === 1 ? 'link' : 'links'}
                </Button>
                {co.lines.length > 1 && (
                  <Button size="small" color="inherit" disabled={!!busy}
                    onClick={() => { if (window.confirm(`Dismiss all ${co.lines.length} links waiting for ${co.name}?`)) void dismiss(k, all); }}>
                    {busy === k ? 'Dismissing…' : 'Dismiss all'}
                  </Button>
                )}
              </Stack>
              {isOpen && co.lines.map(({ first: it, all: same }) => (
                <Stack key={it.key} direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap
                  sx={{ borderTop: `1px solid ${tokens.line}`, mt: 0.75, pt: 0.75 }}>
                  <Chip size="small" label={it.service} variant="outlined" />
                  <Box sx={{ flex: 1, minWidth: 240 }}>
                    <Typography sx={{ fontSize: 12.5 }}>
                      {it.subject ? `“${it.subject}”` : it.service === ATTACHMENT ? 'An attached file' : 'A linked file'}
                      {same.length > 1 ? <b> · sent {same.length} times</b> : null}
                    </Typography>
                    <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                      {[it.date ? it.date.slice(0, 10) : '', it.who ? `from ${it.who}` : '', oversees ? it.mailbox : '', it.reason]
                        .filter(Boolean).join(' · ')}
                    </Typography>
                  </Box>
                  {it.service !== ATTACHMENT && <Button size="small" href={it.url} target="_blank" rel="noreferrer">Open link</Button>}
                  <Button size="small" color="inherit" disabled={!!busy} onClick={() => void dismiss(it.key, same)}>
                    {busy === it.key ? 'Dismissing…' : 'Dismiss'}
                  </Button>
                </Stack>
              ))}
            </Paper>
          );
        })}
      </Stack>
    </Box>
  );
}


/** One row per group (a sender's domain, a Drive folder): pick the company once and
 *  apply it to everything in the group, or ignore the group. */
function GroupPanel({ title, help, groups, companies, busy, fileLabel, onFile, onIgnore, onLender, renderItems }: {
  title: string; help: string;
  groups: { key: string; label: string; count: number; guess?: Pick | null; summary?: string; perItem?: string }[];
  companies: Pick[]; busy: string | null; fileLabel: string;
  onFile: (g: { key: string; count: number }, p: Pick) => void;
  onIgnore: (g: { key: string; count: number }) => void;
  onLender?: (g: { key: string; count: number }) => void;
  /** The group's own items, shown under it when opened — to decide one by one. */
  renderItems?: (key: string) => React.ReactNode;
}) {
  const [picks, setPicks] = useState<Record<string, Pick | null>>({});
  const [open, setOpen] = useState<Record<string, boolean>>({});
  return (
    <Paper variant="outlined" sx={{ p: 1.25, mb: 1.25, borderRadius: 2, bgcolor: tokens.paper }}>
      <Typography sx={{ fontSize: 13, fontWeight: 700 }}>{title}</Typography>
      <Typography sx={{ fontSize: 12.5, color: tokens.muted, mb: 1 }}>{help}</Typography>
      <Stack spacing={0.75}>
        {groups.map((g) => {
          const p = g.key in picks ? picks[g.key] : (g.guess ?? null);
          const on = busy === `@${g.key}`;
          const isOpen = !!open[g.key];
          return (
            <Box key={g.key} sx={{ borderTop: `1px solid ${tokens.line}`, pt: 0.75 }}>
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              <Typography sx={{ fontSize: 13, fontWeight: 600, minWidth: 200, flex: '0 1 320px', overflow: 'hidden',
                textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={g.label}>{g.label}</Typography>
              {renderItems ? (
                <Button size="small" variant="text" onClick={() => setOpen((o) => ({ ...o, [g.key]: !isOpen }))}
                  endIcon={<ExpandMoreIcon sx={{ transform: isOpen ? 'rotate(180deg)' : 'none' }} />}>
                  {isOpen ? 'Hide' : 'Show'} the {g.count} {g.count === 1 ? 'item' : 'items'}
                </Button>
              ) : <Chip size="small" label={`${g.count} waiting`} />}
              {g.perItem ? (
                <Typography sx={{ fontSize: 12.5, color: tokens.muted, flex: 1, minWidth: 240 }}>{g.perItem}</Typography>
              ) : (
                <>
                  <Autocomplete size="small" sx={{ minWidth: 240, flex: 1 }} options={companies} value={p}
                    isOptionEqualToValue={(a, b) => a.entityId === b.entityId}
                    onChange={(_, v) => setPicks((s) => ({ ...s, [g.key]: v }))}
                    renderInput={(params) => <TextField {...params} label="Company" />} />
                  <Button size="small" variant="contained" disabled={!p || !!busy} onClick={() => p && onFile(g, p)}>
                    {on ? 'Working…' : fileLabel}
                  </Button>
                </>
              )}
              {onLender && (
                <Tooltip title="A lender or financier: its mail that names no client moves to Probably not needed">
                  <span><Button size="small" color="inherit" disabled={!!busy} onClick={() => onLender(g)}>Lender</Button></span>
                </Tooltip>
              )}
              <Button size="small" color="inherit" disabled={!!busy} onClick={() => onIgnore(g)}>Ignore all</Button>
            </Stack>
            {g.summary && <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.25 }}>{g.summary}</Typography>}
            {isOpen && renderItems && <Stack spacing={1} sx={{ mt: 1, mb: 0.5, pl: { md: 2 } }}>{renderItems(g.key)}</Stack>}
            </Box>
          );
        })}
      </Stack>
    </Paper>
  );
}


/**
 * Tools → Review queue: everything PRISM leaves to a person, in one place. **Needs you**
 * (mail, Drive folders, links) and **Duplicates** wait on a person and are counted;
 * **Filed by PRISM**, **Documents placed** and **Left out** are there to check the
 * reader's work. (Duplicates was a separate card and dialog until release 408.)
 */
export default function MailQueue() {
  const [tab, setTab] = useState<'needs' | 'dups' | 'filed' | 'placed' | 'left'>('needs');
  const w = useWaiting();
  const needs = (w.queue.data || []).filter((it) => it.priority !== 'low').length + (w.drive.data || []).length
    + linkLines(w.links.data || []);
  const { data: dupCheck = 0 } = useQuery({
    queryKey: ['duplicates', 'to-check'],
    queryFn: async () => { const r = await duplicatesService.overview(); return r.ok ? r.items.reduce((n, c) => n + c.to_check, 0) : 0; },
    staleTime: 5 * 60_000,
  });
  return (
    <Box>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" allowScrollButtonsMobile
        sx={{ mb: 1.5, borderBottom: 1, borderColor: 'divider' }}>
        <Tab value="needs" label={needs ? `Needs you (${needs})` : 'Needs you'} />
        <Tab value="dups" label={dupCheck ? `Duplicates (${dupCheck})` : 'Duplicates'} />
        <Tab value="filed" label="Filed by PRISM" />
        <Tab value="placed" label="Documents placed by PRISM" />
        <Tab value="left" label="Left out" />
      </Tabs>
      {tab === 'needs' && <NeedsYou />}
      {tab === 'dups' && <DuplicatesPanel />}
      {tab === 'filed' && <FiledByPrism />}
      {tab === 'placed' && <PlacedByPrism />}
      {tab === 'left' && <LeftOut />}
    </Box>
  );
}

function FiledByPrism() {
  const { data, isLoading, error } = useQuery({
    queryKey: ['mailbox', 'filed'],
    queryFn: async () => { const r = await mailboxService.filed(30); if (!r.ok) throw new Error(r.error); return r.data!; },
    staleTime: 60_000,
  });
  const [q, setQ] = useState('');
  const rows = (data?.items || []).filter((r) => !q || `${r.entity_name} ${r.subject} ${r.matched_on}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <Box>
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Conversations and meetings the reader placed on a company by itself in the last 30 days, with why it chose the
        company. Nothing here waits for you — look through it when you want to check the reader. A wrong one: open the
        company's timeline and move or remove the interaction.
      </Typography>
      <TextField size="small" placeholder="Search company, subject or reason" value={q} onChange={(e) => setQ(e.target.value)} sx={{ mb: 1, minWidth: 320 }} />
      {error && <Alert severity="error" sx={{ fontSize: 12.5 }}>{String((error as Error).message)}</Alert>}
      {!isLoading && rows.length === 0 && <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing filed in this period.</Typography>}
      <Stack spacing={0.75}>
        {rows.slice(0, 500).map((r: FiledItem) => (
          <Paper key={r.key} variant="outlined" sx={{ p: 1.1, borderRadius: 1.5 }}>
            <Stack direction="row" spacing={1} alignItems="baseline" flexWrap="wrap" useFlexGap>
              <Typography sx={{ fontSize: 13.5, fontWeight: 600 }}>{r.entity_name || 'Company'}</Typography>
              <Typography sx={{ fontSize: 13 }}>{r.kind === 'meeting' ? '📅 ' : ''}{r.subject || '(subject not kept for filings before release 383)'}</Typography>
              {r.signal && r.signal !== 'NONE' && <Chip size="small" label={r.signal} color={r.signal === 'RED' ? 'error' : r.signal === 'AMBER' ? 'warning' : 'success'} variant="outlined" />}
            </Stack>
            <Typography sx={{ fontSize: 12, color: tokens.muted }}>
              {r.last_at ? `${day(r.last_at)} · ` : ''}{r.messages ?? '?'} message(s) · matched on {r.matched_on || '—'} · {r.mailboxes.join(', ')}
            </Typography>
          </Paper>
        ))}
      </Stack>
    </Box>
  );
}

/** The Data Register's folders (release 414) and the checklist rows in each. A document
 *  filed under one of the thirteen older codes is shown — and moved from — its new folder. */
const FOLDERS: { k: string; t: string; top: string; rows: { k: string; n: string }[] }[] = Object.values(LEAVES).map((l) => ({
  k: l.code, top: l.where[0], t: l.where.slice(1).join(' › '), rows: l.rows.map((r) => ({ k: r.k, n: r.n })) }));
const FOLDER_TOPS = [...new Set(FOLDERS.map((f) => f.top))];
const folderName = (k: string, r?: string | null) => whereText(k, r);
const rowName = (_sec: string, r?: string | null) => (r ? ROW_NAME[r] || r : '');
/** The new folder a stored (folder code, row) is in: the code itself, the row's folder, or the old code's own. */
const leafOf = (sec: string, r?: string | null) => leafCode(sec, r) || FOLDERS[0].k;
const monthName = (ym: string) => {
  const [y, m] = ym.split('-').map(Number);
  return new Date(y, (m || 1) - 1, 1).toLocaleString('en-IN', { month: 'short', year: 'numeric' });
};
const periodText = (p?: { from: string; to: string } | null) =>
  !p ? '' : p.from === p.to ? monthName(p.from) : `${monthName(p.from)} – ${monthName(p.to)}`;

/** Documents PRISM put on file by itself: look through them, accept the right ones, move
 *  a wrong one — PRISM then puts files with the same kind of name where you did. */
function PlacedByPrism() {
  const qc = useQueryClient();
  const { user } = useAuth();
  const [q, setQ] = useState('');
  const [days, setDays] = useState(14);
  const [moving, setMoving] = useState<Record<string, { sec: string; row: string }>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null);
  const { data, isLoading, error } = useQuery({
    queryKey: ['placed', days],
    queryFn: async () => { const r = await placedService.list(days); if (!r.ok) throw new Error(r.error); return r.data!; },
    staleTime: 60_000,
  });
  const rows = (data?.items || []).filter((r) => !q
    || `${r.company} ${r.name} ${folderName(r.section, r.row)} ${rowName(r.section, r.row)} ${r.placed_by}`.toLowerCase().includes(q.toLowerCase()));
  const refresh = () => void qc.invalidateQueries({ queryKey: ['placed'] });
  const accept = async (ids: string[]) => {
    setBusy(ids.length > 1 ? 'all' : ids[0]);
    const r = await documentsService.validateMany(ids, user.full, '');
    setBusy(null);
    setToast(r.ok ? { sev: 'success', msg: `${r.verified} accepted.` } : { sev: 'error', msg: r.error || 'Could not accept.' });
    refresh();
  };
  const move = async (it: PlacedItem) => {
    const m = moving[it.id];
    if (!m?.sec) return;
    setBusy(it.id);
    const r = await placedService.move(it.id, m.sec, m.row || null, it.name);
    setBusy(null);
    if (!r.ok) { setToast({ sev: 'error', msg: r.error || 'Could not move it.' }); return; }
    setToast({ sev: 'success', msg: `Moved to ${folderName(m.sec)}${m.row ? ` › ${rowName(m.sec, m.row)}` : ''}.`
      + (r.data?.learnt ? ` Files named like “${r.data.learnt}” will go there too.` : '') });
    setMoving((s) => { const n = { ...s }; delete n[it.id]; return n; });
    refresh();
  };
  return (
    <Box>
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        Documents PRISM put in a Data Register folder and row by itself — by their name and folders, or by reading them —
        and that nobody has accepted yet. Nothing here waits for you: look through it to check PRISM. <b>Move</b> a
        wrong one and PRISM puts files with the same kind of name there from now on
        {data?.lessons ? ` (${data.lessons} learnt so far)` : ''}.
      </Typography>
      <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }} flexWrap="wrap" useFlexGap>
        <TextField size="small" placeholder="Search company, file, folder or how" value={q} onChange={(e) => setQ(e.target.value)} sx={{ minWidth: 320 }} />
        <TextField select size="small" label="Placed in" value={days} onChange={(e) => setDays(Number(e.target.value))} sx={{ minWidth: 140 }}
          SelectProps={{ native: true }}>
          {[7, 14, 30, 90].map((d) => <option key={d} value={d}>last {d} days</option>)}
        </TextField>
        {rows.length > 0 && (
          <Button size="small" variant="outlined" disabled={!!busy} onClick={() => {
            if (window.confirm(`Accept all ${rows.length} shown as correctly placed?`)) void accept(rows.map((r) => r.id));
          }}>{busy === 'all' ? 'Accepting…' : `All ${rows.length} look right`}</Button>
        )}
      </Stack>
      {error && <Alert severity="error" sx={{ fontSize: 12.5 }}>{String((error as Error).message)}</Alert>}
      {!isLoading && rows.length === 0 && <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing placed in this period that is not checked yet.</Typography>}
      <Stack spacing={0.75}>
        {rows.slice(0, 300).map((r) => {
          const m = moving[r.id];
          const fold = FOLDERS.find((f) => f.k === (m?.sec || leafOf(r.section, r.row)));
          return (
            <Paper key={r.id} variant="outlined" sx={{ p: 1.1, borderRadius: 1.5 }}>
              <Stack direction="row" spacing={1} alignItems="baseline" flexWrap="wrap" useFlexGap>
                <Typography sx={{ fontSize: 13.5, fontWeight: 600 }}>{r.company || 'Company'}</Typography>
                <Typography sx={{ fontSize: 13 }}>📄 {r.name}</Typography>
                {r.period && <Chip size="small" variant="outlined" label={periodText(r.period)} />}
              </Stack>
              <Typography sx={{ fontSize: 12.5 }}>
                → <b>{folderName(r.section, r.row)}</b>{r.row ? <> › <b>{rowName(r.section, r.row)}</b></> : ' (in the folder, no row)'}
              </Typography>
              <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                by {r.placed_by || 'its name and folders'}{r.what ? ` · “${r.what}”` : ''}{r.at ? ` · ${day(r.at)}` : ''}
                {r.account ? ` · ${r.kind === 'drive' ? 'Drive of' : 'mail of'} ${r.account}` : ''}
              </Typography>
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap sx={{ mt: 0.75 }}>
                <Button size="small" variant="contained" disabled={!!busy} onClick={() => void accept([r.id])}>
                  {busy === r.id && !m ? 'Accepting…' : 'Looks right'}
                </Button>
                {!m && <Button size="small" disabled={!!busy} onClick={() => setMoving((s) => ({ ...s, [r.id]: { sec: leafOf(r.section, r.row), row: r.row && ROW_LEAF[r.row] === leafOf(r.section, r.row) ? r.row : '' } }))}>Move…</Button>}
                {m && (
                  <>
                    <TextField select size="small" label="Folder" value={m.sec} SelectProps={{ native: true }} sx={{ minWidth: 260 }}
                      onChange={(e) => setMoving((s) => ({ ...s, [r.id]: { sec: e.target.value, row: '' } }))}>
                      {FOLDER_TOPS.map((top) => (
                        <optgroup key={top} label={top}>
                          {FOLDERS.filter((f) => f.top === top).map((f) => <option key={f.k} value={f.k}>{f.t}</option>)}
                        </optgroup>
                      ))}
                    </TextField>
                    <TextField select size="small" label="Row" value={m.row} SelectProps={{ native: true }} sx={{ minWidth: 240 }}
                      onChange={(e) => setMoving((s) => ({ ...s, [r.id]: { ...m, row: e.target.value } }))}>
                      <option value="">— in the folder, no row —</option>
                      {(fold?.rows || []).map((x) => <option key={x.k} value={x.k}>{x.n}</option>)}
                    </TextField>
                    <Button size="small" variant="contained" disabled={!!busy} onClick={() => void move(r)}>{busy === r.id ? 'Moving…' : 'Move here'}</Button>
                    <Button size="small" color="inherit" onClick={() => setMoving((s) => { const n = { ...s }; delete n[r.id]; return n; })}>Cancel</Button>
                  </>
                )}
              </Stack>
            </Paper>
          );
        })}
      </Stack>
      <Snackbar open={!!toast} autoHideDuration={6000} onClose={() => setToast(null)}>
        {toast ? <Alert severity={toast.sev} onClose={() => setToast(null)}>{toast.msg}</Alert> : undefined}
      </Snackbar>
    </Box>
  );
}

function LeftOut() {
  const qc = useQueryClient();
  const [reason, setReason] = useState<string>('');
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null);
  const { data, isLoading, error } = useQuery({
    queryKey: ['mailbox', 'left-out'],
    queryFn: async () => { const r = await mailboxService.leftOut(); if (!r.ok) throw new Error(r.error); return r.data!; },
    staleTime: 60_000,
  });
  const rescue = async (it: LeftOutItem) => {
    setBusy(it.key);
    const r = await mailboxService.rescue(it.key);
    setBusy(null);
    if (!r.ok) { setToast({ sev: 'error', msg: r.error || 'Could not send it to review.' }); return; }
    setToast({ sev: 'success', msg: `“${it.subject}” is now under Needs you.` });
    void qc.invalidateQueries({ queryKey: ['mailbox'] });
  };
  const by = Object.entries(data?.by_reason || {}).sort((a, b) => b[1] - a[1]);
  const rows = (data?.items || []).filter((r) => !reason || r.reason === reason);
  return (
    <Box>
      <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1 }}>
        What the reader left out in the last 30 days, and why — subject and sender only. Colleagues' internal mail and
        Private/HR labels are never listed. If one matters, send it to <b>Needs you</b> and place it on its company.
      </Typography>
      <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap sx={{ mb: 1 }}>
        <Chip size="small" label={`All · ${data?.total ?? 0}`} color={reason ? 'default' : 'primary'} onClick={() => setReason('')} />
        {by.map(([k, n]) => (
          <Chip key={k} size="small" label={`${k} · ${n}`} color={reason === k ? 'primary' : 'default'} onClick={() => setReason(k)} />
        ))}
      </Stack>
      {error && <Alert severity="error" sx={{ fontSize: 12.5 }}>{String((error as Error).message)}</Alert>}
      {!isLoading && rows.length === 0 && <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing left out in this period.</Typography>}
      <Stack spacing={0.75}>
        {rows.slice(0, 500).map((r) => (
          <Paper key={r.key} variant="outlined" sx={{ p: 1.1, borderRadius: 1.5 }}>
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              <Box sx={{ flex: 1, minWidth: 240 }}>
                <Typography sx={{ fontSize: 13.5, fontWeight: 600 }}>{r.subject || '(no subject)'}</Typography>
                <Typography sx={{ fontSize: 12, color: tokens.muted }}>
                  {r.from_name ? `${r.from_name} <${r.from}>` : r.from} · {day(r.last_at)} · {r.reason} · {r.mailboxes.join(', ')}
                </Typography>
              </Box>
              <Button size="small" disabled={busy === r.key} onClick={() => void rescue(r)}>
                {busy === r.key ? 'Sending…' : 'This one matters'}
              </Button>
            </Stack>
          </Paper>
        ))}
      </Stack>
      <Snackbar open={!!toast} autoHideDuration={5000} onClose={() => setToast(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        <Alert severity={toast?.sev || 'success'} onClose={() => setToast(null)} sx={{ fontSize: 12.5 }}>{toast?.msg}</Alert>
      </Snackbar>
    </Box>
  );
}

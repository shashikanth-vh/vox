import { useCallback, useEffect, useRef, useState } from 'react';
import type { DragEvent } from 'react';
import { Dialog, DialogTitle, DialogContent, DialogActions, Button, Box, Typography, Alert, TextField, IconButton, Menu, MenuItem, Tooltip, Tabs, Tab, LinearProgress, ListSubheader, Autocomplete, ToggleButton, ToggleButtonGroup } from '@mui/material';
import { useMemo } from 'react';
import FolderIcon from '@mui/icons-material/Folder';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import PersonAddAltIcon from '@mui/icons-material/PersonAddAlt';
import FileUploadOutlinedIcon from '@mui/icons-material/FileUploadOutlined';
import CreateNewFolderOutlinedIcon from '@mui/icons-material/CreateNewFolderOutlined';
import AddIcon from '@mui/icons-material/Add';
import MoreVertIcon from '@mui/icons-material/MoreVert';
import CloseIcon from '@mui/icons-material/Close';
import { countedRecords, coverageOf, documentsService, needsReview } from '../../services/documentsService';
import type { DocEntry, FolderRecord, RegisterView } from '../../services/documentsService';
import { LEAVES, PRODUCT_KINDS, REQUIRED_ROWS, TOP, buildTree, countTree, fyList, keyOf } from '../../services/folderTree';
import type { FolderNode } from '../../services/folderTree';
import { clientsService } from '../../services/clientsService';
import { FileViewerDialog } from '../../components/documents/FileView';
import { DownloadSizeDialog } from '../../components/documents/DownloadSize';
import DownloadIcon from '@mui/icons-material/Download';
import { api, errText } from '../../api/http';
import { useAuth } from '../../auth/AuthContext';
import { can } from '../../auth/rbac';
import { tokens } from '../../theme';
import { FolderEntries } from '../Masters/DocumentsEntries';
import { BoardView } from '../Masters/DocumentsBoard';
import AccountTreeOutlinedIcon from '@mui/icons-material/AccountTreeOutlined';
import SpaceDashboardOutlinedIcon from '@mui/icons-material/SpaceDashboardOutlined';

const dayOf = (iso?: string) => {
  const d = iso ? new Date(iso) : null;
  return d && !Number.isNaN(d.getTime()) ? d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) : '';
};
const fmtKB = (b: number) => (b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB');

// A checklist slot can hold SEVERAL files — every director's KYC, twelve monthly bank
// statements, three years of audited accounts. The register keeps one live file per slot
// key (uploading into an occupied key supersedes it: that is "Replace"), so the second,
// third… file of a slot is filed under its own key: "dirkyc~2", "dirkyc~3". The register's
// checklist rollup reads the part before "~" as the slot, so they all count for it.
const SEP = '~';
const baseKey = (k: string) => k.split(SEP)[0];
// A person's extras are "~2", "~3"…; a reader's are "~x_…" and list after them.
const keyNo = (k: string) => (k.includes(SEP) ? Number(k.split(SEP)[1]) || 1000 : 1);
/** A document PRISM found and put on this row (mail / Drive), not a person's upload. */
const isFound = (k: string) => k.includes(`${SEP}x_`);

// Small file-type badge, coloured the way people recognise them.
function FileBadge({ name, missing }: { name: string; missing?: boolean }) {
  const ext = (name.split('.').pop() || '').toLowerCase();
  const [label, color] =
    missing ? ['', tokens.line]
      : ext === 'pdf' ? ['PDF', '#D93025']
        : ['xls', 'xlsx', 'xlsm', 'csv'].includes(ext) ? ['X', '#1D7044']
          : ['doc', 'docx'].includes(ext) ? ['W', '#2B579A']
            : ['png', 'jpg', 'jpeg', 'gif', 'webp'].includes(ext) ? ['IMG', '#7A4FC4']
              : ['zip', 'rar', '7z'].includes(ext) ? ['ZIP', tokens.am]
                : ['FILE', tokens.muted];
  return (
    <Box sx={{ width: 28, height: 28, borderRadius: 1, flexShrink: 0, display: 'flex', alignItems: 'center', justifyContent: 'center',
      fontSize: label.length > 2 ? 8.5 : 12, fontWeight: 800, letterSpacing: '.2px',
      ...(missing ? { border: `1.5px dashed ${color}` } : { bgcolor: color, color: '#fff' }) }}>{label}</Box>
  );
}

function ReviewPill({ e, req }: { e?: DocEntry; req: boolean }) {
  const [label, fg, bg] =
    !e ? (req ? ['Missing', tokens.bad, tokens.badBg] : ['Optional', tokens.muted, tokens.paper])
      : e.status === 'Verified' ? ['Accepted', tokens.ok, tokens.okBg]
        : e.status === 'Rejected' ? ['Rejected', tokens.bad, tokens.badBg]
          : e.review === 'team-drive' ? ['On file · team Drive', tokens.ink, tokens.paper]
            : e.review === 'placed' ? [e.placedBy?.startsWith('moved by') ? 'On file · moved here' : 'On file · placed by PRISM', tokens.ink, tokens.paper]
            : needsReview(e) ? ['Needs review', '#8A5D0F', '#FBEFD5']
            : ['On file', tokens.ink, tokens.paper];
  const why = e?.keptAsZip && e.status !== 'Verified' && e.status !== 'Rejected'
    ? `PRISM could not open this zip (${e.keptAsZip}). Open it yourself and upload what is inside, or accept it as it is.`
    : undefined;
  const how = e?.review === 'placed'
    ? (e.placedBy?.startsWith('moved by') ? `A person put this here (${e.placedBy}).`
      : `PRISM put this here by ${e.placedBy || 'its name and folders'}. An Admin can move it if it is wrong.`)
    : !why && e && needsReview(e) && !e.keptAsZip
      ? 'Neither its name nor what it says told PRISM where it belongs: choose its place.' : undefined;
  return (
    <Box component="span" title={why || how} sx={{ display: 'inline-block', px: 1.1, py: 0.3, borderRadius: 1.2, fontSize: 11.5, fontWeight: 600,
      color: fg, bgcolor: bg, whiteSpace: 'nowrap' }}>{why ? `${label} · zip not opened` : label}</Box>
  );
}

/** Where a file came from: E-mail and/or Drive, with every place listed on hover.
 *  The register keeps one copy; further sources of the same bytes are linked here. */
function SourceTags({ e }: { e: DocEntry }) {
  const src = (e.sources || []).filter((x) => x.kind === 'email' || x.kind === 'drive');
  if (!src.length) return null;
  const kinds = Array.from(new Set(src.map((x) => x.kind)));
  const tip = src.map((x) => `${x.label || x.kind}${x.account ? ` — ${x.account}` : ''}`).join('\n');
  return (
    <Tooltip title={<span style={{ whiteSpace: 'pre-line' }}>{tip}</span>} placement="bottom-start">
      <Box sx={{ display: 'flex', gap: 0.5, mt: 0.25 }}>
        {kinds.map((k) => (
          <Box key={k} component="span" sx={{ fontSize: 10.5, fontWeight: 700, px: 0.75, py: 0.1, borderRadius: 1,
            color: k === 'email' ? '#1F5FA8' : '#1D7044', bgcolor: k === 'email' ? '#E6EEF8' : '#E5F2EA' }}>
            {k === 'email' ? 'E-mail' : 'Drive'}
          </Box>
        ))}
        {src.length > 1 && (
          <Box component="span" sx={{ fontSize: 10.5, color: tokens.muted }}>seen in {src.length} places</Box>
        )}
      </Box>
    </Tooltip>
  );
}

type Row = { k: string; n: string; req: number };
type FileRef = { key: string; e: DocEntry };
// Add files to a checklist row, REPLACE one file (its own stored folder and slot, so the
// register supersedes exactly that file), or file loose papers in a folder. `sec` is the
// folder's key in the tree.
type Pick =
  | { kind: 'slot'; sec: string; dk: string; label: string; required: boolean }
  | { kind: 'replace'; sec: string; key: string; e: DocEntry; label: string; required: boolean }
  | { kind: 'adhoc'; sec: string };
/** An Admin's Move: the folder, and the row, year, person or deal within it. */
type MoveTo = { e: DocEntry; name: string; folder: string; row: string; fy: string; person: string; productId: string };

const TABS = ['Files', 'Conversations', 'Tasks', 'Decisions', 'Lenders'] as const;
// (on a phone the review column narrows, so a file's name keeps room to be read)
const GRID = { xs: 'minmax(0,1fr) 96px 36px', sm: 'minmax(0,1fr) 176px 36px' };
const FIRST = keyOf(LEAVES.kyc_borrower.where);
// How the Files tab is laid out (release 431): the overview Masters › Documents opens on —
// the three columns of folders under the company's summary — or the folder tree down the
// side, as this dialog always had. The choice is kept for next time.
type Layout = 'board' | 'tree';
const LAYOUT_KEY = 'atlas.register.layout';
const readLayout = (): Layout => { try { return localStorage.getItem(LAYOUT_KEY) === 'tree' ? 'tree' : 'board'; } catch { return 'board'; } };
const OPEN_AT_START = [TOP.cpi, TOP.intel, TOP.work, keyOf(LEAVES.kyc_borrower.where.slice(0, 2))];
const YEAR_HOW: Record<string, string> = {
  received: 'the paper does not say its year: placed by the date it came',
  page: 'year read from its first page', period: 'year read from the period it covers',
};

export default function DataRegisterDialog({ code, entityId: entityIdProp, open, onClose }: {
  code: string; entityId?: string; open: boolean; onClose: () => void }) {
  const { user } = useAuth();
  const ro = !can(user.roles, 'uploadDocs');
  // Who may move a file to another folder: Admin, and Management (release 418). The register enforces it.
  const admin = user.roles.includes('Admin') || user.roles.includes('Management');
  const c = clientsService.get(code);
  // The register keys documents by the COMPANY, so the entity id is what addresses them.
  // A caller that already knows it (the approval review) passes it in — the local client
  // cache only covers companies the clients screen has loaded.
  const entityId: string | undefined = entityIdProp || (c as any)?.entityId;
  const [view, setView] = useState<RegisterView>({ docs: {}, places: [], products: [] });
  const docs = view.docs;
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState('');
  const [progress, setProgress] = useState('');
  const [layout, setLayoutState] = useState<Layout>(readLayout);
  // '' is the overview: no folder open yet (the board layout starts there).
  const [sel, setSel] = useState(layout === 'tree' ? FIRST : '');
  const setLayout = (l: Layout) => {
    setLayoutState(l);
    try { localStorage.setItem(LAYOUT_KEY, l); } catch { /* private window */ }
    if (l === 'tree' && !sel) setSel(FIRST);
    // Overview always means the whole register on one screen, from any folder (release 436).
    if (l === 'board') setSel('');
  };
  const [openKeys, setOpenKeys] = useState<Set<string>>(new Set(OPEN_AT_START));
  const [tab, setTab] = useState<(typeof TABS)[number]>('Files');
  // Where a drag is hovering: a slot key, '*' for the folder itself, or nothing.
  const [dropAt, setDropAt] = useState('');
  // Release 442: checklist rows with no file yet are tucked under one line ("2 expected
  // documents are not on file yet — Show"), so a folder reads as the files it holds.
  const [showEmpty, setShowEmpty] = useState(false);
  // Folders and people named here but not yet holding a file. The register has no empty
  // folders — one exists once something is filed under it — so these live in the session
  // until the first upload makes them real.
  const [newFolders, setNewFolders] = useState<string[]>([]);
  const [newPersons, setNewPersons] = useState<string[]>([]);
  const [folderDlg, setFolderDlg] = useState<{ person: boolean; name: string } | null>(null);
  const [menu, setMenu] = useState<{ el: HTMLElement; sec: string; dd: Row; f: FileRef; title: string; slot: boolean } | null>(null);
  const [mv, setMv] = useState<MoveTo | null>(null);
  const [mvBusy, setMvBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const pickRef = useRef<Pick | null>(null);

  // What PRISM itself made that belongs in a folder: filed VOCX conversations, PULSE alerts,
  // IRG versions. Listed above the folder's files; each is opened on its own screen.
  const [records, setRecords] = useState<Record<string, FolderRecord[]>>({});
  const reload = useCallback(() => {
    documentsService.register(code, entityId).then(setView).catch(() => setView({ docs: {}, places: [], products: [] }));
    documentsService.records(entityId).then(setRecords).catch(() => setRecords({}));
  }, [code, entityId]);
  const recordsOf = (n?: FolderNode): FolderRecord[] => (n?.leaf && !n.person ? records[n.leaf.code] || [] : []);
  useEffect(() => {
    if (open) { setErr(''); setSel(readLayout() === 'tree' ? FIRST : ''); setOpenKeys(new Set(OPEN_AT_START)); setNewFolders([]); setNewPersons([]); reload(); }
  }, [open, reload]);

  // The structure (Customer Provided Info, Evam Intelligence, Evam Workings …) with this
  // company's years, people and deals, and any folder that holds a document.
  const tree = useMemo(() => buildTree({ places: view.places, products: view.products, folders: newFolders, persons: newPersons }),
    [view.places, view.products, newFolders, newPersons]);
  const nodes = tree.nodes;
  const counts = useMemo(() => countTree(tree, (k) => Object.values(docs[k] || {}), needsReview,
    (n) => (n.leaf && !n.person ? countedRecords(n.leaf.code, records[n.leaf.code]) : 0)), [tree, docs, records]);
  const folder: FolderNode | undefined = nodes[sel] || (layout === 'tree' ? nodes[FIRST] : undefined);
  const overview = layout === 'board' && !folder;
  const go = (key: string) => {
    setSel(key);
    setOpenKeys((o) => { const n = new Set(o); const path = key.split('\n'); path.forEach((_, i) => n.add(keyOf(path.slice(0, i + 1)))); return n; });
  };
  const toggle = (key: string) => setOpenKeys((o) => { const n = new Set(o); if (n.has(key)) n.delete(key); else n.add(key); return n; });

  /** The checklist rows of a folder (none for a folder a person made, or a holding one). */
  const fixedRows = (f?: FolderNode): Row[] => (f?.leaf?.rows || []).map((r) => ({ k: r.k, n: r.n, req: r.req ? 1 : 0 }));

  /** The files a checklist row holds here: its own key and every "key~…", in filing order. */
  const filesOf = (sec: string, dk: string): FileRef[] =>
    Object.entries(docs[sec] || {})
      .filter(([k]) => k === dk || k.startsWith(dk + SEP))
      .map(([key, e]) => ({ key, e }))
      .sort((a, b) => keyNo(a.key) - keyNo(b.key));

  /** The checklist rows of a folder that hold no file yet. */
  const emptyRows = (f: FolderNode): Row[] => fixedRows(f).filter((dd) => !filesOf(f.key, dd.k).length);

  const rowsOf = (f: FolderNode): Row[] => {
    const store = docs[f.key] || {};
    const fixed = fixedRows(f);
    return [...fixed,
      // loose papers in this folder — every key the checklist does not claim is its own row
      ...Object.entries(store)
        .filter(([k]) => !fixed.some((dd) => dd.k === baseKey(k)))
        .map(([k, e]) => ({ k, n: e.label || e.name, req: 0 }))];
  };

  // Files go up one at a time, so a refusal names its file and the rest still land.
  const uploadFiles = async (p: Pick, files: File[]) => {
    const node = nodes[p.sec];
    if (!files.length || !node?.section) return;
    const list = p.kind === 'replace' ? files.slice(0, 1) : files;
    const stamp = Date.now().toString(36);
    const fails: string[] = [];
    setErr('');
    for (let i = 0; i < list.length; i++) {
      const f = list[i];
      // A new file always gets a key of its own: the same row is in every year's folder,
      // and a shared key would make this year's file replace last year's.
      const slotKey = p.kind === 'slot' ? `${p.dk}${SEP}u${stamp}${i}`
        : p.kind === 'replace' ? (p.e.slot || p.key)
          : 'x_' + stamp + i;
      setBusy(p.kind === 'adhoc' ? p.sec + '*' : p.sec + (p.kind === 'slot' ? p.dk : baseKey(p.key)));
      setProgress(list.length > 1 ? `${i + 1} of ${list.length}` : '');
      const r = await documentsService.upload({ code, entityId,
        section: p.kind === 'replace' ? (p.e.section || node.section) : node.section, slotKey, node: node.key,
        fy: node.fy, person: node.person, productId: node.productId,
        title: p.kind === 'adhoc' ? f.name.replace(/\.[^.]+$/, '') : p.label,
        required: p.kind === 'adhoc' ? false : p.required, file: f, by: user.full, sectionTitle: node.path.slice(1).join(' › ') });
      if (!r.ok) fails.push(`${f.name}: ${r.error || 'the upload was refused'}`);
    }
    setBusy(''); setProgress('');
    if (fails.length) setErr(fails.length === 1 ? fails[0] : `${fails.length} of ${list.length} uploads failed — ${fails.join(' · ')}`);
    reload();
  };
  // Replace takes one file (it supersedes one document); every other pick takes many.
  const pick = (p: Pick) => {
    pickRef.current = p;
    if (fileRef.current) { fileRef.current.multiple = p.kind !== 'replace'; fileRef.current.click(); }
  };
  const onPicked = (list: FileList | null) => {
    const p = pickRef.current; pickRef.current = null;
    if (p && list) void uploadFiles(p, Array.from(list));
  };

  // Drag and drop: onto a checklist row files into that row; anywhere else in the
  // pane files loose papers into the open folder.
  const dragHas = (ev: DragEvent) => Array.from(ev.dataTransfer?.types || []).includes('Files');
  const dragOver = (ev: DragEvent, at: string) => {
    if (ro || busy || !dragHas(ev) || !folder?.section) return;
    ev.preventDefault(); ev.stopPropagation();
    ev.dataTransfer.dropEffect = 'copy';
    if (dropAt !== at) setDropAt(at);
  };
  const drop = (ev: DragEvent, p: Pick) => {
    if (ro || busy || !dragHas(ev) || !folder?.section) return;
    ev.preventDefault(); ev.stopPropagation();
    setDropAt('');
    void uploadFiles(p, Array.from(ev.dataTransfer.files || []));
  };

  const verify = async (e: DocEntry) => {
    if (!e.id) return;
    setErr(''); setBusy(e.id);
    const r = await documentsService.validate(e.id, '', user.full, code);
    setBusy('');
    if (!r.ok) { setErr(r.error || 'The verification was refused.'); return; }
    reload();
  };
  /** Files in a folder still waiting for a reviewer (not accepted, not rejected). */
  const pendingIn = (sec: string): DocEntry[] =>
    Object.values(docs[sec] || {}).filter(needsReview);
  const acceptAll = async (sec: string, title: string) => {
    const ids = pendingIn(sec).map((e) => e.id!) ;
    if (!ids.length) return;
    if (!confirm(`Accept all ${ids.length} file${ids.length === 1 ? '' : 's'} needing review in “${title}”? `
      + 'Accepting says you have looked at them; a wrong one can still be rejected later.')) return;
    setErr(''); setBusy(sec + '#accept');
    const r = await documentsService.validateMany(ids, user.full, code);
    setBusy('');
    if (!r.ok) setErr(r.error || 'The acceptance was refused.');
    else if (r.skipped.length) {
      const why = [...new Set(r.skipped.map((x) => x.why))].join('; ');
      setErr(`${r.verified} accepted; ${r.skipped.length} not accepted (${why}).`);
    }
    reload();
  };
  const [ren, setRen] = useState<{ id: string; name: string } | null>(null);
  const [renBusy, setRenBusy] = useState(false);
  const renameSave = async () => {
    if (!ren || !ren.name.trim()) return;
    setRenBusy(true); setErr('');
    const r = await documentsService.rename(ren.id, ren.name);
    setRenBusy(false);
    if (!r.ok) { setErr(r.error || 'The rename was refused.'); return; }
    setRen(null); reload();
  };
  const remove = async (sec: string, key: string, sectionTitle: string, e: DocEntry) => {
    if (!confirm(`Remove ${e.label} (${e.name})?`)) return;
    setErr('');
    const r = await documentsService.remove(code, sec, key, e, user.full, sectionTitle);
    if (!r.ok) { setErr(r.error || 'The removal was refused.'); return; }
    reload();
  };
  // View shows the file HERE (release 411). It used to download it and leave the person
  // to find and open the download; Download is still one press away inside the viewer.
  const [viewing, setViewing] = useState<DocEntry | null>(null);
  const show = (e: DocEntry) => setViewing(e);
  const download = (e: DocEntry) => void documentsService.download(e).then((r) => {
    if (!r.ok) setErr(r.error || 'The file could not be fetched.');
  });
  // A smaller copy to send (a bank's upload page takes files up to a size): one file, or
  // the open folder as a zip. The files on record are not changed.
  const [note, setNote] = useState('');
  const [sizeFor, setSizeFor] = useState<{ file?: DocEntry; name: string; folder?: FolderNode } | null>(null);
  const [sizeBusy, setSizeBusy] = useState(false);
  const [sizeSaid, setSizeSaid] = useState('');   // how far a download is (release 437)
  const downloadSized = async (maxKb: number | null) => {
    if (!sizeFor) return;
    setSizeBusy(true); setSizeSaid(''); setErr(''); setNote('');
    const r = sizeFor.file
      ? (maxKb ? await documentsService.downloadSmaller(sizeFor.file, maxKb) : await documentsService.download(sizeFor.file))
      : await documentsService.downloadAll(entityId || '', c.name, { under: sizeFor.folder?.path, maxFileKb: maxKb, onProgress: setSizeSaid });
    setSizeBusy(false); setSizeSaid(''); setSizeFor(null);
    if (!r.ok) setErr(r.error || 'The download could not be made.');
    else { const said = (r as { note?: string }).note; if (said) setNote(said); }
  };
  // "New folder" makes a folder of the company's own (under Other folders); inside
  // Promoter KYC it makes a person's folder instead.
  const personHome = folder?.leaf?.by === 'person' ? keyOf(folder.leaf.where) : '';
  const createFolder = () => {
    const name = (folderDlg?.name || '').replace(/\s+/g, ' ').trim();
    if (!name || !folderDlg) return;
    const base = folderDlg.person ? LEAVES.kyc_promoter.where : [TOP.other];
    const hit = Object.values(nodes).find((n) => n.path.length === base.length + 1
      && keyOf(n.path.slice(0, -1)) === keyOf(base) && n.title.toLowerCase() === name.toLowerCase());
    if (!hit) (folderDlg.person ? setNewPersons : setNewFolders)((p) => [...p, name]);
    go(hit ? hit.key : keyOf([...base, name])); setFolderDlg(null);
  };

  // An Admin's Move: any file, to any folder of the structure.
  const years = useMemo(() => fyList(new Date(), view.places.map((p) => p.fy)), [view.places]);
  const people = useMemo(() => [...new Set([...view.places.map((p) => p.person || '').filter(Boolean), ...newPersons])].sort(), [view.places, newPersons]);
  const startMove = (f: FileRef, name: string) => {
    const pl = f.e.place;
    const leaf = pl && LEAVES[pl.leaf] ? pl.leaf : '';
    setMv({ e: f.e, name, folder: leaf, row: leaf && pl?.row && LEAVES[leaf].rows.some((r) => r.k === pl.row) ? String(pl.row) : '',
      fy: pl?.fy_from === 'set' ? String(pl.fy || '') : '', person: pl?.person || '', productId: pl?.product?.id || '' });
  };
  const moveSave = async () => {
    if (!mv?.e.id || !mv.folder) return;
    const leaf = LEAVES[mv.folder];
    setMvBusy(true); setErr('');
    const r = await documentsService.move(mv.e.id, { folder: mv.folder, row: mv.row || null,
      ...(leaf?.by === 'fy' ? { fy: mv.fy } : {}), ...(leaf?.by === 'person' ? { person: mv.person } : {}),
      ...(leaf?.by === 'product' && mv.productId ? { product_id: mv.productId } : {}) });
    setMvBusy(false);
    if (!r.ok) { setErr(r.error || 'The move was refused.'); setMv(null); return; }
    setMv(null);
    if (r.place?.path) go(keyOf(r.place.path));
    reload();
  };

  // "Entity … not found" here means the COMPANY ROW was deleted while its book lived
  // on (possible before the register's referential guard existed). Soft-deleted rows
  // are restorable, and this id is exactly the row to bring back.
  const senior = user.roles.includes('Admin') || user.roles.includes('Management');
  const entityGone = /entity .* not found/i.test(err);
  const restore = async () => {
    if (!entityId) return;
    setBusy('restore'); setErr('');
    try {
      await api.post(`/entities/${entityId}/restore`);
      reload();
    } catch (e: any) {
      setErr(errText(e?.response?.data) || 'The restore was refused.');
    }
    setBusy('');
  };

  // The required papers, each counted once wherever it is filed. Found papers alone never
  // complete the checklist: a row counts once a person's own file is on it, or a found
  // one was accepted (or the team filed it in its own Drive).
  const rowDone = useMemo(() => {
    const done = new Set<string>();
    Object.values(docs).forEach((slots) => Object.entries(slots).forEach(([k, e]) => {
      if (REQUIRED_ROWS.has(baseKey(k)) && (!isFound(k) || !needsReview(e))) done.add(baseKey(k));
    }));
    return done;
  }, [docs]);
  const totReq = REQUIRED_ROWS.size;
  const gotReq = rowDone.size;
  const pct = totReq ? Math.round((gotReq / totReq) * 100) : 0;

  const treeItem = (n: FolderNode, depth: number): JSX.Element => {
    const active = folder?.key === n.key;
    const isOpen = openKeys.has(n.key);
    const x = counts[n.key] || { n: 0, review: 0 };
    return (
      <Box key={n.key}>
        <Box component="button" type="button" onClick={() => { setSel(n.key); if (n.children.length && !(active && isOpen)) setOpenKeys((o) => new Set(o).add(n.key)); else if (n.children.length) toggle(n.key); }}
          aria-expanded={n.children.length ? isOpen : undefined} aria-current={active ? 'true' : undefined}
          sx={{ all: 'unset', boxSizing: 'border-box', width: '100%', display: 'flex', alignItems: 'center', gap: 0.6,
            pl: 0.4 + depth * 1.5, pr: 0.8, py: 0.6, borderRadius: 1.5, cursor: 'pointer', fontSize: depth ? 13 : 13.5,
            fontWeight: active || !depth ? 700 : 500, color: tokens.ink, bgcolor: active ? '#E3F2EE' : 'transparent',
            '&:hover': { bgcolor: active ? '#E3F2EE' : tokens.paper },
            '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: -2 } }}>
          {n.children.length ? (
            <Box component="span" role="presentation" onClick={(ev) => { ev.stopPropagation(); toggle(n.key); }}
              sx={{ display: 'flex', color: tokens.muted }}>
              {isOpen ? <ExpandMoreIcon sx={{ fontSize: 18 }} /> : <ChevronRightIcon sx={{ fontSize: 18 }} />}
            </Box>
          ) : <Box component="span" sx={{ width: 18, flexShrink: 0 }} />}
          {isOpen && n.children.length ? <FolderOpenIcon sx={{ fontSize: 18, color: n.holding ? tokens.am : '#C99A2E' }} />
            : <FolderIcon sx={{ fontSize: 18, color: x.n ? (n.holding ? tokens.am : '#C99A2E') : '#DCC9A0' }} />}
          <Box component="span" title={n.title} sx={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{n.title}</Box>
          {x.review > 0 && (
            <Tooltip title={`${x.review} file${x.review === 1 ? '' : 's'} needing review`}>
              <Box component="span" sx={{ fontSize: 10.5, fontWeight: 700, color: '#8A5D0F', bgcolor: '#FBEFD5',
                borderRadius: 99, px: 0.7, py: 0.1 }}>{x.review}</Box>
            </Tooltip>
          )}
          {x.n > 0 && (
            <Tooltip title={`${x.n} file${x.n === 1 ? '' : 's'}`}>
              <Box component="span" sx={{ fontSize: 11, fontWeight: 700, color: tokens.ink, bgcolor: tokens.paper,
                borderRadius: 99, px: 0.8, py: 0.1, minWidth: 20, textAlign: 'center' }}>{x.n}</Box>
            </Tooltip>
          )}
        </Box>
        {isOpen && n.children.map((ch) => treeItem(ch, depth + 1))}
      </Box>
    );
  };

  const headCell = { fontSize: 12.5, fontWeight: 600, color: tokens.muted };
  const lineSx = (at: string) => ({
    display: 'grid', gridTemplateColumns: GRID, alignItems: 'center', columnGap: 1.5,
    px: 1.5, py: 1.2, borderBottom: `1px solid ${tokens.line}`,
    ...(dropAt === at ? { outline: `2px dashed ${tokens.teal}`, outlineOffset: -2, bgcolor: '#E3F2EE' } : {}),
  });

  /** The name a file goes by. Rename sets the TITLE; until then a loose paper's title is
   *  its file name and a checklist file's title is the checklist row's — so a checklist
   *  file shows its file name until someone renames it. */
  const shownName = (f: FileRef, dd: Row, slot: boolean) =>
    slot ? (f.e.label && f.e.label !== dd.n ? f.e.label : f.e.name) : (f.e.label || f.e.name);

  /** One file line: badge, name (and the row it belongs to), review, actions. */
  const fileLine = (sec: string, title: string, dd: Row, f: FileRef, slot: boolean, subIn?: string) => {
    // The uploaded file's name goes beneath once the shown name no longer says it
    // (a checklist file that is not renamed shows the row's name there instead).
    const stem = f.e.name.replace(/\.[^.]+$/, '');
    const shown = shownName(f, dd, slot);
    const renamed = shown !== f.e.name && shown !== stem;
    const sub = renamed ? (slot && subIn ? `${subIn} · ${f.e.name}` : f.e.name) : (slot ? subIn : undefined);
    const how = f.e.place?.fy_from === 'received' ? YEAR_HOW.received : undefined;
    return (
    <>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.4, minWidth: 0 }}>
        <FileBadge name={f.e.name} />
        <Box sx={{ minWidth: 0 }}>
          <Tooltip title={`${f.e.name} · ${fmtKB(f.e.size)} · ${f.e.by} · ${f.e.when}`} placement="top-start">
            <Typography noWrap role="button" tabIndex={0} onClick={() => show(f.e)}
              onKeyDown={(ev) => { if (ev.key === 'Enter') show(f.e); }}
              sx={{ fontSize: 14, color: tokens.ink, cursor: 'pointer', '&:hover, &:focus-visible': { color: tokens.tealHi, textDecoration: 'underline', outline: 'none' } }}>
              {shown}
            </Typography>
          </Tooltip>
          {sub && <Typography noWrap sx={{ fontSize: 11.5, color: tokens.muted }}>{sub}</Typography>}
          {f.e.cameAs && (
            <Typography noWrap title={`PRISM named this file from ${f.e.namedFrom || 'its content'}. It came as ${f.e.cameAs}.`}
              sx={{ fontSize: 11.5, color: tokens.muted }}>came as {f.e.cameAs}</Typography>
          )}
          {f.e.locked && (
            <Typography noWrap sx={{ fontSize: 11.5, color: '#8A5D0F', fontWeight: 600 }}>
              Locked — open it to type its password
            </Typography>
          )}
          {f.e.unlockedHow && (
            <Typography noWrap title={`It came locked. PRISM opened it with ${f.e.unlockedHow}; the password is not stored.`}
              sx={{ fontSize: 11.5, color: tokens.muted }}>came locked · opened by PRISM</Typography>
          )}
          {how && <Typography noWrap sx={{ fontSize: 11.5, color: tokens.warn }}>{how}{admin ? ' — Move sets it' : ''}</Typography>}
          <SourceTags e={f.e} />
        </Box>
      </Box>
      <Box>{busy === f.e.id ? <Typography sx={{ fontSize: 12, color: tokens.muted }}>Working…</Typography> : <ReviewPill e={f.e} req={!!dd.req} />}</Box>
      <Box>
        <IconButton aria-label={`Actions for ${f.e.name}`}
          onClick={(ev) => setMenu({ el: ev.currentTarget, sec, dd, f, title, slot })}>
          <MoreVertIcon sx={{ fontSize: 20 }} />
        </IconButton>
      </Box>
    </>
    );
  };

  const mvLeaf = mv ? LEAVES[mv.folder] : undefined;
  const mvDeals = mvLeaf?.by === 'product' ? view.products.filter((p) => p.kind === mvLeaf.kind && !p.id.startsWith('demo-')) : [];
  const moveGroups: [string, string[]][] = [
    [TOP.cpi, Object.keys(LEAVES).filter((k) => LEAVES[k].top === 'cpi')],
    [TOP.intel, Object.keys(LEAVES).filter((k) => LEAVES[k].top === 'intel')],
    ...PRODUCT_KINDS.map((pk) => [`${TOP.work} — ${pk.title}`, Object.keys(LEAVES).filter((k) => LEAVES[k].kind === pk.kind)] as [string, string[]]),
  ];

  return (
    <Dialog open={open} onClose={onClose} maxWidth="xl" fullWidth PaperProps={{ sx: { height: 'min(820px, 92vh)' } }}>
      <DialogTitle sx={{ fontSize: 16, display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap' }}>
        <Box sx={{ flex: 1, minWidth: 0 }}>Data Register — {c.name}</Box>
        {totReq > 0 && (
          <Box sx={{ width: { xs: '100%', sm: 220 }, order: { xs: 3, sm: 0 } }}>
            <Typography sx={{ fontSize: 11.5, color: tokens.muted, mb: 0.4 }}>
              <b>{gotReq} of {totReq}</b> required on file · {pct}%
            </Typography>
            <LinearProgress variant="determinate" value={pct}
              sx={{ height: 5, borderRadius: 99, bgcolor: tokens.paper, '& .MuiLinearProgress-bar': { bgcolor: tokens.tealHi } }} />
          </Box>
        )}
        <Tooltip title="Close">
          <IconButton aria-label="Close the Data Register" onClick={onClose} edge="end"
            sx={{ width: 40, height: 40, color: tokens.muted }}>
            <CloseIcon />
          </IconButton>
        </Tooltip>
      </DialogTitle>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto"
        sx={{ px: 2, borderTop: `1px solid ${tokens.line}`,
          '& .MuiTab-root': { textTransform: 'none', fontSize: 14.5, fontWeight: 500, color: tokens.ink, minHeight: 46, px: 2.5 },
          '& .MuiTab-root.Mui-selected': { color: tokens.teal, fontWeight: 700 },
          '& .MuiTabs-indicator': { bgcolor: tokens.teal, height: 3 } }}>
        {TABS.map((t) => <Tab key={t} value={t} label={t} />)}
      </Tabs>
      <DialogContent dividers sx={{ p: 0, display: 'flex', minHeight: 0 }}>
        <input ref={fileRef} type="file" hidden multiple onChange={(ev) => { onPicked(ev.target.files); ev.target.value = ''; }} />

        {tab !== 'Files' ? (
          <Box sx={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
            <Typography sx={{ fontSize: 13, color: tokens.muted }}>Nothing in {tab} yet.</Typography>
          </Box>
        ) : (<>
        {/* Folders — down the side in the tree layout; the board layout finds them on the overview */}
        {layout === 'tree' && (
        <Box component="nav" aria-label="Folders" sx={{ width: { xs: 220, md: 300 }, flexShrink: 0, borderRight: `1px solid ${tokens.line}`, p: 1, overflowY: 'auto',
          display: 'flex', flexDirection: 'column', gap: 0.2 }}>
          {tree.roots.map((n) => treeItem(n, 0))}
        </Box>
        )}

        {/* Pane — a drop anywhere here files loose papers into the open folder */}
        <Box sx={{ flex: 1, minWidth: 0, p: 2.5, overflowY: 'auto',
            ...(dropAt === '*' ? { outline: `2px dashed ${tokens.teal}`, outlineOffset: -6, bgcolor: '#F4FAF8' } : {}) }}
          onDragOver={(ev) => folder && dragOver(ev, '*')}
          onDragLeave={(ev) => { if (ev.currentTarget === ev.target) setDropAt(''); }}
          onDrop={(ev) => folder && drop(ev, { kind: 'adhoc', sec: folder.key })}>
          <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1, mb: 1.5 }}>
            <Box component="nav" aria-label="Where you are" sx={{ flex: 1, minWidth: 0, display: 'flex', flexWrap: 'wrap', alignItems: 'center', columnGap: 0.75, fontSize: 14 }}>
              {layout === 'board' && (folder
                ? <Box component="button" type="button" onClick={() => setSel('')}
                    sx={{ all: 'unset', cursor: 'pointer', color: tokens.teal, '&:hover, &:focus-visible': { textDecoration: 'underline' } }}>All folders</Box>
                : <Typography component="span" sx={{ fontSize: 14, fontWeight: 700 }}>All folders</Typography>)}
              {layout === 'board' && folder && folder.path.map((seg, i, all) => (
                <Box key={i} sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
                  <Box component="span" aria-hidden sx={{ color: tokens.muted }}>/</Box>
                  {i === all.length - 1 ? <Typography component="span" sx={{ fontSize: 14, fontWeight: 700 }}>{seg}</Typography>
                    : <Box component="button" type="button" onClick={() => go(keyOf(all.slice(0, i + 1)))}
                        sx={{ all: 'unset', cursor: 'pointer', color: tokens.teal, '&:hover, &:focus-visible': { textDecoration: 'underline' } }}>{seg}</Box>}
                </Box>
              ))}
            </Box>
            <ToggleButtonGroup size="small" exclusive value={layout} aria-label="How the folders are shown"
              // Pressed again inside a folder, Overview goes back to the overview.
              onChange={(_, v) => { if (v) setLayout(v as Layout); else if (layout === 'board') setSel(''); }}>
              <ToggleButton value="board" aria-label="Overview, as in Documents" sx={{ px: 1 }}>
                <Tooltip title="Overview — as in Masters › Documents"><SpaceDashboardOutlinedIcon sx={{ fontSize: 18 }} /></Tooltip>
              </ToggleButton>
              <ToggleButton value="tree" aria-label="Folder tree down the side" sx={{ px: 1 }}>
                <Tooltip title="Folder tree down the side"><AccountTreeOutlinedIcon sx={{ fontSize: 18 }} /></Tooltip>
              </ToggleButton>
            </ToggleButtonGroup>
          </Box>
          {!entityId && (
            <Alert severity="info" sx={{ mb: 1.5, py: 0, fontSize: 12 }}>
              This company is not linked to a register record yet, so uploads stay in this session only.
            </Alert>
          )}
          {note && <Alert severity="info" sx={{ mb: 1.5, py: 0, fontSize: 12 }} onClose={() => setNote('')}>{note}</Alert>}
          {err && (
            <Alert severity="warning" sx={{ mb: 1.5, py: 0, fontSize: 12 }}
              onClose={() => setErr('')}
              action={entityGone && senior && entityId ? (
                <Button size="small" color="inherit" disabled={busy === 'restore'}
                  onClick={() => void restore()} sx={{ textTransform: 'none' }}>
                  {busy === 'restore' ? 'Restoring…' : 'Restore company row'}
                </Button>
              ) : undefined}>
              {err}{entityGone && (
                ' — the company\'s register row was deleted while this line still points '
                + 'at it. An Admin can restore it in place.')}
            </Alert>
          )}

          {overview && <BoardView tree={tree} counts={counts} onFolder={go} />}

          {folder && (
            <>
              {layout === 'tree' && folder.path.length > 1 && (
                <Box sx={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', columnGap: 0.5, mb: 0.5 }}>
                  {folder.path.slice(0, -1).map((seg, i) => (
                    <Box key={i} sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                      <Box component="button" type="button" onClick={() => go(keyOf(folder.path.slice(0, i + 1)))}
                        sx={{ all: 'unset', cursor: 'pointer', fontSize: 12.5, color: tokens.muted,
                          '&:hover, &:focus-visible': { color: tokens.teal, textDecoration: 'underline' } }}>{seg}</Box>
                      <Box component="span" aria-hidden sx={{ fontSize: 12.5, color: tokens.muted }}>›</Box>
                    </Box>
                  ))}
                </Box>
              )}
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.2, mb: folder.leaf?.examples ? 0.5 : 2, flexWrap: 'wrap' }}>
                <Typography sx={{ fontSize: 22, fontWeight: 800, color: tokens.ink, flex: 1, minWidth: 0 }}>{folder.title}</Typography>
                {!ro && folder.section && (
                  <Button variant="outlined" startIcon={<FileUploadOutlinedIcon />}
                    disabled={!!busy}
                    onClick={() => pick({ kind: 'adhoc', sec: folder.key })}
                    sx={{ fontSize: 13.5, px: 2, py: 0.8, borderRadius: 1.5, borderColor: tokens.teal, color: tokens.teal }}>
                    {busy === folder.key + '*' ? `Uploading${progress ? ' ' + progress : ''}…` : 'Upload'}
                  </Button>
                )}
                {!ro && folder.section && pendingIn(folder.key).length > 0 && (
                  <Button variant="outlined" disabled={!!busy} onClick={() => void acceptAll(folder.key, folder.title)}
                    sx={{ fontSize: 13.5, px: 2, py: 0.8, borderRadius: 1.5, borderColor: tokens.ok, color: tokens.ok }}>
                    {busy === folder.key + '#accept' ? 'Accepting…' : `Accept all needing review (${pendingIn(folder.key).length})`}
                  </Button>
                )}
                {entityId && (counts[folder.key]?.n || 0) > countedRecords(folder.leaf?.code, recordsOf(folder)) && Object.values(docs).some((s) => Object.values(s).some((e) => e.id)) && (
                  <Tooltip describeChild title="This folder and the folders inside it, as one zip — as the files are, or each made to fit a size">
                    <Button variant="outlined" startIcon={<DownloadIcon />} disabled={!!busy}
                      onClick={() => setSizeFor({ name: folder.title, folder })}
                      sx={{ fontSize: 13.5, px: 2, py: 0.8, borderRadius: 1.5, borderColor: tokens.line, color: tokens.ink }}>
                      Download folder
                    </Button>
                  </Tooltip>
                )}
                {!ro && personHome && (
                  <Button variant="outlined" startIcon={<PersonAddAltIcon />} onClick={() => setFolderDlg({ person: true, name: '' })}
                    sx={{ fontSize: 13.5, px: 2, py: 0.8, borderRadius: 1.5, borderColor: tokens.line, color: tokens.ink }}>
                    New person
                  </Button>
                )}
                {!ro && !personHome && (
                  <Button variant="outlined" startIcon={<CreateNewFolderOutlinedIcon />}
                    onClick={() => setFolderDlg({ person: false, name: '' })}
                    sx={{ fontSize: 13.5, px: 2, py: 0.8, borderRadius: 1.5, borderColor: tokens.line, color: tokens.ink }}>
                    New folder
                  </Button>
                )}
              </Box>
              {folder.leaf?.examples && (
                <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1.5 }}>{folder.leaf.examples}</Typography>
              )}
              {folder.holding && (
                <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1.5 }}>
                  What PRISM found but could not place. {admin ? 'Move each file to its folder from its menu.' : 'An Admin or Management moves each file to its folder.'}
                </Typography>
              )}

              {/* The folders inside this one */}
              {folder.children.length > 0 && (
                <Box sx={{ mb: folder.section ? 2.5 : 0 }}>
                  {folder.children.map((ch) => {
                    const x = counts[ch.key] || { n: 0, review: 0 };
                    return (
                      <Box key={ch.key} component="button" type="button" onClick={() => go(ch.key)}
                        sx={{ all: 'unset', boxSizing: 'border-box', width: '100%', display: 'flex', alignItems: 'center', gap: 1.4,
                          px: 1.5, py: 1.1, borderBottom: `1px solid ${tokens.line}`, cursor: 'pointer',
                          '&:hover, &:focus-visible': { bgcolor: tokens.paper } }}>
                        <FolderIcon sx={{ fontSize: 26, color: x.n ? '#C99A2E' : '#DCC9A0' }} />
                        <Box sx={{ flex: 1, minWidth: 0 }}>
                          <Typography noWrap sx={{ fontSize: 14, fontWeight: 600, color: tokens.ink }}>{ch.title}</Typography>
                          {ch.leaf?.examples && !ch.person && <Typography noWrap sx={{ fontSize: 11.5, color: tokens.muted }}>{ch.leaf.examples}</Typography>}
                        </Box>
                        {x.review > 0 && <Box component="span" sx={{ fontSize: 11.5, fontWeight: 700, color: '#8A5D0F' }}>{x.review} to review</Box>}
                        <Typography sx={{ fontSize: 12.5, color: tokens.muted, whiteSpace: 'nowrap' }}>{x.n ? `${x.n} file${x.n === 1 ? '' : 's'}` : 'Empty'}</Typography>
                        <ChevronRightIcon sx={{ fontSize: 18, color: tokens.muted }} />
                      </Box>
                    );
                  })}
                </Box>
              )}
              {!folder.section && !folder.children.length && (
                <Typography sx={{ fontSize: 13, color: tokens.muted, textAlign: 'center', py: 5 }}>
                  {folder.key === TOP.work
                    ? 'This company has no lending line, syndication or asset sale yet. Its folders appear here when one is started.'
                    : 'Nothing here yet.'}
                </Typography>
              )}

              {folder.leaf && !folder.person && (
                <FolderEntries code={folder.leaf.code} entityId={entityId} companyName={c?.name} records={recordsOf(folder)} />
              )}

              {folder.section && (
              <>
              {!ro && (
                <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 1.2 }}>
                  Select several files at once, or drag them here.{showEmpty ? ' Dropped on a checklist row they file under that row.' : ''}
                </Typography>
              )}
              <Box sx={{ display: 'grid', gridTemplateColumns: GRID, alignItems: 'center', columnGap: 1.5,
                bgcolor: tokens.paper, borderRadius: 1.5, px: 1.5, py: 1.1 }}>
                <Box sx={headCell}>Name</Box><Box sx={headCell}>Review</Box><Box />
              </Box>

              {rowsOf(folder).length - emptyRows(folder).length === 0 && !(showEmpty && emptyRows(folder).length) && (
                <Typography sx={{ fontSize: 13, color: tokens.muted, textAlign: 'center', py: 5 }}>
                  {folder.leaf?.code === 'cipher_chitti' && !recordsOf(folder).length
                    ? 'Nothing from Chitti is saved here yet. ' : 'No files in this folder yet.'}{!ro && ' Use Upload, or drop files here.'}
                </Typography>
              )}

              {rowsOf(folder).map((dd) => {
                const slot = fixedRows(folder).some((x) => x.k === dd.k);
                const files: FileRef[] = slot ? filesOf(folder.key, dd.k)
                  : (docs[folder.key]?.[dd.k] ? [{ key: dd.k, e: docs[folder.key][dd.k] }] : []);
                const rowBusy = busy === folder.key + dd.k;
                const addPick: Pick = { kind: 'slot', sec: folder.key, dk: dd.k, label: dd.n, required: !!dd.req };
                const dropProps = slot && !ro ? {
                  onDragOver: (ev: DragEvent) => dragOver(ev, dd.k),
                  onDrop: (ev: DragEvent) => drop(ev, addPick),
                } : {};

                // An empty row: its name, Required, and Upload (several files allowed). A
                // required paper is asked for once: filed in another year's or person's
                // folder, it is not missing here.
                if (!files.length) {
                  if (!showEmpty) return null;
                  const elsewhere = !!dd.req && rowDone.has(dd.k);
                  return (
                    <Box key={dd.k} sx={lineSx(dd.k)} {...dropProps}>
                      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.4, minWidth: 0 }}>
                        <FileBadge name="" missing />
                        <Box sx={{ minWidth: 0 }}>
                          <Typography noWrap sx={{ fontSize: 14, color: tokens.muted }}>{dd.n}</Typography>
                          {dd.req ? (elsewhere
                            ? <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>On file in another folder</Typography>
                            : <Typography sx={{ fontSize: 11.5, color: tokens.warn, fontWeight: 600 }}>Required</Typography>) : null}
                        </Box>
                      </Box>
                      <Box>
                        {!ro ? (
                          <Button size="small" variant="text" disabled={!!busy}
                            startIcon={<FileUploadOutlinedIcon sx={{ fontSize: 16 }} />}
                            onClick={() => pick(addPick)} sx={{ fontSize: 12.5, px: 0.5 }}>
                            {rowBusy ? `Uploading${progress ? ' ' + progress : ''}…` : 'Upload'}
                          </Button>
                        ) : <ReviewPill req={!!dd.req && !elsewhere} />}
                      </Box>
                      <Box />
                    </Box>
                  );
                }

                // A loose paper: one file, its own row.
                if (!slot) {
                  return <Box key={dd.k} sx={lineSx(dd.k)}>{fileLine(folder.key, folder.title, dd, files[0], false)}</Box>;
                }

                // A checklist row with files: one line per file under the row's name,
                // then "Add files" to put more under the same row.
                return (
                  <Box key={dd.k} {...dropProps}
                    sx={{ borderBottom: `1px solid ${tokens.line}`,
                      ...(dropAt === dd.k ? { outline: `2px dashed ${tokens.teal}`, outlineOffset: -2, bgcolor: '#E3F2EE' } : {}) }}>
                    {files.length > 1 && (
                      <Typography sx={{ fontSize: 12.5, fontWeight: 600, color: tokens.muted, px: 1.5, pt: 1.1 }}>
                        {dd.n} · {files.length} files
                      </Typography>
                    )}
                    {files.map((f) => (
                      <Box key={f.key} sx={{ display: 'grid', gridTemplateColumns: GRID, alignItems: 'center', columnGap: 1.5,
                        px: 1.5, py: files.length > 1 ? 0.8 : 1.2 }}>
                        {fileLine(folder.key, folder.title, dd, f, true, files.length > 1 ? undefined : (f.e.name !== dd.n ? dd.n : undefined))}
                      </Box>
                    ))}
                    {(() => {
                      // Months and years are counted across every year's folder: twelve
                      // monthly statements straddle two financial years.
                      // A yearly paper with no period read still covers the year whose
                      // folder it is in (unless it is only there by the date it came).
                      const yearly = (e: DocEntry) => {
                        const y = Number((e.place?.fy || '').replace(/\D/g, ''));
                        return y && e.place?.fy_from !== 'received' && (dd.k === 'af3' || dd.k === 'itr')
                          ? { from: `${1999 + y}-04`, to: `${2000 + y}-03` } : undefined;
                      };
                      const everywhere = Object.values(docs).flatMap((slots) => Object.entries(slots)
                        .filter(([k]) => baseKey(k) === dd.k).map(([, e]) => e.period || yearly(e)));
                      const cov = coverageOf(dd.k, everywhere);
                      if (!cov) return null;
                      const full = cov.got === cov.of;
                      return (
                        <Typography sx={{ fontSize: 12, px: 1.5, pl: '58px', pb: 0.5,
                          color: full ? tokens.ok : tokens.warn, fontWeight: 600 }}>
                          {cov.got} of {cov.of} {cov.unit} ({cov.window}){full ? ' — complete' : ` · missing ${cov.missing}`}
                          {everywhere.length > files.length ? <span style={{ color: tokens.muted, fontWeight: 400 }}> · counted across every year's folder</span> : null}
                          {cov.undated ? <span style={{ color: tokens.muted, fontWeight: 400 }}> · {cov.undated} file{cov.undated === 1 ? '' : 's'} without a period PRISM could read</span> : null}
                        </Typography>
                      );
                    })()}
                    {!ro && (
                      <Box sx={{ px: 1.5, pb: 1, pl: '58px' }}>
                        <Button size="small" variant="text" disabled={!!busy} startIcon={<AddIcon sx={{ fontSize: 16 }} />}
                          onClick={() => pick(addPick)} sx={{ fontSize: 12, px: 0.5, minWidth: 0 }}>
                          {rowBusy ? `Uploading${progress ? ' ' + progress : ''}…` : 'Add files'}
                        </Button>
                      </Box>
                    )}
                  </Box>
                );
              })}
              {(() => {
                const empty = emptyRows(folder);
                if (!empty.length) return null;
                const need = empty.filter((dd) => dd.req && !rowDone.has(dd.k)).length;
                return (
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', px: 1.5, py: 1.1,
                    borderBottom: showEmpty ? 'none' : `1px solid ${tokens.line}` }}>
                    <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>
                      {empty.length} expected document{empty.length === 1 ? ' is' : 's are'} not on file here yet
                      {need ? <span style={{ color: tokens.warn, fontWeight: 600 }}> · {need} required</span> : null}
                    </Typography>
                    <Button size="small" variant="text" aria-expanded={showEmpty} onClick={() => setShowEmpty((v) => !v)}
                      sx={{ fontSize: 12.5, minHeight: 32 }}>
                      {showEmpty ? 'Hide them' : ro ? 'Show them' : 'Show them to upload'}
                    </Button>
                  </Box>
                );
              })()}
              </>
              )}
            </>
          )}
        </Box>
        </>)}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} variant="outlined">Close</Button>
      </DialogActions>

      <Menu anchorEl={menu?.el} open={!!menu} onClose={() => setMenu(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }} transformOrigin={{ vertical: 'top', horizontal: 'right' }}>
        {menu && (menu.f.e.inline || menu.f.e.id) && (
          <MenuItem onClick={() => { const e = menu.f.e; setMenu(null); show(e); }}>View</MenuItem>
        )}
        {menu && (menu.f.e.inline || menu.f.e.id) && (
          <MenuItem onClick={() => { const e = menu.f.e; setMenu(null); download(e); }}>Download</MenuItem>
        )}
        {menu && menu.f.e.id && (
          <MenuItem onClick={() => { const m = menu; setMenu(null);
            setSizeFor({ file: m.f.e, name: shownName(m.f, m.dd, m.slot) }); }}>Download smaller…</MenuItem>
        )}
        {menu && menu.f.e.id && menu.f.e.status !== 'Verified' && !ro && (
          <MenuItem onClick={() => { const e = menu.f.e; setMenu(null); void verify(e); }}>Verify</MenuItem>
        )}
        {menu && !ro && (
          <MenuItem onClick={() => { const m = menu; setMenu(null);
            pick({ kind: 'replace', sec: m.sec, key: m.f.key, e: m.f.e, label: m.dd.n, required: !!m.dd.req }); }}>Replace with new version</MenuItem>
        )}
        {menu && menu.slot && !ro && (
          <MenuItem onClick={() => { const m = menu; setMenu(null);
            pick({ kind: 'slot', sec: m.sec, dk: m.dd.k, label: m.dd.n, required: !!m.dd.req }); }}>Add more files</MenuItem>
        )}
        {/* Any file can be renamed — its title changes; the checklist row it fills does not. */}
        {menu && menu.f.e.id && !ro && (
          <MenuItem onClick={() => { const m = menu; setMenu(null);
            setRen({ id: m.f.e.id!, name: shownName(m.f, m.dd, m.slot) }); }}>Rename</MenuItem>
        )}
        {/* Only an Admin or Management moves a file to another folder (the register refuses anyone else). */}
        {menu && menu.f.e.id && admin && (
          <MenuItem onClick={() => { const m = menu; setMenu(null); startMove(m.f, shownName(m.f, m.dd, m.slot)); }}>Move to folder…</MenuItem>
        )}
        {menu && !ro && (
          <MenuItem sx={{ color: tokens.bad }}
            onClick={() => { const m = menu; setMenu(null); void remove(m.sec, m.f.key, m.title, m.f.e); }}>Remove</MenuItem>
        )}
      </Menu>

      <Dialog open={folderDlg !== null} onClose={() => setFolderDlg(null)} maxWidth="xs" fullWidth>
        <DialogTitle>{folderDlg?.person ? 'New person' : 'New folder'}</DialogTitle>
        <DialogContent>
          <TextField autoFocus fullWidth size="small" sx={{ mt: 1 }} label={folderDlg?.person ? 'Promoter or director' : 'Folder name'}
            placeholder={folderDlg?.person ? 'e.g. Rajesh Kumar' : 'e.g. Insurance'}
            value={folderDlg?.name || ''} onChange={(ev) => setFolderDlg((d) => d && ({ ...d, name: ev.target.value }))}
            onKeyDown={(ev) => { if (ev.key === 'Enter') createFolder(); }}
            helperText={folderDlg?.person ? 'A folder for this person’s papers under Promoter KYC. It is saved once a file is uploaded to it.'
              : 'A folder of this company’s own, under “Other folders”. It is saved once a file is uploaded to it.'} />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setFolderDlg(null)}>Cancel</Button>
          <Button variant="contained" disabled={!(folderDlg?.name || '').trim()} onClick={createFolder}>Create</Button>
        </DialogActions>
      </Dialog>

      <Dialog open={!!mv} onClose={() => !mvBusy && setMv(null)} maxWidth="sm" fullWidth>
        <DialogTitle sx={{ fontSize: 16 }}>Move to folder</DialogTitle>
        <DialogContent>
          <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1.5, overflowWrap: 'anywhere' }}>
            <b style={{ color: tokens.ink }}>{mv?.name}</b>{mv?.e.place?.path ? <> — now in {mv.e.place.path.slice(1).join(' › ')}</> : null}.
            The file, its name and its history stay as they are.
          </Typography>
          <TextField select fullWidth size="small" label="Folder" value={mv?.folder || ''} sx={{ mt: 0.5 }}
            onChange={(ev) => setMv((m) => m && ({ ...m, folder: ev.target.value, row: '', productId: '' }))}>
            {moveGroups.flatMap(([group, codes]) => [
              <ListSubheader key={group} sx={{ fontSize: 12, fontWeight: 700, lineHeight: '30px' }}>{group}</ListSubheader>,
              ...codes.map((k) => (
                <MenuItem key={k} value={k} sx={{ fontSize: 13.5, pl: 3 }}>
                  {LEAVES[k].where.slice(LEAVES[k].top === 'work' ? 2 : 1).join(' › ')}
                </MenuItem>
              )),
            ])}
          </TextField>
          {mvLeaf && mvLeaf.rows.length > 0 && (
            <TextField select fullWidth size="small" label="Checklist row" sx={{ mt: 1.5 }} value={mv?.row || ''}
              SelectProps={{ displayEmpty: true }} InputLabelProps={{ shrink: true }}
              onChange={(ev) => setMv((m) => m && ({ ...m, row: ev.target.value }))}>
              <MenuItem value="" sx={{ fontSize: 13.5 }}>In the folder (no row)</MenuItem>
              {mvLeaf.rows.map((r) => <MenuItem key={r.k} value={r.k} sx={{ fontSize: 13.5 }}>{r.n}</MenuItem>)}
            </TextField>
          )}
          {mvLeaf?.by === 'fy' && (
            <TextField select fullWidth size="small" label="Financial year" sx={{ mt: 1.5 }} value={mv?.fy || ''}
              SelectProps={{ displayEmpty: true }} InputLabelProps={{ shrink: true }}
              onChange={(ev) => setMv((m) => m && ({ ...m, fy: ev.target.value }))}
              helperText="The year the paper is FOR. Left to PRISM, it reads the year from the paper, and uses the year it came when the paper does not say.">
              <MenuItem value="" sx={{ fontSize: 13.5 }}>Let PRISM read it from the paper</MenuItem>
              {years.map((y) => <MenuItem key={y} value={y} sx={{ fontSize: 13.5 }}>{y}</MenuItem>)}
            </TextField>
          )}
          {mvLeaf?.by === 'person' && (
            <Autocomplete freeSolo size="small" sx={{ mt: 1.5 }} options={people} inputValue={mv?.person || ''}
              onInputChange={(_, v) => setMv((m) => m && ({ ...m, person: v }))}
              renderInput={(params) => <TextField {...params} label="Whose paper it is"
                helperText="Left empty, PRISM uses the name it read on the paper, if any." />} />
          )}
          {mvLeaf?.by === 'product' && (
            mvDeals.length ? (
              <TextField select fullWidth size="small" label={`Which ${PRODUCT_KINDS.find((k) => k.kind === mvLeaf.kind)?.title.toLowerCase() || 'deal'}`}
                SelectProps={{ displayEmpty: true }} InputLabelProps={{ shrink: true }}
                sx={{ mt: 1.5 }} value={mv?.productId || ''} onChange={(ev) => setMv((m) => m && ({ ...m, productId: ev.target.value }))}>
                <MenuItem value="" sx={{ fontSize: 13.5 }}>The latest one</MenuItem>
                {mvDeals.map((p) => <MenuItem key={p.id} value={p.id} sx={{ fontSize: 13.5 }}>{p.title}{p.fy ? ` (${p.fy})` : ''}</MenuItem>)}
              </TextField>
            ) : (
              <Alert severity="info" sx={{ mt: 1.5, py: 0, fontSize: 12.5 }}>
                This company has no {PRODUCT_KINDS.find((k) => k.kind === mvLeaf.kind)?.title.toLowerCase()} yet: the file waits in a “not started” folder and joins the first one opened.
              </Alert>
            )
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setMv(null)} disabled={mvBusy}>Cancel</Button>
          <Button variant="contained" disabled={mvBusy || !mv?.folder} onClick={() => void moveSave()}>{mvBusy ? 'Moving…' : 'Move'}</Button>
        </DialogActions>
      </Dialog>

      <Dialog open={!!ren} onClose={() => setRen(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Rename document</DialogTitle>
        <DialogContent>
          <TextField autoFocus fullWidth size="small" sx={{ mt: 1 }} label="Document name"
            value={ren?.name || ''} onChange={(ev) => setRen((p2) => p2 && ({ ...p2, name: ev.target.value }))}
            onKeyDown={(ev) => { if (ev.key === 'Enter') void renameSave(); }} />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setRen(null)}>Cancel</Button>
          <Button variant="contained" disabled={renBusy || !ren?.name.trim()} onClick={() => void renameSave()}>Rename</Button>
        </DialogActions>
      </Dialog>
      <FileViewerDialog entry={viewing} onClose={() => setViewing(null)} onDownload={download} onChanged={reload} />
      <DownloadSizeDialog open={!!sizeFor} busy={sizeBusy} progress={sizeSaid} onClose={() => setSizeFor(null)} onDownload={(kb) => void downloadSized(kb)}
        title={sizeFor?.file ? 'Download a smaller copy' : 'Download folder'} allowAsIs={!sizeFor?.file}
        what={sizeFor?.file ? `${sizeFor.name} — now ${fmtKB(sizeFor.file.size)}`
          : `${sizeFor?.name || ''}: ${counts[sizeFor?.folder?.key || '']?.n || 0} files, as one zip`} />
    </Dialog>
  );
}

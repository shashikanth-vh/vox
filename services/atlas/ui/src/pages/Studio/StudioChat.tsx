import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Box, Button, Chip, CircularProgress, Collapse, Dialog, DialogActions, DialogContent,
  DialogTitle, IconButton, Menu, MenuItem, Select, TextField, Tooltip, Typography,
} from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import AttachFileIcon from '@mui/icons-material/AttachFile';
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward';
import StopIcon from '@mui/icons-material/Stop';
import MicIcon from '@mui/icons-material/Mic';
import TuneIcon from '@mui/icons-material/Tune';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import VolumeUpIcon from '@mui/icons-material/VolumeUp';
import TranslateIcon from '@mui/icons-material/Translate';
import ReplayIcon from '@mui/icons-material/Replay';
import HistoryIcon from '@mui/icons-material/History';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import InsertDriveFileOutlinedIcon from '@mui/icons-material/InsertDriveFileOutlined';
import { tokens } from '../../theme';
import ChatMarkdown from './ChatMarkdown';
import {
  type Attachment, type ChatTurn, type Conversation, type StudioConfig, answerFor, audioToClips,
  type ChatVersion, chats, effortFor, effortLabel, errText, fmt, loadConversations, usableModels,
  saveConversations, streamInto, studio, stubOf, sumUsage,
} from '../../services/studioService';
import {
  CompareGrid, type Mode, ModeSwitch, ModelPicker, compareEfforts, compareTotal, savedCompare,
} from './StudioCompare';

const newId = () => Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
const now = () => new Date().toISOString();

/** What the model reads for one user turn: each attached file's text, then the message. */
function promptOf(t: ChatTurn): string {
  const files = (t.attachments || []).filter((a) => a.text.trim()).map((a) =>
    `[Attached file: ${a.name}${a.pages ? ` — ${a.pages} pages` : ''}]\n${a.text}\n[End of ${a.name}]`);
  return [...files, t.content].filter(Boolean).join('\n\n');
}

/** An answer as it should be heard: Markdown's marks (#, **, table rules, code fences)
 * are for the eye, and Bulbul would otherwise read them out or stumble on them. */
export function speakable(md: string): string {
  return md
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/^\s*\|?\s*:?-{3,}.*$/gm, '')
    .replace(/^[ \t]*\|[ \t]*|[ \t]*\|[ \t]*$/gm, '')
    .replace(/[ \t]*\|[ \t]*/g, ', ')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/`/g, '')
    // Emphasis marks only — a * or _ inside a word or a sum (snake_case, 2*3) stays.
    .replace(/(?<![A-Za-z0-9])[*_]+|[*_]+(?![A-Za-z0-9])/g, '')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/[ \t]+/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

export function usageLine(t: ChatTurn, label: string): string {
  const u = t.usage;
  if (!u) return '';
  const head = [label, t.effort ? `effort ${t.effort}` : ''].filter(Boolean).join(' · ');
  if (!u.reported) return `${head} · tokens not reported by Sarvam · ${u.seconds}s`;
  const reasoning = u.reasoning_tokens ? ` (${fmt(u.reasoning_tokens)} reasoning)` : '';
  return `${head} · ${fmt(u.prompt_tokens || 0)} in · ${fmt(u.completion_tokens || 0)} out`
    + `${reasoning} · ${fmt(u.total_tokens || 0)} total · ${u.seconds}s`;
}

export function Thinking({ text, live }: { text: string; live: boolean }) {
  const [open, setOpen] = useState(false);
  const shown = open || live;
  return (
    <Box sx={{ mb: 1 }}>
      <Button size="small" onClick={() => setOpen(!open)} sx={{ color: tokens.muted, px: 0.5 }}
        endIcon={<ExpandMoreIcon sx={{ transform: shown ? 'rotate(180deg)' : 'none' }} />}>
        {live ? 'Thinking…' : `Thought for ${fmt(text.length)} characters`}
      </Button>
      <Collapse in={shown}>
        <Box sx={{ borderLeft: `3px solid ${tokens.line}`, pl: 1.5, py: 0.5, color: tokens.muted,
          fontSize: 12.5, whiteSpace: 'pre-wrap', maxHeight: 260, overflowY: 'auto' }}>
          {text}
        </Box>
      </Collapse>
    </Box>
  );
}

function AttachmentChip({ a, onDelete }: { a: Attachment; onDelete?: () => void }) {
  const tip = [
    `${fmt(a.chars)} characters read${a.via.length ? ` (${a.via.join(', ')})` : ''}`,
    a.truncated ? 'truncated to the limit' : '',
    ...a.warnings, ...a.skipped.map((s) => `not read — ${s.file}: ${s.reason}`),
  ].filter(Boolean).join('\n');
  return (
    <Tooltip title={<span style={{ whiteSpace: 'pre-line' }}>{tip}</span>}>
      <Chip size="small" onDelete={onDelete}
        icon={a.image ? <Box component="img" src={a.image} sx={{ width: 18, height: 18,
          borderRadius: 0.5, objectFit: 'cover' }} /> : <InsertDriveFileOutlinedIcon />}
        label={`${a.name}${a.skipped.length ? ` · ${a.skipped.length} not read` : ''}`}
        color={a.skipped.length && !a.chars ? 'error' : 'default'} variant="outlined"
        sx={{ maxWidth: 280 }} />
    </Tooltip>
  );
}

export default function StudioChat({ config, onUsage }: { config: StudioConfig;
  onUsage: () => void }) {
  const models = useMemo(() => usableModels(config), [config]);
  const byId = useMemo(() => Object.fromEntries(models.map((m) => [m.id, m])), [models]);
  const [convos, setConvos] = useState<Conversation[]>(() => loadConversations());
  const [activeId, setActiveId] = useState<string | null>(() => convos[0]?.id ?? null);
  const firstUsable = models.find((m) => m.available !== false) || models[0];
  const [model, setModel] = useState(firstUsable?.id || 'glm5.3');
  const [effort, setEffort] = useState(firstUsable?.default_effort || '');
  const [system, setSystem] = useState('');
  const [temperature, setTemperature] = useState<string>('');
  const [maxTokens, setMaxTokens] = useState<string>('');
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState<Attachment[]>([]);
  const [reading, setReading] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  // Single = one model, as before. Compare = every message to several models at once.
  const [mode, setMode] = useState<Mode>('single');
  const [compareIds, setCompareIds] = useState<string[]>(() => savedCompare(models));
  /** The models whose answer to the last message is still arriving. */
  const [liveIds, setLiveIds] = useState<string[]>([]);
  const [recording, setRecording] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [translateMenu, setTranslateMenu] = useState<{ el: HTMLElement; idx: number } | null>(null);
  const abort = useRef<AbortController | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  const active = convos.find((c) => c.id === activeId) || null;
  const spec = byId[model];
  // Named from the live list: which models read pictures changes as Sarvam adds them.
  const imageReaders = models.filter((m) => m.images && m.available !== false)
    .map((m) => m.label).join(' or ') || 'a model that reads images';

  // Where chats are kept. On the server (the deployment has a Studio data folder): each
  // change is a version there, and this browser's old copy is only read once, to import
  // it — never written over. Otherwise this browser's storage, as before.
  const [serverDown, setServerDown] = useState(false);
  // When the server's list cannot be read, the browser's copy is shown and kept there.
  const onServer = !!config.chats_on_server && !serverDown;
  const [loadingList, setLoadingList] = useState(onServer);
  const [opening, setOpening] = useState(false);
  /** What was last saved of each chat, so an unchanged chat is not sent again. */
  const savedSig = useRef<Record<string, string>>({});
  /** Why the next save of a chat happens — the version's label in its history. */
  const why = useRef<Record<string, string>>({});
  const sig = (c: Conversation) => `${c.updated}|${c.turns.length}|${c.system}|${c.title}|`
    + c.turns.map((t) => (t.content || '').length
      + (t.answers || []).reduce((n, a) => n + (a.content || '').length, 0)).join(',');

  useEffect(() => {
    if (!onServer) return undefined;
    let live = true;
    (async () => {
      try {
        const heads = (await chats.list()).conversations;
        const known = new Set(heads.map((h) => h.id));
        // Chats this browser kept before the server did: imported once, as they were.
        const local = loadConversations().filter((c) => !known.has(c.id) && c.turns?.length);
        const imported: Conversation[] = [];
        for (const c of local) {
          try {
            await chats.save(c, 'imported from this browser');
            imported.push(c);
          } catch { /* stays in this browser; tried again next time */ }
        }
        if (!live) return;
        imported.forEach((c) => { savedSig.current[c.id] = sig(c); });
        const list = [...imported, ...heads.map(stubOf)]
          .sort((a, b) => String(b.updated).localeCompare(String(a.updated)));
        setConvos(list);
        setActiveId((cur) => (cur && list.some((c) => c.id === cur) ? cur : list[0]?.id ?? null));
        if (imported.length) {
          setNotice(`${imported.length} chat(s) from this browser are now kept on the server, with versions.`);
        }
      } catch (e) {
        if (live) {
          setServerDown(true);
          setNotice(`The saved chats could not be loaded from the server (${errText(e)}) — showing `
            + "this browser's copy, and keeping changes in this browser until Studio is reopened.");
        }
      } finally {
        if (live) setLoadingList(false);
      }
    })();
    return () => { live = false; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Opening a chat listed from the server fetches its turns.
  useEffect(() => {
    if (!active?.stub) return undefined;
    let live = true;
    setOpening(true);
    chats.get(active.id).then((r) => {
      if (!live) return;
      const full: Conversation = { ...r.conversation, stub: false };
      savedSig.current[full.id] = sig(full);
      setConvos((list) => list.map((c) => (c.id === full.id ? full : c)));
    }).catch((e) => { if (live) setNotice(`This chat could not be opened: ${errText(e)}`); })
      .finally(() => { if (live) setOpening(false); });
    return () => { live = false; };
  }, [active?.id, active?.stub]); // eslint-disable-line react-hooks/exhaustive-deps

  // Saved a moment after the last change, never mid-answer: a chat with files is
  // megabytes, and writing it per streamed token stalls the page.
  const saveTimer = useRef<number | undefined>(undefined);
  const latest = useRef(convos);
  useEffect(() => {
    latest.current = convos;
    window.clearTimeout(saveTimer.current);
    if (onServer) {
      if (loadingList || busy) return;
      saveTimer.current = window.setTimeout(() => {
        for (const c of convos) {
          if (c.stub || !c.turns.length || savedSig.current[c.id] === sig(c)) continue;
          const s = sig(c);
          chats.save(c, why.current[c.id] || 'answer').then(() => {
            savedSig.current[c.id] = s;
            delete why.current[c.id];
          }).catch((e) => setNotice(`"${c.title}" could not be saved on the server: ${errText(e)}`));
        }
      }, 1200);
      return;
    }
    saveTimer.current = window.setTimeout(() => {
      const warn = saveConversations(convos);
      if (warn) setNotice(warn);
    }, 600);
  }, [convos, busy, loadingList]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (onServer) return undefined;
    const flush = () => { saveConversations(latest.current); };
    window.addEventListener('beforeunload', flush);
    return () => {
      window.removeEventListener('beforeunload', flush);
      window.clearTimeout(saveTimer.current);
      flush();
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // A chat's history: every kept version, any of which can be brought back.
  const [history, setHistory] = useState<{ versions: ChatVersion[]; keep: number } | null>(null);
  async function openHistory() {
    if (!active) return;
    try {
      const r = await chats.versions(active.id);
      setHistory({ versions: r.versions, keep: r.keep_versions });
    } catch (e) {
      setNotice(`The history could not be read: ${errText(e)}`);
    }
  }
  /** Bring back version `n`: as this chat's newest version (nothing is overwritten — the
   * versions after it stay in the history), or as a separate copy. */
  async function restore(n: number, asCopy: boolean) {
    if (!active) return;
    try {
      const r = await chats.get(active.id, n);
      const conv: Conversation = asCopy
        ? { ...r.conversation, id: newId(), title: `${r.conversation.title} (v${n})`, updated: now(),
          stub: false }
        : { ...r.conversation, updated: now(), stub: false };
      why.current[conv.id] = asCopy ? `copied from v${n} of "${active.title}"` : `restored v${n}`;
      setConvos((list) => (asCopy ? [conv, ...list]
        : list.map((c) => (c.id === conv.id ? conv : c))));
      setActiveId(conv.id);
      setHistory(null);
    } catch (e) {
      setNotice(`Version ${n} could not be opened: ${errText(e)}`);
    }
  }

  // Opening a conversation brings back its model(s), effort and instructions — and its
  // mode: a comparison reopens as one.
  useEffect(() => {
    if (!active) return;
    if (active.compare) {
      setMode('compare');
      setCompareIds(active.compare.filter((id) => byId[id]));
      setEffort(active.effort);
    } else {
      setMode('single');
      const m = byId[active.model];
      if (m) setModel(active.model);
      // An effort a model no longer offers (Sarvam 105B's low/medium/high were dropped
      // on 23 Nov 2026 as making no difference) falls back to its default.
      setEffort(m && (active.effort === '' || m.efforts.includes(active.effort))
        ? active.effort : m?.default_effort || '');
    }
    setSystem(active.system);
  }, [activeId]); // eslint-disable-line react-hooks/exhaustive-deps

  // A chat is one kind or the other; switching the mode starts a new one.
  const switchMode = (m: Mode) => {
    if (m === mode) return;
    setMode(m);
    setEffort(m === 'single' ? byId[model]?.default_effort || '' : '');
    if (active && !!active.compare !== (m === 'compare')) setActiveId(null);
  };
  const comparing = mode === 'compare';
  const efforts = comparing ? compareEfforts(models, compareIds) : spec?.efforts || [];

  useEffect(() => { endRef.current?.scrollIntoView({ block: 'end' }); }, [active?.turns]);

  const persist = (next: Conversation[]) => setConvos(next);

  const update = (id: string, fn: (c: Conversation) => Conversation) =>
    setConvos((list) => list.map((c) => (c.id === id ? fn(c) : c)));

  const pickModel = (id: string) => {
    setModel(id);
    setEffort(byId[id]?.default_effort || '');
  };

  async function addFiles(files: FileList | null) {
    if (!files?.length) return;
    const list = Array.from(files);
    const tooBig = list.filter((f) => f.size > config.limits.file_mb * 1024 * 1024);
    const empty = list.filter((f) => f.size === 0);
    const refused = [
      tooBig.length ? `Over the ${config.limits.file_mb} MB limit, not read: ${tooBig.map((f) => f.name).join(', ')}` : '',
      empty.length ? `Empty (0 bytes), not read: ${empty.map((f) => f.name).join(', ')}` : '',
    ].filter(Boolean).join(' · ');
    if (refused) setNotice(refused);
    for (const f of list.filter((x) => !tooBig.includes(x) && !empty.includes(x))) {
      setReading((r) => [...r, f.name]);
      try {
        const a = await studio.readFile(f);
        setPending((p) => [...p, a]);
        if (a.skipped.length && !a.chars) {
          setNotice(`${f.name} could not be read: ${a.skipped.map((s) => s.reason).join('; ')}`);
        }
      } catch (e) {
        setNotice(`${f.name} could not be read: ${errText(e)}`);
      } finally {
        setReading((r) => r.filter((n) => n !== f.name));
        onUsage();
      }
    }
  }

  async function toggleMic() {
    if (recording) { recorder.current?.stop(); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const rec = new MediaRecorder(stream);
      const parts: Blob[] = [];
      rec.ondataavailable = (e) => parts.push(e.data);
      rec.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        setRecording(false);
        setReading((r) => [...r, 'your recording']);
        try {
          const { clips } = await audioToClips(new Blob(parts, { type: rec.mimeType }),
            Math.min(25, config.limits.clip_seconds));
          const out = await studio.transcribe({ clips_b64: clips, mode: 'transcribe' });
          setDraft((d) => (d ? `${d} ${out.transcript}` : out.transcript));
        } catch (e) {
          setNotice(`Could not transcribe the recording: ${errText(e)}`);
        } finally {
          setReading((r) => r.filter((n) => n !== 'your recording'));
          onUsage();
        }
      };
      recorder.current = rec;
      rec.start();
      setRecording(true);
    } catch (e) {
      setNotice(`The microphone is not available: ${errText(e)}`);
    }
  }

  /** The conversation as `id` sees it: the user's messages, and in a comparison the
   * answers that model gave (each model keeps its own thread). */
  const historyFor = (turns: ChatTurn[], id: string) => turns.map((t) => ({
    role: t.role, content: t.role === 'user' ? promptOf(t) : answerFor(t, id),
    ...(byId[id]?.images && t.role === 'user'
      ? { images: (t.attachments || []).map((a) => a.image).filter(Boolean) as string[] }
      : {}),
  }));

  async function run(conv: Conversation, turns: ChatTurn[]) {
    const id = conv.id;
    const ids = comparing ? compareIds : [model];
    const at = now();
    const one = (m: string): ChatTurn => ({ role: 'assistant', content: '', reasoning: '', model: m,
      effort: comparing ? effortFor(byId[m], effort) : effort, at });
    const answer: ChatTurn = comparing
      ? { role: 'assistant', content: '', at, answers: ids.map(one) } : one(model);
    update(id, (c) => ({ ...c, turns: [...turns, answer], updated: now(), model: ids[0], effort,
      system, ...(comparing ? { compare: ids } : {}) }));
    // `slot` = which answer of a comparison; -1 = the turn itself (single mode).
    const patch = (slot: number) => (fn: (t: ChatTurn) => ChatTurn) => update(id, (c) => ({
      ...c, turns: c.turns.map((t, i) => {
        if (i !== c.turns.length - 1) return t;
        if (slot < 0) return fn(t);
        return { ...t, answers: (t.answers || []).map((a, k) => (k === slot ? fn(a) : a)) };
      }) }));
    // A text-only model asked about pictures alone has nothing to read: it is not asked,
    // and its card says why rather than standing empty.
    const last = turns[turns.length - 1];
    const pictures = !!last?.attachments?.some((a) => a.image);
    const picturesOnly = pictures && !last.content.trim()
      && !last.attachments!.some((a) => a.text.trim());
    const ctl = new AbortController();
    abort.current = ctl;
    setBusy(true);
    setLiveIds(ids);
    const ask = async (m: string, slot: number) => {
      try {
        if (picturesOnly && !byId[m]?.images) {
          patch(slot)((t) => ({ ...t, error: `${byId[m]?.label || m} reads text only — not asked `
            + 'about pictures alone.' }));
          return;
        }
        // Never silent: a text-only model is sent the words (and any text read from the
        // pictures), not the pictures — its answer says so, rather than seeming to see them.
        if (pictures && !byId[m]?.images) {
          patch(slot)((t) => ({ ...t, notice: `Pictures not sent — ${byId[m]?.label || m} reads `
            + 'text only, so it answered from the message and any text read from them.' }));
        }
        await streamInto({
          model: m, system, reasoning_effort: comparing ? effortFor(byId[m], effort) : effort,
          temperature: temperature === '' ? null : Number(temperature),
          max_tokens: maxTokens === '' ? null : Math.min(Number(maxTokens), byId[m]?.max_tokens || Infinity),
          messages: historyFor(turns, m),
        }, patch(slot), ctl.signal);
      } finally {
        setLiveIds((l) => l.filter((x) => x !== m));
      }
    };
    try {
      await Promise.all(comparing ? ids.map((m, k) => ask(m, k)) : [ask(model, -1)]);
    } finally {
      setBusy(false);
      setLiveIds([]);
      abort.current = null;
      onUsage();
    }
  }

  /** Settings Sarvam would refuse, said before anything is sent. */
  function badSettings(): string | null {
    const t = temperature === '' ? null : Number(temperature);
    if (t !== null && !(t >= 0 && t <= 2)) return 'Temperature must be between 0 and 2.';
    const m = maxTokens === '' ? null : Number(maxTokens);
    if (m !== null && !(Number.isInteger(m) && m >= 16)) return 'Max tokens must be a whole number, 16 or more.';
    return null;
  }

  function send() {
    const text = draft.trim();
    if ((!text && !pending.length) || busy || reading.length) return;
    const bad = badSettings();
    if (bad) { setNotice(bad); return; }
    if (comparing && compareIds.length < 2) {
      setNotice('Pick at least two models to compare.');
      return;
    }
    if (comparing && pending.some((a) => a.image) && !text && !pending.some((a) => a.text.trim())
      && !compareIds.some((id) => byId[id]?.images)) {
      setNotice(`None of the models picked reads pictures — add ${imageReaders} to send them.`);
      return;
    }
    if (!comparing && pending.some((a) => a.image) && !spec?.images && !text
      && !pending.some((a) => a.text.trim())) {
      setNotice(`${spec?.label} reads text only — pick ${imageReaders} to send pictures.`);
      return;
    }
    const turn: ChatTurn = { role: 'user', content: text, attachments: pending, at: now() };
    let conv = active;
    if (!conv) {
      conv = { id: newId(), title: (text || pending[0]?.name || 'New chat').slice(0, 60),
        model, effort, system, turns: [], updated: now(),
        ...(comparing ? { compare: compareIds } : {}) };
      persist([conv, ...convos]);
      setActiveId(conv.id);
    }
    setDraft('');
    setPending([]);
    void run(conv, [...conv.turns, turn]);
  }

  function regenerate() {
    if (!active || busy) return;
    if (comparing && compareIds.length < 2) {
      setNotice('Pick at least two models to compare.');
      return;
    }
    const bad = badSettings();
    if (bad) { setNotice(bad); return; }
    const turns = [...active.turns];
    while (turns.length && turns[turns.length - 1].role === 'assistant') turns.pop();
    if (turns.length) void run(active, turns);
  }

  async function readAloud(answer: string) {
    try {
      const text = speakable(answer);
      const lang = await studio.detect(text.slice(0, 1000));
      if (!config.languages.some((l) => l.code === lang.language_code)) {
        throw new Error('Sarvam could not tell which language the answer is in.');
      }
      if (config.tts_languages && !config.tts_languages.includes(lang.language_code)) {
        throw new Error(`Bulbul does not speak ${lang.language || lang.language_code} for this key `
          + '(a Sarvam beta).');
      }
      const out = await studio.speak({ text: text.slice(0, 15000),
        target_language_code: lang.language_code });
      for (const a of out.audios) {
        const audio = new Audio(`data:audio/wav;base64,${a}`);
        await new Promise<void>((res) => { audio.onended = () => res(); audio.onerror = () => res();
          void audio.play(); });
      }
    } catch (e) {
      setNotice(`Could not read it aloud: ${errText(e)}`);
    } finally {
      onUsage();
    }
  }

  async function translateTurn(idx: number, target: string) {
    if (!active) return;
    const t = active.turns[idx];
    setTranslateMenu(null);
    try {
      // Sarvam Translate needs the source named — the answer may not be in English.
      const from = (await studio.detect(t.content.slice(0, 1000))).language_code;
      if (!config.languages.some((l) => l.code === from)) {
        throw new Error('Sarvam could not tell which language the answer is in.');
      }
      if (from === target) throw new Error('The answer is already in that language.');
      const out = await studio.translate({ input: t.content.slice(0, 30000),
        source_language_code: from,
        target_language_code: target, model: 'sarvam-translate:v1' });
      const name = config.languages.find((l) => l.code === target)?.name || target;
      update(active.id, (c) => ({ ...c, turns: c.turns.map((x, i) => (i === idx
        ? { ...x, notice: `${name} (Sarvam Translate, ${fmt(out.characters)} characters):\n\n${out.translated_text}` }
        : x)) }));
    } catch (e) {
      setNotice(`Translation failed: ${errText(e)}`);
    } finally {
      onUsage();
    }
  }

  const totals = active ? sumUsage(active.turns) : null;

  return (
    <Box sx={{ display: 'flex', height: '100%', minHeight: 0 }}>
      {/* Conversations */}
      <Box sx={{ width: 250, flexShrink: 0, borderRight: `1px solid ${tokens.line}`,
        display: { xs: 'none', md: 'flex' }, flexDirection: 'column', bgcolor: '#F7F9FA' }}>
        <Box sx={{ p: 1.2 }}>
          <Button fullWidth variant="outlined" startIcon={<AddIcon />}
            onClick={() => { setActiveId(null); setDraft(''); setPending([]); }}>
            New chat
          </Button>
        </Box>
        <Box sx={{ flex: 1, overflowY: 'auto', px: 0.8 }}>
          {convos.map((c) => (
            <Box key={c.id} onClick={() => !busy && setActiveId(c.id)}
              sx={{ display: 'flex', alignItems: 'center', gap: 0.5, px: 1, py: 0.7,
                borderRadius: 1, cursor: busy ? 'default' : 'pointer', fontSize: 12.8,
                bgcolor: c.id === activeId ? '#E3EEEC' : 'transparent',
                '&:hover': { bgcolor: c.id === activeId ? '#E3EEEC' : '#EDF2F3' },
                '&:hover .del': { visibility: 'visible' } }}>
              <Box sx={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis',
                whiteSpace: 'nowrap' }}>{c.title}</Box>
              <IconButton className="del" size="small" sx={{ visibility: 'hidden', p: 0.2 }}
                onClick={(e) => { e.stopPropagation(); if (busy) return;
                  if (onServer) {
                    void chats.remove(c.id).catch((err) =>
                      setNotice(`Could not delete it on the server: ${errText(err)}`));
                  }
                  persist(convos.filter((x) => x.id !== c.id));
                  if (c.id === activeId) setActiveId(null); }}>
                <DeleteOutlineIcon sx={{ fontSize: 15 }} />
              </IconButton>
            </Box>
          ))}
          {loadingList && <Box sx={{ p: 1 }}><CircularProgress size={14} /></Box>}
          {!convos.length && !loadingList && (
            <Typography sx={{ fontSize: 12, color: tokens.muted, p: 1 }}>No chats yet.</Typography>
          )}
        </Box>
        <Box sx={{ px: 1.5, py: 1, borderTop: `1px solid ${tokens.line}` }}>
          <Typography sx={{ fontSize: 11, color: tokens.muted }}>
            {onServer ? 'Chats are saved on the server; each answer is a version you can go back to.'
              : 'Chats are kept in this browser only — this deployment has no Studio data folder.'}
          </Typography>
        </Box>
      </Box>

      {/* The conversation */}
      <Box sx={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, px: 2, py: 0.8,
          borderBottom: `1px solid ${tokens.line}`, flexWrap: 'wrap' }}>
          <ModeSwitch mode={mode} onChange={switchMode} disabled={busy} />
          {comparing ? (
            <ModelPicker models={models} value={compareIds} onChange={setCompareIds} disabled={busy} />
          ) : (
          <Select size="small" value={model} onChange={(e) => pickModel(String(e.target.value))}
            disabled={busy} sx={{ fontSize: 13, fontWeight: 600, minWidth: 210 }}
            renderValue={(v) => byId[String(v)]?.label || String(v)}>
            {models.map((m) => (
              <MenuItem key={m.id} value={m.id} sx={{ display: 'block' }}
                disabled={m.available === false}>
                <Typography sx={{ fontSize: 13, fontWeight: 600 }}>
                  {m.label} <Chip size="small" label={m.family} sx={{ ml: 0.5, height: 17,
                    fontSize: 10 }} />{m.images && <Chip size="small" label="images" sx={{
                    ml: 0.5, height: 17, fontSize: 10 }} />}{m.beta && <Chip size="small"
                    label="beta" color="warning" variant="outlined" sx={{ ml: 0.5, height: 17,
                    fontSize: 10 }} />}
                </Typography>
                <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                  {m.note} · {fmt(m.context)} context · up to {fmt(m.max_tokens)} out
                </Typography>
                {m.available === false && (
                  <Typography sx={{ fontSize: 11.5, color: tokens.warn }}>{m.access_note}</Typography>
                )}
              </MenuItem>
            ))}
          </Select>
          )}
          {!!efforts.length && (
            <Tooltip title={comparing ? 'Each model runs at this effort where it offers it, '
              + 'otherwise at its own default — the card shows which.' : ''}>
              <Select size="small" value={effort} onChange={(e) => setEffort(String(e.target.value))}
                disabled={busy} displayEmpty sx={{ fontSize: 12.5, minWidth: 130 }}
                renderValue={(v) => (v ? `Reasoning: ${effortLabel(String(v))}`
                  : comparing ? "Reasoning: each model's default" : 'Reasoning: model default')}>
                {(comparing || !spec?.default_effort) && (
                  <MenuItem value="">{comparing ? "each model's default" : 'model default'}</MenuItem>
                )}
                {efforts.map((x) => <MenuItem key={x} value={x}>{effortLabel(x)}</MenuItem>)}
              </Select>
            </Tooltip>
          )}
          {onServer && active && !active.stub && (
            <Tooltip title="This chat's saved versions">
              <IconButton size="small" onClick={() => void openHistory()}>
                <HistoryIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
          <Tooltip title="Instructions, temperature, max tokens">
            <IconButton size="small" onClick={() => setSettingsOpen(true)}
              color={system || temperature || maxTokens ? 'primary' : 'default'}>
              <TuneIcon fontSize="small" />
            </IconButton>
          </Tooltip>
          {totals && (
            <Typography sx={{ ml: 'auto', fontSize: 12, color: tokens.muted }}>
              This chat: <b>{fmt(totals.total)}</b> tokens ({fmt(totals.prompt)} in ·{' '}
              {fmt(totals.completion)} out{totals.reasoning ? ` · ${fmt(totals.reasoning)} reasoning` : ''})
              {totals.unreported ? ` · ${totals.unreported} answer(s) without a count` : ''}
            </Typography>
          )}
        </Box>

        <Box sx={{ flex: 1, overflowY: 'auto', px: { xs: 1.5, md: 4 }, py: 2 }}>
          {opening && <Box sx={{ textAlign: 'center', mt: 6 }}><CircularProgress size={20} /></Box>}
          {!opening && !active?.turns.length && (
            <Box sx={{ textAlign: 'center', mt: 8, color: tokens.muted }}>
              <Typography sx={{ fontSize: 22, fontWeight: 700, color: tokens.ink }}>
                What can I help with?
              </Typography>
              <Typography sx={{ fontSize: 13, mt: 1 }}>
                {comparing
                  ? (compareIds.length < 2 ? 'Pick the models to compare from the bar above. '
                    : `${compareIds.map((id) => byId[id]?.label || id).join(', ')} side by side — `
                    + 'each answers every message, in its own thread.')
                  : `${spec?.label} on Sarvam.`} Attach PDFs, workbooks, Word files, scans or images
                {config.documents === 'docrag' ? ' (scans are read with Sarvam OCR)' : ''}, or speak
                with the microphone.
              </Typography>
            </Box>
          )}
          <Box sx={{ maxWidth: active?.compare ? 1600 : 860, mx: 'auto' }}>
            {active?.turns.map((t, i) => {
              const last = i === active.turns.length - 1;
              const live = busy && last && t.role === 'assistant';
              if (t.role === 'user') {
                return (
                  <Box key={i} sx={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end',
                    mb: 2.5 }}>
                    {!!t.attachments?.length && (
                      <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', mb: 0.5,
                        justifyContent: 'flex-end' }}>
                        {t.attachments.map((a, j) => <AttachmentChip key={j} a={a} />)}
                      </Box>
                    )}
                    {t.content && (
                      <Box sx={{ bgcolor: '#EEF3F4', px: 2, py: 1.1, borderRadius: 3,
                        maxWidth: '80%', whiteSpace: 'pre-wrap', fontSize: 14 }}>{t.content}</Box>
                    )}
                  </Box>
                );
              }
              if (t.answers) {
                const running = last && busy ? liveIds : [];
                return (
                  <Box key={i} sx={{ mb: 3 }}>
                    <CompareGrid answers={t.answers} live={running}
                      labelOf={(id) => byId[id]?.label || id}
                      onReadAloud={(text) => void readAloud(text)} />
                    {!running.length && (
                      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.3, mt: 0.6,
                        color: tokens.muted }}>
                        {last && <Tooltip title="Ask every model again"><IconButton size="small"
                          onClick={regenerate}><ReplayIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>}
                        <Typography sx={{ fontSize: 11.5, ml: 0.8 }}>{compareTotal(t.answers)}</Typography>
                      </Box>
                    )}
                  </Box>
                );
              }
              return (
                <Box key={i} sx={{ mb: 3 }}>
                  {!!t.reasoning && <Thinking text={t.reasoning} live={live && !t.content} />}
                  {t.content ? <ChatMarkdown text={t.content} />
                    : live && !t.reasoning && <CircularProgress size={16} />}
                  {t.error && <Alert severity="error" sx={{ mt: 1, fontSize: 12.5 }}>{t.error}</Alert>}
                  {t.notice && (
                    <Alert severity="info" sx={{ mt: 1, fontSize: 12.5, whiteSpace: 'pre-wrap' }}>
                      {t.notice}
                    </Alert>
                  )}
                  {!live && (
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.3, mt: 0.6,
                      color: tokens.muted }}>
                      {t.content && (
                        <>
                          <Tooltip title="Copy"><IconButton size="small"
                            onClick={() => void navigator.clipboard.writeText(t.content)}>
                            <ContentCopyIcon sx={{ fontSize: 15 }} /></IconButton></Tooltip>
                          <Tooltip title="Read aloud (Sarvam Bulbul)"><IconButton size="small"
                            onClick={() => void readAloud(t.content)}>
                            <VolumeUpIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                          <Tooltip title="Translate (Sarvam)"><IconButton size="small"
                            onClick={(e) => setTranslateMenu({ el: e.currentTarget, idx: i })}>
                            <TranslateIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                        </>
                      )}
                      {last && <Tooltip title="Ask again"><IconButton size="small"
                        onClick={regenerate}><ReplayIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>}
                      <Typography sx={{ fontSize: 11.5, ml: 0.8 }}>
                        {usageLine(t, byId[t.model || '']?.label || t.model || '')}
                      </Typography>
                    </Box>
                  )}
                </Box>
              );
            })}
            <div ref={endRef} />
          </Box>
        </Box>

        {/* Composer */}
        <Box sx={{ px: { xs: 1.5, md: 4 }, pb: 1.5 }}>
          <Box sx={{ maxWidth: 860, mx: 'auto' }}>
            {notice && <Alert severity="warning" onClose={() => setNotice(null)}
              sx={{ mb: 1, fontSize: 12.5 }}>{notice}</Alert>}
            <Box sx={{ border: `1px solid ${tokens.line}`, borderRadius: 4, bgcolor: '#fff',
              boxShadow: '0 2px 10px rgba(23,34,43,0.06)', px: 1.2, pt: 1, pb: 0.6 }}>
              {(!!pending.length || !!reading.length) && (
                <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', mb: 0.8 }}>
                  {pending.map((a, j) => (
                    <AttachmentChip key={j} a={a}
                      onDelete={() => setPending((p) => p.filter((_, k) => k !== j))} />
                  ))}
                  {reading.map((n) => (
                    <Chip key={n} size="small" icon={<CircularProgress size={12} />}
                      label={`Reading ${n}…`} variant="outlined" />
                  ))}
                </Box>
              )}
              <TextField fullWidth multiline maxRows={10} variant="standard" value={draft}
                placeholder={recording ? 'Listening… press the microphone again to stop'
                  : comparing ? (compareIds.length < 2 ? 'Pick at least two models above to compare'
                    : `Message ${compareIds.length} models at once`)
                    : `Message ${spec?.label || ''}`}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } }}
                InputProps={{ disableUnderline: true, sx: { fontSize: 14, px: 0.5 } }}
                onPaste={(e) => { if (e.clipboardData.files.length) {
                  e.preventDefault(); void addFiles(e.clipboardData.files); } }} />
              <Box sx={{ display: 'flex', alignItems: 'center', mt: 0.4 }}>
                <input ref={fileRef} type="file" multiple hidden
                  onChange={(e) => { void addFiles(e.target.files); e.target.value = ''; }} />
                <Tooltip title={`Attach files (up to ${config.limits.file_mb} MB each)`}>
                  <IconButton size="small" onClick={() => fileRef.current?.click()}>
                    <AttachFileIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
                <Tooltip title={recording ? 'Stop and transcribe' : 'Speak (Sarvam speech to text)'}>
                  <IconButton size="small" onClick={() => void toggleMic()}
                    color={recording ? 'error' : 'default'}>
                    <MicIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
                <Typography sx={{ fontSize: 11, color: tokens.muted, ml: 1 }}>
                  Enter to send · Shift+Enter for a new line
                </Typography>
                {busy ? (
                  <IconButton onClick={() => abort.current?.abort()} sx={{ ml: 'auto',
                    bgcolor: tokens.ink, color: '#fff', '&:hover': { bgcolor: tokens.navy } }}
                    size="small"><StopIcon fontSize="small" /></IconButton>
                ) : (
                  <IconButton onClick={send} size="small"
                    disabled={(!draft.trim() && !pending.length) || !!reading.length
                      || (comparing && compareIds.length < 2)}
                    sx={{ ml: 'auto', bgcolor: tokens.teal, color: '#fff',
                      '&:hover': { bgcolor: tokens.tealHi },
                      '&.Mui-disabled': { bgcolor: tokens.line, color: '#fff' } }}>
                    <ArrowUpwardIcon fontSize="small" />
                  </IconButton>
                )}
              </Box>
            </Box>
          </Box>
        </Box>
      </Box>

      <Menu open={!!translateMenu} anchorEl={translateMenu?.el} onClose={() => setTranslateMenu(null)}
        PaperProps={{ sx: { maxHeight: 320 } }}>
        {config.languages.filter((l) => l.code !== 'en-IN').map((l) => (
          <MenuItem key={l.code} sx={{ fontSize: 13 }}
            onClick={() => translateMenu && void translateTurn(translateMenu.idx, l.code)}>
            {l.name}
          </MenuItem>
        ))}
      </Menu>

      <Dialog open={!!history} onClose={() => setHistory(null)} maxWidth="sm" fullWidth>
        <DialogTitle sx={{ fontSize: 16 }}>Versions of "{active?.title}"</DialogTitle>
        <DialogContent>
          <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 1 }}>
            Each answer saves a version; the newest {history?.keep} are kept. Restoring makes that
            version the newest — the later ones stay here.
          </Typography>
          {history?.versions.map((v, i) => (
            <Box key={v.version} sx={{ display: 'flex', alignItems: 'center', gap: 1, py: 0.7,
              borderBottom: `1px solid ${tokens.line}` }}>
              <Box sx={{ flex: 1 }}>
                <Typography sx={{ fontSize: 13, fontWeight: 600 }}>
                  v{v.version}{i === 0 ? ' · current' : ''}
                </Typography>
                <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
                  {new Date(v.at).toLocaleString()} · {v.turns} messages · {v.reason || 'saved'}
                </Typography>
              </Box>
              {i > 0 && <Button size="small" onClick={() => void restore(v.version, false)}>Restore</Button>}
              <Button size="small" onClick={() => void restore(v.version, true)}>Open as a copy</Button>
            </Box>
          ))}
        </DialogContent>
        <DialogActions><Button onClick={() => setHistory(null)}>Close</Button></DialogActions>
      </Dialog>

      <Dialog open={settingsOpen} onClose={() => setSettingsOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle sx={{ fontSize: 16 }}>Chat settings</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: '8px !important' }}>
          <TextField label="Instructions (system prompt)" multiline minRows={4} value={system}
            onChange={(e) => setSystem(e.target.value)}
            helperText="Sent before the conversation on every turn of this chat." />
          <Box sx={{ display: 'flex', gap: 2 }}>
            <TextField label="Temperature" type="number" value={temperature}
              inputProps={{ min: 0, max: 2, step: 0.1 }} placeholder="model default"
              onChange={(e) => setTemperature(e.target.value)} sx={{ flex: 1 }}
              helperText="0 = steady, 1+ = varied" />
            <TextField label="Max tokens" type="number" value={maxTokens}
              inputProps={{ min: 16, max: comparing ? undefined : spec?.max_tokens }}
              placeholder={comparing ? "each model's most" : String(spec?.max_tokens || '')}
              onChange={(e) => setMaxTokens(e.target.value)} sx={{ flex: 1 }}
              helperText={comparing ? 'Reasoning counts too · capped at each model\'s own most'
                : `Reasoning counts too · ${spec?.label} allows ${fmt(spec?.max_tokens || 0)}`} />
          </Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => { setSystem(''); setTemperature(''); setMaxTokens(''); }}>Reset</Button>
          <Button variant="contained" onClick={() => { setSettingsOpen(false);
            if (active) {
              why.current[active.id] = 'settings';
              update(active.id, (c) => ({ ...c, system, updated: now() }));
            } }}>Done</Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}

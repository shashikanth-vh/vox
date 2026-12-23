import { useEffect, useRef, useState } from 'react';
import {
  Alert, Box, Button, CircularProgress, MenuItem, Paper, Slider, TextField, ToggleButton,
  ToggleButtonGroup, Typography,
} from '@mui/material';
import SwapHorizIcon from '@mui/icons-material/SwapHoriz';
import MicIcon from '@mui/icons-material/Mic';
import StopIcon from '@mui/icons-material/Stop';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import { tokens } from '../../theme';
import {
  type StudioConfig, audioToClips, errText, fmt, studio,
} from '../../services/studioService';

function Card({ title, sub, children }: { title: string; sub: string; children: React.ReactNode }) {
  return (
    <Paper variant="outlined" sx={{ p: 2, borderColor: tokens.line }}>
      <Typography sx={{ fontSize: 14, fontWeight: 700 }}>{title}</Typography>
      <Typography sx={{ fontSize: 12, color: tokens.muted, mb: 1.5 }}>{sub}</Typography>
      {children}
    </Paper>
  );
}

/** The eleven languages every Sarvam API takes — the fallback when an older orchestrator
 * does not say what each API covers. */
const ELEVEN = (c: StudioConfig) => c.mayura_languages;

function LangSelect({ config, value, onChange, label, auto, autoValue = 'auto', only }: {
  config: StudioConfig; value: string; onChange: (v: string) => void; label: string;
  auto?: boolean; autoValue?: string;
  /** The languages this API takes; the rest are left out, not offered to fail. */
  only?: string[];
}) {
  return (
    <TextField select size="small" label={label} value={value} sx={{ minWidth: 170 }}
      onChange={(e) => onChange(e.target.value)}>
      {auto && <MenuItem value={autoValue}>Detect automatically</MenuItem>}
      {config.languages.filter((l) => !only || only.includes(l.code)).map((l) => (
        <MenuItem key={l.code} value={l.code}>{l.name}</MenuItem>
      ))}
    </TextField>
  );
}

/** `value` when `allowed` has it (or it is the auto choice), else `fallback`. */
const keep = (value: string, allowed: string[] | undefined, fallback: string, auto = 'auto') =>
  (value === auto || !allowed || allowed.includes(value) ? value : fallback);

/** Translate · transliterate · detect — Sarvam's text APIs, billed by characters. */
export function LanguageTools({ config, onUsage }: { config: StudioConfig; onUsage: () => void }) {
  const [mode, setMode] = useState<'translate' | 'transliterate' | 'detect'>('translate');
  const [input, setInput] = useState('');
  const [source, setSource] = useState('auto');
  const [target, setTarget] = useState('hi-IN');
  const [model, setModel] = useState(config.translate_models[0]);
  const [tone, setTone] = useState('');
  const [out, setOut] = useState('');
  const [meta, setMeta] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const mayura = model === 'mayura:v1';
  const sourceAuto = mode === 'transliterate' || (mode === 'translate' && mayura);
  // What this mode and model take: Mayura and transliteration cover the eleven only.
  const allowed = mode === 'transliterate' ? (config.transliterate_languages ?? ELEVEN(config))
    : mode === 'translate' && mayura ? config.mayura_languages : undefined;
  useEffect(() => {
    // A language the new mode or model does not take is swapped for one it does, rather
    // than left selected (and blank in the menu) to fail at Sarvam.
    setSource((v) => keep(v, allowed, 'auto'));
    setTarget((v) => keep(v, allowed, 'hi-IN', ''));
  }, [mode, model]); // eslint-disable-line react-hooks/exhaustive-deps

  async function go() {
    setBusy(true); setErr(null); setOut(''); setMeta('');
    try {
      if (mode === 'detect') {
        const r = await studio.detect(input);
        setOut(`${r.language} (${r.language_code}) · script ${r.script_code}`);
        setMeta(r.note);
      } else if (mode === 'transliterate') {
        const r = await studio.transliterate({ input, source_language_code: source,
          target_language_code: target });
        setOut(r.transliterated_text);
        setMeta(`${fmt(r.characters)} characters`);
      } else {
        let from = source;
        if (from === 'auto' && !mayura) {
          // sarvam-translate needs the source named; Sarvam's detector names it. When it
          // cannot (it answers no code for Urdu, for one), say so — never guess English.
          from = (await studio.detect(input)).language_code;
          if (!from) {
            throw new Error('Sarvam could not tell which language this is — choose it under From.');
          }
        }
        const r = await studio.translate({ input, source_language_code: from,
          target_language_code: target, model, ...(mayura && tone ? { mode: tone } : {}) });
        setOut(r.translated_text);
        setMeta(`${fmt(r.characters)} characters · from ${r.source_language_code} · `
          + `${r.pieces} piece${r.pieces === 1 ? '' : 's'} · ${model}`);
      }
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
      onUsage();
    }
  }

  return (
    <Card title="Language" sub="Sarvam's text APIs — translation across 22 Indian languages and
      English, writing in another script, and language detection. Billed by characters.">
      <ToggleButtonGroup size="small" exclusive value={mode} sx={{ mb: 1.5 }}
        onChange={(_, v) => v && (setMode(v), setOut(''), setMeta(''))}>
        <ToggleButton value="translate">Translate</ToggleButton>
        <ToggleButton value="transliterate">Transliterate</ToggleButton>
        <ToggleButton value="detect">Detect language</ToggleButton>
      </ToggleButtonGroup>
      {mode !== 'detect' && (
        <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', mb: 1.5 }}>
          <LangSelect config={config} label="From" value={source} onChange={setSource}
            auto only={allowed} />
          <Button size="small" disabled={source === 'auto'}
            onClick={() => { setSource(target); setTarget(source); }}>
            <SwapHorizIcon fontSize="small" />
          </Button>
          <LangSelect config={config} label="To" value={target} onChange={setTarget}
            only={allowed} />
          {mode === 'translate' && (
            <>
              <TextField select size="small" label="Model" value={model} sx={{ minWidth: 180 }}
                onChange={(e) => { setModel(e.target.value);
                  if (e.target.value !== 'mayura:v1' && source === 'auto') setSource('auto'); }}>
                {config.translate_models.map((m) => <MenuItem key={m} value={m}>{m}</MenuItem>)}
              </TextField>
              {mayura && (
                <TextField select size="small" label="Tone" value={tone} sx={{ minWidth: 160 }}
                  onChange={(e) => setTone(e.target.value)}>
                  <MenuItem value="">default</MenuItem>
                  {config.translate_modes.map((m) => <MenuItem key={m} value={m}>{m}</MenuItem>)}
                </TextField>
              )}
            </>
          )}
          {!sourceAuto && source === 'auto' && mode === 'translate' && (
            <Typography sx={{ fontSize: 11.5, color: tokens.muted }}>
              The source is detected first (one extra call).
            </Typography>
          )}
        </Box>
      )}
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' }, gap: 1.5 }}>
        <TextField multiline minRows={8} maxRows={20} value={input} placeholder="Type or paste text"
          onChange={(e) => setInput(e.target.value)} inputProps={{ maxLength: 30000 }}
          helperText={`${fmt(input.length)} characters`} />
        <Box>
          <Box sx={{ minHeight: 190, border: `1px solid ${tokens.line}`, borderRadius: 1, p: 1.5,
            whiteSpace: 'pre-wrap', fontSize: 14, bgcolor: '#FAFBFB' }}>
            {busy ? <CircularProgress size={18} /> : out}
          </Box>
          {meta && <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>{meta}</Typography>}
        </Box>
      </Box>
      {err && <Alert severity="error" sx={{ mt: 1 }}>{err}</Alert>}
      <Box sx={{ display: 'flex', gap: 1, mt: 1.5 }}>
        <Button variant="contained" disabled={!input.trim() || busy} onClick={() => void go()}>
          {mode === 'translate' ? 'Translate' : mode === 'transliterate' ? 'Transliterate' : 'Detect'}
        </Button>
        {out && mode !== 'detect' && (
          <Button onClick={() => void navigator.clipboard.writeText(out)}>Copy result</Button>
        )}
      </Box>
    </Card>
  );
}

/** Text to speech (Bulbul) and speech to text / to English (Saarika, Saaras). */
export function SpeechTools({ config, onUsage }: { config: StudioConfig; onUsage: () => void }) {
  // --- text to speech
  const [text, setText] = useState('');
  const [lang, setLang] = useState('en-IN');
  const [speaker, setSpeaker] = useState('');
  const [pace, setPace] = useState(1);
  const [audios, setAudios] = useState<string[]>([]);
  const [ttsMeta, setTtsMeta] = useState('');
  const [ttsBusy, setTtsBusy] = useState(false);
  const [ttsErr, setTtsErr] = useState<string | null>(null);
  // --- speech to text
  const [sttMode, setSttMode] = useState<'transcribe' | 'translate'>('transcribe');
  const [sttModel, setSttModel] = useState('');
  const [sttLang, setSttLang] = useState('unknown');
  const [transcript, setTranscript] = useState('');
  const [sttMeta, setSttMeta] = useState('');
  const [sttBusy, setSttBusy] = useState(false);
  const [sttErr, setSttErr] = useState<string | null>(null);
  const [recording, setRecording] = useState(false);
  const recorder = useRef<MediaRecorder | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const sttUses = sttModel || config.stt_models[sttMode][0];
  const hears = config.stt_languages?.[sttUses];
  // A language the chosen speech model does not hear goes back to "detect".
  useEffect(() => { setSttLang((v) => keep(v, hears, 'unknown', 'unknown')); }, [sttUses]); // eslint-disable-line react-hooks/exhaustive-deps

  async function speak() {
    setTtsBusy(true); setTtsErr(null); setAudios([]); setTtsMeta('');
    try {
      const r = await studio.speak({ text, target_language_code: lang, pace,
        ...(speaker ? { speaker } : {}) });
      setAudios(r.audios);
      setTtsMeta(`${fmt(r.characters)} characters · ${r.audio_seconds}s of audio · voice ${r.speaker}`
        + ` · ${config.tts_model}`);
    } catch (e) {
      setTtsErr(errText(e));
    } finally {
      setTtsBusy(false);
      onUsage();
    }
  }

  async function transcribe(blob: Blob) {
    setSttBusy(true); setSttErr(null); setTranscript(''); setSttMeta('');
    try {
      const { clips } = await audioToClips(blob, Math.min(25, config.limits.clip_seconds));
      const r = await studio.transcribe({ clips_b64: clips, mode: sttMode,
        ...(sttModel ? { model: sttModel } : {}),
        ...(sttMode === 'transcribe' ? { language_code: sttLang } : {}) });
      setTranscript(r.transcript);
      setSttMeta(`${r.audio_seconds}s of audio · ${r.clips} clip${r.clips === 1 ? '' : 's'} · `
        + `heard ${r.language || 'unknown'} · ${r.model}`);
    } catch (e) {
      setSttErr(errText(e));
    } finally {
      setSttBusy(false);
      onUsage();
    }
  }

  async function toggleRecord() {
    if (recording) { recorder.current?.stop(); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const rec = new MediaRecorder(stream);
      const parts: Blob[] = [];
      rec.ondataavailable = (e) => parts.push(e.data);
      rec.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        setRecording(false);
        void transcribe(new Blob(parts, { type: rec.mimeType }));
      };
      recorder.current = rec;
      rec.start();
      setRecording(true);
    } catch (e) {
      setSttErr(`The microphone is not available: ${errText(e)}`);
    }
  }

  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 2 }}>
      <Card title="Text to speech" sub={`Sarvam Bulbul (${config.tts_model}) — natural voices in
        Indian languages. Billed by characters; long text is spoken in pieces.`}>
        <TextField fullWidth multiline minRows={6} maxRows={14} value={text}
          placeholder="Type what should be spoken" onChange={(e) => setText(e.target.value)}
          inputProps={{ maxLength: 15000 }} helperText={`${fmt(text.length)} characters`} />
        <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', alignItems: 'center', mt: 1.5 }}>
          <LangSelect config={config} label="Language" value={lang} onChange={setLang}
            only={config.tts_languages ?? ELEVEN(config)} />
          <TextField select size="small" label="Voice" value={speaker} sx={{ minWidth: 140 }}
            onChange={(e) => setSpeaker(e.target.value)}>
            <MenuItem value="">default</MenuItem>
            {config.tts_speakers.map((s) => (
              <MenuItem key={s} value={s} sx={{ textTransform: 'capitalize' }}>{s}</MenuItem>
            ))}
          </TextField>
          <Box sx={{ width: 160, px: 1 }}>
            <Typography sx={{ fontSize: 11, color: tokens.muted }}>Pace {pace.toFixed(1)}×</Typography>
            <Slider size="small" min={0.5} max={2} step={0.1} value={pace}
              onChange={(_, v) => setPace(v as number)} />
          </Box>
        </Box>
        {ttsErr && <Alert severity="error" sx={{ mt: 1 }}>{ttsErr}</Alert>}
        <Button variant="contained" sx={{ mt: 1.5 }} disabled={!text.trim() || ttsBusy}
          onClick={() => void speak()}>
          {ttsBusy ? <CircularProgress size={14} sx={{ color: '#fff' }} /> : 'Speak'}
        </Button>
        {audios.map((a, i) => (
          <Box key={i} sx={{ mt: 1 }}>
            <audio controls autoPlay={i === 0} src={`data:audio/wav;base64,${a}`}
              style={{ width: '100%' }} />
          </Box>
        ))}
        {ttsMeta && <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>{ttsMeta}</Typography>}
      </Card>

      <Card title="Speech to text" sub="Sarvam Saarika (in the language spoken) or Saaras
        (straight to English). Record, or upload any audio file; long audio is sent in
        25-second clips.">
        <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', alignItems: 'center' }}>
          <ToggleButtonGroup size="small" exclusive value={sttMode}
            onChange={(_, v) => v && (setSttMode(v), setSttModel(''))}>
            <ToggleButton value="transcribe">Transcribe</ToggleButton>
            <ToggleButton value="translate">To English</ToggleButton>
          </ToggleButtonGroup>
          <TextField select size="small" label="Model" value={sttModel} sx={{ minWidth: 150 }}
            onChange={(e) => setSttModel(e.target.value)}>
            <MenuItem value="">{config.stt_models[sttMode][0]} (default)</MenuItem>
            {config.stt_models[sttMode].slice(1).map((m) => <MenuItem key={m} value={m}>{m}</MenuItem>)}
          </TextField>
          {sttMode === 'transcribe' && (
            <LangSelect config={config} label="Language" value={sttLang} onChange={setSttLang}
              auto autoValue="unknown" only={hears} />
          )}
        </Box>
        <Box sx={{ display: 'flex', gap: 1, mt: 1.5 }}>
          <Button variant={recording ? 'contained' : 'outlined'} color={recording ? 'error' : 'primary'}
            startIcon={recording ? <StopIcon /> : <MicIcon />} disabled={sttBusy}
            onClick={() => void toggleRecord()}>
            {recording ? 'Stop and transcribe' : 'Record'}
          </Button>
          <input ref={fileRef} type="file" accept="audio/*,video/*" hidden
            onChange={(e) => { const f = e.target.files?.[0]; if (f) void transcribe(f);
              e.target.value = ''; }} />
          <Button variant="outlined" startIcon={<UploadFileIcon />} disabled={sttBusy || recording}
            onClick={() => fileRef.current?.click()}>Upload audio</Button>
        </Box>
        {sttErr && <Alert severity="error" sx={{ mt: 1 }}>{sttErr}</Alert>}
        <Box sx={{ minHeight: 150, border: `1px solid ${tokens.line}`, borderRadius: 1, p: 1.5,
          mt: 1.5, whiteSpace: 'pre-wrap', fontSize: 14, bgcolor: '#FAFBFB' }}>
          {sttBusy ? <CircularProgress size={18} /> : transcript}
        </Box>
        {sttMeta && <Typography sx={{ fontSize: 11.5, color: tokens.muted, mt: 0.5 }}>{sttMeta}</Typography>}
        {transcript && <Button sx={{ mt: 1 }}
          onClick={() => void navigator.clipboard.writeText(transcript)}>Copy transcript</Button>}
      </Card>
    </Box>
  );
}

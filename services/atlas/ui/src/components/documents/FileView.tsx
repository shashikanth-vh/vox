import { useEffect, useState } from 'react';
import { Alert, Box, Button, Dialog, IconButton, Stack, Tab, Tabs, Typography, useMediaQuery, useTheme } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import DownloadIcon from '@mui/icons-material/Download';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import { documentsService } from '../../services/documentsService';
import { LockedFile } from './LockedFile';
import type { DocEntry, Preview, Rendition } from '../../services/documentsService';
import { tokens } from '../../theme';

/**
 * A file shown in place (release 411).
 *
 * **View** in the Data Register used to download the file and leave the person to find
 * and open it. A PDF, a picture and a text file are shown by the browser itself. Word,
 * Excel and PowerPoint files are not something a browser can show, so the register reads
 * them and this draws what they SAY: sheets as tables, a document's headings, paragraphs
 * and tables, a deck's slide text. That is a reading view — not the file's fonts, colours,
 * charts or page layout — and it says so, with Download beside it.
 */

const cell = { border: `1px solid ${tokens.line}`, padding: '3px 8px', fontSize: 12.5, verticalAlign: 'top' as const,
  maxWidth: 360, overflowWrap: 'anywhere' as const };
const isNumber = (s: string) => /^[-(]?[\d,]+(\.\d+)?\)?%?$/.test(s);

function Grid({ rows, numbered }: { rows: string[][]; numbered?: boolean }) {
  return (
    <Box component="table" sx={{ borderCollapse: 'collapse', bgcolor: '#fff' }}>
      <tbody>
        {rows.map((r, i) => (
          // eslint-disable-next-line react/no-array-index-key -- rows have no identity but their place
          <tr key={i}>
            {numbered && <td style={{ ...cell, color: tokens.muted, background: '#F4F6F7', textAlign: 'right', fontSize: 11 }}>{i + 1}</td>}
            {r.map((c, j) => (
              // eslint-disable-next-line react/no-array-index-key
              <td key={j} style={{ ...cell, textAlign: isNumber(c) ? 'right' : 'left', whiteSpace: isNumber(c) ? 'nowrap' : 'normal' }}>{c}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </Box>
  );
}

/** What an Office file says, drawn from the register's reading of it. */
export function RenditionView({ r }: { r: Rendition }) {
  const [sheet, setSheet] = useState(0);
  const note = (
    <Typography sx={{ fontSize: 11.5, color: tokens.muted, px: 1.5, py: 0.6, bgcolor: '#F4F6F7', borderBottom: `1px solid ${tokens.line}` }}>
      Reading view: the file's text and tables, not its layout, charts or pictures. Download it for the original.
    </Typography>
  );
  if (r.kind === 'sheets') {
    const sheets = r.sheets || [];
    const cur = sheets[Math.min(sheet, sheets.length - 1)];
    return (
      <Box sx={{ display: 'flex', flexDirection: 'column', width: '100%', height: '100%', minHeight: 0, bgcolor: '#fff' }}>
        {note}
        {sheets.length > 1 && (
          <Tabs value={Math.min(sheet, sheets.length - 1)} onChange={(_, v) => setSheet(v)} variant="scrollable" allowScrollButtonsMobile
            sx={{ minHeight: 34, borderBottom: `1px solid ${tokens.line}`, '& .MuiTab-root': { minHeight: 34, py: 0.5, fontSize: 12.5, textTransform: 'none' } }}>
            {sheets.map((s, i) => <Tab key={s.name} value={i} label={s.name} />)}
          </Tabs>
        )}
        <Box sx={{ flex: 1, overflow: 'auto', p: 1 }}>
          {!cur || cur.rows.length === 0
            ? <Typography sx={{ fontSize: 13, color: tokens.muted, p: 1 }}>This sheet is empty.</Typography>
            : <Grid rows={cur.rows} numbered />}
          {(cur?.more_rows || cur?.more_cols || !!r.more_sheets) && (
            <Typography sx={{ fontSize: 12, color: tokens.muted, p: 1 }}>
              {[cur?.more_rows ? 'Only the first 500 rows are shown' : '', cur?.more_cols ? 'only the first 40 columns' : '',
                r.more_sheets ? `${r.more_sheets} more sheet(s) are not shown` : ''].filter(Boolean).join('; ')}
              . Download the file to see everything.
            </Typography>
          )}
        </Box>
      </Box>
    );
  }
  if (r.kind === 'doc') {
    return (
      <Box sx={{ width: '100%', height: '100%', overflow: 'auto', bgcolor: '#E9ECEE' }}>
        {note}
        <Box sx={{ maxWidth: 860, mx: 'auto', my: 2, p: { xs: 2, md: 4 }, bgcolor: '#fff', boxShadow: '0 1px 4px rgba(0,0,0,.12)' }}>
          {(r.blocks || []).map((b, i) => {
            /* eslint-disable react/no-array-index-key -- blocks have no identity but their place */
            if (b.t === 'table') return <Box key={i} sx={{ my: 1.5, overflowX: 'auto' }}><Grid rows={b.rows || []} /></Box>;
            if (b.t === 'h') {
              return <Typography key={i} sx={{ fontSize: b.level === 1 ? 19 : b.level === 2 ? 16.5 : 14.5, fontWeight: 700, mt: 2, mb: 0.75 }}>{b.text}</Typography>;
            }
            if (b.t === 'li') {
              return <Typography key={i} component="div" sx={{ fontSize: 13.5, pl: 2.5, textIndent: '-1.1em', my: 0.4, whiteSpace: 'pre-wrap' }}>• {b.text}</Typography>;
            }
            return <Typography key={i} sx={{ fontSize: 13.5, my: 0.9, lineHeight: 1.55, whiteSpace: 'pre-wrap' }}>{b.text}</Typography>;
            /* eslint-enable react/no-array-index-key */
          })}
          {(r.blocks || []).length === 0 && <Typography sx={{ fontSize: 13, color: tokens.muted }}>This document has no text.</Typography>}
          {r.truncated && <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 2 }}>The document is long: the rest is not shown here. Download it to read on.</Typography>}
        </Box>
      </Box>
    );
  }
  if (r.kind === 'slides') {
    return (
      <Box sx={{ width: '100%', height: '100%', overflow: 'auto', bgcolor: '#E9ECEE' }}>
        {note}
        <Stack spacing={1.5} sx={{ maxWidth: 860, mx: 'auto', my: 2, px: 1.5 }}>
          {(r.slides || []).map((s) => (
            <Box key={s.n} sx={{ bgcolor: '#fff', p: 2, boxShadow: '0 1px 4px rgba(0,0,0,.12)' }}>
              <Typography sx={{ fontSize: 11, fontWeight: 700, letterSpacing: '.05em', color: tokens.muted, mb: 0.5 }}>SLIDE {s.n}</Typography>
              {s.lines.length === 0 && <Typography sx={{ fontSize: 13, color: tokens.muted }}>No text on this slide.</Typography>}
              {s.lines.map((ln, i) => (
                // eslint-disable-next-line react/no-array-index-key
                <Typography key={i} sx={{ fontSize: i === 0 ? 15 : 13.5, fontWeight: i === 0 ? 700 : 400, my: 0.4 }}>{ln}</Typography>
              ))}
            </Box>
          ))}
          {!!r.more_slides && <Typography sx={{ fontSize: 12, color: tokens.muted }}>{r.more_slides} more slide(s) are not shown.</Typography>}
        </Stack>
      </Box>
    );
  }
  return null;
}

/** The file in the box it is given: PDF, picture, text, or an Office file's reading view. */
export function PreviewPane({ name, pv, err, loading, onDownload, minHeight = 480 }: {
  name: string; pv: Preview | null; err: string | null; loading: boolean; onDownload: () => void; minHeight?: number;
}) {
  return (
    <>
      {loading && <Typography sx={{ m: 'auto', fontSize: 13, color: tokens.muted }}>Opening…</Typography>}
      {err && <Alert severity="error" sx={{ m: 'auto', fontSize: 12.5 }}>{err}</Alert>}
      {pv?.kind === 'pdf' && <iframe title={name} src={pv.url} style={{ border: 0, width: '100%', height: '100%', minHeight }} />}
      {pv?.kind === 'image' && <Box component="img" src={pv.url} alt={name} sx={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain', m: 'auto' }} />}
      {pv?.kind === 'text' && (
        <Box component="pre" sx={{ m: 0, p: 2, width: '100%', bgcolor: '#fff', fontSize: 12.5, whiteSpace: 'pre-wrap', overflow: 'auto' }}>
          {pv.text ?? 'Too large to show here — download it.'}
        </Box>
      )}
      {pv?.kind === 'office' && pv.rendition && <RenditionView r={pv.rendition} />}
      {pv?.kind === 'none' && (
        <Stack spacing={1} alignItems="center" sx={{ m: 'auto', p: 3, textAlign: 'center' }}>
          <Typography sx={{ fontSize: 13.5 }}>{pv.why || 'This kind of file cannot be shown in the browser.'}</Typography>
          <Button variant="contained" size="small" startIcon={<DownloadIcon />} onClick={onDownload}>Download to open it</Button>
        </Stack>
      )}
    </>
  );
}

/** One document's preview, fetched when it is asked for and let go of when it is closed. */
export function useDocPreview(doc: { id?: string; name: string; type?: string; data?: string } | null) {
  const [pv, setPv] = useState<Preview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const key = doc ? `${doc.id || ''}|${doc.name}` : '';
  useEffect(() => {
    let alive = true;
    let url = '';
    setPv(null); setErr(null); setLoading(false);
    if (!doc) return undefined;
    setLoading(true);
    void documentsService.preview(doc).then((r) => {
      if (!alive) { if (r.preview?.url) URL.revokeObjectURL(r.preview.url); return; }
      setLoading(false);
      if (r.ok && r.preview) { url = r.preview.url; setPv(r.preview); } else setErr(r.error || 'The file could not be opened.');
    });
    return () => { alive = false; if (url.startsWith('blob:')) URL.revokeObjectURL(url); };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps -- the document, not the object that carries it
  return { pv, err, loading };
}

/** View a file where you are: a large dialog over the Data Register. */
export function FileViewerDialog({ entry, onClose, onDownload, onChanged }: {
  entry: DocEntry | null; onClose: () => void; onDownload: (e: DocEntry) => void;
  /** The file changed on the server (a locked file was unlocked): reload the list. */
  onChanged?: () => void;
}) {
  const theme = useTheme();
  const phone = useMediaQuery(theme.breakpoints.down('md'));
  const { pv, err, loading } = useDocPreview(entry);
  return (
    <Dialog open={!!entry} onClose={onClose} fullScreen={phone} maxWidth={false}
      PaperProps={{ sx: phone ? {} : { width: 'min(1200px, 94vw)', height: '92vh' } }}>
      {entry && (
        <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
          <Stack direction="row" spacing={1} alignItems="center" sx={{ px: 2, py: 1, borderBottom: `1px solid ${tokens.line}` }}>
            <Typography noWrap sx={{ fontSize: 15, fontWeight: 700, flex: 1, minWidth: 0 }} title={entry.name}>{entry.name}</Typography>
            {pv && (pv.kind === 'pdf' || pv.kind === 'image') && (
              <Button size="small" startIcon={<OpenInNewIcon />} href={pv.url} target="_blank" rel="noreferrer">New tab</Button>
            )}
            <Button size="small" variant="outlined" startIcon={<DownloadIcon />} onClick={() => onDownload(entry)}>Download</Button>
            <IconButton aria-label="Close" onClick={onClose}><CloseIcon /></IconButton>
          </Stack>
          <Box sx={{ flex: 1, minHeight: 0, display: 'flex', alignItems: 'stretch', justifyContent: 'center', bgcolor: '#E9ECEE', overflow: 'hidden' }}>
            {entry.locked && entry.id ? (
              <Box sx={{ alignSelf: 'center', p: 2, width: '100%', display: 'flex', justifyContent: 'center' }}>
                <LockedFile docId={entry.id} kind={entry.locked} wide onUnlocked={() => { onChanged?.(); onClose(); }} />
              </Box>
            ) : (
              <PreviewPane name={entry.name} pv={pv} err={err} loading={loading} onDownload={() => onDownload(entry)} />
            )}
          </Box>
        </Box>
      )}
    </Dialog>
  );
}

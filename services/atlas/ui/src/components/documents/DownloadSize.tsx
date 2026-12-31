import { useEffect, useState } from 'react';
import {
  Button, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, InputAdornment, Radio, RadioGroup,
  TextField, Typography,
} from '@mui/material';
import { tokens } from '../../theme';

/**
 * "How large may each file be?" — asked before a download when the files are going to a
 * bank's upload page or mailbox that takes files up to a size (release 418).
 *
 * The register answers with a smaller COPY: scanned pages and pictures are drawn at a lower
 * resolution until the file fits. The file on record is never changed. A file that is
 * mostly text has little to give, so the size is a request, not a promise — the caller is
 * told what size each download came to.
 */
const CHOICES: [string, number][] = [['5 MB', 5000], ['2 MB', 2000], ['1 MB', 1000], ['500 KB', 500]];
const KEY = 'prism.download.maxKb';

export function DownloadSizeDialog({ open, title, what, allowAsIs, busy, progress, onClose, onDownload }: {
  open: boolean; title: string;
  /** What is being downloaded, in a few words ("3 files in Lender-wise Submissions"). */
  what: string;
  /** Offer "As they are" too (a folder or a whole company); a single file already has Download. */
  allowAsIs?: boolean; busy?: boolean;
  /** While busy: how far the download is, in words (release 437). */
  progress?: string;
  onClose: () => void; onDownload: (maxKb: number | null) => void;
}) {
  const [pick, setPick] = useState('2000');
  const [other, setOther] = useState('');
  useEffect(() => {
    if (!open) return;
    let last = '';
    try { last = localStorage.getItem(KEY) || ''; } catch { /* private window */ }
    if (allowAsIs && !last) setPick('asis');
    else if (CHOICES.some(([, kb]) => String(kb) === last)) setPick(last);
    else if (Number(last) >= 50) { setPick('other'); setOther(String(Math.round(Number(last)))); } else setPick('2000');
  }, [open, allowAsIs]);
  const otherKb = Math.round(Number(other));
  const bad = pick === 'other' && !(otherKb >= 50 && otherKb <= 200_000);
  const go = () => {
    const kb = pick === 'asis' ? null : pick === 'other' ? otherKb : Number(pick);
    try { if (kb) localStorage.setItem(KEY, String(kb)); } catch { /* private window */ }
    onDownload(kb);
  };
  return (
    <Dialog open={open} onClose={() => !busy && onClose()} maxWidth="xs" fullWidth>
      <DialogTitle sx={{ fontSize: 16 }}>{title}</DialogTitle>
      <DialogContent>
        <Typography sx={{ fontSize: 13, color: tokens.muted, mb: 1, overflowWrap: 'anywhere' }}>{what}</Typography>
        <Typography id="dl-size-label" sx={{ fontSize: 13, fontWeight: 700 }}>Largest size of each file</Typography>
        <RadioGroup aria-labelledby="dl-size-label" value={pick} onChange={(e) => setPick(e.target.value)}>
          {allowAsIs && <FormControlLabel value="asis" control={<Radio size="small" />} label={<Typography sx={{ fontSize: 13.5 }}>As they are</Typography>} />}
          {CHOICES.map(([label, kb]) => (
            <FormControlLabel key={kb} value={String(kb)} control={<Radio size="small" />} label={<Typography sx={{ fontSize: 13.5 }}>{label}</Typography>} />
          ))}
          <FormControlLabel value="other" control={<Radio size="small" />} label={(
            <TextField size="small" value={other} placeholder="e.g. 750" sx={{ width: 150 }}
              onFocus={() => setPick('other')} onChange={(e) => { setPick('other'); setOther(e.target.value.replace(/[^\d]/g, '')); }}
              error={bad} inputProps={{ inputMode: 'numeric', 'aria-label': 'Another size, in KB' }}
              InputProps={{ endAdornment: <InputAdornment position="end">KB</InputAdornment> }} />
          )} />
        </RadioGroup>
        {bad && <Typography sx={{ fontSize: 12, color: tokens.bad }}>Between 50 KB and 200,000 KB.</Typography>}
        {pick !== 'asis' && (
          <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 1 }}>
            You get a smaller copy: scanned pages and pictures are drawn at a lower resolution until the file fits.
            The file on record is not changed. A file that is mostly text may not get much smaller; you are told
            what size it came to.
          </Typography>
        )}
        {/* A whole company can take minutes: say what is happening, and keep the window open. */}
        <Typography role="status" aria-live="polite" sx={{ fontSize: 12.5, color: tokens.ink, mt: busy && progress ? 1.25 : 0, minHeight: busy && progress ? 18 : 0 }}>
          {busy && progress ? `${progress}. Keep this window open.` : ''}
        </Typography>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="contained" disabled={busy || bad} onClick={go}>{busy ? 'Preparing…' : 'Download'}</Button>
      </DialogActions>
    </Dialog>
  );
}

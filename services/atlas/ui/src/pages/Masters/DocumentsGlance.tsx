import { useMemo, useState } from 'react';
import { Box, Button, Collapse, Typography } from '@mui/material';
import { needsReview, type ExplorerFile } from '../../services/documentsService';
import { LEAVES, REQUIRED_ROWS, ROW_LEAF, ROW_NAME, TOP, type ProductRef } from '../../services/folderTree';
import { tokens } from '../../theme';

/**
 * A company's documents at a glance (release 424) — what an analyst asks before opening a
 * single folder: how much is on file and how fresh it is, what still waits for a person,
 * which of the required papers are missing, and whether the monthly papers (bank
 * statements, GST returns) and the yearly ones (audited accounts, ITRs) have gaps.
 *
 * Everything here is counted from the files themselves and the periods PRISM read off
 * them; nothing is estimated. A month counts as covered when a file's period includes it.
 */

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const ymOf = (y: number, m: number) => `${y}-${String(m).padStart(2, '0')}`;
const ymText = (ym: string) => `${MONTHS[Number(ym.slice(5, 7)) - 1]} ${ym.slice(2, 4)}`;
const addMonths = (ym: string, n: number) => {
  const t = Number(ym.slice(0, 4)) * 12 + Number(ym.slice(5, 7)) - 1 + n;
  return ymOf(Math.floor(t / 12), (t % 12) + 1);
};
const day = (iso?: string | null) => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
};
const leafOf = (f: ExplorerFile) => f.entry.place?.leaf || '';
const rowOfFile = (f: ExplorerFile) => f.entry.place?.row || f.row || '';

/** The months a set of files covers, from the periods read off them. */
function monthsOf(files: ExplorerFile[]): Set<string> {
  const out = new Set<string>();
  files.forEach((f) => {
    const p = f.entry.period;
    if (!p || !/^\d{4}-\d{2}$/.test(p.from) || !/^\d{4}-\d{2}$/.test(p.to) || p.from > p.to) return;
    for (let m = p.from, i = 0; m <= p.to && i < 120; m = addMonths(m, 1), i += 1) out.add(m);
  });
  return out;
}

/** The financial years a set of files is for ("FY26"), from where the Register put them. */
function yearsOf(files: ExplorerFile[]): Set<string> {
  const out = new Set<string>();
  files.forEach((f) => {
    const fy = f.entry.place?.fy;
    if (fy) out.add(fy);
    const to = f.entry.period?.to;
    if (to && /^\d{4}-\d{2}$/.test(to)) {
      const y = Number(to.slice(0, 4)) + (Number(to.slice(5, 7)) >= 4 ? 1 : 0);
      out.add(`FY${String(y % 100).padStart(2, '0')}`);
    }
  });
  return out;
}

const label = { fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase' as const, color: tokens.muted };

function Stat({ n, what, tone, onClick }: { n: number; what: string; tone?: 'warn' | 'plain'; onClick?: () => void }) {
  const body = (
    <>
      <Typography component="span" sx={{ fontSize: 22, fontWeight: 700, lineHeight: 1, color: tone === 'warn' && n ? tokens.warn : tokens.ink,
        fontVariantNumeric: 'tabular-nums' }}>{n}</Typography>
      <Typography component="span" sx={{ fontSize: 12.5, color: tokens.muted, ml: 0.75 }}>{what}</Typography>
    </>
  );
  if (!onClick || !n) return <Box sx={{ display: 'flex', alignItems: 'baseline', py: 0.5 }}>{body}</Box>;
  return (
    <Box component="button" type="button" onClick={onClick}
      sx={{ display: 'flex', alignItems: 'baseline', py: 0.5, px: 0.75, mx: -0.75, border: 0, bgcolor: 'transparent', cursor: 'pointer',
        minHeight: { xs: 44, md: 0 },
        borderRadius: 1, textAlign: 'left', font: 'inherit', '&:hover': { bgcolor: tokens.paper },
        '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: 1 } }}>
      {body}
    </Box>
  );
}

/** Twenty-four months as a strip of squares: covered, a gap between covered months, or not yet. */
function MonthStrip({ title, months, window, onOpen }: { title: string; months: Set<string>; window: string[]; onOpen?: () => void }) {
  const inWindow = window.filter((m) => months.has(m));
  const first = inWindow[0];
  const last = inWindow[inWindow.length - 1];
  const gaps = first ? window.filter((m) => m > first && m < last && !months.has(m)) : [];
  const said = !inWindow.length ? 'no months read yet'
    : `${ymText(first)} to ${ymText(last)}${gaps.length ? `, missing ${gaps.map(ymText).join(', ')}` : ', no gaps'}`;
  return (
    <Box sx={{ mb: 1.25 }}>
      <Box sx={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 1, mb: 0.5 }}>
        {onOpen
          ? <Button size="small" onClick={onOpen} sx={{ p: 0, minWidth: 0, fontSize: 12.5, fontWeight: 600, color: tokens.ink }}>{title}</Button>
          : <Typography sx={{ fontSize: 12.5, fontWeight: 600 }}>{title}</Typography>}
        <Typography sx={{ fontSize: 11.5, color: gaps.length ? '#8A5A00' : tokens.muted, textAlign: 'right' }}>
          {!inWindow.length ? 'No months read yet'
            : gaps.length ? `${gaps.length} missing: ${gaps.slice(0, 3).map(ymText).join(', ')}${gaps.length > 3 ? '…' : ''}`
              : `${inWindow.length} month${inWindow.length === 1 ? '' : 's'}, no gaps`}
        </Typography>
      </Box>
      <Box role="img" aria-label={`${title}: ${said}`} sx={{ display: 'grid', gridTemplateColumns: `repeat(${window.length}, 1fr)`, gap: '2px' }}>
        {window.map((m) => {
          const on = months.has(m);
          const gap = !on && !!first && m > first && m < last;
          return (
            <Box key={m} title={`${ymText(m)}: ${on ? 'on file' : gap ? 'missing' : 'none'}`}
              sx={{ height: 14, borderRadius: '3px', bgcolor: on ? tokens.teal : gap ? '#FBEED3' : tokens.paper,
                border: `1px solid ${on ? tokens.teal : gap ? tokens.warn : tokens.line}` }} />
          );
        })}
      </Box>
      <Box aria-hidden sx={{ display: 'grid', gridTemplateColumns: `repeat(${window.length}, 1fr)`, gap: '2px', mt: '2px' }}>
        {window.map((m) => (
          <Typography key={m} sx={{ fontSize: 9.5, color: tokens.muted, lineHeight: 1.2, whiteSpace: 'nowrap', overflow: 'visible' }}>
            {m.endsWith('-04') ? `Apr ${m.slice(2, 4)}` : ''}
          </Typography>
        ))}
      </Box>
    </Box>
  );
}

function YearRow({ title, have, years }: { title: string; have: Set<string>; years: string[] }) {
  const missing = years.filter((y) => !have.has(y));
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, py: 0.35 }}
      role="img" aria-label={`${title}: ${years.filter((y) => have.has(y)).join(', ') || 'none'} on file${missing.length ? `; missing ${missing.join(', ')}` : ''}`}>
      <Typography sx={{ fontSize: 12.5, fontWeight: 600, flex: 1, minWidth: 0 }} noWrap>{title}</Typography>
      {years.map((y) => {
        const on = have.has(y);
        return (
          <Box key={y} aria-hidden sx={{ fontSize: 11, fontWeight: 700, px: 0.75, py: '1px', borderRadius: '4px', fontVariantNumeric: 'tabular-nums',
            color: on ? '#fff' : tokens.muted, bgcolor: on ? tokens.teal : 'transparent',
            border: `1px ${on ? 'solid' : 'dashed'} ${on ? tokens.teal : '#B9C3C8'}` }}>{y}</Box>
        );
      })}
    </Box>
  );
}

export function CompanyGlance({ files, products, onFolder, onOpen, onReview }: {
  files: ExplorerFile[]; products: ProductRef[];
  /** Open a top folder by its title. */
  onFolder: (key: string) => void; onOpen: (f: ExplorerFile) => void;
  /** Show only what waits for a person. */
  onReview: () => void;
}) {
  const [showMissing, setShowMissing] = useState(false);
  const g = useMemo(() => {
    const review = files.filter((f) => needsReview(f.entry)).length;
    const unsorted = files.filter((f) => f.path[0] === TOP.unsorted).length;
    const latest = files.reduce<ExplorerFile | null>((a, f) => (!a || f.uploadedAt > a.uploadedAt ? f : a), null);
    const src = { mail: 0, drive: 0, people: 0 };
    files.forEach((f) => {
      const kinds = new Set((f.entry.sources || []).map((s) => s.kind));
      if (kinds.has('drive')) src.drive += 1; else if (kinds.has('email')) src.mail += 1; else src.people += 1;
    });
    // the required papers: those of the company record and business data, and of the kinds of
    // deal the company has
    const kinds = new Set(products.map((p) => p.kind));
    const have = new Set(files.map(rowOfFile).filter(Boolean));
    const wanted = [...REQUIRED_ROWS].filter((r) => { const k = LEAVES[ROW_LEAF[r]]?.kind; return !k || kinds.has(k); });
    const missing = wanted.filter((r) => !have.has(r));
    // months: the last 24, ending this month
    const now = new Date();
    const end = ymOf(now.getFullYear(), now.getMonth() + 1);
    const window = Array.from({ length: 24 }, (_, i) => addMonths(end, i - 23));
    const bank = monthsOf(files.filter((f) => leafOf(f) === 'op_bank' || rowOfFile(f) === 'bs12'));
    const gst = monthsOf(files.filter((f) => leafOf(f) === 'op_gst' || rowOfFile(f) === 'gstr'));
    // years: the four financial years up to the last one closed
    const closed = now.getFullYear() + (now.getMonth() + 1 >= 4 ? 0 : -1);
    const years = [3, 2, 1, 0].map((i) => `FY${String((closed - i) % 100).padStart(2, '0')}`);
    const audited = yearsOf(files.filter((f) => rowOfFile(f) === 'af3'));
    const itr = yearsOf(files.filter((f) => rowOfFile(f) === 'itr'));
    return { review, unsorted, latest, src, wanted, missing, window, bank, gst, years, audited, itr };
  }, [files, products]);

  if (!files.length) return null;
  const total = files.length;
  const done = g.wanted.length - g.missing.length;
  const pct = g.wanted.length ? Math.round((done / g.wanted.length) * 100) : 0;
  const seg = (n: number, color: string) => (n ? <Box sx={{ flex: n, bgcolor: color, minWidth: 3 }} /> : null);
  const zone = { p: 2, minWidth: 0 };
  const statementsKey = files.find((f) => leafOf(f) === 'op_bank')?.at;
  const gstKey = files.find((f) => leafOf(f) === 'op_gst')?.at;

  return (
    <Box component="section" aria-label="This company's documents at a glance"
      sx={{ mb: 1.75, bgcolor: tokens.card, border: `1px solid ${tokens.line}`, borderRadius: 2, display: 'grid',
        gridTemplateColumns: { xs: '1fr', md: 'minmax(220px, 0.9fr) minmax(240px, 1fr) minmax(320px, 1.5fr)' },
        '& > *:not(:first-of-type)': { borderLeft: { md: `1px solid ${tokens.line}` }, borderTop: { xs: `1px solid ${tokens.line}`, md: 0 } } }}>
      {/* how much, how fresh, what waits */}
      <Box sx={zone}>
        <Typography sx={label}>On file</Typography>
        <Box sx={{ display: 'flex', flexWrap: 'wrap', columnGap: 2.5, rowGap: 0, mt: 0.5 }}>
          <Stat n={total} what={total === 1 ? 'file' : 'files'} />
          <Stat n={g.review} what="to review" tone="warn" onClick={onReview} />
          <Stat n={g.unsorted} what="to be sorted" tone="warn" onClick={() => onFolder(TOP.unsorted)} />
        </Box>
        {g.latest && (
          <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.75 }}>
            Latest {day(g.latest.uploadedAt)}:{' '}
            <Box component="button" type="button" onClick={() => onOpen(g.latest!)}
              sx={{ border: 0, p: 0, bgcolor: 'transparent', color: tokens.teal, font: 'inherit', fontWeight: 600, cursor: 'pointer',
                textAlign: 'left', overflowWrap: 'anywhere', '&:hover': { textDecoration: 'underline' },
                '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: 1 } }}>
              {g.latest.entry.name}
            </Box>
          </Typography>
        )}
        <Box role="img" aria-label={`Where they came from: ${g.src.mail} by e-mail, ${g.src.drive} from Drive, ${g.src.people} uploaded by people`}
          sx={{ display: 'flex', height: 6, borderRadius: 3, overflow: 'hidden', mt: 1.25, gap: '2px' }}>
          {seg(g.src.mail, tokens.lend)}{seg(g.src.drive, tokens.am)}{seg(g.src.people, tokens.teal)}
        </Box>
        <Box aria-hidden sx={{ display: 'flex', flexWrap: 'wrap', columnGap: 1.5, mt: 0.5 }}>
          {([['e-mail', g.src.mail, tokens.lend], ['Drive', g.src.drive, tokens.am], ['uploaded', g.src.people, tokens.teal]] as const)
            .filter(([, n]) => n).map(([what, n, color]) => (
              <Typography key={what} sx={{ fontSize: 11.5, color: tokens.muted, display: 'flex', alignItems: 'center', gap: 0.5 }}>
                <Box component="span" sx={{ width: 8, height: 8, borderRadius: '2px', bgcolor: color, display: 'inline-block' }} />{n} {what}
              </Typography>
            ))}
        </Box>
      </Box>

      {/* the required papers */}
      <Box sx={zone}>
        <Typography sx={label}>Required papers</Typography>
        {g.wanted.length === 0 ? (
          <Typography sx={{ fontSize: 12.5, color: tokens.muted, mt: 0.5 }}>No checklist applies yet.</Typography>
        ) : (
          <>
            <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 0.75, mt: 0.5 }}>
              <Typography sx={{ fontSize: 22, fontWeight: 700, lineHeight: 1, fontVariantNumeric: 'tabular-nums' }}>{done}</Typography>
              <Typography sx={{ fontSize: 12.5, color: tokens.muted }}>of {g.wanted.length} on file</Typography>
            </Box>
            <Box role="progressbar" aria-valuemin={0} aria-valuemax={g.wanted.length} aria-valuenow={done}
              aria-label={`Required papers on file: ${done} of ${g.wanted.length}`}
              sx={{ height: 6, borderRadius: 3, bgcolor: tokens.paper, mt: 1, overflow: 'hidden' }}>
              <Box sx={{ width: `${pct}%`, height: '100%', bgcolor: g.missing.length ? tokens.teal : tokens.ok, borderRadius: 3 }} />
            </Box>
            {g.missing.length === 0 ? (
              <Typography sx={{ fontSize: 12, color: tokens.ok, mt: 0.75, fontWeight: 600 }}>Every required paper is on file.</Typography>
            ) : (
              <>
                <Typography sx={{ fontSize: 12, color: tokens.muted, mt: 0.75 }}>
                  Missing: {g.missing.slice(0, 3).map((r) => ROW_NAME[r]).join(' · ')}
                  {g.missing.length > 3 && !showMissing ? ` · and ${g.missing.length - 3} more` : ''}
                </Typography>
                {g.missing.length > 3 && (
                  <>
                    <Collapse in={showMissing}>
                      <Box component="ul" sx={{ m: 0, mt: 0.5, pl: 2.25, fontSize: 12, color: tokens.ink }}>
                        {g.missing.slice(3).map((r) => (
                          <li key={r}>{ROW_NAME[r]} <Box component="span" sx={{ color: tokens.muted }}>· {LEAVES[ROW_LEAF[r]]?.title}</Box></li>
                        ))}
                      </Box>
                    </Collapse>
                    <Button size="small" onClick={() => setShowMissing((v) => !v)} aria-expanded={showMissing}
                      sx={{ p: 0, mt: 0.25, minWidth: 0, fontSize: 12 }}>
                      {showMissing ? 'Show fewer' : 'Show all that are missing'}
                    </Button>
                  </>
                )}
              </>
            )}
          </>
        )}
      </Box>

      {/* gaps in the monthly and yearly papers */}
      <Box sx={zone}>
        <Typography sx={{ ...label, mb: 0.75 }}>Coverage · last 24 months</Typography>
        <MonthStrip title="Bank statements" months={g.bank} window={g.window} onOpen={statementsKey ? () => onFolder(statementsKey) : undefined} />
        <MonthStrip title="GST returns" months={g.gst} window={g.window} onOpen={gstKey ? () => onFolder(gstKey) : undefined} />
        <YearRow title="Audited financials" have={g.audited} years={g.years} />
        <YearRow title="Income-tax returns" have={g.itr} years={g.years} />
      </Box>
    </Box>
  );
}

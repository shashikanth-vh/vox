import type { ReactNode } from 'react';
import { Box, Paper, Stack, Typography } from '@mui/material';
import FolderIcon from '@mui/icons-material/Folder';
import { NO_YEAR, TOP, keyOf, type FolderNode, type Tree } from '../../services/folderTree';
import { tokens } from '../../theme';

/**
 * Masters → Documents, "Overview": a company's whole Data Register on one screen, laid out
 * as the team drew it (Dec 2026).
 *
 *   Customer Provided Info        Evam Intelligence        Evam Workings
 *   Company Record (a tree)       each folder, with what   year › deal › its folders
 *   Business Data (folders down,  goes in it
 *   financial years across)
 *
 * Every folder is shown, empty ones faint, each with how many files it holds and how many
 * wait for review. Pressing one opens it.
 */
type Counts = Record<string, { n: number; review: number }>;
const FULL = '#E0A82E';
const FAINT = '#EADDB8';
const BANDS = { cpi: '#0E6B50', intel: '#2B4F7E', work: '#7A4E2B' };

function Tally({ c }: { c?: { n: number; review: number } }) {
  if (!c?.n) return null;
  return (
    <Stack direction="row" spacing={0.5} alignItems="center" sx={{ flexShrink: 0 }}>
      {c.review > 0 && (
        <Box component="span" title={`${c.review} to review`} sx={{ fontSize: 10.5, fontWeight: 700, color: '#8A5D0F', bgcolor: '#FBEFD5', borderRadius: 99, px: 0.7 }}>
          {c.review}
        </Box>
      )}
      <Box component="span" sx={{ fontSize: 11.5, fontWeight: 700, color: tokens.ink, bgcolor: tokens.paper, borderRadius: 99, px: 0.8, minWidth: 20, textAlign: 'center' }}>
        {c.n}
      </Box>
    </Stack>
  );
}

/** One folder as a line: its icon, name, what goes in it (when asked), and its count. */
function Line({ node, counts, onFolder, strong, says, size = 13.5 }: {
  node: FolderNode; counts: Counts; onFolder: (k: string) => void; strong?: boolean; says?: boolean; size?: number;
}) {
  const c = counts[node.key];
  const what = says ? node.leaf?.examples : undefined;
  return (
    <Box component="button" type="button" onClick={() => onFolder(node.key)}
      aria-label={`${node.title}: ${c?.n ? `${c.n} ${/^(in_vox|in_pulse|cipher_)/.test(node.leaf?.code || '') ? 'item' : 'file'}${c.n === 1 ? '' : 's'}` : 'empty'}`}
      sx={{ all: 'unset', boxSizing: 'border-box', width: '100%', display: 'flex', alignItems: what ? 'flex-start' : 'center', gap: 1,
        px: 0.75, py: what ? 0.9 : 0.45, borderRadius: 1, cursor: 'pointer',
        '&:hover, &:focus-visible': { bgcolor: '#F0F7F6' }, '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: -2 } }}>
      <FolderIcon sx={{ fontSize: 20, color: c?.n ? FULL : FAINT, mt: what ? 0.1 : 0 }} />
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Typography noWrap sx={{ fontSize: size, fontWeight: strong ? 700 : 500, color: tokens.ink }} title={node.title}>{node.title}</Typography>
        {what && (
          <Typography sx={{ fontSize: 12, color: tokens.muted, lineHeight: 1.35, display: '-webkit-box', WebkitLineClamp: 2,
            WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{what}</Typography>
        )}
      </Box>
      <Tally c={c} />
    </Box>
  );
}

/** A folder and the folders inside it, each level set in under a rule (the tree's lines). */
function Branch({ node, counts, onFolder }: { node: FolderNode; counts: Counts; onFolder: (k: string) => void }) {
  return (
    <Box>
      <Line node={node} counts={counts} onFolder={onFolder} strong={node.children.length > 0} />
      {node.children.length > 0 && (
        <Box sx={{ ml: 2, pl: 1, borderLeft: `1px solid ${tokens.line}` }}>
          {node.children.map((ch) => <Branch key={ch.key} node={ch} counts={counts} onFolder={onFolder} />)}
        </Box>
      )}
    </Box>
  );
}

function Column({ title, band, children }: { title: string; band: string; children: ReactNode }) {
  return (
    <Paper variant="outlined" sx={{ borderRadius: 2, overflow: 'hidden', minWidth: 0 }}>
      <Stack direction="row" spacing={1} alignItems="center" sx={{ px: 1.5, py: 1.1, bgcolor: band }}>
        <FolderIcon sx={{ fontSize: 20, color: '#F5C44E' }} />
        <Typography component="h2" sx={{ fontSize: 15, fontWeight: 800, color: '#fff' }}>{title}</Typography>
      </Stack>
      <Box sx={{ p: 1.25 }}>{children}</Box>
    </Paper>
  );
}

/** Business Data: its folders down the side, the financial years across; a cell is that
 *  folder in that year. */
function YearGrid({ data, counts, onFolder }: { data: FolderNode; counts: Counts; onFolder: (k: string) => void }) {
  const years = data.children.filter((y) => y.title !== NO_YEAR);
  const first = years[0];
  if (!first) return null;
  type RowOf = { rel: string[]; title: string; depth: number; group: boolean };
  const rows: RowOf[] = [];
  const walk = (n: FolderNode, rel: string[], depth: number) => n.children.forEach((ch) => {
    rows.push({ rel: [...rel, ch.title], title: ch.title, depth, group: ch.children.length > 0 });
    walk(ch, [...rel, ch.title], depth + 1);
  });
  walk(first, [], 0);
  const cols = `minmax(170px, 1fr) repeat(${years.length}, 58px)`;
  return (
    <Box sx={{ overflowX: 'auto' }}>
      <Box role="table" aria-label="Business Data: folders by financial year" sx={{ minWidth: 170 + years.length * 58 }}>
        <Box role="row" sx={{ display: 'grid', gridTemplateColumns: cols, alignItems: 'center', bgcolor: '#E3F2EC', borderRadius: 1 }}>
          <Typography role="columnheader" sx={{ fontSize: 12, fontWeight: 700, color: BANDS.cpi, px: 1, py: 0.8 }}>Folders by financial year</Typography>
          {years.map((y) => (
            <Box key={y.key} role="columnheader" component="button" type="button" onClick={() => onFolder(y.key)}
              aria-label={`${y.title}: ${counts[y.key]?.n || 0} files`}
              sx={{ all: 'unset', boxSizing: 'border-box', textAlign: 'center', fontSize: 12.5, fontWeight: 800, color: BANDS.cpi, py: 0.8,
                cursor: 'pointer', borderLeft: `1px solid ${tokens.line}`, '&:hover, &:focus-visible': { textDecoration: 'underline' } }}>
              {y.title}
            </Box>
          ))}
        </Box>
        {rows.map((r, i) => (
          <Box key={r.rel.join('/')} role="row" sx={{ display: 'grid', gridTemplateColumns: cols, alignItems: 'center', bgcolor: i % 2 ? '#F6F9FA' : 'transparent' }}>
            <Typography role="rowheader" noWrap title={r.title}
              sx={{ fontSize: 13, fontWeight: r.group ? 700 : 500, color: tokens.ink, pl: 1 + r.depth * 2.25, pr: 0.5, py: 0.55 }}>
              {r.depth > 0 && <Box component="span" aria-hidden sx={{ color: tokens.line, mr: 0.75 }}>—</Box>}{r.title}
            </Typography>
            {years.map((y) => {
              const key = keyOf([...y.path, ...r.rel]);
              const c = counts[key];
              return (
                <Box key={y.key} role="cell" sx={{ borderLeft: `1px solid ${tokens.line}`, display: 'flex', justifyContent: 'center' }}>
                  <Box component="button" type="button" onClick={() => onFolder(key)}
                    aria-label={`${r.title}, ${y.title}: ${c?.n ? `${c.n} file${c.n === 1 ? '' : 's'}` : 'empty'}`}
                    title={`${r.title} · ${y.title}${c?.n ? ` · ${c.n} file${c.n === 1 ? '' : 's'}${c.review ? `, ${c.review} to review` : ''}` : ' · empty'}`}
                    sx={{ all: 'unset', boxSizing: 'border-box', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 0.3, width: '100%',
                      py: 0.45, cursor: 'pointer', borderRadius: 1, '&:hover, &:focus-visible': { bgcolor: '#E3F2EE' },
                      '&:focus-visible': { outline: `2px solid ${tokens.teal}`, outlineOffset: -2 } }}>
                    <FolderIcon sx={{ fontSize: 19, color: c?.n ? FULL : FAINT }} />
                    {c?.n ? <Box component="span" sx={{ fontSize: 11, fontWeight: 700, color: c.review ? '#8A5D0F' : tokens.ink }}>{c.n}</Box> : null}
                  </Box>
                </Box>
              );
            })}
          </Box>
        ))}
      </Box>
    </Box>
  );
}

export function BoardView({ tree, counts, onFolder }: { tree: Tree; counts: Counts; onFolder: (k: string) => void }) {
  const cpi = tree.nodes[TOP.cpi];
  const intel = tree.nodes[TOP.intel];
  const work = tree.nodes[TOP.work];
  const record = cpi?.children[0];
  const data = cpi?.children[1];
  const loose = [tree.nodes[TOP.unsorted], tree.nodes[TOP.other]].filter((n): n is FolderNode => !!n && (counts[n.key]?.n || 0) > 0);
  const undated = data?.children.find((y) => y.title === NO_YEAR);
  const heading = (n: FolderNode) => (
    <Box component="button" type="button" onClick={() => onFolder(n.key)}
      sx={{ all: 'unset', boxSizing: 'border-box', width: '100%', display: 'flex', alignItems: 'center', gap: 1, px: 0.75, py: 0.4, cursor: 'pointer',
        borderRadius: 1, '&:hover, &:focus-visible': { bgcolor: '#F0F7F6' } }}>
      <FolderIcon sx={{ fontSize: 21, color: counts[n.key]?.n ? FULL : FAINT }} />
      <Typography component="h3" sx={{ fontSize: 14.5, fontWeight: 800, color: tokens.ink, flex: 1 }}>{n.title}</Typography>
      <Tally c={counts[n.key]} />
    </Box>
  );
  return (
    <Box>
      <Box sx={{ display: 'grid', gap: 1.5, alignItems: 'start',
        gridTemplateColumns: { xs: '1fr', lg: 'minmax(0, 1.75fr) minmax(0, 1fr) minmax(0, 1.2fr)' } }}>
        <Column title={TOP.cpi} band={BANDS.cpi}>
          {record && (
            <>
              {heading(record)}
              <Box sx={{ ml: 2, pl: 1, borderLeft: `1px solid ${tokens.line}`, mb: 1.25 }}>
                {record.children.map((ch) => <Branch key={ch.key} node={ch} counts={counts} onFolder={onFolder} />)}
              </Box>
            </>
          )}
          {data && (
            <Box sx={{ borderTop: `1px solid ${tokens.line}`, pt: 1 }}>
              {heading(data)}
              <Box sx={{ mt: 0.75 }}><YearGrid data={data} counts={counts} onFolder={onFolder} /></Box>
              {undated && <Box sx={{ mt: 0.5 }}><Line node={undated} counts={counts} onFolder={onFolder} /></Box>}
            </Box>
          )}
        </Column>

        <Column title={TOP.intel} band={BANDS.intel}>
          {(intel?.children || []).map((ch, i) => (
            <Box key={ch.key} sx={{ borderTop: i ? `1px solid ${tokens.line}` : 'none', py: 0.4 }}>
              <Line node={ch} counts={counts} onFolder={onFolder} strong says size={14} />
              {ch.children.length > 0 && (
                <Box sx={{ ml: 2, pl: 1, borderLeft: `1px solid ${tokens.line}` }}>
                  {ch.children.map((g) => <Line key={g.key} node={g} counts={counts} onFolder={onFolder} says />)}
                </Box>
              )}
            </Box>
          ))}
        </Column>

        <Column title={TOP.work} band={BANDS.work}>
          {work?.children.length ? work.children.map((fy) => <Branch key={fy.key} node={fy} counts={counts} onFolder={onFolder} />) : (
            <Typography sx={{ fontSize: 13, color: tokens.muted, p: 0.75 }}>
              No lending line, syndication or asset sale for this company yet. Its folders appear here when one is started.
            </Typography>
          )}
        </Column>
      </Box>

      {loose.length > 0 && (
        <Paper variant="outlined" sx={{ borderRadius: 2, mt: 1.5, p: 1, display: 'flex', flexWrap: 'wrap', columnGap: 3, rowGap: 0.5 }}>
          {loose.map((top) => (
            <Stack key={top.key} direction="row" spacing={0.5} alignItems="center" sx={{ flexWrap: 'wrap' }}>
              <Typography sx={{ fontSize: 13, fontWeight: 800, color: tokens.ink, px: 0.75 }}>{top.title}</Typography>
              {top.children.filter((ch) => counts[ch.key]?.n).map((ch) => (
                <Box key={ch.key} sx={{ minWidth: 150 }}><Line node={ch} counts={counts} onFolder={onFolder} /></Box>
              ))}
            </Stack>
          ))}
        </Paper>
      )}
    </Box>
  );
}

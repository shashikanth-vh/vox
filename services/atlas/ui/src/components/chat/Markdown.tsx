import { Fragment, type ReactNode } from 'react';
import { Box, Typography } from '@mui/material';
import { tokens } from '../../theme';

/**
 * The small slice of markdown Chitti writes — headings, bold/italic, inline code, bullet and
 * numbered lists, tables — rendered as React elements. Never innerHTML: every character of
 * model text stays escaped (React's default), so an answer cannot inject markup. Anything
 * outside this slice is shown as the plain text it is.
 */

function inline(text: string, keyBase: string): ReactNode[] {
  // **bold**, *italic* / _italic_, `code` — scanned left to right, no nesting beyond bold>italic.
  const out: ReactNode[] = [];
  // _italic_ only at word edges, so snake_case words and e-mail addresses stay as typed.
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*|(?<![\w@.])_[^_\s][^_]*_(?![\w@]))/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const tok = m[0];
    const key = `${keyBase}-${i++}`;
    if (tok.startsWith('**')) out.push(<strong key={key}>{inline(tok.slice(2, -2), key)}</strong>);
    else if (tok.startsWith('`')) out.push(
      <Box key={key} component="code" sx={{ fontFamily: 'monospace', fontSize: '0.95em',
        bgcolor: 'rgba(0,0,0,.05)', px: 0.4, borderRadius: '3px' }}>{tok.slice(1, -1)}</Box>);
    else out.push(<em key={key}>{tok.slice(1, -1)}</em>);
    last = m.index + tok.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const cells = (row: string) => row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
const isRule = (row: string) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(row);

export default function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r/g, '').split('\n');
  const blocks: ReactNode[] = [];
  let i = 0;
  let k = 0;
  const body = { fontSize: 12.5, lineHeight: 1.5, overflowWrap: 'anywhere' as const };

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    // Table: a header row, a --- rule, then rows.
    if (line.includes('|') && i + 1 < lines.length && isRule(lines[i + 1])) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]));
      const key = `t${k++}`;
      blocks.push(
        <Box key={key} sx={{ overflowX: 'auto', my: 0.75 }}>
          <Box component="table" sx={{ borderCollapse: 'collapse', fontSize: 11.5, minWidth: '100%' }}>
            <thead><tr>{head.map((h, j) => (
              <Box component="th" key={j} sx={{ textAlign: 'left', fontWeight: 600, px: 0.75, py: 0.4,
                borderBottom: `1px solid ${tokens.line}`, whiteSpace: 'nowrap' }}>{inline(h, `${key}h${j}`)}</Box>
            ))}</tr></thead>
            <tbody>{rows.map((r, ri) => (
              <tr key={ri}>{head.map((_, j) => (
                <Box component="td" key={j} sx={{ px: 0.75, py: 0.35, verticalAlign: 'top',
                  borderBottom: `1px solid ${tokens.line}` }}>{inline(r[j] ?? '', `${key}r${ri}c${j}`)}</Box>
              ))}</tr>
            ))}</tbody>
          </Box>
        </Box>);
      continue;
    }

    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading) {
      const key = `h${k++}`;
      blocks.push(<Typography key={key} sx={{ fontSize: heading[1].length <= 2 ? 13.5 : 12.5, fontWeight: 700,
        mt: blocks.length ? 1 : 0, mb: 0.25 }}>{inline(heading[2], key)}</Typography>);
      i++;
      continue;
    }

    const bullet = /^\s*([-*•]|\d+[.)])\s+/;
    if (bullet.test(line)) {
      const ordered = /^\s*\d+[.)]\s+/.test(line);
      const items: { text: string; depth: number }[] = [];
      while (i < lines.length && bullet.test(lines[i])) {
        const depth = Math.min(2, Math.floor((lines[i].match(/^\s*/)?.[0].length ?? 0) / 2));
        items.push({ text: lines[i].replace(bullet, ''), depth });
        i++;
      }
      const key = `l${k++}`;
      blocks.push(
        <Box key={key} component={ordered ? 'ol' : 'ul'} sx={{ m: 0, my: 0.4, pl: 2.25 }}>
          {items.map((it, j) => (
            <Box component="li" key={j} sx={{ ...body, ml: it.depth * 1.5, mb: 0.2 }}>
              {inline(it.text, `${key}-${j}`)}
            </Box>
          ))}
        </Box>);
      continue;
    }

    // Paragraph: consecutive plain lines, joined with line breaks.
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && !bullet.test(lines[i]) && !/^#{1,4}\s/.test(lines[i])
           && !(lines[i].includes('|') && i + 1 < lines.length && isRule(lines[i + 1]))) {
      para.push(lines[i++]);
    }
    const key = `p${k++}`;
    blocks.push(
      <Typography key={key} sx={{ ...body, my: 0.4 }}>
        {para.map((p, j) => <Fragment key={j}>{j > 0 && <br />}{inline(p, `${key}-${j}`)}</Fragment>)}
      </Typography>);
  }
  return <>{blocks}</>;
}

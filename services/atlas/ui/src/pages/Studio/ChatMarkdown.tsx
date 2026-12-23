import { useState } from 'react';
import { Box, IconButton, Tooltip } from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import CheckIcon from '@mui/icons-material/Check';
import CamMarkdown from '../../components/workflow/CamMarkdown';

/**
 * A chat answer as it reads: fenced code in a block of its own (with a copy button),
 * everything else through CamMarkdown — headings, lists, tables. Builds elements only,
 * never HTML strings, so nothing a model writes can inject markup. An unclosed fence
 * (an answer still streaming) renders as code up to where it has got to.
 */
function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Box sx={{ position: 'relative', my: 1, borderRadius: 1.5, overflow: 'hidden',
      bgcolor: '#0F1720', color: '#E6EDF3' }}>
      <Box sx={{ display: 'flex', alignItems: 'center', px: 1.5, py: 0.3, fontSize: 11,
        color: '#9FB1BF', bgcolor: '#17212B' }}>
        <span>{lang || 'text'}</span>
        <Tooltip title={copied ? 'Copied' : 'Copy code'}>
          <IconButton size="small" sx={{ ml: 'auto', color: '#9FB1BF' }}
            onClick={() => { void navigator.clipboard.writeText(code); setCopied(true);
              setTimeout(() => setCopied(false), 1500); }}>
            {copied ? <CheckIcon sx={{ fontSize: 14 }} /> : <ContentCopyIcon sx={{ fontSize: 14 }} />}
          </IconButton>
        </Tooltip>
      </Box>
      <Box component="pre" sx={{ m: 0, p: 1.5, overflowX: 'auto', fontSize: 12.5,
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace' }}>
        <code>{code}</code>
      </Box>
    </Box>
  );
}

export default function ChatMarkdown({ text }: { text: string }) {
  const parts: { code: boolean; lang: string; body: string }[] = [];
  const re = /```([\w+-]*)[^\n]*\n([\s\S]*?)(```|$)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push({ code: false, lang: '', body: text.slice(last, m.index) });
    parts.push({ code: true, lang: m[1], body: m[2].replace(/\n$/, '') });
    last = m.index + m[0].length;
    if (!m[0].length) break;
  }
  if (last < text.length) parts.push({ code: false, lang: '', body: text.slice(last) });
  return (
    <Box sx={{ fontSize: 14, lineHeight: 1.6, '& table': { fontSize: 12.5 },
      '& code': { bgcolor: 'rgba(13,115,119,0.08)', px: 0.4, borderRadius: 0.5 } }}>
      {parts.map((p, i) => (p.code
        ? <CodeBlock key={i} lang={p.lang} code={p.body} />
        : p.body.trim() ? <CamMarkdown key={i} text={p.body} /> : null))}
    </Box>
  );
}

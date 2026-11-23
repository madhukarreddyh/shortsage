// Safe markdown renderer for admin-managed custom pages.
//
// Content is plain text, never raw HTML: React escapes text children
// automatically, so a stored page can never inject markup or scripts
// — this module never uses dangerouslySetInnerHTML. Supported subset:
// # / ## / ### headings, **bold**, *italic*, - lists, and
// [text](https://...) links (http/https only, opened in a new tab).
import * as React from 'react';

const INLINE_RE = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^*]+)\*\*|\*([^*]+)\*/g;

function renderInline(text: string, keyPrefix: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let last = 0;
  let i = 0;
  INLINE_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = INLINE_RE.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    const key = `${keyPrefix}-${i++}`;
    if (m[1] !== undefined) {
      nodes.push(
        React.createElement(
          'a',
          { key, href: m[2], target: '_blank', rel: 'noopener noreferrer', className: 'text-violet-300 underline' },
          m[1],
        ),
      );
    } else if (m[3] !== undefined) {
      nodes.push(React.createElement('strong', { key }, m[3]));
    } else {
      nodes.push(React.createElement('em', { key }, m[4]));
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

export function renderMarkdown(content: string): React.ReactNode[] {
  const blocks = (content || '').replace(/\r\n?/g, '\n').split(/\n{2,}/);
  const out: React.ReactNode[] = [];
  let key = 0;
  for (const raw of blocks) {
    const block = raw.trim();
    if (!block) continue;
    if (block.startsWith('### ')) {
      out.push(React.createElement('h3', { key: key++, className: 'mt-8 text-xl font-semibold' }, renderInline(block.slice(4).trim(), `h3-${key}`)));
    } else if (block.startsWith('## ')) {
      out.push(React.createElement('h2', { key: key++, className: 'mt-8 text-2xl font-semibold' }, renderInline(block.slice(3).trim(), `h2-${key}`)));
    } else if (block.startsWith('# ')) {
      out.push(React.createElement('h1', { key: key++, className: 'mt-2 text-3xl font-bold' }, renderInline(block.slice(2).trim(), `h1-${key}`)));
    } else if (block.split('\n').every((l) => l.trim().startsWith('- ') || l.trim().startsWith('* '))) {
      const items = block.split('\n').map((l) => l.trim().replace(/^[-*] /, ''));
      out.push(React.createElement(
        'ul',
        { key: key++, className: 'mt-4 list-disc space-y-1 pl-5 text-gray-300' },
        items.map((it, i) => React.createElement('li', { key: i }, renderInline(it, `li-${key}-${i}`))),
      ));
    } else {
      const text = block.split('\n').map((l) => l.trim()).join(' ');
      out.push(React.createElement('p', { key: key++, className: 'mt-4 leading-relaxed text-gray-300' }, renderInline(text, `p-${key}`)));
    }
  }
  return out;
}

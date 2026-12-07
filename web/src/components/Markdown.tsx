import { Box } from '@mui/material';
import { Children, isValidElement, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { Sources } from '../../shared/types.ts';
import { CitationChip } from './Sources.tsx';

const CITE = /\[(\d+)\](?!\(|:)/g;

export function slug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '');
}

function textOf(node: ReactNode): string {
  return Children.toArray(node)
    .map((child) => {
      if (typeof child === 'string' || typeof child === 'number') return String(child);
      if (isValidElement<{ children?: ReactNode }>(child)) return textOf(child.props.children);
      return '';
    })
    .join('');
}

/** Markdown with `[n]` citations turned into chips that open their source. */
export default function Markdown({
  text,
  sources,
  onShowSource,
  anchors = false,
}: {
  text: string;
  sources?: Sources;
  onShowSource?: (id: number) => void;
  anchors?: boolean;
}) {
  const withLinks = text.replace(/<br\s*\/?>/gi, '  \n').replace(CITE, (_, n: string) => `[${n}](#cite-${n})`);
  const heading =
    (Tag: 'h1' | 'h2' | 'h3' | 'h4') =>
    ({ children }: { children?: ReactNode }) => <Tag id={anchors ? slug(textOf(children)) : undefined}>{children}</Tag>;
  const components: Components = {
    a: ({ href, children }) => {
      if (href?.startsWith('#cite-')) {
        const n = Number(href.slice(6));
        return <CitationChip n={n} source={sources?.[String(n)]} onShow={onShowSource} />;
      }
      return (
        <a href={href} target="_blank" rel="noreferrer">
          {children}
        </a>
      );
    },
    h1: heading('h1'),
    h2: heading('h2'),
    h3: heading('h3'),
    h4: heading('h4'),
  };
  return (
    <Box
      sx={{
        fontSize: 14,
        lineHeight: 1.6,
        '& p': { my: 0.75 },
        '& p:first-of-type': { mt: 0 },
        '& p:last-of-type': { mb: 0 },
        '& h1': { fontSize: 22, mt: 3, mb: 1 },
        '& h2': { fontSize: 18, mt: 2.5, mb: 1 },
        '& h3': { fontSize: 15, mt: 2, mb: 0.5 },
        '& h4': { fontSize: 14, mt: 1.5, mb: 0.5 },
        '& ul, & ol': { pl: 3, my: 0.75 },
        '& a': { color: 'primary.main' },
        '& h1, & h2, & h3': { scrollMarginTop: 16 },
        '& table': {
          width: '100%',
          borderCollapse: 'collapse',
          my: 1.5,
          fontSize: 13,
          display: 'block',
          overflowX: 'auto',
        },
        '& th, & td': {
          border: '1px solid',
          borderColor: 'divider',
          px: 1.25,
          py: 0.75,
          textAlign: 'left',
          verticalAlign: 'top',
        },
        '& th': { bgcolor: '#f3f1eb', fontWeight: 600, whiteSpace: 'nowrap' },
      }}
    >
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {withLinks}
      </ReactMarkdown>
    </Box>
  );
}

/** The headings of a Markdown text, for a table of contents. */
export function headingsOf(text: string): { level: number; title: string; id: string }[] {
  return text
    .split('\n')
    .map((line) => line.match(/^(#{1,3})\s+(.+?)\s*$/))
    .filter((m): m is RegExpMatchArray => m !== null)
    .map((m) => ({ level: m[1].length, title: m[2], id: slug(m[2]) }));
}

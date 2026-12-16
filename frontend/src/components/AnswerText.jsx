// src/components/AnswerText.jsx
// Displays a chatbot answer written in light Markdown (Mistral uses it on its own):
// "###" titles, **bold**, *italic*, "- " and "1. " lists, "---" separators.
// Built with React elements only, never with innerHTML: the text cannot inject HTML.
// Anything else stays plain text. Without Markdown, a blank line still starts a paragraph.

const HEADING = /^#{1,6}\s+(.*)$/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;
// **bold** first, then *italic* (the opening mark is not followed by a space).
// _italic_ is not read: it would also catch words such as omega_3.
const INLINE = /(\*\*[^*\n]+?\*\*|\*[^*\s][^*\n]*?\*)/g;

/** Bold and italic inside a line; marks left alone (cut answer) are dropped. */
function renderInline(text, keyPrefix) {
  return text.split(INLINE).map((part, i) => {
    const key = `${keyPrefix}-${i}`;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={key}>{part.slice(2, -2)}</strong>;
    }
    if (/^\*[^*].*\*$/.test(part)) {
      return <em key={key}>{part.slice(1, -1)}</em>;
    }
    return part.replace(/\*\*/g, '');
  });
}

/**
 * Splits the text into blocks: titles, paragraphs and lists.
 * @param {string} text
 * @returns {Array<{ type: 'heading'|'paragraph'|'ul'|'ol', lines: string[] }>}
 */
function parseAnswer(text) {
  const blocks = [];
  let current = null;

  function close() {
    if (current) blocks.push(current);
    current = null;
  }

  for (const rawLine of String(text ?? '').split('\n')) {
    const line = rawLine.trim();
    if (!line || RULE.test(line)) {
      close();
      continue;
    }
    const heading = line.match(HEADING);
    if (heading) {
      close();
      blocks.push({ type: 'heading', lines: [heading[1].replace(/\*\*/g, '')] });
      continue;
    }
    const bullet = line.match(BULLET);
    const numbered = !bullet && line.match(NUMBERED);
    if (bullet || numbered) {
      const type = bullet ? 'ul' : 'ol';
      if (current?.type !== type) {
        close();
        current = { type, lines: [] };
      }
      current.lines.push((bullet ?? numbered)[1]);
      continue;
    }
    if (current?.type !== 'paragraph') {
      close();
      current = { type: 'paragraph', lines: [] };
    }
    current.lines.push(line);
  }
  close();
  return blocks;
}

/** @param {{ text: string }} props */
export default function AnswerText({ text }) {
  return parseAnswer(text).map((block, i) => {
    const key = `b${i}`;
    if (block.type === 'heading') {
      return <p key={key} className="msg-heading">{renderInline(block.lines[0], key)}</p>;
    }
    if (block.type === 'ul' || block.type === 'ol') {
      const List = block.type;
      return (
        <List key={key} className="msg-list">
          {block.lines.map((item, j) => <li key={j}>{renderInline(item, `${key}-${j}`)}</li>)}
        </List>
      );
    }
    return <p key={key} className="msg-paragraph">{renderInline(block.lines.join(' '), key)}</p>;
  });
}

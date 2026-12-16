import { render, screen } from '@testing-library/react';
import AnswerText from './AnswerText.jsx';

// Shape of a real answer seen during the recette (16/12), shortened.
const ANSWER = [
  'Aucune correspondance n’a été établie (*Endométriose*, Inserm, 2024).',
  '',
  '---',
  '',
  '### **Origine et mécanismes**',
  'L’hypothèse dominante est celle des **menstruations rétrogrades** :',
  '- Règles précoces (avant 12 ans),',
  '- Cycles courts,',
  '- Règles abondantes',
  '',
  '1. Premier point',
  '2. Second point',
].join('\n');

describe('AnswerText (light Markdown of the chatbot answers)', () => {
  it('turns titles, bold, italic and lists into elements, without raw marks', () => {
    const { container } = render(<AnswerText text={ANSWER} />);

    expect(screen.getByText('Origine et mécanismes')).toHaveClass('msg-heading');
    expect(screen.getByText('menstruations rétrogrades').tagName).toBe('STRONG');
    expect(screen.getByText('Endométriose').tagName).toBe('EM');

    const [bullets, numbers] = screen.getAllByRole('list');
    expect(bullets.tagName).toBe('UL');
    expect(bullets.querySelectorAll('li')).toHaveLength(3);
    expect(numbers.tagName).toBe('OL');
    expect(numbers.querySelectorAll('li')).toHaveLength(2);

    expect(container.textContent).not.toMatch(/#|\*\*|---/);
  });

  it('plain text: one paragraph per blank line, single line breaks joined', () => {
    const { container } = render(<AnswerText text={'Première ligne\nsuite.\n\nDeuxième paragraphe.'} />);
    const paragraphs = container.querySelectorAll('p.msg-paragraph');
    expect(paragraphs).toHaveLength(2);
    expect(paragraphs[0]).toHaveTextContent('Première ligne suite.');
  });

  it('never interprets HTML from the answer', () => {
    const { container } = render(<AnswerText text={'<img src=x onerror="alert(1)"> texte'} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container).toHaveTextContent('<img src=x onerror="alert(1)"> texte');
  });

  it('a bold mark left open by a cut answer is dropped', () => {
    const { container } = render(<AnswerText text={'Début **coupé'} />);
    expect(container).toHaveTextContent('Début coupé');
  });
});

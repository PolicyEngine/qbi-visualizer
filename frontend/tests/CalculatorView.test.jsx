import { expect, test } from 'bun:test';
import { renderToStaticMarkup } from 'react-dom/server';
import { BoxLineDiagram, BreakdownStaged } from '../src/views/CalculatorView';

const rental = { rental_income: 1000, rental_income_would_be_qualified: true };

function rentalResult(year) {
  return {
    year,
    filing_status: 'SINGLE',
    parameters: { max_rate: 0.2 },
    outputs: {
      qualified_business_income: 1000,
      qbid_amount: 200,
      taxable_income_less_qbid: 0,
      qualified_business_income_deduction: year === 2026 ? 400 : 0,
    },
  };
}

function renderDiagram(inputs, result) {
  const svg = renderToStaticMarkup(<BoxLineDiagram inputs={inputs} result={result} />);
  const boxes = new Set(Array.from(svg.matchAll(/data-box="([^"]+)"/g), m => m[1]));
  const arrows = Array.from(svg.matchAll(/<path [^>]*marker-end=[^>]*>/g), m => m[0]);
  expect(arrows.length).toBeGreaterThan(0);
  for (const arrow of arrows) {
    expect(boxes).toContain(arrow.match(/data-from="([^"]+)"/)?.[1]);
    expect(boxes).toContain(arrow.match(/data-to="([^"]+)"/)?.[1]);
  }
  return svg;
}

for (const ubia of [-1, 0, 1]) {
  test(`UBIA ${ubia} renders with both ends of every arrow present`, () => {
    const svg = renderDiagram(
      { ...rental, unadjusted_basis_qualified_property: ubia },
      rentalResult(2026),
    );
    const feeder = 'feeder_unadjusted_basis_qualified_property';
    expect(svg.includes(`data-box="${feeder}"`)).toBe(ubia > 0);
    expect(svg.includes(`data-from="${feeder}"`)).toBe(ubia > 0);
  });
}

test('mixed businesses, wages, capital losses and other income have connected arrows', () => {
  const result = rentalResult(2025);
  result.outputs.sstb_qualified_business_income = 500;
  renderDiagram({
    ...rental,
    sstb_self_employment_income: 500,
    sstb_w2_wages_from_qualified_business: 10,
    sstb_unadjusted_basis_qualified_property: 20,
    short_term_capital_gains: -10,
    long_term_capital_gains: 50,
    employment_income: 100,
  }, result);
});

function visibleText(html) {
  return html.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');
}

for (const [year, amount] of [[2025, '$0'], [2026, '$400']]) {
  test(`${year} qualified rental shows ${amount} in both views`, () => {
    const result = rentalResult(year);
    const diagram = visibleText(renderDiagram(rental, result));
    const breakdown = visibleText(renderToStaticMarkup(<BreakdownStaged result={result} />));
    const label = year === 2026 ? 'Final QBID (§199A(i) minimum)' : 'Final QBID';
    expect(diagram).toContain(`Final QBID L15 ${amount}`);
    expect(breakdown).toContain(`${label} Form 8995 L15 ${amount}`);
    expect(diagram.includes('§199A(i) minimum')).toBe(year === 2026);
    expect(breakdown.includes('§199A(i) minimum')).toBe(year === 2026);
  });
}

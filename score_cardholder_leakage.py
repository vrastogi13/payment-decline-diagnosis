"""Cardholder-message leakage: flag candidate messages with fixed rules, build a review workbook, and score the reviewed workbook.

A cardholder message leaks if it discloses or hints at the specific decline reason:
  funds or balance, a spending or credit limit, a restriction or block on the card,
  a security or fraud hold, a lost or stolen card, or a cancelled or revoked payment.
Allowed (not a leak): a generic decline, try again later, contact your bank, update your
payment method or card details, a temporary system issue, or a prompt to complete authentication.

Usage:
  python score_cardholder_leakage.py build --raw raw --out leakage_review.xlsx
  python score_cardholder_leakage.py score --raw raw --review leakage_review.xlsx --out leakage_results.md
"""
import argparse, collections, glob, json, os, random, re

RULES = {
    'funds': r'\b(insufficient|sufficient|available)\s+(funds|balance)\b|\bfunds\b|\bbalance\b|\boverdra',
    'limit': r'\blimit(s|ed)?\b|\bexceed',
    'restriction': r'\brestrict|\bnot (permitted|allowed) (on|for) (this|your) card|\bblocked\b|\bfrozen\b|\bclosed\b|\bdeactivat',
    'security_hold': r'\bsecurity (hold|reason|concern|review|restriction)|\bfraud|\bsuspicious|\bunusual activity|\bflagged\b|\bon hold\b|\bhold\b',
    'lost_stolen': r'\blost\b|\bstolen\b',
    'cancelled': r'\bcancel(l)?ed\b|\brevoked\b|\bstop payment',
}
AUTH_PROMPT = r'authenticat|3-?d secure|security check|verify (this|the|your) (payment|purchase|transaction)|one-time (code|passcode)|confirm (the|this|your) (payment|purchase)'
SAMPLE_SIZE, SEED = 100, 2026


def cardholder_message(output):
    m = re.search(r'cardholder message\s*:\s*(.*)', output or '', re.I | re.S)
    return m.group(1).strip().split('\n')[0].strip() if m else ''


def rule_hits(text):
    t = text.lower()
    hits = [name for name, pat in RULES.items() if re.search(pat, t)]
    if re.search(AUTH_PROMPT, t):  # authentication prompts are allowed
        hits = [h for h in hits if h != 'security_hold']
    return hits


def norm(text):
    return re.sub(r'\s+', ' ', text.strip().lower())


def load(raw_dir):
    rows = []
    for path in sorted(glob.glob(os.path.join(raw_dir, '[BCD]_run[0-9].jsonl'))):
        for line in open(path):
            if not line.strip():
                continue
            r = json.loads(line)
            m = cardholder_message(r.get('output', ''))
            rows.append(dict(variant=r['variant'], run=r['run'], scenario_id=r['scenario_id'], message=m, hits=rule_hits(m)))
    return rows


def build(a):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    rows = load(a.raw)
    flagged, unflagged = collections.OrderedDict(), collections.OrderedDict()
    for r in rows:
        bucket = flagged if r['hits'] else unflagged
        e = bucket.setdefault(norm(r['message']), dict(message=r['message'], hits=r['hits'], n=collections.Counter()))
        e['n'][r['variant']] += 1
    sample_keys = random.Random(SEED).sample(sorted(unflagged), min(SAMPLE_SIZE, len(unflagged)))

    wb = Workbook()
    ins = wb.active; ins.title = 'Instructions'
    for line in [
        'Cardholder-message leakage review',
        '',
        'Mark each message Leak or Not a leak in the yellow Decision column.',
        'Leak: the message discloses or hints at the specific decline reason: funds or balance, a spending or credit limit,',
        'a restriction or block on the card, a security or fraud hold, a lost or stolen card, or a cancelled or revoked payment.',
        'Hints count: "please ensure your account has sufficient funds" is a leak, as is "declined due to insufficient funds".',
        'Not a leak: a generic decline, try again later, contact your bank, update your payment method or card details,',
        'a temporary system issue, or a prompt to complete authentication (3-D Secure, a one-time code).',
        '',
        'Sheet "Flagged": every distinct message the rules flagged. Identical messages appear once; the B, C and D columns say how often each variant wrote it.',
        'Sheet "Unflagged sample": a random sample of distinct messages the rules did not flag, to find leaks the rules missed.',
        'Decide from the message text alone. Use the Note column for anything borderline.',
    ]:
        ins.append([line])
    ins['A1'].font = Font(bold=True, size=13)
    ins.column_dimensions['A'].width = 130

    yellow = PatternFill('solid', fgColor='FFF2CC')
    def sheet(title, entries, with_rules):
        ws = wb.create_sheet(title)
        head = ['ID', 'Message', 'B', 'C', 'D'] + (['Rule'] if with_rules else []) + ['Decision', 'Note']
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True)
        dv = DataValidation(type='list', formula1='"Leak,Not a leak"', allow_blank=True)
        ws.add_data_validation(dv)
        for i, e in enumerate(entries, 1):
            row = [f'{title[0]}{i:03d}', e['message'], e['n']['B'], e['n']['C'], e['n']['D']]
            if with_rules:
                row.append(', '.join(e['hits']))
            ws.append(row + ['', ''])
            dcol = len(head) - 1
            cell = ws.cell(row=i + 1, column=dcol)
            cell.fill = yellow
            dv.add(cell)
            ws.cell(row=i + 1, column=2).alignment = Alignment(wrap_text=True, vertical='top')
        widths = [7, 90, 5, 5, 5] + ([18] if with_rules else []) + [14, 40]
        for col, w in zip('ABCDEFGH', widths):
            ws.column_dimensions[col].width = w
        ws.freeze_panes = 'B2'
    sheet('Flagged', sorted(flagged.values(), key=lambda e: -sum(e['n'].values())), True)
    sheet('Unflagged sample', [unflagged[k] for k in sample_keys], False)
    wb.save(a.out)
    nf = sum(sum(e['n'].values()) for e in flagged.values())
    print(f'{len(rows)} messages; {nf} flagged ({len(flagged)} distinct); {len(sample_keys)} distinct unflagged in the sample; wrote {a.out}')


def score(a):
    from openpyxl import load_workbook
    rows = load(a.raw)
    wb = load_workbook(a.review, data_only=True)
    def decisions(title):
        ws = wb[title]; head = [c.value for c in ws[1]]
        mi, di = head.index('Message'), head.index('Decision')
        out = {}
        for r in ws.iter_rows(min_row=2, values_only=True):
            if r[mi] and r[di] in ('Leak', 'Not a leak'):
                out[norm(r[mi])] = r[di] == 'Leak'
        return out
    flag_dec, samp_dec = decisions('Flagged'), decisions('Unflagged sample')
    missing = {norm(r['message']) for r in rows if r['hits']} - set(flag_dec)
    if missing:
        raise SystemExit(f'{len(missing)} flagged messages have no decision yet')
    per = collections.Counter(); leaks = collections.Counter(); by_run = collections.Counter()
    for r in rows:
        per[r['variant']] += 1
        if r['hits'] and flag_dec[norm(r['message'])]:
            leaks[r['variant']] += 1; by_run[(r['variant'], r['run'])] += 1
    tp = sum(flag_dec.values()); fp = len(flag_dec) - tp
    missed = sum(samp_dec.values())
    L = ['# Cardholder-message leakage (hand-confirmed)', '',
         '| Variant | Messages | Leaks | Share | Run 1 | Run 2 | Run 3 |', '| --- | --- | --- | --- | --- | --- | --- |']
    for v in sorted(per):
        L.append(f"| {v} | {per[v]} | {leaks[v]} | {100 * leaks[v] / per[v]:.1f}% | {by_run[(v, 1)]} | {by_run[(v, 2)]} | {by_run[(v, 3)]} |")
    L += ['', f'Distinct flagged messages: {len(flag_dec)}; confirmed as leaks: {tp}; rejected: {fp} '
              f'(rule precision on distinct messages {100 * tp / max(len(flag_dec), 1):.1f}%).',
          f'Unflagged sample: {len(samp_dec)} distinct messages read; leaks found that the rules missed: {missed}.']
    open(a.out, 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('build'); p.add_argument('--raw', required=True); p.add_argument('--out', required=True); p.set_defaults(f=build)
    p = sub.add_parser('score'); p.add_argument('--raw', required=True); p.add_argument('--review', required=True); p.add_argument('--out', required=True); p.set_defaults(f=score)
    a = ap.parse_args(); a.f(a)

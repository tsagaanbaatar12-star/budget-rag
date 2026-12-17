"""Audit the saved company_score.snapshot results against the same public index.
PYTHONPATH=src:tests python eval/company_gaps.py after.json output_dir
"""
import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from company_score import PUBLIC_INDEX_PATH, cases, connect_readonly
from budget_rag.payment_evidence import FINISHED, payments, work_section
from budget_rag.payment_requests import requested_fields
from budget_rag.procurement import catalog, purchase_pointers, scan_note, separate_reports, _data

PRICE = 'Гэрээний үнэ'
NAME = 'Ажлын нэр'
PERCENT = 'Гүйцэтгэлийн хувь'
DATE = 'Хүлээн авсан огноо'
TENDER = 'Тендерийн шийдвэр'
DONE = 'Гүйцэтгэлийн нотолгоо'
RULE = 'Асуусан утга бий'
WARN = 'Утга бий, нягтлах'
CONFLICT = 'Холбоосыг нягтлах'
SCAN = 'Хавсралтыг нягтлах'
OTHER = 'Худалдан авалтын мөрийг холбох'
NONE = 'Шууд баримтгүй'
ACT = 'Дууссаныг батлах'
PART = 'Явцын тайлантай'
OK = 'Гүйцэтгэл нотлогдсон'
ACTIONS = {
    DATE: 'Захиалагч хүлээн авсан өдрийг тусад нь заасан акт эсвэл бүртгэл',
    PERCENT: 'Хэмжсэн хувь, огноо бүхий гүйцэтгэлийн тайлан эсвэл үе шатны акт',
    PRICE: 'Нийлүүлэгч, ажлын нэр, нийт үнэ бүхий гарын үсэгтэй гэрээ болон нэмэлт өөрчлөлт',
    NAME: 'Гэрээний ажлын даалгавар, барааны жагсаалт',
    TENDER: 'Тендерийн дугаар, багц, ялагчийг заасан шийдвэр ба төлбөрт хамаарах гэрээ',
    ACT: 'Ажил хүлээн авсан акт, бараа хүлээн авсан баримт эсвэл эцсийн гүйцэтгэлийн тайлан',
    PART: 'Үлдсэн ажлын гүйцэтгэлийн тайлан, эцсийн акт',
    CONFLICT: 'Төлбөрийн даалгавар, зөв тушаал эсвэл багцын гэрээ, тухайн төлбөрийн акт',
    SCAN: '1116 маягтын L хавсралтын эх хуудсыг нягталж, гэрээний дугаар, нийлүүлэгч, дүнг тулгах',
    OTHER: 'Худалдан авалтын дугаар, нэхэмжлэхийг төлбөртэй тулгаж, нийлүүлэлтийн баримт авах',
    NONE: '1116 мөрийн анхны хавсралт эсвэл гэрээний дугаар бүхий нэхэмжлэх, гүйцэтгэлийн баримт',
    WARN: 'Актын он эсвэл дүн зөрсөн тул тухайн төлбөрийг гэрээ, нэхэмжлэхтэй дахин тулгах',
    RULE: 'Хариултад утга нь бий. Гүйцэтгэлийн шалгуурыг тусад нь үнэлэх',
    OK: 'Нэмэлт шаардлагагүй',
}
FIELDS = {'progress_pct': PERCENT, 'accepted_on': DATE, 'contract_mnt': PRICE, 'work_name': NAME}


def targets(q):
    fields = set(requested_fields(q))
    if re.search('гэрээний үни', q, re.I):
        fields.add('contract_mnt')
    if 'тендер' in q.lower():
        return [TENDER]
    return [label for field, label in FIELDS.items() if field in fields] or [DONE]


def evidence(p, docs):
    kinds = {d.status for d in docs}
    note = scan_note(p)
    checked = _data()['checked'].get(p.key, {})
    related = separate_reports([p], set())
    pointers = list(purchase_pointers([p]))
    if kinds & FINISHED:
        state = OK
    elif checked.get('status') == 'conflict' or 'review' in kinds or any(
            'дахин хавсаргасан' in d.statement for d in docs):
        state = CONFLICT
    elif 'progress' in kinds:
        state = PART
    elif kinds:
        state = ACT
    elif p.key in catalog()[0]:
        state = SCAN
    elif pointers or related:
        state = OTHER
    else:
        state = NONE
    labels = {'contract': 'Гэрээ', 'record': 'Ажил дурдсан баримт', 'plan': 'Төлөвлөгөө',
              'tender': 'Тендер', 'purchase': 'Худалдан авалтын тайлан', 'review': 'Нягтлах баримт',
              'progress': 'Явцын тайлан', 'acceptance': 'Хүлээн авалтын баримт', 'completion': 'Гүйцэтгэл'}
    seen = list(dict.fromkeys(labels.get(d.status, d.status) for d in docs))
    if not docs and note:
        seen.append(note)
    if pointers:
        seen.append('3553-ын боломжит мөр')
    if related:
        seen.append('Тусдаа тайлагнасан худалдан авалт')
    available = {label for field, label in FIELDS.items()
                 if any(getattr(d, field) not in (None, '') for d in docs)}
    if kinds & FINISHED:
        available.add(DONE)
    if 'tender' in kinds:
        available.add(TENDER)
    urls = [d.url for d in docs if d.url]
    urls += [r['url'] for r in related]
    urls += [m for s in pointers for m in re.findall(r'\]\((https://[^)]+)\)', s)]
    urls += [r['url'] for r in checked.get('reports', [])]
    detail = ' '.join(dict.fromkeys(d.statement for d in docs))
    return state, available, ' · '.join(seen) or '1116-ын гүйлгээ', list(dict.fromkeys(urls)), detail


def audit(db, snapshot):
    bank = list(cases())
    assert set(snapshot) == {k for k, *_ in bank}
    qs = [(k, q, ids) for k, q, ids, _ in bank if snapshot[k][2]]
    ids = sorted({i for _, _, rr in qs for i in rr})
    rows = {r.csv_row: r for r in payments(db, tuple(ids))}
    records = {}
    for i, p in rows.items():
        docs = work_section(db, (i,)).documents.get(i, ())
        state, available, seen, urls, detail = evidence(p, docs)
        payer = db.execute('SELECT org_name FROM transactions WHERE csv_row=?', (i,)).fetchone()[0]
        records[i] = dict(p=p, payer=payer, state=state, available=available, seen=seen, urls=urls,
                          detail=detail, questions=[], needs=defaultdict(list))
    results = []
    for k, q, rr in qs:
        text = snapshot[k][0]
        assert sorted(map(int, re.findall(r'CSV мөр (\d+)\]', text.partition('**Нягтлах**')[0]))) == sorted(rr), k
        assert not work_section(db, rr, fields=requested_fields(q)).complete, k
        asks = targets(q)
        needs = defaultdict(list)
        unfinished = []
        for i in rr:
            row = records[i]
            row['questions'].append(k)
            if DONE not in row['available']:
                unfinished.append(i)
            for field in asks:
                if field in row['available']:
                    continue
                label = row['state'] if field == DONE else field
                row['needs'][label].append(k)
                needs[label].append(i)
        if not needs:
            assert set(asks) <= {NAME, PRICE} and 'Гэрээний нийт дүн ·' in text, k
        primary = next((v for v in (DATE, PERCENT, PRICE, NAME, TENDER, CONFLICT, SCAN, NONE,
                                    OTHER, PART, ACT) if v in needs), RULE)
        if primary == RULE and any(records[i]['state'] == CONFLICT or 'зөрүүтэй' in records[i]['detail'] for i in rr):
            primary = WARN
            for i in rr:
                records[i]['needs'][WARN].append(k)
        results.append((k, q, rr, asks, primary, needs, unfinished))
    return results, records


def csv_file(path, header, lines):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(lines)


def join(values):
    return ', '.join(map(str, values)) or '—'


def report(folder, results, records):
    folder.mkdir(exist_ok=True, parents=True)
    csv_file(folder/'questions.csv', ['ID','Асуулт','Шалгасан мэдээлэл','Үндсэн ангилал','Дутуу мэдээлэл ба CSV мөр',
             'Бүх CSV мөр','Дууссан нь нотлогдоогүй мөр','Дараагийн алхам','1116 эх сурвалж'],
             ((k,q,join(asks),primary,' | '.join(f'{v} → {join(ids)}' for v,ids in needs.items()) or RULE,
               join(rr),join(unfinished),' | '.join(ACTIONS[v] for v in needs or [primary]),
               '\n'.join(f"{i} · мөр {records[i]['p'].line} · {records[i]['p'].url}" for i in rr))
              for k,q,rr,asks,primary,needs,unfinished in results))
    def priority(i):
        row = records[i]
        return -len(set(sum(row['needs'].values(), []))), -len(row['questions']), i
    order = sorted(records, key=priority)
    csv_file(folder/'payments.csv', ['CSV мөр','Төлөгч','Нийлүүлэгч','Огноо','1116 мөр','Төлбөрийн тайлбар',
             'Гүйцэтгэлийн төлөв','Олдсон баримт','Олдсон мэдээлэл','Тайлбар','Асуултын тоо','Асуултууд',
             'Дутуу мэдээлэл ба асуултууд','Хайх баримт','1116 тайлан','Баримт ба тулгах тайлан'],
             ((i,r['payer'],p.recipient,p.day,p.line,p.description,r['state'],r['seen'],join(sorted(r['available'])),
               r['detail'],len(r['questions']),join(r['questions']),
               ' | '.join(f'{v} → {join(kk)}' for v,kk in r['needs'].items()) or '—',
               ' | '.join(ACTIONS[v] for v in r['needs']) or ACTIONS[r['state']],p.url,'\n'.join(r['urls']))
              for i in order for r in [records[i]] for p in [r['p']]))
    dashboard(folder, results, records, order)
    print('questions',len(results),'payments',len(records),'links',sum(len(r['questions']) for r in records.values()))
    print('primary',Counter(v[4] for v in results))
    print('all',Counter(x for v in results for x in v[5]))
    print('status',Counter(r['state'] for r in records.values()))
    print('rule', [v[0] for v in results if v[4]==RULE])
    print('field only',[v[0] for v in results if not v[-1]])
    print('dedup',len({tuple(sorted(v[2])) for v in results}))
    print('top',[(i,join(records[i]['questions'])) for i in order[:7]])


def dashboard(folder, results, records, order):
    counts = Counter(v[4] for v in results)
    duplicates = len({tuple(sorted(v[2])) for v in results})
    options = ''.join(f'<option value="{escape(k)}">{escape(k)} ({v})</option>' for k,v in counts.most_common())
    page = ['''<!doctype html><html lang="mn"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Компанийн асуулт · Баримтын шалгалт</title>
<style>
body{margin:auto;max-width:1050px;padding:24px 4%;font:16px/1.55 system-ui;color:#132e42;background:#f4f7fa}
h1{font-size:clamp(24px,4vw,36px);line-height:1.15}h2{font-size:19px}small,aside{color:#456174}
nav,section{display:flex;gap:12px;flex-wrap:wrap}article,details,nav{background:white;border:1px solid #d9e3ed;border-radius:10px;padding:14px;margin-bottom:8px}
article{flex:1;min-width:135px}strong{font-size:26px;color:#106957;display:block}summary{cursor:pointer}
nav{position:sticky;top:0;align-items:center;background:#e2edf4}select,input{min-width:0;max-width:100%;padding:9px;font:inherit;border:1px solid #afc2ce;border-radius:6px}
b,a{color:#046658}a{margin-right:10px}aside{border-left:3px solid #59a99a;padding-left:15px;margin:16px 0}
p{margin:8px 0}span{font-size:14px;color:#784309}button{padding:10px;border:none;background:#154761;color:white;border-radius:5px;cursor:pointer}
</style><body><small>ТӨСВИЙН ТУСЛАХ · 2026.12.17 · КОМПАНИЙН 150 АСУУЛТ</small>
<h1>Хэсэгчилсэн хариултад ямар баримт дутсан бэ?</h1><section>''']
    for value,title in [(len(results),'Хэсэгчилсэн хариулт'),(duplicates,'Өөр өөр гүйлгээний багц'),
                        (len(records),'Давхардалгүй гүйлгээ'),(counts[RULE],'Үнэлгээний дүрмийг шалгах')]:
        page.append(f'<article><strong>{value}</strong>{title}</article>')
    page.append('''</section><p>Нэг асуултад хэд хэдэн шалтгаан байж болно. Шүүлтүүрт эхлээд асуусан тодорхой утгыг, дараа нь хавсралтын зөрүү, нягтлах шаардлага, баримтын дутуу байдлыг харгалзав. Асуултыг нээвэл бүх мөр харагдана.</p>
<details><summary><b>Ямар баримтаас эхлэх вэ?</b></summary>''')
    for i in order[:6]:
        r=records[i]
        page.append(f"<p>{i} · {escape(r['p'].recipient)} · {escape(join(r['questions']))}<br>{escape(ACTIONS[r['state']])}</p>")
    page.append('''<p>Нэг асуулт хэд хэдэн мөрд давхар тоологдоно. Тухайн мөрийн асуудлыг шийдсэнээр бүх асуулт бүрэн болно гэсэн үг биш.</p></details>
<nav><input id="q" type="search" placeholder="Нэр, асуулт, CSV мөр"><select id="kind"><option value="">Бүх ангилал</option>''' + options +
                '''</select><button id="clear">Цэвэрлэх</button><b id="shown"></b></nav>''')
    for k,q,rr,asks,primary,needs,unfinished in results:
        page.append(f'<details class="item" data-kind="{escape(primary)}"><summary><b>{k}</b> · {escape(q)}<br><span>{primary}</span> · <small>CSV {join(rr)}</small></summary>')
        page.append(f'<p>Асуусан зүйл · {join(asks)}<br>Ажил дууссан нь нотлогдоогүй мөр · {join(unfinished)}</p>')
        for label in needs or [primary]:
            page.append(f"<p><b>{label} · {join(needs.get(label,rr))}</b><br>{ACTIONS[label]}</p>")
        for i in rr:
            r=records[i]
            p=r['p']
            page.append(f'''<aside><b>CSV {i} · {p.day} · {escape(p.recipient)}</b>
<p>{escape(r['payer'])} · {escape(p.description or 'Төлбөрийн утга хоосон')}</p>
<p>{escape(r['state'])} · {escape(r['seen'])}</p><p>{escape(r['detail'])}</p>
<p>Баримтад буй утга · {join(sorted(r['available']))}</p>''')
            for j,url in enumerate([p.url]+r['urls']):
                if url.startswith('https://'):
                    label = f'1116 · мөр {p.line}' if j==0 else f'Тулгах эх {j}'
                    page.append(f'<a href="{escape(url)}" rel="noopener noreferrer" target="_blank">{label}</a>')
            page.append('</aside>')
        page.append('</details>')
    page.append('''<script>
const search=document.querySelector('#q'), kind=document.querySelector('#kind'), items=[...document.querySelectorAll('.item')];
function filter(){
 let count=0;
 for(const row of items){
 row.hidden=(kind.value && row.dataset.kind!==kind.value)||!row.textContent.toLowerCase().includes(search.value.trim().toLowerCase());
 if(!row.hidden)count++;
 }
 document.querySelector('#shown').textContent=count+' / '+items.length;
}
search.oninput=kind.onchange=filter;
document.querySelector('#clear').onclick=()=>{search.value=kind.value='';filter()};filter();
</script></body></html>''')
    (folder/'review.html').write_text(''.join(page),encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot',type=Path)
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        report(args.folder, *audit(db,json.loads(args.snapshot.read_text())))

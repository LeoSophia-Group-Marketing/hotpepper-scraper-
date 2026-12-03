#!/usr/bin/env python3
"""Meta広告の費用(日本時間換算)とGA CV(重複除外)を、キャンペーン・広告単位で集計する。

入力:
  --fa  Supermetrics FA の data_query 結果JSON (compress=false)。
        fields = date, hourly_stats_aggregated_by_advertiser_time_zone, adcampaign_id,
                 adcampaign_name, ad_name, ad_id, cost, link_clicks
        日付範囲 = 対象JST日の前日〜当日 (太平洋時間)。
  --ga  Supermetrics GAWA の data_query 結果JSON (compress=false)。
        fields = date, pageLocation, pageReferrer, sessionSource, sessionCampaignName,
                 sessionManualAdContent, eventCount / filter eventName == reservation_complete
        日付範囲 = 対象日を含む8日以内 (重複IDの初出日判定のため前7日も含める)。
  --day 対象日 (JST, YYYY-MM-DD)
  --offset 太平洋時間→日本時間の時差 (夏時間16, 標準時17)
出力: JSON (stdout)

ルール (CLAUDE.md):
  - 予約IDは最初に出た日だけ数える / 6桁以下は除外 / その日の中央値の97%未満は除外
  - Meta経由 = sessionSource が meta/ig/fb/facebook。utm_campaign の ad_id、なければ utm_content で広告に紐づけ
  - パーソナル = pageReferrer に itemCode=I0616 / schedule/76〜79 / three-d-secure (カード決済の本人認証)
  - 合計行のCV = 自社アカウントの広告経由の予約 (パーソナル予約はパーソナル合計、グループ予約はグループ合計)。
    グループ広告から入ったパーソナル予約もパーソナル合計に入れる
"""
import argparse, json, re, statistics
from collections import defaultdict
from datetime import date, timedelta

def load(p):
    d = json.load(open(p))
    rows = d['data']['data'] if isinstance(d.get('data'), dict) else d['data']
    return rows[1:]  # 先頭はヘッダ

def fa_spend(rows, day, offset):
    """JST日 day の費用を広告単位で返す。PT日 day-1 の (24-offset)時以降 + PT日 day の (24-offset)時より前。"""
    d = date.fromisoformat(day); prev = (d - timedelta(days=1)).isoformat()
    cut = 24 - offset
    out = {}
    for r in rows:
        dt, h, cid, cname, aname, aid, cost, clicks = r[:8]
        hh = int(str(h)[:2])
        if (dt == prev and hh >= cut) or (dt == day and hh < cut):
            k = (cid, aid)
            o = out.setdefault(k, {'campaign_id': cid, 'campaign': cname, 'ad_id': aid, 'ad': aname, 'cost': 0.0, 'clicks': 0.0})
            o['cost'] += float(cost or 0); o['clicks'] += float(clicks or 0)
    return out

def ga_cv(rows, day):
    first = {}; recs = []
    for r in sorted(rows, key=lambda x: x[0]):
        dt, loc, ref, src, camp, cont = r[:6]
        m = re.search(r'reservationId=(\d+)', loc or '')
        if not m: continue
        rid = m.group(1)
        if len(rid) <= 6 or rid in first: continue
        first[rid] = dt; recs.append((dt, int(rid), ref or '', src or '', camp or '', cont or ''))
    ids = [r[1] for r in recs if r[0] == day]
    if not ids: return [], 0
    med = statistics.median(ids)
    cvs = []
    for dt, rid, ref, src, camp, cont in recs:
        if dt != day or rid < 0.97 * med: continue
        # パーソナル体験: 商品コード I0616 / パーソナル店のスタジオID 76〜79 / カード決済の3Dセキュア経由
        personal = ('I0616' in ref) or bool(re.search(r'/schedule/(7[6-9])/', ref)) or ('three-d-secure' in ref)
        meta = src.lower() in ('meta', 'ig', 'fb', 'facebook')
        ad = cid = None
        m = re.search(r'campaign_id_(\d+).*ad_id_(\d+)', camp)
        if m: cid, ad = m.group(1), m.group(2)
        elif re.fullmatch(r'\d{15,}', cont): ad = cont
        cvs.append({'rid': rid, 'meta': meta, 'personal': personal, 'campaign_id': cid, 'ad_id': ad,
                    'source': src, 'utm_campaign': camp, 'utm_content': cont})
    return cvs, len(ids)

STORE = {'namba': 'なんば', 'meguro': '目黒', 'shinjuku': '新宿', 'yokohama': '横浜'}

def personal_key(c, spend):
    """パーソナル広告の別形式UTM (utm_campaign=店舗名, utm_content=P番号など) を広告に寄せる。"""
    store = STORE.get(c['utm_campaign'].lower())
    m = re.search(r'p(\d+)', c['utm_content'].lower())
    cands = [k for k, o in spend.items() if 'パーソナル' in o['campaign']]
    if store:
        sc = [k for k in cands if store in spend[k]['campaign']] or [k for k in cands if store in spend[k]['ad']]
        cands = sc or cands
    if m:
        pc = [k for k in cands if re.search(r'(^|_)P%s_' % m.group(1), spend[k]['ad'])]
        if store: pc = [k for k in pc if store in spend[k]['ad'] or store in spend[k]['campaign']] or pc
        if pc: return max(pc, key=lambda k: spend[k]['cost'])
    return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fa', required=True, nargs='+'); ap.add_argument('--ga', required=True, nargs='+')
    ap.add_argument('--day', required=True, nargs='+'); ap.add_argument('--offset', type=int, default=17)
    ap.add_argument('--rows', help='ダッシュボード用の行JSONを書き出す/追記するファイル')
    a = ap.parse_args()
    fa_rows = [r for f in a.fa for r in load(f)]
    ga_rows = [r for f in a.ga for r in load(f)]
    allrows = []
    for day in a.day:
        res = one_day(fa_rows, ga_rows, day, a.offset)
        allrows += to_rows(res)
        if not a.rows: print(json.dumps(res, ensure_ascii=False, indent=1))
    if a.rows:
        import os
        old = json.load(open(a.rows))['rows'] if os.path.exists(a.rows) else []
        days = set(a.day)
        merged = [r for r in old if r['day'] not in days] + allrows
        merged.sort(key=lambda r: (r['day'], r['level'], r['kind'], r['campaign'], -r['cost']))
        meta = [{'label': 'meta_gacv.py', 'value': open(__file__).read(), 'type': 'code', 'lang': 'python'},
                {'label': 'Input', 'value': 'Supermetrics: FA act_315332727138516 (時間別費用) / GA4 342354930 (reservation_complete)'}]
        json.dump({'rows': merged, 'meta': meta}, open(a.rows, 'w'), ensure_ascii=False)
        print('rows', len(merged), 'days', sorted({r['day'] for r in merged}))

def kind_of(name):
    return 'パーソナル' if 'パーソナル' in name else ('グループ' if 'グループ' in name else 'その他')

def to_rows(res):
    out = []
    day = res['day']
    for o in res['ads']:
        if o['cost'] <= 0 and o['cv_group'] + o['cv_personal'] == 0: continue
        out.append(row(day, 'ad', o))
    for c in res['campaigns']:
        if c['cost'] <= 0 and c['cv_group'] + c['cv_personal'] == 0: continue
        out.append(row(day, 'campaign', c))
    tot = {k: {'campaign_id': k, 'campaign': k + '合計', 'cost': 0, 'clicks': 0, 'cv_group': 0, 'cv_personal': 0} for k in ('グループ', 'パーソナル')}
    for c in res['campaigns']:
        k = kind_of(c['campaign'])
        if k not in tot: continue
        for f in ('cost', 'clicks'): tot[k][f] += c[f]
    allc = res['campaigns']
    # 広告に紐づかない予約は、自社パーソナル広告の別形式UTM (キャンペーンIDなし) のものだけ合計に入れる。
    # キャンペーンID付きで紐づかないものは他社運用アカウント (SY_) などの可能性があるので入れない。
    n_personal = sum(c['cv_personal'] for c in allc) + sum(1 for u in res['meta_cv_unmatched'] if u['personal'] and not u['campaign_id'])
    n_group = sum(c['cv_group'] for c in allc)
    tot['パーソナル']['cv_personal'] = n_personal; tot['パーソナル']['cv_group'] = 0
    tot['グループ']['cv_group'] = n_group; tot['グループ']['cv_personal'] = 0
    for t in tot.values():
        if t['cost'] > 0 or t['cv_group'] + t['cv_personal'] > 0: out.append(row(day, 'total', t))
    return out

def row(day, level, o):
    k = kind_of(o['campaign'])
    cv = o['cv_personal'] if k == 'パーソナル' else o['cv_group']
    return {'day': day, 'level': level, 'kind': k, 'campaign_id': o['campaign_id'], 'campaign': o['campaign'],
            'ad_id': o.get('ad_id', ''), 'ad': o.get('ad', ''), 'cost': int(o['cost']), 'clicks': int(o['clicks']),
            'cv': cv, 'cv_group': o['cv_group'], 'cv_personal': o['cv_personal'],
            'cpa': round(o['cost'] / cv) if cv else None}

def one_day(fa_rows, ga_rows, day, offset):
    spend = fa_spend(fa_rows, day, offset)
    cvs, site_total = ga_cv(ga_rows, day)
    # その日に費用のない広告でもCVが付いたら行を作る (前日以前のクリック由来など)
    names = {r[5]: (r[2], r[3], r[4]) for r in fa_rows}
    for c in cvs:
        if c['meta'] and c['ad_id'] and not any(k[1] == c['ad_id'] for k in spend) and c['ad_id'] in names:
            cid, cname, aname = names[c['ad_id']]
            spend[(cid, c['ad_id'])] = {'campaign_id': cid, 'campaign': cname, 'ad_id': c['ad_id'], 'ad': aname, 'cost': 0.0, 'clicks': 0.0}
    ad_cv = defaultdict(lambda: {'group': 0, 'personal': 0})
    unmatched = []
    ad_to_key = {k[1]: k for k in spend}
    for c in cvs:
        if not c['meta']: continue
        key = ad_to_key.get(c['ad_id']) or personal_key(c, spend)
        if key: ad_cv[key]['personal' if c['personal'] else 'group'] += 1
        else: unmatched.append(c)
    ads = []
    for k, o in spend.items():
        o = dict(o); o['cost'] = round(o['cost']); o['clicks'] = int(o['clicks'])
        o['cv_group'] = ad_cv[k]['group']; o['cv_personal'] = ad_cv[k]['personal']
        ads.append(o)
    ads.sort(key=lambda x: (x['campaign'], -x['cost']))
    camps = {}
    for o in ads:
        c = camps.setdefault(o['campaign_id'], {'campaign_id': o['campaign_id'], 'campaign': o['campaign'], 'cost': 0, 'clicks': 0, 'cv_group': 0, 'cv_personal': 0})
        for f in ('cost', 'clicks', 'cv_group', 'cv_personal'): c[f] += o[f]
    return {'day': day, 'site_reservations': site_total, 'campaigns': list(camps.values()),
            'ads': ads, 'meta_cv_unmatched': unmatched}

if __name__ == '__main__':
    main()

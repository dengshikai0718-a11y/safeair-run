#!/usr/bin/env python3
"""
階段 A+／A++：測站加密評估的探測腳本（只輸出摘要；不需要金鑰；不寫入任何資料檔）。

1. 國網中心資料集平台 moenviot：用 CKAN API 列出資源與實際 API 端點。
2. 民生公共物聯網 STA 主機：SSL 憑證效期、CORS 標頭；若資料查詢成功，評估（階段 A++）：
   1 回應格式與 PM2.5 欄位、2 範圍框內數量與分布、3 新鮮度與更新間隔、4 0 值／負值／> 500／離群比例、
   5 與 1.5 km 內環境部國家測站的同時段差異（國家測站取自本專案 Pages 的 data/pm25.json，不需金鑰）、
   6 台北市界內格點到最近測站的距離分布（只有國家測站 vs 加入清洗後感測器），並模擬建議的清洗規則。
憑證過期時只讀取憑證效期做診斷，不會在未驗證的連線上抓資料。

--watch 模式（每週排程用）：只檢查 sta.colife.org.tw 的憑證與端點能否通過驗證連線。
不可連線 → 正常結束（exit 0）；變成可連線 → 以 exit 1 結束，讓 GitHub Actions 顯示紅色叉叉並寄通知信。
"""
import json
import math
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

UA = 'SafeAirRun-stations-probe/1.0 (GitHub Actions; manual)'
TPE = timezone(timedelta(hours=8))
BBOX = dict(min_lng=121.45, max_lng=121.67, min_lat=24.96, max_lat=25.21)
BBOX_EXT = dict(min_lng=121.35, max_lng=121.77, min_lat=24.87, max_lat=25.30)
OUT = []


def emit(s=''):
    OUT.append(str(s))
    print(s, flush=True)


def get(url, headers=None, timeout=40):
    h = {'User-Agent': UA, 'Accept': 'application/json'}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers.items()), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), e.read()


def hdr(headers, name):
    return next((v for k, v in headers.items() if k.lower() == name.lower()), None)


def cert_info(host):
    """讀取憑證效期（只做診斷；不傳送任何請求）"""
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, 443), timeout=15) as s, ctx.wrap_socket(s, server_hostname=host) as ss:
            pem = ssl.DER_cert_to_PEM_cert(ss.getpeercert(True))
        out = subprocess.run(['openssl', 'x509', '-noout', '-subject', '-issuer', '-dates', '-ext', 'subjectAltName'],
                             input=pem, capture_output=True, text=True).stdout
        return out.strip()
    except Exception as e:  # noqa: BLE001
        return f'無法取得憑證：{type(e).__name__}: {e}'


def verified_get(url, headers=None):
    """通過憑證驗證才回傳；失敗回傳 (None, 原因)"""
    try:
        s, h, b = get(url, headers)
        return s, h, b
    except Exception as e:  # noqa: BLE001
        reason = getattr(e, 'reason', e)
        return None, None, f'{type(e).__name__}: {reason}'


def in_box(lat, lng, b):
    return b['min_lat'] <= lat <= b['max_lat'] and b['min_lng'] <= lng <= b['max_lng']


# ---------------------------------------------------------------- 1. moenviot 資料集
def probe_dataset():
    emit('## 1. 國網中心資料集平台 moenviot')
    seen = []
    for base in ('https://scidm.nchc.org.tw', 'https://ark.nchc.org.tw'):
        url = f'{base}/api/3/action/package_show?id=moenviot'
        s, h, b = verified_get(url)
        emit(f'- `{url}` → {s if s else "失敗"}' + ('' if s else f'：{b}'))
        if s != 200:
            continue
        try:
            r = json.loads(b.decode('utf-8'))['result']
        except Exception as e:  # noqa: BLE001
            emit(f'  - 回應不是預期的 CKAN JSON：{e}')
            continue
        emit(f'- 標題：{r.get("title")}；最後更新：{r.get("metadata_modified")}；授權：{r.get("license_title")}')
        emit(f'- 說明：{(r.get("notes") or "").strip()[:500]}')
        for x in r.get('resources', []):
            emit(f'  - **{x.get("name")}**｜格式 {x.get("format")}｜更新 {x.get("last_modified") or x.get("created")}')
            emit(f'    - 網址：`{x.get("url")}`')
            if x.get('description'):
                emit(f'    - 說明：{x["description"].strip()[:300]}')
            seen.append(x.get('url') or '')
        break
    return seen


# ---------------------------------------------------------------- 2. STA
def candidates(resource_urls):
    hosts = ['https://sta.colife.org.tw', 'https://sta.ci.taiwan.gov.tw']
    paths = ['/STA_AirQuality_EPAIoT/v1.0', '/STA_AirQuality_v2/v1.0']
    c = [h + p for h in hosts for p in paths]
    for u in resource_urls:  # 資料集頁面列出的端點優先
        m = re.match(r'(https?://[^?#]*?/v\d+(?:\.\d+)?)(?:/|$)', u or '')
        if m and m.group(1) not in c:
            c.insert(0, m.group(1))
    return c


def probe_sta(resource_urls):
    emit()
    emit('## 2. 民生公共物聯網 STA（微型感測器）')
    hosts = []
    for base in candidates(resource_urls):
        host = urllib.parse.urlparse(base).hostname
        if host not in hosts:
            hosts.append(host)
    for host in hosts:
        emit(f'### 憑證：{host}')
        emit('```')
        emit(cert_info(host))
        emit('```')
    good = None
    for base in candidates(resource_urls):
        emit(f'### 端點：`{base}`')
        s, h, b = verified_get(base, {'Origin': 'https://dengshikai0718-a11y.github.io'})
        if s is None:
            emit(f'- ❌ 連線失敗（含憑證驗證）：{b}')
            continue
        emit(f'- HTTP {s}；`Access-Control-Allow-Origin`：`{hdr(h, "Access-Control-Allow-Origin")}`；Content-Type：`{hdr(h, "Content-Type")}`')
        emit(f'- 回應開頭：`{b[:300].decode("utf-8", "replace")}`')
        if s == 200 and good is None:
            good = base
    if not good:
        emit()
        emit('> 沒有可通過憑證驗證的 STA 端點，略過資料統計。')
        return
    ok = False
    for base in [good] + [c for c in candidates(resource_urls) if c != good and 'colife' in c]:
        if stats(base):
            ok = True
            break
    if not ok:
        emit()
        emit('> 所有端點都無法取得感測器資料。')


def parse_time(s):
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except ValueError:
        return None


def loc_of(thing):
    for lo in (thing or {}).get('Locations', []) or []:
        loc = lo.get('location') or {}
        co = loc.get('coordinates') or (loc.get('geometry') or {}).get('coordinates')
        if isinstance(co, list) and len(co) >= 2 and all(isinstance(x, (int, float)) for x in co[:2]):
            return co[1], co[0]
    return None


PAGES_PM25 = 'https://dengshikai0718-a11y.github.io/safeair-run/data/pm25.json'  # 環境部國家測站（本專案 Actions 已整理好的公開檔，不需金鑰）
DISTRICTS = [('中正區', 25.0324, 121.5198), ('大同區', 25.0633, 121.5130), ('中山區', 25.0685, 121.5330), ('松山區', 25.0577, 121.5577),
             ('大安區', 25.0267, 121.5435), ('萬華區', 25.0340, 121.4990), ('信義區', 25.0300, 121.5700), ('士林區', 25.1130, 121.5350),
             ('北投區', 25.1450, 121.5100), ('內湖區', 25.0830, 121.5900), ('南港區', 25.0450, 121.6200), ('文山區', 24.9890, 121.5650)]
KEYWORDS = ['工業', '工業區', '科技園區', '園區', '交通', '道路', '路口', '路', '街', '國小', '國中', '學校', '公園', '廠']


def hav(a, b, c, d):
    r = math.pi / 180
    x = math.sin((c - a) * r / 2) ** 2 + math.cos(a * r) * math.cos(c * r) * math.sin((d - b) * r / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(x))


def q(base, path, params, retries=3):
    """STA 查詢；500／逾時重試 3 次。回傳 (dict|None, 說明)"""
    url = f'{base}/{path}?' + urllib.parse.urlencode(params, quote_via=urllib.parse.quote, safe="$(),;=':/")
    last = ''
    for n in range(1, retries + 1):
        s, h, b = verified_get(url)
        if s == 200:
            try:
                return json.loads(b.decode('utf-8')), url
            except Exception as e:  # noqa: BLE001
                last = f'JSON 解析失敗：{e}'
        else:
            last = f'HTTP {s}：{(b if isinstance(b, str) else b.decode("utf-8", "replace"))[:200]}'
        if n < retries:
            time.sleep(5 * n)
    return None, f'{url} → {last}'


def outline():
    html = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'index.html'), encoding='utf-8').read()
    blk = re.search(r'const TAIPEI_OUTLINE = \[(.*?)\];', html, re.S).group(1)
    return [(float(a), float(b)) for a, b in re.findall(r'\[([\d.]+),\s*([\d.]+)\]', blk)]


def pip(lat, lng, poly):
    inside, j = False, len(poly) - 1
    for i in range(len(poly)):
        (yi, xi), (yj, xj) = poly[i], poly[j]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def pct(lst, p):
    return lst[min(len(lst) - 1, int(len(lst) * p))] if lst else None


def national():
    """環境部國家測站（同時段比對與距離基準）"""
    try:
        s, h, b = get(f'{PAGES_PM25}?t={int(time.time())}')
        d = json.loads(b.decode('utf-8'))
        now = datetime.now(timezone.utc)
        def fresh(x):
            t = parse_time(x.get('time'))
            return t is not None and (now - (t if t.tzinfo else t.replace(tzinfo=TPE))).total_seconds() <= 180 * 60
        st = [x for x in d.get('stations', []) if isinstance(x.get('lat'), (int, float)) and in_box(x['lat'], x['lng'], BBOX_EXT) and fresh(x)]
        return st, d.get('publishTime') or d.get('fetchedAt')
    except Exception as e:  # noqa: BLE001
        emit(f'- 無法讀取環境部測站（{PAGES_PM25}）：{type(e).__name__}: {e}')
        return [], None


def stats(base):
    emit()
    emit(f'### 資料查詢測試（`{base}`）')
    d, info = q(base, 'Things', {'$top': '1'})
    if d is None:
        emit(f'- ❌ 服務首頁可連線，但資料查詢失敗（重試 3 次）：`{info}`')
        emit('- 結論：目前**無法取得任何感測器資料**，第 1–6 項無法評估。')
        return False
    emit('- ✅ 資料查詢成功')
    # ---- 1. 回應格式與 PM2.5 欄位
    d, info = q(base, 'Datastreams', {'$top': '2', '$expand': 'Thing/Locations,ObservedProperty,Observations($top=1;$orderby=phenomenonTime desc)'})
    if d:
        emit('#### 1. 回應格式（Datastreams 取樣 2 筆，截斷）')
        emit('```json')
        emit(json.dumps(d, ensure_ascii=False)[:2500])
        emit('```')
    props, info2 = q(base, 'ObservedProperties', {'$top': '50', '$select': 'name,description'})
    if props:
        emit('- ObservedProperties：' + '、'.join(sorted({str(x.get('name')) for x in props.get('value', [])})))
    # ---- 2. 範圍框內的 PM2.5 感測器（先試地理篩選，失敗改用名稱篩選並在本機過濾）
    ex = 'Thing/Locations,Observations($top=1;$orderby=phenomenonTime desc)'
    b = BBOX_EXT
    poly = f"POLYGON(({b['min_lng']} {b['min_lat']},{b['max_lng']} {b['min_lat']},{b['max_lng']} {b['max_lat']},{b['min_lng']} {b['max_lat']},{b['min_lng']} {b['min_lat']}))"
    tries = [
        ('地理篩選', {'$top': '1000', '$expand': ex,
                     '$filter': f"substringof('PM2.5',name) and st_within(Thing/Locations/location, geography'{poly}')"}),
        ('名稱篩選（全國，本機過濾）', {'$top': '1000', '$expand': ex, '$filter': "substringof('PM2.5',name)"}),
    ]
    rows, used = [], None
    for label, params in tries:
        d, info = q(base, 'Datastreams', params)
        if d is None:
            emit(f'- {label}失敗：`{info[:300]}`')
            continue
        rows, used, pages = list(d.get('value', [])), label, 1
        nxt = d.get('@iot.nextLink')
        while nxt and pages < 40:
            s, h, bb = verified_get(nxt)
            if s != 200:
                emit(f'- 第 {pages + 1} 頁失敗 HTTP {s}')
                break
            dd = json.loads(bb.decode('utf-8'))
            rows += dd.get('value', [])
            nxt, pages = dd.get('@iot.nextLink'), pages + 1
        emit(f'- 使用{label}：取得 PM2.5 Datastreams {len(rows)} 筆（{pages} 頁{"，已達頁數上限" if nxt else ""}）')
        break
    if not used:
        emit('- ❌ 無法取得 PM2.5 Datastreams，略過統計')
        return False
    now = datetime.now(timezone.utc)
    recs = []
    for r in rows:
        ll = loc_of(r.get('Thing'))
        if not ll or not in_box(ll[0], ll[1], BBOX_EXT):
            continue
        obs = (r.get('Observations') or [{}])[0] if r.get('Observations') else {}
        th = r.get('Thing') or {}
        recs.append(dict(id=r.get('@iot.id'), name=th.get('name') or r.get('name'), desc=th.get('description') or '',
                         props=th.get('properties') or {}, lat=ll[0], lng=ll[1], res=obs.get('result'),
                         t=parse_time(obs.get('phenomenonTime') or obs.get('resultTime')), unit=(r.get('unitOfMeasurement') or {}).get('symbol')))
    tp = outline()
    city = [x for x in recs if pip(x['lat'], x['lng'], tp)]
    strict = [x for x in recs if in_box(x['lat'], x['lng'], BBOX)]
    emit()
    emit('#### 2. 數量與分布')
    emit(f'- 向外約 10 km 範圍框：{len(recs)} 個；台北範圍框：{len(strict)} 個；台北市界內：{len(city)} 個；單位：{sorted({str(x["unit"]) for x in recs})}')
    cnt = {}
    for x in city:
        dn = min(DISTRICTS, key=lambda z: hav(x['lat'], x['lng'], z[1], z[2]))[0]
        cnt[dn] = cnt.get(dn, 0) + 1
    emit('- 市界內各區（以最近的區中心近似）：' + '、'.join(f'{k} {v}' for k, v in sorted(cnt.items(), key=lambda kv: -kv[1])))
    kw = {k: sum(1 for x in recs if k in f"{x['name']}{x['desc']}{json.dumps(x['props'], ensure_ascii=False)}") for k in KEYWORDS}
    emit('- 名稱／說明／屬性含關鍵字的數量（判斷是否偏工業區、道路旁）：' + '、'.join(f'{k} {v}' for k, v in kw.items() if v))
    keys = {}
    for x in recs:
        for k, v in x['props'].items():
            keys.setdefault(k, {}).setdefault(str(v)[:30], 0)
            keys[k][str(v)[:30]] += 1
    for k, vs in list(keys.items())[:12]:
        top = sorted(vs.items(), key=lambda kv: -kv[1])[:8]
        emit(f'  - Thing.properties.{k}：' + '、'.join(f'{v}（{n}）' for v, n in top))
    # 最近鄰間距（感測器是否成群）
    nn = sorted(min((hav(a['lat'], a['lng'], b2['lat'], b2['lng']) for b2 in city if b2 is not a), default=0) for a in city) if len(city) > 1 else []
    if nn:
        emit(f'- 市界內感測器彼此最近距離：中位數 {pct(nn, .5):.0f} m、P10 {pct(nn, .1):.0f} m、P90 {pct(nn, .9):.0f} m')
    # ---- 3. 新鮮度與更新頻率
    emit()
    emit('#### 3. 資料新鮮度與更新頻率')
    ages = sorted(int((now - x['t']).total_seconds() // 60) for x in recs if x['t'])
    if ages:
        emit(f'- 最新一筆距今（分鐘）：最新 {ages[0]}、中位數 {pct(ages, .5)}、P90 {pct(ages, .9)}、最舊 {ages[-1]}；'
             f'≤ 15 分 {sum(a <= 15 for a in ages)}、≤ 60 分 {sum(a <= 60 for a in ages)}、≤ 180 分 {sum(a <= 180 for a in ages)}、> 1 天 {sum(a > 1440 for a in ages)}（共 {len(ages)}）')
    sample = [x for x in city if x['t'] and (now - x['t']).total_seconds() < 6 * 3600][:30]
    gaps = []
    for x in sample:
        d, info = q(base, f"Datastreams({x['id']})/Observations", {'$top': '12', '$orderby': 'phenomenonTime desc', '$select': 'phenomenonTime,result'}, retries=1)
        ts = [parse_time(o.get('phenomenonTime')) for o in (d or {}).get('value', [])]
        ts = [t for t in ts if t]
        gaps += [(ts[i] - ts[i + 1]).total_seconds() / 60 for i in range(len(ts) - 1)]
    gaps.sort()
    if gaps:
        emit(f'- 更新間隔（抽 {len(sample)} 個市內感測器、各取最近 12 筆）：中位數 {pct(gaps, .5):.1f} 分、P10 {pct(gaps, .1):.1f} 分、P90 {pct(gaps, .9):.1f} 分')
    # ---- 4. 異常值
    emit()
    emit('#### 4. 0 值、負值、> 500 與其他異常')
    nums = [x for x in recs if isinstance(x['res'], (int, float))]
    non = len(recs) - len(nums)
    zero = sum(1 for x in nums if x['res'] == 0)
    neg = sum(1 for x in nums if x['res'] < 0)
    big = sum(1 for x in nums if x['res'] > 500)
    n = max(1, len(recs))
    emit(f'- 共 {len(recs)}：非數值／缺值 {non}（{non / n:.1%}）、0 值 {zero}（{zero / n:.1%}）、負值 {neg}（{neg / n:.1%}）、> 500：{big}（{big / n:.1%}）')
    good = sorted(x['res'] for x in nums if 0 < x['res'] <= 500)
    if good:
        emit(f'- 有效值（0–500）：{len(good)} 個；最小 {good[0]}、P10 {pct(good, .1)}、中位數 {pct(good, .5)}、P90 {pct(good, .9)}、最大 {good[-1]}')
        q1, q3 = pct(good, .25), pct(good, .75)
        hi = q3 + 3 * (q3 - q1)
        emit(f'- 相對離群（> Q3 + 3×IQR = {hi:.1f}）：{sum(v > hi for v in good)} 個；同一數值重複超過 10 個的值：'
             + ('、'.join(f'{v}（{c}）' for v, c in sorted({v: good.count(v) for v in set(good)}.items(), key=lambda kv: -kv[1]) if c > 10) or '無'))
    # ---- 5. 與國家測站比較
    emit()
    emit('#### 5. 與鄰近環境部國家測站比較（感測器資料 ≤ 60 分鐘、國家測站 ≤ 180 分鐘、距離 ≤ 1.5 km）')
    nat, pt = national()
    emit(f'- 環境部測站（向外約 10 km）：{len(nat)} 站；資料時間 {pt}')
    fresh = [x for x in nums if 0 < x['res'] <= 500 and x['t'] and (now - x['t']).total_seconds() <= 3600]
    pairs = []
    for st in nat:
        v = st.get('pm25')
        if not isinstance(v, (int, float)):
            continue
        near = [x['res'] for x in fresh if hav(st['lat'], st['lng'], x['lat'], x['lng']) <= 1500]
        if near:
            near.sort()
            pairs.append((st['name'], v, pct(near, .5), len(near)))
    if pairs:
        emit('| 國家測站 | 國家測站 PM2.5 | 1.5 km 內感測器中位數 | 感測器數 | 差 |')
        emit('| :--- | ---: | ---: | ---: | ---: |')
        for name, v, m, c in pairs:
            emit(f'| {name} | {v} | {m} | {c} | {m - v:+.1f} |')
        diffs = sorted(m - v for _, v, m, _ in pairs)
        ratios = sorted(m / v for _, v, m, _ in pairs if v > 0)
        emit(f'- 差（感測器 − 國家測站）：中位數 {pct(diffs, .5):+.1f}、範圍 {diffs[0]:+.1f} ～ {diffs[-1]:+.1f}；比值中位數 {pct(ratios, .5):.2f}')
    else:
        emit('- 沒有可比對的測站／感測器配對')
    # 若照建議整合：與最近國家測站（IDW）差太多就排除
    def idw(lat, lng):
        w = s2 = 0
        for st in nat:
            if not isinstance(st.get('pm25'), (int, float)):
                continue
            dd = max(50, hav(lat, lng, st['lat'], st['lng']))
            w += 1 / dd ** 2
            s2 += st['pm25'] / dd ** 2
        return s2 / w if w else None
    kept = [x for x in fresh if (e := idw(x['lat'], x['lng'])) is not None and abs(x['res'] - e) <= max(10, 0.5 * e)]
    emit(f'- 模擬清洗（資料 ≤ 60 分、0 < 值 ≤ 500、與國家測站 IDW 推估差 ≤ max(10, 50%)）：{len(fresh)} 個新鮮有效 → 保留 {len(kept)} 個'
         f'（市界內 {sum(1 for x in kept if pip(x["lat"], x["lng"], tp))} 個）')
    # ---- 6. 距離分布改善
    emit()
    emit('#### 6. 台北市界內格點到最近測站的距離（約 250 m 格點）')
    grid = []
    la = 24.96
    while la <= 25.21:
        ln = 121.45
        while ln <= 121.67:
            if pip(la, ln, tp):
                grid.append((la, ln))
            ln += 0.0025
        la += 0.00225
    def dist_stats(pts):
        if not pts:
            return '（無測站）'
        ds = sorted(min(hav(a, b3, p[0], p[1]) for p in pts) for a, b3 in grid)
        return (f'中位數 {pct(ds, .5) / 1000:.2f} km、P90 {pct(ds, .9) / 1000:.2f} km、最大 {ds[-1] / 1000:.2f} km；'
                f'≤ 1 km {sum(x <= 1000 for x in ds) / len(ds):.0%}、≤ 2 km {sum(x <= 2000 for x in ds) / len(ds):.0%}、≤ 3 km {sum(x <= 3000 for x in ds) / len(ds):.0%}')
    natp = [(s3['lat'], s3['lng']) for s3 in nat]
    emit(f'- 格點 {len(grid)} 個')
    emit(f'- 只有國家測站：{dist_stats(natp)}')
    emit(f'- 國家測站＋清洗後感測器：{dist_stats(natp + [(x["lat"], x["lng"]) for x in kept])}')
    emit(f'- 國家測站＋全部新鮮有效感測器：{dist_stats(natp + [(x["lat"], x["lng"]) for x in fresh])}')
    return True


WATCH_HOST = 'sta.colife.org.tw'
WATCH_ENDPOINTS = [f'https://{WATCH_HOST}/STA_AirQuality_EPAIoT/v1.0', f'https://{WATCH_HOST}/STA_AirQuality_v2/v1.0']


def watch():
    """每週檢查：STA 是否恢復可連線（憑證通過驗證即算可連線）。回傳 True＝已恢復"""
    emit(f'## STA 恢復檢查：{WATCH_HOST}（{datetime.now(TPE):%Y-%m-%d %H:%M} 台北時間）')
    emit('```')
    emit(cert_info(WATCH_HOST))
    emit('```')
    # 2026-11-30 起：憑證恢復但資料查詢一律 HTTP 500 → 只看首頁會誤報。改為「實際查到一筆 Things」才算恢復。
    recovered = []
    for url in WATCH_ENDPOINTS:
        s, h, b = verified_get(url)
        if s is None:
            emit(f'- ❌ `{url}`：無法連線（含憑證驗證）— {b}')
            continue
        d, info = q(url, 'Things', {'$top': '1'})
        if d is not None and isinstance(d.get('value'), list) and d['value']:
            emit(f'- ✅ `{url}`：通過憑證驗證，資料查詢成功，`Access-Control-Allow-Origin`：`{hdr(h, "Access-Control-Allow-Origin")}`')
            recovered.append((url, s))
        else:
            emit(f'- ⚠️ `{url}`：憑證正常、首頁 HTTP {s}，但資料查詢失敗：`{info[-160:]}`')
    return recovered


def main():
    if '--watch' in sys.argv:
        recovered = watch()
        path = os.environ.get('GITHUB_STEP_SUMMARY')
        if path:
            with open(path, 'a', encoding='utf-8') as f:
                f.write('\n'.join(OUT) + '\n')
        if recovered:
            print(f'::error title=STA 已恢復可查詢::{WATCH_HOST} 現在可通過憑證驗證且資料查詢成功（{len(recovered)} 個端點）。可以重新評估階段 A+（微型感測器），請手動執行「測試：測站加密探測」取得完整結果。')
            sys.exit(1)
        emit('> 仍無法取得資料（憑證、連線或資料查詢失敗），本次正常結束。')
        return
    urls = probe_dataset()
    probe_sta(urls)
    emit()
    emit('> 本摘要只含公開資訊與統計；未使用金鑰、未儲存原始資料。')
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write('# 測站加密探測結果（階段 A+／A++）\n\n' + '\n'.join(OUT) + '\n')


if __name__ == '__main__':
    main()

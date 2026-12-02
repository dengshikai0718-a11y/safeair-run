#!/usr/bin/env python3
"""
運動點位天氣 → data/weather.json（由 GitHub Actions 與 PM2.5、降雨網格同一次執行，產物只放進 Pages 部署，不 commit）。

- 資料：Open-Meteo 預報 API 的 precipitation_probability、uv_index、apparent_temperature、precipitation（每小時降雨量 mm；
  籃球專屬判定的「過去 3 小時降雨」用，是模式估計而非雨量站實測）（免金鑰、非商業使用；
  每日 10,000 次、每小時 5,000 次、每分鐘 600 次，依「地點數」計算；資料 CC BY 4.0，須標示出處）。
- 點位清單從 index.html 的 SPOTS 讀取（id、lat、lng），網頁與腳本永遠一致。所有點位一次多座標請求。
- 每個點位存「目前台北整點」起共 15 個整點（與 rain.json 對齊；網頁取目前整點，階段 F 出發時間推薦可取 13 個時段）。
  precip（每小時降雨量）另往前多存 2 小時（共 17 筆：precip[0] 對應 hours[-2]），網頁以 precip[idx..idx+2] 合計出「過去 3 小時降雨」。
  請求加 past_days=1（forecast_days=2）才取得得到前 2 小時；變數 5 個、3 天資料仍算 1 次請求（Open-Meteo 只有 > 10 個變數或 > 2 週才加權）。
- 失敗（429、逾時、回應異常）會重試；仍失敗時沿用線上目前的 weather.json（--fallback-url）；也沒有就不輸出檔案
  （網頁會改由瀏覽器即時查詢點位天氣）。此腳本一律以 exit 0 結束，不會讓部署失敗。
- 線上檔案若在 --min-age-min 分鐘內才產生、且點位與座標都沒變，直接沿用，不再呼叫 API。

本機使用：python3 tools/fetch_weather.py --out data/weather.json
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

from fetch_rain import API, HOURS, TPE, http_json, hour_key, log, read_index  # 共用 HTTP 與時間工具

import urllib.parse

VARS = {'rain': 'precipitation_probability', 'uvi': 'uv_index', 'feels': 'apparent_temperature', 'precip': 'precipitation'}
PRECIP_BACK = 2  # precip 往前多存的小時數


def load_spots(html):
    """從 index.html 讀 SPOTS 的 id / lat / lng"""
    block = html[html.index('const SPOTS = ['):]
    block = block[:block.index('\n];')]
    spots = [{'id': int(i), 'lat': float(la), 'lng': float(ln)}
             for i, la, ln in re.findall(r'\{ id: (\d+),.*?lat: (-?[\d.]+), lng: (-?[\d.]+)', block, re.S)]
    assert spots, 'index.html 找不到 SPOTS'
    assert len({s['id'] for s in spots}) == len(spots), 'SPOTS 的 id 重複'
    return spots


def fetch_all(spots, retries=3, wait=20):
    params = urllib.parse.urlencode({
        'latitude': ','.join(f"{s['lat']:.5f}" for s in spots), 'longitude': ','.join(f"{s['lng']:.5f}" for s in spots),
        'hourly': ','.join(VARS.values()), 'timezone': 'Asia/Taipei', 'past_days': '1', 'forecast_days': '2',
    })
    for n in range(1, retries + 1):
        try:
            d = http_json(f'{API}?{params}')
            lst = d if isinstance(d, list) else [d]
            if len(lst) != len(spots):
                raise ValueError(f'回傳 {len(lst)} 個地點，預期 {len(spots)}')
            return lst
        except Exception as e:  # noqa: BLE001
            log(f'  第 {n}/{retries} 次失敗：{type(e).__name__}: {e}')
            if n < retries:
                time.sleep(wait * n)
    return None


def num(v, digits):
    if v is None:
        return None
    try:
        return round(float(v), digits) if digits else int(round(float(v)))
    except (TypeError, ValueError):
        return None


def build(spots):
    log(f'點位 {len(spots)} 個（一次多座標請求）')
    key0 = hour_key(datetime.now(TPE))
    res = fetch_all(spots)
    if res is None:
        return None
    out_spots, hours = {}, None
    for s, r in zip(spots, res):
        h = r.get('hourly') or {}
        times = h.get('time') or []
        if key0 not in times:
            log(f'  點位 {s["id"]}：沒有目前整點 {key0}，略過')
            continue
        k = times.index(key0)
        if len(times) - k < HOURS:
            log(f'  點位 {s["id"]}：時段不足 {HOURS} 個，略過')
            continue
        if hours is None:
            hours = times[k:k + HOURS]
        rec = {'lat': s['lat'], 'lng': s['lng']}
        for key, var, digits in (('rain', VARS['rain'], 0), ('uvi', VARS['uvi'], 1), ('feels', VARS['feels'], 1)):
            seg = (h.get(var) or [])[k:k + HOURS]
            rec[key] = [num(v, digits) for v in seg] + [None] * (HOURS - len(seg))
        pseg = (h.get(VARS['precip']) or [])[max(0, k - PRECIP_BACK):k + HOURS]
        if k >= PRECIP_BACK and len(pseg) == HOURS + PRECIP_BACK:
            rec['precip'] = [num(v, 2) for v in pseg]
        else:
            log(f'  點位 {s["id"]}：降雨量不足（k={k}, len={len(pseg)}），不輸出 precip')
        out_spots[str(s['id'])] = rec
    if hours is None or len(out_spots) < len(spots) * 0.9:
        log(f'有效點位只有 {len(out_spots)}/{len(spots)}，視為失敗')
        return None
    log(f'✅ 點位天氣：{len(out_spots)}/{len(spots)} 個點位；時段 {hours[0]} ～ {hours[-1]}')
    return {
        'source': 'Open-Meteo｜precipitation_probability、uv_index、apparent_temperature、precipitation',
        'precipBack': PRECIP_BACK,
        'license': 'CC BY 4.0（https://open-meteo.com/）',
        'fetchedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'hours': hours, 'spots': out_spots,
    }


def same_spots(prev, spots):
    """線上檔案的點位與座標是否與 index.html 完全相同（新增、刪除或改座標都要重抓）"""
    ps = prev.get('spots') or {}
    if set(ps) != {str(s['id']) for s in spots}:
        return False
    return all(abs(ps[str(s['id'])]['lat'] - s['lat']) < 1e-6 and abs(ps[str(s['id'])]['lng'] - s['lng']) < 1e-6
               and isinstance(ps[str(s['id'])].get('precip'), list) for s in spots)  # 舊格式（沒有 precip）也要重抓


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='data/weather.json')
    ap.add_argument('--fallback-url', default='')
    ap.add_argument('--min-age-min', type=int, default=50)
    args = ap.parse_args()
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    spots = load_spots(read_index())

    prev = None
    if args.fallback_url:
        try:
            prev = http_json(f'{args.fallback_url}?t={int(time.time())}', timeout=20)
            if not (isinstance(prev, dict) and isinstance(prev.get('spots'), dict) and prev.get('hours')):
                prev = None
        except Exception as e:  # noqa: BLE001
            log(f'線上 weather.json 讀取失敗（可能是第一次部署）：{type(e).__name__}: {e}')
    if prev:
        try:
            age = (datetime.now(timezone.utc) - datetime.strptime(prev['fetchedAt'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)).total_seconds() / 60
            if age < args.min_age_min and same_spots(prev, spots):
                log(f'線上 weather.json 只有 {age:.0f} 分鐘前產生（< {args.min_age_min}）且點位相同，直接沿用，不呼叫 API')
                with open(args.out, 'w', encoding='utf-8') as f:
                    json.dump(prev, f, ensure_ascii=False, separators=(',', ':'))
                return
            if not same_spots(prev, spots):
                log('點位或座標有變更，重新抓取')
        except Exception:  # noqa: BLE001
            pass
    out = None
    try:
        out = build(spots)
    except Exception as e:  # noqa: BLE001
        log(f'產生點位天氣失敗：{type(e).__name__}: {e}')
    if out is None and prev:
        log('::warning::Open-Meteo 失敗，沿用線上 weather.json（網頁會依資料時間判斷是否過期；缺少的點位改由瀏覽器查詢）')
        out = prev
    if out is None:
        log('::warning::沒有點位天氣可部署；網頁會改由瀏覽器即時查詢點位天氣')
        return
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
    log(f'已寫入 {args.out}（{os.path.getsize(args.out):,} bytes）')


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
    sys.exit(0)

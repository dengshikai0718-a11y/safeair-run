/**
 * 階段 G 第一輪版面測試（Playwright）：
 *  M1 持續性狀態（未取得定位）放在卡片內、一次性提示（toast）的位置與排隊；
 *  M2 精簡一行的降雨時間滑桿與可視地圖面積；
 *  D1 電腦版側邊欄（齒輪設定選單、資訊卡與最愛固定、只有列表捲動）。
 * 執行：  node tests/layout-g1.playwright.js     （底圖圖磚以空白圖替代；全部通過 exit 0）
 */
const { chromium } = require('playwright');
const path = require('path');
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
const URL = (mode) => 'file://' + path.resolve(__dirname, '..', 'index.html') + '?mode=' + mode;
let failed = 0;
const ok = (n, c) => { console.log((c ? 'PASS ' : 'FAIL ') + n); if (!c) failed++; };
const hit = (a, b) => !(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top);

async function open(browser, opts, mode = 'storm') {
  const ctx = await browser.newContext(opts);
  const p = await ctx.newPage();
  const logs = [];
  await p.route('**/*.basemaps.cartocdn.com/**', (r) => r.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
  p.on('console', (x) => { if (!x.text().startsWith('SafeAir 判定') && !/Geolocation|geolocation/.test(x.text())) logs.push(x.type() + ':' + x.text().slice(0, 140)); });
  p.on('pageerror', (e) => logs.push('ERR ' + e.message));
  await p.goto(URL(mode)); await p.waitForTimeout(1500);
  return { ctx, p, logs };
}
const rect = (p, sel) => p.evaluate((s) => { const e = document.querySelector(s); if (!e || e.hidden) return null; const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, h: r.height, op: getComputedStyle(e).opacity }; }, sel);

(async () => {
  const browser = await chromium.launch();
  const before = { '360x640': 91, '390x844': 295 }; // 修改前：開降雨圖層時無遮擋的地圖帶（px）
  for (const [w, h] of [[360, 640], [390, 844]]) {
    console.log(`=== 手機 ${w}x${h}`);
    // 定位被拒絕：不用 toast，改在卡片內
    const { ctx, p, logs } = await open(browser, { viewport: { width: w, height: h }, isMobile: true, hasTouch: true, deviceScaleFactor: 2, permissions: [] });
    const card = await p.evaluate(() => document.querySelector('#sheet .js-card').textContent);
    ok('M1 未取得定位時，「目前位置」卡片顯示說明', /未取得定位（.+），點地圖上的點位查看環境/.test(card));
    ok('M1 未取得定位不再跳 toast', await p.evaluate(() => !document.getElementById('toast').classList.contains('show')));
    // 降雨圖層與可視地圖面積
    await p.evaluate(() => { SafeAir.setLayer('rain'); SafeAir.selectSpot(2, { pan: false }); }); await p.waitForTimeout(500);
    const g = { top: Math.max((await rect(p, '#mobileTop')).bottom, (await rect(p, '#heatCtl')).bottom), slider: await rect(p, '#rainBar'), row: await rect(p, '#attrBtn'), sheet: await rect(p, '#sheet') };
    const band = Math.min(g.slider.top, g.row.top) - g.top;
    console.log(`   滑桿 ${Math.round(g.slider.h)}px；無遮擋地圖帶 ${Math.round(band)}px = ${(band / h * 100).toFixed(1)}%（修改前 ${before[w + 'x' + h]}px = ${(before[w + 'x' + h] / h * 100).toFixed(1)}%）`);
    ok('M2 滑桿高度 48–56px', g.slider.h >= 48 && g.slider.h <= 56);
    ok('M2 可視地圖面積大於修改前', band > before[w + 'x' + h] + 40);
    // toast：Sheet 收合
    await p.evaluate(() => SafeAir.getFavStore().addSpot(3)); await p.waitForTimeout(100);
    await p.evaluate(() => document.querySelector('#sheet .fav-btn').click()); await p.waitForTimeout(350);
    let t = await rect(p, '#toast');
    const sl = await rect(p, '#rainBar'), row = [await rect(p, '#attrBtn'), await rect(p, '#attrLine'), await rect(p, 'button[aria-label="回到我的位置"]')], sb = await rect(p, '#mobileTop .search-box');
    ok('M1 toast（Sheet 收合）在滑桿上方、不遮住滑桿／按鈕列／版權行／搜尋欄', t && t.op === '1' && t.bottom <= sl.top + 1 && !hit(t, sl) && row.every((r) => !hit(t, r)) && !hit(t, sb));
    // toast：有選單開著 → 排隊
    await p.waitForTimeout(3800);
    await p.evaluate(() => SafeAir.getFavStore().remove('spot-3')); await p.tap('#favBtn'); await p.waitForTimeout(300);
    await p.evaluate(() => SafeAir.showToast('排隊測試', 60000));
    await p.waitForTimeout(500);
    ok('M1 最愛清單開著時，toast 排隊、不蓋住清單', await p.evaluate(() => !document.getElementById('toast').classList.contains('show') && !document.getElementById('favMenu').hidden));
    await p.tap('#favBtn'); await p.waitForTimeout(800);
    ok('M1 清單關閉後，排隊的 toast 才顯示', await p.evaluate(() => document.getElementById('toast').classList.contains('show')));
    await p.waitForTimeout(3800);
    // toast：Sheet 展開 → 貼在 Sheet 內部底部
    await p.tap('#sheetHandle'); await p.waitForTimeout(500);
    ok('Sheet 展開時握把可以點到（圖例不會蓋住它）', await p.evaluate(() => { const r = document.getElementById('sheetHandle').getBoundingClientRect(); return document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2) === document.getElementById('sheetHandle'); }));
    await p.evaluate(() => { const b = document.querySelector('#sheet .fav-btn'); b && b.click(); }); await p.waitForTimeout(400);
    t = await rect(p, '#toast');
    const sh = await rect(p, '#sheet'), cr = await rect(p, '#sheet .sheet-credit');
    ok('M1 toast（Sheet 展開）貼在 Sheet 內部底部、版權行上方，不撞到搜尋欄', t && t.top >= sh.top && t.bottom <= cr.top + 1 && !hit(t, sb));
    await p.screenshot({ path: path.resolve(__dirname, '..', 'screenshots', `g1-toast-expanded-${w}x${h}.png`) }).catch(() => {});
    console.log(logs.join('\n') || '   Console: NO MSG');
    await ctx.close();
  }
  console.log('=== 電腦 1280x800');
  {
    const { ctx, p, logs } = await open(browser, { viewport: { width: 1280, height: 800 } }, 'normal');
    await p.evaluate(async () => { const f = SafeAir.getFavStore(); f.addSpot(1); f.addSpot(3); f.addSpot(4); await SafeAir.refreshData(); SafeAir.selectSpot(1, { pan: false }); });
    await p.waitForTimeout(500);
    const m = await p.evaluate(() => { const fx = document.querySelector('.sb-fixed'), li = document.querySelector('.sb-list'); return { fx: fx.clientHeight, sc: fx.scrollHeight, list: Math.round(li.getBoundingClientRect().height), card: Math.round(document.querySelector('#sidebar .js-card').getBoundingClientRect().height), favs: Math.round(document.querySelector('#sidebar .js-favs').getBoundingClientRect().height) }; });
    console.log(`   資訊卡 ${m.card}px + 最愛 ${m.favs}px（固定區 ${m.fx}px，內容 ${m.sc}px），點位列表 ${m.list}px`);
    ok('D1 綠燈跑點＋3 個最愛：資訊卡與最愛不需捲動即可看到', m.sc <= m.fx + 1);
    ok('D1 點位列表至少 140px', m.list >= 139);
    ok('D1 側邊欄沒有監測／資料模式／資料來源區塊，只有齒輪', await p.evaluate(() => !document.querySelector('#sidebar .js-monitor, #sidebar .js-modeseg, #sidebar .src-wrap, #sidebar .js-credits') && !!document.getElementById('sbSettingsBtn')));
    await p.click('#sbSettingsBtn'); await p.waitForTimeout(300);
    ok('D1 點齒輪展開設定選單（有背景監測、資料模式、資料來源與授權）', await p.evaluate(() => { const s = document.getElementById('settingsMenu'); return !s.hidden && !!s.querySelector('.switch') && s.querySelectorAll('.js-modeseg button').length === 4 && !!s.querySelector('.js-credits'); }));
    await p.screenshot({ path: path.resolve(__dirname, '..', 'screenshots', 'g1-desktop-settings.png') }).catch(() => {});
    await p.keyboard.press('Escape'); await p.waitForTimeout(200);
    ok('D1 Esc 收起設定選單', await p.evaluate(() => document.getElementById('settingsMenu').hidden));
    // 電腦版 toast：地圖底部中央
    await p.evaluate(() => { SafeAir.setLayer('rain'); }); await p.waitForTimeout(400);
    await p.evaluate(() => document.querySelector('#sidebar .fav-btn').click()); await p.waitForTimeout(400);
    const t = await rect(p, '#toast'), mp = await rect(p, '#map'), sl = await rect(p, '#rainBar'), row = [await rect(p, '#attrBtn'), await rect(p, '#attrLine'), await rect(p, 'button[aria-label="回到我的位置"]')];
    ok('M1 電腦版 toast 在地圖底部中央、滑桿與按鈕列上方', t && t.op === '1' && Math.abs((t.left + t.right) / 2 - (mp.left + mp.right) / 2) < 3 && t.bottom <= sl.top + 1 && row.every((r) => !hit(t, r)));
    console.log(logs.join('\n') || '   Console: NO MSG');
    await ctx.close();
  }
  await browser.close();
  console.log(failed ? `\n${failed} 項失敗` : '\n全部通過');
  process.exit(failed ? 1 : 0);
})();

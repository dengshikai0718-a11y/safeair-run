/**
 * Bottom Sheet 收合測試（Playwright，觸控）——手機版展開 Sheet、在內容內捲動後收合，收合的 Sheet 必須回到頂部，
 * 固定顯示標題、燈號與四項數值（修正：收合後 Sheet 變空白）。
 *
 * 執行（需已安裝 playwright）：  node tests/sheet-collapse.playwright.js
 * 以 file:// 開啟 index.html，用 Mock 情境，底圖圖磚以空白圖替代（不需要 CARTO 金鑰與網路）。
 * 全部通過 exit 0，否則 exit 1。
 */
const { chromium } = require('playwright');
const path = require('path');
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
const URL = 'file://' + path.resolve(__dirname, '..', 'index.html') + '?mode=normal';
let failed = 0;
const ok = (name, cond) => { console.log((cond ? 'PASS ' : 'FAIL ') + name); if (!cond) failed++; };

(async () => {
  const browser = await chromium.launch();
  const logs = [];
  for (const [w, h] of [[390, 844], [360, 740]]) {
    console.log(`=== ${w}x${h}`);
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
    const p = await ctx.newPage();
    await p.route('**/*.basemaps.cartocdn.com/**', (r) => r.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
    p.on('console', (x) => { if (!x.text().startsWith('SafeAir 判定')) logs.push(`${w}:${x.type()}:${x.text().slice(0, 140)}`); });
    p.on('pageerror', (e) => logs.push('ERR ' + e.message));
    await p.goto(URL);
    await p.waitForTimeout(1200);
    const cdp = await ctx.newCDPSession(p);
    const touch = (type, pts) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: pts });
    const drag = async (x, y0, y1, steps = 12, dt = 20) => {
      await touch('touchStart', [{ x, y: y0, id: 1 }]);
      for (let k = 1; k <= steps; k++) { await touch('touchMove', [{ x, y: y0 + (y1 - y0) * k / steps, id: 1 }]); await p.waitForTimeout(dt); }
      await touch('touchEnd', []);
    };
    const handle = () => p.evaluate(() => { const r = document.getElementById('sheetHandle').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
    const state = () => p.evaluate(() => {
      const body = document.getElementById('sheetBody'), sh = document.getElementById('sheet'), sr = sh.getBoundingClientRect();
      const card = sh.querySelector('.card'), ms = [...sh.querySelectorAll('.metric')].map((m) => m.getBoundingClientRect());
      return { top: Math.round(body.scrollTop), expanded: SafeAir.state.sheetExpanded, h: Math.round(sr.height),
               title: !!card && card.getBoundingClientRect().top >= sr.top - 1,
               metrics: ms.length === 4 && ms.every((m) => m.top >= sr.top && m.bottom <= sr.bottom + 1) };
    });
    const collapsedOk = async (label) => {
      await p.waitForTimeout(600);
      const s = await state();
      if (process.env.DEBUG) console.log('   state', JSON.stringify(s));
      ok(`${label}：收合、scrollTop=0、標題與四項數值都看得到`, !s.expanded && s.top === 0 && s.title && s.metrics);
    };
    const expandAndScroll = async () => {
      await p.tap('#sheetHandle'); await p.waitForTimeout(500);
      await drag(w / 2, h - 200, h - 640, 10); await p.waitForTimeout(1500); // 等慣性捲動停止（慣性中的點擊會被系統當成「停止捲動」而不觸發）
      const s = await state(); ok('（前提）展開並已捲動 scrollTop=' + s.top, s.expanded && s.top > 0);
    };

    // 1. 重現步驟：展開 → 捲動 → 拖握把往下收合
    await p.evaluate(() => SafeAir.selectSpot(2, { pan: false })); await p.waitForTimeout(300);
    await expandAndScroll();
    let hd = await handle();
    await drag(hd.x, hd.y, hd.y + 560, 14);
    await collapsedOk('拖曳握把收合');
    // 2. 點握把收合
    await expandAndScroll();
    await p.tap('#sheetHandle');
    await collapsedOk('點握把收合');
    // 3. 捲動途中（慣性尚未停）立刻拖握把往下
    await p.tap('#sheetHandle'); await p.waitForTimeout(500);
    await drag(w / 2, h - 200, h - 640, 4, 8); // 快速甩動
    hd = await handle();
    await drag(hd.x, hd.y, hd.y + 560, 6, 8);   // 立刻快速往下拖收合
    await collapsedOk('捲動途中快速拖曳收合');
    // 4. 展開並捲動後，點列表中的另一個點位
    await expandAndScroll();
    await p.evaluate(() => { const li = document.querySelector('#sheet .spot-item[data-id="5"]'); li.scrollIntoView({ block: 'center' }); });
    await p.waitForTimeout(200);
    await p.evaluate(() => document.querySelector('#sheet .spot-item[data-id="5"]').click());
    await collapsedOk('展開捲動後點另一個點位');
    ok('  並且資訊卡是新點位（青年公園）', await p.evaluate(() => /青年公園/.test(document.querySelector('#sheet .card-title').textContent)));
    // 5. 從最愛清單點選點位（展開 Sheet 時先開最愛清單）
    await p.evaluate(async () => { const f = SafeAir.getFavStore(); f.addSpot(1); f.addSpot(3); await SafeAir.refreshData(); });
    await expandAndScroll();
    await p.tap('#favBtn'); await p.waitForTimeout(500);
    const mid = await p.evaluate(() => { const r = document.querySelector('#favMenu .fav-item').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
    await touch('touchStart', [{ x: mid.x, y: mid.y, id: 1 }]); await p.waitForTimeout(80); await touch('touchEnd', []);
    await collapsedOk('展開捲動後從最愛清單點選點位');
    // 6. 回彈（overscroll）與收合狀態下的任何捲動
    await expandAndScroll();
    await drag(w / 2, h - 600, h - 100, 10);   // 往下拉到頂並過度拉（回彈）
    await drag(w / 2, h - 600, h - 100, 10);
    await p.waitForTimeout(1500);
    hd = await handle();
    await drag(hd.x, hd.y, hd.y + 560, 12);
    await collapsedOk('頂部過度下拉（回彈）後收合');
    await p.evaluate(() => { document.getElementById('sheetBody').scrollTop = 300; }); // 收合狀態下被程式捲動
    await p.waitForTimeout(200);
    ok('收合狀態下被捲動 → scroll 事件後拉回頂部', await p.evaluate(() => document.getElementById('sheetBody').scrollTop === 0));
    await p.evaluate(() => document.querySelector('#sheet .spot-item:last-child').scrollIntoView()); // scrollIntoView
    await p.waitForTimeout(200);
    ok('收合狀態下 scrollIntoView → 拉回頂部', await p.evaluate(() => document.getElementById('sheetBody').scrollTop === 0));
    // 7. 搜尋地點、地圖選點、目前位置後收合
    await p.evaluate(() => SafeAir.selectSearchPlace({ name: '台北101', sub: '信義區', lat: 25.0338, lng: 121.5645, inTaipei: true }));
    await expandAndScroll();
    await p.tap('#sheetHandle');
    await collapsedOk('搜尋地點後展開、捲動、收合');
    await ctx.close();
  }
  console.log(logs.join('\n') || 'Console: NO MSG');
  await browser.close();
  console.log(failed ? `\n${failed} 項失敗` : '\n全部通過');
  process.exit(failed ? 1 : 0);
})();

const fs=require('fs'),assert=require('assert'),{JSDOM,VirtualConsole}=require('jsdom');
const file=process.argv[2],source=fs.readFileSync(file,'utf8'),errors=[];
let callback,downloads=[];
const vc=new VirtualConsole();vc.on('jsdomError',e=>errors.push(e.message));
const dom=new JSDOM(source,{runScripts:'dangerously',virtualConsole:vc,beforeParse(w){w.requestAnimationFrame=cb=>{callback=cb;return 1;};w.URL.createObjectURL=()=> 'blob:local-test';w.URL.revokeObjectURL=()=>{};w.HTMLAnchorElement.prototype.click=function(){downloads.push(this.download);};}});
const w=dom.window,d=w.document,P=JSON.parse(d.getElementById('tidal-data').textContent);
assert.deepEqual(errors,[]);
let checks=0;
for(const key of Object.keys(P.titles)){
 const selector=d.getElementById('case');selector.value=key;selector.dispatchEvent(new w.Event('change'));
 for(const t of [420,480,600,810,1030,1190,1350]){
  const slider=d.getElementById('time');slider.value=t;slider.dispatchEvent(new w.Event('input'));
  const row=P.replay[key].series[t-420];
  assert.equal(Number(d.getElementById('k-queue').textContent.replaceAll(',','')),row.waiting);
  assert.equal(Number(d.getElementById('k-dorm').textContent.replaceAll(',','')),row.dorm);
  assert.equal(Number(d.getElementById('k-school').textContent.replaceAll(',','')),row.teaching);
  assert.equal(d.querySelectorAll('#stocks circle').length,76);
  assert.equal(d.querySelector('#queue-chart path[stroke="#dc793a"]').getAttribute('d').split('L').length,931);
  assert.equal(row.zones['教学区'],row.teaching);
  assert(!d.getElementById('route-detail').textContent.includes('国交中心'));
  for(const c of d.querySelectorAll('#stocks circle')){
   const idx=P.replay[key].stock_order.indexOf(c.dataset.place),v=P.replay[key].stock_frames[t-420][idx];
   assert(c.querySelector('title').textContent.endsWith('：'+v+'辆'));
   assert(Math.abs(Number(c.getAttribute('r'))-(2+Math.sqrt(v)*1.25))<1e-9);
  }
  const table=d.querySelector('#heat table'),cols=table.querySelectorAll('thead th').length;
  for(const tr of table.querySelectorAll('tbody tr'))assert.equal(tr.children.length,cols);
  assert(!d.body.textContent.includes('NaN'));
  assert.equal(d.querySelectorAll('#comparison tbody tr').length,7);
  checks++;
 }
 d.getElementById('csv').click();
 assert(downloads.at(-1).includes(key));
}
d.getElementById('restart').click();assert.equal(d.getElementById('clock').textContent,'07:00');
d.getElementById('play').click();callback(1000);callback(2000);assert.equal(d.getElementById('clock').textContent,'07:05');
d.getElementById('play').click();assert.equal(d.getElementById('play').textContent,'播放');
assert.deepEqual(errors,[]);
fs.writeFileSync(process.argv[3],JSON.stringify({passed:true,case_time_combinations:checks,stock_marker_checks:checks*76,playback:true,csv_exports:downloads.length,js_errors:errors},null,2));
console.log('PASS',checks,'case/time combinations;',checks*76,'stock markers; playback, heat-table alignment, and CSV export');w.close();

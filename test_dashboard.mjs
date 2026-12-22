// Test the static client in a minimal DOM harness, with the verified JSON snapshot.
// No browser, online requests, or GitHub credentials are required.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const html=fs.readFileSync(new URL('./site/index.html',import.meta.url),'utf8');
const source=html.split('<script>')[1].split('</script>')[0];
const snapshot=JSON.parse(fs.readFileSync(new URL('./site/dashboard.json',import.meta.url),'utf8'));
const elements=new Map(), opened=[];
const el=selector=>{
 if(!elements.has(selector))elements.set(selector,{innerHTML:'',textContent:'',style:{},classList:{toggle(){}},addEventListener(){},focus(){},dataset:{}});
 return elements.get(selector);
};
const data=structuredClone(snapshot);
data.initialSnapshot=false;
data.schedule=true;
data.workflowUrl='https://github.com/example/tripasia/actions/workflows/seo-monitor.yml';
data.changes=[{url:Object.keys(data.pages)[0],field:'title',old:['Old'],new:['<script>escaped</script>'],at:data.lastChecked,delivery:'Recorded in log'}];
const ctx=vm.createContext({
 console,URL,Blob,Date,setTimeout,clearTimeout,fetch:async()=>({ok:true,json:async()=>data}),
 document:{querySelector:el,querySelectorAll:()=>[],addEventListener(){},createElement:()=>({click(){}})},
 window:{scrollTo(){},open(url){opened.push(url)}}
});
vm.runInContext(source,ctx);
await new Promise(resolve=>setTimeout(resolve,10));
assert.match(el('#content').innerHTML,/SEO monitoring overview/);
assert.match(el('#content').innerHTML,/Monitored URLs/);
assert.match(el('#content').innerHTML,/12/);
assert.equal(el('#run').disabled,false);
vm.runInContext('go("alerts")',ctx);
assert.match(el('#content').innerHTML,/Detected changes/);
assert.match(el('#content').innerHTML,/&lt;script&gt;escaped/);
assert.doesNotMatch(el('#content').innerHTML,/<script>escaped/);
assert.match(el('#content').innerHTML,/Recorded in log/);
vm.runInContext('go("history")',ctx);
assert.match(el('#content').innerHTML,/Execution log/);
vm.runInContext('go("settings")',ctx);
assert.match(el('#content').innerHTML,/every 30 minutes at :07 and :37 UTC/);
vm.runInContext('run()',ctx);
assert.deepEqual(opened,[data.workflowUrl]);
console.log('PASS: static dashboard loads real snapshot, renders navigation and escaped changes, and opens the GitHub workflow.');

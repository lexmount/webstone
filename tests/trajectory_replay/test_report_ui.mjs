import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const script=fs.readFileSync('src/harness/trajectory_replay/assets/webarena-report.js','utf8');
const stages={
  task_timeout:['Task timeout','任务超时'],
  runner_execution:['Runner execution','执行器运行'],
  browser_cleanup:['Browser cleanup','浏览器清理'],
  failure_evidence_capture:['Failure evidence capture','失败证据采集'],
};
for(const [stage,labels] of Object.entries(stages))for(const [index,lang] of ['en','zh'].entries()){
  let click;
  const fields=new Map();
  const dialog={dataset:{},querySelector(selector){
    if(selector==='.dialog-head button')return null;
    if(!fields.has(selector))fields.set(selector,{});
    return fields.get(selector);
  },showModal(){this.open=true}};
  const row={dataset:{key:'method-1',task:'1'},textContent:'failed'};
  const inventory={dataset:{},querySelectorAll(){return [row]},
    addEventListener(name,callback){if(name==='click')click=callback}};
  const document={documentElement:{lang},querySelectorAll(){return []},
    querySelector(selector){
      if(selector==='[data-results]')return inventory;
      if(selector==='#diagnosis-dialog')return dialog;
      return null;
    }};
  const context=vm.createContext({document,location:{search:''},URLSearchParams,
    fetch:async path=>({ok:true,json:async()=>path.endsWith('results.json')?
      [{key:'method-1',task_id:1,browser:'Method',failure_stage:stage}]:
      {programmatic_failure:{stage,message:'Recorded error'}}})});
  vm.runInContext(script,context);
  await new Promise(resolve=>setImmediate(resolve));
  await click({target:{closest(selector){return selector==='a'?null:row}}});
  assert.equal(dialog.open,true);
  assert.equal(fields.get('[data-dialog-stage]').textContent,labels[index]);
  assert.equal(dialog.dataset.loaded,'true');
}
console.log('PASS: diagnosis dialogs show task and execution failures in both languages');

// Sorting controls retain structured labels and the failure denominator.
{
  const label={textContent:'Candidate'};
  const total={textContent:'3 / 812',dataset:{failureTotal:'3'}};
  const header={textContent:'Candidate 3 / 812',childNodes:[label,total],
    replaceChildren(...nodes){this.childNodes=nodes},setAttribute(){}};
  const body={rows:[{cells:[{dataset:{},textContent:'1'}]},
                   {cells:[{dataset:{},textContent:'2'}]}],append(){}};
  const table={tHead:{rows:[{cells:[header]}]},tBodies:[body],dataset:{},matches(){return true}};
  const document={documentElement:{lang:'en'},
    querySelectorAll(selector){return selector==='.table-scroll>table'?[table]:[]},
    querySelector(){return null},createElement(){return {childNodes:[],
      append(...nodes){this.childNodes.push(...nodes)},setAttribute(){},addEventListener(){}}}};
  vm.runInContext(script,vm.createContext({document,location:{search:''},URLSearchParams}));
  assert.deepEqual(header.childNodes[0].childNodes,[label,total]);
  assert.equal(header.childNodes[0].childNodes[1].dataset.failureTotal,'3');
}
console.log('PASS: sortable headers retain method labels and failure totals');

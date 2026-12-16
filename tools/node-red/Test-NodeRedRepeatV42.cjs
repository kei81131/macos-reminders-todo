'use strict';
// Execute exported Node-RED code with synthetic HA snapshots and a fake clock only.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const flow = require('./icloud-reminders-node-red-repeat-v4.2.json');
const autoTestFlow = flow;
const [tab,sensor,list,manual,read,action,debug,err,guard,trial,minute] = flow;
const repeat = 'todo.icloud_repeat', tt1 = 'todo.icloud_tt1';
const work = 'todo.icloud_gong_zuo', out = 'todo.icloud_chu_men_kou', shopping = 'todo.icloud_gou_wu_che';
const base = Date.parse('2030-03-03T05:45:00Z');
const id = n => n.toString(16).padStart(64,'0');
const reminder = (n=1,subject='分流測試工作',extra={}) => ({subject,todo_id:id(n),repeat_route_token:id(100+n),
    status:'notStarted',completed:false,is_recurring:true,reminder:new Date(base+300000).toISOString(), ...extra});
const source = rows => ({entity_id:repeat,state:String(rows.length),attributes:{mac_reminders_bridge:true,
    mac_reminders_complete:true,mac_reminders_move:true,all_todos:rows}});
const change=(a,b)=>({data:{entity_id:repeat,old_state:source(a),new_state:source(b)}});
const sensorEvent={repeatCount:'1'}, manualEvent={payload:manual.payload}, trialEvent={payload:trial.payload}, minuteEvent={payload:minute.payload};
const output=r=>r[2].payload;
function engine(mode=tab.env[0].value, guardNode=guard, flag=tab.env[1].value) {
    let now=base+35000;
    const ctx=new Map(), timers=[], sent=[];
    new Function('context',guardNode.initialize)(ctx);
    const fn=new Function('msg','env','context','node','setTimeout','Date',guardNode.func);
    const run=msg=>fn(msg,{get:k=>k==='REPEAT_MODE'?mode:k==='REPEAT_DELETE_COMPLETED'?flag:undefined},ctx,{send:r=>sent.push(r)},(f,ms)=>timers.push({f,ms}),{now:()=>now,parse:Date.parse});
    const finish=(r,rows,extra={})=>run({...r[0],repeatSource:source(rows),...extra});
    return {run,finish,timers,sent,advance:ms=>now+=ms,mode:v=>mode=v,flag:v=>flag=v};
}

test('standalone Repeat tab: only the dedicated action is reachable; IDs are unique',()=>{
    const used=new Set();
    for (const n of flow) {assert.ok(!used.has(n.id));used.add(n.id);if (n!==tab) assert.equal(n.z,tab.id);}
    assert.deepEqual(tab.env,[{name:'REPEAT_MODE',type:'str',value:'preview'},{name:'REPEAT_DELETE_COMPLETED',type:'str',value:'false'}]);
    assert.deepEqual(flow.filter(n=>n.type==='api-call-service'),[action]);
    assert.equal(action.action,'mac_reminders_bridge.route_repeat');assert.equal(action.queue,'none');assert.equal(action.blockInputOverrides,true);
    assert.equal(action.data,'routeData');assert.equal(action.dataType,'jsonata');assert.deepEqual(guard.wires,[[read.id],[action.id],[debug.id]]);
    assert.equal(read.entity_id,repeat);assert.equal(read.outputProperties[0].property,'repeatSource');
    assert.deepEqual(sensor.entities.entity,['sensor.icloud_repeat_upcoming_reminders']);assert.deepEqual(list.entities.entity,[repeat]);
    assert.equal(list.outputOnlyOnStateChange,false);assert.equal(sensor.outputInitially,false);
    for(const n of [manual,trial,minute,sensor,list,action,read,err]) assert.deepEqual(n.wires.flat(),[guard.id]);
    assert.deepEqual(err.scope,[read.id,action.id]);assert.equal(trial.once,false);assert.equal(trial.crontab,'');assert.equal(minute.crontab,'* * * * *');
});

test('default and invalid modes preview only; dedup both triggers; automatic summary omits fields',()=>{
    for(const mode of [undefined,'true','AUTO','test','other']) {
        const e=engine(mode),rows=[reminder()];
        const r=e.finish(e.run(change([],rows)),rows);assert.equal(r[1],null);
        assert.equal(output(r).status,'REPEAT_PREVIEW_ONLY');assert.deepEqual(output(r).routes,{[work]:1});
        assert.equal(output(r).ready_count,1);assert.ok(!JSON.stringify(r).includes('分流測試'));assert.ok(!JSON.stringify(r).includes(id(101)));
        assert.equal(output(e.finish(e.run(sensorEvent),rows)).suppressed_count,1);assert.equal(e.run(minuteEvent),null);
        if(mode!=='test') assert.equal(output(e.run(trialEvent)).status,'TEST_DISABLED');
    }
});

test('manual preview never writes; unsupported series still show not ready, regular reminders not routed',()=>{
    for (const mode of ['auto','test','preview']) {
        const e=engine(mode),rows=[reminder(),reminder(2,'其他',{repeat_route_token:undefined}),reminder(3,'普通',{is_recurring:false})];
        const r=e.finish(e.run(manualEvent),rows);assert.equal(r[1],null);assert.equal(output(r).count,2);assert.equal(output(r).ready_count,1);
        assert.deepEqual(output(r).items.map(c=>[c.new_title,c.destination,c.ready]),[['分流測試',work,true],['其他',tt1,false]]);
    }
});

test('explicit test only acts on a unique exact test title and never writes on sensor or list change',()=>{
    const e=engine('test');
    for (const rows of [[reminder(1,'我的分流測試工作')],[reminder(),reminder(2)],[reminder(1,'分流測試工作 ')],
        [reminder(1,undefined,{repeat_route_token:undefined})],[reminder(1,undefined,{is_recurring:false})]]){
        assert.equal(output(e.finish(e.run(trialEvent),rows)).status,'TEST_NOT_READY');
    }
    const rows=[reminder(),reminder(2,'私人')];
    const op=e.finish(e.run(trialEvent),rows)[1];
    assert.deepEqual(op.routeData,{source:repeat,destination:work,item:id(1),repeat_route_token:id(101),new_title:'分流測試'});
    assert.equal(output(e.run(trialEvent)).status,'TEST_BUSY');assert.equal(e.finish(e.run(sensorEvent),rows)[1],null);
    const result=e.run(op); assert.equal(output(result).status,'REPEAT_HA_CONFIRMED');assert.equal(result[0],null);
    assert.equal(e.finish(e.run(trialEvent),rows)[1],null);
});

test('auto serializes all four routes, re-reads between saves and suppresses stale responses',()=>{
    const e=engine('auto');
    const rows=[reminder(1,'買菜購物車'),reminder(2,'帶鎖匙 出門口'),reminder(3,'交表工作'),reminder(4,'飲水')];
    let read=e.run(sensorEvent);const stale=read;
    for(const [i,[destination,title]] of [[shopping,'買菜'],[out,'帶鎖匙'],[work,'交表'],[tt1,'飲水']].entries()){
        const op=e.finish(read,rows)[1];assert.deepEqual(op.routeData,{source:repeat,destination,item:id(i+1),repeat_route_token:id(101+i),new_title:title});
        assert.equal(e.finish(stale,rows),null);read=e.run(op);assert.equal(output(read).status,'REPEAT_HA_CONFIRMED');assert.equal(e.run(op),null);
    }
    assert.equal(read[0],null);assert.equal(e.finish(e.run(minuteEvent),rows),null);
    e.timers.forEach(t=>t.f());assert.equal(e.sent.length,0);
});

test('list change, overlapping sensor, changed revision and next occurrence',()=>{
    const e=engine('auto'),a=reminder(1,'飲水'),b=reminder(1,'飲水工作',{repeat_route_token:id(201)});
    const req=e.run(change([a],[b]));assert.equal(e.finish(req,[a])[1],null);
    const again=e.run(change([a],[b]));assert.equal(e.run(sensorEvent),null);
    const fresh=e.finish(again,[a]);assert.equal(fresh[1],null);
    const op=e.finish(fresh,[b])[1];assert.equal(op.routeData.destination,work);
    assert.equal(e.run(sensorEvent),null); const next=e.run(op);assert.equal(e.finish(next,[b])[1],null);
    e.advance(86400000);
    const tomorrow=reminder(2,'飲水工作',{reminder:new Date(base+86400000+300000).toISOString()});
    assert.equal(e.finish(e.run(minuteEvent),[tomorrow])[1].routeData.item,id(2));
});

test('malformed/expired/duplicate/ineligible records, absent permissions and unavailable state cannot submit',()=>{
    const e=engine('auto');
    const rows=[reminder(),reminder(),reminder(2,'工作'),reminder(3,'已完成',{completed:true}),reminder(4,'無鬧鐘',{reminder:null}),
        reminder(5,'失效',{repeat_route_token:'bad'}),reminder(6,'過期',{reminder:new Date(base+35000).toISOString()}),
        reminder(7,'未到',{reminder:new Date(base+660000).toISOString()}),reminder(8,'普通',{is_recurring:false})];
    assert.equal(e.finish(e.run(sensorEvent),rows)[1],null);
    for (const key of ['mac_reminders_complete','mac_reminders_move','mac_reminders_bridge']){
        const s=source([reminder()]);s.attributes[key]=false;assert.equal(e.finish(e.run(sensorEvent),[],{repeatSource:s})[1],null);
    }
    assert.equal(output(e.finish(e.run(sensorEvent),[],{repeatSource:{...source([reminder()]),state:'unavailable'}})).status,'REPEAT_UNAVAILABLE');
    const req=e.run(sensorEvent);e.advance(45000);assert.equal(output(e.finish(req,[reminder()])).status,'REPEAT_READ_ERROR');
    const start=e.run(sensorEvent);e.mode('preview');assert.equal(output(e.finish(start,[reminder()])).status,'REPEAT_DISABLED');
});

test('errors and ambiguous timeout latch, never retry or expose private errors; manual preview still works',()=>{
    for (const timeout of [false,true]) {
        const e=engine('auto');const rows=[reminder(),reminder(2,'飲水')];
        const op=e.finish(e.run(sensorEvent),rows)[1];const result=timeout?(e.timers[0].f(),e.sent[0]):e.run({...op,error:{message:'sensitive'}});
        assert.equal(output(result).status,'REPEAT_UNCONFIRMED'); assert.ok(!JSON.stringify(result).includes('sensitive'));
        assert.equal(e.run(op),null);assert.equal(output(e.run(sensorEvent)).status,'REPEAT_PAUSED');assert.equal(e.run(minuteEvent),null);
        assert.equal(e.finish(e.run(manualEvent),rows)[1],null);
    }
});

const autoTestEngine = mode=>engine(mode,autoTestFlow.find(n=>n.type==='function'));
const sameName = '分流測試工作';

test('V4.2 ships in read-only preview mode',()=>{
    assert.deepEqual(autoTestFlow[0].env,[{name:'REPEAT_MODE',type:'str',value:'preview'},{name:'REPEAT_DELETE_COMPLETED',type:'str',value:'false'}]);
    const e=autoTestEngine('preview');
    assert.equal(e.finish(e.run(sensorEvent),[reminder()])[1],null);
});

test('auto_test uses only real event paths and limits the payload to the unique named test',()=>{
    const e=autoTestEngine('auto_test');
    const rows=[reminder(2,'普通工作'),reminder(),reminder(3,'出門口'),reminder(4,'購物清單購物車')];
    assert.equal(e.run(minuteEvent),null);
    assert.equal(output(e.run(trialEvent)).status,'TEST_DISABLED');
    assert.equal(e.finish(e.run(manualEvent),rows)[1],null);
    assert.equal(e.run(change([], [rows[0]])),null);
    const req=e.run(change([rows[0]],rows));
    const op=e.finish(req,rows)[1];
    assert.deepEqual(op.routeData,{source:repeat,destination:work,item:id(1),repeat_route_token:id(101),new_title:'分流測試'});
    assert.deepEqual(output(e.run(op)),{status:'REPEAT_HA_CONFIRMED',destination:work,mode:'auto_test',trigger:'list_change'});
});

test('auto_test rejects duplicate, unsupported, renamed, complete or unavailable test items',()=>{
    for(const rows of [
        [reminder(),reminder(2,sameName,{completed:true})],
        [reminder(1,sameName+' ')],
        [reminder(1,sameName,{repeat_route_token:undefined})],
        [reminder(1,sameName,{completed:true})],
        [reminder(1,sameName,{reminder:new Date(base).toISOString()})],
        [reminder(1,sameName,{is_recurring:false})],
        []
    ]) {
        const e=autoTestEngine('auto_test');
        const r=e.finish(e.run(sensorEvent),rows);
        assert.equal(r[1],null);
        assert.equal(output(r).status,'TEST_NOT_READY');
    }
    const e=autoTestEngine('auto_test');
    assert.equal(output(e.finish(e.run(sensorEvent),[],{repeatSource:null})).status,'REPEAT_UNAVAILABLE');
    const start=e.run(sensorEvent);e.mode('preview');
    assert.equal(output(e.finish(start,[reminder()])).status,'REPEAT_DISABLED');
});

test('auto_test handles overlapping sensor and list events in either order; no second write after ACK',()=>{
    const rows=[reminder(),reminder(2,'普通工作')];
    for (const first of ['sensor','list_change']) {
        const e=autoTestEngine('auto_test');
        const listEvent=change([],rows);
        const req=e.run(first==='sensor'?sensorEvent:listEvent);
        assert.equal(e.run(first==='sensor'?listEvent:sensorEvent),null);
        const fresh=e.finish(req,rows);
        assert.equal(fresh[1],null);
        const op=e.finish(fresh,rows)[1];
        assert.equal(op.routeData.item,id(1));
        assert.equal(e.run(sensorEvent),null);
        const confirmed=e.run(op);
        assert.equal(confirmed[0],null);
        assert.equal(output(confirmed).trigger,first);
        assert.equal(e.run(op),null);
        assert.equal(e.run(listEvent),null);
        e.advance(86400000);
        const tomorrow=[reminder(9,sameName,{reminder:new Date(base+86400000+300000).toISOString()})];
        assert.equal(e.run(change([],tomorrow)),null);
        assert.equal(e.run(sensorEvent),null);
        assert.equal(output(e.finish(e.run(manualEvent),tomorrow)).status,'REPEAT_PREVIEW_ONLY');
    }
});

test('auto_test pauses on error or timeout without retrying or leaking the underlying error',()=>{
    for(const timeout of [true,false]) {
        const e=autoTestEngine('auto_test');
        const op=e.finish(e.run(sensorEvent),[reminder()])[1];
        const result=timeout?(e.timers[0].f(),e.sent[0]):e.run({...op,error:{message:'sensitive'}});
        assert.equal(output(result).status,'REPEAT_UNCONFIRMED');
        assert.ok(!JSON.stringify(result).includes('sensitive'));
        assert.equal(output(e.run(sensorEvent)).status,'REPEAT_PAUSED');
        assert.equal(e.run(op),null);
    }
});

const capable=rows=>{const s=source(rows);s.attributes.mac_reminders_route_cleanup=true;return {repeatSource:s};};
test('cleanup preview is read only; both sides must opt in',()=>{
    const rows=[reminder()];
    const e=engine('preview',guard,'true');
    for (const allowed of [true,false]) {
        const r=e.finish(e.run(manualEvent),rows,allowed?capable(rows):{});
        assert.equal(r[1],null);assert.equal(output(r).delete_completed,true);
        assert.equal(output(r).cleanup_supported,allowed);assert.equal(output(r).ready_count,Number(allowed));
    }
    assert.equal(e.finish(e.run(sensorEvent),rows,capable(rows))[1],null);
});
test('no fallback if Mac or HA lacks cleanup support or settings change during a read',()=>{
    for (const mode of ['auto','auto_test','test']) {
        const e=engine(mode,guard,'true'),start=mode==='test'?trialEvent:sensorEvent;
        const r=e.finish(e.run(start),[reminder()]);
        assert.equal(r[1],null);assert.equal(output(r).status,'REPEAT_CLEANUP_UNAVAILABLE');
        const read=e.run(start);e.flag('false');assert.equal(output(e.finish(read,[reminder()])).status,'REPEAT_DISABLED');
    }
    for(const flag of [true,1,'TRUE','yes','',null]) {
        assert.equal(output(engine('auto',guard,flag).run(sensorEvent)).status,'REPEAT_INVALID_DELETE_SETTING');
    }
});
test('explicit test is scoped; auto_test via either trigger consumes just one attempt',()=>{
    const rows=[reminder(),reminder(2,'其他工作')];
    const event=change([],rows);
    event.data.old_state=capable([]).repeatSource;event.data.new_state=capable(rows).repeatSource;
    for(const [mode,start] of [['test',trialEvent],['auto_test',sensorEvent],['auto_test',event]]) {
        const e=engine(mode,guard,'true');
        const dup=[reminder(),reminder(3)];assert.equal(e.finish(e.run(start),dup,capable(dup))[1],null);
        const op=e.finish(e.run(start),rows,capable(rows))[1];
        assert.deepEqual(op.routeData,{source:repeat,destination:work,item:id(1),repeat_route_token:id(101),new_title:'分流測試',delete_completed:true});
        assert.equal(output(e.run(op)).status,'REPEAT_HA_CONFIRMED_DELETED');assert.equal(e.run(op),null);
        if(mode==='auto_test') assert.equal(e.run(start),null);
    }
});
test('confirmed route plus unconfirmed delete is distinct and latches; errors stay private',()=>{
    const rows=[reminder(),reminder(2,'其他工作')];
    for(const [msg,status] of [['HomeAssistantError: REPEAT_ROUTED_CLEANUP_UNCONFIRMED: private','REPEAT_ROUTED_CLEANUP_UNCONFIRMED'],['private','REPEAT_UNCONFIRMED']]){
        const e=engine('auto',guard,'true');const op=e.finish(e.run(sensorEvent),rows,capable(rows))[1];
        const r=e.run({...op,error:{message:msg}});assert.equal(output(r).status,status);
        assert.equal(r[0],null);assert.equal(r[1],null);assert.ok(!JSON.stringify(r).includes('private'));
        assert.equal(output(e.run(sensorEvent)).status,'REPEAT_PAUSED');assert.equal(e.run(minuteEvent),null);
        e.timers[0].f();assert.equal(e.sent.length,0);assert.equal(e.run(op),null);
    }
});
test('cleanup routes retain the four original suffix rules, never take a deletion UID',()=>{
    const rows=[reminder(1,'買菜購物車'),reminder(2,'鎖門出門口'),reminder(3,'交表工作'),reminder(4,'飲水')];
    const e=engine('auto',guard,'true');let r=e.run(sensorEvent);
    for(const d of [shopping,out,work,tt1]) {
        const op=e.finish(r,rows,capable(rows))[1];assert.equal(op.routeData.destination,d);
        assert.equal(op.routeData.delete_completed,true);assert.equal(op.routeData.completed_uid,undefined);
        r=e.run(op);assert.equal(output(r).status,'REPEAT_HA_CONFIRMED_DELETED');
    }
    assert.equal(r[0],null);
});

test('list event from an old bridge cannot authorize cleanup after capability changes',()=>{
    const e=engine('auto_test',guard,'true'),rows=[reminder()];
    assert.equal(e.finish(e.run(change([],rows)),rows,capable(rows))[1],null);
});

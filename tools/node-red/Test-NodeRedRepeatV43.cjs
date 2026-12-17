'use strict';
// No Node-RED, HA, wall-clock timers or network. Execute the exact exported Function bodies.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const flow=require('./icloud-reminders-node-red-repeat-v4.3.json');
const old=require('./icloud-reminders-node-red-repeat-v4.2.json');
const [tab,sensor,list,manual,read,action,debug,err,guard,trial,minute,events,filter]=flow;
const receive=new Function('msg',filter.func);
const repeat='todo.icloud_repeat';
const alarm='2026-12-17T05:50:00Z';
const fixture={subject:'Synthetic出門口',todo_id:'a'.repeat(64),repeat_route_token:'b'.repeat(64),
    reminder:alarm,status:'notStarted',completed:false,is_recurring:true,repeat_route_supported:true};
function source(rows,attributes={}) {
    return {entity_id:repeat,state:String(rows.length),attributes:{all_todos:rows,mac_reminders_bridge:true,
        mac_reminders_move:true,mac_reminders_complete:true,mac_reminders_route_cleanup:true,...attributes}};
}
const change=rows=>({data:{entity_id:repeat,old_state:source([]),new_state:source(rows)}});
function runner() {
    const ctx=new Map();
    new Function('context',guard.initialize)(ctx);
    let instant=Date.parse('2026-12-17T05:41:49Z');
    const func=new Function('msg','env','context','node','setTimeout','Date',guard.func);
    const run=msg=>func(msg,{get:k=>({REPEAT_MODE:'auto',REPEAT_DELETE_COMPLETED:'true'})[k]},ctx,{},
        ()=>{},{parse:Date.parse,now:()=>instant});
    const consume=(rows,trigger={repeatCount:'1'},attrs={})=>run({...run(trigger)[0],repeatSource:source(rows,attrs)});
    return {run,consume,at:s=>instant=Date.parse('2026-12-17T'+s+'Z')};
}
function diagnostic(result) {
    assert.equal(result[0],null);assert.equal(result[1],null);
    assert.doesNotMatch(JSON.stringify(result),/Synthetic|[a-f0-9]{64}/);
    return result[2].payload;
}

test('standalone IDs; old writer, cleanup, tests and trigger defaults unchanged; check path ends at Debug',()=>{
    assert.equal(new Set(flow.map(n=>n.id)).size,flow.length);
    assert.ok(flow.every(n=>!old.some(m=>n.id===m.id)));
    assert.deepEqual(tab.env,old[0].env);
    const ids=new Map(flow.slice(0,old.length).map((n,i)=>[n.id,old[i].id]));
    for(const [i,n] of flow.slice(1,old.length).entries()) {
        assert.equal(n.z,tab.id);
        assert.deepEqual(n.wires.map(w=>w.map(k=>ids.get(k))),old[i+1].wires);
    }
    assert.deepEqual(flow.filter(n=>n.type==='api-call-service'),[action]);
    assert.equal(action.action,'mac_reminders_bridge.route_repeat');
    assert.equal(action.queue,'none'); assert.equal(action.blockInputOverrides,true);
    assert.equal(events.type,'server-events');assert.equal(events.eventType,'mac_reminders_bridge_repeat_check');
    assert.equal(events.outputProperties[0].valueType,'eventData');
    assert.deepEqual(events.wires,[[filter.id]]);assert.deepEqual(filter.wires,[[debug.id]]);
    assert.deepEqual(debug.wires,[]);assert.equal(debug.complete,'payload');
    assert.deepEqual(err.scope,[read.id,action.id]);
});

test('13:41:49 attempt then 13:43:49 renamed quarterly occurrence: exact ID remains blocked',()=>{
    const e=runner();
    const a={...fixture,subject:'Old',repeat_frequency:'weekly',repeat_interval:2};
    const b={...fixture,repeat_route_token:'c'.repeat(64),repeat_frequency:'monthly',repeat_interval:3};
    const req=e.consume([a])[1];assert.equal(req.routeData.destination,'todo.icloud_tt1');
    e.at('05:41:50');assert.equal(e.run(req)[2].payload.status,'REPEAT_HA_CONFIRMED_DELETED');
    e.at('05:43:49');
    const d=diagnostic(e.consume([b],change([b])));
    assert.equal(d.status,'REPEAT_ALREADY_ATTEMPTED');assert.equal(d.already_attempted,1);
    assert.equal(d.not_ready,0);
    e.at('05:44:00');assert.equal(e.consume([b],minute),null);
    const fresh=runner().consume([b],change([b]))[1];
    assert.equal(fresh.routeData.destination,'todo.icloud_chu_men_kou');
    assert.equal(fresh.routeData.new_title,'Synthetic');
});

test('changed revision vs left window vs empty source; no stale writes or unrelated diagnosis',()=>{
    const e=runner();
    const newer={...fixture,repeat_route_token:'d'.repeat(64)};
    assert.equal(diagnostic(e.consume([fixture],change([newer]))).status,'REPEAT_ITEM_CHANGED');
    const unrelated={...fixture,todo_id:'1'.repeat(64),repeat_route_token:null};
    const d=diagnostic(e.consume([unrelated],change([newer])));
    assert.equal(d.status,'REPEAT_ITEM_NOT_IN_WINDOW');assert.equal(d.not_ready,0);
    assert.equal(diagnostic(e.consume([])).status,'REPEAT_NO_ELIGIBLE');
    e.at('05:50:00');assert.equal(diagnostic(e.consume([fixture])).status,'REPEAT_NO_ELIGIBLE');
});

test('unsupported rule is distinct from alarm, permissions and missing legacy token; no free-form reason leaks',()=>{
    for (const [reason,expected] of [['UNSUPPORTED_RULE','REPEAT_UNSUPPORTED_RULE'],['RECURRENCE_END','REPEAT_UNSUPPORTED_RULE'],
            ['EARLY_ALARM','REPEAT_NOT_READY'],['Synthetic','REPEAT_NOT_READY'],[undefined,'REPEAT_NOT_READY']]) {
        const e=runner(), row={...fixture,repeat_route_token:null,repeat_route_supported:false,repeat_route_reason:reason};
        const d=diagnostic(e.consume([row]));
        assert.equal(d.status,expected);assert.equal(d.not_ready,1);
        assert.equal(d.reasons[!reason||reason==='Synthetic'?'TOKEN_UNAVAILABLE':reason],1);
        assert.equal(diagnostic(e.consume([row],minute)).status,expected);
        assert.equal(e.consume([row],minute),null);
        assert.ok(e.consume([fixture],minute)[1]);
    }
    const e=runner();
    assert.equal(diagnostic(e.consume([fixture],undefined,{mac_reminders_move:false})).reasons.SOURCE_PERMISSION,1);
    assert.equal(diagnostic(e.consume([fixture],undefined,{mac_reminders_route_cleanup:false})).status,'REPEAT_CLEANUP_UNAVAILABLE');
});

test('manual preview reports HA support, even with no eligible items; never routes',()=>{
    for(const enabled of [true,false,undefined]) {
        const e=runner();
        const d=diagnostic(e.consume([],manual,{mac_reminders_route_recheck:enabled}));
        assert.equal(d.status,'REPEAT_PREVIEW_ONLY');assert.equal(d.recheck_supported,enabled===true);
    }
});

test('delayed event path accepts only whitelisted result fields without any write wires',()=>{
    const input={version:1,ref:'12345678abcd',status:'REPEAT_RECHECK_REQUIRED',delay_s:180,series:'original_returned',copy:'not_active'};
    const event=e=>receive({payload:{event_type:events.eventType,event:e}});
    const {version,...expected}=input;
    assert.deepEqual(event({...input,title:'Synthetic',uid:fixture.todo_id}),{payload:expected});
    for(const [status,copy] of [['REPEAT_RECHECK_OK','active'],['REPEAT_RECHECK_COMPLETED','completed']])
        for(const delay_s of [15,60,180]) assert.equal(event({...input,status,copy,delay_s,series:'next_ok'}).payload.status,status);
    const bad=event({...input,status:'REPEAT_RECHECK_UNAVAILABLE',reason:'stale_snapshot'});
    assert.deepEqual(Object.keys(bad.payload).sort(),['delay_s','reason','ref','status']);
    assert.equal(event({...input,delay_s:0,status:'REPEAT_RECHECK_SCHEDULED'}).payload.delay_s,0);
    for(const extra of [{version:2},{ref:fixture.todo_id},{delay_s:59},{series:'Synthetic'},{copy:'unknown'},{status:'write'}])
        assert.equal(event({...input,...extra}),null);
    assert.equal(receive({payload:{event_type:'other',event:input}}),null);
    assert.equal(receive({payload:'route_one_test'}),null);
});
